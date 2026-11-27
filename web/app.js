// SW 자산 관리 에이전트 (미사용 프로그램·라이선스): talks to src/web.py (same LangGraph graph as the CLI and Streamlit screen).
// Every value from the server is inserted as text (never as HTML), so names in the data cannot run.
"use strict";

const TOKEN = document.querySelector('meta[name="steward-token"]').content;
const $ = (s) => document.querySelector(s);
const STATUS_KO = { unused: "미사용", in_use: "사용 중", on_hold: "보류" };
const SOURCE_KO = { prefetch: "Prefetch", bam: "BAM", jumplist: "점프 목록", recent_items: "최근 항목" };
const REASON_KO = { observing: "관찰 중", no_record_source: "기록 없음", untrackable: "추적 불가", protected: "보호 대상" };
const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const DAY_KO = { Monday: "월", Tuesday: "화", Wednesday: "수", Thursday: "목", Friday: "금", Saturday: "토", Sunday: "일" };
const WEEKDAYS = DAYS.slice(0, 5);
const WEEKEND = DAYS.slice(5);
const JS_DAY = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

const state = { threadId: newId(), pendingThread: null, busy: false, ledger: [], filter: "all", schedule: null,
  source: null, liveAsOf: null, switching: false };

function newId() { return crypto.randomUUID().replace(/-/g, ""); }

function el(tag, attrs = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v);
  }
  for (const k of kids) if (k != null) n.append(k);
  return n;
}

// small status icons, drawn in currentColor
function icon(kind) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 16 16");
  svg.setAttribute("width", "14");
  svg.setAttribute("height", "14");
  svg.setAttribute("aria-hidden", "true");
  const p = document.createElementNS(ns, kind === "in_use" ? "path" : "circle");
  if (kind === "in_use") {
    p.setAttribute("d", "M3.5 8.5l3 3 6-7");
    p.setAttribute("fill", "none");
    p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", "1.8");
    p.setAttribute("stroke-linecap", "round");
    p.setAttribute("stroke-linejoin", "round");
  } else {
    p.setAttribute("cx", "8");
    p.setAttribute("cy", "8");
    p.setAttribute("r", kind === "unused" ? "3.5" : "4.5");
    p.setAttribute("fill", kind === "unused" ? "currentColor" : "none");
    p.setAttribute("stroke", "currentColor");
    p.setAttribute("stroke-width", "1.5");
  }
  svg.append(p);
  return svg;
}

function statusWord(st) {
  return el("span", { class: `status status--${st}` }, icon(st), document.createTextNode(STATUS_KO[st] || st));
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Steward-Token": TOKEN },
  };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || "요청을 처리하지 못했어요.");
  return data;
}

const pad = (n) => String(n).padStart(2, "0");
const fmtBytes = (b) => b >= 1073741824 ? `${(b / 1073741824).toFixed(1)} GB` : `${(b / 1048576).toFixed(1)} MB`;
const isoDate = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
function fmtWhen(d) {
  return `${d.getMonth() + 1}월 ${d.getDate()}일 (${DAY_KO[JS_DAY[d.getDay()]]}) ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

// ---------- tiny markdown: escape first (textContent), then headings, lists, bold, code ----------
function renderMarkdown(text) {
  const box = el("div", { class: "msg__body" });
  let list = null;
  for (const raw of String(text || "").split("\n")) {
    const line = raw.trimEnd();
    if (!line.trim()) { list = null; continue; }
    if (/^\s*([-*]|\d+\.)\s+/.test(line)) {
      if (!list) { list = el("ul"); box.append(list); }
      list.append(inline(el("li"), line.replace(/^\s*([-*]|\d+\.)\s+/, "")));
      continue;
    }
    list = null;
    if (/^#{1,6}\s/.test(line)) { box.append(inline(el("h4"), line.replace(/^#{1,6}\s/, ""))); continue; }
    if (/^-{3,}$/.test(line.trim())) continue;
    box.append(inline(el("p"), line));
  }
  return box;
}

function inline(node, text) {
  // split on **bold** and `code`; everything stays text nodes
  for (const part of text.split(/(\*\*[^*]+\*\*|`[^`]+`)/)) {
    if (!part) continue;
    if (part.startsWith("**") && part.endsWith("**")) node.append(el("strong", { text: part.slice(2, -2) }));
    else if (part.startsWith("`") && part.endsWith("`")) node.append(el("code", { text: part.slice(1, -1) }));
    else node.append(document.createTextNode(part));
  }
  return node;
}

