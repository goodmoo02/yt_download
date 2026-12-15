"""확장 프로그램이 다운로더(ytdl_host.py)를 실행할 수 있게 브라우저에 등록한다.

  python install_host.py              등록 (Brave, Chrome, Edge)  ← 보통은 install.bat 이 대신 실행
  python install_host.py --uninstall  해제                         ← uninstall.bat 과 같음

하는 일: ytdl_host.bat / ytdl_host.json을 이 폴더에 만들고,
HKCU\\Software\\<브라우저>\\NativeMessagingHosts\\com.ytdl.host 레지스트리 값에 json 경로를 적는다.
(현재 사용자 영역만 바꾸며 관리자 권한이 필요 없다)
"""
import json
import os
import sys
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
NAME = "com.ytdl.host"
EXTENSION_ID = "gfgicomfkiampjigcjmkfkdmfomillki"  # extension/manifest.json의 key로 고정된 ID
BROWSER_KEYS = {
    "Brave": r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts",
    "Chrome": r"Software\Google\Chrome\NativeMessagingHosts",
    "Edge": r"Software\Microsoft\Edge\NativeMessagingHosts",
}
BAT = os.path.join(HERE, "ytdl_host.bat")
MANIFEST = os.path.join(HERE, "ytdl_host.json")


def install():
    # 브라우저가 실행할 bat: 지금 이 파이썬(python.exe)의 전체 경로를 써서 PATH와 상관없이 실행되게
    exe = sys.executable
    d, n = os.path.split(exe)
    if n.lower() == "pythonw.exe":
        exe = os.path.join(d, "python.exe")
    with open(BAT, "w", encoding="mbcs") as f:
        f.write('@echo off\r\n"%s" -u "%%~dp0ytdl_host.py" %%*\r\n' % exe)
    with open(MANIFEST, "w", encoding="utf-8") as f:
        json.dump({
            "name": NAME,
            "description": "YT 다운로더 (중복 방지)",
            "path": BAT,
            "type": "stdio",
            "allowed_origins": ["chrome-extension://%s/" % EXTENSION_ID],
        }, f, ensure_ascii=False, indent=1)
    for browser, base in BROWSER_KEYS.items():
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, base + "\\" + NAME) as k:
            winreg.SetValueEx(k, "", 0, winreg.REG_SZ, MANIFEST)
        print("등록:", browser)
    print("\n완료. 확장 프로그램 폴더:", os.path.join(HERE, "extension"))
    print("확장 프로그램 ID:", EXTENSION_ID)


def uninstall():
    for browser, base in BROWSER_KEYS.items():
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, base + "\\" + NAME)
            print("해제:", browser)
        except FileNotFoundError:
            pass
    for p in (BAT, MANIFEST):
        if os.path.exists(p):
            os.remove(p)
    print("완료.")


if __name__ == "__main__":
    uninstall() if "--uninstall" in sys.argv else install()
