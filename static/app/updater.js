(function () {
  'use strict';

  let allData = null;
  let busy = false;
  let pollTimer = null;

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
    if (!n.online) return { cls: 'bad', text: '节点离线' };
    if (!n.supported) return { cls: 'warn', text: '旧版本节点' };
    const st = n.state || 'idle';
    if (st === 'waiting_idle') {
      const cnt = (n.waitingTurns || []).length;
      return {
        cls: 'warn',
        text: cnt > 0 ? `避让等待中 (${cnt} 个任务)` : '等待空闲缓冲后重启…',
      };
    }
    if (st === 'pending_restart') return { cls: 'warn', text: '已替换代码，热重启中…' };
    if (st === 'checking') return { cls: 'accent', text: '检查更新中…' };
    if (st === 'downloading') return { cls: 'accent', text: '下载安装包中…' };
    if (st === 'verifying' || st === 'applying') return { cls: 'accent', text: '校验预检安装中…' };
    if (st === 'rolled_back') return { cls: 'bad', text: '启动自检失败已自动回滚' };
    if (n.updateAvailable) return { cls: 'accent', text: `有新版 v${(n.latest && n.latest.version) || ''}` };
    if (st === 'verified') return { cls: 'ok', text: '已更新并自检通过' };
    if (st === 'error') return { cls: 'bad', text: '检查/更新失败' };
    if (st === 'up_to_date') return { cls: 'ok', text: '已是最新' };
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
          acts += `<button type="button" class="ab-btn warn" style="padding:5px 12px;font-size:12px" onclick="BridgeUpdater.cancelNode('${esc(n.id)}')">取消等待</button>`;
        } else if (!isGit && n.updateAvailable && !isActiveState(st)) {
          acts += `<button type="button" class="ab-btn-primary" style="padding:5px 12px;font-size:12px" onclick="BridgeUpdater.applyNode('${esc(n.id)}')">立即更新</button>`;
        }
        if (n.remote && (n.updateAvailable || !n.latest) && !isActiveState(st)) {
          acts += `<button type="button" class="ab-btn" style="padding:5px 11px;font-size:12px" title="由本机拉取 GitHub 更新包并通过 Tailscale 推送安装" onclick="BridgeUpdater.pushNode('${esc(n.id)}')">经本机推送更新</button>`;
        }
        if (!isGit && snaps.length && !isActiveState(st)) {
          acts += `<button type="button" class="ab-btn" style="padding:5px 11px;font-size:12px" title="回滚到 ${esc(snaps[0].name)}" onclick="BridgeUpdater.rollbackNode('${esc(n.id)}','${esc(snaps[0].name)}')">回滚 (${esc(snaps[0].version || '上一版')})</button>`;
        }
      } else if (n.remote && n.online && !n.supported) {
        acts += `<span style="font-size:11.5px;color:var(--ink-muted)">需先在该节点运行一次 deploy.ps1 接入自动更新</span>`;
      }

      const modeHint = isGit
        ? '<span class="upd-pill muted">Git 源码目录（自动更新保护跳过）</span>'
        : '<span class="upd-pill muted">运行目录（支持自动热更新）</span>';

      const waitTurns = n.waitingTurns || [];
      const waitHint = st === 'waiting_idle' && waitTurns.length
        ? `<div class="upd-wait-info">正在避让活跃任务：${waitTurns.map((t) => `${esc(t.agent)}:${esc(String(t.id || '').slice(0, 8))}`).join(' · ')}，全部结束后自动热更新</div>`
        : '';

      const nextStr = n.nextCheckMs ? ` · 下次自动检查：${fmtTime(n.nextCheckMs)}` : '';

      return (
        `<div class="upd-node-card">` +
        `<div class="upd-node-head">` +
        `<div><strong>${esc(n.name || n.id)}</strong> <span style="font-size:11.5px;color:var(--ink-muted)">${n.remote ? '远端节点' : '当前节点'}</span></div>` +
        `<span class="upd-pill ${badge.cls}">${esc(badge.text)}</span>` +
        `</div>` +
        `<div class="upd-ver-row">` +
        `<span>当前版本：<b>${esc(curV)}</b></span>` +
        `<span>最新版本：<b>${esc(latV)}</b></span>` +
        `<span>最近检查：${esc(fmtTime(n.lastCheckMs))}${esc(nextStr)}</span>` +
        `</div>` +
        waitHint +
        `<div class="upd-node-foot">${modeHint}<div class="upd-node-acts">${acts}</div></div>` +
        (n.lastError ? `<div class="upd-err">${esc(n.lastError)}</div>` : '') +
        `</div>`
      );
    }).join('');

    const primary = nodes.find((n) => !n.remote) || nodes[0] || {};
    const lat = primary.latest || (nodes.find((n) => n.latest) || {}).latest;
    const relHtml = lat ? (
      `<div class="upd-section">` +
      `<div class="upd-sec-title">最新 GitHub Release：${esc(lat.tag)} ${lat.htmlUrl ? `<a href="${esc(lat.htmlUrl)}" target="_blank" rel="noopener">在 GitHub 查看 ↗</a>` : ''}</div>` +
      (lat.asset ? `<div style="font-size:12px;color:var(--ink-muted);margin-bottom:6px">安装包：<code>${esc(lat.asset.name)}</code> (${Math.round((lat.asset.size || 0) / 1024)} KB)</div>` : '') +
      (lat.body ? `<pre class="upd-notes">${esc(lat.body)}</pre>` : '') +
      `</div>`
    ) : '';

    const cfg = primary.config || {};
    const autoOn = cfg.autoUpdate !== undefined ? !!cfg.autoUpdate : !!(cfg.checkEnabled && cfg.autoInstall);
    const cfgHtml = (
      `<div class="upd-section">` +
      `<div class="upd-sec-title">自动更新设置（当前节点）<span style="font-weight:400;font-size:11.5px;color:var(--ink-muted)">认证源：${esc(tokenSrcLabel(cfg.tokenSource))}</span></div>` +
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
      `<div class="ab-field" style="margin:0"><label for="updToken">GitHub Token（私有仓库无 gh CLI 登录时填写，留空保持当前）</label><input id="updToken" type="password" placeholder="${cfg.hasToken ? '已配置 Token (' + esc(cfg.tokenPreview || '****') + ')，留空保持不变' : 'ghp_... / github_pat_...'}"></div>` +
      `</div>` +
      `</details>` +
      `<div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">` +
      (cfg.tokenSource === 'config' ? `<button type="button" class="ab-btn" onclick="BridgeUpdater.saveConfig(true)">清除已保存 Token</button>` : '') +
      `<button type="button" class="ab-btn-primary" onclick="BridgeUpdater.saveConfig(false)">保存更新设置</button>` +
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
    if (btn) { btn.disabled = true; btn.textContent = '检查中…'; }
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
      if (btn) { btn.disabled = false; btn.textContent = '检查更新'; }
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
    loadAll(false);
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
