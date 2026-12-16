const $ = (id) => document.getElementById(id);

function api(path, method, body) {
  return new Promise((res) => chrome.runtime.sendMessage({ type: "api", path, method, body }, (r) =>
    res(r || { ok: false, error: "확장 프로그램 오류" })));
}

function msg(text) { $("msg").textContent = text || ""; }

// ---- 현재 탭이 무엇인지
function classify(url) {
  let u;
  try { u = new URL(url); } catch (e) { return null; }
  const host = u.hostname;
  if (host === "youtu.be") return { kind: "video", id: u.pathname.slice(1, 12) };
  if (/(^|\.)youtube\.com$/.test(host)) {
    if (u.pathname === "/watch" && u.searchParams.get("v")) return { kind: "video", id: u.searchParams.get("v") };
    const m = u.pathname.match(/^\/(shorts|live)\/([\w-]{11})/);
    if (m) return { kind: "video", id: m[2] };
    if (u.pathname === "/playlist" && u.searchParams.get("list")) return { kind: "playlist" };
    if (/^\/(@[^/]+|channel\/UC[\w-]{22}|c\/[^/]+|user\/[^/]+)/.test(u.pathname)) return { kind: "channel" };
  }
  if (/(^|\.)(x|twitter)\.com$/.test(host) && /^\/[^/]+\/status\/\d+/.test(u.pathname)) return { kind: "x" };
  return null;
}

function button(text, url, mode) {
  const b = document.createElement("button");
  b.className = "main";
  b.textContent = text;
  b.onclick = () => download(url, mode);
  return b;
}

async function download(url, mode = "auto") {
  const r = await api("/download", "POST", { url, mode });
  msg(r.ok ? "" : r.error);
  if (r.ok && !r.data.added) msg("이미 대기열에 있습니다.");
  poll();
}

