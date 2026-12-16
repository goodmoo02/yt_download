"""
유튜브 다운로더 (중복 방지)

입력 가능한 형태
  - 영상:      https://www.youtube.com/watch?v=XXXXXXXXXXX, https://youtu.be/XXXXXXXXXXX, /shorts/XXXXXXXXXXX
  - 재생목록:  https://www.youtube.com/playlist?list=PL...
  - 채널:      @닉네임, 닉네임(@ 없이), UC로 시작하는 채널 ID, https://www.youtube.com/@닉네임, /channel/UC...

저장 위치
  - 영상      -> <저장폴더>/<영상 주인 채널의 @닉네임에서 닉네임>/  (핸들 없는 채널은 채널명)
  - 채널      -> <저장폴더>/<채널의 @닉네임에서 닉네임>/
  - 재생목록  -> <저장폴더>/<재생목록 제목>/

중복 판단 (제목은 사용하지 않음)
  1) 유튜브 영상 ID(11자리) - 유튜브 안에서 영상마다 고유하므로, 다운로드 *전에* 이 값으로 걸러낸다.
     어느 폴더에 받았든 하나의 DB(downloads.db)에서 전역으로 확인한다.
  2) 파일 SHA-256 해시 - 다운로드 *후* 파일 내용이 완전히 같은 파일이 이미 있으면 새 파일을 지운다.

사용법
  python yt_downloader.py                 # GUI 실행
  python yt_downloader.py <입력> [<입력> ...] [-o 저장폴더] [--shorts] [--streams]
  python yt_downloader.py --scan          # 파일명에 [영상ID]가 있는 기존 파일을 확인 후 DB 등록 (매칭의 채널 없는 모드)

DB 보기/수정 (GUI는 'DB 보기/수정' 버튼)
  python yt_downloader.py --db-list [검색어]
  python yt_downloader.py --db-delete <ID> [<ID> ...]   # 기록 삭제 -> 다시 받을 수 있게 됨
  python yt_downloader.py --db-add <ID> [<ID> ...]      # 받지 않을 영상으로 등록
  python yt_downloader.py --db-set <ID> <열> <값>        # 값 수정 (title, channel, filepath ...)
  python yt_downloader.py --db-clean                    # 옮긴 파일의 경로를 다시 찾고, 그래도 파일이 없는 기록 삭제
  (옮긴 파일의 경로 다시 찾기는 다운로드할 때마다 자동으로 먼저 실행됨)

기존 파일 매칭 (GUI는 '기존 파일 매칭' 버튼)
  python yt_downloader.py --match @채널 [--folder 폴더]  # 결과를 보여주고 y 입력 시 확정된 것만 등록
"""
import argparse
import hashlib
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit

import app_env
app_env.setup_path()  # bin\ffmpeg, 파이썬 Scripts\deno
import cookie_tools

