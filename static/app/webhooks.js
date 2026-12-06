(function () {
  'use strict';

  const NOTIFY_KEY = 'ab_desktop_notify_v3';
  const ICO_SPIN = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';
  let evSource = null;
  let lastSeq = 0;
  let liveEvents = [];
  let activeSubTab = 'stream'; // 'stream' | 'webhooks' | 'docs'
  let typeFilter = 'all';

  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }

  function fmtTime(ts) {
    if (!ts) return '';
    const d = new Date(ts);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function genSecret() {
    const arr = new Uint8Array(24);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(arr);
    else for (let i = 0; i < arr.length; i++) arr[i] = Math.floor(Math.random() * 256);
    return Array.from(arr, (b) => b.toString(16).padStart(2, '0')).join('');
  }

  function notifyDesktopIfNeeded(ev) {
    if (localStorage.getItem(NOTIFY_KEY) !== '1' || !document.hidden) return;
    if (!('Notification' in window) || Notification.permission !== 'granted') return;
    const interesting = new Set([
      'session.turn.completed',
      'session.turn.failed',
      'session.turn.interrupted',
      'session.interaction.question',
      'session.interaction.plan_ready',
      'node.quality.changed',
    ]);
    if (!interesting.has(ev.type)) return;
    const d = ev.data || {};
    const title = `Agent Bridge · ${ev.type}`;
    const body = `${ev.subject || ''} ${d.reason || d.error || d.question || ''}`.trim();
    const n = new Notification(title, { body });
    n.onclick = () => {
      window.focus();
      if (d.agent && d.sessionId && app().jumpToSession) {
        app().jumpToSession('local', d.agent, d.sessionId);
      }
    };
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
          notifyDesktopIfNeeded(ev);
          const modal = document.getElementById('eventsModal');
          if (modal && modal.classList.contains('on') && activeSubTab === 'stream') {
            renderStreamTab();
          }
        } catch (e) {}
      };
      es.onerror = () => {
        try { es.close(); } catch (e) {}
        evSource = null;
        setTimeout(() => { if (!evSource) startGlobalEventStream(); }, 6000);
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

  function renderTabsHeader() {
    const bar = document.getElementById('evModalTabs');
    if (!bar) return;
    bar.innerHTML = [
      ['stream', '事件流'],
      ['webhooks', 'Webhook'],
      ['docs', '协议'],
    ].map(([id, lbl]) => (
      `<button type="button" class="ev-tab${activeSubTab === id ? ' active' : ''}" data-evtab="${id}">${lbl}</button>`
    )).join('');
    bar.querySelectorAll('.ev-tab').forEach((b) => {
      b.onclick = () => {
        activeSubTab = b.dataset.evtab;
        renderModalBody();
      };
    });
  }

  function renderStreamTab() {
    const body = document.getElementById('evModalBody');
    if (!body) return;
    const notifyOn = localStorage.getItem(NOTIFY_KEY) === '1' && ('Notification' in window) && Notification.permission === 'granted';
    const filtered = typeFilter === 'all'
      ? liveEvents
      : liveEvents.filter((e) => (e.type || '').startsWith(typeFilter));

    body.innerHTML =
      `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:nowrap;margin-bottom:12px">` +
      `<select id="evTypeFilter" class="ctl-select" style="flex:1;min-width:0;max-width:240px">` +
      `<option value="all"${typeFilter === 'all' ? ' selected' : ''}>全部事件</option>` +
      `<option value="session.turn."${typeFilter === 'session.turn.' ? ' selected' : ''}>回合生命周期</option>` +
      `<option value="session.interaction."${typeFilter === 'session.interaction.' ? ' selected' : ''}>交互确认</option>` +
      `<option value="node."${typeFilter === 'node.' ? ' selected' : ''}>节点状态</option>` +
      `</select>` +
      `<div style="display:flex;gap:4px;align-items:center">` +
      `<button type="button" class="icon-btn${notifyOn ? ' active' : ''}" id="evDeskNotifBtn" title="${notifyOn ? '桌面通知已开启（点击关闭）' : '开启桌面通知'}" aria-label="桌面通知"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg></button>` +
      `<button type="button" class="icon-btn" id="evRefreshBtn" title="拉取最新事件" aria-label="刷新事件"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg></button>` +
      `</div></div>` +
      `<div id="evRowsWrap">${filtered.map((e, idx) => {
        const d = e.data || {};
        const jumpBtn = (d.agent && d.sessionId)
          ? `<button type="button" class="msg-tool-btn" title="跳转会话" aria-label="跳转会话" data-jump="${idx}"><svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg></button>` : '';
        return `<div class="ev-card">` +
          `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">` +
          `<div><span class="ev-type-pill">${esc(e.type)}</span> <span style="font-size:12px;color:var(--ink-secondary);margin-left:4px">${esc(e.subject || '')}</span></div>` +
          `<div style="display:flex;align-items:center;gap:6px">${jumpBtn}<span style="font-size:11px;color:var(--ink-muted)">#${e.seq || ''} · ${fmtTime(e.ts_ms)}</span></div>` +
          `</div>` +
          `<details style="margin-top:6px"><summary style="cursor:pointer;font-size:12px;color:var(--ink-muted)">查看标准 CloudEvents JSON</summary>` +
          `<pre class="ev-json">${esc(JSON.stringify(e, null, 2))}</pre></details>` +
          `</div>`;
      }).join('') || '<div class="side-empty">暂无历史事件</div>'}</div>`;

    document.getElementById('evTypeFilter').onchange = (ev) => {
      typeFilter = ev.target.value;
      renderStreamTab();
    };
    document.getElementById('evRefreshBtn').onclick = () => ensureInitialEvents().then(renderStreamTab);
    document.getElementById('evDeskNotifBtn').onclick = async () => {
      if (!('Notification' in window)) { app().toast && app().toast('当前浏览器不支持 Notification'); return; }
      const next = localStorage.getItem(NOTIFY_KEY) === '1' ? '0' : '1';
      if (next === '1' && Notification.permission !== 'granted') {
        const p = await Notification.requestPermission();
        if (p !== 'granted') { app().toast && app().toast('未获得系统通知授权'); return; }
      }
      localStorage.setItem(NOTIFY_KEY, next);
      renderStreamTab();
    };
    body.querySelectorAll('button[data-jump]').forEach((btn) => {
      btn.onclick = () => {
        const e = filtered[Number(btn.dataset.jump)];
        if (e && e.data && e.data.sessionId && app().jumpToSession) {
          closeEventsModal();
          app().jumpToSession('local', e.data.agent || 'agy', e.data.sessionId);
        }
      };
    });
  }

  async function renderWebhooksTab() {
    const body = document.getElementById('evModalBody');
    if (!body) return;
    body.innerHTML = '<div class="side-empty">加载 Webhook 订阅列表中…</div>';
    let data;
    try {
      data = await fetch('/api/webhooks').then((r) => r.json());
    } catch (e) {
      body.innerHTML = '<div class="side-empty">读取 Webhook 列表失败</div>';
      return;
    }
    const hooks = data.webhooks || [];
    const modes = data.payload_modes || ['cloudevents', 'feishu', 'slack', 'bark', 'ntfy'];
    const presets = [
      ['*', '全部标准事件 (*)'],
      ['session.turn.*', '回合结束 / 失败 / 中断'],
      ['session.interaction.*', '提问卡 / Plan 待确认'],
      ['node.quality.changed', '远端节点断连 / 恢复'],
    ];

    body.innerHTML =
      `<details id="whCreateBox" style="margin-bottom:14px;padding:12px 14px;border-radius:16px;background:var(--bg-surface-2);border:1px solid var(--line)" ${hooks.length ? '' : 'open'}>` +
      `<summary style="cursor:pointer;font-weight:700;font-size:13.5px">注册 HTTP Webhook</summary>` +
      `<div style="margin-top:12px">` +
      `<div class="ab-field"><label>名称</label><input id="whName" placeholder="例如：企业机器人 / 自研调度服务"></div>` +
      `<div class="ab-field"><label>回调 URL (HTTP / HTTPS)</label><input id="whUrl" placeholder="https://example.com/hook"></div>` +
      `<div class="ab-field"><label>负载协议格式</label><select id="whMode">${modes.map((m) => `<option value="${esc(m)}">${esc(m === 'cloudevents' ? 'cloudevents (CloudEvents 1.0 标准 JSON · 推荐)' : m)}</option>`).join('')}</select></div>` +
      `<div class="ab-field"><label>订阅事件过滤</label><div id="whPresets" style="display:flex;flex-wrap:wrap;gap:8px;font-size:12.5px">${presets.map(([val, lbl], i) => `<label style="display:inline-flex;align-items:center;gap:4px"><input type="checkbox" value="${esc(val)}" ${i === 0 ? 'checked' : ''}>${esc(lbl)}</label>`).join('')}</div></div>` +
      `<div class="ab-field"><label>HMAC-SHA256 签名密钥（可选，请求头 X-AgentBridge-Signature-256）</label><div style="display:flex;gap:6px;align-items:center"><input id="whSecret" style="flex:1;font-family:var(--font-mono)" placeholder="留空表示不签名"><button type="button" class="icon-btn" id="whGenSec" title="随机生成密钥" aria-label="随机生成密钥"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 3 21 3 21 8"/><line x1="4" y1="20" x2="21" y2="3"/><polyline points="21 16 21 21 16 21"/><line x1="15" y1="15" x2="21" y2="21"/></svg></button></div></div>` +
      `<button type="button" class="ab-btn-primary" id="whCreateBtn">保存</button>` +
      `</div></details>` +
      `<div id="whListWrap">${hooks.map((h) => {
        const st = h.stats || {};
        const lastOk = st.last_status != null ? `最近状态 HTTP ${st.last_status}` : '尚无投递记录';
        return `<div class="ev-card" data-whid="${esc(h.id)}">` +
          `<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">` +
          `<div><b>${esc(h.name)}</b> <span class="tag">${esc(h.payload_mode || 'cloudevents')}</span> ${h.enabled ? '<span class="tag run">启用中</span>' : '<span class="tag kill">已停用</span>'}</div>` +
          `<div style="display:flex;gap:4px;align-items:center">` +
          `<button type="button" class="icon-btn" title="发送测试事件" aria-label="测试回调" data-test="${esc(h.id)}"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg></button>` +
          `<button type="button" class="icon-btn" title="${h.enabled ? '停用回调' : '启用回调'}" aria-label="${h.enabled ? '停用' : '启用'}" data-toggle="${esc(h.id)}" data-next="${h.enabled ? '0' : '1'}">${h.enabled ? '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>' : '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"/></svg>'}</button>` +
          `<button type="button" class="icon-btn" style="color:var(--danger)" title="删除回调" aria-label="删除回调" data-del="${esc(h.id)}"><svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg></button>` +
          `</div></div>` +
          `<div style="font-family:var(--font-mono);font-size:12px;color:var(--ink-secondary);margin-top:5px;word-break:break-all">${esc(h.url)}</div>` +
          `<div style="font-size:11.5px;color:var(--ink-muted);margin-top:5px">事件: ${esc((h.events || ['*']).join(', '))} · 成功 ${st.ok_count || 0} / 失败 ${st.fail_count || 0} · ${esc(lastOk)}${st.last_error ? ' · ' + esc(st.last_error) : ''}</div>` +
          `</div>`;
      }).join('') || '<div class="side-empty">尚未注册任何 Webhook。任何外部服务都可以通过上方表单或 POST /api/webhooks 订阅事件。</div>'}</div>`;

    document.getElementById('whGenSec').onclick = () => {
      document.getElementById('whSecret').value = genSecret();
    };
    document.getElementById('whCreateBtn').onclick = async () => {
      const checked = Array.from(document.querySelectorAll('#whPresets input:checked')).map((el) => el.value);
      const bodyPayload = {
        name: document.getElementById('whName').value.trim(),
        url: document.getElementById('whUrl').value.trim(),
        payload_mode: document.getElementById('whMode').value,
        events: checked.length ? checked : ['*'],
        secret: document.getElementById('whSecret').value.trim(),
        enabled: true,
      };
      const btn = document.getElementById('whCreateBtn');
      btn.disabled = true;
      try {
        const j = await fetch('/api/webhooks', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(bodyPayload),
        }).then((r) => r.json());
        if (j && j.ok) {
          app().toast && app().toast('已注册 Webhook');
          renderWebhooksTab();
        } else {
          app().toast && app().toast((j && j.error) || '创建失败');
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
        b.innerHTML = ICO_SPIN;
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

    body.querySelectorAll('button[data-toggle]').forEach((b) => {
      b.onclick = async () => {
        await fetch('/api/webhooks/update', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: b.dataset.toggle, enabled: b.dataset.next === '1' }),
        });
        renderWebhooksTab();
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
        app().toast && app().toast('已删除');
        renderWebhooksTab();
      };
    });
  }

  function renderDocsTab() {
    const body = document.getElementById('evModalBody');
    if (!body) return;
    const origin = location.origin || 'http://127.0.0.1:8765';
    body.innerHTML =
      `<div style="font-size:13.5px;line-height:1.6;display:flex;flex-direction:column;gap:12px">` +
      `<div>Agent Bridge 遵循 <b>CloudEvents 1.0</b> 标准发布客观生命周期事件，不内置任何主观阈值判定；任何第三方系统均可通过 HTTP Webhook、SSE 推送或 Cursor 拉取接入。</div>` +
      `<div><b>1. 标准请求注册 HTTP Webhook</b><pre class="ev-json">curl -X POST ${esc(origin)}/api/webhooks \\
  -H "Content-Type: application/json" \\
  -d '{"name":"My Service","url":"http://127.0.0.1:9000/hook","events":["*"],"secret":"my-secret"}'</pre></div>` +
      `<div><b>2. 订阅实时 SSE 事件流（支持 Last-Event-ID 断点续传）</b><pre class="ev-json">curl -N "${esc(origin)}/api/events/stream?types=session.*,node.*"</pre></div>` +
      `<div><b>3. Cursor 增量拉取历史事件</b><pre class="ev-json">GET ${esc(origin)}/api/events?after_seq=0&amp;limit=50</pre></div>` +
      `<div><b>4. HMAC-SHA256 签名验签（Python）</b><pre class="ev-json">ts = headers["X-AgentBridge-Timestamp"]
