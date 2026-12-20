(function () {
  'use strict';

  let allData = null;
  let busy = false;
  let pollTimer = null;
  let loadSeq = 0;

  function ui() { return window.ABUI || {}; }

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
    if (n.runningVersion && n.runningVersion!==n.currentVersion) return {cls:'warn',text:'等待切换'};
    const st = n.state || 'idle';
    if (st === 'waiting_idle') {
      const cnt = (n.waitingTurns || []).length;
      return {
        cls: 'warn',
        text: cnt > 0 ? '等待任务结束' : '等待重启',
      };
    }
    if (st === 'pending_restart') return { cls: 'warn', text: '等待切换' };
    if (st === 'checking') return { cls: 'accent', text: '检查中' };
    if (st === 'downloading') return { cls: 'accent', text: '下载中' };
    if (st === 'verifying' || st === 'applying') return { cls: 'accent', text: '安装中' };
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
      body.innerHTML = ui().emptyState({ title: '加载版本与更新状态中…' });
      return;
    }

    const nodes = allData.nodes || [];
    const anyAlert = nodes.some((n) => n.online && n.supported && (n.updateAvailable || n.state === 'waiting_idle'));
    syncDot(anyAlert);

    const cardsHtml = nodes.map((n) => {
      const badge = stateLabel(n);
      const curV = n.runningVersion || n.currentVersion ? `v${n.runningVersion || n.currentVersion}` : '未知';
      const latV = n.latest && n.latest.version ? `v${n.latest.version}` : '—';
      const isGit = !!n.isGitCheckout;
      const st = n.state || 'idle';

      let acts = '';
      if (n.online && n.supported && (!n.runningVersion || n.runningVersion===n.currentVersion)) {
        if (st === 'waiting_idle') {
          acts += ui().iconButton({ variant: 'warn', icon: 'cancelCircle', iconSize: 15, title: '取消等待更新', ariaLabel: '取消等待更新', onclick: `BridgeUpdater.cancelNode('${esc(n.id)}')` });
        } else if (!isGit && n.updateAvailable && !isActiveState(st)) {
          acts += ui().iconButton({ variant: 'primary', icon: 'download', iconSize: 15, strokeWidth: 2.1, title: `立即更新至 ${latV}`, ariaLabel: '立即更新', onclick: `BridgeUpdater.applyNode('${esc(n.id)}')` });
        }
        if (n.remote && (n.updateAvailable || !n.latest) && !isActiveState(st)) {
          acts += ui().iconButton({ variant: 'accent', icon: 'push', iconSize: 15, title: '经本机拉取并推送至此节点', ariaLabel: '推送更新', onclick: `BridgeUpdater.pushNode('${esc(n.id)}')` });
        }
      }

      const unsupportedHint = (n.remote && n.online && !n.supported)
        ? `<span style="font-size:13px;color:var(--ink-muted)">需先在该节点运行 deploy.ps1</span>`
        : '';

      const waitTurns = n.waitingTurns || [];
      const waitHint = st === 'waiting_idle' && waitTurns.length
        ? `<div class="upd-wait-info">正在避让活跃任务：${waitTurns.map((t) => `${esc(t.agent)}:${esc(String(t.id || '').slice(0, 8))}`).join(' · ')}，全部结束后自动热更新</div>`
        : '';

      const nextStr = n.nextCheckMs ? ` · 下次：${fmtTime(n.nextCheckMs)}` : '';

      return (
        `<div class="upd-node-card">` +
        `<div class="upd-node-head">` +
        `<div class="upd-node-ident">${ui().statusDot(n.online ? 'ok' : 'bad')}<strong>${esc(n.name || n.id)}</strong>${ui().badge({ text: badge.text, variant: badge.cls, pill: true })}</div>` +
        `<div class="upd-node-acts">${acts}</div>` +
        `</div>` +
        `<div class="upd-ver-row">` +
        `<span>当前 <b>${esc(curV)}</b></span>` +
        `<span>最新 <b>${esc(latV)}</b></span>` +
        `<span>${esc(fmtTime(n.lastCheckMs))}${esc(nextStr)}</span>` +
        (isGit ? ui().badge({ text: 'Git 源码', variant: 'muted', pill: true }) : '') +
        unsupportedHint +
        `</div>` +
        waitHint +
        (n.lastError ? `<div class="upd-err">${esc(n.lastError)}</div>` : '') +
        `</div>`
      );
    }).join('');

    const primary = nodes.find((n) => !n.remote) || nodes[0] || {};
    const lat = primary.latest;
    const relHtml = lat ? (
      `<div class="upd-section">` +
      `<div class="upd-sec-title"><span>Release ${esc(lat.tag)}</span>${lat.htmlUrl ? ui().iconButton({ tag: 'a', size: 'sm', icon: 'github', iconSize: 15, href: lat.htmlUrl, target: '_blank', rel: 'noopener', title: '在 GitHub 查看 Release', ariaLabel: 'GitHub Release' }) : ''}</div>` +
      (lat.asset ? `<div style="font-size:13px;color:var(--ink-muted);margin-bottom:6px">安装包：<code>${esc(lat.asset.name)}</code> (${Math.round((lat.asset.size || 0) / 1024)} KB)</div>` : '') +
      (lat.body ? `<pre class="upd-notes">${esc(lat.body)}</pre>` : '') +
      `</div>`
    ) : '';

    const cfg = primary.config || {};
    const autoOn = cfg.autoUpdate !== undefined ? !!cfg.autoUpdate : !!(cfg.checkEnabled && cfg.autoInstall);
    const daily=cfg.scheduleMode?cfg.scheduleMode==='daily':cfg.checkIntervalMin>=1440;
    const cfgHtml = (
      `<div class="upd-section">` +
      `<div class="upd-sec-title"><span>自动更新 · ${esc(primary.name || '本机')}</span><span style="font-weight:400;font-size:13px;color:var(--ink-muted)">认证源：${esc(tokenSrcLabel(cfg.tokenSource))}</span></div>` +
      `<div class="upd-form">` +
      ui().switchRow({
        id: 'updAutoSwitch',
        title: '自动更新',
        desc: '按计划检查更新。等待所有任务结束并经过空闲缓冲后安装',
        checked: autoOn,

      }) +
      `<label class="wm-chk"><input id="updPreRel" type="checkbox"${cfg.includePrerelease ? ' checked' : ''}><span>包含预发布版本，可能不稳定</span></label>` +
      `<div class="upd-form-grid-3">` +
      `<div class="ab-field" style="margin:0"><label for="updRepo">GitHub 仓库 (owner/repo)</label><input id="updRepo" type="text" value="${esc(cfg.repo || 'liuminxin45/agent-bridge')}"></div>` +
        `<div class="ab-field"><label for="updPlan">检查方式 · ${esc(cfg.timezone || '设备本地时间')}</label><select id="updPlan"><option value="daily"${daily?' selected':''}>每日定时</option><option value="interval"${daily?'':' selected'}>按间隔</option></select></div>` +
      `<div class="ab-field" style="margin:0"><label for="updSchedTime">每日检查时间</label><input id="updSchedTime" type="time" value="${esc(cfg.scheduleTime || '04:00')}"></div>` +
      `<div class="ab-field" style="margin:0"><label for="updInterval">检查间隔（分钟）</label><input id="updInterval" type="number" min="5" max="10080" value="${esc(cfg.checkIntervalMin || 1440)}"></div>` +
      `<div class="ab-field" style="margin:0"><label for="updGrace">空闲缓冲 (秒)</label><input id="updGrace" type="number" min="3" max="300" value="${esc(cfg.idleGraceS != null ? cfg.idleGraceS : 15)}"></div>` +
      `</div>` +
      `<details class="wm-adv" style="margin-top:4px">` +
      `<summary>高级选项与私有仓库鉴权</summary>` +
      `<div class="wm-adv-body">` +
      `<div class="ab-field" style="margin:0"><label for="updToken">GitHub Token（私有仓库无 gh CLI 登录时填写，留空保持当前）</label><div style="display:flex;gap:6px;align-items:center"><input id="updToken" autocomplete="new-password" type="password" style="flex:1;min-width:0" placeholder="${cfg.hasToken ? '已配置 Token (' + esc(cfg.tokenPreview || '****') + ')，留空保持不变' : 'ghp_... / github_pat_...'}">${cfg.tokenSource === 'config' ? ui().iconButton({ variant: 'danger', icon: 'trash', iconSize: 14, title: '清除已保存 Token', ariaLabel: '清除 Token', onclick: 'BridgeUpdater.saveConfig(true)' }) : ''}</div></div>` +
      `</div>` +
      `</details>` +
      `<div style="display:flex;justify-content:flex-end;gap:8px;margin-top:4px">` +
      `<button type="button" class="ab-btn primary" id="updSubmit" onclick="BridgeUpdater.saveConfig(false)">保存设置</button>` +
      `</div>` +
      `</div>` +
      `</div>`
    );

    const editing=body.querySelector('.upd-form');
    if (editing && (editing.dataset.dirty==='true' || editing.contains(document.activeElement))) {
      body.querySelector('.upd-nodes').innerHTML = cardsHtml;
    } else {
      body.innerHTML = `<div class="upd-nodes">${cardsHtml}</div>${relHtml}${primary.remote || !primary.config ? '' : cfgHtml}`;
      const form=body.querySelector('.upd-form');
      if (form) {
        const field=id=>document.getElementById(id);
        const note=document.createElement('p');
        note.role='status'; note.id='updPreview';
        field('updSubmit').parentElement.before(note);
        const preview=()=>{
          const daily=field('updPlan').value==='daily';
          const time=field('updSchedTime'), interval=field('updInterval');
          for (const input of [time,interval]) {
            input.disabled=daily!==(input===time);
            input.parentElement.hidden=input.disabled;
            input.required=true;
          }
          field('updGrace').required=true;
          const now=Date.now();
          let next;
          if (daily && time.value && /^UTC[+-]\d{4}$/.test(cfg.timezone||'')) {
            const zone=cfg.timezone, offset=(+zone.slice(4,6)*60 + +zone.slice(6))*(zone[3]==='-'?-1:1)*60000;
            const local=new Date(now+offset), [h,m]=time.value.split(':').map(Number);
            next=local.setUTCHours(h,m,0,0)-offset;
            if(next<=now) next+=86400000;
            if(primary.lastCheckMs && now-primary.lastCheckMs>=86400000) next=now+60000;
          } else if (!daily && interval.checkValidity()) {
            next=primary.lastCheckMs?Math.max(now+15000,primary.lastCheckMs+interval.valueAsNumber*60000):now+60000;
          }
          note.textContent=!field('updAutoSwitch').checked?'自动更新已关闭，保存后生效。':
            next?'预计下次检查（浏览器本地时间）'+fmtTime(next):'请核对目标设备上的检查时间。';
        };
        preview();
        form.oninput=()=>{form.dataset.dirty='true';preview();};
        form.onchange=form.oninput;
      }
    }
    schedulePollIfNeeded();
  }

  async function loadAll(silent = false) {
    const seq = ++loadSeq;
    if (!silent) render();
    try {
      const j = await fetch('/api/admin/update/all').then((r) => r.json());
      if (seq !== loadSeq) return;
      if (j && j.ok) {
        allData = j;
        const anyAlert = (j.nodes || []).some((n) => n.online && n.supported && (n.updateAvailable || n.state === 'waiting_idle'));
        syncDot(anyAlert);
        render();
      }
    } catch (e) {
      if (seq === loadSeq && !silent) toast('读取更新状态失败');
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
    const target=allData?.nodes?.find(n=>n.id===nodeId);
    if (!target || !confirm('在 '+(target.name||nodeId)+' 上安装 '+(target.latest?.version||'最新可用版本')+'？任务结束后将重启服务。')) return;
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
    const target=allData?.nodes?.find(n=>n.id===nodeId);
    if (!target || !confirm('在 '+(target.name||nodeId)+' 上从本机推送并安装 '+(target.latest?.version||'最新可用版本')+'？任务结束后将重启服务。')) return;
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

  function collectFormPayload(clearToken) {
    const repo = ((document.getElementById('updRepo') || {}).value || '').trim();
    const scheduleTime = ((document.getElementById('updSchedTime') || {}).value || '04:00').trim();
    const idleGraceS = document.getElementById('updGrace').valueAsNumber;
    const scheduleMode = document.getElementById('updPlan').value;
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
      scheduleMode,
      checkIntervalMin: scheduleMode==='daily'?1440:interval,
      includePrerelease,
    };
    if (clearToken) return {clearToken:true};
    else if (tok) payload.githubToken = tok;
    return payload;
  }

  async function saveConfig(clearToken) {
    const form=document.querySelector('#updateModal .upd-form');
    if(!form || form.inert) return;
    for(const el of form.querySelectorAll('input')) if(!el.reportValidity())return;
    if(clearToken && !confirm('清除本机保存的 GitHub 凭据？')) return;
    const payload = collectFormPayload(clearToken);
    if(!clearToken && !/^[\w.-]+\/[\w.-]+$/.test(payload.repo)){
      document.getElementById('updPreview').textContent='请填写 owner/repo 格式的仓库名';
      document.getElementById('updRepo').focus(); return;
    }
    form.inert=true;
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
      form.dataset.dirty='false';
      form.querySelector('#updToken').value='';
      toast('更新设置已保存');
      await loadAll(true);
    } catch (e) {
      toast('保存设置异常');
    } finally { form.inert=false; }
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
    saveConfig,
    syncDot,
  };
})();
