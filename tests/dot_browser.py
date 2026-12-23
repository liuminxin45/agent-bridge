"""Isolated Edge regression for Dot grouping and read-only navigation."""
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 844}, service_workers="block")
    page.set_default_timeout(5000)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    dot = dict(id="phd-sample", title="Dot sample", source="phd", project_id="phd-dot",
               project="PHD Dot", live="running", liveSource="desktop", readOnly=True)
    normal = dict(id="sample", title="Codex sample", live="idle")

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path == "/" or path.startswith("/static/"):
            return route.fulfill(path=ROOT / (path.lstrip("/") or "index.html"))
        if path.endswith("/health"):
            return route.fulfill(json={"ok": "/codex/" in path, "installed": "/codex/" in path})
        if path == "/api/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [normal, dot], "projects": []})
        if path.startswith("/api/codex/transcript/"):
            row = dot if path.endswith(dot["id"]) else normal
            return route.fulfill(json={"ok": True, **row, "messages": [
                dict(idx=0, role="model", text="History " + row["id"])]})
        if path.endswith("/send") or path.startswith("/api/stream/"):
            errors.append(path)
        return route.fulfill(json={"ok": True})

    page.route("**/*", serve)
    page.goto("http://bridge.test/static/ui-kit.html")
    assert page.evaluate("!!window.ABUI")
    page.goto("http://bridge.test/#codex/phd-sample")
    expect(page.locator("#dotReadOnly")).to_be_visible()
    expect(page.locator("#msgScroll")).to_contain_text("History phd-sample")
    expect(page.locator("#inp")).to_be_hidden()
    expect(page.locator("#sideList")).to_contain_text("PHD Dot")
    page.evaluate("window.send()")
    page.evaluate("window.selectSession('sample')")
    expect(page.locator("#dotReadOnly")).to_be_hidden()
    expect(page.locator("#inp")).to_be_visible()
    expect(page.locator("#msgScroll")).to_contain_text("History sample")
    assert not errors, errors
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for width in (1280, 390):
            verify(browser, width)
        browser.close()
