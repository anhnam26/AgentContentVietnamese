"use strict";

const $ = id => document.getElementById(id);
const state = {
  selected: new Set(), jobs: new Map(), briefing: null,
  polling: false, pending: new Set(), historyOpen: false
};
const terminal = status => ["completed", "failed", "interrupted", "cancelled"].includes(status);
const labels = {
  queued: "Đang chờ", running: "Đang thực hiện", completed: "Hoàn tất",
  failed: "Không hoàn tất", interrupted: "Đã gián đoạn", cancelled: "Đã dừng",
  process: "Tạo bản tin", daily_draft: "Bản tin theo lịch", prepare: "Tạo bản tin",
  trends: "Cập nhật xu hướng", trends_refresh: "Cập nhật xu hướng",
  refresh_trends: "Cập nhật xu hướng", train: "Huấn luyện", learning: "Học tập",
  collect: "Thu thập nguồn", collecting: "Thu thập nguồn",
  student: "Học sinh viết bản nháp", student_draft: "Học sinh viết bản nháp",
  teacher: "Giáo viên phản biện", teacher_review: "Giáo viên phản biện",
  render: "Dựng video", rendering: "Dựng video", finalize: "Hoàn thiện bản tin",
  distillation: "Teacher distillation", distill: "Teacher distillation",
  idle: "Sẵn sàng", unavailable: "Chưa khả dụng", invalid_format: "Phản hồi chưa hợp lệ",
  unreviewed_draft: "Đã sinh bản viết", generated: "Đã sinh bản viết",
  insufficient_eligible_data: "Chưa đủ mẫu phù hợp để học",
  insufficient_independent_data: "Chưa đủ nhóm sự kiện độc lập",
  activated: "Đã học và sử dụng bản mới", trained_not_activated: "Đã học; giữ bản đang dùng",
  disabled: "Đã tắt học tự động", already_running: "Đang có một vòng học"
};

function el(tag, text, cls) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function label(value) { return labels[value] || value || "Đang chờ cập nhật"; }
function message(value) {
  if (typeof value === "string") return value;
  return value?.message || value?.detail || "Máy chủ chưa cung cấp thông tin chi tiết.";
}
function date(value) {
  if (!value) return "Chưa cập nhật";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? value : parsed.toLocaleString("vi-VN");
}
function elapsed(job) {
  if (!job.created_at) return "";
  const end = terminal(job.status) ? new Date(job.updated_at || job.created_at) : new Date();
  const seconds = Math.max(0, Math.floor((end - new Date(job.created_at)) / 1000));
  return Number.isFinite(seconds) ? ` · ${Math.floor(seconds / 60)} phút ${seconds % 60} giây` : "";
}
function show(text, error = false) {
  const node = $("notice");
  node.className = `notice${error ? " error" : ""}`;
  node.setAttribute("role", error ? "alert" : "status");
  node.textContent = text;
}

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  };
  const response = await fetch(`/api${path}`, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(message(data.detail || data.error || `HTTP ${response.status}`));
  return data;
}

async function action(button, callback) {
  if (button.disabled) return;
  state.pending.add(button.id);
  button.setAttribute("aria-busy", "true");
  syncActions();
  try {
    await callback();
  } catch (error) {
    show(`Chưa thực hiện được: ${error.message}`, true);
  } finally {
    state.pending.delete(button.id);
    button.removeAttribute("aria-busy");
    syncActions();
  }
}

function safeURL(value, local = false) {
  try {
    const url = new URL(value, location.origin);
    if (!["https:", "http:"].includes(url.protocol)) return null;
    if (local && url.origin !== location.origin) return null;
    return url.href;
  } catch { return null; }
}
function link(text, url, local = false) {
  const anchor = el("a", text);
  const safe = safeURL(url, local);
  if (safe) {
    anchor.href = safe;
    if (!local) { anchor.target = "_blank"; anchor.rel = "noopener noreferrer"; }
  }
  return anchor;
}
function syncActions() {
  // A single worker owns these operations. Disable all entry points until it is free.
  const busy = state.pending.size > 0 || [...state.jobs.values()].some(job => !terminal(job.status));
  for (const id of ["start", "refresh", "train", "distill"]) $(id).disabled = busy;
}
function selection() {
  $("selection").textContent = state.selected.size
    ? `Đã chọn ${state.selected.size} / 5 xu hướng. Tất cả sẽ được đưa vào quá trình.`
    : "Chưa chọn — hệ thống tự chọn tối đa 3 xu hướng.";
}

