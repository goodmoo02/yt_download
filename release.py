"""배포 준비 (개발 폴더에서만 씀)

  py -3.13 release.py 1.4.0    버전을 1.4.0 으로 올리고 점검한 뒤 dist\\YTDownloader-1.4.0.zip 을 만든다
  py -3.13 release.py          지금 버전 그대로 점검 + zip 만들기
  py -3.13 release.py --init-key
                               업데이트 서명 키 만들기 (처음 한 번). 비밀 키는 %USERPROFILE%\\.ytdl_release 에만 저장
  py -3.13 release.py --publish [--notes 파일] [--dry-run]
                               commit + push 한 뒤: GitHub 릴리스 페이지(v버전)를 만들고 zip 을 올린다

하는 일
  - version.json 과 extension/manifest.json 의 버전을 같게 맞춘다 (다르면 확장 프로그램 자동 다시 로드가 꼬임)
  - 모든 .py 문법 검사, .js 문법 검사(node 가 있으면)
  - 업데이트 서명: 변경 사항을 git 에 stage 하고, 커밋될 파일 내용의 SHA-256 목록(update_manifest.json)을
    비밀 키로 서명한다. 설치된 프로그램은 이 서명이 맞을 때만 업데이트한다.
  - 배포 zip (처음 설치용: 압축을 풀고 install.bat 실행) 만들기

그다음 저장소에 commit + push 하면, 설치한 사람들은 6시간 안에 자동으로 새 버전을 받는다.
(버전을 올리지 않은 push 는 자동 업데이트되지 않는다)
마지막으로 --publish 로 릴리스 페이지를 만든다 (처음 설치할 사람이 받는 곳).
릴리스 설명: 설치 안내 + '변경 사항'(--notes 파일 내용, 없으면 지난 릴리스 이후 커밋 제목).
GitHub 로그인은 명령줄 git 에 저장된 것(Git Credential Manager)을 쓴다.
"""
import base64
import hashlib
import json
import os
import py_compile
import re
import shutil
import subprocess
import sys
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import app_env  # noqa: E402
import app_update  # noqa: E402

MANIFEST = os.path.join(HERE, "extension", "manifest.json")
# 비밀 키는 저장소 밖(사용자 폴더)에만 둔다. 잃어버리면 설치된 PC들이 더는 업데이트를 받지 못한다 → 백업 필수
KEY_PATH = os.path.join(os.path.expanduser("~"), ".ytdl_release", "update_signing_key.pem")
PUBKEY_PATH = os.path.join(HERE, app_update.PUBKEY_NAME)
SIGNED_PATH = os.path.join(HERE, app_update.MANIFEST_NAME)


def init_key():
    from Cryptodome.PublicKey import ECC
    if os.path.exists(KEY_PATH):
        sys.exit("이미 서명 키가 있습니다: " + KEY_PATH + "\n(새로 만들면 이미 설치된 PC들이 업데이트를 거부합니다)")
    key = ECC.generate(curve="ed25519")
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    with open(KEY_PATH, "w", encoding="ascii") as f:
        f.write(key.export_key(format="PEM"))
    with open(PUBKEY_PATH, "w", encoding="ascii") as f:
        f.write(key.public_key().export_key(format="PEM") + "\n")
    print("비밀 키:", KEY_PATH, "  ← 저장소에 올리지 말고 USB 등에 백업하세요")
    print("공개 키:", PUBKEY_PATH, "  ← 저장소에 올라가 설치본에 들어감")


def load_key():
    from Cryptodome.PublicKey import ECC
    if not os.path.isfile(KEY_PATH):
        sys.exit("서명 키가 없습니다: %s\n처음이면 py -3.13 release.py --init-key, 아니면 백업한 키를 그 자리에 복사하세요."
                 % KEY_PATH)
    with open(KEY_PATH, encoding="ascii") as f:
        key = ECC.import_key(f.read())
    with open(PUBKEY_PATH, encoding="ascii") as f:
        if ECC.import_key(f.read()) != key.public_key():
            sys.exit("서명 키와 저장소의 공개 키(%s)가 짝이 맞지 않습니다." % app_update.PUBKEY_NAME)
    return key


def git_bytes(*args):
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True)
    if r.returncode != 0:
        raise SystemExit("git %s 실패: %s" % (" ".join(args), r.stderr.decode("utf-8", "replace").strip()))
    return r.stdout


