// AgentContent web UI. Vanilla JS; every piece of run data (titles and text pulled from news sites) is put in
// the page with textContent, never innerHTML, so a crafted article cannot inject markup.
"use strict";

const PHASES = ["discover", "research", "write", "verify", "produce", "publish"];
const PHASE_VI = {discover: "Tìm trend", research: "Nghiên cứu", write: "Viết kịch bản", verify: "Kiểm chứng",
                  produce: "Dựng video", publish: "Đăng"};
const STATUS_VI = {ok: "Hoàn thành", failed: "Lỗi", running: "Đang chạy", stopped: "Dừng giữa chừng", empty: "Trống"};
const $ = (sel) => document.querySelector(sel);

// Source URLs come from web pages and the model: only http(s) may become a link (no javascript:, data: ...).
function safeUrl(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (key === "style") el.style.cssText = value;  // CSSOM: allowed by the CSP, unlike a style attribute
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: {"Content-Type": "application/json", "X-Requested-With": "agentcontent"}};
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function toast(message, kind = "info") {
  const el = h("div", {class: `toast ${kind}`}, message);
  document.body.append(el);
  setTimeout(() => el.remove(), 5000);
}

const fmt = {
  pct: (v) => (v === null || v === undefined ? "–" : `${Math.round(v * 100)}%`),
  num: (v) => (v === null || v === undefined ? "–" : Number(v).toLocaleString("vi-VN", {maximumFractionDigits: 1})),
  time: (ts) => (ts || "").slice(11, 19),
  runDate: (id) => { const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})/.exec(id); return m ? `${m[3]}/${m[2]} ${m[4]}:${m[5]}` : id; },
};

// ---------------------------------------------------------------------------------------- tabs
const state = {tab: "dashboard", status: null, liveRun: null, liveNext: 0, liveEvents: [], selectedRun: null,
               runningJob: null, chatJob: null, chatNext: 0};

function showTab(name) {
  state.tab = name;
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((s) => s.classList.toggle("active", s.id === name));
  if (name === "runs") loadRuns();
  if (name === "eval") loadEval();
  if (name === "config") loadConfig();
  history.replaceState(null, "", `#${name}`);
}
document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

// ---------------------------------------------------------------------------------------- status
function card(title, value, detail, tone, action) {
  return h("div", {class: `card tone-${tone}`}, h("span", {class: "cardtitle"}, title), h("b", {}, value),
           h("small", {}, detail), action || null);
}

function renderCards(s) {
  const m = s.model, t = s.tiktok, a = s.archive, p = s.profile;
  const modelTone = m.reachable && m.installed !== false ? "good" : m.reachable ? "warn" : "bad";
  const modelDetail = !m.reachable ? "Không kết nối được Ollama: hãy mở Ollama"
    : m.installed === false ? "Chưa tải model; lần chạy đầu sẽ tự tải" : `${m.provider} · sẵn sàng`;
  const login = h("button", {class: "ghost small", onclick: startTikTokLogin}, t.connected ? "Đăng nhập lại" : "Kết nối TikTok");
  $("#cards").replaceChildren(
    card("Model", m.name, modelDetail, modelTone),
    card("TikTok", t.connected ? "Đã kết nối" : "Chưa kết nối",
         t.connected ? `Token tự làm mới · còn ${t.days_left} ngày · ${t.scope}` : "Cần đăng nhập một lần", t.connected ? "good" : "warn", login),
    card("Kho báo local", a.available ? `${a.megabytes} MB` : "Chưa có",
         a.available ? "SQLite FTS5 cho tool search_archive" : "Tạo bằng: python -m agentcontent index-archive", a.available ? "good" : "muted"),
    card("Kênh", p.channel, `${p.niches.join(" · ")} · ${p.seconds[0]}–${p.seconds[1]}s · đăng: ${p.mode}`, "accent"),
  );
}

