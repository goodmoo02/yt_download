const $ = (id) => document.getElementById(id);

function api(path, method, body) {
  return new Promise((res) => chrome.runtime.sendMessage({ type: "api", path, method, body }, (r) =>
    res(r || { ok: false, error: "확장 프로그램 오류" })));
}
function msg(t) { $("msg").textContent = t || ""; }
function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  Object.assign(e, props);
  for (const k of kids) e.append(k);
  return e;
}
async function call(path, body) {
  const r = await api(path, body === undefined ? "GET" : "POST", body);
  if (!r.ok) { msg(r.error); return null; }
  msg("");
  return r.data;
}

// ---- 탭
document.querySelectorAll("nav button").forEach((b) => b.onclick = () => {
  document.querySelectorAll("nav button").forEach((x) => x.classList.toggle("on", x === b));
  document.querySelectorAll("section").forEach((s) => s.classList.toggle("on", s.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "ch") loadChannels();
});

// ================================================================ DB 보기/수정
const EDITABLE = { video_id: "영상 ID", title: "제목", channel: "채널", filepath: "파일 경로" };
const SHOW = ["video_id", "title", "channel", "filepath", "added_at"];
const HEAD = { video_id: "영상 ID", title: "제목", channel: "채널", filepath: "파일 경로", added_at: "추가 시각" };
let dbRows = [], dbCols = [], selected = new Set();
let sortCol = null, sortDesc = false; // 열 제목 클릭 = 정렬 (다시 클릭 = 반대로), 기본은 최근 추가순

function sortedRows() {
  if (!sortCol) return dbRows;
  const i = dbCols.indexOf(sortCol);
  const empty = (v) => v === null || v === undefined || v === "";
  const filled = dbRows.filter((r) => !empty(r[i]));
  filled.sort((a, b) => String(a[i]).localeCompare(String(b[i]), "ko", { numeric: true, sensitivity: "base" }) * (sortDesc ? -1 : 1));
  return filled.concat(dbRows.filter((r) => empty(r[i]))); // 빈 값은 항상 맨 아래
}

async function loadDb() {
  const d = await call("/db/rows?q=" + encodeURIComponent($("q").value.trim()));
  if (!d) return;
  dbCols = d.columns;
  dbRows = d.rows;
  selected = new Set([...selected].filter((id) => dbRows.some((r) => r[0] === id)));
  $("count").textContent = d.total + "개" + (d.total > dbRows.length ? " (앞 " + dbRows.length + "개만 표시)" : "");
  renderDb();
}

function renderDb() {
  const t = $("dbt");
  t.replaceChildren();
  const all = el("input", { type: "checkbox", checked: dbRows.length && selected.size === dbRows.length });
  all.onchange = () => { selected = all.checked ? new Set(dbRows.map((r) => r[0])) : new Set(); renderDb(); };
  t.append(el("tr", {}, el("th", {}, all), ...SHOW.map((c) => {
    const th = el("th", { className: "sortable", title: "클릭하면 정렬",
      textContent: HEAD[c] + (sortCol === c ? (sortDesc ? " ▼" : " ▲") : "") });
    th.onclick = () => {
      sortDesc = sortCol === c ? !sortDesc : false;
      sortCol = c;
      renderDb();
    };
    return th;
  })));
  for (const r of sortedRows()) {
    const id = r[0];
    const cb = el("input", { type: "checkbox", checked: selected.has(id) });
    cb.onchange = () => { cb.checked ? selected.add(id) : selected.delete(id); tr.classList.toggle("sel", cb.checked); };
    const tr = el("tr", { className: selected.has(id) ? "sel" : "" }, el("td", {}, cb));
    for (const c of SHOW) {
      const v = r[dbCols.indexOf(c)] ?? "";
      const td = el("td", { textContent: v, className: (c === "video_id" || c === "added_at" ? "mono" : c === "filepath" ? "path" : "") + (EDITABLE[c] ? " edit" : "") });
      if (c === "filepath") td.title = v;
      if (EDITABLE[c]) td.ondblclick = () => editCell(td, id, c, String(v));
      tr.append(td);
    }
    t.append(tr);
  }
}

function editCell(td, id, column, old) {
  const inp = el("input", { className: "cell", value: old });
  td.replaceChildren(inp);
  inp.focus();
  inp.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const v = inp.value.trim();
    if (save && v !== old) {
      if (await call("/db/update", { id, column, value: v })) {
        if (column === "video_id" && selected.delete(id)) selected.add(v);
      }
      loadDb();
    } else td.textContent = old;
  };
  inp.onkeydown = (e) => { if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); };
  inp.onblur = () => finish(true);
}