if __name__ == "__main__":
    # 설치본이면 프로그램 자동 업데이트 (6시간마다). 업데이트되면 새 코드로 다시 실행
    try:
        import app_update
        if app_update.update():
            import subprocess
            subprocess.Popen([sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
            sys.exit(0)
    except Exception as _e:
        print("프로그램 자동 업데이트 건너뜀:", _e)
    # 직접 실행할 때 하루 한 번 yt-dlp 자동 업데이트 (yt_dlp를 불러오기 전에 해야 함)
    try:
        import ytdlp_update
        ytdlp_update.update()
    except Exception as _e:
        print("yt-dlp 자동 업데이트 건너뜀:", _e)

try:
    import yt_dlp
except ImportError:
    sys.exit('yt-dlp가 필요합니다:  python -m pip install -U "yt-dlp[default]" deno')

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
PLAYLIST_ID_RE = re.compile(r"^(PL|UU|OL|FL|RD|LL)[A-Za-z0-9_-]{16,}$")
HANDLE_RE = re.compile(r"^[\w.\-·]{3,30}$")  # 유튜브 핸들: 3~30자, 한글 등 포함
# 파일명의 [영상ID]: 유튜브 11자 또는 X(트위터) "x_숫자"
FILE_ID_RE = re.compile(r"\[([A-Za-z0-9_-]{11}|x_\d+|w_[0-9a-f]{16})\]\.[^.]+$")
X_ID_RE = re.compile(r"^x_\d+$")
# 일반 웹페이지 영상: w_ + 영상 파일 주소(또는 사이트별 영상 ID)의 SHA-256 앞 16자리
W_ID_RE = re.compile(r"^w_[0-9a-f]{16}$")
DIRECT_MEDIA_RE = re.compile(r"\.(mp4|m4v|webm|mov|mkv|flv|m3u8|mpd)$", re.I)
X_POST_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com/(?:i/web|([^/?#]+))/status(?:es)?/(\d+)",
                       re.I)
X_HOST_RE = re.compile(r"^https?://(?:www\.|mobile\.)?(?:x|twitter)\.com(?:/|$)", re.I)


def valid_id(vid):
    """DB에 쓸 수 있는 영상 ID: 유튜브 11자, X의 x_숫자, 웹페이지 영상의 w_16자리"""
    return bool(VIDEO_ID_RE.match(vid or "") or X_ID_RE.match(vid or "") or W_ID_RE.match(vid or ""))


def web_video_id(url):
    """웹페이지 영상 파일 주소 -> DB 키 (제목은 쓰지 않음). 확장 프로그램(popup.js)도 같은 계산을 한다.
    영상 파일 주소(.mp4 등)는 ?뒤(접속 토큰 등)를 빼고, 그 밖의 주소는 ?뒤까지 포함한다"""
    from urllib.parse import urlsplit
    u = urlsplit(url.strip())
    q = u.query if u.query and not DIRECT_MEDIA_RE.search(u.path) else ""
    key = u.netloc.lower() + (u.path or "/") + ("?" + q if q else "")
    return "w_" + hashlib.sha256(("url:" + key).encode("utf-8")).hexdigest()[:16]


YT_URL_RE = re.compile(r"^https?://(?:[\w-]+\.)?(?:youtube\.com|youtu\.be)/", re.I)


def page_headers(referer):
    """웹페이지 영상 요청 헤더: 플레이어 페이지를 Referer/Origin 으로 (브라우저가 보내는 것과 같게)"""
    from urllib.parse import urlsplit
    u = urlsplit(referer)
    return {"Referer": referer, "Origin": "%s://%s" % (u.scheme, u.netloc)}


def retry_media_error(exc):
    """같은 영상의 대체 형식에만 재시도. 인증·접근 제한, 로컬 파일 오류는 중단."""
    msg = str(exc).lower()
    if re.search(r"\b(?:401|403|410|429|drm|forbidden|unauthorized|protected|encrypted|login)\b|sign in|cookie|permission denied|no space|암호화|권한|인증", msg):
        return False
    status = getattr(exc, "status", None) or getattr(exc, "code", None)
    if isinstance(status, int) and 400 <= status <= 599:
        return status in (404, 408, 500, 502, 503, 504)
    return isinstance(exc, (TimeoutError, ConnectionResetError, ConnectionAbortedError)) or bool(re.search(
        r"10054|timed? ?out|connection (?:reset|aborted)|http (?:error )?(?:404|408|500|502|503|504)\b|"
        r"unsupported url|requested format is not available|no video formats|invalid (?:m3u8|manifest)|"
        r"unable to (?:extract|parse) (?:m3u8|mpd|manifest)", msg))


def site_video_id(extractor, vid):
    """yt-dlp 사이트별 추출기의 영상 ID -> DB 키"""
    return "w_" + hashlib.sha256(("ie:%s:%s" % (extractor.lower(), vid)).encode("utf-8")).hexdigest()[:16]


def safe_file_part(text, limit=120):
    """파일 이름에 그대로 넣을 글자 (윈도우 금지 문자 제거, yt-dlp 템플릿용 % 이스케이프)"""
    t = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text or "").strip().rstrip(". ")
    t = re.sub(r"\s+", " ", t)[:limit].rstrip(". ")
    return t.replace("%", "%%")
MEDIA_EXTS = {".mp4", ".mkv", ".webm", ".m4a", ".mp3", ".mov", ".flv"}
PARTIAL_DIR = ".partial"  # 저장 폴더 안: 받다 만 웹페이지 영상 (이어 받기용). 파일 찾기에서는 제외


# ---------------------------------------------------------------- 입력 해석

def parse_input(text):
    """입력 문자열 -> (종류, yt-dlp에 넘길 URL).  종류: video / playlist / channel
    / video_or_channel (11자 단어: 영상 ID 또는 닉네임. 이때 두 번째 값은 입력 그대로)"""
    s = text.strip()
    if not s:
        raise ValueError("빈 입력")

    if s.startswith("@"):
        return "channel", "https://www.youtube.com/" + s
    if CHANNEL_ID_RE.match(s):
        return "channel", "https://www.youtube.com/channel/" + s
    if PLAYLIST_ID_RE.match(s):
        return "playlist", "https://www.youtube.com/playlist?list=" + s

    is_url = "/" in s or s.lower().startswith(("http", "www.", "youtube.", "m.youtube.", "youtu.be"))
    if not is_url:
        # 주소가 아닌 단어는 '@닉네임'으로 본다
        if not HANDLE_RE.match(s):
            raise ValueError("닉네임으로 쓸 수 없는 입력: " + text)
        if VIDEO_ID_RE.match(s):
            # 11자 영문/숫자는 영상 ID일 수도 닉네임일 수도 있음 -> 처리하는 쪽에서 확인
            return "video_or_channel", s
        return "channel", "https://www.youtube.com/@" + s

    if not s.startswith("http"):
        s = "https://" + s

    # X(트위터) 게시물
    m = X_POST_RE.match(s)
    if m:
        return "x", "https://x.com/%s/status/%s" % (m.group(1) or "i/web", m.group(2))
    if X_HOST_RE.match(s):
        raise ValueError("X는 게시물 주소(x.com/계정/status/숫자)만 받을 수 있습니다: " + text)

    from urllib.parse import urlparse, parse_qs
    u = urlparse(s)
    q = parse_qs(u.query)
    path = u.path.rstrip("/")
    host = (u.hostname or "").lower()
    if host != "youtu.be" and host != "youtube.com" and not host.endswith(".youtube.com"):
        if "." not in host:
            raise ValueError("알 수 없는 주소 형식: " + text)
        return "page", s  # 그 밖의 사이트: 페이지 안의 영상 (yt-dlp 가 찾음)

    if "youtu.be" in u.netloc:
        return "video", "https://www.youtube.com/watch?v=" + path.lstrip("/")
    # watch?v=...&list=... 은 영상 하나로 취급 (재생목록 전체는 playlist?list= 주소를 넣을 것)
    if "v" in q:
        return "video", "https://www.youtube.com/watch?v=" + q["v"][0]
    m = re.match(r"^/(shorts|live|embed)/([A-Za-z0-9_-]{11})", path)
    if m:
        return "video", "https://www.youtube.com/watch?v=" + m.group(2)
    if "list" in q:
        return "playlist", "https://www.youtube.com/playlist?list=" + q["list"][0]
    m = re.match(r"^/(@[^/]+|channel/UC[A-Za-z0-9_-]{22}|c/[^/]+|user/[^/]+)", path)
    if m:
        return "channel", "https://www.youtube.com/" + m.group(1)
    raise ValueError("알 수 없는 주소 형식: " + text)


def handle_folder(info):
    """채널 폴더명: '@닉네임'의 닉네임. 핸들이 없는 옛 채널은 채널명으로"""
    from urllib.parse import unquote
    uid = unquote(info.get("uploader_id") or "")
    if uid.startswith("@") and len(uid) > 1:
        return uid[1:]
    return info.get("channel") or info.get("uploader") or "Unknown"


def safe_folder_name(name):
    """윈도우에서 폴더명으로 쓸 수 없는 문자 제거"""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip().rstrip(". ")
    if name.upper() in {"CON", "PRN", "AUX", "NUL"} or re.match(r"^(COM|LPT)\d$", name.upper()):
        name = "_" + name
    return name[:150] or "Unknown"


# ---------------------------------------------------------------- 중복 DB

class Archive:
    """영상 ID와 파일 해시를 저장하는 SQLite DB"""

    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("""CREATE TABLE IF NOT EXISTS videos(
            video_id TEXT PRIMARY KEY,
            sha256   TEXT,
            title    TEXT,
            channel  TEXT,
            filepath TEXT,
            added_at TEXT)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_sha ON videos(sha256)")
        # '성인 인증 영상만' 옵션용: 확인한 영상의 나이 제한 값 (다음에 같은 영상을 다시 조회하지 않도록)
        self.db.execute("CREATE TABLE IF NOT EXISTS age_check(video_id TEXT PRIMARY KEY, age_limit INTEGER)")
        # 기존 파일 매칭용: 유튜브 영상 장면 지문 (다시 매칭할 때 유튜브에서 또 받지 않도록)
        self.db.execute("CREATE TABLE IF NOT EXISTS fingerprints(video_id TEXT PRIMARY KEY, data TEXT)")
        # 다운로드한 채널 목록 (채널 선택 다운로드용)
        self.db.execute("""CREATE TABLE IF NOT EXISTS channels(
            url TEXT PRIMARY KEY, folder TEXT, name TEXT, last_at TEXT)""")
        # 파일 해시 캐시: 경로·크기·수정 시각이 같으면 다시 계산하지 않는다 (경로 다시 찾기 속도)
        self.db.execute("""CREATE TABLE IF NOT EXISTS file_hashes(
            path TEXT PRIMARY KEY, size INTEGER, mtime REAL, sha256 TEXT)""")
        self.db.commit()

    def file_sha(self, path):
        """파일 SHA-256. 크기와 수정 시각이 그대로면 저장해 둔 값을 쓴다"""
        st = os.stat(path)
        key = os.path.normcase(os.path.normpath(path))
        with self.lock:
            row = self.db.execute("SELECT size, mtime, sha256 FROM file_hashes WHERE path=?", (key,)).fetchone()
        if row and row[0] == st.st_size and abs(row[1] - st.st_mtime) < 0.001:
            return row[2]
        sha = sha256_of(path)
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO file_hashes VALUES(?,?,?,?)", (key, st.st_size, st.st_mtime, sha))
            self.db.commit()
        return sha

    def prune_hash_cache(self, root, existing):
        """root 아래에서 지금 없는 파일의 해시 캐시 지우기"""
        keep = {os.path.normcase(os.path.normpath(f)) for f in existing}
        prefix = os.path.normcase(os.path.normpath(root)) + os.sep
        with self.lock:
            gone = [r[0] for r in self.db.execute("SELECT path FROM file_hashes") if r[0].startswith(prefix) and r[0] not in keep]
            self.db.executemany("DELETE FROM file_hashes WHERE path=?", [(g,) for g in gone])
            self.db.commit()

    def add_channel(self, url, folder, name):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO channels VALUES(?,?,?,?)",
                            (url, folder, name, datetime.now().isoformat(timespec="seconds")))
            self.db.commit()

    def channel_list(self):
        with self.lock:
            return self.db.execute("SELECT url, folder, name, last_at FROM channels ORDER BY last_at DESC").fetchall()

    def channel_names(self):
        """DB에 등록된 채널명과 영상 수 (많은 순)"""
        with self.lock:
            return self.db.execute(
                "SELECT channel, COUNT(*) FROM videos WHERE channel IS NOT NULL AND channel<>'' "
                "AND video_id NOT LIKE 'x\\_%' ESCAPE '\\' "
                "GROUP BY channel ORDER BY COUNT(*) DESC, channel").fetchall()

    def channel_url_cached(self, name):
        with self.lock:
            row = self.db.execute("SELECT url FROM channels WHERE name=? ORDER BY last_at DESC", (name,)).fetchone()
        return row[0] if row else None

    def channel_video_ids(self, name, limit=5):
        with self.lock:
            return [r[0] for r in self.db.execute(
                "SELECT video_id FROM videos WHERE channel=? AND video_id NOT LIKE 'x\\_%' ESCAPE '\\' "
                "ORDER BY added_at DESC LIMIT ?", (name, limit))]

    def get_fp(self, vid):
        import json
        with self.lock:
            row = self.db.execute("SELECT data FROM fingerprints WHERE video_id=?", (vid,)).fetchone()
        return [tuple(x) for x in json.loads(row[0])] if row else None

    def set_fp(self, vid, fp):
        import json
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO fingerprints VALUES(?,?)", (vid, json.dumps(fp)))
            self.db.commit()

    def get_age(self, vid):
        with self.lock:
            row = self.db.execute("SELECT age_limit FROM age_check WHERE video_id=?", (vid,)).fetchone()
        return row[0] if row else None

    def set_age(self, vid, age_limit):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO age_check VALUES(?,?)", (vid, int(age_limit or 0)))
            self.db.commit()

    def has_id(self, vid):
        with self.lock:
            return self.db.execute("SELECT 1 FROM videos WHERE video_id=?", (vid,)).fetchone() is not None

    def has_path(self, path):
        with self.lock:
            return self.db.execute("SELECT 1 FROM videos WHERE lower(filepath)=lower(?)",
                                   (os.path.normpath(path),)).fetchone() is not None

    def find_hash(self, sha):
        with self.lock:
            row = self.db.execute("SELECT video_id, filepath FROM videos WHERE sha256=?", (sha,)).fetchone()
        return row

    def add(self, vid, sha, title, channel, filepath):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO videos VALUES(?,?,?,?,?,?)",
                            (vid, sha, title, channel, filepath, datetime.now().isoformat(timespec="seconds")))
            self.db.commit()

    # ---- DB 보기/수정용
    COLUMNS = ("video_id", "sha256", "title", "channel", "filepath", "added_at")

    def rows(self, keyword=""):
        """keyword가 ID/제목/채널/경로 중 하나에 들어있는 행 목록 (최근 추가순)"""
        sql = "SELECT %s FROM videos" % ",".join(self.COLUMNS)
        args = ()
        if keyword:
            sql += " WHERE video_id LIKE ? OR title LIKE ? OR channel LIKE ? OR filepath LIKE ?"
            args = ("%" + keyword + "%",) * 4
        with self.lock:
            return self.db.execute(sql + " ORDER BY added_at DESC", args).fetchall()

    def update_field(self, vid, column, value):
        if column not in self.COLUMNS:
            raise ValueError("알 수 없는 열: " + column)
        if column == "video_id" and not valid_id(value):
            raise ValueError("영상 ID는 유튜브 11자리 또는 X의 x_숫자여야 합니다: " + value)
        with self.lock:
            self.db.execute("UPDATE videos SET %s=? WHERE video_id=?" % column, (value or None, vid))
            self.db.commit()

    def delete(self, vids):
        """기록 삭제 -> 해당 영상은 다음에 다시 다운로드된다 (파일은 지우지 않음)"""
        with self.lock:
            self.db.executemany("DELETE FROM videos WHERE video_id=?", [(v,) for v in vids])
            self.db.commit()

    def add_manual(self, vid, title="", channel=""):
        """받지 않을 영상 ID를 직접 등록 (이미 다른 곳에 있는 영상 등)"""
        if not valid_id(vid):
            raise ValueError("영상 ID는 유튜브 11자리 또는 X의 x_숫자여야 합니다: " + vid)
        if self.has_id(vid):
            raise ValueError("이미 등록된 ID: " + vid)
        self.add(vid, None, title or None, channel or None, None)

    def relink(self, root, log=print):
        """파일이 없어진 기록(폴더/파일 이름 변경 등)의 경로를 root 아래에서 다시 찾는다.
        1) 같은 파일명  2) 파일명에 같은 [영상ID]  3) 같은 SHA-256 순서로 찾고,
        해시가 저장된 기록은 해시가 같을 때만 고친다. 반환: (고친 개수, 못 찾은 ID 목록)"""
        missing = [r for r in self.rows() if r[4] and not os.path.isfile(r[4])]
        if not missing:
            return 0, []
        files = []
        for d, dirs, names in os.walk(root):
            dirs[:] = [x for x in dirs if x != PARTIAL_DIR]
            for n in names:
                if os.path.splitext(n)[1].lower() in MEDIA_EXTS:
                    files.append(os.path.join(d, n))
        free = [f for f in files if not self.has_path(f)]  # 이미 다른 기록이 쓰는 파일은 제외
        by_name, by_id = {}, {}
        for f in free:
            by_name.setdefault(os.path.basename(f).lower(), []).append(f)
            m = FILE_ID_RE.search(os.path.basename(f))
            if m:
                by_id.setdefault(m.group(1), []).append(f)
        hashes = {}

        def sha(f):
            if f not in hashes:
                hashes[f] = self.file_sha(f)  # 전에 계산한 파일은 다시 읽지 않음
            return hashes[f]

        fixed, used, left = 0, set(), []
        for r in missing:
            vid, want, old = r[0], r[1], r[4]
            cands = by_name.get(os.path.basename(old).lower(), []) + by_id.get(vid, [])
            hit = next((f for f in cands if f not in used and (not want or sha(f) == want)), None)
            if hit is None:
                left.append((vid, want))
                continue
            used.add(hit)
            self.update_field(vid, "filepath", os.path.normpath(hit))
            log("  경로 수정: %s -> %s" % (vid, os.path.relpath(hit, root)))
            fixed += 1

        # 이름으로 못 찾은 것은 해시로 (등록 안 된 파일만 계산)
        need = {want: vid for vid, want in left if want}
        not_found = [vid for vid, want in left if not want]
        if need:
            log("  이름으로 못 찾은 %d개를 파일 해시로 찾는 중..." % len(need))
            for f in free:
                if not need:
                    break
                if f in used:
                    continue
                vid = need.pop(sha(f), None)
                if vid:
                    used.add(f)
                    self.update_field(vid, "filepath", os.path.normpath(f))
                    log("  경로 수정(해시): %s -> %s" % (vid, os.path.relpath(f, root)))
                    fixed += 1
            not_found += list(need.values())
        self.prune_hash_cache(root, files)
        return fixed, not_found

    def remove_missing(self):
        """파일이 사라진 기록 삭제. 삭제한 개수 반환"""
        gone = [r[0] for r in self.rows() if r[4] and not os.path.exists(r[4])]
        self.delete(gone)
        return len(gone)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------- 설정 / 쿠키

# YTDL_SETTINGS: 테스트 등에서 다른 설정 파일을 쓸 때
SETTINGS_PATH = os.environ.get("YTDL_SETTINGS") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "settings.json")
DEFAULT_OUT = os.path.join(os.path.expanduser("~"), "Downloads", "YouTube")
COOKIE_BROWSERS = ("firefox", "edge", "chrome", "whale", "brave", "opera", "vivaldi", "chromium")


def load_settings():
    import json
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(**values):
    import json
    s = load_settings()
    s.update(values)
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


# 나이 제한 영상은 로그인된 유튜브 쿠키가 있어야 받을 수 있다.
# mode: "none" / 브라우저 이름(COOKIE_BROWSERS) / "file"(cookies.txt)
_cookie_opts = {}


def set_cookies(mode="none", cookie_file=""):
    _cookie_opts.clear()
    if mode == "firefox" and not cookie_tools.firefox_has_profile():
        raise ValueError(cookie_tools.firefox_missing_msg())
    if mode in COOKIE_BROWSERS:
        _cookie_opts["cookiesfrombrowser"] = (mode,)
    elif mode == "file":
        if not os.path.isfile(cookie_file or ""):
            raise ValueError("cookies.txt 파일이 없습니다: %s" % cookie_file)
        _cookie_opts["cookiefile"] = cookie_file


def _size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f%s" if unit in ("B", "KB") else "%.1f%s") % (n, unit)
        n /= 1024


def progress_text(p):
    """진행 상황 dict -> '2/5 · 영상 · 45.3% · 12.3MB / 27.1MB · 2.1MB/s · 남은 시간 0:07'"""
    if not p:
        return "준비 중…"
    out = [x for x in (p.get("item"), p.get("part")) if x]
    if p.get("post"):
        return " · ".join(out + ["다운로드 완료 · 마무리 중…"])
    if p.get("pct") is not None:
        out.append("%.1f%%" % p["pct"])
    if p.get("total"):
        out.append("%s / %s" % (_size(p.get("done")), _size(p["total"])))
    elif p.get("done"):
        out.append(_size(p["done"]))
    if p.get("frag"):
        out.append("조각 %s/%s" % tuple(p["frag"]))
    if p.get("speed"):
        out.append(_size(p["speed"]) + "/s")
    if p.get("eta") is not None:
        m, sec = divmod(int(p["eta"]), 60)
        out.append("남은 시간 %d:%02d" % (m, sec) if m < 60 else "남은 시간 %d시간 %d분" % divmod(m, 60))
    return " · ".join(out) or "받는 중…"


def explain_error(e):
    """yt-dlp 오류 첫 줄 + 원인별 안내"""
    msg = re.sub(r"\x1b\[[0-9;]*m", "", (str(e).splitlines() or [""])[0])  # 터미널 색 코드 제거
    low = msg.lower()
    if "10054" in low or "connection aborted" in low or "connection reset" in low:
        msg += ("\n      → 사이트 쪽(또는 중간 네트워크)이 연결을 끊었습니다. 브라우저 아닌 프로그램의 접속을 막는 사이트이거나,"
                "\n        접속이 차단된 사이트일 수 있습니다.")
    if "confirm your age" in low or "age-restricted" in low or "inappropriate for some users" in low:
        msg += ("\n      → 나이 제한 영상입니다. Firefox에서 성인 인증된 구글 계정으로 유튜브에 로그인하고"
                "\n        '쿠키' 설정을 firefox로 두세요. ('쿠키 확인'으로 로그인 상태를 볼 수 있습니다)")
    elif "playback on other websites has been disabled" in low:
        msg += ("\n      → 퍼가기 금지 영상이라 우회 방식이 막혔습니다. 대개 나이 제한 영상인데 로그인이 안 됐거나,"
                "\n        yt-dlp가 오래된 경우입니다. 쿠키 브라우저에서 유튜브 로그인을 확인하고,"
                "\n        'py -3.13 -m pip install -U yt-dlp'로 업데이트한 뒤 다시 받아 보세요.")
    elif "could not copy" in low and "cookie" in low:
        msg += "\n      → 브라우저 쿠키를 읽지 못했습니다. 해당 브라우저를 완전히 닫고 다시 시도하거나 cookies.txt 방식을 쓰세요."
    elif "failed to decrypt" in low or ("cookie" in low and "dpapi" in low):
        msg += "\n      → 이 브라우저 쿠키는 암호화 때문에 읽을 수 없습니다. Firefox 또는 cookies.txt 방식을 쓰세요."
    return msg


# ---------------------------------------------------------------- 다운로더

class _SilentLogger:
    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class Downloader:
    def __init__(self, out_root, log=print, include_shorts=False, include_streams=False):
        self.out_root = os.path.abspath(out_root)
        os.makedirs(self.out_root, exist_ok=True)
        self.archive = Archive(os.path.join(self.out_root, "downloads.db"))
        self.log = log
        self.include_shorts = include_shorts
        self.include_streams = include_streams
        self.keywords = []  # 제목에 이 중 하나라도 들어간 영상만 (비어 있으면 전체)
        self.age_only = False  # True면 성인 인증(나이 제한) 영상만 받음
        self.stop_flag = False
        self.on_progress = None  # 진행 상황 콜백: dict(progress_text 참고) 또는 None(새 영상 시작)
        self._item = None        # "2/5" (지금 받는 영상이 몇 번째인지)

    # yt-dlp 옵션
    @staticmethod
    def _opts(**extra):
        o = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "ignoreerrors": False,
            "format": "bestvideo*+bestaudio/best",
            "merge_output_format": "mp4",
            "windowsfilenames": True,
            # 조각(HLS/DASH)을 끝내 못 받으면 건너뛰지 말고 실패로 (빠진 채 '받음'으로 등록되지 않게).
            # 웹페이지 영상은 받은 부분이 남아 다음에 이어 받는다
            "skip_unavailable_fragments": False,
            # 조각 동시 받기(concurrent_fragment_downloads)는 쓰지 않는다: 3배 빠르지만 중지 뒤 파일이 잠기고,
            # 강제 종료 뒤 이어 받으면 파일이 손상됨 (2026-12-16 시험)
            # 유튜브 서명 해독용 JS 런타임 (설치된 것을 사용)
            "js_runtimes": {"deno": {}, "node": {}},
            "logger": _SilentLogger(),  # 오류는 예외로 받아 직접 로그에 남긴다
        }
        o.update(_cookie_opts)
        o.update(extra)
        return o

    def _flat_info(self, url):
        # 이름/ID만 필요하므로 포맷 정보가 없어도 실패하지 않게 한다
        with yt_dlp.YoutubeDL(self._opts(extract_flat="in_playlist", ignore_no_formats_error=True)) as ydl:
            return ydl.extract_info(url, download=False)

    @staticmethod
    def _collect_entries(info):
        """재생목록/채널 정보에서 (영상 ID, 제목) 목록을 뽑는다 (채널 탭이 중첩된 경우도 처리)"""
        out = []
        for e in info.get("entries") or []:
            if not e:
                continue
            if e.get("_type") == "playlist" or e.get("entries"):
                out.extend(Downloader._collect_entries(e))
            elif e.get("id") and VIDEO_ID_RE.match(e["id"]):
                out.append((e["id"], e.get("title") or ""))
        return out

    @staticmethod
    def parse_keywords(text):
        """'댄스, 직캠' -> ['댄스', '직캠'] (쉼표로 구분, 빈 값 제외)"""
        return [k.strip() for k in (text or "").split(",") if k.strip()]

    def _keyword_ok(self, title):
        if not self.keywords:
            return True
        t = title.lower()
        return any(k.lower() in t for k in self.keywords)

    # 입력 하나 처리
    def channel_url_for(self, name):
        """DB의 채널명 -> 채널 주소. 저장된 주소가 없으면 그 채널 영상 하나를 조회해 채널 ID를 얻는다"""
        url = self.archive.channel_url_cached(name)
        if url:
            return url
        for vid in self.archive.channel_video_ids(name):
            try:
                info = self._flat_info("https://www.youtube.com/watch?v=" + vid)
            except yt_dlp.utils.DownloadError:
                continue  # 지워진/비공개 영상이면 다음 영상으로
            cid = info.get("channel_id") or ""
            if CHANNEL_ID_RE.match(cid):
                url = "https://www.youtube.com/channel/" + cid
                self.archive.add_channel(url, handle_folder(info), name)
                return url
        return None

    def channel_of(self, text):
        """영상(또는 채널) 주소 -> 그 영상을 올린 채널 주소 (채널 전체 다운로드용)"""
        kind, url = parse_input(text)
        if kind == "video_or_channel":
            kind, url = "video", "https://www.youtube.com/watch?v=" + url
        if kind == "channel":
            return url
        if kind != "video":
            raise ValueError("영상 주소에서만 채널을 찾을 수 있습니다 (X·재생목록은 안 됨): " + text)
        info = self._flat_info(url)
        cid = info.get("channel_id") or ""
        if CHANNEL_ID_RE.match(cid):
            return "https://www.youtube.com/channel/" + cid
        uid = info.get("uploader_id") or ""
        if uid.startswith("@"):
            return "https://www.youtube.com/" + uid
        raise ValueError("이 영상의 채널을 찾지 못했습니다: " + text)

    def relink_paths(self):
        """다운로드 전에 옮겨진 파일의 경로를 다시 찾는다. 실패해도 다운로드는 계속한다"""
        try:
            fixed, left = self.archive.relink(self.out_root, self.log)
        except Exception as e:
            self.log("경로 다시 찾기 실패 (다운로드는 계속합니다): %s" % e)
            return
        if fixed or left:
            self.log("경로 다시 찾기: %d개 수정, %d개 못 찾음" % (fixed, len(left)))

    def process(self, text):
        kind, url = parse_input(text)
        if kind == "video_or_channel":
            # 영상 ID로 먼저 확인하고, 없는 영상이면 @닉네임 채널로
            word = url
            try:
                info = self._flat_info("https://www.youtube.com/watch?v=" + word)
                # 없는 영상은 오류 없이 빈 정보가 올 때가 있어 채널 정보까지 확인
                is_video = bool(info.get("channel_id") or info.get("uploader_id"))
            except yt_dlp.utils.DownloadError:
                is_video = False
            if is_video:
                kind, url = "video", "https://www.youtube.com/watch?v=" + word
            else:
                kind, url = "channel", "https://www.youtube.com/@" + word
        if kind == "x":
            return self._process_x(url)
        if kind == "page":
            return self.process_page(url)
        self.log("[%s] %s" % (kind, url))

        if kind == "video":
            return self._process_single(url.rsplit("=", 1)[1])

        if kind == "playlist":
            info = self._flat_info(url)
            folder = info.get("title") or info.get("id")
            entries = self._collect_entries(info)

        else:  # channel
            tabs = ["videos"]
            if self.include_shorts:
                tabs.append("shorts")
            if self.include_streams:
                tabs.append("streams")
            folder, entries, chan_info = None, [], None
            for tab in tabs:
                try:
                    info = self._flat_info(url + "/" + tab)
                except yt_dlp.utils.DownloadError as e:
                    # 채널에 해당 탭(쇼츠/라이브)이 없으면 오류가 난다
                    why = re.sub(r"\x1b\[[0-9;]*m", "", str(e).splitlines()[0])  # 터미널 색 코드 제거
                    why = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", why)
                    self.log("  - '%s' 탭 없음/건너뜀 (%s)" % (tab, why))
                    continue
                if not folder:
                    has_owner = info.get("uploader_id") or info.get("channel") or info.get("uploader")
                    folder = handle_folder(info) if has_owner else re.sub(r"\s+-\s+\w+$", "", info.get("title") or "")
                    chan_info = info
                entries.extend(self._collect_entries(info))

        if kind == "channel" and not folder and not entries:
            raise ValueError("채널을 찾을 수 없습니다: " + url)
        folder = safe_folder_name(folder)
        target_dir = os.path.join(self.out_root, folder)
        if kind == "channel" and chan_info:
            # 채널 ID 주소로 저장 (닉네임이 바뀌어도 같은 채널을 찾도록)
            cid = chan_info.get("channel_id") or ""
            curl = "https://www.youtube.com/channel/" + cid if CHANNEL_ID_RE.match(cid) else url
            name = chan_info.get("channel") or chan_info.get("uploader") or folder
            try:
                self.archive.add_channel(curl, folder, name)
            except sqlite3.Error as e:
                self.log("  채널 목록 저장 실패: %s" % e)
        titles = dict(entries)  # 입력 안에서의 중복 제거 (순서 유지)
        ids = list(titles)
        kw_skip = 0
        if kind != "video" and self.keywords:
            # 채널/재생목록은 제목에 키워드가 하나라도 들어간 영상만 받는다 (영상 주소 하나는 그대로 받음)
            kept = [v for v in ids if self._keyword_ok(titles[v])]
            kw_skip = len(ids) - len(kept)
            self.log("  키워드 %s: %d개 중 %d개 해당" % (", ".join(self.keywords), len(ids), len(kept)))
            ids = kept
        todo = [v for v in ids if not self.archive.has_id(v)]
        self.log("  폴더: %s | 대상 %d개%s, 이미 받은 영상 %d개 건너뜀, 받을 영상 %d개"
                 % (folder, len(ids), " (키워드 불일치 %d개 제외)" % kw_skip if kw_skip else "",
                    len(ids) - len(todo), len(todo)))

        stats = {"ok": 0, "dup": 0, "fail": 0, "skip": 0}
        if self.age_only:
            known = [v for v in todo if self.archive.get_age(v) == 0]
            todo = [v for v in todo if self.archive.get_age(v) != 0]
            stats["skip"] += len(known)
            self.log("  성인 인증 영상만: 이전에 일반 영상으로 확인된 %d개 제외, %d개 확인" % (len(known), len(todo)))
            if not _cookie_opts:
                self.log("  ※ 쿠키가 설정되지 않아 성인 인증 영상은 받을 수 없습니다 (확인만 됨)")
        for i, vid in enumerate(todo, 1):
            if self.stop_flag:
                self.log("  중지됨")
                break
            self.log("  (%d/%d) %s" % (i, len(todo), vid))
            self._set_item(i, len(todo))
            stats[self._download_one(vid, target_dir)] += 1
        self.log("  완료: 새로 받음 %d, 내용 중복으로 삭제 %d, 실패 %d%s"
                 % (stats["ok"], stats["dup"], stats["fail"],
                    ", 성인 인증 영상 아니라서 건너뜀 %d" % stats["skip"] if self.age_only else ""))
        return stats

    def _process_single(self, vid):
        """영상 하나: 이미 받았으면 조회 없이 건너뛰고, 아니면 정보를 한 번만 읽어 채널 폴더에 받는다"""
        stats = {"ok": 0, "dup": 0, "fail": 0, "skip": 0}
        if self.archive.has_id(vid):
            self.log("  이미 받은 영상 → 건너뜀")
            return stats
        if self.age_only and self.archive.get_age(vid) == 0:
            self.log("  성인 인증 영상 아님 (이전에 확인됨) → 건너뜀")
            stats["skip"] += 1
            return stats
        try:
            with yt_dlp.YoutubeDL(self._opts()) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=False)
        except Exception as e:
            if "confirm your age" in str(e).lower():
                self.archive.set_age(vid, 18)
            self.log("    실패: %s" % explain_error(e))
            stats["fail"] += 1
            return stats
        if self.age_only:
            age = info.get("age_limit") or 0
            self.archive.set_age(vid, age)
            if age < 18:
                self.log("    건너뜀: 성인 인증 영상 아님")
                stats["skip"] += 1
                return stats
            if not _cookie_opts:
                self.log("  ※ 쿠키가 설정되지 않아 성인 인증 영상은 받을 수 없습니다")
        folder = safe_folder_name(handle_folder(info))
        self.log("  폴더: %s" % folder)
        self._set_item(1, 1)
        stats[self._download_one(vid, os.path.join(self.out_root, folder), info)] += 1
        self.log("  완료: 새로 받음 %d, 내용 중복으로 삭제 %d, 실패 %d" % (stats["ok"], stats["dup"], stats["fail"]))
        return stats

    def _download_one(self, vid, target_dir, info=None):
        """info: 이미 읽어 둔 영상 정보 (있으면 다시 조회하지 않고 바로 받음)"""
        extra = {}
        rejected = []
        if self.age_only:
            def age_filter(info, *, incomplete=False):
                # 영상 정보를 받은 뒤 다운로드 전에 호출됨. 문자열을 돌려주면 그 영상은 받지 않는다
                if incomplete:
                    return None
                age = info.get("age_limit") or 0
                self.archive.set_age(vid, age)
                if age < 18:
                    rejected.append(vid)
                    return "성인 인증 영상 아님"
                return None
            extra["match_filter"] = age_filter
        opts = self._opts(
            outtmpl=os.path.join(target_dir, "%(title).150B [%(id)s].%(ext)s"),
            progress_hooks=[self._progress],
            **extra
        )
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                if info is not None:
                    info = ydl.process_ie_result(info, download=True)
                else:
                    info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=True)
        except Exception as e:
            if "confirm your age" in str(e).lower():
                self.archive.set_age(vid, 18)  # 쿠키 없이도 나이 제한 영상이라는 건 알 수 있다
            self.log("    실패: %s" % explain_error(e))
            return "fail"
        if rejected:
            self.log("    건너뜀: 성인 인증 영상 아님")
            return "skip"

        reqs = info.get("requested_downloads") or []
        path = reqs[0].get("filepath") if reqs else info.get("filepath")
        if not path or not os.path.exists(path):
            self.log("    실패: 다운로드된 파일을 찾을 수 없음")
            return "fail"

        return self._register(vid, path, info.get("title"), info.get("channel"))

    def _register(self, vid, path, title, channel):
        """받은 파일을 DB에 등록. 다른 영상과 파일 내용이 완전히 같으면 새 파일을 지운다"""
        sha = sha256_of(path)
        same = self.archive.find_hash(sha)
        if same and same[1] != path:
            # 영상 ID는 다르지만 파일 내용이 바이트 단위로 완전히 같음 -> 새 파일 삭제
            os.remove(path)
            self.archive.add(vid, sha, title, channel, same[1])
            self.log("    내용 중복(%s와 동일) -> 삭제" % same[0])
            return "dup"

        self.archive.add(vid, sha, title, channel, path)
        self.log("    저장: %s" % os.path.relpath(path, self.out_root))
        return "ok"

    def _process_x(self, url):
        """X(트위터) 게시물의 영상. 폴더 = X 계정(@아이디), DB 키 = x_미디어ID"""
        self.log("[x] %s" % url)
        with yt_dlp.YoutubeDL(self._opts()) as ydl:
            info = ydl.extract_info(url, download=False)
        entries = [e for e in (info.get("entries") or [info]) if e and e.get("id")]
        if not entries:
            raise ValueError("이 게시물에서 영상을 찾지 못했습니다: " + url)
        first = entries[0]
        handle = info.get("uploader_id") or first.get("uploader_id") or info.get("uploader") or "X"
        name = info.get("uploader") or first.get("uploader") or handle
        folder = safe_folder_name(handle)
        target_dir = os.path.join(self.out_root, folder)
        ids = ["x_%s" % e["id"] for e in entries]
        todo = [v for v in ids if not self.archive.has_id(v)]
        self.log("  폴더: %s | 영상 %d개, 이미 받은 영상 %d개 건너뜀, 받을 영상 %d개"
                 % (folder, len(ids), len(ids) - len(todo), len(todo)))
        if self.age_only:
            self.log("  ※ X 영상에는 '성인 인증 영상만' 옵션을 적용하지 않습니다")
        stats = {"ok": 0, "dup": 0, "fail": 0, "skip": 0}
        if not todo or self.stop_flag:
            return stats

        def only_new(i, *, incomplete=False):
            # 여러 영상이 있는 게시물에서 이미 받은 영상은 다시 받지 않는다
            if incomplete or not i.get("id"):
                return None
            return None if "x_%s" % i["id"] in todo else "이미 받은 영상"

        opts = self._opts(outtmpl=os.path.join(target_dir, "%(title).150B [x_%(id)s].%(ext)s"),
                          progress_hooks=[self._progress], match_filter=only_new)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                res = ydl.extract_info(url, download=True)
        except Exception as e:
            self.log("    실패: %s" % explain_error(e))
            stats["fail"] += len(todo)
            return stats
        done = set()
        for e in [e for e in (res.get("entries") or [res]) if e]:
            vid = "x_%s" % e.get("id")
            if vid not in todo or vid in done:
                continue
            reqs = e.get("requested_downloads") or []
            path = reqs[0].get("filepath") if reqs else e.get("filepath")
            if not path or not os.path.exists(path):
                continue
            done.add(vid)
            stats[self._register(vid, path, e.get("title"), name)] += 1
        stats["fail"] += len(todo) - len(done)
        if len(todo) > len(done):
            self.log("    실패: %d개 영상 파일을 찾을 수 없음" % (len(todo) - len(done)))
        self.log("  완료: 새로 받음 %d, 내용 중복으로 삭제 %d, 실패 %d" % (stats["ok"], stats["dup"], stats["fail"]))
        return stats

    # ---- 일반 웹페이지 영상
    def process_page(self, page_url, items=None, title=None, *, quick=False):
        """페이지 안의 영상들을 받는다. 폴더 = 사이트 주소(jjtv.kr 등)
        items: 확장 프로그램이 페이지에서 찾은 영상 목록. 주소(str) 또는 {"url", "referer", "format"}
               (format "HLS": 주소에 .m3u8 이 없어도 HLS 재생 목록 — 실시간 감지가 응답 형식으로 확인한 것)
               (영상 파일, HLS/DASH 재생 목록, 유튜브 주소). 없으면 yt-dlp 가 페이지를 분석
        DB 키: w_ + 영상 파일 주소의 해시 (사이트별 추출기면 그 사이트의 영상 ID 해시, 유튜브면 유튜브 ID)"""
        from urllib.parse import urlsplit
        site = (urlsplit(page_url).hostname or "web").lower()
        site = site[4:] if site.startswith("www.") else site
        target_dir = os.path.join(self.out_root, safe_folder_name(site))
        headers = page_headers(page_url)
        self.log("[page] %s" % page_url)
        self.clean_partials()
        jobs = []  # (DB 키, 받을 것, 요청 헤더) 받을 것: 주소(str) 또는 yt-dlp 정보(dict)
        yt = []
        self._hls_urls = set()
        alternatives = {}
        if items:
            for it in items:
                u, ref = (it, None) if isinstance(it, str) else (it.get("url"), it.get("referer"))
                if not u:
                    continue
                if isinstance(it, dict) and it.get("format") == "HLS":
                    self._hls_urls.add(u)
                if quick and len(items) == 1 and isinstance(it, dict):
                    # Only <source> siblings of the selected video, never other page players.
                    for alt in it.get("alternates", [])[:2]:
                        try:
                            part = urlsplit(alt)
                            if (part.scheme in ("http", "https") and part.hostname and not part.username and
                                    not part.password and DIRECT_MEDIA_RE.search(part.path) and
                                    not re.search(r"(?:^|[./_-])(?:ads?|preview|sample|teaser|trailer|preroll|promo)(?:[./_-]|\d|$)", part.path, re.I)):
                                alternatives.setdefault(web_video_id(alt), alt)
                        except ValueError:
                            continue
                kind, yurl = parse_input(u) if YT_URL_RE.match(u) else ("page", u)
                if kind == "video":
                    yt.append(yurl.rsplit("=", 1)[1])
                else:
                    # 플레이어가 다른 사이트의 iframe 이면 그 플레이어 주소를 Referer 로 (CDN 이 확인하는 경우)
                    jobs.append((web_video_id(u), u, page_headers(ref or page_url)))
            jobs = list({j[0]: j for j in jobs}.values())
        else:
            with yt_dlp.YoutubeDL(self._opts(http_headers=headers)) as ydl:
                self.log("  [페이지 분석] yt-dlp로 페이지 정보를 확인합니다.")
                for attempt in range(3):
                    if self.stop_flag:
                        self.log("  중지됨")
                        return
                    try:
                        info = ydl.extract_info(page_url, download=False, process=False)
                        break
                    except Exception as exc:
                        message = str(exc).lower()
                        if not any(x in message for x in ("10054", "connection reset", "connection aborted")):
                            raise
                        if attempt == 2:
                            self.log("  [페이지 분석 실패] 페이지 연결이 반복해서 끊겼습니다. 영상 다운로드 전 단계입니다.")
                            raise
                        delay = 2 ** (attempt + 1)
                        self.log(f"  [페이지 연결 끊김] {delay}초 후 다시 시도합니다. ({attempt+1}/2)")
                        for _ in range(delay * 10):
                            if self.stop_flag:
                                break
                            time.sleep(0.1)
                title = title or info.get("title")
                if quick and info.get("_type") in ("playlist", "multi_video"):
                    from itertools import islice
                    entries = list(islice((e for e in info.get("entries") or [] if e), 2))
                    if len(entries) != 1:
                        raise ValueError("본편을 특정할 수 없습니다. 다른 다운로드 방법에서 영상을 직접 선택하세요.")
                else:
                    entries = list(info.get("entries") or [info]) if info.get("_type") == "playlist" else [info]
                for e in entries:
                    if not e:
                        continue
                    if quick and (e.get("has_drm") or re.search(
                            r"(?:^|[./_-])(?:ads?|preview|sample|teaser|trailer|preroll|promo)(?:[./_-]|\d|$)",
                            urlsplit(str(e.get("url") or "")).path, re.I)):
                        raise ValueError("본편으로 확인되지 않아 자동 저장을 중단했습니다.")
                    ie = e.get("ie_key") or e.get("extractor_key") or ""
                    fmts = e.get("formats") or []
                    if ie == "Youtube" and VIDEO_ID_RE.match(e.get("id") or ""):
                        yt.append(e["id"])
                    elif ie in ("", "Generic", "HTML5MediaEmbed") and len(fmts) == 1 \
                            and str(fmts[0].get("url", "")).startswith("http"):
                        # 페이지에 바로 들어 있는 영상 파일 → 확장 프로그램이 찾은 것과 같은 키
                        jobs.append((web_video_id(fmts[0]["url"]), fmts[0]["url"], headers))
                    elif ie in ("", "Generic") and str(e.get("url", "")).startswith("http") and not fmts \
                            and DIRECT_MEDIA_RE.search(urlsplit(e["url"]).path):
                        jobs.append((web_video_id(e["url"]), e["url"], headers))
                    elif e.get("_type") in ("url", "url_transparent") and e.get("url"):
                        jobs.append((None, e["url"], headers))  # 다른 사이트 추출기로 넘김 → ID 는 받은 뒤에
                    elif e.get("id"):
                        jobs.append((site_video_id(e.get("extractor_key") or ie or "generic", e["id"]), e, headers))
        if title:  # "제목 | 사이트이름" 의 사이트이름은 뺀다 (파일 이름용, 중복 판단에는 안 씀)
            title = re.sub(r"\s+[|｜]\s+[^|｜]{1,60}$", "", title.strip()) or title
        name = safe_file_part(title or site)
        many = len(jobs) > 1
        jobs = [(k, what, hdr, name + (" (%d)" % i if many else "")) for i, (k, what, hdr) in enumerate(jobs, 1)]
        todo = [j for j in jobs if not (j[0] and self.archive.has_id(j[0]))]
        self.log("  폴더: %s | 영상 %d개, 이미 받은 영상 %d개 건너뜀, 받을 영상 %d개"
                 % (site, len(jobs), len(jobs) - len(todo), len(todo)))
        if self.age_only or self.keywords:
            self.log("  ※ 일반 웹페이지 영상에는 '성인 인증 영상만'·제목 키워드 옵션을 적용하지 않습니다")
        stats = {"ok": 0, "dup": 0, "fail": 0, "skip": 0}
        for i, (key, what, hdr, fname) in enumerate(todo, 1):
            if self.stop_flag:
                self.log("  중지됨")
                break
            self.log("  (%d/%d) %s" % (i, len(todo), key or (what if isinstance(what, str) else what.get("id"))))
            self._set_item(i, len(todo))
            result = self._download_web(key, what, fname, target_dir, hdr, site, quick=quick)
            if result == "retry":
                alternatives.pop(key, None)
                for alt_key, alt in alternatives.items():
                    if self.stop_flag:
                        break
                    if self.archive.has_id(alt_key):
                        result = "skip"
                        self.log("    같은 플레이어의 다른 형식이 이미 저장되어 있습니다.")
                        break
                    self.log("    같은 플레이어에서 제공하는 다른 형식으로 다시 시도합니다.")
                    result = self._download_web(alt_key, alt, fname, target_dir, hdr, site, quick=True)
                    if result != "retry":
                        break
            stats["fail" if result == "retry" else result] += 1
        self.log("  완료: 새로 받음 %d, 내용 중복으로 삭제 %d, 실패 %d" % (stats["ok"], stats["dup"], stats["fail"]))
        for vid in dict.fromkeys(yt):  # 페이지 안의 유튜브 영상: 평소처럼 채널 폴더에 (이미 받은 건 건너뜀)
            if self.stop_flag:
                break
            try:
                for k, v in self.process("https://www.youtube.com/watch?v=" + vid).items():
                    stats[k] += v
            except Exception as e:
                self.log("  유튜브 %s 실패: %s" % (vid, explain_error(e)))
                stats["fail"] += 1
        return stats

    def _download_web(self, key, what, fname, target_dir, headers, site, *, quick=False):
        # HLS(m3u8) 는 직접 받기 (조각을 따로 저장, 4개 동시, 확실한 이어 받기). 못 하는 형식이면 아래 yt-dlp 로
        # (이전 버전이 yt-dlp 방식으로 받다 만 파일이 있으면 그걸 이어 받는다)
        old = [n for n in self.partial_files(key) if n != key and not n.startswith(key + ".hls.")] if key else []
        is_hls = isinstance(what, str) and (re.search(r"\.m3u8$", urlsplit(what).path, re.I)
                                            or what in getattr(self, "_hls_urls", ()))
        if key and not old and is_hls:
            r = self._download_hls(key, what, fname, target_dir, headers, site, quick=quick)
            if r is not None:
                return r
            if self.stop_flag:
                return "fail"
        try:
            if key is None:  # 다른 사이트 추출기로 넘어가는 주소: 정보를 먼저 받아 그 사이트의 영상 ID 로 키를 정한다
                with yt_dlp.YoutubeDL(self._opts(http_headers=headers)) as ydl:
                    what = ydl.extract_info(what, download=False)
                key = site_video_id(what.get("extractor_key") or "generic", what.get("id") or "")
                if self.archive.has_id(key):
                    self.log("    이미 받은 영상 → 건너뜀")
                    return "skip"
            # 받는 동안은 저장 폴더\.partial\<영상키>.* 에 받는다. 이름이 영상키로만 정해지므로
            # 중지·오류·종료 뒤 같은 영상을 다시 받으면 (주소 토큰·페이지 제목이 바뀌어도) 받은 데까지 이어 받는다
            part_dir = os.path.join(self.out_root, PARTIAL_DIR)
            if self.partial_files(key):
                self.log("    이전에 받다 만 파일이 있어 이어서 받습니다")
            opts = self._opts(outtmpl=os.path.join(part_dir, key + ".%(ext)s"), http_headers=headers,
                              progress_hooks=[self._progress], continuedl=True,
                              external_downloader={"m3u8": "native"})  # HLS 는 조각 단위로 이어 받는 내장 방식으로
            if quick:
                opts.update(noplaylist=True, skip_unavailable_fragments=False)
            with yt_dlp.YoutubeDL(opts) as ydl:
                if isinstance(what, dict):
                    info = ydl.process_ie_result(what, download=True)
                else:
                    info = ydl.extract_info(what, download=True)
        except yt_dlp.utils.DownloadCancelled:
            self.log("    중지됨 → 받은 부분은 남겨 두었습니다. 같은 영상을 다시 받으면 이어서 받습니다")
            return "fail"
        except Exception as e:
            self.log("    실패: %s" % explain_error(e))
            if re.search(r"HTTP Error (403|410)", str(e)):
                self.log("      → 사이트가 거부했습니다. 재생 목록 주소가 만료됐거나 플레이어 밖에서 받는 것을 막는 경우입니다. "
                         "영상을 다시 재생한 뒤 팝업을 다시 열어 바로 받아 보세요.")
            if key and self.partial_files(key):
                self.log("      (받은 부분은 남겨 두었습니다. 같은 영상을 다시 받으면 이어서 받습니다)")
            if quick and not self.stop_flag and retry_media_error(e):
                return "retry"
            return "fail"
        reqs = info.get("requested_downloads") or []
        path = reqs[0].get("filepath") if reqs else info.get("filepath")
        if not path or not os.path.exists(path):
            self.log("    실패: 다운로드된 파일을 찾을 수 없음")
            return "fail"
        # 다 받았으면 원래 이름으로 옮긴다
        final = os.path.join(target_dir, "%s [%s]%s" % (fname.replace("%%", "%"), key, os.path.splitext(path)[1]))
        os.makedirs(target_dir, exist_ok=True)
        os.replace(path, final)
        return self._register(key, final, fname.replace("%%", "%"), site)

    def partial_files(self, key):
        """그 영상의 받다 만 파일 (yt-dlp 의 .part/.ytdl, 또는 HLS 직접 받기의 조각 폴더)"""
        d = os.path.join(self.out_root, PARTIAL_DIR)
        try:
            return [n for n in os.listdir(d) if n.startswith(key + ".") or n == key]
        except OSError:
            return []

    def _download_hls(self, key, url, fname, target_dir, headers, site, *, quick=False):
        """HLS 직접 받기. 결과("ok"/"dup"/"fail") 또는 None(지원하지 않는 형식 → yt-dlp 로)"""
        import hls_dl
        part_dir = os.path.join(self.out_root, PARTIAL_DIR)
        work, tmp_out = os.path.join(part_dir, key), os.path.join(part_dir, key + ".hls.mp4")

        def prog(p):
            if self.on_progress:
                n, t = p["done_segs"], p["total_segs"]
                self.on_progress({"pct": round(n * 100.0 / t, 1) if t else None, "done": p["bytes"],
                                  "total": p["est_total"], "speed": p["speed"], "eta": p["eta"], "frag": [n, t],
                                  "item": self._item, "part": "", "post": n >= t})
        try:
            with yt_dlp.YoutubeDL(self._opts(http_headers=headers)) as ydl:
                hls_dl.download(ydl, url, headers, work, tmp_out, progress=prog, stop=lambda: self.stop_flag,
                                log=self.log)
        except hls_dl.Unsupported as e:
            if quick and ("암호화" in str(e) or "AES" in str(e)):
                self.log("    지원하지 않는 보호 스트림입니다.")
                return "fail"
            self.log("    (%s → yt-dlp 방식으로 받습니다)" % e)
            return None
        except hls_dl.Cancelled:
            self.log("    중지됨 → 받은 조각은 남겨 두었습니다. 같은 영상을 다시 받으면 남은 조각만 받습니다")
            return "fail"
        except Exception as e:
            self.log("    실패: %s" % explain_error(e))
            if re.search(r"HTTP Error (403|410)", str(e)):
                self.log("      → 사이트가 거부했습니다. 재생 목록 주소가 만료됐거나 플레이어 밖에서 받는 것을 막는 경우입니다. "
                         "영상을 다시 재생한 뒤 팝업을 다시 열어 바로 받아 보세요.")
            if os.path.isdir(work):
                self.log("      (받은 조각은 남겨 두었습니다. 같은 영상을 다시 받으면 남은 조각만 받습니다)")
            if quick and not self.stop_flag and retry_media_error(e):
                self.log("    직접 받기에 실패해 같은 재생 목록을 yt-dlp로 다시 시도합니다.")
                return None
            return "fail"
        final = os.path.join(target_dir, "%s [%s].mp4" % (fname.replace("%%", "%"), key))
        os.makedirs(target_dir, exist_ok=True)
        os.replace(tmp_out, final)
        return self._register(key, final, fname.replace("%%", "%"), site)

    def clean_partials(self, days=30):
        """오래된 받다 만 파일 정리 (다시 받지 않은 채 days 일 지난 것)"""
        d = os.path.join(self.out_root, PARTIAL_DIR)
        try:
            names = os.listdir(d)
        except OSError:
            return
        old = time.time() - days * 86400
        for n in names:
            p = os.path.join(d, n)
            try:
                if os.path.getmtime(p) < old:
                    shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
            except OSError:
                pass

    def _set_item(self, i, n):
        self._item = "%d/%d" % (i, n) if n > 1 else None
        if self.on_progress:
            self.on_progress(None)

    def _progress(self, d):
        if self.stop_flag:
            raise yt_dlp.utils.DownloadCancelled("사용자 중지")
        if not self.on_progress:
            return
        info = d.get("info_dict") or {}
        v, a = info.get("vcodec"), info.get("acodec")
        part = "영상" if v not in (None, "none") and a == "none" else "음성" if a not in (None, "none") and v == "none" else ""
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            done = d.get("downloaded_bytes") or 0
            fi, fc = d.get("fragment_index"), d.get("fragment_count")
            pct = done * 100.0 / total if total else (fi * 100.0 / fc if fi and fc else None)
            self.on_progress({"pct": None if pct is None else round(min(pct, 100.0), 1), "done": done, "total": total,
                              "speed": d.get("speed"), "eta": d.get("eta"), "frag": [fi, fc] if fc else None,
                              "item": self._item, "part": part, "post": False})
        elif d.get("status") == "finished":
            # 영상/음성을 따로 받는 경우 하나 끝날 때마다 옴. 마지막엔 합치기(ffmpeg)가 이어진다
            self.on_progress({"pct": 100.0, "done": d.get("total_bytes") or d.get("downloaded_bytes"), "total": None,
                              "speed": None, "eta": None, "frag": None, "item": self._item, "part": part, "post": True})


# ---------------------------------------------------------------- 기존 파일 매칭

class ChannelNotFound(ValueError):
    pass


class ExistingMatcher:
    """ID 없이 받아둔 기존 파일을 채널 영상과 맞춘다.

    1) 파일명에 [영상ID]가 있으면 그대로 사용
    2) 재생시간(±DUR_TOL초) + 파일명/제목에 공통으로 있는 아이디(영문/숫자 4자 이상)로 후보를 찾는다
    3) 후보가 여러 개이거나 이름 단서가 없으면, 파일의 몇 장면과 유튜브 저화질 스트림의 같은 시점
       장면을 dHash로 비교해 가장 비슷한 후보로 확정한다 (영상 전체는 받지 않음)
    결과는 리스트로 돌려주고, DB 등록은 사용자가 확인한 뒤 register()로 한다.
    """
    DUR_TOL = 1.5
    SAMPLE_POINTS = (0.2, 0.4, 0.6, 0.8)  # 앞뒤 공통 인트로/아웃트로를 피해서 샘플
    WINDOW = 2.0                           # 유튜브 쪽은 이 길이 구간의 프레임 중 가장 비슷한 것과 비교
    # 실측(kdance): 같은 영상 0.5~2.0, 다른 영상 20~34
    MAX_DIST = 8                           # 평균 해밍거리(0~64)가 이 이하이고
    MIN_MARGIN = 8                         # 2등 후보보다 이만큼 차이 나야 확정
    FAR_DIST = 16                          # 1등도 이 이상이면 '후보 없음' (불확실로 띄우지 않음)

    def __init__(self, archive, log=print):
        import shutil
        self.archive = archive
        self.log = log
        self.ffmpeg = shutil.which("ffmpeg")
        self.ffprobe = shutil.which("ffprobe")
        if not (self.ffmpeg and self.ffprobe):
            raise RuntimeError("ffmpeg/ffprobe를 찾을 수 없습니다 (PATH 확인)")
        self._stream_cache = {}
        self._remote_fp = {}  # 영상 ID -> [(시점, 해시)] 또는 None(실패)
        self._local_fp = {}   # (파일, 시점) -> [해시...]
        self.by_id = {}  # 지금까지 조회한 채널 영상 (후보 선택 창에서 사용)
        self.stop_flag = False

    # ---- 채널 영상 목록
    def channel_videos(self, text):
        kind, url = parse_input(text)
        if kind == "video_or_channel":
            kind, url = "channel", "https://www.youtube.com/@" + url  # 매칭은 채널만 받으므로 닉네임으로
        if kind != "channel":
            raise ValueError("채널(@닉네임, 닉네임, UC..., 채널 주소)을 넣어주세요")
        opts = Downloader._opts(extract_flat="in_playlist", ignore_no_formats_error=True)
        name, videos = None, {}
        for tab in ("videos", "shorts", "streams"):
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url + "/" + tab, download=False)
            except yt_dlp.utils.DownloadError:
                continue  # 탭 없음
            if name is None and (info.get("channel") or info.get("uploader")):
                name = info.get("channel") or info.get("uploader")
                self.last_folder = handle_folder(info)  # 다운로드할 때와 같은 폴더명 규칙
            for e in info.get("entries") or []:
                if e and e.get("id") and VIDEO_ID_RE.match(e["id"]):
                    videos[e["id"]] = {"id": e["id"], "title": e.get("title") or "", "duration": e.get("duration")}
        if name is None and not videos:
            raise ChannelNotFound("채널을 찾을 수 없음: " + text)
        return name, list(videos.values())

    # ---- 로컬 파일
    def probe_duration(self, path):
        import subprocess
        r = subprocess.run([self.ffprobe, "-v", "quiet", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", path], capture_output=True, text=True, timeout=60)
        try:
            return float(r.stdout.strip())
        except ValueError:
            return None

    STOP_TOKENS = {"highlight", "mp4", "1080p", "720p", "kbjcuts", "dance", "enhanced", "2024", "2025", "2026"}

    @staticmethod
    def _dates(s):
        """문자열 속 날짜를 'YYYYMMDD' 집합으로. 20260519 / 2026-05-19 / 2026.05.19 / 2026 05 19 / 05/19/2026"""
        out = set()
        s = s or ""
        for y, m, d in re.findall(r"(?<!\d)(20\d\d)[-._ ]?([01]\d)[-._ ]?([0-3]\d)(?!\d)", s):
            if 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                out.add(y + m + d)
        for m, d, y in re.findall(r"(?<!\d)([01]?\d)/([0-3]?\d)/(20\d\d)(?!\d)", s):
            if 1 <= int(m) <= 12 and 1 <= int(d) <= 31:
                out.add("%s%02d%02d" % (y, int(m), int(d)))
        return out

    @staticmethod
    def _tokens(s):
        """영문/숫자 아이디 후보. 'narang_421'처럼 밑줄이 든 아이디와,
        'KBJCuts_tnwl9630_2026'처럼 밑줄로 이어 붙인 경우의 각 조각을 모두 넣는다."""
        toks = set()
        for t in re.findall(r"[A-Za-z0-9_]{4,}", s or ""):
            t = t.lower()
            toks.add(t)
            toks.update(p for p in t.split("_") if len(p) >= 4)
        return toks - ExistingMatcher.STOP_TOKENS

    # ---- 프레임 비교
    @staticmethod
    def _dhash(px):
        """9x8 회색조 픽셀 -> 64비트 dHash"""
        h = 0
        for y in range(8):
            row = px[y * 9:(y + 1) * 9]
            for x in range(8):
                h = (h << 1) | (row[x] > row[x + 1])
        return h

    def _frames(self, src, start, length=None, headers=None):
        import subprocess
        cmd = [self.ffmpeg, "-v", "quiet"]
        if headers:
            cmd += ["-headers", "".join("%s: %s\r\n" % kv for kv in headers.items())]
        cmd += ["-ss", "%.2f" % max(start, 0), "-i", src]
        if length:
            cmd += ["-t", "%.2f" % length, "-vf", "fps=%d,scale=9:8:flags=area,format=gray" % self.FPS]
        else:
            cmd += ["-frames:v", "1", "-vf", "scale=9:8:flags=area,format=gray"]
        cmd += ["-f", "rawvideo", "-"]
        out = subprocess.run(cmd, capture_output=True, timeout=120).stdout
        return [self._dhash(out[i:i + 72]) for i in range(0, len(out) - 71, 72)]

    def _stream(self, vid):
        """비교용 저화질(360p 이하) 영상 스트림 URL과 헤더"""
        if vid not in self._stream_cache:
            opts = Downloader._opts()
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=False)
            fmts = [f for f in info.get("formats") or [] if f.get("vcodec") not in (None, "none")
                    and f.get("protocol") in ("https", "http") and (f.get("height") or 0) >= 144]
            if not fmts:
                raise RuntimeError("비교용 스트림 없음: " + vid)
            f = min(fmts, key=lambda f: abs((f.get("height") or 0) - 360))
            self._stream_cache[vid] = (f["url"], f.get("http_headers") or {})
        return self._stream_cache[vid]

    def remote_fingerprint(self, v):
        """유튜브 영상의 샘플 지점(영상 길이 × SAMPLE_POINTS) 장면 해시. 영상당 한 번만 받아 캐시.
        실패(나이 제한 등)도 캐시해서 같은 영상을 반복 시도하지 않는다."""
        from concurrent.futures import ThreadPoolExecutor
        vid = v["id"]
        if vid in self._remote_fp:
            return self._remote_fp[vid]
        saved = self.archive.get_fp(vid)
        if saved:
            self._remote_fp[vid] = saved
            return saved
        try:
            url, headers = self._stream(vid)

            def one_point(p):
                t = v["duration"] * p
                h = self._frames(url, t, headers=headers)
                return (t, h[0]) if h else None

            # 샘플 지점마다 ffmpeg를 동시에 (대부분 네트워크 대기 시간)
            with ThreadPoolExecutor(len(self.SAMPLE_POINTS)) as ex:
                fp = [x for x in ex.map(one_point, self.SAMPLE_POINTS) if x]
            self._remote_fp[vid] = fp or None
            if len(fp) == len(self.SAMPLE_POINTS):
                self.archive.set_fp(vid, fp)  # 모든 지점을 받은 경우만 저장
        except Exception as e:
            self.log("    %s 장면 가져오기 실패: %s" % (vid, explain_error(e).splitlines()[0][:150]))
            self._remote_fp[vid] = None
        return self._remote_fp[vid]

    def prefetch(self, videos):
        """여러 후보 영상의 장면을 동시에 받아 둔다"""
        from concurrent.futures import ThreadPoolExecutor
        todo = [v for v in videos if v["id"] not in self._remote_fp]
        if todo:
            with ThreadPoolExecutor(min(4, len(todo))) as ex:
                list(ex.map(self.remote_fingerprint, todo))

    FPS = 8  # _frames()의 구간 추출 fps

    def load_local(self, path, cands):
        """후보들의 비교 시점을 모두 덮는 구간만 파일에서 한 번에 꺼내 둔다.
        (후보 길이가 ±DUR_TOL 안이라 샘플 지점마다 구간이 몇 초밖에 안 됨)"""
        spans = []
        for p in self.SAMPLE_POINTS:
            ts = [v["duration"] * p for v in cands]
            start = max(min(ts) - self.WINDOW / 2, 0)
            spans.append((start, max(ts) + self.WINDOW / 2))
        frames = self._local_fp.get(path, [])
        for start, end in spans:
            hs = self._frames(path, start, end - start)
            frames.extend((start + k / self.FPS, h) for k, h in enumerate(hs))
        self._local_fp = {path: frames}  # 파일 하나 분량만 유지 (같은 파일이면 이어 붙임)

    def frame_distance(self, path, v):
        """파일과 유튜브 영상의 평균 장면 거리 (작을수록 같음, 0~64).
        유튜브 쪽 한 장면과 파일의 같은 시점 앞뒤 WINDOW초 장면들 중 가장 가까운 것을 비교."""
        fp = self.remote_fingerprint(v)
        if not fp:
            raise RuntimeError("유튜브 장면 없음")
        frames = self._local_fp.get(path, [])
        if not all(any(abs(ft - t) <= self.WINDOW / 2 for ft, _ in frames) for t, _ in fp):
            self.load_local(path, [v])  # 미리 꺼내 둔 구간 밖이면 이 후보 구간만 추가로
            frames = self._local_fp[path]
        dists = []
        for t, h in fp:
            local = [x for ft, x in frames if abs(ft - t) <= self.WINDOW / 2]
            if local:
                dists.append(min(bin(h ^ x).count("1") for x in local))
        if not dists:
            raise RuntimeError("파일 프레임 추출 실패")
        return sum(dists) / len(dists)

    # ---- 매칭
    def match(self, channel_text, folder, missing_ok=False):
        """결과 리스트: dict(path, name, duration, status, video_id, title, candidates, note)
        status: 'id'(파일명 ID) / 'name'(시간+이름 단일 후보) / 'frame'(프레임 비교로 확정)
                / 'unsure'(사용자 선택 필요) / 'none'(후보 없음) / 'conflict'(다른 파일과 같은 영상)
        missing_ok: 채널이 없어도 파일명에 ID가 있는 파일은 처리"""
        self.channel_missing = False
        try:
            channel, videos = self.channel_videos(channel_text)
        except ChannelNotFound:
            if not missing_ok:
                raise
            channel, videos = None, []
            self.channel_missing = True
            self.log("채널 %s 없음 → 파일명에 ID가 있는 파일만 처리" % channel_text)
        self.log("채널 '%s' 영상 %d개" % (channel, len(videos)))
        for v in videos:
            v["channel"] = channel
        return self.match_files(self._media_files(folder), videos)

    def match_ids(self, folder):
        """채널 없이: 파일명에 [영상ID]가 있는 파일만 확인 (예전 '기존 파일 DB 등록'을 대신함).
        영상마다 실제 채널/제목을 조회하고, 이미 등록된 영상과 같은 파일·충돌도 표시한다"""
        files = [f for f in self._media_files(folder) if FILE_ID_RE.search(os.path.basename(f))]
        self.log("파일명에 ID가 있는 파일 %d개" % len(files))
        return self.match_files(files, [])

    @staticmethod
    def _media_files(folder):
        files = []
        for root, dirs, names in os.walk(folder):
            dirs[:] = [x for x in dirs if x != PARTIAL_DIR]
            for n in sorted(names):
                if os.path.splitext(n)[1].lower() in MEDIA_EXTS:
                    files.append(os.path.join(root, n))
        return files

    def match_files(self, files, videos):
        """파일들을 videos(여러 채널이 섞여도 됨, 각 dict에 'channel')와 매칭.
        DB에 이미 있는 영상도 후보에 넣어서, 같은 영상을 또 갖고 있는 파일은 'indb'(중복 파일)로 표시."""
        by_id = {v["id"]: v for v in videos}
        pool = [v for v in videos if v["duration"]]
        self.log("후보 영상 %d개 (이미 DB에 있는 %d개 포함 - 중복 파일 확인용)"
                 % (len(pool), sum(1 for v in pool if self.archive.has_id(v["id"]))))

        results = []
        files = [f for f in files if not self.archive.has_path(f)]
        self.log("DB에 등록 안 된 파일 %d개 확인 중..." % len(files))

        for i, path in enumerate(files, 1):
            if self.stop_flag:
                break
            name = os.path.basename(path)
            r = {"path": path, "name": name, "duration": None, "status": "none", "video_id": None,
                 "title": "", "candidates": [], "note": "", "channel": None}
            results.append(r)

            m = FILE_ID_RE.search(name)
            if m:
                vid = m.group(1)
                note = "파일명에 ID 있음"
                if vid in by_id:
                    note += " (%s 채널 영상)" % by_id[vid]["channel"]
                    r["title"] = by_id[vid]["title"]
                    r["channel"] = by_id[vid]["channel"]
                else:
                    # 다른 채널 영상일 수 있으므로 실제 채널명/제목을 조회해서 기록
                    try:
                        with yt_dlp.YoutubeDL(Downloader._opts()) as ydl:
                            info = ydl.extract_info("https://www.youtube.com/watch?v=" + vid, download=False)
                        r["channel"] = info.get("channel") or info.get("uploader")
                        r["title"] = info.get("title") or ""
                        note += " (다른 채널: %s)" % r["channel"]
                    except Exception as e:
                        # 삭제/비공개/계정 정지 등. 그래도 ID는 확실하므로 등록 대상으로 둔다
                        r["channel"] = None
                        reason = str(e).splitlines()[0].split(": ", 2)[-1]
                        note += " (이 채널 목록에 없음, 유튜브에서 볼 수 없음: %s)" % reason
                r.update(status="id", video_id=vid, note=note)
                self._mark_indb(r)
                continue

            dur = self.probe_duration(path)
            r["duration"] = dur
            if not dur:
                r["note"] = "재생시간 읽기 실패"
                continue
            if not pool:
                r["note"] = "비교할 채널 영상 없음"
                continue
            near = [v for v in pool if abs(v["duration"] - dur) <= self.DUR_TOL]
            # 파일명과 제목에 둘 다 날짜가 있는데 겹치는 날짜가 없으면 다른 영상
            fdates = self._dates(name)
            if fdates:
                near = [v for v in near if not self._dates(v["title"]) or self._dates(v["title"]) & fdates]
            toks = self._tokens(os.path.splitext(name)[0])
            named = [v for v in near if self._tokens(v["title"]) & toks]
            cands = named or near
            r["candidates"] = [v["id"] for v in cands]
            if not cands:
                continue
            if len(named) == 1:
                # 시간+이름 후보가 하나여도 장면으로 한 번 더 확인 (같은 BJ의 비슷한 길이 영상일 수 있음)
                v = named[0]
                self.load_local(path, [v])
                try:
                    d = self.frame_distance(path, v)
                except Exception:
                    d = None  # 장면을 못 가져오면(나이 제한 등) 시간+이름만으로 판단
                if d is None or d <= self.MAX_DIST:
                    r.update(status="name", video_id=v["id"], title=v["title"], channel=v["channel"],
                             note="시간+이름 일치" + (" + 장면 확인 %.1f" % d if d is not None else " (장면 확인 못함)"))
                    self._mark_indb(r)
                elif d >= self.FAR_DIST:
                    r["note"] = "시간+이름은 맞지만 장면이 다름: %s=%.1f" % (v["id"], d)
                else:
                    r.update(status="unsure", video_id=v["id"], title=v["title"], channel=v["channel"],
                             note="시간+이름 일치, 장면 애매: %s=%.1f" % (v["id"], d))
                continue

            # 후보 여러 개 또는 이름 단서 없음 -> 프레임 비교
            self.log("  (%d/%d) 프레임 비교: %s (후보 %d개)" % (i, len(files), name, len(cands)))
            self.prefetch(cands)
            self.load_local(path, cands)
            scores = []
            for v in cands:
                try:
                    scores.append((self.frame_distance(path, v), v))
                except Exception:
                    pass  # 장면을 못 가져온 후보(나이 제한 등)는 비교에서 빠짐 (로그는 prefetch에서)
            scores.sort(key=lambda s: s[0])
            r["scores"] = {v["id"]: round(d, 1) for d, v in scores}
            failed = len(cands) - len(scores)
            if scores:
                best_d, best = scores[0]
                second_d = scores[1][0] if len(scores) > 1 else 64
                detail = ", ".join("%s=%.1f" % (v["id"], d) for d, v in scores[:3])
                if len(scores) > 3:
                    detail += " 외 %d개" % (len(scores) - 3)
                if failed:
                    detail += " / 장면을 못 가져온 후보 %d개(나이 제한 등)" % failed
                if best_d <= self.MAX_DIST and second_d - best_d >= self.MIN_MARGIN:
                    r.update(status="frame", video_id=best["id"], title=best["title"], channel=best["channel"],
                             note="프레임 비교: " + detail)
                    self._mark_indb(r)
                elif best_d >= self.FAR_DIST:
                    # 가장 비슷한 후보도 다른 영상 수준 -> 이 채널에 없는 영상
                    r["note"] = "재생시간 맞는 후보는 있지만 장면이 다름: " + detail
                else:
                    r.update(status="unsure", video_id=best["id"], title=best["title"], channel=best["channel"],
                             note="불확실: " + detail)
            else:
                r.update(status="unsure", note="프레임 비교 실패")

        self.mark_conflicts(results)
        for r in results:
            r["title"] = r["title"] or by_id.get(r["video_id"] or "", {}).get("title", "")
        self.by_id.update(by_id)
        return results

    def _mark_indb(self, r):
        """확정된 영상이 이미 DB에 다른 파일로 등록돼 있으면 '중복 파일'로 바꾼다"""
        if not self.archive.has_id(r["video_id"]):
            return
        with self.archive.lock:
            row = self.archive.db.execute("SELECT filepath FROM videos WHERE video_id=?",
                                          (r["video_id"],)).fetchone()
        r["status"] = "indb"
        r["note"] = "이미 등록된 영상과 같은 파일 (%s) — %s" % (row[0] if row and row[0] else "경로 없음", r["note"])

    @staticmethod
    def mark_conflicts(results):
        """확정된 파일 둘 이상이 같은 영상에 붙으면 충돌로 표시 (자동 등록 안 함).
        불확실 후보가 다른 파일에 확정된 영상을 가리키면, 그 후보는 틀린 것이므로 '후보 없음'으로 내린다."""
        confirmed = {}
        for r in results:
            if r["video_id"] and r["status"] in ("id", "name", "frame", "conflict"):
                confirmed.setdefault(r["video_id"], []).append(r)
        for vid, rs in confirmed.items():
            if len(rs) > 1:
                for r in rs:
                    r["status"] = "conflict"
                    r["note"] = "같은 영상에 파일 %d개: " % len(rs) + ", ".join(
                        os.path.join(os.path.basename(os.path.dirname(x["path"])), x["name"])
                        for x in rs if x is not r)
        for r in results:
            if r["status"] == "unsure" and r["video_id"] in confirmed:
                other = confirmed[r["video_id"]][0]
                r["note"] = "가장 비슷한 후보 %s는 다른 파일(%s)에 확정됨 — %s" % (
                    r["video_id"], other["name"], r["note"])
                r.update(status="none", video_id=None, title="", channel=None)

    def match_all(self, out_root):
        """저장 폴더 아래 '모든' 파일을, 하위 폴더 이름마다 '@폴더명'으로 찾은 '모든' 채널의 영상과 비교.
        (파일이 어느 폴더에 있든 상관없이 전체 채널 영상 중에서 찾음)
        반환: (결과 리스트, [(폴더명, 채널을 못 찾은 이유)])"""
        skipped, pool = [], {}
        subdirs = sorted(d for d in os.listdir(out_root) if os.path.isdir(os.path.join(out_root, d)))
        for n, d in enumerate(subdirs, 1):
            if self.stop_flag:
                break
            handle = "@" + d
            self.log("[채널 %d/%d] %s" % (n, len(subdirs), handle))
            if not HANDLE_RE.match(d):
                skipped.append((d, "핸들로 쓸 수 없는 폴더명"))  # 공백/괄호/특수문자
                continue
            try:
                name, videos = self.channel_videos(handle)
            except ChannelNotFound:
                skipped.append((d, "채널 없음"))
                continue
            except Exception as e:
                skipped.append((d, "오류: " + str(e).splitlines()[0][:120]))
                continue
            for v in videos:
                v["channel"] = name
                v["source"] = handle
                pool.setdefault(v["id"], v)
            self.log("    '%s' 영상 %d개" % (name, len(videos)))
        self.log("채널 %d개에서 영상 %d개 수집. 전체 파일과 비교합니다." % (len(subdirs) - len(skipped), len(pool)))
        results = self.match_files(self._media_files(out_root), list(pool.values()))
        for r in results:
            r["source"] = (pool.get(r["video_id"] or "") or {}).get("source")
        return results, skipped

    AUTO_OK = ("id", "name", "frame")

    def register(self, rows):
        """확인된 행을 DB에 등록 (SHA-256 계산 포함)"""
        n = 0
        for r in rows:
            if not r.get("video_id") or self.archive.has_id(r["video_id"]):
                continue
            self.log("  등록: %s -> %s" % (r["name"], r["video_id"]))
            self.archive.add(r["video_id"], sha256_of(r["path"]), r.get("title") or r["name"],
                             r.get("channel"), os.path.normpath(r["path"]))
            n += 1
        return n


# ---------------------------------------------------------------- GUI

def open_db_editor(parent, out_root):
    """downloads.db 보기/수정 창. 셀을 더블클릭하면 값 수정."""
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog

    os.makedirs(out_root, exist_ok=True)
    db_path = os.path.join(out_root, "downloads.db")
    archive = Archive(db_path)

    win = tk.Toplevel(parent)
    win.title("DB 편집 - " + db_path)
    win.geometry("1000x520")

    top = tk.Frame(win)
    top.pack(fill="x", padx=8, pady=6)
    tk.Label(top, text="검색(ID/제목/채널/경로):").pack(side="left")
    kw_var = tk.StringVar()
    kw_entry = tk.Entry(top, textvariable=kw_var, width=30)
    kw_entry.pack(side="left", padx=4)
    count_var = tk.StringVar()
    tk.Label(top, textvariable=count_var).pack(side="right")

    frame = tk.Frame(win)
    frame.pack(fill="both", expand=True, padx=8)
    widths = {"video_id": 110, "sha256": 120, "title": 280, "channel": 120, "filepath": 260, "added_at": 140}
    tree = ttk.Treeview(frame, columns=Archive.COLUMNS, show="headings", selectmode="extended")
    for c in Archive.COLUMNS:
        tree.heading(c, text=c, command=lambda c=c: sort_by(c))
        tree.column(c, width=widths[c], anchor="w")
    ysb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    xsb = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ysb.grid(row=0, column=1, sticky="ns")
    xsb.grid(row=1, column=0, sticky="ew")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)

    # 열 제목을 누르면 그 열로 정렬 (한 번 더 누르면 반대로). 빈 값은 항상 맨 아래
    sort = {"col": None, "desc": False}

    def sort_by(col):
        sort["desc"] = not sort["desc"] if sort["col"] == col else False
        sort["col"] = col
        for c in Archive.COLUMNS:
            tree.heading(c, text=c + ((" ▼" if sort["desc"] else " ▲") if c == col else ""))
        refresh()

    def sorted_rows(rows):
        if not sort["col"]:
            return rows  # 기본: 최근 추가순
        i = Archive.COLUMNS.index(sort["col"])
        filled = [r for r in rows if r[i] not in (None, "")]
        empty = [r for r in rows if r[i] in (None, "")]
        # 숫자는 숫자로 비교 (영상 9 < 영상 10)
        filled.sort(key=lambda r: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", str(r[i]).lower())],
                    reverse=sort["desc"])
        return filled + empty

    def refresh(*_):
        tree.delete(*tree.get_children())
        rows = sorted_rows(archive.rows(kw_var.get().strip()))
        for r in rows:
            tree.insert("", "end", iid=r[0], values=["" if v is None else v for v in r])
        count_var.set("%d개" % len(rows))

    kw_entry.bind("<Return>", refresh)
    tk.Button(top, text="검색", command=refresh).pack(side="left")

    def edit_cell(event):
        if tree.identify_region(event.x, event.y) != "cell":
            return
        iid = tree.identify_row(event.y)
        col_index = int(tree.identify_column(event.x)[1:]) - 1
        column = Archive.COLUMNS[col_index]
        x, y, w, h = tree.bbox(iid, "#%d" % (col_index + 1))
        entry = tk.Entry(tree)
        entry.insert(0, tree.set(iid, column))
        entry.select_range(0, "end")
        entry.place(x=x, y=y, width=max(w, 200), height=h)
        entry.focus_set()

        def save(_=None):
            if not entry.winfo_exists():  # Enter 후 FocusOut이 한 번 더 올 수 있음
                return
            value = entry.get().strip()
            entry.destroy()
            if value == tree.set(iid, column):
                return
            try:
                archive.update_field(iid, column, value)
            except Exception as e:
                messagebox.showerror("수정 실패", str(e), parent=win)
            refresh()

        entry.bind("<Return>", save)
        entry.bind("<FocusOut>", save)
        entry.bind("<Escape>", lambda _: entry.destroy())

    tree.bind("<Double-1>", edit_cell)

    def delete_selected(_=None):
        sel = tree.selection()
        if not sel:
            return
        if messagebox.askyesno("기록 삭제", "%d개 기록을 삭제할까요?\n(영상 파일은 지우지 않고, 다음에 다시 받을 수 있게 됩니다)"
                               % len(sel), parent=win):
            archive.delete(sel)
            refresh()

    def add_id():
        text = simpledialog.askstring("ID 추가", "다운로드하지 않을 영상 ID(11자리) 또는 영상 주소:", parent=win)
        if not text:
            return
        try:
            kind, url = parse_input(text)
            if kind == "video_or_channel":
                kind, url = "video", "https://www.youtube.com/watch?v=" + url  # 여기서는 영상 ID
            if kind != "video":
                raise ValueError("영상 하나의 ID/주소만 넣을 수 있습니다.")
            archive.add_manual(url.rsplit("=", 1)[1])
        except Exception as e:
            messagebox.showerror("추가 실패", str(e), parent=win)
        refresh()

    def clean_missing():
        # 폴더/파일 이름만 바뀐 기록이 지워지지 않도록 먼저 경로를 다시 찾는다
        fixed, left = archive.relink(out_root, lambda s: None)
        if not left:
            messagebox.showinfo("정리", "경로를 고친 기록 %d개, 삭제할 기록 없음" % fixed, parent=win)
            refresh()
            return
        if messagebox.askyesno("정리", "경로를 고친 기록 %d개\n파일을 끝내 못 찾은 기록 %d개를 삭제할까요?\n"
                               "(삭제하면 그 영상은 다음에 다시 받게 됩니다)" % (fixed, len(left)), parent=win):
            archive.delete(left)
        refresh()

    def open_location():
        sel = tree.selection()
        if not sel:
            # 선택한 행이 없으면 저장 폴더를 연다
            os.startfile(out_root)
            if not tree.get_children():
                messagebox.showinfo("열기", "DB에 기록이 없어 저장 폴더를 열었습니다.\n" + out_root, parent=win)
            return
        path = os.path.normpath(tree.set(sel[0], "filepath")) if tree.set(sel[0], "filepath") else ""
        if path and os.path.isfile(path):
            import subprocess
            # explorer는 /select,"경로" 를 한 덩어리로 받아야 공백/대괄호가 있는 경로도 제대로 연다
            subprocess.Popen('explorer /select,"%s"' % path)
        else:
            folder = os.path.dirname(path) if path else ""
            if not (folder and os.path.isdir(folder)):
                folder = os.path.join(out_root, safe_folder_name(tree.set(sel[0], "channel")))
            if not os.path.isdir(folder):
                folder = out_root
            os.startfile(folder)
            messagebox.showinfo("열기", "파일이 없어 폴더를 열었습니다.\n" + folder, parent=win)

    tree.bind("<Delete>", delete_selected)
    bottom = tk.Frame(win)
    bottom.pack(fill="x", padx=8, pady=6)
    tk.Button(bottom, text="새로고침", command=refresh).pack(side="left")
    tk.Button(bottom, text="선택 기록 삭제 (Del)", command=delete_selected).pack(side="left", padx=4)
    tk.Button(bottom, text="ID 직접 추가", command=add_id).pack(side="left")
    tk.Button(bottom, text="경로 다시 찾기 / 파일 없는 기록 정리", command=clean_missing).pack(side="left", padx=4)
    tk.Button(bottom, text="파일 위치 열기", command=open_location).pack(side="left")
    tk.Label(bottom, text="셀 더블클릭 = 수정 · 열 제목 클릭 = 정렬").pack(side="right")

    refresh()


MATCH_STATUS = {"id": "파일명 ID", "name": "시간+이름", "frame": "프레임 확정",
                "unsure": "불확실", "none": "후보 없음", "conflict": "충돌", "indb": "중복 파일"}


def open_match_window(parent, out_root):
    """기존 파일 ↔ 채널 영상 매칭 후, 확인한 것만 DB 등록"""
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    os.makedirs(out_root, exist_ok=True)
    archive = Archive(os.path.join(out_root, "downloads.db"))

    win = tk.Toplevel(parent)
    win.title("기존 파일 매칭 - " + out_root)
    win.geometry("1150x600")

    top = tk.Frame(win)
    top.pack(fill="x", padx=8, pady=6)
    tk.Label(top, text="채널(@닉네임/UC...):").grid(row=0, column=0, sticky="w")
    ch_var = tk.StringVar()
    tk.Entry(top, textvariable=ch_var, width=30).grid(row=0, column=1, sticky="w", padx=4)
    tk.Label(top, text="기존 파일 폴더:").grid(row=1, column=0, sticky="w")
    folder_var = tk.StringVar()
    tk.Entry(top, textvariable=folder_var, width=80).grid(row=1, column=1, sticky="we", padx=4)
    tk.Button(top, text="찾기", command=lambda: folder_var.set(
        filedialog.askdirectory(initialdir=out_root, parent=win) or folder_var.get())).grid(row=1, column=2)
    tk.Label(top, text="(비워두면 저장폴더\\@닉네임의 닉네임)").grid(row=1, column=3, sticky="w")
    tk.Label(top, text="채널을 비우고 폴더만 넣으면: 파일명에 [영상ID]가 있는 파일만 확인", fg="gray"
             ).grid(row=0, column=2, columnspan=2, sticky="w")
    top.columnconfigure(1, weight=1)

    cols = ("chk", "status", "folder", "name", "duration", "video_id", "title", "note")
    heads = {"chk": "✔", "status": "상태", "folder": "폴더 / 채널", "name": "파일", "duration": "길이",
             "video_id": "영상 ID", "title": "유튜브 제목", "note": "비고"}
    widths = {"chk": 30, "status": 80, "folder": 130, "name": 300, "duration": 60, "video_id": 100,
              "title": 230, "note": 260}
    VIDEO_ID_COL = "#%d" % (cols.index("video_id") + 1)
    frame = tk.Frame(win)
    frame.pack(fill="both", expand=True, padx=8)
    tree = ttk.Treeview(frame, columns=cols, show="headings", selectmode="browse")
    for c in cols:
        tree.heading(c, text=heads[c])
        tree.column(c, width=widths[c], anchor="center" if c in ("chk", "duration") else "w",
                    stretch=c in ("name", "title", "note"))
    ysb = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
    tree.configure(yscrollcommand=ysb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    ysb.grid(row=0, column=1, sticky="ns")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    for st, color in (("unsure", "#fff3cd"), ("conflict", "#f8d7da"), ("none", "#eeeeee"), ("indb", "#d9e8fb")):
        tree.tag_configure(st, background=color)

    log_var = tk.StringVar(value="채널과 폴더를 넣고 '매칭 시작'을 누르세요. ✔ 칸 클릭 = 선택/해제, 영상 ID 더블클릭 = 후보 선택")
    tk.Label(win, textvariable=log_var, anchor="w").pack(fill="x", padx=8)

    state = {"rows": [], "matcher": None, "checked": set()}

    def log(msg):
        root_after(lambda: log_var.set(msg))

    import queue
    ui_queue = queue.Queue()

    def root_after(fn):
        # 작업 스레드에서는 Tk를 직접 만지지 않고, 메인 스레드가 큐에서 꺼내 실행
        ui_queue.put(fn)

    def poll_queue():
        try:
            while True:
                ui_queue.get_nowait()()
        except queue.Empty:
            pass
        if win.winfo_exists():
            win.after(100, poll_queue)

    win.after(100, poll_queue)

    def render():
        tree.delete(*tree.get_children())
        for i, r in enumerate(state["rows"]):
            iid = str(i)
            folder = os.path.basename(os.path.dirname(r["path"]))
            if r.get("source") and r.get("channel"):
                folder += " / " + r["channel"]
            tree.insert("", "end", iid=iid, tags=(r["status"],), values=(
                "✔" if iid in state["checked"] else "", MATCH_STATUS[r["status"]], folder, r["name"],
                "%.1f" % r["duration"] if r["duration"] else "", r["video_id"] or "", r["title"], r["note"]))
        ok = sum(1 for r in state["rows"] if r["status"] in ExistingMatcher.AUTO_OK)
        log_var.set("파일 %d개 | 확정 %d | 선택됨 %d | 불확실/충돌/없음은 직접 확인하세요"
                    % (len(state["rows"]), ok, len(state["checked"])))

    def worker(ch, folder):
        try:
            m = ExistingMatcher(archive, log)
            state["matcher"] = m
            if not ch:
                if not os.path.isdir(folder):
                    raise ValueError("채널을 비우면 폴더를 넣어야 합니다 (파일명 ID 확인)")
                set_result(m.match_ids(folder))
                return
            if not folder:
                m.channel_videos(ch)
                folder = os.path.join(out_root, safe_folder_name(m.last_folder))
                root_after(lambda: folder_var.set(folder))
            if not os.path.isdir(folder):
                raise ValueError("폴더가 없습니다: " + folder)
            set_result(m.match(ch, folder))
        except Exception as e:
            msg = str(e).splitlines()[0]
            root_after(lambda: messagebox.showerror("매칭 실패", msg, parent=win))
            log("실패: " + msg)
        finally:
            root_after(lambda: start_btn.configure(state="normal"))

    def set_result(rows):
        state["rows"] = rows
        state["checked"] = {str(i) for i, r in enumerate(rows) if r["status"] in ExistingMatcher.AUTO_OK
                            and not archive.has_id(r["video_id"])}
        root_after(render)

    def worker_all():
        try:
            m = ExistingMatcher(archive, log)
            state["matcher"] = m
            rows, skipped = m.match_all(out_root)
            set_result(rows)
            if skipped:
                text = "\n".join("- %s: %s" % s for s in skipped)
                root_after(lambda: show_skipped(text, len(skipped)))
        except Exception as e:
            msg = str(e).splitlines()[0]
            root_after(lambda: messagebox.showerror("매칭 실패", msg, parent=win))
        finally:
            root_after(lambda: (start_btn.configure(state="normal"), all_btn.configure(state="normal")))

    def show_skipped(text, n):
        dlg = tk.Toplevel(win)
        dlg.title("건너뛴 폴더 %d개" % n)
        box = tk.Text(dlg, width=100, height=min(25, n + 2))
        box.insert("1.0", "아래 폴더명으로는 '@폴더명' 채널을 찾지 못해 비교 대상 채널에서 빠졌습니다.\n"
                          "(그 폴더 안의 파일들은 다른 폴더명 채널들과는 비교되었습니다)\n"
                          "필요하면 위쪽 입력칸에 실제 채널(@핸들)과 폴더를 넣고 '매칭 시작'으로 따로 매칭하세요.\n\n"
                          + text)
        box.configure(state="disabled")
        box.pack(padx=8, pady=8, fill="both", expand=True)

    def start_all():
        if not messagebox.askyesno("전체 폴더 매칭",
                                   "하위 폴더 이름마다 '@폴더명' 채널을 찾은 뒤,\n"
                                   "저장 폴더 안의 모든 파일을 그 채널들의 모든 영상과 비교합니다.\n"
                                   "(이미 등록된 영상과 같은 파일은 '중복 파일'로 표시)\n\n" + out_root +
                                   "\n\n파일이 많으면 오래 걸릴 수 있습니다. 시작할까요?", parent=win):
            return
        start_btn.configure(state="disabled")
        all_btn.configure(state="disabled")
        state["rows"], state["checked"] = [], set()
        render()
        threading.Thread(target=worker_all, daemon=True).start()

    def start():
        ch = ch_var.get().strip()
        if not ch and not folder_var.get().strip():
            messagebox.showinfo("매칭", "채널을 입력하세요. (파일명 ID만 확인하려면 채널을 비우고 폴더를 넣으세요)", parent=win)
            return
        start_btn.configure(state="disabled")
        state["rows"], state["checked"] = [], set()
        render()
        threading.Thread(target=worker, args=(ch, folder_var.get().strip()), daemon=True).start()

    def on_click(event):
        if tree.identify_region(event.x, event.y) != "cell" or tree.identify_column(event.x) != "#1":
            return
        iid = tree.identify_row(event.y)
        if not state["rows"][int(iid)]["video_id"]:
            return
        state["checked"].symmetric_difference_update({iid})
        tree.set(iid, "chk", "✔" if iid in state["checked"] else "")
        render_status()

    def render_status():
        log_var.set("선택됨 %d개" % len(state["checked"]))

    def choose_candidate(event):
        iid = tree.identify_row(event.y)
        if not iid or tree.identify_column(event.x) != VIDEO_ID_COL:
            return
        r = state["rows"][int(iid)]
        m = state["matcher"]
        if not r["candidates"]:
            messagebox.showinfo("후보", "재생시간이 맞는 채널 영상이 없습니다.", parent=win)
            return
        dlg = tk.Toplevel(win)
        dlg.title("후보 선택 - " + r["name"])
        dlg.transient(win)
        lb = tk.Listbox(dlg, width=110, height=min(12, len(r["candidates"]) + 1))
        scores = r.get("scores", {})
        options = r["candidates"] + [None]
        for vid in r["candidates"]:
            v = m.by_id.get(vid, {})
            sc = " | 프레임 거리 %.1f" % scores[vid] if vid in scores else ""
            lb.insert("end", "%s | %ss | %s%s" % (vid, v.get("duration"), v.get("title", ""), sc))
        lb.insert("end", "(매칭 안 함)")
        lb.pack(padx=8, pady=8)
        if r["video_id"] in options:
            lb.selection_set(options.index(r["video_id"]))

        def ok():
            sel = lb.curselection()
            if sel:
                vid = options[sel[0]]
                r["video_id"] = vid
                r["title"] = m.by_id.get(vid, {}).get("title", "") if vid else ""
                r["note"] = (r["note"] + " / 직접 선택").lstrip(" /")
                if vid:
                    state["checked"].add(iid)
                else:
                    state["checked"].discard(iid)
                render()
            dlg.destroy()

        tk.Button(dlg, text="확인", width=10, command=ok).pack(pady=(0, 8))
        lb.bind("<Double-1>", lambda _: ok())

    def register():
        rows = [state["rows"][int(i)] for i in sorted(state["checked"], key=int)]
        vids = [r["video_id"] for r in rows]
        dup = {v for v in vids if vids.count(v) > 1}
        if dup:
            messagebox.showerror("등록", "같은 영상 ID가 여러 파일에 선택됨: " + ", ".join(dup), parent=win)
            return
        if not rows or not messagebox.askyesno("DB 등록", "%d개 파일을 DB에 등록할까요?\n(파일 해시 계산 때문에 시간이 걸릴 수 있습니다)"
                                               % len(rows), parent=win):
            return
        reg_btn.configure(state="disabled")

        def job():
            try:
                n = state["matcher"].register(rows)
                root_after(lambda: messagebox.showinfo("DB 등록", "%d개 등록 완료" % n, parent=win))
                done = {str(i) for i, r in enumerate(state["rows"]) if r in rows}
                state["checked"] -= done
                for i in done:
                    state["rows"][int(i)]["note"] = "등록됨"
                root_after(render)
            finally:
                root_after(lambda: reg_btn.configure(state="normal"))
        threading.Thread(target=job, daemon=True).start()

    def stop():
        if state["matcher"]:
            state["matcher"].stop_flag = True

    tree.bind("<Button-1>", on_click)
    tree.bind("<Double-1>", choose_candidate)
    bottom = tk.Frame(win)
    bottom.pack(fill="x", padx=8, pady=6)
    start_btn = tk.Button(bottom, text="매칭 시작", width=12, command=start)
    start_btn.pack(side="left")
    tk.Button(bottom, text="중지", width=8, command=stop).pack(side="left", padx=4)
    all_btn = tk.Button(bottom, text="저장 폴더 전체 매칭 (폴더명 = @채널)", command=start_all)
    all_btn.pack(side="left", padx=(16, 0))
    reg_btn = tk.Button(bottom, text="선택 항목 DB 등록", command=register)
    reg_btn.pack(side="right")
    return win


def run_gui():
    import tkinter as tk
    from tkinter import filedialog, scrolledtext, messagebox

    root = tk.Tk()
    root.title("유튜브 다운로더 (중복 방지)")
    root.geometry("900x560")

    tk.Label(root, text="영상 주소 / 채널(@닉네임 또는 닉네임, UC...) / 재생목록 주소 / X 게시물 주소  — 한 줄에 하나씩").pack(anchor="w", padx=8, pady=(8, 0))
    inp = scrolledtext.ScrolledText(root, height=6)
    inp.pack(fill="x", padx=8)

    # DB에 등록된 채널에서 골라 입력칸에 추가
    from tkinter import ttk
    chrow = tk.Frame(root)
    chrow.pack(fill="x", padx=8, pady=(4, 0))
    tk.Label(chrow, text="DB 등록 채널:").pack(side="left")
    ch_var = tk.StringVar()
    ch_box = ttk.Combobox(chrow, textvariable=ch_var, state="readonly")
    ch_box.pack(side="left", fill="x", expand=True, padx=4)
    ch_names = {}  # 표시 문자열 -> 채널명
    NO_CHANNEL = "(선택 안 함)"

    def load_channels():
        ch_names.clear()
        try:
            d = out_var.get().strip()
            path = os.path.join(d, "downloads.db")
            if os.path.isfile(path):
                arc = Archive(path)
                try:
                    for name, cnt in arc.channel_names():
                        ch_names["%s  (%d개)" % (name, cnt)] = name
                finally:
                    arc.db.close()
        except Exception as e:
            log("채널 목록을 읽지 못했습니다: %s" % e)
        ch_box["values"] = [NO_CHANNEL] + list(ch_names)
        ch_var.set(NO_CHANNEL)

    tk.Button(chrow, text="새로고침", command=lambda: load_channels()).pack(side="left", padx=(4, 0))

    row = tk.Frame(root)
    row.pack(fill="x", padx=8, pady=6)
    settings = load_settings()
    tk.Label(row, text="저장 폴더:").pack(side="left")
    out_var = tk.StringVar(value=settings.get("out_root") or DEFAULT_OUT)
    tk.Entry(row, textvariable=out_var).pack(side="left", fill="x", expand=True, padx=4)

    def browse_out():
        d = filedialog.askdirectory(initialdir=out_var.get() if os.path.isdir(out_var.get()) else None)
        if d:
            out_var.set(os.path.normpath(d))
            persist()
            load_channels()
    tk.Button(row, text="찾기", command=browse_out).pack(side="left")

    def open_out():
        d = os.path.normpath(out_var.get().strip() or DEFAULT_OUT)
        if not os.path.isdir(d):
            if not messagebox.askyesno("폴더 열기", "폴더가 아직 없습니다. 만들고 열까요?\n" + d):
                return
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                messagebox.showerror("폴더 열기", "폴더를 만들 수 없습니다.\n%s" % e)
                return
        try:
            os.startfile(d)
        except OSError as e:
            messagebox.showerror("폴더 열기", "폴더를 열 수 없습니다.\n%s" % e)
    tk.Button(row, text="폴더 열기", command=open_out).pack(side="left", padx=(4, 0))

    opt = tk.Frame(root)
    opt.pack(fill="x", padx=8)
    shorts_var = tk.BooleanVar(value=settings.get("shorts", False))
    streams_var = tk.BooleanVar(value=settings.get("streams", False))
    tk.Checkbutton(opt, text="채널: 쇼츠 포함", variable=shorts_var).pack(side="left")
    tk.Checkbutton(opt, text="채널: 라이브 다시보기 포함", variable=streams_var).pack(side="left")
    age_var = tk.BooleanVar(value=settings.get("age_only", False))
    tk.Checkbutton(opt, text="성인 인증(나이 제한) 영상만 받기 — 쿠키 필요", variable=age_var).pack(side="left", padx=(12, 0))

    kw = tk.Frame(root)
    kw.pack(fill="x", padx=8, pady=(4, 0))
    tk.Label(kw, text="제목 키워드(채널/재생목록, 쉼표로 구분, 하나라도 포함되면 받음, 비우면 전체):").pack(side="left")
    keyword_var = tk.StringVar(value=settings.get("keywords", ""))
    tk.Entry(kw, textvariable=keyword_var).pack(side="left", fill="x", expand=True, padx=4)

    # 나이 제한 영상용 쿠키
    from tkinter import ttk
    ck = tk.Frame(root)
    ck.pack(fill="x", padx=8, pady=(4, 0))
    tk.Label(ck, text="쿠키(나이 제한 영상):").pack(side="left")
    cookie_choices = ["사용 안 함"] + list(COOKIE_BROWSERS) + ["cookies.txt 파일"]
    mode = settings.get("cookie_mode") or cookie_tools.default_cookie_mode()
    cookie_var = tk.StringVar(value={"none": "사용 안 함", "file": "cookies.txt 파일"}.get(mode, mode))
    ttk.Combobox(ck, textvariable=cookie_var, values=cookie_choices, state="readonly", width=16).pack(side="left", padx=4)
    cookie_file_var = tk.StringVar(value=settings.get("cookie_file", ""))
    tk.Entry(ck, textvariable=cookie_file_var).pack(side="left", fill="x", expand=True, padx=4)
    tk.Button(ck, text="파일", command=lambda: cookie_file_var.set(
        filedialog.askopenfilename(filetypes=[("cookies.txt", "*.txt"), ("모든 파일", "*.*")]) or cookie_file_var.get())
    ).pack(side="left")

    def check_cookie():
        """쿠키로 유튜브 로그인 상태 확인 (Firefox가 없거나 로그인 안 됐으면 안내)"""
        btn_ck.config(state="disabled", text="확인 중…")
        mode_now, file_now = cookie_mode(), cookie_file_var.get().strip()

        def work():
            try:
                r = cookie_tools.check_login(mode_now, file_now)
            except Exception as e:
                r = {"state": "error", "msg": str(e)}
            root.after(0, lambda: done(r))

        def done(r):
            btn_ck.config(state="normal", text="쿠키 확인")
            log("[쿠키] " + r["msg"])
            if r["state"] == "ok":
                messagebox.showinfo("쿠키 확인", r["msg"], parent=root)
            elif r["state"] in ("no_login", "expired") and mode_now == "firefox":
                if messagebox.askyesno("쿠키 확인", r["msg"] + "\n\nFirefox로 유튜브 로그인 페이지를 열까요?", parent=root):
                    try:
                        cookie_tools.open_firefox_login()
                    except ValueError as e:
                        messagebox.showerror("쿠키 확인", str(e), parent=root)
            elif r["state"] == "no_browser" and mode_now == "firefox":
                if messagebox.askyesno("쿠키 확인", r["msg"] + "\n\nFirefox 다운로드 페이지를 열까요?", parent=root):
                    import webbrowser
                    webbrowser.open(cookie_tools.FIREFOX_DOWNLOAD)
            else:
                messagebox.showwarning("쿠키 확인", r["msg"], parent=root)

        threading.Thread(target=work, daemon=True).start()

    btn_ck = tk.Button(ck, text="쿠키 확인", command=check_cookie)
    btn_ck.pack(side="left", padx=(4, 0))

    def cookie_mode():
        v = cookie_var.get()
        return {"사용 안 함": "none", "cookies.txt 파일": "file"}.get(v, v)

    def persist():
        save_settings(out_root=out_var.get().strip(), shorts=shorts_var.get(), streams=streams_var.get(),
                      keywords=keyword_var.get().strip(), age_only=age_var.get(),
                      cookie_mode=cookie_mode(), cookie_file=cookie_file_var.get().strip())

    def apply_cookies():
        """쿠키 설정 적용. 실패하면 False"""
        try:
            set_cookies(cookie_mode(), cookie_file_var.get().strip())
            return True
        except ValueError as e:
            log("쿠키 설정 오류: %s" % e)
            return False

    btns = tk.Frame(root)
    btns.pack(fill="x", padx=8, pady=6)
    prog = tk.Frame(root)
    prog.pack(fill="x", padx=8, pady=(0, 4))
    prog_bar = ttk.Progressbar(prog, maximum=100, length=220)
    prog_bar.pack(side="left")
    prog_var = tk.StringVar(value="")
    tk.Label(prog, textvariable=prog_var, anchor="w").pack(side="left", fill="x", expand=True, padx=6)

    def show_progress(p):
        def _set():
            if p and p.get("pct") is not None:
                prog_bar.stop()
                prog_bar.configure(mode="determinate", value=p["pct"])
            else:
                prog_bar.configure(mode="indeterminate")
                prog_bar.start(15)
            prog_var.set(progress_text(p))
        root.after(0, _set)

    def clear_progress():
        def _clear():
            prog_bar.stop()
            prog_bar.configure(mode="determinate", value=0)
            prog_var.set("")
        root.after(0, _clear)

    log_box = scrolledtext.ScrolledText(root, state="disabled")
    log_box.pack(fill="both", expand=True, padx=8, pady=(0, 8))

    def log(msg):
        def _append():
            log_box.configure(state="normal")
            log_box.insert("end", msg + "\n")
            log_box.see("end")
            log_box.configure(state="disabled")
        root.after(0, _append)

    state = {"dl": None}

    def worker(lines, chan=None):
        dl = Downloader(out_var.get(), log, shorts_var.get(), streams_var.get())
        dl.keywords = Downloader.parse_keywords(keyword_var.get())
        dl.age_only = age_var.get()
        dl.on_progress = show_progress
        state["dl"] = dl
        try:
            dl.relink_paths()
            if chan:
                # DB에는 채널 이름만 있어서, 그 채널 영상으로 채널을 찾아 받는다
                try:
                    url = dl.channel_url_for(chan)
                except Exception as e:
                    url = None
                    log("오류 (%s): %s" % (chan, explain_error(e)))
                if url:
                    lines = [url] + [l for l in lines if l != url]
                else:
                    log("'%s' 채널을 찾지 못했습니다 (DB의 그 채널 영상이 모두 지워졌거나 비공개일 수 있음)" % chan)
            for line in lines:
                if dl.stop_flag:
                    break
                try:
                    dl.process(line)
                except Exception as e:
                    log("오류 (%s): %s" % (line, explain_error(e)))
            log("=== 끝 ===")
        finally:
            clear_progress()
            root.after(0, lambda: start_btn.configure(state="normal"))

    def start():
        lines = [l.strip() for l in inp.get("1.0", "end").splitlines() if l.strip()]
        chan = ch_names.get(ch_var.get())
        if not lines and not chan:
            log("입력이 없습니다. 주소를 넣거나 DB 등록 채널을 고르세요.")
            return
        persist()
        if not apply_cookies():
            return
        start_btn.configure(state="disabled")
        if chan:
            ch_var.set(NO_CHANNEL)  # 다음 다운로드 때 또 받지 않도록 선택 해제
        threading.Thread(target=worker, args=(lines, chan), daemon=True).start()

    def stop():
        if state["dl"]:
            state["dl"].stop_flag = True
            log("중지 요청… (현재 영상까지 정리 후 멈춤)")

    start_btn = tk.Button(btns, text="다운로드 시작", width=16, command=start)
    start_btn.pack(side="left")
    tk.Button(btns, text="중지", width=8, command=stop).pack(side="left", padx=4)
    def open_with_folder(fn):
        persist()
        apply_cookies()
        fn(root, out_var.get())

    tk.Button(btns, text="DB 보기/수정", command=lambda: open_with_folder(open_db_editor)).pack(side="left", padx=4)
    tk.Button(btns, text="기존 파일 매칭", command=lambda: open_with_folder(open_match_window)).pack(side="left")

    def on_close():
        persist()
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)
    load_channels()
    root.mainloop()


# ---------------------------------------------------------------- CLI

def main():
    if len(sys.argv) == 1:
        run_gui()
        return
    p = argparse.ArgumentParser(description="유튜브 다운로더 (영상 ID + 해시 기반 중복 방지)")
    p.add_argument("inputs", nargs="*", help="영상/재생목록 주소, @닉네임, 채널 ID(UC...)")
    settings = load_settings()
    p.add_argument("-o", "--out", default=settings.get("out_root") or DEFAULT_OUT,
                   help="저장 폴더 (기본: 마지막으로 쓴 폴더, 없으면 ~/Downloads/YouTube)")
    p.add_argument("--cookies-from-browser", choices=COOKIE_BROWSERS, metavar="브라우저",
                   help="나이 제한 영상용: 유튜브에 로그인된 브라우저 쿠키 사용 (" + ", ".join(COOKIE_BROWSERS) + ")")
    p.add_argument("--cookies", metavar="cookies.txt", help="나이 제한 영상용: Netscape 형식 cookies.txt 파일")
    p.add_argument("--shorts", action="store_true", help="채널 다운로드 시 쇼츠 포함")
    p.add_argument("--streams", action="store_true", help="채널 다운로드 시 라이브 다시보기 포함")
    p.add_argument("--keywords", default="", metavar="단어,단어",
                   help="채널/재생목록에서 제목에 이 단어 중 하나라도 들어간 영상만 받기 (쉼표로 구분)")
    p.add_argument("--age-only", action="store_true",
                   help="성인 인증(나이 제한) 영상만 받기 (--cookies-from-browser 또는 --cookies 필요)")
    p.add_argument("--scan", action="store_true", help="파일명에 [영상ID]가 있는 기존 파일을 확인 후 DB 등록 (--folder로 폴더 지정)")
    p.add_argument("--db-list", nargs="?", const="", metavar="검색어", help="DB 기록 보기 (검색어 선택)")
    p.add_argument("--db-delete", nargs="+", metavar="ID", help="DB에서 기록 삭제 (다시 받을 수 있게 됨)")
    p.add_argument("--db-add", nargs="+", metavar="ID", help="받지 않을 영상 ID를 DB에 직접 등록")
    p.add_argument("--db-set", nargs=3, metavar=("ID", "열", "값"),
                   help="DB 값 수정. 열: " + ", ".join(Archive.COLUMNS))
    p.add_argument("--db-relink", action="store_true",
                   help="파일이 없어진 기록의 경로를 저장 폴더에서 다시 찾기 (폴더/파일 이름 변경 시)")
    p.add_argument("--db-clean", action="store_true", help="경로를 다시 찾은 뒤에도 파일이 없는 기록 삭제")
    p.add_argument("--match", metavar="채널", help="기존 파일을 이 채널 영상과 매칭 (재생시간+이름, 프레임 비교)")
    p.add_argument("--folder", help="--match 대상 폴더 (기본: 저장폴더\\@닉네임의 닉네임)")
    p.add_argument("--yes", action="store_true", help="--match 결과 중 확정된 것을 묻지 않고 등록")
    a = p.parse_args()

    try:
        if a.cookies_from_browser:
            set_cookies(a.cookies_from_browser)
        elif a.cookies:
            set_cookies("file", a.cookies)
        else:
            try:
                set_cookies(settings.get("cookie_mode") or cookie_tools.default_cookie_mode(),
                            settings.get("cookie_file", ""))
            except ValueError as e:
                print("쿠키 설정 오류 (쿠키 없이 진행): %s" % e)
    except ValueError as e:
        sys.exit("쿠키 설정 오류: %s" % e)

    if a.match or a.scan:
        os.makedirs(a.out, exist_ok=True)
        arc = Archive(os.path.join(a.out, "downloads.db"))
        m = ExistingMatcher(arc, print)
        if a.match:
            if not a.folder:
                m.channel_videos(a.match)
            folder = a.folder or os.path.join(a.out, safe_folder_name(m.last_folder))
            rows = m.match(a.match, folder)
        else:
            rows = m.match_ids(a.folder or a.out)
        print()
        for r in rows:
            print("%-8s %-11s | %s\n           %s %s" % (MATCH_STATUS[r["status"]], r["video_id"] or "-", r["name"],
                                                       r["title"], ("(" + r["note"] + ")") if r["note"] else ""))
        ok = [r for r in rows if r["status"] in ExistingMatcher.AUTO_OK and not arc.has_id(r["video_id"])]
        print("\n파일 %d개 중 확정 %d개 (불확실/충돌/없음은 GUI '기존 파일 매칭'에서 직접 선택)" % (len(rows), len(ok)))
        if not ok:
            return
        if not a.yes:
            try:
                answer = input("확정된 %d개를 DB에 등록할까요? (y/N) " % len(ok))
            except EOFError:
                answer = ""
            if answer.strip().lower() != "y":
                print("등록하지 않았습니다.")
                return
        print("%d개 등록 완료" % m.register(ok))
        return

    if a.db_list is not None or a.db_delete or a.db_add or a.db_set or a.db_clean or a.db_relink:
        os.makedirs(a.out, exist_ok=True)
        arc = Archive(os.path.join(a.out, "downloads.db"))
        try:
            if a.db_delete:
                arc.delete(a.db_delete)
                print("삭제: " + ", ".join(a.db_delete))
            for vid in a.db_add or []:
                arc.add_manual(vid)
                print("추가: " + vid)
            if a.db_set:
                arc.update_field(*a.db_set)
                print("수정: %s.%s = %s" % tuple(a.db_set))
            if a.db_relink or a.db_clean:
                fixed, left = arc.relink(a.out)
                print("경로 수정 %d개, 파일을 못 찾은 기록 %d개 %s" % (fixed, len(left), left[:10] if left else ""))
            if a.db_clean:
                # relink 후에도 파일이 없는 기록만 삭제
                print("파일 없는 기록 %d개 삭제" % arc.remove_missing())
            if a.db_list is not None:
                rows = arc.rows(a.db_list)
                for r in rows:
                    print("%s | %s | %s | %s" % (r[0], r[5], r[3] or "", r[2] or ""))
                print("총 %d개" % len(rows))
        except ValueError as e:
            print("오류: %s" % e)
        if not a.inputs:
            return

    dl = Downloader(a.out, print, a.shorts, a.streams)
    dl.keywords = Downloader.parse_keywords(a.keywords)
    dl.age_only = a.age_only
    dl.relink_paths()
    for item in a.inputs:
        try:
            dl.process(item)
        except Exception as e:
            print("오류 (%s): %s" % (item, explain_error(e)))


if __name__ == "__main__":
    main()
