import json, shutil, subprocess, tempfile, threading, http.server,sys
from pathlib import Path
root=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(root))
import ts_save
started=[]
results=[]
done=threading.Event()
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path=self.path
        if path in ('/main.mp4','/ad.mp4','/other.mp4','/fallback.mp4'):
            data=(work/'movie.mp4').read_bytes()
            self.send_response(200);self.send_header('Content-Type','video/mp4')
            self.send_header('Content-Length',str(len(data)));self.end_headers()
            self.wfile.write(data);return
        if path=='/hls.m3u8':
            self.send_response(200);self.send_header('Content-Type','application/vnd.apple.mpegurl')
            self.end_headers();self.wfile.write((work/'index.m3u8').read_bytes());return
        self.send_response(200)
        self.send_header('Content-Type','video/mp4' if path=='/movie' else 'video/mp2t' if path.endswith('.ts') else 'application/octet-stream' if path.startswith('/chunk') else 'text/html')
        self.end_headers()
        if path=='/direct':
            self.wfile.write(b"<video width=100 muted src='/ad.mp4'></video><iframe width=600 height=340 src='/directframe'></iframe>")
        if path=='/directframe':
            self.wfile.write(b"<video autoplay muted src='/main.mp4'></video>")
        if path=='/ambiguous':
            self.wfile.write(b"<video width=200 muted src='/other.mp4'></video><video width=200 muted src='/main.mp4'></video>")
        if path=='/external':
            self.wfile.write(("<iframe width=640 height=360 src='http://localhost:%s/embed'></iframe>"%srv.server_port+
                "<iframe title='banner' width=1000 height=500 src='http://localhost:%s/ads/'></iframe>"%srv.server_port).encode())
        if path=='/sources':
            self.wfile.write(b"""<video autoplay muted width=680><source src="/main.mp4"><source src="/fallback.mp4">
                <source src="/preview.mp4"></video><video autoplay muted class=adslot src="/other.mp4"></video>""")
        if path=='/generic':
            self.wfile.write(b"<video class='preview' muted autoplay src='/other.mp4'></video><iframe width=600 height=340 src='/streamts'></iframe>")
        if path=='/hls':
            self.wfile.write(b"<video muted autoplay></video><script>fetch('/movie').then(r=>r.blob()).then(b=>{document.querySelector('video').src=URL.createObjectURL(b);fetch('/hls.m3u8');});</script>")
        if path=='/xvideos/test':
            self.wfile.write(b"<video width=100 muted src='/ad.mp4'></video><iframe width=600 height=340 src='/vv/test'></iframe>")
        if path=='/vv/test':
            self.wfile.write(b"""<button aria-label="click to play" onclick="this.outerHTML='<iframe width=500 height=300 src=/stream></iframe>'">Start</button>""")
        if path in ('/stream','/streamts'):
            self.wfile.write(b"""<video muted autoplay loop></video><script>
            const suffix=location.pathname==='/streamts'?'.ts':'';
            const v=document.querySelector('video');
            v.onseeked=()=>{const n=Math.floor(v.currentTime/4);fetch('/chunk'+n+suffix)};
            fetch('/movie').then(r=>r.blob()).then(blob=>{v.src=URL.createObjectURL(blob);fetch('/chunk0'+suffix);fetch('/chunk1'+suffix);});
            </script>""")
        if path=='/movie': self.wfile.write((work/'movie.mp4').read_bytes())
        if path.startswith('/chunk'): self.wfile.write((work/('index'+path[6:].removesuffix('.ts')+'.ts')).read_bytes())
    def do_POST(self):
        req=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        if self.path=='/end':
            print('Browser',req);results.extend(req);done.set();self.send_response(200);self.end_headers();return
        if self.path=='/queue':
            started.append(req)
            self.send_response(200);self.end_headers();self.wfile.write(b'{"added":true}');return
        try: reply={'ok':True,'data':ts_save.handle(req,work/'out',print)}
        except Exception as e: reply={'ok':False,'error':str(e)}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(reply).encode())