function renderJob(job) {
  const chip = $("#jobchip");
  if (!job) { chip.className = "jobchip idle"; chip.textContent = "Rảnh"; return; }
  const seconds = Math.round(((job.finished || Date.now() / 1000) - job.started));
  const label = job.status === "running" ? `⏳ ${job.label} · ${seconds}s`
    : job.status === "done" ? `✓ Xong: ${job.label}` : `✗ Lỗi: ${job.label}`;
  chip.className = `jobchip ${job.status}`;
  chip.textContent = label;
  chip.title = job.error || "";
  if (state.runningJob === job.id && job.status !== "running") onJobFinished(job);
  state.runningJob = job.status === "running" ? job.id : null;
  if (job.run_id && (job.kind === "run" || job.kind === "publish") && state.liveRun !== job.run_id) startLive(job.run_id);
}

function onJobFinished(job) {
  if (job.status === "failed") toast(job.error || "Việc bị lỗi", "bad");
  else if (job.kind === "run") toast(job.result && job.result.ok ? "Quy trình xong: mở tab Kết quả để xem video" : "Quy trình kết thúc, có chủ đề lỗi", job.result && job.result.ok ? "good" : "warn");
  else if (job.kind === "publish") toast(`Đăng: ${publishLabel(job.result)}`, "good");
  else if (job.kind === "tiktok_login") toast(`Đã kết nối kênh ${job.result.name}`, "good");
  if (state.tab === "runs") loadRuns(true);
}

let approvalShown = null;
function renderApprovals(list) {
  const dialog = $("#approval");
  if (!list.length) { if (dialog.open) dialog.close(); approvalShown = null; return; }
  const req = list[0];
  if (approvalShown === req.id) return;
  approvalShown = req.id;
  $("#apptool").textContent = req.tool;
  $("#appdesc").textContent = req.description;
  $("#appargs").textContent = JSON.stringify(req.arguments, null, 2);
  dialog.showModal();
}
async function answerApproval(allowed) {
  try { await api("/api/approve", {id: approvalShown, allowed}); } catch (e) { toast(e.message, "bad"); }
  $("#approval").close();
}
$("#appallow").addEventListener("click", () => answerApproval(true));
$("#appdeny").addEventListener("click", () => answerApproval(false));
$("#approval").addEventListener("cancel", (e) => e.preventDefault());

async function pollStatus() {
  try {
    const s = await api("/api/status");
    state.status = s;
    renderCards(s);
    renderJob(s.job);
    renderApprovals(s.approvals);
  } catch (e) {
    $("#jobchip").className = "jobchip failed";
    $("#jobchip").textContent = "Mất kết nối máy chủ";
  }
}

async function startTikTokLogin() {
  try { await api("/api/tiktok-login", {}); toast("Trình duyệt sẽ mở trang đăng nhập TikTok", "info"); pollStatus(); }
  catch (e) { toast(e.message, "bad"); }
}

// ---------------------------------------------------------------------------------------- run + live log
$("#runform").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = new FormData(event.target);
  try {
    await api("/api/run", {topic: form.get("topic"), count: Number(form.get("count")), until: form.get("until")});
    toast("Đã bắt đầu chạy agent", "info");
    state.liveRun = null;
    pollStatus();
  } catch (e) { toast(e.message, "bad"); }
});

function startLive(runId) {
  state.liveRun = runId; state.liveNext = 0; state.liveEvents = [];
  $("#live").hidden = false;
  $("#liverun").textContent = runId;
  $("#livelog").replaceChildren();
  $("#liveopen").onclick = (e) => { e.preventDefault(); state.selectedRun = runId; showTab("runs"); };
}

async function pollLive() {
  if (!state.liveRun) return;
  try {
    const data = await api(`/api/runs/${encodeURIComponent(state.liveRun)}/events?after=${state.liveNext}`);
    state.liveNext = data.next;
    if (!data.events.length) return;
    state.liveEvents.push(...data.events);
    const log = $("#livelog");
    const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    data.events.forEach((e) => log.append(eventRow(e)));
    if (stick) log.scrollTop = log.scrollHeight;
    $("#stepper").replaceChildren(stepper(state.liveEvents));
  } catch (e) { /* run folder not created yet */ }
}

