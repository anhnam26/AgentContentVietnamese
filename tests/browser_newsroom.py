"""Real local API/browser checks; run against an already running newsroom.

Uses no mocked API responses and creates no approvals. Writes screenshots/report.
"""
import argparse
import json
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
            page.wait_for_function("!document.querySelector('#topics').textContent.includes('Đang tải')")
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
        assert not report["console_errors"], report["console_errors"]
        browser.close()
    report["passed"] = True
    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
