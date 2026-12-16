"""브라우저 확장 프로그램용 다운로더 (Native Messaging 호스트).

따로 켜 둘 필요가 없다. 확장 프로그램이 필요할 때 브라우저가 이 프로그램을 실행하고,
받을 것이 없고 요청도 없는 상태가 IDLE_EXIT초 이어지면 스스로 종료한다.
브라우저를 닫으면 받는 중인 영상을 멈추고 종료한다.

저장 폴더/옵션/DB/중복 판단은 GUI와 같은 settings.json, downloads.db를 쓴다.
yt_dlp는 처음 다운로드할 때 불러온다 (그 전에 하루 한 번 자동 업데이트).
'받음' 표시 확인(/check)만 할 때는 yt_dlp를 불러오지 않아 가볍다.

등록: install_host.bat (한 번만)
"""
import json
import os
import sqlite3
import struct
import sys
import threading
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import app_env  # noqa: E402
app_env.setup_path()  # bin\ffmpeg, 파이썬 Scripts\deno (브라우저가 실행하면 PATH가 다를 수 있음)
import app_update  # noqa: E402
import cookie_tools  # noqa: E402  (yt_dlp를 불러오지 않음)
import ytdlp_update  # noqa: E402  (yt_dlp를 불러오지 않음)
import ts_save  # noqa: E402

IDLE_EXIT = int(os.environ.get("YTDL_IDLE") or 90)  # 초

# stdout은 브라우저와의 통신 통로다. 다른 출력이 섞이면 연결이 끊기므로 print 등은 stderr로 보낸다
_out = sys.stdout.buffer
_in = sys.stdin.buffer
sys.stdout = sys.stderr if sys.stderr else open(os.devnull, "w")
_wlock = threading.Lock()

# ---- yt_downloader를 불러오지 않고 쓰는 설정 (yt_downloader.py와 같은 값)
SETTINGS_PATH = os.environ.get("YTDL_SETTINGS") or os.path.join(HERE, "settings.json")
DEFAULT_OUT = os.path.join(os.path.expanduser("~"), "Downloads", "YouTube")
COOKIE_BROWSERS = ("firefox", "edge", "chrome", "whale", "brave", "opera", "vivaldi", "chromium")
SETTING_KEYS = {"out_root": str, "shorts": bool, "streams": bool, "keywords": str,
                "age_only": bool, "cookie_mode": str, "cookie_file": str}

y = None  # yt_downloader (처음 다운로드할 때 불러옴)


def send(obj):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    with _wlock:
        _out.write(struct.pack("<I", len(data)))
        _out.write(data)
        _out.flush()


def read_message():
    head = _in.read(4)
    if len(head) < 4:
        return None  # 브라우저가 연결을 닫음
    n = struct.unpack("<I", head)[0]
    return json.loads(_in.read(n).decode("utf-8"))


def load_settings():
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def out_root():
    return load_settings().get("out_root") or DEFAULT_OUT


def get_settings():
    s = load_settings()
    out = {k: s.get(k, t()) for k, t in SETTING_KEYS.items()}
    out["out_root"] = out["out_root"] or DEFAULT_OUT
    if not out["cookie_mode"]:  # 처음 쓰는 PC: Firefox가 있으면 firefox
        out["cookie_mode"] = cookie_tools.default_cookie_mode()
    out["cookie_browsers"] = list(COOKIE_BROWSERS)
    return out


def set_settings(values):
    clean = {}
    for k, v in (values or {}).items():
        t = SETTING_KEYS.get(k)
        if t is None or not isinstance(v, t):
            raise ValueError("잘못된 설정: %s" % k)
        clean[k] = v.strip() if t is str else v
    if "cookie_mode" in clean and clean["cookie_mode"] not in ("none", "file") + COOKIE_BROWSERS:
        raise ValueError("알 수 없는 쿠키 방식: " + clean["cookie_mode"])
    s = load_settings()
    s.update(clean)
    with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)
    return get_settings()


