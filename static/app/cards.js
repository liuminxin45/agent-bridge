(function () {
  'use strict';

  function app() { return window.BridgeApp || {}; }
  function ui() { return window.ABUI || {}; }
  function esc(s) { return app().esc ? app().esc(s) : (ui().esc ? ui().esc(s) : String(s == null ? '' : s)); }

  const ICO_WARN = ui().icon('warn', { size: 15, color: 'var(--warn)' });
  const ICO_LIST = ui().icon('list', { size: 15, color: 'var(--plan)' });
  const ICO_HELP = ui().icon('help', { size: 15, color: 'var(--accent)' });
  const ICO_PLAN = ui().icon('plan', { size: 15, color: 'var(--plan)' });
  const ICO_DONE = ui().icon('check', { size: 14, strokeWidth: 2.4, style: 'color:var(--ok);flex-shrink:0' });
  const ICO_RUN = ui().icon('spin', { size: 14, strokeWidth: 2.2, style: 'color:var(--accent);flex-shrink:0;animation:spin 0.9s linear infinite' });
  const ICO_WAIT = ui().icon('waitCircle', { size: 14, style: 'color:var(--ink-faint);flex-shrink:0' });
  const ICO_SKIP = ui().icon('skip', { size: 14, style: 'color:var(--ink-muted);flex-shrink:0' });
  const ICO_FAIL = ui().icon('close', { size: 14, strokeWidth: 2.2, style: 'color:var(--danger);flex-shrink:0' });
  const ICO_PLAY = ui().icon('play', { size: 14 });
  const ICO_RETRY = ui().icon('refresh', { size: 14 });
  const ICO_CLOSE = ui().icon('close', { size: 14, strokeWidth: 2.2 });
  const ICO_EDIT = ui().icon('edit', { size: 14 });
  const ICO_HOME = ui().icon('home', { size: 14 });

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
      (err.code && err.code !== 'ERROR' ? `<span class="ab-err-code">${esc(err.code)}</span>` : '') +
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

  function renderInterruptedCard(agent, sid, reason, info) {
    const a = app();
    const meta = (info && typeof info === 'object') ? info : {};
    const userStopped = Boolean(meta.userStopped);
    const hasQueue = Boolean(meta.hasQueue);
    const queueCount = Number(meta.queueCount || 0) || 0;
    const card = document.createElement('div');
    card.className = 'ab-card ab-recover-card' + (userStopped ? ' is-paused' : '');
    const titleText = userStopped ? '已暂停生成' : '执行已中断';
    const titleIcon = userStopped ? ui().icon('pause', { size: 15 }) : ICO_WARN;
    const defaultReason = userStopped
      ? (hasQueue
        ? `当前已暂停生成，另有 ${queueCount} 条待发送消息已暂停。可继续当前任务，或直接发送排队消息。`
        : '已在当前位置保留已生成内容与输入草稿，可随时继续生成。')
      : (hasQueue
        ? `连接或服务中断，另有 ${queueCount} 条待发送消息已暂停。可先继续当前任务，或直接发送排队消息。`
        : '连接或服务中断，可恢复继续。');
    let detailText = String(reason || '').trim() || defaultReason;
    if (reason && hasQueue && !/排队|队列/.test(detailText)) {
      detailText += `\n另有 ${queueCount} 条待发送消息已暂停，可先「继续当前任务」或直接「发送排队消息」。`;
    }
    const continueLabel = hasQueue ? '继续当前任务' : (userStopped ? '继续生成' : '继续');
    const continueBtn = ui().button({
      icon: 'play',
      iconSize: 13,
      label: continueLabel,
      variant: 'primary',
      title: hasQueue ? '忽略排队，先从断点继续完成上一轮任务' : (userStopped ? '从当前进度继续生成' : '继续执行'),
      ariaLabel: continueLabel,
      attrs: 'data-act="continue"',
    });
    const resumeQueueBtn = hasQueue
      ? ui().button({
        icon: 'queueAdd',
        iconSize: 13,
        label: '发送排队消息',
        variant: 'tonal',
        title: '跳过上一轮续写，立即发送待发送队列中的下一条消息',
        ariaLabel: '发送排队消息',
        attrs: 'data-act="resume_queue"',
      })
      : '';
    card.innerHTML =
      `<div class="ab-card-head"><span class="dd-opt-row">${titleIcon}<span>${esc(titleText)}</span></span></div>` +
      `<div class="ab-err-detail">${esc(detailText)}</div>` +
      `<div class="ab-card-acts">` +
      continueBtn +
      resumeQueueBtn +
      ui().iconButton({ icon: 'refresh', iconSize: 14, title: '重发上一条用户消息', ariaLabel: '重试', attrs: 'data-act="retry"' }) +
      ui().iconButton({ icon: 'close', iconSize: 14, strokeWidth: 2.2, title: '忽略中断提示', ariaLabel: '忽略', attrs: 'data-act="dismiss"' }) +
      `</div>`;

    card.querySelectorAll('button[data-act]').forEach((btn) => {
      btn.onclick = async () => {
        if (card.dataset.busy === '1') return;
        const action = btn.dataset.act;
        card.dataset.busy = '1';
        const origHtml = btn.innerHTML;
        card.querySelectorAll('button').forEach((b) => { b.disabled = true; });
        if (action === 'continue' || action === 'resume_queue') {
          const lblSpan = btn.querySelector('span:last-child');
          if (lblSpan) lblSpan.textContent = action === 'resume_queue' ? '发送中…' : '继续中…';
        }
        if (a.onRecoverPending) a.onRecoverPending(agent, sid, action);
        try {
          const j = await a.api('/api/sessions/recover', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ agent, id: sid, action }),
          });
          if (a.onRecoverSettled) a.onRecoverSettled(agent, sid, action, j);
          if (j && j.ok) {
            let msg = '已继续执行当前任务';
            if (action === 'dismiss') {
              msg = '已忽略中断提示';
            } else if (j.alreadyRunning) {
              msg = '任务已在运行中，状态已同步';
            } else if (action === 'resume_queue') {
              msg = (j.dispatched || j.dispatchedItem)
                ? '已开始发送排队消息'
                : (j.empty ? '待发送队列已清空' : '已恢复队列自动发送');
            } else if (action === 'retry') {
              msg = '已重新发送上一条指令';
            }
            if (a.toast) a.toast(a.queueDeliveryNotice?.(j, agent) || msg);
            if (action !== 'dismiss' && a.onRecoverStarted) a.onRecoverStarted(sid, action, j);
            if (a.reloadCurrentSilent) a.reloadCurrentSilent();
            else if (a.reloadCurrent) a.reloadCurrent();
            if (a.loadList) a.loadList({ silent: true, force: true });
          } else {
            if (a.toast) a.toast((j && ((j.err && j.err.detail) || j.error)) || '恢复操作失败');
            card.dataset.busy = '0';
            btn.innerHTML = origHtml;
            card.querySelectorAll('button').forEach((b) => { b.disabled = false; });
            if (a.reloadCurrentSilent) a.reloadCurrentSilent();
          }
        } catch (e) {
          if (a.onRecoverSettled) a.onRecoverSettled(agent, sid, action, null);
          if (a.toast) a.toast('恢复请求失败，已尝试同步最新状态');
          card.dataset.busy = '0';
          btn.innerHTML = origHtml;
          card.querySelectorAll('button').forEach((b) => { b.disabled = false; });
          if (a.reloadCurrentSilent) a.reloadCurrentSilent();
        }
      };
    });
    return card;
  }

  const PLAN_STATUS_ICON = {
    completed: ICO_DONE,
    in_progress: ICO_RUN,
    pending: ICO_WAIT,
    skipped: ICO_SKIP,
    failed: ICO_FAIL,
  };

  function updatePlanStepsCard(card, planSteps, optOrExpl) {
    if (!card || !Array.isArray(planSteps) || !planSteps.length) return false;
    const opt = (optOrExpl && typeof optOrExpl === 'object')
      ? optOrExpl
      : { explanation: typeof optOrExpl === 'string' ? optOrExpl : '' };
    const explanation = opt.explanation || '';
    const total = planSteps.length;
    const done = planSteps.filter((s) => s.status === 'completed').length;
    const pct = Math.round((done / Math.max(1, total)) * 100);

    const badgeWrap = card.querySelector('.ab-steps-badge-wrap');
    if (badgeWrap) {
      const badgeEl = badgeWrap.querySelector('.tag');
      const nextText = `${done}/${total}`;
      if (badgeEl && badgeEl.textContent !== nextText) badgeEl.textContent = nextText;
    }

    const fillEl = card.querySelector('.ab-progress-fill');
    if (fillEl) {
      const nextW = `${pct}%`;
      if (fillEl.style.width !== nextW) fillEl.style.width = nextW;
    }

    let explEl = card.querySelector('.ab-pstep-expl');
    if (explanation) {
      if (!explEl) {
        explEl = document.createElement('div');
        explEl.className = 'ab-pstep-expl';
        const listEl = card.querySelector('.ab-pstep-list');
        if (listEl) card.insertBefore(explEl, listEl);
        else card.appendChild(explEl);
      }
      if (explEl.textContent !== explanation) explEl.textContent = explanation;
    } else if (explEl) {
      explEl.remove();
    }

    const listEl = card.querySelector('.ab-pstep-list');
    if (!listEl) return false;
    const curRows = Array.from(listEl.children);
    planSteps.forEach((s, idx) => {
      const st = s.status || 'pending';
      const txt = String(s.step || '');
      let row = curRows[idx];
      if (!row) {
        row = document.createElement('div');
        row.className = `ab-pstep ${st}`;
        row.dataset.stepStatus = st;
        row.innerHTML = `${PLAN_STATUS_ICON[st] || ICO_WAIT}<span></span>`;
        row.querySelector('span').textContent = txt;
        listEl.appendChild(row);
        return;
      }
      if (row.dataset.stepStatus !== st) {
        row.className = `ab-pstep ${st}`;
        row.dataset.stepStatus = st;
        const firstSvg = row.querySelector('svg');
        const tmp = document.createElement('div');
        tmp.innerHTML = PLAN_STATUS_ICON[st] || ICO_WAIT;
        const newSvg = tmp.firstElementChild;
        if (firstSvg && newSvg) firstSvg.replaceWith(newSvg);
        else if (newSvg) row.prepend(newSvg);
      }
      const txtSpan = row.querySelector('span');
      if (txtSpan && txtSpan.textContent !== txt) txtSpan.textContent = txt;
    });
    while (listEl.children.length > planSteps.length) {
      listEl.lastElementChild.remove();
    }
    return true;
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
    const chev = collapsible
      ? `<span class="ab-steps-chev">${ui().icon('chevDown', { size: 13, strokeWidth: 2.3 })}</span>`
      : '';

    const card = document.createElement('div');
    card.className = 'ab-card ab-steps-card' + (collapsible ? ' collapsible' : '');
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_LIST}<span>计划进度</span></span>` +
      `<span class="dd-opt-row ab-steps-badge-wrap">${ui().badge({ text: `${done}/${total}`, variant: 'plan' })}${chev}</span>` +
      `</div>` +
      ui().progressBar(pct) +
      (explanation ? `<div class="ab-pstep-expl">${esc(explanation)}</div>` : '') +
      `<div class="ab-pstep-list">` +
      planSteps.map((s) => {
        const st = s.status || 'pending';
        return (
          `<div class="ab-pstep ${esc(st)}" data-step-status="${esc(st)}">` +
          `${PLAN_STATUS_ICON[st] || ICO_WAIT}` +
          `<span>${esc(s.step || '')}</span>` +
          `</div>`
        );
      }).join('') +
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
    const target = a.flowContext?.() || {};
    const draftKey = 'ab_question:' + JSON.stringify([target.node,target.agent,target.sid,iid,ix.createdMs]);
    const active = () => {
      const c = a.flowContext?.() || {};
      return c.node === target.node && c.agent === target.agent && c.sid === target.sid;
    };

    const card = document.createElement('div');
    card.className = 'ab-card ab-q-card';
    card.dataset.iid = iid;

    const badge = isResolved
      ? `<span class="icon-btn" style="width:22px;height:22px;color:var(--ok);pointer-events:none" title="已提交">${ui().icon('check', { size: 14, strokeWidth: 2.4 })}</span>`
      : (isExpired ? `<span class="icon-btn" style="width:22px;height:22px;color:var(--ink-muted);pointer-events:none" title="已结束">${ICO_CLOSE}</span>` : '');

    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_HELP}<span>${ix.kind === 'permission' ? '权限确认' : 'Agent 提问'}</span></span>` +
      `${badge}` +
      `</div>` +
      `<div class="ab-q-body"></div>` +
      (!isResolved && !isExpired ? `<div class="ab-card-acts"><button type="button" class="ab-btn primary" data-submit="1">提交回答</button></div>` : '');

    const body = card.querySelector('.ab-q-body');
    const state = Object.create(null);
    const publicIds = new Set(questions.filter(q => !q.isSecret).map(q => q.id || 'q_0'));
    const storeDraft = () => {
      if (!iid || isResolved || isExpired) return;
      const entries = Object.entries(state).filter(([id]) => publicIds.has(id));
      try { sessionStorage.setItem(draftKey, JSON.stringify(Object.fromEntries(entries))); } catch (_) {}
    };
    try {
      if (isResolved || isExpired) sessionStorage.removeItem(draftKey);
      else if (iid) Object.assign(state, JSON.parse(sessionStorage.getItem(draftKey) || '{}'));
    } catch (_) {}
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
      optsWrap.setAttribute('role', q.multiSelect ? 'group' : 'radiogroup');
      optsWrap.setAttribute('aria-label', q.question || q.header || '选项');

      const updateChipUI = () => {
        const curVal = state[qid];
        optsWrap.querySelectorAll('.ab-opt-chip').forEach((ch) => {
          const v = ch.dataset.val;
          const active = q.multiSelect
            ? (Array.isArray(curVal) && curVal.includes(v))
            : (curVal === v);
          ch.classList.toggle('selected', !!active);
          ch.setAttribute('aria-checked', String(!!active));
        });
      };

      opts.forEach((opt) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ab-opt-chip';
        btn.setAttribute('role', q.multiSelect ? 'checkbox' : 'radio');
        if (!q.multiSelect) btn.onkeydown = e => {
          const dir = ['ArrowRight','ArrowDown'].includes(e.key) ? 1 : ['ArrowLeft','ArrowUp'].includes(e.key) ? -1 : 0;
          if (!dir) return;
          e.preventDefault();
          const all = Array.from(optsWrap.children);
          const next = all[(all.indexOf(btn) + dir + all.length) % all.length];
          next.focus(); next.click();
        };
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
          storeDraft();
        };
        optsWrap.appendChild(btn);
      });
      if (opts.length) item.appendChild(optsWrap);
      updateChipUI();

      if (q.allowOther || !opts.length) {
        const inp = document.createElement('input');
        inp.type = q.isSecret ? 'password' : 'text';
        inp.className = 'ab-q-input';
        inp.setAttribute('aria-label', q.question || q.header || '补充说明');
        if (q.isSecret) inp.autocomplete = 'off';
        if (q.multiSelect && Array.isArray(state[qid])) inp.value = state[qid].find(v => !opts.some(o => (o.value || o.label) === v)) || '';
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
          storeDraft();
        };
        item.appendChild(inp);
      }
      body.appendChild(item);
    });

    const subBtn = card.querySelector('button[data-submit]');
    if (subBtn) {
      subBtn.onclick = async () => {
        if (!card.isConnected || !active() || subBtn.disabled) return;
        const missing = questions.findIndex((q) => {
          const v = state[q.id || 'q_0'];
          return Array.isArray(v) ? !v.length : !String(v || '').trim();
        });
        if (missing >= 0) {
          body.children[missing]?.querySelector('button,input')?.focus();
          if (a.toast) a.toast('请先完成所有必选项或填写内容');
          return;
        }
        if (!navigator.onLine || window.BridgeRemote?.isOffline(target.node)) return a.toast?.('目标设备离线，回答已保留');
        const lock = value => card.querySelectorAll('input,button').forEach(el => el.disabled = value);
        lock(true);
        subBtn.textContent = '提交中…';
        try {
          const j = await a.api('/api/interactions/respond', {
            nodeId: target.node, method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ interactionId:iid, agent:target.agent, sessionId:target.sid, answers:state, action:'submit' }),
          });
          if (!active()) return;
          if (j?.ok || j?.alreadyResolved) {
            try { sessionStorage.removeItem(draftKey); } catch (_) {}
            subBtn.textContent = j.ok ? '已提交' : '已在其他端处理';
            window.BridgeInbox?.refresh();
            a.reloadCurrentSilent?.();
            return;
          }
          if (!j) throw new Error('missing response');
          lock(false);
          subBtn.textContent = '提交回答';
          a.toast?.(j.error || '提交失败，已保留回答');
        } catch (_) {
          if (!active()) return;
          subBtn.textContent = '核对结果';
          subBtn.disabled = false;
          subBtn.onclick = () => active() && a.reloadCurrent?.();
          a.toast?.('未收到回执，请核对后再提交');
          a.reloadCurrentSilent?.();
        }
      };
    }
    return card;
  }

  function renderPlanReviewCard(pr) {
    const a = app();
    if (!pr || !pr.plan) return null;
    const isResolved = pr.status === 'resolved' || !!pr.approved;
    const target = a.flowContext?.() || {};
    const active = () => {
      const c = a.flowContext?.() || {};
      return c.node === target.node && c.agent === target.agent && c.sid === target.sid;
    };
    const card = document.createElement('div');
    card.className = 'ab-card ab-plan-card';
    if (pr.interactionId) card.dataset.iid = pr.interactionId;
    const badge = isResolved
      ? `<span class="icon-btn" style="width:22px;height:22px;color:var(--ok);pointer-events:none" title="已确认">${ui().icon('check', { size: 14, strokeWidth: 2.4 })}</span>`
      : '';
    const iconExp = ui().icon('chevDown', { size: 14, strokeWidth: 2 });
    const iconCol = ui().icon('chevUp', { size: 14, strokeWidth: 2 });
    card.innerHTML =
      `<div class="ab-card-head">` +
      `<span class="dd-opt-row">${ICO_PLAN}<span>实施计划</span></span>` +
      `<div style="display:flex;gap:4px;align-items:center">${badge}<button type="button" class="icon-btn" style="width:26px;height:26px" title="展开/收起全文" aria-label="展开或收起计划" data-expand="1">${iconExp}</button></div>` +
      `</div>` +
      `<div class="ab-plan-body bubble expanded" style="width:100%;max-width:100%;padding:12px 14px">${a.md ? a.md(pr.plan) : esc(pr.plan)}</div>` +
      (!isResolved && pr.interactionId && (!pr.status || pr.status === 'pending')
        ? `<div class="ab-card-acts">` +
          ui().button({ label: '批准计划', variant: 'primary', attrs: 'data-approve="1"' }) +
          ui().button({ label: '提修改', attrs: 'data-revise="1"' }) +
          `</div>`
        : '');

    const bodyEl = card.querySelector('.ab-plan-body');
    const expBtn = card.querySelector('button[data-expand]');
    if (expBtn && bodyEl) {
      expBtn.innerHTML = iconCol;
      expBtn.onclick = () => {
        const exp = bodyEl.classList.toggle('expanded');
        expBtn.innerHTML = exp ? iconCol : iconExp;
      };
    }

    const appBtn = card.querySelector('button[data-approve]');
    if (appBtn) {
      appBtn.onclick = async () => {
        if (!card.isConnected || !active() || appBtn.disabled) return;
        const newest = Array.from(document.querySelectorAll('.ab-plan-card[data-iid] button[data-approve]')).at(-1);
        if (newest && newest !== appBtn) return a.toast?.('计划已更新，请核对最新版本');
        if (!navigator.onLine || window.BridgeRemote?.isOffline(target.node)) return a.toast?.('目标设备离线，请稍后确认');
        appBtn.disabled = true;
        appBtn.textContent = '提交中…';
        try {
          const j = await a.api('/api/interactions/respond', {
            nodeId: target.node, method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ interactionId:pr.interactionId, agent:target.agent, sessionId:target.sid, action:'approve' }),
          });
          if (!active()) return;
          if (!j) throw new Error('missing response');
          if (j.ok || j.alreadyResolved) {
            appBtn.textContent = j.ok ? '已批准' : '已在其他端处理';
            window.BridgeInbox?.refresh();
            if (j.ok) a.onPlanApproved?.();
            a.reloadCurrentSilent?.();
          } else {
            appBtn.disabled = false;
            appBtn.textContent = '批准计划';
            a.toast?.(j.error || '未能确认计划');
            a.reloadCurrentSilent?.();
          }
        } catch (_) {
          if (!active()) return;
          appBtn.textContent = '核对结果';
          appBtn.disabled = false;
          appBtn.onclick = () => active() && a.reloadCurrent?.();
          a.reloadCurrentSilent?.();
        }
      };
    }

    const revBtn = card.querySelector('button[data-revise]');
    if (revBtn) {
      revBtn.onclick = () => {
        if (active()) a.addComposerContextChip?.({ kind:'plan', title:'调整实施计划', content:pr.plan || '' });
      };
    }
    return card;
  }

  window.BridgeCards = {
    renderErrorCard,
    renderInterruptedCard,
    renderPlanStepsCard,
    updatePlanStepsCard,
    renderQuestionCard,
    renderPlanReviewCard,
  };
})();
