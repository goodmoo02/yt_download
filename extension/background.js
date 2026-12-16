// 다운로더(ytdl_host.py)와 Native Messaging으로 통신. 필요할 때 브라우저가 다운로더를 실행하고,
// 할 일이 없으면 다운로더가 스스로 종료한다. 웹페이지에서는 직접 부를 수 없고 항상 여기를 거친다.
const HOST = "com.ytdl.host";
const NOT_INSTALLED = "다운로더가 설치(등록)되지 않았습니다. 프로그램 폴더의 install.bat을 실행한 뒤 브라우저를 다시 시작하세요.";
const MY_VERSION = chrome.runtime.getManifest().version;
const EXITED = "다운로더가 종료되었습니다";

let port = null;
let seq = 0;
const pending = new Map(); // id -> {resolve, reject, timer}

function connect() {
  port = chrome.runtime.connectNative(HOST);
  port.onMessage.addListener((m) => {
    maybeReload(m.v, m.idle);
    const p = pending.get(m.id);
    if (!p) return;
    pending.delete(m.id);
    clearTimeout(p.timer);
    m.ok ? p.resolve(m.data) : p.reject(new Error(m.error || "다운로더 오류"));
  });
  port.onDisconnect.addListener(() => {
    const err = (chrome.runtime.lastError && chrome.runtime.lastError.message) || "";
    const msg = /not found|forbidden/i.test(err) ? NOT_INSTALLED : EXITED + (err ? " (" + err + ")" : "");
    port = null;
    for (const p of pending.values()) {
      clearTimeout(p.timer);
      p.reject(new Error(msg));
    }
    pending.clear();
  });
}

// ---- 프로그램이 자동 업데이트되면(다운로더가 알려 주는 버전이 더 높으면) 확장 프로그램도 새 파일로 다시 로드
function cmpVersion(a, b) {
  const pa = String(a).split(".").map(Number), pb = String(b).split(".").map(Number);
  for (let i = 0; i < 3; i++) {
    const d = (pa[i] || 0) - (pb[i] || 0);
    if (d) return d;
  }
  return 0;
}
let reloading = false;
function maybeReload(v, idle) {
  if (reloading || !v || !idle || cmpVersion(v, MY_VERSION) <= 0) return;
  reloading = true;
  // 같은 버전으로 두 번 넘게 다시 로드하지 않음 (파일이 덜 바뀐 경우 무한 반복 방지)
  chrome.storage.local.get({ reloadedFor: "", reloadCount: 0 }, (s) => {
    const count = s.reloadedFor === v ? s.reloadCount : 0;
    if (count >= 2) return;
    chrome.storage.local.set({ reloadedFor: v, reloadCount: count + 1 }, () => setTimeout(() => chrome.runtime.reload(), 300));
  });
}

function call(path, method, body) {
  if (!port) connect();
  const id = ++seq;
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      pending.delete(id);
      reject(new Error("다운로더 응답이 없습니다"));
    }, 330000);
    pending.set(id, { resolve, reject, timer });
    try {
      port.postMessage({ id, path, method, body: body || null });
    } catch (e) {
      pending.delete(id);
      clearTimeout(timer);
      port = null;
      reject(new Error(EXITED));
    }
  });
}

async function api(path, method = "GET", body) {
  try {
    return await call(path, method, body);
  } catch (e) {
    // 다운로더가 쉬다가 막 종료된 순간이면 한 번 다시 실행해서 보낸다
    if (e.message.startsWith(EXITED)) return call(path, method, body);
    throw e;
  }
}

chrome.runtime.onMessage.addListener((msg, sender, send) => {
  if (msg && msg.type === "api") {
    api(msg.path, msg.method, msg.body).then(
      (data) => send({ ok: true, data }),
      (e) => send({ ok: false, error: e.message })
    );
    return true; // 비동기 응답
  }
});

importScripts("ts-playback.js","quick-download.js","live-media.js");

// ---- 오른쪽 클릭 메뉴
const YT_LINKS = ["*://*.youtube.com/watch*", "*://*.youtube.com/shorts/*", "*://*.youtube.com/live/*", "*://youtu.be/*"];
const X_LINKS = ["*://x.com/*/status/*", "*://twitter.com/*/status/*"];
const PAGES = ["*://*.youtube.com/*", "*://x.com/*", "*://twitter.com/*"];

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({id:"pick_player",title:"YT 다운로더: 이 플레이어 확인",
      contexts:["video","frame"],documentUrlPatterns:["http://*/*","https://*/*"]});
    chrome.contextMenus.create({ id: "link_video", title: "YT 다운로더: 이 영상 받기", contexts: ["link"],
      targetUrlPatterns: YT_LINKS.concat(X_LINKS) });
    chrome.contextMenus.create({ id: "link_channel", title: "YT 다운로더: 이 영상의 채널 전체 받기", contexts: ["link"],
      targetUrlPatterns: YT_LINKS });
    chrome.contextMenus.create({ id: "page_video", title: "YT 다운로더: 이 페이지 받기 (영상/채널/재생목록/X 게시물)",
      contexts: ["page", "video"], documentUrlPatterns: PAGES });
    chrome.contextMenus.create({ id: "page_channel", title: "YT 다운로더: 이 영상의 채널 전체 받기",
      contexts: ["page", "video"], documentUrlPatterns: ["*://*.youtube.com/watch*", "*://*.youtube.com/shorts/*"] });
  });
});

function notify(tabId, text, ok) {
  chrome.action.setBadgeBackgroundColor({ color: ok ? "#16a34a" : "#dc2626" });
  chrome.action.setBadgeText({ text: ok ? "+" : "!" });
  setTimeout(() => chrome.action.setBadgeText({ text: "" }), 4000);
  if (tabId >= 0) chrome.tabs.sendMessage(tabId, { type: "toast", text, ok }).catch(() => {});
}

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId==="pick_player") {
    try {
      const frame=new URL(info.frameUrl || info.pageUrl);
      if (!/^https?:$/.test(frame.protocol) || frame.hostname.includes("*")) return;
      // Only the explicitly clicked origin is retained, never the player's path or query.
      await chrome.storage.session.set({["picked:"+tab.id]:{
        frameId:info.frameId??0,origin:frame.protocol+"//"+frame.hostname,at:Date.now()
      }});
      if (chrome.action.openPopup) await chrome.action.openPopup({windowId:tab.windowId});
    } catch { notify(tab.id,"확장 프로그램 팝업을 열어 플레이어를 확인하세요.",false); }
    return;
  }
  const url = info.menuItemId.startsWith("link") ? info.linkUrl : info.pageUrl;
  const mode = info.menuItemId.endsWith("channel") ? "channel_of" : "auto";
  try {
    const r = await api("/download", "POST", { url, mode });
    notify(tab && tab.id, r.added ? "대기열에 추가했습니다" : "이미 대기열에 있습니다", true);
  } catch (e) {
    notify(tab && tab.id, e.message, false);
  }
});
