"use strict";
// Local Transcript のブラウザ画面。処理はこの PC の Python（sound-dairy web）が行い、ここは表示と操作だけ。

// --- 接続 -------------------------------------------------------------------------
const hashToken = new URLSearchParams(location.hash.slice(1)).get("token");
if (hashToken) {
  sessionStorage.setItem("lt-token", hashToken);
  history.replaceState(null, "", location.pathname); // 合言葉をアドレス欄に残さない
}
const TOKEN = sessionStorage.getItem("lt-token") || "";

async function api(cmd, args = {}) {
  const r = await fetch("/api/cmd", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Token": TOKEN },
    body: JSON.stringify({ cmd, ...args }),
  });
  const j = await r.json().catch(() => ({ ok: false, error: `通信に失敗しました（${r.status}）` }));
  if (!j.ok) throw new Error(j.error || "失敗しました");
  return j.result;
}

function upload(file, onProgress) {
  return new Promise((resolve, reject) => {
    const x = new XMLHttpRequest();
    // 更新日時も送る（受け取ったファイルに付け直し、録音日時の推定に使う）
    x.open("POST", "/api/upload?name=" + encodeURIComponent(file.name) + (file.lastModified ? "&mtime=" + file.lastModified : ""));
    x.setRequestHeader("X-Token", TOKEN);
    x.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    x.onload = () => {
      let j;
      try { j = JSON.parse(x.responseText); } catch { j = { ok: false, error: `受け取りに失敗しました（${x.status}）` }; }
      j.ok ? resolve(j.result) : reject(new Error(j.error));
    };
    x.onerror = () => reject(new Error("ファイルを送れませんでした"));
    x.send(file);
  });
}

// --- 小道具 -----------------------------------------------------------------------
const $ = (id) => document.getElementById(id);
function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) e.append(c instanceof Node ? c : String(c));
  return e;
}
function hms(sec) {
  sec = Math.max(0, Math.floor(sec || 0));
  const p = (n) => String(n).padStart(2, "0");
  return `${p(Math.floor(sec / 3600))}:${p(Math.floor(sec / 60) % 60)}:${p(sec % 60)}`;
}
let toastTimer;
function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (t.hidden = true), 4000);
}
function showMsg(id, text, info = false) {
  const m = $(id);
  m.textContent = text || "";
  m.classList.toggle("info", info);
  m.hidden = !text;
}
async function guarded(fn, msgId) {
  try {
    if (msgId) showMsg(msgId, "");
    return await fn();
  } catch (e) {
    if (msgId) showMsg(msgId, e.message); else toast(e.message);
  }
}

// --- 発話の一覧 -------------------------------------------------------------------
class Transcript {
  constructor(box) {
    this.box = box;
    this.rows = new Map();
    this.live = box.id === "live-transcript";
    this.follow = true;
    box.addEventListener("scroll", () => {
      if (!box.clientHeight) return;
      this.follow = box.scrollHeight - box.scrollTop - box.clientHeight < 36;
      if (this.live) $("caption-latest").hidden = this.follow;
    });
  }
  clear() {
    this.box.replaceChildren();
    this.rows.clear();
    this.follow = true;
    if (this.live) $("caption-latest").hidden = true;
  }
  scroll() {
    if (!this.follow || this.frame) return;
    this.frame = requestAnimationFrame(() => {
      if (this.follow) this.box.scrollTop = this.box.scrollHeight;
      this.frame = null;
    });
  }
  _row(ev) {
    let r = this.rows.get(ev.utterance_id);
    if (!r) {
      const text = el("div", { class: "text" });
      const tr = el("div", { class: "tr" });
      const meta = this.live ? el("span", { class: "caption-meta" }) : null;
      const node = el("div", { class: "utt interim" },
        el("div", { class: "time" }, ev.time || ""),
        el("div", { class: `src ${ev.source || ""}${ev.speaker ? " spk spk-" + ((ev.speaker - 1) % 6) : ""}` },
           ev.source_label || ""), meta, text, tr);
      r = { node, text, tr, meta, final: false, revision: -1 };
      this.rows.set(ev.utterance_id, r);
      // 同時入力では先に認識が終わった順と発話開始順が異なる。
      if (this.live) {
        node.dataset.start = ev.t_start;
        node.dataset.source = ev.source;
      }
      let next = null;
      if (this.live) {
        let last = this.box.lastElementChild;
        while (last && (+last.dataset.start > ev.t_start ||
            (+last.dataset.start === ev.t_start && last.dataset.source > ev.source))) {
          next = last;
          last = last.previousElementSibling;
        }
      }
      this.box.insertBefore(node, next);
    }
    return r;
  }
  _set(ev, final) {
    const r = this._row(ev);
    if (r.final || (!final && ev.revision < r.revision)) return;
    r.final = final;
    r.revision = ev.revision;
    r.node.classList.toggle("interim", !final);
    r.node.classList.toggle("translated", ev.translation_status === "ok");
    r.text.lang = ev.language || "ja";
    r.tr.lang = ev.language === "ja" ? "en" : "ja";
    r.text.replaceChildren(ev.text);
    if (ev.language_uncertain) r.text.append(el("span", { class: "flag" }, "言語要確認"));
    r.tr.textContent = ev.translation || "";
    if (r.meta) r.meta.textContent = r.text.lang.toUpperCase() + (final ? "" : " · 認識中");
    this.scroll();
  }
  interim(ev) { this._set(ev, false); }
  final(ev) { this._set(ev, true); }
  discard(ev) {
    const r = this.rows.get(ev.utterance_id);
    if (r && !r.final) { r.node.remove(); this.rows.delete(ev.utterance_id); }
  }
  translation(ev) {
    const r = this.rows.get(ev.utterance_id);
    if (!r || (ev.provisional && (r.final || ev.revision < r.revision))) return;
    r.translationFailed = false;
    r.tr.textContent = ev.text + (ev.provisional ? "（暫定）" : "");
    r.node.classList.toggle("translated", !!ev.text);
    this.scroll();
  }
  translationFailed(ev) {
    const r = this.rows.get(ev.utterance_id);
    if (!r) return;
    r.translationFailed = true;
    r.node.classList.remove("translated");
    r.tr.textContent = "翻訳に失敗しました（" + (ev.status || "再試行") + "）";
    this.scroll();
  }
}

// --- 状態 -------------------------------------------------------------------------
const state = {
  info: null, directions: {}, liveRecord: null, liveState: "stopped", liveMode: "both", muted: { mic: false, pc: false },
  fileRecord: null, historySelected: null, settings: null,
};
const liveT = new Transcript($("live-transcript"));
const fileT = new Transcript($("file-transcript"));
for (const key of ["view", "size"]) {
  const select = $("caption-" + key);
  const saved = localStorage.getItem("caption-" + key);
  if ([...select.options].some(o => o.value === saved)) select.value = saved;
  liveT.box.dataset[key] = select.value;
  select.addEventListener("change", () => {
    liveT.box.dataset[key] = select.value;
    localStorage.setItem("caption-" + key, select.value);
    liveT.scroll();
  });
}
$("caption-latest").onclick = () => { liveT.follow = true; liveT.scroll(); };
function focusCaptions(on) {
  document.body.classList.toggle("focus", on);
  $("caption-focus").setAttribute("aria-pressed", String(on));
  $("caption-focus").textContent = on ? "通常表示" : "字幕を拡大";
  liveT.scroll();
}
$("caption-focus").onclick = () => focusCaptions(!document.body.classList.contains("focus"));
document.addEventListener("keydown", e => {
  if (e.key === "Escape" && document.body.classList.contains("focus")) focusCaptions(false);
});
new ResizeObserver(() => liveT.scroll()).observe(liveT.box);

function transcriptFor(ev) {
  if (ev.record_id && ev.record_id === state.liveRecord) return liveT;
  if (ev.record_id && ev.record_id === state.fileRecord) return fileT;
  return null;
}

// --- タブ -------------------------------------------------------------------------
const tabLoaders = {};
document.querySelectorAll("#tabs button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#tabs button").forEach((x) => x.classList.toggle("active", x === b));
    document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + b.dataset.tab));
    tabLoaders[b.dataset.tab]?.();
  }));
function showTab(name) { document.querySelector(`#tabs button[data-tab="${name}"]`).click(); }

// --- ライブ -----------------------------------------------------------------------
function fillDirections(select, value) {
  select.replaceChildren(...state.info.directions.map((d) => el("option", { value: d.value }, d.label)));
  if (value) select.value = value;
}
function applyLiveMode() {
  const mode = $("live-mode").value;
  document.querySelectorAll(".inputs [data-source]").forEach((n) => {
    n.hidden = !(mode === "both" || mode === n.dataset.source);
  });
}
$("live-mode").addEventListener("change", applyLiveMode);

