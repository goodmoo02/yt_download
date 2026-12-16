// Runs in an isolated world in the selected player's document. Never read
// player scripts or credentials. Only use resources already loaded by playback.
async function tsPlayback(mode, origin, options) {
  const roots=[document], videos=[];
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots.push(el.shadowRoot);
    for (const v of root.querySelectorAll("video"))
      if (v.videoWidth && Number.isFinite(v.duration) && v.duration>30 && v.currentSrc.startsWith("blob:")) videos.push(v);
  }
  if (videos.length!==1 || videos[0].mediaKeys) return "일반 VOD 플레이어 하나를 확인할 수 없습니다.";
  const video=videos[0];
  function resource(e) {
    if(!["fetch","xmlhttprequest"].includes(e.initiatorType) || e.responseStatus && e.responseStatus!==200) return false;
    try {
      const u=new URL(e.name);
      return u.origin===origin && !u.username && !u.password && !/\.(key|json|js|css|m3u8|mpd|vtt|srt)$/i.test(u.pathname);
    } catch {return false;}
  }
  const history=()=>[...new Set(performance.getEntriesByType("resource").filter(resource).sort((a,b)=>a.startTime-b.startTime).map(e=>e.name))];
  function parseTS(data) {
    if (data.length<564 || data.length%188) return;
    let first=Infinity, last=-1, count=0, audio=0;
    for(let i=0;i<data.length;i+=188) {
      if(data[i]!==0x47 || data[i+1]&128 || data[i+3]&192) return;
      if(!(data[i+1]&64) || !(data[i+3]&16)) continue;
      const p=i+4+(data[i+3]&32 ? data[i+4]+1 : 0);
      if (p+14>i+188 || data[p] || data[p+1] || data[p+2]!==1 || !(data[p+7]&128)) continue;
      const id=data[p+3];
      if (id>=192 && id<224) audio++;
      if (id<224 || id>239) continue;
      const t=(data[p+9]&14)*536870912+data[p+10]*4194304+(data[p+11]&254)*16384+data[p+12]*128+(data[p+13]>>1);
      if(t<first) first=t;
      if(t>last) last=t;
      count++;
    }
    if(count>=2 && last>first && last-first<90000*90)
      return {first,last,count,audio,data,step:Math.round((last-first)/(count-1))};
  }
  async function load(url, detail) {
    if(video.mediaKeys) return;
    const r=await fetch(url,{cache:"force-cache",credentials:"omit",redirect:"error",signal:AbortSignal.timeout(12000)});
    if(detail) { detail.info="HTTP "+r.status;detail.status=r.status;detail.retry=Number(r.headers.get("retry-after"))||0; }
    if (r.status!==200 || !r.body || Number(r.headers.get("content-length"))>12*1024*1024) return;
    const reader=r.body.getReader(),chunks=[];
    let total=0;
    try {
      for (;;) {
        const {value,done}=await reader.read();
        if(done) break;
        if (!value) continue;
        total+=value.length;
        if(total>12*1024*1024) return;
        chunks.push(value);
      }
    } finally {reader.cancel().catch(()=>{});}
    const data=new Uint8Array(total);
    let offset=0;
    for(const chunk of chunks) {data.set(chunk,offset);offset+=chunk.length;}
    if(detail) detail.info+=" · "+total+" B · "+(data[0]===71?"TS":"기타")+" · 나머지 "+total%188;
    return parseTS(data);
  }
  if(mode==="probe") {
    const urls=history(), summary=[];
    const sec=n=>(n/90000).toFixed(2);
    const lastPos=globalThis.__ytTsTask?.gap, interval=globalThis.__ytTsTask?.interval;
    const at=interval && lastPos ? Math.round(lastPos/interval)+1 : 1;
    for(const url of new Set([...urls.slice(1,2),...urls.slice(at,at+3),...urls.slice(-2)])) {
      try {
        const detail={};
        const x=await load(url,detail);
        summary.push(x ? sec(x.first)+"~"+sec(x.last+x.step)+(x.audio?" AV":" V") : detail.info||"미확인");
      } catch(e) {summary.push("읽기 실패 "+e.name);}
    }
    const b=video.buffered,ranges=[];
    for(let i=0;i<b.length;i++) ranges.push(Math.floor(b.start(i))+"~"+Math.floor(b.end(i)));
    return "TS 검사 · 기록 "+urls.length+"개 · "+summary.join(" / ")+" · 버퍼 "+ranges.slice(-3).join(", ")+"초";
  }
  if(mode!=="save") return "지원하지 않는 요청입니다.";
  if(globalThis.__ytTsTask?.active) return "TS 저장이 진행 중입니다.";
  const task={active:true,message:"TS 저장 준비 중",interval:globalThis.__ytTsTask?.interval};
  globalThis.__ytTsTask=task;
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const queue=[],seen=new Set(),completed=new Set(),samples=new Map();
  let sid, observer, saved, original, playing;
  const originalSrc=video.currentSrc;
  function add(url) {
    if(!seen.has(url) && !completed.has(url)) { seen.add(url); queue.push(url); }
  }
  async function readPart(url) {
    if(samples.has(url)) {
      const part=samples.get(url);
      samples.delete(url);
      return part;
    }
    for(let n=0;n<3;n++) {
      const info={};
      try {
        const x=await load(url,info);
        if(x) return x;
        if([401,403,410].includes(info.status)) throw Error("서버가 요청을 거절했습니다. "+info.info);
        if(info.status===429) {
          if(n===2 || info.retry>60) throw Error("서버에서 요청 대기를 요구했습니다. 잠시 후 이어받으세요.");
          task.message="TS 저장 · 서버 응답 대기 중";
          await sleep(Math.max(info.retry,15*(n+1))*1000);
          continue;
        }
        if(info.status===200 || info.status===404) return null;
      } catch(e) {
        if(info.status && [401,403,410,429].includes(info.status)) throw e;
      }
      if(n<2) await sleep(900*(n+1));
    }
    return null;
  }
  async function native(op,extra={}) {
    const response=await chrome.runtime.sendMessage({type:"api",method:"POST",path:"/ts-save",body:{op,sid,...extra}});
    if (!response?.ok) throw Error(response?.error||"다운로더 연결이 끊겼습니다.");
    return response.data;
  }
  function encode(bytes) {
    const parts=[];
    for(let n=0;n<bytes.length;n+=16384) parts.push(String.fromCharCode(...bytes.subarray(n,n+16384)));
    return btoa(parts.join(""));
  }
  async function collect() {
    const duration=video.duration;
    saved=await native("start",{page:options.page,title:options.title,duration});
    task.gap=saved.next;
    sid=saved.sid;
    const valid=()=>video.isConnected && !video.mediaKeys && video.currentSrc===originalSrc &&
      Math.abs(video.duration-duration)<.5;
    if(!valid()) throw Error("플레이어가 바뀌었습니다.");
    if(options.quickToken && !saved.complete) {
      let verified=false;
      for(const url of history().slice(0,5)) {
        const part=await readPart(url);
        samples.set(url,part);
        if(part?.audio) {
          task.interval=(part.last+part.step-part.first)/90000;
          verified=true;
          break;
        }
      }
      if(!verified || !valid()) throw Error("본편의 영상과 음성을 확인할 수 없습니다.");
    }
    original=video.currentTime;
    playing=!video.paused;
    video.pause();
    observer=new PerformanceObserver(list=>{
      for (const e of list.getEntries()) if(resource(e)) add(e.name);
    });
    observer.observe({type:"resource"});
    const old=history();
    // Use the measured interval to skip old history on resume. The player,
    // never a synthesized address, supplies any missing resource after a seek.
    if(saved.next>0 && !task.interval) {
      for(const url of old.slice(0,3)) {
        const x=await readPart(url);
        if(x?.audio && x.first<900000) { task.interval=(x.last+x.step-x.first)/90000;break; }
      }
    }
    const skip=task.interval ? Math.max(0,Math.floor(saved.next/task.interval)-2) : 0;
    for(const url of old.slice(skip)) add(url);
    let lastSeek=-1, stalls=0, start=performance.now(), seekAt=0;
    while(!saved.complete) {
      if (!valid()) throw Error("플레이어가 바뀌었습니다.");
      if(performance.now()-start>3*3600000) throw Error("수집 제한 시간을 넘겼습니다.");
      if(queue.length) {
        const batch=queue.splice(0,2);
        const parts=await Promise.all(batch.map(readPart));
        for(let n=0;n<parts.length;n++) {
          const part=parts[n];
          if(!part?.audio) continue;
          completed.add(batch[n]);
          task.interval||=(part.last+part.step-part.first)/90000;
          if(saved.next>0 && part.last/90000<saved.next-.5) continue;
          if(!valid()) throw Error("원본 재생 정보가 달라졌습니다.");
          saved=await native("put",{data:encode(part.data)});
          task.gap=saved.next;
          task.message="TS 저장 · "+saved.count+"개 · "+Math.floor(saved.next)+" / "+Math.round(duration)+"초";
          if(saved.complete) break;
        }
        if(!saved.complete) await sleep(180);
        continue;
      }
      // Ask the player to load the next gap normally. Only completed fetch/XHR
      // resources from that player and that one permitted server are consumed.
      if(lastSeek!==saved.next || performance.now()-seekAt>6000) {
        stalls=lastSeek===saved.next?stalls+1:0;
        if(stalls>=4) throw Error("구간을 더 불러올 수 없습니다. "+Math.floor(saved.next)+"초부터 이어받을 수 있습니다.");
        lastSeek=saved.next;
        seekAt=performance.now();
        if(stalls) {
          const missed=[...seen].filter(url=>!completed.has(url)).slice(-12);
          seen.clear();
          if(stalls===2) for(const url of missed) add(url);
        }
        const target=Math.max(0,Math.min(duration-.1,saved.next+[.2,-.7,1.2,.05][stalls]));
        video.currentTime=target;
        if(stalls===1 && playing) await video.play().catch(()=>{});
      }
      if (!video.paused && video.currentTime>saved.next+2) video.pause();
      await sleep(250);
    }
    observer.disconnect();
    task.message="TS 저장 · MP4 병합 및 길이 확인 중";
    await native("finish");
    sid=null;
    task.message="TS 저장 완료 · "+Math.round(duration)+"초";
  }
  let success=false;
  collect().then(()=>{success=true;}).catch(async error=>{
    success=/^이미 받은 영상/.test(error.message);
    task.message=(success?"":"TS 저장 중지 · ")+error.message;
    if (sid) await native("cancel").catch(()=>{});
  }).finally(()=>{
    observer?.disconnect();
    task.active=false;
    if(options.quickToken) chrome.runtime.sendMessage({type:"quickResult",token:options.quickToken,
      done:success,message:success && !sid && task.message.startsWith("TS 저장 완료") ?
      "저장했습니다. 폴더에서 영상을 확인하세요." : task.message}).catch(()=>{});
    if(original!==undefined && video.isConnected && video.currentSrc===originalSrc) {
      video.currentTime=original;
      if(playing) video.play().catch(()=>{}); else video.pause();
    }
  });
  return options.quickToken ? {started:true} : task.message;
}

