// 유튜브/X 페이지: 영상 위에 마우스를 올리면 다운로드 버튼, 이미 받은 영상 썸네일에 '받음' 표시
(() => {
  if (window.__ytdlLoaded) return;
  window.__ytdlLoaded = true;
  const IS_X = /(^|\.)(x|twitter)\.com$/.test(location.hostname);
  const RELOAD_MSG = "확장 프로그램이 다시 로드되었습니다. 페이지를 새로고침하세요.";

  function send(msg) {
    return new Promise((res) => {
      try {
        chrome.runtime.sendMessage(msg, (r) => res(chrome.runtime.lastError || !r ? { ok: false, error: RELOAD_MSG } : r));
      } catch (e) {
        res({ ok: false, error: RELOAD_MSG });
      }
    });
  }
  const api = (path, method, body) => send({ type: "api", path, method, body });

  // ---- 주소 -> 영상 ID
  function vidOf(href) {
    try {
      const u = new URL(href, location.href);
      if (u.hostname === "youtu.be") return u.pathname.slice(1, 12) || null;
      if (/(^|\.)youtube\.com$/.test(u.hostname)) {
        if (u.pathname === "/watch") return u.searchParams.get("v");
        const m = u.pathname.match(/^\/(shorts|live)\/([\w-]{11})/);
        if (m) return m[2];
      }
      const x = u.pathname.match(/^\/[^/]+\/status\/(\d+)/);
      if (x && /(^|\.)(x|twitter)\.com$/.test(u.hostname)) return null; // X는 게시물 ID != 영상 ID
    } catch (e) {}
    return null;
  }
  function cleanUrl(href) {
    const id = vidOf(href);
    return id ? "https://www.youtube.com/watch?v=" + id : new URL(href, location.href).href;
  }

  // ---- 토스트
  let toastEl, toastTimer;
  function toast(text, ok = true) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.id = "ytdl-toast";
      document.documentElement.appendChild(toastEl);
    }
    toastEl.textContent = text;
    toastEl.className = ok ? "show" : "show err";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toastEl.className = ""), 3500);
  }
  chrome.runtime.onMessage.addListener((m) => {
    if (m && m.type === "toast") toast(m.text, m.ok);
  });

  // ---- 마우스를 올린 영상 위에 뜨는 버튼
  const bar = document.createElement("div");
  bar.id = "ytdl-bar";
  // 유튜브는 Trusted Types를 강제하므로 innerHTML 대신 요소를 직접 만든다
  const label = document.createElement("span");
  label.className = "ytdl-done-label";
  label.textContent = "✓ 받음";
  bar.append(label);
  for (const [m, text, title] of [
    ["auto", "⬇ 영상", "이 영상 받기"],
    ["channel_of", "⬇ 채널 전체", "이 영상을 올린 채널의 영상을 모두 받기 (이미 받은 영상은 건너뜀)"],
  ]) {
    const b = document.createElement("button");
    b.type = "button";
    b.dataset.m = m;
    b.textContent = text;
    b.title = title;
    bar.append(b);
  }
  document.documentElement.appendChild(bar);
  let target = null; // {el, url}

  function place() {
    if (!target) return;
    const r = target.el.getBoundingClientRect();
    if (r.width < 80 || r.bottom < 0 || r.top > innerHeight) return hide();
    bar.style.top = Math.max(r.top + 6, 6) + "px";
    bar.style.left = r.left + 6 + "px";
  }
  function show(el, url) {
    if (target && target.el === el && target.url === url) return;
    target = { el, url };
    bar.querySelector('[data-m="channel_of"]').style.display = IS_X ? "none" : "";
    bar.classList.toggle("done", doneIds.has(vidOf(url)));
    bar.style.display = "flex";
    place();
  }
  function hide() {
    target = null;
    bar.style.display = "none";
  }

  // 유튜브 썸네일 링크 / 재생 중인 플레이어 / X 게시물의 영상
  const THUMB_SEL = 'a[href*="/watch?v="], a[href*="/shorts/"]';
  function isThumb(a) {
    return a && a.querySelector("img, yt-image, yt-thumbnail-view-model") && a.getBoundingClientRect().width >= 100;
  }
  // X: 영상 요소에서 가장 가까운 게시물 주소 (인용 게시물 안의 영상이면 인용된 게시물)
  const X_STATUS_RE = /^\/([A-Za-z0-9_]+|i\/web)\/status\/(\d+)/;
  function xStatusUrl(href) {
    try {
      const u = new URL(href, location.href);
      const m = u.pathname.match(X_STATUS_RE);
      return m ? "https://x.com/" + m[1] + "/status/" + m[2] : null;
    } catch (e) {
      return null;
    }
  }
  function xPostUrl(el) {
    const a = el.closest('a[href*="/status/"]');
    if (a && xStatusUrl(a.href)) return xStatusUrl(a.href);
    for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
      const links = [...n.querySelectorAll('a[href*="/status/"]')];
      const best = links.find((l) => l.querySelector("time")) || links[0];
      const url = best && xStatusUrl(best.href);
      if (url) return url;
      if (n.tagName === "ARTICLE") break;
    }
    return xStatusUrl(location.href); // 게시물 단독 페이지
  }
  function xVideoBox(node) {
    const v = node.closest('[data-testid="videoPlayer"], [data-testid="videoComponent"], [role="group"]');
    return v && v.querySelector("video") ? v : null;
  }

  function findTarget(node) {
    if (!(node instanceof Element)) return null;
    if (IS_X) {
      const v = node.tagName === "VIDEO" ? node.parentElement : xVideoBox(node);
      const url = v && xPostUrl(v);
      return url ? { el: v, url } : null;
    }
    const a = node.closest(THUMB_SEL);
    if (isThumb(a)) return { el: a, url: a.href };
    const p = node.closest(".html5-video-player");
    if (p && vidOf(location.href)) return { el: p, url: location.href };
    return null;
  }

  document.addEventListener("mouseover", (e) => {
    if (bar.contains(e.target)) return;
    const t = findTarget(e.target);
    if (t) show(t.el, t.url);
    else if (target && !target.el.contains(e.target)) hide();
  }, true);
  addEventListener("scroll", place, true);
  addEventListener("resize", place);

  bar.addEventListener("click", async (e) => {
    const b = e.target.closest("button");
    if (!b || !target) return;
    e.preventDefault();
    e.stopPropagation();
    const url = cleanUrl(target.url);
    b.disabled = true;
    const r = await api("/download", "POST", { url, mode: b.dataset.m });
    b.disabled = false;
    if (!r.ok) return toast(r.error, false);
    toast(r.data.added ? (b.dataset.m === "channel_of" ? "채널 전체를 대기열에 추가했습니다" : "대기열에 추가했습니다")
                       : "이미 대기열에 있습니다");
  }, true);
  // 버튼 클릭이 아래 링크로 전달되어 페이지가 이동하지 않게
  ["mousedown", "mouseup", "pointerdown", "pointerup"].forEach((t) =>
    bar.addEventListener(t, (e) => e.stopPropagation(), true));

  // ---- X: 영상 오른쪽 클릭 메뉴(동영상 주소 복사 / 현재 재생 위치 링크 복사 / 동영상 게시하기) 맨 위에 '다운로드' 추가
  let xCtx = null; // {url, at}
  if (IS_X) {
    document.addEventListener("contextmenu", (e) => {
      const t = findTarget(e.target);
      xCtx = t ? { url: t.url, at: Date.now() } : null;
    }, true);
  }

  function svgIcon() {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("width", "1em");
    svg.setAttribute("height", "1em");
    svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS(NS, "path");
    p.setAttribute("d", "M13 3v10.59l3.8-3.8 1.4 1.42L12 17.4l-6.2-6.2 1.4-1.42 3.8 3.8V3zM4 19h16v2H4z");
    svg.append(p);
    return svg;
  }

  function closeMenu(menu) {
    const esc = { key: "Escape", code: "Escape", keyCode: 27, bubbles: true, cancelable: true };
    menu.dispatchEvent(new KeyboardEvent("keydown", esc));
    document.dispatchEvent(new KeyboardEvent("keydown", esc));
  }

  function injectXMenu() {
    if (!xCtx || Date.now() - xCtx.at > 3000) return;
    for (const menu of document.querySelectorAll('[role="menu"]')) {
      if (menu.querySelector(".ytdl-xmenu")) continue;
      // 영상 메뉴인지: '현재 재생 위치 링크 복사'(시계 아이콘) 또는 '동영상 주소 복사' 항목이 있어야 함
      const items = [...menu.querySelectorAll('[role="menuitem"]')];
      const isVideoMenu = menu.querySelector('[data-icon="icon-clock"]') ||
        items.some((i) => /video address|동영상 주소/i.test(i.textContent));
      if (!items.length || !isVideoMenu) continue;

      const url = xCtx.url;
      const first = items[0];
      const wrap = first.parentElement !== menu && first.parentElement.children.length === 1 ? first.parentElement : first;
      const node = wrap.cloneNode(true);
      const item = node.matches('[role="menuitem"]') ? node : node.querySelector('[role="menuitem"]');
      node.querySelectorAll("[id]").forEach((e) => e.removeAttribute("id"));
      node.removeAttribute("id");
      item.removeAttribute("data-highlighted");
      item.classList.add("ytdl-xmenu");
      const icon = item.querySelector("svg");
      if (icon) icon.replaceWith(svgIcon());
      const text = [...item.querySelectorAll("div, span")].reverse().find((e) => !e.children.length && e.textContent.trim());
      const label = /^ko/i.test(document.documentElement.lang) ? "동영상 다운로드" : "Download video";
      if (text) text.textContent = label;
      else item.textContent = label;
      item.title = url;

      ["pointerdown", "mousedown", "pointerup", "mouseup"].forEach((t) =>
        item.addEventListener(t, (e) => e.stopPropagation()));
      item.addEventListener("click", async (e) => {
        e.preventDefault();
        e.stopPropagation();
        closeMenu(menu);
        const r = await api("/download", "POST", { url, mode: "auto" });
        if (!r.ok) return toast(r.error, false);
        toast(r.data.added ? "대기열에 추가했습니다" : "이미 대기열에 있습니다");
      });
      wrap.parentElement.insertBefore(node, wrap);
    }
  }

  // ---- 이미 받은 영상 표시
  const doneIds = new Set();
  const checkedAt = new Map(); // 받지 않은 것으로 확인한 ID -> 시각
  let serverOff = false;

  async function scan() {
    if (IS_X || document.hidden) return;
    const byId = new Map();
    for (const a of document.querySelectorAll(THUMB_SEL)) {
      const id = vidOf(a.href);
      if (!id) continue;
      if (!byId.has(id)) byId.set(id, []);
      byId.get(id).push(a);
    }
    const cur = vidOf(location.href);
    const now = Date.now();
    const ask = [...byId.keys(), ...(cur ? [cur] : [])].filter(
      (id) => !doneIds.has(id) && now - (checkedAt.get(id) || 0) > 15000);
    if (ask.length && !serverOff) {
      const r = await api("/check", "POST", { ids: [...new Set(ask)].slice(0, 500) });
      if (r.ok) {
        r.data.done.forEach((id) => doneIds.add(id));
        ask.forEach((id) => doneIds.has(id) || checkedAt.set(id, now));
      } else {
        serverOff = true; // 다운로더를 못 부르면(미등록 등) 잠시 쉰다
        setTimeout(() => (serverOff = false), 30000);
      }
    }
    for (const [id, list] of byId) {
      const done = doneIds.has(id);
      for (const a of list) {
        if (done && !a.classList.contains("ytdl-done") && isThumb(a)) {
          if (getComputedStyle(a).position === "static") a.style.position = "relative";
          a.classList.add("ytdl-done");
        }
      }
    }
    if (target) bar.classList.toggle("done", doneIds.has(vidOf(target.url)));
  }

  let scanTimer;
  new MutationObserver(() => {
    if (xCtx) injectXMenu();
    clearTimeout(scanTimer);
    scanTimer = setTimeout(scan, 800);
  }).observe(document.documentElement, { childList: true, subtree: true });
  setInterval(scan, 15000);
  scan();
})();
