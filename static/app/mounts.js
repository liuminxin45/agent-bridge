(function () {
  'use strict';

  const MAX_LIVE_TABS = 6;
  function ui() { return window.ABUI || {}; }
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
  let searchOpen = false;
  let activeTabKey = '';
  let viewMode = 'home'; // 'home' | 'viewer'
  let editingTarget = null; // { nodeId, mount } | null
  let modalOpenMode = 'direct';
  let isFullscreen = false;
  let activeCardMenuBtn = null;
  let lastTestFixCmd = '';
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

  function isLoopbackHost(host) {
    const h = String(host || '').trim().toLowerCase().replace(/^\[|\]$/g, '');
    return h === 'localhost' || h === '127.0.0.1' || h === '::1' || h === '0.0.0.0' || h.startsWith('127.');
  }

  function getMountOpenMode(mount) {
    return (mount && mount.openMode === 'proxy') ? 'proxy' : 'direct';
  }

  function needsOwnTab(mount) {
    return !!window.BridgeRemote?.isDesktopMount(mount);
  }

  function resolveDirectTargetUrl(nodeId, mount, locObj) {
    const raw = (mount && mount.url) || '';
    if (!raw) return '';
    const refLoc = locObj || window.location;
    try {
      const u = new URL(raw);
      if (isLoopbackHost(u.hostname)) {
        if (!nodeId || nodeId === 'local') {
          if (refLoc && refLoc.hostname) u.hostname = refLoc.hostname;
        } else {
          const n = findNodeObj(nodeId);
          if (n && n.url) {
            const nu = new URL(n.url);
            if (nu.hostname) u.hostname = nu.hostname;
          }
        }
      }
      return u.toString();
    } catch (e) {
      return raw;
    }
  }

  function resolveRemoteProxyDirectUrl(nodeId, mount, livePath) {
    if (!nodeId || nodeId === 'local' || !mount) return '';
    const n = findNodeObj(nodeId);
    if (!n || !n.url) return '';
    const origin = n.url.replace(/\/+$/, '');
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

  function isMixedContentBlocked(targetUrl, locObj) {
    const refLoc = locObj || window.location;
    if (!refLoc || String(refLoc.protocol || '').toLowerCase() !== 'https:') return false;
    try {
      const tu = new URL(targetUrl, refLoc.href || 'https://localhost');
      return tu.protocol.toLowerCase() === 'http:';
    } catch (e) {
      return false;
    }
  }

  function isCrossOriginUrl(targetUrl, locObj) {
    const refLoc = locObj || window.location;
    try {
      const tu = new URL(targetUrl, refLoc.href);
      const refOrigin = refLoc.origin || (refLoc.protocol + '//' + refLoc.host);
      return tu.origin !== refOrigin;
    } catch (e) {
      return true;
    }
  }

  function resolveEmbedPlan(nodeId, mount, locObj) {
    const refLoc = locObj || window.location;
    const nid = nodeId || 'local';
    const configuredMode = getMountOpenMode(mount);
    const directUrl = resolveDirectTargetUrl(nid, mount, refLoc);
    const remoteProxyUrl = (nid !== 'local') ? resolveRemoteProxyDirectUrl(nid, mount, '') : '';
    const localProxyUrl = embedStartUrl(nid, mount);

    if (configuredMode === 'direct' && directUrl) {
      if (!isMixedContentBlocked(directUrl, refLoc)) {
        return {
          src: directUrl,
          configuredMode,
          effectiveMode: 'direct',
          mixedFallback: false,
          remoteDirectProxy: false,
          isCrossOrigin: isCrossOriginUrl(directUrl, refLoc),
        };
      }
      if (remoteProxyUrl && !isMixedContentBlocked(remoteProxyUrl, refLoc)) {
        return {
          src: remoteProxyUrl,
          configuredMode,
          effectiveMode: 'proxy',
          mixedFallback: true,
          remoteDirectProxy: true,
          isCrossOrigin: isCrossOriginUrl(remoteProxyUrl, refLoc),
        };
      }
      return {
        src: localProxyUrl,
        configuredMode,
        effectiveMode: 'proxy',
        mixedFallback: true,
        remoteDirectProxy: false,
        isCrossOrigin: false,
      };
    }

    if (remoteProxyUrl && !isMixedContentBlocked(remoteProxyUrl, refLoc)) {
      return {
        src: remoteProxyUrl,
        configuredMode,
        effectiveMode: 'proxy',
        mixedFallback: false,
        remoteDirectProxy: true,
        isCrossOrigin: isCrossOriginUrl(remoteProxyUrl, refLoc),
      };
    }
    return {
      src: localProxyUrl,
      configuredMode,
      effectiveMode: 'proxy',
      mixedFallback: false,
      remoteDirectProxy: false,
      isCrossOrigin: false,
    };
  }

  function mountFaviconUrl(nodeId, mount) {
    const plan = resolveEmbedPlan(nodeId, mount);
    if (plan.effectiveMode === 'direct') {
      try {
        return new URL(plan.src).origin + '/favicon.ico';
      } catch (e) {}
    }
    if (plan.remoteDirectProxy) {
      const r = resolveRemoteProxyDirectUrl(nodeId, mount, '');
      if (r) {
        try {
          return new URL(r).origin + `/p/${encodeURIComponent(mount.id)}/favicon.ico`;
        } catch (e) {}
      }
    }
    return `${embedPrefix(nodeId, mount.id)}/favicon.ico`;
  }

  function directNodeUrl(nodeId, mount, livePath) {
    if (needsOwnTab(mount)) return mount.url;
    if (getMountOpenMode(mount) === 'direct') {
      return resolveDirectTargetUrl(nodeId, mount) || ((mount && mount.url) || '');
    }
    const remoteDirect = resolveRemoteProxyDirectUrl(nodeId, mount, livePath);
    if (remoteDirect) return remoteDirect;
    const origin = location.origin;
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

  function closeMenus() {
    ['webHomeMorePop', 'webViewerMorePop', 'webCardMorePop'].forEach((id) => {
      document.getElementById(id)?.classList.remove('on');
    });
    ['webHomeMoreBtn', 'webViewerMoreBtn'].forEach((id) => {
      document.getElementById(id)?.classList.remove('open');
    });
    document.getElementById('webFloatCtrl')?.classList.remove('menu-open');
    if (activeCardMenuBtn) {
      activeCardMenuBtn.closest('.web-card-acts')?.classList.remove('open');
      activeCardMenuBtn = null;
    }
  }

  function syncSearchUI() {
    const wrap = document.getElementById('webSearchWrap');
    const btn = document.getElementById('webSearchBtn');
    const head = document.getElementById('webHomeHead');
    if (wrap) wrap.classList.toggle('open', searchOpen);
    if (btn) btn.style.display = searchOpen ? 'none' : '';
    if (head) head.classList.toggle('search-open', searchOpen);
  }

  function openSearch() {
    closeMenus();
    searchOpen = true;
    syncSearchUI();
    const inp = document.getElementById('webSearchInput');
    if (inp) {
      inp.focus();
      inp.select();
    }
  }

  function clearOrCloseSearch() {
    const inp = document.getElementById('webSearchInput');
    if (inp && inp.value.trim()) {
      inp.value = '';
      searchQ = '';
      renderGrid();
      inp.focus();
      return;
    }
    if (inp) inp.value = '';
    searchQ = '';
    searchOpen = false;
    syncSearchUI();
    renderGrid();
  }

  function onSearchBlur() {
    const inp = document.getElementById('webSearchInput');
    if (!searchOpen || (inp && inp.value.trim())) return;
    setTimeout(() => {
      const el = document.getElementById('webSearchInput');
      if (searchOpen && !searchQ && (!el || (!el.value.trim() && document.activeElement !== el))) {
        searchOpen = false;
        syncSearchUI();
      }
    }, 120);
  }

  function onSearchKey(ev) {
    if (!ev || ev.key !== 'Escape') return;
    ev.preventDefault();
    ev.stopPropagation();
    const inp = document.getElementById('webSearchInput');
    if (inp) inp.value = '';
    searchQ = '';
    searchOpen = false;
    syncSearchUI();
    renderGrid();
    if (inp) inp.blur();
  }

  function syncViews() {
    const home = document.getElementById('webHomeView');
    const viewer = document.getElementById('webViewerView');
    const pane = document.getElementById('webPane');
    document.body.dataset.webView = viewMode;
    if (home) home.style.display = viewMode === 'home' ? 'flex' : 'none';
    if (viewer) viewer.style.display = viewMode === 'viewer' ? 'flex' : 'none';
    if (pane) pane.classList.toggle('fullscreen', isFullscreen && viewMode === 'viewer');
    const vPop = document.getElementById('webViewerMorePop');
    if (vPop && vPop.classList.contains('on')) vPop.innerHTML = renderViewerMoreHtml();
  }

  function renderNodeFilter() {
    const box = document.getElementById('webNodeFilter');
    if (!box) return;
    if (filterNode === 'all') {
      box.style.display = 'none';
      box.innerHTML = '';
      return;
    }
    const n = findNodeObj(filterNode);
    const stDot = (n && n.online) ? (n.supported !== false ? 'ok' : 'warn') : 'bad';
    const label = (n && n.name) || filterNode;
    box.style.display = 'flex';
    box.innerHTML =
      `<button type="button" class="web-filter-chip active" title="清除节点筛选" onclick="BridgeMounts.setFilter('all')">` +
      ui().statusDot(stDot) +
      `<span>${esc(label)}</span>` +
      ui().icon('close', { size: 11, strokeWidth: 2.3 }) +
      `</button>`;
  }

  function recentKeys() {
    try {
      const keys = JSON.parse(localStorage.getItem('ab_recent_apps') || '[]');
      if (Array.isArray(keys)) return keys.filter(k => typeof k === 'string').slice(0, 4);
    } catch (_) {}
    return [];
  }

  function renderGrid() {
    const host = document.getElementById('webMountsGrid');
    if (!host) return;
    renderNodeFilter();

    if (loading && !loadedOnce) {
      host.innerHTML = ui().emptyState({ title: '加载中…' });
      return;
    }

    const q = searchQ.toLowerCase();
    const cards = [];
    const multiNode = nodesData.length > 1;
    const selectedOfflineNotes = [];

    nodesData.forEach((n) => {
      if (filterNode !== 'all' && n.id !== filterNode) return;
      if (!n.online) {
        if (filterNode !== 'all') selectedOfflineNotes.push(`${n.name || n.id} 当前离线`);
        return;
      }
      if (!n.supported) {
        if (filterNode !== 'all') selectedOfflineNotes.push(`${n.name || n.id} 尚未支持应用`);
        return;
      }
      (n.mounts || []).forEach((m) => {
        const hay = `${m.name || ''} ${m.url || ''} ${m.group || ''} ${m.id || ''} ${n.name || ''}`.toLowerCase();
        if (q && !hay.includes(q)) return;
        cards.push({ node: n, mount: m });
      });
    });

    if (!cards.length) {
      const note = selectedOfflineNotes.length
        ? `<div class="web-empty-note">${esc(selectedOfflineNotes.join('、'))}</div>`
        : '';
      if (q) {
        host.innerHTML = `<div class="web-empty"><div>未找到匹配 “${esc(searchQ)}” 的应用</div>${note}</div>`;
      } else {
        host.innerHTML = ui().emptyState({
          icon: 'grid',
          title: '暂无应用',
          subtitle: '添加本地端口或内网网页服务',
          note: selectedOfflineNotes.length ? selectedOfflineNotes.join('、') : '',
          actionHtml: ui().iconButton({ icon: 'plus', iconSize: 16, strokeWidth: 2.2, variant: 'tonal', title: '添加应用', ariaLabel: '添加应用', onclick: 'BridgeMounts.openModal()' }),
          compact: false,
        });
      }
      return;
    }

    // Group cards by mount.group (ungrouped first or grouped nicely)
    const groups = new Map();
    const recent = q ? [] : recentKeys().map(k => cards.find(it => tabKey(it.node.id, it.mount.id) === k)).filter(Boolean);
    if (recent.length && cards.length > 1) groups.set('最近使用', recent);
    cards.forEach((item) => {
      if (groups.has('最近使用') && recent.includes(item)) return;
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
        const letter = esc((mount.name || mount.id || '?').trim().charAt(0).toUpperCase());
        const [c1, c2] = monoColors(mount.id + mount.name);
        const nodeChip = multiNode
          ? `<span class="web-card-node">${esc(node.name || node.id)}</span>`
          : '';
        const flags = [];
        if (getMountOpenMode(mount) === 'proxy') {
          flags.push('反代');
          if (!mount.proxyExternal) flags.push('仅站内');
        }
        const subMeta = [hostSummary(mount.url), ...flags].filter(Boolean).join(' · ');
        const moreBtn = ui().iconButton({
          size: 'sm',
          icon: 'moreH',
          iconSize: 15,
          className: 'web-card-more',
          title: '更多操作',
          ariaLabel: '应用操作',
          onclick: `BridgeMounts.toggleCardMenu(event,'${esc(node.id)}','${esc(mount.id)}')`,
        });

        // A native link preserves the user's tap on mobile. Neither history
        // restoration nor the app grid itself may start a remote session.
        if (needsOwnTab(mount)) {
          const title = esc(mount.name || mount.id);
          return `<div class="web-card web-standalone" oncontextmenu="BridgeMounts.openCardMenuAt(event,'${esc(node.id)}','${esc(mount.id)}')">` +
            `<a class="web-standalone-link" href="${esc(mount.url)}" target="_blank" rel="noopener noreferrer" data-app-key="${esc(key)}" aria-label="${title}，在新标签页打开">` +
            `<span class="web-card-ico">${ui().icon('external', { size: 20 })}</span>` +
            `<span class="web-card-body"><span class="web-card-title"><span class="web-card-name">${title}</span></span>` +
            `<span class="web-card-sub">${nodeChip}<span class="web-card-url">新标签打开 · ${esc(hostSummary(mount.url))}</span></span></span></a>` +
            `<div class="web-card-acts">${moreBtn}</div></div>`;
        }
        const fav = mountFaviconUrl(node.id, mount);
        return (
          `<div class="web-card${isLive ? ' is-open' : ''}" role="button" tabindex="0" onclick="BridgeMounts.openTab('${esc(node.id)}','${esc(mount.id)}')" oncontextmenu="BridgeMounts.openCardMenuAt(event,'${esc(node.id)}','${esc(mount.id)}')" onkeydown="if(event.target===this&&(event.key==='Enter'||event.key===' ')){event.preventDefault();BridgeMounts.openTab('${esc(node.id)}','${esc(mount.id)}');}">` +
          `<div class="web-card-ico">` +
          `<img src="${esc(fav)}" alt="" loading="lazy" onerror="this.style.display='none';this.nextElementSibling.style.display='flex'">` +
          `<span class="web-card-mono" style="display:none;background:linear-gradient(135deg,${c1},${c2})">${letter}</span>` +
          `</div>` +
          `<div class="web-card-body">` +
          `<div class="web-card-title"><span class="web-card-name">${esc(mount.name || mount.id)}</span>${isLive ? '<span class="web-live-dot" title="标签页运行中"></span>' : ''}</div>` +
          `<div class="web-card-sub">${nodeChip}<div class="web-card-url" title="${esc(mount.url)}">${esc(subMeta)}</div></div>` +
          `</div>` +
          `<div class="web-card-acts" onclick="event.stopPropagation()">${moreBtn}</div>` +
          `</div>`
        );
      }).join('');

      sectionsHtml.push(
        `<section class="web-group">` +
        (showGroupHeaders ? `<div class="web-group-title">${esc(gName)}</div>` : '') +
        `<div class="web-grid">${cardsHtml}</div>` +
        `</section>`
      );
    });

    if (selectedOfflineNotes.length) {
      sectionsHtml.push(`<div class="web-empty-note" style="margin-top:8px">${esc(selectedOfflineNotes.join('、'))}</div>`);
    }

    host.innerHTML = sectionsHtml.join('');
  }

  function renderViewerBar() {
    const active = openTabs.get(activeTabKey);
    const homeBtn = document.getElementById('webViewerHomeBtn');
    if (homeBtn) {
      const lbl = active ? (active.liveTitle || active.mount.name || active.mount.id) : '';
      homeBtn.title = lbl ? `返回应用列表（当前：${lbl}）` : '返回应用列表';
      homeBtn.setAttribute('aria-label', '返回应用列表');
    }
    const vPop = document.getElementById('webViewerMorePop');
    if (vPop && vPop.classList.contains('on')) vPop.innerHTML = renderViewerMoreHtml();
  }

  function renderHomeMoreHtml() {
    let html = '';
    if (openTabs.size > 0) {
      const active = openTabs.get(activeTabKey) || Array.from(openTabs.values()).pop();
      const subLabel = openTabs.size > 1
        ? `${openTabs.size} 个标签`
        : ((active && (active.liveTitle || active.mount.name || active.mount.id)) || '');
      html += ui().menuItem({
        variant: 'more',
        icon: 'grid',
        label: '返回运行中应用',
        sub: subLabel,
        onclick: 'BridgeMounts.closeMenus();BridgeMounts.resumeViewer()',
      });
    }
    html += ui().menuItem({
      variant: 'more',
      icon: 'refresh',
      label: loading ? '正在刷新列表…' : '刷新应用列表',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.load(true)',
    });
    if (nodesData.length > 1) {
      html += ui().menuDivider();
      html += ui().menuSection('节点筛选');
      html += ui().menuItem({
        variant: 'opt',
        label: '全部节点',
        active: filterNode === 'all',
        checkSlot: true,
        onclick: "BridgeMounts.closeMenus();BridgeMounts.setFilter('all')",
      });
      nodesData.forEach((n) => {
        const stDot = n.online ? (n.supported ? 'ok' : 'warn') : 'bad';
        const tip = !n.online ? '节点离线' : (!n.supported ? '节点版本较旧，尚未支持应用' : '在线');
        html += ui().menuItem({
          variant: 'opt',
          iconHtml: ui().statusDot(stDot),
          label: n.name || n.id,
          title: tip,
          active: filterNode === n.id,
          checkSlot: true,
          onclick: `BridgeMounts.closeMenus();BridgeMounts.setFilter('${esc(n.id)}')`,
        });
      });
    }
    if (openTabs.size > 0) {
      html += ui().menuDivider();
      html += ui().menuItem({
        variant: 'more',
        icon: 'cancelCircle',
        danger: true,
        label: '关闭全部运行标签',
        onclick: 'BridgeMounts.closeMenus();BridgeMounts.closeAllTabs()',
      });
    }
    return html;
  }

  function toggleHomeMore(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const pop = document.getElementById('webHomeMorePop');
    const btn = document.getElementById('webHomeMoreBtn');
    if (!pop) return;
    const willOpen = !pop.classList.contains('on');
    if (window.closePopMenus) window.closePopMenus();
    closeMenus();
    if (willOpen) {
      pop.innerHTML = renderHomeMoreHtml();
      pop.classList.add('on');
      if (btn) btn.classList.add('open');
    }
  }

  function renderViewerMoreHtml() {
    const active = openTabs.get(activeTabKey);
    if (!active) return '';
    const title = active.liveTitle || active.mount.name || active.mount.id;
    const headTitle = nodesData.length > 1 ? `${active.nodeName} · ${title}` : title;
    const directUrl = directNodeUrl(active.nodeId, active.mount, active.livePath);
    const modeLabel = active.temporaryProxy ? '临时反代' : active.effectiveMode === 'direct'
      ? '直连'
      : (active.mixedFallback ? 'HTTPS 兼容反代' : (active.remoteDirectProxy ? '远端反代' : '反代'));
    const modeCls = active.effectiveMode === 'direct' ? ' direct' : '';
    let html =
      `<div class="more-meta-box">` +
      `<div class="more-meta-proj">${ui().icon('grid', { size: 13 })}<span>${esc(headTitle)}</span><span class="web-mode-badge${modeCls}">${esc(modeLabel)}</span></div>` +
      `<div class="more-meta-path-row">` +
      `<span class="more-meta-path" title="${esc(directUrl)}">${esc(directUrl)}</span>` +
      ui().iconButton({
        size: 'xs',
        icon: 'copy',
        iconSize: 12,
        className: 'more-meta-copy',
        title: '复制直连地址',
        ariaLabel: '复制直连地址',
        onclick: 'BridgeMounts.copyDirectUrl()',
      }) +
      `</div>` +
      `</div>`;
    if (openTabs.size > 1) {
      html += ui().menuSection('运行中');
      openTabs.forEach((t) => {
        const on = t.key === activeTabKey;
        const label = t.liveTitle || t.mount.name || t.mount.id;
        const fav = mountFaviconUrl(t.nodeId, t.mount);
        const letter = esc((t.mount.name || t.mount.id || '?').trim().charAt(0).toUpperCase());
        const [c1, c2] = monoColors(t.mount.id + (t.mount.name || ''));
        const icoHtml =
          `<span class="wv-tab-ico">` +
          `<img src="${esc(fav)}" alt="" onerror="this.style.display='none';this.nextElementSibling.style.display='flex'">` +
          `<span style="display:none;width:100%;height:100%;align-items:center;justify-content:center;background:linear-gradient(135deg,${c1},${c2})">${letter}</span>` +
          `</span>`;
        const closeHtml = `<span role="button" tabindex="0" class="wv-tab-close" title="关闭标签" aria-label="关闭标签" onclick="event.stopPropagation();BridgeMounts.closeTab('${esc(t.key)}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();event.stopPropagation();BridgeMounts.closeTab('${esc(t.key)}');}">${ui().icon('close', { size: 11, strokeWidth: 2.3 })}</span>`;
        html += ui().menuItem({
          variant: 'opt',
          iconHtml: icoHtml,
          label,
          active: on,
          trailingHtml: closeHtml,
          onclick: `BridgeMounts.closeMenus();BridgeMounts.activateTab('${esc(t.key)}')`,
        });
      });
      html += ui().menuDivider();
    }
    if (!window.matchMedia('(max-width: 820px)').matches && document.body.classList.contains('side-collapsed')) {
      html += ui().menuItem({
        variant: 'more',
        icon: 'panelLeftOpen',
        label: '展开侧边栏',
        onclick: 'BridgeMounts.closeMenus();toggleSidebarCollapsed(false)',
      });
    }
    html += ui().menuItem({
      variant: 'more',
      icon: 'refresh',
      label: '刷新页面',
      onclick: "BridgeMounts.closeMenus();BridgeMounts.nav('reload')",
    });
    html += ui().menuItem({
      variant: 'more',
      icon: isFullscreen ? 'minimize' : 'fullscreen',
      label: isFullscreen ? '退出全屏' : '全屏专注',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.toggleFullscreen()',
    });
    html += ui().menuItem({
      variant: 'more',
      icon: 'external',
      label: '新标签打开',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.openExternal()',
    });
    if (!active.isCrossOrigin) {
      html += ui().menuItem({
        variant: 'more',
        icon: 'chevLeft',
        label: '网页后退',
        onclick: "BridgeMounts.closeMenus();BridgeMounts.nav('back')",
      });
      html += ui().menuItem({
        variant: 'more',
        icon: 'chevRight',
        label: '网页前进',
        onclick: "BridgeMounts.closeMenus();BridgeMounts.nav('forward')",
      });
    }
    html += ui().menuItem({
      variant: 'more',
      icon: 'sliders',
      label: active.temporaryProxy ? '设为默认反代' : getMountOpenMode(active.mount) === 'proxy' ? '切换为直连模式' : '切换为反代模式',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.toggleActiveMode()',
    });
    html += ui().menuDivider();
    html += ui().menuItem({
      variant: 'more',
      icon: 'edit',
      label: '编辑配置',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.editActive()',
    });
    if (openTabs.size > 1) {
      html += ui().menuItem({
        variant: 'more',
        icon: 'close',
        label: '关闭其他',
        onclick: 'BridgeMounts.closeMenus();BridgeMounts.closeOtherTabs()',
      });
    }
    html += ui().menuItem({
      variant: 'more',
      icon: 'cancelCircle',
      danger: true,
      label: '关闭应用',
      onclick: 'BridgeMounts.closeMenus();BridgeMounts.closeActiveTab()',
    });
    return html;
  }

  function toggleViewerMore(ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const pop = document.getElementById('webViewerMorePop');
    const btn = document.getElementById('webViewerMoreBtn');
    const ctrl = document.getElementById('webFloatCtrl');
    if (!pop) return;
    const willOpen = !pop.classList.contains('on');
    if (window.closePopMenus) window.closePopMenus();
    closeMenus();
    if (willOpen) {
      const h = renderViewerMoreHtml();
      if (!h) return;
      pop.innerHTML = h;
      pop.style.left = '-9999px';
      pop.style.top = '-9999px';
      pop.classList.add('on');
      if (btn) btn.classList.add('open');
      if (ctrl) ctrl.classList.add('menu-open');
      const pr = pop.getBoundingClientRect();
      const anchor = (ctrl || btn).getBoundingClientRect();
      let x = anchor.right - pr.width;
      let y = anchor.bottom + 6;
      if (y + pr.height > window.innerHeight - 8 && anchor.top - pr.height - 6 >= 8) {
        y = anchor.top - pr.height - 6;
      }
      x = Math.max(8, Math.min(window.innerWidth - pr.width - 8, x));
      y = Math.max(8, Math.min(window.innerHeight - pr.height - 8, y));
      pop.style.left = Math.round(x) + 'px';
      pop.style.top = Math.round(y) + 'px';
    }
  }

  function openCardMenuFloating(nodeId, mountId, anchorBtn, clientPt) {
    const pop = document.getElementById('webCardMorePop');
    if (!pop) return;
    const isLive = openTabs.has(tabKey(nodeId, mountId));
    const nArg = esc(nodeId);
    const mArg = esc(mountId);
    const keyArg = esc(tabKey(nodeId, mountId));
    let html =
      ui().menuItem({
        variant: 'more',
        icon: 'external',
        label: '新标签直连打开',
        onclick: `BridgeMounts.closeMenus();BridgeMounts.openCardExternal('${nArg}','${mArg}')`,
      }) +
      ui().menuItem({
        variant: 'more',
        icon: 'copy',
        label: '复制直连地址',
        onclick: `BridgeMounts.closeMenus();BridgeMounts.copyCardDirectUrl('${nArg}','${mArg}')`,
      });
    if (isLive) {
      html += ui().menuItem({
        variant: 'more',
        icon: 'cancelCircle',
        label: '关闭运行标签',
        onclick: `BridgeMounts.closeMenus();BridgeMounts.closeTab('${keyArg}')`,
      });
    }
    html += ui().menuItem({
      variant: 'more',
      icon: 'edit',
      label: '编辑配置',
      onclick: `BridgeMounts.closeMenus();BridgeMounts.openModal('${nArg}','${mArg}')`,
    });
    html += ui().menuDivider();
    html += ui().menuItem({
      variant: 'more',
      icon: 'trash',
      danger: true,
      label: '删除应用',
      onclick: `BridgeMounts.closeMenus();BridgeMounts.removeMount('${nArg}','${mArg}')`,
    });
    pop.innerHTML = html;
    pop.style.left = '-9999px';
    pop.style.top = '-9999px';
    pop.classList.add('on');
    if (anchorBtn) {
      activeCardMenuBtn = anchorBtn;
      anchorBtn.closest('.web-card-acts')?.classList.add('open');
    }
    const pr = pop.getBoundingClientRect();
    let x = clientPt ? clientPt.x : 0;
    let y = clientPt ? clientPt.y : 0;
    if (!clientPt && anchorBtn) {
      const r = anchorBtn.getBoundingClientRect();
      x = r.right - pr.width;
      y = r.bottom + 6;
      if (y + pr.height > window.innerHeight - 8 && r.top - pr.height - 6 >= 8) {
        y = r.top - pr.height - 6;
      }
    }
    x = Math.max(8, Math.min(window.innerWidth - pr.width - 8, x));
    y = Math.max(8, Math.min(window.innerHeight - pr.height - 8, y));
    pop.style.left = Math.round(x) + 'px';
    pop.style.top = Math.round(y) + 'px';
  }

  function toggleCardMenu(ev, nodeId, mountId) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const btn = ev && ev.currentTarget;
    const pop = document.getElementById('webCardMorePop');
    const sameOpen = Boolean(pop && pop.classList.contains('on') && activeCardMenuBtn === btn);
    if (window.closePopMenus) window.closePopMenus();
    closeMenus();
    if (!sameOpen) openCardMenuFloating(nodeId, mountId, btn, null);
  }

  function openCardMenuAt(ev, nodeId, mountId) {
    if (ev && ev.preventDefault) ev.preventDefault();
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const card = ev && ev.currentTarget;
    const btn = card ? card.querySelector('.web-card-more') : null;
    if (window.closePopMenus) window.closePopMenus();
    closeMenus();
    const pt = ev && typeof ev.clientX === 'number' ? { x: ev.clientX, y: ev.clientY } : null;
    openCardMenuFloating(nodeId, mountId, btn, pt);
  }

  function ensureFrameCurtain(host) {
    if (!host) return null;
    let c = host.querySelector('.web-frame-curtain');
    if (!c) {
      c = document.createElement('div');
      c.className = 'web-frame-curtain hidden';
      c.innerHTML = ui().icon('spin', { size: 18, strokeWidth: 2.2, style: 'animation:spin 0.9s linear infinite' });
      host.appendChild(c);
    }
    return c;
  }

  function clearTabSlowTimer(tab) {
    if (tab && tab.slowTimer) {
      clearTimeout(tab.slowTimer);
      tab.slowTimer = null;
    }
  }

  function renderDirectHint() {
    const host = document.getElementById('webFrameHost');
    if (!host) return;
    let hintEl = document.getElementById('webDirectHint');
    const tab = (viewMode === 'viewer') ? openTabs.get(activeTabKey) : null;
    if (!tab || !tab.showDirectHint || tab.effectiveMode !== 'direct') {
      if (hintEl) hintEl.style.display = 'none';
      return;
    }
    const hintMsg = tab.directHintText || '页面仍在加载，可以继续等待。';
    const hasFixCmd = Boolean(tab.directFixCmd);
    if (!hintEl) {
      hintEl = document.createElement('div');
      hintEl.id = 'webDirectHint';
      hintEl.className = 'web-direct-hint';
      hintEl.innerHTML =
        `<div class="web-direct-hint-txt">${esc(hintMsg)}</div>` +
        `<div class="web-direct-hint-acts">` +
        `<button type="button" class="wm-test-act" onclick="BridgeMounts.retryViaProxy()">临时用反代</button>` +
        `<button type="button" id="webDirectFixBtn" class="wm-test-act" style="display:none" onclick="BridgeMounts.copyDirectFixCmd()">复制放行命令</button>` +
        `<button type="button" class="wm-test-act" onclick="BridgeMounts.openExternal()">新标签打开</button>` +
        `<button type="button" class="qt-icon-btn" title="关闭提示" aria-label="关闭提示" onclick="BridgeMounts.dismissDirectHint()">${ui().icon('close', { size: 12 })}</button>` +
        `</div>`;
      host.appendChild(hintEl);
    } else {
      const txtEl = hintEl.querySelector('.web-direct-hint-txt');
      if (txtEl && txtEl.textContent !== hintMsg) txtEl.textContent = hintMsg;
    }
    const fixBtn = hintEl.querySelector('#webDirectFixBtn');
    if (fixBtn) fixBtn.style.display = hasFixCmd ? '' : 'none';
    hintEl.style.display = 'flex';
  }

  async function probeSlowDirectTab(tab) {
    if (!tab || tab.loaded || tab.probingDirect || !tab.mount || !tab.mount.url) return;
    const probe = {};
    tab.probingDirect = probe;
    try {
      const r = await fetch(`${nodeApiPrefix(tab.nodeId)}/mounts/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url: tab.mount.url,
          directUrl: tab.src || '',
          embedOrigin: window.location.origin,
          useSystemProxy: tab.mount.useSystemProxy !== false,
          insecureTls: tab.mount.insecureTls !== false,
        }),
      });
      const j = await r.json();
      if (!j || tab.probingDirect !== probe || tab.loaded || !tab.showDirectHint) return;
      tab.directFixCmd = j.firewallFixCmd || '';
      if (j.frameBlocked) {
        tab.directHintText = `目标禁止直连嵌入（${j.frameBlockReason || '防嵌套策略'}），可切反代重试`;
      } else if (j.directReachable === false) {
        tab.directHintText = j.directError || '目标仅监听本机回环或端口不可达，无法直连';
      } else if (j.ok && !j.reachable) {
        tab.directHintText = `目标不可达：${j.error || '连接失败'}`;
      }
      if (tab.key === activeTabKey) renderDirectHint();
    } catch (e) {}
    finally {
      if (tab.probingDirect === probe) tab.probingDirect = false;
    }
  }

  function startTabSlowTimer(tab) {
    clearTabSlowTimer(tab);
    if (!tab || tab.effectiveMode !== 'direct') return;
    tab.uncovered = false;
    tab.slowTimer = setTimeout(() => {
      if (tab.loaded || tab.effectiveMode !== 'direct') return;
      // Let partially rendered content through while the browser fetches assets.
      tab.uncovered = true;
      if (tab.key === activeTabKey) {
        const curtain = ensureFrameCurtain(document.getElementById('webFrameHost'));
        if (curtain) curtain.classList.add('hidden');
      }
      tab.slowTimer = setTimeout(() => {
        tab.slowTimer = null;
        if (tab.loaded || tab.effectiveMode !== 'direct') return;
        tab.showDirectHint = true;
        renderDirectHint();
        probeSlowDirectTab(tab);
      }, 5500);
    }, 4500);
  }

  function dismissDirectHint() {
    const tab = openTabs.get(activeTabKey);
    if (tab) tab.showDirectHint = false;
    renderDirectHint();
  }

  function rememberApp(key) {
    try {
      const recent = [key, ...recentKeys().filter(k => k !== key)].slice(0, 4);
      localStorage.setItem('ab_recent_apps', JSON.stringify(recent));
    } catch (_) {}
  }

  function activateTabInternal(key, pushHistory = true) {
    const tab = openTabs.get(key);
    if (!tab) return;
    closeMenus();
    activeTabKey = key;
    tab.lastUsed = Date.now();
    rememberApp(key);
    viewMode = 'viewer';

    openTabs.forEach((t, k) => {
      if (t.iframe) t.iframe.classList.toggle('active', k === key);
    });
    const curtain = ensureFrameCurtain(document.getElementById('webFrameHost'));
    if (curtain) curtain.classList.toggle('hidden', !!tab.loaded || !!tab.uncovered);

    syncViews();
    renderDirectHint();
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
      clearTabSlowTimer(old);
      if (old && old.iframe && old.iframe.parentNode) {
        old.iframe.parentNode.removeChild(old.iframe);
      }
      openTabs.delete(oldestKey);
    }
  }

  async function load(force = false) {
    if (loading && !force) return;
    loading = true;
    const hPop = document.getElementById('webHomeMorePop');
    if (hPop && hPop.classList.contains('on')) hPop.innerHTML = renderHomeMoreHtml();
    if (!loadedOnce) renderGrid();
    try {
      const j = await fetch(force ? '/api/mounts/all?fresh=1' : '/api/mounts/all').then((r) => r.json());
      if (j && j.ok && Array.isArray(j.nodes)) {
        nodesData = j.nodes;
        loadedOnce = true;
      }
    } catch (e) {
      if (!loadedOnce) toast('加载应用列表失败');
    } finally {
      loading = false;
      renderGrid();
      renderViewerBar();
      const hPopEnd = document.getElementById('webHomeMorePop');
      if (hPopEnd && hPopEnd.classList.contains('on')) hPopEnd.innerHTML = renderHomeMoreHtml();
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
    if (needsOwnTab(m)) {
      if (pushHistory) return openCardExternal(nid, m.id);
      // Old #web/... bookmarks and browser back/forward are not user clicks.
      filterNode = 'all';
      searchQ = '';
      syncSearchUI();
      showHome(false);
      app().syncWebHash?.('', '', false);
      const link = Array.from(document.querySelectorAll('.web-standalone-link')).find(el => el.dataset.appKey === key);
      link?.focus();
      toast('请点击 ' + (m.name || m.id) + ' 在新标签页打开');
      return;
    }
    let tab = openTabs.get(key);
    if (!tab) {
      evictOldestTabIfNeeded();
      const host = document.getElementById('webFrameHost');
      if (!host) return;
      const plan = resolveEmbedPlan(nid, m);
      const src = plan.src;
      const iframe = document.createElement('iframe');
      iframe.className = 'web-frame';
      iframe.src = src;
      iframe.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen');
      const nObj = findNodeObj(nid);
      tab = {
        key,
        nodeId: nid,
        nodeName: (nObj && nObj.name) || nid,
        mount: m,
        iframe,
        src,
        configuredMode: plan.configuredMode,
        effectiveMode: plan.effectiveMode,
        mixedFallback: plan.mixedFallback,
        remoteDirectProxy: plan.remoteDirectProxy,
        isCrossOrigin: plan.isCrossOrigin,
        loaded: false,
        showDirectHint: false,
        directHintText: '',
        directFixCmd: '',
        probingDirect: false,
        slowTimer: null,
        liveTitle: m.name || m.id,
        livePath: src,
        lastUsed: Date.now(),
      };
      iframe.addEventListener('load', () => {
        if (iframe.src === 'about:blank') return;
        tab.loaded = true;
        tab.showDirectHint = false;
        clearTabSlowTimer(tab);
        if (tab.key === activeTabKey) {
          const curtain = ensureFrameCurtain(host);
          if (curtain) curtain.classList.add('hidden');
          renderDirectHint();
        }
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
      openTabs.set(key, tab);
      if (plan.effectiveMode === 'direct') startTabSlowTimer(tab);
    } else {
      tab.mount = m;
    }
    activateTabInternal(key, pushHistory);
  }

  function closeTab(key) {
    const tab = openTabs.get(key);
    if (!tab) return;
    clearTabSlowTimer(tab);
    if (tab.iframe && tab.iframe.parentNode) {
      tab.iframe.parentNode.removeChild(tab.iframe);
    }
    openTabs.delete(key);
    if (activeTabKey === key) {
      activeTabKey = '';
      renderDirectHint();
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
    closeMenus();
    viewMode = 'home';
    isFullscreen = false;
    syncViews();
    renderGrid();
    if (pushHistory && app().syncWebHash) {
      app().syncWebHash('', '', true);
    }
  }

  function resumeViewer() {
    const active = openTabs.get(activeTabKey) || Array.from(openTabs.values()).pop();
    if (active) activateTabInternal(active.key, true);
  }

  function closeActiveTab() {
    if (activeTabKey) closeTab(activeTabKey);
  }

  function closeOtherTabs() {
    const keep = activeTabKey;
    Array.from(openTabs.keys()).forEach((k) => {
      if (k !== keep) {
        const t = openTabs.get(k);
        clearTabSlowTimer(t);
        if (t && t.iframe && t.iframe.parentNode) t.iframe.parentNode.removeChild(t.iframe);
        openTabs.delete(k);
      }
    });
    renderViewerBar();
    renderGrid();
  }

  function closeAllTabs() {
    Array.from(openTabs.values()).forEach((t) => {
      clearTabSlowTimer(t);
      if (t && t.iframe && t.iframe.parentNode) t.iframe.parentNode.removeChild(t.iframe);
    });
    openTabs.clear();
    activeTabKey = '';
    renderDirectHint();
    if (viewMode === 'viewer') showHome(true);
    else renderGrid();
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

  function standaloneForm(url, title = '') {
    return needsOwnTab({
      url,
      name: title || document.getElementById('wmName')?.value,
      id: editingTarget?.mount?.id || document.getElementById('wmId')?.value,
    });
  }

  function refreshModalModeHint() {
    const hint = document.getElementById('wmModeHint');
    if (!hint) return;
    const rawUrl = ((document.getElementById('wmUrl') && document.getElementById('wmUrl').value) || '').trim();
    const standalone = standaloneForm(rawUrl);
    const modes = document.getElementById('wmModeSeg');
    if (modes) modes.style.display = standalone ? 'none' : '';
    const opts = document.getElementById('wmProxyOnlyOpts');
    if (opts) opts.style.display = !standalone && modalOpenMode === 'proxy' ? '' : 'none';
    if (standalone) {
      hint.className = 'wm-mode-hint';
      hint.textContent = 'TailRemote 不允许嵌入，点击应用将在新标签页打开远程桌面。';
      return;
    }
    let warn = false;
    let txt = '';
    if (modalOpenMode === 'direct') {
      if (rawUrl && isMixedContentBlocked(rawUrl)) {
        warn = true;
        txt = '当前为 HTTPS 入口，打开纯 HTTP 地址时将自动退回兼容反代以防混合内容拦截';
      } else {
        let loop = false;
        try { if (rawUrl) loop = isLoopbackHost(new URL(rawUrl).hostname); } catch (e) {}
        txt = loop
          ? '环回地址在局域网 / Tailscale 访问时将自动替换为当前节点主机名，直连零中转'
          : '直连渲染：浏览器直连目标地址，零平台中转、不占主站并发与连接池';
      }
    } else {
      txt = '兼容反代：经由节点 /p/ 转发，可穿透 127.0.0.1 并剥离 X-Frame-Options 防嵌套限制';
    }
    hint.textContent = txt;
    hint.className = warn ? 'wm-mode-hint warn' : 'wm-mode-hint';
  }

  function setModalMode(mode) {
    modalOpenMode = (mode === 'proxy') ? 'proxy' : 'direct';
    const seg = document.getElementById('wmModeSeg');
    if (seg) {
      seg.querySelectorAll('.mp-seg-btn').forEach((btn) => {
        btn.classList.toggle('active', btn.dataset.mode === modalOpenMode);
      });
    }
    const advBox = document.getElementById('wmAdvBox');
    if (advBox && modalOpenMode === 'proxy' && editingTarget && editingTarget.mount && (editingTarget.mount.useSystemProxy === false || editingTarget.mount.proxyExternal === false || editingTarget.mount.insecureTls === false)) {
      advBox.open = true;
    }
    refreshModalModeHint();
  }

  function retryViaProxy() {
    const tab = openTabs.get(activeTabKey);
    if (!tab || !tab.showDirectHint || tab.loaded || tab.effectiveMode !== 'direct') return;
    applyMountUpdateToTab(tab.nodeId, tab.mount, true);
  }

  function applyMountUpdateToTab(nid, saved, temporaryProxy = false) {
    const key = tabKey(nid, saved.id);
    const tab = openTabs.get(key);
    if (!tab) return;
    if (needsOwnTab(saved)) return closeTab(key);
    clearTabSlowTimer(tab);
    const plan = resolveEmbedPlan(nid, temporaryProxy ? { ...saved, openMode: 'proxy' } : saved);
    // Saving the same route after a temporary switch must not reload a draft.
    const keepFrame = tab.temporaryProxy && !temporaryProxy && plan.effectiveMode === 'proxy'
      && plan.src === tab.src && saved.url === tab.mount.url;
    tab.mount = saved;
    tab.temporaryProxy = temporaryProxy;
    tab.configuredMode = getMountOpenMode(saved);
    if (keepFrame) {
      renderViewerBar();
      return;
    }
    tab.src = plan.src;
    tab.effectiveMode = plan.effectiveMode;
    tab.mixedFallback = plan.mixedFallback;
    tab.remoteDirectProxy = plan.remoteDirectProxy;
    tab.isCrossOrigin = plan.isCrossOrigin;
    tab.loaded = false;
    tab.uncovered = false;
    tab.showDirectHint = false;
    tab.directHintText = '';
    tab.directFixCmd = '';
    tab.probingDirect = false;
    tab.livePath = plan.src;
    tab.liveTitle = saved.name || saved.id;
    if (tab.key === activeTabKey) {
      const curtain = ensureFrameCurtain(document.getElementById('webFrameHost'));
      if (curtain) curtain.classList.remove('hidden');
      renderDirectHint();
    }
    if (plan.effectiveMode === 'direct') startTabSlowTimer(tab);
    if (tab.iframe) tab.iframe.src = plan.src;
    renderViewerBar();
  }

  async function toggleActiveMode(targetMode) {
    const tab = openTabs.get(activeTabKey);
    if (!tab) return;
    const nextMode = (targetMode === 'direct' || targetMode === 'proxy')
      ? targetMode
      : (getMountOpenMode(tab.mount) === 'proxy' ? 'direct' : 'proxy');
    try {
      const j = await fetch(`${nodeApiPrefix(tab.nodeId)}/mounts/${encodeURIComponent(tab.mount.id)}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ openMode: nextMode }),
      }).then((r) => r.json());
      if (!j || !j.ok || !j.mount) {
        toast('切换模式失败：' + ((j && j.error) || '未知错误'));
        return;
      }
      toast(nextMode === 'direct' ? '已切换为直连渲染' : '已切换为兼容反代');
      await load(true);
      applyMountUpdateToTab(tab.nodeId, j.mount);
    } catch (e) {
      toast('切换模式请求异常');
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
    if (testRes) { testRes.innerHTML = ''; testRes.className = 'wm-test-res'; }

    const advBox = document.getElementById('wmAdvBox');
    if (mountId) {
      const nid = nodeId || 'local';
      const m = findMount(nid, mountId);
      if (!m) { toast('未找到该应用'); return; }
      editingTarget = { nodeId: nid, mount: m };
      const curMode = getMountOpenMode(m);
      if (titleEl) titleEl.textContent = `编辑 · ${m.name || m.id}`;
      if (sel) { sel.value = nid; sel.disabled = true; }
      if (urlInp) urlInp.value = m.url || '';
      if (nameInp) nameInp.value = m.name || '';
      if (groupInp) groupInp.value = m.group || '';
      if (idInp) { idInp.value = m.id || ''; idInp.disabled = true; }
      if (sysChk) sysChk.checked = m.useSystemProxy !== false;
      if (extChk) extChk.checked = m.proxyExternal !== false;
      if (tlsChk) tlsChk.checked = m.insecureTls !== false;
      setModalMode(curMode);
      if (advBox) advBox.open = Boolean(m.group || (curMode === 'proxy' && (m.useSystemProxy === false || m.proxyExternal === false || m.insecureTls === false)));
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
      setModalMode('direct');
      if (advBox) advBox.open = false;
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
      const directUrl = resolveDirectTargetUrl(nid, { url });
      const j = await fetch(`${nodeApiPrefix(nid)}/mounts/test`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          url,
          directUrl,
          embedOrigin: window.location.origin,
          useSystemProxy: sysChk ? sysChk.checked : true,
          insecureTls: tlsChk ? tlsChk.checked : true,
        }),
      }).then((r) => r.json());

      if (j && j.reachable) {
        lastTestFixCmd = j.firewallFixCmd || '';
        const pxDesc = j.viaProxy && j.viaProxy !== 'direct' ? ` · 代理 ${j.viaProxy}` : ' · 直连';
        const titleDesc = j.title ? ` · 《${j.title}》` : '';
        if (resEl) {
          if (standaloneForm(url) || standaloneForm(url, j.title)) {
            resEl.className = 'wm-test-res ok';
            resEl.textContent = `节点可达 · HTTP ${j.status} · TailRemote 将在新标签页打开`;
          } else if (j.frameBlocked || j.directReachable === false) {
            resEl.className = 'wm-test-res warn';
            const recHtml = (modalOpenMode === 'direct')
              ? `<button type="button" class="wm-test-act" onclick="BridgeMounts.setModalMode('proxy')">切到兼容反代</button>`
              : '';
            const fixHtml = (j.firewallBlocked && lastTestFixCmd)
              ? `<button type="button" class="wm-test-act" onclick="BridgeMounts.copyModalFixCmd()">复制放行命令</button>`
              : '';
            const reason = j.recommendReason || (j.frameBlocked ? '目标禁止 iframe 直连嵌入' : j.directError) || '当前直连不可用';
            resEl.innerHTML = `<span>${esc(`本机可达 · HTTP ${j.status} · ${j.ms} ms${titleDesc} · ${reason}`)}</span>${recHtml}${fixHtml}`;
          } else {
            resEl.className = 'wm-test-res ok';
            resEl.textContent = `可达 · HTTP ${j.status} · ${j.ms} ms${pxDesc}${titleDesc}`;
          }
        }
        if (nameInp && !nameInp.value.trim() && j.title) {
          nameInp.value = j.title.slice(0, 60);
        }
        refreshModalModeHint();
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
      openMode: standaloneForm(url) ? 'direct' : modalOpenMode,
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
        applyMountUpdateToTab(nid, saved);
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
      tab.loaded = false;
      tab.showDirectHint = false;
      tab.directHintText = '';
      tab.directFixCmd = '';
      tab.probingDirect = false;
      renderDirectHint();
      const curtain = ensureFrameCurtain(document.getElementById('webFrameHost'));
      if (curtain) curtain.classList.remove('hidden');
      if (tab.effectiveMode === 'direct') startTabSlowTimer(tab);
      if (tab.isCrossOrigin) {
        tab.iframe.src = 'about:blank';
        setTimeout(() => { if (tab.iframe) tab.iframe.src = tab.src; }, 30);
        return;
      }
      try {
        tab.iframe.contentWindow.location.reload();
        return;
      } catch (e) {
        tab.iframe.src = tab.src;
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

  function copyDirectFixCmd() {
    const tab = openTabs.get(activeTabKey);
    if (!tab || !tab.directFixCmd) return;
    if (app().copyPlainText) app().copyPlainText(tab.directFixCmd, '防火墙放行命令已复制（需管理员 PowerShell 执行）');
  }

  function copyModalFixCmd() {
    if (!lastTestFixCmd) return;
    if (app().copyPlainText) app().copyPlainText(lastTestFixCmd, '防火墙放行命令已复制（需管理员 PowerShell 执行）');
  }

  function openCardExternal(nodeId, mountId) {
    const m = findMount(nodeId, mountId);
    if (!m) return;
    rememberApp(tabKey(nodeId, mountId));
    window.open(directNodeUrl(nodeId, m, ''), '_blank', 'noopener,noreferrer');
  }

  function copyCardDirectUrl(nodeId, mountId) {
    const m = findMount(nodeId, mountId);
    if (!m) return;
    const url = directNodeUrl(nodeId, m, '');
    if (app().copyPlainText) app().copyPlainText(url, '直连地址已复制');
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

  function initFloatCtrlDrag() {
    const ctrl = document.getElementById('webFloatCtrl');
    if (!ctrl) return;
    let suppressedUntil = 0;
    ctrl.addEventListener('pointerdown', (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      const startY = e.clientY;
      const rect = ctrl.getBoundingClientRect();
      const viewer = ctrl.parentElement;
      const host = document.getElementById('webFrameHost');
      const vRect = viewer ? viewer.getBoundingClientRect() : { top: 0, height: window.innerHeight };
      const startTop = rect.top - vRect.top;
      let moved = false;
      const onMove = (me) => {
        const dy = me.clientY - startY;
        if (!moved && Math.abs(dy) > 6) {
          moved = true;
          ctrl.classList.add('dragging');
          if (host) host.style.pointerEvents = 'none';
          closeMenus();
        }
        if (moved) {
          const maxTop = Math.max(10, (vRect.height || window.innerHeight) - rect.height - 10);
          const nextTop = Math.max(10, Math.min(maxTop, startTop + dy));
          ctrl.style.top = Math.round(nextTop) + 'px';
        }
      };
      const onUp = () => {
        window.removeEventListener('pointermove', onMove);
        window.removeEventListener('pointerup', onUp);
        window.removeEventListener('pointercancel', onUp);
        if (host) host.style.pointerEvents = '';
        if (moved) {
          ctrl.classList.remove('dragging');
          suppressedUntil = Date.now() + 260;
        }
      };
      window.addEventListener('pointermove', onMove, { passive: true });
      window.addEventListener('pointerup', onUp, { passive: true });
      window.addEventListener('pointercancel', onUp, { passive: true });
    });
    ctrl.addEventListener('click', (e) => {
      if (Date.now() < suppressedUntil) {
        e.preventDefault();
        e.stopPropagation();
      }
    }, true);
  }

  function init(opt = {}) {
    initFloatCtrlDrag();
    for (const id of ['wmName', 'wmId']) document.getElementById(id)?.addEventListener('input', refreshModalModeHint);
    const grid = document.getElementById('webMountsGrid');
    grid?.addEventListener('click', ev => {
      const link = ev.target.closest('a.web-standalone-link');
      if (link) rememberApp(link.dataset.appKey);
    });
    grid?.addEventListener('keydown', ev => {
      if (ev.key === ' ' && ev.target.matches('a.web-standalone-link')) {
        ev.preventDefault();
        if (!ev.repeat) ev.target.click();
      }
    });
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
    document.addEventListener('keydown', (e) => {
      if (e.key !== '/' || e.ctrlKey || e.metaKey || e.altKey) return;
      const pane = document.getElementById('webPane');
      if (!pane || !pane.classList.contains('on') || viewMode !== 'home') return;
      const ae = document.activeElement;
      if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA' || ae.isContentEditable)) return;
      if (document.querySelector('.ab-modal.on')) return;
      e.preventDefault();
      openSearch();
    });
    if (!(opt && opt.deferLoad)) load(false);
  }

  window.BridgeMounts = {
    init,
    load,
    open,
    openTab,
    needsOwnTab,
    activateTab: (key) => activateTabInternal(key, true),
    closeTab,
    closeActiveTab,
    closeOtherTabs,
    closeAllTabs,
    showHome,
    resumeViewer,
    openModal: openModalFor,
    setModalMode,
    refreshModalModeHint,
    testModalUrl,
    saveModal,
    toggleActiveMode,
    retryViaProxy,
    dismissDirectHint,
    copyDirectFixCmd,
    copyModalFixCmd,
    removeMount,
    nav,
    openExternal,
    openCardExternal,
    copyDirectUrl,
    copyCardDirectUrl,
    toggleFullscreen,
    editActive,
    renderMoreActions: () => viewMode === 'viewer' ? renderViewerMoreHtml() : renderHomeMoreHtml(),
    toggleHomeMore,
    toggleViewerMore,
    toggleCardMenu,
    openCardMenuAt,
    closeMenus,
    handleBack,
    getViewMode: () => viewMode,
    getAllMountsForCmd,
    isFullscreen: () => isFullscreen,
    setFilter: (nid) => { filterNode = nid || 'all'; renderGrid(); },
    _resolveEmbedPlanForTest: resolveEmbedPlan,
    openSearch,
    clearOrCloseSearch,
    onSearchBlur,
    onSearchKey,
    onSearch: () => {
      const inp = document.getElementById('webSearchInput');
      searchQ = ((inp && inp.value) || '').trim();
      renderGrid();
    },
  };
})();