function tsControls(tab,note) {
  const box=document.createElement("div");
  note.after(box);
  let key="";
  return (state)=>{
    const p=state.seen?.probes?.find(x=>x.ts>=2);
    const verified=p && Object.entries(p.tsOrigins||{}).filter(([,n])=>n>=2);
    const r=verified?.length===1 ? {...p,origin:verified[0][0]} : null;
    const id=r ? r.documentId+r.origin : "";
    if(key===id) return !!id;
    key=id;box.replaceChildren();
    if(!r || !state.enabled || !p.documentId) return false;
    const result=document.createElement("div");
    result.className="hint";result.style.overflowWrap="anywhere";
    async function run(mode) {
      result.textContent="TS 영상 시간 확인 중…";
      try {
        const [active]=await chrome.tabs.query({active:true,currentWindow:true});
        if(active?.id!==tab.id || active.url!==tab.url) throw Error("탭이 바뀌었습니다.");
        const host=new URL(r.origin);
        if (!await chrome.permissions.contains({origins:[host.protocol+"//"+host.hostname+"/*"]})) throw Error("영상 서버 권한이 없습니다.");
        const [reply]=await chrome.scripting.executeScript({target:{tabId:tab.id,documentIds:[p.documentId]},
          func:tsPlayback,args:[mode,r.origin,{page:tab.url,title:tab.title}]});
        result.textContent=reply?.result||"플레이어가 바뀌었습니다.";
        if(mode==="save") monitor();
      } catch(e) {result.textContent="TS 확인 실패 · "+e.message;}
    }
    const probe=document.createElement("button");
    probe.className="sub";probe.textContent="TS 영상 구간 검사 · "+new URL(r.origin).hostname;
    probe.accessKey="i";probe.title="Alt+I";
    probe.onclick=()=>run("probe");
    const save=document.createElement("button");
    save.className="main";save.textContent="TS 영상 전체 저장 (Alt+S)";save.accessKey="s";
    const hint=document.createElement("div");
    hint.className="hint";
    hint.textContent="저장 중 플레이어가 빠진 구간으로 이동합니다. 탭을 열어 두세요. 중지 후 같은 페이지에서 다시 누르면 이어받습니다.";
    save.onclick=()=>run("save");
    let watching=false;
    async function monitor() {
      if (watching || key!==id) return;
      watching=true;
      try {
        const [m]=await chrome.scripting.executeScript({target:{tabId:tab.id,documentIds:[p.documentId]},
          func:()=>globalThis.__ytTsTask||null});
        if (m?.result) {
          if(m.result.active || !result.textContent || result.textContent.startsWith("TS 저장")) result.textContent=m.result.message;
          save.disabled=probe.disabled=!!m.result.active;
          if(m.result.active) setTimeout(monitor,1500);
        }
      } catch {}
      finally {watching=false;}
    }
    box.append(probe,save,hint,result);
    monitor();
    return true;
  };
}
