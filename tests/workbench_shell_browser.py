"""Exercise the shipping shell and real component library with isolated API fixtures."""
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width, theme):
    phone = width <= 820
    ctx = browser.new_context(viewport={"width": width, "height": 844 if width >= 360 else 680},
                              is_mobile=phone, has_touch=phone, color_scheme=theme, service_workers="block")
    page=ctx.new_page()
    cdp=ctx.new_cdp_session(page)
    cdp.send("Network.enable")
    page.set_default_timeout(4400)
    errors, changes, searches=[], [], []
    page.on("pageerror",lambda e:errors.append(str(e)))
    entries=[dict(id="island",title="小岛速递 · 触控调试",live="running", project="游戏工坊",pinned=True),
             dict(id="ux",title="工作台导航与通知",live="idle",project="Agent Bridge"),
             dict(id="expo",title="一个需要在窄屏上保留完整名称的验收任务"+"x"*48,live="interrupted",project="Easel")]
    nodes=[dict(id="local",name="家中电脑",quality="good",online=True),
           dict(id="work",name="公司电脑",quality="good",online=True,remote=True)]
    cfg=dict(repo="example/app",scheduleMode="interval",checkIntervalMin=2880,scheduleTime="17:00",
             idleGraceS=20,autoUpdate=True,timezone="UTC+0800")
    current=dict(id="local",name="家中电脑",online=True,supported=True,currentVersion="0.4.42",config=cfg)
    def serve(route):
        req=route.request
        path=urlsplit(req.url).path
        if path=="/" or path.startswith("/static/"):
            return route.fulfill(path=ROOT/(path.lstrip("/") or "index.html"))
        data={"ok":True}
        if path=="/api/nodes":
            data["nodes"]=nodes
        elif path.endswith("/health"):
            data["installed"]=data["ok"]="/workbuddy/" not in path
        elif path.endswith("/sessions"):
            data.update(sessions=entries,projects=[dict(id="p1",name="游戏工坊",path="D:/game")])
        elif "/transcript/" in path:
            item=next((v for v in entries if v["id"]==path.split("/")[-1]),entries[0])
            data.update(item)
            data.update(liveSource="desktop",messages=[dict(idx=i,role="user" if i%2==0 else "model",
                 ts=1700000000000+i*60000,text=("检查移动端触控体验" if i%2==0 else "我在检查手指滑出画布时的边缘情况。") + str(i)) for i in range(24)])
        elif path.endswith("/interactions"):
            data.update(interactions=[],notifications=[])
        elif path.endswith("/reading"):
            if req.post_data_json.get("op")=="search": searches.append(req.post_data_json)
            data.update(records=[],items=[])
        elif path.endswith("/update/status"):data.update(current)
        elif path.endswith("/update/all"):data["nodes"]=[current]
        elif req.method=="POST" and path.endswith("/update/config"):
            changes.append(req.post_data_json)
        elif path.endswith("/send"):errors.append("unexpected delivery")
        return route.fulfill(json=data)

    def shot(label):
        if os.getenv("AB_REMOTE_SHOTS"):
            page.wait_for_timeout(240)
            dest=Path(os.environ["AB_REMOTE_SHOTS"])
            dest.mkdir(parents=True, exist_ok=True)
            page.screenshot(path=dest/f"{width}-shell-{label}.png")
    def back(selector):
        page.go_back()
        expect(page.locator(selector)).to_be_hidden()
    def fits(sel):
        bad=page.locator(sel).evaluate_all("""els=>els.filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+2).map(el=>[el.id,el.className,el.scrollWidth,el.clientWidth])""")
        assert not bad, (width,bad)
    page.route("**/*",serve)
    try:
        page.goto("http://bridge.test/#codex")
        expect(page.locator("#nodeSel")).to_contain_text('家中电脑')
        expect(page.locator(".s-open").first).to_be_visible()
        expect(page.locator('[data-nav-page]:visible')).to_have_count(3)
        expect(page.locator("#sessionFilters button")).to_have_count(4)
        page.evaluate("document.documentElement.dataset.theme="+repr(theme))
        shot("list")
        fits("#sidebar,.s-open,.side-top,#mobileBottomNav,#sessionFilters")
        page.locator('#nodeSel').click()
        expect(page.locator("#scopePanel")).to_be_visible()
        shot("scope")
        back("#scopePanel")
        page.locator('.side-new-chat-row').first.click()
        expect(page.locator('#ncSubmitBtn')).to_be_enabled()
        expect(page.locator('#ncNode')).to_have_value('local')
        page.locator('#ncNode').select_option("work")
        expect(page.locator('#ncSubmitBtn')).to_be_enabled()
        page.locator('#ncProj').select_option('__custom__')
        expect(page.locator('#ncCwd')).to_be_visible()
        page.locator('#ncSubmitBtn').click()
        expect(page.locator('#ncHint')).to_contain_text('目录')
        assert page.evaluate("BridgeApp.getCurNode()")== "local"
        shot("new")
        back("#newChatModal")
        page.locator('[data-nav-page="actions"]').click()
        shot("actions")
        expect(page.locator('#mobileSheet')).not_to_contain_text("新建会话")
        page.locator('#mobileSheet').get_by_text('外观',exact=True).click()
        page.locator('[data-theme-choice="light"]').click()
        expect(page.locator("html")).to_have_attribute("data-theme","light")
        page.wait_for_timeout(180)
        page.locator('[data-nav-page="actions"]').click()
        page.locator('#mobileSheet').get_by_text('版本与自动更新',exact=True).click()
        expect(page.locator('#updInterval')).to_be_visible()
        page.locator('#updPlan').select_option("daily")
        expect(page.locator('#updInterval')).to_be_hidden()
        page.locator('#updSchedTime').fill("13:30")
        page.evaluate("BridgeUpdater.loadAll(true)")
        expect(page.locator('#updSchedTime')).to_have_value("13:30")
        page.locator('#updGrace').fill("999")
        page.locator('#updSubmit').click()
        assert not changes
        page.locator('#updGrace').fill("10")
        shot('version')
        page.locator('#updSubmit').click()
        page.wait_for_timeout(200)
        assert len(changes)==1 and changes[0]["scheduleMode"]=="daily"
        back("#updateModal")
        page.locator('[data-sid="island"] .s-open').first.click()
        expect(page.locator("#msgList")).to_contain_text("触控体验")
        expect(page.locator("#remoteSignal")).to_contain_text('Codex')
        page.locator("#inp").fill("保留这一段草稿")
        page.locator("#inp").blur()
        page.evaluate("document.getElementById('msgScroll').scrollTop=56")
        y=page.locator('#msgScroll').evaluate('x=>x.scrollTop')
        shot("thread")
        page.locator('[data-nav-page="apps"]').click()
        expect(page.locator("#webPane")).to_be_visible()
        page.locator('[data-nav-page="chats"]').click()
        expect(page.locator('#inp')).to_have_value("保留这一段草稿")
        page.wait_for_timeout(500)
        assert page.evaluate("BridgeApp.getCurId()")=="island"
        assert abs(page.locator('#msgScroll').evaluate('x=>x.scrollTop')-y)<6
        if phone:
            page.locator('.wb-find').click()
            page.fill("#cmdInput","画布")
            page.wait_for_timeout(580)
            assert searches and searches[-1]["sid"]=="island", searches
            back("#cmdPalette")
            page.locator('[data-nav-page="chats"]').click()
            expect(page.locator('#sideList')).to_be_visible()
        page.goto("http://bridge.test/static/ui-kit.html")
        expect(page.locator('body')).to_be_visible()
        assert page.evaluate("ABUI && !!ABUI.icon('bell')")
        shot("kit")
        assert not errors,errors
        print(width,theme,"passed",flush=True)
    finally:
        if errors:print(errors,flush=True)
        ctx.close()


if __name__=="__main__":
    with sync_playwright() as p:
        b=p.chromium.launch(channel="msedge",headless=True)
        try:
            for w,t in [(390,"dark"),(1366,"light"),(320,"light"),(360,"dark"),(820,"light"),(1024,"dark")]:
                verify(b,w,t)
        finally:
            b.close()