def downloaded_ids(ids):
    """DB에 이미 있는 영상 ID 목록 (페이지에 '받음' 표시용)"""
    import re
    ok = re.compile(r"^([A-Za-z0-9_-]{11}|x_\d+|w_[0-9a-f]{16})$")
    ids = [i for i in ids if isinstance(i, str) and ok.match(i)][:500]
    path = os.path.join(out_root(), "downloads.db")
    if not ids or not os.path.isfile(path):
        return []
    db = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
    try:
        q = "SELECT video_id FROM videos WHERE video_id IN (%s)" % ",".join("?" * len(ids))
        return [r[0] for r in db.execute(q, ids)]
    finally:
        db.close()


class Service:
    def __init__(self):
        self.lock = threading.Lock()
        self.cv = threading.Condition(self.lock)
        self.logs = deque(maxlen=1500)
        self.seq = 0
        self.queue = []
        self.current = None
        self.dl = None
        self.restart_pending = False
        self.last_activity = time.time()
        self.progress = None  # 지금 받는 영상의 진행 상황 (yt_downloader.progress_text 참고)

    def touch(self):
        self.last_activity = time.time()

    def log(self, msg):
        with self.lock:
            for line in str(msg).splitlines() or [""]:
                self.seq += 1
                self.logs.append((self.seq, time.strftime("%H:%M:%S"), line))

    JOB_OPTS = {"shorts": "쇼츠 포함", "age_only": "성인 인증 영상만"}

    MAX_PAGE_ITEMS = 300

    def add(self, url, mode, opts=None, items=None, title=None, quick=False):
        """opts: 이 작업에만 쓰는 옵션 {"shorts": bool, "age_only": bool} (없으면 저장된 설정)
        mode "page": 웹페이지 영상 모두 받기. items = 확장 프로그램이 페이지에서 찾은 영상 파일 주소 목록"""
        url = (url or "").strip()
        if not url:
            raise ValueError("주소가 비어 있습니다")
        if mode not in ("auto", "channel_of", "db_channel", "page"):
            raise ValueError("알 수 없는 mode: " + mode)
        if mode == "page":
            if quick and len(items or []) > 1:
                raise ValueError("자동 저장은 영상 한 개만 선택할 수 있습니다.")
            if not url.startswith(("http://", "https://")):
                raise ValueError("페이지 주소가 아닙니다")
            web = ("http://", "https://")
            clean = {}
            for i in items or []:
                u, ref, fmt = (i, None, None) if isinstance(i, str) else \
                    ((i.get("url"), i.get("referer"), i.get("format")) if isinstance(i, dict) else (None, None, None))
                if isinstance(u, str) and u.startswith(web) and len(u) < 4000:
                    clean.setdefault(u, {"url": u, "referer": ref if isinstance(ref, str) and ref.startswith(web) else None,
                                         "format": fmt if fmt in ("HLS", "DASH") else None})
                    if quick and isinstance(i, dict) and isinstance(i.get("alternates"), list):
                        clean[u]["alternates"] = [a for a in i["alternates"][:2]
                                                  if isinstance(a, str) and a.startswith(web) and len(a) < 4000]
            if quick and items and not clean:
                raise ValueError("선택한 영상 주소가 올바르지 않습니다.")
            items = list(clean.values())[:self.MAX_PAGE_ITEMS]
            title = title[:200] if isinstance(title, str) else None
        opts = {k: v for k, v in (opts or {}).items() if k in self.JOB_OPTS}
        if not all(isinstance(v, bool) for v in opts.values()):
            raise ValueError("잘못된 옵션")
        prefix = {"channel_of": "채널 전체: ", "db_channel": "DB 채널: "}.get(mode, "")
        on = [name for k, name in self.JOB_OPTS.items() if opts.get(k)]
        if mode == "page":
            prefix = "페이지 영상%s: " % (" %d개" % len(items) if items else "")
        job = {"url": url, "mode": mode, "opts": opts, "items": items, "title": title, "quick": quick,
               "label": prefix + url + (" (%s)" % ", ".join(on) if on else "")}
        with self.cv:
            for j in self.queue + ([self.current] if self.current else []):
                if j["url"] == url and j["mode"] == mode and j.get("opts", {}) == opts:
                    return False
            self.queue.append(job)
            self.cv.notify()
        self.log("대기열 추가: " + job["label"])
        return True

    def stop(self):
        with self.lock:
            n = len(self.queue)
            self.queue.clear()
            if self.dl:
                self.dl.stop_flag = True
        self.log("중지 요청 (대기열 %d개 비움, 현재 영상까지 정리 후 멈춤)" % n)

    def busy(self):
        with self.lock:
            return self.current is not None or bool(self.queue) or match_state["running"] or ts_save.running()

    def status(self, since):
        with self.lock:
            return {
                "busy": self.current is not None,
                "current": self.current["label"] if self.current else None,
                "queue": [j["label"] for j in self.queue],
                "logs": [{"n": n, "t": t, "m": m} for n, t, m in self.logs if n > since],
                "seq": self.seq,
                "version": ytdlp_update.installed_version(),
                "out_root": out_root(),
                "restart_pending": self.restart_pending,
                "app_version": app_env.version(),
                "progress": self.progress if self.current else None,
                "progress_text": (y.progress_text(self.progress) if y and self.current and self.progress else None),
            }

    def run(self):
        fresh = True  # 쉬다가 처음 받는 작업이면 경로 다시 찾기
        while True:
            with self.cv:
                while not self.queue:
                    fresh = True
                    self.cv.wait()
                job = self.current = self.queue.pop(0)
            try:
                self._do(job, fresh)
            except Exception as e:
                msg = y.explain_error(e) if y else str(e)
                self.log("오류 (%s): %s" % (job["url"], msg))
            finally:
                fresh = False
                with self.lock:
                    self.current, self.dl, self.progress = None, None, None
                    empty = not self.queue
                self.touch()
                if empty:
                    self.log("=== 대기열 끝 ===")

    def _do(self, job, fresh):
        ensure_ytdlp()
        if job["mode"] not in ("db_channel", "page"):
            y.parse_input(job["url"])  # 잘못된 주소면 ValueError
        s = y.load_settings()
        try:
            y.set_cookies(s.get("cookie_mode") or cookie_tools.default_cookie_mode(), s.get("cookie_file", ""))
        except ValueError as e:
            self.log("쿠키 설정 오류 (쿠키 없이 진행): %s" % e)
            y.set_cookies("none")
        o = job.get("opts") or {}
        dl = y.Downloader(out_root(), self.log, o.get("shorts", s.get("shorts", False)), s.get("streams", False))
        dl.keywords = y.Downloader.parse_keywords(s.get("keywords", ""))
        dl.age_only = o.get("age_only", s.get("age_only", False))
        self.progress = None
        dl.on_progress = lambda p: setattr(self, "progress", p)
        with self.lock:
            self.dl = dl
        try:
            if fresh:
                dl.relink_paths()
            url = job["url"]
            if job["mode"] == "channel_of":
                url = dl.channel_of(url)
                self.log("영상의 채널: " + url)
            elif job["mode"] == "db_channel":
                # DB에는 채널 이름만 있으므로 그 채널 영상으로 채널 주소를 찾는다
                name, url = url, dl.channel_url_for(url)
                if not url:
                    raise ValueError("'%s' 채널을 찾지 못했습니다 (DB의 그 채널 영상이 모두 지워졌거나 비공개일 수 있음)" % name)
            if dl.stop_flag:
                pass
            elif job["mode"] == "page":
                dl.process_page(url, job.get("items"), job.get("title"), quick=job.get("quick", False))
            else:
                dl.process(url)
        finally:
            dl.archive.db.close()


