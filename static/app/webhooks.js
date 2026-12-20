(function () {
  'use strict';

  const NOTIFY_KEY = 'ab_desktop_notify_v3';
  const NOTIFY_PREFS_KEY = 'ab_notify_prefs_v1';
  const IS_EMBEDDED = (function () { try { return window.self !== window.top; } catch (e) { return true; } })();
  function ui() { return window.ABUI || {}; }
  function app() { return window.BridgeApp || {}; }
  const EVENT_LABELS = {
    'review.pending': '结果可验收', 'session.created': '新会话已创建',
    'session.pinned': '会话已置顶',
    'session.unpinned': '会话已取消置顶',
    'session.archived': '会话已归档',
    'session.unarchived': '会话已恢复',
    'session.turn.started': '回合开始执行',
    'session.turn.completed': '任务已完成',
    'session.turn.failed': '任务失败',
    'session.turn.interrupted': '回合意外中断',
    'session.interaction.question': '等待回答问题',
    'session.interaction.permission': '等待执行授权',
    'session.interaction.plan_ready': '计划等待审批',
    'session.interaction.resolved': '交互或计划已处理',
    'node.quality.changed': '节点连接状态变化',
    'bridge.started': '桥接服务已启动',
    'bridge.restart_scheduled': '已调度优雅热重启',
    'bridge.update.available': '发现可用新版本',
    'bridge.update.waiting_idle': '等待活跃任务结束后更新',
    'bridge.update.applied': '更新已应用并触发重启',
    'bridge.update.succeeded': '热更新后自检通过',
    'bridge.update.failed': '自动更新检查失败',
    'webhook.test': 'Webhook 测试回调',
  };

  const PAYLOAD_MODE_LABELS = {
    cloudevents: 'CloudEvents 1.0（标准 JSON · 推荐）',
    feishu: '飞书机器人（Feishu）',
    slack: 'Slack Incoming Webhook',
    bark: 'Bark（iOS / 移动端推送）',
    ntfy: 'ntfy（开源手机推送）',
  };

  function findNativeNotifyBridge() {
    const candidates = ['WebToApp', 'webToApp', 'AndroidBridge', 'Android', 'android', 'NativeBridge', 'AndroidInterface'];
    const methods = ['showNotification', 'notify', 'sendNotification', 'postNotification', 'pushNotification'];
    for (let i = 0; i < candidates.length; i++) {
      let obj = null;
      try { obj = window[candidates[i]]; } catch (e) { obj = null; }
      if (!obj || (typeof obj !== 'object' && typeof obj !== 'function')) continue;
      for (let j = 0; j < methods.length; j++) {
        const m = methods[j];
        try {
          if (typeof obj[m] === 'function') {
            return { name: candidates[i], method: m, target: obj };
          }
        } catch (e) {}
      }
    }
    return null;
  }

  async function playSoftChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return false;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === 'suspended' && audioCtx.resume) {
        await audioCtx.resume();
      }
      const now = audioCtx.currentTime;
      [[660, 0, 0.11], [880, 0.09, 0.16]].forEach(([freq, offset, dur]) => {
        const osc = audioCtx.createOscillator();
        const gain = audioCtx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(freq, now + offset);
        gain.gain.setValueAtTime(0.0001, now + offset);
        gain.gain.exponentialRampToValueAtTime(0.055, now + offset + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + offset + dur);
        osc.connect(gain);
        gain.connect(audioCtx.destination);
        osc.start(now + offset);
        osc.stop(now + offset + dur + 0.02);
      });
      return true;
    } catch (e) {return false;}
  }


  const $ = id => document.getElementById(id);
  const esc = s => ui().esc(String(s ?? ''));
  const current = () => app().getCurNode?.() || 'local';
  const devices = () => [...new Set(['local',current(), ...((app().getNodeList?.() || []).map(n => n.id))])];
  const visible = () => window.BridgeInbox?.targetNodes?.() || [current()];
  const name = n => app().getNodeList?.().find(d => d.id === n)?.name || (n === 'local' ? '本机' : n);
  const agents = {codex:'Codex',workbuddy:'WorkBuddy',agy:'Antigravity'};
  const icon = (i,n=18) => ui().icon(i,{size:n});
  const attr = action => 'data-nc="' + esc(action) + '"';
  const ib = (action,i,title) => ui().iconButton({icon:i,iconSize:19,title,attrs:attr(action)});
  const btn = (action,label,variant='') => ui().button({label,variant,attrs:attr(action)});
  const info = s => '<p class="nc-note">'+esc(s)+'</p>';
  const section = s => '<h3 class="nc-section">'+esc(s)+'</h3>';
  const toggle = (id,title,checked,desc='') => ui().switchRow({id,title,checked,desc});
  const check = (group,value,label,checked) => ui().checkbox({name:group,value,label,checked});
  const row = (action,i,label,desc='',end=icon('chevRight',15)) =>
    `<button type="button" class="nc-row" ${attr(action)}>${icon(i,20)}<span><strong>${esc(label)}</strong><small>${esc(desc)}</small></span>${end}</button>`;
  const get = k => { try {return JSON.parse(localStorage.getItem(k))} catch {return null} };
  const put = (k,v) => { try {localStorage.setItem(k,JSON.stringify(v)); return true} catch {return false} };
  const clock = d => [d.getHours(),d.getMinutes()].map(v=>String(v).padStart(2,'0')).join(':');
  const fmt = t => t ? new Date(t).toLocaleString('zh-CN',{hour12:false}) : '尚未同步';
  const time = v => /^([01]\d|2[0-3]):[0-5]\d$/.test(v) ? v : '';
  const mutedKey = r => JSON.stringify([r.nodeId,r.agent,r.sessionId]);
  const dot = '<span class="nc-dot" aria-label="未读"></span>';
  const CATEGORIES = {
    permission:['执行授权','session.interaction.permission'],
    question:['需要回答','session.interaction.question'],
    plan:['计划确认','session.interaction.plan_ready'],
    turn_fail:['执行失败','session.turn.failed'],
    interrupted:['异常中断','session.turn.interrupted'],
    ready:['可验收','review.pending'],
    turn_done:['普通完成','session.turn.completed'],
    node:['设备状态变化','node.quality.changed']
  };
  const types = new Set(Object.values(CATEGORIES).map(([,t])=>t));
  const defaultScopes = ['permission','question','plan','turn_fail','interrupted','ready'];
  const subscriptions = p => p.nodes === 'all' ? devices() : p.nodes.filter(n=>devices().includes(n));
  let audioCtx, localPrefs;
  function prefs() {
    const p = localPrefs || get(NOTIFY_PREFS_KEY);
    const legacy = get(NOTIFY_KEY) === 1;
    // Expand the old grouped switches once, without opting anyone into new scope categories.
    let scopes = Array.isArray(p?.scopes) ? p.scopes : p || legacy ? ['interaction','turn_done','turn_fail'] : defaultScopes;
    if (p?.version !== 2) scopes = scopes.flatMap(k => k==='interaction' ? ['permission','question','plan'] : k==='turn_fail' ? [k,'interrupted'] : [k]);
    return {
      version:2, enabled:p?.enabled ?? legacy, system:p?.system ?? !!(p?.enabled || legacy),
      sound:p?.sound !== false, vibrate:p?.vibrate !== false,
      quiet:p?.quiet ?? !!(time(p?.quietFrom) && time(p?.quietTo)),
      quietFrom:time(p?.quietFrom)||'22:30', quietTo:time(p?.quietTo)||'08:00',
      merge:[0,30,120,300].includes(p?.merge)?p.merge:30,
      scopes:[...new Set(scopes)].filter(k=>Object.hasOwn(CATEGORIES,k)),
      nodes:Array.isArray(p?.nodes)?p.nodes:'all', muted:Array.isArray(p?.muted)?p.muted:[]
    };
  }
  function save(p) {
    localPrefs = null;
    if (!put(NOTIFY_PREFS_KEY,p)) {localPrefs=p; app().toast('浏览器限制存储，本次设置仅在当前页有效');}
    else put(NOTIFY_KEY,p.enabled?1:0);
    if (!p.enabled || isQuiet(p)) $('abNotifStack')?.replaceChildren();
    syncStream();
  }
  function isQuiet(p, now=new Date()) {
    const t=clock(now), a=p.quietFrom, b=p.quietTo;
    return p.quiet && a!==b && (a<b ? t>=a && t<b : t>=a || t<b);
  }
  function detectNotificationEnv() {
    const nativeBridge=findNativeNotifyBridge(), secure=window.isSecureContext!==false;
    const perm='Notification' in window ? Notification.permission : 'unsupported';
    const mode=nativeBridge?'native_bridge':!secure?'http_inapp':perm==='unsupported'?'unsupported':'web_'+perm;
    const desc={
      native_bridge:'原生容器可请求通知，打开后从最近提醒定位原会话。声音与振动由容器控制。',
      http_inapp:'当前 HTTP 页面仅支持应用内提醒。',
      web_granted:'已获系统通知权限。切到后台时，通过系统通知提醒。',
      web_default:'开启系统通知后可授权浏览器在后台提醒。',
      web_denied:'系统通知已被拒绝。可在地址栏的站点权限中允许通知。',
      unsupported:'当前浏览器或容器仅支持应用内提醒。'
    };
    return {mode, nativeBridge, perm, desc:desc[mode], canVibrate:typeof navigator.vibrate==='function'};
  }

  // All transports converge here. Store identifiers and event kinds only, never the source payload.
  const buckets=new Map(), readCache=new Map(), historyViews=new Map(), inFlight=new Map();
  const readKey=n=>'ab:notifications:read:'+n;
  const sourceKey=n=>'ab:notifications:source:'+n;
  const recordKey=r=>JSON.stringify([r.nodeId,r.id]);
  function source(n) {
    if(!buckets.has(n)) {
      const saved=get(sourceKey(n));
      buckets.set(n,{events:[],notices:Array.isArray(saved?.notices)?saved.notices.slice(0,120):[],
        at:saved?.at||0,cursor:0,stale:!!saved,summary:0,reviews:0});
    }
    return buckets.get(n);
  }
  function read(n) {
    if (!readCache.has(n)) { const ids=get(readKey(n)); readCache.set(n,new Set(Array.isArray(ids)?ids:[])); }
    return readCache.get(n);
  }
  const seen = r=>read(r.nodeId).has(r.id);
  function mark(items) {
    for (const n of new Set(items.map(x=>x.nodeId))) {
      const ids=read(n);
      for(const x of items) if(x.nodeId===n) ids.add(x.id);
      put(readKey(n),Array.from(ids).slice(-500));
    }
    refreshUI();
  }
  function record(n,x) {
    const d=x?.data||x;
    if (!x?.id || !x.type || !d) return;
    const agent=Object.hasOwn(agents,d.agent)?d.agent:'';
    return {id:String(x.id),nodeId:n,type:String(x.type),ts:Number(x.ts_ms||x.ts||Date.now()),seq:Number(x.seq)||0,
      agent,sessionId:agent?String(d.sessionId||''):'',turnId:String(d.turnId||''),interactionId:String(d.interactionId||''),
      durationMs:Number(d.durationMs)||0,revision:String(d.revision||''),expiresMs:Number(d.expiresMs)||0};
  }
  function sameRevision(a,b) {
    if(a.id===b.id) return true;
    if(!a.interactionId && isRequest(a)) return false;
    if(!a.interactionId && !a.turnId) return false;
    return a.agent===b.agent && a.sessionId===b.sessionId && a.turnId===b.turnId && a.interactionId===b.interactionId &&
      a.revision===b.revision && a.type===b.type;
  }
  const isRequest = r=>r.type.startsWith('session.interaction.')&&r.type!=='session.interaction.resolved';
  function collect(n,items,{events=false,live=false,pending,after=0}={}) {
    const b=source(n);
    const fresh=[];
    for (const x of items) {
      const r=record(n,x);
      if (!r) continue;
      if(events&&!b.events.some(old=>old.id===r.id)) {
        b.events.push(r);
        if(r.type==='session.interaction.resolved') for(const old of b.notices)
          if(r.interactionId && r.interactionId===old.interactionId && r.sessionId===old.sessionId && r.agent===old.agent) old.resolved=true;
      }
      if(!types.has(r.type)||(!r.sessionId && r.type!=='node.quality.changed')) continue;
      const old=b.notices.find(item=>sameRevision(item,r));
      if(old) {
        old.turnId ||= r.turnId; old.expiresMs ||= r.expiresMs; old.durationMs ||= r.durationMs;
        continue;
      }
      b.notices.push(r);
      if(live && r.ts>=after) fresh.push(r);
    }
    if(Array.isArray(pending)) for(const r of b.notices) {
      if(!isRequest(r)||!r.interactionId) continue;
      const req=pending.find(x=>x.agent===r.agent && x.sessionId===r.sessionId && x.interactionId===r.interactionId);
      if(req) r.expiresMs=Number(req.expiresMs)||r.expiresMs;
      else if(r.ts<=Date.now()-1500) r.resolved=true;
    }
    b.notices.sort((x,y)=>y.ts-x.ts);
    b.notices.length=Math.min(120,b.notices.length);
    b.events.sort((x,y)=>y.seq-x.seq);
    b.events.length=Math.min(300,b.events.length);
    b.at=Date.now(); b.stale=false;
    put(sourceKey(n),{at:b.at,notices:b.notices});
    for(const r of fresh.sort((x,y)=>x.ts-y.ts)) if(!r.resolved) alertOnce(r);
    refreshUI();
    if(events && n===streamNode) updateStream();
  }
  let foregroundAt=Date.now();
  function ingest(n,items,pending) {
    const b=source(n);
    collect(n,items,{live:!!b.summary && !b.stale,after:Math.max(foregroundAt,b.summary-3000),pending});
    b.summary=Date.now();
  }
  function ingestReviews(n,rows) {
    const b=source(n), items=[];
    for(const x of rows) if(x.kind==='review') {
      const id=JSON.stringify([x.agent,x.sid,x.ref]);
      if(x.data.action==='pending') items.push({id:'review:'+id+':'+x.rev,revision:x.rev,agent:x.agent,sessionId:x.sid,type:'review.pending',ts:x.rev});
      else for(const old of b.notices) if(old.id.startsWith('review:'+id+':')) old.resolved=true;
    }
    if(items.some(x=>!b.notices.some(r=>x.id===r.id))) collect(n,items,{live:!!b.reviews,after:Math.max(foregroundAt,b.reviews)});
    b.reviews=Date.now();
  }

  function isFocused(r) {
    const c=app().flowContext?.();
    return !document.hidden && !c?.web && !c?.past && c?.node===r.nodeId && c?.agent===r.agent && c?.sid===r.sessionId &&
      !!$('chatPane')?.getClientRects().length;
  }
  function eventLabel(r) {
    if (r.resolved) return r.type==='review.pending'?'验收已更新':'请求已处理或已结束';
    if (r.expiresMs && r.expiresMs<=Date.now()) return '请求已过期';
    return EVENT_LABELS[r.type]||'任务状态已更新';
  }
  function subtitle(r) {
    const title=app().getInboxBucket?.(r.nodeId,r.agent)?.all?.find(s=>s.id===r.sessionId)?.title;
    return [name(r.nodeId),agents[r.agent],title|| (r.sessionId?'会话 '+r.sessionId.slice(-6):''),ui().formatAgo(r.ts)].filter(Boolean).join(' · ');
  }
  function banner(r,title,desc,test=false) {
    const stack=$('abNotifStack');
    if (!stack) return;
    let el=stack.firstElementChild;
    if(!el) {
      el=document.createElement('div'); el.className='ab-notif-banner';
      el.innerHTML=`<button type="button" class="ab-notif-body"><span class="ab-notif-title"></span><span class="ab-notif-desc"></span></button>`+
        ib('dismiss','close','关闭提醒');
      el.onmouseenter=el.onfocusin=()=>clearTimeout(el._timer);
      el.onmouseleave=el.onfocusout=()=>expire();
      el.querySelector('[data-nc=dismiss]').onclick=()=>el.remove();
      stack.appendChild(el);
    }
    function expire() {
      clearTimeout(el._timer);
      if (!el.matches(':hover,:focus-within')) el._timer=setTimeout(()=>el.remove(),6500);
    }
    el.querySelector('.ab-notif-title').textContent=title;
    el.querySelector('.ab-notif-desc').textContent=desc;
    el.querySelector('.ab-notif-body').onclick=()=>{
      el.remove();
      if(test) testResult('应用内已打开');
      else if(r) jump(r);
      else openEventsModal('history');
    };
    expire();
  }
  const grouped = new Map();
  function alertOnce(r) {
    const p=prefs();
    if(!p.enabled||!p.scopes.some(k=>CATEGORIES[k][1]===r.type)||
      (p.nodes!=='all' && !p.nodes.includes(r.nodeId))||p.muted.includes(mutedKey(r))||isQuiet(p)||
      isFocused(r) || (r.expiresMs && r.expiresMs<=Date.now())) return;
    const group=JSON.stringify([mutedKey(r),r.type]), prev=grouped.get(group);
    const urgent=r.type==='session.turn.failed'||(r.expiresMs && r.expiresMs-Date.now()<60000);
    if(!urgent && prev && Date.now()-prev<p.merge*1000) return;
    grouped.set(group,Date.now());
    if(grouped.size>256) grouped.delete(grouped.keys().next().value);
    if(document.hidden) {
      if(p.system) sendSystem(r,p);
    } else {
      banner(r,eventLabel(r),subtitle(r));
      feedback(p);
    }
  }
  async function feedback(p) {
    if(p.vibrate && navigator.vibrate) try {navigator.vibrate([60]);} catch {}
    if(p.sound && !await playSoftChime()) return '声音受限，请检查浏览器自动播放权限';
    return '';
  }
  async function sendSystem(r,p,test=false) {
    const env=detectNotificationEnv();
    const title='Agent Bridge · '+(test?'测试提醒':eventLabel(r)), body='打开查看';
    const data={...r,test};
    if(env.nativeBridge) {
      try {
        env.nativeBridge.target[env.nativeBridge.method](title,body);
        return '已请求原生通知，请在容器内查看';
      } catch {return '原生容器拒绝请求';}
    }
    if(env.mode!=='web_granted') return env.desc;
    const options={body,icon:'/static/icon.svg',data,tag:'ab-'+r.id,silent:!p.sound};
    if(p.sound && p.vibrate && env.canVibrate) options.vibrate=[60];
    try {
      const reg=await navigator.serviceWorker?.getRegistration();
      if(reg?.active && reg.showNotification) await reg.showNotification(title,options);
      else {
        const notification=new Notification(title, options);
        notification.onclick=()=>{window.focus();notification.close();activate(data);};
        return '已请求系统通知';
      }
      return '系统已接受请求';
    } catch {return '系统拒绝请求，请检查站点权限';}
  }


  // Shared pull cursor per device. Never allocate a standing SSE per remote node.
  let streamNode, evSource, reconnect, retryTimer, initialized=false;
  const isOpen=id=>!!$(id)?.classList.contains('on');
  function syncNode(n,live=false) {
    if(inFlight.has(n)) return inFlight.get(n);
    const b=source(n);
    const job=(async()=>{
      let cursor=b.cursor;
      for(let page=0;page<2;page++) {
        const limit=cursor?300:120;
        const r=await app().api('/api/events?limit='+limit+'&after_seq='+cursor,{nodeId:n,cache:'no-store',priority:'low',
          signal:AbortSignal.timeout?.(12000)});
        if(!r?.ok||!Array.isArray(r.events)) throw Error('未取得事件记录');
        if(cursor>Number(r.latest_seq)) { b.cursor=cursor=0;continue; }
        if(r.events.length) {
          collect(n,r.events,{events:true,live:live && !!cursor && !b.stale,after:foregroundAt});
          cursor=Math.max(...r.events.map(e=>+e.seq||0));
          b.cursor=Math.max(b.cursor,cursor);
        } else { b.stale=false; b.at=Date.now(); }
        if(r.events.length<limit || cursor>=r.latest_seq) break;
      }
    })().catch(()=>{b.stale=true;}).finally(()=>{inFlight.delete(n);refreshUI();});
    inFlight.set(n,job);
    return job;
  }
  function refreshNodes(live=false,nodes) {
    if(navigator.onLine===false) return;
    const p=prefs();
    const ids=nodes||[...new Set([...visible(),...(p.enabled?subscriptions(p):[])])];
    return Promise.all(ids.map(n=>syncNode(n,live)));
  }
  function syncStream() {
    const p=prefs(), env=detectNotificationEnv();
    const n=isOpen('noticeStream')?streamNode:'local';
    const system=p.enabled && p.system && subscriptions(p).includes(n) && ['native_bridge','web_granted'].includes(env.mode);
    const want=!IS_EMBEDDED && navigator.onLine!==false && (system || isOpen('eventsModal') || isOpen('noticeStream'));
    if(evSource && (!want || evSource._node!==n)) {evSource.close();evSource=null;}
    if(!want || evSource || !window.EventSource) return;
    clearTimeout(retryTimer);
    const b=source(n), prefix=n==='local'?'/api':'/api/n/'+encodeURIComponent(n);
    const s=new EventSource(prefix+'/events/stream?last_event_id='+b.cursor);
    evSource=s; s._node=n;
    const since=Date.now();
    s.onopen=()=>{if(s===evSource) {reconnect=false;refreshUI();}};
    s.onmessage=e=>{
      if(s!==evSource) return;
      let x;
      try{x=JSON.parse(e.data);}catch{return;}
      collect(n,[x],{events:true,live:true,after:since-500});
      b.cursor=Math.max(b.cursor,+x.seq||0);
      if(x.type?.startsWith('session.interaction.')) window.BridgeInbox?.refresh();
    };
    s.onerror=()=>{
      s.close(); if(s!==evSource)return;
      evSource=null; reconnect=true; refreshUI();
      retryTimer=setTimeout(syncStream,6000);
    };
  }

  // Each panel has a real history entry, including the advanced menu and callback editor.
  const $body=id=>$(id)?.querySelector('.ab-dialog-body');
  function panel(id,title,content,extra='') {
    let el=$(id);
    if(!el) {
      el=document.createElement('div'); el.id=id; el.className='ab-modal';
      el.innerHTML='<div class="ab-dialog"><div class="ab-dialog-head"></div><div class="ab-dialog-body"></div></div>';
      document.body.appendChild(el);
    }
    el.classList.add('nc-panel');
    el.setAttribute('role','dialog');el.setAttribute('aria-modal','true');el.setAttribute('aria-labelledby',id+'Label');
    el.querySelector('.ab-dialog-head').innerHTML=`<span id="${id}Label">${esc(title)}</span>`+
      '<div class="ab-dialog-head-acts">'+extra+ib('close','close','关闭')+'</div>';
    el.onclick=e=>{
      const action=e.target.closest('[data-nc]')?.dataset.nc;
      if(action==='close'||e.target===el) {window.closeModal(id);return;}
      if(action) handle(id,action,e.target.closest('[data-nc]'));
    };
    $body(id).innerHTML=content;
    if(!el._nc) {
      el._nc=new MutationObserver(()=>{
        if(!isOpen(id)) {
          if(id==='noticeEdit') {
            if($('whSecret')) $('whSecret').value='';
            if($('whUrl')) $('whUrl').value='';
          }
          if(id==='eventsModal') historyViews.clear();
        } else if(id==='eventsModal') renderHistory();
        syncStream();
      });
      el._nc.observe(el,{attributes:true,attributeFilter:['class']});
    }
    window.openModal(id);
    el.querySelector('.ab-dialog-head button')?.focus({preventScroll:true});
    syncStream();
    return $body(id);
  }
  const day = t => {
    const d=new Date(t);
    return d.toDateString()===new Date().toDateString()?'今天':d.toLocaleDateString('zh-CN');
  };
  const allVisible=()=>visible().flatMap(n=>source(n).notices).sort((a,b)=>b.ts-a.ts);
  let displayed=[], opening=false;
  function renderHistory() {
    const host=$('ixHistory');
    if (!host||!isOpen('eventsModal'))return;
    const nodes=visible();
    $('ncRange').textContent=nodes.map(name).join('、');
    const records=allVisible();
    displayed=records;
    const active=document.activeElement;
    const anchor=Array.from(host.children).find(el=>el.tagName==='BUTTON'&& el.getBoundingClientRect().bottom>host.parentElement.getBoundingClientRect().top);
    const before=anchor?.getBoundingClientRect().top, scrolling=host.parentElement.scrollTop>30;
    let previous='', idx=0;
    const keys=new Set();
    function place(key,tag,html) {
      let el=historyViews.get(key);
      if(!el) {
        const container=document.createElement('div');container.innerHTML=tag;
        el=container.firstElementChild;
        historyViews.set(key,el);
      }
      keys.add(key);
      if(el._html!==html){el.innerHTML=html;el._html=html;}
      if(host.children[idx]!==el)host.insertBefore(el,host.children[idx]||null);
      idx++;return el;
    }
    if(!records.length) place('empty','<p class="nc-note"></p>',inFlight.size?'正在同步提醒…':'暂无提醒');
    records.forEach(r=>{
      const group=day(r.ts);
      if(group!==previous) {place(group,'<h3 class="nc-section"></h3>',esc(group));previous=group;}
      const sym=isRequest(r)?'waitCircle':r.type.endsWith('failed')?'warn':r.type.endsWith('completed')?'check':'bell';
      const html=icon(sym,18)+'<span><strong>'+esc(eventLabel(r))+'</strong><small>'+esc(subtitle(r))+'</small></span>'+(seen(r)?'':dot);
      const el=place(recordKey(r),'<button type="button" class="nc-row" data-nc="notice"></button>',html);
      el._record=r;
    });
    for(const [key,el] of historyViews) if(!keys.has(key)) {el.remove();historyViews.delete(key);}
    if(scrolling&&anchor?.isConnected)host.parentElement.scrollTop+=anchor.getBoundingClientRect().top-before;
    if(active?.isConnected && active.closest?.('#ixHistory') && active!==document.activeElement) active.focus({preventScroll:true});
    const foot=$('ncRead');
    if(records.some(r=>!seen(r))) {
      if(!foot.children.length)foot.innerHTML=btn('read','本范围全部已读');
    } else foot.replaceChildren();
    $('ncSync').textContent=nodes.map(n=>name(n)+' · '+(source(n).stale?'同步失败，上次同步 ':'最近同步 ')+fmt(source(n).at)).join('\n');
    $('ncRefresh').disabled=nodes.some(n=>inFlight.has(n));
  }
  function refreshUI() {
    if(!initialized)return;
    const unread=allVisible().filter(r=>!seen(r));
    for(const el of document.querySelectorAll('[data-notice-bell]')){
      const label=unread.length?'最近提醒，有未读':'最近提醒';
      el.classList.toggle('has-unread',!!unread.length);
      el.setAttribute('aria-label',label);el.title=label;
    }
    const pending=unread.some(r=>isRequest(r)&&!r.resolved&&(!r.expiresMs||r.expiresMs>Date.now()));
    document.querySelector('#mobileBottomNav [data-nav-page="chats"]')?.classList.toggle('nc-pending',pending);
    renderHistory();
    if (isOpen('noticeStream')) $('ncStreamState').textContent=name(streamNode)+' · '+
      (source(streamNode).stale?'设备离线':reconnect?'正在重连':evSource?.readyState===1?'已连接':'连接中');
  }
  function historyPanel() {
    const html='<div class="nc-tools"><span id="ncRange"></span><span id="ncRead"></span></div>'+
      '<section id="ixHistory" aria-label="最近提醒"></section><div class="nc-tools"><small id="ncSync"></small>'+
      ui().iconButton({id:'ncRefresh',title:'重新同步',attrs:attr('refresh'),icon:'refresh'})+'</div>';
    historyViews.clear();
    panel('eventsModal','最近提醒',html,ib('prefs','sliders','通知设置'));
    refreshUI();refreshNodes(false,visible());window.BridgeInbox?.refresh();
  }

  async function jump(r) {
    if(opening)return;
    if(!devices().includes(r.nodeId)||!r.sessionId||!Object.hasOwn(agents,r.agent)){
      if(!isOpen('eventsModal'))historyPanel();
      app().toast('请核对设备与原会话');return;
    }
    if(navigator.onLine===false || window.BridgeRemote?.isOffline(r.nodeId)){
      if(!isOpen('eventsModal'))historyPanel();
      app().toast('设备离线，恢复连接后再查看');return;
    }
    opening=true;
    try {
      await window.BridgeInbox.jump(r.nodeId,r);
      if(current()===r.nodeId&&app().getCurTab()===r.agent&&app().getCurId()===r.sessionId) {
        for(const el of document.querySelectorAll('.nc-panel.on'))window.closeModal(el.id);
        mark([r]);
      } else if(!isOpen('eventsModal')) historyPanel();
    } catch {app().toast('未能打开原会话，提醒仍保留');}
    finally {opening=false;}
  }
  let queuedTarget;
  if(location.hash.startsWith('#abNotice=')) {
    try {queuedTarget=JSON.parse(decodeURIComponent(location.hash.slice(10)));} catch {queuedTarget={};}
    history.replaceState(history.state,'',location.pathname+location.search);
  }
  async function activate(d) {
    if(!initialized){queuedTarget=d;return;}
    if(d?.test){testResult('系统通知已打开');app().toast('测试通知已打开');return;}
    const n=d?.nodeId||'local';
    for(let i=0;i<12&&!devices().includes(n);i++) await new Promise(resolve=>setTimeout(resolve,250));
    if(!devices().includes(n)){historyPanel();app().toast('未找到来源设备');return;}
    await syncNode(n);
    // Never trust the fragment as an instruction. Resolve against a real record on that device.
    const r=source(n).notices.find(x=>x.agent===d?.agent && x.sessionId===d?.sessionId &&
      (d.id?x.id===d.id:d.interactionId?x.interactionId===d.interactionId:x.ts===d.ts));
    if(!r){historyPanel();app().toast('这条提醒已失效');return;}
    await jump(r);
  }
  navigator.serviceWorker?.addEventListener('message',e=>{
    if(e.data?.type==='ab:notification') activate(e.data.target || e.data);
  });


  function preferences() {
    const p=prefs(), env=detectNotificationEnv(), selected=subscriptions(p);
    const c=app().flowContext(), session=c?.sid&&!c.web?mutedKey({nodeId:c.node,agent:c.agent,sessionId:c.sid}):'';
    const body=panel('noticePrefs','通知与免打扰',
      toggle('evNotifEnable','本设备提醒',p.enabled,p.enabled?'应用内提醒已开启':'关闭后仍可查看记录和待处理事项')+
      '<fieldset id="ncOptions">'+section('接收提醒的设备')+
      check('ncNodes','*','全部设备，含新接入设备',p.nodes==='all')+
      '<div id="ncDevices">'+devices().map(n=>check('ncNodes',n,name(n),selected.includes(n))).join('')+'</div>'+
      (session?toggle('ncMute','当前会话静音',p.muted.includes(session),app().getSessionTitle(c.agent,c.sid)||agents[c.agent]):'')+
      section('提醒范围')+'<div class="nc-grid">'+Object.entries(CATEGORIES).map(([k,[text]])=>check('evNotifyScope',k,text,p.scopes.includes(k))).join('')+
      '</div><small id="ncEmpty"></small>'+section('送达方式')+
      (['native_bridge','web_default','web_granted'].includes(env.mode)?toggle('ncSystem','系统通知',p.system&&env.mode!=='web_default',env.desc):info(env.desc))+
      toggle('evNotifSound','提示音',p.sound)+(env.canVibrate?toggle('evNotifVibrate','振动',p.vibrate):'')+
      '<div class="nc-tools">'+btn('preview','预览声音与振动')+btn('test','发送测试提醒','tonal')+'</div><p id="ncTest" role="status"></p>'+
      section('打扰方式')+toggle('ncQuiet','本设备免打扰',p.quiet)+
      `<div id="ncTimes"><div class="nc-grid"><label>开始<input type="time" class="ctl-input" id="ncFrom" value="${p.quietFrom}"></label>`+
      `<label>结束<input type="time" class="ctl-input" id="ncTo" value="${p.quietTo}"></label></div><small role="status" id="ncUntil"></small></div>`+
      '<label class="nc-field">同类提醒合并间隔<select id="ncMerge" class="ctl-select">'+
      [0,30,120,300].map((v,i)=>`<option value="${v}"${p.merge===v?' selected':''}>${['不合并','30 秒','2 分钟','5 分钟'][i]}</option>`).join('')+
      '</select></label><small id="ncExample"></small></fieldset>'+
      info('仅当网页在运行时接收。关闭网页或被系统暂停后，可再次打开补看。独立推送由服务端另行管理。')+
      row('advanced','sliders','高级设置','独立推送与事件记录'));
    function reflect() {
      $('ncOptions').disabled=!p.enabled;
      $('evNotifEnable').closest('label').querySelector('small').textContent=p.enabled?'应用内提醒已开启':'关闭后仍可查看记录和待处理事项';
      $('ncDevices').hidden=p.nodes==='all';
      $('ncEmpty').textContent=!subscriptions(p).length?'未选中设备，主动提醒已暂停':!p.scopes.length?'未选择事件，主动提醒已暂停':'';
      $('ncTimes').hidden=!p.quiet;
      $('ncUntil').textContent=Intl.DateTimeFormat().resolvedOptions().timeZone+' · '+p.quietFrom+' 至'+(p.quietFrom>p.quietTo?'次日 ':' ')+p.quietTo+' 恢复提醒';
      $('ncExample').textContent=p.merge?'同一会话在此期间只提示一次。每条请求都保留，新失败和即将到期的请求优先。':'每个新请求单独提示，同一条记录只提醒一次。';
    }
    reflect();
    body.onchange=async e=>{
      const el=e.target;
      switch (el.id) {
        case 'evNotifEnable': p.enabled=el.checked; break;
        case 'ncSystem': {
          const request=el.checked && env.mode==='web_default';
          if(request) {
            el.disabled=true;
            try {await Notification.requestPermission();} catch {}
            if(!el.isConnected)return;
            el.checked=Notification.permission==='granted'; el.disabled=false;
            el.closest('label').querySelector('small').textContent=detectNotificationEnv().desc;
          }
          p.system=el.checked;break;
        }
        case 'evNotifSound':p.sound=el.checked;break;
        case 'evNotifVibrate':p.vibrate=el.checked;break;
        case 'ncQuiet':p.quiet=el.checked;break;
        case 'ncMute':p.muted=p.muted.filter(k=>k!==session);if(el.checked)p.muted.push(session);break;
        case 'ncMerge':p.merge=Number(el.value);break;
        case 'ncFrom':case 'ncTo': {
          const a=time($('ncFrom').value), b=time($('ncTo').value);
          if(!a || !b || a===b) {
            $('ncUntil').textContent='请输入两个不同的时间。当前仍按上次保存的时段执行。';
            return;
          }
          p.quietFrom=a;p.quietTo=b;break;
        }
        default:
          if(el.name==='evNotifyScope') p.scopes=Array.from(body.querySelectorAll('[name=evNotifyScope]:checked'),x=>x.value);
          if(el.name==='ncNodes') p.nodes=body.querySelector('[name=ncNodes][value="*"]').checked?'all':
            Array.from(body.querySelectorAll('#ncDevices input:checked'),x=>x.value);
      }
      save(p);reflect();
    };
  }
  function advanced() {
    panel('noticeAdvanced','高级设置',row('hooks','external','独立推送','Webhook · 由本机桥接服务发送')+
      row('events','list','事件记录','选择来源设备，查看脱敏详情')+
      info('此浏览器每台设备保留最近 120 条提醒及已读状态。清除站点数据将移除本地副本，重新连接会从设备补取最近记录。'));
  }
  function testResult(s) {if($('ncTest'))$('ncTest').textContent=s;}
  async function test() {
    const p=prefs(), el=document.querySelector('[data-nc=test]');
    if(el?.disabled || !p.enabled)return;
    if(el)el.disabled=true;
    try {
      banner(null,'测试提醒','点击验证应用内打开',true);
      testResult('已显示应用内提醒，正在核对系统通道…');
      const sys=p.system?await Promise.race([sendSystem({id:'test-'+Date.now()},p,true),new Promise(r=>setTimeout(()=>r('系统结果待核对'),5000))]):'系统通知未开启';
      testResult('应用内已显示 · '+sys+'。独立推送需在高级设置中选定目的地后单独测试。');
    } finally {if(el)el.disabled=false;}
  }

  function events(n=current()) {
    streamNode=n;
    const body=panel('noticeStream','事件记录',
      '<div class="nc-tools"><select class="ctl-select" id="ncEventNode" aria-label="来源设备">'+
      devices().map(x=>`<option value="${esc(x)}"${x===n?' selected':''}>${esc(name(x))}</option>`).join('')+
      '</select><select class="ctl-select" id="ncType" aria-label="筛选类型">'+
      [['','全部事件'],['session.turn.','执行'],['session.interaction.','交互'],['node.','设备'],['bridge.','系统'],['webhook.','回调']]
        .map(([k,t])=>`<option value="${k}">${t}</option>`).join('')+
      '</select>'+ib('reloadStream','refresh','同步事件')+'</div><small role="status" id="ncStreamState"></small>'+
      '<div id="ncNew" hidden>'+btn('latest','有新记录，回到顶部','tonal')+'</div><div id="ncEvents"></div>');
    $('ncEventNode').onchange=e=>events(e.target.value);
    $('ncType').onchange=()=>updateStream(true);
    body.scrollTop=0;updateStream(true);refreshUI();syncNode(n);
  }
  function updateStream(force=false) {
    if(!isOpen('noticeStream'))return;
    const host=$('ncEvents'), body=$body('noticeStream');
    const list=source(streamNode).events.filter(e=>e.type.startsWith($('ncType').value));
    if(!force && (body.scrollTop>40 || host.querySelector('details[open]') || host.contains(document.activeElement))) {
      if(list[0]?.id!==host._first)$('ncNew').hidden=false;
      return;
    }
    $('ncNew').hidden=true;
    host._first=list[0]?.id;
    const rows=new Map(Array.from(host.children,el=>[el._event?.id,el]));
    let i=0;
    for(const r of list) {
      let el=rows.get(r.id);
      if(!el) {
        el=document.createElement('details');el._event=r;
        const copy=JSON.stringify({source:'设备序号 '+(devices().indexOf(streamNode)+1),seq:r.seq,type:r.type,
          time:fmt(r.ts),agent:r.agent||undefined,durationMs:r.durationMs||undefined},null,2);
        el.innerHTML=`<summary><strong>${esc(eventLabel(r))}</strong><small>${esc([fmt(r.ts),agents[r.agent]].filter(Boolean).join(' · '))}</small></summary>`+
          '<pre tabindex="0">'+esc(copy)+'</pre><div class="nc-tools">'+btn('copy','复制脱敏内容')+(r.sessionId?btn('origin','查看会话'):'')+'</div>';
      }
      if(host.children[i]!==el)host.insertBefore(el,host.children[i]||null);
      rows.delete(r.id);i++;
    }
    for(const el of rows.values()) el.remove();
    if(!i)host.innerHTML=info('当前筛选暂无事件记录');
  }


  // Server callbacks run on the gateway, independent of device scope and browser quiet hours.
  const hooks=new Map(), hookLocks=new Set();
  let hookEpoch=0, patterns=[], modes=[], editable=true, pendingCreate=false;
  const hostName = h=>{try{return new URL(h.url).host}catch{return '地址不可用'}};
  const status = d=>d?.ok?'已接受 · HTTP '+d.status:d?.status?'失败 · HTTP '+d.status:'未收到响应';
  const recent = h=>h.recent_deliveries?.[0]?status(h.recent_deliveries[0]):'暂无投递';
  const summary = h=>(h.events||['*']).map(k=>k==='*'?'所有事件':EVENT_LABELS[k]||k).join('、');
  const hookMsg = text=>{if($('ncHookMsg'))$('ncHookMsg').textContent=text;};
  async function request(path,body) {
    return app().api('/api/webhooks'+path,{nodeId:'local',cache:'no-store',signal:AbortSignal.timeout?.(15000),
      ...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
  }
  function drawHooks() {
    const area=$('ncHooks');
    if(!area)return;
    const y=$body('noticeHooks').scrollTop;
    area.innerHTML=Array.from(hooks.values(),(h,i)=>
      `<div class="nc-hook" data-hook="${esc(h.id)}"><strong>${esc(h.name)}</strong>`+
      `<small>${esc(hostName(h))} · ${esc(h.payload_mode)} · ${esc(recent(h))}</small>`+
      `<details><summary>事件与投递记录</summary>${info(summary(h))}`+
      (h.recent_deliveries||[]).map(d=>info(fmt(d.ts_ms)+' · '+(EVENT_LABELS[d.eventType]||'回调')+' · '+status(d))).join('')+
      '</details><div class="nc-tools">'+toggle('ncHook'+i,h.enabled?'已启用':'已停用',h.enabled)+
      (editable?ib('edit','edit','编辑回调')+ib('testHook','exec','测试回调')+ib('delete','trash','删除回调'):'只读')+'</div></div>').join('')||info('尚未配置独立推送');
    area.querySelectorAll('[data-hook]').forEach(el=>{
      el.querySelectorAll('input,button').forEach(c=>c.disabled=!editable||hookLocks.has(el.dataset.hook));
      el.querySelector('input').onchange=e=>modify(hooks.get(el.dataset.hook),'toggle',e.target);
    });
    document.querySelector('#noticeHooks [data-nc="newHook"]').disabled=!editable||pendingCreate;
    $body('noticeHooks').scrollTop=y;
  }
  async function listHooks(reopen=true) {
    if(reopen)panel('noticeHooks','独立推送',info('本机服务端发送 Webhook。网页静音、免打扰和关闭浏览器都不会停用回调。')+
      '<div class="nc-tools"><span id="ncHookMsg" role="status"></span>'+ib('reloadHooks','refresh','刷新回调')+'</div><div id="ncHooks"></div>',
      ib('newHook','plus','新增回调'));
    const epoch=++hookEpoch;
    document.querySelector('#noticeHooks [data-nc="newHook"]').disabled=true;
    hookMsg('正在读取…');
    try {
      const j=await request('');
      if(!j?.ok || !Array.isArray(j.webhooks)) throw Error();
      if(epoch!==hookEpoch)return;
      editable=j.readOnly!==true && j.canEdit!==false;
      patterns=j.event_types||[];modes=j.payload_modes||Object.keys(PAYLOAD_MODE_LABELS);
      hooks.clear();for(const h of j.webhooks)hooks.set(h.id,h);
      pendingCreate=false;
      drawHooks(); hookMsg(editable?'':'没有编辑权限，仅可查看');
      return true;
    } catch { if(epoch===hookEpoch)hookMsg('读取失败，请检查连接或管理权限。');return false; }
  }
  async function modify(h,action,el) {
    if(!editable||!h||hookLocks.has(h.id))return;
    const target=h.name+' · '+hostName(h);
    const confirmText=action==='testHook'?`向 ${target} 发送一次 webhook.test？\n样例　Agent Bridge 测试回调 · 不含会话数据`:
      action==='delete'?`删除 ${target}？\n删除后不会再发送新事件。`:el.checked?'向 '+target+' 启用回调？\n'+summary(h):'';
    if(confirmText && !window.confirm(confirmText)) {
      if(action==='toggle')el.checked=h.enabled;
      return;
    }
    hookLocks.add(h.id); ++hookEpoch;
    el.closest('[data-hook]').querySelectorAll('button,input').forEach(c=>c.disabled=true);
    const pos=Array.from(hooks.keys()).indexOf(h.id);
    let msg;
    try {
      const j=await request(action==='testHook'?'/test':action==='delete'?'/delete':'/update',
        {id:h.id,...action==='toggle'?{enabled:el.checked}:{}});
      if(action==='testHook' && j?.delivery)msg=status(j.delivery)+'。接收服务的响应无法确认手机是否已读。';
      else if(!j?.ok)msg='操作失败，请核对配置与管理权限。';
      else msg=action==='delete'?'已删除回调':'启用状态已更新';
    } catch {msg='结果待核对，请检查投递记录或配置。';}
    finally {
      hookLocks.delete(h.id);
      if(!await listHooks(false))drawHooks();
      hookMsg(msg);
      if(isOpen('noticeHooks')&&!isOpen('noticeEdit')){
        const elements=Array.from($('ncHooks').querySelectorAll('input'));
        (elements[Math.min(pos,elements.length-1)]||document.querySelector('#noticeHooks [data-nc=newHook]')).focus({preventScroll:true});
        app().toast(msg);
      }
    }
  }
  function editHook(h) {
    if(!editable||pendingCreate)return;
    const active=new Set(h?.events||['session.interaction.permission','session.turn.failed']);
    const options=new Map([['*','所有事件，含以后新增的类型'],...patterns.map(k=>[k.type,EVENT_LABELS[k.type]||k.desc])]);
    for(const k of active)if(!options.has(k))options.set(k,k);
    const fields=Array.from(options,([v,t])=>check('whPattern',v,t,active.has(v))).join('');
    const body=panel('noticeEdit',h?'编辑回调':'新增回调',
      '<form id="ncForm" autocomplete="off"><label class="nc-field">名称'+
      `<input id="whName" maxlength="80" class="ctl-input" required value="${esc(h?.name||'')}"></label>`+
      (h?toggle('whReplace','替换地址',false,hostName(h)+' · 已隐藏完整地址'):'')+
      `<label id="whUrlBox" class="nc-field"${h?' hidden':''}>回调地址<input class="ctl-input" id="whUrl" type="url" placeholder="https://" autocomplete="off"></label>`+
      '<label class="nc-field">负载格式<select class="ctl-select" id="whMode">'+
      modes.map(m=>`<option value="${esc(m)}"${m===h?.payload_mode?' selected':''}>${esc(PAYLOAD_MODE_LABELS[m]||m)}</option>`).join('')+
      '</select></label><small id="whExample"></small>'+section('订阅范围')+
      '<div class="nc-tools">'+btn('selectAll','全选现有事件')+btn('clearAll','清空')+'</div><div class="nc-grid">'+fields+
      '</div><small id="whSelection"></small>'+section('签名密钥')+
      '<label class="nc-field">'+(h?.has_secret?'已有密钥，留空沿用':'可选，接收端需同步设置')+
      '<input type="password" class="ctl-input" id="whSecret" maxlength="256" autocomplete="new-password"></label>'+
      '<div class="nc-tools">'+btn('show','显示')+btn('generate','随机生成')+btn('copySecret','复制密钥')+'</div>'+
      toggle('whEnabled','启用回调',h?.enabled??true)+'<p id="whError" role="alert"></p>'+
      '<div class="nc-tools">'+btn('close','取消')+btn('save',h?'保存修改':'保存','primary')+'</div></form>');
    const all=()=>Array.from(body.querySelectorAll('[name=whPattern]'));
    const selected=()=>all().filter(el=>el.checked).map(el=>el.value);
    const message=$('whError');
    const saveButton=body.querySelector('[data-nc=save]');
    function changes(e) {
      const target=e?.target;
      if(target?.name==='whPattern'&&target.checked) {
        const star=target.value==='*';
        all().forEach(x=>{if(star!==(x.value==='*'))x.checked=false;});
      }
      if(h)$('whUrlBox').hidden=!$('whReplace').checked;
      $('whExample').textContent='示例　'+({cloudevents:'{"type":"session.turn.completed","data":{…}}',
        feishu:'飞书文本消息 · 回合完成',slack:'Slack 文本消息 · 回合完成',ntfy:'ntfy 文本通知 · 回合完成',
        bark:'Bark 标题与正文 · 回合完成'})[$('whMode').value];
      const s=selected();
      $('whSelection').textContent=s.length?'将发送 '+summary({events:s}):'请至少选择一种事件';
      saveButton.disabled=!s.length;
    }
    for(const action of ['selectAll','clearAll'])body.querySelector('[data-nc='+action+']').onclick=()=>{
      all().forEach(el=>el.checked=action==='selectAll'&&el.value!=='*'&& !el.value.includes('*'));changes();
    };
    $('ncForm').onchange=changes;
    $('ncForm').onsubmit=e=>{e.preventDefault();saveButton.click();};
    changes();
    saveButton.onclick=async()=>{
      const payload={name:$('whName').value.trim(),enabled:$('whEnabled').checked,events:selected(),payload_mode:$('whMode').value};
      if(h)payload.id=h.id;
      if(!payload.name){message.textContent='请输入名称';$('whName').focus();return;}
      if(!h||$('whReplace').checked) {
        payload.url=$('whUrl').value.trim();
        let u;
        try{u=new URL(payload.url);} catch {}
        if(!u||!['http:','https:'].includes(u.protocol)||!u.hostname||u.hash) {
          message.textContent='请输入有效的 HTTP 或 HTTPS 地址，移除片段标识。';$('whUrl').focus();return;
        }
        if(Array.from(hooks.values()).some(k=>k.id!==h?.id && new URL(k.url).href===u.href)){
          message.textContent='已存在相同的回调地址。';$('whUrl').focus();return;
        }
      }
      const secret=$('whSecret').value.trim();
      if(secret)payload.secret=secret;
      if(payload.enabled&&!window.confirm('确认启用 '+hostName(payload.url?payload:h)+' 的回调？\n'+summary(payload)))return;
      const form=$('ncForm');
      if(form.inert || pendingCreate)return;
      form.inert=true;saveButton.disabled=true;message.textContent='正在保存…';
      let result,confirmed=false;
      try {
        result=await request(h?'/update':'',payload);
        confirmed=!!result?.ok;
        if(!confirmed)message.textContent='未保存，请检查配置和管理权限。';
      } catch {
        if(!h) pendingCreate=true;
        const ok=await listHooks(false);
        if(ok)pendingCreate=false;
        message.textContent='未收到保存回执，请先核对回调列表。';
        if(ok&&!h&&Array.from(hooks.values()).some(k=>k.url===payload.url))confirmed=true;
      } finally { form.inert=false;saveButton.disabled=pendingCreate; }
      if(!confirmed)return;
      if(isOpen('noticeEdit') && form.isConnected)window.closeModal('noticeEdit');
      await listHooks(false);
      const id=result?.webhook?.id || h?.id;
      const target=Array.from($('ncHooks').children).find(el=>el.dataset.hook===id);
      if(isOpen('noticeHooks'))target?.querySelector('input')?.focus();
      hookMsg('已同步回调列表');
    };
  }
  function handle(id,a,el) {
    const h=hooks.get(el.closest('[data-hook]')?.dataset.hook);
    switch(a) {
      case 'notice':return jump(el._record);
      case 'read':return mark(displayed);
      case 'refresh':if(navigator.onLine===false)return app().toast('设备离线，请检查网络');el.disabled=true;window.BridgeInbox?.refresh();return refreshNodes(false,visible());
      case 'prefs':return preferences();
      case 'advanced':return advanced();
      case 'hooks':return listHooks();
      case 'reloadHooks':return listHooks(false);
      case 'newHook':return editHook();
      case 'edit':return editHook(h);
      case 'delete':case 'testHook':return modify(h,a,el);
      case 'show': {
        const pass=$('whSecret').type==='password';$('whSecret').type=pass?'text':'password';
        el.querySelector('span').textContent=pass?'隐藏':'显示';return;
      }
      case 'generate': {
        if($('whSecret').value&&!confirm('覆盖刚输入的新密钥？'))return;
        try {
          const secret=Array.from(crypto.getRandomValues(new Uint8Array(24)),b=>b.toString(16).padStart(2,'0')).join('');
          $('whSecret').value=secret;$('whError').textContent='保存后请同步更新接收端密钥。';
        }catch{$('whError').textContent='当前环境无法生成密钥。';}
        return;
      }
      case 'copySecret':if($('whSecret').value)app().copyPlainText($('whSecret').value,'已复制新密钥');return;
      case 'preview':return feedback(prefs()).then(s=>app().toast(s||'已请求预览选中的反馈'));
      case 'test':return test();
      case 'events':return events();
      case 'latest':$body(id).scrollTop=0;return updateStream(true);
      case 'reloadStream':return syncNode(streamNode);
      case 'copy':return app().copyPlainText(el.closest('details').querySelector('pre').textContent,'已复制脱敏内容');
      case 'origin':return jump(el.closest('details')._event);
    }
  }
  window.openEventsModal = tab => {
    if(tab==='notify')preferences();
    else if(tab==='webhooks'||tab==='docs')listHooks();
    else if(tab==='stream')events();
    else historyPanel();
  };
  window.closeEventsModal = () => window.closeModal('eventsModal');
  function init() {
    if(IS_EMBEDDED||initialized)return;
    initialized=true;
    const start=()=>{foregroundAt=Date.now();refreshNodes();syncStream();};
    document.addEventListener('visibilitychange',()=>{if(!document.hidden)start();});
    window.addEventListener('online',start);
    window.addEventListener('offline',()=>{for(const b of buckets.values())b.stale=true;refreshUI();syncStream();});
    window.addEventListener('storage',e=>{
      if(e.key===NOTIFY_PREFS_KEY){localPrefs=null;syncStream();}
      if(e.key?.startsWith('ab:notifications:read:')){readCache.clear();refreshUI();}
    });
    syncStream();refreshUI();
    if(queuedTarget)setTimeout(()=>activate(queuedTarget),0);
    if(prefs().enabled)setTimeout(()=>refreshNodes(),1800);
    let last=0;
    setInterval(()=>{
      refreshUI();
      const p=prefs();
      if(p.enabled && (p.system||!document.hidden) && Date.now()-last>(app().isWeakNetwork()?45000:18000)) {
        last=Date.now();
        refreshNodes(true,subscriptions(p).filter(n=>!evSource||n!==evSource._node||evSource.readyState!==1));
      }
    },5000);
  }
  window.BridgeWebhooks={init,open:openEventsModal,close:closeEventsModal,ingest,ingestReviews,refresh:refreshUI,
    notifyRemote:(n,x)=>collect(n,[x],{live:true}),
    accepts:type=>prefs().scopes.some(k=>CATEGORIES[k][1]===type),
    triggerTestNotification:test,_detectNotificationEnvForTest:detectNotificationEnv};
})();
