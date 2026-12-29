"""Check the public simulator and recorded evidence at desktop and mobile widths."""

import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

PUBLIC = "https://nityathaker.github.io/RelayFlow/"
source = (
    PUBLIC if "--public" in sys.argv else Path("docs/RelayFlow.html").resolve().as_uri()
)
with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge", headless=True)
    try:
        page = browser.new_page(viewport={"width": 1150, "height": 920})
        page.set_default_timeout(8000)
        errors = []
        requests = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("request", lambda r: requests.append(r.url))
        page.goto(source, timeout=30000)
        expect(page.locator("#bench b")).to_have_count(2)
        expect(page.locator("#edgeChecks tr")).to_have_count(8)
        expect(page.locator("#edgeChecks")).to_contain_text("GitHub push")
        expect(page.locator("#edgeChecks tr").last).to_contain_text("OK")
        stages = page.locator("#path button")
        expect(stages).to_have_count(5)
        for i, result in enumerate(
            ["throttled", "401", "transaction", "SQS", "Replay Lambda"]
        ):
            stages.nth(i).click()
            expect(stages.nth(i)).to_have_attribute("aria-pressed", "true")
            expect(page.locator("#answer")).to_contain_text(result)
        action = page.locator("#advance")
        for attempt in range(1, 4):
            action.click()
            expect(page.locator("#orderState")).to_contain_text(
                f"503 · Unavailable · Attempt {attempt}"
            )
            expect(page.locator("#mailState")).to_contain_text("Delivered once")
        action.click()
        expect(page.locator("#orderState")).to_contain_text("204")
        for n in ["0", "1"]:
            page.select_option("#mode", n)
            for _ in range(int(n) + 1):
                action.click()
            expect(page.locator("#orderState")).to_contain_text("200")
        page.locator("#restart").click()
        expect(page.locator("#orderState")).to_contain_text("Waiting")
        for i in range(5):
            page.locator("nav button").nth(i).click()
            expect(page.locator("nav button").nth(i)).to_have_attribute(
                "aria-pressed", "true"
            )
        page.locator("summary").click()
        expect(page.locator("#resources tr")).to_have_count(13)
        page.locator("summary").click()
        page.select_option("#mode", "3")
        if "--preview" in sys.argv:
            page.evaluate("window.scrollTo(0,0)")
            page.screenshot(path=".aws-sam/report-preview.png")
        page.set_viewport_size({"width": 360, "height": 790})
        stages.nth(2).focus()
        page.keyboard.press("Enter")
        expect(page.locator("#question")).to_contain_text("202")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert not errors, errors
        assert all(url.startswith(source) for url in requests), requests
        print(
            "Three scenarios, timeline, cleanup records, mobile layout and network isolation passed"
        )
    finally:
        browser.close()
