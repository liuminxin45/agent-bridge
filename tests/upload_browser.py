"""Isolated Playwright/Edge regression. Set BRIDGE_SLOW_UPLOAD=126 to test a two-minute upload."""
import asyncio
import base64
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.async_api import async_playwright, expect


ROOT = Path(__file__).resolve().parents[1]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")


def image(name, size):
    return {"name": name, "mimeType": "image/png", "buffer": PNG.ljust(size, b"\0")}


async def verify(browser, width, theme):
    mobile = width < 820
    delay = float(os.getenv("BRIDGE_SLOW_UPLOAD", "2")) if mobile else 1
    context = await browser.new_context(viewport={"width": width, "height": 844},
                                        is_mobile=mobile, has_touch=mobile,
                                        color_scheme=theme, service_workers="block")
    page = await context.new_page()
    page.set_default_timeout(6500)
    session = {"id": "test", "title": "附件上传", "live": "idle", "ws": "D:/Workspace"}
    transcript = {"ok": True, **session, "messages": [{"idx": 0, "role": "model", "text": "请上传图片。"}]}
    results, posts, sends, errors = {}, [], [], []
    retry_ids, imports = [], []
    first_started = asyncio.Event()
    page.on("pageerror", lambda exc: errors.append(str(exc)))

    def console(msg):
        if msg.type == "error" and not any(path in msg.location.get("url", "") for path in (
                "/api/upload-chunk", "/api/fs/import-attachment")):
            errors.append(msg.text)

    page.on("console", console)

    async def chunk(route, q):
        uid, offset, total = q["uid"], int(q["offset"]), int(q["total"])
        assert re.fullmatch("[0-9a-f]{32}", uid)
        current = results.setdefault(uid, dict(ok=True, found=True, stage="receiving", received=0, total=total))
        size = len(route.request.post_data_buffer)
        assert 0 < size <= 512 * 1024 and offset + size <= total
        assert current["received"] == offset, (current, offset)
        posts.append((total, offset))
        if total in (7600, 8100, 8600) and offset == 0:
            current["received"] = 2024
            return await route.fulfill(status=400, json={"ok": False, "error": "连接中断"})
        if total == 5000:
            return await route.fulfill(status=413, json={"ok": False, "error": "文件过大"})
        if total == 6100:
            retry_ids.append(uid)
            if len(retry_ids) == 1:
                return await route.fulfill(status=400, json={"ok": False, "error": "请重试"})
        if total == 137329 and offset == 0:
            # A transient disconnect after durable partial receipt.
            current["received"] = 8192
            return await route.abort("connectionreset")
        if total == 53000 and offset == 0:
            # Real elapsed time, with fresh server progress between polls.
            first_started.set()
            steps = max(5, int(delay))
            for step in range(1, steps + 1):
                await asyncio.sleep(delay / steps)
                current["received"] = size * step // steps
        current["received"] = offset + size
        if current["received"] == total:
            aid = f"att_{total:016x}"
            current.update(stage="done", files=[dict(id=aid, name=names.get(total, "重试.png"), size=total, is_image=True,
                                                      mime="image/png", url="/api/attachments/" + aid)])
            if total == 53000:
                # The server committed the file, but the final response never arrived.
                return await route.abort("connectionreset")
        await route.fulfill(json=current)

    async def serve(route):
        u = urlsplit(route.request.url)
        path = u.path
        q = {k: values[0] for k, values in parse_qs(u.query).items()}
        if path.startswith("/static/"):
            return await route.fulfill(path=ROOT / path.lstrip("/"))
        if path == "/":
            return await route.fulfill(path=ROOT / "index.html")
        if path == "/api/nodes":
            return await route.fulfill(json={"ok": True, "nodes": [{"id": "local", "name": "Home", "online": True}]})
        if path.endswith("/health"):
            installed = path == "/api/codex/health"
            return await route.fulfill(json={"installed": installed, "ok": installed})
        if path == "/api/codex/sessions":
            return await route.fulfill(json={"ok": True, "sessions": [session]})
        if path == "/api/codex/transcript/test":
            return await route.fulfill(json=transcript)
        if path == "/api/upload-status":
            return await route.fulfill(json=results.get(q["uid"], {"ok": True, "found": False}))
        if path == "/api/upload-chunk":
            try:
                return await chunk(route, q)
            except Exception as exc:
                errors.append(repr(exc))
                return await route.fulfill(status=400, json={"ok": False, "error": "Invalid chunk"})
        if path == "/api/fs/import-attachment":
            imports.append(route.request.post_data_json)
            if not imports[-1]["copy"]:
                return await route.fulfill(status=409, json={"ok": False, "conflict": True, "error": "存在同名文件"})
            return await route.fulfill(json={"ok": True, "path": "BridgeImports/copy.png"})
        if path == "/api/fs/files":
            return await route.fulfill(json={"ok": True, "files": ["docs/one.md"]})
        if path.startswith("/api/attachments/"):
            return await route.fulfill(body=PNG, content_type="image/png")
        if path == "/api/codex/send":
            sends.append(route.request.post_data_json["attachments"])
            return await route.fulfill(json=transcript)
        return await route.fulfill(json={"ok": True})

    async def capture(name):
        if folder := os.getenv("BRIDGE_SCREENSHOTS"):
            await page.screenshot(path=Path(folder) / f"{width}-{theme}-{name}.png")

    names = {53000: "第一张.png", 137329: "第二张.png"}
    await context.route("**/*", serve)
    try:
        await page.goto("http://bridge.test/static/ui-kit.html")
        await page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
        assert await page.evaluate("!!window.ABUI")
        tray = page.locator("#ukQueueHost .queued-tray.on")
        await expect(tray).to_be_visible()
        await capture("kit")
        await tray.scroll_into_view_if_needed()
        await capture("kit-queue")
        await page.goto(("http" if mobile else "https") + "://bridge.test/#codex/test")
        await page.evaluate("document.documentElement.dataset.theme = " + repr(theme))
        await expect(page.locator("#msgList")).to_contain_text("请上传图片")
        picker = page.locator("#fileInpImg")
        preview = page.locator("#attPreview")
        send = page.locator("#sendBtn")
        if not mobile:
            drag = await page.evaluate_handle("""() => {
                const data = new DataTransfer();
                data.items.add(new File(["example"], "sample.txt", {type: "text/plain"}));
                return data;
            }""")
            await page.locator("#msgList").dispatch_event("dragenter", {"dataTransfer": drag})
            zones = page.locator("#dropOverlay [data-file-action]")
            await expect(zones).to_have_text(["附到消息", "放入工作区", "引用已有文件"])
            await zones.nth(1).dispatch_event("dragover", {"dataTransfer": drag})
            await capture("drop")
            await zones.nth(1).dispatch_event("drop", {"dataTransfer": drag})
            await expect(page.locator("#uploadDialog")).to_contain_text("sample.txt")
            await page.keyboard.press("Escape")
            await expect(page.locator("#uploadDialog")).to_be_hidden()
            assert not imports and not posts
            await drag.dispose()
        await picker.set_input_files([image(name, size) for size, name in names.items()])
        await expect(preview.locator(".att-item")).to_have_count(2)
        await asyncio.wait_for(first_started.wait(), timeout=6)
        if mobile:
            await expect(preview).to_contain_text("等待上传")
            assert posts == [(53000, 0)], (posts, errors)
        await capture("upload")
        assert await page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if delay > 122:
            await asyncio.sleep(121)
            await expect(preview.locator(".is-uploading").first).to_contain_text("上传中")
            await expect(preview.locator(".is-error")).to_have_count(0)
            assert posts == [(53000, 0)], posts
            await capture("over-120s")
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(
            2, timeout=15000 + delay * 1000)
        assert posts.count((53000, 0)) == posts.count((137329, 0)) == 1 and (137329, 8192) in posts
        await expect(preview.locator(".att-name")).to_have_text(list(names.values()))
        await capture("restored")
        await picker.set_input_files(image("失败.png", 5000))
        await expect(preview.locator(".is-error")).to_be_visible()
        await page.locator("#inp").fill("请检查这两张图")
        await send.click()
        await expect(page.locator("#toast")).to_contain_text("重试或移除")
        assert not sends
        await capture("blocked")
        await preview.locator(".is-error .att-del").click()
        # Cancel before connectivity returns, then test an explicit retry.
        await page.evaluate("Object.defineProperty(navigator, 'onLine', {configurable:true, value:false})")
        await picker.set_input_files(image("取消.png", 6000))
        await expect(preview).to_contain_text("等待网络恢复")
        await preview.locator(".is-uploading .att-del").click()
        await picker.set_input_files(image("重试.png", 6100))
        await expect(preview).to_contain_text("等待网络恢复")
        await page.evaluate("delete navigator.onLine; window.dispatchEvent(new Event('online'))")
        await preview.locator(".is-error .att-retry").click()
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(3)
        assert len(retry_ids) == 2 and retry_ids[0] == retry_ids[1]
        assert not any(size == 6000 for size, _ in posts)
        await preview.locator(".att-item").filter(has_text="重试.png").locator(".att-del").click()
        async with page.expect_response("**/api/codex/send"):
            await send.click()
        assert sends == [[f"att_{size:016x}" for size in names]], sends
        await page.reload()
        await expect(page.locator("#msgList")).to_contain_text("请上传图片")
        # Metadata is isolated per device, agent and session. No original bytes by default.
        names.update({7600: "恢复.png", 7750: "后选.png", 8100: "回执.png", 8600: "缓存.png", 9100: "导入.png"})
        await picker.set_input_files([image(names[k], k) for k in (7600, 7750)])
        await expect(preview.locator(".is-error")).to_have_count(1)
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(1)
        records = await page.evaluate("BridgeUploads.records()")
        assert len(records) == 1 and len(records[0]['preparedInfo']['hash']) == 64
        assert "blob" not in records[0]['preparedInfo']
        await page.reload()
        await expect(preview).to_contain_text("重选原文件")
        await capture("reselect")

        async def reselect(file):
            async with page.expect_file_chooser() as selection:
                await preview.locator(".is-error .att-retry").click()
            await (await selection.value).set_files(file)

        wrong = image(names[7600], 7600)
        wrong["buffer"] = wrong["buffer"][:-1] + b"x"
        await reselect(wrong)
        await expect(preview).to_contain_text("文件不同")
        await reselect(image(names[7600], 7600))
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(2)
        assert [p for p in posts if p[0] == 7600] == [(7600, 0), (7600, 2024)]
        await expect(preview.locator(".att-name")).to_have_text([names[7600], names[7750]])

        # Simulate the original host committing after the browser disconnects.
        await picker.set_input_files(image(names[8100], 8100))
        await expect(preview.locator(".is-error")).to_have_count(1)
        record, = await page.evaluate("BridgeUploads.records()")
        results[record["serverUid"]].update(received=8100, stage="done",
            files=[dict(id="att_0000000000008100", size=8100, name=names[8100], url="/api/attachments/demo")])
        await page.reload()
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(3)
        assert [p for p in posts if p[0] == 8100] == [(8100, 0)]

        await page.wait_for_timeout(420)
        await page.locator("#attBtn").click()
        await capture("actions")
        await page.locator("#uploadOptions").click()
        await page.locator("#uploadDialog .upd-switch-row").click()
        assert await page.evaluate("BridgeUploads.remember()")
        await page.locator("#uploadDialog .icon-btn").click()
        await picker.set_input_files(image(names[8600], 8600))
        await expect(preview.locator(".is-error")).to_have_count(1)
        await page.reload()
        await expect(preview.locator(".att-item:not([data-upload-uid])")).to_have_count(4)
        assert [p for p in posts if p[0] == 8600] == [(8600, 0), (8600, 2024)]
        await page.wait_for_timeout(420)
        await page.locator("#attBtn").click()
        async with page.expect_file_chooser() as selection:
            await page.locator("#workspaceImport").click()
        await (await selection.value).set_files(image(names[9100], 9100))
        await expect(page.locator("#uploadDialog")).to_contain_text("BridgeImports")
        await capture("import")
        assert not imports
        await page.locator("#uploadConfirm").click()
        await expect(preview).to_contain_text("同名文件")
        await preview.locator(".is-error .att-retry").click()
        await page.locator("#uploadConfirm").click()
        await expect(preview.locator("[data-upload-uid]")).to_have_count(0)
        assert len(imports) == 2 and imports[-1]["copy"] and imports[-1]["ws"] == "D:/Workspace"
        assert imports[0]["attachmentId"] == imports[1]["attachmentId"]
        assert [p for p in posts if p[0] == 9100] == [(9100, 0)]
        await page.locator("#attBtn").click()
        await page.locator("#workspaceRef").click()
        await page.locator("#wsFilesList button").click()
        await expect(preview).to_contain_text("@one.md")
        assert await page.locator("#inp").input_value() == ""
        assert not await page.evaluate("BridgeUploads.records().length")
        assert not errors, errors
        print(width, theme, delay, "s upload, resume, lost response and failed attachment guard passed", posts)
    except Exception:
        print(width, "posts", posts, "errors", errors, flush=True)
        await capture("failed")
        raise
    finally:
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
