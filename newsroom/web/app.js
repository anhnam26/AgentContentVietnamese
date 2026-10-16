"use strict";
const $ = id => document.getElementById(id);
const state = { selected: new Set(), topic: null, briefing: null, jobs: new Map() };
function el(tag, text, cls) { const n = document.createElement(tag); if (text != null) n.textContent = text; if (cls) n.className = cls; return n; }
function show(message, error = false) { const n = $("notice"); n.className = `notice${error ? " error" : ""}`; n.textContent = message; n.setAttribute("role", error ? "alert" : "status"); }
async function api(path, body, method = "POST") { const r = await fetch(`/api${path}`, body === undefined ? {} : { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }); const data = await r.json().catch(() => ({})); if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail || `HTTP ${r.status}`)); return data; }
async function action(button, fn) { if (button.disabled) return; button.disabled = true; try { await fn(); } catch (e) { show(e.message, true); } finally { button.disabled = false; if (button.id === "create") selection(); } }
function safeURL(value) { try { const u = new URL(value, location.origin); return ["http:", "https:"].includes(u.protocol) ? u.href : null; } catch { return null; } }
function link(text, url) { const href = safeURL(url); if (!href) return el("span", `${text} (đường dẫn không hợp lệ)`); const a = el("a", text); a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer"; return a; }
const labels = {
  daily_draft: "Bản tin tự động", student: "Mô hình học sinh", speech: "Tạo giọng đọc", encoding: "Ghép hình và phụ đề", verify: "Kiểm tra video", extractive_fallback: "Bản trích nguồn dự phòng", sources_changed: "Nguồn đã thay đổi, cần duyệt lại", bongdaplus_postcontent_v1: "Đã dùng bộ trích xuất của nguồn",
  invalid_jsonld: "Dữ liệu cấu trúc nguồn không hợp lệ", lead_outside_body_not_included: "Đã loại lời dẫn ngoài nội dung chính", metadata_candidates_not_verified: "Thông tin mô tả nguồn chưa xác minh", modified_conflicting_candidates: "Các ngày cập nhật mâu thuẫn", modified_timezone_or_format_unknown: "Chưa rõ múi giờ hoặc định dạng ngày cập nhật", published_conflicting_candidates: "Các ngày công bố mâu thuẫn", published_timezone_or_format_unknown: "Chưa rõ múi giờ hoặc định dạng ngày công bố", requires_human_review: "Cần người biên tập kiểm chứng", table_rows_preserved_requires_header_context: "Dữ liệu bảng cần đối chiếu tiêu đề cột",
  queued: "Đang chờ", running: "Đang xử lý", completed: "Hoàn tất", failed: "Thất bại", interrupted: "Bị gián đoạn", needs_review: "Cần duyệt nguồn", approved: "Đã duyệt", rejected: "Đã từ chối", changes_requested: "Cần chỉnh sửa", draft: "Bản nháp", preview: "Bản xem trước", unapproved: "Chưa duyệt", script_approved: "Đã duyệt kịch bản", video_approved: "Đã duyệt video", rendered: "Đã tạo video", student_teacher: "Học sinh + giáo viên", extractive: "Trích xuất từ nguồn", collect: "Thu thập nguồn", render: "Tạo video", briefing: "Tạo bản tin", import: "Nhập dữ liệu", backup: "Sao lưu"
};
function label(value) { if (labels[value]) return labels[value]; for (const stage of ["script", "video"]) { if (String(value).startsWith(`${stage}_`)) return `${stage === "script" ? "Kịch bản" : "Video"}: ${labels[String(value).slice(stage.length + 1)] || "cần kiểm tra"}`; } return value || "Chưa xác định"; }
function printable(v) { return typeof v === "string" ? v : JSON.stringify(v ?? null, null, 2); }
function date(v) { return v ? new Date(v).toLocaleString("vi-VN") : "Không có ngày công bố"; }
function selection() { $("selection").textContent = `Đã chọn ${state.selected.size} / 5 chủ đề`; $("create").disabled = state.selected.size < 3 || state.selected.size > 5; }
async function topics() { const data = await api("/topics"); const box = $("topics"); box.replaceChildren(); if (!data.topics.length) box.append(el("p", "Chưa có chủ đề. Nhập dữ liệu cũ hoặc thu thập nguồn mới.", "muted")); data.topics.forEach((t, index) => { const row = el("div", null, "topic"); const check = el("input"); check.type = "checkbox"; check.checked = state.selected.has(t.id); check.setAttribute("aria-label", `Chọn ${t.query}`); check.addEventListener("change", () => { if (check.checked && state.selected.size >= 5) { check.checked = false; show("Mỗi bản tin chọn tối đa 5 chủ đề.", true); return; } check.checked ? state.selected.add(t.id) : state.selected.delete(t.id); selection(); }); const content = el("div", null, "topic-main"); const open = el("button", t.query); open.addEventListener("click", () => action(open, () => openTopic(t.id))); content.append(open, el("small", `${t.article_count} bài · Điểm ${t.score} · ${label(t.status)}`)); if (t.risks?.length) content.append(el("div", t.risks.map(label).join(" ? "), "risks")); row.append(el("span", String(index + 1).padStart(2, "0"), "rank"), check, content); box.append(row); }); selection(); }
function reviewForm(container, submit, stages) { const form = el("form", null, "review-form"); const notes = el("textarea"); notes.placeholder = "Ghi chú biên tập và điều cần sửa…"; notes.setAttribute("aria-label", "Ghi chú duyệt"); const decision = el("select"); decision.setAttribute("aria-label", "Quyết định duyệt"); [["changes_requested", "Yêu cầu chỉnh sửa"], ["approved", "Duyệt"], ["rejected", "Từ chối"]].forEach(([value, label]) => { const o = el("option", label); o.value = value; decision.append(o); }); let stage; if (stages) { stage = el("select"); stage.setAttribute("aria-label", "Giai đoạn duyệt"); stages.forEach(s => { const o = el("option", s === "script" ? "Duyệt kịch bản" : "Duyệt video"); o.value = s; stage.append(o); }); form.append(stage); } const button = el("button", "Ghi nhận quyết định", "primary"); button.type = "submit"; form.append(el("label", "Quyết định của biên tập viên"), decision, notes, el("p", "Duyệt là xác nhận thủ công của bạn; bản xem trước không tự được duyệt.", "muted"), button); form.addEventListener("submit", e => { e.preventDefault(); action(button, () => submit({ decision: decision.value, notes: notes.value, ...(stage ? { stage: stage.value } : {}) })); }); container.append(form); }
async function openTopic(id) { const t = await api(`/topics/${encodeURIComponent(id)}`); state.topic = id; const box = $("evidence"); box.replaceChildren(el("h3", t.query), el("p", `Trạng thái: ${label(t.status)}`, "muted")); if (t.risks?.length) box.append(el("p", t.risks.map(label).join(" ? "), "risks")); if (!t.evidence?.length) box.append(el("p", "Chưa có đoạn bằng chứng để đối chiếu.", "risks")); for (const e of t.evidence || []) { const s = el("article", null, "source"); s.append(el("small", `NGUỒN #${e.id} · ${e.host || ""}`), el("h3", e.title), el("p", e.text), link("Mở bài gốc ↗", e.url), el("small", `Công bố: ${date(e.published_at)} · Thu thập: ${date(e.fetched_at)}`)); if (!e.published_at) s.append(el("small", "Cảnh báo: chưa xác định ngày công bố.", "risks")); box.append(s); } reviewForm(box, async body => { await api(`/topics/${encodeURIComponent(id)}/review`, body); show("Đã lưu quyết định duyệt nguồn."); await topics(); await openTopic(id); }); details(box, "Lịch sử duyệt", t.review_history); }
function details(box, title, value) { const d = el("details"); d.append(el("summary", title), el("pre", printable(value))); box.append(d); }
function scriptEditor(box, briefing) {
  const disclosure = el("details");
  disclosure.append(el("summary", "Chỉnh sửa kịch bản"));
  const form = el("form");
  form.append(el("p", "Chỉ dùng đoạn trích nguyên văn liên tục từ nguồn đã chọn. Tiêu đề mục phải là một đoạn trích nguyên văn từ tiêu đề nguồn. Mã chủ đề, mã bằng chứng và lời mở/kết trung lập được giữ nguyên. Lưu thay đổi sẽ hủy duyệt và video cũ; bạn cần duyệt lại và tạo video mới.", "muted"));
  const script = briefing.script;
  const titleLabel = el("label", "Tên kịch bản");
  const title = el("input");
  title.value = script.title || "";
  title.required = true;
  title.maxLength = 240;
  titleLabel.append(title);
  form.append(titleLabel);
  const headlines = [];
  const narrations = (script.items || []).map(item => {
    const headlineLabel = el("label", "Tiêu đề mục (đoạn trích nguyên văn từ tiêu đề nguồn)");
    const headline = el("input");
    headline.value = item.headline || "";
    headline.required = true;
    headline.maxLength = 300;
    headlineLabel.append(headline);
    headlines.push(headline);
    form.append(headlineLabel);
    const label = el("label", "Lời dẫn mục");
    const textarea = el("textarea");
    textarea.value = item.narration || "";
    textarea.required = true;
    textarea.rows = 6;
    label.append(textarea);
    form.append(label, el("small", `Bằng chứng: ${(item.evidence_ids || []).join(", ")}`));
    return textarea;
  });
  const message = el("p");
  message.setAttribute("role", "status");
  const save = el("button", "Lưu kịch bản và hủy duyệt cũ", "primary");
  save.type = "submit";
  form.append(message, save);
  form.addEventListener("submit", event => {
    event.preventDefault();
    action(save, async () => {
      try {
        await api(`/briefings/${encodeURIComponent(briefing.id)}/script`, {
          script: {
            title: title.value,
            intro: script.intro,
            items: script.items.map((item, index) => ({
              topic_id: item.topic_id,
              headline: headlines[index].value,
              narration: narrations[index].value,
              evidence_ids: [...item.evidence_ids]
            })),
            outro: script.outro
          }
        }, "PUT");
        show("Đã lưu kịch bản. Duyệt và video cũ đã bị hủy; hãy kiểm tra lại rồi tạo video mới.");
        await briefingList(briefing.id);
        await openBriefing(briefing.id);
      } catch (error) {
        message.setAttribute("role", "alert");
        message.className = "risks";
        message.textContent = `Chưa lưu kịch bản: ${error.message}`;
        throw error;
      }
    });
  });
  disclosure.append(form);
  box.append(disclosure);
}
async function briefingList(selectId) { const { briefings } = await api("/briefings"); const select = $("briefings"); const current = selectId || select.value; select.replaceChildren(); const empty = el("option", "Chọn bản tin…"); empty.value = ""; select.append(empty); briefings.forEach(b => { const o = el("option", `${b.title || b.id} · ${label(b.status)}`); o.value = b.id; select.append(o); }); select.value = current; }
async function openBriefing(id) { const b = await api(`/briefings/${encodeURIComponent(id)}`);
  state.briefing = id;
  const box = $("output");
  box.replaceChildren(el("h3", b.title || "Bản tin"), el("p", `${label(b.status)} · ${label(b.mode)} · ${date(b.created_at)}`, "muted"));
  const script = b.script || {};
  box.append(el("h3", script.title), el("p", script.intro));
  for (const item of script.items || []) { const section = el("article", null, "script-item");
  section.append(el("h3", item.headline), el("p", item.narration), el("small", `Bằng chứng: ${(item.evidence_ids || []).join(", ")}`));
  box.append(section);

  }
  box.append(el("p", script.outro));
  if (b.script) scriptEditor(box, b);
  details(box, "Bản nháp gốc của học sinh", b.student_draft);
  details(box, "Phản biện của mô hình giáo viên", b.teacher_review);
  details(box, "Kiểm tra chất lượng / nguồn gốc", b.quality);
  const render = el("button", "Tạo video xem trước", "primary");
  render.addEventListener("click", () => action(render, async () => track(await api(`/briefings/${encodeURIComponent(id)}/render`, {}))));
  box.append(render);
  if (b.video_url && safeURL(b.video_url)) { const video = el("video");
  video.controls = true;
  video.preload = "metadata";
  video.src = safeURL(b.video_url);
  video.setAttribute("aria-label", "Video bản tin xem trước");
  box.append(video);

  }
  const downloads = el("div", null, "downloads");
  if (b.video_url) downloads.append(link("Tải video", b.video_url));
  const assets = Array.isArray(b.assets?.assets) ? b.assets.assets : Array.isArray(b.assets) ? b.assets : Object.entries(b.assets || {}).map(([name, data]) => typeof data === "object" ? { name, ...data
  }
  : { name, filename: data });
  for (const a of assets) { const name = typeof a === "string" ? a : a.filename || a.name || a.path;
  if (!name || !/\.(mp3|wav|m4a|srt|ass|mp4)$/i.test(name)) continue;
  const url = typeof a === "object" && a.url ? a.url : `/api/assets/${encodeURIComponent(id)}/${encodeURIComponent((/^[a-f0-9]{32}$/i.test(b.assets?.generation || "") ? `${b.assets.generation}--` : "") + name.split(/[\\/]/).pop())}`;
  downloads.append(link(`Tải ${name.split(/[\\/]/).pop()}`, url));
  if (/\.(mp3|wav|m4a)$/i.test(name) && safeURL(url)) { const audio = el("audio");
  audio.controls = true;
  audio.preload = "none";
  audio.src = safeURL(url);
  box.append(audio);

  }
  } box.append(downloads);
  reviewForm(box, async body => { await api(`/briefings/${encodeURIComponent(id)}/review`, body);
  show("Đã lưu quyết định duyệt bản tin.");
  await briefingList(id);
  await openBriefing(id);
  }, ["script", "video"]);
  details(box, "Lịch sử duyệt bản tin", b.review_history);
  }
function drawJobs() { const box = $("jobs"); box.replaceChildren(); if (!state.jobs.size) box.append(el("p", "Chưa có tác vụ.", "muted")); [...state.jobs.values()].reverse().slice(0, 12).forEach(j => { const row = el("div", null, "job"); row.append(el("strong", `${label(j.kind)} · ${label(j.status)}`), el("small", ` ${label(j.stage)} · ${j.id}`)); const p = el("progress"); p.max = 100; p.value = Math.max(0, Math.min(100, Number(j.progress) || 0)); p.setAttribute("aria-label", "Tiến độ tác vụ"); row.append(p); if (j.error) row.append(el("p", printable(j.error), "risks")); if (j.status === "completed") details(row, "Kết quả tác vụ", j.result); box.append(row); }); }
async function track(job) { if (!job.job_id) { show("Thao tác đã hoàn tất."); return; } state.jobs.set(job.job_id, { id: job.job_id, status: job.status || "queued", kind: "Tác vụ" }); drawJobs(); show("Đã tiếp nhận tác vụ. Theo dõi tiến trình bên dưới."); }
async function poll() { for (const [id, job] of state.jobs) { if (!["queued", "running"].includes(job.status)) continue; try { const updated = await api(`/jobs/${encodeURIComponent(id)}`); state.jobs.set(id, updated); if (updated.status === "completed") { await topics(); await briefingList(); const briefingId = updated.result?.briefing_id; if (briefingId) { await briefingList(briefingId); await openBriefing(briefingId); } else if (updated.kind === "render" && state.briefing) await openBriefing(state.briefing); } if (["failed", "interrupted"].includes(updated.status)) show(`Tác vụ ${id}: ${printable(updated.error || updated.status)}`, true); } catch (e) { show(`Không cập nhật được tác vụ: ${e.message}`, true); } } drawJobs(); }
$("refresh").onclick = e => action(e.currentTarget, topics);
$("collect").onclick = e => action(e.currentTarget, async () => track(await api("/collect", { max_urls: 12 })));
$("prepare").onclick = e => action(e.currentTarget, async () => track(await api("/prepare", { max_topics: 3, refresh: true })));
$("import").onclick = e => action(e.currentTarget, async () => { const r = await api("/import", {}); await track(r); await topics(); });
$("create-form").onsubmit = e => { e.preventDefault(); action($("create"), async () => track(await api("/briefings", { topic_ids: [...state.selected], mode: $("mode").value, title: $("title").value || undefined }))); };
$("briefings").onchange = e => { if (e.target.value) openBriefing(e.target.value).catch(err => show(err.message, true)); };
$("schedule-form").onsubmit = e => { e.preventDefault(); action(e.submitter, async () => { const r = await api("/scheduler", { enabled: $("scheduled").checked, hour: Number($("hour").value), minute: Number($("minute").value), max_topics: Number($("max-topics").value) }, "PUT"); $("schedule-status").textContent = `Đã lưu: ${r.enabled ? "bật" : "tắt"} lịch chuẩn bị bản nháp.`; }); };
$("backup").onclick = e => action(e.currentTarget, async () => { const r = await api("/backup", {}); if (r.job_id) await track(r); else show("Đã tạo bản sao lưu dữ liệu và mã kiểm tra toàn vẹn."); });
async function init() { await Promise.allSettled([topics(), briefingList(), api("/models").then(m => { $("provider").textContent = m.free_only ? `OpenRouter :free · ${m.selected_model || `${m.models.length} mô hình khả dụng`}` : "CẢNH BÁO: chính sách mô hình chưa xác nhận miễn phí"; }), api("/scheduler").then(s => { $("scheduled").checked = s.enabled; $("hour").value = s.hour; $("minute").value = s.minute; $("max-topics").value = s.max_topics; }), api("/jobs").then(d => { d.jobs.forEach(j => state.jobs.set(j.id, j)); drawJobs(); })]).then(results => { const errors = results.filter(r => r.status === "rejected").map(r => r.reason.message); if (errors.length) show(errors.join(" · "), true); }); setInterval(poll, 2500); }
init();
