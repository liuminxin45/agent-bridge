"""Static workbench with real reading store, synthetic Chat history and Edge CDP."""
from pathlib import Path
import tempfile
import sys
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.reading import Reading


def run(browser, width, folder):
    mobile=width<820
    context=browser.new_context(viewport={"width":width,"height":844},is_mobile=mobile,
                                has_touch=mobile, color_scheme="dark" if mobile else "light",service_workers="block")
    page=context.new_page()
    page.set_default_timeout(6000)
    context.new_cdp_session(page).send("Network.enable")
    session=dict(id="sid",title="历史定位",live="idle",project="小游戏",ws="D:/test",lastMsgTs=1700000042000)
    msgs=[dict(idx=i,ts=1700000000000+i*100,role="model" if i%2 else "user",
               text=("首条线索" if i==0 else "第 %s 条" % i)+" · 验收测试") for i in range(242)]
    store=Reading(folder,lambda a:[session],lambda a,sid:msgs)
    issues=[]
    page.on("pageerror",lambda e:issues.append(str(e)))

    def serve(route):
        req=route.request
        u=urlsplit(req.url)
        if u.path=="/":
            return route.fulfill(path=ROOT/"index.html")
        if u.path.startswith("/static/"):
            return route.fulfill(path=ROOT/u.path.lstrip("/"))
        j={"ok":True}
        if u.path=="/api/nodes":
            j["nodes"]=[dict(id="local",name="测试设备",quality="good",online=True)]
        if u.path.endswith("/health"):
            j["installed"]="/codex/" in u.path
            j["ok"]=j["installed"]
        if u.path.endswith("/codex/sessions"):
            j["sessions"]=[session]
        if u.path.endswith("/reading"):
            j.update(store.request(req.post_data_json))
        if u.path.endswith("/codex/transcript/sid"):
            q=parse_qs(u.query)
            limit=int(q["limit"][0])
            stop=int(q.get("before_idx",[len(msgs)])[0])
            start=max(0,stop-limit)
            if "around_idx" in q:
                start=max(0,int(q["around_idx"][0])-limit//2)
                stop=min(len(msgs),start+limit)
            j.update(session,messages=msgs[start:stop],hasBefore=start>0,hasAfter=stop<len(msgs),totalCount=len(msgs))
        if u.path.endswith("/send"):
            issues.append("unexpected send")
        return route.fulfill(json=j)
    page.route("**/*",serve)
    page.goto("http://bridge.test/#codex/sid")
    expect(page.locator("#msgList")).to_contain_text("第 241 条")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.evaluate("openCmdPalette()")
    page.locator('[data-mode="messages"]').click()
    page.fill("#cmdInput","首条线索")
    page.locator("#flowMatches .flow-row").first.click()
    expect(page.locator("#msgList")).to_contain_text("首条线索")
    page.locator("#pageNext button").click()
    expect(page.locator("#msgList")).to_contain_text("第 55 条")
    page.locator("#msgList [data-reading-idx='55'] [data-flow-action]").click()
    page.locator("#flowPanel").get_by_text("收藏消息",exact=True).click()
    page.wait_for_function("BridgeFlow.awaiting('local','codex','sid')===false && !document.querySelector('#flowPanel.on')")
    page.wait_for_timeout(320)
    page.locator("#flowBack").click()
    page.locator('[data-mode="save"]').click()
    page.fill("#cmdInput","")
    expect(page.locator("#flowMatches")).to_contain_text("第 55 条")
    page.locator("#flowMatches .flow-row").first.click()
    expect(page.locator("#msgList")).to_contain_text("第 55 条")
    page.locator("#scrollBottomBtn").click()
    expect(page.locator("#msgList")).to_contain_text("第 241 条")
    page.locator("#msgList [data-reading-idx='241'] [data-flow-action]").click()
    page.get_by_text("查看结果与验收",exact=True).click()
    page.get_by_text("加入可验收",exact=True).click()
    page.wait_for_function("BridgeFlow.awaiting('local','codex','sid')")
    page.wait_for_timeout(350)
    if mobile:
        page.locator("#remoteToggle").click()
    page.locator('[data-remote="git"]:visible').first.click()
    expect(page.locator("#wsDrawer")).to_be_visible()
    assert page.evaluate("!!document.querySelector('#remoteBody #wsDrawer,#remoteInspector #wsDrawer')")
    if mobile:
        page.go_back()
        expect(page.locator("#wsDrawer")).to_be_hidden()
        expect(page.locator("#remotePanel")).to_be_visible()
        page.go_back()
        expect(page.locator("#remotePanel")).to_be_hidden()
    else:
        page.evaluate("toggleWsDrawer(false)")
    assert page.evaluate("BridgeApp.getCurId()==='sid'")
    assert page.evaluate("""() => {
      const el=document.createElement('div'), f=t=>BridgeFlow.stream(el,t,'','',s=>s,()=>{},false);
      f('p1\\n\\np2'); const n=el.firstChild; f('p1\\n\\np2 extended');
      return n===el.firstChild && el.textContent.includes('extended');
    }""")
    assert not issues,issues
    print(width,"search, 242-message pagination, bookmarks, review, nested history and DOM reuse passed",flush=True)
    context.close()


if __name__=="__main__":
    with sync_playwright() as p:
        browser=p.chromium.launch(channel="msedge",headless=True)
        try:
            for w in [390,1366]:
                with tempfile.TemporaryDirectory() as tmp:
                    run(browser,w,tmp)
        finally:
            browser.close()