function trendRow(trend, index) {
  const row = el("article", null, "trend");
  const control = el("label", null, "trend-label");
  const checkbox = el("input");
  checkbox.type = "checkbox";
  checkbox.checked = state.selected.has(trend.id);
  checkbox.setAttribute("aria-label", `Chọn ${trend.query}`);
  checkbox.onchange = () => {
    if (checkbox.checked && state.selected.size >= 5) {
      checkbox.checked = false;
      show("Chọn tối đa 5 xu hướng. Bỏ một lựa chọn trước khi thêm xu hướng khác.", true);
      return;
    }
    if (checkbox.checked) state.selected.add(trend.id);
    else state.selected.delete(trend.id);
    selection();
  };
  const content = el("span");
  const started = trend.started_at ? ` · ${date(trend.started_at)}` : "";
  content.append(
    el("span", `${String(index + 1).padStart(2, "0")}  ${trend.query}`, "trend-title"),
    el("span", `${trend.traffic || "Chưa có số lượt tìm kiếm"}${started}`, "trend-meta")
  );
  control.append(checkbox, content);
  row.append(control);
  if (trend.related_news?.length) {
    const news = el("ul", null, "trend-news");
    for (const source of trend.related_news.slice(0, 3)) {
      const item = el("li");
      item.append(link(source.title || source.source || "Đọc nguồn liên quan", source.url));
      news.append(item);
    }
    row.append(news);
  }
  return row;
}
async function trends() {
  try {
    const data = await api("/trends");
    const available = new Set((data.trends || []).map(trend => trend.id));
    state.selected = new Set([...state.selected].filter(id => available.has(id)));
    const box = $("trends");
    box.replaceChildren();
    box.setAttribute("aria-busy", "false");
    $("trend-updated").textContent = `Cập nhật: ${date(data.updated_at)}`;
    if (data.error) box.append(el("p", message(data.error), "job-error"));
    if (!data.trends?.length) {
      box.append(el("p", "Chưa có xu hướng. Nhấn Cập nhật xu hướng để lấy dữ liệu mới.", "empty"));
    }
    (data.trends || []).forEach((trend, index) => box.append(trendRow(trend, index)));
    selection();
  } catch (error) {
    $("trends").setAttribute("aria-busy", "false");
    if (!document.querySelector("#trends input")) {
      $("trends").textContent = "Không tải được xu hướng. Thử Cập nhật xu hướng khi kết nối hoạt động trở lại.";
    }
    show(`Xu hướng: ${error.message}`, true);
  }
}

function jobRow(job) {
  const row = el("article", null, "job");
  const head = el("div", null, "job-head");
  const progress = Math.max(0, Math.min(100, Number(job.progress) || 0));
  head.append(el("strong", `${label(job.kind)} · ${label(job.status)}`), el("span", `${progress}%`));
  row.append(head, el("small", `${label(job.stage)}${elapsed(job)} · ${date(job.updated_at || job.created_at)}`));
  const bar = el("progress");
  bar.max = 100;
  bar.value = progress;
  bar.setAttribute("aria-label", `Tiến độ ${label(job.kind)}`);
  row.append(bar);
  if (job.error) row.append(el("p", message(job.error), "job-error"));
  if (job.status === "interrupted") {
    row.append(el("p", "Tác vụ đã bị gián đoạn. Bạn có thể bắt đầu một quá trình mới.", "caption"));
  }
  if (job.events?.length) {
    const list = el("ol", null, "job-events");
    for (const event of job.events.slice(-4)) {
      const percent = event.progress != null ? ` · ${event.progress}%` : "";
      const time = event.created_at ? ` · ${date(event.created_at)}` : "";
      list.append(el("li", `${label(event.stage)}${percent}${time}`));
    }
    row.append(list);
  }
  return row;
}
function drawJobs() {
  const box = $("jobs");
  const jobs = [...state.jobs.values()].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
  const primary = jobs.find(job => !terminal(job.status)) || jobs[0];
  box.replaceChildren();
  $("job-count").textContent = jobs.length ? `${jobs.length} tác vụ đã lưu` : "";
  if (!primary) box.append(el("p", "Chưa có quá trình nào. Bắt đầu từ danh sách xu hướng bên trái.", "empty"));
  else box.append(jobRow(primary));
  if (jobs.length > 1) {
    const history = disclosure("Các tác vụ trước đó");
    history.open = state.historyOpen;
    history.ontoggle = () => { state.historyOpen = history.open; };
    for (const job of jobs.filter(job => job.id !== primary.id)) history.append(jobRow(job));
    box.append(history);
  }
  syncActions();
}

