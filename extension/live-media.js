// Header observation plus a bounded check for playlists in permitted video frames.
// 감지한 주소(토큰 포함)는 브라우저 메모리(storage.session, 브라우저를 닫으면 사라짐)에만 두고,
// 사용자가 고른 것만 이 PC 의 다운로드 프로그램으로 보낸다. 팝업에는 호스트와 파일 이름만 보여 준다.
(() => {
  const key = id => "liveMedia:" + id;
  const pending = new Map();
  const ignored = /(^|\.)(doubleclick\.net|googlesyndication\.com|googleadservices\.com|adtrafficquality\.google|googletagmanager\.com|google-analytics\.com)$/i;
  function media(d, seen) {
    if (d.tabId < 0 || d.method !== "GET" || ![200,206].includes(d.statusCode)) return;
    if (!/^https?:\/\//i.test(d.url) || d.url.length >= 4000) return;
    const u = new URL(d.url);
    if (ignored.test(u.hostname)) return;
    // 주소 안에 아이디·비밀번호가 들어 있는 것만 뺀다. 토큰·서명이 붙은 주소는 대부분의 사이트가 쓰는 정상 방식이라 받는다
    if (u.username || u.password) {
      if (d.type==="media" || /\.(m3u8|mpd|mp4|webm)$/i.test(u.pathname)) seen.protected=true;
      return;
    }
    const path = u.pathname;
    if (/\.(ts|m4s|cmfv|cmfa)$/i.test(path)) seen.fragments=true;
    if (/\.(ts|m4s|aac|vtt|key|cmfv|cmfa)$/i.test(path) ||
        /\/(?:ads?|preroll|midroll|vast)(?:[/.]|$)/i.test(path) ||
        /\/(?:seg(?:ment)?|chunk|init|frag(?:ment)?)[-_.\d][^/]*\.(mp4|webm)$/i.test(path)) return;
    const type = (d.responseHeaders || []).find(h => h.name.toLowerCase()==="content-type");
    const mime = ((type && type.value) || "").split(";")[0].trim().toLowerCase();
    if (/^(?:text\/html|application\/(?:json|problem\+json)|image\/|audio\/(?:mp4|mpeg)$)/.test(mime)) return;
    let format;
    if (/\.m3u8$/i.test(path) || /^(?:application|audio)\/(?:vnd\.apple\.mpegurl|(?:x-)?mpegurl)$/.test(mime)) format="HLS";
    else if (/\.mpd$/i.test(path) || mime==="application/dash+xml") format="DASH";
    else {
      // Avoid collecting a string of separate fMP4 fragments from fetch/XHR.
      if (d.type!=="media" && !/\.(mp4|webm|mov|m4v|mkv)$/i.test(path)) {
        if (mime.startsWith("video/")) seen.fragments=true;
        return;
      }
      format = (path.match(/\.(mp4|webm|mov|m4v|mkv)$/i)||[])[1]?.toUpperCase() ||
        ({"video/mp4":"MP4","video/webm":"WEBM","video/quicktime":"MOV","video/x-matroska":"MKV"})[mime];
    }
    if (format) return {url:u.href,format,key:u.href,
      source:/^https?:\/\//.test(d.initiator||"") ? new URL(d.initiator).origin : ""};
  }

  // yt_downloader.web_video_id / popup.js webVideoId 와 같은 계산 (DB 키 w_16자리)
  async function webVideoId(url) {
    const u = new URL(url);
    const direct = /\.(mp4|m4v|webm|mov|mkv|flv|m3u8|mpd)$/i.test(u.pathname);
    const k = u.host.toLowerCase() + (u.pathname || "/") + (u.search && !direct ? u.search : "");
    const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("url:" + k));
    return "w_" + [...new Uint8Array(buf)].slice(0, 8).map(b => b.toString(16).padStart(2, "0")).join("");
  }
  // 같은 경로의 다른 쿼리가 각각 다른 영상/화질일 수 있어 실제 하위 주소만 묶는다.
  function hlsChildren(text, base) {
    const out = [], lines = String(text).split(/\r?\n/);
    const abs = x => { try { const v = new URL(x, base); v.hash=""; return /^https?:$/.test(v.protocol)?v.href:null; } catch { return null; } };
    lines.forEach((l, i) => {
      if (/^#EXT-X-STREAM-INF/.test(l)) {
        const next = lines.slice(i + 1).find(x => x.trim() && !x.startsWith("#"));
        if (next) out.push(abs(next.trim()));
      }
      const m = l.match(/^#EXT-X-(?:MEDIA|I-FRAME-STREAM-INF):.*URI="([^"]+)"/);
      if (m) out.push(abs(m[1]));
    });
    return out.filter(Boolean);
  }
  // 프레임 안에서 실행하면 그 플레이어의 Referer·쿠키로 요청된다 (Referer 를 확인하는 CDN 대비)
  async function inFrame(tabId, ctx, func, args) {
    if (Number.isInteger(ctx?.frameId)) {
      try {
        const target=ctx.documentId?{tabId,documentIds:[ctx.documentId]}:{tabId,frameIds:[ctx.frameId]};
        const [r] = await chrome.scripting.executeScript({target,func,args:args||[]});
        if (r && r.result !== undefined && r.result !== null) return r.result;
      } catch {}
    }
    return null;
  }
  // 감지한 HLS 가 마스터 목록이면 그 안의 화질별 목록은 따로 보이지 않게 묶는다
  // 바뀐 것이 있으면 true (그때만 저장 → 저장 알림으로 팝업이 다시 묻는 반복을 막는다)
  async function groupVariants(tabId, s) {
    const before = JSON.stringify(s.items);
    for (const i of s.items) {
      if (i.format !== "HLS" || i.checked) continue;
      i.key = i.url;
      // 목록 본문: 플레이어 프레임 안에서 받기 (그 플레이어의 Referer 로) → 안 되면 여기서 직접
      let text = null;
      for (const ctx of i.contexts || []) {
        text = await inFrame(tabId, ctx, (u) => fetch(u, {cache:"force-cache", signal:AbortSignal.timeout(4000)})
          .then(r => r.ok ? r.text() : null).catch(() => null), [i.url]);
        if (typeof text === "string") break;
      }
      if (typeof text !== "string") {
        text = await fetch(i.url, {cache:"force-cache", signal:AbortSignal.timeout(4000)})
          .then(r => r.ok ? r.text() : null).catch(() => null);
      }
      const kids = typeof text === "string" && text.trimStart().startsWith("#EXTM3U") ? hlsChildren(text, i.url) : null;
      // 못 읽었으면 다음에 다시 (권한을 막 허용한 경우 등). 세 번까지
      i.tries = (i.tries || 0) + 1;
      i.checked = typeof text === "string" || i.tries >= 3;
      i.children = kids || [];
    }
    for (const i of s.items) {
      i.variantOf = i.format==="HLS" && !(i.children || []).length && s.items.some(parent=>
        parent!==i && parent.children?.includes(i.url) &&
        parent.contexts?.some(a=>i.contexts?.some(b=>sameFrame(a,b))));
      i.variants = (i.children || []).length;
    }
    for (const i of s.items) i.vid ||= await webVideoId(i.url);
    return JSON.stringify(s.items) !== before;
  }

  // Serialize mutations for each tab, including navigations and service-worker restarts.
  function serial(id,fn) {
    const op=(pending.get(id)||Promise.resolve()).catch(()=>{}).then(async()=>{
      const k=key(id);
      return fn((await chrome.storage.session.get(k))[k]);
    });
    pending.set(id,op);
    const clear=()=>{ if(pending.get(id)===op) pending.delete(id); };
    op.then(clear,clear);
    return op;
  }
  async function save(id,state) {
    if (state) await chrome.storage.session.set({[key(id)]:state});
    else await chrome.storage.session.remove(key(id));
    const text=state ? String(state.items.length || "ON") : "";
    if (state) await chrome.action.setBadgeBackgroundColor({tabId:id,color:"#147855"}).catch(()=>{});
    await chrome.action.setBadgeText({tabId:id,text}).catch(()=>{});
  }
  // A hostname can be shared by several players. Never use it as a frame identifier.
  function contextOf(d) {
    return {frameId:Number.isInteger(d.frameId)?d.frameId:null,documentId:d.documentId||null};
  }
  function sameFrame(a,b) {
    if(a.documentId || b.documentId) return !!a.documentId && a.documentId===b.documentId;
    return Number.isInteger(a.frameId) && a.frameId===b.frameId;
  }
  function record(s,d) {
    s.seen ||= {};
    const item=media(d,s.seen);
    if (item && s.skipPreviews && new URL(item.url).hostname==="static.javcdn.vip" &&
        !["HLS","DASH"].includes(item.format)) return false;
    if (!item) return false;
    const context=contextOf(d);
    const old=s.items.find(i=>i.url===item.url);
    if (old) {
      old.contexts ||= [];
      if (context.frameId===null && !context.documentId || old.contexts.some(c=>sameFrame(c,context))) return false;
      old.contexts.push(context);
      if(old.contexts.length>12) old.contexts.shift();
      return true;
    }
    if(s.items.length>=40) return false;
    item.contexts=[context];
    item.id=crypto.randomUUID();
    s.items.push(item);
    return true;
  }
  // Runs only in the original player document. Read a short prefix and return
  // indexes + formats only. Never turn individual TS/fMP4 pieces into videos.
  async function identifyLists(urls) {
    const signal=AbortSignal.timeout(3600);
    let cursor=0;
    const out=[];
    async function worker() {
      while (cursor<urls.length && !signal.aborted) {
        const index=cursor++;
        let reader;
        try {
          const r=await fetch(urls[index],{cache:"force-cache",credentials:"omit",redirect:"error",signal});
          if (!r.ok || !r.body) {out.push([index,"unavailable"]); continue;}
          reader=r.body.getReader();
          const bytes=new Uint8Array(2048);
          let size=0, kind="unknown";
          while (size<bytes.length) {
            const {value,done}=await reader.read();
            if (done || !value) break;
            const count=Math.min(bytes.length-size,value.length);
            bytes.set(value.subarray(0,count),size);
            size+=count;
            if(size>=512) break;
          }
          const head=new TextDecoder().decode(bytes.subarray(0,size)).trimStart();
          if (/^#EXTM3U(?:\s|$)/.test(head)) kind="HLS";
          else if (/^(?:<\?xml[^>]*>\s*)?(?:<!--[\s\S]*?-->\s*)*<MPD[\s>]/i.test(head)) kind="DASH";
          else if (size>=377 && bytes[0]===71 && bytes[188]===71 && bytes[376]===71) kind="ts";
          else if (size>=8 && /^(moof|styp|mdat|sidx)$/.test(String.fromCharCode(...bytes.slice(4,8)))) kind="part";
          else if (size>=8 && String.fromCharCode(...bytes.slice(4,8))==="ftyp") kind="iso";
          else if (/^[{\[]/.test(head)) kind="json";
          out.push([index,kind]);
        } catch { out.push([index,"unavailable"]); }
        finally {if(reader) reader.cancel().catch(()=>{});}
      }
    }
    await Promise.all([worker(),worker(),worker()]);
    return out.sort((a,b)=>a[0]-b[0]);
  }
  // Recover completed public media requests when the popup was opened after playback.
  async function rescan(id,s,quick=false,preview=false) {
    const frames=await chrome.scripting.executeScript({target:{tabId:id,allFrames:true},args:[quick],func:async(auto)=>{
      const roots=[document], players=[];
      let embedded=[],waiting=false,frames=[];
      const ad=/(?:^|[.\s/_-])(?:ads?|advert(?:ising|isement)?|adslot|adserver|adplayer|preroll|midroll|postroll|vast|banner|tracking|analytics|captcha|widget|comments|social)(?:[.\s/_-]|$)/i;
      const sample=/(?:^|[.\s/_-])(?:preview|teaser|trailer|sample|thumbnail|sprite|promo|hover)(?:[.\s/_-]|\d|$)/i;
      const marker=el=>[el.id,el.className,el.title,el.getAttribute("aria-label"),el.parentElement?.className].join(" ");
      function shown(el) {
        const css=getComputedStyle(el);
        return el.clientWidth>0 && el.clientHeight>0 && css.visibility!=="hidden" &&
          css.display!=="none" && css.opacity!=="0" && !el.closest('[hidden],[aria-hidden="true"]');
      }
      function http(raw) {
        if(!raw) return;
        try {
          const u=new URL(raw,document.baseURI);
          if(/^https?:$/.test(u.protocol) && !u.username && !u.password && !u.hostname.includes("*") && u.href.length<4000) return u;
        } catch {}
      }
      for(const root of roots) {
        for(const el of root.querySelectorAll("*")) if(el.shadowRoot) roots.push(el.shadowRoot);
        if(auto) for(const f of root.querySelectorAll("iframe[src],iframe[data-src]")) {
          const u=http(f.src)||http(f.dataset.src);
          if(!u || frames.length>=48) continue;
          const text=u.hostname+u.pathname+" "+marker(f);
          const w=f.clientWidth,h=f.clientHeight;
          const visible=shown(f) && w>=180 && h>=100 && !ad.test(text) && !sample.test(text);
          const yt=u.href.match(/^https?:\/\/(?:www\.)?youtube(?:-nocookie)?\.com\/embed\/([\w-]{11})(?:[/?#]|$)/);
          if(yt) {if(visible) embedded.push(yt[1]);continue;}
          const player=/(?:player|video|embed|stream|watch|재생)/i.test(text) ||
            f.allowFullscreen || /(?:autoplay|fullscreen|picture-in-picture)/i.test(f.allow);
          if(u.origin!==location.origin) frames.push({origin:u.origin,visible,player,area:w*h});
        }
        for(const v of root.querySelectorAll("video")) {
          const src=v.currentSrc||v.src||v.querySelector("source[src]")?.src||
            (auto && http(v.dataset.src||v.dataset.videoSrc||v.querySelector("source[data-src]")?.dataset.src)?.href)||"";
          const visible=shown(v);
          const u=http(src), text=marker(v)+" "+(u?u.hostname+u.pathname:"");
          if (!v.videoWidth || v.readyState<1) {
            if(auto && visible && !ad.test(text) && !sample.test(text)) waiting=true;
            if(!auto || !visible || !/^https?:/i.test(src)) continue;
          }
          const sources=[];
          if(auto && !v.mediaKeys && u) for(const child of v.querySelectorAll("source[src]")) {
            const alt=http(child.src);
            if(!alt || ad.test(alt.hostname+alt.pathname) || sample.test(alt.pathname) ||
               !/\.(mp4|webm|mov|mkv|m4v|m3u8|mpd)$/i.test(alt.pathname)) continue;
            sources.push(alt.href);
          }
          players.push({direct:u&&!v.mediaKeys?u.href:null,
            blob:src.startsWith("blob:"),visible,
            playing:!v.paused&&!v.ended&&v.readyState>=2,keys:!!v.mediaKeys,
            ...(auto?{ad:ad.test(text),preview:sample.test(text),area:v.clientWidth*v.clientHeight,
              loopMuted:v.loop && v.muted,alternates:sources.includes(u?.href)?sources.filter(x=>x!==u.href).slice(0,2):[]}:{}),
            seconds:Number.isFinite(v.duration)?v.duration:null,width:v.videoWidth,height:v.videoHeight});
        }
      }
      const all=performance.getEntriesByType("resource").filter(e=>/^https?:\/\//.test(e.name) &&
        (!e.responseStatus || [200,206].includes(e.responseStatus)));
      const entries=all.filter(e=>/\.(m3u8|mpd|mp4|webm|m4v|mkv|mov|ts|m4s)$/i.test(new URL(e.name).pathname) ||
           /mpegurl|dash\+xml|^video\//i.test(e.contentType||"")).slice(-300).map(e=>[e.name,e.contentType||"",e.initiatorType]);
      const declared=entries.some(([url,mime])=>/\.(m3u8|mpd)$/i.test(new URL(url).pathname) || /mpegurl|dash\+xml/i.test(mime));
      if (!players.length || players.some(p=>p.keys) || auto &&
          (!players.some(p=>p.blob && !p.ad && !p.preview && (p.visible || p.playing)) || declared))
        return {origin:location.origin,players,entries,embedded,waiting,frames};
      const known=/\.(m3u8|mpd|mp4|webm|m4v|mkv|mov|ts|m4s|aac|mp3|key|vtt|srt|js|mjs|css|png|jpe?g|gif|webp|avif|svg|ico|woff2?|ttf|otf|json|html?)$/i;
      const keys=new Set(), cands=[];
      for (const e of all) {
        const u=new URL(e.name), size=e.encodedBodySize||e.transferSize||0;
        const segment=auto && (/\.ts$/i.test(u.pathname) || /^video\/mp2t/i.test(e.contentType||""));
        if (keys.has(u.href) || (!segment && known.test(u.pathname)) || size>(auto?12582912:262144) || u.username || u.password || u.href.length>=4000) continue;
        if (!["fetch","xmlhttprequest"].includes(e.initiatorType)) continue;
        if (!segment && e.contentType && !/^(text\/plain|application\/octet-stream|binary\/octet-stream|text\/xml|application\/xml)$/i.test(e.contentType)) continue;
        const likely=/(?:^|[\/._-])(?:playlist|manifest|video|hls|dash|master|stream|index|vod)(?:[\/._-]|$)/i.test(u.pathname);
        if (!segment && !likely && !/^(?:application|binary)\/octet-stream$/i.test(e.contentType||"") && e.contentType) continue;
        if (auto && (ad.test(u.hostname+u.pathname) || sample.test(u.pathname))) continue;
        if (/(?:^|\/)(?:ads?|preroll|midroll|vast|auth|login|logout|license|analytics|tracking|beacon)(?:[/.]|$)/i.test(u.pathname)) continue;
        keys.add(u.href);
        cands.push({url:u.href,likely,segment});
      }
      let tsSamples=0;
      return {origin:location.origin,players,entries,embedded,waiting,frames,cands:cands
        .sort((a,b)=>Number(b.likely)-Number(a.likely))
        .filter(x=>!x.segment || ++tsSamples<=4).slice(0,24).map(x=>x.url)};
    }});
    const grants=new Map();
    async function allowed(u) {
      const pattern=u.protocol+"//"+u.hostname+"/*";
      if (!grants.has(pattern)) grants.set(pattern,await chrome.permissions.contains({origins:[pattern]}));
      return grants.get(pattern);
    }
    s.seen.players=[];
    const scanned=new Set(frames.map(f=>f.result?.origin));
    const embeds=frames.flatMap(f=>f.result?.frames||[]);
    const hidden=new Set(embeds.filter(f=>!f.visible).map(f=>f.origin));
    for(const f of embeds) if(f.visible) hidden.delete(f.origin);
    if(quick) {
      s.seen.frames=[];
      for(const frame of embeds) {
        const u=new URL(frame.origin);
        if(!frame.visible || scanned.has(u.origin) || ignored.test(u.hostname) ||
           /(^|\.)(?:google\.com|facebook\.com|disqus\.com|twitter\.com|x\.com|alanbase\.com|rmhfrtnd\.com)$/i.test(u.hostname)) continue;
        if(!await allowed(u)) s.seen.frames.push({...frame,pattern:u.protocol+"//"+u.hostname+"/*"});
      }
    }
    for (const frame of frames) {
      const {result}=frame;
      if (!result) continue;
      if(quick && frame.frameId!==0 && hidden.has(result.origin)) continue;
      const ctx=contextOf(frame);
      const players=result.players||[];
      if(quick) {
        if(result.waiting) s.seen.waiting=true;
        if(result.embedded?.length) (s.seen.embedded ||= []).push(...result.embedded);
        if(players.some(p=>p.keys && (p.playing || p.visible))) s.seen.encrypted=true;
      }
      if(players.length && players.every(p=>p.keys)) {s.seen.encrypted=true;continue;}
      if (result.cands?.length && players.length && !players.some(p=>p.keys)) {
        const urls=[],missing=new Map();
        for (const url of result.cands) {
          const u=new URL(url);
          if(ignored.test(u.hostname) || (s.skipPreviews && u.hostname==="static.javcdn.vip")) continue;
          if (await allowed(u)) urls.push(url);
          else if(quick && u.protocol==="https:" && !u.hostname.includes("*")) {
            const hint=missing.get(u.hostname)||{count:0,manifest:false};
            hint.count++;
            if(/(?:^|[\/._-])(?:playlist|manifest|master|m3u8|mpd)(?:[\/._-]|$)/i.test(u.pathname)) hint.manifest=true;
            missing.set(u.hostname,hint);
          }
          if (urls.length>=12) break;
        }
        if(quick) for(const [host,{count,manifest}] of missing) {
          if(count>=2 || manifest) (s.seen.servers ||= []).push({...ctx,host,count,manifest});
        }
        if(urls.length && !preview) {
          const found=await inFrame(id,ctx,identifyLists,[urls]);
          const stats={...ctx,attempts:urls.length};
          for(const [index,kind] of found||[]) {
            stats[kind]=(stats[kind]||0)+1;
            if(kind==="ts") {
              const origin=new URL(urls[index]).origin;
              const servers=stats.tsOrigins ||= {};
              servers[origin]=(servers[origin]||0)+1;
            }
            if (kind==="HLS" || kind==="DASH") result.entries.push([urls[index],kind==="HLS"?"application/vnd.apple.mpegurl":"application/dash+xml","fetch"]);
            if(kind==="ts" || kind==="part") s.seen.fragments=true;
          }
          stats.unavailable=(stats.unavailable||0)+urls.length-(found?.length||0);
          (s.seen.probes ||= []).push(stats);
        }
      }
      const direct=players.filter(p=>p.direct).map(p=>[p.direct,"","video"]);
      for (const [url,mime,initiator] of [...direct,...result.entries]) {
        const u=new URL(url);
        if(s.skipPreviews && u.hostname==="static.javcdn.vip" && !/\.(m3u8|mpd)$/i.test(u.pathname) &&
          !/mpegurl|dash\+xml/i.test(mime)) continue;
        const declared=quick && (players.some(p=>p.direct===url) || /\.(m3u8|mpd)$/i.test(u.pathname) || /mpegurl|dash\+xml/i.test(mime));
        if (!declared && !await allowed(u)) { s.seen.missing=true; continue; }
        record(s,{...ctx,tabId:id,method:"GET",statusCode:200,url,initiator:result.origin,
          type:initiator==="video"?"media":"xmlhttprequest",responseHeaders:[{name:"Content-Type",value:mime}]});
      }
      for(const {direct,playing,seconds,width,height,keys,blob,visible,ad,preview,area,loopMuted,alternates} of players) {
        if(keys) continue;
        const exact=direct && s.items.find(i=>i.url===direct && i.contexts?.some(c=>sameFrame(c,ctx)));
        s.seen.players.push({...ctx,playing,seconds,width,height,blob,visible,exact:exact?.id||null,source:result.origin,
          ...(quick?{ad,preview,area,loopMuted,alternates:alternates?.filter(url=>!ignored.test(new URL(url).hostname))}:{} )});
      }
    }
  }
  function describe(s,i) {
    const u=new URL(i.url);
    const group=(s.seen?.players||[]).filter(p=>i.contexts?.some(c=>sameFrame(c,p)));
    const exact=group.find(p=>p.exact===i.id && p.playing)||group.find(p=>p.exact===i.id);
    const p=exact||group.find(p=>p.playing);
    return {id:i.id,format:i.format,host:u.hostname,frameId:p?.frameId,vid:i.vid||null,variants:i.variants||0,
      playingFrame:!!p?.playing,exact:!!exact,seconds:exact?.seconds,width:exact?.width,height:exact?.height,
      label:u.host+" / "+(u.pathname.split("/").pop()||"영상").slice(0,70)};
  }
  function noteResponse(s,d) {
    const header=name=>(d.responseHeaders||[]).find(h=>h.name.toLowerCase()===name)?.value||"";
    const type=header("content-type");
    const mime=type.toLowerCase().split(";")[0].trim();
    const format=/mpegurl/.test(mime)?"HLS":mime==="application/dash+xml"?"DASH":
      /^video\//.test(mime)? "영상":mime==="application/octet-stream"?"바이너리":
      mime.includes("json")?"JSON":mime?"기타":"형식 미제공";
    // Startup media may arrive before a video element has dimensions.
    // Keep only counts until a scan associates this document with a player.
    if (!s.seen?.players?.some(p=>sameFrame(p,d)) &&
        (!(d.documentId && Number.isInteger(d.frameId)) || !["HLS","DASH","바이너리","영상"].includes(format))) return false;
    const list=s.responses ||= [];
    const origin=new URL(d.url).origin;
    const range=header("content-range").match(/^bytes\s+\d+-\d+\/(\d+)$/i);
    const total=range ? Number(range[1]) : null;
    const length=Number(header("content-length"))||0;
    const disposition=/filename\*?=.*\.(mp4|webm|mov|mkv)(?:["';\s]|$)/i.test(header("content-disposition"));
    let group=list.find(r=>sameFrame(r,d)&&r.origin===origin&&r.format===format&&r.code===d.statusCode);
    if(!group) {
      if(list.length>=24) return false;
      group={...contextOf(d),origin,format,count:0,code:d.statusCode,min:0,max:0,total,disposition:false};
      list.push(group);
    }
    group.count++;
    if(group.total!==total) group.total=null;
    if(length && (!group.min||length<group.min)) group.min=length;
    group.max=Math.max(group.max,length);
    group.disposition||=disposition;
    return true;
  }
  chrome.webRequest.onHeadersReceived.addListener(d=>{
    if (d.tabId<0 || d.method!=="GET" || ![200,206].includes(d.statusCode)) return;
    serial(d.tabId,async s=>{
      if (!s || d.timeStamp < s.since || s.items.length>=40) return;
      const before=JSON.stringify(s.seen||{});
      const updated=noteResponse(s,d);
      if (!record(s,d) && before===JSON.stringify(s.seen)) {
        if (updated) await chrome.storage.session.set({[key(d.tabId)]:s});
        return;
      }
      await save(d.tabId,s);
    }).catch(()=>{});
  },{urls:["https://*/*","http://*/*"],types:["media","xmlhttprequest","other"]},["responseHeaders"]);

  chrome.tabs.onRemoved.addListener(id=>{
    chrome.storage.session.remove("picked:"+id);
    return serial(id,()=>chrome.storage.session.remove(key(id)));
  });
  chrome.tabs.onUpdated.addListener((id,change,tab)=>{
    if (change.status!=="loading" && !change.url) return;
    chrome.storage.session.remove("picked:"+id);
    const at=Date.now();
    serial(id,async s=>{
      if (!s) return;
      const url=change.url || tab.url;
      if (!url || await pageID(url)!==s.page) return save(id,null);
      if (change.status==="loading") await save(id,{...s,items:[],seen:{},responses:[],since:at});
    });
  });
  async function pageID(url) {
    const buf=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(url));
    return Array.from(new Uint8Array(buf)).join(".");
  }
  async function queueSelection(tab,selected,quick=false) {
    const items=[];
    for (const i of selected) {
      let referer=null;
      for (const ctx of i.contexts||[]) {
        const href=await inFrame(tab.id,ctx,()=>location.href);
        if (typeof href==="string" && /^https?:\/\//.test(href)) { referer=href; break; }
      }
      referer ||= !i.source || i.source===new URL(tab.url).origin ? tab.url : i.source+"/";
      items.push({url:i.url,referer,format:i.format,...(quick?{alternates:i.alternates||[]}:{} )});
    }
    return api("/download","POST",{url:tab.url,mode:"page",title:tab.title,items,quick});
  }
  if(typeof installQuickDownload==="function")
    installQuickDownload({pageID,serial,save,rescan,groupVariants,sameFrame,inFrame,queueSelection,webVideoId});
  chrome.runtime.onMessage.addListener((m,sender,reply)=>{
    if (m?.type!=="liveMedia" || sender.url!==chrome.runtime.getURL("popup.html") || !Number.isInteger(m.tabId)) return;
    const id=m.tabId;
    serial(id,async s=>{
      const tab=await chrome.tabs.get(id);
      if (!tab.active || !tab.url || tab.url!==m.page || !/^https?:\/\//.test(tab.url)) throw Error("탭이 바뀌었습니다. 팝업을 다시 여세요.");
      const page=await pageID(tab.url);
      if (s && s.page!==page) { await save(id,null); s=null; }
      if (m.action==="off") { await save(id,null); s=null; }
      if (m.action==="on" || (m.action==="clear" && s)) {
        s={page,items:[],seen:{},since:Date.now(),skipPreviews:/(^|\.)njav\.com$/i.test(new URL(tab.url).hostname)};
        await save(id,s);
      }
      if (s && (m.action==="scan" || m.action==="on")) {
        s.seen={missing:false};
        try { await rescan(id,s); s.seen.scanFailed=false; }
        catch { s.seen.scanFailed=true; }
        await save(id,s);
      }
      if (m.action==="download") {
        const selected=s?.items.filter(i=>m.ids.includes(i.id))||[];
        if (!selected.length || selected.length!==m.ids.length) throw Error("목록이 변경되었습니다. 다시 선택하세요.");
        return queueSelection(tab,selected);
      }
      const responses=(s?.responses||[]).filter(r=>s.seen?.players?.some(p=>sameFrame(r,p)));
      if (s && s.items.length && await groupVariants(id, s)) await chrome.storage.session.set({[key(id)]:s});
      const shown=(s?.items||[]).filter(i=>!i.variantOf);
      return {enabled:!!s,probeVersion:1,seen:s?.seen||{},responses,hiddenVariants:(s?.items||[]).length-shown.length,
        items:shown.map(i=>describe(s,i))};
    }).then(data=>reply({ok:true,data}),e=>reply({ok:false,error:e.message}));
    return true;
  });
})();
