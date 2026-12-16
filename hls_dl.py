"""HLS(m3u8) 직접 받기 — 조각을 각각 파일로 받고(4개 동시), 다 모이면 ffmpeg 로 한 번에 mp4 로 합친다.

이어 받기가 확실한 이유
  - 조각마다 별도 파일. 받는 중에는 .tmp, 다 받고 (복호화까지 끝나야) 정식 이름으로 바꾼다.
    → 정식 이름 파일이 있으면 완전한 조각, 없으면 안 받은 조각. 중간 상태가 없다.
  - 중지·강제 종료·주소 만료 뒤 다시 받으면 없는 조각만 받는다.
  - 다시 받을 때 재생 목록의 조각 구성(주소의 ? 뒤를 뺀 경로·길이)이 처음과 다르면 처음부터 받는다.

작업 폴더(work_dir)
  plan.json            조각 구성
  v00000.seg ...       영상(또는 영상+음성) 조각, fMP4 초기화 조각(#EXT-X-MAP)도 순서대로 포함
  a00000.seg ...       따로 있는 음성 조각 (#EXT-X-MEDIA TYPE=AUDIO)

지원: 일반 TS / fMP4 조각, AES-128 암호화, 바이트 범위(#EXT-X-BYTERANGE), 따로 있는 음성
미지원(Unsupported → 부르는 쪽이 yt-dlp 로 받음): 라이브, SAMPLE-AES 등 다른 암호화, 암호화된 fMP4 초기화 조각
"""
import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit

WORKERS = 4
RETRIES = 5


class Unsupported(Exception):
    """직접 받을 수 없는 HLS (yt-dlp 로 넘김)"""


class Cancelled(Exception):
    """사용자 중지"""


_ATTR_RE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^",]*)')


def _attrs(s):
    return {k: v.strip('"') for k, v in _ATTR_RE.findall(s)}


def _path_key(u):
    """주소에서 토큰(? 뒤)을 뺀 부분: 조각 구성 비교용"""
    p = urlsplit(u)
    return p.netloc.lower() + p.path


def _byterange(spec, next_off):
    """'길이@시작' -> (시작, 끝), 다음 시작"""
    n, _, o = spec.partition("@")
    start = int(o) if o else next_off
    return (start, start + int(n) - 1), start + int(n)


def parse_master(text, base):
    """마스터 목록이면 (가장 좋은 화질 주소, 따로 있는 음성 주소 또는 None, 설명), 아니면 None"""
    lines = [l.strip() for l in text.splitlines()]
    variants, audio = [], {}
    for i, l in enumerate(lines):
        if l.startswith("#EXT-X-STREAM-INF:"):
            uri = next((x for x in lines[i + 1:] if x and not x.startswith("#")), None)
            if uri:
                variants.append((_attrs(l.split(":", 1)[1]), urljoin(base, uri)))
        elif l.startswith("#EXT-X-MEDIA:"):
            a = _attrs(l.split(":", 1)[1])
            if a.get("TYPE") == "AUDIO":
                audio.setdefault(a.get("GROUP-ID"), []).append(a)
    if not variants:
        return None

    def rank(v):  # 해상도 높은 것, 같으면 비트레이트 높은 것 (음성만 있는 항목은 뒤로)
        w, _, h = v[0].get("RESOLUTION", "0x0").partition("x")
        return int(w or 0) * int(h or 0), int(v[0].get("BANDWIDTH") or 0)
    best = max(variants, key=rank)
    group = audio.get(best[0].get("AUDIO")) or []
    pick = next((a for a in group if a.get("DEFAULT") == "YES"), group[0] if group else None)
    audio_url = urljoin(base, pick["URI"]) if pick and pick.get("URI") else None
    return best[1], audio_url, best[0].get("RESOLUTION", "")