function stepper(events) {
  // Phase state per scope: "run" for discover, "topic-N" for the rest (from the phase workspace path).
  const scopes = new Map();
  for (const e of events) {
    if (e.event !== "phase_start" && e.event !== "phase_end") continue;
    const scope = e.phase === "discover" ? "run" : ((e.workspace || "").match(/topic-\d+/) || ["topic"])[0];
    if (!scopes.has(scope)) scopes.set(scope, {});
    scopes.get(scope)[e.phase] = e.event === "phase_start" ? "active" : (e.status === "ok" ? "done" : "fail");
  }
  const discover = (scopes.get("run") || {}).discover || "todo";
  const topics = [...scopes.keys()].filter((k) => k !== "run");
  if (!topics.length) topics.push("topic-1");
  return h("div", {class: "steps"}, topics.map((topic) => h("div", {class: "steprow"},
    h("span", {class: "steplabel"}, topic),
    PHASES.map((p) => {
      const st = p === "discover" ? discover : ((scopes.get(topic) || {})[p] || "todo");
      return h("span", {class: `step ${st}`}, h("i", {}), PHASE_VI[p]);
    }))));
}

function eventRow(e) {
  const time = h("span", {class: "t"}, fmt.time(e.ts));
  switch (e.event) {
    case "phase_start": return h("div", {class: "ev phase"}, time, `══ Bắt đầu ${PHASE_VI[e.phase] || e.phase} ══`);
    case "phase_end": return h("div", {class: `ev phase ${e.status}`}, time,
      `══ ${PHASE_VI[e.phase] || e.phase}: ${e.status === "ok" ? "xong" : "lỗi"} (${e.seconds}s) ${e.error || ""} ══`);
    case "model_turn": return h("div", {class: "ev model"}, time, "🤖 ", e.content || "",
      e.tool_calls.map((c) => h("code", {class: "call"}, `${c.name}(${c.arguments})`)),
      h("span", {class: "meta"}, ` ${e.tokens} tok · ${Number(e.latency).toFixed(1)}s`));
    case "tool_result": return h("div", {class: `ev tool ${e.ok ? "ok" : "fail"}`}, time, e.ok ? "✓ " : "✗ ",
      h("b", {}, e.name), ": ", e.content);
    case "structured_output": return h("div", {class: `ev info ${e.ok ? "" : "fail"}`}, time,
      `Output có cấu trúc (${e.phase}, lần ${e.attempt}): ${e.ok ? "hợp lệ" : (e.errors || []).join("; ")}`);
    case "error": return h("div", {class: "ev fail"}, time, "⚠ ", e.message);
    default: return h("div", {class: "ev info"}, time, e.message || e.event);
  }
}

// ---------------------------------------------------------------------------------------- runs
async function loadRuns(keep) {
  const runs = await api("/api/runs").catch((e) => { toast(e.message, "bad"); return []; });
  $("#runlist").replaceChildren(...(runs.length ? runs.map((r) => h("button", {
    class: `runitem ${r.id === state.selectedRun ? "sel" : ""}`, onclick: () => { state.selectedRun = r.id; loadRuns(); }},
    h("span", {class: `dot ${r.status}`}), h("div", {},
      h("b", {}, r.topics.map((t) => t.query).join(" · ") || "(chưa có chủ đề)"),
      h("small", {}, `${fmt.runDate(r.id)} · ${STATUS_VI[r.status] || r.status}${r.topics.some((t) => t.video) ? " · 🎬" : ""}`))))
    : [h("p", {class: "hint"}, "Chưa có lượt chạy nào.")]));
  if (!state.selectedRun && runs.length) state.selectedRun = runs[0].id;
  if (state.selectedRun && !(keep && $("#rundetail").dataset.run === state.selectedRun)) loadRun(state.selectedRun);
}