// ---- 일반 웹페이지: 페이지와 iframe 안의 영상 모으기 (각 프레임 안에서 실행됨, 다른 함수/변수를 쓰면 안 됨)
// 1) <video> 의 영상 파일 주소  2) 플레이어가 불러온 HLS(.m3u8)/DASH(.mpd) 재생 목록 (영상 주소가 blob: 일 때)
// 3) 유튜브 embed iframe
async function collectPageVideos() {
  const abs = (u, base) => { try { return new URL(u, base || location.href).href; } catch (e) { return ""; } };
  const key = (u) => { const x = new URL(u); return x.origin + x.pathname; };
  const isList = (u) => /\.(m3u8|mpd)$/i.test(new URL(u).pathname);
  const items = [];
  const seen = new Set();
  const add = (url, kind) => {
    const k = kind === "file" ? url : key(url);
    if (!seen.has(k)) { seen.add(k); items.push({ url, kind, referer: location.href }); }
  };
  let blob = 0;
  const roots = [document];
  for (const root of roots) {
    for (const el of root.querySelectorAll("*")) if (el.shadowRoot) roots.push(el.shadowRoot);
  }
  const findAll = (selector) => roots.flatMap(root => [...root.querySelectorAll(selector)]);
  const videos = findAll("video");
  for (const v of videos) {
    // 영상 하나당 주소 하나: 브라우저가 고른 것 → src → 첫 <source> → data-src
    const cands = [v.currentSrc, v.getAttribute("src"), ...[...v.querySelectorAll("source")].map(s => s.src || s.dataset.src),
                   v.dataset.src, v.dataset.videoSrc];
    const u = cands.map((c) => (c ? abs(c) : "")).find((c) => /^https?:/i.test(c));
    if (u) add(u, isList(u) ? "stream" : "file");
    else if (/^blob:/.test(v.currentSrc || v.src || "")) blob++;
  }
  // 플레이어가 받아 간 재생 목록 (브라우저의 리소스 기록)
  const resources = performance.getEntriesByType("resource").filter(e => /^https?:/i.test(e.name));
  const lists = [...new Set(resources.filter(e => isList(e.name) ||
    /^(?:application\/(?:vnd\.apple\.mpegurl|x-mpegurl|dash\+xml)|audio\/(?:x-)?mpegurl)(?:;|$)/i.test(e.contentType || "")
  ).map(e => e.name))];
  if (!items.length && !lists.length && videos.length) {
    for (const e of resources) {
      if (e.initiatorType === "video" && /\.(mp4|webm|mov|m4v)$/i.test(new URL(e.name).pathname))
        add(e.name, "file");
    }
  }
  // HLS 마스터 목록이면 그 안의 화질별/음성 하위 목록은 빼고 마스터만 받는다 (yt-dlp 가 가장 좋은 화질을 고름)
  const children = new Set();
  for (const u of lists) {
    if (!/\.m3u8$/i.test(new URL(u).pathname) || children.has(key(u))) continue;
    try {
      const text = await (await fetch(u, { cache: "force-cache", signal: AbortSignal.timeout(3000) })).text();
      const lines = text.split(/\r?\n/);
      lines.forEach((l, i) => {
        if (/^#EXT-X-STREAM-INF/.test(l)) {
          const next = lines.slice(i + 1).find((x) => x.trim() && !x.startsWith("#"));
          if (next) children.add(key(abs(next.trim(), u)));
        }
        const m = l.match(/^#EXT-X-(?:MEDIA|I-FRAME-STREAM-INF):.*URI="([^"]+)"/);
        if (m) children.add(key(abs(m[1], u)));
      });
    } catch (e) { /* 못 읽으면 그대로 둔다 */ }
  }
  for (const u of lists) if (!children.has(key(u))) add(u, "stream");
  // iframe: 유튜브 embed 는 바로 넣고, 나머지는 출처만 알려 준다 (그 안은 권한이 있어야 읽힘)
  const frames = [];
  for (const f of findAll("iframe[src]")) {
    const u = abs(f.getAttribute("src"));
    if (!/^https?:/i.test(u)) continue;
    const yt = u.match(/^https?:\/\/(?:www\.)?youtube(?:-nocookie)?\.com\/embed\/([\w-]{11})/);
    if (yt) add("https://www.youtube.com/watch?v=" + yt[1], "youtube");
    else frames.push(new URL(u).origin);
  }
  // Public declarations are hints, not evidence that a file is playing. Keep
  // them out of the existing "download all" path and never fetch them here.
  const links = new Map();
  function hint(raw, source) {
    if (typeof raw !== "string" || !raw || raw.length > 2048 || links.size >= 12) return;
    let u;
    try { u = new URL(raw, document.baseURI); } catch { return; }
    if (!/^https?:$/.test(u.protocol) || u.username || u.password || u.search ||
        !/\.(mp4|webm|mov|mkv|m4v|m3u8|mpd)$/i.test(u.pathname)) return;
    u.hash = "";
    if (!links.has(u.href)) links.set(u.href, {url:u.href, source, kind:isList(u.href)?"stream":"file"});
  }
  if (!videos.some(v => v.mediaKeys)) {
    for (const a of findAll("a[download][href]")) hint(a.href, "다운로드 링크");
    for (const el of document.querySelectorAll('meta[property="og:video"],meta[property="og:video:url"],meta[property="og:video:secure_url"],meta[name="twitter:player:stream"]'))
      hint(el.content, "페이지 영상 정보");
    for (const el of document.querySelectorAll('link[rel="preload"][as="video"]')) hint(el.href, "미리 불러온 영상");
    for (const el of [...document.querySelectorAll('script[type="application/ld+json"]')].slice(0,12)) {
      if (el.textContent.length > 262144) continue;
      let data;
      try { data = JSON.parse(el.textContent); } catch { continue; }
      const entries = [data];
      for (let i=0; i<entries.length && i<128; i++) {
        const obj = entries[i];
        if (!obj || typeof obj !== "object") continue;
        if ([].concat(obj["@type"]).includes("VideoObject")) hint(obj.contentUrl, "VideoObject");
        if (entries.length < 128) entries.push(...Object.values(obj).slice(0,128-entries.length).filter(x=>x && typeof x==="object"));
      }
    }
  }
  const og = document.querySelector('meta[property="og:title"]');
  return { items, links:[...links.values()], blob, videos: videos.length, frames: [...new Set(frames)], origin: location.origin, top: window === window.top,
           title: ((og && og.content) || document.title || "").trim() };
}

// yt_downloader.web_video_id 와 같은 계산 (영상 파일 주소 -> DB 키 w_16자리)
async function webVideoId(url) {
  const u = new URL(url);
  const direct = /\.(mp4|m4v|webm|mov|mkv|flv|m3u8|mpd)$/i.test(u.pathname);
  const key = u.host.toLowerCase() + (u.pathname || "/") + (u.search && !direct ? u.search : "");
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("url:" + key));
  return "w_" + [...new Uint8Array(buf)].slice(0, 8).map((b) => b.toString(16).padStart(2, "0")).join("");
}
function itemId(it) {
  return it.kind === "youtube" ? Promise.resolve(it.url.slice(-11)) : webVideoId(it.url);
}

