function setupQuickDownload(tab) {
  const primary=$("primary"), note=$("quickNote"), other=$("otherWays");
  const link=new URL(tab.url);
  const host=document.createElement("small"), title=document.createElement("strong");
  host.textContent=link.hostname;
  title.textContent=tab.title || link.hostname;
  title.title=title.textContent;
  $("pageInfo").replaceChildren(host,title);
  const button=document.createElement("button");
  button.className="main";button.id="quickDownload";button.disabled=true;
  button.accessKey="q";button.title="다운로드 (Alt+Q)";
  button.innerHTML='<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"><path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg><span>다운로드</span>';
  const label=button.querySelector("span");
  primary.append(button);
  let known=[];
  label.textContent="플레이어 확인 중…";
  const key="quick:"+tab.id;
  let origins=[],revision=0;
  async function send(action,token,requested) {
    const r=await chrome.runtime.sendMessage({type:"quick",action,tabId:tab.id,page:tab.url,token,origins:requested});
    if(!r?.ok) throw Error(r?.error||"확장 프로그램을 한 번 다시 로드해 주세요.");
    return r.state;
  }
  function problem(e) {
    note.dataset.phase="error";
    note.textContent=e.message || "다운로드를 시작하지 못했습니다.";
    label.textContent="다시 시도";button.disabled=false;
  }
  async function refresh() {
    const rev=++revision;
    try {
      const state=await send("status");
      const needed=[...new Set([...(state?.phase==="grant"?[]:known),...(state?.origins||[])])];
      const pending=await Promise.all(needed.map(async p=>
        await chrome.permissions.contains({origins:[p]}) ? null : p));
      if(rev!==revision) return;
      origins=pending.filter(Boolean);
      const phase=state?.phase;
      const recent=state && Date.now()-state.at<5000;
      label.textContent=phase==="search"?"영상 확인 중…":phase==="ts"?"저장 중…":
        phase==="queued"&&recent?"대기열에 추가됨":phase==="grant"?"서버 허용 후 다운로드":"다운로드";
      button.disabled=phase==="search" || phase==="ts" || (phase==="queued" && recent);
      note.dataset.phase=phase||"";
      note.textContent=phase==="queued" && !recent ? "" : state?.message||"";
      if(!state || phase==="permission" || phase==="grant" || (origins.length && phase==="error")) {
        note.textContent=origins.length?
          "다운로드를 누른 뒤 "+origins.map(p=>p.replace(/^https?:\/\//,"").slice(0,-2)).join(", ")+" 접근을 허용해 주세요. 추가 권한이 필요하면 아이콘에 ‘허용’이 표시됩니다.":
          "현재 탭의 영상을 찾아 저장합니다.";
      }
      if(phase==="queued"&&recent) setTimeout(refresh,5100);
      if(phase==="choose") other.open=true;
    } catch(e) {if(rev===revision) problem(e);}
  }
  button.onclick=async()=>{
    if(button.disabled) return;
    button.disabled=true;label.textContent="영상 확인 중…";note.textContent="";
    const token=crypto.randomUUID(), requested=origins.slice();
    try {
      // Dispatch before the optional permission prompt can close the popup.
      const start=send("begin",token,requested);
      if(requested.length) {
        const result=await Promise.all([start,chrome.permissions.request({origins:requested})]);
        if(!result[1]) await send("cancel",token);
      } else await start;
      await refresh();
    } catch(e) {problem(e);}
  };
  chrome.storage.onChanged.addListener((changes,area)=>{
    if(area==="session" && changes[key]) refresh();
  });
  send("prepare").then(info=>{known=info?.origins||[];}).catch(()=>{}).finally(refresh);
}
