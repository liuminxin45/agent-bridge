(function () {
  'use strict';

  const MAX_LIVE_TABS = 6;
  const ICO_APPS = '<svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>';
  const ICO_PLUS = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>';
  const ICO_EXT = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>';
  const ICO_EDIT = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  const ICO_DEL = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const ICO_CLOSE_SM = '<svg viewBox="0 0 24 24" width="11" height="11" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const MONO_GRADIENTS = [
    ['#1a73e8', '#0b57d0'],
    ['#0f9d58', '#0b8043'],
    ['#6750a4', '#4f378b'],
    ['#e37400', '#b06000'],
    ['#00897b', '#00695c'],
    ['#c5221f', '#a50e0e'],
    ['#3949ab', '#283593'],
  ];

  let nodesData = [];
  let loadedOnce = false;
  let loading = false;
  let filterNode = 'all';
  let searchQ = '';
  let activeTabKey = '';
  let viewMode = 'home'; // 'home' | 'viewer'
  let editingTarget = null; // { nodeId, mount } | null
  let isFullscreen = false;
  const openTabs = new Map(); // `${nodeId}:${mountId}` -> tabObj

  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }
  function toast(m) { if (app().toast) app().toast(m); }

  function tabKey(nodeId, mountId) {
    return `${nodeId || 'local'}:${mountId}`;
  }

  function nodeApiPrefix(nodeId) {
    return (!nodeId || nodeId === 'local') ? '/api' : ('/api/n/' + encodeURIComponent(nodeId));
  }

  function splitEntryPath(rawUrl) {
    try {
      const u = new URL(rawUrl);
      return (u.pathname || '/') + (u.search || '') + (u.hash || '');
    } catch (e) {
      return '/';
    }
  }

  function embedPrefix(nodeId, mountId) {
    return (!nodeId || nodeId === 'local')
      ? `/p/${encodeURIComponent(mountId)}`
      : `/n/${encodeURIComponent(nodeId)}/p/${encodeURIComponent(mountId)}`;
  }

  function embedStartUrl(nodeId, mount) {
    const ep = splitEntryPath(mount.url);
    return embedPrefix(nodeId, mount.id) + (ep.startsWith('/') ? ep : '/' + ep);
  }

  function findNodeObj(nodeId) {
    const fromData = nodesData.find((n) => n.id === nodeId);
    if (fromData) return fromData;
    const list = app().getNodeList ? app().getNodeList() : [];
    return list.find((n) => n.id === nodeId) || null;
  }

  function directNodeUrl(nodeId, mount, livePath) {
    const n = findNodeObj(nodeId);
    const origin = (n && n.url) ? n.url.replace(/\/+$/, '') : location.origin;
    let sub = '';
    if (livePath && livePath.startsWith('/')) {
      const relPrefix = `/n/${encodeURIComponent(nodeId)}/p/`;
      const rawPrefix = `/n/${nodeId}/p/`;
      if (livePath.startsWith(relPrefix)) sub = '/p/' + livePath.slice(relPrefix.length);
      else if (livePath.startsWith(rawPrefix)) sub = '/p/' + livePath.slice(rawPrefix.length);
      else if (livePath.startsWith('/p/')) sub = livePath;
    }
    if (!sub) {
      const ep = splitEntryPath(mount.url);
      sub = `/p/${encodeURIComponent(mount.id)}${ep.startsWith('/') ? ep : '/' + ep}`;
    }
    return origin + sub;
  }

  function hostSummary(rawUrl) {
    try {
      const u = new URL(rawUrl);
      const p = (u.pathname && u.pathname !== '/') ? u.pathname : '';
      return u.host + p;
    } catch (e) {
      return rawUrl || '';
    }
  }

  function monoColors(str) {
    let h = 0;
    const s = String(str || 'A');
    for (let i = 0; i < s.length; i++) h = ((h * 31) + s.charCodeAt(i)) >>> 0;
    return MONO_GRADIENTS[h % MONO_GRADIENTS.length];
  }

  function findMount(nodeId, mountId) {
    const n = nodesData.find((x) => x.id === nodeId);
    if (!n || !Array.isArray(n.mounts)) return null;
    return n.mounts.find((m) => m.id === mountId) || null;
  }

  function syncViews() {
    const home = document.getElementById('webHomeView');
    const viewer = document.getElementById('webViewerView');
    const pane = document.getElementById('webPane');
    if (home) home.style.display = viewMode === 'home' ? 'flex' : 'none';
    if (viewer) viewer.style.display = viewMode === 'viewer' ? 'flex' : 'none';
    if (pane) pane.classList.toggle('fullscreen', isFullscreen && viewMode === 'viewer');
    const fsBtn = document.getElementById('webFsBtn');
    if (fsBtn) fsBtn.classList.toggle('active', isFullscreen);
  }

  function renderNodeFilter() {
    const box = document.getElementById('webNodeFilter');
    if (!box) return;
    if (nodesData.length <= 1) {
      box.style.display = 'none';
      box.innerHTML = '';
      return;
    }
    box.style.display = 'flex';
    const totalCount = nodesData.reduce((acc, n) => acc + ((n.mounts && n.mounts.length) || 0), 0);
    const pills = [
      `<button type="button" class="web-filter-chip${filterNode === 'all' ? ' active' : ''}" onclick="BridgeMounts.setFilter('all')">全部节点 <span>${totalCount}</span></button>`,
    ];
    nodesData.forEach((n) => {
      const cnt = (n.mounts && n.mounts.length) || 0;
      const stDot = n.online ? (n.supported ? 'ok' : 'warn') : 'bad';
      const tip = !n.online ? '节点离线' : (!n.supported ? '节点版本较旧，尚未支持应用' : '在线');
      pills.push(
        `<button type="button" class="web-filter-chip${filterNode === n.id ? ' active' : ''}" title="${esc(tip)}" onclick="BridgeMounts.setFilter('${esc(n.id)}')">` +
        `<span class="health-dot ${stDot}"></span>` +
        `<span>${esc(n.name || n.id)}</span>` +
        `<span>${cnt}</span>` +
        `</button>`
      );
    });
    box.innerHTML = pills.join('');
  }

  function renderGrid() {
    const host = document.getElementById('webMountsGrid');
    if (!host) return;
    renderNodeFilter();

    if (loading && !loadedOnce) {
      host.innerHTML = '<div class="side-empty">正在聚合各节点应用…</div>';
      return;
    }

    const q = searchQ.toLowerCase();
    const cards = [];
    const multiNode = nodesData.length > 1;
    const unsupportedOfflineNotes = [];

    nodesData.forEach((n) => {
      if (filterNode !== 'all' && n.id !== filterNode) return;
      if (!n.online) {
        unsupportedOfflineNotes.push(`${n.name || n.id}（当前离线）`);
        return;
      }
      if (!n.supported) {
        unsupportedOfflineNotes.push(`${n.name || n.id}（需更新部署以支持应用）`);
        return;
      }
      (n.mounts || []).forEach((m) => {
        const hay = `${m.name || ''} ${m.url || ''} ${m.group || ''} ${m.id || ''} ${n.name || ''}`.toLowerCase();
        if (q && !hay.includes(q)) return;
        cards.push({ node: n, mount: m });
      });
    });

    if (!cards.length) {
      const note = unsupportedOfflineNotes.length
        ? `<div class="web-empty-note">提示：${esc(unsupportedOfflineNotes.join('、'))}</div>`
        : '';
      if (q) {
        host.innerHTML = `<div class="web-empty"><div>未找到匹配 “${esc(searchQ)}” 的应用</div>${note}</div>`;
      } else {
        host.innerHTML =
          `<div class="web-empty">` +
          `<div class="web-empty-ico">${ICO_APPS}</div>` +
          `<div class="web-empty-title">还没有添加任何应用</div>` +
          `<div class="web-empty-sub">添加本地开发服务（如 <code>http://127.0.0.1:8188</code>）、路由器/NAS 内网面板，或需经节点网络访问的公网页面，即可在任意 Tailscale 设备内嵌打开。</div>` +
          note +
          `<button type="button" class="icon-btn tonal" title="添加应用" aria-label="添加应用" onclick="BridgeMounts.openModal()">${ICO_PLUS}</button>` +
          `</div>`;
      }
      return;
    }

    // Group cards by mount.group (ungrouped first or grouped nicely)
    const groups = new Map();
    cards.forEach((item) => {
      const g = (item.mount.group || '').trim() || '全部应用';
      if (!groups.has(g)) groups.set(g, []);
      groups.get(g).push(item);
    });
    const showGroupHeaders = groups.size > 1 || (groups.size === 1 && !groups.has('全部应用'));

    const sectionsHtml = [];
    groups.forEach((items, gName) => {
      const cardsHtml = items.map(({ node, mount }) => {
        const key = tabKey(node.id, mount.id);
        const isLive = openTabs.has(key);
        const fav = `${embedPrefix(node.id, mount.id)}/favicon.ico`;
        const letter = esc((mount.name || mount.id || '?').trim().charAt(0).toUpperCase());
        const [c1, c2] = monoColors(mount.id + mount.name);
        const nodeChip = multiNode
          ? `<span class="web-card-node">${esc(node.name || node.id)}</span>`
          : '';
        const flags = [];
        if (mount.useSystemProxy) flags.push('系统代理');
        if (!mount.proxyExternal) flags.push('仅站内');
        const subMeta = [hostSummary(mount.url), ...flags].filter(Boolean).join(' · ');

        return (
          `<div class="web-card${isLive ? ' is-open' : ''}" role="button" tabindex="0" onclick="BridgeMounts.openTab('${esc(node.id)}','${esc(mount.id)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();BridgeMounts.openTab('${esc(node.id)}','${esc(mount.id)}');}">` +
          `<div class="web-card-top">` +
          `<div class="web-card-ico">` +
          `<img src="${esc(fav)}" alt="" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='flex'">` +
          `<span class="web-card-mono" style="display:none;background:linear-gradient(135deg,${c1},${c2})">${letter}</span>` +
          `</div>` +
          `<div class="web-card-acts" onclick="event.stopPropagation()">` +
          `<button type="button" class="icon-btn sm" title="新标签直连打开" aria-label="新标签直连" onclick="BridgeMounts.openCardExternal('${esc(node.id)}','${esc(mount.id)}')">${ICO_EXT}</button>` +
          `<button type="button" class="icon-btn sm" title="编辑" aria-label="编辑" onclick="BridgeMounts.openModal('${esc(node.id)}','${esc(mount.id)}')">${ICO_EDIT}</button>` +
          `<button type="button" class="icon-btn sm danger" title="删除" aria-label="删除" onclick="BridgeMounts.removeMount('${esc(node.id)}','${esc(mount.id)}')">${ICO_DEL}</button>` +
          `</div>` +
          `</div>` +
          `<div class="web-card-title">${esc(mount.name || mount.id)}${isLive ? '<span class="web-live-dot" title="标签页运行中"></span>' : ''}</div>` +
          `<div class="web-card-url" title="${esc(mount.url)}">${esc(subMeta)}</div>` +
          `<div class="web-card-foot">${nodeChip}<span class="web-card-id">/p/${esc(mount.id)}</span></div>` +
          `</div>`
        );
      }).join('');

      sectionsHtml.push(
        `<section class="web-group">` +
        (showGroupHeaders ? `<div class="web-group-title">${esc(gName)} <span>${items.length}</span></div>` : '') +
        `<div class="web-grid">${cardsHtml}</div>` +
        `</section>`
      );
    });

    if (unsupportedOfflineNotes.length) {
      sectionsHtml.push(`<div class="web-empty-note" style="margin-top:8px">其他节点：${esc(unsupportedOfflineNotes.join('、'))}</div>`);
    }

    host.innerHTML = sectionsHtml.join('');
  }

  function renderViewerBar() {
    const strip = document.getElementById('webTabStrip');
    const pathBadge = document.getElementById('webPathBadge');
    if (strip) {
      const items = Array.from(openTabs.values());
      strip.innerHTML = items.map((t) => {
        const on = t.key === activeTabKey;
        const label = t.liveTitle || t.mount.name || t.mount.id;
        const nodePrefix = nodesData.length > 1 ? `${t.nodeName} · ` : '';
        return (
          `<div class="web-tab${on ? ' active' : ''}" onclick="BridgeMounts.activateTab('${esc(t.key)}')">` +
          `<span class="web-tab-lbl" title="${esc(nodePrefix + label)}">${esc(nodePrefix + label)}</span>` +
          `<button type="button" class="web-tab-x" title="关闭标签" aria-label="关闭" onclick="event.stopPropagation();BridgeMounts.closeTab('${esc(t.key)}')">${ICO_CLOSE_SM}</button>` +
          `</div>`
        );
      }).join('');
    }
    if (pathBadge) {
      const active = openTabs.get(activeTabKey);
      if (active) {
        const pref = embedPrefix(active.nodeId, active.mount.id);
        let displaySub = active.livePath || '/';
        if (displaySub.startsWith(pref)) displaySub = displaySub.slice(pref.length) || '/';
        pathBadge.textContent = displaySub;
        pathBadge.style.display = 'inline-flex';
      } else {
        pathBadge.style.display = 'none';
      }
    }
  }

  function activateTabInternal(key, pushHistory = true) {
    const tab = openTabs.get(key);
    if (!tab) return;
    activeTabKey = key;
    tab.lastUsed = Date.now();
    viewMode = 'viewer';

    openTabs.forEach((t, k) => {
      if (t.iframe) t.iframe.classList.toggle('active', k === key);
    });

    syncViews();
    renderViewerBar();
    if (pushHistory && app().syncWebHash) {
      app().syncWebHash(tab.nodeId, tab.mount.id, true);
    }
  }

  function evictOldestTabIfNeeded() {
    if (openTabs.size < MAX_LIVE_TABS) return;
    let oldestKey = '';
    let oldestTs = Infinity;
    openTabs.forEach((t, k) => {
      if (k !== activeTabKey && t.lastUsed < oldestTs) {
        oldestTs = t.lastUsed;
        oldestKey = k;
      }
    });
    if (oldestKey) {
      const old = openTabs.get(oldestKey);
      if (old && old.iframe && old.iframe.parentNode) {
        old.iframe.parentNode.removeChild(old.iframe);
      }
      openTabs.delete(oldestKey);
    }
  }

  async function load(force = false) {
    if (loading && !force) return;
    loading = true;
    const btn = document.getElementById('webRefreshBtn');
    if (btn) btn.classList.add('spinning');
    if (!loadedOnce) renderGrid();
    try {
      const j = await fetch('/api/mounts/all').then((r) => r.json());
      if (j && j.ok && Array.isArray(j.nodes)) {
        nodesData = j.nodes;
        loadedOnce = true;
      }
    } catch (e) {
      if (!loadedOnce) toast('加载应用列表失败');
    } finally {
      loading = false;
      if (btn) setTimeout(() => btn.classList.remove('spinning'), 250);
      renderGrid();
      renderViewerBar();
    }
  }

  function openTab(nodeId, mountId, pushHistory = true) {
    const nid = nodeId || 'local';
    const m = findMount(nid, mountId);
    if (!m) {
      toast('未找到该应用');
      viewMode = 'home';
      syncViews();
      renderGrid();
      return;
    }
    const key = tabKey(nid, m.id);
    let tab = openTabs.get(key);
    if (!tab) {
      evictOldestTabIfNeeded();
      const host = document.getElementById('webFrameHost');
      if (!host) return;
      const src = embedStartUrl(nid, m);
      const iframe = document.createElement('iframe');
      iframe.className = 'web-frame';
      iframe.src = src;
      iframe.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen');
      iframe.addEventListener('load', () => {
        try {
          const loc = iframe.contentWindow.location;
          if (loc && loc.pathname) {
            tab.livePath = loc.pathname + loc.search + loc.hash;
          }
          const t = iframe.contentDocument && iframe.contentDocument.title;
          if (t) tab.liveTitle = String(t).slice(0, 60);
          if (tab.key === activeTabKey) renderViewerBar();
        } catch (e) {}
      });
      host.appendChild(iframe);
      const nObj = findNodeObj(nid);
      tab = {
        key,
        nodeId: nid,
        nodeName: (nObj && nObj.name) || nid,
        mount: m,
        iframe,
        src,
        liveTitle: m.name || m.id,
        livePath: src,
        lastUsed: Date.now(),
      };
      openTabs.set(key, tab);
    } else {
      tab.mount = m;
    }
    activateTabInternal(key, pushHistory);
  }

  function closeTab(key) {
    const tab = openTabs.get(key);
    if (!tab) return;
    if (tab.iframe && tab.iframe.parentNode) {
      tab.iframe.parentNode.removeChild(tab.iframe);
    }
    openTabs.delete(key);
    if (activeTabKey === key) {
      activeTabKey = '';
      let nextTab = null;
      openTabs.forEach((t) => {
        if (!nextTab || t.lastUsed > nextTab.lastUsed) nextTab = t;
      });
      if (nextTab) {
        activateTabInternal(nextTab.key, true);
      } else {
        showHome(true);
      }
    } else {
      renderViewerBar();
      renderGrid();
    }
  }

  function showHome(pushHistory = true) {
    viewMode = 'home';
    isFullscreen = false;
    syncViews();
    renderGrid();
    if (pushHistory && app().syncWebHash) {
      app().syncWebHash('', '', true);
    }
  }

  async function open(nodeId = '', mountId = '', pushHistory = false) {
    if (!loadedOnce) await load(false);
    if (mountId) {
      const nid = nodeId || 'local';
      if (!findMount(nid, mountId)) await load(true);
      openTab(nid, mountId, pushHistory);
    } else {
      showHome(pushHistory);
    }
  }

  function openModalFor(nodeId = '', mountId = '') {
    const sel = document.getElementById('wmNode');
    const urlInp = document.getElementById('wmUrl');
    const nameInp = document.getElementById('wmName');
    const groupInp = document.getElementById('wmGroup');
    const idInp = document.getElementById('wmId');
    const sysChk = document.getElementById('wmSysProxy');
    const extChk = document.getElementById('wmProxyExt');
    const tlsChk = document.getElementById('wmInsecureTls');
    const testRes = document.getElementById('wmTestResult');
    const titleEl = document.getElementById('wmModalTitle');

    const rawNodes = nodesData.length ? nodesData : (app().getNodeList ? app().getNodeList() : [{ id: 'local', name: '本机' }]);
    const availNodes = rawNodes.filter((n) => !n.remote || n.id === 'local' || n.online !== false);
    const nodes = (!mountId && availNodes.length) ? availNodes : rawNodes;
    const wmField = sel ? sel.closest('.ab-field') : null;
    if (wmField) wmField.style.display = (!mountId && nodes.length <= 1) ? 'none' : '';
    if (sel) {
      sel.innerHTML = nodes.map((n) => `<option value="${esc(n.id)}">${esc(n.name || n.id)}</option>`).join('');
    }
    if (testRes) { testRes.textContent = ''; testRes.className = 'wm-test-res'; }

    if (mountId) {
      const nid = nodeId || 'local';
      const m = findMount(nid, mountId);
      if (!m) { toast('未找到该应用'); return; }
      editingTarget = { nodeId: nid, mount: m };
      if (titleEl) titleEl.textContent = `编辑应用 · ${m.name || m.id}`;
      if (sel) { sel.value = nid; sel.disabled = true; }
      if (urlInp) urlInp.value = m.url || '';
      if (nameInp) nameInp.value = m.name || '';
      if (groupInp) groupInp.value = m.group || '';
      if (idInp) { idInp.value = m.id || ''; idInp.disabled = true; }
      if (sysChk) sysChk.checked = m.useSystemProxy !== false;
      if (extChk) extChk.checked = m.proxyExternal !== false;
      if (tlsChk) tlsChk.checked = m.insecureTls !== false;
    } else {
      editingTarget = null;
      const defNode = (filterNode !== 'all' ? filterNode : (app().getCurNode ? app().getCurNode() : 'local')) || 'local';
      if (titleEl) titleEl.textContent = '添加应用';
      if (sel) {
        sel.disabled = false;
        sel.value = nodes.some((n) => n.id === defNode) ? defNode : nodes[0].id;
      }
      if (urlInp) urlInp.value = '';
      if (nameInp) nameInp.value = '';
      if (groupInp) groupInp.value = '';
      if (idInp) { idInp.value = ''; idInp.disabled = false; }
      if (sysChk) sysChk.checked = true;
      if (extChk) extChk.checked = true;
      if (tlsChk) tlsChk.checked = true;
    }

    if (window.openModal) window.openModal('webMountModal');
    setTimeout(() => { if (urlInp) urlInp.focus(); }, 40);
  }

  async function testModalUrl() {
    const sel = document.getElementById('wmNode');
    const urlInp = document.getElementById('wmUrl');
    const nameInp = document.getElementById('wmName');
    const sysChk = document.getElementById('wmSysProxy');
    const tlsChk = document.getElementById('wmInsecureTls');
    const resEl = document.getElementById('wmTestResult');
    const btn = document.getElementById('wmTestBtn');

    const url = ((urlInp && urlInp.value) || '').trim();
    if (!url) { toast('请先输入目标网页 URL'); return; }
    const nid = (sel && sel.value) || 'local';

    if (btn) { btn.disabled = true; btn.classList.add('spinning'); }
    if (resEl) { resEl.className = 'wm-test-res'; resEl.textContent = '正在从目标节点发起连通性测试…'; }

    try {
      const j = await fetch(`${nodeApiPrefix(nid)}/mounts/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url,
          useSystemProxy: sysChk ? sysChk.checked : true,
          insecureTls: tlsChk ? tlsChk.checked : true,
        }),
      }).then((r) => r.json());

      if (j && j.reachable) {
        const pxDesc = j.viaProxy && j.viaProxy !== 'direct' ? ` · 代理 ${j.viaProxy}` : ' · 直连';
        const titleDesc = j.title ? ` · 《${j.title}》` : '';
        if (resEl) {
          resEl.className = 'wm-test-res ok';
          resEl.textContent = `可达 · HTTP ${j.status} · ${j.ms} ms${pxDesc}${titleDesc}`;
        }
        if (nameInp && !nameInp.value.trim() && j.title) {
          nameInp.value = j.title.slice(0, 60);
        }
      } else {
        if (resEl) {
          resEl.className = 'wm-test-res bad';
          resEl.textContent = `不可达：${(j && j.error) || '连接失败'}`;
        }
      }
    } catch (e) {
      if (resEl) {
        resEl.className = 'wm-test-res bad';
        resEl.textContent = '测试请求异常';
      }
    } finally {
      if (btn) { btn.disabled = false; btn.classList.remove('spinning'); }
    }
  }

  async function saveModal() {
    const sel = document.getElementById('wmNode');
    const urlInp = document.getElementById('wmUrl');
    const nameInp = document.getElementById('wmName');
    const groupInp = document.getElementById('wmGroup');
    const idInp = document.getElementById('wmId');
    const sysChk = document.getElementById('wmSysProxy');
    const extChk = document.getElementById('wmProxyExt');
    const tlsChk = document.getElementById('wmInsecureTls');
    const btn = document.getElementById('wmSaveBtn');

    const nid = editingTarget ? editingTarget.nodeId : ((sel && sel.value) || 'local');
    const url = ((urlInp && urlInp.value) || '').trim();
    if (!url) { toast('请输入目标网页 URL'); return; }

    const payload = {
      url,
      name: ((nameInp && nameInp.value) || '').trim(),
      group: ((groupInp && groupInp.value) || '').trim(),
      useSystemProxy: sysChk ? sysChk.checked : true,
      proxyExternal: extChk ? extChk.checked : true,
      insecureTls: tlsChk ? tlsChk.checked : true,
    };
    if (!editingTarget && idInp && idInp.value.trim()) {
      payload.id = idInp.value.trim();
    }

    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    try {
      const endpoint = editingTarget
        ? `${nodeApiPrefix(nid)}/mounts/${encodeURIComponent(editingTarget.mount.id)}`
        : `${nodeApiPrefix(nid)}/mounts`;
      const method = editingTarget ? 'PATCH' : 'POST';
      const j = await fetch(endpoint, {
        method,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      }).then((r) => r.json());

      if (!j || !j.ok) {
        toast('保存失败：' + ((j && j.error) || '未知错误'));
        return;
      }
      if (window.closeModal) window.closeModal('webMountModal');
      toast(editingTarget ? '应用配置已更新' : '已添加应用');

      const saved = j.mount;
      await load(true);
      if (editingTarget && saved) {
        const key = tabKey(nid, saved.id);
        const tab = openTabs.get(key);
        if (tab) {
          tab.mount = saved;
          const nextSrc = embedStartUrl(nid, saved);
          tab.src = nextSrc;
          tab.liveTitle = saved.name || saved.id;
          if (tab.iframe) tab.iframe.src = nextSrc;
          renderViewerBar();
        }
      }
    } catch (e) {
      toast('保存请求异常');
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '保存'; }
    }
  }

  async function removeMount(nodeId, mountId) {
    const m = findMount(nodeId, mountId);
    const label = m ? (m.name || m.id) : mountId;
    if (!window.confirm(`确定删除应用「${label}」吗？`)) return;
    try {
      const j = await fetch(`${nodeApiPrefix(nodeId)}/mounts/${encodeURIComponent(mountId)}`, {
        method: 'DELETE',
      }).then((r) => r.json());
      if (!j || !j.ok) {
        toast('删除失败：' + ((j && j.error) || ''));
        return;
      }
      toast('已删除应用');
      const key = tabKey(nodeId, mountId);
      if (openTabs.has(key)) closeTab(key);
      await load(true);
    } catch (e) {
      toast('删除请求异常');
    }
  }

  function nav(cmd) {
    const tab = openTabs.get(activeTabKey);
    if (!tab || !tab.iframe) return;
    if (cmd === 'reload') {
      try {
        tab.iframe.contentWindow.location.reload();
        return;
      } catch (e) {
        tab.iframe.src = tab.iframe.src;
        return;
      }
    }
    try {
      if (cmd === 'back') tab.iframe.contentWindow.history.back();
      else if (cmd === 'forward') tab.iframe.contentWindow.history.forward();
    } catch (e) {
      try {
        tab.iframe.contentWindow.postMessage({ type: 'ab_proxy_cmd', cmd }, '*');
      } catch (e2) {}
    }
  }

  function openExternal() {
    const tab = openTabs.get(activeTabKey);
    if (!tab) return;
    const url = directNodeUrl(tab.nodeId, tab.mount, tab.livePath);
    window.open(url, '_blank', 'noopener');
  }

  function copyDirectUrl() {
    const tab = openTabs.get(activeTabKey);
    if (!tab) return;
    const url = directNodeUrl(tab.nodeId, tab.mount, tab.livePath);
    if (app().copyPlainText) app().copyPlainText(url, '直连地址已复制');
  }

  function openCardExternal(nodeId, mountId) {
    const m = findMount(nodeId, mountId);
    if (!m) return;
    window.open(directNodeUrl(nodeId, m, ''), '_blank', 'noopener');
  }

  function toggleFullscreen(force) {
    isFullscreen = typeof force === 'boolean' ? force : !isFullscreen;
    syncViews();
  }

  function editActive() {
    const tab = openTabs.get(activeTabKey);
    if (!tab) return;
    openModalFor(tab.nodeId, tab.mount.id);
  }

  function handleBack() {
    if (isFullscreen) {
      toggleFullscreen(false);
      return true;
    }
    if (viewMode === 'viewer') {
      showHome(true);
      return true;
    }
    return false;
  }

  function getAllMountsForCmd() {
    const items = [];
    nodesData.forEach((n) => {
      if (!n.online || !n.supported) return;
      (n.mounts || []).forEach((m) => {
        items.push({
          nodeId: n.id,
          nodeName: n.name || n.id,
          mount: m,
        });
      });
    });
    return items;
  }

  function init() {
    window.addEventListener('message', (e) => {
      const d = e.data;
      if (!d || d.type !== 'ab_proxy_nav') return;
      let matched = null;
      openTabs.forEach((t) => {
        if (t.iframe && t.iframe.contentWindow === e.source) matched = t;
      });
      if (!matched) return;
      if (d.title) matched.liveTitle = String(d.title).slice(0, 60);
      if (d.path) matched.livePath = String(d.path);
      if (matched.key === activeTabKey) renderViewerBar();
    });
    load(false);
  }

  window.BridgeMounts = {
    init,
    load,
    open,
    openTab,
    activateTab: (key) => activateTabInternal(key, true),
    closeTab,
    showHome,
    openModal: openModalFor,
    testModalUrl,
    saveModal,
    removeMount,
    nav,
    openExternal,
    openCardExternal,
    copyDirectUrl,
    toggleFullscreen,
    editActive,
    handleBack,
    getAllMountsForCmd,
    isFullscreen: () => isFullscreen,
    setFilter: (nid) => { filterNode = nid || 'all'; renderGrid(); },
    onSearch: () => {
      const inp = document.getElementById('webSearchInput');
      searchQ = ((inp && inp.value) || '').trim();
      renderGrid();
    },
  };
})();
