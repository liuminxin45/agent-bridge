(function () {
  'use strict';

  const NOTIFY_KEY = 'ab_desktop_notify_v3';
  const NOTIFY_PREFS_KEY = 'ab_notify_prefs_v1';
  const IS_EMBEDDED = (function () { try { return window.self !== window.top; } catch (e) { return true; } })();
  function ui() { return window.ABUI || {}; }
  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }

  let evSource = null;
  let lastSeq = 0;
  let liveEvents = [];
  let cachedHooks = [];
  let activeSubTab = 'notify';
  const recentNotifications = new Map();
  const quietTime = value => /^([01]\d|2[0-3]):[0-5]\d$/.test(value) ? value : '';
  const mergeWindow = value => [0,30,120,300].includes(Number(value)) ? Number(value) : 30;
  let editingHookId = '';
  let typeFilter = 'all';
  let audioCtx = null;

  const DEFAULT_SCOPES = ['turn_done', 'turn_fail', 'interaction'];

  const SCOPE_CATEGORIES = [
    {
      key: 'turn_done',
      label: '回合完成',
      desc: 'AI 完成生成并输出结果',
      types: ['session.turn.completed'],
    },
    {
      key: 'turn_fail',
      label: '异常 / 中断',
      desc: '回合执行失败或意外中断',
      types: ['session.turn.failed', 'session.turn.interrupted'],
    },
    {
      key: 'interaction',
      label: '等待确认',
      desc: 'Agent 提问、计划审核或执行授权',
      types: ['session.interaction.question', 'session.interaction.plan_ready', 'session.interaction.permission'],
    },
    {
      key: 'node',
      label: '节点状态变更',
      desc: '远端节点在线或降级变化',
      types: ['node.quality.changed'],
    },
  ];

  const EVENT_LABELS = {
    'session.created': '新会话已创建',
    'session.pinned': '会话已置顶',
    'session.unpinned': '会话已取消置顶',
    'session.archived': '会话已归档',
    'session.unarchived': '会话已恢复',
    'session.turn.started': '回合开始执行',
    'session.turn.completed': '回合执行完成',
    'session.turn.failed': '回合执行失败',
    'session.turn.interrupted': '回合意外中断',
    'session.interaction.question': '等待交互确认',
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

  const PRESET_FILTERS = [
    ['*', '全部标准事件 (*)', '订阅所有生命周期与系统事件'],
    ['session.turn.*', '回合结束 / 失败 / 中断', '完成、失败与意外中断'],
    ['session.interaction.*', '提问卡 / Plan 待确认', '需要人工交互或批准时通知'],
    ['node.quality.changed', '远端节点断连 / 恢复', '多节点可达性变化'],
  ];

  // ---------- Notification Preferences & WebToApp Environment Detection ----------

  function loadPrefs() {
    let raw = null;
    try { raw = JSON.parse(localStorage.getItem(NOTIFY_PREFS_KEY) || 'null'); } catch (e) {}
    const legacyOn = localStorage.getItem(NOTIFY_KEY) === '1';
    if (!raw || typeof raw !== 'object') {
      return {
        enabled: legacyOn,
        sound: true,
        vibrate: true,
        quietFrom:'', quietTo:'', merge:30,
        scopes: DEFAULT_SCOPES.slice(),
      };
    }
    const scopes = Array.isArray(raw.scopes)
      ? raw.scopes.filter((k) => SCOPE_CATEGORIES.some((c) => c.key === k))
      : DEFAULT_SCOPES.slice();
    return {
      enabled: typeof raw.enabled === 'boolean' ? raw.enabled : legacyOn,
      sound: raw.sound !== false,
      vibrate: raw.vibrate !== false,
      quietFrom:quietTime(raw.quietFrom), quietTo:quietTime(raw.quietTo), merge:mergeWindow(raw.merge),
      scopes,
    };
  }

  function savePrefs(prefs) {
    const clean = {
      enabled: !!prefs.enabled,
      sound: prefs.sound !== false,
      vibrate: prefs.vibrate !== false,
      quietFrom:quietTime(prefs.quietFrom), quietTo:quietTime(prefs.quietTo), merge:mergeWindow(prefs.merge),
      scopes: Array.isArray(prefs.scopes) ? prefs.scopes.slice() : DEFAULT_SCOPES.slice(),
    };
    try {
      localStorage.setItem(NOTIFY_KEY, clean.enabled ? '1' : '0');
      localStorage.setItem(NOTIFY_PREFS_KEY, JSON.stringify(clean));
    } catch (e) {}
    return clean;
  }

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

  function detectNotificationEnv() {
    const isSecure = window.isSecureContext !== false;
    const ua = navigator.userAgent || '';
    const isWebView = /\bwv\b|;\s*wv\)|WebToApp/i.test(ua);
    const hasWebNotif = ('Notification' in window);
    const perm = hasWebNotif ? Notification.permission : 'unsupported';
    const nativeBridge = findNativeNotifyBridge();
    const canVibrate = typeof navigator.vibrate === 'function';

    if (nativeBridge) {
      return {
        mode: 'native_bridge',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge,
        canVibrate,
        badge: '原生通知',
        variant: 'ok',
        bannerTone: 'is-ok',
        desc: `已检测到原生应用桥接（${nativeBridge.name}.${nativeBridge.method}），支持直接推送系统通知。`,
      };
    }
    if (isSecure && hasWebNotif && perm === 'granted') {
      return {
        mode: 'web_granted',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge: null,
        canVibrate,
        badge: '系统通知已开启',
        variant: 'ok',
        bannerTone: 'is-ok',
        desc: '后台或切屏时推送至系统通知栏，当前页面内使用轻量横幅提醒。',
      };
    }
    if (!isSecure) {
      return {
        mode: 'http_inapp',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge: null,
        canVibrate,
        badge: '应用内提醒',
        variant: 'warn',
        bannerTone: 'is-warn',
        desc: '当前通过 HTTP 访问：WebToApp / 浏览器内核会隔离网页 Notification 接口（即使系统已授权）。已改用应用内横幅与提示音；如需锁屏/后台推送，请在「Webhook」页配置 Bark / ntfy / 飞书。',
      };
    }
    if (isWebView) {
      return {
        mode: 'webview_inapp',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge: null,
        canVibrate,
        badge: '应用内提醒',
        variant: 'warn',
        bannerTone: 'is-warn',
        desc: '当前处于 Android WebView（WebToApp）容器：内核未向网页开放系统 Notification 接口（独立于系统通知权限）。已启用应用内横幅与提示音；后台系统推送建议在「Webhook」页绑定 Bark / ntfy / 飞书。',
      };
    }
    if (hasWebNotif && perm === 'default') {
      return {
        mode: 'web_default',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge: null,
        canVibrate,
        badge: '待授权系统通知',
        variant: '',
        bannerTone: '',
        desc: '可授权浏览器系统通知，在后台切屏时也能收到完成与审批提醒；开启通知开关同时提供应用内横幅。',
      };
    }
    if (hasWebNotif && perm === 'denied') {
      return {
        mode: 'web_denied',
        isSecure,
        isWebView,
        hasWebNotif,
        perm,
        nativeBridge: null,
        canVibrate,
        badge: '浏览器已拦截',
        variant: 'warn',
        bannerTone: 'is-warn',
        desc: '浏览器站点设置阻止了系统通知，请在地址栏权限中改为允许；应用内横幅与提示音仍可正常工作。',
      };
    }
    return {
      mode: 'unsupported',
      isSecure,
      isWebView,
      hasWebNotif,
      perm,
      nativeBridge: null,
      canVibrate,
      badge: '应用内提醒',
      variant: '',
      bannerTone: '',
      desc: '当前环境未提供网页 Notification API，已自动启用应用内横幅与提示音提醒。',
    };
  }

  function playSoftChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      if (!audioCtx) audioCtx = new Ctx();
      if (audioCtx.state === 'suspended' && audioCtx.resume) {
        audioCtx.resume().catch(() => {});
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
    } catch (e) {}
  }

  function showInAppBanner(title, body, opt) {
    const o = opt || {};
    let stack = document.getElementById('abNotifStack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'abNotifStack';
      stack.className = 'ab-notif-stack';
      stack.setAttribute('aria-live', 'polite');
      document.body.appendChild(stack);
    }
    while (stack.children.length >= 2) {
      stack.removeChild(stack.firstElementChild);
    }
    const card = document.createElement('div');
    card.className = 'ab-notif-banner';
    card.setAttribute('role', 'status');
    card.innerHTML =
      `<div class="ab-notif-ico">${ui().icon('bell', { size: 15 })}</div>` +
      `<div class="ab-notif-body">` +
      `<div class="ab-notif-title">${esc(title)}</div>` +
      (body ? `<div class="ab-notif-desc">${esc(body)}</div>` : '') +
      `</div>` +
      ui().iconButton({
        size: 'xs',
        icon: 'close',
        iconSize: 12,
        title: '关闭',
        ariaLabel: '关闭通知',
        className: 'ab-notif-close',
      });

    const removeCard = () => {
      if (card._timer) clearTimeout(card._timer);
      if (card.parentNode) card.parentNode.removeChild(card);
    };

    const closeBtn = card.querySelector('.ab-notif-close');
    if (closeBtn) {
      closeBtn.onclick = (e) => {
        e.stopPropagation();
        removeCard();
      };
    }
    card.onclick = () => {
      removeCard();
      if (o.agent && o.sessionId && app().jumpToSession) {
        if (document.getElementById('eventsModal')?.classList.contains('on')) {
          closeEventsModal();
        }
        window.BridgeInbox.jump(o.nodeId || 'local', o);
      }
    };
    card._timer = setTimeout(removeCard, 6000);
    stack.appendChild(card);
  }

  function isEventEnabledByPrefs(evType, prefs) {
    const scopes = new Set(prefs.scopes || []);
    for (let i = 0; i < SCOPE_CATEGORIES.length; i++) {
      const cat = SCOPE_CATEGORIES[i];
      if (scopes.has(cat.key) && cat.types.indexOf(evType) !== -1) return true;
    }
    return false;
  }

  function dispatchNotification(ev, opt) {
    const o = opt || {};
    const prefs = loadPrefs();
    if (!o.isTest && !prefs.enabled) return;
    if (!o.isTest && !isEventEnabledByPrefs(ev.type, prefs)) return;

    const d = ev.data || {};
    const label = EVENT_LABELS[ev.type] || ev.type || '新通知';
    const title = `Agent Bridge · ${label}`;
    const body = o.isTest ? '通知功能可用' : '打开 Agent Bridge 查看详情';
    const target = { nodeId: o.nodeId || 'local', type: ev.type, agent: d.agent || '', sessionId: d.sessionId || '',
      ts: ev.ts_ms || d.ts, durationMs: d.durationMs, interactionId: d.interactionId };

    const env = detectNotificationEnv();
    const tag = ev.id || `ab-${Date.now()}`;
    if (!o.isTest) {
      const clock = new Date().toTimeString().slice(0,5);
      const {quietFrom:start,quietTo:end} = prefs;
      if (start && end && (start <= end ? clock >= start && clock < end : clock >= start || clock < end)) return;
      const group = JSON.stringify([target.nodeId,target.agent,target.sessionId,ev.type]);
      const prev = recentNotifications.get(group);
      if (prev && (prev.id === tag || Date.now() - prev.at < prefs.merge * 1000)) return;
      recentNotifications.set(group,{id:tag,at:Date.now()});
      if (recentNotifications.size > 256) recentNotifications.delete(recentNotifications.keys().next().value);
    }

    // Channel 1: Native JS Bridge (e.g. WebToApp WebView container with bridge)
    if (env.nativeBridge && (document.hidden || o.isTest)) {
      try {
        env.nativeBridge.target[env.nativeBridge.method](title, body);
      } catch (e) {
        try {
          env.nativeBridge.target[env.nativeBridge.method](JSON.stringify({ title, body }));
        } catch (e2) {}
      }
    }

    // Channel 2: Browser / PWA Notification API (with ServiceWorker fallback for Android Chromium)
    if (env.mode === 'web_granted' && (document.hidden || o.isTest)) {
      let sent = false;
      try {
        const n = new Notification(title, { body, icon: '/static/icon.svg', tag });
        n.onclick = () => {
          window.focus();
          if (d.agent && d.sessionId && app().jumpToSession) {
            window.BridgeInbox.jump(target.nodeId, target);
          }
        };
        sent = true;
      } catch (e) {}
      if (!sent && navigator.serviceWorker && navigator.serviceWorker.ready) {
        navigator.serviceWorker.ready.then((reg) => {
          if (reg && reg.showNotification) {
            return reg.showNotification(title, {
              body,
              icon: '/static/icon.svg',
              tag,
              data: target,
            });
          }
        }).catch(() => {});
      }
    }

    // Channel 3: In-App Banner + Sound + Vibrate (always active in WebToApp/HTTP or foreground/test)
    if (o.isTest || o.forceInApp || !document.hidden) {
      showInAppBanner(title, body, target);
    }
    if (prefs.sound) playSoftChime();
    if (prefs.vibrate && env.canVibrate) {
      try { navigator.vibrate([70, 35, 70]); } catch (e) {}
    }
  }

  // ---------- SSE Stream Lifecycle ----------

  function shouldKeepEventStream() {
    const modal = document.getElementById('eventsModal');
    if (modal && modal.classList.contains('on') && activeSubTab === 'stream') return true;
    return !IS_EMBEDDED && loadPrefs().enabled;
  }

  function stopGlobalEventStream() {
    if (!evSource) return;
    try { evSource.close(); } catch (e) {}
    evSource = null;
  }

  function fmtTime(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function genSecret() {
    const arr = new Uint8Array(24);
    if (window.crypto && window.crypto.getRandomValues) crypto.getRandomValues(arr);
    else for (let i = 0; i < arr.length; i++) arr[i] = Math.floor(Math.random() * 256);
    return Array.from(arr, (b) => b.toString(16).padStart(2, '0')).join('');
  }

  function eventMatchesStreamFilter(ev, filter) {
    if (!ev) return false;
    if (filter === 'all') return true;
    return String(ev.type || '').startsWith(filter);
  }

  function renderEventCardHtml(e) {
    const d = e.data || {};
    const label = EVENT_LABELS[e.type] || e.type || '事件';
    const ago = ui().formatAgo ? ui().formatAgo(e.ts_ms) : '';
    const absTime = fmtTime(e.ts_ms);
    const seqStr = e.seq ? `#${e.seq}` : '';
    const timeText = [seqStr, ago || absTime].filter(Boolean).join(' · ');
    const jumpBtn = (d.agent && d.sessionId)
      ? ui().iconButton({
          size: 'xs',
          icon: 'external',
          iconSize: 13,
          title: '跳转到对应会话',
          ariaLabel: '跳转会话',
          className: 'ev-jump-btn',
          attrs: `data-agent="${esc(d.agent)}" data-sid="${esc(d.sessionId)}"`,
        })
      : '';
    const copyJsonBtn = ui().iconButton({
      size: 'xs',
      icon: 'copy',
      iconSize: 12,
      title: '复制事件 JSON',
      ariaLabel: '复制 JSON',
      className: 'ev-copy-json-btn',
    });
    const jsonText = JSON.stringify(e, null, 2);

    return (
      `<div class="ev-card ev-stream-card" data-evid="${esc(e.id || '')}">` +
      `<div class="ev-card-head">` +
      `<div class="ev-card-title"><strong>${esc(label)}</strong><span class="ev-type-pill">${esc(e.type)}</span></div>` +
      `<div class="ev-card-acts">${jumpBtn}<span style="font-size:11px;color:var(--ink-muted)" title="${esc(absTime)}">${esc(timeText)}</span></div>` +
      `</div>` +
      (e.subject ? `<div class="ev-stream-meta"><span class="ev-stream-subj">${esc(e.subject)}</span></div>` : '') +
      `<details class="ev-json-box"><summary>CloudEvents 负载详情</summary>` +
      `<div class="ev-json-head">${copyJsonBtn}</div>` +
      `<pre class="ev-json">${esc(jsonText)}</pre></details>` +
      `</div>`
    );
  }

  function wireStreamCardActions(containerEl) {
    if (!containerEl) return;
    containerEl.querySelectorAll('.ev-jump-btn').forEach((btn) => {
      btn.onclick = () => {
        const sid = btn.dataset.sid;
        const ag = btn.dataset.agent || 'agy';
        if (sid && app().jumpToSession) {
          closeEventsModal();
          app().jumpToSession('local', ag, sid);
        }
      };
    });
    containerEl.querySelectorAll('.ev-copy-json-btn').forEach((btn) => {
      btn.onclick = () => {
        const pre = btn.closest('.ev-json-box')?.querySelector('.ev-json');
        if (pre && app().copyPlainText) app().copyPlainText(pre.textContent || '', '已复制事件 JSON');
      };
    });
  }

  function prependLiveEventCard(ev) {
    if (!eventMatchesStreamFilter(ev, typeFilter)) return;
    const wrap = document.getElementById('evRowsWrap');
    if (!wrap) return;
    if (wrap.querySelector('.side-empty, .web-empty')) {
      wrap.innerHTML = '';
    }
    const tmp = document.createElement('div');
    tmp.innerHTML = renderEventCardHtml(ev);
    const node = tmp.firstElementChild;
    if (!node) return;
    wireStreamCardActions(node);
    wrap.insertBefore(node, wrap.firstElementChild);
    while (wrap.children.length > 120) {
      wrap.removeChild(wrap.lastElementChild);
    }
  }

  function startGlobalEventStream() {
    if (evSource) return;
    const url = '/api/events/stream' + (lastSeq > 0 ? `?last_event_id=${lastSeq}` : '');
    try {
      const es = new EventSource(url);
      evSource = es;
      es.onmessage = (msg) => {
        try {
          const ev = JSON.parse(msg.data || '{}');
          if (ev.seq && ev.seq > lastSeq) lastSeq = ev.seq;
          liveEvents.unshift(ev);
          if (liveEvents.length > 120) liveEvents.length = 120;
          dispatchNotification(ev);
          if (ev.type?.startsWith('session.interaction.') && app().getCurNode?.() === 'local') {
            window.BridgeInbox?.refresh();
          }
          const modal = document.getElementById('eventsModal');
          if (modal && modal.classList.contains('on') && activeSubTab === 'stream') {
            prependLiveEventCard(ev);
          }
        } catch (e) {}
      };
      es.onerror = () => {
        stopGlobalEventStream();
        if (shouldKeepEventStream()) {
          setTimeout(() => { if (!evSource && shouldKeepEventStream()) startGlobalEventStream(); }, 6000);
        }
      };
    } catch (e) {}
  }

  async function ensureInitialEvents() {
    try {
      const j = await fetch('/api/events?limit=60').then((r) => r.json());
      if (j && j.ok && Array.isArray(j.events)) {
        liveEvents = j.events;
        lastSeq = Number(j.latest_seq || 0);
      }
    } catch (e) {}
  }

  // ---------- Modal Tabs & Pages ----------

  function renderTabsHeader() {
    const bar = document.getElementById('evModalTabs');
    if (!bar) return;
    const advanced = activeSubTab !== 'notify';
    bar.innerHTML = [
      ['notify', '提醒'],
      ['history', '高级'],
    ].map(([id, lbl]) => (
      `<button type="button" class="ev-tab${advanced === (id === 'history') ? ' active' : ''}" data-evtab="${id}">${lbl}</button>`
    )).join('') + (advanced ? '<select class="ctl-select" id="evAdvanced" aria-label="高级通知选项">' +
      [['history','通知历史'],['webhooks','Webhook'],['stream','事件记录']].map(([id,label]) =>
        '<option value="' + id + '"' + (activeSubTab === id ? ' selected' : '') + '>' + label + '</option>').join('') + '</select>' : '');
    if (advanced) bar.querySelector('#evAdvanced').onchange = e => { activeSubTab = e.target.value; renderModalBody(); };
    bar.querySelectorAll('.ev-tab').forEach((b) => {
      b.onclick = () => {
        activeSubTab = b.dataset.evtab;
        renderModalBody();
      };
    });
  }

  function triggerTestNotification() {
    dispatchNotification({
      id: 'test_' + Date.now(),
      type: 'session.turn.completed',
      subject: '通知测试',
      data: { message: '实时通知通道已就绪，回合完成与交互提醒将按此样式呈现。' },
    }, { isTest: true });
    const env = detectNotificationEnv();
    app().toast && app().toast(
      env.mode === 'web_granted'
        ? '已发送系统通知与页面测试提醒'
        : '已发送应用内测试提醒'
    );
  }

  function renderNotifyTab() {
    const body = document.getElementById('evModalBody');
    if (!body) return;
    const prefs = loadPrefs();
    const env = detectNotificationEnv();

    let extraCta = '';
    if (env.mode === 'web_default') {
      extraCta = ui().button({ id: 'evReqPermBtn', label: '开启系统授权', variant: 'primary', size: 'sm' });
    } else if (env.mode === 'http_inapp' || env.mode === 'webview_inapp' || env.mode === 'web_denied') {
      extraCta = ui().button({ id: 'evGoWebhookBtn', label: '配置 Webhook', size: 'sm' });
    }

    const switchesHtml =
      ui().switchRow({
        id: 'evNotifEnable',
        title: '开启实时通知',
        desc: '在回合结束、需要审批或节点异常时实时提醒',
        checked: prefs.enabled,
      }) +
      ui().switchRow({
        id: 'evNotifSound',
        title: '提示音',
        desc: '收到关键事件时播放柔和提示音效',
        checked: prefs.sound,
      }) +
      (env.canVibrate
        ? ui().switchRow({
            id: 'evNotifVibrate',
            title: '震动反馈',
            desc: '移动端收到通知时触发短震动提示',
            checked: prefs.vibrate,
          })
        : '');

    const scopeSet = new Set(prefs.scopes || []);
    const scopesHtml = SCOPE_CATEGORIES.map((cat) => ui().checkbox({
      card: true,
      name: 'evNotifyScope',
      value: cat.key,
      label: cat.label,
      desc: cat.desc,
      checked: scopeSet.has(cat.key),
    })).join('');

    body.innerHTML =
      `<div class="ev-notif-banner ${esc(env.bannerTone)}">` +
      `<div class="ev-notif-banner-main">` +
      `<div class="ev-notif-banner-ico">${ui().icon('bell', { size: 15 })}</div>` +
      `<div class="ev-notif-banner-body">` +
      `<div class="ev-notif-banner-head">${ui().badge({ text: env.badge, variant: env.variant, pill: true })}</div>` +
      `<div class="ev-notif-banner-desc">${esc(env.desc)}</div>` +
      '<div class="ev-notif-banner-desc">网页关闭或被系统暂停后，重新打开可补看通知。持续推送可在高级选项配置独立的 Webhook。</div>' +
      `</div></div>` +
      `<div class="ev-notif-banner-acts">${extraCta}${ui().button({ id: 'evTestNotifBtn', label: '测试通知', variant: 'tonal', size: 'sm', icon: 'exec' })}</div>` +
      `</div>` +
      `<div class="ev-sec">` +
      `<div class="ev-sec-title">提醒方式</div>` +
      switchesHtml +
      '<div class="ix-preference"><span>本机免打扰</span>' +
      '<input id="evQuietFrom" type="time" aria-label="免打扰开始" value="' + prefs.quietFrom + '"> 至 ' +
      '<input id="evQuietTo" type="time" aria-label="免打扰结束" value="' + prefs.quietTo + '"></div>' +
      '<label class="ix-preference"><span>合并同会话同类提醒</span><select id="evMerge">' +
      [[0,'不合并'],[30,'30 秒'],[120,'2 分钟'],[300,'5 分钟']].map(([val,label]) =>
        '<option value="' + val + '"' + (val === prefs.merge ? ' selected' : '') + '>' + label + '</option>').join('') + '</select></label>' +
      `</div>` +
      `<div class="ev-sec">` +
      `<div class="ev-sec-title">通知事件范围</div>` +
      `<div class="ab-chk-grid" id="evNotifyScopes">${scopesHtml}</div>` +
      `</div>`;

    document.getElementById('evTestNotifBtn').onclick = triggerTestNotification;
    for (const [id,field] of [['evQuietFrom','quietFrom'],['evQuietTo','quietTo'],['evMerge','merge']]) {
      document.getElementById(id).onchange = e => savePrefs({...loadPrefs(),[field]:e.target.value});
    }

    const goWhBtn = document.getElementById('evGoWebhookBtn');
    if (goWhBtn) {
      goWhBtn.onclick = () => {
        activeSubTab = 'webhooks';
        renderModalBody();
      };
    }

    const reqBtn = document.getElementById('evReqPermBtn');
    if (reqBtn) {
      reqBtn.onclick = async () => {
        try {
          const p = await Notification.requestPermission();
          if (p === 'granted') {
            const cur = loadPrefs();
            cur.enabled = true;
            savePrefs(cur);
            if (shouldKeepEventStream()) startGlobalEventStream();
            app().toast && app().toast('已开启系统通知');
          } else {
            app().toast && app().toast('未获浏览器系统授权，已保留应用内提醒');
          }
        } catch (e) {}
        if (activeSubTab === 'notify') renderNotifyTab();
      };
    }

    document.getElementById('evNotifEnable').onchange = async (ev) => {
      const wantOn = !!ev.target.checked;
      const cur = loadPrefs();
      cur.enabled = wantOn;
      savePrefs(cur);
      const curEnv = detectNotificationEnv();
      if (wantOn && curEnv.mode === 'web_default') {
        try { await Notification.requestPermission(); } catch (e) {}
      }
      if (shouldKeepEventStream()) startGlobalEventStream();
      else stopGlobalEventStream();
      app().toast && app().toast(wantOn ? '已开启实时通知' : '已关闭实时通知');
      if (activeSubTab === 'notify') renderNotifyTab();
    };

    document.getElementById('evNotifSound').onchange = (ev) => {
      const cur = loadPrefs();
      cur.sound = !!ev.target.checked;
      savePrefs(cur);
    };

    const vibEl = document.getElementById('evNotifVibrate');
    if (vibEl) {
      vibEl.onchange = (ev) => {
        const cur = loadPrefs();
        cur.vibrate = !!ev.target.checked;
        savePrefs(cur);
      };
    }

    document.querySelectorAll('#evNotifyScopes input[type="checkbox"]').forEach((inp) => {
      inp.onchange = () => {
        const selected = Array.from(document.querySelectorAll('#evNotifyScopes input:checked')).map((el) => el.value);
        const cur = loadPrefs();
        cur.scopes = selected;
        savePrefs(cur);
      };
    });
  }

  function renderStreamTab() {
    if (activeSubTab !== 'stream') return;
    const body = document.getElementById('evModalBody');
    if (!body) return;
    const filtered = liveEvents.filter((e) => eventMatchesStreamFilter(e, typeFilter));

    body.innerHTML =
      `<div class="ev-toolbar">` +
      `<select id="evTypeFilter" class="ctl-select" aria-label="筛选事件类型">` +
      `<option value="all"${typeFilter === 'all' ? ' selected' : ''}>全部事件</option>` +
      `<option value="session.turn."${typeFilter === 'session.turn.' ? ' selected' : ''}>回合生命周期</option>` +
      `<option value="session.interaction."${typeFilter === 'session.interaction.' ? ' selected' : ''}>交互与 Plan</option>` +
      `<option value="node."${typeFilter === 'node.' ? ' selected' : ''}>节点状态</option>` +
      `<option value="bridge."${typeFilter === 'bridge.' ? ' selected' : ''}>服务与更新</option>` +
      `</select>` +
      `<div class="ev-toolbar-acts">` +
      ui().iconButton({ id: 'evRefreshBtn', icon: 'refresh', iconSize: 15, title: '拉取最新事件', ariaLabel: '刷新事件' }) +
      `</div></div>` +
      `<div id="evRowsWrap">${filtered.map(renderEventCardHtml).join('') || ui().emptyState({ icon: 'pulse', title: '暂无历史事件', subtitle: '会话运行、交互审批或节点状态变更时会实时记录于此', compact: false })}</div>`;

    document.getElementById('evTypeFilter').onchange = (ev) => {
      typeFilter = ev.target.value;
      renderStreamTab();
    };
    document.getElementById('evRefreshBtn').onclick = () => ensureInitialEvents().then(renderStreamTab);
    wireStreamCardActions(document.getElementById('evRowsWrap'));
  }

  async function renderWebhooksTab() {
    const body = document.getElementById('evModalBody');
    if (!body) return;
    if (!cachedHooks.length) {
      body.innerHTML = ui().skeletonList(['68%', '54%']);
    }
    let data;
    try {
      data = await fetch('/api/webhooks').then((r) => r.json());
      if (activeSubTab !== 'webhooks') return;
    } catch (e) {
      if (activeSubTab !== 'webhooks') return;
      body.innerHTML = ui().emptyState({ icon: 'warn', title: '读取 Webhook 列表失败', compact: false });
      return;
    }
    const hooks = data.webhooks || [];
    cachedHooks = hooks;
    const modes = data.payload_modes || ['cloudevents', 'feishu', 'slack', 'bark', 'ntfy'];
    const editingHook = editingHookId ? hooks.find((h) => h.id === editingHookId) : null;
    if (editingHookId && !editingHook) editingHookId = '';

    const activePatterns = new Set((editingHook && editingHook.events) || ['*']);
    const formOpen = Boolean(editingHook || !hooks.length);
    const formTitle = editingHook ? `编辑 Webhook · ${editingHook.name || editingHook.id}` : '添加 HTTP Webhook';

    const presetsHtml = PRESET_FILTERS.map(([val, lbl, desc]) => ui().checkbox({
      card: true,
      name: 'whPreset',
      value: val,
      label: lbl,
      desc,
      checked: activePatterns.has(val),
    })).join('');

    const secPlaceholder = editingHook && editingHook.has_secret
      ? `已设置 (${editingHook.secret_preview || 'HMAC'}) · 留空保持不变`
      : '留空表示不签名（请求头 X-AgentBridge-Signature-256）';

    const hooksHtml = hooks.map((h) => {
      const st = h.stats || {};
      const lastAgo = st.last_ts_ms ? (ui().formatAgo ? ui().formatAgo(st.last_ts_ms) : fmtTime(st.last_ts_ms)) : '';
      const lastStatusStr = st.last_status != null
        ? `最近 HTTP ${st.last_status}${lastAgo ? ' (' + lastAgo + ')' : ''}`
        : '尚无投递记录';
      const deliveries = Array.isArray(h.recent_deliveries) ? h.recent_deliveries.slice(0, 5) : [];
      const dlvHtml = deliveries.length
        ? `<details class="ev-wh-dlv"><summary>最近 ${deliveries.length} 条投递记录</summary><div class="ev-wh-dlv-list">` +
          deliveries.map((dlv) => {
            const stText = dlv.ok ? `HTTP ${dlv.status}` : (dlv.error || `HTTP ${dlv.status || 'ERR'}`);
            return `<div class="ev-wh-dlv-row"><span>${esc(dlv.eventType || '')}</span><span>${esc(stText)} · ${dlv.latencyMs || 0}ms</span></div>`;
          }).join('') +
          `</div></details>`
        : '';

      return (
        `<div class="ev-card ev-wh-card" data-whid="${esc(h.id)}">` +
        `<div class="ev-card-head">` +
        `<div class="ev-card-title"><strong>${esc(h.name)}</strong>${ui().badge({ text: h.payload_mode || 'cloudevents' })}${h.has_secret ? ui().badge({ text: 'HMAC' }) : ''}</div>` +
        `<div class="ev-card-acts">` +
        ui().iconButton({ size: 'sm', icon: 'exec', iconSize: 14, title: '发送测试事件', ariaLabel: '测试回调', attrs: `data-test="${esc(h.id)}"` }) +
        ui().iconButton({ size: 'sm', icon: 'edit', iconSize: 14, title: '编辑配置', ariaLabel: '编辑回调', attrs: `data-edit="${esc(h.id)}"` }) +
        `<label class="upd-toggle sm" title="${h.enabled ? '停用回调' : '启用回调'}"><input type="checkbox" data-toggle="${esc(h.id)}"${h.enabled ? ' checked' : ''} aria-label="${h.enabled ? '停用回调' : '启用回调'}"><span class="upd-slider"></span></label>` +
        ui().iconButton({ size: 'sm', variant: 'danger', icon: 'trash', iconSize: 14, title: '删除回调', ariaLabel: '删除回调', attrs: `data-del="${esc(h.id)}"` }) +
        `</div></div>` +
        `<div class="ev-wh-url">${esc(h.url)}</div>` +
        `<div class="ev-wh-meta">` +
        `<span>事件: ${esc((h.events || ['*']).join(', '))}</span>` +
        `<span>成功 ${st.ok_count || 0} / 失败 ${st.fail_count || 0}</span>` +
        `<span>${esc(lastStatusStr)}${st.last_error ? ' · ' + esc(st.last_error) : ''}</span>` +
        `</div>` +
        dlvHtml +
        `</div>`
      );
    }).join('');

    body.innerHTML =
      `<details id="whCreateBox" class="ev-wh-form"${formOpen ? ' open' : ''}>` +
      `<summary>${esc(formTitle)}</summary>` +
      `<div class="ev-wh-form-body">` +
      `<div class="ab-field"><label for="whName">名称</label><input id="whName" value="${esc(editingHook ? editingHook.name : '')}" placeholder="例如：飞书值守群 / Bark 手机推送"></div>` +
      `<div class="ab-field"><label for="whUrl">回调地址 (HTTP / HTTPS)</label><input id="whUrl" type="url" value="${esc(editingHook ? editingHook.url : '')}" placeholder="https://example.com/hook"></div>` +
      `<div class="ab-field"><label for="whMode">负载格式</label><select id="whMode">${modes.map((m) => `<option value="${esc(m)}"${editingHook && editingHook.payload_mode === m ? ' selected' : ''}>${esc(PAYLOAD_MODE_LABELS[m] || m)}</option>`).join('')}</select></div>` +
      `<div class="ab-field"><label>订阅事件过滤</label><div id="whPresets" class="ab-chk-grid">${presetsHtml}</div></div>` +
      `<div class="ab-field"><label for="whSecret">HMAC-SHA256 签名密钥（可选）</label><div class="ev-wh-sec-row"><input id="whSecret" placeholder="${esc(secPlaceholder)}">${ui().iconButton({ id: 'whGenSec', size: 'sm', icon: 'shuffle', iconSize: 14, title: '随机生成密钥', ariaLabel: '随机生成密钥' })}</div></div>` +
      `<div class="ev-wh-form-acts">` +
      (editingHook ? ui().button({ id: 'whCancelEditBtn', label: '取消' }) : '') +
      ui().button({ id: 'whCreateBtn', label: editingHook ? '保存修改' : '保存', variant: 'primary' }) +
      `</div></div></details>` +
      `<div id="whListWrap">${hooksHtml || ui().emptyState({ icon: 'bell', title: '尚未配置 Webhook', subtitle: '支持飞书、Slack、Bark、ntfy 及标准 CloudEvents 回调（协议详见 docs/WEBHOOK_PROTOCOL.md）', compact: false })}</div>`;

    // Enforce smart mutual toggle between '*' (all) and specific event patterns
    const presetInputs = Array.from(document.querySelectorAll('#whPresets input[type="checkbox"]'));
    presetInputs.forEach((inp) => {
      inp.onchange = () => {
        if (inp.value === '*' && inp.checked) {
          presetInputs.forEach((other) => {
            if (other !== inp && other.checked) {
              other.checked = false;
              other.closest('.ab-chk-card')?.classList.remove('is-checked');
            }
          });
        } else if (inp.value !== '*' && inp.checked) {
          const allBox = presetInputs.find((x) => x.value === '*');
          if (allBox && allBox.checked) {
            allBox.checked = false;
            allBox.closest('.ab-chk-card')?.classList.remove('is-checked');
          }
        }
      };
    });

    document.getElementById('whGenSec').onclick = () => {
      document.getElementById('whSecret').value = genSecret();
    };

    const cancelEditBtn = document.getElementById('whCancelEditBtn');
    if (cancelEditBtn) {
      cancelEditBtn.onclick = () => {
        editingHookId = '';
        renderWebhooksTab();
      };
    }

    document.getElementById('whCreateBtn').onclick = async () => {
      const checked = presetInputs.filter((el) => el.checked).map((el) => el.value);
      const urlVal = document.getElementById('whUrl').value.trim();
      if (!urlVal) {
        app().toast && app().toast('请输入回调 URL');
        return;
      }
      const secVal = document.getElementById('whSecret').value.trim();
      const bodyPayload = {
        name: document.getElementById('whName').value.trim(),
        url: urlVal,
        payload_mode: document.getElementById('whMode').value,
        events: checked.length ? checked : ['*'],
      };
      if (editingHook) {
        bodyPayload.id = editingHook.id;
        if (secVal) bodyPayload.secret = secVal;
      } else {
        bodyPayload.secret = secVal;
        bodyPayload.enabled = true;
      }
      const btn = document.getElementById('whCreateBtn');
      btn.disabled = true;
      try {
        const endpoint = editingHook ? '/api/webhooks/update' : '/api/webhooks';
        const j = await fetch(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(bodyPayload),
        }).then((r) => r.json());
        if (j && j.ok) {
          app().toast && app().toast(editingHook ? 'Webhook 配置已更新' : '已添加 Webhook');
          editingHookId = '';
          renderWebhooksTab();
        } else {
          app().toast && app().toast((j && j.error) || '保存失败');
        }
      } catch (e) {
        app().toast && app().toast('网络异常');
      } finally {
        btn.disabled = false;
      }
    };

    body.querySelectorAll('button[data-test]').forEach((b) => {
      b.onclick = async () => {
        const origHtml = b.innerHTML;
        b.disabled = true;
        b.innerHTML = ui().icon('spin', { size: 14, strokeWidth: 2 });
        b.classList.add('spinning');
        try {
          const j = await fetch('/api/webhooks/test', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: b.dataset.test }),
          }).then((r) => r.json());
          const dlv = j && j.delivery;
          app().toast && app().toast(
            j && j.ok ? `回调成功: HTTP ${dlv && dlv.status} (${dlv && dlv.latencyMs}ms)`
              : `回调失败: ${(dlv && dlv.error) || (j && j.error) || 'HTTP 异常'}`
          );
          renderWebhooksTab();
        } catch (e) {
          app().toast && app().toast('测试请求异常');
        } finally {
          if (b.isConnected) {
            b.disabled = false;
            b.classList.remove('spinning');
            b.innerHTML = origHtml;
          }
        }
      };
    });

    body.querySelectorAll('button[data-edit]').forEach((b) => {
      b.onclick = () => {
        editingHookId = b.dataset.edit || '';
        renderWebhooksTab();
      };
    });

    body.querySelectorAll('input[data-toggle]').forEach((chk) => {
      chk.onchange = async () => {
        const wid = chk.dataset.toggle;
        const enabled = !!chk.checked;
        chk.disabled = true;
        try {
          await fetch('/api/webhooks/update', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ id: wid, enabled }),
          });
          app().toast && app().toast(enabled ? '已启用回调' : '已停用回调');
          renderWebhooksTab();
        } catch (e) {
          chk.disabled = false;
          chk.checked = !enabled;
          app().toast && app().toast('切换状态失败');
        }
      };
    });

    body.querySelectorAll('button[data-del]').forEach((b) => {
      b.onclick = async () => {
        b.disabled = true;
        await fetch('/api/webhooks/delete', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: b.dataset.del }),
        });
        if (editingHookId === b.dataset.del) editingHookId = '';
        app().toast && app().toast('已删除');
        renderWebhooksTab();
      };
    });
  }

  function renderModalBody() {
    renderTabsHeader();
    if (shouldKeepEventStream()) startGlobalEventStream();
    else stopGlobalEventStream();
    if (activeSubTab === 'notify') {
      renderNotifyTab();
    } else if (activeSubTab === 'history') {
      document.getElementById('evModalBody').innerHTML = '<section id="ixHistory" aria-label="通知历史"></section>';
      window.BridgeInbox?.mountHistory();
    } else if (activeSubTab === 'webhooks') {
      renderWebhooksTab();
    } else {
      ensureInitialEvents().then(renderStreamTab);
    }
  }

  window.openEventsModal = function (tabName) {
    if (['notify','history','webhooks','stream'].includes(tabName)) {
      activeSubTab = tabName;
    } else if (tabName === 'docs') {
      activeSubTab = 'webhooks';
    }
    const modal = document.getElementById('eventsModal');
    if (!modal) return;
    window.openModal('eventsModal');
    renderModalBody();
  };

  window.closeEventsModal = function () {
    window.closeModal('eventsModal');
    if (!shouldKeepEventStream()) stopGlobalEventStream();
  };

  window.BridgeWebhooks = {
    init() {
      if (shouldKeepEventStream()) startGlobalEventStream();
    },
    open: window.openEventsModal,
    close: window.closeEventsModal,
    notifyRemote: (nodeId, item) => dispatchNotification({ id: item.id, type: item.type, data: item }, { nodeId }),
    accepts: (type) => isEventEnabledByPrefs(type, loadPrefs()),
    triggerTestNotification,
    _detectNotificationEnvForTest: detectNotificationEnv,
  };
})();