// ---------- overview panel ----------
async function loadSummary() {
  const box = $("#summary");
  box.setAttribute("aria-busy", "true");
  try {
    const s = await api("/api/summary");
    renderSummary(s);
    state.ledger = s.ledger;
    renderLedger();
  } catch (e) {
    box.replaceChildren(el("p", { class: "state state--error", text: e.message }),
      el("button", { type: "button", class: "pill pill--ghost pill--small", id: "retry-summary", text: "다시 읽기" }));
    $("#retry-summary").addEventListener("click", loadSummary);
    $("#ledger").replaceChildren(el("p", { class: "state state--error", text: "점검 세부 내용을 읽지 못했어요." }));
  } finally {
    box.setAttribute("aria-busy", "false");
  }
}

function renderSummary(s) {
  $("#meta").textContent = s.source === "live"
    ? `${s.as_of.slice(0, 16).replace("T", " ")} 수집`
    : `기준일 ${s.as_of.slice(0, 10)} 고정`;
  state.source = s.source;
  state.liveAsOf = s.live_as_of;
  const radio = document.querySelector(`input[name="source"][value="${s.source}"]`);
  if (radio) radio.checked = true;
  syncSourceLock();
  const mode = $("#mode");
  mode.hidden = s.mode !== "live";  // shown only when approvals really change this PC
  mode.dataset.mode = s.mode;
  mode.textContent = "실제 실행 켜짐";
  state.mode = s.mode;

  const tally = el("dl", { class: "tally" });
  for (const k of ["unused", "in_use", "on_hold"]) {
    tally.append(el("div", {}, el("dd", { "data-k": k, text: String(s.programs[k] ?? 0) }), el("dt", { text: STATUS_KO[k] })));
  }
  // space the cleanup would free: programs at once when uninstalled, files only after the Recycle Bin is emptied
  const progBytes = s.program_reclaimable_bytes || 0, fileBytes = s.reclaimable_bytes || 0;
  const row = (label, value) => el("li", {}, el("span", { text: label }), el("span", { class: "space__val", text: value }));
  const allUnknown = s.programs.unused && s.program_size_unknown === s.programs.unused;
  const notes = [
    s.program_size_from_folder && `프로그램 ${s.program_size_from_folder}개는 설치 폴더 크기로 잰 값이라 실제와 조금 다를 수 있어요.`,
    s.program_size_unknown && !allUnknown && `프로그램 ${s.program_size_unknown}개는 크기를 알 수 없어 합계에서 빠졌어요.`,
  ].filter(Boolean);
  const space = el("div", { class: "space" },
    el("p", { class: "space__head" }, document.createTextNode("정리하면 확보할 공간"),
      el("strong", { class: "space__num", text: progBytes + fileBytes ? fmtBytes(progBytes + fileBytes) : "없음" })),
    el("ul", { class: "space__parts" },
      s.programs.unused ? row(`안 쓰는 프로그램 ${s.programs.unused}개를 지우면`, allUnknown ? "크기 모름" : fmtBytes(progBytes)) : null,
      s.files.unused ? row(`안 쓰는 파일 ${s.files.unused}개를 휴지통에서 비우면`, fmtBytes(fileBytes)) : null,
      s.programs.unused || s.files.unused ? null : el("li", { text: "지금은 정리할 항목이 없어요." })),
    notes.length ? el("p", { class: "space__note", text: notes.join(" ") }) : null);
  const facts = el("ul", { class: "facts" });
  facts.append(el("li", { text: `파일: 미사용 ${s.files.unused}, 사용 중 ${s.files.in_use}, 보류 ${s.files.on_hold}` }));
  for (const [name, when] of Object.entries(s.near_expiry || {})) {
    facts.append(el("li", { class: "warn", text: `만료 임박: ${name} ${when}` }));
  }
  if (s.unused_paid?.length) facts.append(el("li", { text: `안 쓰는 유료 프로그램: ${s.unused_paid.join(", ")}` }));
  if (s.store_apps) facts.append(el("li", { class: "quiet", text: `스토어 앱 ${s.store_apps}개는 실행 기록이 없어 판단하지 않아요` }));
  if (s.prefetch_since) facts.append(el("li", { class: "quiet", text: `실행 기록은 ${s.prefetch_since}부터 있어요` }));
  if (s.mode === "live" && s.source !== "live") {
    facts.append(el("li", { class: "warn", text: "실제 실행은 내 PC에서 수집한 데이터로만 해요. 지금은 승인해도 건너뛰어요." }));
  }
  $("#summary").replaceChildren(tally, space, facts);

  const list = $("#candidates");
  if (!s.candidates.length) {
    list.replaceChildren(el("li", {}, el("span", { class: "empty-row", text: "지금은 정리할 항목이 없어요." })));
    return;
  }
  list.replaceChildren(...s.candidates.map((c) => el("li", {},
    el("span", { class: "initial", "aria-hidden": "true", text: (c.name.trim()[0] || "?").toUpperCase() }),
    el("span", { class: "who" },
      el("span", { class: "name", text: c.name, title: c.name }),
      el("span", { class: "sub", text: `${c.kind === "file" ? "파일, 휴지통으로 이동" : "프로그램, 공식 제거 프로그램으로 제거"}, 마지막 사용 ${c.last_use ? c.last_use.slice(0, 10) : "기록 없음"}` })),
    statusWord("unused"))));
}