svc = Service()
_ytdlp_lock = threading.Lock()


def ensure_ytdlp():
    """처음 다운로드할 때: 하루 한 번 yt-dlp 업데이트 후 불러오기"""
    global y
    with _ytdlp_lock:
        if y is None:
            if ytdlp_update.due():
                svc.log("yt-dlp 업데이트 확인 중…")
                ytdlp_update.update(svc.log, force=True)
            import yt_downloader
            y = yt_downloader


def cookie_check():
    """현재 쿠키 설정으로 유튜브 로그인 상태 확인"""
    ensure_ytdlp()
    s = get_settings()
    r = cookie_tools.check_login(s["cookie_mode"], s.get("cookie_file", ""))
    r["mode"] = s["cookie_mode"]
    r["firefox"] = bool(cookie_tools.firefox_exe())
    r["download_url"] = cookie_tools.FIREFOX_DOWNLOAD
    svc.log("[쿠키] " + r["msg"])
    return r


def app_update_check(force=False):
    """프로그램 업데이트 (설치본만). 적용됐으면 할 일이 끝난 뒤 다운로더를 다시 시작"""
    new = app_update.update(svc.log, force=force)
    if new:
        svc.restart_pending = True
        svc.log("프로그램이 v%s(으)로 업데이트되었습니다. 할 일이 끝나면 다운로더와 확장 프로그램이 "
                "새 버전으로 다시 시작됩니다." % new)
    return new


