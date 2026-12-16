"""Run with Playwright and Edge. All requests, including SSE, stay in this test."""
import asyncio
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright, expect


ROOT = Path(__file__).resolve().parents[1]


async def verify(browser, width, theme):
    context = await browser.new_context(viewport={"width": width, "height": 844},
                                        is_mobile=width < 820, has_touch=width < 820,
                                        color_scheme=theme, service_workers="block")
    page = await context.new_page()
    page.set_default_timeout(4500)
    errors, sends, streams = [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    session = {"id": "test", "title": "跨端投递", "live": "idle", "liveSource": ""}
    transcript = {"ok": True, "messages": [{"idx": 0, "role": "model", "text": "上一轮已完成。"}],
                  "queuePaused": False, "queuedMessages": [], "pendingUserMessages": []}
    bridge = {"id": "q_a", "text": "检查项目", "canStart": False}
    native = {"id": "cxq_a", "text": bridge["text"], "source": "codex-native",
              "readonly": False, "canStart": False, "canSteer": False, "canEdit": True}
    wait_for_stream_close = asyncio.Event()

    async def serve(route):
        request = route.request
        path = urlsplit(request.url).path
        if path.startswith("/static/"):
            return await route.fulfill(path=ROOT / path.lstrip("/"))
        if path == "/":
            return await route.fulfill(path=ROOT / "index.html")
        if path.endswith("/health"):
            installed = path == "/api/codex/health"
            return await route.fulfill(json={"installed": installed, "ok": installed})
        if path == "/api/codex/sessions":
            return await route.fulfill(json={"ok": True, "sessions": [session]})
        if path == "/api/codex/transcript/test":
            return await route.fulfill(json={**transcript, **session})
        if path == "/api/stream/test":
            streams.append(path)
            await wait_for_stream_close.wait()
            return await route.fulfill(content_type="text/event-stream", body=": end\n\n")
        if path == "/api/codex/send":
            body = request.post_data_json
            sends.append(body["content"])
            submission = {"mid": body["mid"], "text": body["content"],
                          "ts": int(time.time() * 1000), "queueItemId": native["id"]}
            receipt = {"queued": True, "transport": "codex-app-server"}
            if len(sends) == 1:
                bridge["mid"] = body["mid"]
                transcript["queuedMessages"] = [bridge]
            else:
                receipt.update(transport="codex-queue", submission=submission)
                submission["deliveryUnknown"] = len(sends) > 2
                transcript["pendingUserMessages"] = [submission]
                if len(sends) == 2:
                    native["mid"] = body["mid"]
                    transcript["queuedMessages"] = [native]
                else:
                    receipt.update(deliveryUnknown=True, queued=False)
                    transcript["queuedMessages"] = []
            return await route.fulfill(json={**transcript, **session, **receipt})
        if path == "/api/queue":
            assert request.post_data_json["action"] == "steer"
            transcript["queuedMessages"] = [native]
            return await route.fulfill(json={**transcript, "dispatched": True, "dispatchedItem": bridge,
                                             "sendResult": {"transport": "codex-queue", "queued": True}})
        return await route.fulfill(json={"ok": True})

    async def screenshot(name):
        if folder := os.environ.get("BRIDGE_SCREENSHOTS"):
            await page.screenshot(path=Path(folder) / f"{width}-{theme}-{name}.png")

    await page.route("**/*", serve)
    try:
        await page.goto("http://bridge.test/static/ui-kit.html")
        await page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
        await expect(page.locator(".queued-tray.on").first).to_be_visible()
        await screenshot("kit")
        await page.locator(".queued-tray.on").first.scroll_into_view_if_needed()
        await screenshot("kit-queue")
        await page.goto("http://bridge.test/#codex/test")
        await page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
        await expect(page.locator("#msgList")).to_contain_text("上一轮已完成")
        tray = page.locator("#queuedTurnsTray")
        button = page.locator("#sendBtn")
        composer = page.locator("#inp")

        async def send(message):
            await composer.fill(message)
            await button.click()

        async def check_idle(message):
            await expect(tray).to_contain_text(message)
            await expect(button).to_have_attribute("data-mode", "send")
            assert not streams
            assert await tray.evaluate("el => [el, ...el.querySelectorAll('.qt-head,.qt-item')].every(x => x.scrollWidth <= x.clientWidth)")
            assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            await expect(page.locator("#msgList .msg.user")).to_have_count(0)

        await send(bridge["text"])
        await check_idle("等待桌面端释放会话")
        await expect(tray.locator(".qt-steer-btn")).to_be_disabled()
        await expect(tray.locator('[aria-label="发送队列"]')).to_have_count(0)
        await screenshot("bridge")
        await send(bridge["text"])
        await expect(composer).to_have_value(bridge["text"])
        await expect(page.locator("#toast")).to_contain_text("未重复发送")
        await composer.fill("")
        bridge["canStart"] = True
        await page.evaluate("BridgeApp.reloadCurrentSilent()")
        await check_idle("等待投递")
        await tray.locator(".qt-steer-btn").click()
        await check_idle("Codex 已接收")
        await expect(tray).to_contain_text("等待执行")
        transcript["queuedMessages"] = []
        await page.evaluate("BridgeApp.reloadCurrentSilent()")
        sent_at = time.monotonic()
        await send(native["text"])
        await check_idle("Codex 已接收")
        await expect(tray.locator(".qt-steer-btn")).to_be_disabled()
        await expect(tray.locator('[aria-label="编辑"]')).to_be_enabled()
        await expect(tray.locator('[aria-label="删除排队消息"]')).to_be_enabled()
        await screenshot("native")
        transcript["queuedMessages"] = [native, {**bridge, "text": "继续检查", "canStart": False}]
        await page.evaluate("BridgeApp.reloadCurrentSilent()")
        await check_idle("等待投递")
        await expect(tray.locator(".qt-item").first).to_contain_text("Codex 已接收")
        await expect(tray.locator('[aria-label="发送队列"]')).to_have_count(0)
        await screenshot("mixed")
        transcript["queuedMessages"] = [native]
        await send(native["text"])
        await expect(page.locator("#toast")).to_contain_text("未重复发送")
        await composer.fill("")
        # No manual refresh. Check detection of a desktop writer taking the
        # queued message after the initial burst of transcript requests.
        await asyncio.sleep(max(0, sent_at + 8.5 - time.monotonic()))
        assert not streams
        session.update(live="running", liveSource="desktop")
        transcript["messages"].append({"role": "user", "idx": 1, "text": native["text"],
                                       "submissionMid": native["mid"], "ts": int(time.time() * 1000)})
        transcript.update(queuedMessages=[], pendingUserMessages=[])
        await expect(button).to_have_attribute("data-mode", "stop", timeout=4500)
        await expect(tray).to_be_hidden()
        await expect(page.locator("#msgList .msg.user")).to_have_count(1)
        await expect(page.locator("#convCardsHost")).to_contain_text("正在思考")
        await screenshot("running")
        session.update(live="idle", liveSource="")
        await page.evaluate("BridgeApp.reloadCurrentSilent()")
        await expect(button).to_have_attribute("data-mode", "send")
        await send("核对回执")
        await expect(page.locator("#msgList .msg.user").last).to_contain_text("待 Codex 确认")
        await expect(button).to_have_attribute("data-mode", "send")
        assert len(streams) == 1
        await screenshot("unknown")
        await send("核对回执")
        await expect(page.locator("#toast")).to_contain_text("未重复发送")
        await composer.fill("")
        session.update(live="running", liveSource="desktop")
        await page.evaluate("BridgeApp.reloadCurrentSilent()")
        await expect(button).to_have_attribute("data-mode", "stop")
        await send("下一条")
        await expect(page.locator("#toast")).to_contain_text("等待 Codex 确认")
        await expect(button).to_have_attribute("data-mode", "stop")
        assert len(streams) == 2, streams
        assert sends == ["检查项目", "检查项目", "核对回执", "下一条"], sends
        assert not errors, errors
        print(width, theme, "queue receipts and desktop running state passed")
    finally:
        wait_for_stream_close.set()
        await context.close()


async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(channel="msedge", headless=True)
        try:
            await asyncio.gather(verify(browser, 390, "dark"), verify(browser, 1366, "light"))
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
