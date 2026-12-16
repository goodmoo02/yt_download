"""Save ordinary multiplexed MPEG-TS data from an explicitly selected browser player."""
import base64
import hashlib
import json
import math
import os
import shutil
import sqlite3
import subprocess
import threading
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

HZ = 90000
LOCK = threading.RLock()
active = None


def inspect_ts(data):
    if len(data) < 564 or len(data) % 188:
        raise ValueError("TS 패킷 길이가 맞지 않습니다.")
    pts, audio = [], False
    for i in range(0, len(data), 188):
        if data[i] != 71 or data[i+1] & 128 or data[i+3] & 192:
            raise ValueError("손상되거나 보호된 TS입니다.")
        if not (data[i+1] & 64 and data[i+3] & 16):
            continue
        p = i + 4 + (data[i+4]+1 if data[i+3] & 32 else 0)
        if p+14 > i+188 or data[p:p+3] != b'\0\0\1' or not data[p+7] & 128:
            continue
        if 192 <= data[p+3] < 224:
            audio = True
        if 224 <= data[p+3] < 240:
            pts.append(((data[p+9] & 14) << 29) | (data[p+10] << 22) |
                       ((data[p+11] & 254) << 14) | (data[p+12] << 7) | (data[p+13] >> 1))
    if not audio or len(pts) < 2:
        raise ValueError("영상과 음성이 함께 있는 일반 TS만 저장할 수 있습니다.")
    lo, hi = min(pts), max(pts)
    step = round((hi-lo)/(len(pts)-1))
    if not 0 < step < HZ or hi-lo > HZ*90:
        raise ValueError("TS 시간 정보가 올바르지 않습니다.")
    return lo, hi+step


