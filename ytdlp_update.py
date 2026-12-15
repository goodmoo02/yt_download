"""yt-dlp 자동 업데이트.

yt_dlp를 import하기 *전에* 불러야 한다 (이미 불러온 뒤 파일을 바꾸면 옛 코드와 새 코드가 섞일 수 있음).
하루에 한 번만 pip로 확인하고, 결과는 update_state.json에 남긴다.
"""
import json
import os
import subprocess
import sys
import time
from importlib import metadata

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "update_state.json")
INTERVAL = 20 * 3600  # 마지막 확인 후 이 시간이 지나면 다시 확인


def installed_version():
    try:
        return metadata.version("yt-dlp")
    except metadata.PackageNotFoundError:
        return None


def _state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _python_exe():
    """pythonw.exe로 실행 중이어도 pip는 python.exe로 (출력/종료 코드를 받기 위해)"""
    exe = sys.executable
    d, name = os.path.split(exe)
    if name.lower() == "pythonw.exe" and os.path.isfile(os.path.join(d, "python.exe")):
        return os.path.join(d, "python.exe")
    return exe


def due():
    return time.time() - _state().get("checked", 0) >= INTERVAL


def update(log=print, force=False):
    """필요하면 yt-dlp를 최신으로. (이전 버전, 현재 버전) 반환. 실패해도 예외를 내지 않는다"""
    old = installed_version()
    if not force and not due():
        return old, old
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run([_python_exe(), "-m", "pip", "install", "-U", "--disable-pip-version-check",
                            "yt-dlp[default]"], capture_output=True, text=True, timeout=300,
                           creationflags=flags)
        ok = r.returncode == 0
        err = (r.stderr or "").strip().splitlines()[-1:] if not ok else []
    except (OSError, subprocess.SubprocessError) as e:
        ok, err = False, [str(e)]
    # 패키지 메타데이터 캐시를 피하려고 다시 읽는다
    new = installed_version()
    if ok:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            json.dump({"checked": time.time(), "version": new}, f)
        if new != old:
            log("yt-dlp 업데이트: %s → %s" % (old, new))
    else:
        log("yt-dlp 업데이트 확인 실패 (지금 버전 %s로 계속): %s" % (old, " ".join(err)))
    return old, new


if __name__ == "__main__":
    update(force="--force" in sys.argv)
    print("yt-dlp", installed_version())
