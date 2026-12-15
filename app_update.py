"""프로그램 자동 업데이트 (GitHub 저장소)

update_config.json:  {"repo": "깃허브아이디/저장소이름", "branch": "main"}

1) 6시간마다 저장소의 version.json 을 확인한다.
2) 지금 버전보다 높으면 저장소 zip 을 받아 프로그램 파일을 덮어쓴다.
   사용자 파일(settings.json, 브라우저 등록 파일, run.bat, bin\\ 등)은 건드리지 않는다.
   version.json 은 맨 마지막에 바꾼다 → 버전이 바뀌었으면 파일도 모두 바뀐 상태.
3) 개발 폴더(.git / .dev 가 있는 폴더)에서는 하지 않는다.

배포하는 쪽: release.py 로 버전을 올린 뒤 저장소에 push 하면 끝.
"""
import io
import json
import os
import shutil
import time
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
SKIP_TOP = {"bin", "dist", "__pycache__", "release.py", "tests", "docs"}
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


def _write(dest, data):
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    tmp = dest + ".new"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, dest)


def apply_zip(data, target=HERE, newer_than=None):
    """저장소 zip 내용을 target 에 덮어쓴다. 새 버전 문자열 반환
    newer_than 을 주면 zip 버전이 그보다 높을 때만 쓴다 (아니면 아무것도 안 쓰고 버전만 반환)"""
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
        data = _get("https://github.com/%s/archive/refs/heads/%s.zip" % (cfg["repo"], cfg["branch"]), timeout=120)
        new = apply_zip(data, newer_than=cur)
        if app_env.vtuple(new) <= app_env.vtuple(cur):
            return None  # zip 이 아직 옛 버전(캐시)이면 다음에 다시
        log("프로그램 업데이트 완료: v%s → v%s" % (cur, new))
        return new
    except Exception as e:
        log("프로그램 업데이트 확인 실패 (지금 버전 v%s로 계속): %s" % (cur, e))
        return None