const speaking = new Set();
function setLiveUi(s) {
  state.liveState = s;
  $("tab-live").dataset.state = s;
  const running = s === "listening" || s === "paused";
  const busy = s === "starting" || s === "stopping";
  $("live-start").disabled = running || busy;
  $("live-pause").disabled = !running;
  $("live-pause").textContent = s === "paused" ? "再開" : "一時停止";
  $("live-stop").disabled = !running;
  $("live-mode").disabled = running || busy;
  $("live-name").disabled = running || busy;
  $("live-hint").hidden = running || busy;
  $("section-info").hidden = !running;
  const status = { paused: "一時停止", stopped: "停止中", starting: "準備中", stopping: "保存中",
    listening: speaking.size ? "発話中" : "無音待機" };
  $("live-state").textContent = status[s];
  $("caption-prompt").textContent = running || busy ? (s === "listening" ? "音声を待っています" : status[s]) : "音声を文字に起こして翻訳します";
  $("caption-tip").textContent = running || busy ? "発話を認識すると、ここに字幕が表示されます。" : "入力と翻訳方向を選び、記録を開始してください。";
  for (const src of ["mic", "pc"]) {
    $("dir-" + src).disabled = busy;
    $("mute-" + src).disabled = !running;
    $("mute-" + src).textContent = state.muted[src] ? "ミュート解除" : "ミュート";
    $("mute-" + src).setAttribute("aria-pressed", String(state.muted[src]));
    if (s !== "listening" || state.muted[src]) setMeter(src, -100, false);
  }
}
function setMeter(src, db, speech) {
  const m = $("meter-" + src);
  const active = state.liveState === "listening" && !state.muted[src];
  const pct = active ? Math.max(0, Math.min(100, ((db + 60) / 60) * 100)) : 0;
  m.style.width = pct + "%";
  if (speech && active) speaking.add(src); else speaking.delete(src);
  if (state.liveState === "listening") $("live-state").textContent = speaking.size ? "発話中" : "無音待機";
}

$("live-start").addEventListener("click", () => guarded(async () => {
  const mode = $("live-mode").value;
  const directions = {};
  if (mode !== "pc") directions.mic = $("dir-mic").value;
  if (mode !== "mic") directions.pc = $("dir-pc").value;
  setLiveUi("starting");
  state.directions = directions;
  $("live-clock").textContent = "00:00:00";
  $("live-section").textContent = "01";
  $("live-remaining").textContent = "";
  liveT.clear();
  state.muted = { mic: false, pc: false };
  try {
    const r = await api("start_live", { mode, name: $("live-name").value.trim() || null, directions });
    state.liveRecord = r.record_id;
    state.liveMode = mode;
    if (state.liveState !== "paused") setLiveUi("listening");
  } catch (e) {
    setLiveUi("stopped");
    throw e;
  }
}, "live-msg"));

$("live-pause").addEventListener("click", () => guarded(async () => {
  await api(state.liveState === "paused" ? "resume" : "pause");
}, "live-msg"));

$("live-stop").addEventListener("click", () => guarded(async () => {
  setLiveUi("stopping");
  $("live-state").textContent = "停止処理中（残りの音声を保存しています）";
  let r;
  try { r = await api("stop_live"); }
  catch (e) { setLiveUi((await api("app_info")).live); throw e; }
  setLiveUi("stopped");
  $("live-state").textContent = "停止中";
  const msg = $("live-msg");
  msg.replaceChildren(
    `保存しました（確定 ${r.utterances} 件・区間 ${r.sections}` +
      (r.untranslated ? `・翻訳未完了 ${r.untranslated} 件` : "") + "）。 ",
    el("button", { class: "small", onclick: () => api("open_folder", { record_id: r.record_id }).catch((e) => toast(e.message)) }, "フォルダーを開く"));
  msg.classList.add("info");
  msg.hidden = false;
}, "live-msg"));

for (const src of ["mic", "pc"]) {
  $("mute-" + src).addEventListener("click", () => guarded(async () => {
    await api("mute", { source: src, on: !state.muted[src] });
  }, "live-msg"));
  $("dir-" + src).addEventListener("change", () => {
    if (state.liveState === "listening" || state.liveState === "paused") {
      const select = $("dir-" + src);
      const direction = select.value;
      select.disabled = true;
      api("set_direction", { source: src, direction })
        .then(() => { state.directions[src] = direction; toast("次の発話から反映します"); },
          e => { select.value = state.directions[src]; toast(e.message); })
        .finally(() => { select.disabled = false; });
    }
  });
}

// --- ファイル ---------------------------------------------------------------------
function setFileBusy(busy) {
  $("file-add").disabled = false; // 処理中に追加したファイルは待機列に入る
  $("file-cancel").disabled = !busy;
}
// 処理するファイルの一覧（受け取り中 → 待機中 → 処理中 → 完了）
const JOB_LABELS = { uploading: "受け取り中", waiting: "待機中", processing: "処理中", held: "保留中（ライブ記録中）",
                     done: "完了", interrupted: "中断", failed: "失敗", removed: "取り消し" };
const fileJobs = new Map(); // job_id（受け取り中は仮の ID） → { name, status, record_id, detail, row }
function renderJob(id) {
  const j = fileJobs.get(id);
  if (!j) return;
  const actions = [];
  if (j.status === "waiting")
    actions.push(el("button", { class: "small", onclick: () => guarded(() => api("remove_queued", { job_id: id }), "file-msg") }, "取り消し"));
  if (j.status === "processing" || j.status === "held")
    actions.push(el("button", { class: "small danger", onclick: () => guarded(() => api("cancel_file"), "file-msg") }, "キャンセル"));
  if (j.record_id && ["done", "interrupted"].includes(j.status))
    actions.push(el("button", { class: "small", onclick: () => { showTab("history"); guarded(() => showRecord(j.record_id)); } }, "履歴で見る"),
                 el("button", { class: "small", onclick: () => api("open_folder", { record_id: j.record_id }).catch((e) => toast(e.message)) }, "フォルダー"));
  const row = el("li", { class: `job ${j.status}` },
    el("span", { class: "name" }, j.name, j.resume ? el("span", { class: "tag" }, "続きから") : null),
    el("span", { class: "state" }, JOB_LABELS[j.status] + (j.detail ? `　${j.detail}` : "")),
    el("span", { class: "actions" }, ...actions));
  if (j.row) j.row.replaceWith(row); else $("file-queue").append(row);
  j.row = row;
  $("file-queue-panel").hidden = false;
  const active = [...fileJobs.values()].some((x) => ["waiting", "processing", "held", "uploading"].includes(x.status));
  $("file-cancel-all").disabled = !active;
}
function setJob(id, patch) {
  const j = fileJobs.get(id) || { name: patch.name || "", status: "waiting" };
  Object.assign(j, patch);
  fileJobs.set(id, j);
  renderJob(id);
}
function jobByRecord(recordId) {
  for (const [id, j] of fileJobs) if (j.record_id === recordId) return id;
  return null;
}
// 人数の選択肢（auto・off・3・max4 など）→ 処理に渡す値
function speakerCount(v) {
  return { speakers: Number(v) || 0, max_speakers: v.startsWith("max") ? Number(v.slice(3)) : 0 };
}
async function addFiles(files) {
  files = [...files];
  if (!files.length) throw new Error("ファイルを選んでください");
  const single = files.length === 1;
  const baseName = $("file-name").value.trim();
  const sp = $("file-speakers").value;
  const opts = { direction: $("dir-file").value, diarize: sp !== "off", ...speakerCount(sp) };
  $("file-input").value = "";
  $("file-name").value = "";
  // 先に一覧へ並べ、1 つずつ受け取って待機列に入れる（処理は受け取った順）
  const temps = files.map((f, i) => {
    const tmp = `up-${Date.now()}-${i}`;
    setJob(tmp, { name: single && baseName ? baseName : f.name.replace(/\.[^.]+$/, ""), status: "uploading", detail: "" });
    return tmp;
  });
  for (const [i, f] of files.entries()) {
    const tmp = temps[i];
    const name = fileJobs.get(tmp).name;
    try {
      const up = await upload(f, (p) => setJob(tmp, { detail: `${Math.round(p * 100)}%` }));
      const r = await api("add_file", { path: up.path, name, ...opts });
      const j = fileJobs.get(tmp);
      fileJobs.delete(tmp);
      const known = fileJobs.get(r.job_id); // 処理の開始の知らせが先に届いていることがある
      fileJobs.set(r.job_id, { ...j, ...(known || {}), name, status: known ? known.status : (r.queued ? "waiting" : "processing"),
                               detail: known ? known.detail : "", row: j.row });
      if (known && known.row) known.row.remove();
      renderJob(r.job_id);
    } catch (e) {
      setJob(tmp, { status: "failed", detail: e.message });
    }
  }
}
$("file-add").addEventListener("click", () => guarded(() => addFiles($("file-input").files), "file-msg"));
$("file-cancel").addEventListener("click", () => guarded(() => api("cancel_file"), "file-msg"));
$("file-cancel-all").addEventListener("click", () => guarded(async () => {
  if (!confirm("処理中のファイルをキャンセルし、待機中のファイルもすべて取り消します。よろしいですか？")) return;
  await api("cancel_file", { all: true });
}, "file-msg"));
// ドラッグ＆ドロップ
const drop = $("file-drop");
["dragenter", "dragover"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.add("dragging"); }));
["dragleave", "drop"].forEach((t) => drop.addEventListener(t, (e) => { e.preventDefault(); drop.classList.remove("dragging"); }));
drop.addEventListener("drop", (e) => guarded(() => addFiles(e.dataTransfer.files), "file-msg"));
// 画面を開き直したとき、処理中・待機中のファイルを一覧に戻す
async function loadFileQueue() {
  for (const q of await api("file_queue"))
    setJob(q.job_id, { name: q.name, status: q.status, record_id: q.record_id || null, resume: !!q.resume,
                       detail: q.status === "processing" ? `${Math.round(q.percent || 0)}%` : "" });
}