async function briefingList(selectId) {
  const {briefings = []} = await api("/briefings");
  const select = $("briefings");
  const current = selectId || select.value;
  const options = briefings.map(briefing => [briefing.id, briefing.title || briefing.id]);
  const signature = JSON.stringify(options);
  if (select.dataset.signature !== signature) {
    const placeholder = el("option", "Chọn bản tin đã lưu");
    placeholder.value = "";
    select.replaceChildren(placeholder);
    for (const [id, title] of options) {
      const option = el("option", title);
      option.value = id;
      select.append(option);
    }
    select.dataset.signature = signature;
  }
  select.value = current;
  if (!state.briefing && briefings.length) await openBriefing(briefings[0].id);
}
function disclosure(title) {
  const details = el("details");
  details.append(el("summary", title));
  return details;
}
function finalCopy(briefing) {
  const copy = el("div", null, "final-copy");
  const script = briefing.script || {};
  if (briefing.text || typeof script === "string") {
    copy.append(el("p", briefing.text || script));
    return copy;
  }
  if (script.intro) copy.append(el("p", script.intro));
  for (const item of script.items || []) {
    const article = el("article", null, "script-item");
    article.append(el("h3", item.headline || item.title), el("p", item.narration || item.text || ""));
    copy.append(article);
  }
  if (script.outro) copy.append(el("p", script.outro));
  if (!copy.childElementCount) copy.append(el("p", briefing.narration || "Bản tin chưa có văn bản hoàn chỉnh."));
  return copy;
}
function videoPane(briefing) {
  const media = el("div", null, "video-pane");
  if (briefing.video_url && safeURL(briefing.video_url, true)) {
    const video = el("video");
    video.src = safeURL(briefing.video_url, true);
    video.controls = true;
    video.preload = "metadata";
    video.setAttribute("aria-label", "Video bản tin");
    media.append(video, link("Tải video", briefing.video_url, true));
  } else {
    media.append(el("h3", "Video"), el("p", "Chưa có video cho bản tin này. Xem tiến trình để biết kết quả dựng video.", "caption"));
  }
  return media;
}
function assetDownloads(box, briefing) {
  const downloads = el("div", null, "downloads");
  let audioRendered = false;
  const manifest = briefing.assets || {};
  const assets = Array.isArray(manifest.assets) ? manifest.assets : Array.isArray(manifest) ? manifest
    : Object.entries(manifest).map(([name, value]) => typeof value === "object" ? {name, ...value} : {name, filename: value});
  for (const asset of assets) {
    const name = typeof asset === "string" ? asset : asset.filename || asset.name || asset.path;
    if (!name || !/\.(mp3|wav|m4a|srt|ass|mp4)$/i.test(name)) continue;
    const basename = name.split(/[\\/]/).pop();
    const generation = /^[a-f0-9]{32}$/i.test(manifest.generation || "") ? `${manifest.generation}--` : "";
    const url = typeof asset === "object" && asset.url ? asset.url
      : `/api/assets/${encodeURIComponent(briefing.id)}/${encodeURIComponent(generation + basename)}`;
    downloads.append(link(`Tải ${basename}`, url, true));
    if (!audioRendered && /\.(mp3|wav|m4a)$/i.test(name) && safeURL(url, true)) {
      const audio = el("audio");
      audio.controls = true;
      audio.preload = "none";
      audio.src = safeURL(url, true);
      audio.setAttribute("aria-label", "Âm thanh bản tin");
      box.append(audio);
      audioRendered = true;
    }
  }
  box.append(downloads);
}
function textValue(value) {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(textValue).filter(Boolean).join("\n\n");
  // Allow only reader-facing content; never recursively render response metadata.
  if (!value || typeof value !== "object") return "";
  return [value.summary, value.text, value.narration, value.message].filter(item => typeof item === "string").join("\n\n");
}
function comparisons(box, briefing) {
  const student = briefing.student_draft;
  const draft = disclosure("Xem bản nháp của học sinh");
  if (student?.model) draft.append(el("p", `Mô hình: ${student.model}`, "caption"));
  if (student?.status) draft.append(el("p", `Trạng thái: ${label(student.status)}`, "caption"));
  draft.append(el("p", textValue(student) || "Chưa có bản nháp học sinh.", "comparison-text"));
  box.append(draft);

  const teacher = briefing.teacher_review || briefing.critique;
  const review = disclosure("Xem phản biện của giáo viên");
  const critique = teacher?.critique || teacher;
  const summary = textValue(critique);
  if (teacher?.status) review.append(el("p", `Trạng thái: ${label(teacher.status)}`, "caption"));
  review.append(el("p", summary || "Chưa có nhận xét của giáo viên.", "comparison-text"));
  for (const [value, title] of [[critique?.issues || teacher?.issues, "Điểm cần sửa"],
    [critique?.proposed_narration || teacher?.proposed_narration || teacher?.revised_text || teacher?.proposed_script?.items?.map(item => item.narration), "Lời dẫn đề xuất"]]) {
    const text = textValue(value);
    if (text) review.append(el("h3", title), el("p", text, "comparison-text"));
  }
  box.append(review);
  const sources = disclosure("Nguồn của bản tin");
  for (const source of briefing.sources || []) {
    const row = el("p");
    row.append(link(source.title || source.host || "Đọc bài gốc", source.url));
    if (source.host) row.append(el("span", ` · ${source.host}`, "caption"));
    sources.append(row);
  }
  if (!briefing.sources?.length) sources.append(el("p", "Chưa có liên kết nguồn trong bản tin này.", "caption"));
  box.append(sources);
}
async function openBriefing(id) {
  const briefing = await api(`/briefings/${encodeURIComponent(id)}`);
  state.briefing = id;
  $("briefings").value = id;
  const box = $("output");
  box.replaceChildren(el("h3", briefing.title || briefing.script?.title || "Bản tin hoàn chỉnh", "final-title"));
  if (briefing.mode === "extractive_fallback") {
    box.append(el("p", "Bản tin dùng trích đoạn nguồn dự phòng vì phản hồi giáo viên chưa đạt kiểm tra.", "caption"));
  }
  if (briefing.status === "sources_changed") {
    box.append(el("p", "Nguồn đã có thay đổi kể từ bản tin này. Chạy lại để lấy nội dung mới.", "job-error"));
  }
  if (briefing.workflow_result?.media_error) {
    box.append(el("p", `Văn bản đã hoàn tất. Video gặp lỗi: ${briefing.workflow_result.media_error}`, "job-error"));
  }
  if (briefing.learning?.status === "failed") {
    box.append(el("p", "Kết quả đã lưu; vòng học chưa hoàn tất. Xem phần Học tập để biết chi tiết.", "caption"));
  }
  const layout = el("div", null, "final-layout");
  const copy = finalCopy(briefing);
  layout.append(copy, videoPane(briefing));
  box.append(layout);
  const copyButton = el("button", "Sao chép văn bản", "secondary");
  copyButton.onclick = async () => {
    try {
      await navigator.clipboard.writeText(copy.innerText);
      show("Đã sao chép văn bản bản tin.");
    } catch { show("Trình duyệt chưa cho phép sao chép. Bạn có thể chọn văn bản để sao chép thủ công.", true); }
  };
  box.append(copyButton);
  assetDownloads(box, briefing);
  comparisons(box, briefing);
}

