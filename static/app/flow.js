/* Reading positions, per-message actions and search share one node-local record set. */
(() => {
  'use strict';
  const app = () => window.BridgeApp, ui = window.ABUI;
  const $ = id => document.getElementById(id);
  const esc = s => app().esc(String(s ?? ''));
  const ctx = () => app().flowContext();
  const key = c => JSON.stringify([c.node,c.agent,c.sid]);
  const active = c => key(ctx()) === key(c) && !ctx().web;
  const name = n => app().getNodeList().find(x => x.id === n)?.name || n;
  const labels = {agy:'Antigravity',codex:'Codex',workbuddy:'WorkBuddy'};
  const error = e => app().toast(e.message || '请求未完成');
  const profileKey = n => 'ab.reading.' + n;
  const profiles = new Map(), data = new Map(), loading = new Map(), refreshed = new Map();
  function profile(n) {
    if (profiles.has(n)) return profiles.get(n);
    let id;
    try { id = localStorage.getItem(profileKey(n)); } catch {}
    if (!/^[a-f0-9]{64}$/.test(id)) {
      id = Array.from(crypto.getRandomValues(new Uint8Array(32)),b => b.toString(16).padStart(2,'0')).join('');
      try { localStorage.setItem(profileKey(n),id); } catch {}
    }
    profiles.set(n,id);
    return id;
  }
  async function rpc(n,op,args={},signal) {
    const j = await app().api('/api/reading',{method:'POST',nodeId:n,signal,
      headers:{'Content-Type':'application/json'},body:JSON.stringify({op,profile:profile(n),...args})});
    if (!j?.ok) throw Error(j?.error || '这台设备尚未支持阅读同步');
    return j;
  }
  const rows = n => data.get(n) || [];
  const find = (c,kind,ref='latest') => rows(c.node).find(x=>x.agent===c.agent && x.sid===c.sid && x.kind===kind && x.ref===ref);
  const parent = c => rows(c.node).find(x=>['child','branch'].includes(x.kind) && x.data.childAgent===c.agent && x.data.childId===c.sid);
  const children = c => rows(c.node).filter(x=>['child','branch'].includes(x.kind) && x.agent===c.agent && x.sid===c.sid);
  function invalidate() { window.BridgeInbox?.invalidate?.(); window.BridgeRemote?.refresh(); }
  async function load(n,force=false) {
    if (loading.has(n)) return loading.get(n);
    if (!force && Date.now() - (refreshed.get(n)||0) < 30000) return;
    const owner=profile(n);
    const promise=rpc(n,'list').then(j=>{
      if(profile(n)!==owner) return;
      if(!Array.isArray(j.records)) return;
      data.set(n,j.records); window.BridgeWebhooks?.ingestReviews(n,j.records); refreshed.set(n,Date.now());
      for(const r of j.records) if(r.kind==='group' && r.ref==='fold') app().flowFold(n,r.agent,r.data.source,r.data.action==='open');
      for(const r of j.records) if(r.kind==='read' && r.data.seen) app().flowSeen(n,r.agent,r.sid,r.data.seen);
      invalidate();
    }).finally(()=>loading.delete(n));
    loading.set(n,promise);
    return promise;
  }
  async function mark(c,kind,ref,value,remove=false) {
    await load(c.node);
    const old=find(c,kind,ref), owner=profile(c.node);
    const args={agent:c.agent,sid:c.sid,kind,ref,data:value,expected:old?.rev || 0,remove};
    try {
      const j=await rpc(c.node,'mark',args);
      if(owner!==profile(c.node)) return;
      const next=rows(c.node).filter(r=>!(r.agent===c.agent && r.sid===c.sid && r.kind===kind && r.ref===ref));
      if(!j.removed && j.record) next.unshift(j.record);
      data.set(c.node,next); window.BridgeWebhooks?.ingestReviews(c.node,next);
      if(kind!=='read') invalidate();
    } catch(e) { refreshed.delete(c.node); throw e; }
  }
  function ref(m) {
    let h=2166136261;
    const s=text(m) + JSON.stringify((m.attachments||[]).map(a => a.id || a.name));
    for(let i=0;i<s.length;i++) h=Math.imul(h^s.charCodeAt(i),16777619);
    return [m.idx,m.ts||0,(h>>>0).toString(36)].join('.');
  }
  function text(m) { return String(m.text || m.content || ''); }
  function meta(m) { return {idx:m.idx,ts:m.ts||0,length:text(m).length,label:text(m).replace(/\s+/g,' ').slice(0,80)}; }
  function button(label,fn,sub,cls='flow-row') {
    const el=document.createElement('button');
    el.type='button'; el.className=cls; el.textContent=label;
    if(sub) { const sm=document.createElement('small'); sm.textContent=sub; el.append(sm); }
    el.onclick=async()=>{
      if(el.disabled) return;
      el.disabled=true;
      try { await fn(el); } catch(e) { error(e); } finally { el.disabled=false; }
    };
    return el;
  }
  function para(label) { const p=document.createElement('p'); p.textContent=label; return p; }
  function panel(title) {
    const body=$('flowContent');
    $('flowHeading').textContent=title;
    $('flowDismiss').innerHTML=ui.icon('close',{size:18});
    body.replaceChildren();
    if(!$('flowPanel').classList.contains('on')) openModal('flowPanel');
    return body;
  }
  const close=()=>closeModal('flowPanel');
  function pair() {
    const n=ctx().node, body=panel('同步阅读进度');
    const code=document.createElement('input');
    code.placeholder='输入另一端的同步码'; code.autocomplete='off';
    body.append(para('仅在你信任的设备之间同步 ' + name(n) + ' 的阅读位置、收藏、会话整理与验收记录。'),
      button('生成一次性同步码',async el=>{
        const result=await rpc(n,'pair');
        el.textContent=result.code+' · 两分钟内有效';
        setTimeout(()=>{el.textContent='重新生成同步码';},120000);
      }),code,button('使用另一端的记录',async()=>{
        if(!confirm('此浏览器将切换到另一端的阅读记录，原记录不会自动合并。')) return;
        const result=await rpc(n,'join',{code:code.value});
        localStorage.setItem(profileKey(n),result.profile);
        profiles.set(n,result.profile); data.delete(n);
        await loading.get(n)?.catch(()=>{}); await load(n,true); close(); app().toast('阅读同步已启用');
      }));
  }

  let position='', pending=false, readingEpoch=0, saveTimer, forced=false;
  function resetReading() { $('flowBack')?.remove(); ++readingEpoch; clearTimeout(saveTimer); position=''; pending=false; }
  function atLatest() { position=key(ctx()); pending=false; ++readingEpoch; remember(); }
  function resume() {
    const c=ctx();
    if(!c.sid || c.web || !c.messages.length || position===key(c)) return;
    position=key(c); pending=true;
    const ticket=++readingEpoch;
    load(c.node).then(async()=>{
      if(!active(c) || ticket!==readingEpoch || forced || ctx().past) return;
      const r=find(c,'read')?.data;
      if(r?.action==='anchor') await app().historyJump(r);
    }).catch(()=>{}).finally(()=>{
      if(ticket===readingEpoch) { pending=false; remember(); }
    });
  }
  function remember() {
    clearTimeout(saveTimer);
    if(!app() || document.hidden || pending || forced) return;
    const c=ctx(), sc=$('msgScroll');
    if(!c.sid || c.web || !sc.clientHeight || !$('msgList').children.length) return;
    saveTimer=setTimeout(async()=>{
      if(!active(c)||document.hidden||pending||!sc.clientHeight||!data.has(c.node)) return;
      const bottom=!ctx().past && sc.scrollHeight-sc.scrollTop-sc.clientHeight<64;
      const top=sc.getBoundingClientRect().top;
      const el=[...$('msgList').querySelectorAll('[data-reading-idx]')].find(x=>x.getBoundingClientRect().bottom>top+4);
      if(!el) return;
      const m=ctx().messages.find(m=>m.idx===Number(el.dataset.readingIdx));
      if(!m) return;
      const seen=bottom ? Math.max(0,...ctx().messages.map(x=>Number(x.ts)||0)) : find(c,'read')?.data.seen||0;
      const value={idx:m.idx,ts:m.ts||0,offset:Math.round(top-el.getBoundingClientRect().top),seen,action:bottom?'latest':'anchor'};
      if(seen) app().flowSeen(c.node,c.agent,c.sid,seen);
      if(JSON.stringify(value)!==JSON.stringify(find(c,'read')?.data)) mark(c,'read','latest',value).catch(()=>{});
    },800);
  }
  async function jump(c,m) {
    forced=true; close();
    try {
      await app().jumpToSession(c.node,c.agent,c.sid);
      if(active(c) && m) await app().historyJump(m);
    } finally { forced=false; remember(); }
  }
  let within=null;
  function searchWithin(requested) {
    const c=ctx();
    within=requested && c.sid?{node:c.node,agent:c.agent,sid:c.sid}:null;
    if (within) mode='messages';
    initFilters();
    $('cmdInput').placeholder=within?'在此会话查找消息或附件…':'搜索设备、会话、项目和文件…';
    $('cmdPalette').querySelector('.ab-dialog-head > span').textContent=within?'在当前会话查找':'搜索';
  }
  let mode='all', queryTimer, controller, lastQuery='', selectedNode='', selectedAgent='', lastMode='';
  function initFilters() {
    const box=$('flowFilters');
    if(box.children.length) return;
    box.innerHTML='<div class="flow-tabs"></div><div class="flow-fields" hidden><select aria-label="搜索设备" id="flowDevice"></select><select id="flowAgent" aria-label="搜索 Agent"></select><select id="flowRole" aria-label="消息类型"><option value="">全部类型</option><option value="user">提问</option><option value="model">回复</option><option value="file">附件名</option></select><input id="flowProject" placeholder="项目" aria-label="项目"><input type="date" id="flowSince" aria-label="起始日期"></div>';
    for(const [id,label] of [['all','全部'],['messages','消息'],['save','收藏']]) {
      const b=button(label,()=>{if(id==='all')searchWithin(false);mode=id; renderCmdPalette();},null,'flow-tab');
      b.dataset.mode=id; box.firstChild.append(b);
    }
    box.onchange=()=>renderCmdPalette();
    $('flowProject').oninput=()=>renderCmdPalette();
  }
  function choices(el,options,initial) {
    const sig=JSON.stringify(options);
    if(el.dataset.sig===sig) return;
    el.dataset.sig=sig;
    el.replaceChildren(...options.map(([id,text])=>new Option(text,id)));
    el.value=initial;
  }
  function result(c,h) {
    return button(h.snippet || h.label || '原消息',async()=>{
      lastQuery=$('cmdInput').value; lastMode=mode;
      await jump(c,h);
      if(active(c)) {
        let back=$('flowBack');
        if(!back) { back=button('返回搜索',()=>{mode=lastMode; openCmdPalette(); $('cmdInput').value=lastQuery; renderCmdPalette(); back.remove();},null,'flow-back'); back.id='flowBack'; $('msgScroll').after(back); }
        back.dataset.key=key(c);
      }
    },[name(c.node),labels[c.agent],h.title,h.files,h.ts && new Date(h.ts).toLocaleDateString()].filter(Boolean).join(' · '));
  }
  function search(q,list) {
    clearTimeout(queryTimer); controller?.abort();
    initFilters();
    const c=ctx(), nodes=app().getNodeList();
    if(selectedNode!==c.node || selectedAgent!==c.agent) {
      selectedNode=c.node; selectedAgent=c.agent;
      $('flowDevice').dataset.sig=''; $('flowAgent').dataset.sig='';
    }
    choices($('flowDevice'),[...nodes.map(n=>[n.id,n.name]),['*','全部设备']],c.node);
    choices($('flowAgent'),[...Object.entries(labels),['*','全部 Agent']],c.agent);
    for(const el of $('flowFilters').querySelectorAll('.flow-tab')) el.setAttribute('aria-pressed',String(el.dataset.mode===mode));
    $('flowFilters').lastChild.hidden=mode==='all';
    $('flowAgent').hidden=$('flowDevice').hidden=!!within;
    if(mode==='all' && (!q || c.web)) return false;
    if(mode!=='all') list.replaceChildren();
    const ac=controller=new AbortController(), signal=ac.signal;
    const tab=within?.agent || (mode==='all'?c.agent:$('flowAgent').value), n=within?.node || (mode==='all'?c.node:$('flowDevice').value);
    const targetId=within?.sid;
    const values=mode==='all'?{}:{role:$('flowRole').value,project:$('flowProject').value,since:$('flowSince').valueAsNumber || 0};
    queryTimer=setTimeout(()=>{
      if(signal.aborted) return;
      const target=document.createElement('div'); target.id='flowMatches';
      list.append(target);
      if(!q && mode==='messages') { target.append(para('输入正文或附件名')); return; }
      for(const node of n==='*'?nodes.map(x=>x.id):[n]) {
        const box=document.createElement('div'); target.append(box);
        if(mode==='save') {
          load(node,true).then(()=>{
            if(signal.aborted) return;
            const saved=rows(node).filter(r=>r.kind==='save' && (!targetId || r.sid===targetId) && (tab==='*'||tab===r.agent) &&
              (!q || (r.data.label||'').toLowerCase().includes(q)) && (!values.since || r.data.ts>=values.since) &&
              (!values.project || (r.data.workspace||'').includes(values.project)) &&
              (!values.role || r.data.action===values.role || (values.role==='file' && r.data.message)));
            if(!saved.length) box.append(para(name(node)+' · 暂无匹配的收藏'));
            for(const r of saved) box.append(result({...r,node},{...r.data,ref:r.ref}));
          }).catch(()=>box.append(para(name(node)+' · 收藏暂不可用')));
          continue;
        }
        for(const agent of tab==='*'?Object.keys(labels):[tab]) {
          const part=document.createElement('section'); box.append(part);
          const title=name(node)+' · '+labels[agent];
          const more=async(offset=0)=>{
            const status=para(title+' · 正在搜索'); part.append(status);
            try {
              const r=await rpc(node,'search',{agent,q,offset,...values,sid:targetId},signal);
              if(signal.aborted) return;
              status.remove();
              for(const h of r.items) if(!targetId || h.sid===targetId) part.append(result({node,agent,sid:h.sid},h));
              if(r.more) part.append(button('更多结果',b=>{b.remove(); return more(offset+r.items.length);}));
              if(r.remaining) part.append(button('还有 '+r.remaining+' 个会话待索引，继续查找',()=>{part.replaceChildren(); return more();},title));
              else if(!r.items.length && mode!=='all') part.append(para(title+' · 无匹配消息'));
            } catch(e) { if(!signal.aborted) status.textContent=title+' · 暂时无法搜索'; }
          };
          more();
        }
      }
    },mode==='save'?0:320);
    return mode!=='all';
  }

  async function evidence(m) {
    const c=ctx(), body=panel('关联交付记录');
    const query=document.createElement('input');
    query.placeholder='Easel 运行 ID，留空查最新';
    const box=document.createElement('div');
    async function show(runId) {
      const wait=para('正在核对工作区与运行记录…'); box.replaceChildren(wait);
      const args={agent:c.agent,sid:c.sid,runId,idx:m.idx,ts:m.ts || 0};
      try {
        const {evidence:r}=await rpc(c.node,'evidence',args);
        if(!active(c)||!wait.isConnected) return;
        box.replaceChildren(para(r.connected?r.summary:'未连接到这一项目的运行记录'));
        if(!r.connected) return;
        box.append(para([r.version,r.updatedAt,r.runId].filter(Boolean).join(' · ')));
        if(r.playUrl && r.mountId && /^\/api\/games\/runs\/[a-f0-9]{32}\/play\/$/.test(r.playUrl)) {
          const a=document.createElement('a'); a.className='flow-row'; a.textContent='打开 Easel 试玩';
          a.target='_blank'; a.rel='noopener noreferrer';
          a.href=(c.node==='local'?'':'/n/'+encodeURIComponent(c.node))+'/p/'+encodeURIComponent(r.mountId)+r.playUrl;
          box.append(a);
        }
        box.append(button('关联到第 '+(m.idx+1)+' 条消息',async()=>{
          const {linked}=await rpc(c.node,'evidence',{...args,bind:true,expectedId:r.runId});
          await load(c.node,true);
          if(linked.sid!==c.sid || linked.agent!==c.agent || linked.data.idx!==m.idx) {
            box.replaceChildren(button('已关联到其他消息，查看原文',()=>jump({...linked,node:c.node},linked.data)));
          } else {
            if(r.kind==='game' && r.status==='completed' && r.playUrl && !find(c,'review',ref(m))) {
              await mark(c,'review',ref(m),{...meta(m),action:'pending',source:r.runId});
            }
            app().toast('交付记录已关联'); review(m);
          }
        }));
      } catch(e){wait.textContent=e.message || '读取失败';}
    }
    body.append(para('仅查询当前项目现有的 Easel 记录。关联前请核对版本和执行时间。'),
      query,button('查询项目运行',()=>show(query.value.trim())),
      button('查看最近一次赛事日采集',()=>show('radar')),box);
    await show('');
  }
  function arrange(sid) {
    const c={...ctx(),sid}, body=panel('组内排序');
    const move=async idx=>{
      await mark(c,'group','order',{idx}); close(); app().refreshInboxList();
    };
    body.append(button('移到组首',()=>move(-Date.now())),button('恢复默认位置',()=>move(0)),
      button('移到组尾',()=>move(Date.now())));
  }
  function sort(items) {
    const c=ctx(), order=new Map();
    for(const r of rows(c.node)) if(r.agent===c.agent && r.kind==='group' && r.ref==='order') order.set(r.sid,r.data.idx);
    return order.size?[...items].sort((a,b)=>(order.get(a.id)||0)-(order.get(b.id)||0)):items;
  }
  function actions(body,m) {
    const c=ctx(), id=ref(m), saved=!!find(c,'save',id);
    const item=(label,icon,fn)=>{
      const tmp=document.createElement('div');
      tmp.innerHTML=ui.sheetItem({iconHtml:ui.icon(icon,{size:18}), label, chevron:false});
      const b=tmp.firstElementChild;
      b.onclick=async()=>{
        if(!active(c)) return;
        closeSheet('msgActionSheet'); close();
        try { await fn(); } catch(e) { error(e); }
      };
      body.append(b);
    };
    item(saved?'取消收藏':'收藏消息','folder',async()=>{
      await mark(c,'save',id,{...meta(m),workspace:c.project,action:m.role,message:(m.attachments||[]).map(a=>a.name).join(' ')},saved);
      app().toast(saved?'已取消收藏':'已收藏，可在搜索中找回');
    });
    item('从此处分支','split',()=>delegate(m,true));
    if(parent(c)?.kind!=='child' && m.role!=='user' && !m.interruptedPartial) item('查看结果与验收','check',()=>review(m));
    const p=parent(c);
    if(p && m.role!=='user') item('把这条结论带回原会话','quote',async()=>{
      await jump({...p,node:c.node});
      if(active({...p,node:c.node})) app().addComposerContextChip({kind:'quote',title:'来自 '+labels[c.agent],content:'会话 '+c.sid+' · 消息 '+id+'\n'+text(m)});
    });
  }
  function decorate(el,m) {
    if(el.querySelector('[data-flow-action]')) return;
    const row=el.querySelector('.msg-tools');
    if(!row) return;
    const b=button('',()=>actions(panel('消息操作'),m),null,'msg-tool-btn');
    b.dataset.flowAction=''; b.title='消息操作'; b.setAttribute('aria-label','消息操作');
    b.innerHTML=ui.icon('moreH',{size:15});
    row.append(b);
  }
  const states={pending:'等待验收',pass:'已通过',revise:'已提修改'};
  function review(m) {
    const c=ctx(), id=ref(m), prev=find(c,'review',id), body=panel('结果与验收');
    const relation=parent(c);
    if(relation?.kind==='child') {
      body.append(para('评审结论与交付物请带回原会话统一验收。'));
      actions(body,m); return;
    }
    body.append(para(labels[c.agent]+' · 消息 '+(Number(m.idx)+1)+' · '+(states[prev?.data.action]||'尚未验收')));
    const content=document.createElement('div'); content.className='bubble flow-response';
    content.innerHTML=app().md(text(m)); body.append(content);
    body.append(para('只记录对这版回复的决定。文中链接由 Agent 提供，上传与测试需另行核对。'));
    if(m.ts && c.ws) {
      const signals=document.createElement('details'), label=document.createElement('summary');
      label.textContent='执行记录与 Git 版本';
      signals.append(label); body.append(signals);
      signals.ontoggle=async()=>{
        if(!signals.open || signals.dataset.loaded) return;
        signals.dataset.loaded='1';
        const steps=Array.isArray(m.steps)?m.steps:[];
        const failures=steps.filter(s=>s.status==='failed' || s.status==='error' || s.success===false);
        signals.append(para(steps.length?'本条记录 '+steps.length+' 个步骤，明确失败 '+failures.length+' 个':'暂无可核验的步骤记录'));
        for(const s of failures) signals.append(para((s.name||s.type||'步骤')+' · 失败'));
        try {
          const j=await rpc(c.node,'evidence',{agent:c.agent,sid:c.sid,sample:true,ts:m.ts,turnId:m.turnId||''});
          const info=j.sample;
          if(!info?.before) throw Error();
          signals.append(para((info.matched?'回合匹配':'按时间关联，归属待核对')+' · '+info.before.commit.slice(0,10)+' 至 '+info.after.commit.slice(0,10)));
          signals.append(para('起始时已有 '+info.before.files.length+' 个已跟踪文件存在改动。结束时的工作区变更如下。'));
          for(const file of info.after.files) signals.append(para(file));
          if(info.after.more) signals.append(para('仅保留前 100 个路径'));
          if(!info.after.files.length) signals.append(para('未记录未提交的改动'));
        } catch { signals.append(para('此回复没有可匹配的 Git 记录')); }
      };
    }
    const attached=rows(c.node).filter(r=>r.kind==='external' && r.agent===c.agent && r.sid===c.sid && r.data.idx===m.idx && r.data.ts===(m.ts||0));
    for(const r of attached) body.append(para([r.data.label,r.data.message,r.data.source].filter(Boolean).join(' · ')));
    if(c.ws) body.append(button('核对试玩或采集记录',()=>evidence(m),'从 Easel 关联到这一版'));
    const change=async action=>{
      if(!active(c)) return;
      const actual=ctx().messages.find(x=>x.idx===m.idx);
      if(!actual || ref(actual)!==id) throw Error('内容已更新，请核对最新版本');
      if(action==='pass') {
        for(const {data:d} of related(c)) {
          const status=await app().flowStatus(c.node,d.childAgent,d.childId);
          if(!status?.ok || !['idle','completed'].includes(status.live) || status.queuedMessages?.length || status.pendingInteractions?.length)
            throw Error('还有协作未结束或状态不明，请在会话目录核对');
        }
      }
      if(prev?.rev!==find(c,'review',id)?.rev) throw Error('另一端已更新，请先核对');
      await mark(c,'review',id,{...meta(m),action,source:attached.map(x=>x.ref).join(',')});
      close(); app().toast(states[action]);
      if(action==='revise' && active(c)) {
        app().addComposerContextChip({kind:'quote',title:'修改这一版',content:'原回复 '+id+'\n'+text(m)});
        $('inp').focus();
      }
    };
    if(prev?.data.action!=='pending') body.append(button('加入可验收',()=>change('pending')));
    if(prev?.data.action!=='pass') body.append(button('验收通过',()=>change('pass')));
    body.append(button('提修改',()=>change('revise'),'引用这版回复，补充要求后再发送'));
  }
  async function outline() {
    const c=ctx(), body=panel('会话目录');
    const r=parent(c);
    if(r) body.append(button('返回原会话',()=>jump({...r,node:c.node},{...r.data}),r.data.label));
    const tasks=related(c);
    if(tasks.length) body.append(button('暂停协作',()=>{if(confirm('暂停关联子会话的排队与执行？')) return stopRelated(c,tasks);},'保留已完成的工作'));
    for(const child of children(c)) {
      const d=child.data;
      body.append(button((child.kind==='child'?'协作':'分支')+' · '+labels[d.childAgent],
        ()=>jump({node:c.node,agent:d.childAgent,sid:d.childId}),d.label));
    }
    for(const row of rows(c.node).filter(x=>x.sid===c.sid && x.agent===c.agent && x.kind==='review')) {
      body.append(button(states[row.data.action]+' · '+row.data.label,async()=>{
        await jump(c,{...row.data,ref:row.ref});
        const m=ctx().messages.find(m=>ref(m)===row.ref);
        if(active(c) && m) review(m);
      }));
    }
    async function page(offset) {
      const wait=para('正在读取提问…'); body.append(wait);
      try {
        const result=await rpc(c.node,'search',{agent:c.agent,outline:c.sid,offset});
        if(!wait.isConnected || !active(c)) return;
        for(const hit of result.items) body.append(button(hit.snippet || hit.files,()=>jump(c,hit),hit.ts?new Date(hit.ts).toLocaleString():''));
        if(result.more) body.append(button('更早的提问',el=>{el.remove();return page(offset+result.items.length);}));
        else if(!offset && !result.items.length) body.append(para('暂未收录提问'));
      } catch(e) { if(wait.isConnected) body.append(para(e.message)); }
      finally { wait.remove(); }
    }
    await page(0);
  }
  async function stopRelated(c,items) {
    const body=panel('协作停止结果');
    body.append(para('保留原消息和已完成的修改。每条协作单独核对执行状态。'));
    const report=items.map(r=>{
      const el=para(labels[r.data.childAgent]+' · 正在核对…');
      body.append(el); return el;
    });
    await Promise.all(items.map(async({data:d},i)=>{
      const {childId:id,childAgent:agent}=d;
      const title=labels[agent]+' · '+d.label+' · ';
      const post=(url,b)=>app().api(url,{nodeId:c.node,method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});
      try {
        const before=await app().flowStatus(c.node,agent,id);
        if(!before?.ok) throw Error('会话状态未确认');
        if(before.queuedMessages?.length && !before.queuePaused) {
          const paused=await post('/api/queue',{id,agent,action:'pause',expectedQueueVersion:before.queueVersion});
          if(!paused?.ok || !paused.queuePaused) throw Error('队列状态待核对');
        }
        if(!app().isSessionRunningState(before.live)) {report[i].textContent=title+(before.queuedMessages?.length?'队列已暂停':'没有执行中的回合'); return;}
        if (!before.execution?.canStop || !before.execution.revision) throw Error('当前执行端未开放停止，请在原生端核对');
        const stopped=await post(app().stopPath(agent),{id,expectedExecution:before.execution.revision});
        if(!stopped?.ok) throw Error('停止请求未确认');
        const after=await app().flowStatus(c.node,agent,id);
        report[i].textContent=title+(after?.ok && ['interrupted','idle','completed'].includes(after.live)?'已停止':'已请求停止，等待执行端确认');
      } catch(e) { report[i].textContent=title+(e.message||'请核对网络和执行状态'); }
    }));
  }
  function related(c) { return children(c).filter(x=>x.kind==='child'); }
  async function delegate(m,branch=false) {
    const c=ctx();
    if(!c.sid || !c.ws) return app().toast('请先打开已绑定项目的会话');
    await load(c.node);
    if(parent(c)?.kind==='child' && !branch) return app().toast('请从原会话发起协作');
    const origin=m || [...c.messages].reverse().find(x=>x.idx!=null && x.role==='user');
    if(!origin || !active(c)) return app().toast('请先选择一条已保存的消息');
    const body=panel(branch?'从消息分支':'交给其他 Agent');
    const target=document.createElement('select');
    target.setAttribute('aria-label','执行 Agent');
    for(const a of ['codex','agy']) target.append(new Option(labels[a],a));
    target.value=branch && c.agent==='agy'?'agy':'codex';
    const scope=document.createElement('select'); scope.setAttribute('aria-label','执行范围');
    const hint=para('');
    const update=()=>{
      scope.replaceChildren();
      if(branch) scope.append(new Option('同项目新会话','branch'));
      else {
        if(target.value==='codex') scope.append(new Option('只读评审','review'));
        scope.append(new Option('独立 Git 工作树','isolated'));
      }
      describe();
    };
    const describe=()=>{hint.textContent=scope.value==='isolated'?'从已提交的 HEAD 建独立目录，未提交修改不会带入。合并需另行确认。':
      scope.value==='review'?'Codex 使用只读沙箱，禁止提升权限。':'仅携带下方选中的文本，新会话沿用项目目录。';};
    target.onchange=update; scope.onchange=describe; update();
    const preview=document.createElement('textarea'); preview.value=text(origin);
    preview.setAttribute('aria-label','共享内容'); preview.rows=6;
    body.append(para(name(c.node)+' · '+c.ws),target,scope,hint,para('确认共享内容，附件与授权不会复制。'),preview,
      button('创建并带到输入区',async()=>{
        if(!active(c) || !preview.value.trim()) throw Error('请核对来源与共享内容');
        const agent=target.value, action=scope.value, excerpt=preview.value;
        const j=await rpc(c.node,'fork',{agent:c.agent,sid:c.sid,childAgent:agent,action,idx:origin.idx,ts:origin.ts||0,ref:ref(origin)});
        await load(c.node,true);
        if(!active(c)) return app().toast('已创建，可在原会话目录找到');
        const dest={node:c.node,agent,sid:j.id};
        await jump(dest);
        if(active(dest)) {
          app().addComposerContextChip({kind:'quote',title:branch?'分支来源':'协作范围',content:'来源 '+c.sid+' · '+ref(origin)+(j.base?' · 基线 '+j.base:'')+'\n'+excerpt});
          $('inp').focus(); app().toast('补充任务要求后发送');
        }
      }));
  }
  async function transfer(node,agent,oldId,nextId) {
    const row=parent({node,agent,sid:oldId});
    if(row) try { await mark({...row,node},row.kind,row.ref,{...row.data,childId:nextId}); } catch { refreshed.delete(node); }
  }

  // Render only the open suffix. Fall back to a single parse for reference definitions.
  const fragments=new WeakMap();
  function stream(el,s,attKey,atts,md,decorate,flush) {
    let state=fragments.get(el);
    const whole=flush || /^(?:[ ]{0,3})\[[^\]]+\]:/m.test(s);
    if(!state || state.attKey!==attKey || !s.startsWith(state.prefix) || whole) {
      el.innerHTML=atts;
      state={attKey,prefix:'',tail:null}; fragments.set(el,state);
    }
    if(state.tail) state.tail.remove();
    const add=part=>{
      const wrap=document.createElement('div'); wrap.className='flow-block';
      wrap.innerHTML=md(part); decorate(wrap); el.append(wrap); return wrap;
    };
    let rest=s.slice(state.prefix.length);
    if(!whole && rest.includes('\n\n')) {
      // Never split list continuations, fences, raw HTML or tables across blocks.
      const end=rest.lastIndexOf('\n\n');
      const chunk=rest.slice(0,end+2);
      if(!/^(?: {2,}|\s*(?:[-+*>~\x60<|]|\d+[.)]))/m.test(chunk) && !chunk.includes('|')) {
        add(chunk); state.prefix+=chunk; rest=rest.slice(chunk.length);
      }
    }
    state.tail=rest?add(rest):null;
  }
  function diff(pre,j) {
    if(!j.file) return;
    let number=0;
    const lines=j.diff.split('\n').map(line=>{
      const head=/^@@ -\d+(?:,\d+)? \+(\d+)/.exec(line);
      if(head) number=Number(head[1]);
      const el=document.createElement('span');
      el.textContent=line+'\n';
      if(!head && number && /^[ +]/.test(line)) {
        const n=number++;
        el.tabIndex=0; el.role='button'; el.className='flow-line'; el.title='引用第 '+n+' 行';
        el.onclick=()=>{ app().addComposerContextChip({kind:'code',title:j.file+' · L'+n,content:j.file+':'+n+' · 差异 '+j.version+'\n'+line}); if(app().isMobile()) toggleWsDrawer(false); };
        el.onkeydown=e=>{if(e.key==='Enter') el.click();};
      }
      return el;
    });
    pre.replaceChildren(...lines);
  }
  let sample;
  function accepted(start,reply) {
    if(!reply?.queued && !reply?.deliveryUnknown) sample={key:key(ctx()),start,ack:performance.now()};
  }
  function timing(phase) {
    if(sample && sample.key===key(ctx()) && !sample[phase] && !sample.end) sample[phase]=performance.now();
  }
  function timings() {
    const d=sample?.key===key(ctx())?sample:null;
    return [['受理到首个步骤','step'],['受理到首段输出','text'],['受理到完成','end']].map(([s,p])=>[s,d?.[p] ? Math.round(d[p]-d.ack)+' ms':'暂无记录']);
  }
  function details() {
    const c=ctx();
    const turn=c.messages.slice(c.messages.findLastIndex(m=>m.role==='user')+1);
    const last=[...turn].reverse().find(m=>['model','assistant'].includes(m.role) && m.idx!=null && !m.interruptedPartial);
    const waits=rows(c.node).filter(r=>r.agent===c.agent && r.sid===c.sid && r.kind==='review' && r.data.action==='pending');
    return {last,status:last && states[find(c,'review',ref(last))?.data.action],waits,children:children(c),parent:parent(c)};
  }
  document.addEventListener('DOMContentLoaded',()=>{
    const sc=$('msgScroll');
    let prev=0;
    sc.addEventListener('scroll',()=>{
      if(sc.scrollTop<48 && prev>sc.scrollTop && $('msgList').querySelector('.load-older') && !pending && !forced) loadMoreMsgs();
      prev=sc.scrollTop; remember();
    },{passive:true});
    document.addEventListener('visibilitychange',()=>{if(!document.hidden && !ctx().web && !location.hash.startsWith('#web')){load(ctx().node,true).catch(()=>{}); remember();}});
    if(app() && !ctx().web && !location.hash.startsWith('#web')) load(ctx().node).catch(()=>{});
  });
  window.BridgeFlow={load,search,searchWithin,sort,arrange,related,stopRelated,
    fold:(group,expanded)=>{const c=ctx(); mark({...c,sid:'fold.'+ref({text:group,idx:0})},'group','fold',{source:group,action:expanded?'open':'closed'}).catch(error);},
    seen:(sid,seen)=>{const c={...ctx(),sid}; mark(c,'read','latest',{...find(c,'read')?.data,seen,action:'latest'}).catch(()=>{});},decorate,actions,stream,resetReading,resume,atLatest,ref,diff,details,outline,delegate,review,pair,transfer,accepted,timing,timings,
    restoring:()=>pending || forced,
    awaiting:(node,agent,sid)=>rows(node).some(r=>r.agent===agent && r.sid===sid && r.kind==='review' && r.data.action==='pending'),
    hidden:(node,agent,sid)=>parent({node,agent,sid})?.kind==='child'};
})();