// --- 履歴 -------------------------------------------------------------------------
const STATUS_LABELS = { running: "記録中", paused: "一時停止", processing: "処理中", completed: "完了",
                        interrupted: "中断", incomplete: "未完了" };
let historyTimer;
$("history-q").addEventListener("input", () => { clearTimeout(historyTimer); historyTimer = setTimeout(loadHistory, 300); });
// 録音日時の表示（推定・不明は「≈」を付ける）
const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const hm = (iso) => (iso || "").slice(11, 16);
function recordedText(rc, withSource) {
  if (!rc) return "";
  const s = (rc.start || "").replace("T", " ").slice(0, 16);
  const e = rc.end && rc.end.slice(0, 10) === rc.start.slice(0, 10) ? hm(rc.end) : (rc.end || "").replace("T", " ").slice(0, 16);
  return `${rc.estimated ? "≈ " : ""}${s}${e && e !== hm(rc.start) ? "～" + e : ""}` + (withSource && rc.label ? `（${rc.label}）` : "");
}
async function loadHistory() {
  const list = await api("history", { query: $("history-q").value.trim() || null });
  state.historyList = list;
  $("history-list").replaceChildren(...(list.length ? list.map((r) =>
    el("li", { class: r.id === state.historySelected ? "active" : null, onclick: () => showRecord(r.id) },
      el("div", {}, r.name),
      el("div", { class: "meta" }, `${recordedText(r.recorded) || (r.created_at || "").replace("T", " ")}　${r.kind === "live" ? "ライブ" : "ファイル"}　${STATUS_LABELS[r.status] || r.status}`)))
    : [el("li", { class: "muted" }, "記録はまだありません")]));
  if (state.historyView === "cal") await loadCalendar();
}
tabLoaders.history = () => guarded(loadHistory);

// --- カレンダー（録音した日で表示） ---
state.historyView = localStorage.getItem("historyView") === "cal" ? "cal" : "list";
state.calMonth = null; // Date（その月の 1 日）
function setHistoryView(v, load = true) {
  state.historyView = v;
  localStorage.setItem("historyView", v);
  $("view-list").classList.toggle("active", v === "list");
  $("view-cal").classList.toggle("active", v === "cal");
  $("view-list").setAttribute("aria-pressed", String(v === "list"));
  $("view-cal").setAttribute("aria-pressed", String(v === "cal"));
  $("history-wrap").classList.toggle("cal", v === "cal");
  $("cal-pane").hidden = v !== "cal";
  if (v === "cal" && load) guarded(loadCalendar);
}
setHistoryView(state.historyView, false);
$("view-list").addEventListener("click", () => setHistoryView("list"));
$("view-cal").addEventListener("click", () => setHistoryView("cal"));
// 月表示・週表示（週は日曜はじまり）
state.calMode = localStorage.getItem("calMode") === "week" ? "week" : "month";
state.calWeek = null; // Date（その週の日曜日）
const sundayOf = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate() - d.getDay());
const addDays = (d, n) => new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
function setCalMode(mode) {
  state.calMode = mode;
  localStorage.setItem("calMode", mode);
  for (const [id, m] of [["cal-month", "month"], ["cal-week", "week"]]) {
    $(id).classList.toggle("active", mode === m);
    $(id).setAttribute("aria-pressed", String(mode === m));
  }
  $("cal-today").textContent = mode === "week" ? "今週" : "今月";
  $("cal-grid").hidden = mode !== "month";
  $("cal-weekview").hidden = mode !== "week";
}
setCalMode(state.calMode);
$("cal-month").addEventListener("click", () => {
  if (state.calWeek) { const mid = addDays(state.calWeek, 3); state.calMonth = new Date(mid.getFullYear(), mid.getMonth(), 1); }
  setCalMode("month"); guarded(loadCalendar);
});
$("cal-week").addEventListener("click", () => {
  if (state.calMonth) { // 表示中の月に今日があれば今週、なければその月の最初の記録の週（なければ 1 日の週）
    const now = new Date(), m = state.calMonth;
    const sameMonth = now.getFullYear() === m.getFullYear() && now.getMonth() === m.getMonth();
    const first = state.calItems?.[0]?.recorded?.start;
    state.calWeek = sundayOf(sameMonth ? now : first && first.slice(0, 7) === ymd(m).slice(0, 7) ? new Date(first) : m);
  }
  setCalMode("week"); guarded(loadCalendar);
});
const shiftCal = (n) => {
  if (state.calMode === "week") state.calWeek = addDays(state.calWeek, 7 * n);
  else { const m = state.calMonth; state.calMonth = new Date(m.getFullYear(), m.getMonth() + n, 1); }
  guarded(loadCalendar);
};
$("cal-prev").addEventListener("click", () => shiftCal(-1));
$("cal-next").addEventListener("click", () => shiftCal(1));
$("cal-today").addEventListener("click", () => {
  const n = new Date();
  state.calMonth = new Date(n.getFullYear(), n.getMonth(), 1);
  state.calWeek = sundayOf(n);
  guarded(loadCalendar);
});
function chipClick(r) {
  return () => guarded(async () => {
    await showRecord(r.id);
    $("history-detail").scrollIntoView({ behavior: "smooth", block: "start" });
  });
}
async function loadCalendar() {
  if (!state.calMonth || !state.calWeek) { // 初めては、いちばん新しい記録の月・週（なければ今日）
    const latest = (state.historyList || []).map((r) => r.recorded?.start).filter(Boolean).sort().pop();
    const base = latest ? new Date(latest) : new Date();
    state.calMonth ||= new Date(base.getFullYear(), base.getMonth(), 1);
    state.calWeek ||= sundayOf(base);
  }
  if (state.calMode === "week") return loadWeek();
  const m = state.calMonth;
  const items = await api("calendar", { year: m.getFullYear(), month: m.getMonth() + 1 });
  state.calItems = items;
  $("cal-title").textContent = `${m.getFullYear()}年${m.getMonth() + 1}月`;
  const byDay = new Map();
  for (const r of items) {
    const day = r.recorded.start.slice(0, 10);
    if (!byDay.has(day)) byDay.set(day, []);
    byDay.get(day).push(r);
  }
  const today = ymd(new Date());
  const start = new Date(m.getFullYear(), m.getMonth(), 1 - m.getDay()); // 日曜はじまり
  const cells = ["日", "月", "火", "水", "木", "金", "土"].map((w, i) => el("div", { class: `cal-dow w${i}` }, w));
  for (let i = 0; i < 42; i++) {
    const d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i);
    if (i >= 35 && d.getMonth() !== m.getMonth()) break; // 5 週で収まる月は 6 週目を出さない
    const key = ymd(d);
    const recs = byDay.get(key) || [];
    cells.push(el("div", { class: ["cal-day", `w${d.getDay()}`, d.getMonth() !== m.getMonth() ? "other" : "",
                                   key === today ? "today" : "", recs.length ? "has" : ""].filter(Boolean).join(" ") },
      el("div", { class: "num" }, String(d.getDate()), recs.length > 1 ? el("span", { class: "count" }, `${recs.length}件`) : null),
      ...recs.map((r) => el("button", {
        type: "button",
        class: `chip ${r.kind}${r.recorded.estimated ? " estimated" : ""}${r.id === state.historySelected ? " active" : ""}`,
        title: `${r.name}\n${recordedText(r.recorded, true)}`,
        onclick: chipClick(r),
      }, el("span", { class: "t" }, (r.recorded.estimated ? "≈" : "") + hm(r.recorded.start)), " ", r.name))));
  }
  $("cal-grid").replaceChildren(...cells);
  if (!items.length) $("cal-grid").append(el("p", { class: "muted cal-empty" }, "この月の記録はありません"));
}