expected = "sha256=" + hmac.new(secret.encode(), (ts + ".").encode() + raw_body, hashlib.sha256).hexdigest()
assert hmac.compare_digest(expected, headers["X-AgentBridge-Signature-256"])</pre></div>` +
      `</div>`;
  }

  function renderModalBody() {
    renderTabsHeader();
    if (activeSubTab === 'stream') {
      ensureInitialEvents().then(renderStreamTab);
    } else if (activeSubTab === 'webhooks') {
      renderWebhooksTab();
    } else {
      renderDocsTab();
    }
  }

  window.openEventsModal = function (tabName) {
    if (tabName) activeSubTab = tabName;
    const modal = document.getElementById('eventsModal');
    if (!modal) return;
    const wasOn = modal.classList.contains('on');
    modal.classList.add('on');
    if (!wasOn && app().pushModalState) app().pushModalState('events');
    renderModalBody();
  };

  window.closeEventsModal = function (fromHistory) {
    if (!fromHistory && history.state && history.state.abNav && history.state.modal === 'events' && history.state.depth > 0) {
      history.back();
      return;
    }
    const modal = document.getElementById('eventsModal');
    if (modal) modal.classList.remove('on');
  };

  window.BridgeWebhooks = {
    init() {
      startGlobalEventStream();
    },
    open: window.openEventsModal,
    close: window.closeEventsModal,
  };
})();
