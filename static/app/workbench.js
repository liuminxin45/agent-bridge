/* One navigation shell. Agent actions always use the selected conversation's target. */
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const ui = window.ABUI, app = () => window.BridgeApp;
  const agents = {agy:'Antigravity',codex:'Codex',workbuddy:'WorkBuddy'};
  const mobile = matchMedia('(max-width: 820px)');
  const dark = matchMedia('(prefers-color-scheme: dark)');
  const esc = value => ui.esc(String(value??''));
  const icon = (name, title, attrs, className='') => ui.iconButton({icon:name, title, attrs, className, iconSize:19});
  const bell = () => icon('bell','最近提醒','data-notice-bell onclick="openEventsModal(\'history\')"');
  const scope = () => window.BridgeInbox?.scope() || 'here';
  const across = () => ['all','nodes'].includes(scope());
  const allAgents = () => ['all','agents'].includes(scope());
  let hooks;
  function sync() {
    if (!hooks) return;
    const t=app().getCurTab(), id=app().getCurNode();
    const n=hooks.getSwitchableNodes().find(n=>n.id===id);
    const where=across()?'全部设备':n?hooks.nodeSelLabel(n):id;
    const who=allAgents()?'全部 Agent':agents[t];
    if ($('nodeSelLabel').textContent!==where) $('nodeSelLabel').textContent=where;
    $('scopeAgent').textContent=' · '+who;
    $('nodeSel').title=where+' · '+who+'，切换范围';
    $('nodeSel').setAttribute('aria-label',$('nodeSel').title);
    $('sessionFilters').hidden=hooks.isArchived();
    if ($('scopePanel').classList.contains('on')) updateAgentRows();
  }
  function updateAgentRows() {
    for (const t of hooks.getVisibleBarAgents()) {
      const item=$('tab-'+t);
      const active=!allAgents() && t===app().getCurTab();
      item.setAttribute('aria-selected',String(active));
      item.classList.toggle('active',active);
      const meta=hooks.getQuotaTooltipForTab(t);
      const hint=item.querySelector('.wb-quota');
      if (hint && meta!==hint.textContent) hint.textContent=meta || '';
    }
  }
  function agent(t) {
    const current=app().getCurTab();
    const next=across() ? (t?'nodes':'all') : (t?'here':'agents');
    closeModal('scopePanel');
    if (t && current!==t) switchTab(t);
    BridgeInbox.setScope(next);
  }
  const option=(label,attrs,active=false,detail='')=>'<button type="button" class="wb-option" '+attrs+' aria-pressed="'+active+'"><span>'+esc(label)+(detail?'<small>'+esc(detail)+'</small>':'')+'</span>'+(active?ui.icon('check',{size:18}):'')+'</button>';
  function openScope(manage=false) {
    const nodes=hooks.getSwitchableNodes();
    const installed=hooks.getInstalledAgents(), visible=hooks.getVisibleBarAgents();
    const id=app().getCurNode();
    $('scopeHeading').textContent=manage?'Agent 管理':'设备与 Agent';
    $('scopeDevices').innerHTML='<h3>目标设备</h3>'+nodes.map(n=>option(hooks.nodeSelLabel(n),'data-pick-node="'+esc(n.id)+'"',!across()&&id===n.id)).join('')+
      (nodes.length>1?option('全部设备','data-pick-node=""',across(),'合并查看，消息仍发给原设备'):'');
    $('scopeOptions').innerHTML=(visible.length>1||allAgents()?option('全部 Agent','data-all-agents',allAgents()):'')+
      installed.filter(t=>!visible.includes(t)).map(t=>option(agents[t],'data-launch="'+t+'"',false,hooks.getClientState(t).state==='needs_login'?'需要登录':'点击启动')).join('')+
      (installed.length?'':'<p>未检测到已安装的 Agent，请检查设备或连接。</p>')+
      '<button class="wb-option" data-diagnose>设备与连接诊断'+ui.icon('chevRight')+'</button>';
    openModal('scopePanel');
    updateAgentRows();
  }
  function handleScope(e) {
    const b=e.target.closest('button');
    if (!b) return;
    const d=b.dataset;
    if ('pickNode' in d) {
      const next=d.pickNode;
      closeModal('scopePanel');
      if (next && next!==app().getCurNode()) switchNode(next);
      BridgeInbox.setScope(next?(allAgents()?'agents':'here'):(allAgents()?'all':'nodes'));
    } else if ('allAgents' in d) agent('');
    else if ('launch' in d) {closeModal('scopePanel'); app().launchAgentClient(d.launch);}
    else if ('diagnose' in d) BridgeRemote.open('network');
  }
  function preference() {
    try { return localStorage.getItem('bridge_theme') || 'system'; } catch { return 'system'; }
  }
  function applyTheme(mode,save=true) {
    const value=mode==='system'?(dark.matches?'dark':'light'):mode;
    document.documentElement.dataset.theme=value;
    if (save) try {
      if (mode==='system') localStorage.removeItem('bridge_theme');
      else localStorage.setItem('bridge_theme',mode);
    } catch { app().toast('无法保存外观，仅本次有效'); }
    hooks.applyThemeUI();
  }
  function appearance() {
    $('themeChoices').innerHTML=Object.entries({system:'跟随系统',light:'浅色',dark:'深色'})
      .map(([id,label])=>option(label,'data-theme-choice="'+id+'"',id===preference())).join('');
    openModal('appearancePanel');
  }
  function placeNav() {
    const where=mobile.matches?document.querySelector('.app-shell'):$('sidebar');
    if ($('mobileBottomNav').parentNode!==where) where.appendChild($('mobileBottomNav'));
  }

  function handleKey(e) {
    if (e.isComposing || e.defaultPrevented) return;
    if (e.target.matches('.ws-file-row') && [' ','Enter'].includes(e.key)) {e.preventDefault(); e.target.click();return;}
    if (e.target.closest('#flowContent') && ['ArrowDown','ArrowUp'].includes(e.key) && !e.target.matches('input,textarea,select')) {
      const items=[...$('flowContent').querySelectorAll('button:not(:disabled)')].filter(b=>b.getClientRects().length);
      if(items.length) {
        e.preventDefault();
        items[(items.indexOf(e.target)+(e.key==='ArrowUp'?-1:1)+items.length)%items.length].focus();
      }
      return;
    }
    const row=e.target.closest('.session-item');
    if (row && (e.key==='ContextMenu'||e.key==='F10'&&e.shiftKey)) {
      e.preventDefault(); openSessionActionSheet(row.dataset.sid); return;
    }
    const group=e.target.closest('.ix-filters,.ab-bottom-nav,.agent-tabs');
    if (group&&['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home','End'].includes(e.key)) {
      const buttons=[...group.querySelectorAll('button:not(:disabled)')].filter(b=>b.getClientRects().length);
      const n=buttons.length;
      const i=e.key==='Home'?0:e.key==='End'?n-1:(buttons.indexOf(e.target)+n+(['ArrowRight','ArrowDown'].includes(e.key)?1:-1))%n;
      e.preventDefault(); buttons[i]?.focus();
      if (group.id==='sessionFilters') buttons[i]?.click();
      return;
    }
    if (e.key!=='Tab') return;
    const host=$(history.state?.layer?.id);
    if (!host?.classList.contains('on')) return;
    const items=[...host.querySelectorAll('button:not(:disabled),a[href],input:not(:disabled),select:not(:disabled),textarea:not(:disabled),summary,[tabindex="0"]')].filter(el=>el.getClientRects().length);
    if (!items.length) return;
    if (!host.contains(e.target) || (e.shiftKey ? e.target===items[0] : e.target===items.at(-1))) {
      e.preventDefault(); (e.shiftKey?items.at(-1):items[0]).focus();
    }
  }

  // Only the grip/heading can dismiss a sheet. Scrolling code and selecting text stay native.
  function bindDismiss() {
    let start;
    document.addEventListener('pointerdown',e=>{
      start=null;
      if (!mobile.matches || !e.isPrimary || e.target.closest('button,input,textarea,select,a')) return;
      const handle=e.target.closest('.ab-sheet-grip,.ab-dialog-head,.mobile-action-heading');
      const host=handle?.closest('.ab-modal.on,.ab-sheet.on');
      if (host && !host.querySelector('form:invalid,[data-dirty="true"]')) {
        start={id:e.pointerId,host,y:e.clientY,x:e.clientX};
        handle.setPointerCapture(e.pointerId);
      }
    });
    document.addEventListener('pointerup',e=>{
      if (!start || start.id!==e.pointerId) return;
      const {x,y,host}=start; start=null;
      if (e.clientY-y>75 && Math.abs(e.clientX-x)<40 && host.id===history.state?.layer?.id) hooks.closeMobileLayer(host.id);
    });
    document.addEventListener('pointercancel',()=>{start=null;});
  }
  function init(api) {
    hooks=api;
    placeNav(); mobile.addEventListener('change',placeNav);
    $('rmSearch').insertAdjacentHTML('afterend',bell());
    $('rmSearch').title='搜索会话、消息和文件 (Ctrl+K)';
    $('archBar').insertAdjacentHTML('beforebegin','<div id="sessionFilters" class="ix-filters" role="group" aria-label="筛选会话"></div>');
    document.querySelector('.chat-header').insertAdjacentHTML('afterbegin',icon('chevLeft','返回会话列表','onclick="backToList()"','wb-back'));
    document.querySelector('.chat-actions').insertAdjacentHTML('afterbegin',icon('search','搜索会话内容','onclick="openCmdPalette(true)"','wb-find')+bell());
    $('chatTitle').insertAdjacentHTML('afterend',ui.icon('chevDown',{size:14}));
    $('scopePanel').addEventListener('click',handleScope);
    for (const btn of document.querySelectorAll('[data-dismiss]')) btn.innerHTML=ui.icon('close');
    for (const t of Object.keys(agents)) $('tab-'+t).insertAdjacentHTML('beforeend','<small class="wb-quota"></small>');
    $('themeChoices').onclick=e=>{
      const mode=e.target.closest('[data-theme-choice]')?.dataset.themeChoice;
      if (mode) { applyTheme(mode); closeModal('appearancePanel'); }
    };
    dark.addEventListener('change',()=>{if (preference()==='system') applyTheme('system',false);});
    window.addEventListener('storage',e=>{if (e.key==='bridge_theme') applyTheme(preference(),false);});
    document.addEventListener('keydown',handleKey);
    bindDismiss(); sync();
  }
  window.BridgeWorkbench={init, sync, openScope, agent, appearance};
})();