def parse_media(text, base, kind):
    """화질별 목록 -> 조각 목록 [{kind, url, range, key, iv, init, dur}]"""
    segs, key, seq, dur, rng, next_off, ended = [], None, 0, 0.0, None, 0, False
    for l in (x.strip() for x in text.splitlines()):
        if l.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            seq = int(l.split(":", 1)[1])
        elif l.startswith("#EXT-X-KEY:"):
            a = _attrs(l.split(":", 1)[1])
            method = a.get("METHOD", "NONE")
            if method == "NONE":
                key = None
            elif method == "AES-128" and a.get("URI"):
                key = (urljoin(base, a["URI"]), a.get("IV"))
            else:
                raise Unsupported("지원하지 않는 암호화 방식(%s)" % method)
        elif l.startswith("#EXT-X-MAP:"):
            if key:
                raise Unsupported("암호화된 초기화 조각")
            a = _attrs(l.split(":", 1)[1])
            r = _byterange(a["BYTERANGE"], 0)[0] if a.get("BYTERANGE") else None
            segs.append({"kind": kind, "url": urljoin(base, a["URI"]), "range": r, "key": None, "iv": None,
                         "init": True, "dur": 0.0})
        elif l.startswith("#EXTINF:"):
            dur = float(l.split(":", 1)[1].split(",")[0] or 0)
        elif l.startswith("#EXT-X-BYTERANGE:"):
            rng, next_off = _byterange(l.split(":", 1)[1], next_off)
        elif l.startswith("#EXT-X-ENDLIST"):
            ended = True
        elif l and not l.startswith("#"):
            iv = None
            if key:
                iv = bytes.fromhex(key[1][2:]) if key[1] and key[1].lower().startswith("0x") else seq.to_bytes(16, "big")
            segs.append({"kind": kind, "url": urljoin(base, l), "range": rng, "key": key[0] if key else None,
                         "iv": iv.hex() if iv else None, "init": False, "dur": dur})
            seq, dur, rng = seq + 1, 0.0, None
    if not ended:
        raise Unsupported("실시간(라이브) 방송")
    if not any(not s["init"] for s in segs):
        raise Unsupported("조각이 없는 목록")
    return segs


class _Fetcher:
    """yt-dlp 의 네트워크(쿠키·프록시 설정 포함)로 받기. 일시적 오류는 다시 시도"""

    def __init__(self, ydl, headers):
        from yt_dlp.networking import Request
        from yt_dlp.networking.exceptions import HTTPError
        self.ydl, self.headers, self.Request, self.HTTPError = ydl, dict(headers or {}), Request, HTTPError
        self.keys, self.lock = {}, threading.Lock()

    def get(self, url, rng=None):
        h = dict(self.headers)
        if rng:
            h["Range"] = "bytes=%d-%d" % rng
        for attempt in range(RETRIES):
            try:
                with self.ydl.urlopen(self.Request(url, headers=h)) as r:
                    return r.read()
            except self.HTTPError as e:
                # 403/404/410 등은 다시 해도 같음 (주소 만료 등) → 바로 실패
                if e.status not in (408, 429) and e.status < 500 or attempt == RETRIES - 1:
                    raise
            except Exception:
                if attempt == RETRIES - 1:
                    raise
            time.sleep(min(8, 1.5 ** attempt))

    def key(self, url):
        with self.lock:
            if url not in self.keys:
                k = self.get(url)
                if len(k) != 16:
                    raise Unsupported("AES 키 길이가 이상합니다 (%d바이트)" % len(k))
                self.keys[url] = k
            return self.keys[url]


def _decrypt(data, key, iv):
    from Cryptodome.Cipher import AES
    data = AES.new(key, AES.MODE_CBC, bytes.fromhex(iv)).decrypt(data)
    pad = data[-1] if data else 0
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        data = data[:-pad]
    return data


def _seg_name(s, i):
    return "%s%05d.seg" % (s["kind"], i)


