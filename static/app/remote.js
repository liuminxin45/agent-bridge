/* Remote workbench. Only evidence from the current node can change a send target's status. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const UI = window.ABUI;
  const ico = (name, size = 17) => UI.icon(name, { size });
  const esc = s => BridgeApp.esc(String(s ?? ''));
  const bridge = () => window.BridgeApp;
  const ctx = () => hooks.getContext();
  const sourceKey = c => JSON.stringify([c.node, c.tab, c.sid]);
  const storage = {
    get(key) { try { return localStorage.getItem('ab_remote_' + key) || ''; } catch { return ''; } },
    set(key, val) { try { localStorage.setItem('ab_remote_' + key, val); } catch {} },
  };
  const label = n => n?.name || n?.id || '本机';
  const find = id => bridge()?.getNodeList().find(n => n.id === id);
  const name = c => label(find(c.node) || { id: c.node === 'local' ? '本机' : c.node });
  const weak = () => saving() || hooks.isWeakNetwork();
  const when = stamp => {
    if (!stamp) return '暂无记录';
    const seconds = Math.max(0, Math.floor((Date.now() - stamp) / 1000));
    return seconds < 5 ? '刚刚' : seconds < 60 ? seconds + ' 秒前' : seconds < 3600 ? Math.floor(seconds / 60) + ' 分钟前' : new Date(stamp).toLocaleString();
  };
  const elapsed = n => n == null ? '未知' : Math.round(n) + ' ms';
  const row = (k, v, id = '') => '<div class="rm-pair"><span>' + esc(k) + '</span><span' + (id ? ' id="' + id + '"' : '') + '>' + esc(v) + '</span></div>';
  const action = (id, icon, title, hint = '') => '<button type="button" class="rm-item" data-remote="' + id + '">' +
    ico(icon, 18) + '<span>' + esc(title) + (hint ? '<small>' + esc(hint) + '</small>' : '') + '</span>' + ico('chevRight', 14) + '</button>';
  const iconBtn = (id, icon, title) => UI.iconButton({ icon, title, attrs: 'data-remote="' + id + '"' });
  const btn = (key, text, icon, active = false) => UI.button({ label: text, icon, variant: active ? 'tonal' : '', attrs: 'data-remote="' + key + '"' });
  function text(id, value) {
    const el = $(id);
    if (el && el.textContent !== value) el.textContent = value;
  }

  let hooks, dirty = false, probeInFlight, lastProbe = 0, facts = {};
  let failed = 0, directoryKnown = false, offlineBefore = false, sinceSync = 0, syncKey = '', lastAck = null;
  let quality = [], slow = false, manual = storage.get('mode') === 'save', reconnects = 0, streamIssue = 0;
  let overlay = '', panelKey = '', focusFrom, handoff, lastInspector = '', show = storage.get('rail') !== 'off';
  let lastUpload, candidate = '', panelEpoch = 0, qrScript;
  const wide = matchMedia('(min-width: 1200px)');

  function sample(ms) {
    quality.push(ms);
    quality = quality.slice(-5);
    if (quality.filter(v => v != null && v >= 1200).length >= 3 ||
        (quality.length >= 2 && quality.slice(-2).every(v => v == null))) slow = true;
    else if (quality.length === 5 && quality.every(v => v != null && v < 500)) slow = false;
  }
  function saving() { return slow || manual || !!navigator.connection?.saveData; }
  function isOffline(id) {
    if (navigator.onLine === false || failed >= 2) return true;
    if (!id || id === 'local') return false;
    const n = find(id);
    return (!n && directoryKnown) || n?.quality === 'down' || (n?.online === false && n.quality !== 'unknown');
  }
  function path(c) {
    if (!facts.sampled || Date.now() - facts.receivedAt > 43000 || isOffline(c.node)) return '未知';
    const route = c.node === 'local' ? facts.entryPath : facts.targets?.[c.node];
    return route === 'direct' ? '直连' : route === 'relay' ? '中继' : '未知';
  }
  function stats(c) {
    const n = find(c.node);
    const off = isOffline(c.node);
    const entry = failed || !navigator.onLine ? '请求失败' : elapsed(quality.at(-1));
    const hop = c.node === 'local' ? '同一台电脑' : n?.quality === 'down' ? '离线' : elapsed(n?.latency_ms);
    const source = sourceKey(c);
    const live = c.running ? '运行中' : c.live === 'interrupted' ? '已中断' : !c.live ? '等待同步' : '空闲';
    return { off, entry, hop, route: path(c), first: path({node:'local'}),
      ack: lastAck?.key === source ? elapsed(lastAck.ms) : '尚无回执',
      sync: syncKey === source ? when(sinceSync) : '尚未同步',
      live: (off || streamIssue) && c.live ? '上次同步时' + live : live,
    };
  }
  function synced(node, url) {
    if (!hooks) return;
    const c = ctx();
    if (node !== c.node || !c.sid) return;
    if (url && (!url.split('?')[0].endsWith('/' + encodeURIComponent(c.sid)) ||
        (url.match(/^\/api\/(codex|workbuddy)\//)?.[1] || 'agy') !== c.tab)) return;
    syncKey = sourceKey(c);
    sinceSync = Date.now();
    if (streamIssue) { streamIssue = 0; reconnects++; refresh(); }
  }
  function connectionChanged() {
    if (!hooks) return;
    const off = isOffline(ctx().node);
    hooks.syncComposerActionBtn();
    if (!off && offlineBefore) {
      reconnects++;
      offlineBefore = false;
      hooks.restore();
    }
    offlineBefore = off;
    refresh();
  }
  function nodes(ok, ms) {
    if (!hooks) return;
    sample(ok ? ms : null);
    if (ok) { failed = 0; directoryKnown = true; }
    else failed++;
    connectionChanged();
    if (ok && Date.now() - lastProbe > 27000 && !document.hidden) probe(false);
  }
  function changed() {
    if (!hooks) return;
    streamIssue = 0;
    offlineBefore = isOffline(ctx().node);
    refresh();
  }
  async function requestFacts(node) {
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 6000);
    try {
      const data = await bridge().api('/api/workbench', { nodeId: node, cache: 'no-store', signal: ctl.signal });
      return data?.ok ? data : {};
    } catch { return {}; }
    finally { clearTimeout(timer); }
  }
  async function probe(force) {
    if (probeInFlight) return probeInFlight;
    if (!force && Date.now() - lastProbe < 20000) return facts;
    lastProbe = Date.now();
    probeInFlight = (async () => {
      let next = await requestFacts('local');
      for (const delay of [1200, 2300]) {
        if (!next.refreshing || document.hidden) break;
        await new Promise(resolve => setTimeout(resolve, delay));
        next = await requestFacts('local');
      }
      if (next.ok) facts = { ...next, receivedAt: Date.now() };
      refresh();
      return facts;
    })();
    try { return await probeInFlight; } finally { probeInFlight = null; }
  }
  function ack(node, ms) {
    if (hooks && node === ctx().node && Number.isFinite(ms)) {
      lastAck = { key: sourceKey(ctx()), ms }; refresh();
    }
  }

  function links() {
    const all = [];
    const seen = new Set();
    const output = hooks.getOutputs();
    for (const m of output.matchAll(/https?:\/\/[^\s<>"'）】。，、）\x60\])]+/ig)) {
      try {
        const u = new URL(m[0].replace(/[.,;:]+$/, ''));
        if (u.username || u.password || seen.has(u.href)) continue;
        const game = /(^|\.)taptap\.(cn|com|io)$/.test(u.hostname) || /(^|\.)taptapmaker\.com$/.test(u.hostname);
        if (!game && !/^(localhost|127\.0\.0\.1)$/.test(u.hostname) && !/预览|试玩|preview/i.test(output.slice(Math.max(0, m.index - 24), m.index))) continue;
        seen.add(u.href);
        all.push('<a class="rm-item" target="_blank" rel="noopener noreferrer" href="' + esc(u.href) + '">' +
          ico(game ? 'play' : 'external') + '<span>' + (game ? 'TapTap 链接' : '预览链接') + '<small>' + esc(u.host) + '</small></span>' + ico('external', 14) + '</a>');
      } catch {}
      if (all.length === 5) break;
    }
    return all.join('');
  }
  function sections(c, s) {
    const d = BridgeFlow.details();
    return '<section><h3>本轮结果</h3>' +
      (d.last ? action('review','check',d.status || '查看回复与验收','第 '+(d.last.idx+1)+' 条消息') : row('执行状态',s.live)) +
      links() + action('outline','list','会话目录',d.waits.length ? '有版本等待验收' : d.children.length || d.parent ? '查看关联会话' : '按提问定位原文') +
      '</section>' +
      (c.ws || c.tab==='agy'?'<section><h3>工作区当前状态</h3>'+
        (c.ws ? action('git','code','Git 差异','改动归属需核对')+action('files','folder','项目文件') : '') +
        (c.tab==='agy'?action('artifacts','file','会话产物'):'') + '</section>':'') +
      '<section><h3>执行与权限</h3>' + row('目标设备',name(c)) +
      (d.last ? row('执行状态',s.live) : '') +
      (c.running && c.activity ? row('最近活动',when(c.activity),'rmActivity') : '') +
      (c.queued ? row('正在排队',c.queued+' 条') : '') + row('最近同步',s.sync,'rmAge') +
      (c.tab!=='workbuddy' ? action('policy','check','执行权限') : '') +
      (!bridge().isMobile()?action('split','split',$('splitPane').classList.contains('on')?'关闭分屏对照':'分屏对照'):'')+
      action('organize','sliders','整理会话') +
      (weak() || s.off ? action('network','pulse','连接诊断',s.route) : '') + '</section>';
  }
  function workspace(opened) {
    const dr=$('wsDrawer');
    if (!opened) { $('remoteInspector').after(dr); refresh(); return; }
    const useRail=wide.matches && !$('splitPane')?.classList.contains('on') && !$('remotePanel').classList.contains('on');
    if (useRail) {
      show=true; render(); $('remoteInspector').append(dr);
    } else {
      if (overlay !== 'task' || !$('remotePanel').classList.contains('on')) open('task');
      $('remoteBody').append(dr);
    }
  }
  function refresh() {
    if (dirty || !hooks) return;
    dirty = true;
    requestAnimationFrame(() => { dirty = false; render(); });
  }
  function render() {
    const c = ctx(), s = stats(c), key = sourceKey(c);
    if (syncKey !== key || !c.running) streamIssue = 0;
    const signal = $('remoteSignal');
    const bad = s.off || failed > 0 || !!streamIssue;
    const second = s.off ? '离线' : bad ? '重连中' : s.route === '中继' ? '中继' : weak() ? '节流' : '';
    const label=({codex:'Codex',agy:'Antigravity',workbuddy:'WorkBuddy'})[c.tab] || '';
    const owner=c.owner==='desktop'?'桌面端':c.owner==='bridge'?'桥接':c.owner==='unknown'&&c.running?'核对中':'';
    const hint=[name(c),[label,owner].filter(Boolean).join(' '),second].filter(Boolean).join(' · ');
    text('remoteSignal', hint);
    signal.title = hint + ' · 查看连接诊断';
    signal.setAttribute('aria-label', signal.title);
    signal.classList.toggle('limited', !!second);
    const warn = $('remoteBanner');
    warn.hidden = !bad;
    text('rmNotice', s.off ? (c.running ? '已离线，上次同步时仍在运行' : '设备离线，草稿留在本机') : '连接不稳定，正在重新同步');
    const showRail = wide.matches && show && c.sid && !c.web;
    const rail = $('remoteInspector');
    rail.hidden = !showRail;
    const toggle = $('remoteToggle');
    toggle.setAttribute('aria-expanded', String(!!showRail));
    const glyph = showRail ? 'panelLeftClose' : 'panelLeftOpen';
    if (toggle.dataset.icon !== glyph) { toggle.dataset.icon = glyph; toggle.innerHTML = ico(glyph); }
    if (showRail) {
      const html = '<header><h2>会话详情</h2>' + iconBtn('toggle','close','收起详情') + '</header>' + sections(c, s);
      if (html !== lastInspector) {
        // Preserve focus and scroll position while status samples arrive.
        const old = rail.querySelector(':focus')?.dataset.remote;
        const scroll = rail.scrollTop;
        const template = document.createElement('template');
        template.innerHTML = html;
        [...template.content.children].forEach((part, i) => {
          const existing = rail.children[i];
          if (!existing) rail.append(part);
          else if (!existing.isEqualNode(part)) existing.replaceWith(part);
        });
        rail.scrollTop = scroll;
        if (old) rail.querySelector('[data-remote="' + old + '"]')?.focus({preventScroll:true});
        lastInspector = html;
      }
    }
    if (overlay && $('remotePanel').classList.contains('on')) {
      if (panelKey !== key) close();
      else if (overlay === 'network') updateNumbers(c);
    }
  }
  function localTunnel() {
    if (!facts.receivedAt) return '检测中';
    if (Date.now() - facts.receivedAt > 43000) return '检测超时';
    return ({online:'在线', reconnecting:'重连中', timeout:'检测超时', offline:'离线',
      not_installed:'未安装'})[facts.tailscaleStatus] || '未知';
  }
  function numbers(c) {
    const s = stats(c);
    return [
      ['浏览器到入口', s.entry],
      ['本地 Tailscale', localTunnel()],
      ['入口路径', s.first],
      ['入口到目标', s.hop],
      ...(c.node === 'local' ? [] : [['目标路径', s.route]]),
      ['路径采样', when(facts.sampled)],
      ['发送回执耗时', s.ack],
      ...BridgeFlow.timings(),
      ['最近分块上传', lastUpload?.node === c.node ? lastUpload.rate + ' KB/s' : '暂无记录'],
      ['会话同步', s.sync],
      ['重连次数', String(reconnects)],
    ];
  }
  function updateNumbers(c) {
    numbers(c).forEach(([,v], i) => text('rmValue' + i,v));
    text('rmStrategy', manual ? '节流' : weak() ? '自动 · 节流中' : '自动');
    text('rmHealth', isOffline(c.node) ? '连接中断，保留当前设备与草稿。' :
      failed || streamIssue ? '暂时失去响应，正在核对会话状态。' :
        path(c) === '中继' ? '当前经过中继，可开启节流减少图片加载。' :
          path(c) === '未知' ? '暂无有效路径证据。延迟不能判断是否直连。' : '最近一次活动连接为直连。');
  }

  function privateDesktop(raw) {
    const trimmed = String(raw || '').trim();
    if (!/^https:\/\/[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net(?::[0-9]{1,5})?\/?$/i.test(trimmed)) return '';
    try { return new URL(trimmed).origin; } catch { return ''; }
  }
  // A port alone doesn't identify a desktop. Also accept named mounts on
  // older nodes where /api/workbench cannot discover the host.
  function isDesktopMount(mount) {
    const origin = privateDesktop(mount?.url);
    if (!origin) return false;
    if (origin === privateDesktop(facts.desktop)) return true;
    return /(?:^|[^a-z0-9])tail[\s_-]*remote(?:$|[^a-z0-9])/i.test(
      [mount.id, mount.name].join(' '));
  }
  function bindingKey(c) { return 'desktop:' + JSON.stringify([c.node, name(c)]); }
  function desktopControls(c, url, discovered) {
    const state = stats(c);
    const bound = privateDesktop(storage.get(bindingKey(c)));
    candidate = privateDesktop(url) || bound;
    return row('目标设备', name(c)) + (c.sid ? row('当前任务', state.live) : '') +
      '<p>' + (c.running ? '当前任务会继续执行。请避免同时修改同一个文件。' : '在独立页面打开。返回后自动核对会话与待处理请求。') + '</p>' +
      '<div class="ab-field"><label for="rmAddress">TailRemote 私网 HTTPS 地址</label>' +
      '<input id="rmAddress" type="url" placeholder="https://设备.网络.ts.net:7443" autocomplete="off" value="' + esc(candidate) + '"></div>' +
      '<p id="rmBindHint">' + (discovered ? '已从目标设备识别，请核对后打开。' :
        bound ? '使用本浏览器为当前设备保存的地址。' : '填写该设备在 TailRemote 窗口中显示的地址。请先连接同一个 Tailscale 网络。') + '</p>' +
      '<div class="rm-buttons">' + (bound ? btn('forget', '解除绑定') : '') + btn('launch', '确认并打开', 'external', true) + '</div>';
  }
  async function desktop(c, epoch) {
    const body = $('remoteBody');
    body.innerHTML = '<p>正在核对 ' + esc(name(c)) + ' 的远程桌面地址…</p>';
    let data = c.node === 'local' ? await probe(true) : isOffline(c.node) ? {} : await requestFacts(c.node);
    if (data.refreshing && c.node !== 'local') {
      await new Promise(resolve => setTimeout(resolve, 1600));
      if (epoch !== panelEpoch) return;
      data = await requestFacts(c.node);
    }
    if (epoch !== panelEpoch || panelKey !== sourceKey(ctx())) return;
    const discovered = privateDesktop(data.desktop);
    const bound = privateDesktop(storage.get(bindingKey(c)));
    body.innerHTML = desktopControls(c, discovered || bound, !!discovered);
    if (bound && discovered && discovered !== bound) text('rmBindHint','设备地址已变更。请重新核对后确认绑定。');
  }
  function launch(c) {
    const url = privateDesktop($('rmAddress')?.value);
    if (!url) return text('rmBindHint','请使用完整的 https:// 主机名和端口，仅支持 ts.net 私网地址，不接受链接参数。');
    if (sourceKey(c) !== panelKey) return close();
    if (candidate !== url) {
      candidate = url;
      text('rmBindHint', '请确认 ' + url + ' 是 ' + name(c) + ' 的私网桌面，然后再次点击打开。');
      return;
    }
    storage.set(bindingKey(c), url);
    if (c.sid && !c.web) hooks.saveDraft();
    const scroller = $('msgScroll');
    handoff = { key: sourceKey(c), top: scroller.scrollTop, pinned: scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop < 48 };
    close();
    window.open(url, '_blank', 'noopener,noreferrer');
  }
  function resume() {
    if (!handoff || document.hidden) return;
    const saved = handoff;
    handoff = null;
    if (saved.key !== sourceKey(ctx())) return;
    hooks.loadNodes();
    hooks.restore();
    if (!saved.pinned) $('msgScroll').scrollTop = saved.top;
    refresh();
  }
  async function phone(epoch) {
    const data = await probe(true);
    if (epoch !== panelEpoch) return;
    // QR codes never contain query parameters, session IDs, tokens or a public hostname.
    const addr = /^http:\/\/100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}:\d+\/$/.test(data.mobile) ? data.mobile : '';
    const body = $('remoteBody');
    if (!addr) {
      body.innerHTML = '<p>暂时无法获取本机 Tailscale 地址。请确认主机已联网。</p>' + btn('phone','重新检查','refresh');
      return;
    }
    body.innerHTML = '<p>手机连接同一个 Tailscale 网络后扫码，进入这台桥的对话列表。</p><canvas id="rmQR" role="img" aria-label="Agent Bridge 私网入口二维码"></canvas><div class="rm-summary" id="rmURL">' + esc(addr) + '</div>' + btn('copyURL','复制私网入口','copy');
    try {
      if (!window.BridgeQR) {
        if (!qrScript) qrScript = new Promise((resolve, reject) => {
          const script = document.createElement('script');
          script.src = '/static/qr.js?v=' + UI.VERSION;
          script.onload = resolve; script.onerror = reject; document.head.append(script);
        });
        await qrScript;
      }
      if (epoch !== panelEpoch) return;
      const qr = window.BridgeQR(addr), count = qr.getModuleCount(), el = $('rmQR');
      el.width = el.height = (count + 8) * 8;
      const g = el.getContext('2d');
      g.fillStyle = 'white'; g.fillRect(0,0,el.width,el.height); g.fillStyle = 'black';
      for (let y = 0; y < count; y++) for (let x = 0; x < count; x++) if (qr.isDark(y,x)) g.fillRect((x+4)*8,(y+4)*8,8,8);
    } catch {
      qrScript = null;
      if (epoch === panelEpoch) $('rmQR')?.replaceWith('无法生成二维码，请复制地址。');
    }
  }
  function close() {
    if ($('remoteBody')?.contains($('wsDrawer'))) { toggleWsDrawer(false); return; }
    panelEpoch++;
    window.closeModal('remotePanel');
    focusFrom?.focus?.({ preventScroll: true });
  }
  function open(id) {
    if ($('wsDrawer').classList.contains('on')) toggleWsDrawer(false);
    const panel = $('remotePanel'), shell = $('remoteContent'), c = ctx();
    const epoch = ++panelEpoch;
    if (!panel.classList.contains('on')) focusFrom = document.activeElement;
    overlay = id; panelKey = sourceKey(c);
    let header = '', body = '';
    switch (id) {
      case 'network':
        header = name(c) + ' · 连接诊断';
        body = numbers(c).map(([k,v],i) => row(k,v,'rmValue' + i)).join('') +
          '<p id="rmHealth"></p><div class="rm-pair"><span>加载策略</span><span id="rmStrategy"></span></div>' +
          '<div class="rm-select">' + ['自动','节流'].map((m,i) => '<button type="button" data-remote="' + (i ? 'save' : 'auto') + '" aria-pressed="' + (manual === !!i) + '">' + m + '</button>').join('') +
          '</div><p>节流时减少预加载，原图按需打开。文字和审批照常同步。</p>' +
          action('phone','newChat','连接手机') + action('pair','refresh','同步阅读进度') +
          '<div class="rm-buttons">' + btn('diagnostic','脱敏诊断','copy') + btn('retry','重新检查','refresh',true) + '</div>';
        break;
      case 'diagnostic':
        header = '脱敏诊断';
        body = '<p>只复制下列状态，不包含设备名称、地址、会话内容和文件名。</p><div id="rmSummary" class="rm-summary">' +
          esc(numbers(c).map(([k,v]) => k + ' ' + v).join('\n') + '\n加载模式 ' + (weak() ? '节流' : '自动') + '\n执行状态 ' + stats(c).live) + '</div>' + btn('copy','复制诊断','copy',true);
        break;
      case 'desktop': header = '打开远程桌面'; break;
      case 'phone': header = '连接手机'; body = '<p>正在读取私网入口…</p>'; break;
      default: header = '会话详情'; body = sections(c,stats(c));
    }
    shell.innerHTML = '<header><h2 id="remoteHeading">' + esc(header) + '</h2>' + iconBtn('close','close','关闭') + '</header><div id="remoteBody" class="ab-dialog-body">' + body + '</div>';
    if (!panel.classList.contains('on')) window.openModal('remotePanel');
    shell.querySelector('button').focus({preventScroll:true});
    if (id === 'network') { updateNumbers(c); probe(false); }
    if (id === 'desktop') desktop(c, epoch);
    if (id === 'phone') phone(epoch);
  }
  function toggle() {
    if ($('wsDrawer')?.classList.contains('on')) return toggleWsDrawer(false);
    if (!wide.matches || $('splitPane')?.classList.contains('on')) return open('task');
    show = !show;
    storage.set('rail',show ? 'on' : 'off');
    refresh();
  }
  async function handle(ev) {
    const target = ev.target.closest('[data-remote]');
    if (!target) return;
    const id = target.dataset.remote;
    switch (id) {
      case 'close': close(); break;
      case 'toggle': toggle(); break;
      case 'copy': case 'copyURL': bridge().copyPlainText($(id === 'copy' ? 'rmSummary' : 'rmURL').textContent); break;
      case 'save': case 'auto':
        manual = id === 'save';
        storage.set('mode',id);
        open('network'); refresh(); break;
      case 'retry':
        target.disabled = true;
        try {
          await Promise.all([hooks.loadNodes(), probe(true)]);
          if (!isOffline(ctx().node)) hooks.restore();
          bridge().toast(isOffline(ctx().node) ? '尚未恢复连接' : '已更新连接状态');
        } finally { target.disabled = false; }
        break;
      case 'policy': window.BridgeInbox.openPolicy(); break;
    case 'split': close(); toggleSplitPane(); break;
    case 'organize': window.openSessionActionSheet(ctx().sid,{current:true}); break;
      case 'pair': close(); BridgeFlow.pair(); break;
      case 'outline': close(); BridgeFlow.outline(); break;
      case 'review': {
        const m=BridgeFlow.details().last;
        close(); if(m) BridgeFlow.review(m); break;
      }
      case 'launch': launch(ctx()); break;
      case 'forget':
        storage.set(bindingKey(ctx()), '');
        $('remoteBody').innerHTML = desktopControls(ctx(), '', false);
        break;
      case 'git': case 'files': case 'artifacts': window.openWsTabFromMenu(id); break;
      default: open(id);
    }
  }
  function init(options) {
    hooks = options;
    $('queuedTurnsTray').insertAdjacentHTML('beforebegin','<div id="remoteBanner" role="status" hidden><span id="rmNotice"></span>' + btn('retry','重连','refresh') + '</div>');
    for (const el of [$('remotePanel'), $('remoteInspector'), $('remoteBanner')]) el.addEventListener('click',handle);
    $('remotePanel').addEventListener('click', ev => { if (ev.target === $('remotePanel')) close(); });
    wide.addEventListener('change',()=>{if($('wsDrawer')?.classList.contains('on')) toggleWsDrawer(false); refresh();});
    const title=$('chatTitle');
    title.nextElementSibling?.addEventListener('click',toggle);
    title.tabIndex=0; title.role='button'; title.title='会话详情';
    title.onclick=()=>{if(ctx().sid) toggle();};
    title.onkeydown=ev=>{if(ev.key==='Enter' || ev.key===' '){ev.preventDefault(); title.click();}};
    window.addEventListener('ab:inbox', refresh);
    window.addEventListener('offline',connectionChanged);
    window.addEventListener('online', () => { hooks.loadNodes(); connectionChanged(); });
    window.addEventListener('focus',resume);
    document.addEventListener('visibilitychange',resume);
    window.addEventListener('pageshow',resume);
    setInterval(() => {
      if (document.hidden) return;
      text('rmAge', stats(ctx()).sync);
      text('rmActivity', when(ctx().activity));
      if ($('remotePanel').classList.contains('on') && overlay === 'network') updateNumbers(ctx());
    }, 5000);
    refresh();
  }
  window.BridgeRemote = { init, workspace, refresh, changed, open, toggle, sample, ack, synced, nodes, isOffline, saving, isDesktopMount,
    uploaded(node, bytes, ms) {
      if (ms > 0 && bytes > 0) lastUpload = { node, rate: Math.max(1,Math.round(bytes * 1000 / 1024 / ms)) };
    },
    disconnected: () => { if (!streamIssue) streamIssue = Date.now(); refresh(); },
  };
})();