async function learning() {
  const data = await api("/learning");
  const box = $("learning");
  const stats = el("div", null, "learning-stats");
  for (const [key, title] of [["examples_total", "mẫu đã lưu"], ["eligible_examples", "mẫu phù hợp"], ["trained_examples", "mẫu đã học"]]) {
    const stat = el("div", null, "stat");
    stat.append(el("strong", data[key] ?? "—"), el("span", title));
    stats.append(stat);
  }
  box.replaceChildren(stats, el("p", data.message || `Trạng thái: ${label(data.status)}`, "caption"));
  if (data.active_checkpoint) {
    const checkpoint = data.active_checkpoint;
    const path = typeof checkpoint === "string" ? checkpoint : checkpoint.path || checkpoint.checkpoint_path || checkpoint.name;
    if (path) box.append(el("p", `Bản học đang dùng: ${String(path).split(/[\\/]/).pop()}`, "caption"));
    if (checkpoint.message) box.append(el("p", checkpoint.message, "caption"));
  }
  if (data.last_run) {
    const run = disclosure("Lần huấn luyện gần nhất");
    if (typeof data.last_run === "string") run.append(el("p", data.last_run));
    else {
      const result = data.last_run;
      run.append(el("p", `${label(result.status)} · ${date(result.finished_at || result.created_at)}`));
      if (result.message || result.error) run.append(el("p", result.message || result.error, "caption"));
      if (result.training?.completed_epochs != null) {
        run.append(el("p", `Đã chạy ${result.training.completed_epochs} epoch hoàn chỉnh.`));
      }
      if (result.generation) {
        const percent = value => `${Math.round(Number(value) * 100)}%`;
        run.append(el("p", `Kiểm tra sinh văn bản: ${percent(result.generation.before_pass_rate)} → ${percent(result.generation.after_pass_rate)}.`),
          el("p", "Phép kiểm tra này đo lỗi sinh văn bản, chưa thay cho đánh giá toàn diện chất lượng bản tin.", "caption"));
      }
      if (result.required_examples) run.append(el("p", `Đang có ${result.eligible_examples || 0}/${result.required_examples} mẫu phù hợp.`));
    }
    box.append(run);
  }
  try {
    const distillation = await api("/distillation");
    const latest = distillation.latest;
    if (latest) {
      const run = disclosure("Distillation Google Trends gần nhất");
      run.append(el("p", `${label(latest.status)} · ${latest.records || 0} mẫu teacher · ${latest.eligible_records || 0} mẫu đủ điều kiện`));
      if (latest.error) run.append(el("p", latest.error, "caption"));
      box.append(run);
    }
  } catch { /* Distillation history is optional for the learning panel. */ }
  if (data.ineligible_reasons?.length) {
    const reasons = disclosure("Chi tiết dữ liệu học");
    for (const group of data.ineligible_reasons) {
      const descriptions = [...new Set(group.messages || [])];
      reasons.append(el("p", `${group.count} mẫu: ${descriptions.join(" ")}`));
    }
    box.append(reasons);
  }
}
async function track(data, kind) {
  const id = data.job_id || data.id;
  if (!id) throw new Error("Máy chủ chưa trả mã tác vụ; chưa thể xác nhận đã bắt đầu.");
  state.jobs.set(id, {id, kind, status: data.status || "queued", progress: 0});
  drawJobs();
  show("Đã tiếp nhận. Tiến độ bên dưới được cập nhật từ tác vụ thực tế.");
  await poll();
}
async function poll() {
  if (state.polling) return;
  state.polling = true;
  try {
    const {jobs = []} = await api("/jobs");
    const completed = [];
    for (const job of jobs) {
      const previous = state.jobs.get(job.id);
      if (job.status === "completed" && previous?.status !== "completed") completed.push(job);
      state.jobs.set(job.id, job);
    }
    drawJobs();
    if (completed.some(job => ["trends", "trends_refresh", "refresh_trends"].includes(job.kind))) await trends();
    const latestResult = completed.find(job => job.result?.briefing_id);
    if (latestResult) {
      await briefingList(latestResult.result.briefing_id);
      await openBriefing(latestResult.result.briefing_id);
    }
    if (completed.length) {
      await learning();
      await briefingList();
    }
  } catch (error) {
    show(`Chưa cập nhật được tiến trình: ${error.message}. Các kết quả hiện có được giữ lại.`, true);
  } finally { state.polling = false; }
}