// 광고/추적용 iframe 은 권한을 묻지 않는다
const AD_HOSTS = /(^|\.)(doubleclick\.net|googlesyndication\.com|google\.com|googleadservices\.com|adtrafficquality\.google|googletagmanager\.com|facebook\.com|x\.com|twitter\.com|disqus\.com|alanbase\.com|rmhfrtnd\.com)$/i;

async function scanTab(tab) {
  let res;
  try {
    res = await chrome.scripting.executeScript({ target: { tabId: tab.id, allFrames: true }, func: collectPageVideos });
  } catch (e) {
    res = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: collectPageVideos });
  }
  const out = { items: [], links: [], ids: [], blob: 0, videos: 0, scanned: 0, title: "", missing: [] };
  const origins = new Set(), frames = new Set(), seen = new Set();
  const hints = new Map();
  const isPreview = it => it.kind==="file" && /(^|\.)njav\.com$/i.test(new URL(tab.url).hostname) &&
    new URL(it.url).hostname==="static.javcdn.vip";
  for (const r of res || []) {
    const d = r && r.result;
    if (!d) continue;
    out.scanned++;
    out.videos += d.videos;
    origins.add(d.origin);
    d.frames.forEach((f) => frames.add(f));
    out.blob += d.blob;
    if (d.top || !out.title) out.title = d.title;
    for (const link of d.links || []) {
      if (!isPreview(link) && !hints.has(link.url) && hints.size<20)
        hints.set(link.url,{...link,frameId:r.frameId,referer:d.origin+"/"});
    }
    for (const it of d.items) {
      if (isPreview(it)) continue;
      const id = await itemId(it);
      if (!seen.has(id)) { seen.add(id); out.items.push(it); out.ids.push(id); }
    }
  }
  for (const link of hints.values()) {
    if (seen.has(await itemId(link))) continue;
    const u=new URL(link.url);
    if (AD_HOSTS.test(u.hostname) || !await chrome.permissions.contains({origins:[u.protocol+"//"+u.hostname+"/*"]})) continue;
    out.links.push(link);
  }
  out.missing = [...frames].filter((o) => !origins.has(o) && !AD_HOSTS.test(new URL(o).hostname));
  return out;
}

async function setupWebPage(tab) {
  setupQuickDownload(tab);
  const details=$("otherWays");
  let loaded=false;
  function openExtras() {
    if (!details.open || loaded) return;
    loaded=true;
    setupWebExtras(tab).catch(e=>msg(e.message));
  }
  details.addEventListener("toggle",openExtras);
  const picked="picked:"+tab.id;
  const last=(await chrome.storage.session.get(picked))[picked];
  if(last && Date.now()-last.at<300000) details.open=true;
  openExtras();
}

