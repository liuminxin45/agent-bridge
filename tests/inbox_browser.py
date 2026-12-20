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
    session = {"id": "example", "title": "游戏工坊 · 检查项目", "live": "idle"}
    pending = [{"kind": "permission", "agent": "codex", "sessionId": "example", "turnId": "t",
                "status": "pending", "version": "v", "interactionId": "abc",
                "expiresMs": int(time.time()*1000)+600000,
                "review": {"operation": "command", "reason": "读取当前应用的版本信息",
                           "command": "git status --short", "canApprove": True, "cwd": "D:/Projects/Game"}}]
    notif = {"id": "notice", "type": "session.turn.completed", "ts": int(time.time()*1000),
             "agent": "codex", "sessionId": "example"}
    policy = {"version": "initial", "enabled": False, "sessionId": "example", "active": "full"}
    decisions = []

    def serve(route):
        path = urlsplit(route.request.url).path
        if path == "/" or path.startswith("/static/"):
            return route.fulfill(path=ROOT / (path.lstrip("/") or "index.html"))
        if path.endswith("/health"):
            return route.fulfill(json={"ok": path == "/api/codex/health", "installed": path == "/api/codex/health"})
        if path == "/api/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [session]})
        if path == "/api/codex/transcript/example":
            return route.fulfill(json={"ok": True, **session, "messages": [{"role":"model", "text":"检查当前工作区。", "idx":0}]})
        if path == "/api/interactions":
            return route.fulfill(json={"ok": True, "reviewMode": policy, "interactions": pending, "notifications": [notif]})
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
        prompt = page.locator(".ix-chat-prompt")
        expect(prompt).to_be_visible()
        prompt.click()
        modal = page.locator("#inboxModal")
        expect(modal).to_contain_text("git status --short")
        assert modal.evaluate("m => m.scrollWidth <= m.clientWidth && m.querySelector('.ab-dialog-body').scrollWidth <= m.querySelector('.ab-dialog-body').clientWidth")
        capture("request")
        if width < 820:
            page.go_back()
            expect(modal).not_to_be_visible()
            page.go_forward()
            expect(modal).to_be_visible()
        allow = modal.locator("[data-inbox=allow]")
        page.once("dialog", lambda d: d.dismiss())
        allow.click()
        assert not decisions
        page.once("dialog", lambda d: d.accept())
        allow.click()
        expect(allow).not_to_be_visible()
        assert len(decisions) == 1 and decisions[0]["confirmed"] and decisions[0]["action"] == "allow_once"
        assert decisions[0]["version"] == "v" and decisions[0]["turnId"] == "t"
        page.once("dialog", lambda d: d.accept())
        modal.locator("[data-inbox=policy]").click()
        expect(modal).to_contain_text("切换为完整访问")
        modal.locator("[data-inbox=tab-history]").click()
        expect(modal).to_contain_text("任务已完成")
        modal.locator("[data-inbox=read]").click()
        expect(modal).not_to_contain_text("有未读")
        capture("history")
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
