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

// ---- 일반 웹페이지: 페이지 안의 <video> 영상 파일 주소 모으기 (페이지 안에서 실행됨)
function collectPageVideos() {
  const out = [];
  let blob = 0;
  const abs = (u) => { try { return new URL(u, location.href).href; } catch (e) { return ""; } };
  for (const v of document.querySelectorAll("video")) {
    // 영상 하나당 주소 하나: 브라우저가 고른 것 → src → 첫 <source> → data-src
    const cands = [v.currentSrc, v.getAttribute("src"), (v.querySelector("source[src]") || {}).src,
                   v.dataset.src, v.dataset.videoSrc];
    const u = cands.map((c) => (c ? abs(c) : "")).find((c) => /^https?:/i.test(c));
    if (u) { if (!out.includes(u)) out.push(u); }
    else if (/^blob:/.test(v.currentSrc || v.src || "")) blob++;
  }
  const og = document.querySelector('meta[property="og:title"]');
  return { items: out, blob, title: ((og && og.content) || document.title || "").trim() };
}

// yt_downloader.web_video_id 와 같은 계산 (영상 파일 주소 -> DB 키 w_16자리)
async function webVideoId(url) {
  const u = new URL(url);
  const direct = /\.(mp4|m4v|webm|mov|mkv|flv|m3u8)$/i.test(u.pathname);
  const key = u.host.toLowerCase() + (u.pathname || "/") + (u.search && !direct ? u.search : "");
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode("url:" + key));
  return "w_" + [...new Uint8Array(buf)].slice(0, 8).map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function setupWebPage(tab) {
  const box = $("pageButtons");
  $("pageInfo").textContent = "웹페이지: " + tab.url;
  let found;
  try {
    const [r] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: collectPageVideos });
    found = r && r.result;
  } catch (e) {
    $("pageInfo").textContent += "\n(이 페이지는 읽을 수 없습니다: " + e.message + ")";
  }
  const items = (found && found.items) || [];
  const b = document.createElement("button");
  b.className = "main";
  const info = document.createElement("div");
  info.className = "hint";
  if (items.length) {
    b.textContent = "⬇ 이 페이지의 영상 모두 받기 (" + items.length + "개)";
    const ids = await Promise.all(items.map(webVideoId));
    const r = await api("/check", "POST", { ids });
    const done = r.ok ? r.data.done.length : 0;
    info.textContent = done ? "✓ 이 중 " + done + "개는 이미 받았습니다 (다시 받지 않음)" : "";
    if (done) info.className = "done";
    if (done === items.length) b.textContent = "✓ 이 페이지의 영상 " + items.length + "개 모두 받음";
  } else {
    b.textContent = "⬇ 이 페이지에서 영상 찾아 받기 (yt-dlp)";
    info.textContent = found && found.blob
      ? "스트리밍 방식 영상이라 주소를 직접 찾지 못했습니다. yt-dlp로 페이지를 분석해 받아 봅니다."
      : "페이지에서 <video> 영상을 찾지 못했습니다. yt-dlp로 페이지를 분석해 받아 봅니다.";
  }
  b.onclick = async () => {
    const r = await api("/download", "POST", { url: tab.url, mode: "page", items, title: (found && found.title) || "" });
    msg(r.ok ? (r.data.added ? "" : "이미 대기열에 있습니다.") : r.error);
    poll();
  };
  box.append(b, info);
}

async function setupPage() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const url = (tab && tab.url) || "";
  const c = classify(url);
  const box = $("pageButtons");
  if (!c) {
    if (/^https?:/i.test(url) && !/^https?:\/\/(chrome|chromewebstore)\.google\.com\//i.test(url)) return setupWebPage(tab);
    $("pageInfo").textContent = "유튜브 영상/채널/재생목록, X 게시물, 영상이 있는 웹페이지에서 쓰거나, 아래에 주소를 넣으세요.";
    return;
  }
  const labels = { video: "유튜브 영상", channel: "유튜브 채널", playlist: "재생목록", x: "X 게시물" };
  $("pageInfo").textContent = labels[c.kind] + ": " + url;
  if (c.kind === "video") {
    const watch = "https://www.youtube.com/watch?v=" + c.id;
    box.append(button("⬇ 이 영상 받기", watch, "auto"), button("⬇ 이 영상의 채널 전체 받기", watch, "channel_of"));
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
    box.append(button("⬇ 이 게시물의 영상 받기", url.split("?")[0], "auto"));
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
  $("state").textContent = (s.busy ? "받는 중: " + s.current : "대기 중 (할 일이 없으면 다운로더는 잠시 뒤 자동 종료)") +
    (s.queue.length ? " · 대기열 " + s.queue.length + "개" : "") +
    (s.restart_pending ? " · yt-dlp 업데이트 후 재시작 예정" : "");
  const log = $("log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 5;
  for (const l of s.logs) log.append(l.t + " " + l.m + "\n");
  while (log.childNodes.length > 300) log.removeChild(log.firstChild);
  if (atBottom || since === 0) log.scrollTop = log.scrollHeight;
  since = s.seq;
  return true;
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
  const on = await poll();
  setupPage();
  if (on) setupOptions();
  setInterval(poll, 1000);
})();
