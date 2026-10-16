"""Real local API/browser checks; run against an already running newsroom.

Uses no mocked API responses and creates no approvals. Writes screenshots/report.
"""
import argparse
import json
import time
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--output", default="runs/newsroom/verification/browser")
    args = parser.parse_args()
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    report = {"url": args.url, "viewports": [], "console_errors": []}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda error: report["console_errors"].append(str(error)))
        health = page.request.get(args.url + "/api/health")
        assert health.ok, health.text()
        assert health.json()["publishing_enabled"] is False
        topics_response = page.request.get(args.url + "/api/topics")
        assert topics_response.ok, topics_response.text()
        topics = topics_response.json()["topics"]
        for width, height in [(1440, 1000), (1024, 900), (768, 1024), (320, 900)]:
            page.set_viewport_size({"width": width, "height": height})
            page.goto(args.url, wait_until="networkidle")
            page.get_by_role("heading", name="Từ nguồn tin đến bản tin.").wait_for()
            assert page.get_by_role("button", name="Tạo bản tin tự động", exact=True).is_visible()
            assert page.locator("html").get_attribute("lang") == "vi"
            for _ in range(100):
                if "Đang tải" not in page.locator("#topics").inner_text():
                    break
                page.wait_for_timeout(100)
            assert "Đang tải" not in page.locator("#topics").inner_text()
            if topics and topics[0]["status"] == "needs_review":
                assert "Cần duyệt nguồn" in page.locator("#topics").inner_text()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"Overflow at {width}"
            assert page.get_by_role("button", name="Tạo bản tin nháp", exact=True).is_disabled()
            page.keyboard.press("Tab")
            assert page.locator(":focus").count() == 1
            if topics:
                page.get_by_role("button", name=topics[0]["query"], exact=True).click()
                page.locator("#evidence .review-form").wait_for()
                assert page.locator("#evidence").inner_text().find(topics[0]["query"]) >= 0
                notes = page.locator("#evidence textarea")
                notes.fill("Ghi chú đang biên tập, chưa gửi")
                page.wait_for_timeout(2800)
                assert notes.input_value() == "Ghi chú đang biên tập, chưa gửi"
            if len(topics) >= 3:
                for checkbox in page.locator("#topics input[type=checkbox]").all()[:3]:
                    checkbox.check()
                assert page.get_by_role("button", name="Tạo bản tin nháp", exact=True).is_enabled()
                assert "3 / 5" in page.locator("#selection").inner_text()
            page.screenshot(path=str(out / f"newsroom-{width}.png"), full_page=True)
            report["viewports"].append({"width": width, "height": height, "passed": True})
        briefings = page.request.get(args.url + "/api/briefings").json()["briefings"]
        video_briefing = next((b for b in briefings if b.get("video_url")), None)
        if video_briefing:
            page.set_viewport_size({"width": 1440, "height": 1000})
            page.locator("#briefings").select_option(video_briefing["id"])
            video = page.locator("#output video")
            video.wait_for()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and video.evaluate("v => v.readyState") < 2:
                page.wait_for_timeout(200)
            assert video.evaluate("v => v.readyState") >= 2
            video.evaluate("v => { v.muted = true; return v.play(); }")
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and video.evaluate("v => v.currentTime") <= 1:
                page.wait_for_timeout(200)
            metadata = video.evaluate("v => { v.pause(); return {width:v.videoWidth,height:v.videoHeight,duration:v.duration,currentTime:v.currentTime,error:v.error ? v.error.message : null}; }")
            assert metadata["currentTime"] > 1, metadata
            assert (metadata["width"], metadata["height"]) == (1080, 1920), metadata
            assert metadata["error"] is None, metadata
            video_url = video.evaluate("v => v.currentSrc")
            ranged = page.request.get(video_url, headers={"Range": "bytes=0-1023"})
            assert ranged.status == 206, ranged.status
            assert len(ranged.body()) == 1024
            subtitles = page.locator('#output a[href$=".srt"]')
            assert subtitles.count() >= 1
            assert page.request.get(subtitles.first.get_attribute("href")).ok
            video.scroll_into_view_if_needed()
            page.screenshot(path=str(out / "video-playback.png"), full_page=True)
            report["video"] = {"briefing_id": video_briefing["id"], "range_status": ranged.status, "range_bytes": 1024, **metadata}
        else:
            report["video"] = {"tested": False, "reason": "No saved video available"}
        assert not report["console_errors"], report["console_errors"]
        browser.close()
    report["passed"] = True
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