async function loadRun(runId) {
  const box = $("#rundetail");
  box.dataset.run = runId;
  let run;
  try { run = await api(`/api/runs/${encodeURIComponent(runId)}`); }
  catch (e) { box.replaceChildren(h("div", {class: "panel empty"}, e.message)); return; }
  const header = h("div", {class: "panel runhead"}, h("h2", {}, `Lượt chạy ${runId}`),
    (run.summary || []).filter((x) => x.error).map((x) => h("p", {class: "bad"}, `${x.topic}: ${x.error}`)),
    h("button", {class: "ghost small", onclick: () => showTranscript(runId)}, "Xem transcript từng bước"),
    h("div", {id: "transcript"}));
  box.replaceChildren(header, ...(run.details.length ? run.details.map((d) => topicView(runId, d))
    : [h("div", {class: "panel empty"}, "Run này chưa qua phase discover.")]));
}

const TIKTOK_VI = {SEND_TO_USER_INBOX: "đã gửi nháp vào hộp thư TikTok", PUBLISH_COMPLETE: "đã đăng công khai",
                   PROCESSING_UPLOAD: "TikTok đang xử lý", PROCESSING_DOWNLOAD: "TikTok đang xử lý", skipped: "không gửi được"};
function publishLabel(p) {
  if (!p) return "Chưa đăng";
  if (!p.tiktok) return "Đã xuất file local (chưa gửi TikTok)";
  const t = p.tiktok;
  return `TikTok: ${TIKTOK_VI[t.status] || t.status}${t.reason ? " (" + t.reason + ")" : ""}`;
}