srv=http.server.ThreadingHTTPServer(("127.0.0.1",0),Handler)
threading.Thread(target=srv.serve_forever,daemon=True).start()
url="http://127.0.0.1:"+str(srv.server_port)
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
    work=Path(tmp)
    subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=320x180:rate=30000/1001:duration=40','-f','lavfi','-i','sine=d=40','-c:v','libx264','-g','120','-sc_threshold','0','-c:a','aac','movie.mp4'],cwd=work,check=True)
    subprocess.run(['ffmpeg','-v','error','-i','movie.mp4','-c','copy','-hls_time','4','-hls_playlist_type','vod','index.m3u8'],cwd=work,check=True)
    ext=work/'ext'
    shutil.copytree(root/'extension',ext)
    m=json.loads((ext/'manifest.json').read_text(encoding='utf-8-sig'))
    m.pop("key",None)
    m["host_permissions"]=["http://127.0.0.1/*"]
    (ext/"manifest.json").write_text(json.dumps(m),encoding="utf8")
    simulated=ext/"quick-download.js"
    # Simulate the on-demand iframe only. Do not request real-site permissions
    # from a loopback fixture. Optional host prompts are tested separately.
    simulated.write_text(simulated.read_text(encoding="utf8").replace(
        "const isTarget=url=>","const isTarget=url=>url.endsWith('/xvideos/test')||").replace(
        'const known=scan.skipPreviews &&', 'const known=scan.skipPreviews && !tab.url.startsWith("http://127.0.0.1:") &&'),encoding="utf8")
    with (ext/'background.js').open('a',encoding='utf8') as f:
        f.write("""
    api=async(path,method,body)=>{
      if (path.startsWith('/status')) return {logs:[],queue:[],seq:0};
      if (path==='/settings')return {cookie_browsers:[]};
      if (path==='/check') return {done:[]};
      const r=await fetch(path==='/download'?'BASE/queue':'BASE/save',{method:'POST',body:JSON.stringify(body)}).then(r=>r.json());
      if (r.ok===false) throw Error(r.error);
      return r.data||r;
    };
    chrome.runtime.onInstalled.addListener(async()=>{
      const states=[];
      for(const page of ['external','direct','sources','hls','ambiguous','generic','xvideos/test','xvideos/test']) {
        const t=await chrome.tabs.create({url:'BASE/'+page,active:true});
        await new Promise(r=>setTimeout(r,1300));
        const pop=await chrome.tabs.create({url:chrome.runtime.getURL("popup.html"),active:false});
        let entry,closed=false;
        for(let k=0;k<80;k++){
          await new Promise(r=>setTimeout(r,250));
          if(page==='external') {
            const hint=(await chrome.storage.session.get("quickHint:"+t.id))["quickHint:"+t.id];
            if(hint){entry={phase:'prompt',message:hint.origins.join(',')};break}
            continue;
          }
          entry=(await chrome.storage.session.get("quick:"+t.id))["quick:"+t.id];
          if(entry && !closed){
            await chrome.tabs.remove(pop.id);
            closed=true;
          }
          if(entry && ['queued','error','choose','done','grant'].includes(entry.phase))break;
        }
        states.push([page,entry?.phase,entry?.message]);
        if(!closed)await chrome.tabs.remove(pop.id);
        await chrome.tabs.remove(t.id);
      }
      await fetch('BASE/end',{method:'POST',body:JSON.stringify(states)})
    });
    """.replace('BASE',url))
    with (ext/'popup.js').open('a',encoding='utf8') as f:
        f.write("""
        const autoTest=setInterval(()=>{
          const b=document.getElementById('quickDownload');
          if(!b||b.disabled)return;
          clearInterval(autoTest);
          if(!document.getElementById('quickNote').textContent.includes('localhost') && !document.getElementById('otherWays').open && b.textContent==='다운로드')b.click();
        },50);
        """)
    import os
    exe=os.environ.get("BRAVE_EXE",r'C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe')
    p=subprocess.Popen([exe,'--headless=new','--disable-gpu','--disable-background-networking','--no-first-run','--no-default-browser-check','--user-data-dir='+tmp+'/profile','--load-extension='+str(ext),'--disable-extensions-except='+str(ext),'about:blank'],creationflags=subprocess.CREATE_NO_WINDOW,stderr=subprocess.DEVNULL)
    try: print('Harness responded:',done.wait(80))
    finally:
        p.terminate()
        p.wait(timeout=10)
    print('Native queue',[[x['url'],len(x['items']),x['items'][0]['url'] if x['items'] else ''] for x in started])
    assert [r[1] for r in results]==['prompt','queued','queued','queued','choose','done','done','done'],results
    assert results[0][2]=='http://localhost/*'
    assert len(started)==3 and all(x['quick'] and len(x['items'])==1 for x in started)
    assert [x['items'][0]['url'].split('/')[-1] for x in started]==['main.mp4','main.mp4','hls.m3u8']
    assert started[1]['items'][0]['alternates']==[url+'/fallback.mp4']
    assert '이미 받은' in results[-1][-1]
    # Same fixture on two different pages. The hash index retains a single file.
    import sqlite3
    db=sqlite3.connect(work/'out'/'downloads.db')
    records=db.execute('SELECT filepath FROM videos').fetchall()
    db.close()
    assert len(records)==2 and len(set(records))==1 and Path(records[0][0]).is_file()
    assert len(list((work/'out').rglob('*.mp4')))==1
    print('PASS preflight, alternate sources, HLS, ambiguous, generic TS, embedded TS, duplicate by hash + by ID')