def download(ydl, url, headers, work_dir, out_path, progress=None, stop=lambda: False, log=print,
             workers=WORKERS, ffmpeg=None):
    """url(m3u8) 을 out_path(mp4) 로. 받은 조각은 work_dir 에 남아 다음에 이어 받는다 (성공하면 지움)"""
    f = _Fetcher(ydl, headers)
    text = f.get(url).decode("utf-8", "replace")
    if not text.lstrip("\ufeff \t\r\n").startswith("#EXTM3U"):
        raise Unsupported("m3u8 목록이 아닙니다")
    master = parse_master(text, url)
    desc = ""
    if master:
        vurl, aurl, desc = master
        segs = parse_media(f.get(vurl).decode("utf-8", "replace"), vurl, "v")
        if aurl:
            segs += parse_media(f.get(aurl).decode("utf-8", "replace"), aurl, "a")
    else:
        segs = parse_media(text, url, "v")

    # 조각 구성이 처음 받을 때와 다르면 (다른 화질/다른 조각 나눔) 받은 조각을 버리고 처음부터
    plan = [[s["kind"], _path_key(s["url"]), s["range"], round(s["dur"], 3), s["init"]] for s in segs]
    plan_path = os.path.join(work_dir, "plan.json")
    if os.path.isdir(work_dir):
        try:
            with open(plan_path, encoding="utf-8") as fp:
                same = json.load(fp) == json.loads(json.dumps(plan))
        except (OSError, ValueError):
            same = False
        if not same:
            log("    조각 구성이 이전과 달라 처음부터 받습니다")
            shutil.rmtree(work_dir, ignore_errors=True)
    os.makedirs(work_dir, exist_ok=True)
    if not os.path.isfile(plan_path):
        with open(plan_path, "w", encoding="utf-8") as fp:
            json.dump(plan, fp)

    names = [_seg_name(s, i) for i, s in enumerate(segs)]
    have = [os.path.isfile(os.path.join(work_dir, n)) for n in names]
    total = len(segs)
    st = {"done": sum(have), "bytes": sum(os.path.getsize(os.path.join(work_dir, n)) for n, h in zip(names, have) if h),
          "new": 0, "t0": time.time(), "last": 0.0}
    log("    HLS 직접 받기: 조각 %d개%s%s%s" % (
        total, " (%s)" % desc if desc else "", ", 음성 따로" if any(s["kind"] == "a" for s in segs) else "",
        ", 이미 받은 조각 %d개 → 이어 받기" % st["done"] if st["done"] else ""))
    lock, halt, errors = threading.Lock(), threading.Event(), []

    def report(force=False):
        if not progress:
            return
        now = time.time()
        if not force and now - st["last"] < 0.3:
            return
        st["last"] = now
        el = max(0.001, now - st["t0"])
        speed = st["new"] / el if st["new"] else None
        est = st["bytes"] / st["done"] * total if st["done"] else None
        eta = (est - st["bytes"]) / speed if est and speed else None
        progress({"done_segs": st["done"], "total_segs": total, "bytes": st["bytes"], "est_total": est,
                  "speed": speed, "eta": eta})

    def work(i):
        if halt.is_set() or stop():
            halt.set()
            return
        s, dest = segs[i], os.path.join(work_dir, names[i])
        try:
            data = f.get(s["url"], tuple(s["range"]) if s["range"] else None)
            if s["key"]:
                data = _decrypt(data, f.key(s["key"]), s["iv"])
            tmp = dest + ".tmp"
            with open(tmp, "wb") as fp:
                fp.write(data)
            os.replace(tmp, dest)  # 다 받은 조각만 정식 이름
        except Exception as e:
            with lock:
                errors.append(e)
            halt.set()
            return
        with lock:
            st["done"] += 1
            st["bytes"] += len(data)
            st["new"] += len(data)
            report()

    report(True)
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(work, [i for i, h in enumerate(have) if not h]))
    if errors:
        raise errors[0]
    if stop() or st["done"] < total:
        raise Cancelled()
    report(True)
    _merge(segs, names, work_dir, out_path, ffmpeg or shutil.which("ffmpeg"))
    shutil.rmtree(work_dir, ignore_errors=True)
    return {"segments": total, "resolution": desc}


def _merge(segs, names, work_dir, out_path, ffmpeg):
    """조각들을 순서대로 ffmpeg 에 흘려 넣어 한 번에 mp4 로 (따로 있는 음성은 먼저 한 파일로 이어 붙임)"""
    if not ffmpeg:
        raise RuntimeError("ffmpeg 를 찾을 수 없습니다")
    vids = [os.path.join(work_dir, n) for s, n in zip(segs, names) if s["kind"] == "v"]
    auds = [os.path.join(work_dir, n) for s, n in zip(segs, names) if s["kind"] == "a"]
    cmd = [ffmpeg, "-y", "-v", "error", "-i", "pipe:0"]
    if auds:
        apath = os.path.join(work_dir, "audio.bin")
        with open(apath, "wb") as out:
            for p in auds:
                with open(p, "rb") as fp:
                    shutil.copyfileobj(fp, out, 1 << 20)
        cmd += ["-i", apath, "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0"]
    # AAC(ADTS) → mp4 변환 필터는 mp4 저장기가 필요할 때만 알아서 넣는다 (AC-3 등 다른 음성에 강제로 넣으면 실패)
    cmd += ["-c", "copy", "-dn", "-ignore_unknown"]
    tmp = out_path + ".tmp"
    cmd += ["-f", "mp4", tmp]
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    err = []
    t = threading.Thread(target=lambda: err.append(p.stderr.read()), daemon=True)
    t.start()
    try:
        for path in vids:
            with open(path, "rb") as fp:
                shutil.copyfileobj(fp, p.stdin, 1 << 20)
        p.stdin.close()
    except (BrokenPipeError, OSError):
        pass
    rc = p.wait()
    t.join(5)
    if rc != 0 or not os.path.isfile(tmp):
        msg = (err[0] if err else b"").decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError("합치기 실패 (ffmpeg): %s" % (msg[-1] if msg else rc))
    os.replace(tmp, out_path)