function topicView(runId, d) {
  const passages = {};
  d.sources.forEach((s) => Object.entries(s.passages).forEach(([id, text]) => { passages[id] = {text, source: s}; }));
  const chip = (pid) => h("button", {class: "chip", title: (passages[pid] || {}).text || pid,
    onclick: () => showPassage(pid, passages[pid])}, pid);
  const unchecked = new Set(d.unchecked_sourced_lines || []);
  const firstIssues = new Set(d.problems.filter((p) => p.attempt === 0).map((p) => p.part));

  const progress = h("div", {class: "phasebar"}, PHASES.slice(1).map((p) =>
    h("span", {class: d.phases.includes(p) ? "on" : ""}, PHASE_VI[p])));

  const media = h("div", {class: "media"},
    d.files["video.mp4"] ? h("video", {src: d.files["video.mp4"], controls: true, preload: "metadata", playsinline: true})
      : h("div", {class: "novideo"}, "Chưa có video"),
    d.script ? h("div", {class: "caption"}, h("b", {}, d.script.title), h("p", {}, d.script.caption),
      h("p", {class: "tags"}, (d.script.hashtags || []).join(" "))) : null,
    d.produce ? h("small", {}, `${d.produce.seconds}s · ${d.produce.cues} dòng phụ đề · ${d.produce.images} ảnh nền`) : null,
    h("div", {class: "publish"}, h("span", {}, publishLabel(d.publish)),
      d.files["video.mp4"] ? h("button", {class: "primary small", onclick: () => publishTopic(runId, d.index)}, "Đăng lên TikTok…") : null));

  function scriptList(items, issues, draft) {
    return h("ol", {class: "script"}, items.map((line, i) => {
      const marked = issues.has(line.part);
      const hint = draft ? "Cảnh báo ở lần kiểm tra đầu" : "Thiếu phán quyết của mô hình";
      return h("li", {class: marked ? "warn" : "neutral"},
        h("span", {class: "part"}, i === 0 ? "HOOK" : "Câu " + i),
        h("p", {}, line.text), h("div", {class: "chips"}, (line.sources || []).map(chip)),
        marked ? h("small", {}, hint) : null);
    }));
  }
  const lines = d.lines.length ? scriptList(d.lines, unchecked, false)
    : h("p", {class: "hint"}, d.draft ? "Có bản viết nhưng chưa có kịch bản sau kiểm tra." : "Chưa viết kịch bản.");
  const before = d.draft_lines && d.draft_lines.length ? h("details", {class: "before-script"},
    h("summary", {}, "Xem bản nháp trước Verify (" + d.draft_lines.length + " câu)"),
    scriptList(d.draft_lines, firstIssues, true)) : null;

  const checks = d.problems.length ? h("details", {class: "problems"},
    h("summary", {}, `Đã ghi nhận ${d.problems.length} cảnh báo qua các vòng kiểm tra`),
    h("ul", {}, d.problems.map((p) => h("li", {}, `Lần ${p.attempt} · ${p.part}: ${p.reason || p.problem || JSON.stringify(p)}`))))
    : (d.script && !d.judge_incomplete ? h("p", {class: "hint"}, "Không có cảnh báo nào được ghi nhận.") : null);

  const research = d.research ? h("div", {},
    h("p", {}, d.research.summary),
    h("ul", {}, (d.research.key_points || []).map((k) => h("li", {}, typeof k === "string" ? k : (k.point || k.text || JSON.stringify(k))))),
    d.research.stats ? h("small", {class: "hint"}, `Agent: ${d.research.stats.steps ?? "?"} bước · ${d.research.stats.tool_calls ?? "?"} lệnh gọi tool · ${fmt.num(d.research.stats.seconds)}s`) : null) : null;

  const notes = d.notes.length ? h("details", {}, h("summary", {}, `${d.notes.length} ghi chú có trích dẫn`),
    h("ul", {class: "notes"}, d.notes.map((n) => h("li", {}, n.claim, " ", h("span", {class: "chips"}, (n.passage_ids || []).map(chip)))))) : null;

  const sources = h("ul", {class: "sources"}, d.sources.map((s) => h("li", {class: s.cited ? "cited" : ""},
    h("span", {class: "sid"}, s.id), h("a", {href: safeUrl(s.url), target: "_blank", rel: "noopener noreferrer"}, s.title || s.url),
    h("small", {}, ` ${s.domain || ""} ${s.published ? "· " + s.published.slice(0, 10) : ""} ${s.cited ? "· được trích" : ""}`))));

  return h("article", {class: "panel topic"},
    h("div", {class: "topichead"}, h("h2", {}, `#${d.index} ${d.topic.query || ""}`), progress),
    d.topic.angle ? h("p", {class: "angle"}, `Góc khai thác: ${d.topic.angle}`) : null,
    h("div", {class: "topicgrid"}, media, h("div", {},
      h("h3", {}, "Kịch bản sau kiểm tra tự động", d.estimated_seconds ? h("small", {}, ` ~${Math.round(d.estimated_seconds)}s`) : null),
      d.judge_incomplete ? h("p", {class: "hint", role: "alert"}, "Giám khảo thiếu kết quả. Hãy kiểm tra từng đoạn dẫn trước khi sử dụng.") : null,
      d.script ? h("p", {class: "hint"}, "Mở từng mã đoạn để đối chiếu chủ thể, số liệu, thời gian và các ý trong câu.") : null,
      d.script && d.unchecked_sourced_lines == null ? h("p", {class: "hint"},
        "Lượt chạy cũ không lưu trạng thái chấm của từng câu.") : null,
      lines, before, checks,
      research ? h("h3", {}, "Tóm tắt nghiên cứu") : null, research, notes,
      h("h3", {}, `Nguồn (${d.sources.length})`), sources)));
}

function showPassage(pid, entry) {
  $("#passtitle").textContent = entry ? `${pid} · ${entry.source.domain || ""}` : pid;
  $("#passtext").textContent = entry ? entry.text : "Không tìm thấy đoạn nguồn này.";
  const link = $("#passlink");
  link.textContent = entry ? entry.source.title || entry.source.url : "";
  link.href = (entry && safeUrl(entry.source.url)) || "#";
  $("#passage").showModal();
}
$("#passclose").addEventListener("click", () => $("#passage").close());

async function publishTopic(runId, index) {
  try {
    await api("/api/publish", {run_id: runId, topic: index});
    toast("Đang chuẩn bị đăng. Một hộp xin phép sẽ hiện ra.", "info");
    pollStatus();
  } catch (e) { toast(e.message, "bad"); }
}

