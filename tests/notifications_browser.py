"""Offline Edge contracts for the Bridge notification surfaces and deep links."""
import os
import time
from pathlib import Path
from urllib.parse import urlsplit, quote
import json

from playwright.sync_api import sync_playwright, expect


ROOT = Path(__file__).resolve().parents[1]


def verify(browser, width, theme):
    mobile = width <= 820
    page = browser.new_page(viewport={"width": width, "height": 844},
                            is_mobile=mobile, has_touch=mobile, color_scheme=theme, service_workers="block")
    page.set_default_timeout(4000)
    errors, writes = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    now = int(time.time()*1000)
    session = {"agent":"codex","sessionId":"origin","turnId":"t"}
    events = [dict(id=f"ev{i}", seq=i, type="session.interaction.permission",ts_ms=now+i,
                   data={**session,"interactionId":f"i{i}", "command":"private-test-command"}) for i in (1,2)]
    hook = {"id":"sample","name":"示例","url":"https://private.test/never-display-this?secret=hidden",
            "events":["session.turn.failed","session.future.update"],"enabled":True, "has_secret":True,
            "payload_mode":"ntfy"}
    def serve(route):
        req = route.request
        path = urlsplit(req.url).path
        if path == "/" or path.startswith("/static/"):
            file = ROOT / (path.lstrip("/") or "index.html")
            return route.fulfill(path=file) if file.is_file() else route.fulfill(status=404,body='')
        if path.endswith('/health'):
            return route.fulfill(json=dict(ok='/codex/' in path,installed='/codex/' in path))
        if path == '/api/nodes':
            return route.fulfill(json=dict(ok=True,nodes=[dict(id='local',name='本机',online=True,quality='good')]))
        if path.endswith('/sessions'):
            return route.fulfill(json=dict(ok=True,sessions=[dict(id='origin',title='示例会话',live='running')]))
        if path.endswith('/reading'):
            return route.fulfill(json=dict(ok=True,records=[], record=req.post_data_json))
        if path.endswith('/transcript/origin'):
            return route.fulfill(json=dict(ok=True, live="running",messages=[dict(role='model',text='正在核对',idx=0)]))
        if path.endswith('/events/stream'):
            return route.fulfill(status=200,body=':heartbeat\n\n',content_type='text/event-stream')
        if path.endswith('/events'):
            return route.fulfill(json=dict(ok=True,events=events, latest_seq=2))
        if path.endswith('/interactions'):
            return route.fulfill(json=dict(ok=True,interactions=[{**session,'interactionId':f'i{i}','kind':'question','status':'pending'} for i in (1,2)],
                                           notifications=[dict(id=x['id'],ts=x['ts_ms'],type=x['type'],**x['data']) for x in events]))
        if path == '/api/webhooks':
            return route.fulfill(json=dict(ok=True,webhooks=[hook],event_types=[dict(type='session.turn.failed',desc='任务失败')]))
        if path.startswith('/api/webhooks/'):
            writes.append((path,req.post_data_json))
            return route.fulfill(json=dict(ok=True,delivery={"ok":True,"status":200},webhook=hook))
        return route.fulfill(json={"ok":True})

    def capture(label):
        page.wait_for_timeout(230)
        if folder := os.getenv("BRIDGE_SCREENSHOTS"):
            page.screenshot(path=Path(folder) / f"{width}-notices-{label}.png")
        overflow = page.evaluate("""[...document.querySelectorAll('.nc-panel.on,.nc-panel.on .ab-dialog-body,.nc-panel.on .nc-row')].filter(el=>el.clientWidth+1<el.scrollWidth).map(el=>[el.id,el.className,el.clientWidth,el.scrollWidth])""")
        assert not overflow, overflow
    def tap(action):
        page.locator(f'.nc-panel.on [data-nc="{action}"]:visible').last.click()
    page.route("**/*",serve)
    try:
        cdp=page.context.new_cdp_session(page)
        cdp.send("Network.enable")
        page.goto("http://bridge.test/#codex")
        page.evaluate("document.documentElement.dataset.theme=" + repr(theme))
        page.wait_for_function("!!window.BridgeWebhooks && !!window.BridgeApp")
        page.wait_for_timeout(250)
        page.evaluate("openEventsModal('history')")
        history=page.locator('#eventsModal')
        expect(history.locator('[data-nc=notice]')).to_have_count(2)
        expect(history.locator('.nc-dot')).to_have_count(2)
        expect(history).not_to_contain_text("private-test-command")
        capture("history")
        tap('prefs')
        expect(page.locator('#noticePrefs')).to_be_visible()
        page.locator('#evNotifEnable').locator('xpath=ancestor::label').click()
        page.locator('#ncQuiet').locator('xpath=ancestor::label').click()
        page.locator('#ncTo').fill('22:30')
        page.locator('#ncTo').dispatch_event('change')
        expect(page.locator('#ncUntil')).to_contain_text('两个不同')
        page.locator('#ncTo').fill('08:00')
        page.locator('#ncTo').dispatch_event('change')
        page.locator('#ncMerge').select_option('120')
        capture("prefs-bottom")
        page.locator('#noticePrefs .ab-dialog-body').evaluate("el=>el.scrollTop=0")
        capture("prefs-top")
        tap('advanced')
        tap('events')
        expect(page.locator('#ncEvents details')).to_have_count(2)
        page.locator('#ncEvents summary').first.click()
        expect(page.locator('#ncEvents')).not_to_contain_text('private-test-command')
        capture("stream")
        page.go_back()
        expect(page.locator('#noticeStream')).not_to_be_visible()
        tap('hooks')
        expect(page.locator('#ncHooks')).to_contain_text('private.test')
        expect(page.locator('#ncHooks')).not_to_contain_text('never-display-this')
        tap('edit')
        expect(page.locator('#whUrl')).not_to_be_visible()
        expect(page.locator('#whUrl')).to_have_value('')
        expect(page.locator('#whSecret')).to_have_value('')
        expect(page.locator('#whSelection')).to_contain_text('session.future.update')
        tap('clearAll')
        expect(page.locator('[data-nc=save]')).to_be_disabled()
        tap('selectAll')
        expect(page.locator('[data-nc=save]')).to_be_enabled()
        capture("editor")
        tap('generate')
        assert len(page.locator('#whSecret').input_value())==48
        page.go_back()
        expect(page.locator('#noticeEdit')).not_to_be_visible()
        expect(page.locator('#whSecret')).to_have_value('')
        page.once('dialog', lambda d:d.dismiss())
        tap('testHook')
        assert not writes
        page.once('dialog', lambda d:d.accept())
        tap('testHook')
        expect(page.locator('#ncHookMsg')).to_contain_text('HTTP 200')
        assert writes==[('/api/webhooks/test',{'id':'sample'})],writes
        for modal in ('noticeHooks','noticeAdvanced','noticePrefs'):
            page.go_back()
            expect(page.locator('#'+modal)).not_to_be_visible()
        expect(history).to_be_visible()
        tap('read')
        expect(history.locator('.nc-dot')).to_have_count(0)
        page.evaluate("""() => {
          const key='ab_notify_prefs_v1', send = i=>BridgeWebhooks.notifyRemote('local',{
             agent:'codex',sessionId:'origin',turnId:'t',type:'session.interaction.permission',id:'ev'+i,
             interactionId:'i'+i, command:'private-test-command'});
          const p={enabled:true,sound:false,vibrate:false,merge:30};
          const time=delta=>new Date(Date.now()+delta*60000).toTimeString().slice(0,5);
          localStorage.setItem(key,JSON.stringify({...p,quietFrom:time(-2),quietTo:time(2)}));send(3);
          if(document.querySelector('.ab-notif-banner'))throw Error('quiet time');
          localStorage.setItem(key,JSON.stringify(p));
          send(3);send(4);send(5);send(5)
        }""")
        expect(history.locator('.nc-dot')).to_have_count(3)
        expect(page.locator('.ab-notif-banner')).to_have_count(1)
        expect(page.locator('.ab-notif-banner')).not_to_contain_text('private-test-command')
        ref = quote(json.dumps({**session, 'nodeId':'local','id':'ev2','interactionId':'i2'}))
        page.evaluate("localStorage.removeItem('ab:notifications:read:local')")
        page.goto('http://bridge.test/?cold#abNotice='+ref)
        page.wait_for_function("window.BridgeApp?.getCurId()==='origin'")
        page.wait_for_function("JSON.parse(localStorage.getItem('ab:notifications:read:local')||'[]').includes('ev2')")
        assert not errors,errors
        print(width,'PASS',flush=True)
    finally:
        if errors: print(errors)
        page.close()


if __name__=='__main__':
    with sync_playwright() as p:
        browser=p.chromium.launch(channel='msedge',headless=True)
        try:
            for w,t in [(390,'dark'),(1366,'light'),(320,'dark')]:
                verify(browser,w,t)
        finally:
            browser.close()
