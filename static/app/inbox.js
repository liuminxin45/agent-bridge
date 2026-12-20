(function () {
  'use strict';

  const app = () => window.BridgeApp;
  const ui = window.ABUI;
  const agents = { codex: 'Codex', agy: 'Antigravity', workbuddy: 'WorkBuddy' };
  const labels = {
    'session.turn.completed': '任务已完成',
    'session.turn.interrupted': '任务已中断',
    'session.turn.failed': '任务失败',
    'session.interaction.question': 'Agent 发起提问',
    'session.interaction.plan_ready': '已提交计划',
    'session.interaction.permission': '发起执行授权',
  };
  const esc = s => app().esc(String(s ?? ''));
  const node = () => app().getCurNode();
  const tab = () => app().getCurTab();
  const sid = () => app().getCurId();
  const nodeName = () => app().getNodeList()?.find(n => n.id === node())?.name || (node() === 'local' ? '本机' : node());
  const title = x => app().getSessionTitle(x.agent, x.sessionId) || agents[x.agent] || '会话';
  const failures = () => (window.BridgeUploads?.failures?.() || []).filter(item => item.nodeId === node());
  const count = () => (snapshotNode === node() ? pending.length : 0) + failures().length;
  const kind = x => ({ command: '请求执行命令', files: '请求修改文件', permissions: '请求本轮权限' }[x.review?.operation]
    || (x.kind === 'permission' ? '等待授权' : x.kind === 'plan_review' ? '计划待审核' : '等待回复'));
  const button = (label, action, variant = 'tonal') => ui.button({ label, variant, attrs: 'data-inbox="' + action + '"' });
  const icon = (name, label, action) => ui.iconButton({ icon: name, title: label, attrs: 'data-inbox="' + action + '"' });
  let dialog, prompt, pending = [], notifications = [], policy = null, snapshotNode = '', lastRefresh = 0;
  let epoch = 0, lastCount = '', signature = '', tabName = 'pending', stale = false, loading = false;
  const seenEvents = new Map();

  function listPrompt() {
    return '<button type="button" class="ix-prompt ix-list-prompt" onclick="BridgeInbox.open()"' +
      (count() ? '' : ' hidden') + '>' + ui.icon('inboxGroup', {size: 17}) +
      '<span>有任务等你处理</span>' + ui.icon('chevRight') + '</button>';
  }

  function syncCurrent() {
    if (!prompt) return;
    const current = snapshotNode === node() ? pending.find(x => x.agent === tab() && x.sessionId === sid()) : null;
    prompt.hidden = !current;
    if (current) {
      const desc = kind(current) + ' · ' + (stale ? '重新核对' : '查看请求');
      if (prompt.querySelector('span').textContent !== desc) prompt.querySelector('span').textContent = desc;
    }
    const num = count();
    const key = node() + '/' + num;
    if (key !== lastCount) {
      lastCount = key;
      document.querySelectorAll('.ix-list-prompt').forEach(el => el.hidden = !num);
      window.dispatchEvent(new CustomEvent('ab:inbox', {detail: {count: num}}));
    }
  }

  function reviewHtml(x, index) {
    const review = x.review;
    const label = agents[x.agent] || 'Agent';
    const summary = '<strong>' + esc(kind(x)) + '</strong><small>' + esc(label) + ' · ' + esc(title(x)) + '</small>';
    if (!review) return row('help', summary, 'pending', index);
    const lines = [
      ['项目目录', review.cwd], ['说明', review.reason], ['命令', review.command],
      ['环境', review.environmentId], ['网络访问', review.networkApprovalContext],
      ['附加权限', review.additionalPermissions], ['权限', review.permissions],
      ['访问目录', review.grantRoot], ['文件变更', review.changes || review.fileChanges],
    ].filter(([,v]) => v).map(([k,v]) =>
      '<small>' + k + '</small><pre dir="ltr">' + esc(typeof v === 'string' ? v : JSON.stringify(v, null, 2)) + '</pre>').join('');
    const grant = review.operation === 'permissions' ? '允许本轮使用' : '仅允许这一次';
    return '<section class="ix-review" data-row="' + index + '">' + summary +
      '<small>有效至 ' + esc(new Date(x.expiresMs).toLocaleTimeString('zh-CN', {hour12:false})) + '，超时自动拒绝</small>' +
      lines + (review.canApprove ? '' : '<small>缺少完整操作信息或不支持单次授权，仅可拒绝。</small>') +
      '<div class="ix-buttons">' + button('查看会话', 'pending', '') +
      button('拒绝', 'reject', 'danger') + (review.canApprove ? button(grant, 'allow', 'primary') : '') +
      '</div></section>';
  }

  function row(name, summary, action, index) {
    return '<button type="button" class="ix-row" data-row="' + index + '" data-inbox="' + action + '">' +
      ui.icon(name, {size:18}) + '<span>' + summary + '</span>' + ui.icon('chevRight') + '</button>';
  }

  function policyHtml() {
    if (!sid() || tab() !== 'codex') return '<p>在 Codex 会话中打开此页可设置执行授权。其他 Agent 沿用各自的权限策略。</p>';
    if (!policy || policy.sessionId !== sid()) return '<p>' + (loading ? '正在核对执行权限…' : '此节点尚未提供执行授权设置。') + '</p>';
    const status = { desktop: '当前由 Codex 桌面端管理，Bridge 无法拦截。', full: '本轮以完整访问运行。', workspace: '本轮已启用工作区限制。' };
    return '<section class="ix-policy"><strong>Codex 执行授权</strong><small>' +
      esc(app().getSessionTitle('codex', sid()) || '当前会话') + '</small><p>' +
      (status[policy.active] || '') + (policy.enabled ?
        '下轮限制在工作区内。Codex 请求额外权限时由你确认，桌面端持锁时不转交消息。' :
        '下轮使用完整访问，不主动拦截命令。启用后仅在 Codex 请求额外权限时审核。') +
      '</p>' + button(policy.enabled ? '切换为完整访问' : '启用工作区限制与人工审批', 'policy') + '</section>';
  }

  function readKey() { return 'ab:notifications:read:' + node(); }
  function readIds() {
    try { return new Set(JSON.parse(localStorage.getItem(readKey()) || '[]')); }
    catch { return new Set(); }
  }
  function mark(ids) {
    try { localStorage.setItem(readKey(), JSON.stringify(Array.from(new Set([...readIds(), ...ids])).slice(-100))); } catch {}
  }
  function render() {
    if (!dialog?.classList.contains('on')) return;
    const read = readIds();
    const uploads = failures();
    const unread = notifications.some(x => !read.has(x.id));
    const model = JSON.stringify([node(), tab(), sid(), pending, policy, notifications, [...read], uploads, stale, tabName]);
    if (signature === model) return;
    signature = model;
    dialog.querySelector('.ix-heading').textContent = '待处理 · ' + nodeName();
    dialog.querySelectorAll('[data-inbox^="tab-"]').forEach(button => {
      const active = button.dataset.inbox === 'tab-' + tabName;
      button.classList.toggle('active', active);
      button.setAttribute('aria-pressed', String(active));
    });
    dialog.querySelector('[data-inbox="tab-history"]').textContent = unread ? '通知 · 有未读' : '通知';
    const body = dialog.querySelector('.ab-dialog-body');
    const warning = stale ? '<p role="alert">暂时无法核对最新状态，恢复连接后再确认。</p>' : '';
    if (tabName === 'pending') {
      const tasks = pending.map(reviewHtml).join('') + uploads.map((x,i) =>
        row('clip', '<strong>附件上传失败</strong><small>' + esc(x.name) + ' · ' + esc(x.error) + '</small>', 'upload', i)).join('');
      body.innerHTML = warning + (tasks || '<p>' + (loading ? '正在查询…' : stale ? '无法获取待处理任务' : '暂无待处理任务') + '</p>') + policyHtml();
    } else {
      const recent = notifications.map((x,i) => row(read.has(x.id) ? 'check' : 'bell',
        '<strong>' + esc(labels[x.type]) + '</strong><small>' + esc(title(x)) + ' · ' + esc(ui.formatAgo(x.ts)) + '</small>', 'history', i)).join('');
      body.innerHTML = warning + (unread ? button('全部已读', 'read', '') : '') +
        (recent || '<p>暂无通知</p>') + '<small>显示此设备最近的任务通知，重新打开页面时补取。</small>';
    }
    if (stale) body.querySelectorAll('.ix-buttons button, .ix-policy button').forEach(el => el.disabled = true);
  }

  async function refresh() {
    if (!dialog) return;
    const target = node();
    const seq = ++epoch;
    const policyId = dialog.classList.contains('on') && tab() === 'codex' && sid() || '';
    if (snapshotNode !== target) {
      pending = []; policy = null; notifications = []; snapshotNode = target; stale = false; syncCurrent();
    }
    loading = true;
    lastRefresh = Date.now();
    try {
      const path = '/api/interactions?inbox=1' + (dialog.classList.contains('on') ? '&details=1' : '') +
        (policyId ? '&codex_session=' + encodeURIComponent(policyId) : '');
      const result = await app().api(path, {nodeId: target, cache: 'no-store',
        ...(window.AbortSignal?.timeout ? {signal: AbortSignal.timeout(12000)} : {})});
      if (seq !== epoch || node() !== target) return;
      if (!result?.ok || !Array.isArray(result.interactions)) throw new Error('offline');
      stale = false;
      pending = result.interactions.filter(x => x.status === 'pending' && x.sessionId && Object.hasOwn(agents,x.agent));
      pending.sort((a,b) => Number(b.sessionId === sid() && b.agent === tab()) - Number(a.sessionId === sid() && a.agent === tab()));
      policy = result.reviewMode || null;
      notifications = (result.notifications || []).filter(x => Object.hasOwn(agents,x.agent) && x.sessionId && Object.hasOwn(labels,x.type) &&
        window.BridgeWebhooks?.accepts(x.type) !== false);
      const previous = seenEvents.get(target);
      if (previous && target !== 'local') {
        const latest = notifications[0];
        if (latest && !previous.has(latest.id)) window.BridgeWebhooks?.notifyRemote(target, latest);
      }
      seenEvents.set(target, new Set(notifications.map(x => x.id)));
    } catch {
      if (seq !== epoch || node() !== target) return;
      stale = true;
    } finally {
      if (seq === epoch && node() === target) {
        loading = false;
        syncCurrent(); render();
      }
    }
  }

  function open() {
    if (!dialog) return;
    tabName = 'pending';
    signature = '';
    window.openModal('inboxModal');
    refresh(); render();
    dialog.querySelector('[data-inbox="close"]').focus({preventScroll:true});
  }

  async function submit(el, path, body) {
    const target = snapshotNode;
    if (stale || target !== node()) return;
    el.disabled = true;
    try {
      const res = await app().api(path, { method: 'POST', headers: {'Content-Type':'application/json'},
        nodeId: target, body: JSON.stringify(body) });
      if (node() !== target) return;
      if (!res?.ok) app().toast(res?.error || '请求已变化，请核对当前状态');
      else app().toast(body.action === 'reject' ? '已拒绝' : body.action === 'allow_once' ? '已提交本次授权' : '已更新下一轮执行权限');
    } catch {
      app().toast('未收到回执，请先核对状态');
    } finally {
      signature = '';
      refresh();
    }
  }

  async function jump(target, rec) {
    const agent = rec.agent || rec.tab, id = rec.sessionId || rec.cid;
    if (!id || !Object.hasOwn(agents,agent)) return;
    await app().jumpToSession(target, agent, id);
    const current = () => node() === target && tab() === agent && sid() === id;
    if (!current()) return;
    if (rec.interactionId) {
      const match = Array.from(document.querySelectorAll('[data-iid]')).find(el => el.dataset.iid === rec.interactionId);
      if (match) { match.scrollIntoView({block:'center'}); return; }
    }
    // Older events have no turn id. Only scroll to replies inside the recorded interval.
    const end = Number(rec.ts), duration = Number(rec.durationMs);
    if (!(end > 0 && duration > 0)) return;
    for (let page = 0; current() && page < 9; page++) {
      const messages = Array.from(document.querySelectorAll('#msgList [data-msg-ts]'));
      const hit = messages.reverse().find(el => Number(el.dataset.msgTs) <= end && Number(el.dataset.msgTs) >= end-duration);
      if (hit) { hit.scrollIntoView({block:'center'}); return; }
      if (!messages.length || Number(messages.at(-1).dataset.msgTs) <= end || page === 8) break;
      await window.loadMoreMsgs();
      if (document.querySelectorAll('#msgList [data-msg-ts]').length <= messages.length) break;
    }
  }

  async function handle(e) {
    const el = e.target.closest('[data-inbox]');
    if (!el || el.disabled) return;
    const action = el.dataset.inbox;
    if (action === 'close') { window.closeModal(dialog.id); return; }
    if (action === 'refresh') { refresh(); return; }
    if (action.startsWith('tab-')) { tabName = action.slice(4); render(); return; }
    if (snapshotNode !== node()) { refresh(); return; }
    if (action === 'read') { mark(notifications.map(x => x.id)); render(); return; }
    const index = Number(el.closest('[data-row]')?.dataset.row);
    const x = pending[index];
    if (action === 'pending' || action === 'history' || action === 'upload') {
      const rec = action === 'upload' ? failures()[index] : action === 'history' ? notifications[index] : x;
      if (!rec) return;
      if (action === 'history') mark([rec.id]);
      window.closeModal(dialog.id);
      await jump(snapshotNode, rec);
      if (action === 'upload') document.getElementById('attPreview')?.scrollIntoView({block:'nearest'});
      return;
    }
    if (action === 'policy') {
      if (policy?.sessionId !== sid() || tab() !== 'codex') return;
      if (!window.confirm(policy.enabled ?
        '从下一轮起允许 Codex 在工作区外执行和联网，不再主动要求审批。确认切换为完整访问？' :
        '从下一轮起限制在工作区内执行。额外权限请求需在 10 分钟内确认，逾期拒绝。确认启用？')) return;
      return submit(el, '/api/interactions/policy', {sessionId: sid(), version: policy.version, enabled: !policy.enabled, confirmed:true});
    }
    if (!x?.review || (action !== 'allow' && action !== 'reject')) return;
    if (action === 'allow' && (!x.review.canApprove || !window.confirm(
      '确认在 ' + nodeName() + ' 上允许此请求？' +
      (x.review.operation === 'permissions' ? '授予的权限在本轮内有效。' : '仅对此次操作有效。')))) return;
    return submit(el, '/api/interactions/respond', {interactionId: x.interactionId, sessionId: x.sessionId,
      agent: x.agent, turnId: x.turnId, version: x.version, action: action === 'allow' ? 'allow_once' : 'reject', confirmed:true});
  }

  function init() {
    if (dialog || window.top !== window) return;
    dialog = document.createElement('div');
    dialog.className = 'ab-modal'; dialog.id = 'inboxModal';
    dialog.setAttribute('role','dialog'); dialog.setAttribute('aria-modal','true'); dialog.setAttribute('aria-labelledby','ixHeading');
    dialog.innerHTML = '<div class="ab-dialog"><div class="ab-dialog-head"><span class="ix-heading" id="ixHeading"></span>' +
      '<div class="ab-dialog-head-acts">' + icon('refresh','刷新待处理','refresh') + icon('close','关闭','close') +
      '</div></div><div class="mp-seg">' + button('待处理','tab-pending','mp-seg-btn') + button('通知','tab-history','mp-seg-btn') +
      '</div><div class="ab-dialog-body"></div></div>';
    dialog.onclick = e => e.target === dialog ? window.closeModal(dialog.id) : handle(e);
    document.body.appendChild(dialog);
    prompt = document.createElement('button');
    prompt.type = 'button'; prompt.hidden = true;
    prompt.className = 'ix-prompt ix-chat-prompt';
    prompt.innerHTML = ui.icon('bell',{size:17}) + '<span></span>' + ui.icon('chevRight');
    prompt.onclick = open;
    document.getElementById('queuedTurnsTray')?.before(prompt);
    window.addEventListener('online', refresh);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
    window.addEventListener('popstate', () => { if (dialog.classList.contains('on')) refresh(); });
    navigator.serviceWorker?.addEventListener('message', e => {
      const d = e.data;
      if (d?.type === 'ab:notification' && d.sessionId) {
        jump(d.nodeId || 'local', d);
      }
    });
    setInterval(() => {
      if (document.hidden || loading) return;
      const interval = dialog.classList.contains('on') ? 6000 : app().isWeakNetwork() ? 45000 : 20000;
      if (Date.now() - lastRefresh >= interval) refresh();
    }, 3000);
    refresh();
  }

  window.BridgeInbox = { init, open, refresh, count, listPrompt, syncCurrent, jump };
})();
