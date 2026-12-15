"""프로그램 자동 업데이트 (GitHub 저장소)

update_config.json:  {"repo": "깃허브아이디/저장소이름", "branch": "main"}

1) 6시간마다 저장소의 version.json 을 확인한다.
2) 지금 버전보다 높으면 그 버전 태그(v1.5.0 등)의 zip 을 받는다.
3) 서명 확인: zip 안의 update_manifest.json 은 개발자 PC 에만 있는 비밀 키로 서명돼 있다.
   이 PC 에 설치된 공개 키(update_pubkey.pem)로 서명을 확인하고, 모든 파일의 SHA-256 이
   목록과 같을 때만 적용한다. 하나라도 다르면 아무것도 쓰지 않는다.
   → GitHub 계정이 털려 악성 코드가 올라와도 비밀 키 없이는 업데이트로 퍼지지 않는다.
4) 프로그램 파일을 덮어쓴다. 사용자 파일(settings.json, 브라우저 등록 파일, run.bat, bin\\ 등)은
   건드리지 않는다. version.json 은 맨 마지막에 바꾼다.
5) 개발 폴더(.git / .dev 가 있는 폴더)에서는 하지 않는다.

배포하는 쪽: release.py 로 버전을 올리고(서명 포함) push 한 뒤 release.py --publish 로 태그를 만든다.
"""
import base64
import hashlib
import io
import json
import os
import shutil
import time
import urllib.error
import urllib.request
import zipfile

import app_env

HERE = app_env.HERE
CONFIG_PATH = os.path.join(HERE, "update_config.json")
STATE_PATH = os.path.join(HERE, "app_update_state.json")
INTERVAL = 6 * 3600

# 업데이트/설치 때 덮어쓰지 않는 파일 (사용자 설정, 이 PC에서 만든 파일)
KEEP = {"settings.json", "update_state.json", "app_update_state.json", "ytdl_host.bat", "ytdl_host.json",
        "run.bat", "update_config.local.json"}
# 프로그램 파일이 아닌 것 (개발용)
SKIP_TOP = {"bin", "dist", "__pycache__", "release.py", "tests", "docs", "update_manifest.json"}
PUBKEY_NAME = "update_pubkey.pem"  # 업데이트 서명 확인용 공개 키 (설치된 것이 기준)
MANIFEST_NAME = "update_manifest.json"  # {"version", "files": {경로: sha256}, "sig"}
MUST_HAVE = ("version.json", "ytdl_host.py", "yt_downloader.py", "extension/manifest.json")
UA = {"User-Agent": "YTDownloader-updater"}


def config():
    for p in (os.path.join(HERE, "update_config.local.json"), CONFIG_PATH):
        try:
            with open(p, encoding="utf-8") as f:
                c = json.load(f)
            if c.get("repo"):
                return {"repo": c["repo"].strip("/ "), "branch": c.get("branch") or "main"}
        except (OSError, ValueError):
            pass
    return None


def enabled():
    return config() is not None and not app_env.is_dev()


def _state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def due():
    return enabled() and time.time() - _state().get("checked", 0) >= INTERVAL


def _get(url, timeout=30):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def latest_version(cfg=None):
    cfg = cfg or config()
    url = "https://raw.githubusercontent.com/%s/%s/version.json?t=%d" % (cfg["repo"], cfg["branch"], time.time())
    return str(json.loads(_get(url, timeout=10).decode("utf-8"))["version"])


def is_app_file(rel):
    """설치/업데이트로 복사할 파일인지 (rel: '/' 로 구분한 상대 경로)"""
    parts = rel.split("/")
    if any(p in ("", ".", "..") for p in parts) or ":" in rel:
        return False
    if parts[0].startswith(".") or parts[0] in SKIP_TOP or "__pycache__" in parts:
        return False
    if len(parts) == 1 and parts[0] in KEEP:
        return False
    return True


class UpdateRejected(Exception):
    """서명/파일 확인 실패 → 업데이트하지 않음"""


def manifest_payload(version, files):
    """서명하는 내용 (항상 같은 바이트가 나오게 정렬)"""
    return json.dumps({"version": str(version), "files": files}, sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _eddsa():
    try:
        from Cryptodome.PublicKey import ECC
        from Cryptodome.Signature import eddsa
    except ImportError:
        raise UpdateRejected("서명 확인 라이브러리(pycryptodomex)가 없습니다. install.bat 을 다시 실행하세요.")
    return ECC, eddsa


def verify_manifest(raw, pubkey_pem):
    """서명이 맞으면 목록(dict) 반환, 아니면 UpdateRejected"""
    ECC, eddsa = _eddsa()
    try:
        m = json.loads(raw.decode("utf-8"))
        payload = manifest_payload(m["version"], m["files"])
        sig = base64.b64decode(m["sig"])
        eddsa.new(ECC.import_key(pubkey_pem), "rfc8032").verify(payload, sig)
    except (ValueError, KeyError, TypeError) as e:
        raise UpdateRejected("서명이 맞지 않습니다 (%s)" % (e or "변조 또는 다른 키"))
    if not isinstance(m["files"], dict):
        raise UpdateRejected("파일 목록 형식이 잘못됐습니다")
    return m


def _write(dest, data):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dest)