def sign_release(ver):
    """커밋될 내용(git index) 기준으로 파일 목록에 서명 → update_manifest.json (stage 까지)"""
    from Cryptodome.Signature import eddsa
    key = load_key()
    git_bytes("add", "-A")
    names = [n.decode("utf-8") for n in git_bytes("ls-files", "-z").split(b"\0") if n]
    files = {}
    for rel in names:
        if app_update.is_app_file(rel):
            files[rel] = hashlib.sha256(git_bytes("cat-file", "blob", ":" + rel)).hexdigest()
    if json.loads(git_bytes("cat-file", "blob", ":version.json"))["version"] != ver:
        sys.exit("stage 된 version.json 이 %s 가 아닙니다." % ver)
    sig = eddsa.new(key, "rfc8032").sign(app_update.manifest_payload(ver, files))
    raw = json.dumps({"version": ver, "files": files, "sig": base64.b64encode(sig).decode()},
                     ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    with open(SIGNED_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(raw)
    git_bytes("add", app_update.MANIFEST_NAME)
    with open(PUBKEY_PATH, "rb") as f:
        app_update.verify_manifest(git_bytes("cat-file", "blob", ":" + app_update.MANIFEST_NAME), f.read())
    print("서명 완료: 파일 %d개 (%s)" % (len(files), app_update.MANIFEST_NAME))


def app_files():
    out = []
    for root, dirs, files in os.walk(HERE):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in app_update.SKIP_TOP]
        for fn in files:
            rel = os.path.relpath(os.path.join(root, fn), HERE).replace("\\", "/")
            if app_update.is_app_file(rel):
                out.append(rel)
    return sorted(out)


def main():
    if len(sys.argv) > 1:
        ver = sys.argv[1].lstrip("v")
        if not re.fullmatch(r"\d+\.\d+\.\d+", ver):
            sys.exit("버전은 1.4.0 처럼 숫자 세 개로 쓰세요.")
        if app_env.vtuple(ver) <= app_env.vtuple(app_env.version()):
            sys.exit("새 버전(%s)이 지금 버전(%s)보다 높아야 자동 업데이트됩니다." % (ver, app_env.version()))
        with open(app_env.VERSION_PATH, "w", encoding="utf-8") as f:
            json.dump({"version": ver}, f)
            f.write("\n")
    ver = app_env.version()

    with open(MANIFEST, encoding="utf-8") as f:
        m = json.load(f)
    if m.get("version") != ver:
        m["version"] = ver
        with open(MANIFEST, "w", encoding="utf-8") as f:
            f.write(json.dumps(m, ensure_ascii=False, indent=2) + "\n")
        print("manifest.json 버전 →", ver)

    files = app_files()
    for rel in files:
        if rel.endswith(".py"):
            py_compile.compile(os.path.join(HERE, rel), doraise=True)
    node = shutil.which("node")
    if node:
        for rel in files:
            if rel.endswith(".js"):
                subprocess.run([node, "--check", os.path.join(HERE, rel)], check=True)
    else:
        print("(node 가 없어 .js 문법 검사는 건너뜀)")

    if not app_update.config():
        print("\n※ update_config.json 의 repo 가 비어 있어, 이 zip 으로 설치한 사람은 자동 업데이트를 받지 못합니다.")

    sign_release(ver)

    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", "YTDownloader-%s.zip" % ver)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            z.write(os.path.join(HERE, rel), "YTDownloader/" + rel)
    print("\nv%s 준비 완료: %d개 파일" % (ver, len(files)))
    print("처음 설치용 zip:", out)
    print("다음: commit + push → 바로 release.py --publish (태그가 생겨야 설치본이 업데이트를 받음)")


INSTALL_NOTES = """## 설치

1. 아래 **Assets** 의 `YTDownloader-{v}.zip` 을 받아 압축을 풉니다.
2. 폴더 안의 **`install.bat`** 을 실행합니다. (파이썬·yt-dlp·deno·ffmpeg 를 필요하면 자동으로 설치)
3. 브라우저(`brave://extensions` 등) → 개발자 모드 → **압축해제된 확장 프로그램 로드** → `%LOCALAPPDATA%\\YTDownloader\\extension`

자세한 안내는 [README](https://github.com/{repo}#readme) 를 보세요.
이미 설치했다면 받을 필요 없습니다. 자동으로 업데이트됩니다.

## v{v} 변경 사항

{changes}
"""


def git(*args):
    r = subprocess.run(["git", *args], cwd=HERE, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise SystemExit("git %s 실패: %s" % (" ".join(args), r.stderr.strip()))
    return r.stdout.strip()


def github_token():
    r = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n",
                       capture_output=True, text=True, timeout=30, env=dict(os.environ, GCM_INTERACTIVE="never"))
    tok = dict(l.split("=", 1) for l in r.stdout.splitlines() if "=" in l).get("password")
    if not tok:
        raise SystemExit("명령줄 git 에 GitHub 로그인이 없습니다: "
                         "git credential-manager github login --username <아이디> --browser")
    return tok


def gh(method, url, token, data=None, ctype="application/json"):
    import urllib.error
    import urllib.request
    h = {"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "yt_download-release"}
    if data is not None:
        h["Content-Type"] = ctype
    req = urllib.request.Request(url, method=method, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET":
            return None
        raise SystemExit("GitHub 요청 실패 (%s %s): %s" % (method, url, e.read().decode("utf-8", "replace")[:300]))


def publish(args):
    dry = "--dry-run" in args
    ver = app_env.version()
    tag = "v" + ver
    cfg = app_update.config()
    if not cfg:
        raise SystemExit("update_config.json 에 repo 가 없습니다.")
    repo = cfg["repo"]
    zpath = os.path.join(HERE, "dist", "YTDownloader-%s.zip" % ver)
    if not os.path.isfile(zpath):
        raise SystemExit("zip 이 없습니다. 먼저 py -3.13 release.py 를 실행하세요: " + zpath)

    # 올린 코드와 zip 이 같은 상태인지: 커밋 안 한 변경 없음 + push 완료
    if git("status", "--porcelain"):
        raise SystemExit("커밋하지 않은 변경이 있습니다. commit + push 뒤에 다시 실행하세요.")
    git("fetch", "-q", "origin", cfg["branch"])
    head = git("rev-parse", "HEAD")
    if head != git("rev-parse", "origin/" + cfg["branch"]):
        raise SystemExit("아직 push 하지 않았습니다. push 뒤에 다시 실행하세요.")
    if json.loads(git("show", "HEAD:version.json"))["version"] != ver:
        raise SystemExit("커밋된 version.json 이 %s 가 아닙니다." % ver)
    with open(PUBKEY_PATH, "rb") as f:
        signed = app_update.verify_manifest(git_bytes("show", "HEAD:" + app_update.MANIFEST_NAME), f.read())
    if signed["version"] != ver:
        raise SystemExit("커밋된 서명 목록의 버전(%s)이 %s 가 아닙니다. release.py 를 다시 실행하세요." % (signed["version"], ver))

    if "--notes" in args:
        with open(args[args.index("--notes") + 1], encoding="utf-8") as f:
            changes = f.read().strip()
    else:
        tags = [t for t in git("tag", "--list", "v*", "--sort=-v:refname").splitlines() if t != tag]
        rng = [tags[0] + "..HEAD"] if tags else ["HEAD"]
        subjects = [l for l in git("log", "--format=%s", *rng).splitlines() if l]
        changes = "\n".join("- " + l for l in subjects) or "- (변경 내용 없음)"
    body = INSTALL_NOTES.format(v=ver, repo=repo, changes=changes)

    print("릴리스 %s (커밋 %s, 저장소 %s)" % (tag, head[:7], repo))
    print("zip:", zpath, os.path.getsize(zpath), "bytes")
    print("----- 설명 -----\n" + body + "----------------")
    if dry:
        print("(--dry-run: 올리지 않음)")
        return
    token = github_token()
    api = "https://api.github.com/repos/" + repo
    if gh("GET", api + "/releases/tags/" + tag, token):
        raise SystemExit("%s 릴리스가 이미 있습니다." % tag)
    rel = gh("POST", api + "/releases", token, json.dumps({
        "tag_name": tag, "target_commitish": head, "name": tag, "body": body,
        "draft": False, "prerelease": False, "make_latest": "true"}).encode())
    up = rel["upload_url"].split("{")[0] + "?name=" + os.path.basename(zpath)
    with open(zpath, "rb") as f:
        asset = gh("POST", up, token, f.read(), "application/zip")
    git("fetch", "-q", "--tags", "origin")
    print("릴리스 페이지:", rel["html_url"])
    print("zip:", asset["browser_download_url"], asset["size"], "bytes")


if __name__ == "__main__":
    if "--init-key" in sys.argv:
        init_key()
    elif "--publish" in sys.argv:
        publish(sys.argv[1:])
    else:
        main()