// --- 週表示: 時刻の目盛りに、録音していた時間帯を帯で表示 ---
const HOUR_PX = 44;
// 位置は style 属性ではなく CSSOM で指定する（画面の安全設定でインラインの style 属性は使えない）
const styled = (node, css) => { Object.assign(node.style, css); return node; };
const MIN_BLOCK_PX = 22;
async function loadWeek() {
  const w0 = state.calWeek, w1 = addDays(w0, 7);
  const items = await api("calendar", { start: ymd(w0), end: ymd(w1) });
  state.calItems = items;
  const last = addDays(w0, 6);
  $("cal-title").textContent = w0.getFullYear() !== last.getFullYear()
    ? `${w0.getFullYear()}年${w0.getMonth() + 1}月${w0.getDate()}日～${last.getFullYear()}年${last.getMonth() + 1}月${last.getDate()}日`
    : `${w0.getFullYear()}年${w0.getMonth() + 1}月${w0.getDate()}日～${w0.getMonth() !== last.getMonth() ? `${last.getMonth() + 1}月` : ""}${last.getDate()}日`;
  const today = ymd(new Date());
  const DOW = ["日", "月", "火", "水", "木", "金", "土"];
  // 日ごとの帯（日付をまたぐ記録は日ごとに分ける）
  const days = Array.from({ length: 7 }, () => []);
  for (const r of items) {
    const s = new Date(r.recorded.start), e = new Date(r.recorded.end);
    for (let i = 0; i < 7; i++) {
      const d0 = addDays(w0, i), d1 = addDays(w0, i + 1);
      const a = s > d0 ? s : d0, b = e < d1 ? e : d1;
      if (a < d1 && (b > a || (s >= d0 && s < d1))) {
        days[i].push({ r, top: (a - d0) / 60000, mins: Math.max(0, (b - a) / 60000), cont: s < d0 });
      }
    }
  }
  $("week-head").replaceChildren(el("div", {}), ...days.map((_, i) => {
    const d = addDays(w0, i);
    return el("div", { class: `wd w${i}${ymd(d) === today ? " today" : ""}` },
      el("span", { class: "dow" }, DOW[i]), el("span", { class: "date" }, String(d.getDate())));
  }));
  const hours = el("div", { class: "hours" }, ...Array.from({ length: 24 }, (_, h) =>
    styled(el("div", { class: "hour" }, h ? `${h}:00` : ""), { top: `${h * HOUR_PX}px` })));
  const cols = days.map((list, i) => {
    const col = el("div", { class: `day-col w${i}${ymd(addDays(w0, i)) === today ? " today" : ""}` });
    layoutOverlaps(list);
    for (const b of list) {
      const h = Math.max(MIN_BLOCK_PX, b.mins / 60 * HOUR_PX);
      const r = b.r;
      const timeText = (r.recorded.estimated ? "≈" : "") + (b.cont ? "0:00" : hm(r.recorded.start)) +
        (b.mins >= 1 ? `～${hm(r.recorded.end)}` : "");
      col.append(styled(el("button", {
        type: "button",
        class: `block ${r.kind}${r.recorded.estimated ? " estimated" : ""}${r.id === state.historySelected ? " active" : ""}${h < 40 ? " short" : ""}${b.cols > 1 ? " narrow" : ""}`,
        title: `${r.name}\n${recordedText(r.recorded, true)}`,
        onclick: chipClick(r),
      }, el("span", { class: "t" }, timeText), el("span", { class: "n" }, r.name)), {
        top: `${b.top / 60 * HOUR_PX}px`, height: `${h}px`,
        left: `calc(${b.col / b.cols * 100}% + 2px)`, width: `calc(${100 / b.cols}% - 4px)`,
      }));
    }
    if (ymd(addDays(w0, i)) === today) { // いまの時刻の線
      const n = new Date();
      col.append(styled(el("div", { class: "now" }), { top: `${(n.getHours() * 60 + n.getMinutes()) / 60 * HOUR_PX}px` }));
    }
    return col;
  });
  $("week-body").style.height = `${24 * HOUR_PX}px`;
  $("week-body").replaceChildren(hours, ...cols);
  $("week-empty").hidden = items.length > 0;
  // 朝 6 時以降で最初の記録（なければ 8 時）が見えるように。深夜の記録は上へスクロールすると見える
  const daytime = days.flat().map((b) => b.top).filter((t) => t >= 6 * 60);
  const firstTop = Math.min(...daytime, 8 * 60);
  $("week-scroll").scrollTop = Math.max(0, firstTop / 60 * HOUR_PX - HOUR_PX / 2);
}
// 重なる帯を横に並べる（重なりのまとまりごとに列を割り当てる）
function layoutOverlaps(list) {
  list.sort((a, b) => a.top - b.top);
  const endOf = (b) => b.top + Math.max(b.mins, MIN_BLOCK_PX / HOUR_PX * 60);
  let group = [], groupEnd = -1;
  const flush = () => { const n = Math.max(1, ...group.map((b) => b.col + 1)); for (const b of group) b.cols = n; group = []; };
  for (const b of list) {
    if (b.top >= groupEnd && group.length) flush();
    const used = new Set(group.filter((g) => endOf(g) > b.top).map((g) => g.col));
    let c = 0;
    while (used.has(c)) c++;
    b.col = c;
    group.push(b);
    groupEnd = Math.max(groupEnd, endOf(b));
  }
  if (group.length) flush();
}

// --- ファイル名から録音日時を一括で直す（以前の版で処理した記録など） ---
const fmtDt = (iso) => (iso || "").replace("T", " ").slice(0, 19);
$("bulk-redate").addEventListener("click", () => guarded(async () => {
  const rows = await api("recorded_from_names_preview");
  if (!rows.length) { toast("直す記録はありません（ファイル名の日時と同じか、ファイル名に日時がありません）"); return; }
  $("redate-intro").textContent = `${rows.length} 件の記録の録音日時を、元のファイル名の日時に直します。直さない記録はチェックを外してください。`;
  $("redate-rows").replaceChildren(...rows.map((r) => el("tr", {},
    el("td", {}, el("input", { type: "checkbox", checked: true, "data-id": r.id, "aria-label": r.name })),
    el("td", {}, el("div", {}, r.name), el("div", { class: "muted small-text" }, r.file)),
    el("td", { class: "muted" }, r.current.source === "processed" ? `不明（処理: ${fmtDt(r.current.start)}）`
                                                                 : `${fmtDt(r.current.start)}（${r.current.label}）`),
    el("td", {}, fmtDt(r.new)))));
  $("redate-all").checked = true;
  $("redate-dialog").showModal();
}));
$("redate-all").addEventListener("change", () => {
  for (const c of $("redate-rows").querySelectorAll("input[type=checkbox]")) c.checked = $("redate-all").checked;
});
$("redate-cancel").addEventListener("click", () => $("redate-dialog").close());
$("redate-apply").addEventListener("click", () => guarded(async () => {
  const ids = [...$("redate-rows").querySelectorAll("input[type=checkbox]:checked")].map((c) => c.dataset.id);
  if (!ids.length) { toast("直す記録を選んでください"); return; }
  $("redate-apply").disabled = true;
  try {
    const res = await api("recorded_from_names_apply", { ids });
    $("redate-dialog").close();
    toast(`${res.updated.length} 件の録音日時を直しました` + (res.failed.length ? `（${res.failed.length} 件は直せませんでした）` : ""));
    if (state.historySelected && res.updated.includes(state.historySelected)) await showRecord(state.historySelected);
    else await loadHistory();
  } finally {
    $("redate-apply").disabled = false;
  }
}));

// 録音日時（ファイルの記録は直せる）
function recordedLine(d) {
  const rc = d.recorded;
  if (!rc) return null;
  const line = el("div", { class: "recorded" });
  const show = () => {
    const text = rc.source === "processed" ? `録音日時: 不明（処理した日時 ${recordedText({ ...rc, estimated: false })} で表示）`
                                            : `録音: ${recordedText(rc)}　`;
    line.replaceChildren(el("span", {}, text),
      rc.source !== "processed" ? el("span", { class: "muted" }, `${rc.label}${rc.estimated && !rc.label.includes("推定") ? "（推定）" : ""}`) : null,
      d.kind === "file" ? el("button", { class: "small", onclick: edit }, "日時を直す") : null);
  };
  const edit = () => {
    const input = el("input", { type: "datetime-local", step: "1", value: rc.source === "processed" ? "" : rc.start });
    const save = async (value) => guarded(async () => {
      await api("set_recorded_at", { record_id: d.id, start: value });
      toast(value ? "録音日時を保存し、ファイルを出力し直しました" : "録音日時を「不明」にしました");
      showRecord(d.id);
    });
    line.replaceChildren(el("span", {}, "録音の開始: "), input,
      el("button", { class: "small primary", onclick: () => input.value ? save(input.value) : toast("日時を入力してください") }, "保存"),
      el("button", { class: "small", onclick: () => guarded(async () => {
        await api("recorded_from_name", { record_id: d.id });
        toast("ファイル名から録音日時を決め直し、ファイルを出力し直しました");
        showRecord(d.id);
      }) }, "ファイル名から"),
      el("button", { class: "small", onclick: () => save(null) }, "不明にする"),
      el("button", { class: "small", onclick: show }, "やめる"));
    input.focus();
  };
  show();
  return line;
}

