"""Browser coverage of cross-node recovery, disclosure, and handoff. Does not contact a real desktop."""
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def run(browser, width, theme):
    phone = width <= 820
    context = browser.new_context(viewport=dict(width=width,height=844), color_scheme=theme,
                                  is_mobile=phone, has_touch=phone, service_workers="block")
    page = context.new_page()
    page.set_default_timeout(5800)
    cdp = context.new_cdp_session(page)
    cdp.send("Network.enable")
    state = {"online":True}
    errors, posts = [], []
    local = dict(id="local", name="Home", quality="good", online=True)
    office = dict(id="office", name="Office", quality="good", remote=True, online=True, latency_ms=128)
    sample = dict(id="task", title="小岛速递 · 触控调试", live="idle", ws="D:/game", project="游戏工坊")
    messages = [dict(idx=0, role="user", text="让船跟着手指走，松开就停。改完发我试玩链接。"),
                dict(idx=1, role="model", text="已适配触控操作。手指滑出屏幕时，船也会立即停下。\n\n[打开试玩版](https://maker.taptap.cn/demo)")]
    page.on("pageerror", lambda e: errors.append(str(e)))

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path.startswith("/static/"):
            return route.fulfill(path=ROOT / path.lstrip("/"))
        if path == "/":
            return route.fulfill(path=ROOT / "index.html")
        if req.method == "POST":
            posts.append(path)
        resp = {"ok": True}
        if path == "/api/nodes":
            if state.get("fail"):
                return route.abort("failed")
            resp["nodes"] = [local, office if state["online"] else {**office,"online":False,"quality":"down","latency_ms":None}]
        if path.endswith("/workbench"):
            resp.update(sampled=int(time.time()*1000), targets={"office":"relay"}, entryPath="direct",
                        desktop="https://office.tail123.ts.net:7443", mobile="http://100.64.12.6:8765/")
        if path.endswith("/health"):
            resp["installed"] = "/codex/" in path
            resp["ok"] = resp["installed"]
        if path.endswith("/codex/sessions"):
            resp["sessions"] = [sample if "/n/office/" in path else dict(sample, title="本机对照",id="other")]
        if path.endswith("/codex/transcript/task"):
            resp.update(sample, messages=messages)
        if path.endswith("/fs/files"):
            resp["files"] = ["src/touch.ts"]
        return route.fulfill(json=resp)

    def shot(name):
        if os.getenv("AB_REMOTE_SHOTS"):
            d=Path(os.environ["AB_REMOTE_SHOTS"])
            d.mkdir(exist_ok=True, parents=True)
            page.wait_for_timeout(300)
            page.screenshot(path=str(d/f"{width}-{name}.png"))

    def refresh():
        with page.expect_response(lambda r: r.url.endswith('/api/nodes')):
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(100)

    page.route("**/*",serve)
    page.goto("http://bridge.test/static/ui-kit.html")
    expect(page.locator('.queued-tray.on').first).to_be_visible()
    page.goto("http://bridge.test/#@office/codex/task")
    page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
    expect(page.locator("#msgList")).to_contain_text("适配触控操作")
    expect(page.locator("#remoteSignal")).to_contain_text("中继")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    shot("chat")
    if width >= 1180:
        expect(page.locator("#remoteInspector")).to_be_visible()
        expect(page.locator("#remoteInspector")).to_contain_text("TapTap")
        page.locator("#remoteInspector").evaluate("e=>e.scrollTop=e.scrollHeight")
        shot("details")
        page.locator("#remoteToggle").click()
        expect(page.locator("#remoteInspector")).to_be_hidden()
        page.locator("#remoteToggle").click()
    else:
        page.locator("#remoteToggle").click()
        expect(page.locator("#remoteBody")).to_contain_text("TapTap")
        page.locator("#remoteBody").evaluate("e=>e.scrollTop=e.scrollHeight")
        shot("details")
        page.locator('#remotePanel [data-remote="close"]').click()
        page.wait_for_timeout(250)
    page.fill("#inp","只留在公司电脑")
    page.locator("#remoteSignal").click()
    expect(page.locator("#remoteBody")).to_contain_text("128 ms")
    shot("network")
    page.locator('#remotePanel [data-remote="save"]').click()
    assert page.evaluate("BridgeApp.isWeakNetwork()")
    page.locator('#remotePanel [data-remote="diagnostic"]').click()
    summary=page.locator("#rmSummary").inner_text()
    assert not any(v in summary for v in ("Office","ts.net","只留在","100.64.","小岛"))
    page.locator('#remotePanel [data-remote="close"]').click()
    page.wait_for_timeout(250)
    state["online"] = False
    refresh()
    expect(page.locator("#remoteBanner")).to_be_visible()
    expect(page.locator("#sendBtn")).to_be_disabled()
    assert page.evaluate("BridgeApp.getCurNode()") == "office"
    shot("offline")
    state["fail"] = True
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(300)
    assert page.evaluate("BridgeApp.getCurNode()") == "office"
    state.update(online=True, fail=False)
    refresh()
    expect(page.locator("#remoteBanner")).to_be_hidden()
    expect(page.locator("#inp")).to_have_value("只留在公司电脑")
    page.evaluate("window.open=(...args)=>{window.mockOpen=args};BridgeRemote.open('desktop')")
    expect(page.locator("#rmAddress")).to_have_value("https://office.tail123.ts.net:7443")
    shot("tailremote")
    page.fill("#rmAddress","https://evil.example/?token=NO")
    page.locator('[data-remote="launch"]').click()
    assert not page.evaluate("!!window.mockOpen")
    page.fill("#rmAddress","https://office.tail123.ts.net:7443")
    page.locator('[data-remote="launch"]').click()
    assert page.evaluate("window.mockOpen") == ["https://office.tail123.ts.net:7443", "_blank", "noopener,noreferrer"]
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_timeout(300)
    expect(page.locator("#inp")).to_have_value("只留在公司电脑")
    page.evaluate("BridgeRemote.open('phone')")
    page.wait_for_function("document.getElementById('rmQR')?.width === document.getElementById('rmQR')?.height && !!window.BridgeQR")
    shot("phone")
    page.locator('#remotePanel [data-remote="close"]').click()
    page.wait_for_timeout(250)
    page.evaluate("openCmdPalette()")
    page.fill("#cmdInput","touch")
    expect(page.locator("#cmdList")).to_contain_text("touch.ts")
    page.fill("#cmdInput","本机对照")
    page.locator("#cmdList").get_by_text("在 Home 搜索").click()
    expect(page.locator("#cmdList")).to_contain_text("本机对照")
    assert page.evaluate("BridgeApp.getCurNode()") == "office"
    page.evaluate("closeModal('cmdPalette')")
    page.wait_for_timeout(240)
    if phone:
        page.locator('[data-nav-page="actions"]').click()
        expect(page.locator("#mobileSheet")).to_be_visible()
        page.go_back()
        expect(page.locator("#mobileSheet")).to_be_hidden()
        assert page.evaluate("BridgeApp.getCurId()") == "task"
        page.go_forward()
        expect(page.locator("#mobileSheet")).to_be_visible()
        page.locator("#mobileSheet").get_by_text("设备与连接诊断").click()
        expect(page.locator("#remotePanel")).to_be_visible()
        page.go_back()
        expect(page.locator("#remotePanel")).to_be_hidden()
        assert page.evaluate("BridgeApp.getCurId()") == "task"
    page.evaluate("backToList({direct:true})")
    expect(page.locator("#rmSearch")).to_be_visible()
    shot("list")
    assert not [p for p in posts if p.endswith("/send")], posts
    assert not errors, errors
    print(width,theme,"passed",flush=True)
    context.close()


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="msedge",headless=True)
        try:
            for w,t in [(390,"dark"),(1366,"light"),(360,"light"),(1024,"dark")]:
                run(browser,w,t)
        finally:
            browser.close()