// ---------- manual check (same read-only check as src.daily_check) ----------
async function runScan() {
  const btn = $("#scan"), out = $("#scan-result");
  btn.disabled = true;
  btn.setAttribute("aria-busy", "true");
  btn.textContent = "점검 중";
  out.replaceChildren(el("p", { class: "scan__when", text: "실행 기록을 읽고 있어요. 15초쯤 걸려요." }));
  try {
    const r = await api("/api/check", {});
    const items = [
      el("li", { text: `미사용 ${r.counts.unused ?? 0}, 사용 중 ${r.counts.in_use ?? 0}, 보류 ${r.counts.on_hold ?? 0}` }),
      el("li", { text: r.new_unused.length ? `새로 미사용: ${r.new_unused.join(", ")}` : "지난 점검 뒤 새로 미사용이 된 프로그램은 없어요" }),
    ];
    for (const [name, when] of Object.entries(r.near_expiry || {})) items.push(el("li", { class: "warn", text: `만료 임박: ${name} ${when}` }));
    if (!r.prefetch_available) items.push(el("li", { class: "warn", text: "실행 기록(Prefetch)을 못 읽었어요. 관리자 권한으로 화면을 열어 주세요." }));
    if (r.shown_source !== "live") items.push(el("li", { class: "quiet", text: "위 현황은 평가 스냅샷이에요. 맨 위에서 '내 PC'로 바꾸면 이 점검 결과로 화면 전체를 볼 수 있어요." }));
    const when = r.as_of.slice(0, 16).replace("T", " ");
    $("#scan-last").textContent = `마지막 점검 ${when}`;
    out.replaceChildren(el("ul", { class: "facts" }, ...items));
    loadSummary(); // also refreshes when this PC was last collected
  } catch (e) {
    out.replaceChildren(el("p", { class: "state state--error", text: e.message }));
  } finally {
    btn.disabled = false;
    btn.setAttribute("aria-busy", "false");
    btn.textContent = "점검하기";
  }
}
$("#scan").addEventListener("click", runScan);

