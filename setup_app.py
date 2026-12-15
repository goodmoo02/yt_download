"""YT 다운로더 설치 (install.bat 이 파이썬을 준비한 뒤 실행)

1. 프로그램 파일을 %LOCALAPPDATA%\\YTDownloader 로 복사 (개발 폴더면 그 자리에 설치)
2. yt-dlp, deno 설치/업데이트 (pip)
3. ffmpeg 가 없으면 받아서 bin\\ 에 넣기
4. 브라우저(Brave/Chrome/Edge)에 다운로더 등록
5. run.bat(GUI 실행) 만들기
6. 확장 프로그램 설치 안내 (폴더 열기 + 경로 복사 + 확장 페이지 열기)

다시 실행해도 된다 (덮어쓰기 설치 / 고치기). 설정과 DB는 그대로 남는다.
"""
import io
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile

SRC = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SRC)
import app_env  # noqa: E402
import app_update  # noqa: E402

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def step(n, text):
    print("\n[%d/6] %s" % (n, text))


def python_exe(gui=False):
    d = os.path.dirname(sys.executable)
    for name in (("pythonw.exe",) if gui else ()) + ("python.exe",):
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return sys.executable


def pip_install():
    py = python_exe()
    if subprocess.run([py, "-m", "pip", "--version"], capture_output=True).returncode != 0:
        subprocess.run([py, "-m", "ensurepip", "--upgrade"], check=True)
    r = subprocess.run([py, "-m", "pip", "install", "-U", "--disable-pip-version-check",
                        "yt-dlp[default]", "deno", "pycryptodomex"])  # pycryptodomex: 업데이트 서명 확인
    if r.returncode != 0:
        raise SystemExit("pip 설치에 실패했습니다. 인터넷 연결을 확인하고 install.bat 을 다시 실행하세요.")


def download(url, label):
    req = urllib.request.Request(url, headers={"User-Agent": "YTDownloader-setup"})
    with urllib.request.urlopen(req, timeout=60) as r:
        total = int(r.headers.get("Content-Length") or 0)
        buf = io.BytesIO()
        last = -1
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            buf.write(chunk)
            if total:
                pct = buf.tell() * 100 // total
                if pct // 5 != last // 5:
                    print("\r  %s 받는 중… %d%% (%d / %d MB)" % (label, pct, buf.tell() >> 20, total >> 20),
                          end="", flush=True)
                    last = pct
    print()
    return buf.getvalue()


def ensure_ffmpeg(target):
    bin_dir = os.path.join(target, "bin")
    if all(os.path.isfile(os.path.join(bin_dir, n)) for n in ("ffmpeg.exe", "ffprobe.exe")):
        print("  bin 폴더에 ffmpeg 가 있습니다.")
        return
    if shutil.which("ffmpeg") and shutil.which("ffprobe"):
        print("  이미 설치된 ffmpeg 를 씁니다:", shutil.which("ffmpeg"))
        return
    data = download(FFMPEG_URL, "ffmpeg")
    z = zipfile.ZipFile(io.BytesIO(data))
    os.makedirs(bin_dir, exist_ok=True)
    got = 0
    for n in z.namelist():
        base = n.rsplit("/", 1)[-1].lower()
        if n.lower().endswith("/bin/" + base) and base in ("ffmpeg.exe", "ffprobe.exe"):
            with open(os.path.join(bin_dir, base), "wb") as f:
                f.write(z.read(n))
            got += 1
    if got != 2:
        raise SystemExit("ffmpeg 압축 파일에서 ffmpeg.exe / ffprobe.exe 를 찾지 못했습니다.")
    print("  ffmpeg 설치:", bin_dir)


def write_run_bat(target):
    with open(os.path.join(target, "run.bat"), "w", encoding="mbcs") as f:
        f.write('@echo off\r\nstart "" "%s" "%%~dp0yt_downloader.py"\r\n' % python_exe(gui=True))


def guide_extension(target):
    ext = os.path.join(target, "extension")
    try:
        subprocess.run("clip", input=ext.encode("utf-16-le"), check=False)  # 경로를 클립보드에
        copied = True
    except OSError:
        copied = False
    print("""
=====================================================================
 마지막으로 브라우저에 확장 프로그램을 한 번만 추가하세요.

  1) 브라우저 주소창에  brave://extensions  (크롬은 chrome://extensions,
     엣지는 edge://extensions) 를 입력해 확장 프로그램 페이지를 엽니다.
  2) 오른쪽 위 '개발자 모드'를 켭니다.
  3) '압축해제된 확장 프로그램 로드'(Load unpacked)를 누르고 아래 폴더를 고릅니다.
       %s%s
  4) 브라우저를 완전히 껐다가 다시 켭니다.

 이후 업데이트는 자동입니다. (이 창의 안내는 사용법.txt 에도 있습니다)
=====================================================================""" % (ext, "\n     (경로가 클립보드에 복사되어 있습니다)" if copied else ""))
    try:
        os.startfile(ext)
    except OSError:
        pass


def main():
    print("YT 다운로더 v%s 설치" % app_env.version())
    print("파이썬:", sys.executable, sys.version.split()[0])
    if sys.version_info < (3, 10):
        raise SystemExit("파이썬 3.10 이상이 필요합니다.")

    step(1, "프로그램 파일 복사")
    if app_env.is_dev(SRC):
        target = SRC
        print("  개발 폴더이므로 이 자리에 설치합니다:", target)
    else:
        target = app_env.INSTALL_DIR
        if os.path.normcase(os.path.abspath(SRC)) != os.path.normcase(os.path.abspath(target)):
            n = app_update.copy_tree(SRC, target)
            print("  %d개 파일 →" % n, target)
        else:
            print("  이미 설치 폴더에서 실행 중입니다:", target)

    step(2, "yt-dlp / deno 설치")
    pip_install()

    step(3, "ffmpeg 확인")
    ensure_ffmpeg(target)

    step(4, "브라우저에 다운로더 등록")
    r = subprocess.run([python_exe(), os.path.join(target, "install_host.py")])
    if r.returncode != 0:
        raise SystemExit("브라우저 등록에 실패했습니다.")

    step(5, "실행 파일(run.bat) 만들기")
    write_run_bat(target)
    print("  GUI 실행:", os.path.join(target, "run.bat"))

    step(6, "확장 프로그램")
    guide_extension(target)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as e:
        if e.code not in (None, 0):
            print("\n오류:", e.code)
            sys.exit(1)
    except Exception as e:
        print("\n오류:", e)
        sys.exit(1)
