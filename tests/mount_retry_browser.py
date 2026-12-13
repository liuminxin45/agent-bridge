"""Run with Python + Playwright and Edge. All requests are fulfilled by the test."""
import asyncio
import re
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect


ROOT = Path(__file__).resolve().parents[1]


async def verify(browser, width, theme):
    context = await browser.new_context(viewport={"width": width, "height": 844},
                                        color_scheme=theme, service_workers="block")
    page = await context.new_page()
    page.set_default_timeout(4000)
    mount = {"name": "Test", "id": "app", "url": "http://127.0.0.1:3000/", "openMode": "direct"}
    requests, errors = [], []
    release = asyncio.Event()
    health = asyncio.Event()
    page.on("pageerror", lambda e: errors.append(str(e)))

    async def serve(route):
        request = route.request
        u = urlsplit(request.url)
        if u.path.startswith("/static/"):
            return await route.fulfill(path=ROOT / u.path.lstrip("/"))
        if u.port == 3000 and u.path == "/":
            requests.append("direct")
            await release.wait()
            return await route.fulfill(content_type="text/html", body="Ready")
        if u.path == "/":
            return await route.fulfill(path=ROOT / "index.html")
        if u.path == "/p/app/":
            requests.append("proxy")
            return await route.fulfill(content_type="text/html", body="<textarea></textarea>")
        if u.path == "/api/mounts/all":
            return await route.fulfill(json={"ok": True, "nodes": [
                {"id": "local", "online": True, "supported": True, "mounts": [mount]}]})
        if u.path == "/api/mounts/test":
            requests.append("probe")
            return await route.fulfill(json={"ok": True, "reachable": True})
        if u.path in ("/api/health", "/api/codex/health", "/api/workbuddy/health"):
            await health.wait()
            installed = u.path == "/api/codex/health"
            return await route.fulfill(json={"installed": installed, "ok": installed})
        if request.method == "PATCH":
            requests.append("save")
            mount.update(request.post_data_json)
            return await route.fulfill(json={"ok": True, "mount": mount})
        return await route.fulfill(json={"ok": True})

    await page.route("**/*", serve)
    await page.goto("http://bridge.test/static/ui-kit.html")
    assert await page.evaluate("!!window.ABUI")
    await page.clock.install()
    await page.goto("http://bridge.test/#web/local/app", wait_until="domcontentloaded")
    frame = page.locator("#webFrameHost iframe")
    await expect(frame).to_have_attribute("src", "http://bridge.test:3000/")
    health.set()
    await expect(page.locator("#tab-codex")).to_have_class(re.compile(r'\bactive\b'))
    await expect(frame).to_be_visible()
    assert page.url.endswith("#web/local/app"), page.url
    await page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
    hint = page.locator("#webDirectHint")
    await page.clock.fast_forward(4600)
    await expect(hint).to_be_hidden()
    assert "probe" not in requests and "proxy" not in requests
    await page.clock.fast_forward(5600)
    await expect(hint).to_be_visible()
    await expect(hint).to_contain_text("仍在加载")
    assert await hint.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert requests.count("direct") == 1 and "proxy" not in requests and "save" not in requests
    await page.get_by_role("button", name="临时用反代").click()
    await expect(frame).to_have_attribute("src", "/p/app/")
    await page.evaluate("BridgeMounts.retryViaProxy()")
    draft = page.frame_locator("#webFrameHost iframe").locator("textarea")
    await draft.fill("local draft")
    assert requests.count("proxy") == 1 and "save" not in requests
    assert "临时反代" in await page.evaluate("BridgeMounts.renderMoreActions()")
    if width < 820:
        await page.evaluate("BridgeMounts.toggleActiveMode()")
        assert requests.count("save") == 1 and mount["openMode"] == "proxy"
        await expect(draft).to_have_value("local draft")
        assert requests.count("proxy") == 1
    else:
        release.set()
        await page.evaluate("BridgeMounts.closeAllTabs(); BridgeMounts.openTab('local','app')")
        await expect(frame).to_have_attribute("src", "http://bridge.test:3000/")
        await expect(page.frame_locator("#webFrameHost iframe").locator("body")).to_have_text("Ready")
        await page.clock.fast_forward(12000)
        await expect(hint).to_be_hidden()
        assert "save" not in requests and mount["openMode"] == "direct"
    assert await page.evaluate("""BridgeMounts._resolveEmbedPlanForTest('local',
        {id:'app',url:'http://127.0.0.1:3000/'}, new URL('https://bridge.test')).mixedFallback""")
    assert not errors, errors
    print(width, theme, requests)
    release.set()
    await context.close()


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="msedge", headless=True)
        try:
            await verify(browser, 390, "dark")
            await verify(browser, 1366, "light")
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
