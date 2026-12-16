// Runs in the isolated world of each permitted frame. Only metadata leaves the frame.
function inspectPlayerFrame() {
  const roots=[document], players=[];
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots.push(el.shadowRoot);
    for (const v of root.querySelectorAll("video")) {
      const src=v.currentSrc||v.src||"";
      if (!src && !v.srcObject) continue;
      const box=v.getBoundingClientRect();
      const width=Math.max(0,Math.min(innerWidth,box.right)-Math.max(0,box.left));
      const height=Math.max(0,Math.min(innerHeight,box.bottom)-Math.max(0,box.top));
      const type=v.srcObject?"스트림":src.startsWith("blob:")?"blob":/^https?:/i.test(src)?"HTTP":"기타";
      players.push({width:v.videoWidth,height:v.videoHeight,seconds:Number.isFinite(v.duration)?v.duration:null,
        position:Math.floor(v.currentTime||0),area:Math.round(width*height),type,
        playing:!v.paused&&!v.ended&&v.readyState>=2,keys:!!v.mediaKeys});
    }
  }
  const counts={lists:0,files:0,parts:0,other:0};
  const otherTypes=new Map();
  for(const e of performance.getEntriesByType("resource")) {
    if(!/^https?:\/\//i.test(e.name)) continue;
    const path=new URL(e.name).pathname;
    if(/\.(m3u8|mpd)$/i.test(path)||/mpegurl|dash\+xml/i.test(e.contentType||"")) counts.lists++;
    else if(/\.(ts|m4s|cmfv|cmfa)$/i.test(path)) counts.parts++;
    else if(/\.(mp4|mov|m4v|webm|mkv)$/i.test(path)||e.initiatorType==="video") counts.files++;
    else if(["fetch","xmlhttprequest"].includes(e.initiatorType)) {
      counts.other++;
      const mime=e.contentType||"";
      const label=mime.startsWith("video/")?"영상":mime.includes("json")?"JSON":
        mime.includes("octet-stream")?"바이너리":mime?"기타":"형식 미제공";
      const key=new URL(e.name).origin+" · "+label;
      if (!otherTypes.has(key)) otherTypes.set(key,{requests:0,paths:new Set(),urls:new Set()});
      const summary=otherTypes.get(key);
      summary.requests++;summary.paths.add(path);summary.urls.add(e.name);
    }
  }
  const types=Array.from(otherTypes,([k,v])=>[k,v.requests,v.paths.size,v.urls.size]);
  return {players,counts,types:types.sort((a,b)=>b[1]-a[1]).slice(0,6)};
}

function playbackTime(n) {
  if(!Number.isFinite(n)||n<0) return "길이 미확인";
  return [Math.floor(n/3600),Math.floor(n/60)%60,Math.floor(n)%60].map(v=>String(v).padStart(2,"0")).join(":");
}

