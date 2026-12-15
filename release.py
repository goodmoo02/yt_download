"""배포 준비 (개발 폴더에서만 씀)

  py -3.13 release.py 1.4.0    버전을 1.4.0 으로 올리고 점검한 뒤 dist\\YTDownloader-1.4.0.zip 을 만든다
  py -3.13 release.py          지금 버전 그대로 점검 + zip 만들기

하는 일
  - version.json 과 extension/manifest.json 의 버전을 같게 맞춘다 (다르면 확장 프로그램 자동 다시 로드가 꼬임)
  - 모든 .py 문법 검사, .js 문법 검사(node 가 있으면)
  - 배포 zip (처음 설치용: 압축을 풀고 install.bat 실행) 만들기

그다음 저장소에 commit + push 하면, 설치한 사람들은 6시간 안에 자동으로 새 버전을 받는다.
(버전을 올리지 않은 push 는 자동 업데이트되지 않는다)
"""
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

    os.makedirs(os.path.join(HERE, "dist"), exist_ok=True)
    out = os.path.join(HERE, "dist", "YTDownloader-%s.zip" % ver)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in files:
            z.write(os.path.join(HERE, rel), "YTDownloader/" + rel)
    print("\nv%s 준비 완료: %d개 파일" % (ver, len(files)))
    print("처음 설치용 zip:", out)
    print("다음: 저장소에 commit + push → 설치한 사람들은 자동 업데이트")


if __name__ == "__main__":
    main()