async function setupWebExtras(tab) {
  setupLiveMedia(tab);
  const box = $("pageButtons");
  let found;
  try {
    found = await scanTab(tab);
  } catch (e) {
    msg("이 페이지를 읽을 수 없습니다. " + e.message);
    found = { items: [], ids: [], blob: 0, title: "", missing: [] };
  }
  const items = found.items;
  const b = document.createElement("button");
  b.className = "main";
  const info = document.createElement("div");
  info.className = "hint";
  if (items.length) {
    const streams = items.filter((i) => i.kind === "stream").length;
    b.textContent = "⬇ 이 페이지의 영상 모두 받기 (" + items.length + "개)";
    const r = await api("/check", "POST", { ids: found.ids });
    const done = r.ok ? r.data.done.length : 0;
    if (done) {
      info.className = "done";
      info.textContent = "✓ 이 중 " + done + "개는 이미 받았습니다 (다시 받지 않음)";
    } else if (streams) {
      info.textContent = "스트리밍(HLS/DASH) 영상 " + streams + "개 포함. 재생 목록 주소가 만료되기 전에 받도록 바로 누르세요.";
    }
    if (done === items.length) b.textContent = "✓ 이 페이지의 영상 " + items.length + "개 모두 받음";
  } else {
    b.textContent = "⬇ 이 페이지에서 영상 찾아 받기 (yt-dlp)";
    info.textContent = found.blob
      ? "페이지 검사에서 스트리밍 영상의 재생 목록을 찾지 못했습니다. 아래 실시간 감지 결과를 확인하세요."
      : "페이지에서 영상을 찾지 못했습니다. yt-dlp로 페이지를 분석해 받아 봅니다.";
  }
  b.onclick = async () => {
    const r = await api("/download", "POST", { url: tab.url, mode: "page", items, title: found.title });
    msg(r.ok ? (r.data.added ? "" : "이미 대기열에 있습니다.") : r.error);
    poll();
  };
  box.append(b, info);
  if (found.links?.length) {
    const details = document.createElement("details"), summary = document.createElement("summary");
    summary.textContent = "페이지 제공 링크 "+found.links.length+"개 · 본편 일치 여부 미확인";
    details.append(summary);
    for (const link of found.links) {
      const btn = document.createElement("button");
      const u = new URL(link.url);
      btn.className = "sub";
      btn.style.cssText = "display:block;overflow-wrap:anywhere;white-space:normal;max-width:100%;margin-top:4px";
      btn.textContent = link.source+" #"+link.frameId+" · "+u.host+" / "+u.pathname.split("/").pop().slice(0,70)+" 받기";
      btn.title = link.url;
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          const [active] = await chrome.tabs.query({active:true,currentWindow:true});
          if (active?.id!==tab.id || active.url!==tab.url) return msg("현재 탭이 바뀌었습니다. 팝업을 다시 여세요.");
          const {url,kind,referer}=link;
          const r=await api("/download","POST",{url:tab.url,mode:"page",items:[{url,kind,referer}],title:found.title});
          msg(r.ok ? (r.data.added ? "다운로드 대기열에 추가했습니다." : "이미 대기열에 있습니다.") : r.error);
          poll();
        } finally { btn.disabled=false; }
      };
      details.append(btn);
    }
    box.append(details);
  } else if (!items.length && found.blob && found.scanned) {
    info.textContent += " 허용된 출처에서 별도의 파일 링크도 찾지 못했습니다.";
  }
  if (!items.length) {
    const retry = document.createElement("button");
    retry.className = "sub";
    retry.textContent = "페이지 링크 다시 확인";
    retry.onclick = () => location.reload();
    if (found.scanned !== undefined) {
      info.textContent += " (확인한 프레임 " + found.scanned + "개 · 영상 요소 " +
        found.videos + "개 · blob " + found.blob + "개 · 미확인 출처 " + found.missing.length + "개)";
    }
    box.append(retry);
  }
  if (found.missing.length && !items.some((i) => i.kind !== "youtube")) {
    // 영상 플레이어가 다른 사이트의 iframe 안에 있으면, 그 사이트를 읽을 권한이 있어야 찾을 수 있다
    const hosts = found.missing.map((o) => new URL(o).hostname);
    const p = document.createElement("button");
    p.className = "sub";
    p.style.width = "100%";
    p.style.marginTop = "6px";
    p.textContent = "플레이어(iframe) 안도 찾기 허용: " + hosts.join(", ");
    const h = document.createElement("div");
    h.className = "hint";
    h.textContent = "영상이 다른 사이트의 플레이어 안에 있을 수 있습니다. 허용하면 그 사이트에서는 영상 주소를 찾을 때만 읽습니다. 허용 뒤 팝업이 닫히면 다시 여세요.";
    p.onclick = async () => {
      // 권한 패턴에는 포트를 넣지 않는다 (scheme://host/*)
      const origins = [...new Set(found.missing.map((o) => { const u = new URL(o); return u.protocol + "//" + u.hostname + "/*"; }))];
      const ok = await chrome.permissions.request({ origins });
      if (ok) location.reload();
    };
    box.append(p, h);
  }
}