class Session:
    def __init__(self, root, b):
        from yt_downloader import safe_file_part, safe_folder_name
        page = urlsplit(str(b["page"]))
        if page.scheme not in ("https","http") or not page.hostname or page.username or page.password:
            raise ValueError("영상 페이지가 아닙니다.")
        self.duration = float(b["duration"])
        if not 30 <= self.duration <= 43200 or not math.isfinite(self.duration):
            raise ValueError("고정 길이 영상만 지원합니다.")
        self.sid = uuid.uuid4().hex
        self.title = safe_file_part(str(b.get("title") or page.path.split("/")[-1] or "video"), 86)
        self.site = safe_folder_name(page.hostname.removeprefix("www."))
        self.root = Path(root)
        self.key = "w_" + hashlib.sha256(("ts-v1:"+b["page"]+"|%.2f"%self.duration).encode()).hexdigest()[:16]
        db_path=self.root/"downloads.db"
        if db_path.is_file():
            db=sqlite3.connect(db_path.as_uri()+"?mode=ro",uri=True,timeout=5)
            try:
                entry=db.execute("SELECT filepath FROM videos WHERE video_id=?", (self.key,)).fetchone()
                if entry and entry[0] and Path(entry[0]).is_file():
                    raise ValueError("이미 받은 영상입니다. 저장 폴더에서 확인하세요.")
            finally:
                db.close()
        self.work = self.root/".partial"/("ts-"+self.key)
        self.work.mkdir(exist_ok=True,parents=True)
        token=hashlib.sha256(str(self.work.absolute()).encode()).hexdigest()[:24]
        self.cache=Path(tempfile.gettempdir())/("yt-ts-"+token)
        if self.cache.is_symlink() or getattr(self.cache,"is_junction",lambda:False)():
            raise ValueError("임시 저장 폴더 위치를 확인해 주세요.")
        self.alt=self.cache.drive.lower()!=self.work.drive.lower()
        self.files={}
        self.parts = {}
        self.merging = False
        self.cancelled = False
        self.touch = time.monotonic()
        for path in [*self.work.glob("*.seg"), *self.cache.glob("*.seg")]:
            try:
                if path.is_symlink() or path.stat().st_size > 12*1024**2:
                    continue
                lo,hi = inspect_ts(path.read_bytes())
                if path.name == str(lo)+".seg":
                    self.parts[lo]=(hi,path.stat().st_size)
                    self.files[lo]=path
            except (OSError,ValueError):
                continue
        self.progress()

    def progress(self):
        end, begin = 0, min(self.parts,default=0)
        if begin < 10*HZ:
            end = begin
            for lo,(hi,_) in sorted(self.parts.items()):
                if abs(lo-end) > HZ*.12:
                    break
                end = hi
        self.next = (end-begin)/HZ if end else 0
        self.size = sum(s for _,s in self.parts.values())
        return {"sid":self.sid, "next":self.next, "count":len(self.parts),
                "complete":abs(self.duration-self.next)<=.32, "size":self.size}

    def put(self, b):
        encoded = b["data"]
        if not isinstance(encoded,str) or len(encoded) > 16*1024*1024:
            raise ValueError("조각이 너무 큽니다.")
        data = base64.b64decode(encoded, validate=True)
        lo,hi = inspect_ts(data)
        if lo > (self.duration+10)*HZ:
            raise ValueError("재생 범위를 벗어난 TS입니다.")
        if lo not in self.parts:
            space=shutil.disk_usage(self.work).free
            reserve=150*1024**2
            if len(self.parts)>30000 or space < self.size + 2*len(data) + reserve:
                raise ValueError("조각과 MP4를 함께 저장할 여유 공간이 부족합니다.")
            folder=self.work
            if self.alt and self.next>30 and space<2.15*self.size*self.duration/self.next+reserve:
                if self.cache.is_symlink() or getattr(self.cache,"is_junction",lambda:False)():
                    raise ValueError("임시 저장 폴더 위치를 확인해 주세요.")
                self.cache.mkdir(exist_ok=True,mode=0o700)
                if shutil.disk_usage(self.cache).free < len(data)+reserve:
                    raise ValueError("임시 조각 공간이 부족합니다.")
                folder=self.cache
            dest = folder/(str(lo)+".seg")
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(data)
            os.replace(tmp,dest)
            self.parts[lo] = (hi,len(data))
            self.files[lo]=dest
        return self.progress()

    def merge(self, log):
        import yt_downloader as y
        if not self.progress()["complete"] or self.cancelled:
            raise ValueError("빠진 구간이 있어 조각만 보관합니다.")
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        if not ffprobe or not ffmpeg:
            raise ValueError("ffmpeg와 ffprobe를 확인하세요.")
        if shutil.disk_usage(self.work).free < self.size+100*1024**2:
            raise ValueError("MP4 병합 공간이 부족합니다.")
        flags = getattr(subprocess,"CREATE_NO_WINDOW",0)
        tmp = self.work/"verified.tmp"
        cmd = [ffmpeg,"-y","-nostdin","-v","error","-xerror","-f","mpegts","-i","pipe:0",
               "-map","0:v:0","-map","0:a:0","-c","copy","-f","mp4",str(tmp)]
        with open(self.work/"merge.log","wb") as err:
            with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,stderr=err,creationflags=flags) as proc:
                try:
                    first = min(self.parts)
                    for lo,(end,_) in sorted(self.parts.items()):
                        if self.cancelled:
                            raise ValueError("저장이 중지됐습니다.")
                        with open(self.files[lo],"rb") as part:
                            shutil.copyfileobj(part,proc.stdin,1<<20)
                        if (end-first)/HZ >= self.duration-.32:
                            break
                    proc.stdin.close()
                    if proc.wait(timeout=120):
                        raise ValueError("MP4 병합에 실패했습니다. TS 조각을 보관합니다.")
                except BaseException:
                    if proc.poll() is None:
                        proc.kill()
                    raise
        meta=json.loads(subprocess.check_output([ffprobe,"-v","error","-show_entries",
             "stream=codec_type,width,height,duration","-of","json",str(tmp)],timeout=60,creationflags=flags))
        lengths={s["codec_type"]:float(s.get("duration") or 0) for s in meta["streams"]}
        if self.cancelled or any(abs(lengths.get(t,0)-self.duration)>1 for t in ("audio","video")):
            raise ValueError("영상·음성 길이 검사 실패. 원본 조각을 유지합니다.")
        folder = self.root/self.site
        folder.mkdir(exist_ok=True,parents=True)
        path = folder/(self.title+" ["+self.key+"].mp4")
        if path.exists():
            raise ValueError("같은 이름의 파일이 이미 있습니다.")
        tmp.rename(path)
        dl=y.Downloader(str(self.root),log)
        try:
            dl._register(self.key,str(path),self.title,self.site)
        finally:
            dl.archive.db.close()
        for path in self.files.values():
            path.unlink(missing_ok=True)
        (self.work/"merge.log").unlink(missing_ok=True)
        for folder in [self.cache,self.work]:
            try: folder.rmdir()
            except OSError: pass
        log("TS 저장 완료 · 영상과 음성 %.1f초 확인"%self.duration)
        return {"done":True}


def running():
    return active is not None and (active.merging or not active.cancelled and time.monotonic()-active.touch<90)


def stop():
    if active:
        active.cancelled=True


def status():
    job=active
    if not job or not running(): return None
    return {"pct":min(100,round(job.next*100/job.duration,1)),"post":job.merging,
            "done":job.size,"total":None,"count":len(job.parts)}


def handle(b,root,log):
    global active
    with LOCK:
        op=b.get("op")
        if op=="start":
            if running(): raise ValueError("이미 TS 영상 저장이 진행 중입니다.")
            active=Session(root,b)
            log("TS 저장 시작 · %.1f초 · 기존 조각 %d개"%(active.duration,len(active.parts)))
            return active.progress()
        job=active
        if not job or b.get("sid")!=job.sid or job.cancelled or job.merging:
            raise ValueError("TS 저장이 끝났거나 중지됐습니다.")
        job.touch=time.monotonic()
        if op=="put": return job.put(b)
        if op=="cancel":
            job.cancelled=True
            log("TS 저장 중지 · %.1f초까지 연결됨 · 조각은 이어받기용으로 보관합니다."%job.next)
            return {"stopped":True}
        if op!="finish": raise ValueError("잘못된 작업입니다.")
        job.merging=True
    try:
        return job.merge(log)
    finally:
        with LOCK: active=None