$("start").onclick = () => action($("start"), async () => {
  const data = await api("/process", {
    trend_ids: [...state.selected], max_topics: state.selected.size || 3, render_video: true, learn: true
  });
  await track(data, "process");
});
$("refresh").onclick = () => action($("refresh"), async () => track(await api("/trends/refresh", {}), "trends"));
$("train").onclick = () => action($("train"), async () => track(await api("/learning/train", {}), "learning"));
$("distill").onclick = () => action($("distill"), async () => track(await api("/distill", {
  trend_ids: [...state.selected], max_topics: state.selected.size || 3, refresh: true, train: true
}), "distillation"));
$("briefings").onchange = event => {
  if (event.target.value) openBriefing(event.target.value).catch(error => show(`Bản tin: ${error.message}`, true));
};
async function init() {
  const results = await Promise.allSettled([
    trends(), briefingList(), learning(), poll(),
    api("/status").then(data => {
      const provider = data.provider || data;
      $("provider").textContent = provider.free_only !== true ? "Chính sách miễn phí chưa được xác nhận"
        : (provider.configured ?? data.provider_configured) === false ? "Chưa cấu hình mô hình · Chỉ dịch vụ miễn phí"
          : "Chỉ dùng mô hình miễn phí · Lưu tại máy";
    })
  ]);
  for (const result of results) {
    if (result.status === "rejected") show(`Chưa tải đủ dữ liệu: ${result.reason.message}`, true);
  }
  setInterval(poll, 2500);
}
init();