function renderSummary(sec) {
  const box = el("div", { class: "summary" });
  const st = sec.summary_status;
  if (st === "done" && sec.summary) {
    for (const [key, items] of Object.entries(sec.summary)) {
      if (!Array.isArray(items) || !items.length) continue;
      box.append(el("h4", {}, key), el("ul", {}, items.map((it) =>
        el("li", {}, typeof it === "string" ? it : it.text, it.times?.length ? el("span", { class: "muted" }, `（${it.times.join("、")}）`) : null))));
    }
    if (!box.childNodes.length) box.append("要約: 該当する内容はありません");
  } else {
    const label = { pending: "要約待ち", running: "要約を作成中", failed: "要約に失敗しました", none: "要約なし（発話なし）" }[st] || st;
    box.append(label, sec.summary_error ? el("div", { class: "muted" }, sec.summary_error) : null);
  }
  return box;
}

// 話者分離の「話者1」などに名前を付ける
function speakerEditor(d) {
  if (!d.speakers || !d.speakers.length) return el("div", {}, regroupLine(d));
  const inputs = d.speakers.map((n) => el("input", { value: (d.speaker_names || {})[String(n)] || "",
                                                    placeholder: `話者${n}`, maxlength: "40", "data-speaker": String(n) }));
  const save = el("button", { class: "small", onclick: () => guarded(async () => {
    const names = {};
    for (const i of inputs) names[i.dataset.speaker] = i.value.trim();
    await api("rename_speakers", { record_id: d.id, names });
    toast("話者の名前を保存し、ファイルを出力し直しました");
    showRecord(d.id);
  }) }, "名前を保存");
  return el("div", { class: "speakers panel" },
    el("div", { class: "muted" }, `話者（${d.speakers.length} 人を検出）: 名前を付けると本文とファイルに反映します`),
    el("div", { class: "speaker-inputs" }, ...d.speakers.map((n, i) => el("label", {}, `話者${n}`, inputs[i])), save),
    myVoiceLine(d),
    regroupLine(d));
}

// 話者の声を「自分」として登録する（次の録音から自動で名前が付く）
function myVoiceLine(d) {
  if (d.kind !== "file" || !["completed", "interrupted", "incomplete"].includes(d.status)) return null;
  const known = d.speakers.filter((n) => (d.voices || {})[String(n)]);
  const auto = d.me && d.me.auto ? el("div", { class: "muted", id: "me-auto" },
    `話者${d.me.speaker} は、登録した声から自動で判定しました。違っていれば名前を直して「名前を保存」を押してください。`) : null;
  if (!known.length)
    return el("div", { class: "my-voice muted" }, "自分の声を登録するには、先に「話者を分け直す」を押してください。");
  const select = el("select", { id: "me-speaker", "aria-label": "自分の話者" },
    known.map((n) => el("option", { value: String(n) }, `話者${n}` + ((d.speaker_names || {})[String(n)] ? `（${d.speaker_names[String(n)]}）` : ""))));
  if (d.me && d.me.speaker && known.includes(d.me.speaker)) select.value = String(d.me.speaker);
  const add = el("button", { class: "small", id: "me-add", onclick: () => guarded(async () => {
    const r = await api("my_voice_add", { record_id: d.id, speaker: Number(select.value) });
    if (r.unlike) alert("登録しましたが、これまでに登録した声とあまり似ていません。別の人を選んでいないか確かめてください。\n\n間違えたときは「設定」の「自分の声」から消せます。");
    else toast(`自分の声を登録しました。次の録音から「${r.name}」と自動で表示します`);
    showRecord(d.id);
  }) }, "この声を自分として登録");
  return el("div", { class: "my-voice" }, auto, el("div", { class: "regroup-row" }, select, add));
}

// 処理済みの記録で、話者だけを分け直す（本文は変えない）
function regroupLine(d) {
  if (d.kind !== "file" || !["completed", "interrupted", "incomplete"].includes(d.status)) return null;
  const select = el("select", { id: "regroup-count", "aria-label": "話者の人数" },
    [...$("file-speakers").options].filter((o) => o.value !== "off")
      .map((o) => el("option", { value: o.value }, o.value === "auto" ? "人数は自動" : o.textContent.replace(/^分ける（(.*)）$/, "$1"))));
  const picker = el("input", { type: "file", id: "regroup-file", accept: $("file-input").accept, hidden: true });
  const status = el("span", { class: "muted", id: "regroup-status" });
  const running = state.regroup === d.id;
  const start = el("button", { class: "small", id: "regroup-start", disabled: !!state.regroup }, "話者を分け直す");
  const cancel = el("button", { class: "small danger", id: "regroup-cancel", hidden: !running,
                                onclick: () => guarded(() => api("cancel_regroup")) }, "中止");
  const run = async (file) => {
    state.regroup = d.id;
    start.disabled = true;
    try {
      let path = null;
      if (file) path = (await upload(file, (p) => { status.textContent = `ファイルを読み込み中 ${Math.round(p * 100)}%`; })).path;
      status.textContent = "話者を判別中";
      cancel.hidden = false;
      await api("regroup_speakers", { record_id: d.id, path, ...speakerCount(select.value) });
    } catch (e) {
      state.regroup = null;
      start.disabled = false;
      cancel.hidden = true;
      status.textContent = "";
      throw e;
    }
  };
  start.addEventListener("click", () => (d.source_exists ? guarded(() => run(null)) : picker.click()));
  picker.addEventListener("change", () => { const f = picker.files[0]; picker.value = ""; if (f) guarded(() => run(f)); });
  if (running) status.textContent = "話者を判別中";
  return el("div", { class: "regroup" },
    el("div", { class: "regroup-row" }, select, start, cancel, picker, status),
    el("div", { class: "muted" }, "本文はそのままで、話者だけを判別し直します。" +
      (d.source_exists ? "" : "押すとファイルの選択画面が開くので、元の録音ファイルを選んでください。")));
}

// 中断・未完了のファイルを続きから処理する（同じ記録に追記する）
function resumeLine(d) {
  const r = d.resume || {};
  if (!r.possible && !r.reason) return null;
  if (!r.possible)
    return el("p", { class: "resume-line muted" }, `続きから処理できません: ${r.reason}`);
  return el("p", { class: "resume-line" },
    el("span", {}, `${hms(r.from)} まで処理済みです。`),
    el("button", { class: "primary", onclick: () => guarded(async () => {
      const res = await api("resume_file", { record_id: d.id });
      // 処理の開始・終了の知らせが先に届いていれば、そちらの表示を使う
      if (!fileJobs.has(res.job_id) && res.queued) setJob(res.job_id, { name: d.name, status: "waiting", resume: true, detail: "" });
      toast(res.queued ? "続きからの処理を待機列に入れました" : "続きから処理を始めました（「ファイル」タブで進み具合を表示）");
      showRecord(d.id);
    }) }, "続きから処理"));
}