$("search").onclick = loadDb;
$("q").onkeydown = (e) => e.key === "Enter" && loadDb();
$("del").onclick = async () => {
  if (!selected.size) return msg("삭제할 기록을 선택하세요.");
  if (!confirm(selected.size + "개 기록을 삭제할까요?\n(영상 파일은 지우지 않고, 다음에 다시 받을 수 있게 됩니다)")) return;
  if (await call("/db/delete", { ids: [...selected] })) { selected.clear(); loadDb(); }
};
$("addid").onclick = async () => {
  const text = prompt("다운로드하지 않을 영상 ID(11자리) 또는 영상 주소:");
  if (text && text.trim() && await call("/db/add", { text: text.trim() })) loadDb();
};
$("clean").onclick = async () => {
  $("clean").disabled = true;
  const d = await call("/db/clean", { delete: false });
  $("clean").disabled = false;
  if (!d) return;
  if (!d.missing.length) { alert("경로를 고친 기록 " + d.fixed + "개, 파일이 없는 기록은 없습니다."); return loadDb(); }
  if (confirm("경로를 고친 기록 " + d.fixed + "개\n파일을 끝내 못 찾은 기록 " + d.missing.length + "개: " +
              d.missing.slice(0, 10).join(", ") + (d.missing.length > 10 ? " …" : "") +
              "\n\n이 기록들을 삭제할까요? (삭제하면 그 영상은 다음에 다시 받게 됩니다)")) {
    await call("/db/clean", { delete: true });
  }
  loadDb();
};
$("reveal").onclick = async () => {
  const id = [...selected][0] || "";
  const d = await call("/db/reveal", { id });
  if (d && d.missing_file) msg("파일이 없어 폴더를 열었습니다: " + d.opened);
};

// ================================================================ 기존 파일 매칭
let mRows = [];
const mEdit = new Map(); // index -> {checked, video_id}  (사용자가 바꾼 값)
let mPolling = null, mRendered = false;

function mState(r) {
  return Object.assign({ checked: r.checked, video_id: r.video_id }, mEdit.get(r.index) || {});
}

function renderMatch() {
  const t = $("mt");
  t.replaceChildren();
  t.append(el("tr", {}, ...["✔", "상태", "폴더 / 채널", "파일", "길이", "영상 ID (후보 선택)", "유튜브 제목", "비고"]
    .map((h) => el("th", { textContent: h }))));
  for (const r of mRows) {
    const s = mState(r);
    const cb = el("input", { type: "checkbox", checked: s.checked, disabled: !s.video_id });
    cb.onchange = () => { mEdit.set(r.index, Object.assign(mState(r), { checked: cb.checked })); updateCount(); };
    let idCell;
    if (r.candidates.length) {
      const sel = el("select");
      const ids = r.candidates.map((c) => c.id);
      if (r.video_id && !ids.includes(r.video_id)) sel.add(new Option(r.video_id, r.video_id));
      for (const c of r.candidates) {
        sel.add(new Option(c.id + " | " + (c.duration ?? "?") + "초" + (c.score != null ? " | 거리 " + c.score : "") +
                           " | " + c.title, c.id));
      }
      sel.add(new Option("(매칭 안 함)", ""));
      sel.value = s.video_id || "";
      sel.onchange = () => {
        mEdit.set(r.index, { video_id: sel.value || null, checked: !!sel.value });
        renderMatch();
      };
      idCell = el("td", {}, sel);
    } else {
      idCell = el("td", { className: "mono", textContent: s.video_id || "" });
    }
    const cand = r.candidates.find((c) => c.id === s.video_id);
    const title = s.video_id === r.video_id ? r.title : (cand ? cand.title : "");
    const folder = r.folder + (r.channel && r.status !== "none" ? " / " + r.channel : "");
    t.append(el("tr", { className: "st-" + r.status },
      el("td", {}, cb), el("td", { className: "nw", textContent: r.status_text }), el("td", { textContent: folder }),
      el("td", { textContent: r.name, title: r.path }), el("td", { className: "mono", textContent: r.duration ? r.duration.toFixed(1) : "" }),
      idCell, el("td", { className: "title", textContent: title }), el("td", { className: "note", textContent: r.note })));
  }
  updateCount();
}

function updateCount() {
  const n = mRows.filter((r) => { const s = mState(r); return s.checked && s.video_id; }).length;
  const ok = mRows.filter((r) => ["id", "name", "frame"].includes(r.status)).length;
  $("mreg").textContent = "선택 항목 DB 등록 (" + n + ")";
  if (mRows.length) $("mprog").textContent = "파일 " + mRows.length + "개 | 확정 " + ok + " | 선택됨 " + n;
}

async function pollMatch() {
  const d = await call("/match/status", {});
  if (!d) return;
  $("mstart").disabled = $("mall").disabled = d.running;
  if (d.folder && !$("mfolder").value) $("mfolder").value = d.folder;
  if (d.running) {
    $("mprog").textContent = d.progress;
    mRendered = false;
    return;
  }
  clearInterval(mPolling);
  mPolling = null;
  if (d.error) $("mprog").textContent = "실패: " + d.error;
  if (!mRendered) {
    mRows = d.rows;
    mRendered = true;
    renderMatch();
    const sk = $("skipped");
    sk.hidden = !d.skipped.length;
    if (d.skipped.length) {
      sk.querySelector("summary").textContent = "채널을 못 찾아 비교에서 빠진 폴더 " + d.skipped.length + "개";
      sk.querySelector("div").replaceChildren(...d.skipped.map(([f, why]) => el("div", { textContent: "- " + f + ": " + why })));
    }
  }
}