async function showTranscript(runId) {
  const box = $("#transcript");
  box.replaceChildren(h("p", {class: "hint"}, "Đang tải…"));
  const all = [];
  let next = 0;
  for (;;) {
    const data = await api(`/api/runs/${encodeURIComponent(runId)}/events?after=${next}`);
    all.push(...data.events);
    if (!data.events.length || data.next === next) break;
    next = data.next;
  }
  const turns = all.filter((e) => e.event === "model_turn");
  const tokens = turns.reduce((sum, e) => sum + (e.tokens || 0), 0);
  const tools = all.filter((e) => e.event === "tool_result");
  box.replaceChildren(
    h("p", {class: "hint"}, `${all.length} sự kiện · ${turns.length} lượt model · ${tools.length} lệnh gọi tool (${tools.filter((t) => !t.ok).length} lỗi) · ${fmt.num(tokens)} token`),
    h("div", {class: "log tall"}, all.map(eventRow)));
}

// ---------------------------------------------------------------------------------------- chat
function addMessage(role, text, meta) {
  const el = h("div", {class: `msg ${role}`}, h("div", {class: "bubble"}, text), meta ? h("small", {}, meta) : null);
  $("#messages").append(el);
  el.scrollIntoView({block: "end"});
}

let chatNew = false;
$("#chatnew").addEventListener("click", () => { chatNew = true; $("#messages").replaceChildren(); toast("Cuộc trò chuyện mới", "info"); });
$("#chatform").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = event.target.message;
  const message = input.value.trim();
  if (!message) return;
  try {
    const job = await api("/api/chat", {message, new: chatNew});
    chatNew = false;
    input.value = "";
    addMessage("user", message);
    state.chatJob = job.id; state.chatNext = 0;
    $("#chatlive").hidden = false;
    $("#chatlive").replaceChildren(h("div", {class: "ev info"}, "Agent đang làm việc…"));
  } catch (e) { toast(e.message, "bad"); }
});

async function pollChat() {
  const job = state.status && state.status.job;
  if (!state.chatJob || !job || job.id !== state.chatJob) return;
  if (job.run_id) {
    const data = await api(`/api/runs/${encodeURIComponent(job.run_id)}/events?after=${state.chatNext}`).catch(() => null);
    if (data) {
      if (state.chatNext === 0 && data.next > 0) { // skip earlier turns of this conversation
        state.chatNext = data.next;
      } else {
        state.chatNext = data.next;
        data.events.filter((e) => e.event === "model_turn" || e.event === "tool_result")
          .forEach((e) => $("#chatlive").append(eventRow(e)));
      }
    }
  }
  if (job.status === "running") return;
  state.chatJob = null;
  $("#chatlive").hidden = true;
  if (job.status === "failed") return addMessage("agent", `Lỗi: ${job.error}`);
  const r = job.result;
  addMessage("agent", r.answer || `(không có câu trả lời: ${r.error || r.status})`,
             `${r.steps} bước · ${r.tool_calls} lệnh gọi tool · ${fmt.num(r.tokens)} token · ${r.seconds}s`);
}

// ---------------------------------------------------------------------------------------- eval
const EVAL_COLUMNS = [
  ["model", "Model", (v) => v], ["completed", "Hoàn thành", (v, r) => `${v}/${r.tasks}`],
  ["write_steps", "Lượt gọi (Write)", fmt.num], ["invalid_outputs", "Output không đạt", fmt.num],
  ["tokens", "Token", fmt.num], ["seconds", "Giây", fmt.num], ["lines", "Số câu", fmt.num],
  ["static_supported", "Qua kiểm tra tĩnh", fmt.pct], ["judged_supported", "Qua bộ chấm", fmt.pct]];