async function showRecord(id) {
  state.historySelected = id;
  document.querySelectorAll("#history-list li").forEach((li) => li.classList.remove("active"));
  const d = await api("record", { record_id: id });
  const pane = $("history-detail");
  const act = (label, fn, cls) => el("button", { class: cls || null, onclick: () => guarded(fn) }, label);
  const header = el("div", {},
    el("h2", {}, d.name),
    recordedLine(d),
    el("p", { class: "muted" }, `${d.kind === "live" ? "ライブ" : "ファイル"}　${STATUS_LABELS[d.status] || d.status}` +
      `　処理: ${(d.created_at || "").replace("T", " ")}` + (d.message ? `　${d.message}` : "")),
    resumeLine(d),
    el("div", { class: "buttons" },
      act("フォルダーを開く", () => api("open_folder", { record_id: id })),
      act("ファイルを出力し直す", async () => { await api("export", { record_id: id }); toast("出力し直しました"); }),
      act("失敗した要約を再実行", async () => { const n = await api("rerun_summary", { record_id: id }); toast(n ? `${n} 件の要約を再実行します` : "再実行する要約はありません"); }),
      act("削除", async () => {
        const files = await api("delete_preview", { record_id: id });
        if (!confirm(`「${d.name}」を削除します。次のファイルも削除します（元の録音ファイルは消しません）:\n\n${files.join("\n") || "（なし）"}`)) return;
        await api("delete", { record_id: id });
        pane.replaceChildren(el("p", { class: "muted" }, "削除しました。"));
        state.historySelected = null;
        loadHistory();
      }, "danger")),
    speakerEditor(d));
  const bySection = new Map();
  for (const u of d.utterances) {
    if (!bySection.has(u.section)) bySection.set(u.section, []);
    bySection.get(u.section).push(u);
  }
  const sections = d.sections.length ? d.sections : [...bySection.keys()].map((idx) => ({ idx, range: "", summary_status: "pending" }));
  pane.replaceChildren(header, ...sections.map((s) => {
    const box = el("div", { class: "transcript" });
    const t = new Transcript(box);
    box.style.maxHeight = "none";
    box.style.minHeight = "0";
    for (const u of bySection.get(s.idx) || []) {
      t.final({ ...u, utterance_id: u.id, translation: u.translation ||
        ({ pending: "翻訳待ち", failed: "翻訳に失敗しました" }[u.translation_status] || null) });
    }
    return el("div", { class: "section" },
      el("h3", {}, `区間 ${String(s.idx).padStart(2, "0")}　`, el("span", { class: "muted" }, s.range || ""),
        s.note ? el("span", { class: "muted" }, `　${s.note}`) : null),
      renderSummary(s), (bySection.get(s.idx) || []).length ? box : null);
  }));
  loadHistory();
}

// --- 設定 -------------------------------------------------------------------------
function fillDevices(select, names, current) {
  const opts = [el("option", { value: "" }, "既定の機器")];
  for (const n of names || []) opts.push(el("option", { value: n }, n));
  if (current && !(names || []).includes(current)) opts.push(el("option", { value: current }, current + "（見つかりません）"));
  select.replaceChildren(...opts);
  select.value = current || "";
}
async function loadSettings() {
  const s = await api("settings_get");
  state.settings = s;
  $("set-interval").value = s.interval_min;
  fillDirections($("set-mic-dir"), s.mic_direction);
  fillDirections($("set-pc-dir"), s.pc_direction);
  fillDirections($("set-file-dir"), s.file_direction);
  $("set-glossary").value = (s.glossary || []).join("\n");
  $("set-replacements").value = (s.replacements || []).join("\n");
  $("set-halluc").checked = !!s.hallucination_filter;
  $("set-ja-asr").value = s.ja_asr || "haas";
  $("set-halluc-extra").value = (s.hallucination_extra || []).join("\n");
  $("set-records-dir").value = s.records_dir || "";
  $("records-path").textContent = s.records_path || "";
  $("set-auto-import").checked = !!s.auto_import;
  $("set-import-pattern").value = (s.import_pattern || "").split("\n").join("; ");
  $("set-import-speakers").replaceChildren(...[...$("file-speakers").options].map((o) => el("option", { value: o.value }, o.textContent)));
  $("set-import-speakers").value = s.import_speakers || "auto";
  $("set-my-name").value = s.my_name || "";
  showMyVoices(await api("my_voice_state"));
  await loadImportState();
  let devices = { mic: [], pc: [] };
  try { devices = await api("devices"); } catch (e) { $("settings-msg").textContent = "入力機器の一覧を取得できません: " + e.message; }
  fillDevices($("set-mic-dev"), devices.mic, s.mic_device);
  fillDevices($("set-pc-dev"), devices.pc, s.pc_device);
}
tabLoaders.settings = () => guarded(loadSettings);
const lines = (id) => $(id).value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
$("settings-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const msg = $("settings-msg");
  msg.textContent = "";
  msg.className = "muted";
  try {
    const s = await api("settings_set", { values: {
      interval_min: Number($("set-interval").value),
      mic_direction: $("set-mic-dir").value, pc_direction: $("set-pc-dir").value, file_direction: $("set-file-dir").value,
      mic_device: $("set-mic-dev").value || null, pc_device: $("set-pc-dev").value || null,
      glossary: lines("set-glossary"), replacements: lines("set-replacements"),
      hallucination_filter: $("set-halluc").checked, hallucination_extra: lines("set-halluc-extra"),
      ja_asr: $("set-ja-asr").value, records_dir: $("set-records-dir").value.trim(),
      auto_import: $("set-auto-import").checked, import_pattern: $("set-import-pattern").value.trim(),
      import_speakers: $("set-import-speakers").value, my_name: $("set-my-name").value.trim(),
    } });
    $("set-records-dir").value = s.records_dir || "";
    $("records-path").textContent = s.records_path || "";
    state.settings = s;
    applyDefaults();
    updateReadiness().catch(() => {});
    msg.textContent = "保存しました";
  } catch (e) {
    msg.textContent = e.message; // 置換リストの書き方の誤りなど
    msg.className = "ng";
  }
});
$("settings-form").addEventListener("input", () => ($("settings-msg").textContent = ""));
$("open-home").addEventListener("click", () => api("open_folder").catch((e) => toast(e.message)));
$("open-records").addEventListener("click", () => api("open_folder", { which: "records" }).catch((e) => toast(e.message)));
$("pick-records").addEventListener("click", () => guarded(async () => {
  const cur = $("set-records-dir").value.trim() || state.settings?.records_path || "";
  let path;
  try {
    path = await api("pick_folder", { initial: cur, title: "記録の保存先にするフォルダーを選んでください" });
  } catch (e) { toast(e.message); $("set-records-dir").focus(); return; }
  if (!path) return; // キャンセル
  $("set-records-dir").value = path;
  $("settings-msg").className = "muted";
  $("settings-msg").textContent = "「保存」を押すと、次の記録からこのフォルダーに保存します";
}));
$("organize-records").addEventListener("click", () => guarded(async () => {
  const list = await api("organize_preview");
  if (!list.length) { toast("整理が必要な記録はありません"); return; }
  if (!confirm(`${list.length} 件の記録を、録音した日ごとのフォルダーへ移します（内容は変わりません）。\n\n例:\n${list[0].from}\n→ ${list[0].to}\n\nよろしいですか？`)) return;
  const r = await api("organize_apply");
  toast(`${r.moved.length} 件を整理しました` + (r.failed.length ?
    `。${r.failed.length} 件は移せませんでした（ファイルを開いていれば閉じて、もう一度押してください）` : ""));
}));
$("reset-records").addEventListener("click", () => {
  $("set-records-dir").value = "";
  $("settings-msg").className = "muted";
  $("settings-msg").textContent = "「保存」を押すと、既定の保存先に戻します";
});

// --- 自分の声 ---
function showMyVoices(st) {
  $("my-voices").replaceChildren(...(st.voices.length ? st.voices.map((v) => el("li", {},
    `${v.label}（${Math.round(v.seconds)} 秒、${v.created_at.slice(0, 10)} 登録） `,
    el("button", { type: "button", class: "small", onclick: () => guarded(async () => showMyVoices(await api("my_voice_remove", { id: v.id }))) }, "消す")))
    : [el("li", { class: "muted" }, "まだ登録していません")]));
}
$("my-voice-clear").addEventListener("click", () => guarded(async () => {
  if (!confirm("登録した自分の声と、これまでの記録に保存した全員の声の特徴を削除します。\n\n本文と、付けた名前はそのまま残ります。もう一度登録するには、新しい録音を文字起こしするか「話者を分け直す」が必要です。\n\nよろしいですか？")) return;
  showMyVoices(await api("my_voice_clear"));
  toast("声の特徴をすべて削除しました");
}));

