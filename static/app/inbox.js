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
  const kind = x => ({ command: '请求执行命令', files: '请求修改文件', permissions: '请求本轮权限' }[x.review?.operation]
    || (x.kind === 'permission' ? '等待授权' : x.kind === 'plan_review' ? '计划待审核' : '等待回复'));
  const button = (label, action, variant = 'tonal') => ui.button({ label, variant, attrs: 'data-inbox="' + action + '"' });
  const icon = (name, label, action) => ui.iconButton({ icon: name, title: label, attrs: 'data-inbox="' + action + '"' });
  const filters = { all:'全部', waiting:'等我处理', active:'运行中', ready:'可验收' };
  const scopes = { here:'当前设备及 Agent', agents:'当前设备全部 Agent', nodes:'全部设备的当前 Agent', all:'全部设备及 Agent' };
  const snapshots = new Map(), busy = new Set(), requests = new Map();
  const key = (...fields) => JSON.stringify(fields);
  const focusKey = () => key(node(), tab(), sid());
  const broad = () => scope === 'all' || scope === 'nodes';
  const targetNodes = () => broad() ? [...new Set([node(), ...app().getNodeList().map(n => n.id)])] : [node()];
  const targetAgents = () => scope === 'all' || scope === 'agents' ? Object.keys(agents) : [tab()];
  const machine = id => app().getNodeList().find(n => n.id === id)?.name || (id === 'local' ? '本机' : id);
  const here = (n,a,id) => n === node() && a === tab() && id === sid();
  const get = (n,path) => app().api(path, {nodeId:n, cache:'no-store', priority:n === node() ? 'auto' : 'low',
    ...(window.AbortSignal?.timeout ? {signal:AbortSignal.timeout(12000)} : {})});
  let dialog, scope = 'here', filter = 'all', policy = null, approvals = [], selected = '', lastRefresh = 0;
  let signature = '', stale = false, loading = false, frame = 0, rows = [], historyRows = [], detailsEpoch = 0;
  let hints = new Map(), facts = [], offline = [], lastFailures = '';
  let disconnected = navigator.onLine === false;
  const hint = (n,a,id) => hints.get(key(n,a,id)) || '';

  function invalidate() {
    if (!dialog || frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      app().refreshInboxList();
    });
  }

  function collect() {
    const map = new Map(), nodes = targetNodes(), tabs = targetAgents();
    offline = [];
    hints = new Map();
    function ensure(n,a,id) {
      const k = key(n,a,id);
      if (!map.has(k)) map.set(k, {n,a,id,ts:0});
      return map.get(k);
    }
    function task(n,a,id,label,rec) {
      if (!id || !nodes.includes(n) || !tabs.includes(a)) return;
      const r = ensure(n,a,id);
      const when = Number(rec?.expiresMs) || Infinity;
      const since = Number(rec?.createdMs || rec?.ts) || Infinity;
      if (r.todo && (when > r.when || when === r.when && since >= r.since)) return;
      Object.assign(r, {todo:label, when, since, rec});
      hints.set(key(n,a,id), label);
    }
    for (const n of nodes) {
      const snapshot = snapshots.get(n);
      if (snapshot?.stale) offline.push(machine(n) + ' 暂时离线' + (snapshot.at ? ' · 上次同步 ' + ui.formatAgo(snapshot.at) : ''));
      for (const a of tabs) {
        const b = app().getInboxBucket(n,a);
        for (const s of b?.all || []) {
          if (!s?.id || s.archived || window.BridgeFlow?.hidden(n,a,s.id)) continue;
          const live = app().getInboxLive(n,a,s);
          const run = app().isSessionRunningState(live);
          const ready = !!window.BridgeFlow?.awaiting(n,a,s.id);
          const r = ensure(n,a,s.id);
          Object.assign(r,{run, ready, title:s.title, ts:s.lastMsgTs || 0, pinned:s.pinned,
            project:s.projectName || s.project || b.projects?.find(p => p.id === s.project_id)?.name || ''});
          if (!run && (live === 'interrupted' || live === 'failed')) {
            task(n,a,s.id,s.interruptedReason || '等待恢复',s);
          }
        }
      }
      for (const x of snapshot?.pending || []) {
        if (x.expiresMs && x.expiresMs <= Date.now() && !snapshot.stale) continue;
        task(n,x.agent,x.sessionId,snapshot.stale ? '离线 · 待核对' : kind(x),x);
      }
    }
    for (const x of window.BridgeUploads?.failures?.() || []) task(x.nodeId,x.tab,x.cid,'附件上传失败',x);
    for (const x of app().getPendingDeliveries()) task(x.node,x.tab,x.cid,'投递回执待核对',x);
    facts = [...map.values()];
  }

  function scopePicker() {
    return '<label class="ix-scope' + (scope === 'here' ? '' : ' active') + '" title="切换列表范围">' +
      ui.icon('list',{size:17}) + '<select id="ixScope" aria-label="列表范围">' +
      Object.entries(scopes).filter(([id]) => !['nodes','all'].includes(id) || app().getNodeList().length > 1 || id === scope)
        .map(([id,name]) => '<option value="' + id + '"' + (scope === id ? ' selected' : '') + '>' + name + '</option>').join('') +
      '</select></label>';
  }

  function listPrompt() {
    collect();
    const active = facts.some(r => r.todo || r.run || r.ready);
    const reset = scope === 'here' ? '' : '<button type="button" class="ix-reset" data-inbox="reset" aria-label="恢复当前范围">' +
      esc(scopes[scope]) + ui.icon('close',{size:14}) + '</button>';
    if (!active && filter === 'all') return reset;
    return reset + '<div class="ix-filters" role="group" aria-label="筛选会话">' +
      Object.entries(filters).map(([id,label]) => '<button type="button" data-filter="' + id + '" aria-pressed="' +
        (filter === id) + '">' + label + '</button>').join('') + '</div>';
  }

  function filteredHtml() {
    if (filter === 'all' && scope === 'here') return '';
    rows = facts.filter(r => filter === 'waiting' ? r.todo : filter === 'active' ? r.run : filter === 'ready' ? r.ready : true);
    rows.sort((a,b) => filter === 'waiting' ? a.when-b.when || a.since-b.since || b.ts-a.ts :
      Number(!!b.pinned)-Number(!!a.pinned) || (a.project || '').localeCompare(b.project || '') || b.ts-a.ts);
    const html = rows.map((r,i) => {
      const detail = [scope !== 'here' ? machine(r.n) + ' · ' + agents[r.a] : '', r.project,
        r.todo || (r.run ? '运行中' : r.ready ? '可验收' : ui.formatAgo(r.ts))].filter(Boolean).join(' · ');
      const name = r.title || agents[r.a] + ' 会话';
      return row(r.pinned ? 'pin' : 'inboxGroup', '<strong>' + esc(name) + '</strong><small>' + esc(detail) + '</small>', 'go', i);
    }).join('');
    return offline.map(msg => '<p class="ix-offline">' + esc(msg) + '</p>').join('') +
      (html || '<div class="side-empty">' + (requests.size ? '同步会话中…' : '没有符合条件的会话') + '</div>');
  }

  function syncCurrent(load = true) {
    if (!dialog) return;
    if (selected !== focusKey()) {
      selected = focusKey();
      approvals = [];
      policy = null;
      stale = false;
      ++detailsEpoch;
      if (load) queueMicrotask(loadDetails);
    }
  }

  function syncUploads() {
    const failures = (window.BridgeUploads?.failures?.() || []).map(x => [x.nodeId,x.tab,x.cid,x.id]);
    const next = JSON.stringify(failures);
    if (lastFailures !== next) { lastFailures = next; invalidate(); }
  }

  function reviewCards(prevMap) {
    if (!sid() || selected !== focusKey()) return [];
    return approvals.map(x => {
      const hk = 'permission:' + key(node(),tab(),sid(),x.interactionId);
      const sig = key(x.version,x.review,x.expiresMs);
      let card = prevMap.get(hk);
      if (card?.dataset.hostSig !== sig) {
        const template = document.createElement('template');
        template.innerHTML = reviewHtml(x, 0);
        card = template.content.firstElementChild;
        card.dataset.hostKey = hk;
        card.dataset.hostSig = sig;
        card.dataset.iid = x.interactionId;
        card.dataset.version = x.version;
      }
      const expired = Number(x.expiresMs) <= Date.now();
      const blocked = busy.has(hk) || stale || expired || disconnected || window.BridgeRemote?.isOffline(node());
      card.querySelectorAll('.ix-buttons button').forEach(btn => btn.disabled = !!blocked);
      const warning = card.querySelector('[role="status"]');
      const status = expired ? '请求已过期' : busy.has(hk) ? '正在核对回执…' : blocked ? '设备离线，恢复连接后再确认' : '';
      if (warning.textContent !== status) warning.textContent = status;
      return card;
    });
  }

  function reviewHtml(x) {
    const review = x.review;
    const label = agents[x.agent] || 'Agent';
    const summary = '<strong>' + esc(kind(x)) + '</strong><small>' + esc(label) + ' · ' + esc(title(x)) + '</small>';
    const lines = [
      ['项目目录', review.cwd], ['说明', review.reason], ['命令', review.command],
      ['环境', review.environmentId], ['网络访问', review.networkApprovalContext],
      ['附加权限', review.additionalPermissions], ['权限', review.permissions],
      ['访问目录', review.grantRoot], ['文件变更', review.changes || review.fileChanges],
    ].filter(([,v]) => v).map(([k,v]) =>
      '<small>' + k + '</small><pre dir="ltr">' + esc(typeof v === 'string' ? v : JSON.stringify(v, null, 2)) + '</pre>').join('');
    const grant = review.operation === 'permissions' ? '允许本轮使用' : '仅允许这一次';
    return '<section class="ix-review" aria-label="执行授权">' + summary +
      '<small>有效至 ' + esc(new Date(x.expiresMs).toLocaleTimeString('zh-CN', {hour12:false})) + '，超时自动拒绝</small>' +
      lines + (review.canApprove ? '' : '<small>缺少完整操作信息或不支持单次授权，仅可拒绝。</small>') +
      '<small role="status"></small><div class="ix-buttons">' +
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
    if (policy.readOnly) return '<section class="ix-policy"><strong>只读评审</strong><p>当前会话仅可查看内容，禁止写入和联网。</p></section>';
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
    const warning = stale ? '<p role="alert">暂时无法核对最新状态，恢复连接后再确认。</p>' : '';
    if (dialog?.classList.contains('on')) {
      const model = key(selected,policy,stale,loading && !policy);
      if (signature !== model) {
        signature = model;
        dialog.querySelector('.ab-dialog-body').innerHTML = warning + policyHtml();
      }
      const button = dialog.querySelector('[data-inbox="policy"]');
      if (button) button.disabled = stale || disconnected || busy.has('policy');
    }
    const history = document.querySelector('#eventsModal.on #ixHistory');
    if (!history) return;
    const read = readIds();
    const snapshot = snapshots.get(node());
    historyRows = snapshot?.notifications || [];
    const model = key(node(),historyRows.map(x => x.id),[...read],snapshot?.stale);
    if (history._model === model) return;
    history._model = model;
    const recent = historyRows.map((x,i) => row(read.has(x.id) ? 'check' : 'bell',
      '<strong>' + esc(labels[x.type]) + '</strong><small>' + esc(title(x)) + ' · ' + esc(ui.formatAgo(x.ts)) + '</small>', 'history', i)).join('');
    history.innerHTML = (snapshot?.stale ? '<p role="alert">设备离线，仅展示上次同步的通知</p>' : '') +
      (historyRows.some(x => !read.has(x.id)) ? button('全部已读', 'read', '') : '') +
      (recent || '<p>暂无通知</p>') + '<small>' + esc(machine(node())) + ' · 最近的任务通知</small>';
  }

  async function loadDetails() {
    if (disconnected) { stale = true; render(); return; }
    const token = ++detailsEpoch, target = node(), selection = focusKey();
    const list = snapshots.get(target);
    const showPolicy = dialog.classList.contains('on') && tab() === 'codex';
    const needsReview = list?.pending.some(x => x.kind === 'permission' && here(target,x.agent,x.sessionId));
    if (!sid() || (!showPolicy && !needsReview)) {
      loading = false;
      if (approvals.length) { approvals = []; app().syncInboxCards(); }
      render();
      return;
    }
    loading = true;
    render();
    try {
      const q = new URLSearchParams({inbox:'1',agent:tab(),session_id:sid()});
      if (needsReview) q.set('details','1');
      if (showPolicy) q.set('codex_session',sid());
      const result = await get(target,'/api/interactions?' + q);
      if (selection !== focusKey() || token !== detailsEpoch) return;
      if (!result?.ok || !Array.isArray(result.interactions)) throw new Error('offline');
      stale = false;
      policy = result.reviewMode || null;
      approvals = result.interactions.filter(x => x.kind === 'permission' && x.status === 'pending' &&
        here(target,x.agent,x.sessionId) && x.review && x.interactionId && x.version && x.turnId)
        .sort((a,b) => a.expiresMs-b.expiresMs);
    } catch {
      if (selection !== focusKey() || token !== detailsEpoch) return;
      stale = true;
    } finally {
      if (selection === focusKey() && token === detailsEpoch) {
        loading = false;
        render();
        app().syncInboxCards();
      }
    }
  }

  async function updateSummary(target) {
    const previous = snapshots.get(target);
    try {
      const result = await get(target,'/api/interactions?inbox=1');
      if (!result?.ok || !Array.isArray(result.interactions)) throw new Error('offline');
      const pending = result.interactions.filter(x => x.status === 'pending' && x.sessionId && Object.hasOwn(agents,x.agent));
      const notifications = (result.notifications || []).filter(x => Object.hasOwn(agents,x.agent) && x.sessionId && Object.hasOwn(labels,x.type) &&
        window.BridgeWebhooks?.accepts(x.type) !== false);
      if (previous && target !== 'local') {
        const known = new Set(previous.notifications.map(x => x.id));
        for (const item of notifications.slice().reverse()) {
          if (!known.has(item.id) && item.ts >= previous.at) window.BridgeWebhooks?.notifyRemote(target,item);
        }
      }
      snapshots.set(target, {pending,notifications,at:Date.now()});
      if (previous?.stale || key(previous?.pending) !== key(pending)) invalidate();
      if (target === node()) {
        syncCurrent(false);
        await loadDetails();
      }
    } catch {
      snapshots.set(target, {...previous, pending:previous?.pending || [], notifications:previous?.notifications || [], stale:true});
      if (target === node()) {
        ++detailsEpoch;
        stale = true;
        loading = false;
        app().syncInboxCards();
      }
      if (!previous?.stale) invalidate();
    } finally { render(); }
  }

  async function fetchScope(n,a) {
    const before = app().getInboxBucket(n,a);
    if (n === node() && a === tab()) return;
    if (before && Date.now()-before.fetchedAt < 15000) return;
    try {
      const j = await get(n,app().getInboxListUrl(a,before?.ver));
      if (n === node() && a === tab() || before !== app().getInboxBucket(n,a)) return;
      if (j?.ok && Array.isArray(j.sessions)) {
        app().cacheInboxList(n,a,j);
        invalidate();
      }
    } catch { /* Offline status comes from the same node's task summary. */ }
  }

  function refresh(options = {}) {
    if (!dialog || disconnected) return;
    lastRefresh = Date.now();
    const jobs = [], currentOnly = options.currentOnly === true;
    for (const n of currentOnly ? [node()] : targetNodes()) {
      const current = requests.get(n);
      if (current) { current.again = true; jobs.push(current.job); continue; }
      const rec = {};
      requests.set(n,rec);
      rec.job = (async () => {
        do {
          rec.again = false;
          await updateSummary(n);
          if (!currentOnly && scope !== 'here' && targetNodes().includes(n) && !snapshots.get(n)?.stale) {
            const lists = targetAgents().map(a => fetchScope(n,a));
            if (n !== node()) lists.push(window.BridgeFlow?.load?.(n).catch(() => {}));
            await Promise.all(lists);
          }
        } while (rec.again && targetNodes().includes(n));
      })().finally(() => {
        requests.delete(n);
        if (!requests.size && (scope !== 'here' || filter !== 'all') && !rows.length) invalidate();
      });
      jobs.push(rec.job);
    }
    return Promise.all(jobs);
  }

  function openPolicy() {
    if (!dialog) return;
    syncCurrent(false);
    signature = '';
    window.openModal('inboxModal');
    loadDetails();
    dialog.querySelector('[data-inbox="close"]').focus({preventScroll:true});
  }

  async function submit(el, path, body) {
    const target = node(), selection = focusKey();
    const card = el.closest('.ix-review'), id = card?.dataset.hostKey || 'policy';
    if (stale || busy.has(id) || disconnected || navigator.onLine === false || window.BridgeRemote?.isOffline(target)) return;
    busy.add(id);
    app().syncInboxCards(); render();
    let submitted = false;
    try {
      const res = await app().api(path, { method:'POST', headers:{'Content-Type':'application/json'},
        nodeId:target, body:JSON.stringify(body) });
      if (selection !== focusKey()) return;
      submitted = !!res?.ok;
      if (!submitted) app().toast(res?.error || '请求已变化，请核对当前状态');
      else app().toast(body.action === 'reject' ? '已拒绝' : body.action === 'allow_once' ? '已提交本次授权' : '已更新下一轮执行权限');
    } catch {
      app().toast('未收到回执，请先核对状态');
    } finally {
      if (selection === focusKey()) {
        ++detailsEpoch;
        if (submitted && card) approvals = approvals.filter(x => x.interactionId !== body.interactionId);
        await refresh({currentOnly:true});
      }
      busy.delete(id);
      if (selection === focusKey()) {
        app().syncInboxCards(); render();
        if (submitted && card) document.querySelector('#convCardsHost [data-iid]')?.scrollIntoView({block:'nearest'});
      }
    }
  }

  async function jump(target, rec) {
    const agent = rec.agent || rec.tab, id = rec.sessionId || rec.cid;
    if (!id || !Object.hasOwn(agents,agent)) return;
    if (target !== node() && target !== 'local' && !app().getNodeList().some(n => n.id === target)) return;
    await app().jumpToSession(target, agent, id);
    const current = () => node() === target && tab() === agent && sid() === id;
    if (!current()) return;
    if (rec.interactionId) {
      await refresh({currentOnly:true});
      if (!current()) return;
      const match = Array.from(document.querySelectorAll('[data-iid]')).find(el => el.dataset.iid === rec.interactionId);
      if (match) { match.scrollIntoView({block:'center'}); return; }
      if (rec.kind === 'permission' || rec.type === 'session.interaction.permission') {
        app().toast(stale || snapshots.get(target)?.stale ? '设备离线，暂时无法核对授权' : '授权请求已处理或已过期');
      }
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
    const el = e.target.closest('[data-inbox],[data-filter]');
    if (!el || el.disabled) return;
    const action = el.dataset.inbox;
    if (el.dataset.filter && Object.hasOwn(filters,el.dataset.filter)) {
      filter = el.dataset.filter;
      app().refreshInboxList();
      document.querySelector('.ix-filters [aria-pressed=true]')?.focus({preventScroll:true});
      return;
    }
    if (action === 'reset') { scope = 'here'; invalidate(); return; }
    if (action === 'close') { window.closeModal(dialog.id); return; }
    if (action === 'refresh') { refresh(); return; }
    if (action === 'read') { mark(historyRows.map(x => x.id)); render(); return; }
    const index = Number(el.closest('[data-row]')?.dataset.row);
    if (action === 'go') {
      const r = rows[index];
      if (r) await jump(r.n,{...(r.rec || {}),agent:r.a,sessionId:r.id});
      return;
    }
    if (action === 'history') {
      const rec = historyRows[index];
      if (!rec) return;
      mark([rec.id]);
      window.closeEventsModal();
      await jump(node(),rec);
      return;
    }
    if (selected !== focusKey() || stale) return;
    if (action === 'policy') {
      if (policy?.readOnly || policy?.sessionId !== sid() || tab() !== 'codex') return;
      if (!window.confirm(policy.enabled ?
        '从下一轮起允许 Codex 在工作区外执行和联网，不再主动要求审批。确认切换为完整访问？' :
        '从下一轮起限制在工作区内执行。额外权限请求需在 10 分钟内确认，逾期拒绝。确认启用？')) return;
      return submit(el, '/api/interactions/policy', {sessionId: sid(), version: policy.version, enabled: !policy.enabled, confirmed:true});
    }
    const card = el.closest('.ix-review');
    const x = approvals.find(x => x.interactionId === card?.dataset.iid && String(x.version) === card.dataset.version);
    if (!x || !here(node(),x.agent,x.sessionId) || x.expiresMs <= Date.now()) { refresh({currentOnly:true}); return; }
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
    dialog.innerHTML = '<div class="ab-dialog"><div class="ab-dialog-head"><span class="ix-heading" id="ixHeading">权限策略</span>' +
      '<div class="ab-dialog-head-acts">' + icon('refresh','刷新权限策略','refresh') + icon('close','关闭','close') +
      '</div></div><div class="ab-dialog-body"></div></div>';
    dialog.onclick = e => e.target === dialog ? window.closeModal(dialog.id) : handle(e);
    document.body.appendChild(dialog);
    for (const id of ['sideList','evModalBody','convCardsHost']) {
      document.getElementById(id)?.addEventListener('click',handle);
    }
    document.getElementById('sideList')?.addEventListener('change', e => {
      if (e.target.id !== 'ixScope' || !Object.hasOwn(scopes,e.target.value)) return;
      scope = e.target.value;
      invalidate(); refresh();
    });
    window.addEventListener('offline', () => {
      ++detailsEpoch;
      disconnected = stale = true;
      loading = false;
      app().syncInboxCards(); render();
    });
    window.addEventListener('online', () => { disconnected = false; refresh(); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
    navigator.serviceWorker?.addEventListener('message', e => {
      const d = e.data;
      if (d?.type === 'ab:notification' && d.sessionId) {
        jump(d.nodeId || 'local', d);
      }
    });
    setInterval(() => {
      if (document.hidden || loading) return;
      if (approvals.some(x => x.expiresMs <= Date.now())) app().syncInboxCards();
      const interval = (approvals.length || dialog.classList.contains('on')) ? 6000 : app().isWeakNetwork() ? 45000 : 20000;
      if (Date.now() - lastRefresh >= interval) refresh();
    }, 3000);
    refresh();
  }

  window.BridgeInbox = { init, openPolicy, refresh, invalidate, hint, listPrompt, scopePicker, filteredHtml,
    reviewCards, syncCurrent, syncUploads, jump, mountHistory() { render(); refresh(); } };
})();
