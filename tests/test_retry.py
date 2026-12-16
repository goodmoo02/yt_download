import sys, threading, subprocess, tempfile, http.server
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
import yt_downloader as y, ytdl_host as host, hls_dl

seen=[]
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        seen.append(self.path)
        if self.path in ("/bad.mp4","/deny.mp4"):
            self.send_error(404 if self.path=="/bad.mp4" else 403)
            return
        data=(source/self.path[1:]).read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", {".mp4":"video/mp4",".ts":"video/mp2t",".m3u8":"application/vnd.apple.mpegurl"}[Path(self.path).suffix])
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

with tempfile.TemporaryDirectory() as tmp:
    source=Path(tmp)
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=30:duration=3','-f','lavfi','-i','sine=d=3','-c:v','libx264','-g','30','-sc_threshold','0','-c:a','aac','movie.mp4'],cwd=source,check=True)
    subprocess.run(['ffmpeg','-v','error','-i','movie.mp4','-c','copy','-hls_time','1','-hls_playlist_type','vod','index.m3u8'],cwd=source,check=True)
    srv=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=srv.serve_forever,daemon=True).start()
    base='http://127.0.0.1:'+str(srv.server_port)
    page=base+'/watch'
    dl=y.Downloader(str(source/'output'))
    def run(url,quick=True):
        service=host.Service()
        assert service.add(page,'page',items=[{'url':base+url,'referer':page,'alternates':[base+'/preview.mp4',base+'/movie.mp4']}],quick=quick)
        job=service.queue[0]
        return dl.process_page(page,job['items'],quick=job['quick'])
    try:
        assert run('/deny.mp4')['fail']==1 and '/movie.mp4' not in seen,seen
        assert run('/bad.mp4',False)['fail']==1 and '/movie.mp4' not in seen,seen
        assert run('/bad.mp4')['ok']==1 and '/movie.mp4' in seen and '/preview.mp4' not in seen,seen
        assert len(list((source/'output').rglob('*.mp4')))==1
        seen.clear()
        with patch.object(hls_dl,'download',side_effect=ConnectionResetError('10054')):
            assert run('/index.m3u8')['ok']==1 and '/index.m3u8' in seen and '/movie.mp4' not in seen,seen
        assert len(list((source/'output').rglob('*.mp4')))==2
        with patch.object(y.yt_dlp.YoutubeDL,'extract_info',return_value={'_type':'playlist','entries':[{'id':'1'},{'id':'2'}]}):
            try: dl.process_page(page,[],quick=True)
            except ValueError as exc: assert '본편' in str(exc)
            else: raise AssertionError('multiple items accepted')
        for msg in ('HTTP Error 403', 'HTTP Error 429','protected','no space left','login required','DRM'):
            assert not y.retry_media_error(ValueError(msg))
        with patch.object(hls_dl,'download',side_effect=hls_dl.Cancelled()):
            assert run('/stopped.m3u8')['fail']==1
        with patch.object(hls_dl,'download',side_effect=hls_dl.Unsupported('지원하지 않는 암호화 방식')):
            assert run('/protected.m3u8')['fail']==1
        assert '/stopped.m3u8' not in seen and '/protected.m3u8' not in seen
        print('PASS native fallback, HLS, cancellation, restricted access, multi-entry refusal, manual mode')
    finally:
        dl.archive.db.close()
        srv.shutdown()
        srv.server_close()
