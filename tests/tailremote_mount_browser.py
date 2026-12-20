"""Keep private remote desktop hosts out of frames, without auto-launching on navigation."""
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = "https://home.example.ts.net:7443/"


def verify(browser, width, theme, mode):
    context = browser.new_context(viewport={"width": width, "height": 844}, color_scheme=theme,
                                  is_mobile=width < 820, has_touch=width < 820, service_workers="block")
    page = context.new_page()
    context.set_default_timeout(5500)
    context.new_cdp_session(page).send("Network.enable")
    errors = []
    launches = []
    mount = dict(id="tailremote", name="TailRemote", url=DESKTOP, openMode=mode)
    normal = dict(id="app", name="Easel", url="https://unrelated.example.ts.net:7443/", openMode="direct")

    def serve(route):
        req = route.request
        u = urlsplit(req.url)
        if req.url == DESKTOP:
            launches.append((req.resource_type, req.headers.get("referer")))
            return route.fulfill(content_type="text/html", headers={"X-Frame-Options": "DENY"},
                                 body="<title>Remote test</title>Ready")
        if req.url.startswith(normal["url"]):
            return route.fulfill(content_type="text/html", body="Other app")
        if u.path == "/":
            return route.fulfill(path=ROOT / "index.html")
        if u.path.startswith("/static/"):
            return route.fulfill(path=ROOT / u.path.lstrip("/"))
        if u.path.startswith(("/p/", "/n/")):
            errors.append("Unexpected proxy")
            return route.abort()
        if u.path == "/api/mounts/all":
            return route.fulfill(json={"ok":True, "nodes":[dict(id="local",name="Home",online=True,
                                  supported=True,mounts=[mount,normal])]})
        if u.path == "/api/mounts/test":
            return route.fulfill(json=dict(ok=True,reachable=True,frameBlocked=True,ms=2,status=200,title="TailRemote"))
        if u.path == "/api/nodes":
            return route.fulfill(json={"ok":True, "nodes":[dict(id="local",name="Home",online=True)]})
        if req.method in ("POST", "PATCH", "DELETE"):
            errors.append(f"Unexpected {req.method} to {u.path}")
        return route.fulfill(json={"ok":True})

    def check_launch(trigger):
        count = len(launches)
        before = page.url
        with context.expect_page() as popup:
            trigger()
        child = popup.value
        expect(child).to_have_title("Remote test")
        assert child.url == DESKTOP and child.evaluate("!window.opener && window===top")
        child.close()
        assert launches[count:] == [("document", None)], launches
        assert page.url == before and page.locator("#webFrameHost iframe").count() == 0
        assert page.evaluate("BridgeMounts.getViewMode()") == "home"

    context.route("**/*", serve)
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    try:
        page.goto("http://bridge.test/static/ui-kit.html")
        assert page.evaluate("!!window.ABUI")
        expect(page.locator(".queued-tray.on").first).to_be_visible()
        page.goto("http://bridge.test/#web/local/tailremote")
        page.evaluate("theme=>document.documentElement.dataset.theme=theme",theme)
        link = page.get_by_role("link", name="TailRemote，在新标签页打开")
        expect(link).to_be_visible()
        expect(page).to_have_url("http://bridge.test/#web")
        page.reload()
        expect(link).to_be_visible()
        assert not launches and len(context.pages) == 1
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        assert page.evaluate("!BridgeMounts.needsOwnTab({name:'TailRemote',url:'https://evil.example:7443/'})")
        assert page.evaluate("!BridgeMounts.needsOwnTab({name:'TailRemote',url:'https://home.example.ts.net:7443/?token=secret'})")
        if os.getenv("AB_MOUNT_SCREENSHOTS"):
            page.wait_for_timeout(300)
            page.screenshot(path=str(Path(os.environ["AB_MOUNT_SCREENSHOTS"])/f"mount-{width}.png"))
        check_launch(link.tap if width < 820 else link.click)
        check_launch(lambda:link.press("Enter"))
        check_launch(lambda:link.press("Space"))
        assert page.evaluate("JSON.parse(localStorage.ab_recent_apps)[0]")=="local:tailremote"
        more=page.locator(".web-standalone .web-card-more")
        more.press("Enter")
        expect(page.locator("#webCardMorePop")).to_be_visible()
        assert len(launches)==3
        check_launch(page.get_by_text("新标签直连打开",exact=True).click)
        page.evaluate("BridgeMounts.openModal('local','tailremote')")
        expect(page.locator("#wmModeHint")).to_contain_text("新标签页")
        expect(page.locator("#wmModeSeg")).to_be_hidden()
        page.locator("#wmTestBtn").click()
        expect(page.locator("#wmTestResult")).to_contain_text("新标签页")
        page.evaluate("closeModal('webMountModal')")
        page.wait_for_timeout(250)
        page.evaluate("openCmdPalette()")
        page.fill("#cmdInput","TailRemote")
        check_launch(page.locator("#cmdList .pop-item").filter(has_text="TailRemote").first.click)
        page.wait_for_timeout(250)
        page.locator(".web-card").filter(has_text="Easel").click()
        expect(page.frame_locator("#webFrameHost iframe").locator("body")).to_have_text("Other app")
        page.go_back()
        expect(link).to_be_visible()
        assert len(launches)==5 and not errors, (launches,errors)
        # Opening a running app resumes the existing iframe, including its unsent input.
        old=page.frame_locator("#webFrameHost iframe").locator("body")
        old.evaluate("el=>el.textContent='unsaved work'")
        page.locator(".web-continue").click()
        expect(old).to_have_text("unsaved work")
        page.locator("#webViewerHomeBtn").click()
        expect(link).to_be_visible()
        expect(page).to_have_url("http://bridge.test/#web")
        page.locator("#webAddBtn").click()
        expect(page.locator("#wmInsecureTls")).not_to_be_checked()
        direct = page.locator('#wmModeSeg [data-mode=direct]')
        direct.focus()
        page.wait_for_timeout(90)
        expect(direct).to_be_focused()
        page.keyboard.press("ArrowRight")
        expect(page.locator('#wmModeSeg [data-mode=proxy]')).to_have_attribute("aria-checked","true")
        page.locator("#wmUrl").fill("https://example.test/page")
        page.locator("#wmTestBtn").click()
        page.locator("#wmUrl").fill("https://other.example.test/page")
        expect(page.locator('#wmTestResult')).to_be_empty()
        assert not errors, errors
        print(width,theme,mode,"card, keyboard, menu, search, edit, history and unrelated iframe passed",flush=True)
    finally:
        context.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge",headless=True)
        try:
            verify(browser,390,"dark","direct")
            verify(browser,1366,"light","proxy")
        finally:
            browser.close()