// --- 外部デバイスからの取り込み ------------------------------------------------------
let importBarTimer;
function importBar(text, keep) {
  clearTimeout(importBarTimer);
  $("import-bar").textContent = text || "";
  $("import-bar").hidden = !text;
  if (text && !keep) importBarTimer = setTimeout(() => importBar(""), 20000);
}
const importQueue = new Map();
function askImport(p) {
  if (p) importQueue.set(p.device, p);
  const dlg = $("import-dialog");
  const next = importQueue.values().next().value;
  if (!next) { if (dlg.open) dlg.close(); return; }
  const span = next.first.slice(0, 10) === next.last.slice(0, 10) ? next.first.slice(0, 10) : `${next.first.slice(0, 10)} ～ ${next.last.slice(0, 10)}`;
  const mb = next.bytes / 1048576;
  $("import-ask").textContent = `「${next.label}」（${next.root}）に、まだ処理していない録音が ${next.count} 件あります（${span}、合計 ${mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : Math.max(1, Math.round(mb)) + " MB"}）。`;
  dlg.dataset.device = next.device;
  if (!dlg.open) dlg.showModal();
}
async function answerImport(choice) {
  const device = $("import-dialog").dataset.device;
  importQueue.delete(device);
  askImport();
  await api("import_answer", { device, choice });
}
$("import-dialog").querySelectorAll("button").forEach((b) => b.addEventListener("click", () => guarded(() => answerImport(b.dataset.choice))));
$("import-dialog").addEventListener("cancel", (e) => { e.preventDefault(); guarded(() => answerImport("later")); });
function onImport(ev) {
  const plug = `「${ev.label}」`;
  if (ev.status === "ask") askImport(ev);
  else if (ev.status === "removed") { importQueue.delete(ev.device); askImport(); }
  else if (ev.status === "copying") importBar(`${plug}から録音をコピーしています（${ev.index}／${ev.count} 件、${ev.percent}%）。まだ取り外さないでください`, true);
  else if (ev.status === "done") importBar(`${plug}からのコピーが終わりました。取り外せます。${ev.count} 件を文字起こしします（「ファイル」タブ）` +
    (ev.bad ? `。${ev.bad} 件は読めませんでした` : ""));
  else if (ev.status === "none") importBar(`${plug}に新しい録音はありません（${ev.skipped} 件は処理済み）`);
  else if (ev.status === "failed") importBar(`${plug}から取り込めませんでした: ${ev.message}`, true);
}
async function loadImportState() {
  const s = await api("import_state");
  importQueue.clear();
  for (const p of s.pending) importQueue.set(p.device, p);
  askImport();
  if (s.active) onImport({ ...s.active, status: "copying" });
  $("import-devices").replaceChildren(...s.devices.map((d) => el("li", {},
    `${d.label}（${d.allow ? "自動で取り込む" : "取り込まない"}） `,
    el("button", { type: "button", class: "small", onclick: () => guarded(async () => {
      await api("import_forget", { device: d.id });
      await loadImportState();
    }) }, "取り消す"))));
  $("autostart-row").hidden = s.autostart == null;
  $("set-autostart").checked = !!s.autostart;
}
$("import-rescan").addEventListener("click", () => guarded(async () => {
  await api("import_rescan");
  toast("デバイスを確認しています");
}));
$("set-autostart").addEventListener("change", () => guarded(async () => {
  try { $("set-autostart").checked = !!await api("set_autostart", { on: $("set-autostart").checked }); }
  catch (e) { $("set-autostart").checked = !$("set-autostart").checked; throw e; }
  toast($("set-autostart").checked ? "サインインしたときに自動で起動します" : "自動起動をやめました");
}));

function applyDefaults() {
  const s = state.settings;
  if (!s) return;
  if (state.liveState === "stopped") {
    fillDirections($("dir-mic"), s.mic_direction);
    fillDirections($("dir-pc"), s.pc_direction);
  }
  fillDirections($("dir-file"), s.file_direction);
}

// --- モデル -----------------------------------------------------------------------
async function loadModels() {
  const list = await api("models");
  $("models-body").replaceChildren(...list.map((m) => el("tr", {},
    el("td", {}, m.purpose),
    el("td", { class: m.installed ? "ok" : "ng" }, m.installed ? (m.bundled ? "同梱済み" : "導入済み") : "未導入"),
    el("td", {}, m.size), el("td", { class: "muted" }, m.source),
    el("td", {}, !m.installed || (m.key === "en-ja" && m.kind === "opus" && m.folder === "opus-mt-en-jap")
      ? el("button", { class: "small", onclick: () => downloadModels([m.key]) },
           m.installed ? "M2M-100 を取得（約460 MB）" : "取得")
      : null))));
  const missing = list.filter((m) => !m.installed);
  $("models-download").disabled = !missing.length;
  return missing;
}
tabLoaders.models = () => guarded(loadModels);
function modelsLog(line) {
  const log = $("models-log");
  log.hidden = false;
  log.textContent += line + "\n";
  log.scrollTop = log.scrollHeight;
}
$("models-refresh").addEventListener("click", () => guarded(async () => { await api("models_reload"); await loadModels(); }));
function downloadModels(requested) {
  return guarded(async () => {
    const keys = await api("models_download", { keys: requested });
    if (!keys.length) { toast("すべて導入済みです"); return; }
    $("models-download").disabled = true;
    document.querySelectorAll("#models-body button").forEach(button => button.disabled = true);
  });
}
$("models-download").addEventListener("click", () => downloadModels([]));
$("models-import").addEventListener("click", () => guarded(async () => {
  const path = $("import-path").value.trim();
  if (!path) throw new Error("取り込むフォルダーの場所を入力してください");
  const done = await api("models_import", { path });
  modelsLog(done.length ? `取り込みました: ${done.join("、")}` : "取り込めるモデルが見つかりませんでした");
  await loadModels();
}));

// --- イベント ---------------------------------------------------------------------
function onEvent(ev) {
  switch (ev.type) {
    case "interim": transcriptFor(ev)?.interim(ev); break;
    case "final": transcriptFor(ev)?.final(ev); break;
    case "discard": transcriptFor(ev)?.discard(ev); break;
    case "translation": transcriptFor(ev)?.translation(ev); break;
    case "translation_failed": transcriptFor(ev)?.translationFailed(ev); break;
    case "state":
      if (ev.record_id && ev.record_id !== state.liveRecord) {
        liveT.clear();
        state.liveRecord = ev.record_id;
      }
      if (ev.state === "一時停止") setLiveUi("paused");
      if (ev.state === "無音待機") setLiveUi("listening");
      if (ev.state === "停止処理中") setLiveUi("stopping");
      if (ev.reason) showMsg("live-msg", ev.reason);
      break;
    case "direction":
      state.directions[ev.source] = ev.direction;
      $("dir-" + ev.source).value = ev.direction;
      break;
    case "level": setMeter(ev.source, ev.db, ev.speech); break;
    case "clock":
      $("live-clock").textContent = hms(ev.elapsed);
      $("live-section").textContent = String(ev.section).padStart(2, "0");
      $("live-remaining").textContent = `（次の区切りまで ${hms(ev.remaining)}）`;
      break;
    case "delay":
      if (ev.status === "処理遅延") showMsg("live-msg", `処理が ${Math.round(ev.seconds)} 秒遅れています。要約は後で作成します。`, true);
      else if (!$("live-msg").querySelector("button")) showMsg("live-msg", "");
      break;
    case "mute":
      state.muted[ev.source] = ev.muted;
      setLiveUi(state.liveState);
      break;
    case "device": toast(`${ev.source === "mic" ? "マイク" : "PC音声"}: ${ev.name}`); break;
    case "error":
      if (ev.kind === "asr_failed") transcriptFor(ev)?.discard(ev);
      if (ev.kind === "input_lost") setMeter(ev.source, -100, false);
      if (ev.kind === "input_lost") showMsg("live-msg", `${ev.source === "mic" ? "マイク" : "PC音声"}の入力が途切れました: ${ev.message}`);
      else if (ev.kind !== "command") toast(ev.message);
      break;
    case "record_finished": {
      if (ev.record_id === state.liveRecord) {
        setLiveUi("stopped");
        for (const row of liveT.rows.values()) {
          if (row.translationFailed) row.tr.textContent = "翻訳未完了";
        }
      }
      const jid = jobByRecord(ev.record_id);
      if (jid) setJob(jid, { status: ev.status === "completed" ? "done" : "interrupted",
                             detail: `確定 ${ev.utterances} 件` + (ev.status === "completed" ? "" : `・${ev.message || "中断"}`) });
      if (ev.record_id === state.fileRecord) {
        setFileBusy(false);
        $("file-progress").style.width = "100%";
        const msg = $("file-msg");
        msg.replaceChildren((ev.status === "completed" ? "完了しました" : (ev.message || "中断しました")) +
          `（確定 ${ev.utterances} 件・区間 ${ev.sections}）。 `,
          el("button", { class: "small", onclick: () => api("open_folder", { record_id: ev.record_id }).catch((e) => toast(e.message)) }, "フォルダーを開く"));
        msg.classList.add("info");
        msg.hidden = false;
        $("file-status").textContent = "";
      }
      break;
    }
    case "file_started":
      if (ev.job_id) {
        // 続きから処理するときは、同じ記録の前の行（中断）をこの行に置き換える
        for (const [id, j] of [...fileJobs]) {
          if (id !== ev.job_id && j.record_id === ev.record_id) { j.row?.remove(); fileJobs.delete(id); }
        }
        const known = fileJobs.get(ev.job_id);
        setJob(ev.job_id, { status: "processing", record_id: ev.record_id, detail: "",
                            name: known?.name || ev.name || "", resume: ev.resumed_from != null || !!known?.resume });
      }
      state.fileRecord = ev.record_id;
      fileT.clear();
      showMsg("file-msg", "");
      setFileBusy(true);
      $("file-progress").style.width = ev.resumed_from && ev.duration ? `${ev.resumed_from / ev.duration * 100}%` : "0";
      $("file-status").textContent = `処理中: ${ev.path.split(/[\\/]/).pop().replace(/^[0-9a-f]{8}_/, "")}（${hms(ev.duration)}）` +
        (ev.resumed_from ? `　${hms(ev.resumed_from)} から続きを処理` : "");
      break;
    case "import": onImport(ev); break;
    case "regroup": {
      const here = state.historySelected === ev.record_id;
      if (ev.status === "processing") {
        if (here && $("regroup-status")) $("regroup-status").textContent = `話者を判別中 ${ev.percent}%`;
        break;
      }
      state.regroup = null;
      toast(ev.status === "done" ? `話者を ${ev.count} 人に分け直しました` :
        ev.status === "cancelled" ? "話者の分け直しを中止しました（元のままです）" : `話者を分け直せませんでした: ${ev.message}`);
      if (state.historySelected) guarded(() => showRecord(state.historySelected));
      break;
    }
    case "speakers":
      if (ev.record_id === state.fileRecord) toast(`${ev.count} 人の話者を検出しました。文字起こしを始めます`);
      break;
    case "progress":
      {
        const jid = jobByRecord(ev.record_id);
        const detail = (ev.phase === "diarize" ? "話者を判別中 " : "") + `${Math.round(ev.percent)}%`;
        if (jid && fileJobs.get(jid).detail !== detail) setJob(jid, { detail });
      }
      if (ev.record_id === state.fileRecord) {
        $("file-progress").style.width = ev.percent + "%";
        $("file-status").textContent = ev.phase === "diarize"
          ? `話者を判別中（${Math.round(ev.percent)}%）。このあと文字起こしを行います`
          : `処理中: ${hms(ev.position)} / ${hms(ev.duration)}（${Math.round(ev.percent)}%）`;
      }
      break;
    case "file_queued":
      if (!fileJobs.has(ev.job_id)) {  // 起動時に前回の続きを並べたとき・履歴から続きを指定したとき
        if (ev.name) setJob(ev.job_id, { name: ev.name, status: "waiting", resume: !!ev.resume, detail: "" });
      } else if (ev.status !== "待機中") setJob(ev.job_id, { detail: ev.status });
      break;
    case "file_removed": if (fileJobs.has(ev.job_id)) setJob(ev.job_id, { status: "removed", detail: "" }); break;
    case "file_failed": setJob(ev.job_id, { name: ev.name, status: "failed", detail: ev.message }); break;
    case "file_held": {
      $("file-status").textContent = "ライブ記録中のため保留しています";
      const jid = jobByRecord(ev.record_id);
      if (jid) setJob(jid, { status: "held" });
      break;
    }
    case "file_resumed": {
      $("file-status").textContent = "処理を再開しました";
      const jid = jobByRecord(ev.record_id);
      if (jid) setJob(jid, { status: "processing" });
      break;
    }
    case "summary_done": case "summary_failed":
      if (ev.record_id === state.historySelected && $("tab-history").classList.contains("active")) showRecord(ev.record_id);
      break;
    case "status": toast(ev.message); break;
    case "download": modelsLog(ev.line); break;
    case "download_done":
      modelsLog(ev.code === 0 ? "取得が完了しました。" : `取得に失敗しました（終了コード ${ev.code}）。ネットワークの接続を確認して、もう一度お試しください。`);
      loadModels().then(updateReadiness).catch(() => {});
      break;
  }
}