def force_update():
    if app_update.enabled():
        app_update_check(force=True)
    old, new = ytdlp_update.update(svc.log, force=True)
    if new == old:
        svc.log("yt-dlp가 최신입니다 (%s)" % new)
    elif y is not None:
        # 이미 불러온 옛 버전은 바꿀 수 없으므로, 할 일이 끝나면 종료 -> 다음 요청 때 새 버전으로 실행됨
        svc.restart_pending = True
        svc.log("받는 중인 작업이 끝나면 다운로더를 다시 시작해 새 버전을 씁니다.")
    return {"old": old, "new": new}


# ---------------------------------------------------------------- DB 보기/수정

def archive():
    ensure_ytdlp()
    d = out_root()
    os.makedirs(d, exist_ok=True)
    return y.Archive(os.path.join(d, "downloads.db"))


def db_call(fn):
    a = archive()
    try:
        return fn(a)
    finally:
        a.db.close()


def db_rows(q):
    rows = db_call(lambda a: a.rows(q))
    return {"columns": list(y.Archive.COLUMNS), "rows": [list(r) for r in rows[:5000]], "total": len(rows)}


def db_add(text):
    kind, url = y.parse_input(text)
    if kind == "video_or_channel":
        kind, url = "video", "https://www.youtube.com/watch?v=" + url  # 여기서는 영상 ID
    if kind != "video":
        raise ValueError("영상 하나의 ID/주소만 넣을 수 있습니다.")
    vid = url.rsplit("=", 1)[1]
    db_call(lambda a: a.add_manual(vid))
    return {"added": vid}


def db_clean(delete):
    """옮긴 파일의 경로를 다시 찾고, delete면 그래도 파일이 없는 기록을 지운다"""
    def run(a):
        fixed, left = a.relink(out_root(), svc.log)
        if delete and left:
            a.delete(left)
        return {"fixed": fixed, "missing": left, "deleted": len(left) if delete else 0}
    return db_call(run)


def db_reveal(vid):
    """파일 위치를 탐색기로 연다 (파일이 없으면 그 폴더나 저장 폴더)"""
    import subprocess
    def find(a):
        with a.lock:
            return a.db.execute("SELECT filepath, channel FROM videos WHERE video_id=?", (vid,)).fetchone()
    row = db_call(find) if vid else None
    path = os.path.normpath(row[0]) if row and row[0] else ""
    if path and os.path.isfile(path):
        subprocess.Popen('explorer /select,"%s"' % path)
        return {"opened": path}
    folder = os.path.dirname(path) if path else ""
    if not (folder and os.path.isdir(folder)) and row:
        folder = os.path.join(out_root(), y.safe_folder_name(row[1]))
    if not os.path.isdir(folder):
        folder = out_root()
    os.startfile(folder)
    return {"opened": folder, "missing_file": bool(vid)}


def pick_folder(initial):
    """윈도우 폴더 선택 창 (확장 프로그램은 폴더 경로를 직접 고를 수 없어서)"""
    import tkinter as tk
    from tkinter import filedialog
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        d = filedialog.askdirectory(parent=root, initialdir=initial if os.path.isdir(initial or "") else out_root())
    finally:
        root.destroy()
    return {"folder": os.path.normpath(d) if d else ""}


# ---------------------------------------------------------------- 기존 파일 매칭

match_state = {"running": False, "rows": [], "skipped": [], "error": None, "matcher": None, "folder": "",
               "progress": ""}
_match_lock = threading.Lock()


def match_start(channel, folder, all_folders):
    with _match_lock:
        if match_state["running"]:
            raise ValueError("이미 매칭 중입니다")
        match_state.update(running=True, rows=[], skipped=[], error=None, folder=folder, progress="시작…")
    threading.Thread(target=_match_job, args=(channel, folder, all_folders), daemon=True).start()
    return {"ok": True}


