"""Exercise the real composer in Edge against isolated adapter snapshots."""
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width):
    mobile = width <= 820
    page = browser.new_page(viewport={"width": width, "height": 844}, is_mobile=mobile,
                            has_touch=mobile, color_scheme="dark" if mobile else "light",
                            service_workers="block")
    page.set_default_timeout(4500)
    errors, sent, stops, mutations, answers = [], [], [], [], []
    page.on("pageerror", lambda e: errors.append(str(e)))
    caps = dict(owner="bridge", running=True, canStop=True, canSend=True, canSteer=True,
                canStopAndSend=False, revision="turn-1")
    session = dict(id="test", title="手势与触控范围", live="running", liveSource="bridge")
    queue = [dict(id=f"q_{n}", mid=f"m{n}", text=f"请检查测试消息第 {n} 条。", updatedAt=100+n,
                  canEdit=True, canSteer=True, canStart=False) for n in range(3)]
    messages = [dict(idx=0, role="user", text="保留原来的音效。"),
                dict(idx=1, role="model", text="正在检查触控范围。")]

    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path == "/" or path.startswith("/static/"):
            return route.fulfill(path=ROOT / (path.lstrip("/") or "index.html"))
        if path.endswith("/health"):
            return route.fulfill(json={"ok": "/codex/" in path, "installed": "/codex/" in path})
        if path == "/api/codex/sessions":
            return route.fulfill(json={"ok": True, "sessions": [session]})
        if path == "/api/codex/transcript/test":
            return route.fulfill(json={"ok": True, **session, "execution": caps, "messages": messages,
                                       "model": "test-model", "queuedMessages": queue, "liveSteps": [
                                           {"id": "tool", "kind": "tool", "summary": "核对移动端边界"}]})
        if path == "/api/local-file":
            ref = parse_qs(urlsplit(req.url).query)["path"][0]
            if "large.py" in ref:
                next_part = "#L101" in ref
                start = 101 if next_part else 1
                return route.fulfill(json={"ok": True, "kind":"code", "ext":".py", "name":"large.py",
                    "absPath":"D:/large.py", "size":2300000, "mtime":1800000000000, "truncated":True,
                    "totalLines":200, "windowPaging":True, "windowStartLine":start, "lineStart":101 if next_part else 0,
                    "content":"\n".join(f"return value_{i}" for i in range(start,start+100))})
            return route.fulfill(json={"ok":True,"kind":"markdown","name":"guide.md",
                                       "content":"# 设计文档\\n预览内容","absPath":"D:/guide.md",
                                       "size":1234,"mtime":1800000000000})
        if path == "/api/interactions/respond":
            answers.append(req.post_data_json)
            return route.fulfill(json={"ok":True, "liveDelivered":True})
        if path == "/api/queue":
            mutation = req.post_data_json
            mutations.append(mutation)
            if mutation["action"] == "edit":
                queue[-1]["text"] = mutation["rawText"]
            return route.fulfill(json={"ok": True, "queuedMessages": queue, "execution": caps})
        if path.endswith("/send"):
            sent.append(req.post_data_json)
            return route.fulfill(json={"ok": True, "steered": True, "live":"running"})
        if path.endswith("/stop"):
            stops.append(req.post_data_json)
            return route.fulfill(json={"ok":True, "execution":caps})
        if path.startswith("/api/stream/"):
            return route.fulfill(content_type="text/event-stream",body=": waiting\n\n")
        return route.fulfill(json={"ok":True})

    page.route("**/*", serve)
    page.goto("http://bridge.test/#codex/test")
    stage = page.locator("#composeProgress")
    editor = page.locator("#inp")
    primary = page.locator("#sendBtn")
    expect(stage).to_contain_text("核对移动端边界")
    page.evaluate("BridgeApp.openLocalFileLink('D:/guide.md')")
    expect(page.locator("#fpMdModeBtn")).to_contain_text("源码")
    page.locator("#fpMdModeBtn").press("ArrowRight")
    expect(page.locator("#fpBody .fp-code-scroll")).to_contain_text("设计文档")
    assert page.locator("#fpHeadActs").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    page.locator("#fpHeadActs button[title='关闭']").click()
    page.wait_for_timeout(180)
    page.evaluate("BridgeApp.openLocalFileLink('D:/large.py')")
    expect(page.locator("#fpL4")).to_be_visible()
    page.locator("#fpL4 .fp-lc").evaluate("""cell=>{
        const r=document.createRange(); r.selectNodeContents(cell);
        getSelection().removeAllRanges();getSelection().addRange(r);
    }""")
    page.locator("#fpBody button",has_text="下一段").click()
    expect(page.locator("#fpL101")).to_be_visible()
    page.locator("#fpBody button",has_text="上一段").click()
    expect(page.locator("#fpL4")).to_be_visible()
    page.wait_for_function("getSelection().toString()==='return value_4'")
    page.locator("#fpHeadActs button[title='关闭']").click()
    page.wait_for_timeout(180)
    page.evaluate("""ABUI.lightbox.open('data:image/svg+xml,'+encodeURIComponent(
      '<svg xmlns="http://www.w3.org/2000/svg" width="180" height="160"><rect width="180" height="160" fill="red"/></svg>'))""")
    photo = page.locator("#imgLightboxEl")
    photo.dblclick()
    assert "scale(2.5)" in photo.evaluate("e => e.style.transform")
    page.locator("#lbCloseBtn").click()
    page.wait_for_timeout(180)
    expect(primary).to_have_attribute("aria-label","停止当前回合")
    expect(page.locator(".qt-item:visible")).to_have_count(1)
    page.locator(".qt-more").click()
    expect(page.locator(".qt-item:visible")).to_have_count(3)
    page.evaluate("window.checkRow = document.querySelector('.qt-item')")
    queue[1]["text"] = "另一个设备修改"
    page.evaluate("BridgeApp.reloadCurrentSilent()")
    expect(page.locator("#queuedTurnsTray")).to_contain_text("另一个设备修改")
    assert page.evaluate("document.querySelector('.qt-item')===window.checkRow")
    page.locator(".qt-more").click()
    editor.fill("触控区域再往外扩一点")
    expect(primary).to_have_text("排队")
    expect(stage.locator(".compose-stop")).to_be_visible()
    assert page.evaluate("""() => [...document.querySelectorAll('#composerWrap,.composer-bar,
       .qt-item:not([hidden]),.qt-head')].every(el=>el.scrollWidth<=el.clientWidth+1)""".replace("\n", ""))
    if output := os.environ.get("BRIDGE_SCREENSHOTS"):
        page.screenshot(path=Path(output) / f"{width}-composer.png")
    page.locator('.qt-item:visible [aria-label="编辑"]').click()
    expect(editor).to_have_value(queue[-1]["text"])
    editor.fill("保留音效")
    expect(primary).to_have_text("保存")
    primary.click()
    expect(editor).to_have_value("触控区域再往外扩一点")
    assert mutations[-1]["expectedUpdatedAt"] == 102
    page.locator("#composeIntent").click()
    page.locator("#pickGuide").click()
    page.wait_for_timeout(300)
    assert len(sent) == 1 and sent[0]["expectedExecution"] == "turn-1" and sent[0]["steer"]
    editor.fill("/pla")
    editor.press("Enter")
    expect(page.locator(".ctx-chip")).to_have_count(1)
    assert len(sent) == 1
    page.locator(".ctx-chip-body").press("Delete")
    page.evaluate("""() => {
        const sample = {status:"pending",interactionId:"question-1",questions:[
          {id:"q1",question:"分组",options:[{value:"A"},{value:"B"}]},
          {id:"q2",question:"范围",multiSelect:true,options:[{value:"X"},{value:"Y"}]}
        ]};
        window.installQuestion = () => {
          document.getElementById('sample')?.remove();
          const card = BridgeCards.renderQuestionCard(sample);
          card.id = 'sample';
          card.style.cssText = 'position:fixed;top:60px;left:20px;width:260px;z-index:9999';
          document.body.append(card);
        };
        installQuestion();
    }""")
    question = page.locator("#sample")
    question.locator('[role=radio]').first.press("ArrowDown")
    question.locator('[role=checkbox]').last.press("Space")
    page.evaluate("installQuestion()")
    expect(question.locator('[role=radio]').last).to_have_attribute("aria-checked","true")
    expect(question.locator('[role=checkbox]').last).to_have_attribute("aria-checked","true")
    question.locator("button[data-submit]").click()
    expect(question.locator("button[data-submit]")).to_have_text("已提交")
    assert answers[0]["answers"] == {"q1":"B","q2":["Y"]}
    page.evaluate("document.getElementById('sample').remove()")
    editor.fill("保留草稿")
    session["liveSource"] = "desktop"
    caps.update(owner="desktop",canSteer=False,canStop=False,revision="turn-2")
    page.evaluate("BridgeApp.reloadCurrentSilent()")
    expect(stage.locator(".compose-stop")).to_be_hidden()
    expect(page.locator("#composeIntent")).to_be_hidden()
    page.evaluate("stopConv()")
    assert not stops
    session["liveSource"] = "bridge"
    caps.update(owner="bridge",canStop=True,canStopAndSend=True,revision="turn-3")
    page.evaluate("BridgeApp.reloadCurrentSilent()")
    page.locator("#composeIntent").click()
    expect(page.locator("#pickGuide")).to_have_text("停止后发送")
    page.once("dialog",lambda d:d.dismiss())
    page.locator("#pickGuide").click()
    expect(editor).to_have_value("保留草稿")
    assert len(sent) == 1 and not stops
    stage.locator(".compose-stop").click()
    expect(stage).to_contain_text("正在核对停止结果")
    expect(editor).to_have_value("保留草稿")
    assert stops == [{"id":"test","expectedExecution":"turn-3"}]
    assert not errors, errors
    print(width, "composer verbs, queue identity, draft restore and capability checks passed")
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        try:
            for width in (320,390,1366):
                verify(browser,width)
        finally:
            browser.close()
