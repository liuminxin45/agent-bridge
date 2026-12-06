(function () {
  'use strict';

  function app() { return window.BridgeApp || {}; }
  function esc(s) { return app().esc ? app().esc(s) : String(s == null ? '' : s); }

  function runAction(actId, retryFn) {
    const a = app();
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
      `<span>⚠ ${esc(err.title || '操作未完成')}</span>` +
      `<span class="ab-err-code">${esc(err.code || 'ERROR')}</span>` +
      `</div>` +
      (err.detail ? `<div class="ab-err-detail">${esc(err.detail)}</div>` : '') +
      `<div class="ab-card-acts"></div>`;

    const actsEl = card.querySelector('.ab-card-acts');
    const actions = Array.isArray(err.actions) && err.actions.length
      ? err.actions
      : (retryFn ? [{ id: 'retry', label: '立即重试' }] : []);
    actions.forEach((act, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ab-btn' + (idx === 0 ? ' primary' : '');
      btn.textContent = act.label || act.id;
      btn.onclick = () => runAction(act.id, retryFn);
      actsEl.appendChild(btn);
    });
    return card;
  }

  function renderInterruptedCard(agent, sid, reason) {
    const a = app();
    const card = document.createElement('div');
    card.className = 'ab-card ab-recover-card';
    card.innerHTML =
      `<div class="ab-card-head"><span>Execution Interrupted</span></div>` +
      `<div class="ab-err-detail">${esc(reason || '连接或服务中断，可恢复继续。')}</div>` +
      `<div class="ab-card-acts">` +
      `<button type="button" class="ab-btn primary" data-act="continue">▶ 继续</button>` +
      `<button type="button" class="ab-btn" data-act="retry">↻ 重试</button>` +
      `<button type="button" class="icon-btn" title="忽略" aria-label="忽略" data-act="dismiss"><svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>` +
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
            if (a.reloadCurrent) a.reloadCurrent();
            if (a.loadList) a.loadList({ silent: true });
          } else {
            if (a.toast) a.toast((j && j.error) || '恢复操作失败');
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

  function renderPlanStepsCard(planSteps, explanation) {
    if (!Array.isArray(planSteps) || !planSteps.length) return null;
    const total = planSteps.length;
    const done = planSteps.filter((s) => s.status === 'completed').length;
    const pct = Math.round((done / Math.max(1, total)) * 100);
    const ico = { completed: '✅', in_progress: '🔄', pending: '⏳', skipped: '⏭', failed: '❌' };

    const card = document.createElement('div');
    card.className = 'ab-card ab-steps-card';
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span>📋 计划进度清单</span>` +
      `<span class="tag plan">${done}/${total} (${pct}%)</span>` +
      `</div>` +
      `<div class="ab-progress-track"><div class="ab-progress-fill" style="width:${pct}%"></div></div>` +
      (explanation ? `<div style="font-size:12.5px;color:var(--ink-secondary)">${esc(explanation)}</div>` : '') +
      `<div class="ab-pstep-list">` +
      planSteps.map((s) => (
        `<div class="ab-pstep ${esc(s.status || 'pending')}">` +
        `<span>${ico[s.status] || '⏳'}</span>` +
        `<span>${esc(s.step || '')}</span>` +
        `</div>`
      )).join('') +
      `</div>`;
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
      : (isExpired ? '<span class="icon-btn" style="width:22px;height:22px;color:var(--ink-muted);pointer-events:none" title="已结束">✕</span>' : '');

    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span>❓ ${ix.kind === 'permission' ? '权限确认请求' : 'Agent 提问'}</span>` +
      `${badge}` +
      `</div>` +
      `<div class="ab-q-body"></div>` +
      (!isResolved && !isExpired ? `<div class="ab-card-acts"><button type="button" class="ab-btn primary" data-submit="1">✓ 提交</button></div>` : '');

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
            subBtn.textContent = '提交并继续';
            if (a.toast) a.toast('提交失败：' + ((j && j.error) || '未知错误'));
          }
        } catch (e) {
          subBtn.disabled = false;
          subBtn.textContent = '提交并继续';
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
      `<span>🧭 实施计划</span>` +
      `<div style="display:flex;gap:4px;align-items:center">${badge}<button type="button" class="icon-btn" style="width:26px;height:26px" title="展开/收起全文" aria-label="展开或收起计划" data-expand="1">${iconExp}</button></div>` +
      `</div>` +
      `<div class="ab-plan-body bubble" style="width:100%;max-width:100%;padding:12px 14px">${a.md ? a.md(pr.plan) : esc(pr.plan)}</div>` +
      (!isResolved && pr.interactionId
        ? `<div class="ab-card-acts">` +
          `<button type="button" class="ab-btn primary" data-approve="1">✓ 批准</button>` +
          `<button type="button" class="ab-btn" data-revise="1">✎ 修改</button>` +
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
        appBtn.textContent = '正在切换为执行并发送…';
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
            appBtn.textContent = '✓ 批准并开始执行';
            if (a.toast) a.toast('操作失败：' + ((j && j.error) || ''));
          }
        } catch (e) {
          appBtn.disabled = false;
          appBtn.textContent = '✓ 批准并开始执行';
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