def _match_job(channel, folder, all_folders):
    a = None
    try:
        a = archive()

        def mlog(msg):
            match_state["progress"] = str(msg)
            svc.log("[매칭] " + str(msg))
        m = y.ExistingMatcher(a, mlog)
        match_state["matcher"] = m
        if all_folders:
            rows, skipped = m.match_all(out_root())
            match_state["skipped"] = skipped
        elif not channel:
            if not os.path.isdir(folder):
                raise ValueError("채널을 비우면 폴더를 넣어야 합니다 (파일명 ID 확인)")
            rows = m.match_ids(folder)
        else:
            if not folder:
                m.channel_videos(channel)
                folder = os.path.join(out_root(), y.safe_folder_name(m.last_folder))
                match_state["folder"] = folder
            if not os.path.isdir(folder):
                raise ValueError("폴더가 없습니다: " + folder)
            rows = m.match(channel, folder)
        for i, r in enumerate(rows):
            r["index"] = i
            r["checked"] = r["status"] in y.ExistingMatcher.AUTO_OK and not a.has_id(r["video_id"])
        match_state["rows"] = rows
        match_state["progress"] = "끝: 파일 %d개" % len(rows)
    except Exception as e:
        match_state["error"] = str(e).splitlines()[0]
        svc.log("[매칭] 실패: " + match_state["error"])
    finally:
        if a:
            a.db.close()
        match_state["running"] = False
        svc.touch()


def match_status():
    m = match_state["matcher"]
    by_id = m.by_id if m else {}
    rows = []
    for r in match_state["rows"]:
        scores = r.get("scores", {})
        rows.append({
            "index": r["index"], "status": r["status"], "status_text": y.MATCH_STATUS[r["status"]],
            "folder": os.path.basename(os.path.dirname(r["path"])), "name": r["name"], "path": r["path"],
            "duration": r["duration"], "video_id": r["video_id"], "title": r["title"], "channel": r.get("channel"),
            "note": r["note"], "checked": r.get("checked", False),
            "candidates": [{"id": c, "title": by_id.get(c, {}).get("title", ""),
                            "duration": by_id.get(c, {}).get("duration"), "score": scores.get(c)}
                           for c in r["candidates"]],
        })
    return {"running": match_state["running"], "progress": match_state["progress"], "error": match_state["error"],
            "folder": match_state["folder"], "skipped": match_state["skipped"], "rows": rows}


def match_register(items):
    """items: [{index, video_id}] - 사용자가 고른 영상 ID로 등록"""
    if match_state["running"]:
        raise ValueError("매칭이 끝난 뒤 등록하세요")
    m = match_state["matcher"]
    rows = match_state["rows"]
    chosen = []
    for it in items or []:
        r = rows[int(it["index"])]
        vid = it.get("video_id")
        if not vid:
            continue
        if vid != r["video_id"] and vid not in r["candidates"]:
            raise ValueError("후보에 없는 영상 ID: " + vid)
        if vid != r["video_id"]:
            v = m.by_id.get(vid, {})
            r.update(video_id=vid, title=v.get("title", ""), channel=v.get("channel"))
        chosen.append(r)
    vids = [r["video_id"] for r in chosen]
    dup = sorted({v for v in vids if vids.count(v) > 1})
    if dup:
        raise ValueError("같은 영상 ID가 여러 파일에 선택됨: " + ", ".join(dup))
    a = archive()
    try:
        m.archive = a  # 매칭 때 쓴 DB 연결은 닫혔으므로 새 연결로
        n = m.register(chosen)
    finally:
        a.db.close()
    for r in chosen:
        r["note"] = "등록됨"
        r["checked"] = False
    svc.log("[매칭] %d개 DB 등록" % n)
    return {"registered": n}