// 再読込・再接続時は、取得中に届くイベントを一時保留してから到着順に適用する。
async function restoreLive(info) {
  const rid = info.live_record || state.liveRecord;
  if (info.live_options) {
    const opts = info.live_options;
    state.liveRecord = rid;
    state.liveMode = $("live-mode").value = opts.mode;
    $("live-name").value = opts.name;
    state.muted = opts.muted;
    state.directions = opts.directions;
    for (const [src, dir] of Object.entries(opts.directions)) $("dir-" + src).value = dir;
    $("live-clock").textContent = hms(opts.elapsed);
    applyLiveMode();
  }
  setLiveUi(info.live);
  if (!rid) return;
  const record = await api("record", { record_id: rid });
  liveT.clear();
  for (const u of record.utterances) {
    liveT.final({ ...u, utterance_id: u.id, translation: u.translation ||
      ({ pending: "翻訳中", failed: "翻訳未完了" }[u.translation_status] || null) });
  }
}

let es;
function connect() {
  es = new EventSource("/api/events?token=" + encodeURIComponent(TOKEN));
  let pending = null;
  es.onopen = async () => {
    $("conn").textContent = "接続中";
    $("conn").className = "badge ok";
    const queue = [];
    pending = queue;
    try {
      await restoreLive(await api("app_info"));
    } catch (e) { showMsg("live-msg", e.message); }
    finally {
      if (pending === queue) {
        pending = null;
        for (const ev of queue) onEvent(ev);
      }
    }
  };
  es.onmessage = (m) => {
    try {
      const ev = JSON.parse(m.data);
      if (pending) pending.push(ev); else onEvent(ev);
    } catch (e) { console.error(e); }
  };
  es.onerror = () => { $("conn").textContent = "切断（再接続中）"; $("conn").className = "badge ng"; };
}

async function updateReadiness() {
  const list = await api("models");
  const has = (key) => list.some((m) => m.key === key && m.installed);
  const s = state.settings || {};
  const jaReady = s.ja_asr !== "whisper" && has("asr-ja");
  const n = $("notice");
  if (!has("asr") && !jaReady && !state.info.demo) {
    n.textContent = "文字起こしモデルが未導入です。「モデル」タブで取得してください（初回のみ）。";
    n.hidden = false;
  } else if (!has("asr") && !state.info.demo) {
    n.textContent = "日本語はすぐに文字起こしできます。英語と日英の自動判定を使うときは、「モデル」タブで Whisper を取得してください（約 480 MB）。";
    n.hidden = false;
  } else if (state.info.demo) {
    n.textContent = "デモモードです。音声機器とモデルの代わりに、決まった音と文を使います。";
    n.hidden = false;
  } else {
    n.hidden = true;
  }
}

$("quit").addEventListener("click", () => guarded(async () => {
  const live = state.liveState === "listening" || state.liveState === "paused";
  if (!confirm(live ? "ライブ記録を保存して終了します。よろしいですか？" : "Local Transcript を終了します。よろしいですか？")) return;
  await api("quit");
  quitting = true;
  es?.close();
  document.body.replaceChildren(el("main", {}, el("div", { class: "panel" },
    el("h2", {}, "終了しました"), el("p", {}, "この画面は閉じてかまいません。もう一度使うときは LocalTranscript.bat を起動してください。"))));
  window.close(); // 専用ウインドウで開いているときはウインドウごと閉じる（普通のタブでは何も起きない）
}));

// 記録中・処理待ちがあるときに画面を閉じようとしたら確かめる（専用ウインドウでは閉じるとエンジンも終了する）
let quitting = false;
window.addEventListener("beforeunload", (e) => {
  if (quitting) return;
  const live = state.liveState === "listening" || state.liveState === "paused";
  const files = [...fileJobs.values()].some((x) => ["waiting", "processing", "held", "uploading"].includes(x.status));
  if (live || files || state.regroup) { e.preventDefault(); e.returnValue = ""; }
});

// --- 起動 -------------------------------------------------------------------------
(async function init() {
  if (!TOKEN) {
    document.body.prepend(el("div", { class: "notice" }, "起動時に表示されたアドレス（#token= を含む）から開き直してください。"));
    return;
  }
  try {
    state.info = await api("app_info");
  } catch (e) {
    showMsg("live-msg", e.message);
    return;
  }
  $("version").textContent = state.info.version;
  $("live-mode").value = state.info.default_mode || "both";
  if (!state.info.pc_available) {
    for (const option of $("live-mode").options) option.disabled = option.value !== "mic";
    $("live-hint").textContent = "macOS ではマイク入力を使います。音声認識と翻訳はこの端末で行います。";
  }
  $("home-path").textContent = state.info.home + (state.info.portable ? "（ポータブル版）" : "");
  state.settings = await api("settings_get");
  applyDefaults();
  if (state.info.demo) {
    $("dir-mic").value = "ja-en";
    $("dir-pc").value = "en-ja";
  }
  applyLiveMode();
  connect();
  if (state.info.resumed_files) toast(`前回閉じたときに残っていたファイル ${state.info.resumed_files} 件の処理を再開します（「ファイル」タブ）`);
  if (state.info.recovered?.length) toast(`前回異常終了した記録 ${state.info.recovered.length} 件を復旧しました（履歴に「未完了」で表示）`);
  await updateReadiness();
  loadFileQueue().catch(() => {});
  loadImportState().catch(() => {});
})();