function setupLiveMedia(tab) {
  const el=id=>document.getElementById("live"+id);
  const toggle=el("Toggle"), list=el("List"), download=el("Save"), note=el("Note");
  const pattern=url=>{const u=new URL(url);return u.protocol+"//"+u.hostname+"/*";};
  const status=text=>{el("Status").textContent=text;};
  const onNjav=/(^|\.)njav\.com$/i.test(new URL(tab.url).hostname);
  const adFrame=host=>/(^|\.)(alanbase\.com|rmhfrtnd\.com)$/i.test(host);
  // 페이지(맨 위 프레임)에 들어 있는 플레이어 iframe 의 출처 패턴 (광고·추적·유튜브 제외)
  // 플레이어가 다른 사이트에 있으면, 그 사이트 권한도 있어야 브라우저가 플레이어의 요청을 알려 준다
  async function playerOrigins() {
    try {
      const frames=await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},func:()=>{
        const out=[], roots=[document];
        for (const root of roots) {
          for (const n of root.querySelectorAll("*")) if (n.shadowRoot) roots.push(n.shadowRoot);
          for (const f of root.querySelectorAll("iframe"))
            for (const v of [f.src, f.dataset.src]) { try { if (v) out.push(new URL(v, location.href).origin); } catch {} }
        }
        return out;
      }});
      const ads=typeof AD_HOSTS!=="undefined" ? AD_HOSTS : /(^|\.)(doubleclick\.net|googlesyndication\.com)$/i;
      const self=pattern(tab.url);
      return [...new Set(frames.flatMap(r=>r.result||[]).filter(u=>/^https?:\/\//.test(u)).map(pattern))].filter(p=>{
        const host=new URL(p.slice(0,-2)).hostname;
        return p!==self && !ads.test(host) && !adFrame(host) && !/(^|\.)youtube(-nocookie)?\.com$/i.test(host);
      }).slice(0,8);
    } catch { return []; }
  }
  // 권한 창이 뜨면 팝업이 닫힐 수 있다. 할 일을 적어 두었다가, 팝업을 다시 열면 이어서 한다
  const pendKey="livePending:"+tab.id;
  async function ask(origins, action) {
    origins=[...new Set(origins)];
    if (await chrome.permissions.contains({origins})) return true;
    await chrome.storage.session.set({[pendKey]:{action,origins,at:Date.now(),pageOrigin:new URL(tab.url).origin}});
    const ok=await chrome.permissions.request({origins});
    await chrome.storage.session.remove(pendKey);
    return ok;
  }
  async function resumePending() {
    const p=(await chrome.storage.session.get(pendKey))[pendKey];
    if (!p) return false;
    await chrome.storage.session.remove(pendKey);
    if (p.pageOrigin!==new URL(tab.url).origin || Date.now()-p.at>180000 || !await chrome.permissions.contains({origins:p.origins})) return false;
    status("허용됐습니다. 이어서 진행합니다.");
    await Promise.all([inspect(),update(p.action==="on"?"on":"scan")]);
    return true;
  }
  const info=document.createElement("div");
  const network=document.createElement("div");
  network.className="hint";
  note.after(network);
  const showTS=tsControls(tab,note);
  const choice=document.createElement("div");
  note.before(choice);
  // Only offer this optional scope when the user has already approved a host in
  // the rotating player family. Never add it to a batch or request it on load.
  const rotating=document.createElement("div");
  choice.after(rotating);
  async function explainHostChange(rev) {
    if (!onNjav || rev!==playerRun) return;
    const origins=["https://*.playfree.cyou/*"];
    if (await chrome.permissions.contains({origins})) return;
    const old=(await chrome.permissions.getAll()).origins||[];
    if (rev!==playerRun || !old.some(p=>/^https:\/\/[a-z0-9.-]+\.playfree\.cyou\/\*$/i.test(p))) return;
    const explanation=document.createElement("div");
    explanation.className="hint";
    explanation.textContent="새로고침하면 플레이어 주소가 바뀔 수 있습니다. 현재 주소만 허용하려면 영상 우클릭 → YT 다운로더: 이 플레이어 확인을 선택하세요.";
    const btn=document.createElement("button");
    btn.className="sub";
    btn.textContent="playfree.cyou 및 하위 도메인 허용";
    btn.onclick=async()=>{
      btn.disabled=true;
      try {
        if(!await ask(origins,"scan")) return status("권한 요청을 취소했습니다.");
        await Promise.all([inspect(),update("scan")]);
      } catch(e) {status(e.message);}
      finally {btn.disabled=false;}
    };
    rotating.replaceChildren(explanation,btn);
  }
  let selectedFrame=null;
  info.id="playerReport";
  info.style.cssText="margin:6px 0;padding:6px 8px;border-radius:6px;background:rgba(128,128,128,.12);font-size:12px;overflow-wrap:anywhere";
  note.before(info);
  let playerRun=0, currentPlayer=null, hasTS=false;
  const playbackNotice=document.createElement("div");
  playbackNotice.className="hint";
  info.after(playbackNotice);
  function explainPlayer() {
    playbackNotice.textContent="";
    if (!enabled || hasTS || !currentPlayer || list.children.length || currentPlayer.type!=="blob") return;
    const counts=currentPlayer.counts;
    if (!counts.lists && !counts.files && currentPlayer.seconds>30) {
      playbackNotice.textContent="플레이어는 확인됐지만 저장할 영상 파일이나 재생 목록 주소를 찾지 못했습니다. blob은 브라우저 내부 주소입니다.";
    }
  }
  async function inspect() {
    const rev=++playerRun;
    try {
      const results=await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},func:inspectPlayerFrame});
      if(rev!==playerRun) return;
      const players=results.flatMap(f=>(f.result?.players||[]).map(p=>({...p,frame:f.frameId,counts:f.result.counts,types:f.result.types})));
      const previewOnly=p=>previewHost && p.width>0 && p.width<=320 && p.seconds>0 && p.seconds<=30;
      players.sort((a,b)=>Number(b.frame===selectedFrame)-Number(a.frame===selectedFrame)||
          Number(!!previewOnly(a))-Number(!!previewOnly(b))||Number(b.area>0)-Number(a.area>0)||
          Number(b.playing)-Number(a.playing)||b.area-a.area||(b.seconds||0)-(a.seconds||0));
      const top=players[0];
      currentPlayer=top;
      explainPlayer();
      info.replaceChildren();
      rotating.replaceChildren();
      if (!top || previewOnly(top)) explainHostChange(rev).catch(e=>status(e.message));
      if (!top) {
        info.textContent="재생 정보 · 접근 가능한 프레임 "+results.length+"개에서 플레이어를 확인하지 못했습니다.";
        return;
      }
      const line=document.createElement("strong");
      line.textContent=(previewOnly(top)?"짧은 미리보기만 확인됨":"플레이어 후보")+" · 프레임 #"+top.frame+" · "+(top.playing?"재생 중":"대기 / 일시정지");
      const meta=document.createElement("div");
      meta.textContent=playbackTime(top.position)+" / "+playbackTime(top.seconds)+" · "+
        (top.width?top.width+"×"+top.height:"해상도 미확인")+" · "+top.type+(top.keys?" · MediaKeys 연결됨":"");
      const c=top.counts;
      const diag=document.createElement("div");
      diag.textContent="요청 진단 · 목록 "+c.lists+" · 파일 "+c.files+" · 조각 "+c.parts+" · 기타 데이터 "+c.other;
      info.append(line,meta,diag);
      if (top.types.length && !c.lists && !c.files) {
        const details=document.createElement("details"), summary=document.createElement("summary");
        summary.textContent="기타 데이터 분류 (영상 여부 미확인)";
        details.append(summary);
        for (const [label,n,paths,urls] of top.types) {
          const row=document.createElement("div");
          row.textContent="요청 분류 · "+label+" · "+n+"건 · 경로 "+paths+"개 · 주소 "+urls+"개";
          details.append(row);
        }
        info.append(details);
      }
      if (players.length>1) {
        const details=document.createElement("details"), summary=document.createElement("summary");
        summary.textContent="다른 영상 요소 "+(players.length-1)+"개";
        details.append(summary);
        for(const p of players.slice(1,21)) {
          const row=document.createElement("div");
          row.textContent="#"+p.frame+" · "+playbackTime(p.seconds)+" · "+p.width+"×"+p.height+" · "+p.type+(p.playing?" · 재생 중":"");
          details.append(row);
        }
        info.append(details);
      }
    } catch(e) {
      if(rev===playerRun) info.textContent="재생 정보 확인 실패 · "+e.message;
    }
  }
  async function checkPick() {
    const k="picked:"+tab.id;
    const picked=(await chrome.storage.session.get(k))[k];
    if (!picked || Date.now()-picked.at>300000) return;
    selectedFrame=picked.frameId;
    const origins=[pattern(picked.origin)];
    choice.style.overflowWrap="anywhere";
    choice.textContent="선택한 플레이어 #"+picked.frameId+" · "+picked.origin+" ";
    if (await chrome.permissions.contains({origins})) return;
    const allow=document.createElement("button");
    allow.className="sub";
    allow.textContent="선택한 플레이어 접근 허용";
    allow.onclick=async()=>{
      try {
        if (!await ask(origins,"scan")) return status("권한 요청을 취소했습니다.");
        allow.remove();
        await inspect();
        if (enabled) await update("scan");
      } catch(e) {status(e.message);}
    };
    choice.append(allow);
  }
  checkPick().catch(e=>status(e.message)).finally(inspect);
  // This site's static host serves unrelated preview clips. Keep the rule local.
  const previewHost=onNjav ? "static.javcdn.vip" : "";
  const preview=(host,format)=>previewHost && host===previewHost && !["HLS","DASH"].includes(format);
  const manual=document.createElement("input");
  manual.type="text";
  manual.placeholder="목록에 없는 플레이어 출처 (https://…)";
  manual.setAttribute("aria-label",manual.placeholder);
  manual.autocomplete="off";
  const row=document.createElement("div");
  row.className="row";
  row.append(manual);
  el("Grant").before(row);
  const scan=document.createElement("button");
  scan.className="sub";
  scan.textContent="이미 재생한 영상 다시 확인";
  scan.onclick=async()=>{
    scan.disabled=true;
    try { await Promise.all([inspect(),update("scan")]); }
    finally { scan.disabled=false; }
  };
  el("Active").prepend(scan);
  const missingBox=document.createElement("div");
  scan.before(missingBox);
  let epoch=0;
  async function showSources() {
    const run=++epoch;
    missingBox.replaceChildren();
    try {
      // Only origin and media type leave each frame. Do not request rights for fragments.
      const frames=await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},func:()=>{
        const found=new Map();
        for (const entry of performance.getEntriesByType("resource")) {
          if (!/^https?:\/\//i.test(entry.name) || (entry.responseStatus && ![200,206].includes(entry.responseStatus))) continue;
          const url=new URL(entry.name), path=url.pathname, mime=entry.contentType||"";
          if (url.username || url.password || /\/(?:ads?|vast|preroll|midroll)(?:[/.]|$)/i.test(path)) continue;
          let kind="";
          if (/\.(ts|m4s|cmfv|cmfa)$/i.test(path) || /\/(?:seg(?:ment)?|chunk|init|frag(?:ment)?)[-_.\d][^/]*\.(mp4|webm)$/i.test(path)) kind="조각";
          else if (/\.m3u8$/i.test(path)||/mpegurl/i.test(mime)) kind="HLS";
          else if (/\.mpd$/i.test(path)||/dash\+xml/i.test(mime)) kind="DASH";
          else if (/\.(mp4|mov|m4v|webm|mkv)$/i.test(path) || (entry.initiatorType==="video" && /^video\//i.test(mime))) kind="영상 파일";
          else if (/^video\//i.test(mime)) kind="분할 응답";
          if (!kind) continue;
          const host=url.protocol+"//"+url.hostname;
          if (!found.has(host)) found.set(host,new Set());
          found.get(host).add(kind);
        }
        return Array.from(found,([host,kinds])=>[host,[...kinds]]);
      }});
      const hosts=new Map();
      for (const f of frames) for (const [host,kinds] of f.result||[]) {
        if (!hosts.has(host)) hosts.set(host,new Set());
        for (const k of kinds) {
          if (k==="영상 파일" && preview(new URL(host).hostname,k)) continue;
          hosts.get(host).add(k);
        }
      }
      const rows=[];
      // 아직 허용하지 않은 플레이어 사이트 (그 안의 요청은 허용해야 보인다)
      for (const p of await playerOrigins()) {
        if (await chrome.permissions.contains({origins:[p]})) continue;
        const host=p.slice(0,-2);
        if (hosts.has(host)) continue;
        hosts.set(host,new Set(["플레이어"]));
      }
      for (const [host,kinds] of hosts) {
        if (!kinds.size) continue;
        const origins=[host+"/*"];
        if (await chrome.permissions.contains({origins})) continue;
        const direct=[...kinds].some(k=>["HLS","DASH","영상 파일","플레이어"].includes(k));
        const row=document.createElement("div");
        row.style.cssText="overflow-wrap:anywhere;margin:6px 0";
        row.textContent=host+" · "+[...kinds].join(", ")+" ";
        if (direct) {
          const grant=document.createElement("button");
          grant.className="sub";
          grant.textContent="이 서버만 허용 후 다시 찾기";
          grant.onclick=async()=>{
            try {
              if (!await ask(origins,"scan")) return status("권한 요청을 취소했습니다.");
              status("허용한 서버의 재생 기록을 확인합니다.");
              await Promise.all([inspect(),update("scan")]);
            } catch(e) {status(e.message);}
          };
          row.append(grant);
        }
        rows.push({row,direct,origin:origins[0]});
      }
      if(run!==epoch) return;
      const need=rows.filter(r=>r.direct).map(r=>r.origin);
      const all=[];
      if (need.length>1) {
        // 플레이어 사이트·영상 서버를 한 번에 허용
        const b=document.createElement("button");
        b.className="main";
        b.textContent="플레이어·영상 서버 "+need.length+"곳 모두 허용 후 다시 찾기";
        b.onclick=async()=>{
          try {
            if (!await ask(need,"scan")) return status("권한 요청을 취소했습니다.");
            status("허용한 서버의 재생 기록을 확인합니다.");
            await Promise.all([inspect(),update("scan")]);
          } catch(e) {status(e.message);}
        };
        all.push(b);
      }
      missingBox.replaceChildren(...all,...rows.sort((a,b)=>Number(b.direct)-Number(a.direct)).map(r=>r.row));
      if(rows.length && !rows.some(r=>r.direct)) {
        note.textContent+=" 미허용 출처에서는 영상 파일이나 공개 재생 목록을 찾지 못했습니다.";
      }
    } catch(e) {if(run===epoch) status("출처 확인 실패 · "+e.message);}
  }
  let enabled=false, revision=0;
  async function send(action,ids) {
    const r=await chrome.runtime.sendMessage({type:"liveMedia",tabId:tab.id,page:tab.url,action,ids});
    if (!r?.ok) throw Error(r?.error||"확장 프로그램을 다시 로드하세요.");
    return r.data;
  }
  function button() {
    const n=list.querySelectorAll("input:checked").length;
    download.disabled=!n;
    download.textContent=n ? "선택 다운로드 ("+n+"개)" : "선택 다운로드";
  }
  async function update(action="list") {
    const version=++revision;
    try {
      const state=await send(action);
      if (version!==revision) return;
      enabled=state.enabled;
      hasTS=showTS(state);
      network.replaceChildren();
      if (enabled && !state.probeVersion) {
        network.textContent="감지 코드가 이전 버전입니다. 다운로드가 끝나면 brave://extensions에서 YT 다운로더를 다시 로드하세요.";
      }
      if (enabled) for (const p of state.seen?.probes||[]) {
        const line=document.createElement("div");
        const counts=[["HLS",p.HLS],["DASH",p.DASH],["TS 조각",p.ts],["MP4 조각",p.part],["MP4 계열",p.iso],
          ["JSON 추정",p.json],["기타",p.unknown],["읽기 실패",p.unavailable]].filter(([,n])=>n);
        line.textContent="형식 확인 #"+p.frameId+" · "+counts.map(([kind,n])=>kind+" "+n+"건").join(" · ");
        network.append(line);
      }
      if(enabled && state.responses?.length) {
        for(const r of [...state.responses].sort((a,b)=>b.count-a.count).slice(0,6)) {
          const line=document.createElement("div");
          line.style.overflowWrap="anywhere";
          line.textContent="응답 #"+r.frameId+" · "+r.origin+" · "+r.format+" "+r.count+"건";
          if(r.code) line.textContent+=" · HTTP "+r.code;
          if(r.max) line.textContent+=" · "+Math.ceil(r.min/1024)+"–"+Math.ceil(r.max/1024)+" KiB";
          if(r.total) line.textContent+=" · 범위 전체 "+Math.ceil(r.total/1024)+" KiB";
          if(r.disposition) line.textContent+=" · 영상 파일명 있음";
          network.append(line);
        }
      }
      toggle.textContent=enabled?"감지 끄기":"이 탭에서 켜기";
      toggle.setAttribute("aria-pressed",String(enabled));
      el("Active").classList.toggle("hidden",!enabled);
      const score=i=>(i.exact?2:0)+(i.playingFrame?1:0);
      const items=state.items.filter(i=>!preview(i.host || i.label.split(" / ")[0].split(":")[0],i.format)).sort((a,b)=>score(b)-score(a));
      const ready=hasTS && !items.length;
      el("Count").textContent="실시간 영상 감지"+(ready?" · TS 조각 확인":enabled?" · "+items.length+"개":"");
      download.parentElement.classList.toggle("hidden",ready);
      note.textContent=!enabled?"이 탭에서 켠 뒤 재생하세요. 다른 페이지로 이동하면 꺼집니다.":
        items.length===40?"최대 40개입니다. 목록을 비우면 새로 감지합니다.":
        items.length?"받을 항목을 선택하세요."+(state.hiddenVariants?" HLS 화질별 목록 "+state.hiddenVariants+"개는 마스터 목록에 묶었습니다 (가장 좋은 화질로 받음).":""):
        "재생 후 다시 확인하세요. 필요하면 감지를 켠 채 페이지를 새로고침하세요.";
      if (ready) {
        epoch++; missingBox.replaceChildren();
        note.textContent="재생 목록 없이도 조각을 모을 수 있습니다. 먼저 구간 검사에서 영상과 음성(AV)을 확인하세요.";
      } else if (enabled && !items.length) {
        const seen=state.seen||{};
        if (previewHost) note.textContent="미리보기 서버의 일반 영상 파일은 감지 대상에서 제외합니다.";
        const binary=(state.responses||[]).filter(r=>r.format==="바이너리" && r.code===200 && !r.total && !r.disposition);
        if (binary.some(r=>r.count>=2)) note.textContent+=" 일반 바이너리 응답은 영상 파일로 확정할 수 없어 목록에 넣지 않았습니다.";
        if (seen.fragments) note.textContent+=" 영상 조각 또는 분할 응답만 확인했습니다.";
        if (seen.protected) note.textContent+=" 주소 안에 아이디·비밀번호가 들어 있는 것은 제외했습니다.";
        if (seen.encrypted) note.textContent+=" MediaKeys가 연결된 플레이어는 지원하지 않습니다.";
        if (seen.scanFailed) note.textContent+=" 페이지 기록을 읽지 못했습니다.";
        if (seen.missing || action==="scan") showSources();
      } else {
        epoch++;
        missingBox.replaceChildren();
      }
      const selected=new Set([...list.querySelectorAll("input:checked")].map(i=>i.value));
      // 이미 받은 영상 (DB 키로 확인). 확인 못 하면 표시만 안 함
      let done=new Set();
      const vids=items.map(i=>i.vid).filter(Boolean);
      if (vids.length && typeof api==="function") {
        const r=await api("/check","POST",{ids:vids});
        if (version!==revision) return;
        if (r.ok) done=new Set(r.data.done);
      }
      list.replaceChildren();
      for (const item of items) {
        const row=document.createElement("label"), cb=document.createElement("input");
        cb.type="checkbox"; cb.value=item.id; cb.checked=selected.has(item.id);
        const name=document.createElement("span"), kind=document.createElement("strong");
        const frame=Number.isInteger(item.frameId)?"#"+item.frameId+" ":"";
        const match=item.exact ? "주소 일치 "+frame+"· "+playbackTime(item.seconds)+" · "+item.width+"×"+item.height :
          item.playingFrame && frame ? "재생 프레임 "+frame+"후보 · 길이 미확인" : "기타 후보";
        const had=done.has(item.vid);
        name.textContent=(had?"✓ 이미 받음 · ":"")+match+(item.variants?" · 화질 "+item.variants+"개 묶음":"")+" · "+item.label;
        if (had) row.style.opacity=".6";
        name.style.whiteSpace="normal";
        name.title=name.textContent; kind.textContent=item.format;
        row.append(cb,kind,name); list.append(row);
      }
      button();
      explainPlayer();
    } catch(e) { status(e.message); }
  }
  toggle.onclick=async()=>{
    toggle.disabled=true;
    status("");
    try {
      // Third-party frames can contain ads. Ask for those hosts separately.
      if (!enabled && !await ask([pattern(tab.url)],"on")) {
        status("이 페이지에 대한 감지 권한이 필요합니다."); return;
      }
      await Promise.all([inspect(),update(enabled?"off":"on")]);
    } catch(e) { status(e.message); }
    finally {toggle.disabled=false;}
  };
  list.onchange=button;
  el("Clear").onclick=()=>{status("");update("clear");};
  download.onclick=async()=>{
    download.disabled=true;
    try {
      const ids=[...list.querySelectorAll("input:checked")].map(i=>i.value);
      const result=await send("download",ids);
      status(result.added?"다운로드 대기열에 추가했습니다.":"이미 대기열에 있습니다.");
    } catch(e) {status(e.message);}
    finally {button();}
  };
  el("Extra").ontoggle=async()=>{
    if (!el("Extra").open) return;
    const box=el("Origins");
    box.textContent="출처 확인 중…";
    try {
      const results=await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},func:()=>{
        const urls=performance.getEntriesByType("resource")
          .filter(r=>["video","fetch","xmlhttprequest","iframe","audio"].includes(r.initiatorType) ||
            /\.(m3u8|mpd|mp4|webm|m4v|mkv|mov)(?:[?#]|$)/i.test(r.name) ||
            /mpegurl|dash\+xml|^video\//i.test(r.contentType||"")).map(r=>r.name);
        urls.push(location.origin);
        const roots=[document];
        for (const root of roots) {
          for (const node of root.querySelectorAll("*")) if (node.shadowRoot) roots.push(node.shadowRoot);
          for (const frame of root.querySelectorAll("iframe")) {
            if (frame.src) urls.push(frame.src);
            if (frame.dataset.src) {
              try { urls.push(new URL(frame.dataset.src,location.href).href); } catch {}
            }
          }
        }
        return [...new Set(urls.filter(u=>/^https?:\/\//.test(u)).map(u=>new URL(u).origin))];
      }});
      const all=[...new Set(results.flatMap(r=>r.result||[]).map(pattern))].filter(p=>p!==pattern(tab.url) && p!=="https://"+previewHost+"/*").slice(0,32);
      box.replaceChildren();
      for (const p of all) {
        const row=document.createElement("label"), cb=document.createElement("input");
        cb.type="checkbox";cb.value=p;
        cb.disabled=cb.checked=await chrome.permissions.contains({origins:[p]});
        row.append(cb,document.createTextNode(p.slice(0,-2)));box.append(row);
      }
      if (!all.length) box.textContent="추가 출처를 찾지 못했습니다.";
    } catch(e) {box.textContent=e.message;}
  };
  el("Grant").onclick=async()=>{
    const origins=[...el("Origins").querySelectorAll("input:checked:not(:disabled)")].map(cb=>cb.value);
    const raw=manual.value.trim();
    if (raw) {
      try {
        const u=new URL(raw);
        if (!/^https?:$/.test(u.protocol) || u.hostname.includes("*") || u.username || u.password ||
            u.pathname!=="/" || u.search || u.hash || u.port) throw Error();
        origins.push(pattern(u.href));
      } catch { return status("경로, 포트, * 없이 https://호스트 형식으로 입력하세요."); }
    }
    if (!origins.length) return status("추가로 허용할 출처를 선택하세요.");
    try {
      const ok=await ask(origins,"scan");
      status(ok?"추가된 출처에서 재생 기록을 다시 확인합니다.":"권한 요청을 취소했습니다.");
      el("Extra").open=false;
      if (ok) {manual.value="";await Promise.all([inspect(),update("scan")]);}
    } catch(e) {status(e.message);}
  };
  chrome.storage.onChanged.addListener((changes,area)=>{
    if (area==="session" && changes["liveMedia:"+tab.id]) update();
  });
  document.getElementById("live").classList.remove("hidden");
  resumePending().then(done=>done || update().then(()=>{if(enabled) update("scan");})).catch(e=>status(e.message));
}