// ---------- automatic check: panel summary + dialog (Windows Task Scheduler, src/schedule.py) ----------
function planText(s) {
  if (s.mode === "interval") return `${s.interval}일마다 ${s.time}`;
  if (s.mode === "weekly") {
    if (s.days.length === 5 && WEEKDAYS.every((d) => s.days.includes(d))) return `평일 ${s.time}`;
    if (s.days.length === 2 && WEEKEND.every((d) => s.days.includes(d))) return `주말 ${s.time}`;
    return `매주 ${s.days.map((d) => DAY_KO[d]).join(", ")} ${s.time}`;
  }
  return `매일 ${s.time}`;
}

function renderSchedulePanel(s) {
  state.schedule = s;
  const word = $("#sched-word");
  word.dataset.on = String(Boolean(s.registered));
  word.textContent = s.registered ? "켜짐" : "꺼짐";
  if (s.registered) {
    const next = s.next ? `, 다음 ${fmtWhen(new Date(s.next))}` : "";
    $("#sched-status").textContent = `${planText(s)}${next}`;
    $("#sched-open").textContent = "변경";
  } else {
    $("#sched-status").textContent = "정해 둔 때마다 알아서 점검하게 할 수 있어요.";
    $("#sched-open").textContent = "설정";
  }
}

async function loadSchedule() {
  try { renderSchedulePanel(await api("/api/schedule")); }
  catch (e) { $("#sched-word").textContent = "알 수 없음"; $("#sched-status").textContent = e.message; }
}

const dlg = $("#sched-dialog");
const dayButtons = () => [...document.querySelectorAll("[data-day]")];
const freq = () => document.querySelector('input[name="freq"]:checked').value;

function setDays(days) {
  for (const b of dayButtons()) b.setAttribute("aria-pressed", String(days.includes(b.dataset.day)));
}
function chosenDays() {
  return dayButtons().filter((b) => b.getAttribute("aria-pressed") === "true").map((b) => b.dataset.day);
}
function intervalValue() {
  const v = document.querySelector('input[name="every"]:checked').value;
  return v === "custom" ? Number($("#every-n").value) : Number(v);
}

function formPlan() {
  const mode = freq();
  const plan = { mode, time: $("#sched-time").value };
  if (mode === "weekly") plan.days = chosenDays();
  if (mode === "interval") { plan.interval = intervalValue(); plan.start = $("#start-date").value; }
  return plan;
}

// The same rules the server checks (src/schedule.py validate), so the user sees the problem first.
function planProblem(p) {
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(p.time || "")) return { msg: "시간을 골라 주세요.", field: "#sched-time" };
  if (p.mode === "weekly" && !p.days.length) return { msg: "요일을 하나 이상 골라 주세요.", field: null };
  if (p.mode === "interval") {
    if (!Number.isInteger(p.interval) || p.interval < 2 || p.interval > 90) return { msg: "간격은 2~90일 사이로 정해 주세요.", field: "#every-n" };
    if (!p.start) return { msg: "첫 점검 날짜를 골라 주세요.", field: "#start-date" };
    const [h, m] = p.time.split(":").map(Number);
    const first = new Date(`${p.start}T00:00`);
    first.setHours(h, m, 0, 0);
    if (first <= new Date()) return { msg: "첫 점검 시각이 이미 지났어요. 날짜나 시간을 뒤로 골라 주세요.", field: "#start-date" };
  }
  return null;
}

function nextRuns(p, count = 3) {
  const [h, m] = p.time.split(":").map(Number);
  const now = new Date();
  const out = [];
  if (p.mode === "interval") {
    const d = new Date(`${p.start}T00:00`);
    d.setHours(h, m, 0, 0);
    for (let i = 0; i < count; i++) { out.push(new Date(d)); d.setDate(d.getDate() + p.interval); }
    return out;
  }
  const d = new Date(now);
  d.setHours(h, m, 0, 0);
  if (d <= now) d.setDate(d.getDate() + 1);
  for (let guard = 0; out.length < count && guard < 60; guard++) {
    if (p.mode === "daily" || p.days.includes(JS_DAY[d.getDay()])) out.push(new Date(d));
    d.setDate(d.getDate() + 1);
  }
  return out;
}

