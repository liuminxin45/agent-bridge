(function () {
  'use strict';

  let allData = null;
  let busy = false;
  let pollTimer = null;

  const ICO_APPLY = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
  const ICO_PUSH = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M22 2L11 13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>';
  const ICO_ROLLBACK = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><polyline points="3 3 3 8 8 8"/></svg>';
  const ICO_CANCEL = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>';
  const ICO_GH = '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M12 2C6.48 2 2 6.58 2 12.23c0 4.52 2.87 8.35 6.84 9.7.5.1.68-.22.68-.49 0-.24-.01-.88-.01-1.73-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.5-1.11-1.5-.91-.64.07-.62.07-.62 1 .07 1.53 1.06 1.53 1.06.89 1.57 2.34 1.12 2.91.85.09-.66.35-1.12.63-1.37-2.22-.26-4.56-1.14-4.56-5.07 0-1.12.39-2.04 1.03-2.76-.1-.26-.45-1.31.1-2.72 0 0 .84-.28 2.75 1.05A9.38 9.38 0 0 1 12 6.84c.85 0 1.71.12 2.51.35 1.91-1.33 2.75-1.05 2.75-1.05.55 1.41.2 2.46.1 2.72.64.72 1.03 1.64 1.03 2.76 0 3.94-2.34 4.81-4.57 5.06.36.32.68.94.68 1.9 0 1.37-.01 2.48-.01 2.81 0 .27.18.59.69.49A10.22 10.22 0 0 0 22 12.23C22 6.58 17.52 2 12 2z"/></svg>';
  const ICO_TRASH = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>';

  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }
  function toast(m) { if (app().toast) app().toast(m); }

  function nodeApiPrefix(nodeId) {
    return (!nodeId || nodeId === 'local') ? '/api' : ('/api/n/' + encodeURIComponent(nodeId));
  }

  function syncDot(avail) {
    const dot = document.getElementById('updateDot');
    if (dot) dot.classList.toggle('on', !!avail);
  }

  function stateLabel(n) {
    if (!n.online) return { cls: 'bad', text: '离线' };
    if (!n.supported) return { cls: 'warn', text: '旧版' };
    const st = n.state || 'idle';
    if (st === 'waiting_idle') {
      const cnt = (n.waitingTurns || []).length;
      return {
        cls: 'warn',
        text: cnt > 0 ? `等待空闲 (${cnt})` : '等待重启',
      };
    }
    if (st === 'pending_restart') return { cls: 'warn', text: '热重启中' };
    if (st === 'checking') return { cls: 'accent', text: '检查中' };
    if (st === 'downloading') return { cls: 'accent', text: '下载中' };
    if (st === 'verifying' || st === 'applying') return { cls: 'accent', text: '安装中' };
    if (st === 'rolled_back') return { cls: 'bad', text: '已回滚' };
    if (n.updateAvailable) return { cls: 'accent', text: `新版 v${(n.latest && n.latest.version) || ''}` };
    if (st === 'verified') return { cls: 'ok', text: '已更新' };
    if (st === 'error') return { cls: 'bad', text: '失败' };
    if (st === 'up_to_date') return { cls: 'ok', text: '最新' };
    return { cls: 'muted', text: '未检查' };
  }

  function fmtTime(ms, emptyText = '尚未检查') {
    if (!ms) return emptyText;
    const d = new Date(ms);
    const p = (x) => String(x).padStart(2, '0');
    return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  function tokenSrcLabel(src) {
    return {
      config: '配置 Token',
      env: '环境变量',
      gh_cli: 'gh CLI 登录态',
      none: '未配置',
    }[src] || src || '未配置';
  }

  function isActiveState(st) {
    return ['checking', 'downloading', 'verifying', 'waiting_idle', 'applying', 'pending_restart'].includes(st || '');
  }

  function schedulePollIfNeeded() {
    if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    const modal = document.getElementById('updateModal');
    if (!modal || !modal.classList.contains('on') || !allData) return;
    const nodes = allData.nodes || [];
    if (nodes.some((n) => n.online && isActiveState(n.state))) {
      pollTimer = setTimeout(() => {
        const m = document.getElementById('updateModal');
        if (m && m.classList.contains('on')) loadAll(true);
      }, 2500);
    }
  }

  function render() {
    const body = document.getElementById('updateModalBody');
    if (!body) return;
    if (!allData) {
      body.innerHTML = '<div class="side-empty">加载版本与更新状态中…</div>';
      return;
    }

    const nodes = allData.nodes || [];
    const anyAlert = nodes.some((n) => n.online && n.supported && (n.updateAvailable || n.state === 'waiting_idle'));
    syncDot(anyAlert);

    const cardsHtml = nodes.map((n) => {
      const badge = stateLabel(n);
      const curV = n.currentVersion ? `v${n.currentVersion}` : '未知';
      const latV = n.latest && n.latest.version ? `v${n.latest.version}` : '—';
      const snaps = n.snapshots || [];
      const isGit = !!n.isGitCheckout;
      const st = n.state || 'idle';

      let acts = '';
      if (n.online && n.supported) {
        if (st === 'waiting_idle') {
          acts += `<button type="button" class="icon-btn warn" title="取消等待更新" aria-label="取消等待更新" onclick="BridgeUpdater.cancelNode('${esc(n.id)}')">${ICO_CANCEL}</button>`;
        } else if (!isGit && n.updateAvailable && !isActiveState(st)) {
          acts += `<button type="button" class="icon-btn primary" title="立即更新至 ${esc(latV)}" aria-label="立即更新" onclick="BridgeUpdater.applyNode('${esc(n.id)}')">${ICO_APPLY}</button>`;
        }
        if (n.remote && (n.updateAvailable || !n.latest) && !isActiveState(st)) {
          acts += `<button type="button" class="icon-btn accent" title="经本机拉取并推送至此节点" aria-label="推送更新" onclick="BridgeUpdater.pushNode('${esc(n.id)}')">${ICO_PUSH}</button>`;
        }
        if (!isGit && snaps.length && !isActiveState(st)) {
          acts += `<button type="button" class="icon-btn" title="回滚至 ${esc(snaps[0].version || snaps[0].name)}" aria-label="回滚版本" onclick="BridgeUpdater.rollbackNode('${esc(n.id)}','${esc(snaps[0].name)}')">${ICO_ROLLBACK}</button>`;
        }
      }

      const unsupportedHint = (n.remote && n.online && !n.supported)
        ? `<span style="font-size:11.5px;color:var(--ink-muted)">需先在该节点运行 deploy.ps1</span>`
        : '';

      const waitTurns = n.waitingTurns || [];
      const waitHint = st === 'waiting_idle' && waitTurns.length
        ? `<div class="upd-wait-info">正在避让活跃任务：${waitTurns.map((t) => `${esc(t.agent)}:${esc(String(t.id || '').slice(0, 8))}`).join(' · ')}，全部结束后自动热更新</div>`
        : '';

      const nextStr = n.nextCheckMs ? ` · 下次：${fmtTime(n.nextCheckMs)}` : '';

      return (
        `<div class="upd-node-card">` +
        `<div class="upd-node-head">` +
        `<div class="upd-node-ident"><span class="health-dot ${n.online ? 'ok' : 'bad'}"></span><strong>${esc(n.name || n.id)}</strong><span class="upd-pill ${badge.cls}">${esc(badge.text)}</span></div>` +
        `<div class="upd-node-acts">${acts}</div>` +
        `</div>` +
        `<div class="upd-ver-row">` +
        `<span>当前 <b>${esc(curV)}</b></span>` +
        `<span>最新 <b>${esc(latV)}</b></span>` +
        `<span>${esc(fmtTime(n.lastCheckMs))}${esc(nextStr)}</span>` +
        (isGit ? '<span class="upd-pill muted">Git 源码</span>' : '') +
        unsupportedHint +
        `</div>` +
        waitHint +
        (n.lastError ? `<div class="upd-err">${esc(n.lastError)}</div>` : '') +
        `</div>`
      );
    }).join('');

    const primary = nodes.find((n) => !n.remote) || nodes[0] || {};
    const lat = primary.latest || (nodes.find((n) => n.latest) || {}).latest;
    const relHtml = lat ? (
      `<div class="upd-section">` +
      `<div class="upd-sec-title"><span>Release ${esc(lat.tag)}</span>${lat.htmlUrl ? `<a class="icon-btn sm" href="${esc(lat.htmlUrl)}" target="_blank" rel="noopener" title="在 GitHub 查看 Release" aria-label="GitHub Release">${ICO_GH}</a>` : ''}</div>` +
      (lat.asset ? `<div style="font-size:12px;color:var(--ink-muted);margin-bottom:6px">安装包：<code>${esc(lat.asset.name)}</code> (${Math.round((lat.asset.size || 0) / 1024)} KB)</div>` : '') +
      (lat.body ? `<pre class="upd-notes">${esc(lat.body)}</pre>` : '') +
      `</div>`
    ) : '';

    const cfg = primary.config || {};
    const autoOn = cfg.autoUpdate !== undefined ? !!cfg.autoUpdate : !!(cfg.checkEnabled && cfg.autoInstall);
    const cfgHtml = (
      `<div class="upd-section">` +
      `<div class="upd-sec-title"><span>自动更新设置（当前节点）</span><span style="font-weight:400;font-size:11.5px;color:var(--ink-muted)">认证源：${esc(tokenSrcLabel(cfg.tokenSource))}</span></div>` +
      `<div class="upd-form">` +
      `<label class="upd-switch-row">` +
      `<span class="upd-switch-meta"><strong>自动更新</strong><small>开启后每天自动检查 GitHub Release 并在所有任务结束后热更新重启</small></span>` +
      `<span class="upd-toggle"><input id="updAutoSwitch" type="checkbox"${autoOn ? ' checked' : ''} onchange="BridgeUpdater.onAutoToggle(this.checked)"><span class="upd-slider"></span></span>` +
      `</label>` +
      `<label class="wm-chk"><input id="updPreRel" type="checkbox"${cfg.includePrerelease ? ' checked' : ''}><span>包含 Pre-release 预发布版本</span></label>` +
      `<div class="upd-form-grid-3">` +
      `<div class="ab-field" style="margin:0"><label for="updRepo">GitHub 仓库 (owner/repo)</label><input id="updRepo" type="text" value="${esc(cfg.repo || 'liuminxin45/agent-bridge')}"></div>` +
      `<div class="ab-field" style="margin:0"><label for="updSchedTime">每日检查时间</label><input id="updSchedTime" type="time" value="${esc(cfg.scheduleTime || '04:00')}"></div>` +
      `<div class="ab-field" style="margin:0"><label for="updGrace">空闲缓冲 (秒)</label><input id="updGrace" type="number" min="3" max="300" value="${esc(cfg.idleGraceS != null ? cfg.idleGraceS : 15)}"></div>` +
      `</div>` +
      `<details class="wm-adv" style="margin-top:4px">` +
      `<summary>高级选项与私有仓库鉴权</summary>` +
      `<div class="wm-adv-body">` +
      `<div class="ab-field" style="margin:0"><label for="updInterval">检查周期（分钟，1440 = 每天按上方时刻检查）</label><input id="updInterval" type="number" min="5" max="10080" value="${esc(cfg.checkIntervalMin || 1440)}"></div>` +
      `<div class="ab-field" style="margin:0"><label for="updToken">GitHub Token（私有仓库无 gh CLI 登录时填写，留空保持当前）</label><div style="display:flex;gap:6px;align-items:center"><input id="updToken" type="password" style="flex:1;min-width:0" placeholder="${cfg.hasToken ? '已配置 Token (' + esc(cfg.tokenPreview || '****') + ')，留空保持不变' : 'ghp_... / github_pat_...'}">${cfg.tokenSource === 'config' ? `<button type="button" class="icon-btn danger" title="清除已保存 Token" aria-label="清除 Token" onclick="BridgeUpdater.saveConfig(true)">${ICO_TRASH}</button>` : ''}</div></div>` +
      `</div>` +
      `</details>` +
      `<div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">` +
      `<button type="button" class="ab-btn-primary" onclick="BridgeUpdater.saveConfig(false)">保存</button>` +
      `</div>` +
      `</div>` +
      `</div>`
    );

    body.innerHTML = `<div class="upd-nodes">${cardsHtml}</div>${relHtml}${cfgHtml}`;
    schedulePollIfNeeded();
  }

  async function loadAll(silent = false) {
    if (!silent) render();
    try {
      const j = await fetch('/api/admin/update/all').then((r) => r.json());
      if (j && j.ok) {
        allData = j;
        const anyAlert = (j.nodes || []).some((n) => n.online && n.supported && (n.updateAvailable || n.state === 'waiting_idle'));
        syncDot(anyAlert);
        render();
      }
    } catch (e) {
      if (!silent) toast('读取更新状态失败');
    }
  }

  async function checkAll() {
    if (busy) return;
    busy = true;
    const btn = document.getElementById('updCheckAllBtn');
    if (btn) { btn.disabled = true; btn.classList.add('spinning'); }
    try {
      const j = await fetch('/api/admin/update/check', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allNodes: true }),
      }).then((r) => r.json());
      if (j && j.ok) {
        allData = j;
        render();
        const avail = (j.nodes || []).filter((n) => n.updateAvailable);
        toast(avail.length ? `发现新版本：v${(avail[0].latest && avail[0].latest.version) || ''}` : '所有在线节点均为最新版本');
      } else {
        toast('检查更新失败：' + ((j && j.error) || ''));
      }
    } catch (e) {
      toast('检查更新请求异常');
    } finally {
      busy = false;
      if (btn) { btn.disabled = false; btn.classList.remove('spinning'); }
    }
  }

  async function applyNode(nodeId) {
    toast('正在下载并预检更新包…');
    try {
      const j = await fetch(`${nodeApiPrefix(nodeId)}/admin/update/apply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('更新失败：' + ((j && j.error) || ''));
        return;
      }
      if (j.alreadyUpToDate) {
        toast('该节点已是最新版本');
      } else {
        const w = (j.waitingTurns || []).length;
        toast(w > 0
          ? `已预检 ${j.appliedTag}，等待 ${w} 个活跃任务结束后自动热更新`
          : `已校验 ${j.appliedTag}，正在安全热重启…`);
      }
      await loadAll(true);
    } catch (e) {
      toast('应用更新异常');
    }
  }

  async function cancelNode(nodeId) {
    try {
      const j = await fetch(`${nodeApiPrefix(nodeId)}/admin/update/cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('取消失败：' + ((j && j.error) || ''));
        return;
      }
      toast('已取消待执行更新');
      await loadAll(true);
    } catch (e) {
      toast('取消更新请求异常');
    }
  }

  async function pushNode(nodeId) {
    toast('正在由本机拉取更新包并推送至远端节点…');
    try {
      const j = await fetch('/api/admin/update/apply', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ pushNodeId: nodeId }),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('推送更新失败：' + ((j && j.error) || ''));
        return;
      }
      toast(`已推送 ${j.appliedTag}，目标节点将在任务空闲后热更新`);
      await loadAll(true);
    } catch (e) {
      toast('推送更新请求异常');
    }
  }

  async function rollbackNode(nodeId, snapshotName) {
    if (!window.confirm(`确定将节点回滚到快照「${snapshotName}」并在空闲后热重启吗？`)) return;
    try {
      const j = await fetch(`${nodeApiPrefix(nodeId)}/admin/update/rollback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ snapshot: snapshotName }),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('回滚失败：' + ((j && j.error) || ''));
        return;
      }
      toast('已调度回滚并在空闲后热重启');
      await loadAll(true);
    } catch (e) {
      toast('回滚请求异常');
    }
  }

  function collectFormPayload(clearToken) {
    const repo = ((document.getElementById('updRepo') || {}).value || '').trim();
    const scheduleTime = ((document.getElementById('updSchedTime') || {}).value || '04:00').trim();
    const idleGraceS = Number((document.getElementById('updGrace') || {}).value || 15);
    const interval = Number((document.getElementById('updInterval') || {}).value || 1440);
    const autoUpdate = !!(document.getElementById('updAutoSwitch') || {}).checked;
    const includePrerelease = !!(document.getElementById('updPreRel') || {}).checked;
    const tok = ((document.getElementById('updToken') || {}).value || '').trim();

    const payload = {
      repo,
      autoUpdate,
      checkEnabled: autoUpdate,
      autoInstall: autoUpdate,
      scheduleTime,
      idleGraceS,
      checkIntervalMin: interval,
      includePrerelease,
    };
    if (clearToken) payload.clearToken = true;
    else if (tok) payload.githubToken = tok;
    return payload;
  }

  async function saveConfig(clearToken) {
    const payload = collectFormPayload(clearToken);
    try {
      const j = await fetch('/api/admin/update/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('保存失败：' + ((j && j.error) || ''));
        return;
      }
      toast('更新设置已保存');
      await loadAll(true);
    } catch (e) {
      toast('保存设置异常');
    }
  }

  async function onAutoToggle(enabled) {
    const payload = collectFormPayload(false);
    payload.autoUpdate = !!enabled;
    payload.checkEnabled = !!enabled;
    payload.autoInstall = !!enabled;
    try {
      const j = await fetch('/api/admin/update/config', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('切换失败：' + ((j && j.error) || ''));
        await loadAll(true);
        return;
      }
      toast(enabled ? `已开启每日自动更新（${payload.scheduleTime}，避让活跃任务）` : '已关闭自动更新');
      await loadAll(true);
    } catch (e) {
      toast('保存自动更新开关失败');
    }
  }

  function openModalForUpdate() {
    if (window.openModal) window.openModal('updateModal');
    if (!allData) {
      render();
      fetch('/api/admin/update/status')
        .then((r) => r.json())
        .then((j) => {
          if (j && j.ok && !allData) {
            allData = { ok: true, nodes: [{ id: 'local', name: '本机', remote: false, online: true, supported: true, ...j }] };
            render();
          }
        })
        .catch(() => {});
    } else {
      render();
    }
    loadAll(true);
  }

  function init() {
    fetch('/api/admin/update/status')
      .then((r) => r.json())
      .then((j) => {
        if (j && j.ok) syncDot(!!(j.updateAvailable || j.state === 'waiting_idle'));
      })
      .catch(() => {});
  }

  window.BridgeUpdater = {
    init,
    openModal: openModalForUpdate,
    loadAll,
    checkAll,
    applyNode,
    cancelNode,
    pushNode,
    rollbackNode,
    saveConfig,
    onAutoToggle,
    syncDot,
  };
})();