function watchMatch() {
  if (!mPolling) mPolling = setInterval(pollMatch, 1500);
  pollMatch();
}

async function startMatch(all) {
  const channel = $("mch").value.trim(), folder = $("mfolder").value.trim();
  if (!all && !channel && !folder) return msg("채널을 넣으세요. (파일명 [ID]만 확인하려면 채널을 비우고 폴더를 넣으세요)");
  if (all && !confirm("하위 폴더 이름마다 '@폴더명' 채널을 찾은 뒤, 저장 폴더 안의 모든 파일을 그 채널들의 모든 영상과 비교합니다.\n" +
                      "(이미 등록된 영상과 같은 파일은 '중복 파일'로 표시)\n\n파일이 많으면 오래 걸릴 수 있습니다. 시작할까요?")) return;
  mEdit.clear();
  mRows = [];
  renderMatch();
  $("skipped").hidden = true;
  if (await call("/match/start", { channel, folder, all })) watchMatch();
}
$("mstart").onclick = () => startMatch(false);
$("mall").onclick = () => startMatch(true);
$("mstop").onclick = () => call("/match/stop", {});
$("pick").onclick = async () => {
  msg("폴더 선택 창이 열렸습니다 (브라우저 뒤에 있을 수 있음).");
  const d = await call("/pick-folder", { initial: $("mfolder").value.trim() });
  if (d && d.folder) $("mfolder").value = d.folder;
};
$("mreg").onclick = async () => {
  const items = mRows.map((r) => ({ index: r.index, ...mState(r) })).filter((s) => s.checked && s.video_id)
    .map((s) => ({ index: s.index, video_id: s.video_id }));
  if (!items.length) return msg("등록할 항목을 선택하세요.");
  if (!confirm(items.length + "개 파일을 DB에 등록할까요?\n(파일 해시 계산 때문에 시간이 걸릴 수 있습니다)")) return;
  $("mreg").disabled = true;
  const d = await call("/match/register", { items });
  $("mreg").disabled = false;
  if (!d) return;
  alert(d.registered + "개 등록 완료");
  mEdit.clear();
  mRendered = false;
  pollMatch();
};

// ================================================================ DB 등록 채널
async function loadChannels() {
  loadChannelOpts();
  const d = await call("/db/channels", {});
  if (!d) return;
  const t = $("cht");
  t.replaceChildren(el("tr", {}, ...["채널", "영상 수", ""].map((h) => el("th", { textContent: h }))));
  for (const [name, n] of d.channels) {
    const b = el("button", { className: "b p", textContent: "⬇ 채널 전체 받기" });
    b.onclick = async () => {
      const opts = { shorts: $("chShorts").checked, age_only: $("chAge").checked };
      const r = await call("/download", { url: name, mode: "db_channel", opts });
      if (r) msg(r.added ? "" : "이미 대기열에 있습니다.");
    };
    t.append(el("tr", {}, el("td", { textContent: name }), el("td", { className: "mono", textContent: n }), el("td", {}, b)));
  }
  if (!d.channels.length) t.append(el("tr", {}, el("td", { textContent: "등록된 채널이 없습니다.", colSpan: 3 })));
}
$("chload").onclick = loadChannels;

// 옵션 기본값은 저장된 설정(팝업 옵션과 같은 값). 여기서 바꾼 것은 이 화면에서 받을 때만 쓰인다
let chOptsLoaded = false;
async function loadChannelOpts() {
  if (chOptsLoaded) return;
  const s = await call("/settings", {});
  if (!s) return;
  chOptsLoaded = true;
  $("chShorts").checked = !!s.shorts;
  $("chAge").checked = !!s.age_only;
  $("chAgeHint").hidden = !(s.age_only && s.cookie_mode === "none");
  $("chAge").onchange = () => ($("chAgeHint").hidden = !($("chAge").checked && s.cookie_mode === "none"));
}

// ================================================================ 로그 / 연결 상태
let since = 0;
async function pollStatus() {
  const r = await api("/status?since=" + since);
  const c = $("conn");
  if (!r.ok) { c.textContent = "연결 안 됨"; c.className = "off"; msg(r.error); return; }
  c.textContent = "연결됨 · yt-dlp " + (r.data.version || "?") + " · " + r.data.out_root;
  c.className = "on";
  const log = $("log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 5;
  for (const l of r.data.logs) log.append(l.t + " " + l.m + "\n");
  while (log.childNodes.length > 400) log.removeChild(log.firstChild);
  if (atBottom) log.scrollTop = log.scrollHeight;
  since = r.data.seq;
}

(async () => {
  await pollStatus();
  setInterval(pollStatus, 1500);
  loadDb();
  watchMatch(); // 이전에 돌려 둔 매칭 결과가 있으면 보여준다
})();
