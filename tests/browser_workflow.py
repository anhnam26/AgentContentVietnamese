"""Isolated browser contract checks. All HTTP responses are routed in memory."""
import argparse
import json
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
    calls = []
    job = {"id": "job-1", "kind": "process", "status": "running", "stage": "student", "progress": 35, "events": []}
    briefing = {"id": "b1", "title": "Bản tin kiểm thử", "script": {"intro": "Lời mở bản tin", "items": [{"headline": "Tin đã chọn", "narration": "Nội dung cuối cùng có nguồn."}], "outro": "Kết thúc"}, "student_draft": {"text": "Bản nháp học sinh"}, "teacher_review": {"critique": {"summary": "Nhận xét giáo viên", "issues": ["Cần rõ nguồn"]}, "proposed_script": {"items": [{"narration": "Lời dẫn giáo viên đề xuất"}]}, "internal_metadata": "SECRET_METADATA"}, "sources": [{"title": "Bài nguồn", "url": "https://example.org/source", "host": "example.org"}], "video_url": "/api/assets/b1/video.mp4"}
    briefing['assets'] = {'assets': [{'filename': name} for name in
                                   ('video.mp4', 'audio.wav', 'captions.srt', 'speech_01.wav', 'speech_02.wav')]}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        def route(r):
            path = r.request.url.split("http://workbench.test", 1)[-1]
            if not path.startswith("/api/"):
                filename = "index.html" if path == "/" else path.lstrip("/")
                return r.fulfill(path=str(ROOT / "newsroom/web" / filename))
            if r.request.method == "POST":
                calls.append((path, r.request.post_data_json))
                return r.fulfill(json={"job_id": "job-1", "status": "running"})
            data = {"/api/status": {"provider": {"free_only": True, "configured": True}}, "/api/trends": {"trends": [{"id": "t1", "query": "Xu hướng Việt Nam", "traffic": "20K+", "related_news": [{"title": "Nguồn tin", "url": "https://example.org/news", "source": "Báo"}]}]}, "/api/jobs": {"jobs": [job] if calls else []}, "/api/briefings": {"briefings": [briefing] if job["status"] == "completed" else []}, "/api/briefings/b1": briefing, "/api/learning": {"examples_total": 12, "eligible_examples": 4, "status": "idle"}}.get(path, {})
            r.fulfill(json=data)
        page.route("**/*", route)
        page.goto("http://workbench.test")
        page.get_by_role("heading", name="Google Trends", exact=True).wait_for(timeout=3000)
        page.get_by_role("checkbox", name="Chọn Xu hướng Việt Nam").check()
        page.get_by_role("button", name="Bắt đầu quá trình", exact=True).click()
        page.get_by_text("35%", exact=True).wait_for()
        assert calls[-1] == ("/api/process", {"trend_ids": ["t1"], "max_topics": 1, "render_video": True, "learn": True})
        page.wait_for_timeout(2700)
        assert page.get_by_role("checkbox").first.is_checked()
        page.reload()
        page.get_by_text("35%", exact=True).wait_for()
        job.update(status="completed", stage="completed", progress=100, result={"briefing_id": "b1"})
        page.get_by_text("Nội dung cuối cùng có nguồn.", exact=True).wait_for(timeout=6000)
        assert page.locator("video").count() == 1
        assert page.locator('audio').count() == 1
        assert page.locator('a[href$="audio.wav"]').count() == 1
        assert "SECRET_METADATA" not in page.locator("#output").text_content()
        assert page.locator('a[href="https://example.org/source"]').count() == 1
        page.get_by_text("Xem phản biện của giáo viên", exact=True).click()
        page.get_by_text("Lời dẫn giáo viên đề xuất", exact=True).wait_for()
        assert page.get_by_role("link", name="Tải video").count() >= 1
        assert "cần duyệt" not in page.locator("body").inner_text().lower()
        for width in [320, 768, 1024, 1440]:
            page.set_viewport_size({"width": width, "height": 1000})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            if args.output:
                page.screenshot(path=str(args.output / f"workflow-{width}.png"), full_page=True)
        page.get_by_role("button", name="Cập nhật xu hướng", exact=True).click()
        assert calls[-1][0] == "/api/trends/refresh"
        page.get_by_role("button", name="Huấn luyện từ dữ liệu đã có", exact=True).click()
        assert calls[-1][0] == "/api/learning/train"
        page.keyboard.press("Tab")
        assert page.locator(":focus").count() == 1
        assert not errors, errors
        # Empty state, failed request, failed task and unconfigured provider remain actionable.
        page.route("**/api/trends", lambda r: r.fulfill(json={"trends": [], "updated_at": None}))
        page.route("**/api/status", lambda r: r.fulfill(json={"provider": {"free_only": True, "configured": False}}))
        job.update(status="failed", error="Nguồn tin tạm thời không phản hồi")
        page.reload()
        page.get_by_text("Chưa có xu hướng.", exact=False).wait_for()
        page.get_by_text("Nguồn tin tạm thời không phản hồi", exact=True).wait_for()
        assert "Chưa cấu hình" in page.locator("#provider").inner_text()
        page.route("**/api/process", lambda r: r.fulfill(status=503, json={"detail": "Chưa có nguồn phù hợp"}))
        page.get_by_role("button", name="Bắt đầu quá trình", exact=True).click()
        page.get_by_role("alert").filter(has_text="Chưa có nguồn phù hợp").wait_for()
        assert page.get_by_role("button", name="Bắt đầu quá trình", exact=True).is_enabled()
        page.route("**/api/learning", lambda r: r.fulfill(json={
            "examples_total": 12, "eligible_examples": 4, "trained_examples": 3,
            "status": "trained_not_activated",
            "ineligible_reasons": [{"count": 8, "messages": ["Nguồn chưa có quyền huấn luyện."]}],
            "last_run": {"status": "trained_not_activated", "training": {"completed_epochs": 2},
                         "generation": {"before_pass_rate": .25, "after_pass_rate": .5}}}))
        page.reload()
        page.get_by_text("Chi tiết dữ liệu học", exact=True).click()
        page.get_by_text("8 mẫu: Nguồn chưa có quyền huấn luyện.", exact=True).wait_for()
        page.get_by_text("Lần huấn luyện gần nhất", exact=True).click()
        page.get_by_text("Đã chạy 2 epoch hoàn chỉnh.", exact=True).wait_for()
        page.get_by_text("Kiểm tra sinh văn bản: 25% → 50%.", exact=True).wait_for()
        assert not errors, errors
        browser.close()
    print(json.dumps({"passed": True, "viewports": [320, 768, 1024, 1440], "mocked_api": True}))

if __name__ == "__main__":
    main()