def handle(path, body):
    from urllib.parse import parse_qs, urlparse
    u = urlparse(path)
    if u.path != "/check":
        svc.touch()  # '받음' 확인만으로는 종료 시간을 늦추지 않음
    if u.path == "/status":
        state=svc.status(int((parse_qs(u.query).get("since") or ["0"])[0] or 0))
        ts=ts_save.status()
        if ts and not state["busy"]:
            state.update(busy=True,current="TS 영상 저장",progress=ts,
                         progress_text="%.1f%% · %d개 조각 · %.1f MiB"%(ts["pct"],ts["count"],ts["done"]/1048576))
        return state
    if u.path == "/ts-save":
        return ts_save.handle(body or {},out_root(),svc.log)
    if u.path == "/check":
        return {"done": downloaded_ids((body or {}).get("ids") or [])}
    if u.path == "/download":
        b = body or {}
        opts = b.get("opts") if isinstance(b.get("opts"), dict) else None
        items = b.get("items") if isinstance(b.get("items"), list) else None
        return {"added": svc.add(str(b.get("url") or ""), str(b.get("mode") or "auto"), opts, items, b.get("title"),
                                 quick=b.get("quick") is True)}
    if u.path == "/settings":
        return set_settings(body) if body else get_settings()
    if u.path == "/stop":
        ts_save.stop()
        svc.stop()
        return {"ok": True}
    if u.path == "/open-folder":
        d = out_root()
        os.makedirs(d, exist_ok=True)
        os.startfile(d)
        return {"ok": True}
    if u.path == "/update":
        return force_update()
    if u.path == "/cookies/check":
        return cookie_check()
    if u.path == "/cookies/login":
        cookie_tools.open_firefox_login()
        svc.log("Firefox로 유튜브 로그인 페이지를 열었습니다. 로그인한 뒤 '쿠키 확인'을 다시 누르세요.")
        return {"ok": True}
    b = body or {}
    q = parse_qs(u.query)
    if u.path == "/db/rows":
        return db_rows((q.get("q") or [""])[0].strip())
    if u.path == "/db/update":
        db_call(lambda a: a.update_field(str(b["id"]), str(b["column"]), str(b.get("value") or "").strip()))
        return {"ok": True}
    if u.path == "/db/delete":
        ids = [str(i) for i in b.get("ids") or []]
        db_call(lambda a: a.delete(ids))
        return {"deleted": len(ids)}
    if u.path == "/db/add":
        return db_add(str(b.get("text") or ""))
    if u.path == "/db/clean":
        return db_clean(bool(b.get("delete")))
    if u.path == "/db/reveal":
        return db_reveal(str(b.get("id") or ""))
    if u.path == "/db/channels":
        return {"channels": db_call(lambda a: a.channel_names())}
    if u.path == "/pick-folder":
        return pick_folder(str(b.get("initial") or ""))
    if u.path == "/match/start":
        return match_start(str(b.get("channel") or "").strip(), str(b.get("folder") or "").strip(),
                           bool(b.get("all")))
    if u.path == "/match/status":
        return match_status()
    if u.path == "/match/stop":
        if match_state["matcher"]:
            match_state["matcher"].stop_flag = True
        return {"ok": True}
    if u.path == "/match/register":
        return match_register(b.get("items"))
    raise ValueError("알 수 없는 요청: " + u.path)


def serve(msg):
    rid = msg.get("id")
    try:
        out = {"id": rid, "ok": True, "data": handle(str(msg.get("path") or ""), msg.get("body"))}
    except Exception as e:
        out = {"id": rid, "ok": False, "error": str(e)}
    # 확장 프로그램이 자기 버전과 비교해, 프로그램이 업데이트됐고 할 일이 없으면 스스로 다시 로드한다
    out["v"] = app_env.version()
    out["idle"] = not svc.busy()
    send(out)


def idle_watch():
    while True:
        time.sleep(3)
        if svc.busy():
            continue
        if svc.restart_pending or time.time() - svc.last_activity > IDLE_EXIT:
            os._exit(0)


def main():
    svc.log("다운로더 시작 (v%s, yt-dlp %s, 저장 폴더 %s)"
            % (app_env.version(), ytdlp_update.installed_version(), out_root()))
    threading.Thread(target=svc.run, daemon=True).start()
    threading.Thread(target=idle_watch, daemon=True).start()
    if app_update.due():
        threading.Thread(target=app_update_check, daemon=True).start()
    while True:
        try:
            msg = read_message()
        except (OSError, ValueError):
            msg = None
        if msg is None:
            # 브라우저가 닫힘 -> 받는 중이면 멈추고 종료
            if svc.busy():
                svc.stop()
                for _ in range(20):
                    if not svc.busy():
                        break
                    time.sleep(0.5)
            os._exit(0)
        threading.Thread(target=serve, args=(msg,), daemon=True).start()


if __name__ == "__main__":
    main()
