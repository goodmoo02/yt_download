"""앱 공통: 설치 폴더, 프로그램 버전, PATH

- version.json 의 "version" 이 프로그램 버전이다 (extension/manifest.json 의 version 과 같아야 함 → release.py가 맞춰 줌)
- 개발 폴더(.git 또는 .dev 파일이 있는 폴더)에서는 자동 업데이트와 설치 폴더 복사를 하지 않는다
- bin\\(ffmpeg) 와 파이썬 Scripts\\(deno) 를 PATH 앞에 넣어, 브라우저가 실행한 다운로더도 찾을 수 있게 한다
"""
import json
import os
import re
import sys
import sysconfig

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION_PATH = os.path.join(HERE, "version.json")
BIN = os.path.join(HERE, "bin")
INSTALL_DIR = os.path.normpath(os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "YTDownloader"))


def version():
    try:
        with open(VERSION_PATH, encoding="utf-8") as f:
            return str(json.load(f)["version"])
    except (OSError, ValueError, KeyError):
        return "0"


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v))[:3]) or (0,)


def is_dev(folder=HERE):
    return any(os.path.exists(os.path.join(folder, n)) for n in (".git", ".dev"))


def setup_path():
    dirs = [BIN, os.path.join(os.path.dirname(sys.executable), "Scripts")]
    try:
        dirs.append(sysconfig.get_path("scripts", "%s_user" % os.name))
    except (KeyError, ValueError):
        pass
    cur = os.environ.get("PATH", "")
    have = {p.rstrip("\\/").lower() for p in cur.split(os.pathsep)}
    add = [d for d in dirs if d and os.path.isdir(d) and d.rstrip("\\/").lower() not in have]
    if add:
        os.environ["PATH"] = os.pathsep.join(add + [cur])