function refreshDialog() {
  const mode = freq();
  $("#weekly-field").hidden = mode !== "weekly";
  $("#interval-field").hidden = mode !== "interval";
  $("#custom-row").hidden = document.querySelector('input[name="every"]:checked').value !== "custom";
  for (const f of ["#sched-time", "#every-n", "#start-date"]) $(f).removeAttribute("aria-invalid");
  const p = formPlan();
  const problem = planProblem(p);
  const list = $("#preview-list");
  if (problem) {
    list.replaceChildren(el("li", { class: "bad", text: problem.msg }));
    if (problem.field) $(problem.field).setAttribute("aria-invalid", "true");
  } else {
    list.replaceChildren(...nextRuns(p).map((d) => el("li", { text: fmtWhen(d) })));
  }
  const admin = state.schedule?.admin !== false;
  $("#sched-save").disabled = Boolean(problem) || !admin;
  return problem;
}

function openSchedule() {
  const s = state.schedule || { registered: false };
  const tomorrow = new Date();
  tomorrow.setDate(tomorrow.getDate() + 1);
  $("#start-date").min = isoDate(new Date());
  const start = s.registered && s.start && s.start >= isoDate(new Date()) ? s.start : isoDate(tomorrow);
  $("#start-date").value = start;
  $("#sched-time").value = s.registered && s.time ? s.time : "09:00";
  document.querySelector(`input[name="freq"][value="${s.registered ? s.mode : "daily"}"]`).checked = true;
  setDays(s.registered && s.mode === "weekly" ? s.days : WEEKDAYS);
  const iv = s.registered && s.mode === "interval" ? s.interval : 7;
  const preset = document.querySelector(`input[name="every"][value="${iv}"]`);
  if (preset) preset.checked = true;
  else { document.querySelector('input[name="every"][value="custom"]').checked = true; $("#every-n").value = String(iv); }
  $("#sched-save").textContent = s.registered ? "변경 저장" : "등록하기";
  $("#remove-zone").hidden = !s.registered;
  $("#remove-confirm").hidden = true;
  $("#sched-remove").hidden = false;
  $("#sched-admin").hidden = s.admin !== false;
  $("#sched-error").textContent = "";
  refreshDialog();
  dlg.showModal();
  document.querySelector('input[name="freq"]:checked').focus();
}

function closeSchedule() {
  dlg.close();
  $("#sched-open").focus();
}

async function applySchedule(path, body, doneText) {
  const btns = [$("#sched-save"), $("#remove-yes"), $("#sched-cancel")];
  for (const b of btns) b.disabled = true;
  $("#sched-save").setAttribute("aria-busy", "true");
  $("#sched-error").textContent = "";
  try {
    renderSchedulePanel(await api(path, body));
    closeSchedule();
    $("#sched-note").textContent = doneText;
    setTimeout(() => { $("#sched-note").textContent = ""; }, 6000);
  } catch (e) {
    $("#sched-error").textContent = e.message;
  } finally {
    for (const b of btns) b.disabled = false;
    $("#sched-save").setAttribute("aria-busy", "false");
    refreshDialog();
  }
}

