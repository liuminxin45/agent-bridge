"""Headless Edge transport checks. All API calls are intercepted."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width):
    page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 820,
                            has_touch=width < 820, service_workers="block")
    page.set_default_timeout(5000)
    errors, sends, checks, queue = [], [], [], []
    state = {"status": "pending"}
    session = {"id": "test", "title": "消息回执", "live": "idle"}
    page.on("pageerror", lambda e: errors.append(str(e)))

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if url.path == "/":
            return route.fulfill(path=ROOT / "index.html")
        if url.path == "/api/nodes":
            return route.fulfill(json={"ok": True, "nodes": [{"id": "local", "name": "本机", "online": True}]})
        if url.path.startswith("/static/"):
            return route.fulfill(path=ROOT / url.path.lstrip("/"))
        if url.path.endswith("/health"):
            installed = url.path == "/api/codex/health"
            return route.fulfill(json={"ok": installed, "installed": installed})
        if url.path == "/api/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [session,dict(session,id="other",title="另一条会话")]})
        if url.path == "/api/codex/transcript/other":
            return route.fulfill(json={"ok":True,"id":"other","title":"另一条会话","messages":[]})
        if url.path == "/api/codex/transcript/test":
            return route.fulfill(json={"ok": True, **session, "messages": [{"role": "model", "text": "请说明需求"}],
                                       "queuedMessages": queue})
        if url.path == "/api/codex/send":
            sends.append(req.post_data_json)
            if state["status"] == "success":
                return route.fulfill(json={"ok": True, **session})
            # Simulate a request that reached the target but lost its response.
            return route.fulfill(status=502, json={"ok": False, "error": "lost"})
        if url.path == "/api/send-status":
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            checks.append(q)
            return route.fulfill(json={"ok": True, **q, **state, "result": {"id": "test"}})
        if url.path == "/api/queue":
            data = req.post_data_json
            assert data.get("editToken")
            if data["action"] == "edit_start":
                state["edit_token"]=data["editToken"]
            else:
                assert data["editToken"]==state["edit_token"]
            if data["action"] == "edit_cancel":
                return route.fulfill(json={"ok": True, "queuedMessages": queue})
            assert data["expectedUpdatedAt"] == 11
            if data["action"] == "edit_start":
                return route.fulfill(json={"ok": True, "queuedMessages": queue})
            assert data["action"] == "edit"
            queue[0].update(updatedAt=12, text="外部修改")
            return route.fulfill(json={"ok": False, "code": "QUEUE_VERSION_CONFLICT", "queuedMessages": queue})
        return route.fulfill(json={"ok": True})

    page.route("**/*", serve)
    page.goto("http://bridge.test/#codex/test")
    expect(page.locator("#msgList")).to_contain_text("请说明需求")
    page.fill("#inp", "丢包")
    page.click("#sendBtn")
    if width >= 820:
        expect(page.locator("#queueBar")).to_be_visible()
    expect(page.locator("#msgList")).to_contain_text("待核对")
    assert len(sends) == 1 and checks[0]["mid"] == sends[0]["mid"]
    page.reload()
    expect(page.locator("#msgList")).to_contain_text("待核对")
    page.evaluate("flushSendQueue(true)")
    assert len(sends) == 1 and len(checks) > 1
    state["status"] = "accepted"
    page.evaluate("flushSendQueue(true)")
    page.wait_for_function("async () => !(await BridgeIDB.getOutbox()).length")
    assert len(sends) == 1
    state["status"] = "missing"
    page.fill("#inp", "未收到")
    page.click("#sendBtn")
    expect(page.locator("#msgList")).to_contain_text("待核对")
    page.evaluate("openQueueModal()")
    if folder := os.environ.get("BRIDGE_SCREENSHOTS"):
        page.screenshot(path=Path(folder) / f"receipts-{width}.png", animations="disabled")
    with page.expect_response("**/api/codex/send"):
        page.click("#queueModal [data-retry]")
    page.wait_for_function("() => document.getElementById('toast').textContent.includes('仍待核对')")
    assert len(sends) == 3 and sends[1] == sends[2]
    state["status"] = "accepted"
    page.evaluate("flushSendQueue(true)")
    page.evaluate("closeModal('queueModal')")
    if width >= 820:
        page.evaluate("toggleSplitPane(true)")
        expect(page.locator("#splitInp")).to_be_hidden()
        page.evaluate("selectSession('other')")
        page.fill("#splitInp", "分屏消息")
        page.evaluate("sendSplit()")
        assert len(sends) == 4 and sends[-1]["mid"] == checks[-1]["mid"]
        assert sends[-1]["content"] == "分屏消息"
        assert sends[-1]["id"] == "test"
        page.evaluate("toggleSplitPane(false)")
        page.evaluate("selectSession('test')")
    queue.append({"id": "q_1", "text": "原消息", "updatedAt": 11})
    # The first refresh may coalesce with the just-completed split send.
    page.evaluate("BridgeApp.reloadCurrentSilent()")
    page.evaluate("BridgeApp.reloadCurrentSilent()")
    page.fill("#inp", "原目标草稿")
    page.click('#queuedTurnsTray [aria-label="编辑"]')
    page.fill("#inp", "保留我的修改")
    page.click("#sendBtn")
    expect(page.locator("#queuedTurnsTray")).to_contain_text("外部修改")
    expect(page.locator("#inp")).to_have_value("保留我的修改")
    if folder:
        page.screenshot(path=Path(folder) / f"conflict-{width}.png")
    # Missing nodes must not resolve an identically named session on this PC.
    page.evaluate("location.hash = '#@office/codex/test'")
    page.wait_for_function("BridgeApp.getCurNode() === 'office' && BridgeApp.getCurId() === 'test'")
    expect(page.locator("#inp")).to_have_value("")
    page.fill("#inp", "办公室草稿")
    count = len(sends)
    page.evaluate("send()")
    assert len(sends) == count
    page.evaluate("location.hash = '#codex/test'")
    page.wait_for_function("BridgeApp.getCurNode() === 'local'")
    expect(page.locator("#inp")).to_have_value("原目标草稿")
    page.evaluate("location.hash = '#@office/codex/test'")
    expect(page.locator("#inp")).to_have_value("办公室草稿")
    page.evaluate("location.hash = '#@%2E%2E/codex/test'")
    page.wait_for_function("!BridgeApp.getCurId()")
    assert page.evaluate("BridgeApp.getCurNode()") == "office"
    assert not errors, errors
    page.close()
    print(f"{width} receipt recovery, manual same-ID retry, queue version conflict passed")


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        for width in (390, 1366):
            verify(browser, width)
        browser.close()
