// The popup may disappear during a permission prompt. Run the job in the
// worker and bind the user's click to the tab, page and document it came from.
function installQuickDownload({pageID,serial,save,rescan,groupVariants,sameFrame,inFrame,queueSelection,webVideoId}) {
  const key=id=>"quick:"+id;
  const read=async id=>(await chrome.storage.session.get(key(id)))[key(id)];
  const jobs=new Map();
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const ambiguous="영상이 여러 개입니다. 본편만 재생한 뒤 다시 누르거나 아래에서 직접 선택하세요.";
  const good=async patterns=>!patterns.length || chrome.permissions.contains({origins:patterns});
  const isTarget=url=>/(^|\.)njav\.com$/i.test(new URL(url).hostname);
  const isPlayer=p=>/^https:\/\/(?:[a-z0-9-]+\.)*(?:playfree\.cyou|playrandom\.click)$/i.test(p.source);
  const layers=["HLS","DASH"];
  const excluded=url=>/(?:^|[./_-])(?:ads?|preroll|midroll|postroll|vast|advertising|preview|sample|teaser|trailer|thumbnail|promo|sprite)(?:[./_-]|\d|$)/i.test(new URL(url).pathname);
  // A short film can be the main video. Only penalize short duration when a
  // longer candidate exists. Ties stay manual instead of depending on DOM order.
  function rank(players) {
    const longest=Math.max(0,...players.map(p=>p.seconds||0));
    const large=Math.max(0,...players.map(p=>p.area||0));
    const pixels=Math.max(0,...players.map(p=>(p.width||0)*(p.height||0)));
    return players.map(p=>{
      let score=(p.playing?34:0)+(p.visible?26:0);
      if(p.area && large) score+=Math.round(24*Math.sqrt(p.area/large));
      if(p.width && p.height && pixels) score+=Math.round(16*Math.sqrt(p.width*p.height/pixels));
      if(p.seconds && longest>=60) {
        if(p.seconds<=30 && p.seconds*3<=longest) score-=58;
        else if(p.seconds*5<=longest) score-=26;
        else if(p.seconds===longest) score+=8;
      }
      if(p.loopMuted && p.seconds && p.seconds<35) score-=22;
      return {p,score};
    }).sort((a,b)=>b.score-a.score);
  }
  function external(seen,p,picked) {
    const frames=(seen.frames||[]).filter(f=>f.player || f.area>=150000);
    const chosen=picked && frames.find(f=>f.pattern===picked.origin+"/*");
    if(chosen) return {grant:chosen.pattern};
    if(p && (p.playing && !p.loopMuted && (p.seconds>30 || !p.seconds) ||
       p.visible && p.seconds>60 && p.area>=90000)) return;
    const list=frames.filter(f=>!p || f.player && (p.loopMuted || !p.visible ||
      (p.seconds<=35 && f.area>=Math.max(64000,1.8*(p.area||0))))).sort((a,b)=>
        Number(b.player)-Number(a.player) || b.area-a.area);
    if(!list.length) return;
    if(list[1] && list[0].pattern!==list[1].pattern && list[0].player===list[1].player &&
       list[0].area<list[1].area*1.7) return {choose:true};
    return {grant:list[0].pattern};
  }
  // Prepare optional access while the popup is opening. No network reads.
  // request() itself must run inside the user's click handler.
  async function prepare(tab,page) {
    const scan={seen:{},items:[],skipPreviews:isTarget(tab.url)};
    await rescan(tab.id,scan,true,true);
    const picked=await getPick(tab.id);
    const decision=choose(scan,picked);
    const origins=[];
    const known=scan.skipPreviews && new URL(tab.url).pathname.includes("/xvideos/") ?
      ["https://*.playfree.cyou/*","https://*.playrandom.click/*","https://helvid.com/*"]:[];
    if(!decision.error && !decision.choose) {
      if(known.length && !decision.item && !decision.youtube) {
        for(const x of known) if(!await good([x])) origins.push(x);
      }
      const pattern=decision.grant;
      if(pattern && !(known.length && /^https:\/\/(?:[a-z0-9-]+\.)*(?:playfree\.cyou|playrandom\.click)\/\*$/i.test(pattern)) &&
         !origins.includes(pattern) && !await good([pattern])) origins.push(pattern);
    }
    await chrome.storage.session.set({["quickHint:"+tab.id]:{page,origins,at:Date.now()}});
    return {origins};
  }
  async function getPick(id) {
    const picked=(await chrome.storage.session.get("picked:"+id))["picked:"+id];
    return picked && Date.now()-picked.at<300000 ? picked : null;
  }
  // This player is created on demand in a same-site /vv/<video> frame.
  // Only its visible playback control may be activated, never arbitrary overlays.
  async function startPlayer(tab) {
    const page=new URL(tab.url);
    const slug=page.pathname.match(/\/xvideos\/([a-z0-9_-]+)\/?$/i)?.[1];
    if(!slug) return;
    const frames=await chrome.scripting.executeScript({target:{tabId:tab.id,allFrames:true},
      func:(origin,slug)=>location.origin===origin && location.pathname.replace(/\/$/,"")==="/vv/"+slug,
      args:[page.origin,slug]});
    const targets=frames.filter(f=>f.result && f.documentId);
    if(targets.length!==1) return;
    await inFrame(tab.id,targets[0],()=>{
      if(document.querySelector("video,iframe[src*='playrandom.click'],iframe[src*='playfree.cyou']")) return;
      const controls=[...document.querySelectorAll("button,[role=button]")].filter(b=>{
        const name=b.getAttribute("aria-label")||b.title||b.innerText||"";
        return /^click to play$/i.test(name.trim()) && !b.closest("a,form") && !b.disabled &&
          b.offsetWidth>0 && b.offsetHeight>0 && getComputedStyle(b).visibility==="visible";
      });
      if(controls.length===1) controls[0].click();
    });
  }
  function choose(s,picked) {
    const seen=s.seen;
    if(seen.encrypted) return {error:"보호된 플레이어에서는 자동 저장을 사용할 수 없습니다."};
    const all=seen.players||[];
    let players=all.filter(p=>!p.ad && !p.preview && (p.visible || p.playing || p.frameId===picked?.frameId));
    if(s.skipPreviews) {
      const main=players.filter(p=>isPlayer(p) && p.seconds>30);
      players=main.length ? main : players.filter(p=>p.seconds>30 && p.playing && (p.blob || p.exact));
    }
    const chosen=picked && players.filter(p=>p.frameId===picked.frameId);
    if(chosen?.length) players=chosen;
    const ranked=rank(players),p=ranked[0]?.p;
    const other=external(seen,p,picked);
    if(other && !chosen?.length) return other;
    if(ranked.length>1 && ranked[0].score-ranked[1].score<25) return {choose:true};
    if(p?.exact) {
      const item=s.items.find(i=>i.id===p.exact);
      if(item && !excluded(item.url)) return {item,p};
    }
    const videos=[...new Set(seen.embedded||[])];
    if(!p && videos.length && !s.skipPreviews)
      return videos.length===1?{youtube:videos[0]}:{choose:true};
    if(!p && (s.skipPreviews || seen.waiting || all.length || seen.protected)) return {wait:true};
    const lists=s.items.filter(i=>layers.includes(i.format) && !i.variantOf && !excluded(i.url) &&
      (!p || i.contexts?.some(c=>sameFrame(c,p))));
    if(p && !p.exact && players.filter(x=>x.blob && sameFrame(x,p)).length>1) return {choose:true};
    if(lists.length===1) return {item:lists[0],p};
    if(lists.length>1) return {choose:true};
    if(p?.blob && p.documentId) {
      const stats=seen.probes?.find(x=>sameFrame(x,p));
      const servers=Object.entries(stats?.tsOrigins||{}).filter(([,count])=>count>=2);
      if(servers.length>1) return {choose:true};
      if(servers.length===1 && p.seconds>30) return {ts:servers[0][0],p};
      const missing=seen.servers?.filter(x=>sameFrame(x,p))||[];
      const manifests=missing.filter(x=>x.manifest);
      if(manifests.length===1 && !stats?.ts) return {grant:"https://"+manifests[0].host+"/*"};
      if(missing.length===1 && !stats?.ts) return {grant:"https://"+missing[0].host+"/*"};
      if(missing.length>1 && !stats?.ts) return {choose:true};
    }
    if(p || seen.waiting || seen.fragments || s.items.some(i=>excluded(i.url))) return {wait:true};
    return {fallback:true};
  }
  async function current(id,token) {
    const [tab,state]=await Promise.all([chrome.tabs.get(id),read(id)]);
    if(!state || state.token!==token || !tab.url || state.page!==await pageID(tab.url))
      throw Error("페이지가 바뀌어 다운로드를 취소했습니다.");
    return {tab,state};
  }
  async function set(id,token,phase,message,extra={}) {
    const old=await read(id);
    if(!old || old.token!==token) return;
    const state={token,page:old.page,at:Date.now(),phase,message,...extra};
    await chrome.storage.session.set({[key(id)]:state});
    return state;
  }
  async function run(id,token) {
    const {tab,state}=await current(id,token);
    if(state.phase!=="permission" || Date.now()-state.at>60000 || !await good(state.origins)) return;
    if(!tab.active) return set(id,token,"error","원래 탭을 열고 다운로드를 다시 누르세요.");
    const special=isTarget(tab.url);
    await set(id,token,"search","이 탭의 영상을 확인하고 있습니다.");
    const picked=await getPick(id);
    let temporary=false;
    try {
      // Do not reset an existing detection session or overwrite its selections.
      await serial(id,async s=>{
        if(!s || s.page!==state.page) {
          temporary=true;
          await save(id,{page:state.page,items:[],seen:{},since:Date.now(),skipPreviews:special,quick:token});
        }
      });
      let choice;
      const deadline=Date.now()+16000;
      for(let attempt=0;attempt<8;attempt++) {
        await current(id,token);
        const scan={seen:{},items:[],skipPreviews:special};
        await rescan(id,scan,true);
        const incoming=await serial(id,s=>s?.page===state.page?s.items:[]);
        for(const i of incoming) {
          if(!layers.includes(i.format) || scan.items.some(x=>x.url===i.url)) continue;
          if(scan.seen.players.some(p=>i.contexts?.some(c=>sameFrame(c,p)))) scan.items.push(i);
        }
        choice=choose(scan,picked);
        if(choice.choose && scan.items.filter(i=>i.format==="HLS").length>1) {
          const playlists=scan.items.filter(i=>i.format==="HLS");
          if(playlists.length<=6) {
            await groupVariants(id,{items:playlists});
            choice=choose(scan,picked);
          }
        }
        if(!(choice.wait || (choice.fallback && !attempt)) || Date.now()>=deadline) break;
        if(attempt===0 && special) await startPlayer(tab);
        if(attempt===0) await set(id,token,"search","플레이어를 기다리는 중입니다.");
        if(attempt===3) await set(id,token,"search","재생 버튼이 보이면 한 번 눌러 주세요. 자동으로 이어집니다.");
        await delay(attempt===0?900:1800);
      }
      const fresh=(await current(id,token)).tab;
      if(choice.error) return set(id,token,"error",choice.error);
      if(choice.choose) return set(id,token,"choose",ambiguous);
      if(choice.grant) return set(id,token,"grant","영상 서버 접근이 필요합니다. "+new URL(choice.grant).hostname,{origins:[choice.grant]});
      if(choice.wait) return set(id,token,"error","저장할 본편을 찾지 못했습니다. 본편이 재생되는지 확인해 주세요.");
      if(choice.ts) {
        const {p,ts}=choice;
        const u=new URL(ts);
        if(!await good([u.protocol+"//"+u.hostname+"/*"])) throw Error("영상 서버 권한이 필요합니다.");
        await set(id,token,"ts","영상을 저장하는 동안 이 탭을 열어 두세요. 팝업은 닫아도 됩니다.",{doc:p.documentId});
        const result=await inFrame(id,p,tsPlayback,["save",ts,{page:tab.url,title:fresh.title,quickToken:token}]);
        if(!result?.started) throw Error(typeof result==="string"?result:"플레이어가 변경되었습니다. 다시 시도하세요.");
        return;
      }
      let added;
      if(choice.item) {
        const item=choice.item,vid=await webVideoId(item.url);
        const done=await api("/check","POST",{ids:[vid]});
        if(done.done?.includes(vid)) return set(id,token,"done","이미 받은 영상입니다. 폴더에서 확인하세요.");
        if(choice.p) {
          item.contexts=item.contexts.filter(c=>sameFrame(c,choice.p));
          const same=await inFrame(id,choice.p,(src)=>{
            const roots=[document];
            for(const root of roots) {
              for(const el of root.querySelectorAll("*")) if(el.shadowRoot) roots.push(el.shadowRoot);
              for(const v of root.querySelectorAll("video")) {
                const raw=v.currentSrc||v.src||v.querySelector("source[src]")?.src||v.dataset.src||v.dataset.videoSrc||v.querySelector("source[data-src]")?.dataset.src;
                if(!v.mediaKeys && (!src || raw && new URL(raw,document.baseURI).href===src)) return true;
              }
            }
            return false;
          },[choice.p.exact ? item.url : ""]);
          if(!same) throw Error("플레이어가 변경됐습니다. 다시 시도하세요.");
          if(choice.p.exact) item.alternates=choice.p.alternates||[];
        }
        await current(id,token);
        added=await queueSelection(fresh,[item],true);
      } else {
        const body=choice.youtube?{url:"https://www.youtube.com/watch?v="+choice.youtube,mode:"auto"}:
          {url:fresh.url,mode:"page",title:fresh.title,items:[],quick:true};
        added=await api("/download","POST",body);
      }
      await set(id,token,"queued",added.added?"다운로드 대기열에 추가했습니다.":"이미 다운로드 대기열에 있습니다.");
    } finally {
      if(temporary) await serial(id,async s=>{
        if(s?.quick!==token) return;
        await save(id,null);
        const result=await read(id);
        if(result?.token===token && result.phase==="grant" && chrome.action) {
          await chrome.action.setBadgeBackgroundColor({tabId:id,color:"#965c0c"}).catch(()=>{});
          await chrome.action.setBadgeText({tabId:id,text:"허용"}).catch(()=>{});
        }
      });
    }
  }
  function launch(id,token) {
    if(jobs.has(id)) return jobs.get(id);
    const job=run(id,token).catch(e=>set(id,token,"error",e.message)).finally(()=>jobs.delete(id));
    jobs.set(id,job);
    return job;
  }
  async function handle(m) {
    const id=m.tabId,tab=await chrome.tabs.get(id);
    if(!tab.active || tab.url!==m.page || !/^https?:\/\//.test(tab.url)) throw Error("탭이 바뀌었습니다.");
    const page=await pageID(tab.url);
    const previous=await read(id);
    const old=previous?.page===page?previous:null;
    if(m.action==="prepare") return prepare(tab,page);
    if(m.action==="status") {
      if(old?.phase==="search" && !jobs.has(id) && Date.now()-old.at>30000)
        return set(id,old.token,"error","검사가 중단됐습니다. 다시 다운로드해 주세요.");
      return old;
    }
    if(m.action==="cancel") {
      if(old && old.token===m.token && old.phase==="permission")
        return set(id,m.token,"error","권한을 허용하지 않아 다운로드를 시작하지 않았습니다.");
      return old;
    }
    if(m.action!=="begin" || typeof m.token!=="string") throw Error("잘못된 요청입니다.");
    if(jobs.has(id) || old?.phase==="ts" || old?.token===m.token) return old;
    const origins=m.origins||[];
    const hint=(await chrome.storage.session.get("quickHint:"+id))["quickHint:"+id];
    const known=hint?.page===page ? hint.origins:[];
    if(origins.some(p=>!known.includes(p) && !old?.origins?.includes(p))) throw Error("팝업을 다시 열어 영상 서버를 확인해 주세요.");
    const record={token:m.token,at:Date.now(),page,phase:"permission",origins,message:"접근을 허용하면 다운로드를 시작합니다."};
    await chrome.storage.session.set({[key(id)]:record});
    if(await good(origins)) await launch(id,m.token);
    return read(id);
  }
  chrome.runtime.onMessage.addListener((m,sender,reply)=>{
    if(m?.type==="quickResult" && sender.tab?.id!=null) {
      const id=sender.tab.id;
      read(id).then(r=>{
        if(r?.phase==="ts" && r.token===m.token && r.doc===sender.documentId)
          return set(id,m.token,m.done?"done":"error",String(m.message).slice(0,220));
      }).then(()=>reply(true),()=>reply(false));
      return true;
    }
    if(m?.type!=="quick" || sender.url!==chrome.runtime.getURL("popup.html") || !Number.isInteger(m.tabId)) return;
    handle(m).then(state=>reply({ok:true,state}),e=>reply({ok:false,error:e.message}));
    return true;
  });
  chrome.permissions.onAdded.addListener(async ({origins=[]})=>{
    const all=await chrome.storage.session.get(null);
    for(const [k,r] of Object.entries(all)) {
      if(!k.startsWith("quick:") || r.phase!=="permission" || !r.origins.some(p=>origins.includes(p))) continue;
      if(Date.now()-r.at<60000 && await good(r.origins)) await launch(Number(k.slice(6)),r.token);
    }
  });
  function clear(id) {
    if(chrome.action) chrome.action.getBadgeText({tabId:id}).then(text=>{
      if(text==="허용") return chrome.action.setBadgeText({tabId:id,text:""});
    }).catch(()=>{});
    chrome.storage.session.remove("quickHint:"+id);
    return chrome.storage.session.remove(key(id));
  }
  chrome.tabs.onRemoved.addListener(clear);
  chrome.tabs.onUpdated.addListener((id,c)=>{
    if(c.url || c.status==="loading") clear(id);
  });
}