$("#sched-open").addEventListener("click", openSchedule);
$("#sched-close").addEventListener("click", closeSchedule);
$("#sched-cancel").addEventListener("click", closeSchedule);
dlg.addEventListener("cancel", (e) => { e.preventDefault(); closeSchedule(); });
dlg.addEventListener("click", (e) => { if (e.target === dlg) closeSchedule(); }); // click on the backdrop
$("#sched-form").addEventListener("input", refreshDialog);
$("#sched-form").addEventListener("change", refreshDialog);
$("#sched-days").addEventListener("click", (e) => {
  const b = e.target.closest("[data-day]");
  if (!b) return;
  b.setAttribute("aria-pressed", String(b.getAttribute("aria-pressed") !== "true"));
  refreshDialog();
});
document.querySelector(".quick").addEventListener("click", (e) => {
  const b = e.target.closest("[data-preset]");
  if (!b) return;
  setDays(b.dataset.preset === "weekend" ? WEEKEND : WEEKDAYS);
  refreshDialog();
});
document.querySelector('input[name="every"][value="custom"]').addEventListener("change", () => $("#every-n").focus());
$("#sched-form").addEventListener("submit", (e) => {
  e.preventDefault();
  if (refreshDialog()) return;
  const registered = state.schedule?.registered;
  applySchedule("/api/schedule", formPlan(), registered ? "자동 점검 일정을 바꿨어요." : "자동 점검을 등록했어요.");
});
$("#sched-remove").addEventListener("click", () => {
  $("#sched-remove").hidden = true;
  $("#remove-confirm").hidden = false;
  $("#remove-no").focus();
});
$("#remove-no").addEventListener("click", () => {
  $("#remove-confirm").hidden = true;
  $("#sched-remove").hidden = false;
  $("#sched-remove").focus();
});
$("#remove-yes").addEventListener("click", () => applySchedule("/api/schedule/remove", {}, "자동 점검을 껐어요."));

// ---------- ledger (signature) ----------
function renderLedger() {
  const rows = state.ledger.filter((r) => state.filter === "all" || r.status === state.filter);
  const wrap = $("#ledger");
  if (!state.ledger.length) { wrap.replaceChildren(el("p", { class: "state", text: "점검 세부 내용이 비어 있어요. 수집(python -B -m src.collect)을 먼저 돌려 주세요." })); return; }
  if (!rows.length) { wrap.replaceChildren(el("p", { class: "state", text: "이 상태의 프로그램은 없어요." })); return; }
  const table = el("table");
  table.append(el("caption", { class: "visually-hidden", text: "프로그램별 상태와 근거" }));
  const head = el("tr");
  for (const [h, cls] of [["프로그램", ""], ["상태", ""], ["마지막 사용", ""], ["근거", ""], ["실행 횟수", "num"]]) {
    head.append(el("th", cls ? { scope: "col", class: cls, text: h } : { scope: "col", text: h }));
  }
  table.append(el("thead", {}, head));
  const body = el("tbody");
  for (const r of rows) {
    const name = el("td", {}, document.createTextNode(r.name));
    if (r.status === "on_hold") name.append(el("span", { class: "detail", text: r.detail || REASON_KO[r.reason] || "보류" }));
    body.append(el("tr", { "data-status": r.status }, name,
      el("td", {}, statusWord(r.status)),
      el("td", { class: "num-left", text: r.last_use ? r.last_use.slice(0, 10) : "기록 없음" }),
      el("td", { text: SOURCE_KO[r.source] || "없음" }),
      el("td", { class: "num", text: r.run_count != null ? String(r.run_count) : "" })));
  }
  table.append(body);
  wrap.replaceChildren(table);
}

$("#filters").addEventListener("click", (e) => {
  const b = e.target.closest("[data-filter]");
  if (!b) return;
  state.filter = b.dataset.filter;
  for (const k of document.querySelectorAll("[data-filter]")) k.setAttribute("aria-pressed", String(k === b));
  history.replaceState(null, "", state.filter === "all" ? "#ledger" : `#ledger?status=${state.filter}`);
  renderLedger();
});

// ---------- tabs (state lives in the URL hash) ----------
function showTab() {
  const [view, query] = location.hash.slice(1).split("?");
  const ledger = view === "ledger";
  $("#view-chat").hidden = ledger;
  $("#view-ledger").hidden = !ledger;
  $("#tab-chat").setAttribute("aria-selected", String(!ledger));
  $("#tab-ledger").setAttribute("aria-selected", String(ledger));
  const f = new URLSearchParams(query || "").get("status");
  if (ledger && f && f !== state.filter && STATUS_KO[f]) {
    state.filter = f;
    for (const k of document.querySelectorAll("[data-filter]")) k.setAttribute("aria-pressed", String(k.dataset.filter === f));
    renderLedger();
  }
}
window.addEventListener("hashchange", showTab);

