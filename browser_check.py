"""Optional end-to-end check with a fresh headless Edge profile."""

import tempfile
from threading import Thread

from playwright.sync_api import expect, sync_playwright

from dashboard import Lab, panel

with (
    tempfile.TemporaryDirectory() as root,
    panel(Lab(root)) as server,
    sync_playwright() as pw,
):
    thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    browser = pw.chromium.launch(channel="msedge", headless=True)
    try:
        page = browser.new_page(viewport={"width": 1140, "height": 940})
        url = f"http://127.0.0.1:{server.server_port}/"
        page.route(
            "**/*",
            lambda r: r.continue_() if r.request.url.startswith(url) else r.abort(),
        )
        page.goto(url)

        def click(label):
            page.get_by_role("button", name=label, exact=True).click(timeout=4000)

        click("Send signed event")
        click("Send duplicate")
        expect(page.locator("#codes")).to_contain_text("200 duplicate")
        click("Test invalid signature")
        expect(page.locator("#codes")).to_contain_text("401 rejected")
        click("Advance 5s")
        click("Advance 10s")
        expect(page.locator("#title")).to_have_text("Orders needs attention")
        page.screenshot(path="docs/recovery.png", full_page=True)
        click("Repair & replay")
        expect(page.locator("#rows tr")).to_have_count(5)
        expect(page.locator("#title")).to_have_text(
            "Both destinations received the payment"
        )
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        click("Reset lab")
        expect(page.locator("#rows")).to_contain_text("No deliveries yet")
        print("Browser recovery and mobile width checks passed")
    finally:
        browser.close()
        server.shutdown()
        thread.join()
