"""나이 제한(19세) 영상용 브라우저 쿠키 도우미

- Firefox가 이 PC에 있는지 (쿠키 파일이 있는 프로필)
- 고른 브라우저 쿠키로 유튜브에 실제 로그인되어 있는지 확인
- Firefox로 유튜브(구글) 로그인 페이지 열기

yt_downloader.py(GUI/명령줄)와 ytdl_host.py(확장 프로그램)가 같이 쓴다.
yt_dlp는 로그인 확인할 때만 불러온다.
"""
import os
import re
import subprocess

LOGIN_URL = "https://accounts.google.com/ServiceLogin?service=youtube&continue=https%3A%2F%2Fwww.youtube.com%2F"
FIREFOX_DOWNLOAD = "https://www.mozilla.org/ko/firefox/new/"
FIREFOX_MISSING = ("Firefox가 설치되어 있지 않습니다. 19세 영상을 받으려면 Firefox를 설치하고 "
                   "성인 인증된 구글 계정으로 유튜브에 로그인하세요.")
FIREFOX_NO_PROFILE = ("Firefox를 아직 한 번도 실행하지 않았습니다. Firefox를 열고 성인 인증된 구글 계정으로 "
                      "유튜브에 로그인하세요.")


def firefox_missing_msg():
    """Firefox 쿠키를 쓸 수 없을 때 안내 (설치 안 됨 / 설치는 됐지만 프로필 없음)"""
    return FIREFOX_NO_PROFILE if firefox_exe() else FIREFOX_MISSING


# 유튜브에 로그인되어 있으면 생기는 쿠키
LOGIN_COOKIES = {"LOGIN_INFO", "SAPISID", "__Secure-3PSID", "__Secure-1PSID", "SID"}


def firefox_profile_dirs():
    dirs = [os.path.expandvars(r"%APPDATA%\Mozilla\Firefox\Profiles")]
    pk = os.path.expandvars(r"%LOCALAPPDATA%\Packages")  # Microsoft Store 판
    try:
        for e in os.scandir(pk):
            if e.name.startswith("Mozilla.Firefox_"):
                dirs.append(os.path.join(e.path, r"LocalCache\Roaming\Mozilla\Firefox\Profiles"))
    except OSError:
        pass
    return [d for d in dirs if os.path.isdir(d)]


def firefox_has_profile():
    """쿠키 파일(cookies.sqlite)이 있는 Firefox 프로필이 하나라도 있으면 True"""
    for d in firefox_profile_dirs():
        try:
            if any(os.path.isfile(os.path.join(e.path, "cookies.sqlite")) for e in os.scandir(d) if e.is_dir()):
                return True
        except OSError:
            pass
    return False


def default_cookie_mode():
    """설정이 아직 없을 때: Firefox가 있으면 firefox, 없으면 사용 안 함"""
    return "firefox" if firefox_has_profile() else "none"


def firefox_exe():
    try:
        import winreg
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                p = winreg.QueryValue(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\firefox.exe")
                if p and os.path.isfile(p.strip('"')):
                    return p.strip('"')
            except OSError:
                pass
    except ImportError:
        pass
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.expandvars(r"%LOCALAPPDATA%")):
        p = os.path.join(base or "", "Mozilla Firefox", "firefox.exe")
        if base and os.path.isfile(p):
            return p
    return None


def open_firefox_login():
    """Firefox로 유튜브 로그인 페이지를 연다. Firefox가 없으면 ValueError"""
    exe = firefox_exe()
    if not exe:
        raise ValueError(FIREFOX_MISSING)
    subprocess.Popen([exe, LOGIN_URL], close_fds=True)
    return exe


class _Quiet:
    def debug(self, *a, **k): pass
    def info(self, *a, **k): pass
    def warning(self, *a, **k): pass
    def error(self, *a, **k): pass


def check_login(mode="firefox", cookie_file=""):
    """쿠키로 유튜브에 로그인되어 있는지 확인 -> {"state": ..., "msg": ...}

    state: "off"(쿠키 안 씀) / "no_browser"(브라우저·파일 없음) / "no_login"(로그인 안 됨)
           / "expired"(쿠키는 있으나 로그아웃 상태) / "ok" / "error"
    """
    if mode in ("", "none"):
        return {"state": "off", "msg": "쿠키를 쓰지 않습니다. 19세 영상은 받을 수 없습니다."}
    if mode == "firefox" and not firefox_has_profile():
        if firefox_exe():
            return {"state": "no_login", "msg": FIREFOX_NO_PROFILE}
        return {"state": "no_browser", "msg": FIREFOX_MISSING}
    import yt_dlp
    from yt_dlp.cookies import extract_cookies_from_browser
    from yt_dlp.cookies import YoutubeDLCookieJar

    # 1) 쿠키에 유튜브 로그인 쿠키가 있는지
    try:
        if mode == "file":
            if not os.path.isfile(cookie_file or ""):
                return {"state": "no_browser", "msg": "cookies.txt 파일이 없습니다: %s" % cookie_file}
            jar = YoutubeDLCookieJar(cookie_file)
            jar.load(ignore_discard=True, ignore_expires=True)
        else:
            jar = extract_cookies_from_browser(mode, logger=_Quiet())
    except FileNotFoundError:
        return {"state": "no_browser", "msg": "%s 쿠키를 찾지 못했습니다. 설치되어 있는지 확인하세요." % mode}
    except Exception as e:
        low = str(e).lower()
        if "decrypt" in low or "dpapi" in low or "app-bound" in low:
            hint = " 이 브라우저 쿠키는 암호화 때문에 읽을 수 없습니다. Firefox를 쓰세요."
        elif "could not copy" in low:
            hint = " 이 브라우저가 켜져 있으면 쿠키를 읽을 수 없습니다. 브라우저를 완전히 닫거나 Firefox를 쓰세요."
        else:
            hint = ""
        return {"state": "error", "msg": "쿠키를 읽지 못했습니다: %s%s" % (str(e).splitlines()[0], hint)}
    names = {c.name for c in jar if "youtube.com" in (c.domain or "")}
    who = "Firefox" if mode == "firefox" else mode
    if not names & LOGIN_COOKIES:
        return {"state": "no_login", "msg": "%s에서 유튜브에 로그인되어 있지 않습니다. "
                                            "성인 인증된 구글 계정으로 로그인하세요." % who}

    # 2) 그 쿠키로 유튜브를 열었을 때 실제로 로그인 상태인지 (오래된 쿠키는 로그아웃 상태)
    opts = {"quiet": True, "no_warnings": True, "logger": _Quiet()}
    if mode == "file":
        opts["cookiefile"] = cookie_file
    else:
        opts["cookiesfrombrowser"] = (mode,)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            html = ydl.urlopen("https://www.youtube.com/?hl=ko&gl=KR").read().decode("utf-8", "replace")
    except Exception as e:
        return {"state": "error", "msg": "유튜브에 접속하지 못했습니다: %s" % str(e).splitlines()[0]}
    m = re.search(r'"LOGGED_IN"\s*:\s*(true|false)', html)
    if m and m.group(1) == "false":
        return {"state": "expired", "msg": "%s 쿠키가 만료되어 유튜브에서 로그아웃 상태입니다. "
                                           "%s에서 유튜브에 다시 로그인하세요." % (who, who)}
    return {"state": "ok", "msg": "%s에서 유튜브에 로그인되어 있습니다. 19세 영상은 이 계정이 "
                                  "성인 인증된 경우에 받을 수 있습니다." % who}