// ---------- chat ----------
function addMessage(who, text, opts = {}) {
  $("#chat-empty")?.remove();
  const m = el("article", { class: `msg msg--${who}${opts.error ? " msg--error" : ""}${opts.pending ? " msg--pending" : ""}` },
    el("span", { class: "msg__who", text: who === "user" ? "나" : "도우미" }));
  m.append(who === "user" ? el("div", { class: "msg__body", text }) : renderMarkdown(text));
  if (opts.table?.length) m.append(resultTable(opts.table));
  if (opts.sources?.length) {
    const ul = el("ul", { class: "sources" });
    for (const s of opts.sources) ul.append(el("li", {}, document.createTextNode("출처 "), el("code", { text: s.path }), s.section ? document.createTextNode(` ${s.section}`) : null));
    m.append(ul);
  }
  $("#log").append(m);
  m.scrollIntoView({ block: "end" });
  return m;
}

function resultTable(rows) {
  const t = el("table");
  const head = el("tr");
  for (const h of ["항목", "작업", "결과", "이유"]) head.append(el("th", { scope: "col", text: h }));
  t.append(el("thead", {}, head));
  const b = el("tbody");
  for (const r of rows) b.append(el("tr", {}, ...["항목", "작업", "결과", "이유"].map((k) => el("td", { text: r[k] || "" }))));
  t.append(b);
  return el("div", { class: "result-table" }, t);
}

function setBusy(on) {
  state.busy = on;
  const pending = Boolean(state.pendingThread);
  $("#q").disabled = on || pending;
  $("#send").disabled = on || pending;
  $("#send").setAttribute("aria-busy", String(on));
  $("#new-chat").disabled = on || pending;
  for (const b of document.querySelectorAll("[data-ask]")) b.disabled = on || pending;
  syncSourceLock();
}

// ---------- data switch: eval snapshot or this PC (POST /api/source) ----------
function syncSourceLock() {
  // no switching while an answer or an approval is open: they belong to the data they were made from
  $("#source").disabled = state.busy || Boolean(state.pendingThread) || state.switching || !state.source;
}

function startFresh(note) {
  state.threadId = newId();
  $("#log").replaceChildren(el("div", { class: "empty", id: "chat-empty" },
    el("h1", { text: "어떤 프로그램과 라이선스를 확인할까요?" }),
    el("p", { text: note })));
}

async function switchSource(src) {
  if (src === state.source) return;
  state.switching = true;
  syncSourceLock();
  const meta = $("#meta");
  meta.textContent = src === "live" && !state.liveAsOf
    ? "내 PC를 처음 수집하고 있어요. 15초쯤 걸려요."
    : "데이터를 바꾸고 있어요.";
  try {
    const s = await api("/api/source", { source: src });
    renderSummary(s);
    state.ledger = s.ledger;
    renderLedger();
    startFresh(src === "live"
      ? `내 PC 데이터(${s.as_of.slice(0, 16).replace("T", " ")} 수집)로 바꿨어요. 새 대화로 시작해요.`
      : "평가 스냅샷(기준일 고정)으로 바꿨어요. 새 대화로 시작해요.");
  } catch (e) {
    document.querySelector(`input[name="source"][value="${state.source}"]`).checked = true;
    meta.textContent = e.message;
  } finally {
    state.switching = false;
    syncSourceLock();
  }
}

$("#source").addEventListener("change", (e) => {
  if (e.target.name === "source") switchSource(e.target.value);
});

async function ask(question) {
  if (state.busy || state.pendingThread || !question.trim()) return;
  addMessage("user", question);
  const wait = addMessage("bot", "확인하고 있어요", { pending: true });
  setBusy(true);
  try {
    const r = await api("/api/query", { question, thread_id: state.threadId });
    wait.remove();
    addMessage("bot", r.text, { sources: r.sources });
    if (r.interrupted && r.approval) showApproval(r.thread_id, r.approval);
  } catch (e) {
    wait.remove();
    addMessage("bot", e.message, { error: true });
  } finally {
    setBusy(false);
  }
}

