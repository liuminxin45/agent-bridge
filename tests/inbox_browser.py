"""Standalone Edge regression for request decisions, history and notification catch-up."""
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width, theme):
    page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=width < 820,
                            has_touch=width < 820, color_scheme=theme, service_workers="block")
    page.set_default_timeout(6500)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    session = {"id": "example", "title": "游戏工坊 · 检查项目", "live": "running", "liveSource":"bridge", "execution":{"owner":"bridge","running":True,"canSteer":True,"canStop":True,"canSend":True,"revision":"r"}}
    pending = [{"kind": "permission", "agent": "codex", "sessionId": "example", "turnId": "t",
                "status": "pending", "version": "v", "interactionId": "abc",
                "expiresMs": int(time.time()*1000)+600000,
                "review": {"operation": "command", "reason": "读取当前应用的版本信息",
                           "command": "git status --short", "canApprove": True, "cwd": "D:/Projects/Game"}}]
    notif = {"id": "notice", "type": "session.turn.completed", "ts": int(time.time()*1000),
             "agent": "codex", "sessionId": "example"}
    policy = {"version": "initial", "enabled": False, "sessionId": "example", "active": "full"}
    decisions = []
    sends = []
    review_queries = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/" or path.startswith("/static/"):
            return route.fulfill(path=ROOT / (path.lstrip("/") or "index.html"))
        if path.endswith("/health"):
            return route.fulfill(json={"ok": "/codex/" in path, "installed": "/codex/" in path})
        if path == "/api/nodes":
            return route.fulfill(json={"ok":True, "nodes":[{"id":"local","name":"本机","quality":"good","online":True},
                                                           {"id":"lab","name":"工作室","remote":True,"quality":"good","online":True}]})
        if path == "/api/n/lab/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [dict(session,title="异地同名会话")]})
        if path == "/api/n/lab/interactions":
            assert "details=" not in route.request.url
            return route.fulfill(json={"ok":True, "interactions":[dict(pending[0],kind="question",interactionId="q")] if pending else []})
        if path == "/api/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [session]})
        if path.endswith("/reading"):
            return route.fulfill(json={"ok": True, "records": [{"kind":"review","agent":"codex","sid":"example",
                                "data":{"action":"pending"},"ref":"sample"}], "record":route.request.post_data_json})
        if path == "/api/codex/transcript/example":
            return route.fulfill(json={"ok": True, **session, "messages": [{"role":"model", "text":"检查当前工作区。", "idx":0}]})
        if path == "/api/interactions":
            if "details=1" in route.request.url:
                review_queries.append(route.request.url)
                items = pending
            else:
                items = [{k:v for k,v in x.items() if k != "review"} for x in pending]
            return route.fulfill(json={"ok": True, "reviewMode": policy, "interactions": items, "notifications": [notif]})
        if path == "/api/codex/send":
            sends.append(route.request.post_data_json)
            return route.fulfill(json={"ok":True,"steered":True})
        if path == "/api/interactions/policy":
            policy["enabled"] = route.request.post_data_json["enabled"]
        if path == "/api/interactions/respond":
            decisions.append(route.request.post_data_json)
            pending.clear()
        return route.fulfill(json={"ok": True})

    def capture(name):
        if folder := os.environ.get("BRIDGE_SCREENSHOTS"):
            page.screenshot(path=Path(folder) / f"{width}-inbox-{name}.png")

    page.route("**/*", serve)
    try:
        page.goto("http://bridge.test/#codex/example")
        page.evaluate("document.documentElement.dataset.theme=" + repr(theme))
        card = page.locator("#convCardsHost .ix-review")
        expect(card).to_be_visible()
        expect(card).to_contain_text("git status --short")
        assert review_queries and all("session_id=example" in q and "agent=codex" in q for q in review_queries)
        assert card.evaluate("m => m.scrollWidth <= m.clientWidth")
        assert page.evaluate("""async () => {
            const card = document.querySelector('.ix-review');
            await BridgeInbox.refresh();
            return card === document.querySelector('.ix-review');
        }""")
        capture("request")
        modal = page.locator("#inboxModal")
        page.evaluate("BridgeInbox.openPolicy()")
        expect(modal).to_contain_text("Codex 执行授权")
        if width < 820:
            page.evaluate("openModal('filePreviewModal')")
            page.evaluate("openLightbox('/static/icon.svg')")
            page.go_back()
            expect(page.locator("#imgLightbox")).not_to_be_visible()
            expect(page.locator("#filePreviewModal")).to_be_visible()
            page.go_back()
            expect(page.locator("#filePreviewModal")).not_to_be_visible()
            expect(modal).to_be_visible()
            page.go_back()
            expect(modal).not_to_be_visible()
            page.go_forward()
            expect(modal).to_be_visible()
        page.once("dialog", lambda d: d.accept())
        modal.locator("[data-inbox=policy]").click()
        expect(modal).to_contain_text("切换为完整访问")
        policy["readOnly"] = True
        modal.locator("[data-inbox=refresh]").click()
        expect(modal).to_contain_text("只读评审")
        expect(modal.locator("[data-inbox=policy]")).to_have_count(0)
        modal.locator("[data-inbox=close]").click()
        expect(modal).not_to_be_visible()
        if width > 820:
            page.locator('[data-filter="ready"]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(1)
            page.locator('[data-filter="active"]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(1)
            page.locator('[data-filter="waiting"]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(1)
            page.locator("#nodeSel").click()
            page.locator('[data-pick-node=""]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(2)
            expect(page.locator("#sideList")).to_contain_text("工作室")
            capture("nodes")
            page.locator('[data-filter="ready"]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(2)
            page.locator('[data-filter="waiting"]').click()
            page.locator("#nodeSel").click()
            page.locator('[data-pick-node="local"]').click()
            expect(page.locator('[data-inbox="go"]')).to_have_count(1)
        allow = card.locator("[data-inbox=allow]")
        page.evaluate("window.dispatchEvent(new Event('offline'))")
        expect(allow).to_be_disabled()
        page.evaluate("window.dispatchEvent(new Event('online'))")
        expect(allow).to_be_enabled()
        page.once("dialog", lambda d: d.dismiss())
        allow.click()
        assert not decisions
        page.once("dialog", lambda d: d.accept())
        allow.click()
        expect(allow).not_to_be_visible()
        assert len(decisions) == 1 and decisions[0]["confirmed"] and decisions[0]["action"] == "allow_once"
        assert decisions[0]["version"] == "v" and decisions[0]["turnId"] == "t"
        if width > 820:
            expect(page.locator('[data-inbox="go"]')).to_have_count(0)
            page.locator('[data-filter="all"]').click()
        page.locator('[data-notice-bell]:visible').first.click()
        modal = page.locator("#eventsModal")
        expect(modal).to_contain_text("任务已完成")
        modal.locator("[data-nc=read]").click()
        expect(modal.locator("[data-nc=read]")).to_have_count(0)
        capture("history")
        page.evaluate("closeEventsModal()")
        expect(modal).not_to_be_visible()
        assert page.evaluate("""() => {
            const key = 'ab_notify_prefs_v1', banners = () => document.querySelectorAll('.ab-notif-banner').length;
            const send = id => BridgeWebhooks.notifyRemote('lab', {type:'session.turn.completed',agent:'codex',
                sessionId:'example',id,command:'sensitive details'});
            const prefs = {enabled:true,sound:false,vibrate:false,merge:120};
            send('off');
            if (banners()) return false;
            const time = delta => new Date(Date.now()+delta*60000).toTimeString().slice(0,5);
            localStorage.setItem(key, JSON.stringify({...prefs,quietFrom:time(-2),quietTo:time(2)}));
            send('quiet');
            if (banners()) return false;
            localStorage.setItem(key, JSON.stringify(prefs));
            send('on'); send('merge');
            localStorage.removeItem(key);
            return banners() === 1 && !document.querySelector('.ab-notif-banner').textContent.includes('sensitive details');
        }"""
        )
        page.locator("#inp").fill("保留原音效")
        page.locator("#sendBtn").click(delay=620)
        expect(page.locator("#pickGuide")).to_be_visible()
        assert not sends
        page.locator("#pickGuide").click()
        page.wait_for_timeout(180)
        assert len(sends) == 1 and sends[0].get("steer") is True, sends
        assert not errors, errors
        print(width, "PASS")
    finally:
        page.close()


if __name__ == "__main__":
    with sync_playwright() as p:
        edge = p.chromium.launch(channel="msedge", headless=True)
        try:
            for w, t in [(390,"dark"), (1366,"light"), (360,"light")]:
                verify(edge,w,t)
        finally:
            edge.close()
