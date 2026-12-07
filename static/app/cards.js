(function () {
  'use strict';

  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }

  const ICO_WARN = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--warn)"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
  const ICO_LIST = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--plan)"><line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/></svg>';
  const ICO_HELP = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent)"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
  const ICO_PLAN = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--plan)"><circle cx="12" cy="12" r="9"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>';
  const ICO_DONE = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" style="color:var(--ok);flex-shrink:0"><polyline points="20 6 9 17 4 12"/></svg>';
  const ICO_RUN = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" style="color:var(--accent);flex-shrink:0;animation:spin 0.9s linear infinite"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg>';
  const ICO_WAIT = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" style="color:var(--ink-faint);flex-shrink:0"><circle cx="12" cy="12" r="8"/></svg>';
  const ICO_SKIP = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--ink-muted);flex-shrink:0"><polyline points="13 17 18 12 13 7"/><polyline points="6 17 11 12 6 7"/></svg>';
  const ICO_FAIL = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" style="color:var(--danger);flex-shrink:0"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const ICO_PLAY = '<svg viewBox="0 0 24 24" width="14" height="14" fill="currentColor"><polygon points="6 4 20 12 6 20 6 4"/></svg>';
  const ICO_RETRY = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>';
  const ICO_CLOSE = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const ICO_EDIT = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 1 1 3 3L7 19l-4 1 1-4Z"/></svg>';
  const ICO_HOME = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5"/><path d="M5 9.5V20a1 1 0 0 0 1 1h4v-6h4v6h4a1 1 0 0 0 1-1V9.5"/></svg>';

  function runAction(act, retryFn, btn) {
    const a = app();
    const actId = typeof act === 'string' ? act : ((act && act.id) || '');
    if (actId === 'launch_client' && a.launchAgentClient) {
      const targetTab = (act && act.agent) || (a.getCurTab && a.getCurTab()) || '';
      return a.launchAgentClient(targetTab, { onReady: retryFn, btn });
    }
    if (actId === 'retry' && typeof retryFn === 'function') return retryFn();
    if (actId === 'switch_local' && a.switchNode) return a.switchNode('local');
    if (actId === 'reload_conv' && a.reloadCurrent) return a.reloadCurrent();
    if (actId === 'reload_list' && a.loadList) return a.loadList({ silent: false });
    if (actId === 'recheck_health' && a.checkAllHealth) return a.checkAllHealth(true);
    if (actId === 'refresh_wb' && a.api) {
      return a.api('/api/workbuddy/status/refresh', { method: 'POST', body: '{}' }).then(() => {
        if (a.checkAllHealth) a.checkAllHealth(true);
        if (a.toast) a.toast('已尝试重连 WorkBuddy');
      });
    }
    if (actId === 'check_quota' && a.loadQuota) return a.loadQuota(true);
  }

  function renderErrorCard(errOrStr, retryFn) {
    const err = (errOrStr && typeof errOrStr === 'object' && errOrStr.err)
      ? errOrStr.err
      : (errOrStr && typeof errOrStr === 'object' && errOrStr.code ? errOrStr : {
          code: 'ERROR',
          category: 'internal',
          title: '请求失败',
          detail: typeof errOrStr === 'string' ? errOrStr : (errOrStr && errOrStr.error) || '未知错误',
          actions: retryFn ? [{ id: 'retry', label: '立即重试' }] : [],
        });

    const card = document.createElement('div');
    card.className = 'ab-card ab-err-card';
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_WARN}<span>${esc(err.title || '操作未完成')}</span></span>` +
      `<span class="ab-err-code">${esc(err.code || 'ERROR')}</span>` +
      `</div>` +
      (err.detail ? `<div class="ab-err-detail">${esc(err.detail)}</div>` : '') +
      `<div class="ab-card-acts"></div>`;

    const actsEl = card.querySelector('.ab-card-acts');
    const actions = Array.isArray(err.actions) && err.actions.length
      ? err.actions
      : (retryFn ? [{ id: 'retry', label: '立即重试' }] : []);
    const actIconMap = {
      launch_client: ICO_PLAY,
      retry: ICO_RETRY,
      switch_local: ICO_HOME,
      recheck_health: ICO_RETRY,
      refresh_wb: ICO_RETRY,
      reload_conv: ICO_RETRY,
      reload_list: ICO_RETRY,
      check_quota: ICO_RETRY,
    };
    const useIconOnly = actions.length > 0 && actions.every((act) => !!(act && actIconMap[act.id]));
    actions.forEach((act, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      const label = (act && act.label) || (act && act.id) || '';
      if (useIconOnly && actIconMap[act.id]) {
        btn.className = 'icon-btn' + (idx === 0 ? ' primary' : '');
        btn.title = label;
        btn.setAttribute('aria-label', label);
        btn.innerHTML = actIconMap[act.id];
      } else {
        btn.className = 'ab-btn' + (idx === 0 ? ' primary' : '');
        btn.textContent = label;
      }
      btn.onclick = () => runAction(act, retryFn, btn);
      actsEl.appendChild(btn);
    });
    return card;
  }

  function renderInterruptedCard(agent, sid, reason) {
    const a = app();
    const card = document.createElement('div');
    card.className = 'ab-card ab-recover-card';
    card.innerHTML =
      `<div class="ab-card-head"><span class="dd-opt-row">${ICO_WARN}<span>执行已中断</span></span></div>` +
      `<div class="ab-err-detail">${esc(reason || '连接或服务中断，可恢复继续。')}</div>` +
      `<div class="ab-card-acts">` +
      `<button type="button" class="icon-btn primary" title="继续执行" aria-label="继续" data-act="continue">${ICO_PLAY}</button>` +
      `<button type="button" class="icon-btn" title="重试" aria-label="重试" data-act="retry">${ICO_RETRY}</button>` +
      `<button type="button" class="icon-btn" title="忽略" aria-label="忽略" data-act="dismiss">${ICO_CLOSE}</button>` +
      `</div>`;

    card.querySelectorAll('button[data-act]').forEach((btn) => {
      btn.onclick = async () => {
        const action = btn.dataset.act;
        card.querySelectorAll('button').forEach((b) => { b.disabled = true; });
        try {
          const j = await a.api('/api/sessions/recover', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ agent, id: sid, action }),
          });
          if (j && j.ok) {
            if (a.toast) a.toast(action === 'dismiss' ? '已忽略中断提示' : '已触发恢复指令');
            if (action !== 'dismiss' && a.onRecoverStarted) a.onRecoverStarted(sid);
            if (a.reloadCurrent) a.reloadCurrent();
            if (a.loadList) a.loadList({ silent: true });
          } else {
            if (a.toast) a.toast((j && ((j.err && j.err.detail) || j.error)) || '恢复操作失败');
            card.querySelectorAll('button').forEach((b) => { b.disabled = false; });
          }
        } catch (e) {
          if (a.toast) a.toast('恢复请求失败');
          card.querySelectorAll('button').forEach((b) => { b.disabled = false; });
        }
      };
    });
    return card;
  }

  function renderPlanStepsCard(planSteps, optOrExpl) {
    if (!Array.isArray(planSteps) || !planSteps.length) return null;
    const opt = (optOrExpl && typeof optOrExpl === 'object')
      ? optOrExpl
      : { explanation: typeof optOrExpl === 'string' ? optOrExpl : '' };
    const explanation = opt.explanation || '';
    const isLive = opt.live !== false;
    const total = planSteps.length;
    const done = planSteps.filter((s) => s.status === 'completed').length;
    const pct = Math.round((done / Math.max(1, total)) * 100);
    const collapsible = !isLive;
    const startCollapsed = Boolean(collapsible && done === total);
    const ico = { completed: ICO_DONE, in_progress: ICO_RUN, pending: ICO_WAIT, skipped: ICO_SKIP, failed: ICO_FAIL };
    const chev = collapsible
      ? '<span class="ab-steps-chev"><svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg></span>'
      : '';

    const card = document.createElement('div');
    card.className = 'ab-card ab-steps-card' + (collapsible ? ' collapsible' : '') + (startCollapsed ? ' collapsed' : '');
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_LIST}<span>计划进度</span></span>` +
      `<span class="dd-opt-row"><span class="tag plan">${done}/${total} (${pct}%)</span>${chev}</span>` +
      `</div>` +
      `<div class="ab-progress-track"><div class="ab-progress-fill" style="width:${pct}%"></div></div>` +
      (explanation ? `<div class="ab-pstep-expl">${esc(explanation)}</div>` : '') +
      `<div class="ab-pstep-list">` +
      planSteps.map((s) => (
        `<div class="ab-pstep ${esc(s.status || 'pending')}">` +
        `${ico[s.status] || ICO_WAIT}` +
        `<span>${esc(s.step || '')}</span>` +
        `</div>`
      )).join('') +
      `</div>`;
    if (collapsible) {
      const head = card.querySelector('.ab-card-head');
      if (head) head.onclick = () => card.classList.toggle('collapsed');
    }
    return card;
  }

  function renderQuestionCard(ix) {
    const a = app();
    if (!ix || !Array.isArray(ix.questions) || !ix.questions.length) return null;
    const iid = ix.interactionId || '';
    const isResolved = ix.status === 'resolved' || !!ix.answered;
    const isExpired = ix.status === 'expired';
    const questions = ix.questions;

    const card = document.createElement('div');
    card.className = 'ab-card ab-q-card';
    card.dataset.iid = iid;

    const badge = isResolved
      ? '<span class="icon-btn" style="width:22px;height:22px;color:var(--ok);pointer-events:none" title="已提交"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><polyline points="20 6 9 17 4 12"/></svg></span>'
      : (isExpired ? `<span class="icon-btn" style="width:22px;height:22px;color:var(--ink-muted);pointer-events:none" title="已结束">${ICO_CLOSE}</span>` : '');

    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_HELP}<span>${ix.kind === 'permission' ? '权限确认' : 'Agent 提问'}</span></span>` +
      `${badge}` +
      `</div>` +
      `<div class="ab-q-body"></div>` +
      (!isResolved && !isExpired ? `<div class="ab-card-acts"><button type="button" class="ab-btn primary" data-submit="1">提交</button></div>` : '');

    const body = card.querySelector('.ab-q-body');
    const state = {}; // qid -> string | string[]
    if (ix.answers && typeof ix.answers === 'object') {
      Object.assign(state, ix.answers);
    }

    questions.forEach((q) => {
      const qid = q.id || 'q_0';
      const item = document.createElement('div');
      item.className = 'ab-q-item';
      const hdr = q.header ? `<span class="tag">${esc(q.header)}</span> ` : '';
      item.innerHTML = `<div class="ab-q-label">${hdr}${esc(q.question || '')}</div>`;

      const optsWrap = document.createElement('div');
      optsWrap.className = 'ab-q-opts';
      const opts = q.options || [];

      const updateChipUI = () => {
        const curVal = state[qid];
        optsWrap.querySelectorAll('.ab-opt-chip').forEach((ch) => {
          const v = ch.dataset.val;
          const active = q.multiSelect
            ? (Array.isArray(curVal) && curVal.includes(v))
            : (curVal === v);
          ch.classList.toggle('selected', !!active);
        });
      };

      opts.forEach((opt) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ab-opt-chip';
        btn.dataset.val = opt.value || opt.label || '';
        btn.disabled = isResolved || isExpired;
        btn.innerHTML =
          `<span>${esc(opt.label || opt.value || '')}</span>` +
          (opt.description ? `<span class="ab-opt-desc">${esc(opt.description)}</span>` : '');
        btn.onclick = () => {
          const val = btn.dataset.val;
          if (q.multiSelect) {
            const arr = Array.isArray(state[qid]) ? state[qid].slice() : [];
            const i = arr.indexOf(val);
            if (i >= 0) arr.splice(i, 1);
            else arr.push(val);
            state[qid] = arr;
          } else {
            state[qid] = val;
            const inp = item.querySelector('.ab-q-input');
            if (inp) inp.value = '';
          }
          updateChipUI();
        };
        optsWrap.appendChild(btn);
      });
      if (opts.length) item.appendChild(optsWrap);
      updateChipUI();

      if (q.allowOther || !opts.length) {
        const inp = document.createElement('input');
        inp.type = q.isSecret ? 'password' : 'text';
        inp.className = 'ab-q-input';
        inp.placeholder = opts.length ? '或输入自定义说明…' : '请输入回复内容…';
        inp.disabled = isResolved || isExpired;
        if (!Array.isArray(state[qid]) && state[qid] && !opts.some((o) => o.value === state[qid])) {
          inp.value = String(state[qid]);
        }
        inp.oninput = () => {
          const txt = inp.value;
          if (q.multiSelect) {
            const base = (Array.isArray(state[qid]) ? state[qid] : []).filter((v) => opts.some((o) => o.value === v));
            if (txt.trim()) base.push(txt.trim());
            state[qid] = base;
          } else {
            state[qid] = txt;
            updateChipUI();
          }
        };
        item.appendChild(inp);
      }
      body.appendChild(item);
    });

    const subBtn = card.querySelector('button[data-submit]');
    if (subBtn) {
      subBtn.onclick = async () => {
        const missing = questions.some((q) => {
          const v = state[q.id || 'q_0'];
          return Array.isArray(v) ? !v.length : !String(v || '').trim();
        });
        if (missing) {
          if (a.toast) a.toast('请先完成所有必选项或填写内容');
          return;
        }
        subBtn.disabled = true;
        subBtn.textContent = '提交中…';
        try {
          const j = await a.api('/api/interactions/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ interactionId: iid, answers: state, action: 'submit' }),
          });
          if (j && j.ok) {
            if (a.toast) a.toast(j.liveDelivered ? '已实时传回 Agent 继续执行' : '已发送回复恢复会话');
            if (a.reloadCurrent) setTimeout(() => a.reloadCurrent(), 450);
          } else {
            subBtn.disabled = false;
            subBtn.textContent = '提交';
            if (a.toast) a.toast('提交失败：' + ((j && j.error) || '未知错误'));
          }
        } catch (e) {
          subBtn.disabled = false;
          subBtn.textContent = '提交';
          if (a.toast) a.toast('网络异常，提交失败');
        }
      };
    }
    return card;
  }

  function renderPlanReviewCard(pr) {
    const a = app();
    if (!pr || !pr.plan) return null;
    const isResolved = pr.status === 'resolved' || !!pr.approved;
    const card = document.createElement('div');
    card.className = 'ab-card ab-plan-card';
    const badge = isResolved
      ? '<span class="icon-btn" style="width:22px;height:22px;color:var(--ok);pointer-events:none" title="已确认"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><polyline points="20 6 9 17 4 12"/></svg></span>'
      : '';
    const iconExp = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>';
    const iconCol = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="18 15 12 9 6 15"/></svg>';
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_PLAN}<span>实施计划</span></span>` +
      `<div style="display:flex;gap:4px;align-items:center">${badge}<button type="button" class="icon-btn" style="width:26px;height:26px" title="展开/收起全文" aria-label="展开或收起计划" data-expand="1">${iconExp}</button></div>` +
      `</div>` +
      `<div class="ab-plan-body bubble" style="width:100%;max-width:100%;padding:12px 14px">${a.md ? a.md(pr.plan) : esc(pr.plan)}</div>` +
      (!isResolved && pr.interactionId
        ? `<div class="ab-card-acts">` +
          `<button type="button" class="ab-btn primary" data-approve="1">批准</button>` +
          `<button type="button" class="icon-btn" title="修改计划" aria-label="修改计划" data-revise="1">${ICO_EDIT}</button>` +
          `</div>`
        : '');

    const bodyEl = card.querySelector('.ab-plan-body');
    const expBtn = card.querySelector('button[data-expand]');
    if (expBtn && bodyEl) {
      expBtn.onclick = () => {
        const exp = bodyEl.classList.toggle('expanded');
        expBtn.innerHTML = exp ? iconCol : iconExp;
      };
    }

    const appBtn = card.querySelector('button[data-approve]');
    if (appBtn) {
      appBtn.onclick = async () => {
        appBtn.disabled = true;
        appBtn.textContent = '执行中…';
        try {
          const j = await a.api('/api/interactions/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ interactionId: pr.interactionId, action: 'approve' }),
          });
          if (j && j.ok) {
            if (a.onPlanApproved) a.onPlanApproved();
            if (a.toast) a.toast('已批准计划，已切回执行模式并继续');
            if (a.reloadCurrent) setTimeout(() => a.reloadCurrent(), 500);
          } else {
            appBtn.disabled = false;
            appBtn.textContent = '批准';
            if (a.toast) a.toast('操作失败：' + ((j && j.error) || ''));
          }
        } catch (e) {
          appBtn.disabled = false;
          appBtn.textContent = '批准';
          if (a.toast) a.toast('网络异常');
        }
      };
    }

    const revBtn = card.querySelector('button[data-revise]');
    if (revBtn) {
      revBtn.onclick = () => {
        if (a.focusComposerWith) a.focusComposerWith('关于上述计划，请调整以下几点：\n1. ');
      };
    }
    return card;
  }

  window.BridgeCards = {
    renderErrorCard,
    renderInterruptedCard,
    renderPlanStepsCard,
    renderQuestionCard,
    renderPlanReviewCard,
  };
})();