async function setupPage() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = (tab && tab.url) || "";
  const c = classify(url);
  const box = $("primary");
  $("otherWays").prepend($("manualRow"));
  if (!c) {
    if (/^https?:/i.test(url) && !/^https?:\/\/(chrome|chromewebstore)\.google\.com\//i.test(url)) return setupWebPage(tab);
    $("pageInfo").textContent = "유튜브 영상/채널/재생목록, X 게시물, 영상이 있는 웹페이지에서 쓰거나, 아래에 주소를 넣으세요.";
    $("pageBox").append($("manualRow"));
    $("otherWays").classList.add("hidden");
    return;
  }
  const labels = { video: "유튜브 영상", channel: "유튜브 채널", playlist: "재생목록", x: "X 게시물" };
  $("pageInfo").textContent = labels[c.kind] + ": " + url;
  if (c.kind === "video") {
    const watch = "https://www.youtube.com/watch?v=" + c.id;
    box.append(button("다운로드", watch, "auto"));
    $("pageButtons").append(button("이 영상의 채널 전체 받기", watch, "channel_of"));
    const r = await api("/check", "POST", { ids: [c.id] });
    if (r.ok && r.data.done.includes(c.id)) {
      const d = document.createElement("div");
      d.className = "done";
      d.textContent = "✓ 이미 받은 영상입니다 (다시 받지 않음)";
      $("pageInfo").after(d);
    }
  } else if (c.kind === "channel") {
    box.append(button("⬇ 이 채널 전체 받기", url, "auto"));
  } else if (c.kind === "playlist") {
    box.append(button("⬇ 이 재생목록 받기", url, "auto"));
  } else {
    box.append(button("다운로드", url.split("?")[0], "auto"));
  }
}

$("manualGo").onclick = () => {
  const v = $("manual").value.trim();
  if (v) download(v).then(() => ($("manual").value = ""));
};
$("manual").addEventListener("keydown", (e) => e.key === "Enter" && $("manualGo").click());