$("#composer").addEventListener("submit", (e) => {
  e.preventDefault();
  const q = $("#q").value;
  $("#q").value = "";
  ask(q);
});
$("#q").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); $("#composer").requestSubmit(); }
});
$("#log").addEventListener("click", (e) => {
  const b = e.target.closest("[data-ask]");
  if (b) ask(b.dataset.ask);
});
$("#new-chat").addEventListener("click", () => {
  startFresh("새 대화를 시작했어요. 앞 대화는 기억하지 않아요.");
  $("#q").focus();
});

// ---------- approval (interrupt / resume, once) ----------
function showApproval(threadId, payload) {
  state.pendingThread = threadId;
  const items = $("#approval-items");
  items.replaceChildren(...(payload.candidates || []).map((c) => {
    const ev = c.evidence || {};
    return el("label", { class: "pick" },
      el("input", { type: "checkbox", name: "pick", value: c.id }),
      el("span", {}, document.createTextNode(c.name),
        el("small", { text: `마지막 사용 ${ev.last_use ? ev.last_use.slice(0, 10) : "기록 없음"}, ${c.kind === "file" ? "휴지통으로" : "공식 제거 프로그램으로"}` })));
  }));
  // say before the click what the click will do: real change, plan only, or example data
  const real = state.mode === "live" && state.source === "live";
  $("#approval-mode").textContent = state.source !== "live"
    ? "지금은 평가용 예시 데이터예요. 승인해도 내 PC는 바뀌지 않고 계획만 보여드려요."
    : real ? "실제 실행이 켜져 있어요. 승인하면 바로 처리해요."
      : "승인해도 실제로 지우지는 않고, 처리할 내용만 보여드려요.";
  $("#approval-mode").dataset.real = String(real);
  $("#approve").textContent = real ? "선택 항목 정리하기" : "선택 항목 계획 보기";
  $("#approve").disabled = true;
  const card = $("#approval");
  $("#log").append(card); // right under the answer that asked for it, where the eye already is
  card.hidden = false;
  setBusy(false);
  card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  items.querySelector("input")?.focus();
}

$("#approval-items").addEventListener("change", () => {
  $("#approve").disabled = !document.querySelector('input[name="pick"]:checked');
});

async function resume(ids) {
  const tid = state.pendingThread;
  if (!tid) return;
  state.pendingThread = null; // the panel goes away at once: one resume per approval
  const card = $("#approval");
  card.hidden = true;
  document.body.append(card); // out of the log, so a new chat does not wipe it
  addMessage("user", ids.length ? `선택한 ${ids.length}개 승인` : "취소");
  const wait = addMessage("bot", "처리하고 있어요", { pending: true });
  setBusy(true);
  try {
    const r = await api("/api/resume", { thread_id: tid, ids });
    wait.remove();
    addMessage("bot", r.text, { table: r.table, sources: r.sources });
    if (r.interrupted && r.approval) showApproval(tid, r.approval);
    loadSummary();
  } catch (e) {
    wait.remove();
    addMessage("bot", e.message, { error: true });
  } finally {
    setBusy(false);
  }
}

$("#approval-form").addEventListener("submit", (e) => {
  e.preventDefault();
  resume([...document.querySelectorAll('input[name="pick"]:checked')].map((i) => i.value));
});
$("#cancel").addEventListener("click", () => resume([]));

// ---------- screen skin: Dusk (dark, default) or Refract (light); web/skin.js applies it before paint ----------
function syncSkinButton() {
  const refract = document.documentElement.dataset.theme === "refract";
  $("#skin").setAttribute("aria-label", refract ? "어두운 화면(Dusk)으로 바꾸기" : "밝은 화면(Refract)으로 바꾸기");
  $("#skin").setAttribute("aria-pressed", String(refract));
}
$("#skin").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "refract" ? "dusk" : "refract";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("steward-skin", next); } catch (e) { /* storage blocked: this visit only */ }
  syncSkinButton();
});
syncSkinButton();

showTab();
loadSummary();
loadSchedule();