def apply_zip(data, target=HERE, newer_than=None, verify=True):
    """저장소 zip 내용을 target 에 덮어쓴다. 새 버전 문자열 반환
    newer_than 을 주면 zip 버전이 그보다 높을 때만 쓴다 (아니면 아무것도 안 쓰고 버전만 반환)
    verify: target 에 설치된 공개 키로 서명과 모든 파일 해시를 확인한 뒤에만 쓴다"""
    z = zipfile.ZipFile(io.BytesIO(data))
    names = [i.filename for i in z.infolist() if not i.is_dir()]
    tops = {n.split("/", 1)[0] for n in names}
    if len(tops) != 1:
        raise ValueError("zip 구조가 예상과 다릅니다")
    prefix = tops.pop() + "/"
    for m in MUST_HAVE:
        if prefix + m not in names:
            raise ValueError("zip에 %s 가 없습니다" % m)
    new_ver = str(json.loads(z.read(prefix + "version.json").decode("utf-8"))["version"])
    if newer_than is not None and app_env.vtuple(new_ver) <= app_env.vtuple(newer_than):
        return new_ver
    files = [n[len(prefix):] for n in names if is_app_file(n[len(prefix):])]
    if verify:
        try:
            with open(os.path.join(target, PUBKEY_NAME), "rb") as f:
                pub = f.read()
        except OSError:
            raise UpdateRejected("서명 확인용 공개 키(%s)가 없습니다. install.bat 을 다시 실행하세요." % PUBKEY_NAME)
        if prefix + MANIFEST_NAME not in names:
            raise UpdateRejected("서명된 파일 목록(%s)이 없습니다" % MANIFEST_NAME)
        m = verify_manifest(z.read(prefix + MANIFEST_NAME), pub)
        if str(m["version"]) != new_ver:
            raise UpdateRejected("서명된 버전(%s)과 zip 버전(%s)이 다릅니다" % (m["version"], new_ver))
        listed = m["files"]
        extra = sorted(set(files) - set(listed))
        missing = sorted(set(listed) - set(files))
        if extra or missing:
            raise UpdateRejected("서명된 목록과 파일이 다릅니다 (목록에 없는 파일 %s, 빠진 파일 %s)"
                                 % (extra[:3], missing[:3]))
        for rel in files:
            if hashlib.sha256(z.read(prefix + rel)).hexdigest() != listed[rel]:
                raise UpdateRejected("파일 내용이 서명과 다릅니다: " + rel)
    files.sort(key=lambda r: r == "version.json")  # version.json 은 맨 마지막
    for rel in files:
        _write(os.path.join(target, *rel.split("/")), z.read(prefix + rel))
    return new_ver


def copy_tree(src, target):
    """설치: src 폴더의 프로그램 파일을 target 으로 복사 (version.json 은 맨 마지막)"""
    files = []
    for root, dirs, fs in os.walk(src):
        for fn in fs:
            rel = os.path.relpath(os.path.join(root, fn), src).replace("\\", "/")
            if is_app_file(rel):
                files.append(rel)
    files.sort(key=lambda r: r == "version.json")
    for rel in files:
        dest = os.path.join(target, *rel.split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(os.path.join(src, *rel.split("/")), dest)
    return len(files)


def update(log=print, force=False):
    """새 버전이 있으면 받아서 적용. 적용했으면 새 버전 문자열, 아니면 None. 실패해도 예외를 내지 않는다"""
    if not enabled() or (not force and not due()):
        return None
    cfg = config()
    cur = app_env.version()
    try:
        remote = latest_version(cfg)
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"checked": time.time(), "remote": remote}, f)
        if app_env.vtuple(remote) <= app_env.vtuple(cur):
            if force:
                log("프로그램이 최신입니다 (v%s)" % cur)
            return None
        log("프로그램 업데이트 받는 중: v%s → v%s" % (cur, remote))
        try:
            data = _get("https://github.com/%s/archive/refs/tags/v%s.zip" % (cfg["repo"], remote), timeout=120)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            # 버전은 올라갔는데 태그(릴리스)가 아직 없음 → 10분 뒤 다시
            with open(STATE_PATH, "w", encoding="utf-8") as f:
                json.dump({"checked": time.time() - INTERVAL + 600, "remote": remote}, f)
            log("v%s 릴리스가 아직 준비 중입니다. 잠시 뒤 다시 확인합니다." % remote)
            return None
        new = apply_zip(data, newer_than=cur)
        if app_env.vtuple(new) <= app_env.vtuple(cur):
            return None  # zip 이 아직 옛 버전(캐시)이면 다음에 다시
        log("프로그램 업데이트 완료: v%s → v%s" % (cur, new))
        return new
    except UpdateRejected as e:
        log("⚠ 프로그램 업데이트 거부 (서명 확인 실패, 지금 버전 v%s로 계속): %s" % (cur, e))
        return None
    except Exception as e:
        log("프로그램 업데이트 확인 실패 (지금 버전 v%s로 계속): %s" % (cur, e))
        return None