// ---- 상태 / 로그
let since = 0;
async function poll() {
  const r = await api("/status?since=" + since);
  const conn = $("conn");
  if (!r.ok) {
    conn.textContent = "연결 안 됨";
    conn.className = "off";
    msg(r.error);
    return false;
  }
  const s = r.data;
  conn.textContent = "연결됨 · v" + chrome.runtime.getManifest().version + " · yt-dlp " + (s.version || "?");
  conn.className = "on";
  if (/등록되지 않았|종료되었/.test($("msg").textContent)) msg("");
  $("stop").disabled=!s.busy && !s.queue.length;
  $("state").textContent = (s.busy ? "받는 중 · " + s.current : "대기 중") +
    (s.queue.length ? " · 대기열 " + s.queue.length + "개" : "") +
    (s.restart_pending ? " · yt-dlp 업데이트 후 재시작 예정" : "");
  showProgress(s.busy ? s.progress : undefined, s.progress_text);
  const log = $("log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 5;
  for (const l of s.logs) log.append(l.t + " " + l.m + "\n");
  while (log.childNodes.length > 300) log.removeChild(log.firstChild);
  if (atBottom || since === 0) log.scrollTop = log.scrollHeight;
  since = s.seq;
  return true;
}

// 진행 막대: p 가 undefined 면 숨김, null 이면 준비 중(움직이는 막대)
function showProgress(p, text) {
  $("prog").classList.toggle("hidden", p === undefined);
  if (p === undefined) return;
  const bar = $("prog").querySelector(".bar");
  const known = p && p.pct != null && !p.post;
  bar.classList.toggle("busy", !known);
  bar.firstElementChild.style.width = known ? p.pct + "%" : "";
  $("progText").textContent = text || "준비 중…";
}

$("manage").onclick = () => chrome.runtime.openOptionsPage();
$("stop").onclick = () => api("/stop", "POST", {}).then(poll);
$("folder").onclick = () => api("/open-folder", "POST", {}).then((r) => msg(r.ok ? "" : r.error));
$("update").onclick = async () => {
  $("update").disabled = true;
  $("update").textContent = "확인 중…";
  const r = await api("/update", "POST", {});
  $("update").disabled = false;
  $("update").textContent = "업데이트 확인";
  msg(r.ok ? "" : r.error);
  poll();
};

// ---- 옵션
async function setupOptions() {
  const r = await api("/settings");
  if (!r.ok) return;
  const s = r.data;
  const sel = $("cookie_mode");
  [["none", "사용 안 함"], ...s.cookie_browsers.map((b) => [b, b]), ["file", "cookies.txt 파일 (GUI에서 지정)"]]
    .forEach(([v, t]) => sel.add(new Option(t, v)));
  for (const k of ["out_root", "keywords", "cookie_mode"]) $(k).value = s[k];
  for (const k of ["shorts", "streams", "age_only"]) $(k).checked = s[k];
  const save = async (k, v) => {
    const r = await api("/settings", "POST", { [k]: v });
    msg(r.ok ? "" : r.error);
  };
  for (const k of ["out_root", "keywords"]) $(k).addEventListener("change", () => save(k, $(k).value));
  $("cookie_mode").addEventListener("change", async () => {
    await save("cookie_mode", $("cookie_mode").value);
    checkCookie();
  });
  // 옵션을 처음 펼칠 때 한 번 확인
  $("options").addEventListener("toggle", () => $("options").open && !cookieChecked && checkCookie());
  for (const k of ["shorts", "streams", "age_only"]) $(k).addEventListener("change", () => save(k, $(k).checked));
}

// ---- 쿠키(19세 영상) 확인
let cookieChecked = false;
function fixButton(text, fn) {
  const b = $("ckFix");
  b.textContent = text;
  b.onclick = fn;
  b.classList.remove("hidden");
}
async function checkCookie() {
  cookieChecked = true;
  const btn = $("ckCheck");
  btn.disabled = true;
  btn.textContent = "확인 중…";
  $("ckFix").classList.add("hidden");
  $("ckMsg").className = "";
  $("ckMsg").textContent = "";
  const r = await api("/cookies/check", "POST", {});
  btn.disabled = false;
  btn.textContent = "쿠키 확인";
  if (!r.ok) {
    $("ckMsg").className = "bad";
    $("ckMsg").textContent = r.error;
    return;
  }
  const d = r.data;
  $("ckMsg").className = d.state === "ok" ? "ok" : "bad";
  $("ckMsg").textContent = (d.state === "ok" ? "✓ " : "") + d.msg;
  if (d.mode === "firefox" && d.state === "no_browser") {
    fixButton("Firefox 설치 페이지 열기", () => chrome.tabs.create({ url: d.download_url }));
  } else if (d.mode === "firefox" && (d.state === "no_login" || d.state === "expired")) {
    fixButton("Firefox로 유튜브 로그인", async () => {
      const r2 = await api("/cookies/login", "POST", {});
      $("ckMsg").className = r2.ok ? "" : "bad";
      $("ckMsg").textContent = r2.ok ? "Firefox에서 로그인한 뒤 '쿠키 확인'을 다시 누르세요." : r2.error;
    });
  } else if (d.mode !== "firefox" && d.state !== "ok" && d.firefox) {
    fixButton("firefox 쿠키로 바꾸기", async () => {
      $("cookie_mode").value = "firefox";
      await api("/settings", "POST", { cookie_mode: "firefox" });
      checkCookie();
    });
  }
}
$("ckCheck").onclick = checkCookie;

(async () => {
  setupPage();
  const on = await poll();
  if (on) setupOptions();
  setInterval(poll, 1000);
})();