async function loadEval() {
  const reports = await api("/api/eval").catch((e) => { toast(e.message, "bad"); return []; });
  if (!reports.length) {
    $("#evalbody").replaceChildren(h("div", {class: "panel empty"}, "Chưa có kết quả đánh giá. Chạy: python -m agentcontent eval --models qwen3:4b-instruct qwen3:1.7b --baseline"));
    return;
  }
  $("#evalbody").replaceChildren(...reports.map((rep, i) => h("div", {class: "panel"},
    h("h2", {}, i === 0 ? "Đánh giá mới nhất " : "Đánh giá ", h("span", {class: "mono"}, rep.id)),
    h("p", {class: "hint"}, `${rep.tasks.length} task cố định (evidence đóng băng, chạy lại được) · giám khảo: ${rep.judge || "?"}`),
    h("div", {class: "bars"}, rep.summary.map((row) => h("div", {class: "barrow"},
      h("span", {class: "barname"}, row.model),
      barCell("Hoàn thành", row.tasks ? row.completed / row.tasks : null),
      barCell("Kiểm tra tĩnh", row.static_supported),
      barCell("Bộ chấm tự động", row.judged_supported)))),
    h("div", {class: "tablewrap"}, h("table", {},
      h("thead", {}, h("tr", {}, EVAL_COLUMNS.map(([, label]) => h("th", {}, label)))),
      h("tbody", {}, rep.summary.map((row) => h("tr", {}, EVAL_COLUMNS.map(([key, , f]) => h("td", {}, f(row[key], row)))))))),
    h("p", {class: "hint"}, "Hoàn thành tùy nhánh chạy. Với 110M chỉ yêu cầu sinh được văn bản. Tỷ lệ là trung bình trên các kịch bản có kết quả, không đo độ chính xác thực tế. Cần đối chiếu độc lập với nguồn."))));
}

function barCell(label, value) {
  const pct = value === null || value === undefined ? 0 : Math.round(value * 100);
  return h("div", {class: "bar"}, h("small", {}, label),
    h("div", {class: "track"}, h("div", {class: "fill", style: `width:${pct}%`})),
    h("span", {}, value === null || value === undefined ? "–" : `${pct}%`));
}

// ---------------------------------------------------------------------------------------- config
async function loadConfig() {
  const data = await api("/api/config").catch((e) => { toast(e.message, "bad"); return null; });
  if (!data) return;
  $("#profiletext").value = data.profile;
  $("#agenttext").textContent = data.agent;
}
$("#saveprofile").addEventListener("click", async () => {
  const msg = $("#profilemsg");
  try {
    await api("/api/config/profile", {text: $("#profiletext").value});
    msg.className = "good"; msg.textContent = "Đã lưu và kiểm tra hợp lệ";
    pollStatus();
  } catch (e) { msg.className = "bad"; msg.textContent = e.message; }
});

// ---------------------------------------------------------------------------------------- start
const initialTab = location.hash.slice(1);
showTab(["dashboard", "runs", "chat", "eval", "config"].includes(initialTab) ? initialTab : "dashboard");
pollStatus();
const timers = [setInterval(pollStatus, 2000), setInterval(pollLive, 1500), setInterval(pollChat, 1500)];

// ---------------------------------------------------------------------------------------- power
// Turning the server on needs UI.cmd (a page cannot start a process); turning it off goes through the API.
$("#power").addEventListener("click", () => {
  const job = state.status && state.status.job;
  const busy = job && job.status === "running";
  $("#shutmsg").textContent = busy
    ? `Agent đang chạy "${job.label}". Tắt bây giờ sẽ dừng việc đó giữa chừng; các phase đã xong vẫn được lưu.`
    : "Máy chủ giao diện sẽ dừng. Kết quả đã chạy vẫn được giữ trong thư mục runs.";
  $("#shutok").textContent = busy ? "Vẫn tắt" : "Tắt";
  $("#shutok").dataset.force = busy ? "1" : "";
  $("#shutdown").showModal();
});
$("#shutcancel").addEventListener("click", () => $("#shutdown").close());
$("#shutok").addEventListener("click", async () => {
  try {
    await api("/api/shutdown", {force: Boolean($("#shutok").dataset.force)});
  } catch (e) {
    $("#shutdown").close();
    toast(e.message, "bad");
    return;
  }
  timers.forEach(clearInterval);
  $("#shutdown").close();
  $("#offline").hidden = false;
});
$("#reconnect").addEventListener("click", () => location.reload());
