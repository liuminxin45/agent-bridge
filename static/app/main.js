(function () {
  'use strict';

  const IS_EMBEDDED_FRAME = (function () { try { return window.self !== window.top; } catch (e) { return true; } })();

  // ---------- 0. Service Worker ----------
  if ('serviceWorker' in navigator && !IS_EMBEDDED_FRAME && !location.pathname.startsWith('/p/') && !location.pathname.startsWith('/n/')) {
    navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' })
      .then((reg) => { reg.update().catch(() => {}); })
      .catch(() => {});
  }

  // ---------- 1. Agent Endpoints ----------
  const AGENTS = {
    agy: {
      name: 'Antigravity',
      sessions: (arch, ver, fresh) => `/api/sessions?archived=${arch ? 1 : 0}${ver ? '&ver=' + encodeURIComponent(ver) : ''}${fresh ? '&fresh=1' : ''}`,
      health: '/api/health',
      transcript: (id, extra = '') => '/api/transcript/' + encodeURIComponent(id) + '?limit=' + fetchLimit + extra,
      send: '/api/send',
      stop: '/api/stop',
      goal: '/api/goal',
      create: '/api/create',
      pin: '/api/pin',
      archive: '/api/archive',
      models: '/api/models',
      modelCurrent: (id) => '/api/model/current?id=' + encodeURIComponent(id),
      modelUpdate: '/api/model/update',
      quota: '/api/agy/quota',
      stream: (id, lei) => '/api/stream/' + encodeURIComponent(id) + '?agent=agy' + (lei ? '&last_event_id=' + lei : ''),
    },
    codex: {
      name: 'Codex',
      sessions: (arch, ver, fresh) => `/api/codex/sessions?archived=${arch ? 1 : 0}${ver ? '&ver=' + encodeURIComponent(ver) : ''}${fresh ? '&fresh=1' : ''}`,
      health: '/api/codex/health',
      transcript: (id, extra = '') => '/api/codex/transcript/' + encodeURIComponent(id) + '?limit=' + fetchLimit + extra,
      send: '/api/codex/send',
      stop: '/api/codex/stop',
      goal: '/api/codex/goal',
      create: '/api/codex/create',
      pin: '/api/codex/pin',
      archive: '/api/codex/archive',
      models: '/api/codex/models',
      modelCurrent: (id) => '/api/codex/model/current?id=' + encodeURIComponent(id),
      modelUpdate: '/api/codex/model/update',
      quota: '/api/codex/quota',
      stream: (id, lei) => '/api/stream/' + encodeURIComponent(id) + '?agent=codex' + (lei ? '&last_event_id=' + lei : ''),
    },
    workbuddy: {
      name: 'WorkBuddy',
      sessions: (arch, ver, fresh) => `/api/workbuddy/sessions?archived=${arch ? 1 : 0}${ver ? '&ver=' + encodeURIComponent(ver) : ''}${fresh ? '&fresh=1' : ''}`,
      health: '/api/workbuddy/health',
      transcript: (id, extra = '') => '/api/workbuddy/transcript/' + encodeURIComponent(id) + '?limit=' + fetchLimit + extra,
      send: '/api/workbuddy/send',
      stop: '/api/workbuddy/stop',
      create: '/api/workbuddy/create',
      pin: '/api/workbuddy/pin',
      archive: '/api/workbuddy/archive',
      models: '/api/workbuddy/models',
      modelCurrent: (id) => '/api/workbuddy/model/current?id=' + encodeURIComponent(id),
      modelUpdate: '/api/workbuddy/model/update',
    },
  };

  // ---------- 2. Application State ----------
  let curNode = localStorage.getItem('bridge_node') || 'local';
  if (!validTargetNode(curNode)) curNode = 'local';
  let nodeList = [];
  let nodeRequest = 0;
  try {
    const last = JSON.parse(localStorage.getItem('ab_known_nodes') || '[]');
    if (Array.isArray(last)) nodeList = last.filter(n => typeof n?.id === 'string').map(n => ({
      id: n.id, name: String(n.name || n.id), remote: n.id !== 'local', quality: 'unknown',
    }));
  } catch (_) {}
  let curTab = 'agy';
  let cur = '';
  const isDotMain = (id, tab = curTab) => tab === 'codex' && id?.startsWith('phd-main-');
  const isDot = (id, tab = curTab) => tab === 'codex' && id?.startsWith('phd-');
  let curLive = '';
  let curLiveSource = '';
  let curProjectName = '';
  let curWsPath = '';
  let curSubagents = [];
  let curGoal = null;
  let curLiveSteps = [];
  let curLiveStepCount = 0;
  let curTurnCommittedStepCount = 0;
  let curLastActivityTs = 0;
  let curLastProgSig = '';
  let curLivePlanSteps = [];
  let curOrphanPlanSteps = [];
  let curOrphanPlanExpl = '';
  let lastTurnCompletedPlan = null; // { cid, steps, explanation, turnUserTs, ts }
  let curPendingInteractions = [];
  let curInterruptedInfo = null;
  let curSendErr = null;
  let curSessionMode = 'default';
  let liveExtrasSig = '';
  let showArchived = false;
  let curQueuedMsgs = [];
  let queueRefreshGeneration = 0;
  let curPendingUserMessages = [];
  let curQueuePaused = false;
  let editingQueueId = '';
  let editingQueueSessionKey = '';
  let editingQueuePrevDraft = null;
  let editingNativeQueueItem = null;
  let editingBridgeVersion = null;
  let editLease = null;
  function releaseEditLease(lease) {
    if (!lease) return;
    const {node, tab:agent, id, itemId, editToken} = lease;
    return api('/api/queue', {nodeId:node, method:'POST',headers:{'Content-Type':'application/json'},
      body: JSON.stringify({agent,id,itemId,editToken,action:'edit_cancel'})}).catch(()=>null);
  }
  let queueMutVer = 0;
  let queueDragId = '';
  const busyQueueIds = new Set();
  const recoverBusyByKey = new Map(); // `${nodeId}|${tab}|${cid}` -> action
  const queueResumeBusyKeys = new Set(); // `${nodeId}|${tab}|${cid}`
  const liveStepsOpenByKey = new Map(); // `${nodeId}|${tab}|${cid}` -> boolean

  function queueSessionBusyKey(node = curNode, tab = curTab, sid = cur) {
    return `${node || 'local'}|${tab || 'agy'}|${sid || ''}`;
  }

  function isSessionQueueLocked(node = curNode, tab = curTab, sid = cur) {
    const k = queueSessionBusyKey(node, tab, sid);
    return recoverBusyByKey.has(k) || queueResumeBusyKeys.has(k);
  }

  function clearTurnPlanTransientState(targetCid) {
    curLivePlanSteps = [];
    curOrphanPlanSteps = [];
    curOrphanPlanExpl = '';
    lastTurnCompletedPlan = null;
    if (typeof sseState === 'object' && sseState && (!targetCid || (typeof sseCid !== 'undefined' && sseCid === targetCid))) {
      sseState.planSteps = [];
      sseState.planExplanation = '';
    }
  }

  function getLoadedTurnUserTs(msgs, id) {
    if (!id || pendingMsgs.some((p) => samePending(p, id))) return 0;
    const arr = Array.isArray(msgs) ? msgs : [];
    for (let i = arr.length - 1; i >= 0; i--) {
      if (arr[i] && arr[i].role === 'user') return Number(arr[i].ts || 0);
    }
    return 0;
  }

  function resetActiveChatTransientState() {
    resetPage();
    curLive = '';
    curLiveSource = '';
    curSubagents = [];
    curGoal = null;
    curLiveSteps = [];
    curLiveStepCount = 0;
    curTurnCommittedStepCount = 0;
    curLastActivityTs = 0;
    curLastProgSig = '';
    curLivePlanSteps = [];
    curOrphanPlanSteps = [];
    curOrphanPlanExpl = '';
    lastTurnCompletedPlan = null;
    curPendingInteractions = [];
    curInterruptedInfo = null;
    curSendErr = null;
    curQueuedMsgs = [];
    curPendingUserMessages = [];
    curQueuePaused = false;
    editingQueueId = '';
    editingQueueSessionKey = '';
    editingQueuePrevDraft = null;
    busyQueueIds.clear();
    if (typeof renderComposerEditBar === 'function') renderComposerEditBar();
    window.curInterruptedReason = '';
    liveExtrasSig = '';
    if (typeof sseHandOffPending !== 'undefined') sseHandOffPending = false;
    if (typeof sseStreamRafId !== 'undefined' && sseStreamRafId) {
      cancelAnimationFrame(sseStreamRafId);
      sseStreamRafId = 0;
    }
    if (typeof sseStreamRenderedLen !== 'undefined') sseStreamRenderedLen = 0;
  }

  let sideLpTimer = null;
  let sidePressEl = null;
  let sideTouchActive = false;
  let sideTouchStartTs = 0;
  let lastSideTouchTs = 0;
  let grpHoldActive = false;
  let grpHoldStartTs = 0;
  let deferredRenderGroupsTimer = null;
  let deferredRenderGroupsPending = false;
  let lastSessionEnterTs = 0;

  function isSideHoldActive() {
    const now = Date.now();
    return Boolean((sideTouchActive && now - sideTouchStartTs < 1200) || (grpHoldActive && now - grpHoldStartTs < 1200));
  }

  function cancelSideLongPress() {
    if (sideLpTimer) {
      clearTimeout(sideLpTimer);
      sideLpTimer = null;
    }
    if (sidePressEl) {
      sidePressEl.classList.remove('pressing');
      sidePressEl = null;
    }
  }

  function scheduleDeferredRenderGroups() {
    deferredRenderGroupsPending = true;
    if (deferredRenderGroupsTimer) clearTimeout(deferredRenderGroupsTimer);
    deferredRenderGroupsTimer = setTimeout(() => {
      deferredRenderGroupsTimer = null;
      if (!deferredRenderGroupsPending) return;
      if (isSideHoldActive()) {
        scheduleDeferredRenderGroups();
        return;
      }
      deferredRenderGroupsPending = false;
      renderGroups();
    }, 320);
  }

  const AGENT_KEYS = ['agy', 'codex', 'workbuddy'];
  const INSTALLED_AGENTS_KEY = 'ab_installed_agents_v1';
  const RUNNING_AGENTS_KEY = 'ab_client_running_v1';
  let installedByNode = {};
  let runningByNode = {};
  const clientStateByNode = {};
  const launchingClients = new Set();
  const recentlyLaunchedUntil = new Map(); // `${nodeId}|${tab}` -> ts
  let defaultEmptyPaneHtml = '';
  try { installedByNode = JSON.parse(localStorage.getItem(INSTALLED_AGENTS_KEY) || '{}') || {}; } catch (e) {}
  try { runningByNode = JSON.parse(localStorage.getItem(RUNNING_AGENTS_KEY) || '{}') || {}; } catch (e) {}
  function isAgentInstalled(tab, nodeId = curNode) {
    const mp = installedByNode && installedByNode[nodeId];
    return !(mp && mp[tab] === false);
  }
  function getInstalledAgents(nodeId = curNode) {
    return AGENT_KEYS.filter((t) => isAgentInstalled(t, nodeId));
  }
  function getPersistedClientRunning(tab, nodeId = curNode) {
    const mp = runningByNode && runningByNode[nodeId];
    return Boolean(mp && mp[tab] === true);
  }
  function hasKnownRunningSnapshot(nodeId = curNode) {
    const installed = getInstalledAgents(nodeId);
    const mp = runningByNode && runningByNode[nodeId];
    return installed.some((t) => {
      const k = `${nodeId}|${t}`;
      return getClientState(t, nodeId).probed ||
        launchingClients.has(k) ||
        (recentlyLaunchedUntil.get(k) || 0) > Date.now() ||
        Boolean(mp && typeof mp[t] === 'boolean');
    });
  }
  function setAgentInstalled(nodeId, tab, val) {
    if (!nodeId || !AGENTS[tab]) return;
    if (!installedByNode[nodeId] || typeof installedByNode[nodeId] !== 'object') installedByNode[nodeId] = {};
    installedByNode[nodeId][tab] = !!val;
    try { localStorage.setItem(INSTALLED_AGENTS_KEY, JSON.stringify(installedByNode)); } catch (e) {}
  }
  function getClientState(tab = curTab, nodeId = curNode) {
    const mp = clientStateByNode[nodeId];
    const st = mp && mp[tab];
    return st ? st : { ok: false, installed: isAgentInstalled(tab, nodeId), clientRunning: getPersistedClientRunning(tab, nodeId), canLaunch: false, state: '', probeError: false, detailTitle: '', probed: false };
  }
  function setClientState(nodeId, tab, patch) {
    if (!nodeId || !AGENTS[tab]) return;
    if (!clientStateByNode[nodeId] || typeof clientStateByNode[nodeId] !== 'object') clientStateByNode[nodeId] = {};
    const prev = getClientState(tab, nodeId);
    const next = { ...prev, ...patch };
    clientStateByNode[nodeId][tab] = next;
    if (next.probed && !next.probeError) {
      if (next.clientRunning) recentlyLaunchedUntil.delete(`${nodeId}|${tab}`);
      if (!runningByNode[nodeId] || typeof runningByNode[nodeId] !== 'object') runningByNode[nodeId] = {};
      runningByNode[nodeId][tab] = Boolean(next.clientRunning || (next.ok && !next.canLaunch));
      try { localStorage.setItem(RUNNING_AGENTS_KEY, JSON.stringify(runningByNode)); } catch (e) {}
    }
  }

  let msgData = [];
  let msgCount = 12;
  let fetchLimit = 12;
  let msgSignature = '';
  let hasNewBelow = false;
  const sendingTargets = new Set();
  function isSending() { return sendingTargets.has(getSessionDraftKey()); }
  const deliveryTimes = new Map();
  function recordDelivery(node, tab, id) {
    const key = transcriptCacheKey(node, tab, id);
    deliveryTimes.delete(key);
    deliveryTimes.set(key, performance.now());
    if (deliveryTimes.size > 100) deliveryTimes.delete(deliveryTimes.keys().next().value);
    // Don't share a pre-send read with a post-send refresh.
    const older = inflightTranscriptMap.get(key);
    if (older) {
      older.abortCtl.abort();
      inflightTranscriptMap.delete(key);
    }
  }
  function staleTranscript(node, tab, id, startedAt) {
    return startedAt < (deliveryTimes.get(transcriptCacheKey(node, tab, id)) || 0);
  }
  let navDepth = 0;
  let navHash = location.hash;
  let mobileLayerToken = 0;
  let restoringNav = false;
  const activeUploadsBySession = new Map(); // `${nodeId}|${tab}|${cid}` -> Array<UploadTask>
  let uploadSeq = 0;
  function getSessionDraftKey(nodeId = curNode, tab = curTab, cid = cur) {
    return `${nodeId || 'local'}|${tab || 'agy'}|${cid || ''}`;
  }
  function draftStorageKey(nodeId, tab, cid) {
    return `ab_draft_${nodeId || 'local'}_${tab || 'agy'}_${cid || ''}`;
  }
  function getSessionUploads(sessionKey = getSessionDraftKey()) {
    return activeUploadsBySession.get(sessionKey) || [];
  }
  function checkComposerUploads() {
    const tasks = getSessionUploads();
    if (!tasks.length) return true;
    const failed = tasks.find(t => t.status === 'error');
    if (failed) {
      toast(failed.invalid ? '请先移除无效附件' : '有附件上传失败，请重试或移除');
      document.querySelector('#attPreview .att-item.is-error')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    } else {
      toast('附件仍在上传中，请稍候');
    }
    return false;
  }
  function sanitizeAttsForDraft(atts) {
    return (Array.isArray(atts) ? atts : []).filter(Boolean).map((a) => {
      const copy = Object.assign({}, a);
      if (copy.previewUrl && String(copy.previewUrl).startsWith('blob:')) delete copy.previewUrl;
      return copy;
    });
  }
  function syncHotTranscriptQueue(nodeId, tab, sid, qMsgs, qPaused) {
    if (!sid) return;
    const hot = getHotTranscript(nodeId || curNode, tab || curTab, sid);
    if (hot && typeof hot === 'object') {
      if (Array.isArray(qMsgs)) hot.queuedMessages = qMsgs.filter((q) => !q._optimistic);
      if (typeof qPaused === 'boolean') hot.queuePaused = qPaused;
    }
  }
  let savedSideScroll = 0;
  let mobileBaseHeight = window.innerHeight || 0;
  let lastVvWidth = window.innerWidth || 0;
  let lastVvHeight = (window.visualViewport ? window.visualViewport.height : window.innerHeight) || 0;
  let lastScrollerHeight = 0;
  let kbPinBottomUntil = 0;
  let pendingMsgs = [];
  let pendingAtts = [];
  let pendingContexts = [];
  let splitTarget = null;
  let wsDrawerOpen = false;
  let wsTab = 'git';
  let wsFileFilter = '';
  let webMode = false;

  const GROUP_STATE_KEY = 'ab_group_state_v4';
  const groupStateByNode = {};
  try {
    const savedV4 = JSON.parse(localStorage.getItem(GROUP_STATE_KEY) || 'null');
    if (savedV4 && typeof savedV4 === 'object') {
      Object.keys(savedV4).forEach((nid) => {
        if (savedV4[nid] && typeof savedV4[nid] === 'object') groupStateByNode[nid] = savedV4[nid];
      });
    } else {
      const legacyV3 = JSON.parse(localStorage.getItem('ab_group_state_v3') || 'null');
      if (legacyV3 && typeof legacyV3 === 'object') {
        groupStateByNode.local = {};
        AGENT_KEYS.forEach((t) => {
          if (legacyV3[t] && typeof legacyV3[t] === 'object') groupStateByNode.local[t] = legacyV3[t];
        });
        localStorage.setItem(GROUP_STATE_KEY, JSON.stringify(groupStateByNode));
      }
    }
  } catch (e) {}
  function saveGroupState() {
    try { localStorage.setItem(GROUP_STATE_KEY, JSON.stringify(groupStateByNode)); } catch (e) {}
  }

  const groupLimitsByNode = {};
  const sessionStore = new Map(); // `${nodeId}|${tab}|${arch}` -> { all, projects, byProject, noProj, pinned, ver, mirrored, fromIdb, fetchedAt }
  const liveSyncState = new Map(); // storeKey -> { lastLiveOkAt, lastLiveFailAt, syncing }
  const lastHealthProbeAtByNode = new Map(); // nodeId -> ts
  const modelCatalogStore = new Map(); // `${nodeId}|${tab}` -> modelsResp
  const quotaStore = new Map(); // `${nodeId}|${tab}` -> { agent, nodeId, planLabel, metrics, note, fetchedAt }
  const quotaAutoTsByKey = new Map(); // `${nodeId}|${tab}` -> last auto fetch ts
  const quotaPendingRetryAt = new Map(); // `${nodeId}|${tab}` -> last SWR retry ts
  const listInflightMap = new Map(); // `${storeKey}|fast|live` -> { abortCtl, promise }

  let nodeEpoch = 0;
  let nodeAbortCtl = new AbortController();
  let convAbortCtl = null;
  let wsAbortCtl = null;
  const quotaInflightByKey = new Map(); // storeKey -> AbortController
  let quotaUiTimer = null;
  let healthBgTimer = null;
  let newChatReqSeq = 0;

  let modelBusy = false;
  let curModelId = '';
  let curEffortVal = '';
  let mobileSheetKind = 'more';
  let mobileActionsTrigger = null;

  const fullTextByKey = new Map();
  let codeBlockSeq = 0;
  const codeStore = new Map();

  // ---------- 3. Helpers & Formatting ----------
  function listStoreKey(nodeId = curNode, tab = curTab, archived = false) {
    return `${nodeId || 'local'}|${tab}|${archived ? '1' : '0'}`;
  }
  function getLiveSyncRec(storeKey) {
    let rec = liveSyncState.get(storeKey);
    if (!rec) {
      rec = { lastLiveOkAt: 0, lastLiveFailAt: 0, syncing: false };
      liveSyncState.set(storeKey, rec);
    }
    return rec;
  }
  function getSessionBucket(tab = curTab, nodeId = curNode, archived = (tab === curTab ? showArchived : false)) {
    return sessionStore.get(listStoreKey(nodeId, tab, archived)) || null;
  }
  function getModelCatalog(tab = curTab, nodeId = curNode) {
    return modelCatalogStore.get(`${nodeId || 'local'}|${tab}`) || null;
  }
  function setModelCatalog(tab, nodeId, val) {
    if (tab && val) modelCatalogStore.set(`${nodeId || 'local'}|${tab}`, val);
  }
  function gs(tab = curTab, nodeId = curNode) {
    const n = nodeId || 'local';
    const byNode = groupStateByNode[n] || (groupStateByNode[n] = {});
    return byNode[tab] || (byNode[tab] = {});
  }
  function gl(tab = curTab, nodeId = curNode) {
    const n = nodeId || 'local';
    const byNode = groupLimitsByNode[n] || (groupLimitsByNode[n] = {});
    return byNode[tab] || (byNode[tab] = {});
  }
  const apiBase = () => AGENTS[curTab];
  const isMobile = () => window.matchMedia('(max-width: 820px)').matches;
  const isCoarsePointer = () => window.matchMedia('(pointer: coarse)').matches;

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function cleanWsPath(ws) {
    if (!ws) return '';
    let s = String(ws).trim();
    if (s.startsWith('[') && s.endsWith(']')) {
      try {
        const arr = JSON.parse(s);
        if (Array.isArray(arr) && arr[0]) s = String(arr[0]);
      } catch (e) {}
    }
    s = s.replace(/^file:\/\//i, '');
    try { s = decodeURIComponent(s); } catch (e) {}
    return s.replace(/^\/([a-zA-Z]:\/)/, '$1');
  }

  function fmtBytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' KB';
    return (n / (1024 * 1024)).toFixed(1) + ' MB';
  }

  function relTime(ts, fallback) {
    ts = Number(ts || 0);
    if (!ts) return fallback || '';
    const diff = Math.max(0, Date.now() - ts);
    if (diff < 60000) return '刚刚';
    if (diff < 3600000) return Math.floor(diff / 60000) + '分前';
    if (diff < 86400000) return Math.floor(diff / 3600000) + '时前';
    if (diff < 7 * 86400000) return Math.floor(diff / 86400000) + '天前';
    return fallback || '';
  }

  function toast(m) {
    if (window.ABUI) ABUI.toast(m);
  }

  function copyPlainText(text, okMsg, onSuccess) {
    const done = () => { toast(okMsg || '已复制'); onSuccess?.(); };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
    } else {
      fallbackCopy(text, done);
    }
  }

  function fallbackCopy(text, cb) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    try { if (document.execCommand('copy')) cb(); else toast('复制失败，请手动选择代码'); }
    catch (e) { toast('复制失败，请手动选择代码'); }
    document.body.removeChild(ta);
  }

  function validTargetNode(id) {
    return typeof id === 'string' && !!id.trim() && !/^(?:\.|\.\.)$|[\/\\|\x00-\x1f]/.test(id);
  }

  function nodeApiPath(nodeId, path) {
    if (nodeId && !validTargetNode(nodeId)) throw new Error('无效的目标设备');
    return (nodeId && nodeId !== 'local' && path.startsWith('/api/') && !path.startsWith('/api/nodes'))
      ? '/api/n/' + encodeURIComponent(nodeId) + path.slice(4) : path;
  }

  function nodePath(path) {
    return nodeApiPath(curNode, path);
  }

  let rttEma = 0;
  let netFails = 0;
  let weakNetUntil = 0;
  function isRttSamplePath(path, targetUrl, fetchOpt) {
    const m = ((fetchOpt && fetchOpt.method) || 'GET').toUpperCase();
    if (m !== 'GET') return false;
    if (targetUrl.startsWith('/api/n/')) return false;
    if (/\/(quota|mounts\/all|client\/launch|fs\/|local-file|artifacts\/|attachments\/|transcript\/|admin\/update|send|create|stop|goal)/.test(path)) return false;
    return true;
  }
  async function api(path, opt = {}) {
    const t0 = performance.now();
    const { nodeId, ...fetchOpt } = opt || {};
    const target = nodeId || curNode;
    const targetUrl = nodeApiPath(target, path);
    const sampleRtt = isRttSamplePath(path, targetUrl, fetchOpt);
    try {
      const r = await fetch(targetUrl, fetchOpt);
      const j = await r.json();
      const dt = performance.now() - t0;
      if (sampleRtt) window.BridgeRemote?.sample(dt);
      if (path.includes('/transcript/') && r.ok && j.ok) window.BridgeRemote?.synced(target, path);
      if (sampleRtt) {
        rttEma = rttEma ? (dt > rttEma ? rttEma * 0.35 + dt * 0.65 : rttEma * 0.85 + dt * 0.15) : dt;
        if (dt >= 1800 && rttEma > 1200) weakNetUntil = Math.max(weakNetUntil, Date.now() + 8000);
        else if (dt < 350) weakNetUntil = 0;
      }
      netFails = 0;
      return j;
    } catch (e) {
      const isRemote = targetUrl.startsWith('/api/n/');
      if (!(e && e.name === 'AbortError') && !isRemote && (navigator.onLine === false || e instanceof TypeError)) {
        if (sampleRtt) window.BridgeRemote?.sample(null);
        netFails++;
        weakNetUntil = Math.max(weakNetUntil, Date.now() + 8000);
      }
      throw e;
    }
  }

  const MAX_HOT_TRANSCRIPTS = 32;
  const hotTranscriptCache = new Map();
  const prevSessionLiveMap = new Map();
  const syncedStampMap = new Map();
  const inflightTranscriptMap = new Map();
  const preloadQueue = [];
  let activePreloadCount = 0;
  let preloadPumpTimer = null;
  let activeChatFetchCount = 0;
  let lastActiveChatFetchTs = 0;

  function transcriptCacheKey(node, tab, sid) {
    return `${node || curNode}|${tab || curTab}|${sid}`;
  }
  function isSessionRunningState(live) {
    return live === 'running' || live === 'inProgress' || live === 'streaming' || live === 'pending';
  }
  function hasActiveChat() {
    return Boolean(cur && !webMode);
  }
  function isWeakNetwork() {
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    const slowConn = Boolean(conn && (conn.saveData || /^(slow-)?2g|3g$/i.test(conn.effectiveType || '')));
    return Boolean(window.BridgeRemote?.saving() || navigator.onLine === false || rttEma > 1200 || netFails >= 2 || Date.now() < weakNetUntil || slowConn);
  }
  function sessionSyncStamp(s) {
    if (!s) return '';
    const liveKey = isSessionRunningState(s.live) ? 'running' : (s.live || 'idle');
    return `${liveKey}|${s.progressSig || ''}|${Number(s.lastProgressTs || 0)}|${Number(s.lastMsgTs || 0)}`;
  }
  function hasRunningInTab(tab = curTab, nodeId = curNode) {
    if (nodeId === curNode && tab === curTab && cur && isSessionRunningState(curLive)) return true;
    const d = getSessionBucket(tab, nodeId, false);
    return Boolean(d && Array.isArray(d.all) && d.all.some((s) => isSessionRunningState(s.live)));
  }
  function hasInterruptedInTab(tab = curTab, nodeId = curNode) {
    if (nodeId === curNode && tab === curTab && cur && (curLive === 'interrupted' || !!curInterruptedInfo)) return true;
    const d = getSessionBucket(tab, nodeId, false);
    return Boolean(d && Array.isArray(d.all) && d.all.some((s) => s.live === 'interrupted'));
  }
  function getHotTranscript(node, tab, sid) {
    const key = transcriptCacheKey(node, tab, sid);
    const hit = hotTranscriptCache.get(key);
    if (hit) {
      hotTranscriptCache.delete(key);
      hotTranscriptCache.set(key, hit);
    }
    return hit || null;
  }
  function setHotTranscript(node, tab, sid, payload) {
    const key = transcriptCacheKey(node, tab, sid);
    hotTranscriptCache.delete(key);
    hotTranscriptCache.set(key, payload);
    while (hotTranscriptCache.size > MAX_HOT_TRANSCRIPTS) {
      const oldest = hotTranscriptCache.keys().next().value;
      hotTranscriptCache.delete(oldest);
    }
    if (payload && payload.syncStamp) syncedStampMap.set(key, payload.syncStamp);
  }
  function findRawSessionMeta(node, tab, sid) {
    const d = getSessionBucket(tab, node, false);
    return (d && Array.isArray(d.all)) ? d.all.find((x) => x.id === sid) || null : null;
  }

  function pollDelay() {
    let mult = rttEma < 400 ? 1 : (rttEma < 1200 ? 2 : 3);
    if (netFails > 0) mult = Math.max(mult, Math.min(4, 1 + netFails));
    let delay;
    if (hasActiveChat() && isSessionRunningState(curLive) && !sseSource) {
      delay = 2000 * Math.min(2, mult);
    } else {
      const base = (!hasActiveChat() && hasRunningInTab(curTab)) ? 2500 : 4000;
      delay = base * mult;
    }
    return IS_EMBEDDED_FRAME ? delay * 2 : delay;
  }

  // ---------- 4. Theme & Internal UI Registry ----------
  const UI = window.ABUI;
  function syncThemeColorMeta() {
    const meta = document.getElementById('metaThemeColor');
    if (!meta) return;
    const dark = UI.theme.get() === 'dark';
    const view = document.body.getAttribute('data-view') || 'list';
    const isList = isMobile() && view === 'list';
    meta.setAttribute('content', dark ? (isList ? '#1e1f20' : '#131314') : (isList ? '#f0f4f9' : '#ffffff'));
  }
  function applyThemeUI() {
    const dark = UI.theme.get() === 'dark';
    const btn = document.getElementById('themeBtn');
    syncThemeColorMeta();
    if (btn) btn.innerHTML = UI.icon(dark ? 'sun' : 'moon', { size: 16 });
  }

  window.toggleTheme = function () {
    UI.theme.toggle();
    applyThemeUI();
    const smp = document.getElementById('sideMorePop');
    if (smp && smp.classList.contains('on')) smp.innerHTML = renderSideMorePopHtml();
  };

  const ICON_SEND_UP = UI.icon('sendUp', { size: 16, strokeWidth: 2.2 });
  const ICON_STOP_SQ = UI.icon('stopSq', { size: 17 });
  const ICON_COPY = UI.icon('copy', { size: 14 });
  const ICON_CHECK = UI.icon('check', { size: 14, strokeWidth: 2.4 });
  const ICON_CHECK_SM = UI.icon('check', { size: 12, strokeWidth: 2.4 });
  const ICON_CLOCK_SM = UI.icon('clock', { size: 12, strokeWidth: 2.1 });
  const ICON_CHEV_R_SM = UI.icon('chevRight', { size: 12, strokeWidth: 2.3 });
  const ICON_CHEV_D_SM = UI.icon('chevDown', { size: 12, strokeWidth: 2.3 });
  const ICON_CHEV_U_SM = UI.icon('chevUp', { size: 12, strokeWidth: 2.3 });
  const ICON_SLIDERS = UI.icon('sliders', { size: 14 });
  const ICON_SPLIT = UI.icon('split', { size: 14 });
  const ICON_TARGET = UI.icon('target', { size: 14 });
  const ICON_MORE_H = UI.icon('moreH', { size: 14 });
  const ICON_ARROW_UP_SM = UI.icon('arrowUp', { size: 12, strokeWidth: 2.2 });
  const ICON_ARROW_DOWN_SM = UI.icon('arrowDown', { size: 12, strokeWidth: 2.2 });
  const ICON_SUN = UI.icon('sun', { size: 14 });
  const ICON_GRIP = UI.icon('grip', { size: 13 });
  const ICON_EDIT_SM = UI.icon('edit', { size: 12 });
  const ICON_TRASH_SM = UI.icon('trash', { size: 12 });
  const ICON_QUOTE = UI.icon('quote', { size: 14 });
  const ICON_FULL = UI.icon('fullscreen', { size: 14 });
  const ICON_DL = UI.icon('download', { size: 14 });
  const ICON_EXEC = UI.icon('exec', { size: 13, strokeWidth: 2.1 });
  const ICON_PLAN = UI.icon('plan', { size: 13 });
  const ICON_FOLDER = UI.icon('folder', { size: 13 });
  const ICON_FOLDER_CLOSED = UI.icon('folderClosed', { size: 15, strokeWidth: 1.75 });
  const ICON_FOLDER_OPEN = UI.icon('folderOpen', { size: 15, strokeWidth: 1.75 });
  const ICON_PIN_GROUP = UI.icon('pin', { size: 14, strokeWidth: 1.75 });
  const ICON_INBOX_GROUP = UI.icon('inboxGroup', { size: 15, strokeWidth: 1.75 });
  const ICON_CHECK_ALL = UI.icon('checkAll', { size: 13 });
  const ICON_PLUS_SM = UI.icon('plus', { size: 13, strokeWidth: 2.1 });
  const ICON_CLOSE_SM = UI.icon('close', { size: 12, strokeWidth: 2.3 });
  const ICON_PIN = UI.icon('pin', { size: 14 });
  const ICON_ARCHIVE = UI.icon('archive', { size: 14 });
  const ICON_UNARCHIVE = UI.icon('unarchive', { size: 14 });
  const ICON_CLIP = UI.icon('clip', { size: 14 });
  const ICON_FILE = UI.icon('file', { size: 13 });
  const ICON_IMG = UI.icon('image', { size: 13 });
  const ICON_VIDEO = UI.icon('video', { size: 13 });
  const ICON_AUDIO = UI.icon('audio', { size: 13 });
  const ICON_EYE = UI.icon('eye', { size: 14 });
  const ICON_CMD = UI.icon('cmd', { size: 13 });
  const ICON_TOOL = UI.icon('tool', { size: 13 });
  const ICON_THOUGHT = UI.icon('thought', { size: 13 });
  const ICON_CODE = UI.icon('code', { size: 14 });
  const ICON_NEW_CHAT = UI.icon('newChat', { size: 14 });
  const ICON_BELL = UI.icon('bell', { size: 14 });
  const ICON_REFRESH = UI.icon('refresh', { size: 14 });
  const ICON_REFRESH_SM = UI.icon('refresh', { size: 12 });
  const ICON_PLUS = UI.icon('plus', { size: 14, strokeWidth: 2.2 });
  const ICON_GRID = UI.icon('grid', { size: 14 });
  const ICON_MOON = UI.icon('moon', { size: 14 });
  const ICON_CLOCK = UI.icon('clock', { size: 14 });
  const ICON_INFO_SM = UI.icon('info', { size: 12 });
  const ICON_BRAND_AGY = UI.brandLogo('agy', { size: 'sm' });
  const ICON_BRAND_CODEX = UI.brandLogo('codex', { size: 'sm' });
  const ICON_BRAND_WB = UI.brandLogo('workbuddy', { size: 'sm' });
  const BADGE_SVG_OFFLINE = UI.icon('badgeOffline', { size: 7, strokeWidth: 2.2 });
  const BADGE_SVG_ATTN = UI.icon('badgeAttn', { size: 7, strokeWidth: 2.2 });
  const ICON_PLAY = UI.icon('play', { size: 13 });
  const ICON_SPIN = UI.icon('spin', { size: 13, strokeWidth: 2.2 });
  function agentBrandLogo(tab) {
    return UI.brandLogo(tab, { size: 'sm' });
  }

  // ---------- 5. Markdown, Local Link Classifier & Code Highlighting ----------
  const EXT_IMAGE = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'bmp', 'ico']);
  const EXT_VIDEO = new Set(['mp4', 'm4v', 'webm', 'mov', 'ogv']);
  const EXT_AUDIO = new Set(['mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac']);
  const EXT_KNOWN_LOCAL = new Set([
    'md', 'markdown', 'txt', 'log', 'json', 'jsonl', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'conf',
    'csv', 'tsv', 'xml', 'html', 'htm', 'pdf', 'png', 'jpg', 'jpeg', 'webp', 'gif', 'svg', 'bmp', 'ico',
    'mp4', 'm4v', 'webm', 'mov', 'ogv', 'mp3', 'wav', 'ogg', 'm4a', 'aac', 'flac',
    'py', 'js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'css', 'scss', 'sh', 'bash', 'ps1', 'bat', 'cmd',
    'sql', 'go', 'rs', 'java', 'c', 'cc', 'cpp', 'h', 'hpp', 'cs', 'rb', 'php', 'zip', 'diff', 'patch',
    'vue', 'svelte', 'lock',
  ]);
  const BARE_LOCAL_FILENAMES = /^(?:Dockerfile|Makefile|LICENSE|README|CHANGELOG|AGENTS\.md|VERSION)$/i;

  function parseClientLocalTarget(rawHref) {
    const raw = String(rawHref || '').trim();
    if (!raw) return { raw: '', path: '', cleanPath: '', name: '', ext: '', lineStart: 0, lineEnd: 0 };
    let head = raw;
    let lineStart = 0;
    let lineEnd = 0;
    const hashIdx = head.indexOf('#');
    if (hashIdx >= 0) {
      const frag = head.slice(hashIdx + 1);
      head = head.slice(0, hashIdx);
      let fragDec = frag;
      try { fragDec = decodeURIComponent(frag); } catch (e) {}
      const fm = /^L?(\d+)(?:C\d+)?(?:-L?(\d+)(?:C\d+)?)?$/i.exec(fragDec.trim());
      if (fm) {
        lineStart = Number(fm[1] || 0);
        lineEnd = Number(fm[2] || lineStart || 0);
      }
    }
    head = head.replace(/^file:\/\/(?:localhost)?/i, '');
    try { head = decodeURIComponent(head); } catch (e) {}
    if (/^\/[A-Za-z]:[/\\]/.test(head)) head = head.slice(1);
    const cm = /^(.*?):(\d+)(?:-(\d+))?(?::\d+)?$/.exec(head);
    if (cm && cm[1] && !/^[A-Za-z]$/.test(cm[1])) {
      head = cm[1];
      if (!lineStart) {
        lineStart = Number(cm[2] || 0);
        lineEnd = Number(cm[3] || lineStart || 0);
      }
    }
    const qIdx = head.indexOf('?');
    const noQuery = qIdx > 0 ? head.slice(0, qIdx) : head;
    const cleanName = noQuery.replace(/\\/g, '/').split('/').pop() || noQuery;
    const dotIdx = cleanName.lastIndexOf('.');
    const ext = dotIdx > 0 ? cleanName.slice(dotIdx + 1).toLowerCase() : '';
    return { raw, path: head, cleanPath: noQuery, name: cleanName, ext, lineStart, lineEnd };
  }

  function extKindHint(ext) {
    if (EXT_IMAGE.has(ext)) return 'image';
    if (EXT_VIDEO.has(ext)) return 'video';
    if (EXT_AUDIO.has(ext)) return 'audio';
    if (ext === 'pdf') return 'pdf';
    if (ext === 'md' || ext === 'markdown') return 'markdown';
    return 'file';
  }

  function classifyLinkHref(rawHref) {
    const raw = String(rawHref || '').trim();
    if (!raw || raw.startsWith('#')) return { type: 'hash' };
    if (/^(?:javascript|vbscript):/i.test(raw) || /^data:text\/html/i.test(raw)) return { type: 'unsafe' };
    const cm = /^conversation:\/\/([A-Za-z0-9_-]+)/i.exec(raw);
    if (cm) return { type: 'conversation', cid: cm[1] };

    const parsed = parseClientLocalTarget(raw);
    const kindHint = extKindHint(parsed.ext);

    if (/^\/api\/(?:artifacts|attachments|local-file)/i.test(raw)) {
      return { type: 'bridge_asset', ...parsed, kindHint };
    }
    if (/^file:\/\//i.test(raw) || /^[A-Za-z]:(?:[/\\]|%5[Cc])/.test(raw) || /^~[/\\]/.test(raw)) {
      return { type: 'local', ...parsed, kindHint };
    }
    if (/^\/(?:Users|home|tmp|var|opt|mnt|workspace|private|root|srv|etc|usr|Volumes|app)\//.test(parsed.cleanPath)) {
      return { type: 'local', ...parsed, kindHint };
    }
    if (/^\/\//.test(raw) || /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(raw)) {
      return { type: 'external' };
    }
    if (parsed.cleanPath && !/^\/?$/.test(parsed.cleanPath)) {
      const hasSlash = parsed.cleanPath.includes('/') || parsed.cleanPath.includes('\\');
      if (hasSlash || EXT_KNOWN_LOCAL.has(parsed.ext) || BARE_LOCAL_FILENAMES.test(parsed.cleanPath)) {
        return { type: 'local', ...parsed, kindHint };
      }
    }
    return { type: 'external' };
  }

  function buildLocalFileApiUrl(rawHref, mode, ctx, extra) {
    const c = ctx || {};
    const nid = c.nodeId || curNode || 'local';
    const qs = [
      'path=' + encodeURIComponent(String(rawHref || '')),
      'mode=' + encodeURIComponent(mode || 'info'),
    ];
    const ws = c.ws !== undefined ? c.ws : (curWsPath || '');
    const cid = c.cid !== undefined ? c.cid : (cur || '');
    const ag = c.agent !== undefined ? c.agent : (curTab || '');
    if (ws) qs.push('ws=' + encodeURIComponent(ws));
    if (cid) qs.push('cid=' + encodeURIComponent(cid));
    if (ag) qs.push('agent=' + encodeURIComponent(ag));
    if (c.baseFile) qs.push('base=' + encodeURIComponent(c.baseFile));
    if (extra && extra.download) qs.push('download=1');
    return nodeApiPath(nid, '/api/local-file?' + qs.join('&'));
  }

  let activeMdCtx = null;

  if (window.marked) {
    const renderer = new marked.Renderer();
    renderer.code = function (code, infostring) {
      const text = typeof code === 'object' ? (code.text || '') : (code || '');
      const lang = (typeof code === 'object' ? (code.lang || '') : (infostring || '')).trim().split(/\s+/)[0] || 'code';
      const cid = 'cb_' + (++codeBlockSeq);
      codeStore.set(cid, text);
      return `<div class="code-wrap"><div class="code-head"><span>${esc(lang)}</span><button type="button" class="copy-code-btn" title="复制代码" aria-label="复制代码" data-copy-cid="${cid}">${ICON_COPY}</button></div><pre><code>${esc(text)}</code></pre></div>`;
    };
    const defaultTable = marked.Renderer.prototype.table;
    renderer.table = function () {
      return `<div class="table-wrap">${defaultTable.apply(this, arguments)}</div>`;
    };
    renderer.link = function (href, title, text) {
      const h = typeof href === 'object' ? href.href : href;
      const t = typeof href === 'object' ? href.text : text;
      const info = classifyLinkHref(h);
      if (info.type === 'unsafe') {
        return `<span>${t}</span>`;
      }
      if (info.type === 'conversation') {
        return `<a href="${esc(h)}" class="ab-conv-link" data-conv-id="${esc(info.cid)}" title="跳转到会话 ${esc(info.cid.slice(0, 8))}">${t}</a>`;
      }
      if (info.type === 'local' || info.type === 'bridge_asset') {
        const ctx = activeMdCtx || {};
        const rawUrl = info.type === 'bridge_asset'
          ? nodeApiPath(ctx.nodeId || curNode, h)
          : buildLocalFileApiUrl(h, 'raw', ctx);
        const baseAttr = ctx.baseFile ? ` data-local-base="${esc(ctx.baseFile)}"` : '';
        const lineTag = info.lineStart > 0
          ? ` · L${info.lineStart}${info.lineEnd && info.lineEnd !== info.lineStart ? '-' + info.lineEnd : ''}`
          : '';
        const tip = (info.name ? `预览 ${info.name}` : '预览本地文件') + lineTag;
        return `<a href="${esc(rawUrl)}" class="ab-local-link" data-local-href="${esc(h)}"${baseAttr} title="${esc(tip)}">${t}</a>`;
      }
      return `<a href="${esc(h)}" target="_blank" rel="noopener noreferrer">${t}</a>`;
    };
    renderer.image = function (href, title, text) {
      const h = typeof href === 'object' ? href.href : href;
      const alt = typeof href === 'object' ? (href.text || '') : (text || '');
      const info = classifyLinkHref(h);
      if (info.type === 'unsafe') {
        return `<span>${esc(alt)}</span>`;
      }
      if (info.type === 'local' || info.type === 'bridge_asset') {
        const ctx = activeMdCtx || {};
        const rawUrl = info.type === 'bridge_asset'
          ? nodeApiPath(ctx.nodeId || curNode, h)
          : buildLocalFileApiUrl(h, 'raw', ctx);
        const baseAttr = ctx.baseFile ? ` data-local-base="${esc(ctx.baseFile)}"` : '';
        if (isWeakNetwork()) return '<a class="rm-no-image" href="' + esc(rawUrl) + '" target="_blank" rel="noopener">' + esc(alt || '打开媒体') + '</a>';
        if (info.kindHint === 'video') {
          return `<video class="md-inline-video" controls playsinline preload="metadata" src="${esc(rawUrl)}" title="${esc(alt || info.name || '视频预览')}"></video>`;
        }
        if (info.kindHint === 'audio') {
          return `<audio class="md-inline-audio" controls preload="metadata" src="${esc(rawUrl)}" title="${esc(alt || info.name || '音频预览')}"></audio>`;
        }
        return `<img class="md-inline-img" src="${esc(rawUrl)}" alt="${esc(alt || info.name || '')}" loading="lazy" data-local-ref="${esc(h)}"${baseAttr} onerror="this.classList.add('is-broken')">`;
      }
      if (isWeakNetwork()) return '<a class="rm-no-image" target="_blank" rel="noopener noreferrer" href="' + esc(h) + '">' + esc(alt || '查看图片') + '</a>';
      return `<img class="md-inline-img" src="${esc(h)}" alt="${esc(alt)}" loading="lazy">`;
    };
    marked.setOptions({ gfm: true, breaks: false, renderer });
  }

  function preprocessCompactMd(src) {
    const parts = String(src || '').split(/(```[\s\S]*?```)/g);
    return parts.map((chunk, idx) => {
      if (idx % 2 === 1) return chunk;
      return chunk
        .replace(/^(#{1,4} [^\n]+)\n(?=[^\n])/gm, '$1\n\n')
        .replace(/([^\n])\n(- |\* |\d+\. )/g, '$1\n\n$2')
        .replace(/(`+[^`\n]*`+|!?\[[^\]\n]*\]\([^)\n]*\)|<(?:file:\/\/[^>\s]+|[a-zA-Z\/!][^>\n]*)>|file:\/\/\/[^\s<>"'`)\]]+)/gi, (m) => {
          if (m[0] === '`' || m[0] === '!' || m[0] === '[' || m[0] === '<') return m;
          let url = m;
          let trail = '';
          while (url.length > 8 && /[.,;:!?。，；：！？]$/.test(url)) {
            trail = url.slice(-1) + trail;
            url = url.slice(0, -1);
          }
          return `<${url}>${trail}`;
        });
    }).join('');
  }

  function md(s, opt) {
    const prevCtx = activeMdCtx;
    activeMdCtx = opt && typeof opt === 'object' ? opt : null;
    try {
      const prepped = preprocessCompactMd(s);
      if (window.marked) return marked.parse(prepped);
      return esc(prepped)
        .replace(/```([\s\S]*?)```/g, (_, c) => {
          const cid = 'cb_' + (++codeBlockSeq);
          codeStore.set(cid, c.trim());
          return `<div class="code-wrap"><div class="code-head"><span>code</span><button type="button" class="copy-code-btn" title="复制代码" aria-label="复制代码" data-copy-cid="${cid}">${ICON_COPY}</button></div><pre><code>${c}</code></pre></div>`;
        })
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/^### (.+)$/gm, '<h3>$1</h3>')
        .replace(/^## (.+)$/gm, '<h2>$1</h2>')
        .replace(/^# (.+)$/gm, '<h1>$1</h1>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
        .replace(/\n/g, '<br>');
    } finally {
      activeMdCtx = prevCtx;
    }
  }

  function highlightLineCode(escapedLine) {
    return escapedLine.replace(
      /(\/\/.*$|#.*$|&quot;(?:[^&]|&(?!quot;))*?&quot;|&#39;(?:[^&]|&(?!#39;))*?&#39;|`[^`]*`|\b\d+(?:\.\d+)?\b|\b(?:const|let|var|function|return|if|else|for|while|switch|case|break|continue|class|extends|import|from|export|default|async|await|try|catch|finally|throw|new|typeof|in|of|def|elif|pass|with|as|lambda|yield|True|False|None|null|undefined|true|false|select|from|where)\b)/g,
      (m) => {
        if (m.startsWith('//') || m.startsWith('#')) return `<span class="tok-cm">${m}</span>`;
        if (m.startsWith('&quot;') || m.startsWith('&#39;') || m.startsWith('`')) return `<span class="tok-str">${m}</span>`;
        if (/^\d/.test(m)) return `<span class="tok-num">${m}</span>`;
        return `<span class="tok-kw">${m}</span>`;
      }
    );
  }

  function highlightCode(raw, lang) {
    const l = String(lang || '').toLowerCase();
    const text = String(raw || '');
    const isDiff = l === 'diff' || l === 'patch' || (/^@@\s/m.test(text) && /^[+-]/m.test(text));
    const lines = text.split('\n');
    if (isDiff) {
      return lines.map((ln) => {
        const e = esc(ln);
        if (ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('diff ') || ln.startsWith('index ')) return `<span class="diff-line diff-meta">${e}</span>`;
        if (ln.startsWith('@@')) return `<span class="diff-line diff-hunk">${e}</span>`;
        if (ln.startsWith('+')) return `<span class="diff-line diff-add">${e}</span>`;
        if (ln.startsWith('-')) return `<span class="diff-line diff-del">${e}</span>`;
        return `<span class="diff-line">${e}</span>`;
      }).join('\n');
    }
    const hlLangs = new Set(['js', 'javascript', 'ts', 'typescript', 'jsx', 'tsx', 'py', 'python', 'json', 'bash', 'sh', 'ps1', 'powershell', 'css', 'sql', 'go', 'rs', 'rust', 'java', 'code']);
    if (!hlLangs.has(l) || lines.length > 400) return esc(text);
    return lines.map((ln) => highlightLineCode(esc(ln))).join('\n');
  }

  let activeFullCode = '';
  window.openCodeFull = function (cid) {
    const raw = codeStore.get(cid) || '';
    activeFullCode = raw;
    const pre = document.getElementById('codeFullPre');
    const ttl = document.getElementById('codeFullTitle');
    if (ttl) ttl.textContent = '代码预览';
    if (pre) pre.innerHTML = highlightCode(raw, 'code');
    openModal('codeFullModal');
  };
  window.copyFullCode = function () { if (activeFullCode) copyPlainText(activeFullCode, '代码已复制'); };

  function downloadCodeBlock(cid, lang) {
    const raw = codeStore.get(cid) || '';
    const ext = { python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', json: 'json', bash: 'sh', sh: 'sh', diff: 'diff', html: 'html', css: 'css', powershell:'ps1', ps1:'ps1', rust:'rs', rs:'rs', java:'java', cpp:'cpp', c:'c', go:'go', jsx:'jsx', tsx:'tsx', sql:'sql', yaml:'yaml', markdown:'md' }[String(lang || '').toLowerCase()] || 'txt';
    const blob = new Blob([raw], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `snippet-${cid}.${ext}`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  function decorateCodeBlocks(container) {
    if (!container) return;
    container.querySelectorAll('.code-wrap').forEach((wrap) => {
      if (wrap.dataset.enhanced) return;
      wrap.dataset.enhanced = '1';
      const head = wrap.querySelector('.code-head');
      const copyBtn = wrap.querySelector('.copy-code-btn');
      const codeEl = wrap.querySelector('pre code');
      if (!head || !codeEl) return;
      const lang = (head.querySelector('span') && head.querySelector('span').textContent || '').trim();
      const cid = (copyBtn && copyBtn.dataset.copyCid) || '';
      const raw = cid ? (codeStore.get(cid) || codeEl.textContent || '') : (codeEl.textContent || '');
      codeEl.innerHTML = highlightCode(raw, lang);

      if (copyBtn) {
        const partial = () => !!wrap.closest('#sseStreamHost');
        copyBtn.onclick = () => {
          copyPlainText(raw, partial() ? '已复制当前片段' : '已复制代码', () => {
            copyBtn.classList.add('copied');
            copyBtn.innerHTML = ICON_CHECK;
            setTimeout(() => { copyBtn.classList.remove('copied'); copyBtn.innerHTML = ICON_COPY; }, 1500);
          });
        };
        if (cid) {
          const acts = document.createElement('div');
          acts.className = 'code-head-acts';
          const quoteCodeBtn = document.createElement('button');
          quoteCodeBtn.type = 'button';
          quoteCodeBtn.className = 'copy-code-btn';
          quoteCodeBtn.title = '引用片段';
          quoteCodeBtn.setAttribute('aria-label', '引用片段');
          quoteCodeBtn.innerHTML = UI.icon('quote', { size: 13 });
          const selection = () => {
            const s = window.getSelection();
            return s && codeEl.contains(s.anchorNode) && codeEl.contains(s.focusNode) ? s.toString() : '';
          };
          codeEl.addEventListener('pointerup', () => {
            quoteCodeBtn.title = selection() ? '引用选中行' : '引用片段';
            quoteCodeBtn.setAttribute('aria-label', quoteCodeBtn.title);
          });
          quoteCodeBtn.onmousedown = e => e.preventDefault();
          quoteCodeBtn.onclick = () => {
            const content = selection() || raw;
            addComposerContextChip({
              kind: 'code',
              title: (lang || 'code') + (partial() ? ' 当前片段' : ' 片段'),
              meta: String(content.split('\n').find((ln) => ln.trim()) || '').trim().slice(0, 44),
              content, lang,
            });
          };
          const fullBtn = document.createElement('button');
          fullBtn.type = 'button';
          fullBtn.className = 'copy-code-btn code-extra';
          fullBtn.title = '全屏预览';
          fullBtn.setAttribute('aria-label', '全屏预览');
          fullBtn.innerHTML = ICON_FULL;
          fullBtn.onclick = () => {
            openCodeFull(cid);
            const pre = document.getElementById('codeFullPre');
            if (pre) { pre.scrollTop = codeEl.parentElement.scrollTop; pre.scrollLeft = codeEl.parentElement.scrollLeft; }
          };
          const dlBtn = document.createElement('button');
          dlBtn.type = 'button';
          dlBtn.className = 'copy-code-btn code-extra';
          dlBtn.title = '下载片段';
          dlBtn.setAttribute('aria-label', '下载片段');
          dlBtn.innerHTML = ICON_DL;
          dlBtn.onclick = () => {
            try { downloadCodeBlock(cid, lang); } catch { toast('下载失败，请复制代码'); }
          };
          const more = document.createElement('button');
          more.type = 'button';
          more.className = 'copy-code-btn code-alt';
          more.title = '代码操作';
          more.setAttribute('aria-label',more.title);
          more.innerHTML = UI.icon('moreH', {size:15});
          more.onclick = () => {
            const body = document.getElementById('msgActionBody');
            body.innerHTML = UI.sheetItem({id:'maFull',iconHtml:ICON_FULL,label:'全屏预览',chevron:false}) +
              UI.sheetItem({id:'maDownload',iconHtml:ICON_DL,label:partial()?'下载当前片段':'下载片段',chevron:false});
            const key = getSessionDraftKey();
            for (const [id, btn] of [['maFull', fullBtn], ['maDownload',dlBtn]]) {
              document.getElementById(id).onclick = () => {
                closeSheet('msgActionSheet');
                if (key === getSessionDraftKey() && wrap.isConnected) btn.click();
              };
            }
            openTrackedSheet('msgActionSheet');
          };
          acts.appendChild(more);
          acts.appendChild(quoteCodeBtn);
          acts.appendChild(fullBtn);
          acts.appendChild(dlBtn);
          copyBtn.parentNode.insertBefore(acts, copyBtn);
          acts.appendChild(copyBtn);
        }
      }

      const lineCount = raw.split('\n').length;
      if (lineCount > 48) {
        wrap.classList.add('collapsed');
        const bar = document.createElement('div');
        bar.className = 'code-more-bar';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.innerHTML = `${ICON_CHEV_D_SM}<span>展开代码</span>`;
        btn.onclick = () => {
          const col = wrap.classList.toggle('collapsed');
          btn.innerHTML = col
            ? `${ICON_CHEV_D_SM}<span>展开代码</span>`
            : `${ICON_CHEV_U_SM}<span>收起代码</span>`;
        };
        bar.appendChild(btn);
        wrap.appendChild(bar);
      }
    });
  }

  // ---------- 6. Nodes (Pure English Labels, No Icons/ms) ----------
  function nodeSelLabel(n) {
    const name = n.name || n.id || '';
    if (!n.remote) return name;
    if (n.quality === 'unknown') return name + ' · 检查中';
    if (n.quality === 'down' || n.online === false) return name + ' · 离线';
    if (n.quality === 'poor') return name + ' · 较慢';
    return name;
  }

  function getSwitchableNodes() {
    // Reachability is not identity. Even a removed target must never alias local.
    const entries = nodeList.filter(n => n && n.id);
    if (!entries.some(n => n.id === 'local')) entries.unshift({ id: 'local', name: '本机' });
    if (!entries.some(n => n.id === curNode)) entries.push({ id: curNode, remote: true, quality: 'down' });
    return entries;
  }

  function syncNodeTriggerUI() {
    const sel = document.getElementById('nodeSel');
    const lbl = document.getElementById('nodeSelLabel');
    const pop = document.getElementById('nodePop');
    const sb = document.getElementById('sidebar');
    const switchable = getSwitchableNodes();
    if (sb) sb.classList.add('has-node-sel');
    window.BridgeRemote?.refresh();
    if (!sel) return;
    sel.setAttribute('aria-label', switchable.length > 1 ? '切换设备' : '当前设备与诊断');
    const active = switchable.find((n) => n.id === curNode) || nodeList.find((n) => n.id === curNode) || switchable[0];
    if (lbl && active) lbl.textContent = nodeSelLabel(active);
    sel.style.display = 'inline-flex';
    window.BridgeWorkbench.sync();
  }

  window.toggleNodeMenu = ev => {
    ev?.stopPropagation();
    closePopMenus();
    window.BridgeWorkbench.openScope();
  };

  async function loadNodes() {
    const request = ++nodeRequest;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 8000);
    const started = performance.now();
    try {
      const r = await fetch('/api/nodes', { signal: ctl.signal, cache: 'no-store' });
      const j = await r.json();
      if (request !== nodeRequest) return;
      if (!r.ok || !Array.isArray(j.nodes) || !j.nodes.some(n => n.id === 'local')) throw Error('节点列表无效');
      nodeList = j.nodes;
      try { localStorage.setItem('ab_known_nodes', JSON.stringify(nodeList.map(({ id, name }) => ({ id, name })))); } catch (_) {}
      window.BridgeRemote?.nodes(true, performance.now() - started);
    } catch (e) {
      if (request !== nodeRequest) return;
      window.BridgeRemote?.nodes(false);
    } finally { clearTimeout(timer); }
    syncNodeTriggerUI();
    syncAgentTabStates();
    const pop = document.getElementById('nodePop');
    window.BridgeWorkbench.sync();
  }

  function abortNodeScopedRequests() {
    nodeEpoch++;
    try { nodeAbortCtl.abort(); } catch (e) {}
    nodeAbortCtl = new AbortController();
    if (healthBgTimer) { clearTimeout(healthBgTimer); healthBgTimer = null; }
    if (preloadPumpTimer) { clearTimeout(preloadPumpTimer); preloadPumpTimer = null; }
    if (deferredRenderGroupsTimer) { clearTimeout(deferredRenderGroupsTimer); deferredRenderGroupsTimer = null; }
    deferredRenderGroupsPending = false;
    if (fileSearchTimer) { clearTimeout(fileSearchTimer); fileSearchTimer = null; }
    if (wsSearchDeb) { clearTimeout(wsSearchDeb); wsSearchDeb = null; }
    for (const ent of listInflightMap.values()) {
      try { ent.abortCtl.abort(); } catch (e) {}
    }
    listInflightMap.clear();
    for (const rec of liveSyncState.values()) {
      rec.syncing = false;
    }
    if (convAbortCtl) { try { convAbortCtl.abort(); } catch (e) {} convAbortCtl = null; }
    if (wsAbortCtl) { try { wsAbortCtl.abort(); } catch (e) {} wsAbortCtl = null; }
    for (const ctl of quotaInflightByKey.values()) { try { ctl.abort(); } catch (e) {} }
    quotaInflightByKey.clear();
    preloadQueue.length = 0;
    const prefix = (curNode || 'local') + '|';
    for (const [k, ent] of inflightTranscriptMap.entries()) {
      if (!k.startsWith(prefix)) {
        try { ent.abortCtl.abort(); } catch (e) {}
        inflightTranscriptMap.delete(k);
      }
    }
  }

  function renderMirrorBadgeForBucket(bucket) {
    const mb = document.getElementById('mirrorBadge');
    if (!mb) return;
    if (!bucket || curNode === 'local' || (!bucket.mirrored && !bucket.fromIdb)) {
      mb.innerHTML = '';
      mb.classList.remove('on');
      return;
    }
    const storeKey = listStoreKey(curNode, curTab, showArchived);
    const rec = getLiveSyncRec(storeKey);
    const ageS = bucket.mirrored
      ? Math.max(0, Number(bucket.mirrored.age_s || 0))
      : Math.max(0, Math.floor((Date.now() - Number(bucket.fetchedAt || Date.now())) / 1000));
    const isSyncing = !!rec.syncing || !!(bucket.mirrored && bucket.mirrored.refreshing);
    const hadFail = !!(rec.lastLiveFailAt && rec.lastLiveFailAt > rec.lastLiveOkAt);
    if (ageS < 60 && !hadFail) {
      mb.innerHTML = '';
      mb.classList.remove('on');
      return;
    }
    const ageLabel = ageS < 60
      ? '刚刚'
      : (ageS < 3600 ? `${Math.floor(ageS / 60)}分前` : `${Math.floor(ageS / 3600)}小时前`);
    if (isSyncing) {
      mb.innerHTML = `<span class="dd-opt-row"><span class="mirror-spin">${ICON_SPIN}</span><span>快照 · ${ageLabel} · 同步中</span></span>`;
    } else {
      mb.innerHTML = `<span class="dd-opt-row"><span>${hadFail ? '远端较慢 · 快照' : '快照'} · ${ageLabel}</span></span><span class="mirror-act" title="立即同步">${ICON_REFRESH_SM}</span>`;
    }
    mb.classList.add('on');
  }

  function maybeScheduleLiveRevalidate(nodeId, targetTab, archFlag, bucket, bypassCooldown = false) {
    if (!nodeId || nodeId === 'local' || archFlag || !bucket) return false;
    if (!bucket.mirrored && !bucket.fromIdb) return false;
    if (!AGENTS[targetTab] || !AGENTS[targetTab].sessions) return false;
    const storeKey = listStoreKey(nodeId, targetTab, archFlag);
    const rec = getLiveSyncRec(storeKey);
    const now = Date.now();
    if (!bypassCooldown) {
      if (rec.syncing) return false;
      if (now - rec.lastLiveOkAt < 25000) return false;
      if (now - rec.lastLiveFailAt < 30000) return false;
    }
    rec.syncing = true;
    if (nodeId === curNode && targetTab === curTab && archFlag === showArchived) {
      renderMirrorBadgeForBucket(bucket);
    }
    loadList({
      tab: targetTab,
      nodeId,
      archived: archFlag,
      silent: true,
      fresh: true,
      priority: 'low',
      bypassCooldown,
      _revalidatingMirror: true,
    });
    return true;
  }

  async function hydrateBucketFromIDB(nodeId, tab, archived, epochSnap = nodeEpoch, opt = {}) {
    if (!window.BridgeIDB) return null;
    try {
      const cached = await BridgeIDB.getSessions(nodeId, tab, archived);
      if (!cached || !cached.sessions) return null;
      if (epochSnap !== nodeEpoch || nodeId !== curNode || tab !== curTab || archived !== showArchived) return null;
      const curBucket = getSessionBucket(tab, nodeId, archived);
      if (curBucket) return curBucket;
      const ageS = Math.max(0, Math.floor((Date.now() - Number(cached.ts || Date.now())) / 1000));
      const mir = nodeId !== 'local'
        ? (cached.mirrored ? { ...cached.mirrored, age_s: Math.max(ageS, Number(cached.mirrored.age_s || 0)) } : { age_s: ageS, stale: ageS > 600 })
        : null;
      const bucket = applySessionPayloadToCache(nodeId, tab, archived, cached.sessions, cached.projects || [], {
        ver: cached.ver || '',
        mirrored: mir,
        fromIdb: true,
        fetchedAt: cached.ts || 0,
      });
      renderGroups();
      if (!opt.skipRevalidate && nodeId !== 'local') {
        maybeScheduleLiveRevalidate(nodeId, tab, archived, bucket, false);
      }
      return bucket;
    } catch (e) {
      return null;
    }
  }

  function performNodeSwitch(nextNode, opt = {}) {
    if (!validTargetNode(nextNode)) return;
    if (cur && !editingQueueId) saveDraft();
    if (typeof releaseEditingQueueBeforeLeave === 'function') releaseEditingQueueBeforeLeave();
    closeSse();
    if (wsDrawerOpen) toggleWsDrawer(false);
    curNode = nextNode;
    localStorage.setItem('bridge_node', curNode);
    abortNodeScopedRequests();

    rttEma = 0; netFails = 0; weakNetUntil = 0;
    if (!opt.keepArchived) showArchived = false;
    webMode = false;

    if (opt.targetTab && AGENTS[opt.targetTab]) {
      curTab = opt.targetTab;
      document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
      document.getElementById('tab-' + curTab)?.classList.add('active');
    }

    cur = opt.targetSid || '';
    resetActiveChatTransientState();
    msgData = []; msgCount = 12; fetchLimit = 12; msgSignature = '';
    const msgListEl = document.getElementById('msgList');
    if (msgListEl) msgListEl.innerHTML = cur ? '<div class="side-empty">载入对话中…</div>' : '';
    const convHost = document.getElementById('convCardsHost');
    if (convHost) convHost.replaceChildren();

    renderMirrorBadgeForBucket(null);
    renderAllQuotaRings();

    syncNodeTriggerUI();
    syncArchUI();
    syncAgentTabsUI({ silentBoot: true });
    syncLayoutState();
    syncClientLaunchUI();
    syncAgentTabStates();

    if (!opt.skipHistoryPush) {
      pushNavState(buildHash(curTab, cur, curNode), '', false);
    }

    const existing = getSessionBucket(curTab, curNode, showArchived);
    window.BridgeInbox?.refresh();
    window.BridgeRemote?.changed();
    renderGroups();

    if (opt.skipAutoFetch) return null;

    const epochSnap = nodeEpoch;
    const targetNodeSnap = curNode;
    const targetTabSnap = curTab;
    const archSnap = showArchived;
    if (!existing) {
      hydrateBucketFromIDB(targetNodeSnap, targetTabSnap, archSnap, epochSnap);
    }

    const existingFreshLive = Boolean(
      existing && !existing.fromIdb && !existing.mirrored &&
      (Date.now() - Number(existing.fetchedAt || 0)) < 15000
    );
    let pList;
    if (existingFreshLive) {
      pList = Promise.resolve();
    } else {
      pList = loadList({
        tab: targetTabSnap,
        nodeId: targetNodeSnap,
        archived: archSnap,
        silent: !!existing,
        fresh: false,
        priority: 'high',
        expandActive: !!cur,
      });
      if (existing && (existing.mirrored || existing.fromIdb) && targetNodeSnap !== 'local') {
        maybeScheduleLiveRevalidate(targetNodeSnap, targetTabSnap, archSnap, existing, false);
      }
    }

    pList.then(() => {
      if (epochSnap !== nodeEpoch || targetNodeSnap !== curNode) return;
      if (targetTabSnap === curTab && tabSupportsQuota(curTab)) loadQuota();
      if (cur) ensureModelCatalog(targetNodeSnap, targetTabSnap);
      setTimeout(() => {
        if (epochSnap !== nodeEpoch || targetNodeSnap !== curNode) return;
        checkAllHealth({ respectCooldown: true, preferTab: targetTabSnap });
        getInstalledAgents(targetNodeSnap).filter((t) => t !== targetTabSnap).forEach((t) => {
          if (!getSessionBucket(t, targetNodeSnap, false)) {
            loadList({ tab: t, nodeId: targetNodeSnap, archived: false, silent: true, fresh: false, priority: 'low' });
          }
        });
      }, targetNodeSnap === 'local' ? 20 : 120);
    }).catch(() => {});
    return pList;
  }

  window.switchNode = function (id) {
    if (!id || id === curNode) return;
    performNodeSwitch(id);
  };

  // ---------- 7. Unread Tracking & Health ----------
  const READ_KEY = 'bridge_read_v1';
  let readMap = {};
  try { readMap = JSON.parse(localStorage.getItem(READ_KEY) || '{}'); } catch (e) {}
  function effectiveSessionLive(s) {
    if (!s) return '';
    if (s.id === cur && curLive) return curLive;
    return s.live || '';
  }
  function saveRead() { try { localStorage.setItem(READ_KEY, JSON.stringify(readMap)); } catch (e) {} }
  const readKey = (id, tab=curTab, node=curNode) => JSON.stringify([node,tab,id]);
  function isUnread(s, source) {
    const tab = typeof source==='string' ? source : curTab;
    if (!s || !s.id || (tab===curTab && s.id === cur)) return false;
    const lv = effectiveSessionLive(s);
    if (isSessionRunningState(lv) || lv === 'interrupted') return false;
    const r = readMap[readKey(s.id,tab)];
    return r != null && (s.lastMsgTs || 0) > r;
  }
  function markRead(id, ts) {
    if (!id || historyPage || document.hidden || webMode || window.BridgeFlow?.restoring()) return;
    id = readKey(id);
    if (!ts) ts = Date.now();
    if (!readMap[id] || ts > readMap[id]) { readMap[id] = ts; saveRead(); }
    else if (readMap[id] == null) { readMap[id] = ts; saveRead(); }
    updateTabUnreadDots();
  }
  function computeAgentTabState(tab, nodeId = curNode) {
    const name = (AGENTS[tab] && AGENTS[tab].name) || tab;
    const nodeOffline = !!window.BridgeRemote?.isOffline(nodeId);
    const st = getClientState(tab, nodeId);
    const busy = launchingClients.has(`${nodeId}|${tab}`);
    if (nodeOffline) {
      return { kind: 'offline', hardStopped: false, title: `${name} · 节点已离线` };
    }
    if (st.probed && (st.probeError || (!st.ok && st.clientRunning && st.state !== 'needs_login'))) {
      return { kind: 'offline', hardStopped: false, title: st.detailTitle || `${name} · 已掉线或连接异常` };
    }
    if (busy) {
      return { kind: 'launching', hardStopped: false, title: `${name} · 正在启动客户端…` };
    }
    if (st.probed && !st.ok && !st.clientRunning) {
      return { kind: 'stopped', hardStopped: true, title: `${name} · 客户端未在运行（可点击启动）` };
    }
    if (nodeId === curNode && hasRunningInTab(tab, nodeId)) {
      return { kind: 'running', hardStopped: false, title: `${name} · 正在执行任务` };
    }
    if ((st.probed && st.state === 'needs_login') || (nodeId === curNode && hasInterruptedInTab(tab, nodeId))) {
      return {
        kind: 'attention',
        hardStopped: false,
        title: st.state === 'needs_login' ? `${name} · 请在客户端完成登录` : `${name} · 有会话中断待恢复`,
      };
    }
    const d = nodeId === curNode ? getSessionBucket(tab, nodeId, false) : null;
    if (tab !== curTab && d && Array.isArray(d.all) && d.all.some(s=>isUnread(s,tab))) {
      return { kind: 'unread', hardStopped: false, title: `${name} · 有未读新回复` };
    }
    if (st.probed && st.ok && !st.clientRunning) {
      return { kind: 'stopped', hardStopped: false, title: `${name} · 桌面客户端未启动（CLI 可用）` };
    }
    return { kind: 'idle', hardStopped: false, title: name };
  }

  function isAgentVisibleInBar(tab, nodeId = curNode) {
    if (!isAgentInstalled(tab, nodeId)) return false;
    const key = `${nodeId}|${tab}`;
    if (launchingClients.has(key) || (recentlyLaunchedUntil.get(key) || 0) > Date.now()) return true;
    const st = getClientState(tab, nodeId);
    if (!st.probed) {
      return hasKnownRunningSnapshot(nodeId) ? getPersistedClientRunning(tab, nodeId) : false;
    }
    if (st.probeError && nodeId !== 'local') return true;
    return Boolean(st.clientRunning || (st.ok && !st.canLaunch));
  }
  function getVisibleBarAgents(nodeId = curNode) {
    return getInstalledAgents(nodeId).filter((t) => isAgentVisibleInBar(t, nodeId));
  }

  function syncAgentTabStates() {
    window.BridgeWorkbench.sync();
    AGENT_KEYS.forEach((t) => {
      const tabBtn = document.getElementById('tab-' + t);
      const badge = document.getElementById('dot-' + t);
      if (!badge) return;
      if (!isAgentInstalled(t)) {
        badge.className = 'tab-status';
        badge.innerHTML = '';
        if (tabBtn) tabBtn.classList.remove('st-offline', 'st-stopped-hard');
        return;
      }
      const s = computeAgentTabState(t, curNode);
      const qTip = getQuotaTooltipForTab(t, curNode);
      badge.className = 'tab-status' + (s.kind !== 'idle' ? ' ' + s.kind : '');
      badge.innerHTML = s.kind === 'offline' ? BADGE_SVG_OFFLINE : (s.kind === 'attention' ? BADGE_SVG_ATTN : '');
      if (tabBtn) {
        tabBtn.classList.toggle('st-offline', s.kind === 'offline');
        tabBtn.classList.toggle('st-stopped-hard', s.kind === 'stopped' && !!s.hardStopped);
        tabBtn.title = qTip ? `${s.title}\n${qTip}` : s.title;
      }
    });
  }

  function updateTabUnreadDots() {
    syncAgentTabStates();
  }

  function renderZeroAgentCardsHtml() {
    const installed = getInstalledAgents();
    if (!installed.length) return '';
    return installed.map((t) => {
      const st = getClientState(t, curNode);
      const busy = launchingClients.has(`${curNode}|${t}`);
      const sub = busy ? '正在启动客户端…' : (st.state === 'needs_login' ? '已运行，待完成登录' : '客户端未启动');
      const ico = busy ? ICON_SPIN : ICON_PLAY;
      const tip = busy ? '启动中…' : `启动 ${AGENTS[t].name}`;
      return `<div class="ag-card" role="button" tabindex="0" onclick="launchAgentClient('${t}',{btn:this.querySelector('.ag-card-btn'),switchAfter:true})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();launchAgentClient('${t}',{btn:this.querySelector('.ag-card-btn'),switchAfter:true});}">` +
        `<div class="ag-card-left">${agentBrandLogo(t)}<div class="ag-card-meta"><span class="ag-card-title">${esc(AGENTS[t].name)}</span><span class="ag-card-sub">${esc(sub)}</span></div></div>` +
        `<button type="button" class="icon-btn tonal ag-card-btn${busy ? ' spinning' : ''}" ${busy ? 'disabled' : ''} title="${esc(tip)}" aria-label="${esc(tip)}" onclick="event.stopPropagation();launchAgentClient('${t}',{btn:this,switchAfter:true})">${ico}</button>` +
        `</div>`;
    }).join('');
  }

  function renderZeroAgentGuideHtml() {
    const installed = getInstalledAgents();
    if (!installed.length) return '<div class="side-empty">当前节点未检测到已安装的本地 Agent</div>';
    return `<div class="agent-guide" id="zeroAgentGuide">` +
      `<div class="ag-hero">` +
      `<div class="ag-hero-ico">${ICON_EXEC}</div>` +
      `<div class="ag-hero-title">暂无运行中的 Agent</div>` +
      `<div class="ag-hero-sub">点击下方任意客户端卡片启动后，将自动进入对话与额度监控</div>` +
      `</div>` +
      `<div class="ag-cards">${renderZeroAgentCardsHtml()}</div>` +
      `</div>`;
  }

  window.openZeroAgentGuide = function () {
    closePopMenus();
    ['cmdPalette', 'newChatModal'].forEach(closeModal);
    webMode = false;
    cur = '';
    if (showArchived) {
      showArchived = false;
      syncArchUI();
    }
    resetActiveChatTransientState();
    syncLayoutState();
    syncAgentTabsUI();
    renderGroups();
    ['zeroAgentGuide', 'emptyPane'].forEach((id) => {
      const root = document.getElementById(id);
      const target = id === 'emptyPane' && root ? root.querySelector('.empty-guide-grid') : root;
      if (target) {
        target.classList.remove('pulse-guide');
        void target.offsetWidth;
        target.classList.add('pulse-guide');
        setTimeout(() => target.classList.remove('pulse-guide'), 950);
      }
    });
  };

  function syncEmptyPaneZeroGuide() {
    const ep = document.getElementById('emptyPane');
    if (!ep) return;
    if (!defaultEmptyPaneHtml) defaultEmptyPaneHtml = ep.innerHTML;
    const installed = getInstalledAgents();
    const visible = getVisibleBarAgents();
    if (hasKnownRunningSnapshot(curNode) && installed.length > 0 && visible.length === 0) {
      ep.dataset.zeroGuide = '1';
      ep.innerHTML =
        `<button type="button" class="icon-btn side-expand-btn desktop-only" style="position:absolute;top:14px;left:16px" title="展开侧边栏" onclick="toggleSidebarCollapsed(false)">` +
        `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><line x1="9" y1="3" x2="9" y2="21"/><polyline points="13 9 16 12 13 15"/></svg></button>` +
        `<div class="empty-logo">${ICON_THOUGHT}</div>` +
        `<h1 class="empty-title">请先启动 Agent 客户端</h1>` +
        `<p class="empty-sub">当前节点暂无运行中的 Agent，点击下方任意客户端立即启动并接管会话</p>` +
        `<div class="empty-guide-grid">${renderZeroAgentCardsHtml()}</div>`;
    } else if (ep.dataset.zeroGuide === '1') {
      delete ep.dataset.zeroGuide;
      ep.innerHTML = defaultEmptyPaneHtml;
    }
  }

  function renderSideMorePopHtml(inSheet = false) {
    const item = inSheet
      ? (opt) => UI.sheetItem({ ...opt, chevron: false, onclick: "closeSheet('mobileSheet');" + opt.onclick })
      : UI.menuItem;
    const hasUpd = document.getElementById('updateDot')?.classList.contains('on');
    const dark = UI.theme.get() === 'dark';
    const entry = (icon,label,act) => item({iconHtml:UI.icon(icon,{size:18}),label,checkIcon:false,onclick:'closePopMenus();'+act});
    let html = entry('pulse','设备与连接诊断',"BridgeRemote.open('network')") +
      entry('tool','Agent 管理','BridgeWorkbench.openScope(true)') +
      entry('bell','通知与免打扰',"openEventsModal('notify')") + UI.menuDivider('side') +
      entry(dark ? 'sun' : 'moon','外观','BridgeWorkbench.appearance()');
    html += item({
      iconHtml: ICON_DL,
      label: '版本与自动更新',
      checkIcon: false,
      trailingHtml: hasUpd ? '<span class="sm-upd-badge" title="发现可用更新"></span>' : '',
      onclick: 'closePopMenus();openUpdateModal()',
    });
    return html;
  }

  window.pickSideMoreLaunch = function (tab, btn) {
    closePopMenus();
    closeSheet('mobileSheet');
    launchAgentClient(tab, { btn, switchAfter: true });
  };

  function syncNewChatAgentSelect(forcedAgent = '') {
    const sel = document.getElementById('ncAgent');
    if (!sel) return [];
    const target = document.getElementById('ncNode')?.value || curNode;
    const visible = getVisibleBarAgents(target);
    const installed = getInstalledAgents(target);
    const list = visible.length ? visible : (installed.length ? installed : AGENT_KEYS);
    const prevVal = sel.value;
    sel.innerHTML = list.map((t) => `<option value="${t}">${esc(AGENTS[t].name)}</option>`).join('');
    sel.value = (forcedAgent && list.includes(forcedAgent))
      ? forcedAgent
      : (list.includes(prevVal) ? prevVal : (list.includes(curTab) ? curTab : list[0]));
    const field = sel.closest('.ab-field');
    if (field) field.style.display = '';
    return list;
  }

  function syncAgentTabsUI(opt = {}) {
    const installed = getInstalledAgents();
    const visible = getVisibleBarAgents();
    AGENT_KEYS.forEach((t) => {
      const tabBtn = document.getElementById('tab-' + t);
      if (tabBtn) tabBtn.style.display = visible.includes(t) ? '' : 'none';
    });
    const tabsWrap = document.getElementById('agentTabsBar') || document.querySelector('.agent-tabs');
    if (tabsWrap) {
      tabsWrap.style.display = visible.length === 0 ? 'none' : '';
      tabsWrap.classList.toggle('single-agent', visible.length === 1);
    }
    const smp = document.getElementById('sideMorePop');
    if (smp && smp.classList.contains('on')) smp.innerHTML = renderSideMorePopHtml();
    syncNewChatAgentSelect();
    updateTabUnreadDots();
    syncClientLaunchUI();
    syncEmptyPaneZeroGuide();
    renderAllQuotaRings();

    if (!installed.length || !visible.length) {
      renderGroups();
      return;
    }
    if (!visible.includes(curTab) && (opt.forceSwitch || !cur)) {
      const nextTab = visible[0];
      // Health responses may arrive after a web app is already on screen.
      // Keep the background agent selection valid without leaving that app.
      if (opt.silentBoot || webMode) {
        curTab = nextTab;
        document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
        document.getElementById('tab-' + nextTab)?.classList.add('active');
        if (!webMode) replaceNavState(buildHash(curTab, cur, curNode));
        syncClientLaunchUI();
      } else {
        switchTab(nextTab);
      }
    }
  }

  function syncClientLaunchUI() {
    const bar = document.getElementById('clientLaunchBar');
    if (!bar) return;
    const visible = getVisibleBarAgents();
    if (!visible.length) {
      bar.classList.remove('on');
      return;
    }
    const tab = curTab;
    const st = getClientState(tab, curNode);
    const key = `${curNode}|${tab}`;
    const busy = launchingClients.has(key);
    const installed = isAgentInstalled(tab, curNode);
    const show = !!(installed && ((st.probed && !st.clientRunning && st.canLaunch) || busy));
    bar.classList.toggle('on', show);
    if (!show) return;
    const logoEl = document.getElementById('clientLaunchLogo');
    const txtEl = document.getElementById('clientLaunchText');
    const btn = document.getElementById('clientLaunchBtn');
    if (logoEl) logoEl.innerHTML = agentBrandLogo(tab);
    if (txtEl) txtEl.textContent = busy ? '启动中…' : (st.state === 'needs_login' ? '待登录' : '未启动');
    if (btn) {
      btn.disabled = busy;
      btn.classList.toggle('spinning', busy);
      btn.innerHTML = busy ? ICON_SPIN : ICON_PLAY;
      const lbl = `启动 ${(AGENTS[tab] && AGENTS[tab].name) || tab} 客户端`;
      btn.title = lbl;
      btn.setAttribute('aria-label', lbl);
    }
  }

  window.launchAgentClient = async function (targetTab, opt = {}) {
    const tab = targetTab && AGENTS[targetTab] ? targetTab : curTab;
    const targetNode = opt.nodeId || curNode;
    if (!AGENTS[tab]) return;
    const key = `${targetNode}|${tab}`;
    if (launchingClients.has(key)) return;
    launchingClients.add(key);
    const btn = opt.btn || null;
    const prevHtml = btn ? btn.innerHTML : '';
    if (btn) {
      btn.disabled = true;
      btn.classList.add('spinning');
      btn.innerHTML = ICON_SPIN;
    }
    if (targetNode === curNode) {
      syncAgentTabsUI();
    }
    toast(`正在启动 ${AGENTS[tab].name}…`);
    try {
      const j = await api('/api/client/launch', {
        nodeId: targetNode,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tab }),
      });
      if (j && j.ok) {
        if (j.launched && !j.clientRunning) {
          recentlyLaunchedUntil.set(key, Date.now() + 9000);
        } else {
          recentlyLaunchedUntil.delete(key);
        }
        setClientState(targetNode, tab, {
          clientRunning: !!(j.clientRunning || j.launched),
          ok: typeof j.ready === 'boolean' ? j.ready : getClientState(tab, targetNode).ok,
          state: j.state || getClientState(tab, targetNode).state,
          probeError: false,
          detailTitle: '',
          probed: true,
        });
        if (targetNode === curNode) {
          await checkAllHealth();
          if (opt.switchAfter && isAgentVisibleInBar(tab, targetNode) && tab !== curTab) {
            switchTab(tab);
          } else {
            syncAgentTabsUI();
          }
          await loadList({ tab, force: true });
          if (tabSupportsQuota(tab)) loadQuota(false, tab);
        }
        if (typeof opt.onReady === 'function') {
          try { await opt.onReady(j); } catch (e) {}
        }
        toast(j.alreadyRunning
          ? `${AGENTS[tab].name} 已在运行`
          : (j.ready ? `${AGENTS[tab].name} 已启动就绪` : `已拉起 ${AGENTS[tab].name}，正在初始化…`));
        if (!j.ready) {
          [1800, 4200, 8000].forEach((delay) => {
            setTimeout(async () => {
              if (targetNode !== curNode) return;
              const curSt = getClientState(tab, targetNode);
              if (curSt.clientRunning && curSt.ok) return;
              await checkAllHealth();
              const afterSt = getClientState(tab, targetNode);
              if (afterSt.clientRunning && tab === curTab) {
                await loadList({ tab, silent: true, force: true });
              }
            }, delay);
          });
        }
      } else {
        recentlyLaunchedUntil.delete(key);
        toast('启动失败：' + ((j && j.error) || '未知错误'));
      }
    } catch (e) {
      recentlyLaunchedUntil.delete(key);
      toast('启动客户端请求异常');
    } finally {
      launchingClients.delete(key);
      if (btn && btn.isConnected) {
        btn.disabled = false;
        btn.classList.remove('spinning');
        btn.innerHTML = prevHtml || ICON_PLAY;
      }
      if (targetNode === curNode) {
        syncAgentTabsUI();
      }
    }
  };

  async function checkAllHealth(opt = {}) {
    const nodeSnap = curNode;
    const epochSnap = nodeEpoch;
    const ttl = nodeSnap === 'local' ? 20000 : 45000;
    const lastTs = lastHealthProbeAtByNode.get(nodeSnap) || 0;
    if (opt.respectCooldown && lastTs && (Date.now() - lastTs) < ttl) {
      syncAgentTabsUI();
      return;
    }
    const sig = nodeAbortCtl.signal;
    const prefer = opt.preferTab || curTab;
    const order = [prefer].concat(AGENT_KEYS.filter((t) => t !== prefer));
    const probeOne = async (t) => {
      let ok = false, installed = isAgentInstalled(t, nodeSnap);
      let clientRunning = true, canLaunch = false, stateStr = '', probeError = false, detailTitle = '';
      try {
        const j = await api(AGENTS[t].health, { nodeId: nodeSnap, signal: sig });
        if (epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
        if (typeof j.installed === 'boolean') {
          installed = j.installed;
        } else if (t === 'workbuddy') {
          installed = j.state !== 'not_installed';
        } else if (j.ok) {
          installed = true;
        } else {
          const errTxt = String(j.error || '');
          const b = getSessionBucket(t, nodeSnap, false);
          const hasCachedList = !!(b && b.all && b.all.length);
          if (/未安装|未找到官方 Antigravity CLI|未发现 Codex CLI 或数据文件/i.test(errTxt) && !hasCachedList) {
            installed = false;
          }
        }
        setAgentInstalled(nodeSnap, t, installed);
        stateStr = j.state || '';
        const errCode = (j.err && j.err.code) || '';
        probeError = errCode === 'NODE_UNREACHABLE' || errCode === 'UPSTREAM_TIMEOUT';
        if (t === 'workbuddy') {
          ok = j.state === 'ready';
          clientRunning = typeof j.clientRunning === 'boolean'
            ? j.clientRunning
            : (typeof j.running === 'boolean' ? j.running : ok);
          canLaunch = typeof j.canLaunch === 'boolean' ? j.canLaunch : !!installed;
          if (!ok && clientRunning && stateStr !== 'needs_login') {
            detailTitle = `${AGENTS[t].name} · 通道暂不可用`;
          }
        } else {
          ok = !!j.ok;
          clientRunning = typeof j.clientRunning === 'boolean' ? j.clientRunning : ok;
          canLaunch = typeof j.canLaunch === 'boolean' ? j.canLaunch : false;
          if (probeError) {
            detailTitle = `${AGENTS[t].name} · ${(j.err && j.err.title) || j.error || '节点不可达'}`;
          } else if (!ok && clientRunning) {
            detailTitle = `${AGENTS[t].name} · ${j.error || '服务异常'}`;
          }
        }
        setClientState(nodeSnap, t, { ok, installed, clientRunning, canLaunch, state: stateStr, probeError, detailTitle, probed: true });
      } catch (e) {
        if ((e && e.name === 'AbortError') || epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
        setClientState(nodeSnap, t, {
          ok: false,
          probeError: true,
          detailTitle: `${AGENTS[t].name} · 连接中断或探测超时`,
          probed: true,
        });
      }
    };
    if (nodeSnap !== 'local') {
      await probeOne(order[0]);
      if (epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
      await Promise.all(order.slice(1).map(probeOne));
    } else {
      await Promise.all(order.map(probeOne));
    }
    if (epochSnap === nodeEpoch && nodeSnap === curNode) {
      lastHealthProbeAtByNode.set(nodeSnap, Date.now());
      syncAgentTabsUI();
      loadAllVisibleQuotas();
    }
  }

  async function checkAdminStatus() {
    try {
      const st = await fetch('/api/admin/status').then((r) => r.json());
      const bar = document.getElementById('drainBanner');
      if (bar) {
        const pend = !!(st && st.restart && st.restart.pending);
        const waitUpd = !!(st && st.update && st.update.state === 'waiting_idle');
        bar.classList.toggle('on', pend || waitUpd);
        bar.style.cursor = waitUpd && !pend ? 'pointer' : '';
        bar.onclick = waitUpd && !pend ? () => openUpdateModal() : null;
        if (pend) {
          const n = (st.active_turns || []).length;
          const msg = n > 0
            ? `新版本部署已就绪，正在等待当前 ${n} 个活跃回复完成后自动热重启…`
            : '服务正在执行热重启，将在 1 秒内自动重连…';
          bar.innerHTML = `${ICON_CLOCK_SM}<span>${esc(msg)}</span>`;
        } else if (waitUpd) {
          const u = st.update;
          const cnt = Number(u.waitingCount || 0);
          const tv = u.targetVersion || u.latestVersion || '';
          const msg = cnt > 0
            ? `新版本 ${tv ? 'v' + tv + ' ' : ''}已校验就绪，正在避让当前 ${cnt} 个活跃任务（全部完成后自动热更新）`
            : `新版本 ${tv ? 'v' + tv + ' ' : ''}已就绪，将在空闲确认后自动热更新…`;
          bar.innerHTML = `<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg><span>${esc(msg)}</span>`;
        }
      }
      if (st && st.update && window.BridgeUpdater) {
        BridgeUpdater.syncDot(!!(st.update.updateAvailable || st.update.state === 'waiting_idle'));
      }
    } catch (e) {}
  }

  function syncArchUI() {
    const bar = document.getElementById('archBar');
    if (bar) bar.classList.toggle('on', !!showArchived);
  }

  // ---------- 8. Session List & Node-Scoped SWR Store ----------
  window.toggleArchivedFilter = function () {
    showArchived = !showArchived;
    syncArchUI();
    const existingArch = getSessionBucket(curTab, curNode, showArchived);
    renderMirrorBadgeForBucket(existingArch);
    renderGroups();
    if (!existingArch) hydrateBucketFromIDB(curNode, curTab, showArchived, nodeEpoch);
    loadList({ tab: curTab, nodeId: curNode, archived: showArchived, silent: !!existingArch, force: !existingArch });
  };

  function sessionItemHtml(s) {
    const lv = effectiveSessionLive(s);
    const isRun = isSessionRunningState(lv);
    const isInt = !isRun && lv === 'interrupted';
    const unread = (!isRun && !isInt) && isUnread(s);
    const activeCls = (s.id === cur && !webMode ? ' active' : '') + (unread ? ' unread' : '');
    const dot = unread ? '<span class="udot" title="有未读回复"></span>' : '';
    const stateDot = isRun
      ? '<span class="s-run-dot" title="运行中"></span>'
      : (isInt ? `<span class="s-int-dot" title="${esc(s.interruptedReason || '待恢复')}"></span>` : '');
    const rt = relTime(s.lastMsgTs, s.lm);
    const cached = isRun && hotTranscriptCache.get(transcriptCacheKey(curNode,curTab,s.id));
    const origin = s.liveSource || (s.id === cur ? curLiveSource : cached?.liveSource);
    const runningLabel = origin === 'desktop' ? '桌面执行中' : origin === 'bridge' ? '桥接执行中' : '运行中';
    const queued = s.queuedMessages ?? (s.id === cur ? curQueuedMsgs : cached?.queuedMessages);
    const progressNote = queued?.length ? '已有排队消息' : s.lastProgressTs ? relTime(s.lastProgressTs, '') : '';
    const statusHint = window.BridgeInbox?.hint(curNode, curTab, s.id) ||
      (isRun ? [runningLabel,progressNote].filter(Boolean).join(' · ')
      : isInt ? s.interruptedReason || '等待处理' : window.BridgeFlow?.awaiting(curNode, curTab, s.id) ? '可验收' : '');
    const subline = statusHint || (unread ? '有新回复' : (s.projectName || s.project || (s.archived?'已归档':AGENTS[curTab].name)));
    return `<div class="session-item${activeCls}" data-sid="${esc(s.id)}" data-pinned="${s.pinned ? '1' : '0'}" data-arch="${s.archived ? '1' : '0'}">
      <button type="button" class="s-open" title="${esc(s.title)}" onclick="selectSession(this.parentElement.dataset.sid)">
        ${agentBrandLogo(curTab)}
        <span class="s-main"><span class="s-title">${esc(s.title || '未命名会话')}</span><small class="rm-session-note${isInt?' attention':''}">${esc(subline)}</small></span>
        <span class="s-tail"><span class="s-time">${esc(rt || '')}</span>${stateDot || dot}</span>
      </button>
      <button type="button" class="s-more-btn" ${isDotMain(s.id) ? 'hidden' : ''} title="会话操作" aria-label="${esc(s.title)}的会话操作" onclick="openSessionActionSheet(this.parentElement.dataset.sid)">${ICON_MORE_H}</button>
    </div>`;
  }

  function getGroupItems(key, bucket = getSessionBucket(curTab, curNode, showArchived)) {
    if (!bucket || !key) return [];
    if (key === 'pinned') return bucket.pinned || [];
    if (key === 'none') return bucket.noProj || [];
    if (key.startsWith('p_')) return (bucket.byProject && bucket.byProject[key.slice(2)]) || [];
    return [];
  }

  function groupSectionHtml(key, label, iconType, items) {
    if (!items || !items.length) return '';
    const open = !!gs()[key];
    const lim = gl()[key] || 5;
    const shown = BridgeFlow.sort(items).slice(0, lim);
    const rest = items.length - shown.length;
    const more = rest > 0 ? `<div class="more-row"><button type="button" title="还有 ${rest} 条会话" onclick="groupMore('${esc(key)}')">显示更多</button></div>` : '';
    const hasRun = !open && items.some((s) => isSessionRunningState(effectiveSessionLive(s)));
    const hasInt = !open && !hasRun && items.some((s) => effectiveSessionLive(s) === 'interrupted');
    const hasUnread = items.some(isUnread);
    const showHeaderUnread = !open && !hasRun && !hasInt && hasUnread;
    const gdot = hasRun
      ? '<span class="s-run-dot" title="该分组有运行中会话"></span>'
      : (hasInt
        ? '<span class="s-int-dot" title="该分组有会话待恢复"></span>'
        : (showHeaderUnread ? '<span class="udot" title="该分组有未读回复"></span>' : ''));
    const ico = iconType === 'pin'
      ? `<span class="group-icon">${ICON_PIN_GROUP}</span>`
      : (iconType === 'project'
        ? `<span class="group-icon">${open ? ICON_FOLDER_OPEN : ICON_FOLDER_CLOSED}</span>`
        : `<span class="group-icon">${ICON_INBOX_GROUP}</span>`);
    const actsHtml =
      (hasUnread ? `<button type="button" class="group-act-btn" title="全部标为已读" aria-label="将${esc(label)}全部标为已读" onclick="event.stopPropagation();const h=this.closest('[data-gkey]');markGroupAllRead(h.dataset.gkey,h.dataset.glabel)">${ICON_CHECK_ALL}</button>` : '') +
      (iconType === 'project' && key.startsWith('p_') ? `<button type="button" class="group-act-btn" title="在此项目新建对话" aria-label="新建对话" onclick="event.stopPropagation();openNewChatForProject(this.closest('[data-gkey]').dataset.gkey.slice(2))">${ICON_PLUS_SM}</button>` : '');
    const body = open ? `<div class="group-body">${shown.map(sessionItemHtml).join('')}${more}</div>` : '';
    return `<div class="group${open ? ' open' : ''}">
      <div class="group-header${showHeaderUnread ? ' has-unread' : ''}" data-gkey="${esc(key)}" data-glabel="${esc(label)}" data-gtype="${esc(iconType)}" title="点击展开或收起 · 长按全部标为已读" onclick="toggleGroup(this.dataset.gkey)">
        ${ico}
        <span class="group-title" role="button" tabindex="0" aria-expanded="${open}" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();this.click()}">${esc(label)}</span>
        ${actsHtml ? `<span class="group-acts">${actsHtml}</span>` : ''}
        ${gdot}
      </div>
      ${body}
    </div>`;
  }

  window.markGroupAllRead = function (key, label = '') {
    const items = getGroupItems(key);
    if (!items.length) return 0;
    let markedCount = 0;
    const now = Date.now();
    items.forEach((s) => {
      if (!s || !s.id) return;
      if (isUnread(s) || readMap[readKey(s.id)] == null) {
        if (isUnread(s)) markedCount++;
        const nextTs = Math.max(Number(readMap[readKey(s.id)] || 0), Number(s.lastMsgTs || 0), now);
        readMap[readKey(s.id)] = nextTs;
        BridgeFlow.seen(s.id,nextTs);
      }
    });
    saveRead();
    updateTabUnreadDots();
    renderGroups();
    if (markedCount > 0) {
      toast(label ? `已将「${label}」${markedCount} 条会话标为已读` : `已将 ${markedCount} 条会话标为已读`);
    } else {
      toast(label ? `「${label}」暂无未读会话` : '该分组暂无未读会话');
    }
    return markedCount;
  };

  window.openNewChatForProject = function (projId) {
    openNewChatModal({ agent: curTab, projId });
  };

  window.openGroupActionSheet = function (key, label, iconType) {
    const body = document.getElementById('msgActionBody');
    const sheet = document.getElementById('msgActionSheet');
    if (!body || !sheet || !key) return;
    const isOpen = !!gs()[key];
    const items = getGroupItems(key);
    const hasUnread = items.some(isUnread);
    body.innerHTML =
      `<div class="ab-sheet-title">${esc(label || key)}</div>` +
      UI.sheetItem({ id: 'gaMarkRead', iconHtml: ICON_CHECK_ALL, label: hasUnread ? '全部标为已读' : '全部置为已读', chevron: false }) +
      (iconType === 'project' && key.startsWith('p_') ? UI.sheetItem({ id: 'gaNewChat', iconHtml: ICON_PLUS_SM, label: '在此项目新建对话', chevron: false }) : '') +
      UI.sheetItem({ id: 'gaToggle', iconHtml: isOpen ? ICON_FOLDER_CLOSED : ICON_FOLDER_OPEN, label: isOpen ? '收起分组' : '展开分组', chevron: false });
    document.getElementById('gaMarkRead').onclick = () => { closeSheet('msgActionSheet'); markGroupAllRead(key, label); };
    const nc = document.getElementById('gaNewChat');
    if (nc) nc.onclick = () => { closeSheet('msgActionSheet'); openNewChatForProject(key.slice(2)); };
    document.getElementById('gaToggle').onclick = () => { closeSheet('msgActionSheet'); toggleGroup(key); };
    openTrackedSheet('msgActionSheet');
  };

  window.toggleGroup = function (key) {
    if (window._abSuppressGroupClickKey === key && window._abSuppressGroupClickUntil && Date.now() < window._abSuppressGroupClickUntil) {
      window._abSuppressGroupClickKey = '';
      window._abSuppressGroupClickUntil = 0;
      return;
    }
    gs()[key] = !gs()[key];
    BridgeFlow.fold(key,gs()[key]);
    saveGroupState();
    renderGroups();
  };
  window.groupMore = function (key) { gl()[key] = (gl()[key] || 5) + 10; renderGroups(); };

  function ensureActiveGroupExpanded() {
    const d = getSessionBucket(curTab, curNode, showArchived);
    if (!cur || !d) return;
    const reveal = (key, arr) => {
      gs()[key] = true;
      const idx = Array.isArray(arr) ? arr.findIndex((s) => s.id === cur) : -1;
      if (idx >= (gl()[key] || 5)) gl()[key] = Math.ceil((idx + 1) / 10) * 10;
    };
    if (d.pinned && d.pinned.some((s) => s.id === cur)) { reveal('pinned', d.pinned); saveGroupState(); return; }
    for (const p of d.projects) {
      const arr = d.byProject[p.id] || [];
      if (arr.some((s) => s.id === cur)) { reveal('p_' + p.id, arr); saveGroupState(); return; }
    }
    if (d.noProj.some((s) => s.id === cur)) { reveal('none', d.noProj); saveGroupState(); }
  }

  function applySessionPayloadToCache(nodeId, targetTab, archFlag, list, projects, meta = {}) {
    if (targetTab === 'codex' && list.some(s => s.source === 'phd') && !projects?.some(p => p.id === 'phd-dot')) {
      projects = [{id: 'phd-dot', name: 'PHD Dot', readOnly: true}, ...(projects || [])];
    }
    const byProject = {};
    const projIds = new Set((projects || []).map((p) => p.id));
    list.filter((s) => !s.pinned && s.project_id).forEach((s) => {
      if (projIds.has(s.project_id)) (byProject[s.project_id] = byProject[s.project_id] || []).push(s);
    });
    const noProjExtra = list.filter((s) => !s.pinned && s.project_id && !projIds.has(s.project_id));
    const noProjList = list.filter((s) => !s.pinned && !s.project_id).concat(noProjExtra);
    const bucket = {
      all: list,
      projects: projects || [],
      byProject,
      noProj: noProjList,
      pinned: list.filter((s) => s.pinned),
      ver: meta.ver || '',
      mirrored: meta.mirrored || null,
      fromIdb: !!meta.fromIdb,
      fetchedAt: Number(meta.fetchedAt || Date.now()),
    };
    sessionStore.set(listStoreKey(nodeId, targetTab, archFlag), bucket);

    if (!archFlag) {
      const gsTab = gs(targetTab, nodeId);
      let gsChanged = false;
      if (gsTab.pinned === undefined && bucket.pinned.length) { gsTab.pinned = true; gsChanged = true; }
      (projects || []).forEach((p) => {
        const k = 'p_' + p.id;
        if (gsTab[k] === undefined && (byProject[p.id] || []).some((s) => s.live === 'running')) { gsTab[k] = true; gsChanged = true; }
      });
      if (gsTab.none === undefined && noProjList.some((s) => s.live === 'running')) { gsTab.none = true; gsChanged = true; }
      const hasProjChoice = Object.keys(gsTab).some((k) => (k.startsWith('p_') || k === 'none') && typeof gsTab[k] === 'boolean');
      if (!hasProjChoice) {
        const candidates = [];
        (projects || []).forEach((p) => {
          const items = byProject[p.id] || [];
          if (!items.length) return;
          const maxTs = items.reduce((mx, x) => Math.max(mx, Number(x.lastMsgTs || 0)), 0);
          candidates.push({ key: 'p_' + p.id, maxTs });
        });
        if (noProjList.length) {
          const maxTs = noProjList.reduce((mx, x) => Math.max(mx, Number(x.lastMsgTs || 0)), 0);
          candidates.push({ key: 'none', maxTs });
        }
        candidates.sort((a, b) => b.maxTs - a.maxTs);
        candidates.slice(0, 3).forEach((c) => { gsTab[c.key] = true; gsChanged = true; });
      }
      if (gsChanged) saveGroupState();
    }
    return bucket;
  }

  function renderNewChatRowHtml(agent = curTab) {
    const create = `<button type="button" class="side-new-chat-row" onclick="openNewChatModal({ agent: '${esc(agent)}' })">${UI.icon('newChat', { size: 16, strokeWidth: 1.85 })}<span>新建会话</span></button>`;
    const archive = showArchived ? '' : UI.button({
      className: 'side-archive-action',
      icon: 'archive',
      label: '已归档',
      title: '查看已归档会话',
      ariaLabel: '查看已归档会话',
      onclick: 'toggleArchivedFilter()',
    });
    const filters = document.getElementById('sessionFilters');
    if (filters) filters.hidden = showArchived;
    if (!showArchived) window.BridgeInbox?.listPrompt();
    return `<div class="side-session-tools">${create}${archive}</div>`;
  }

  function renderSideSkeletonHtml() {
    return renderNewChatRowHtml() + UI.skeletonList();
  }

  function renderGroups() {
    if (isSideHoldActive()) return scheduleDeferredRenderGroups();
    if (deferredRenderGroupsTimer) {
      clearTimeout(deferredRenderGroupsTimer);
      deferredRenderGroupsTimer = null;
    }
    deferredRenderGroupsPending = false;
    cancelSideLongPress();
    const container = document.getElementById('sideList');
    if (!container) return;
    const draw = html => {
      const scopeKey = JSON.stringify([curNode,curTab,showArchived,BridgeInbox.scope()]);
      if (container.firstElementChild && scopeKey===container._scopeKey && html===container._groupMarkup) return;
      const focus = container.contains(document.activeElement) && scopeKey===container._scopeKey ? document.activeElement : null;
      const rowKey = el => el && JSON.stringify([el.id,el.className,el.closest('[data-sid]')?.dataset.sid,
        el.closest('[data-gkey]')?.dataset.gkey,el.dataset.key,el.getAttribute('title')]);
      const key = rowKey(focus);
      container._scopeKey = scopeKey;
      container._groupMarkup = html;
      container.innerHTML = html;
      if (focus) Array.from(container.querySelectorAll('button,[tabindex="0"]')).find(el=>rowKey(el)===key)?.focus({preventScroll:true});
    };
    const localOnly = !['nodes','all'].includes(BridgeInbox.scope());
    if (localOnly && !getInstalledAgents().length) {
      syncArchUI();
      renderMirrorBadgeForBucket(null);
      draw('<div class="side-empty">当前节点未检测到已安装的本地 Agent</div>');
      updateTabUnreadDots();
      return;
    }
    if (localOnly && hasKnownRunningSnapshot(curNode) && !getVisibleBarAgents().length) {
      syncArchUI();
      renderMirrorBadgeForBucket(null);
      draw(renderZeroAgentGuideHtml());
      updateTabUnreadDots();
      return;
    }
    const newChatRow = renderNewChatRowHtml();
    const d = getSessionBucket(curTab, curNode, showArchived);
    const focusList = !showArchived && window.BridgeInbox?.filteredHtml();
    if (focusList) {
      const scroll = container.scrollTop;
      draw(newChatRow + focusList);
      container.scrollTop = scroll;
      syncArchUI();
      renderMirrorBadgeForBucket(d);
      updateTabUnreadDots();
      return;
    }
    if (!d) {
      syncArchUI();
      renderMirrorBadgeForBucket(null);
      draw(newChatRow + UI.skeletonList());
      updateTabUnreadDots();
      return;
    }
    renderMirrorBadgeForBucket(d);
    if (!d.all.length) {
      draw(newChatRow + `<div class="side-empty">${showArchived ? '暂无已归档会话' : '暂无可显示的会话'}</div>`);
      syncArchUI();
      updateTabUnreadDots();
      return;
    }
    const prevScroll = container.scrollTop;
    let html = '';
    const visible = items => (items || []).filter(s => showArchived || !window.BridgeFlow?.hidden(curNode, curTab, s.id));
    const pinned = visible(d.pinned), ungrouped = visible(d.noProj);
    if (pinned.length) html += groupSectionHtml('pinned', '置顶', 'pin', pinned);
    d.projects.forEach((p) => {
      const items = visible(d.byProject[p.id]);
      if (items && items.length) html += groupSectionHtml('p_' + p.id, p.name, 'project', items);
    });
    if (ungrouped.length) html += groupSectionHtml('none', '无项目会话', 'none', ungrouped);
    draw(newChatRow + (html || '<div class="side-empty">暂无可显示的会话</div>'));
    syncArchUI();
    container.scrollTop = prevScroll;
    updateTabUnreadDots();
  }

  async function loadList(opt = {}) {
    const targetTab = opt.tab || curTab;
    const nodeSnap = opt.nodeId || curNode;
    const archFlag = typeof opt.archived === 'boolean' ? opt.archived : (targetTab === curTab ? showArchived : false);
    const epochSnap = nodeEpoch;
    const storeKey = listStoreKey(nodeSnap, targetTab, archFlag);
    const silent = !!opt.silent;
    const existing = sessionStore.get(storeKey) || null;
    const isLiveReq = !!(opt.fresh || opt._revalidatingMirror);
    const inflightKey = storeKey + (isLiveReq ? '|live' : '|fast');
    const container = document.getElementById('sideList');

    if (!silent && nodeSnap === curNode && targetTab === curTab && archFlag === showArchived && !existing && container) {
      container._groupMarkup = null;
      container.innerHTML = renderSideSkeletonHtml();
    }

    const inflight = listInflightMap.get(inflightKey);
    if (inflight) {
      if (opt.bypassCooldown || (opt.force && !opt._revalidatingMirror && !inflight.isRevalidate)) {
        try { inflight.abortCtl.abort(); } catch (e) {}
        listInflightMap.delete(inflightKey);
      } else {
        return inflight.promise;
      }
    }

    const reqAbort = new AbortController();
    const onNodeAbort = () => { try { reqAbort.abort(); } catch (e) {} };
    if (nodeAbortCtl.signal.aborted) reqAbort.abort();
    else nodeAbortCtl.signal.addEventListener('abort', onNodeAbort, { once: true });

    const prevVer = (opt.force && !existing) || !existing ? '' : (existing.ver || '');
    const entry = { abortCtl: reqAbort, isRevalidate: !!opt._revalidatingMirror, promise: null };

    entry.promise = (async () => {
      try {
        const fetchOpt = {
          nodeId: nodeSnap,
          signal: reqAbort.signal,
          priority: opt.priority || ((hasActiveChat() && isWeakNetwork()) ? 'low' : undefined),
        };
        const j = await api(AGENTS[targetTab].sessions(archFlag, prevVer, !!opt.fresh), fetchOpt);
        if (reqAbort.signal.aborted || epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
        const isCurrentView = (nodeSnap === curNode && targetTab === curTab && archFlag === showArchived);
        const syncRec = getLiveSyncRec(storeKey);
        if (!j.ok) {
          if (isLiveReq) {
            syncRec.lastLiveFailAt = Date.now();
            syncRec.syncing = false;
            if (isCurrentView) renderMirrorBadgeForBucket(sessionStore.get(storeKey) || null);
          }
          if (!silent && isCurrentView && container) {
            container.innerHTML = '';
            container.appendChild(BridgeCards.renderErrorCard(j, () => loadList({ tab: targetTab, nodeId: nodeSnap, archived: archFlag, force: true, fresh: nodeSnap !== 'local', bypassCooldown: true })));
          }
          return;
        }
        if (j.unchanged) {
          const curBucket = sessionStore.get(storeKey);
          if (!curBucket) {
            if (!opt._retriedUnchanged) {
              return loadList({ ...opt, tab: targetTab, nodeId: nodeSnap, archived: archFlag, force: true, _retriedUnchanged: true });
            }
            return;
          }
          curBucket.fetchedAt = Date.now();
          curBucket.fromIdb = false;
          if (j.mirrored) {
            curBucket.mirrored = j.mirrored;
          } else {
            curBucket.mirrored = null;
            syncRec.lastLiveOkAt = Date.now();
            syncRec.lastLiveFailAt = 0;
            syncRec.syncing = false;
            if (window.BridgeIDB) {
              BridgeIDB.saveSessions(nodeSnap, targetTab, archFlag, { sessions: curBucket.all, projects: curBucket.projects, ver: curBucket.ver || '', mirrored: null });
            }
          }
          if (!archFlag && curBucket.all && curBucket.all.length) {
            inspectSessionsForPreload(nodeSnap, targetTab, curBucket.all);
          }
          if (isCurrentView) {
            renderMirrorBadgeForBucket(curBucket);
            if (!document.querySelector('#sideList .session-item, #sideList .side-empty')) renderGroups();
          }
          if (curBucket.mirrored && !opt.fresh && !opt._revalidatingMirror && nodeSnap !== 'local') {
            maybeScheduleLiveRevalidate(nodeSnap, targetTab, archFlag, curBucket, false);
          }
          return;
        }

        const list = j.sessions || [];
        const projects = j.projects || [];
        if (!j.mirrored) {
          syncRec.lastLiveOkAt = Date.now();
          syncRec.lastLiveFailAt = 0;
          syncRec.syncing = false;
        }
        const bucket = applySessionPayloadToCache(nodeSnap, targetTab, archFlag, list, projects, {
          ver: j.ver || '',
          mirrored: j.mirrored || null,
          fromIdb: false,
          fetchedAt: Date.now(),
        });
        if (window.BridgeIDB) {
          BridgeIDB.saveSessions(nodeSnap, targetTab, archFlag, { sessions: list, projects, ver: j.ver || '', mirrored: j.mirrored || null });
        }
        const qKey = quotaStoreKey(nodeSnap, targetTab);
        if (tabSupportsQuota(targetTab) && isAgentVisibleInBar(targetTab, nodeSnap) && Date.now() - (quotaAutoTsByKey.get(qKey) || 0) > 60000 && !(hasActiveChat() && isWeakNetwork())) {
          quotaAutoTsByKey.set(qKey, Date.now());
          loadQuota(false, targetTab);
        }
        if (!archFlag) inspectSessionsForPreload(nodeSnap, targetTab, list);
        if (isCurrentView) {
          renderMirrorBadgeForBucket(bucket);
          if (opt.expandActive) ensureActiveGroupExpanded();
          if (opt.silent && isSideHoldActive()) {
            scheduleDeferredRenderGroups();
          } else {
            renderGroups();
          }
        } else {
          updateTabUnreadDots();
        }
        if (j.mirrored && !opt.fresh && !opt._revalidatingMirror && nodeSnap !== 'local') {
          maybeScheduleLiveRevalidate(nodeSnap, targetTab, archFlag, bucket, false);
        }
      } catch (e) {
        if ((e && e.name === 'AbortError') || reqAbort.signal.aborted || epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
        const isCurrentView = (nodeSnap === curNode && targetTab === curTab && archFlag === showArchived);
        if (isLiveReq) {
          const syncRec = getLiveSyncRec(storeKey);
          syncRec.lastLiveFailAt = Date.now();
          syncRec.syncing = false;
          if (isCurrentView) renderMirrorBadgeForBucket(sessionStore.get(storeKey) || null);
        }
        if (!silent && isCurrentView && !sessionStore.get(storeKey) && container) {
          container.innerHTML = '';
          container.appendChild(BridgeCards.renderErrorCard('网络连接异常，暂时无法获取会话列表', () => loadList({ tab: targetTab, nodeId: nodeSnap, archived: archFlag, force: true, fresh: nodeSnap !== 'local', bypassCooldown: true })));
        }
      } finally {
        nodeAbortCtl.signal.removeEventListener('abort', onNodeAbort);
        if (isLiveReq) {
          const syncRec = liveSyncState.get(storeKey);
          if (syncRec && syncRec.syncing) {
            syncRec.syncing = false;
            if (nodeSnap === curNode && targetTab === curTab && archFlag === showArchived) {
              renderMirrorBadgeForBucket(sessionStore.get(storeKey) || null);
            }
          }
        }
        if (listInflightMap.get(inflightKey) === entry) {
          listInflightMap.delete(inflightKey);
        }
      }
    })();

    listInflightMap.set(inflightKey, entry);
    return entry.promise;
  }

  // ---------- 9. Session Actions (Pin / Archive / Unarchive) ----------
  function findSessionMeta(sid) {
    const d = getSessionBucket(curTab, curNode, showArchived);
    const hit = d && Array.isArray(d.all) ? d.all.find((x) => x.id === sid) : null;
    if (hit) return { id: hit.id, title: hit.title || sid, pinned: !!hit.pinned, archived: !!hit.archived };
    const row = Array.from(document.querySelectorAll('#sideList .session-item[data-sid]')).find((el) => el.dataset.sid === sid);
    if (row) {
      const tEl = row.querySelector('.s-title');
      return { id: sid, title: (tEl && tEl.textContent) || sid, pinned: row.dataset.pinned === '1', archived: row.dataset.arch === '1' };
    }
    return { id: sid, title: sid, pinned: false, archived: showArchived };
  }

  async function performSessionPin(sid, pinned) {
    const ep = AGENTS[curTab] && AGENTS[curTab].pin;
    if (!ep) return;
    try {
      const j = await api(ep, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: sid, pinned: !!pinned }) });
      if (j && j.ok) {
        if (pinned) gs()['pinned'] = true;
        await loadList({ silent: true, force: true });
        toast(pinned ? '已置顶会话' : '已取消置顶');
      } else {
        toast((pinned ? '置顶失败：' : '取消置顶失败：') + ((j && j.error) || '未知错误'));
      }
    } catch (e) { toast('操作失败：网络异常'); }
  }

  async function performSessionArchive(sid, targetArchived) {
    const origin = {node:curNode, tab:curTab};
    const target = findRawSessionMeta(curNode,curTab,sid);
    if (targetArchived && (isSessionRunningState(effectiveSessionLive(target)) || BridgeInbox.hint(curNode,curTab,sid))) {
      toast('本会话仍在执行或需要处理，请先回到原会话');
      return;
    }
    const ep = AGENTS[curTab] && AGENTS[curTab].archive;
    if (!ep) return;
    try {
      const j = await api(ep, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: sid, archived: !!targetArchived }) });
      if (j && j.ok) {
        if (origin.node!==curNode || origin.tab!==curTab) return;
        if (targetArchived && cur === sid) {
          closeSse();
          cur = ''; resetActiveChatTransientState(); msgSignature = '';
          replaceNavState(buildHash(curTab, '', curNode));
          syncLayoutState();
        }
        await loadList({ silent: true, force: true });
        if (origin.node===curNode && origin.tab===curTab) {
          UI.toast(targetArchived ? '已归档会话' : '已恢复会话',6000);
          const undo=document.createElement('button');
          undo.className='wb-undo'; undo.textContent='撤销';
          undo.onclick=()=>{
            if (origin.node!==curNode || origin.tab!==curTab) return toast('请回到原设备和 Agent 操作');
            undo.disabled=true; performSessionArchive(sid,!targetArchived);
          };
          document.getElementById('toast').append(undo);
        }
      } else {
        toast('操作失败：' + ((j && j.error) || '未知错误'));
      }
    } catch (e) { toast('操作失败：网络异常'); }
  }

  window.openSessionActionSheet = function (sid,{current=false}={}) {
    if (isDotMain(sid)) return;
    const body = document.getElementById('msgActionBody');
    const sheet = document.getElementById('msgActionSheet');
    if (!body || !sheet || !sid) return;
    if (!current && isMobile() && (cur || webMode || document.body.getAttribute('data-view') !== 'list')) return;
    if (!current && Date.now() - lastSessionEnterTs < 600) return;
    cancelSideLongPress();
    window._abSuppressSessionClickUntil = Date.now() + 700;
    const meta = findSessionMeta(sid);
    const nextPinned = !meta.pinned;
    const nextArchived = !meta.archived;
    const workspacePath = cleanWsPath(findRawSessionMeta(curNode, curTab, sid)?.ws || '');
    body.innerHTML =
      `<div class="ab-sheet-title">${esc(meta.title)}</div>` +
      UI.sheetItem({ id: 'saPin', iconHtml: ICON_PIN, label: meta.pinned ? '取消置顶' : '置顶会话', chevron: false }) +
      (isDot(sid) ? '' : UI.sheetItem({ id:'saOrder', icon:'list',label:'组内排序',chevron:false }) +
      UI.sheetItem({ id: 'saArch', danger: nextArchived, iconHtml: nextArchived ? ICON_ARCHIVE : ICON_UNARCHIVE, label: nextArchived ? '归档会话' : '恢复到会话列表', chevron: false }) +
      (workspacePath ? UI.sheetItem({ id: 'saWorkspace', icon: 'folderClosed', label: '打开工作区', chevron: false }) : '') +
      (workspacePath ? UI.sheetItem({ id: 'saCopyWs', icon: 'copy', label: '复制工作区路径', chevron: false }) : ''));
    document.getElementById('saPin').onclick = () => { closeSheet('msgActionSheet'); performSessionPin(sid, nextPinned); };
    if (!isDot(sid)) document.getElementById('saOrder').onclick=()=>{closeSheet('msgActionSheet'); BridgeFlow.arrange(sid);};
    if (!isDot(sid)) document.getElementById('saArch').onclick = () => { closeSheet('msgActionSheet'); performSessionArchive(sid, nextArchived); };
    const workspace = document.getElementById('saWorkspace');
    if (workspace) workspace.onclick = () => {
      closeSheet('msgActionSheet');
      selectSession(sid, { fromAction: true });
      if (cur === sid) openWsTabFromMenu('files');
    };
    const copyWorkspace = document.getElementById('saCopyWs');
    if (copyWorkspace) copyWorkspace.onclick = () => {
      closeSheet('msgActionSheet');
      copyPlainText(workspacePath, '工作区路径已复制');
    };
    openTrackedSheet('msgActionSheet');
  };

  // ---------- 10. Conversation, Incremental DOM Rendering & Cards ----------
  function fullKey(cid, idx) { return `${curNode}|${curTab}|${cid}|${idx}`; }
  function computeMsgSig(list) {
    if (!list || !list.length) return '0';
    const last = list[list.length - 1];
    let userSig = '';
    if (curTab === 'codex' && last.role !== 'user') {
      for (let i = list.length - 2; i >= 0; i--) {
        if (list[i]?.role === 'user') {
          userSig = ':' + msgBaseSig(list[i]);
          break;
        }
      }
    }
    return `${list.length}:${msgDomSig(last, true)}${userSig}`;
  }

  function computeLiveExtrasSig() {
    const ps = (curLivePlanSteps || []).map((x) => `${x.step}:${x.status}`).join('|');
    const ix = (curPendingInteractions || []).map((x) => `${x.interactionId || ''}:${x.status || ''}`).join('|');
    const stSig = (curLiveSteps || []).map((x) => `${x.kind || ''}:${x.name || ''}:${(x.summary || '').slice(0, 40)}`).join('|').slice(-180);
    const intSig = curInterruptedInfo
      ? `1:${curInterruptedInfo.userStopped ? 1 : 0}:${String(curInterruptedInfo.reason || '').slice(0, 80)}:${(curQueuedMsgs || []).length}`
      : (window.curInterruptedReason ? `1:0:${String(window.curInterruptedReason).slice(0, 80)}:${(curQueuedMsgs || []).length}` : '0');
    return `${curLive}|${curLiveSource}|${curLiveStepCount}|${(curLiveSteps || []).length}|${isLiveExecutionActive() ? 1 : 0}|${stSig}|${ps}|${ix}|${intSig}|${curSendErr ? 1 : 0}`;
  }

  function planReviewFingerprint(pr) {
    return String((pr && pr.plan) || '').replace(/\s+/g, ' ').trim().slice(0, 240);
  }

  function hasActiveLivePlanSteps() {
    return curLive === 'running' && Boolean(
      ((sseSource || sseReconnectTimer) && sseCid === cur && sseHasReceivedEvent && sseState.planSteps.length) ||
      (curLivePlanSteps && curLivePlanSteps.length)
    );
  }

  function getCommittedInteractionSets() {
    const iids = new Set();
    const planFps = new Set();
    (msgData || []).forEach((m) => {
      if (!m) return;
      if (m.questionCard && m.questionCard.interactionId) iids.add(m.questionCard.interactionId);
      if (m.planReview) {
        if (m.planReview.interactionId) iids.add(m.planReview.interactionId);
        const fp = planReviewFingerprint(m.planReview);
        if (fp) planFps.add(fp);
      }
    });
    return { iids, planFps };
  }

  function getCurrentTurnModelMsgs(list = msgData) {
    const arr = Array.isArray(list) ? list : [];
    let lastUserIdx = -1;
    for (let i = arr.length - 1; i >= 0; i--) {
      if (arr[i] && arr[i].role === 'user') { lastUserIdx = i; break; }
    }
    return arr.slice(lastUserIdx + 1).filter((m) => m && m.role !== 'user' && !isSystemNoticeMsg(m));
  }

  const ACTIVE_SHIMMER_WINDOW_MS = 300000;

  function isLiveExecutionActive() {
    if (!cur || !isSessionRunningState(curLive)) return false;
    const refTs = Number(curLastActivityTs || 0);
    if (!refTs) return Boolean(sseSource && sseCid === cur);
    return (Date.now() - refTs) <= ACTIVE_SHIMMER_WINDOW_MS;
  }

  function computeTotalTurnStepsCount() {
    const turnModels = getCurrentTurnModelMsgs(msgData);
    return turnModels.reduce((acc, m) => acc + Math.max(Number(m.stepCount || 0), (m.steps || []).length), 0);
  }

  function syncHotLiveSteps(targetId, stepsArr, stepCnt) {
    if (!targetId) return;
    const arr = Array.isArray(stepsArr) ? stepsArr : [];
    const cnt = Math.max(Number(stepCnt || 0), arr.length);
    if (cur === targetId) {
      curLiveSteps = arr.slice();
      curLiveStepCount = cnt;
    }
    const hot = getHotTranscript(curNode, curTab, targetId);
    if (hot && typeof hot === 'object') {
      hot.liveSteps = arr.slice();
      hot.liveStepCount = cnt;
      hot.lastProgressTs = Date.now();
      hot.ts = Date.now();
    }
  }

  function dedupeSseAgainstMessages() {
    const turnModels = getCurrentTurnModelMsgs(msgData);
    let remText = String(sseState.text || '');
    turnModels.forEach((m) => {
      let committed = String((m.idx != null && fullTextByKey.get(fullKey(cur, m.idx))) || m.text || '').trim();
      if (!committed) return;
      if (committed.includes('\n\n…（内容过长已截断')) committed = committed.split('\n\n…（内容过长已截断')[0].trim();
      const trimmedRem = remText.trimStart();
      if (!trimmedRem || !committed) return;
      if (trimmedRem.startsWith(committed)) {
        remText = trimmedRem.slice(committed.length).replace(/^\s+/, '');
      } else {
        const cmp = committed.slice(0, 120);
        if (cmp.length >= 24 && trimmedRem.startsWith(cmp)) {
          remText = trimmedRem.slice(Math.min(trimmedRem.length, committed.length)).replace(/^\s+/, '');
        }
      }
    });

    const allSseSteps = Array.isArray(sseState.steps) ? sseState.steps : [];
    const rawTotalCount = Math.max(Number(sseState.stepCount || 0), allSseSteps.length);
    if (sseState.source === 'desktop' || !sseState.stepsFromTurnStart) {
      return { text: remText, steps: allSseSteps.slice(), stepCount: rawTotalCount };
    }

    const committedById = new Set();
    let totalCommittedCount = 0;
    turnModels.forEach((m) => {
      const mCnt = Math.max(Number(m.stepCount || 0), (m.steps || []).length);
      totalCommittedCount += mCnt;
      (m.steps || []).forEach((s) => {
        if (s && s.id) committedById.add(s.id);
      });
    });
    let matchedByIdCount = 0;
    const afterIdFilter = [];
    allSseSteps.forEach((s) => {
      if (!s) return;
      if (s.id && committedById.has(s.id)) {
        matchedByIdCount++;
        return;
      }
      afterIdFilter.push(s);
    });
    const unmatchedToDrop = Math.max(0, totalCommittedCount - matchedByIdCount);
    const remSteps = unmatchedToDrop > 0 ? afterIdFilter.slice(unmatchedToDrop) : afterIdFilter;
    const remStepCount = Math.max(remSteps.length, rawTotalCount - totalCommittedCount);
    return { text: remText, steps: remSteps, stepCount: remStepCount };
  }

  const ATT_MANIFEST_BLOCK_RE = /(?:^|\r?\n)[ \t]*\[附件列表\][ \t]*\r?\n(?:-[ \t]+(?:\[(?:图片|文件)\][ \t]+)?[^\r\n]+?[ \t]+\([^)\r\n]+?,[ \t]*[0-9]+(?:\.[0-9]+)?[ \t]*(?:B|KB|MB)\)[ \t]*->[ \t]*`?[^\r\n`]+?`?[ \t]*(?:\r?\n|$))+/g;
  const ATT_EXCERPT_BLOCK_RE = /(?:^|\r?\n)\[附件(?:文件内容|预览):[ \t][^\r\n]+\]\r?\n```[^\r\n]*\r?\n[\s\S]*?\r?\n```[ \t]*(?=\r?\n|$)/g;
  const ATT_ONLY_PLACEHOLDERS = new Set([
    '请查看以下附件并结合上下文处理。',
    '请查看以下附件文件并处理。',
    '（已发送附件）',
    '（已添加附件）',
  ]);

  function isSystemNoticeMsg(m) {
    if (!m) return false;
    if (m.role === 'system' || m.type === 'notice') return true;
    const t = String(m.text || '').trim();
    return /^\[Notice\]\s+/i.test(t) && (m.type === 'bridge' || t.includes('All your subagents and background tasks have been stopped'));
  }

  function isHiddenInternalNoticeMsg(m) {
    if (!isSystemNoticeMsg(m)) return false;
    return /all your subagents and background tasks have been stopped/i.test(String(m.text || ''));
  }

  function cleanUserDisplayText(text, hasAtts) {
    let out = String(text || '');
    if (out.includes('[附件列表]') || out.includes('[附件文件内容:') || out.includes('[附件预览:')) {
      out = out.replace(ATT_MANIFEST_BLOCK_RE, '\n').replace(ATT_EXCERPT_BLOCK_RE, '\n');
    }
    out = out.replace(/\r\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    if (hasAtts && ATT_ONLY_PLACEHOLDERS.has(out)) return '';
    return out;
  }

  function formatNoticeText(text) {
    return String(text || '').trim().replace(/^\[Notice\]\s*/i, '').replace(/\s+/g, ' ');
  }

  function msgBaseSig(m) {
    const full = (m.truncated && m.idx != null) ? (fullTextByKey.get(fullKey(cur, m.idx)) || '') : '';
    const qSt = m.questionCard ? `${m.questionCard.interactionId}:${m.questionCard.status}:${m.questionCard.answered ? 1 : 0}` : '';
    const pSt = m.planReview ? `${m.planReview.interactionId || ''}:${m.planReview.status || ''}:${m.planReview.approved ? 1 : 0}:${(m.planReview.plan || '').length}` : '';
    const kind = isSystemNoticeMsg(m) ? 'notice' : (m.type || '');
    const delivery = m.type === 'pendingUserMessage' && m.deliveryUnknown === false ? ':received' : '';
    const isStoppedPartial = Boolean(m.userStopped || (curInterruptedInfo && curInterruptedInfo.userStopped && msgData && msgData.length && msgData[msgData.length - 1] === m));
    const partSt = m.interruptedPartial ? (isStoppedPartial ? 'paused' : 'partial') : '';
    const stepsN = Math.max(Number(m.stepCount || 0), (m.steps || []).length);
    const lastSt = (m.steps && m.steps.length) ? m.steps[m.steps.length - 1] : null;
    const stSum = lastSt ? `${lastSt.id || ''}:${String(lastSt.summary || '').slice(0, 32)}` : '';
    const attSig = (m.attachments || []).map((a) => (a && (a.id || a.url || a.rawPath || a.name)) || '').join(',');
    const isMsgLive = Boolean(m.role !== 'user' && m.status === 'inProgress' && isLiveExecutionActive() && msgData && msgData.length && msgData[msgData.length - 1] === m);
    const hasAtts = Boolean(m.attachments && m.attachments.length);
    const dispLen = m.role === 'user' ? cleanUserDisplayText(m.text || '', hasAtts).length : (m.text || '').length;
    return `${m.role}|${kind}${delivery}|${m.ts}|${dispLen}|${full.length}|${m.truncated ? 1 : 0}|${stepsN}|${stSum}|${isMsgLive ? 1 : 0}|${qSt}|${pSt}|${attSig}|${partSt}`;
  }

  function msgPlanSig(m, allowPlanSteps = true) {
    return allowPlanSteps ? (m.planSteps || []).map((x) => `${x.step}:${x.status}`).join('|') : '';
  }

  function msgDomSig(m, allowPlanSteps = true) {
    return msgBaseSig(m) + '::' + msgPlanSig(m, allowPlanSteps);
  }

  function refreshMessageAgoLabels() {
    if (!window.ABUI || !UI.formatAgo) return;
    document.querySelectorAll('.msg-ago[data-msg-ts]').forEach((el) => {
      const ts = Number(el.dataset.msgTs || 0);
      if (!ts) return;
      const next = UI.formatAgo(ts);
      if (next && el.textContent !== next) el.textContent = next;
    });
  }

  window.toggleStepsWrap = function (btn, liveKey) {
    const wrap = btn && btn.parentElement;
    if (!wrap) return;
    const isOpen = wrap.classList.toggle('open');
    btn.setAttribute('aria-expanded', String(isOpen));
    if (liveKey) {
      if (isOpen) liveStepsOpenByKey.set(liveKey, true);
      else liveStepsOpenByKey.delete(liveKey);
      if (liveStepsOpenByKey.size > 256) liveStepsOpenByKey.delete(liveStepsOpenByKey.keys().next().value);
    }
  };

  function cleanStepSummaryText(raw) {
    const t = String(raw || '').replace(/\s+/g, ' ').trim();
    if (!t) return '';
    if (t[0] === '{' || t[0] === '[') {
      if (/"steps"\s*:/.test(t)) return '更新执行步骤';
      return '';
    }
    return t;
  }

  const STEP_ICO_MAP = { thought: ICON_THOUGHT, file: ICON_FILE, cmd: ICON_CMD, tool: ICON_TOOL };

  function buildStepRowsHtml(steps) {
    return (steps || []).map((s) => (
      `<div class="step-row">${STEP_ICO_MAP[s.kind] || ICON_TOOL}<span class="step-name">${esc(s.name || '步骤')}</span><span class="step-sum">${esc(cleanStepSummaryText(s.summary || ''))}</span></div>`
    )).join('');
  }

  function stepsHtml(steps, opt = {}) {
    const o = (typeof opt === 'string') ? { liveKey: opt } : (opt || {});
    const arr = Array.isArray(steps) ? steps : [];
    const effCount = Math.max(Number(o.stepCount || 0), arr.length);
    const isLive = Boolean(o.live);
    const overrideSum = cleanStepSummaryText(o.latestOverride || '');
    if (effCount <= 0) {
      if (!isLive) return '';
      return UI.stepsDisclosure({
        summary: String(overrideSum || o.placeholderText || (o.streamingText ? '正在输出…' : '正在思考…')),
        rowsHtml: '',
        live: true,
        collapsible: false,
      });
    }
    const summary = `已执行 ${effCount} 步`;
    const liveKey = o.liveKey ? String(o.liveKey) : '';
    let latestText = '';
    if (isLive || (liveKey && !liveKey.includes(':msg:'))) {
      const last = arr[arr.length - 1] || {};
      latestText = overrideSum || cleanStepSummaryText(last.summary) || String(last.name || '').trim() || (o.streamingText ? '正在输出回复…' : '');
    }
    const isOpen = liveKey ? (liveStepsOpenByKey.get(liveKey) === true) : false;
    const clickExpr = `toggleStepsWrap(this,${JSON.stringify(liveKey)})`;
    return UI.stepsDisclosure({
      summary,
      latest: latestText,
      rowsHtml: buildStepRowsHtml(arr),
      collapsible: arr.length > 0,
      open: isOpen,
      live: isLive,
      liveKey,
      onclick: clickExpr,
    });
  }

  function reconcileStepsWrap(slotEl, steps, opt = {}) {
    if (!slotEl) return;
    const o = (typeof opt === 'string') ? { liveKey: opt } : (opt || {});
    const arr = Array.isArray(steps) ? steps : [];
    const effCount = Math.max(Number(o.stepCount || 0), arr.length);
    const isLive = Boolean(o.live);
    const liveKey = o.liveKey ? String(o.liveKey) : '';
    const overrideSum = cleanStepSummaryText(o.latestOverride || '');

    if (effCount <= 0) {
      if (!isLive) {
        if (slotEl.firstChild) slotEl.innerHTML = '';
        return;
      }
      const phLabel = String(overrideSum || o.placeholderText || (o.streamingText ? '正在输出…' : '正在思考…'));
      const phWrap = slotEl.querySelector(':scope > .steps-wrap.is-placeholder');
      if (phWrap) {
        phWrap.classList.toggle('is-live', true);
        const sSpan = phWrap.querySelector('.steps-summary > span');
        if (sSpan && sSpan.textContent !== phLabel) sSpan.textContent = phLabel;
        return;
      }
      slotEl.innerHTML = UI.stepsDisclosure({ summary: phLabel, rowsHtml: '', live: true, collapsible: false });
      return;
    }

    const sig = `${effCount}|${isLive ? 1 : 0}|${o.streamingText ? 1 : 0}|${overrideSum}|` +
      arr.map((s) => `${s.id || ''}|${s.kind || ''}|${s.name || ''}|${String(s.summary || '').slice(0, 60)}`).join('\n');
    let wrap = slotEl.querySelector(':scope > .steps-wrap');
    if (!wrap || wrap.classList.contains('is-placeholder')) {
      slotEl.innerHTML = stepsHtml(arr, { ...o, stepCount: effCount, live: isLive, liveKey });
      wrap = slotEl.querySelector(':scope > .steps-wrap');
      if (wrap) wrap.dataset.stepsSig = sig;
      return;
    }
    wrap.classList.toggle('is-live', isLive);
    if (wrap.dataset.stepsSig === sig) return;
    wrap.dataset.stepsSig = sig;
    const sumSpan = wrap.querySelector('.steps-summary > span');
    const nextSummary = `已执行 ${effCount} 步`;
    if (sumSpan && sumSpan.textContent !== nextSummary) sumSpan.textContent = nextSummary;
    const last = arr[arr.length - 1] || {};
    const latestText = (liveKey || isLive)
      ? (overrideSum || cleanStepSummaryText(last.summary) || String(last.name || '').trim() || (o.streamingText ? '正在输出回复…' : ''))
      : '';
    const toggleBtn = wrap.querySelector('.steps-toggle');
    let latestEl = wrap.querySelector('.steps-latest');
    if (latestText) {
      if (!latestEl && toggleBtn) {
        latestEl = document.createElement('span');
        latestEl.className = 'steps-latest';
        const chev = toggleBtn.querySelector('.st-chev');
        toggleBtn.insertBefore(latestEl, chev || null);
      }
      if (latestEl) latestEl.textContent = '· ' + latestText;
    } else if (latestEl) {
      latestEl.remove();
    }
    const listEl = wrap.querySelector('.steps-list');
    if (listEl) {
      const wasAtBottom = (listEl.scrollHeight - listEl.scrollTop - listEl.clientHeight) < 24;
      listEl.innerHTML = buildStepRowsHtml(arr);
      if (wasAtBottom) listEl.scrollTop = listEl.scrollHeight;
    }
  }

  function msgAttsHtml(atts, nodeId = curNode) {
    if (!atts || !atts.length) return '';
    const imgIco = (window.ABUI && UI.icon) ? UI.icon('image', { size: 12 }) : ICON_CLIP;
    const items = atts.map((a) => {
      if (!a) return '';
      if (!(a.url || a.previewUrl || a.id)) {
        return `<span class="msg-att-chip">${ICON_CLIP}<span>${esc(a.name || '附件')}</span><span style="opacity:.6;font-size:11px">${fmtBytes(a.size || 0)}</span></span>`;
      }
      const rawUrl = nodeApiPath(nodeId, a.url || ('/api/attachments/' + encodeURIComponent(a.id || '')));
      const rawDl = a.downloadUrl
        ? nodeApiPath(nodeId, a.downloadUrl)
        : (rawUrl + (rawUrl.includes('?') ? '&' : '?') + 'download=1');
      if (a.is_image) {
        const src = a.previewUrl || rawUrl;
        const dispName = a.name || (a.rawPath ? String(a.rawPath).split(/[\\/]/).pop() : '预览图');
        const pathAttr = a.rawPath ? ` data-att-path="${esc(a.rawPath)}"` : '';
        const mediaAttrs = `data-att-src="${esc(src)}" data-att-name="${esc(dispName)}" data-att-dl="${esc(rawDl)}"${pathAttr}`;
        if (isWeakNetwork() && !/^(blob:|data:)/.test(src)) {
          return '<button type="button" class="rm-no-image" ' + mediaAttrs + ' onclick="openAttLightbox(event,this)">' + imgIco + esc(dispName) + '</button>';
        }
        const linkHtml = (a.generated || a.rawPath)
          ? `<a class="msg-att-link" href="${esc(rawUrl)}" target="_blank" rel="noopener" ${mediaAttrs} onclick="return openAttLightbox(event,this)" title="点击查看预览图（${esc(dispName)}）">${imgIco}<span>${esc(dispName)}</span></a>`
          : '';
        return `<div class="msg-att-media"><img class="msg-att-img" src="${esc(src)}" alt="${esc(dispName)}" loading="lazy" ${mediaAttrs} onclick="openAttLightbox(event,this)">${linkHtml}</div>`;
      }
      return `<a class="msg-att-chip" href="${esc(rawDl)}" target="_blank" rel="noopener">${ICON_CLIP}<span>${esc(a.name || '附件')}</span><span style="opacity:.6;font-size:11px">${fmtBytes(a.size || 0)}</span></a>`;
    }).join('');
    return `<div class="msg-atts">${items}</div>`;
  }

  function bubbleHtml(m, overrideText) {
    const hasIdx = m.idx !== undefined && m.idx !== null;
    const full = (m.truncated && hasIdx) ? fullTextByKey.get(fullKey(cur, m.idx)) : null;
    if (m.truncated && full == null && overrideText === undefined) {
      const btn = hasIdx
        ? `<button type="button" class="ab-btn expand-msg-btn" onclick="expandMsg(${Number(m.idx)}, this)">${ICON_CHEV_D_SM}<span>展开全文 · ${m.full_len || '?'} 字</span></button>`
        : `<span style="opacity:.6">（内容较长，刷新后可展开全文）</span>`;
      return md(m.text) + `<div class="load-older" style="margin-top:8px">${btn}</div>`;
    }
    if (overrideText !== undefined) {
      return md((full != null ? cleanUserDisplayText(full, Boolean(m.attachments && m.attachments.length)) : overrideText) || '');
    }
    return md(full != null ? full : (m.text || ''));
  }

  window.expandMsg = async function (idx, btn) {
    if (!cur) return;
    const id = cur;
    if (btn) { btn.disabled = true; btn.textContent = '加载中…'; }
    try {
      const j = await api(apiBase().transcript(id, '&idx=' + idx));
      const m = j && j.ok && j.messages && j.messages[0];
      if (id === cur && m && m.idx === idx) {
        fullTextByKey.set(fullKey(id, idx), m.text);
        const scroller = document.getElementById('msgScroll');
        const oldT = scroller.scrollTop;
        renderMsgs();
        scroller.scrollTop = oldT;
      } else if (btn) { btn.disabled = false; btn.textContent = '加载失败，点击重试'; }
    } catch (e) {
      if (btn) { btn.disabled = false; btn.textContent = '网络不佳，点击重试'; }
    }
  };

  function buildMessageElement(m, key, sig, allowPlanSteps = true) {
    if (isSystemNoticeMsg(m)) {
      const el = document.createElement('div');
      el.className = 'msg notice';
      el.dataset.msgKey = key;
      el.dataset.msgSig = sig;
      const cleanTxt = formatNoticeText(m.text);
      el.innerHTML = `<div class="notice-bar" title="${esc(cleanTxt)}" onclick="this.classList.toggle('expanded')">${ICON_INFO_SM}<span class="notice-txt">${esc(cleanTxt)}</span></div>`;
      return el;
    }

    const isUser = m.role === 'user';
    const el = document.createElement('div');
    el.className = `msg ${isUser ? 'user' : 'model'}${m.interruptedPartial ? ' partial' : ''}`;
    el.dataset.msgKey = key;
    el.dataset.msgBaseSig = msgBaseSig(m);
    el.dataset.msgPlanSig = msgPlanSig(m, allowPlanSteps);
    el.dataset.msgSig = sig;

    const isMsgLive = Boolean(!isUser && m.status === 'inProgress' && isLiveExecutionActive() && msgData && msgData.length && msgData[msgData.length - 1] === m);
    if (!isUser && ((m.steps && m.steps.length) || Number(m.stepCount || 0) > 0 || isMsgLive)) {
      const tmp = document.createElement('div');
      tmp.innerHTML = stepsHtml(m.steps || [], {
        stepCount: m.stepCount,
        live: isMsgLive,
        liveKey: `${curNode}|${curTab}|${cur}:msg:${key}`,
        placeholderText: (m.text || '') ? '正在输出…' : '正在思考…',
      });
      if (tmp.firstChild) el.appendChild(tmp.firstChild);
    }

    if (!isUser && allowPlanSteps && m.planSteps && m.planSteps.length && window.BridgeCards) {
      const ps = BridgeCards.renderPlanStepsCard(m.planSteps, { live: false, explanation: m.planExplanation || '' });
      if (ps) el.appendChild(ps);
    }

    const origRawText = (m.idx != null && fullTextByKey.get(fullKey(cur, m.idx))) || m.text || '';
    const hasAtts = Boolean(m.attachments && m.attachments.length);
    const rawText = isUser ? cleanUserDisplayText(origRawText, hasAtts) : origRawText;
    if (rawText || hasAtts) {
      const bubble = document.createElement('div');
      bubble.className = 'bubble';
      if (hasAtts) {
        const tmp = document.createElement('div');
        tmp.innerHTML = msgAttsHtml(m.attachments);
        if (tmp.firstChild) bubble.appendChild(tmp.firstChild);
      }
      if (rawText) {
        const inner = document.createElement('div');
        inner.innerHTML = bubbleHtml(m, isUser ? rawText : undefined);
        while (inner.firstChild) bubble.appendChild(inner.firstChild);
      }
      el.appendChild(bubble);

      const firstCode = bubble.querySelector('pre code') ? bubble.querySelector('pre code').textContent : '';
      let lpTimer = null;
      bubble.addEventListener('touchstart', () => {
        lpTimer = setTimeout(() => openMsgActionSheet(rawText, firstCode, m), 480);
      }, { passive: true });
      ['touchend', 'touchmove', 'touchcancel'].forEach((ev) => bubble.addEventListener(ev, () => clearTimeout(lpTimer), { passive: true }));
    }

    if (!isUser && m.questionCard && window.BridgeCards) {
      const qc = BridgeCards.renderQuestionCard(m.questionCard);
      if (qc) el.appendChild(qc);
    }
    if (!isUser && m.planReview && window.BridgeCards) {
      const pr = BridgeCards.renderPlanReviewCard(m.planReview);
      if (pr) el.appendChild(pr);
    }

    const isStoppedPartial = Boolean(m.userStopped || (curInterruptedInfo && curInterruptedInfo.userStopped && msgData.length && msgData[msgData.length - 1] === m));
    const footerHtml = UI.msgFooter({
      ts: m.ts || 0,
      showCopy: !!rawText,
      showQuote: !!rawText,
      statusHtml: m.type === 'pendingUserMessage'
        ? (m.deliveryUnknown === false ? '<span class="tag sub">Codex 已接收</span>' : '<span class="tag warn">待 Codex 确认</span>') :
        (m.interruptedPartial ? (isStoppedPartial ? '<span class="tag sub">已暂停</span>' : '<span class="tag warn">中断保留</span>') : ''),
    });
    if (footerHtml) {
      const tmpFoot = document.createElement('div');
      tmpFoot.innerHTML = footerHtml;
      const tools = tmpFoot.firstElementChild;
      if (tools) {
        const btnCopy = tools.querySelector('[data-act="copy"]');
        if (btnCopy) {
          btnCopy.onclick = () => {
            copyPlainText(rawText, '已复制');
            btnCopy.innerHTML = ICON_CHECK;
            setTimeout(() => { if (btnCopy.isConnected) btnCopy.innerHTML = ICON_COPY; }, 1400);
          };
        }
        const btnQuote = tools.querySelector('[data-act="quote"]');
        if (btnQuote) {
          btnQuote.onclick = () => addComposerContextChip({
            kind: 'quote',
            title: isUser ? '引用消息' : '引用回复',
            content: rawText, source: m.idx != null ? {idx:m.idx,ts:m.ts,ref:window.BridgeFlow?.ref(m)} : null,
          });
        }
        if (tools.children.length > 0) el.appendChild(tools);
      }
    }

    decorateCodeBlocks(el);
    return el;
  }

  function renderMsgs() {
    const listEl = document.getElementById('msgList');
    if (!listEl) return;
    const committedData = (historyPage?.messages || msgData).filter((m) => m && !isHiddenInternalNoticeMsg(m));
    const visibleData = committedData.slice();
    const confirmed = new Set([...curQueuedMsgs.map((q) => q.mid), ...visibleData.map((m) => m.submissionMid)].filter(Boolean));
    const pendSlice = historyPage ? [] : pendingMsgs.filter((p) => samePending(p) && !confirmed.has(p.mid));
    if (!historyPage && curTab === 'codex' && curPendingUserMessages.length) {
      const queuedIds = new Set(curQueuedMsgs.map((item) => item.id));
      const seenMids = new Set([...pendSlice.map((p) => p.mid), ...visibleData.map((m) => m.submissionMid),
        ...curQueuedMsgs.map((item) => item.mid)]);
      for (const submission of curPendingUserMessages) {
        if (queuedIds.has(submission.queueItemId) || seenMids.has(submission.mid)) continue;
        const entry = { ...submission, submissionMid: submission.mid, role: 'user', type: 'pendingUserMessage' };
        const next = visibleData.findIndex((m) => Number(m.ts || 0) > submission.ts);
        visibleData.splice(next < 0 ? visibleData.length : next, 0, entry);
      }
    }
    const start = historyPage ? 0 : Math.max(0, visibleData.length - msgCount);
    const slice = visibleData.slice(start);

    if (!slice.length && !pendSlice.length) {
      listEl.innerHTML = '<div class="side-empty">暂无对话记录</div>';
      renderInteractiveHost();
      return;
    }

    // Remove empty placeholder if present
    listEl.querySelectorAll(':scope > .side-empty').forEach((n) => n.remove());

    // Older button management
    let olderEl = listEl.querySelector(':scope > .load-older');
    const needOlder = historyPage ? historyPage.hasBefore : start > 0 || Number(slice[0]?.idx) > 0;
    if (needOlder) {
      if (!olderEl) {
        olderEl = document.createElement('div');
        olderEl.className = 'load-older';
        listEl.prepend(olderEl);
      }
      olderEl.innerHTML = `<button type="button" onclick="loadMoreMsgs()"><span class="dd-opt-row">${ICON_ARROW_UP_SM}<span>加载更早消息</span></span></button>`;
    } else if (olderEl) {
      olderEl.remove();
    }

    // Reconcile committed messages incrementally
    const existingMap = new Map();
    Array.from(listEl.children).forEach((ch) => {
      if (ch.dataset && ch.dataset.msgKey) existingMap.set(ch.dataset.msgKey, ch);
    });

    const allowedPlanSet = new Set();
    const suppressLastTurnPlan = !historyPage && hasActiveLivePlanSteps();
    let lastUserInData = -1;
    for (let i = committedData.length - 1; i >= 0; i--) {
      if (committedData[i].role === 'user') { lastUserInData = i; break; }
    }
    let turnCandidate = null;
    committedData.forEach((m, idx) => {
      if (!m) return;
      if (m.role === 'user') {
        if (turnCandidate) allowedPlanSet.add(turnCandidate);
        turnCandidate = null;
        return;
      }
      if (!isSystemNoticeMsg(m) && m.planSteps && m.planSteps.length) {
        if (!(suppressLastTurnPlan && idx > lastUserInData)) {
          turnCandidate = m;
        }
      }
    });
    if (turnCandidate) allowedPlanSet.add(turnCandidate);

    const desiredNodes = [];
    slice.forEach((m, i) => {
      const key = m.submissionMid ? 'submission_' + m.submissionMid :
        (m.idx != null ? 'idx_' + m.idx : 'm_' + (start + i));
      const allowPs = allowedPlanSet.has(m);
      const baseSig = msgBaseSig(m);
      const planSig = msgPlanSig(m, allowPs);
      const sig = baseSig + '::' + planSig;
      const prev = existingMap.get(key);
      if (prev && prev.dataset.msgSig === sig) {
        desiredNodes.push(prev);
      } else if (prev && prev.dataset.msgBaseSig === baseSig && allowPs && m.planSteps && m.planSteps.length && window.BridgeCards) {
        const card = prev.querySelector('.ab-steps-card');
        if (card && BridgeCards.updatePlanStepsCard(card, m.planSteps, { live: false, explanation: m.planExplanation || '' })) {
          prev.dataset.msgPlanSig = planSig;
          prev.dataset.msgSig = sig;
          desiredNodes.push(prev);
        } else {
          desiredNodes.push(buildMessageElement(m, key, sig, allowPs));
        }
      } else {
        desiredNodes.push(buildMessageElement(m, key, sig, allowPs));
      }
    });

    slice.forEach((m,i) => {
      if (m.idx == null) return;
      const el = desiredNodes[i];
      el.dataset.readingIdx = m.idx;
      if(m.turnId || m.turn_id) el.dataset.turnId=m.turnId||m.turn_id;
      else delete el.dataset.turnId;
      window.BridgeFlow?.decorate(el,m);
    });
    if (!historyPage) window.BridgeFlow?.resume();
    pendSlice.forEach((p) => {
      const key = 'pend_' + p.mid;
      const hasPendAtts = Boolean(p.attachments && p.attachments.length);
      const pendDisplay = cleanUserDisplayText(p.text || '', hasPendAtts);
      const pendCopyTxt = cleanUserDisplayText(p.rawText != null ? String(p.rawText) : String(p.text || ''), hasPendAtts);
      const sig = `${p.done ? 1 : 0}|${p.queued ? 1 : 0}|${pendDisplay.length}|${(p.attachments || []).length}`;
      const prev = existingMap.get(key);
      if (prev && prev.dataset.msgSig === sig) {
        desiredNodes.push(prev);
      } else {
        const el = document.createElement('div');
        el.className = 'msg user pending';
        el.dataset.msgKey = key;
        el.dataset.msgSig = sig;
        const stIcon = p.done
          ? `<span class="dd-opt-row" style="gap:3px;color:var(--ok)" title="已送达目标设备">${ICON_CHECK_SM} 已送达</span>`
          : (p.queued ? `<span class="dd-opt-row" style="gap:3px;color:var(--warn)" title="查看消息回执" role="button" tabindex="0" onclick="openQueueModal()" onkeydown="if(event.key==='Enter')openQueueModal()">${ICON_CLOCK_SM} 待核对</span>` : '<span class="s-run-dot" title="发送中"></span>');
        const footHtml = UI.msgFooter({ ts: p.ts || Date.now(), showCopy: !!pendCopyTxt, showQuote: !!pendCopyTxt, statusHtml: stIcon });
        el.innerHTML = `<div class="bubble" style="opacity:.72">${msgAttsHtml(p.attachments)}${pendDisplay ? md(pendDisplay) : ''}</div>${footHtml}`;
        const cp = el.querySelector('[data-act="copy"]');
        if (cp) cp.onclick = () => copyPlainText(pendCopyTxt, '已复制');
        const qt = el.querySelector('[data-act="quote"]');
        if (qt) qt.onclick = () => addComposerContextChip({ kind: 'quote', title: '引用消息', content: pendCopyTxt });
        desiredNodes.push(el);
      }
    });

    // Sync DOM order smoothly without touching unchanged nodes
    const keepSet = new Set(desiredNodes);
    Array.from(listEl.children).forEach((ch) => {
      if (ch.dataset && ch.dataset.msgKey && !keepSet.has(ch)) ch.remove();
    });
    let cursor = olderEl ? olderEl.nextElementSibling : listEl.firstElementChild;
    desiredNodes.forEach((node) => {
      if (node === cursor) {
        cursor = cursor.nextElementSibling;
      } else {
        listEl.insertBefore(node, cursor);
      }
    });

    if ((sseSource || sseHandOffPending || sseReconnectTimer) && sseCid === cur && sseHasReceivedEvent) {
      renderSseStream({ fromRenderMsgs: true });
    }
    renderInteractiveHost();
  }

  function renderInteractiveHost() {
    window.BridgeInbox?.syncCurrent();
    const host = document.getElementById('convCardsHost');
    if (!host) return;
    if (!cur) {
      if (host.firstChild) host.replaceChildren();
      return;
    }

    const prevMap = new Map();
    Array.from(host.children).forEach((ch) => {
      if (ch.dataset && ch.dataset.hostKey) prevMap.set(ch.dataset.hostKey, ch);
    });
    const desired = [];

    if (curSendErr && window.BridgeCards) {
      const errSig = JSON.stringify(curSendErr);
      const prevErr = prevMap.get('err');
      if (prevErr && prevErr.dataset.hostSig === errSig) {
        desired.push(prevErr);
      } else {
        const card = BridgeCards.renderErrorCard(curSendErr, () => send());
        card.dataset.hostKey = 'err';
        card.dataset.hostSig = errSig;
        desired.push(card);
      }
    }

    if (!isSessionRunningState(curLive) && (curLive === 'interrupted' || curInterruptedInfo)) {
      const reason = (curInterruptedInfo && curInterruptedInfo.reason) || window.curInterruptedReason || '';
      const userStopped = Boolean(curInterruptedInfo && curInterruptedInfo.userStopped);
      const mutableQueued = Array.isArray(curQueuedMsgs) ? curQueuedMsgs.filter(isBridgeQueueItem) : [];
      const hasQueue = mutableQueued.length > 0;
      const queueCount = mutableQueued.length;
      const intSig = `${curTab}|${cur}|${reason}|${userStopped ? 1 : 0}|${hasQueue ? queueCount : 0}`;
      const prevInt = prevMap.get('interrupted');
      if (prevInt && prevInt.dataset.hostSig === intSig) {
        desired.push(prevInt);
      } else if (window.BridgeCards) {
        const card = BridgeCards.renderInterruptedCard(curTab, cur, reason, { userStopped, hasQueue, queueCount });
        card.dataset.hostKey = 'interrupted';
        card.dataset.hostSig = intSig;
        desired.push(card);
      }
    }

    let renderedPollPlanSteps = false;
    const liveActive = isLiveExecutionActive();
    const hasInProgressTailMsg = Boolean(
      isSessionRunningState(curLive) &&
      msgData && msgData.length &&
      msgData[msgData.length - 1] &&
      msgData[msgData.length - 1].role === 'model' &&
      msgData[msgData.length - 1].status === 'inProgress' &&
      !(curLiveSteps && curLiveSteps.length) &&
      curLiveStepCount <= 0
    );
    const shouldRenderPollLive = Boolean(
      isSessionRunningState(curLive) && !sseRenderedSteps &&
      ((curLiveSteps && curLiveSteps.length) || curLiveStepCount > 0 || (liveActive && !hasInProgressTailMsg))
    );
    if (shouldRenderPollLive) {
      let wrap = prevMap.get('poll_live');
      if (!wrap) {
        wrap = document.createElement('div');
        wrap.className = 'msg model live-poll-msg';
        wrap.dataset.hostKey = 'poll_live';
        wrap.innerHTML = '<div class="poll-steps-slot"></div><div class="poll-plan-slot"></div>';
      }
      const stepsSlot = wrap.querySelector('.poll-steps-slot');
      const planSlot = wrap.querySelector('.poll-plan-slot');
      const lkey = `${curNode}|${curTab}|${cur}`;
      reconcileStepsWrap(stepsSlot, curLiveSteps, {
        liveKey: lkey,
        live: liveActive,
        stepCount: curLiveStepCount,
        placeholderText: '正在思考与执行中…',
      });
      if (planSlot && !sseRenderedPlanSteps && curLivePlanSteps && curLivePlanSteps.length && window.BridgeCards) {
        const existingCard = planSlot.querySelector('.ab-steps-card');
        if (existingCard && BridgeCards.updatePlanStepsCard(existingCard, curLivePlanSteps, { live: true })) {
          renderedPollPlanSteps = true;
        } else {
          planSlot.innerHTML = '';
          const ps = BridgeCards.renderPlanStepsCard(curLivePlanSteps, { live: true });
          if (ps) {
            planSlot.appendChild(ps);
            renderedPollPlanSteps = true;
          }
        }
      } else if (planSlot && planSlot.firstChild) {
        planSlot.innerHTML = '';
      }
      desired.push(wrap);
    }

    if (isSessionRunningState(curLive) && !sseRenderedPlanSteps && !renderedPollPlanSteps && curLivePlanSteps && curLivePlanSteps.length && window.BridgeCards) {
      let ps = prevMap.get('live_plan');
      if (ps && ps.classList.contains('ab-steps-card') && BridgeCards.updatePlanStepsCard(ps, curLivePlanSteps, { live: true })) {
        desired.push(ps);
      } else {
        ps = BridgeCards.renderPlanStepsCard(curLivePlanSteps, { live: true });
        if (ps) {
          ps.dataset.hostKey = 'live_plan';
          desired.push(ps);
        }
      }
    } else if (!isSessionRunningState(curLive) && !sseRenderedPlanSteps && curOrphanPlanSteps && curOrphanPlanSteps.length && window.BridgeCards) {
      let ops = prevMap.get('orphan_plan');
      if (ops && ops.classList.contains('ab-steps-card') && BridgeCards.updatePlanStepsCard(ops, curOrphanPlanSteps, { live: false, explanation: curOrphanPlanExpl || '' })) {
        desired.push(ops);
      } else {
        ops = BridgeCards.renderPlanStepsCard(curOrphanPlanSteps, { live: false, explanation: curOrphanPlanExpl || '' });
        if (ops) {
          ops.dataset.hostKey = 'orphan_plan';
          desired.push(ops);
        }
      }
    }

    // Show pending interactions not yet materialized in #msgList or currently rendered in #sseStreamHost
    const { iids: committedIids, planFps: committedPlanFps } = getCommittedInteractionSets();
    (curPendingInteractions || []).forEach((ix, idx) => {
      if (!ix || ix.status !== 'pending') return;
      if (ix.kind === 'permission') return;
      if (ix.kind === 'plan_review' && curSessionMode !== 'plan') return;
      if (ix.interactionId && (committedIids.has(ix.interactionId) || sseRenderedIids.has(ix.interactionId))) return;
      if (ix.kind === 'plan_review') {
        const fp = planReviewFingerprint(ix);
        if (fp && (committedPlanFps.has(fp) || sseRenderedPlanFps.has(fp))) return;
      }
      const hk = 'ix_' + (ix.interactionId || idx);
      const hSig = `${ix.kind}:${ix.status}:${ix.updated_ms || ''}:${(ix.plan || '').length}`;
      const prevIx = prevMap.get(hk);
      if (prevIx && prevIx.dataset.hostSig === hSig) {
        desired.push(prevIx);
        return;
      }
      const c = ix.kind === 'plan_review'
        ? BridgeCards.renderPlanReviewCard(ix)
        : BridgeCards.renderQuestionCard(ix);
      if (c) {
        c.dataset.hostKey = hk;
        c.dataset.hostSig = hSig;
        desired.push(c);
      }
    });

    desired.push(...(window.BridgeInbox?.reviewCards(prevMap) || []));
    const keepSet = new Set(desired);
    Array.from(host.children).forEach((ch) => {
      if (!keepSet.has(ch)) ch.remove();
    });
    let cursor = host.firstElementChild;
    desired.forEach((node) => {
      if (node === cursor) {
        cursor = cursor.nextElementSibling;
      } else {
        host.insertBefore(node, cursor);
      }
    });
  }

  function openMsgActionSheet(text, codeText, message) {
    const body = document.getElementById('msgActionBody');
    if (!body) return;
    body.innerHTML =
      UI.sheetItem({ id: 'maCopyAll', iconHtml: ICON_COPY, label: '复制全文', chevron: false }) +
      (codeText ? UI.sheetItem({ id: 'maCopyCode', iconHtml: ICON_CODE, label: '复制代码块', chevron: false }) : '') +
      UI.sheetItem({ id: 'maQuote', iconHtml: ICON_QUOTE, label: '作为引用加入输入区', chevron: false });
    document.getElementById('maCopyAll').onclick = () => { closeSheet('msgActionSheet'); copyPlainText(text, '消息已复制'); };
    if (codeText) document.getElementById('maCopyCode').onclick = () => { closeSheet('msgActionSheet'); copyPlainText(codeText, '代码已复制'); };
    document.getElementById('maQuote').onclick = () => {
      closeSheet('msgActionSheet');
      addComposerContextChip({ kind: 'quote', title: '引用内容', content: String(text || '') });
    };
    if (message?.idx != null) window.BridgeFlow?.actions(body,message);
    openTrackedSheet('msgActionSheet');
  }

  function prunePending(incoming, targetCid = cur) {
    if (!pendingMsgs.length) return;
    const tail = (incoming || []).slice(-8).filter((m) => m && m.role === 'user');
    const now = Date.now();
    pendingMsgs = pendingMsgs.filter((p) => {
      if (!samePending(p, targetCid)) return true;
      if (!p.done || p.queued) return true;
      const ttl = (p.serverQueued && curLive === 'running') ? 600000 : 60000;
      if (now - p.ts > ttl) return false;
      const rawKey = (p.rawText != null ? String(p.rawText) : String(p.text || '')).slice(0, 200);
      if (curTab === 'codex') {
        const attIds = (p.attachments || []).map((a) => a.id).filter(Boolean);
        return !tail.some((m) => {
          if (m.submissionMid === p.mid) return true;
          const atts = m.attachments || [];
          return m.ts >= (p.submittedAt || p.ts) - 5000 &&
            attIds.every((id) => atts.some((a) => a.id === id)) &&
            (rawKey ? String(m.text || '').includes(rawKey) : atts.length > 0);
        });
      }
      if (!rawKey) {
        return !tail.some((m) => Array.isArray(m.attachments) && m.attachments.length > 0 && (!m.ts || m.ts >= p.ts - 5000));
      }
      return !tail.some((m) => String(m.text || '').includes(rawKey));
    });
  }

  // A bounded reading window. Live snapshots and stream hand-off stay independent.
  let historyPage = null, pageEpoch = 0, pageLoading = false;
  function resetPage() {
    historyPage = null; ++pageEpoch; pageLoading = false;
    document.getElementById('msgScroll')?.classList.remove('reading-past');
    document.getElementById('pageNext').hidden = true;
    window.BridgeFlow?.resetReading();
  }
  function latest() {
    if (historyPage || pageLoading) { resetPage(); renderMsgs(); }
    scrollToBottom(false);
    window.BridgeFlow?.atLatest();
  }
  async function readPage(direction, target = {}) {
    if (!cur || (pageLoading && direction !== 'jump')) return;
    const before = direction === 'before', jump = direction === 'jump';
    const current = historyPage?.messages || msgData.slice(-msgCount);
    const first = current[0]?.idx, last = current.at(-1)?.idx;
    if (!jump && (first == null || last == null)) return;
    const epoch = ++pageEpoch, key = getSessionDraftKey(), list = document.getElementById('msgList');
    const sc = document.getElementById('msgScroll');
    const anchor = jump ? target.idx : before ? first : last;
    const selector = '[data-reading-idx="' + Number(anchor) + '"]';
    const query = before ? '&before_idx=' + first : '&around_idx=' + (jump ? Number(anchor) : Number(last) + 1);
    pageLoading = true;
    try {
      const j = await api(buildTranscriptUrl(curTab, cur, 40, query), {nodeId:curNode, priority:'high', signal:convAbortCtl?.signal});
      if (epoch !== pageEpoch || key !== getSessionDraftKey()) return;
      if (!j?.ok || !Array.isArray(j.messages)) throw new Error(j?.error || '加载失败');
      const found = jump && j.messages.find(m => m.idx === Number(anchor));
      if (jump && (!found || (target.ts && found.ts !== target.ts) || (target.ref && BridgeFlow.ref(found) !== target.ref))) {
        toast('原消息已变更，请重新搜索'); return;
      }
      const oldY = list.querySelector(selector)?.getBoundingClientRect().top;
      let rows = jump ? j.messages : before ? j.messages.concat(current) : current.concat(j.messages.filter(m => m.idx > last));
      const protectedNode = Array.from(list.children).some(n => n.contains(document.activeElement) ||
        (window.getSelection()?.isCollapsed === false && window.getSelection().containsNode(n,true)) ||
        Array.from(n.querySelectorAll('audio,video')).some(m => !m.paused));
      const trim = !protectedNode && rows.length > 80;
      if (trim) rows = before ? rows.slice(0,80) : rows.slice(-80);
      if (!rows.length) return;
      historyPage = { messages: rows,
        hasBefore: jump || before ? !!j.hasBefore : trim || !!historyPage?.hasBefore,
        hasAfter: jump || !before ? !!j.hasAfter : trim || !!historyPage?.hasAfter };
      sc.classList.add('reading-past');
      const next = document.getElementById('pageNext');
      next.hidden = false;
      next.querySelector('button').textContent = historyPage.hasAfter ? '加载后续消息' : '回到最新';
      renderMsgs();
      const el = list.querySelector(selector);
      if (el && jump) {
        el.scrollIntoView({block:'start',behavior:'instant'});
        sc.scrollTop += Number(target.offset || 0);
        el.classList.add('flow-hit');
        setTimeout(() => el.classList.remove('flow-hit'), 1500);
      } else if (el && oldY != null) sc.scrollTop += el.getBoundingClientRect().top - oldY;
      updateScrollBottomBtn();
    } catch(e) { if (epoch === pageEpoch && e.name !== 'AbortError') toast(e.message || '未能读取历史'); }
    finally { if (epoch === pageEpoch) pageLoading = false; }
  }
  window.loadMoreMsgs = () => readPage('before');
  function nextPage() { return historyPage?.hasAfter ? readPage('next') : latest(); }

  function isNearBottom() {
    if (historyPage) return false;
    const scroller = document.getElementById('msgScroll');
    return (scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight) < 120;
  }

  function updateScrollBottomBtn() {
    const scroller = document.getElementById('msgScroll');
    const btn = document.getElementById('scrollBottomBtn');
    if (!btn || !cur) { if (btn) btn.classList.remove('show', 'has-new'); return; }
    const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
    if (historyPage || dist > 160) {
      btn.classList.add('show');
      btn.classList.toggle('has-new', hasNewBelow);
      btn.title = hasNewBelow ? '有新回复 · 回到底部' : '回到底部';
    } else {
      hasNewBelow = false;
      btn.classList.remove('show', 'has-new');
    }
  }

  window.scrollToBottom = function (smooth) {
    if (historyPage) return;
    const scroller = document.getElementById('msgScroll');
    hasNewBelow = false;
    scroller.scrollTo({ top: scroller.scrollHeight, behavior: smooth ? 'smooth' : 'auto' });
    if (cur && msgData.length) {
      let mx = 0;
      msgData.forEach((m) => { if (m.ts && m.ts > mx) mx = m.ts; });
      if (mx) markRead(cur, mx);
    }
    setTimeout(updateScrollBottomBtn, smooth ? 260 : 20);
  };

  function updateHeaderMeta(j) {
    document.getElementById('chatTitle').textContent = j.title || '会话';
    curProjectName = j.project || '';
    curWsPath = cleanWsPath(j.ws || '');
    refreshOpenModelViews();
  }

  window.openDotMain = async function () {
    const node = curNode, id = cur;
    const bucket = getSessionBucket('codex', node, false);
    const known = !bucket?.fromIdb && !bucket?.mirrored && bucket?.all.find(row => isDotMain(row.id));
    if (known) return window.selectSession(known.id);
    // Direct archive links can open before the list arrives. Resolve only the
    // signed-in identity here, without scanning every local Codex thread.
    const main = await api('/api/codex/dot-main', {nodeId: node}).catch(() => null);
    if (node !== curNode || id !== cur || curTab !== 'codex') return;
    if (!main?.ok || !isDotMain(main.id)) return toast('无法连接 PHD 主会话，请检查 PHD 是否已启动并登录');
    return window.selectSession(main.id);
  };

  function syncLayoutState() {
    const readOnly = !!isDot(cur) && !isDotMain(cur);
    document.body.classList.toggle('dot-main', !!isDotMain(cur));
    if (!isDotMain(cur)) updateDotProgress('', '');
    document.body.classList.toggle('dot-readonly', readOnly);
    document.getElementById('dotReadOnly').hidden = !readOnly;
    document.getElementById('dotOpenMain').hidden = !readOnly;
    const prevView = document.body.getAttribute('data-view') || '';
    if (typeof syncSplitInput==='function') syncSplitInput();
    const nextView = webMode ? 'web' : (cur ? 'chat' : 'list');
    cancelSideLongPress();
    document.body.setAttribute('data-view', nextView);
    window.BridgeRemote?.refresh();
    if (nextView !== 'chat' && wsDrawerOpen) toggleWsDrawer(false);
    syncMobileBottomNav();
    syncThemeColorMeta();
    document.getElementById('emptyPane').style.display = (cur || webMode) ? 'none' : 'flex';
    document.getElementById('chatPane').classList.toggle('on', !webMode && !!cur);
    const wp = document.getElementById('webPane');
    if (wp) wp.classList.toggle('on', webMode);
    const wb = document.getElementById('webMountsBtn');
    if (wb) {
      wb.classList.toggle('active', webMode);
      wb.title = webMode ? '返回对话 / 应用列表' : '应用';
    }
    if (prevView !== nextView) {
      closePopMenus();
      closeSheet('msgActionSheet');
      closeSheet('mobileSheet');
    }
    if (!cur) {
      curGoal = null;
      curProjectName = '';
      curWsPath = '';
      curLiveSource = '';
      curLiveSteps = [];
      curLiveStepCount = 0;
      curTurnCommittedStepCount = 0;
      curLastActivityTs = 0;
      curLastProgSig = '';
      curLivePlanSteps = [];
      curPendingInteractions = [];
      curInterruptedInfo = null;
      curSendErr = null;
      curQueuedMsgs = [];
      curQueuePaused = false;
      editingQueueId = '';
      editingQueueSessionKey = '';
      editingQueuePrevDraft = null;
      editingNativeQueueItem = null;
      busyQueueIds.clear();
      window.curInterruptedReason = '';
      liveExtrasSig = '';
      curModelId = '';
      curEffortVal = '';
      lastScrollerHeight = 0;
      kbPinBottomUntil = 0;
      closePopMenus();
      renderQueuedTray();
      if (typeof renderComposerEditBar === 'function') renderComposerEditBar();
      renderInteractiveHost();
    } else {
      requestAnimationFrame(() => {
        const sc = document.getElementById('msgScroll');
        if (sc && sc.clientHeight) lastScrollerHeight = sc.clientHeight;
      });
    }
    if (webMode) {
      closeSse({ silent: true });
    } else if (prevView === 'web' && cur && isSessionRunningState(curLive) && !sseSource) {
      syncSseStream();
    }
    renderGoal();
    updateStopAndLiveUI();
    updateModeTogglePill();
    renderHeaderModelBtn();
  }

  function isEditingQueueActive() {
    return Boolean(
      cur && editingQueueId &&
      (!editingQueueSessionKey || editingQueueSessionKey === getSessionDraftKey())
    );
  }

  // Never derive destructive actions from the mere existence of an agent endpoint.
  let currentExecution = null;
  const pendingStops = new Map();
  const stepAnchors = new Map();
  function acceptExecution(raw) {
    currentExecution = raw ? { key: getSessionDraftKey(), raw } : null;
    const pending = pendingStops.get(getSessionDraftKey());
    if (pending && (raw?.running === false || (raw?.revision && pending.revision && raw.revision !== pending.revision))) {
      pendingStops.delete(getSessionDraftKey());
    }
  }

  function executionState() {
    const running = Boolean(cur && isSessionRunningState(curLive));
    const raw = currentExecution?.key === getSessionDraftKey() ? currentExecution.raw : null;
    const desktop = curLiveSource === 'desktop' || raw?.owner === 'desktop';
    const owner = desktop ? 'desktop' : raw?.owner || curLiveSource || 'unknown';
    const confirmed = Boolean(raw && raw.running === running && raw.owner === owner && raw.revision);
    return { owner, running, revision: confirmed ? raw.revision : undefined,
      canSend: isDotMain(cur) ? Boolean(confirmed && raw.canSend && !running) : raw?.canSend !== false,
      canStop: Boolean(confirmed && running && raw.canStop && apiBase().stop),
      canSteer: Boolean(confirmed && running && raw.canSteer),
      canStopAndSend: Boolean(confirmed && running && raw.canStopAndSend),
      reason: raw?.reason || (desktop ? '请在桌面端停止' : '执行权限待核实') };
  }

  function jumpToProgress() {
    const scroller = document.getElementById('msgScroll');
    if (!scroller) return;
    const key = getSessionDraftKey();
    const anchor = stepAnchors.get(key);
    if (anchor) {
      stepAnchors.delete(key);
      if (anchor.history) {
        historyPage = anchor.history;
        scroller.classList.add('reading-past');
        const next = document.getElementById('pageNext');
        next.hidden = false;
        next.querySelector('button').textContent = historyPage.hasAfter ? '加载后续消息' : '回到最新';
        renderMsgs();
        updateScrollBottomBtn();
      }
      if (anchor.el?.isConnected) scroller.scrollTop += anchor.el.getBoundingClientRect().top - anchor.top;
      else scroller.scrollTop = anchor.scroll;
      syncComposerActionBtn();
      return;
    }
    const live = document.querySelector('#sseStreamHost .steps-wrap, #convCardsHost .steps-wrap');
    if (historyPage) {
      stepAnchors.clear();
      stepAnchors.set(key, {history:historyPage, scroll:scroller.scrollTop});
      latest();
      syncComposerActionBtn();
      return;
    }
    if (!live) { latest(); return; }
    if (!isNearBottom()) {
      const el = Array.from(scroller.querySelectorAll('.msg')).find(n => n.getBoundingClientRect().bottom > scroller.getBoundingClientRect().top);
      stepAnchors.clear();
      stepAnchors.set(key, {el, top: el?.getBoundingClientRect().top, scroll: scroller.scrollTop});
    }
    const toggle = live.querySelector('.steps-toggle');
    if (toggle && !live.classList.contains('open') && live.querySelector('.steps-list')) toggle.click();
    live.scrollIntoView({block:'center'});
    syncComposerActionBtn();
  }

  function syncComposerProgress(caps, hasInput, offline) {
    const strip = document.getElementById('composeProgress');
    if (!strip) return;
    const key = getSessionDraftKey();
    const pending = pendingStops.get(key);
    const unknown = outboxCache.some(it => samePending(it) && !deliveryBusy.has(it.mid));
    const liveSteps = sseCid === cur && sseState.steps?.length ? sseState.steps : curLiveSteps;
    const last = liveSteps?.[liveSteps.length - 1];
    const summary = cleanStepSummaryText(sseCid === cur && sseState.bgSummary || last?.summary || last?.name);
    const trigger = strip.querySelector('.compose-stage');
    const stop = strip.querySelector('.compose-stop');
    const receipts = strip.querySelector('.compose-receipts');
    const back = stepAnchors.has(key);
    const description = !cur ? '' : offline ? '连接已中断，保留草稿' : pending ? '正在核对停止结果'
      : back ? '回到阅读位置' : !caps.canSend ? caps.reason : caps.running
      ? (caps.owner === 'desktop' ? '桌面执行中' + (summary ? ' · ' + summary : '') : summary || (sseCid === cur && sseState.text ? '正在输出回复' : '已接收，等待输出'))
      : unknown ? '发送回执待核对' : '';
    strip.hidden = !description;
    if (!description) return;
    if (trigger.textContent !== description) trigger.textContent = description;
    trigger.title = description;
    trigger.disabled = offline || (!caps.running && !back) || !!pending;
    strip.classList.toggle('is-waiting', Boolean(offline || pending || !caps.canSend || !caps.running));
    stop.hidden = !hasInput || !caps.canStop || !!pending || offline;
    receipts.hidden = !unknown;
  }

  function syncComposerActionBtn() {
    const btn = document.getElementById('sendBtn');
    if (!btn) return;
    const ta = document.getElementById('inp');
    const editing = isEditingQueueActive();
    const uploading = getSessionUploads().length > 0;
    const hasInput = Boolean(ta?.value.trim() || pendingAtts.length || pendingContexts.length || uploading);
    const caps = executionState();
    const stopping = pendingStops.has(getSessionDraftKey());
    const offline = deliveryOffline(curNode);
    const primaryStop = caps.running && (!hasInput || isDotMain(cur)) && !editing;
    const queue = caps.running || hasWaitingMessages();
    const symbol = primaryStop && caps.canStop && !stopping;
    const label = primaryStop ? (stopping ? '核对中' : symbol ? '停止当前回合' : caps.owner === 'desktop' ? '桌面执行' : '执行中')
      : editing ? '保存' : queue ? '排队' : '发送';
    btn.dataset.mode = primaryStop ? 'stop' : 'send';
    if (symbol && !btn.classList.contains('is-stop')) btn.innerHTML = ICON_STOP_SQ;
    if (!symbol && btn.textContent !== label) btn.textContent = label;
    btn.classList.toggle('is-stop', symbol);
    const hint = offline ? '目标设备离线，草稿保留在本机' : primaryStop && !caps.canStop ? caps.reason
      : editing ? '保存并放回队列' : !caps.canSend ? caps.reason : uploading ? '请先完成上传或移除未传完的附件'
      : queue && !primaryStop ? '加入队列' : label;
    if (btn.title !== hint) btn.title = hint;
    btn.setAttribute('aria-label', hint);
    btn.disabled = !cur || offline || stopping || (primaryStop ? !caps.canStop :
      !hasInput || isSending() || (editing ? editLease?.state==='pending' || busyQueueIds.has(editingQueueId) || editingNativeQueueItemChanged() : !caps.canSend));
    const opt = document.getElementById('composeIntent');
    if (opt) opt.hidden = !hasInput || editing || !(caps.canSteer || caps.canStopAndSend) || btn.disabled || uploading;
    syncComposerProgress(caps, hasInput || editing, offline);
    updateComposerHint();
  }

  function updateStopAndLiveUI() {
    window.BridgeRemote?.refresh();
    syncComposerActionBtn();
    syncAgentTabStates();
  }

  function buildTranscriptUrl(tab, sid, limitVal, extra = '') {
    const ep = AGENTS[tab] && AGENTS[tab].transcript;
    if (!ep) return '';
    return ep(sid, extra).replace(/([?&]limit=)\d+/, '$1' + String(limitVal));
  }

  function preemptBackgroundPreloadsFor(targetNode, targetTab, targetSid) {
    const keepKey = targetSid ? transcriptCacheKey(targetNode, targetTab, targetSid) : '';
    for (const [key, entry] of inflightTranscriptMap.entries()) {
      if (keepKey && key === keepKey) {
        entry.isPreload = false;
        continue;
      }
      if (entry.isPreload) {
        try { entry.abortCtl.abort(); } catch (e) {}
        inflightTranscriptMap.delete(key);
        if (entry.job && (entry.job.retries || 0) < 3) {
          enqueuePreload({ ...entry.job, retries: (entry.job.retries || 0) + 1 }, { front: false, skipPump: true });
        }
      }
    }
  }

  function fetchAndCacheTranscript(node, tab, sid, opt = {}) {
    const key = transcriptCacheKey(node, tab, sid);
    const existing = inflightTranscriptMap.get(key);
    if (existing) {
      if (!opt.isPreload && existing.isPreload) existing.isPreload = false;
      if (opt.signal) {
        if (opt.signal.aborted) existing.abortCtl.abort();
        else opt.signal.addEventListener('abort', () => existing.abortCtl.abort(), { once: true });
      }
      return existing.promise;
    }

    const abortCtl = new AbortController();
    const onCallerAbort = () => abortCtl.abort();
    if (opt.signal) {
      if (opt.signal.aborted) abortCtl.abort();
      else opt.signal.addEventListener('abort', onCallerAbort, { once: true });
    }
    const entry = {
      abortCtl,
      isPreload: !!opt.isPreload,
      job: opt.job || null,
      promise: null,
    };

    entry.promise = (async () => {
      let cached = opt.baseCached || getHotTranscript(node, tab, sid);
      if (!cached && window.BridgeIDB && !opt.skipDiskRead) {
        cached = await BridgeIDB.getTranscript(node, tab, sid);
      }
      if (abortCtl.signal.aborted) return { ok: false, aborted: true };

      const reqLimit = Number(opt.limit || 12);
      const canDelta = opt.allowDelta !== false &&
        tab !== 'workbuddy' &&
        (reqLimit <= 12 || !!opt.allowDeltaAbove12) &&
        cached && Array.isArray(cached.messages) && cached.messages.length > 0 &&
        cached.messages.every((m) => m && m.idx != null && Number.isFinite(Number(m.idx)));
      const maxIdx = canDelta
        ? cached.messages.reduce((mx, m) => Math.max(mx, Number(m.idx)), -1)
        : -1;
      const afterIdx = (canDelta && maxIdx > 2) ? (maxIdx - 2) : -1;
      const extra = afterIdx >= 0 ? `&after_idx=${afterIdx}` : '';

      let startedAt = performance.now();
      const j = await api(buildTranscriptUrl(tab, sid, reqLimit, extra), {
        nodeId: node,
        signal: abortCtl.signal,
        priority: opt.priority || (entry.isPreload ? 'low' : 'high'),
      });
      if (!j || !j.ok) return { ok: false, response: j, aborted: false };

      let finalResp = j;
      let merged = j.messages || [];
      if (afterIdx >= 0 && j.delta && j.totalCount != null && Number(j.totalCount) < maxIdx) {
        startedAt = performance.now();
        finalResp = await api(buildTranscriptUrl(tab, sid, reqLimit, ''), {
          nodeId: node,
          signal: abortCtl.signal,
          priority: opt.priority || (entry.isPreload ? 'low' : 'high'),
        });
        if (!finalResp || !finalResp.ok) return { ok: false, response: finalResp, aborted: false };
        merged = finalResp.messages || [];
      } else if (finalResp.delta && afterIdx >= 0 && cached && Array.isArray(cached.messages)) {
        const map = new Map(cached.messages.map((m, idx) => [m.idx != null ? m.idx : ('_p' + idx), m]));
        merged.forEach((m, idx) => { map.set(m.idx != null ? m.idx : ('_d' + idx), m); });
        merged = Array.from(map.values()).sort((a, b) => Number(a.idx || 0) - Number(b.idx || 0));
      }

      const listMeta = findRawSessionMeta(node, tab, sid) || opt.expectedMeta || null;
      const resolvedLive = finalResp.live != null ? finalResp.live : ((listMeta && listMeta.live) || '');
      const resolvedProgSig = finalResp.progressSig || (listMeta && listMeta.progressSig) || '';
      const resolvedProgTs = Number(finalResp.lastProgressTs || (listMeta && listMeta.lastProgressTs) || 0);
      const maxMsgTs = merged.reduce((mx, m) => Math.max(mx, Number((m && m.ts) || 0)), 0);
      const resolvedLastMsgTs = Number(finalResp.lastMsgTs || (listMeta && listMeta.lastMsgTs) || maxMsgTs || 0);
      const stamp = sessionSyncStamp({
        live: resolvedLive,
        progressSig: resolvedProgSig,
        lastProgressTs: resolvedProgTs,
        lastMsgTs: resolvedLastMsgTs,
      }) || (opt.stamp || '');

      const cacheRec = {
        title: finalResp.title || (listMeta && listMeta.title) || (cached && cached.title) || '',
        ws: finalResp.ws || (listMeta && listMeta.ws) || (cached && cached.ws) || '',
        project: finalResp.project || (listMeta && listMeta.project) || (cached && cached.project) || '',
        model: finalResp.model || (cached && cached.model) || '',
        mode: finalResp.mode || (cached && cached.mode) || 'default',
        live: resolvedLive,
        execution: finalResp.execution || null,
        dotText: finalResp.dotText, dotNotice: finalResp.dotNotice,
        liveSource: finalResp.liveSource ?? (listMeta && listMeta.liveSource) ?? '',
        progressSig: resolvedProgSig,
        lastProgressTs: resolvedProgTs,
        lastMsgTs: resolvedLastMsgTs,
        syncStamp: stamp,
        liveSteps: finalResp.liveSteps || [],
        liveStepCount: Math.max(Number(finalResp.liveStepCount || 0), (finalResp.liveSteps || []).length),
        turnCommittedStepCount: Number(finalResp.turnCommittedStepCount || 0),
        livePlanSteps: finalResp.livePlanSteps || [],
        lastTurnPlanSteps: finalResp.lastTurnPlanSteps || [],
        lastTurnPlanExplanation: finalResp.lastTurnPlanExplanation || '',
        pendingInteractions: finalResp.pendingInteractions || [],
        queuedMessages: Array.isArray(finalResp.queuedMessages) ? finalResp.queuedMessages : [],
        pendingUserMessages: finalResp.pendingUserMessages || [],
        queuePaused: Boolean(finalResp.queuePaused),
        goal: finalResp.goal !== undefined ? finalResp.goal : null,
        subagents: finalResp.subagents || [],
        interruptedReason: finalResp.interruptedReason || '',
        interruptedInfo: finalResp.interruptedInfo || null,
        messages: merged,
        ts: Date.now(),
      };

      if (staleTranscript(node, tab, sid, startedAt)) return { ok: false, aborted: true };
      if (!isOldCodexDesktopStatus(node, tab, sid, resolvedLive, startedAt)) {
        setHotTranscript(node, tab, sid, cacheRec);
        if (window.BridgeIDB) {
          const save = BridgeIDB.saveTranscript(node, tab, sid, cacheRec);
          if (isDotMain(sid, tab)) save.catch(() => {});
          else await save;
        }
      }
      return { ok: true, data: cacheRec, startedAt, aborted: false };
    })().catch((e) => {
      if ((e && e.name === 'AbortError') || abortCtl.signal.aborted) return { ok: false, aborted: true };
      return { ok: false, error: e, aborted: false };
    }).finally(() => {
      if (opt.signal) {
        try { opt.signal.removeEventListener('abort', onCallerAbort); } catch (e) {}
      }
      if (inflightTranscriptMap.get(key) === entry) {
        inflightTranscriptMap.delete(key);
      }
    });

    inflightTranscriptMap.set(key, entry);
    return entry.promise;
  }

  function getPreloadAllowance() {
    if (IS_EMBEDDED_FRAME || webMode) return { allowed: false, waitMs: 0 };
    if (curNode !== 'local') {
      const nodeObj = Array.isArray(nodeList) ? nodeList.find((n) => n.id === curNode) : null;
      if (isWeakNetwork() || (nodeObj && nodeObj.quality === 'poor')) {
        return { allowed: false, waitMs: 0 };
      }
    }
    if (hasActiveChat()) {
      if (activeChatFetchCount > 0 || isSessionRunningState(curLive) || isWeakNetwork()) {
        return { allowed: false, waitMs: 0 };
      }
      // Warm just the native destination while reading a Dot archive. Keep
      // the usual idle delay and concurrency budget for all other preloads.
      const next = preloadQueue[0];
      if (isDot(cur) && !isDotMain(cur) && next?.node === curNode && isDotMain(next.sid, next.tab)) {
        return { allowed: true, maxConcurrency: 1 };
      }
      const since = Date.now() - lastActiveChatFetchTs;
      if (since < 1500) {
        return { allowed: false, waitMs: 1500 - since };
      }
      return { allowed: true, maxConcurrency: 1 };
    }
    return { allowed: true, maxConcurrency: isWeakNetwork() ? 1 : 2 };
  }

  function schedulePreloadPump(delayMs = 0) {
    if (preloadPumpTimer) {
      clearTimeout(preloadPumpTimer);
      preloadPumpTimer = null;
    }
    preloadPumpTimer = setTimeout(() => {
      preloadPumpTimer = null;
      pumpPreloadQueue();
    }, Math.max(0, delayMs));
  }

  function enqueuePreload(job, opt = {}) {
    if (!job || !job.sid || !AGENTS[job.tab] || !AGENTS[job.tab].transcript) return;
    if (job.node === curNode && job.tab === curTab && job.sid === cur) return;
    const key = transcriptCacheKey(job.node, job.tab, job.sid);
    if (syncedStampMap.get(key) === job.stamp) return;
    if (inflightTranscriptMap.has(key)) return;

    const existingIdx = preloadQueue.findIndex((q) => transcriptCacheKey(q.node, q.tab, q.sid) === key);
    if (existingIdx >= 0) {
      const old = preloadQueue[existingIdx];
      old.stamp = job.stamp || old.stamp;
      old.meta = job.meta || old.meta;
      if (opt.front && !old.urgent) {
        old.urgent = true;
        preloadQueue.splice(existingIdx, 1);
        preloadQueue.unshift(old);
      }
    } else if (opt.front) {
      preloadQueue.unshift(job);
    } else {
      preloadQueue.push(job);
    }
    while (preloadQueue.length > 24) preloadQueue.pop();
    if (!opt.skipPump) schedulePreloadPump(0);
  }

  function pumpPreloadQueue() {
    if (!preloadQueue.length) return;
    const allow = getPreloadAllowance();
    if (!allow.allowed) {
      if (allow.waitMs > 0) schedulePreloadPump(allow.waitMs);
      return;
    }
    while (activePreloadCount < allow.maxConcurrency && preloadQueue.length) {
      const job = preloadQueue.shift();
      if (!job || !job.sid) continue;
      if (job.node === curNode && job.tab === curTab && job.sid === cur) continue;
      const key = transcriptCacheKey(job.node, job.tab, job.sid);
      if (syncedStampMap.get(key) === job.stamp) continue;
      if (inflightTranscriptMap.has(key)) continue;

      activePreloadCount++;
      fetchAndCacheTranscript(job.node, job.tab, job.sid, {
        isPreload: true,
        priority: 'low',
        limit: 12,
        stamp: job.stamp,
        expectedMeta: job.meta,
        job,
      }).finally(() => {
        activePreloadCount = Math.max(0, activePreloadCount - 1);
        if (preloadQueue.length) schedulePreloadPump(40);
      });
    }
  }

  function checkAndEnqueueIfStale(node, tab, s, stamp, urgent) {
    if (!s || !s.id) return;
    const key = transcriptCacheKey(node, tab, s.id);
    if (syncedStampMap.get(key) === stamp) return;
    const hot = getHotTranscript(node, tab, s.id);
    if (hot) {
      const sigOk = Boolean(s.progressSig && hot.progressSig && s.progressSig === hot.progressSig);
      if (hot.syncStamp === stamp || sigOk) {
        syncedStampMap.set(key, stamp);
        return;
      }
      enqueuePreload({ node, tab, sid: s.id, stamp, meta: s, urgent: !!urgent }, { front: !!urgent });
      return;
    }
    if (!window.BridgeIDB) {
      enqueuePreload({ node, tab, sid: s.id, stamp, meta: s, urgent: !!urgent }, { front: !!urgent });
      return;
    }
    BridgeIDB.getTranscript(node, tab, s.id).then((idbRec) => {
      if (node !== curNode) return;
      if (syncedStampMap.get(key) === stamp) return;
      if (idbRec && idbRec.messages && idbRec.messages.length) {
        const sigOk = Boolean(s.progressSig && idbRec.progressSig && s.progressSig === idbRec.progressSig);
        if ((idbRec.syncStamp && idbRec.syncStamp === stamp) || sigOk) {
          setHotTranscript(node, tab, s.id, idbRec);
          syncedStampMap.set(key, stamp);
          return;
        }
      }
      enqueuePreload({ node, tab, sid: s.id, stamp, meta: s, urgent: !!urgent }, { front: !!urgent });
    }).catch(() => {
      enqueuePreload({ node, tab, sid: s.id, stamp, meta: s, urgent: !!urgent }, { front: !!urgent });
    });
  }

  function inspectSessionsForPreload(node, tab, list) {
    if (!Array.isArray(list) || !list.length) return;
    const topCompleted = [];
    const pinnedCompleted = [];
    for (const s of list) {
      if (!s || !s.id || s.draft) continue;
      const key = transcriptCacheKey(node, tab, s.id);
      const prevLive = prevSessionLiveMap.get(key);
      const nowRunning = isSessionRunningState(s.live);
      const stamp = sessionSyncStamp(s);
      const wasRunning = Boolean(prevLive && isSessionRunningState(prevLive));
      const justFinished = Boolean(wasRunning && !nowRunning);
      const justStarted = Boolean(!wasRunning && nowRunning);
      const curStampChanged = Boolean(node === curNode && tab === curTab && s.id === cur && stamp && syncedStampMap.get(key) !== stamp);
      prevSessionLiveMap.set(key, s.live || 'idle');

      if (justFinished || justStarted || curStampChanged) {
        if (node === curNode && tab === curTab && s.id === cur) {
          loadConv(cur, { silent: true });
        } else if (justFinished) {
          enqueuePreload({ node, tab, sid: s.id, stamp, meta: s, urgent: true }, { front: true });
        }
      } else if (!nowRunning) {
        if (s.pinned) pinnedCompleted.push({ s, stamp });
        else topCompleted.push({ s, stamp });
      }
    }

    if (tab === curTab) {
      topCompleted.sort((a, b) => {
        const ta = Math.max(Number(a.s.lastProgressTs || 0), Number(a.s.lastMsgTs || 0));
        const tb = Math.max(Number(b.s.lastProgressTs || 0), Number(b.s.lastMsgTs || 0));
        return tb - ta;
      });
      const seen = new Set();
      const candidates = pinnedCompleted.concat(topCompleted.slice(0, 6));
      for (const item of candidates) {
        if (seen.has(item.s.id)) continue;
        seen.add(item.s.id);
        checkAndEnqueueIfStale(node, tab, item.s, item.stamp, isDotMain(item.s.id, tab));
      }
    }
  }

  function hydratePlanStateFromPayload(id, data, merged, isRunningNow) {
    // Ensure active and completed turns retain their plan card permanently across cache & re-entry
    let lastUserIdx = -1;
    for (let i = merged.length - 1; i >= 0; i--) {
      if (merged[i] && merged[i].role === 'user') { lastUserIdx = i; break; }
    }
    let lastTurnModelIdx = -1;
    let activeTurnModelPlan = null;
    let activeTurnModelExpl = '';
    for (let i = lastUserIdx + 1; i < merged.length; i++) {
      const m = merged[i];
      if (!m || m.role === 'user' || isSystemNoticeMsg(m)) continue;
      lastTurnModelIdx = i;
      if (Array.isArray(m.planSteps) && m.planSteps.length) {
        activeTurnModelPlan = m.planSteps;
        if (m.planExplanation) activeTurnModelExpl = m.planExplanation;
      }
    }

    const sseFallbackPlan = (sseCid === id && sseState.planSteps && sseState.planSteps.length) ? sseState.planSteps.slice() : [];
    const sseFallbackExpl = (sseCid === id && sseState.planExplanation) ? sseState.planExplanation : '';
    const hasPendingUserMsg = pendingMsgs.some((p) => samePending(p, id));
    const lastUserTs = (lastUserIdx >= 0 && merged[lastUserIdx]) ? Number(merged[lastUserIdx].ts || 0) : 0;
    const effTurnUserTs = hasPendingUserMsg ? 0 : lastUserTs;
    const cachedDonePlan = (
      lastTurnCompletedPlan &&
      lastTurnCompletedPlan.cid === id &&
      Array.isArray(lastTurnCompletedPlan.steps) &&
      lastTurnCompletedPlan.steps.length &&
      (!lastTurnCompletedPlan.turnUserTs || !lastUserTs || lastTurnCompletedPlan.turnUserTs === lastUserTs)
    )
      ? lastTurnCompletedPlan
      : null;

    if (isRunningNow) {
      const sseActive = Boolean((sseSource || sseReconnectTimer) && sseCid === id && sseHasReceivedEvent && sseState.planSteps && sseState.planSteps.length);
      const dataLivePlan = (Array.isArray(data.livePlanSteps) && data.livePlanSteps.length) ? data.livePlanSteps.slice() : [];
      curLivePlanSteps = sseActive ? sseState.planSteps.slice() : dataLivePlan;
      curOrphanPlanSteps = [];
      curOrphanPlanExpl = '';
      if (curLivePlanSteps.length) {
        lastTurnCompletedPlan = { cid: id, steps: curLivePlanSteps.slice(), explanation: sseFallbackExpl || '', turnUserTs: effTurnUserTs, ts: Date.now() };
      }
    } else {
      curLivePlanSteps = [];
      const lastTurnHasPlan = Boolean(activeTurnModelPlan && activeTurnModelPlan.length);
      const fallbackSteps = (Array.isArray(data.lastTurnPlanSteps) && data.lastTurnPlanSteps.length)
        ? data.lastTurnPlanSteps
        : (sseFallbackPlan.length ? sseFallbackPlan : (cachedDonePlan ? cachedDonePlan.steps : []));
      const fallbackExpl = data.lastTurnPlanExplanation || sseFallbackExpl || (cachedDonePlan ? cachedDonePlan.explanation : '') || '';
      if (!lastTurnHasPlan && fallbackSteps.length) {
        if (lastTurnModelIdx >= 0) {
          merged[lastTurnModelIdx] = Object.assign({}, merged[lastTurnModelIdx], {
            planSteps: fallbackSteps.slice(),
            ...(fallbackExpl ? { planExplanation: fallbackExpl } : {}),
          });
          curOrphanPlanSteps = [];
          curOrphanPlanExpl = '';
        } else if (!hasPendingUserMsg) {
          curOrphanPlanSteps = fallbackSteps.slice();
          curOrphanPlanExpl = fallbackExpl;
        }
        if (lastTurnModelIdx >= 0 || !hasPendingUserMsg) {
          lastTurnCompletedPlan = { cid: id, steps: fallbackSteps.slice(), explanation: fallbackExpl, turnUserTs: lastUserTs, ts: Date.now() };
        }
      } else {
        curOrphanPlanSteps = [];
        curOrphanPlanExpl = '';
      }
    }
  }

  function updateDotProgress(text, notice) {
    const host = document.getElementById('dotProgress');
    const value = [notice, text].filter(Boolean).join('\n');
    if (host.textContent !== value) host.textContent = value;
    host.hidden = !value;
  }

  function applyTranscriptUiState(id, data, opt = {}) {
    const silent = !!opt.silent;
    const merged = Array.isArray(data.messages) ? data.messages.map((m) => (m ? { ...m } : m)) : [];
    prunePending(merged, id);

    const prevLive = curLive;
    const wasNearBottom = silent ? isNearBottom() : true;
    if (isDotMain(id)) updateDotProgress(data.dotText, data.dotNotice);

    curLive = data.live || '';
    curLiveSource = data.liveSource || '';
    const previousExecution = currentExecution?.raw;
    acceptExecution(data.execution);
    const executionChanged = previousExecution?.revision !== data.execution?.revision;
    const isRunningNow = isSessionRunningState(curLive);
    if (!isRunningNow) {
      pendingStops.delete(getSessionDraftKey());
      liveStepsOpenByKey.delete(`${curNode}|${curTab}|${id}`);
    }
    if (isRunningNow && !isSessionRunningState(prevLive)) {
      resetSseBackoff();
    }

    window.curInterruptedReason = data.interruptedReason || '';
    curInterruptedInfo = data.interruptedInfo || null;
    curSubagents = data.subagents || [];
    curGoal = data.goal || null;
    curLiveSteps = isRunningNow ? (data.liveSteps || []) : [];
    curLiveStepCount = isRunningNow ? Math.max(Number(data.liveStepCount || 0), curLiveSteps.length) : 0;
    curTurnCommittedStepCount = isRunningNow ? Number(data.turnCommittedStepCount || 0) : 0;
    const srvProgTs = Number(data.lastProgressTs || 0);
    const srvProgSig = String(data.progressSig || '');
    if (isRunningNow) {
      if (curLastProgSig && srvProgSig && srvProgSig !== curLastProgSig) {
        curLastActivityTs = Math.max(curLastActivityTs || 0, srvProgTs || 0, Date.now());
      } else if (srvProgTs > 0) {
        curLastActivityTs = Math.max(curLastActivityTs || 0, srvProgTs);
      } else if (!curLastActivityTs) {
        curLastActivityTs = Date.now();
      }
    } else {
      curLastActivityTs = 0;
    }
    curLastProgSig = srvProgSig;

    hydratePlanStateFromPayload(id, data, merged, isRunningNow);

    const finishingHandOff = Boolean(sseHandOffPending && sseCid === id && !isRunningNow);
    if (finishingHandOff) {
      closeSse({ silent: true });
    }

    const newSig = computeMsgSig(merged);
    curPendingInteractions = data.pendingInteractions || [];
    const queueStale = (opt && opt.qVerSnap != null && opt.qVerSnap !== queueMutVer);
    let submissionsChanged = false;
    if (!queueStale) {
      const nextSubmissions = data.pendingUserMessages || [];
      submissionsChanged = JSON.stringify(curPendingUserMessages) !== JSON.stringify(nextSubmissions);
      curPendingUserMessages = nextSubmissions;
      const nextQueued = preservePendingQueue(data.queuedMessages);
      const nextQueuePaused = Boolean(data.queuePaused);
      const queueChanged = executionChanged || (JSON.stringify(curQueuedMsgs) !== JSON.stringify(nextQueued)) || (curQueuePaused !== nextQueuePaused) || (prevLive !== curLive);
      curQueuedMsgs = nextQueued;
      curQueuePaused = nextQueuePaused;
      if (queueChanged) {
        renderQueuedTray();
        submissionsChanged ||= curPendingUserMessages.length > 0;
      }
    }
    const nextExtrasSig = computeLiveExtrasSig() + '|' + curOrphanPlanSteps.map((x) => `${x.step}:${x.status}`).join('|');
    const extrasChanged = nextExtrasSig !== liveExtrasSig;
    liveExtrasSig = nextExtrasSig;
    if (data.mode) { curSessionMode = data.mode; updateModeTogglePill(); }

    if (data.model) {
      const key = getSessionDraftKey();
      const state = modelEvidence.get(key);
      if (isRunningNow && curLiveSource !== 'desktop' && !state?.deferred) {
        modelEvidence.set(key, { ...state, actual: getModelDisplayName(data.model) });
      }
      if (!isRunningNow && state?.actual) state.actual = '';
      if (!state?.deferred || !isRunningNow) curModelId = data.model;
      if (curTab === 'workbuddy') {
        window._wbModel = window._wbModel || {};
        window._wbModel[id] = data.model;
      }
      renderHeaderModelBtn();
    }
    renderGoal();
    updateHeaderMeta(data);
    updateStopAndLiveUI();
    loadModelInfo();

    let mx = 0;
    merged.forEach((m) => { if (m && m.ts && m.ts > mx) mx = m.ts; });

    if (!silent) {
      msgData = merged;
      msgCount = Math.max(12, msgCount);
      msgSignature = newSig;
      markRead(id, mx || Date.now());
      const unchangedDot = opt.dotPainted && prevLive === curLive && !extrasChanged && !submissionsChanged &&
        opt.dotPainted.length === merged.length && merged.every((m, i) => {
          const old = opt.dotPainted[i];
          return old && m && old.idx === m.idx && old.ts === m.ts && old.role === m.role && old.text === m.text;
        });
      if (!unchangedDot) renderMsgs();
      if (isDotMain(id)) scheduleDeferredRenderGroups();
      else renderGroups();
      if (!unchangedDot) scrollToBottom(false);
      if (!isMobile() && !isCoarsePointer()) {
        const ta = document.getElementById('inp');
        if (ta) ta.focus();
      }
    } else if (finishingHandOff || newSig !== msgSignature || prevLive !== curLive || extrasChanged || submissionsChanged) {
      const prevLen = msgData.length;
      msgData = merged;
      msgSignature = newSig;
      renderMsgs();
      if (wasNearBottom) {
        markRead(id, mx || Date.now());
        scrollToBottom(true);
      } else if (merged.length > prevLen) {
        hasNewBelow = true;
        updateScrollBottomBtn();
      }
      renderGroups();
    }

    if (sseHandOffPending && isRunningNow && sseCid === id) {
      setTimeout(() => { if (cur === id && sseHandOffPending) loadConv(id, { silent: true, forceRefresh: true }); }, 450);
    } else if (!sseHandOffPending) {
      syncSseStream();
    }
  }

  async function loadConv(id, opt = {}) {
    const silent = !!opt.silent;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const epochSnap = nodeEpoch;
    let cached = null;
    let dotRequest;

    if (!silent) {
      resetSseBackoff();
      preemptBackgroundPreloadsFor(nodeSnap, tabSnap, id);
      if (convAbortCtl) { try { convAbortCtl.abort(); } catch (e) {} }
      convAbortCtl = new AbortController();
      currentExecution = null;
      stepAnchors.clear();
      restoreDraft(id);
      hasNewBelow = false;
      curInterruptedInfo = null;
      curSendErr = null;
      curLiveSource = '';
      curQueuedMsgs = [];
      curQueuePaused = false;
      editingQueueId = '';
      editingQueueSessionKey = '';
      editingQueuePrevDraft = null;
      editingNativeQueueItem = null;
      busyQueueIds.clear();
      if (typeof renderComposerEditBar === 'function') renderComposerEditBar();
      window.curInterruptedReason = '';
      curLiveSteps = [];
      curLiveStepCount = 0;
      curTurnCommittedStepCount = 0;
      curLastActivityTs = 0;
      curLastProgSig = '';
      curLivePlanSteps = [];
      curOrphanPlanSteps = [];
      curOrphanPlanExpl = '';
      lastTurnCompletedPlan = null;
      curPendingInteractions = [];
      curPendingUserMessages = [];
      liveExtrasSig = '';
      renderQueuedTray();
      const convHost = document.getElementById('convCardsHost');
      if (convHost) convHost.replaceChildren();

      cached = getHotTranscript(nodeSnap, tabSnap, id);
      if (isDotMain(id, tabSnap)) {
        // Start the live read before cached Markdown layout. Cached text can
        // paint immediately, but only the server supplies execution rights.
        dotRequest = fetchAndCacheTranscript(nodeSnap, tabSnap, id, {
          priority: 'high', signal: convAbortCtl.signal, limit: fetchLimit,
          baseCached: cached, skipDiskRead: true, allowDelta: !opt.forceRefresh,
        });
      }
      if (!cached && window.BridgeIDB) {
        const listEl = document.getElementById('msgList');
        if (listEl) listEl.innerHTML = '<div class="side-empty">载入对话中…</div>';
        const idbHit = await BridgeIDB.getTranscript(nodeSnap, tabSnap, id);
        if (epochSnap !== nodeEpoch || id !== cur || tabSnap !== curTab || nodeSnap !== curNode) return;
        if (idbHit) {
          cached = getHotTranscript(nodeSnap, tabSnap, id) || idbHit;
          setHotTranscript(nodeSnap, tabSnap, id, cached);
        }
      }
      if (cached && cached.messages && cached.messages.length) {
        const metaLiveHint = findRawSessionMeta(nodeSnap, tabSnap, id);
        msgData = cached.messages.map((m) => (m ? { ...m } : m));
        if (metaLiveHint && metaLiveHint.live !== undefined) curLive = metaLiveHint.live || '';
        else if (cached.live !== undefined) curLive = cached.live || curLive;
        curLiveSource = (metaLiveHint && metaLiveHint.liveSource) ?? cached.liveSource ?? '';
        if (cached.subagents) curSubagents = cached.subagents;
        if (cached.goal !== undefined) curGoal = cached.goal;
        if (cached.interruptedInfo !== undefined) curInterruptedInfo = cached.interruptedInfo;
        if (cached.interruptedReason !== undefined) window.curInterruptedReason = cached.interruptedReason;
        const cachedRunningNow = isSessionRunningState(curLive);
        curLiveSteps = cachedRunningNow ? (cached.liveSteps || []) : [];
        curLiveStepCount = cachedRunningNow ? Math.max(Number(cached.liveStepCount || 0), curLiveSteps.length) : 0;
        curTurnCommittedStepCount = cachedRunningNow ? Number(cached.turnCommittedStepCount || 0) : 0;
        const cachedProgTs = Number((metaLiveHint && metaLiveHint.lastProgressTs) || cached.lastProgressTs || cached.ts || 0);
        curLastActivityTs = cachedRunningNow ? (cachedProgTs || Date.now()) : 0;
        curLastProgSig = String((metaLiveHint && metaLiveHint.progressSig) || cached.progressSig || '');
        hydratePlanStateFromPayload(id, cached, msgData, cachedRunningNow);
        curPendingInteractions = cached.pendingInteractions || [];
        curQueuedMsgs = Array.isArray(cached.queuedMessages) ? cached.queuedMessages : [];
        curPendingUserMessages = cached.pendingUserMessages || [];
        curQueuePaused = Boolean(cached.queuePaused);
        renderQueuedTray();
        liveExtrasSig = computeLiveExtrasSig() + '|' + curOrphanPlanSteps.map((x) => `${x.step}:${x.status}`).join('|');
        curSessionMode = cached.mode || 'default';
        if (cached.model) curModelId = cached.model;
        updateModeTogglePill();
        renderHeaderModelBtn();
        updateStopAndLiveUI();
        renderGoal();
        msgSignature = computeMsgSig(msgData);
        renderMsgs();
        scrollToBottom(false);
      } else {
        document.getElementById('msgList').innerHTML = '<div class="side-empty">载入对话中…</div>';
        renderInteractiveHost();
      }
    } else {
      cached = getHotTranscript(nodeSnap, tabSnap, id);
    }

    const listMeta = findRawSessionMeta(nodeSnap, tabSnap, id);
    if (!silent && !opt.forceRefresh && tabSnap !== 'codex' && fetchLimit <= 12 && cached && cached.messages && cached.messages.length && !isSessionRunningState(listMeta && listMeta.live)) {
      const sigMatch = Boolean(listMeta && listMeta.progressSig && cached.progressSig && listMeta.progressSig === cached.progressSig);
      const stampMatch = Boolean(listMeta && cached.syncStamp && cached.syncStamp === sessionSyncStamp(listMeta));
      if (!isSessionRunningState(curLive) && !curQueuedMsgs.length && !cached.execution && (sigMatch || stampMatch) && (Date.now() - Number(cached.ts || 0)) < 8000) {
        let mx = 0;
        cached.messages.forEach((m) => { if (m && m.ts && m.ts > mx) mx = m.ts; });
        markRead(id, mx || Date.now());
        updateHeaderMeta({
          title: cached.title || (listMeta && listMeta.title) || document.getElementById('chatTitle').textContent || '会话',
          ws: cached.ws || (listMeta && listMeta.ws) || '',
          project: cached.project || (listMeta && listMeta.project) || '',
        });
        loadModelInfo();
        syncSseStream();
        if (!isMobile() && !isCoarsePointer()) {
          const ta = document.getElementById('inp');
          if (ta) ta.focus();
        }
        lastActiveChatFetchTs = Date.now();
        schedulePreloadPump(1500);
        return;
      }
    }

    activeChatFetchCount++;
    lastActiveChatFetchTs = Date.now();
    const qVerSnap = queueMutVer;
    try {
      const res = await (dotRequest || fetchAndCacheTranscript(nodeSnap, tabSnap, id, {
        isPreload: false,
        priority: 'high',
        signal: (!silent && convAbortCtl) ? convAbortCtl.signal : nodeAbortCtl.signal,
        baseCached: cached,
        limit: fetchLimit,
        allowDelta: !opt.forceRefresh,
        allowDeltaAbove12: silent && !opt.forceRefresh,
        expectedMeta: listMeta,
      }));
      if (epochSnap !== nodeEpoch || id !== cur || tabSnap !== curTab || nodeSnap !== curNode) return;
      if (!res || !res.ok) {
        if (res && res.aborted) return;
        if (!silent && !msgData.length) {
          const listEl = document.getElementById('msgList');
          listEl.innerHTML = '';
          listEl.appendChild(BridgeCards.renderErrorCard((res && res.response) || '读取对话失败或网络超时', () => loadConv(id, { silent: false, forceRefresh: true })));
        }
        return;
      }
      if (!staleTranscript(nodeSnap, tabSnap, id, res.startedAt) && !isOldCodexDesktopStatus(nodeSnap, tabSnap, id, res.data.live, res.startedAt)) {
        applyTranscriptUiState(id, res.data, { silent, qVerSnap, dotPainted: dotRequest && msgData.length ? msgData : null });
      }
    } catch (e) {
      if ((e && e.name === 'AbortError') || epochSnap !== nodeEpoch || id !== cur || tabSnap !== curTab || nodeSnap !== curNode) return;
      if (!silent && !msgData.length) {
        const listEl = document.getElementById('msgList');
        listEl.innerHTML = '';
        listEl.appendChild(BridgeCards.renderErrorCard('读取对话失败或网络超时', () => loadConv(id, { silent: false, forceRefresh: true })));
      }
    } finally {
      activeChatFetchCount = Math.max(0, activeChatFetchCount - 1);
      lastActiveChatFetchTs = Date.now();
      schedulePreloadPump(hasActiveChat() && !isDot(cur) ? 1500 : 80);
    }
  }

  // ---------- 11. Real-Time SSE Streaming (AGY & Codex, with Last-Event-ID & 60fps In-Place Reconcile) ----------
  let sseSource = null;
  let sseCid = '';
  let sseLastEid = 0;
  let sseFails = 0;
  let sseRetryAfterTs = 0;
  let sseReconnectTimer = null;
  let sseHasReceivedEvent = false;
  let sseHandOffPending = false;
  let sseHandOffTimer = null;
  let sseStreamRenderedLen = 0;
  let sseStreamLastMdTs = 0;
  let sseStreamRafId = 0;
  let sseRenderedPlanSteps = false;
  let sseRenderedSteps = false;
  let sseThoughtClosed = false;
  let sseDesktopRunningAt = 0;
  const sseRenderedIids = new Set();
  const sseRenderedPlanFps = new Set();
  let sseState = { text: '', steps: [], stepCount: 0, stepsFromTurnStart: false, planSteps: [], planExplanation: '', planReview: null, attachments: [], interactions: [], source: '', bgSummary: '', desktopMsgSig: '' };

  function resetSseBackoff() {
    sseFails = 0;
    sseRetryAfterTs = 0;
    if (sseReconnectTimer) {
      clearTimeout(sseReconnectTimer);
      sseReconnectTimer = null;
    }
  }

  function closeSse(opt = {}) {
    if (!opt.keepRetryTimer && sseReconnectTimer) {
      clearTimeout(sseReconnectTimer);
      sseReconnectTimer = null;
    }
    if (sseSource) { try { sseSource.close(); } catch (e) {} sseSource = null; }
    if (sseStreamRafId) { cancelAnimationFrame(sseStreamRafId); sseStreamRafId = 0; }
    if (sseHandOffTimer) { clearTimeout(sseHandOffTimer); sseHandOffTimer = null; }
    if (opt.preserveDom) return;
    sseCid = '';
    sseHasReceivedEvent = false;
    sseHandOffPending = false;
    sseDesktopRunningAt = 0;
    sseStreamRenderedLen = 0;
    sseStreamLastMdTs = 0;
    sseRenderedPlanSteps = false;
    sseRenderedSteps = false;
    sseThoughtClosed = false;
    sseRenderedIids.clear();
    sseRenderedPlanFps.clear();
    sseState = { text: '', steps: [], stepCount: 0, stepsFromTurnStart: false, planSteps: [], planExplanation: '', planReview: null, attachments: [], interactions: [], source: '', bgSummary: '', desktopMsgSig: '' };
    const host = document.getElementById('sseStreamHost');
    if (host) host.replaceChildren();
    if (!opt.silent && cur) renderInteractiveHost();
  }

  function stepSseStreamFrame(nowTs) {
    sseStreamRafId = 0;
    if (!cur || (!isSessionRunningState(curLive) && !sseHandOffPending) || !sseHasReceivedEvent || sseCid !== cur) {
      return;
    }
    const { text: remText } = dedupeSseAgainstMessages();
    const targetLen = remText.length;
    if (sseStreamRenderedLen > targetLen) sseStreamRenderedLen = targetLen;
    if (sseStreamRenderedLen < targetLen) {
      const rem = targetLen - sseStreamRenderedLen;
      if (rem <= 4) {
        sseStreamRenderedLen = targetLen;
      } else {
        const advance = Math.max(12, Math.ceil(rem * 0.38));
        sseStreamRenderedLen = Math.min(targetLen, sseStreamRenderedLen + advance);
      }
      if (sseStreamRenderedLen >= targetLen || (nowTs - sseStreamLastMdTs) >= 28) {
        sseStreamLastMdTs = nowTs;
        renderSseStream({ visibleLen: sseStreamRenderedLen });
      }
      if (sseStreamRenderedLen < targetLen) {
        sseStreamRafId = requestAnimationFrame(stepSseStreamFrame);
      }
    } else {
      renderSseStream({ visibleLen: targetLen });
    }
  }

  function scheduleSseRender() {
    if (sseStreamRafId) return;
    sseStreamRafId = requestAnimationFrame(stepSseStreamFrame);
  }

  function ensureSseShell(host) {
    let wrap = host.querySelector(':scope > .sse-live-msg');
    if (!wrap) {
      host.innerHTML = '';
      wrap = document.createElement('div');
      wrap.className = 'msg model sse-live-msg';
      wrap.innerHTML =
        `<div class="sse-steps-slot"></div>` +
        `<div class="sse-plan-slot"></div>` +
        `<div class="sse-bubble-slot"></div>` +
        `<div class="sse-cards-slot"></div>`;
      host.appendChild(wrap);
    }
    return {
      wrap,
      stepsSlot: wrap.querySelector('.sse-steps-slot'),
      planSlot: wrap.querySelector('.sse-plan-slot'),
      bubbleSlot: wrap.querySelector('.sse-bubble-slot'),
      cardsSlot: wrap.querySelector('.sse-cards-slot'),
    };
  }

  function renderSseStream(opt = {}) {
    const host = document.getElementById('sseStreamHost');
    sseRenderedPlanSteps = false;
    sseRenderedSteps = false;
    sseRenderedIids.clear();
    sseRenderedPlanFps.clear();
    if (!host) return;
    if (!cur || (!isSessionRunningState(curLive) && !sseHandOffPending) || !sseHasReceivedEvent) {
      if (host.firstChild) host.innerHTML = '';
      if (!opt.fromRenderMsgs && cur) renderInteractiveHost();
      return;
    }

    const { text: remText, steps: remSteps, stepCount: remStepCount } = dedupeSseAgainstMessages();
    const effSteps = remSteps.length ? remSteps : (curLiveSteps || []);
    const effStepCount = remSteps.length ? remStepCount : Math.max(curLiveStepCount || 0, effSteps.length);
    const liveActive = isLiveExecutionActive() && !sseHandOffPending;
    const { iids: committedIids, planFps: committedPlanFps } = getCommittedInteractionSets();
    const pendingIxs = (sseState.interactions || []).filter((ix) => {
      if (!ix || ix.status !== 'pending' || ix.kind === 'permission') return false;
      if (ix.kind === 'plan_review' && curSessionMode !== 'plan') return false;
      if (ix.interactionId && committedIids.has(ix.interactionId)) return false;
      if (ix.kind === 'plan_review') {
        const fp = planReviewFingerprint(ix);
        if (fp && committedPlanFps.has(fp)) return false;
      }
      return true;
    });
    const prObj = sseState.planReview;
    const showSsePlanReview = Boolean(
      curSessionMode === 'plan' &&
      prObj && prObj.plan && !prObj.approved && prObj.status !== 'resolved' &&
      !pendingIxs.some((ix) => ix.kind === 'plan_review') &&
      !(prObj.interactionId && committedIids.has(prObj.interactionId)) &&
      !committedPlanFps.has(planReviewFingerprint(prObj))
    );
    const activePlanSteps = (sseState.planSteps && sseState.planSteps.length) ? sseState.planSteps : curLivePlanSteps;
    const sseAtts = Array.isArray(sseState.attachments) ? sseState.attachments : [];
    const hasContent = Boolean(remText || sseAtts.length || effStepCount > 0 || effSteps.length || liveActive || (activePlanSteps && activePlanSteps.length) || showSsePlanReview || pendingIxs.length);
    if (!hasContent) {
      if (host.firstChild) host.innerHTML = '';
      if (!opt.fromRenderMsgs) renderInteractiveHost();
      return;
    }

    const wasNear = isNearBottom();
    const { stepsSlot, planSlot, bubbleSlot, cardsSlot } = ensureSseShell(host);

    const hasInProgressTailMsg = Boolean(
      msgData && msgData.length &&
      msgData[msgData.length - 1] &&
      msgData[msgData.length - 1].role === 'model' &&
      msgData[msgData.length - 1].status === 'inProgress' &&
      effStepCount <= 0
    );
    if (effStepCount > 0 || effSteps.length || (liveActive && !hasInProgressTailMsg)) {
      const lkey = `${curNode}|${curTab}|${cur}`;
      reconcileStepsWrap(stepsSlot, effSteps, {
        liveKey: lkey,
        live: liveActive,
        stepCount: effStepCount,
        streamingText: Boolean(remText),
        latestOverride: sseState.bgSummary || '',
      });
      if (stepsSlot.firstChild) sseRenderedSteps = true;
    } else if (stepsSlot.firstChild) {
      stepsSlot.innerHTML = '';
    }

    if (activePlanSteps && activePlanSteps.length && window.BridgeCards) {
      const existingCard = planSlot.querySelector('.ab-steps-card');
      if (existingCard && BridgeCards.updatePlanStepsCard(existingCard, activePlanSteps, { live: true, explanation: sseState.planExplanation || '' })) {
        sseRenderedPlanSteps = true;
      } else {
        planSlot.innerHTML = '';
        const ps = BridgeCards.renderPlanStepsCard(activePlanSteps, { live: true, explanation: sseState.planExplanation || '' });
        if (ps) {
          planSlot.appendChild(ps);
          sseRenderedPlanSteps = true;
        }
      }
    } else if (planSlot.firstChild) {
      planSlot.innerHTML = '';
    }

    const capLen = opt.flush ? remText.length : (opt.visibleLen != null ? Math.min(remText.length, opt.visibleLen) : (sseStreamRenderedLen > 0 ? Math.min(remText.length, sseStreamRenderedLen) : remText.length));
    const visibleText = remText.slice(0, capLen);
    if (visibleText || sseAtts.length) {
      let b = bubbleSlot.querySelector(':scope > .bubble');
      if (!b) {
        b = document.createElement('div');
        b.className = 'bubble';
        bubbleSlot.appendChild(b);
      }
      const attKey = sseAtts.map((a) => (a && (a.id || a.url || a.rawPath)) || '').join(',');
      if (b.dataset.renderedText !== visibleText || b.dataset.renderedAtts !== attKey) {
        b.dataset.renderedText = visibleText;
        b.dataset.renderedAtts = attKey;
        BridgeFlow.stream(b, visibleText, attKey, sseAtts.length ? msgAttsHtml(sseAtts) : '', md, decorateCodeBlocks, opt.flush);
      }
    } else if (bubbleSlot.firstChild) {
      bubbleSlot.innerHTML = '';
    }

    const desiredCards = [];
    if (showSsePlanReview && window.BridgeCards) {
      const prKey = 'pr_' + (prObj.interactionId || planReviewFingerprint(prObj).slice(0, 40));
      const prSig = `${prObj.status || ''}:${prObj.approved ? 1 : 0}:${(prObj.plan || '').length}`;
      const prevPr = cardsSlot.querySelector(`[data-sse-card="${CSS.escape(prKey)}"]`);
      if (prevPr && prevPr.dataset.sseSig === prSig) {
        desiredCards.push(prevPr);
      } else {
        const pr = BridgeCards.renderPlanReviewCard(prObj);
        if (pr) {
          pr.dataset.sseCard = prKey;
          pr.dataset.sseSig = prSig;
          desiredCards.push(pr);
        }
      }
      if (prObj.interactionId) sseRenderedIids.add(prObj.interactionId);
      const fp = planReviewFingerprint(prObj);
      if (fp) sseRenderedPlanFps.add(fp);
    }
    pendingIxs.forEach((ix, idx) => {
      if (!window.BridgeCards) return;
      const ck = 'ix_' + (ix.interactionId || idx);
      const cs = `${ix.kind}:${ix.status}:${ix.updated_ms || ''}:${(ix.plan || '').length}`;
      const prevC = cardsSlot.querySelector(`[data-sse-card="${CSS.escape(ck)}"]`);
      if (prevC && prevC.dataset.sseSig === cs) {
        desiredCards.push(prevC);
      } else {
        const c = ix.kind === 'plan_review'
          ? BridgeCards.renderPlanReviewCard(ix)
          : BridgeCards.renderQuestionCard(ix);
        if (c) {
          c.dataset.sseCard = ck;
          c.dataset.sseSig = cs;
          desiredCards.push(c);
        }
      }
      if (ix.interactionId) sseRenderedIids.add(ix.interactionId);
      if (ix.kind === 'plan_review') {
        const fp = planReviewFingerprint(ix);
        if (fp) sseRenderedPlanFps.add(fp);
      }
    });
    const keepCards = new Set(desiredCards);
    Array.from(cardsSlot.children).forEach((ch) => { if (!keepCards.has(ch)) ch.remove(); });
    desiredCards.forEach((node, idx) => {
      if (cardsSlot.children[idx] !== node) cardsSlot.insertBefore(node, cardsSlot.children[idx] || null);
    });

    if (!opt.fromRenderMsgs) renderInteractiveHost();
    if (wasNear) scrollToBottom(false);
  }

  function isOldCodexDesktopStatus(node, tab, id, live, startedAt) {
    return tab === 'codex' && node === curNode && tab === curTab && id === cur && id === sseCid &&
      curLiveSource === 'desktop' && isSessionRunningState(curLive) &&
      !isSessionRunningState(live) && startedAt < sseDesktopRunningAt;
  }

  function confirmCodexDesktopRunning() {
    const changed = curLive !== 'running' || curLiveSource !== 'desktop';
    sseDesktopRunningAt = performance.now();
    curLastActivityTs = Date.now();
    if (changed) {
      curLive = 'running';
      curLiveSource = 'desktop';
      curInterruptedInfo = null;
      window.curInterruptedReason = '';
      updateStopAndLiveUI();
      renderGroups();
    }
  }

  // Sending, dispatching an existing item and recovering a turn wrap the
  // delivery receipt differently. A queue receipt never proves a turn started.
  function queueDeliveryNotice(reply, tab = curTab) {
    const result = reply?.sendResult || reply?.result || reply;
    if (reply?.deliveryUnknown || result?.deliveryUnknown) return '等待 ' + (AGENTS[tab]?.name || '执行端') + ' 确认，请勿重复发送';
    if (reply?.transport === 'codex-queue' || result?.transport === 'codex-queue') {
      return (reply.queued ?? result.queued) ? 'Codex 已接收，等待执行' : 'Codex 已接收';
    }
    if (reply?.queued || result?.queued) return tab === 'codex' ? '已加入桥接队列，等待投递' : '已加入队列';
    return '';
  }

  function applyQueuedDelivery(reply, id, startedAt = 0) {
    const result = reply.sendResult || reply.result || reply;
    const submission = reply.submission || result.submission;
    if (submission?.mid && !curPendingUserMessages.some((m) => m.mid === submission.mid)) {
      curPendingUserMessages = [...curPendingUserMessages, submission].sort((a, b) => a.ts - b.ts);
    }
    const live = reply.live || result.live || (curLive === 'interrupted' ? 'idle' : curLive);
    if (!isOldCodexDesktopStatus(curNode, curTab, id, live, startedAt)) {
      const wasRunning = isSessionRunningState(curLive);
      curLive = live;
      curLiveSource = reply.liveSource ?? result.liveSource ?? (isSessionRunningState(live) ? curLiveSource : '');
      curInterruptedInfo = null;
      window.curInterruptedReason = '';
      if (isSessionRunningState(curLive)) {
        if (!wasRunning) curLastActivityTs = Date.now();
        resetSseBackoff();
        syncSseStream();
      }
      updateStopAndLiveUI();
    }
    const queuedMessages = reply.queuedMessages || result.queuedMessages;
    const queuePaused = reply.queuePaused ?? result.queuePaused;
    applyQueueSyncFromResponse(curNode, curTab, id, { queuedMessages, queuePaused, execution: reply.execution || result.execution });
    renderMsgs();
    const node = curNode;
    const tab = curTab;
    const generation = ++queueRefreshGeneration;
    // A desktop writer can pick up a native item several seconds after add.
    // Follow this burst with normal polling, coalescing consecutive sends.
    for (const delay of tab === 'codex' ? [750, 2500, 6000, 10000, 15000] : [750, 2500]) {
      setTimeout(() => {
        if (generation !== queueRefreshGeneration || !currentQueueSession(node, tab, id) || document.hidden || webMode) return;
        if (delay > 2500 && (isSessionRunningState(curLive) || curQueuePaused ||
            (!curQueuedMsgs.length && !curPendingUserMessages.length))) return;
        loadConv(id, { silent: true });
        if (delay === 2500) loadList({ silent: true, force: true });
      }, delay);
    }
  }

  function handleQueuedDispatch(node, tab, id, reply) {
    const notice = queueDeliveryNotice(reply, tab);
    if (!notice) return false;
    if (currentQueueSession(node, tab, id)) {
      applyQueuedDelivery(reply, id);
      toast(notice);
    }
    return true;
  }

  function syncSseStream() {
    if (sseHandOffPending) return;
    if (webMode || !cur || isDot(cur) || !apiBase().stream || curLive !== 'running') { closeSse({ silent: true }); return; }
    if (sseSource && sseCid === cur) return;
    if (Date.now() < sseRetryAfterTs) return;
    if (sseReconnectTimer) { clearTimeout(sseReconnectTimer); sseReconnectTimer = null; }
    const sameCidResume = Boolean(sseCid === cur && sseHasReceivedEvent);
    closeSse({ silent: true, preserveDom: sameCidResume, keepRetryTimer: true });
    sseCid = cur;
    const targetId = cur;
    const targetTab = curTab;
    const targetNode = curNode;
    const isCurrentChat = () => targetId === cur && targetTab === curTab && targetNode === curNode && !webMode;
    const es = new EventSource(nodePath(apiBase().stream(targetId, sseLastEid)));
    sseSource = es;
    es.onmessage = (ev) => {
      if (sseSource !== es || !isCurrentChat()) return;
      window.BridgeRemote?.synced(curNode);
      sseFails = 0;
      sseRetryAfterTs = 0;
      try {
        const d = JSON.parse(ev.data || '{}');
        if (d.type==='snapshot') sseLastEid = Number(d.event_id) || 0;
        else if (d.event_id && d.event_id > sseLastEid) sseLastEid = d.event_id;
        const prevHadLivePlan = hasActiveLivePlanSteps();
        if (d.execution) acceptExecution(d.execution);
        if (d.type === 'turn_handoff') currentExecution = null;
        if (['snapshot','step','turn_handoff','heartbeat','interaction','approval_pending'].includes(d.type)) queueMicrotask(syncComposerActionBtn);
        if (d.type==='step' || (d.type==='snapshot' && d.steps?.length)) BridgeFlow.timing('step');
        if (d.type==='delta' || (d.type==='snapshot' && d.text)) BridgeFlow.timing('text');
        if (['idle','done','error'].includes(d.type)) BridgeFlow.timing('end');
        if (d.type === 'snapshot') {
          sseHasReceivedEvent = true;
          sseState.source = d.source || sseState.source || '';
          if (targetTab === 'codex' && d.source === 'desktop' && d.live === 'running') confirmCodexDesktopRunning();
          if (d.source) curLiveSource = d.source;
          const hadText = Boolean(sseState.text);
          sseState.text = d.text || '';
          if (!hadText && sseState.text.length && sseStreamRenderedLen === 0) {
            sseStreamRenderedLen = sseState.text.length;
          }
          sseState.steps = Array.isArray(d.steps) ? d.steps : [];
          sseState.stepCount = Math.max(Number(d.stepCount || 0), sseState.steps.length);
          sseState.stepsFromTurnStart = Boolean(d.stepsFromTurnStart !== undefined ? d.stepsFromTurnStart : (d.source !== 'desktop'));
          sseState.bgSummary = String(d.bgSummary || '').trim();
          sseThoughtClosed = false;
          const snapProgTs = Number(d.lastProgressTs || 0);
          if (sseState.text || sseState.steps.length || d.source === 'bridge') {
            curLastActivityTs = Math.max(curLastActivityTs || 0, snapProgTs, Date.now());
          } else if (d.source === 'desktop') {
            curLastActivityTs = Math.max(curLastActivityTs || 0, snapProgTs || Date.now());
          }
          if (d.source === 'desktop') {
            const nextDesktopMsgSig = `${Number(d.msgCount || 0)}:${Number(d.lastMsgTs || 0)}`;
            const prevDesktopMsgSig = sseState.desktopMsgSig || '';
            sseState.desktopMsgSig = nextDesktopMsgSig;
            const newestDisplayedTs = Number(msgData[msgData.length - 1]?.ts || 0);
            if ((prevDesktopMsgSig && nextDesktopMsgSig !== prevDesktopMsgSig) ||
                (targetTab === 'codex' && !prevDesktopMsgSig && Number(d.lastMsgTs || 0) > newestDisplayedTs)) {
              loadConv(targetId, { silent: true });
            }
          }
          const snapDeduped = dedupeSseAgainstMessages();
          syncHotLiveSteps(targetId, snapDeduped.steps, snapDeduped.stepCount);
          sseState.planSteps = Array.isArray(d.planSteps) ? d.planSteps : [];
          sseState.planExplanation = d.explanation || '';
          if (sseState.planSteps.length) {
            curLivePlanSteps = sseState.planSteps.slice();
            lastTurnCompletedPlan = { cid: targetId, steps: sseState.planSteps.slice(), explanation: sseState.planExplanation || '', turnUserTs: getLoadedTurnUserTs(msgData, targetId), ts: Date.now() };
            liveExtrasSig = computeLiveExtrasSig();
          }
          sseState.planReview = d.planReview || null;
          sseState.attachments = Array.isArray(d.attachments) ? d.attachments : [];
          sseState.interactions = Array.isArray(d.pendingInteractions) ? d.pendingInteractions : [];
          let submissionsChanged = false;
          if (typeof d.queuePaused === 'boolean' || Array.isArray(d.queuedMessages)) {
            if (typeof d.queuePaused === 'boolean') curQueuePaused = d.queuePaused;
            if (Array.isArray(d.queuedMessages)) {
              const queuedIds = new Set(curQueuedMsgs.map((item) => item.id));
              const nextIds = new Set(d.queuedMessages.map((item) => item.id));
              submissionsChanged = curPendingUserMessages.some((m) => queuedIds.has(m.queueItemId) !== nextIds.has(m.queueItemId));
              curQueuedMsgs = preservePendingQueue(d.queuedMessages);
            }
            syncHotTranscriptQueue(curNode, curTab, targetId, curQueuedMsgs, curQueuePaused);
            renderQueuedTray();
          }
          if (submissionsChanged || prevHadLivePlan !== hasActiveLivePlanSteps()) renderMsgs();
          else renderSseStream();
        } else if (d.type === 'queue_updated' || d.type === 'queued_dispatched' || d.type === 'steered') {
          queueMutVer++;
          if (typeof d.queuePaused === 'boolean') curQueuePaused = d.queuePaused;
          if (Array.isArray(d.queuedMessages)) {
            curQueuedMsgs = preservePendingQueue(d.queuedMessages);
            renderQueuedTray();
          } else if (typeof d.queuePaused === 'boolean') {
            renderQueuedTray();
          }
          syncHotTranscriptQueue(curNode, curTab, targetId, curQueuedMsgs, curQueuePaused);
          if ((d.type === 'queued_dispatched' || d.type === 'steered') && d.item && (d.item.text != null || d.item.content != null || (Array.isArray(d.item.attMetas) && d.item.attMetas.length))) {
            const dText = String((d.item.rawText != null && d.item.rawText !== '') ? d.item.rawText : ((d.item.text != null ? d.item.text : d.item.content) || ''));
            const dAtts = Array.isArray(d.item.attMetas) ? d.item.attMetas : [];
            const dQid = String(d.item.id || '');
            const dMid = d.item.mid || ('qd_' + (dQid || Date.now()));
            if ((dText || dAtts.length) && !pendingMsgs.some((p) => p.mid === dMid || (dQid && p.qid === dQid) || (samePending(p, targetId) && p.rawText === dText && (Date.now() - p.ts) < 20000))) {
              pendingMsgs.push({ node: curNode, tab: curTab, mid: dMid, qid: dQid, cid: targetId, text: dText || '（已添加附件）', rawText: dText, attachments: dAtts, ts: Date.now(), done: true });
            }
            curLive = 'running';
            curInterruptedInfo = null;
            window.curInterruptedReason = '';
            updateStopAndLiveUI();
            renderMsgs();
            scrollToBottom(true);
          }
        } else if (d.type === 'media' && d.attachment) {
          sseHasReceivedEvent = true;
          curLastActivityTs = Date.now();
          if (!Array.isArray(sseState.attachments)) sseState.attachments = [];
          const ak = d.attachment.id || d.attachment.url || d.attachment.rawPath || '';
          if (!ak || !sseState.attachments.some((x) => (x && (x.id || x.url || x.rawPath || '')) === ak)) {
            sseState.attachments.push(d.attachment);
          }
          renderSseStream();
        } else if (d.type === 'turn_handoff') {
          sseHasReceivedEvent = true;
          liveStepsOpenByKey.delete(`${curNode}|${curTab}|${targetId}`);
          if (sseStreamRafId) { cancelAnimationFrame(sseStreamRafId); sseStreamRafId = 0; }
          sseHandOffPending = false;
          if (sseHandOffTimer) { clearTimeout(sseHandOffTimer); sseHandOffTimer = null; }
          sseState = { text: '', steps: [], stepCount: 0, stepsFromTurnStart: false, planSteps: [], planExplanation: '', planReview: null, attachments: [], interactions: [], source: sseState.source || curLiveSource || 'bridge', bgSummary: '', desktopMsgSig: '' };
          sseStreamRenderedLen = 0;
          sseStreamLastMdTs = 0;
          sseRenderedPlanSteps = false;
          sseRenderedSteps = false;
          sseThoughtClosed = false;
          curLiveSteps = [];
          curLiveStepCount = 0;
          curTurnCommittedStepCount = 0;
          clearTurnPlanTransientState(targetId);
          curLastActivityTs = Date.now();
          sseRenderedIids.clear();
          sseRenderedPlanFps.clear();
          queueMutVer++;
          if (typeof d.queuePaused === 'boolean') curQueuePaused = d.queuePaused;
          if (Array.isArray(d.queuedMessages)) {
            curQueuedMsgs = preservePendingQueue(d.queuedMessages);
            renderQueuedTray();
          }
          syncHotTranscriptQueue(curNode, curTab, targetId, curQueuedMsgs, curQueuePaused);
          if (d.item && (d.item.text != null || d.item.content != null || (Array.isArray(d.item.attMetas) && d.item.attMetas.length))) {
            const hText = String((d.item.rawText != null && d.item.rawText !== '') ? d.item.rawText : ((d.item.text != null ? d.item.text : d.item.content) || ''));
            const hAtts = Array.isArray(d.item.attMetas) ? d.item.attMetas : [];
            const hQid = String(d.item.id || '');
            const hMid = d.item.mid || ('qh_' + (hQid || Date.now()));
            if ((hText || hAtts.length) && !pendingMsgs.some((p) => p.mid === hMid || (hQid && p.qid === hQid) || (samePending(p, targetId) && p.rawText === hText && (Date.now() - p.ts) < 20000))) {
              pendingMsgs.push({ node: curNode, tab: curTab, mid: hMid, qid: hQid, cid: targetId, text: hText || '（已添加附件）', rawText: hText, attachments: hAtts, ts: Date.now(), done: true });
            }
          }
          curLive = 'running';
          curInterruptedInfo = null;
          window.curInterruptedReason = '';
          updateStopAndLiveUI();
          renderSseStream();
          renderMsgs();
          scrollToBottom(true);
          loadConv(targetId, { silent: true, forceRefresh: true });
          loadList({ silent: true, force: true });
        } else if (d.type === 'delta') {
          sseHasReceivedEvent = true;
          sseThoughtClosed = true;
          sseState.bgSummary = '';
          curLastActivityTs = Date.now();
          sseState.text += d.text || '';
          scheduleSseRender();
        } else if (d.type === 'step' && d.step) {
          sseHasReceivedEvent = true;
          sseState.bgSummary = '';
          curLastActivityTs = Date.now();
          const stArr = sseState.steps;
          const idx = d.step.id ? stArr.findIndex((x) => x.id === d.step.id) : -1;
          if (idx >= 0) {
            stArr[idx] = Object.assign({}, stArr[idx], d.step);
          } else if (!d.step.id && d.step.kind === 'thought' && !sseThoughtClosed && stArr.length && stArr[stArr.length - 1].kind === 'thought') {
            stArr[stArr.length - 1] = Object.assign({}, stArr[stArr.length - 1], d.step);
          } else {
            stArr.push(d.step);
          }
          sseThoughtClosed = (d.step.kind !== 'thought');
          if (stArr.length > 500) sseState.steps = stArr.slice(-500);
          sseState.stepCount = Math.max(Number(d.stepCount || 0), sseState.steps.length);
          const stepDeduped = dedupeSseAgainstMessages();
          syncHotLiveSteps(targetId, stepDeduped.steps, stepDeduped.stepCount);
          renderSseStream();
        } else if (d.type === 'plan_steps' && Array.isArray(d.planSteps)) {
          sseHasReceivedEvent = true;
          sseState.bgSummary = '';
          curLastActivityTs = Date.now();
          sseState.planSteps = d.planSteps;
          sseState.planExplanation = d.explanation || '';
          curLivePlanSteps = d.planSteps.slice();
          if (d.planSteps.length) {
            lastTurnCompletedPlan = { cid: targetId, steps: d.planSteps.slice(), explanation: sseState.planExplanation || '', turnUserTs: getLoadedTurnUserTs(msgData, targetId), ts: Date.now() };
          }
          liveExtrasSig = computeLiveExtrasSig();
          if (prevHadLivePlan !== hasActiveLivePlanSteps()) renderMsgs();
          else renderSseStream();
        } else if (d.type === 'plan_delta' || d.type === 'plan_review') {
          sseHasReceivedEvent = true;
          sseState.bgSummary = '';
          curLastActivityTs = Date.now();
          if (d.planReview) sseState.planReview = d.planReview;
          renderSseStream();
        } else if (d.type === 'heartbeat') {
          sseHasReceivedEvent = true;
          const hadBg = sseState.bgSummary;
          const nextBg = String(d.summary || '').trim();
          const wasShimmer = isLiveExecutionActive();
          if (targetTab === 'codex' && d.source === 'desktop' && d.live === 'running') confirmCodexDesktopRunning();
          curLastActivityTs = Math.max(curLastActivityTs || 0, Number(d.ts || 0), Date.now());
          sseState.bgSummary = nextBg;
          if (nextBg !== hadBg || !wasShimmer) renderSseStream();
        } else if (d.type === 'approval_pending') {
          window.BridgeInbox?.refresh();
        } else if (d.type === 'interaction' && d.interaction) {
          window.BridgeInbox?.refresh();
          sseHasReceivedEvent = true;
          sseState.interactions = sseState.interactions.filter((x) => x.interactionId !== d.interaction.interactionId);
          sseState.interactions.push(d.interaction);
          renderSseStream();
        } else if (d.type === 'interaction_resolved') {
          window.BridgeInbox?.refresh();
          sseHasReceivedEvent = true;
          sseState.interactions = sseState.interactions.filter((x) => x.interactionId !== d.interactionId);
          renderSseStream();
        } else if (targetTab === 'codex' && d.type === 'idle') {
          // An idle stream can mean reconnect replay has no events for the current owner.
          sseLastEid = 0;
          sseRetryAfterTs = Date.now() + 1200;
          closeSse({ silent: true, preserveDom: sseHasReceivedEvent });
          sseReconnectTimer = setTimeout(() => {
            sseReconnectTimer = null;
            if (isCurrentChat()) syncSseStream();
          }, 1200);
          loadConv(targetId, { silent: true, forceRefresh: true });
        } else if (d.type === 'done' || d.type === 'error' || d.type === 'idle') {
          sseState.bgSummary = '';
          liveStepsOpenByKey.delete(`${curNode}|${curTab}|${targetId}`);
          if (sseSource) { try { sseSource.close(); } catch (e) {} sseSource = null; }
          if (sseStreamRafId) { cancelAnimationFrame(sseStreamRafId); sseStreamRafId = 0; }
          sseLastEid = 0;
          sseDesktopRunningAt = 0;
          const snapPlan = (sseState.planSteps && sseState.planSteps.length) ? sseState.planSteps.slice() : curLivePlanSteps.slice();
          if (snapPlan.length) {
            lastTurnCompletedPlan = { cid: targetId, steps: snapPlan, explanation: sseState.planExplanation || '', turnUserTs: getLoadedTurnUserTs(msgData, targetId), ts: Date.now() };
          }
          sseHandOffPending = Boolean(sseHasReceivedEvent);
          if (sseHandOffPending) {
            sseStreamRenderedLen = 1e9;
            renderSseStream({ flush: true });
            if (sseHandOffTimer) clearTimeout(sseHandOffTimer);
            sseHandOffTimer = setTimeout(() => {
              if (sseHandOffPending && isCurrentChat()) {
                closeSse();
                loadConv(targetId, { silent: true, forceRefresh: true });
              }
            }, 4500);
          } else {
            closeSse();
          }
          if (typeof d.queuePaused === 'boolean' || Array.isArray(d.queuedMessages)) {
            if (typeof d.queuePaused === 'boolean') curQueuePaused = d.queuePaused;
            if (Array.isArray(d.queuedMessages)) curQueuedMsgs = preservePendingQueue(d.queuedMessages);
            renderQueuedTray();
          }
          if (d.interrupted) {
            curLive = 'interrupted';
            curInterruptedInfo = { reason: d.reason || d.error || '', userStopped: Boolean(d.userStopped) };
            window.curInterruptedReason = curInterruptedInfo.reason || '';
            updateStopAndLiveUI();
            renderInteractiveHost();
          }
          if (d.type === 'error' && !d.interrupted && (d.err || d.error)) {
            const cHost = document.getElementById('convCardsHost');
            if (cHost && window.BridgeCards) {
              cHost.querySelectorAll('.ab-err-card').forEach((n) => n.remove());
              const ec = BridgeCards.renderErrorCard(d, () => loadConv(targetId, { silent: false }));
              ec.dataset.hostKey = 'err';
              cHost.appendChild(ec);
            }
          }
          loadConv(targetId, { silent: true, forceRefresh: true });
          loadList({ silent: true, force: true });
        }
      } catch (e) {}
    };
    es.onerror = () => {
      if (sseSource !== es || !isCurrentChat()) return;
      sseFails++;
      if (isSessionRunningState(curLive)) {
        window.BridgeRemote?.disconnected();
        const useDesktopStatus = targetTab === 'codex' && curLiveSource === 'desktop';
        const delay = Math.min(12000, Math.round(1200 * Math.pow(1.8, Math.min(sseFails - 1, 4))));
        sseRetryAfterTs = Date.now() + delay;
        closeSse({ silent: true, preserveDom: true, keepRetryTimer: true });
        if (sseReconnectTimer) clearTimeout(sseReconnectTimer);
        sseReconnectTimer = setTimeout(async () => {
          sseReconnectTimer = null;
          if (!isCurrentChat() || !isSessionRunningState(curLive)) return;
          if (useDesktopStatus) {
            await loadConv(targetId, { silent: true, forceRefresh: true });
            if (isCurrentChat() && isSessionRunningState(curLive)) syncSseStream();
          } else {
            syncSseStream();
            loadConv(targetId, { silent: true });
          }
        }, delay);
      } else {
        closeSse();
      }
    };
  }

  // ---------- 12. Mode Toggle Pill, Header Model Switcher & Effort Controls ----------
  function getModelCatalogList() {
    const cat = getModelCatalog(curTab, curNode);
    return ((cat && cat.models) || []).filter((m) => !m.hidden);
  }

  function getActiveModelObj(id = curModelId) {
    const models = getModelCatalogList();
    const low = String(id || '').toLowerCase();
    return models.find((m) => m.id === id) || (low ? models.find((m) => String(m.id || '').toLowerCase() === low) : null) || null;
  }

  function getModelDisplayName(id) {
    if (!id) return '模型';
    const hit = getActiveModelObj(id);
    return (hit && (hit.name || hit.id)) || id;
  }

  function pickDefaultModelId(tab, models) {
    const list = Array.isArray(models) ? models : [];
    if (!list.length) return '';
    const hasGemini = tab === 'agy' || list.some((m) => /gemini/i.test(String((m && (m.id || m.name)) || '')));
    if (hasGemini) {
      const exactNeon = list.find((m) => String(m.id || '').toLowerCase() === 'gemini-pro-orchestrator-neon');
      if (exactNeon) return exactNeon.id;
      const exactBase = list.find((m) => String(m.id || '').toLowerCase() === 'gemini-pro-orchestrator');
      if (exactBase) return exactBase.id;
      const gemOrch = list.find((m) => {
        const hay = String((m && (m.id || m.name)) || '').toLowerCase();
        return hay.includes('gemini') && hay.includes('orchestr');
      });
      if (gemOrch) return gemOrch.id;
      const anyOrch = list.find((m) => String((m && (m.id || m.name)) || '').toLowerCase().includes('orchestr'));
      if (anyOrch) return anyOrch.id;
    }
    return (list[0] && list[0].id) || '';
  }

  function getActiveModelId() {
    if (curModelId) return curModelId;
    const models = getModelCatalogList();
    return pickDefaultModelId(curTab, models);
  }

  function renderHeaderModelBtn() {
    const btn = document.getElementById('hdrModelBtn');
    const nameEl = document.getElementById('hdrModelName');
    const effEl = document.getElementById('hdrEffortTag');
    if (!btn) return;
    if (!cur) {
      btn.style.display = 'none';
      return;
    }
    const models = getModelCatalogList();
    const show = models.length > 0 || !!curModelId;
    btn.style.display = show ? 'inline-flex' : 'none';
    const activeId = getActiveModelId();
    if (nameEl) nameEl.textContent = getModelDisplayName(activeId);
    const label = [getModelDisplayName(activeId), curEffortVal, currentModelNote()].filter(Boolean).join(' · ');
    btn.title = label;
    btn.setAttribute('aria-label', '模型与思考深度，' + label);
    if (effEl) {
      const obj = getActiveModelObj(activeId) || models[0];
      const efforts = (obj && obj.efforts) || [];
      effEl.textContent = efforts.length ? (curEffortVal || '') : '';
    }
  }

  function renderModelPickerHtml() {
    const models = getModelCatalogList();
    const list = models.slice();
    if (curModelId && !list.some((m) => m.id === curModelId)) {
      list.unshift({ id: curModelId, name: curModelId, efforts: [] });
    }
    const activeId = curModelId || pickDefaultModelId(curTab, list);
    const activeObj = list.find((m) => m.id === activeId) || null;
    const efforts = (activeObj && activeObj.efforts) || [];
    const mHtml = list.length
      ? list.map((m) => UI.menuItem({
          label: m.name || m.id,
          active: m.id === activeId,
          checkSlot: true,
          onclick: `pickModelOption('${esc(m.id)}')`,
        })).join('')
      : UI.emptyState({ title: '当前会话无可选模型' });
    const eHtml = efforts.length
      ? UI.menuDivider() + UI.menuSection('思考深度') + UI.segmented({
          items: efforts.map((e) => {
            const val = String(e.value || '');
            return {
              label: val,
              active: val === curEffortVal || (!curEffortVal && e === efforts[0]),
              onclick: `pickEffortOption('${esc(val)}')`,
            };
          }),
        })
      : '';
    const current = modelEvidence.get(getSessionDraftKey());
    const active = isSessionRunningState(curLive) && current?.actual || (executionState().owner === 'desktop' ? '由桌面端管理，待核实' : '待核实');
    return UI.menuSection('本轮实际', active) + UI.menuSection('下轮偏好', currentModelNote()) + UI.menuList(mHtml) + eHtml;
  }

  function renderModePopHtml() {
    const isPlan = curSessionMode === 'plan';
    const execModeVal = curTab === 'workbuddy' ? 'craft' : 'default';
    return UI.menuItem({ iconHtml: ICON_EXEC, label: '执行', active: !isPlan, checkSlot: true, onclick: `pickModeOption('${execModeVal}')` }) +
      UI.menuItem({ iconHtml: ICON_PLAN, label: 'Plan', active: isPlan, checkSlot: true, onclick: "pickModeOption('plan')" });
  }

  function refreshOpenModelViews() {
    const mp = document.getElementById('modelPop');
    if (mp && mp.classList.contains('on')) mp.innerHTML = renderModelPickerHtml();
    const mdp = document.getElementById('modePop');
    if (mdp && mdp.classList.contains('on')) mdp.innerHTML = renderModePopHtml();
    const ms = document.getElementById('mobileSheet');
    if (ms?.classList.contains('on') && mobileSheetKind === 'model') {
      const body = document.getElementById('mobileSheetBody');
      if (body) body.innerHTML = renderModelPickerHtml();
    }
  }

  function updateModeTogglePill() {
    const btn = document.getElementById('compModeBtn');
    const ico = document.getElementById('compModeIcon');
    const lbl = document.getElementById('compModeLabel');
    if (btn) {
      if (!cur) {
        btn.style.display = 'none';
      } else {
        btn.style.display = 'inline-flex';
        const isPlan = curSessionMode === 'plan';
        btn.classList.toggle('plan-active', isPlan);
        if (ico) ico.innerHTML = isPlan ? ICON_PLAN : ICON_EXEC;
        if (lbl) lbl.textContent = isPlan ? 'Plan' : '执行';
        lbl?.classList.remove('sr-only');
        btn.title = isPlan ? 'Plan 规划模式' : '执行模式';
        btn.setAttribute('aria-label', '切换模式，' + btn.title);
      }
    }
    const mdp = document.getElementById('modePop');
    if (mdp && mdp.classList.contains('on')) mdp.innerHTML = renderModePopHtml();
  }

  async function setSessionMode(nextMode) {
    if (!cur || modelBusy || nextMode === curSessionMode) return;
    await applyModelUpdate({mode:nextMode});
  }

  window.toggleModeMenu = function (ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (!cur) return;
    const pop = document.getElementById('modePop');
    const btn = document.getElementById('compModeBtn');
    if (!pop) return;
    const willOpen = !pop.classList.contains('on');
    if (willOpen && Date.now() - lastSessionEnterTs < 320) return;
    closePopMenus();
    if (willOpen) {
      pop.innerHTML = renderModePopHtml();
      pop.classList.add('on');
      if (btn) btn.classList.add('open');
    }
  };

  window.toggleComposerMode = async function () {
    const isPlan = curSessionMode === 'plan';
    const nextMode = isPlan ? (curTab === 'workbuddy' ? 'craft' : 'default') : 'plan';
    await setSessionMode(nextMode);
  };

  window.pickModeOption = async function (nextMode) {
    document.getElementById('modePop')?.classList.remove('on');
    document.getElementById('compModeBtn')?.classList.remove('open');
    await setSessionMode(nextMode);
  };

  window.openWsTabFromMenu = function (tab) {
    closePopMenus();
    closeSheet('mobileSheet');
    wsTab = tab;
    document.querySelectorAll('.ws-tab').forEach(el=>el.classList.toggle('active',el.dataset.wtab===tab));
    toggleWsDrawer(true);
  };

  window.togglePinCurrent = async function () {
    if (!cur) return;
    const meta = findSessionMeta(cur);
    await performSessionPin(cur, !meta.pinned);
  };

  window.toggleArchiveCurrent = async function () {
    if (!cur) return;
    const meta = findSessionMeta(cur);
    await performSessionArchive(cur, !meta.archived);
  };

  window.openModelSheet = function () {
    mobileSheetKind = 'model';
    const body = document.getElementById('mobileSheetBody');
    if (body) body.innerHTML = renderModelPickerHtml();
    const sheet = document.getElementById('mobileSheet');
    if (sheet) {
      sheet.dataset.kind = 'model';
      sheet.setAttribute('aria-label', '选择模型');
      openTrackedSheet('mobileSheet');
    }
    syncMobileBottomNav();
    if (!getModelCatalog(curTab, curNode)) {
      ensureModelCatalog(curNode, curTab).then((d) => { if (d && d.ok) refreshOpenModelViews(); });
    }
  };

  window.toggleModelMenu = function (ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    if (!cur) return;
    if (isMobile()) {
      closePopMenus();
      openModelSheet();
      return;
    }
    const pop = document.getElementById('modelPop');
    const btn = document.getElementById('hdrModelBtn');
    if (!pop) return;
    const willOpen = !pop.classList.contains('on');
    if (willOpen && Date.now() - lastSessionEnterTs < 320) return;
    closePopMenus();
    if (willOpen) {
      if (!getModelCatalog(curTab, curNode)) {
        ensureModelCatalog(curNode, curTab).then((d) => { if (d && d.ok) refreshOpenModelViews(); });
      }
      pop.innerHTML = renderModelPickerHtml();
      pop.classList.add('on');
      if (btn) btn.classList.add('open');
    }
  };

  window.pickModelOption = function (id) {
    if (!id || modelBusy || !cur) return;
    const chosen = getActiveModelObj(id);
    const efforts = chosen?.efforts || [];
    const effort = efforts.find(e => e.value === curEffortVal)?.value || efforts[0]?.value;
    if (!efforts.length) {
      document.getElementById('modelPop')?.classList.remove('on');
      if (mobileSheetKind === 'model') closeSheet('mobileSheet');
    }
    applyModelUpdate({model:id, effort});
  };

  window.pickEffortOption = function (val) {
    if (!cur || modelBusy) return;
    document.getElementById('modelPop')?.classList.remove('on');
    if (mobileSheetKind === 'model') closeSheet('mobileSheet');
    applyModelUpdate({model:curModelId, effort:val});
  };

  function ensureModelCatalog(nodeId, tab) {
    if (!AGENTS[tab] || !AGENTS[tab].models) return Promise.resolve(null);
    if (getModelCatalog(tab, nodeId)) return Promise.resolve(getModelCatalog(tab, nodeId));
    const epochSnap = nodeEpoch;
    return api(AGENTS[tab].models, { nodeId, signal: nodeAbortCtl.signal }).then((d) => {
      if (epochSnap === nodeEpoch && nodeId === curNode && d && d.ok) {
        setModelCatalog(tab, nodeId, d);
      }
      return d;
    }).catch(() => null);
  }

  const modelEvidence = new Map();
  let modelReadGeneration = 0;
  function currentModelNote() {
    const state = modelEvidence.get(getSessionDraftKey());
    return state?.note || (isSessionRunningState(curLive) ? '下轮生效' : '待核实');
  }

  async function loadModelInfo() {
    if (isDot(cur)) return;
    if (modelBusy) return;
    const generation = ++modelReadGeneration;
    if (!cur) {
      renderHeaderModelBtn();
      return;
    }
    const tabSnap = curTab;
    const cidSnap = cur;
    const nodeSnap = curNode;
    const epochSnap = nodeEpoch;
    const ep = AGENTS[tabSnap];
    try {
      if (!getModelCatalog(tabSnap, nodeSnap) && ep && ep.models) {
        const d = await api(ep.models, { nodeId: nodeSnap, signal: nodeAbortCtl.signal });
        if (epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
        if (d && d.ok) setModelCatalog(tabSnap, nodeSnap, d);
      }
    } catch (e) {}
    if (epochSnap !== nodeEpoch || tabSnap !== curTab || cidSnap !== cur || nodeSnap !== curNode) return;

    const models = getModelCatalogList();
    let curInfo = {};
    try {
      if (ep && ep.modelCurrent) curInfo = await api(ep.modelCurrent(cidSnap), { nodeId: nodeSnap, priority: 'high', signal: convAbortCtl ? convAbortCtl.signal : nodeAbortCtl.signal });
    } catch (e) {}
    if (epochSnap !== nodeEpoch || tabSnap !== curTab || cidSnap !== cur || nodeSnap !== curNode) return;

    if (modelBusy || generation !== modelReadGeneration || !curInfo) return;
    const key = getSessionDraftKey();
    const previous = modelEvidence.get(key);
    if (curInfo.ok && curInfo.model) {
      const actual = curInfo.thread_model || (isSessionRunningState(curLive) && curLiveSource !== 'desktop' ? previous?.actual || '' : '');
      const deferred = previous?.deferred && isSessionRunningState(curLive);
      modelEvidence.set(key, { actual, deferred, note: deferred ? '已保存，下轮生效' : curInfo.verified === false ? '待核实' : '已读取偏好' });
    }
    const cm = curInfo.model || (tabSnap === 'workbuddy' && window._wbModel && window._wbModel[cidSnap]) || curModelId || pickDefaultModelId(tabSnap, models);
    const ce = curInfo.effort || curInfo.thoughtLevel || curEffortVal || '';
    if (curInfo.mode) {
      curSessionMode = curInfo.mode;
      updateModeTogglePill();
    }
    curModelId = cm;
    const chosen = getActiveModelObj(curModelId) || models[0] || null;
    const efforts = (chosen && chosen.efforts) || [];
    curEffortVal = efforts.length ? (ce || efforts[0].value || '') : '';
    renderHeaderModelBtn();
    refreshOpenModelViews();
  }

  async function applyModelUpdate(change) {
    if (modelBusy || !cur || !apiBase().modelUpdate) return;
    const nodeId = curNode, tab = curTab, id = cur, target = getSessionDraftKey();
    const epoch = nodeEpoch;
    const inSession = () => epoch === nodeEpoch && getSessionDraftKey() === target;
    const body = {id, ...change};
    if (tab === 'workbuddy' && body.effort) {
      body.thoughtLevel = body.effort;
      delete body.effort;
    }
    modelBusy = true;
    ++modelReadGeneration;
    try {
      const j = await api(apiBase().modelUpdate, {
        nodeId, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      });
      if (!inSession()) return;
      if (!j?.ok) { toast(j?.error || '设置未保存，保留原值'); return; }
      const actual = j.actual || {};
      const deferred = !!j.deferred;
      const verified = j.verified === true && Object.keys(actual).length > 0;
      const note = deferred ? '已保存，下轮生效' : verified ? '已核实设置' : '已提交，生效情况待核实';
      const previous = modelEvidence.get(target);
      const active = isSessionRunningState(curLive) && deferred ? previous?.actual : '';
      modelEvidence.set(target, {actual: active, deferred, note});
      if (verified || deferred) {
        curModelId = actual.model || change.model || curModelId;
        curEffortVal = actual.thoughtLevel ?? actual.effort ?? change.effort ?? (change.model ? '' : curEffortVal);
        curSessionMode = actual.mode || change.mode || curSessionMode;
      }
      renderHeaderModelBtn();
      updateModeTogglePill();
      refreshOpenModelViews();
      toast(note);
    } catch (_) { if (inSession()) toast('设置结果待核实，正在读取原生端'); }
    finally {
      modelBusy = false;
      loadModelInfo();
    }
  }

  // ---------- 13. Navigation & History State ----------
  function buildHash(tab, id, node = curNode) {
    const base = (node && node !== 'local') ? `#@${encodeURIComponent(node)}/${tab}` : `#${tab}`;
    return id ? `${base}/${encodeURIComponent(id)}` : base;
  }
  function safeDecode(s) { try { return decodeURIComponent(s); } catch (e) { return s; } }
  function buildWebHash(nodeId, mountId) {
    if (mountId) return `#web/${encodeURIComponent(nodeId || 'local')}/${encodeURIComponent(mountId)}`;
    return '#web';
  }
  function syncWebHash(nodeId, mountId, push = true) {
    const h = buildWebHash(nodeId, mountId);
    if (push) pushNavState(h, '', false);
    else replaceNavState(h);
  }
  let appReturnAnchor;
  function rememberChat() {
    const el = document.getElementById('msgScroll');
    appReturnAnchor = cur && el ? {id:cur,tab:curTab,node:curNode,top:el.scrollTop,follow:el.scrollHeight-el.clientHeight-el.scrollTop<40} : null;
    if (cur) saveDraft();
  }
  function resumeChat(fromHistory = false) {
    webMode = false;
    closePopMenus();
    if (!fromHistory) pushNavState(buildHash(curTab,cur,curNode));
    syncLayoutState();
    const st = appReturnAnchor;
    if (!cur) return;
    const id=cur;
    const restore = () => {
      const el=document.getElementById('msgScroll');
      if (!webMode && el && st && cur===st.id && curTab===st.tab && curNode===st.node)
        el.scrollTop=st.follow ? el.scrollHeight : st.top;
    };
    restore();
    if (!historyPage) loadConv(id,{silent:true,forceRefresh:true});
    else syncSseStream();
  }
  window.openWebMounts = function (nodeId = '', mountId = '') {
    const wasWeb = webMode;
    if (!wasWeb) rememberChat();
    webMode = true;
    closeSse({ silent: true });
    if (typeof releaseEditingQueueBeforeLeave === 'function') releaseEditingQueueBeforeLeave();
    if (wsDrawerOpen) toggleWsDrawer(false);
    closePopMenus();
    syncLayoutState();
    if (!wasWeb || mountId) pushNavState(buildWebHash(nodeId, mountId), '', false);
    if (window.BridgeMounts) BridgeMounts.open(nodeId, mountId, false);
  };
  window.toggleWebMountsFromSidebar = function () {
    if (!webMode) {
      openWebMounts();
      return;
    }
    if (window.BridgeMounts && BridgeMounts.getViewMode && BridgeMounts.getViewMode() === 'viewer') {
      BridgeMounts.showHome(true);
      return;
    }
    webMode = false;
    closePopMenus();
    if (window.BridgeMounts && BridgeMounts.closeMenus) BridgeMounts.closeMenus();
    pushNavState(buildHash(curTab, cur, curNode), '', false);
    syncLayoutState();
  };
  function parseHash() {
    const raw = (location.hash || '').replace(/^#/, '');
    if (!raw) return { web: false, node: '', mountId: '', tab: 'agy', id: '' };
    if (raw === 'web') return { web: true, node: '', mountId: '', tab: curTab, id: '' };
    if (raw.startsWith('web/')) {
      const parts = raw.slice(4).split('/');
      if (!validTargetNode(safeDecode(parts[0] || 'local'))) return { web: true, node: '', mountId: '', tab: curTab, id: '' };
      return {
        web: true,
        node: safeDecode(parts[0] || 'local'),
        mountId: safeDecode(parts[1] || ''),
        tab: curTab,
        id: '',
      };
    }
    let node = 'local', rest = raw;
    if (rest.startsWith('@')) {
      const slash = rest.indexOf('/');
      const candidate = safeDecode(rest.slice(1, slash < 0 ? undefined : slash));
      if (!validTargetNode(candidate)) return { web: false, node: curNode, tab: curTab, id: '' };
      if (slash > 1) { node = safeDecode(rest.slice(1, slash)); rest = rest.slice(slash + 1); }
      else return { web: false, node: safeDecode(rest.slice(1)), tab: 'agy', id: '' };
    }
    if (Object.keys(AGENTS).some((t) => rest.startsWith(t + '/'))) {
      const idx = rest.indexOf('/');
      return { web: false, node, tab: rest.slice(0, idx), id: safeDecode(rest.slice(idx + 1)) };
    }
    if (Object.keys(AGENTS).includes(rest)) return { web: false, node, tab: rest, id: '' };
    return { web: false, node, tab: curTab, id: safeDecode(rest) };
  }
  function makeNavState(depth, modal = '', fromList = false) {
    return { abNav: true, depth, web: webMode, node: curNode, tab: curTab, id: cur, modal, fromList };
  }
  function writeNavState(hash, modal, fromList, replace = false) {
    const layer = history.state?.layer;
    const parents=history.state?.parents||[];
    const returnToLayer = layer && ['eventsModal','cmdPalette'].includes(layer.id) && hash!==location.hash;
    // A command that leaves a layer uses its history entry for the destination.
    if (!returnToLayer && (replace || layer)) history.replaceState(makeNavState(navDepth, modal, fromList), '', hash);
    else history.pushState(makeNavState(++navDepth, modal, fromList), '', hash);
    navHash = location.hash;
    if (layer) {
      closeMobileLayer(layer.id);
      for (const parent of [...parents].reverse()) closeMobileLayer(parent.id);
    }
  }

  function pushNavState(hash, modal = '', fromList = false) {
    writeNavState(hash, modal, fromList);
  }

  function replaceNavState(hash, fromList = false) {
    writeNavState(hash, '', fromList, true);
  }

  function openMobileLayer(id) {
    const panel = document.getElementById(id);
    if (restoringNav || !panel || panel.classList.contains('on') || (id==='wsDrawer' && !isMobile())) return;
    const entry = history.state?.abNav ? history.state : makeNavState(navDepth);
    const layer = { id, token: ++mobileLayerToken };
    panel.dataset.mobileLayer = String(layer.token);
    panel.style.setProperty('--layer-offset',String((entry.parents?.length || 0)+(entry.layer?1:0)));
    if (panel.matches('.ab-modal,.ab-sheet')) {
      panel.setAttribute('role','dialog'); panel.setAttribute('aria-modal','true');
      const heading=panel.querySelector('.ab-dialog-head > :first-child,.ab-sheet-title');
      if (heading && !panel.hasAttribute('aria-labelledby')) {
        if (!heading.id) heading.id=id+'Title';
        panel.setAttribute('aria-labelledby',heading.id);
      }
      requestAnimationFrame(()=>{
        if (!panel.classList.contains('on') || panel.contains(document.activeElement) || history.state?.layer?.token!==layer.token) return;
        panel.querySelector('.ab-dialog-head button,[data-dismiss],button:not(:disabled)')?.focus({preventScroll:true});
      });
    }
    panel._previousFocus = document.activeElement;
    if (entry.layer && !document.getElementById(entry.layer.id)?.classList.contains('on')) {
      history.replaceState({ ...entry, layer }, '', location.hash);
    } else {
      const parents = entry.layer ? [...(entry.parents || []), entry.layer] : [];
      history.pushState({ ...entry, depth: ++navDepth, parents, layer }, '', location.hash);
    }
  }

  function openTrackedSheet(id) {
    openMobileLayer(id);
    UI.sheet.open(id);
  }

  function finishMobileLayer(id) {
    const entry = history.state?.layer;
    if (restoringNav || entry?.id !== id) return;
    // A row can close its sheet and synchronously open a dialog or navigate.
    queueMicrotask(() => {
      if (history.state?.layer?.token === entry.token && !document.getElementById(id)?.classList.contains('on')) {
        const previous = document.getElementById(id)?._previousFocus;
        if (previous?.isConnected && !isTextInputFocused()) previous.focus({preventScroll:true});
        history.back();
      }
    });
  }

  function closeMobileLayer(id) {
    const panel = document.getElementById(id);
    if (!panel?.classList.contains('on')) return;
    if (id === 'wsDrawer') toggleWsDrawer(false);
    else if (id === 'imgLightbox') UI.lightbox.close();
    else if (id === 'eventsModal') closeEventsModal(true);
    else if (panel.classList.contains('ab-sheet')) closeSheet(id);
    else closeModal(id);
    if (panel._previousFocus?.isConnected && !isTextInputFocused()) panel._previousFocus.focus({preventScroll:true});
  }

  function restoreMobileLayer(layer) {
    if (!layer) return;
    const panel = document.getElementById(layer.id);
    if (panel?.dataset.mobileLayer !== String(layer.token) || panel.classList.contains('on')) return;
    if (layer.id === 'mobileSheet') {
      const viewer = webMode && document.body.dataset.webView === 'viewer';
      const trigger = viewer ? document.getElementById('webViewerActionsBtn') : document.querySelector('#mobileBottomNav [data-nav-page="actions"]');
      if (mobileSheetKind === 'model') openModelSheet();
      else openMobileSheet(trigger);
    } else if (layer.id === 'wsDrawer') toggleWsDrawer(true);
    else if (layer.id === 'eventsModal') UI.modal.open(layer.id);
    else if (layer.id === 'inboxModal') window.BridgeInbox?.openPolicy();
    else if (layer.id === 'imgLightbox' && lastLightbox) UI.lightbox.open(...lastLightbox);
    else if (layer.id === 'filePreviewModal') {
      panel.querySelectorAll('audio,video').forEach(m => { if (m._previewSrc) m.src = m._previewSrc; });
      UI.modal.open(layer.id);
    }
    else if (panel.classList.contains('ab-sheet')) UI.sheet.open(layer.id);
    else UI.modal.open(layer.id);
  }

  function dismissMobileLayer() {
    if (UI.lightbox.isOpen()) {
      UI.lightbox.close();
      return true;
    }
    const tracked = document.getElementById(history.state?.layer?.id || '');
    const panel = tracked?.classList.contains('on') ? tracked : document.querySelector('.ab-sheet.on, .ab-modal.on, #wsDrawer.on');
    if (panel) {
      if (panel.id === 'eventsModal') closeEventsModal();
      else closeMobileLayer(panel.id);
      return true;
    }
    if (document.querySelector('.dd-menu.on, .pop-menu.on')) {
      closePopMenus();
      window.BridgeMounts?.closeMenus();
      return true;
    }
    if (webMode && window.BridgeMounts && BridgeMounts.isFullscreen()) {
      BridgeMounts.toggleFullscreen(false);
      return true;
    }
    return false;
  }

  window.switchTab = function (t) {
    if (!AGENTS[t] || !isAgentInstalled(t)) return;
    if (t === curTab) {
      if (webMode) {
        webMode = false;
        pushNavState(buildHash(curTab, cur, curNode), '', false);
        syncLayoutState();
      }
      return;
    }
    webMode = false;
    if (typeof releaseEditingQueueBeforeLeave === 'function') releaseEditingQueueBeforeLeave();
    closeSse();
    if (convAbortCtl) { try { convAbortCtl.abort(); } catch (e) {} convAbortCtl = null; }
    resetSseBackoff(); sseLastEid = 0;
    curTab = t;
    document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
    document.getElementById('tab-' + t).classList.add('active');
    cur = ''; resetActiveChatTransientState(); msgData = []; msgCount = 12; fetchLimit = 12; msgSignature = '';
    pushNavState(buildHash(curTab, '', curNode), '', false);
    syncLayoutState();
    syncClientLaunchUI();
    syncAgentTabStates();
    renderGroups();
    schedulePreloadPump(80);
    const hasTabBucket = !!getSessionBucket(curTab, curNode, showArchived);
    if (!hasTabBucket) hydrateBucketFromIDB(curNode, curTab, showArchived, nodeEpoch);
    loadList({ tab: curTab, nodeId: curNode, archived: showArchived, silent: hasTabBucket, fresh: false });
    loadQuota(false, t);
    renderAllQuotaRings();
    if (cur) ensureModelCatalog(curNode, t);
  };

  window.selectSession = function (id, { fromAction = false } = {}) {
    if (!id) return;
    if (!fromAction && window._abSuppressSessionClickUntil && Date.now() < window._abSuppressSessionClickUntil) return;
    cancelSideLongPress();
    closePopMenus();
    closeSheet('msgActionSheet');
    closeSheet('mobileSheet');
    lastSessionEnterTs = Date.now();
    const prevCur = cur;
    const wasWeb = webMode;
    const wasEmpty = !cur || wasWeb;
    if (prevCur === id && !wasWeb && !isMobile()) return;
    webMode = false;
    if (typeof releaseEditingQueueBeforeLeave === 'function') releaseEditingQueueBeforeLeave();
    if (wasEmpty) {
      const sl = document.getElementById('sideList');
      if (sl) savedSideScroll = sl.scrollTop;
    }
    closeSse({ silent: true });
    resetSseBackoff(); sseLastEid = 0;
    cur = id;
    resetActiveChatTransientState();
    msgData = []; msgCount = 12; fetchLimit = 12; msgSignature = ''; curSessionMode = 'default';
    syncLayoutState();
    renderInteractiveHost();
    const b = getSessionBucket(curTab, curNode, showArchived);
    const meta = b && Array.isArray(b.all) ? b.all.find((x) => x.id === id) : null;
    if (meta) {
      curLive = meta.live || '';
      curSubagents = meta.subagents || [];
      updateHeaderMeta({ title: meta.title || '会话', ws: meta.ws || '', project: meta.project || '' });
      updateStopAndLiveUI();
    } else {
      updateHeaderMeta({ title: '载入会话…', ws: '', project: '' });
    }
    const visibleDot = isDotMain(id) && !wasWeb &&
      document.querySelector('#sideList .session-item[data-sid="' + CSS.escape(id) + '"]');
    if (visibleDot) {
      const side = document.getElementById('sideList');
      side.querySelector('.session-item.active')?.classList.remove('active');
      visibleDot.classList.add('active');
      side._groupMarkup = null;
      scheduleDeferredRenderGroups();
    } else renderGroups();
    const nextHash = buildHash(curTab, id, curNode);
    if (wasEmpty || prevCur !== id) pushNavState(nextHash, '', wasEmpty);
    else replaceNavState(nextHash, !!(history.state && history.state.fromList));
    return loadConv(id);
  };

  window.backToList = function ({ direct = false } = {}) {
    if (!webMode && !cur) return;
    if (webMode) {
      if (!direct && window.BridgeMounts && BridgeMounts.handleBack()) return;
      webMode = false;
      cur = '';
      pushNavState(buildHash(curTab, '', curNode), '', false);
      syncLayoutState();
      return;
    }
    closeSse({ silent: true });
    if (typeof releaseEditingQueueBeforeLeave === 'function') releaseEditingQueueBeforeLeave();
    if (wsDrawerOpen) toggleWsDrawer(false);
    if (!direct && history.state && history.state.abNav && history.state.fromList && history.state.depth > 0) {
      history.back();
      return;
    }
    cur = ''; resetActiveChatTransientState(); msgSignature = '';
    pushNavState(buildHash(curTab, '', curNode), '', false);
    syncLayoutState();
    syncClientLaunchUI();
    syncAgentTabStates();
    renderGroups();
    schedulePreloadPump(80);
    requestAnimationFrame(() => { const sl = document.getElementById('sideList'); if (sl) sl.scrollTop = savedSideScroll; });
    loadList({ silent: true });
  };

  function applyRouteFromHistory(st) {
    const parsed = parseHash();
    const targetNode = (st && st.node) || parsed.node || curNode;
    if (!validTargetNode(targetNode)) return;
    const targetTab = (st && st.tab) || parsed.tab || 'agy';
    const targetId = (st && typeof st.id === 'string') ? st.id : (parsed.id || '');

    const targetWeb = Boolean((st && st.web) || parsed.web);
    if (targetWeb) {
      if (!webMode) rememberChat();
      webMode = true;
      syncLayoutState();
      if (window.BridgeMounts) BridgeMounts.open(parsed.node || '', parsed.mountId || '', false);
      return;
    }
    const wasWeb = webMode;
    webMode = false;

    // A temporarily missing node is still the intended target. Never load
    // the same conversation ID on the previously active computer.
    const nodeChanged = targetNode !== curNode;
    const tabChanged = !!(AGENTS[targetTab] && targetTab !== curTab);
    const idChanged = targetId !== cur;
    if (!wasWeb && !nodeChanged && !tabChanged && !idChanged) return;
    if (wasWeb && !nodeChanged && !tabChanged && !idChanged) {
      resumeChat(true);
      return;
    }

    if (nodeChanged) {
      performNodeSwitch(targetNode, {
        targetTab: tabChanged ? targetTab : curTab,
        targetSid: targetId || '',
        skipHistoryPush: true,
        skipAutoFetch: true,
      });
    } else {
      if ((tabChanged || idChanged) && typeof releaseEditingQueueBeforeLeave === 'function') {
        releaseEditingQueueBeforeLeave();
      }
      if (tabChanged) {
        curTab = targetTab;
        document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
        document.getElementById('tab-' + curTab).classList.add('active');
      }
    }
    if (nodeChanged || tabChanged) {
      renderAllQuotaRings();
      if (nodeChanged) loadAllVisibleQuotas();
      else loadQuota(false, curTab);
      if (cur || targetId) ensureModelCatalog(curNode, curTab);
    }

    cur = targetId || '';
    closeSse({ silent: true }); resetSseBackoff(); sseLastEid = 0;
    if (!cur) {
      resetActiveChatTransientState(); msgSignature = '';
      syncLayoutState();
      syncClientLaunchUI();
      syncAgentTabStates();
      renderGroups();
      schedulePreloadPump(80);
      requestAnimationFrame(() => { const sl = document.getElementById('sideList'); if (sl) sl.scrollTop = savedSideScroll; });
      if (nodeChanged && !getSessionBucket(curTab, curNode, showArchived)) {
        hydrateBucketFromIDB(curNode, curTab, showArchived, nodeEpoch);
      }
      loadList({ tab: curTab, nodeId: curNode, archived: showArchived, silent: !!getSessionBucket(curTab, curNode, showArchived), force: false, fresh: false, priority: 'high' });
    } else {
      resetActiveChatTransientState();
      msgData = []; msgCount = 12; fetchLimit = 12; msgSignature = '';
      syncLayoutState();
      renderInteractiveHost();
      syncClientLaunchUI();
      syncAgentTabStates();
      renderGroups();
      loadConv(cur);
    }
    if (nodeChanged) checkAllHealth({ respectCooldown: true, preferTab: curTab });
  }

  window.addEventListener('popstate', (e) => {
    const st = e.state?.abNav ? e.state : null;
    const pageChanged = !st || navHash !== location.hash;
    navHash = location.hash;
    navDepth = st ? (st.depth || 0) : 0;
    restoringNav = true;
    try {
      const layers = st?.layer ? [...(st.parents || []),st.layer] : [];
      for (const panel of document.querySelectorAll('.on[data-mobile-layer]')) {
        if (!layers.some(l => panel.id === l.id && panel.dataset.mobileLayer === String(l.token))) closeMobileLayer(panel.id);
      }
      if (isMobile() && pageChanged && wsDrawerOpen) toggleWsDrawer(false);
      const eventsOpen = document.getElementById('eventsModal')?.classList.contains('on');
      if (st?.modal !== 'events' && eventsOpen && !layers.some(l => l.id === 'eventsModal')) closeEventsModal(true);
      if (pageChanged) applyRouteFromHistory(st);
      if (st?.modal === 'events' && !eventsOpen) openEventsModal();
      layers.forEach(restoreMobileLayer);
    } finally {
      restoringNav = false;
    }
  });

  // ---------- 14. Composer, Attachments, Drafts, History, Outbox Queue ----------
  const historyKey = (node = curNode, tab = curTab, id = cur) => 'ab_prompt_hist_v2:' + draftStorageKey(node, tab, id);
  const inMemoryDrafts = new Map();
  let histCursor = -1;
  function draftKey(id) { return draftStorageKey(curNode, curTab, id || cur); }

  function persistDraftToStorage(nodeId, tab, cid, draftObj) {
    if (!cid) return;
    const key = draftStorageKey(nodeId, tab, cid);
    try {
      const txt = (draftObj && draftObj.text) || '';
      const cleanAtts = sanitizeAttsForDraft(draftObj && draftObj.atts);
      const ctxs = Array.isArray(draftObj && draftObj.ctxs) ? draftObj.ctxs : [];
      if (!txt && !cleanAtts.length && !ctxs.length) localStorage.removeItem(key);
      else localStorage.setItem(key, JSON.stringify({ text: txt, atts: cleanAtts, ctxs }));
      inMemoryDrafts.delete(key);
    } catch (_) {
      if (!inMemoryDrafts.has(key)) toast('浏览器存储不可用，草稿仅在本页保留');
      inMemoryDrafts.set(key, draftObj);
    }
  }

  function saveDraft() {
    if (!cur) return;
    if (typeof isEditingQueueActive === 'function' && isEditingQueueActive()) return;
    const ta = document.getElementById('inp');
    if (!ta) return;
    persistDraftToStorage(curNode, curTab, cur, { text: ta.value || '', atts: pendingAtts, ctxs: pendingContexts });
  }

  function restoreDraft(id) {
    const ta = document.getElementById('inp');
    if (!ta || !id) return;
    try {
      histCursor = -1;
      const raw = inMemoryDrafts.has(draftKey(id)) ? JSON.stringify(inMemoryDrafts.get(draftKey(id))) : localStorage.getItem(draftKey(id));
      if (raw) {
        const d = JSON.parse(raw);
        ta.value = d.text || '';
        pendingAtts = Array.isArray(d.atts) ? d.atts : [];
        pendingContexts = Array.isArray(d.ctxs) ? d.ctxs : [];
      } else {
        ta.value = '';
        pendingAtts = [];
        pendingContexts = [];
      }
    } catch (e) { ta.value = ''; pendingAtts = []; pendingContexts = []; }
    restoreSessionUploads(id);
    autoGrow(ta);
    renderAttPreview();
  }

  function addComposerContextChip(rawCtx) {
    if (!rawCtx) return;
    const kind = rawCtx.kind || 'quote';
    let item;
    if (kind === 'file') {
      const fp = String(rawCtx.path || '').trim();
      if (!fp) return;
      const base = fp.split(/[\\/]/).pop() || fp;
      item = { kind: 'file', title: '@' + base, meta: fp, preview: fp, path: fp };
    } else if (kind === 'code') {
      const codeTxt = String(rawCtx.content || '').trim();
      if (!codeTxt) return;
      const lang = String(rawCtx.lang || 'code').trim();
      const firstLn = String(rawCtx.meta || codeTxt.split('\n').find((x) => x.trim()) || '').trim().slice(0, 40);
      item = { kind: 'code', title: String(rawCtx.title || (lang + ' 片段')), meta: firstLn, preview: codeTxt.slice(0, 140), content: codeTxt, lang };
    } else if (kind === 'plan') {
      const planTxt = String(rawCtx.content || '').trim();
      item = { kind: 'plan', title: String(rawCtx.title || '调整实施计划'), meta: 'Plan', preview: planTxt.slice(0, 140), content: planTxt };
    } else {
      const qTxt = String(rawCtx.content || '').trim();
      if (!qTxt) return;
      const firstLn = String(qTxt.split('\n').find((x) => x.trim()) || '').trim().slice(0, 42);
      item = { kind: 'quote', title: String(rawCtx.title || '引用回复'), meta: firstLn, preview: qTxt.slice(0, 140), content: qTxt };
    }
    if (rawCtx.source?.idx != null) item.source = rawCtx.source;
    if (!pendingContexts.some(x => x.kind === item.kind && x.path === item.path && x.content === item.content)) {
      pendingContexts.push(item);
      renderAttPreview();
      saveDraft();
      syncComposerActionBtn();
    }
    const ta = document.getElementById('inp');
    if (ta) ta.focus();
  }

  function formatContextForPrompt(ctx) {
    if (!ctx) return '';
    if (ctx.kind === 'file' && ctx.path) return `@${ctx.path}`;
    if (ctx.kind === 'code' && ctx.content) {
      return '```' + (ctx.lang || '') + '\n' + ctx.content + '\n```';
    }
    if (ctx.kind === 'plan' && ctx.content) {
      return ctx.content.split('\n').slice(0, 18).map((ln) => '> ' + ln).join('\n');
    }
    if (ctx.content) {
      return ctx.content.split('\n').slice(0, 12).map((ln) => '> ' + ln).join('\n');
    }
    return '';
  }

  function pushPromptHistory(text) {
    if (!text) return;
    try {
      let arr = JSON.parse(localStorage.getItem(historyKey()) || '[]');
      arr = [text].concat(arr.filter((x) => x !== text)).slice(0, 30);
      localStorage.setItem(historyKey(), JSON.stringify(arr));
      histCursor = -1;
    } catch (e) {}
  }

  window.autoGrow = function (ta) {
    const maxH = Math.min(148, parseFloat(getComputedStyle(ta).maxHeight) || 148);
    const scroller = (cur && !webMode) ? document.getElementById('msgScroll') : null;
    const keepBottom = Boolean(scroller && isNearBottom());
    const prevTaH = ta.offsetHeight;
    ta.style.height = 'auto';
    const sh = ta.scrollHeight;
    ta.style.height = Math.min(sh, maxH) + 'px';
    ta.style.overflowY = sh > maxH ? 'auto' : 'hidden';
    syncComposerActionBtn();
    if (scroller && ta.offsetHeight !== prevTaH) {
      lastScrollerHeight = scroller.clientHeight;
      if (keepBottom) scrollToBottom(false);
    }
  };
  function updateComposerHint() {
    const ta = document.getElementById('inp');
    if (!ta) return;
    const queueNext = cur && (isSessionRunningState(curLive) || hasWaitingMessages());
    const editingNow = (typeof isEditingQueueActive === 'function' && isEditingQueueActive());
    if (editingNow) {
      ta.placeholder = (isMobile() || isCoarsePointer())
        ? '编辑排队消息…'
        : '编辑排队消息… (Enter 保存并放回队列，Esc 取消)';
    } else if (isMobile() || isCoarsePointer()) {
      ta.placeholder = queueNext ? '输入排队消息…' : '输入指令…';
    } else if (queueNext) {
      ta.placeholder = '输入排队消息… (Enter 加入队列，Shift+Enter 换行)';
    } else {
      ta.placeholder = '输入指令… (Enter 发送，Shift+Enter 换行)';
    }
  }
  function insertIntoComposer(snippet) {
    const ta = document.getElementById('inp');
    if (!ta) return;
    const v = ta.value || '';
    const sep = v && !v.endsWith(' ') && !v.endsWith('\n') ? ' ' : '';
    ta.value = v + sep + snippet;
    autoGrow(ta); saveDraft(); ta.focus();
  }

  window.onComposerKey = function (e) {
    if (e.isComposing || e.keyCode === 229 || completionKey(e)) return;
    if (e.key === 'Escape' && typeof isEditingQueueActive === 'function' && isEditingQueueActive()) {
      const sp = document.getElementById('slashPop');
      if (!sp || !sp.classList.contains('on')) {
        e.preventDefault();
        cancelEditQueuedTurn();
        return;
      }
    }
    if (e.key === 'Enter') {
      if (isMobile() || isCoarsePointer()) {
        if (e.ctrlKey || e.metaKey) { e.preventDefault(); send(); }
        return;
      }
      if (!e.shiftKey) { e.preventDefault(); send(); }
    }
  };

  function uploadTaskMetaText(task) {
    if (!task) return '';
    if (task.status === 'error') return task.error || '上传失败';
    if (task.status === 'queued') return '等待上传';
    if (task.status === 'checking') return '正在核对回执';
    if (task.status === 'importing') return '正在放入工作区';
    if (task.status === 'offline') return '等待网络恢复';
    if (task.status === 'retrying') return '正在重连…';
    const size = ` · ${fmtBytes(task.prepared?.blob?.size || task.size || 0)}`;
    if (task.status === 'preparing') return '准备中' + size;
    if (task.status === 'transferring') return '传输中…' + size;
    if (task.status === 'forwarding') return '同步至远端…' + size;
    if (task.status === 'saving') return '保存中…' + size;
    const pct = Math.max(0, Math.min(100, Math.round(Number(task.progress || 0))));
    return `上传中 ${pct}%${size}`;
  }

  function updateUploadChipDom(task) {
    if (!task || getSessionDraftKey() !== task.sessionKey) return;
    const box = document.getElementById('attPreview');
    if (!box) return;
    const chip = box.querySelector(`.att-item[data-upload-uid="${CSS.escape(task.uid)}"]`);
    if (!chip) {
      renderAttPreview();
      return;
    }
    const metaEl = chip.querySelector('.att-meta');
    if (metaEl) metaEl.textContent = uploadTaskMetaText(task);
    const fillEl = chip.querySelector('.att-progress-fill');
    if (fillEl) {
      const isInd = Boolean(task.indeterminate);
      fillEl.classList.toggle('is-indeterminate', isInd);
      const pct = task.status === 'preparing' ? 8 : Math.max(2, Math.min(100, Number(task.progress || 0)));
      fillEl.style.width = isInd ? '42%' : `${pct}%`;
    }
  }

  function renderAttPreview() {
    const box = document.getElementById('attPreview');
    if (!box) return;
    const curUploads = getSessionUploads(getSessionDraftKey());
    const hasItems = pendingContexts.length > 0 || pendingAtts.length > 0 || curUploads.length > 0;
    box.classList.toggle('on', hasItems);
    if (!hasItems) { box.innerHTML = ''; return; }
    const ctxHtml = pendingContexts.map((c, idx) => UI.contextChip({
      idx,
      kind: c.kind,
      title: c.title,
      meta: c.meta,
      preview: c.preview,
      onRemove: `removePendingContext(${idx})`,
    })).join('');
    const attHtml = pendingAtts.map((a, idx) => {
      const imgSrc = a.previewUrl || nodePath(a.url);
      const mediaHtml = a.is_image
        ? `<div class="att-thumb-wrap"><img src="${esc(imgSrc)}" alt="${esc(a.name)}" onclick="openLightbox(this.src,{name:this.alt})"></div>`
        : `<span style="display:inline-flex;align-items:center;padding:0 4px;color:var(--ink-secondary)">${ICON_CLIP}</span>`;
      return `<div class="att-item">` +
        mediaHtml +
        `<div class="att-info"><span class="att-name">${esc(a.name)}</span><span class="att-meta">${fmtBytes(a.size)}</span></div>` +
        `<button type="button" class="att-del" onclick="removePendingAtt(${idx})" title="移除" aria-label="移除">${ICON_CLOSE_SM}</button></div>`;
    }).join('');
    const icoRetry = (window.ABUI && UI.icon) ? UI.icon('refresh', { size: 14 }) : ICON_REFRESH;
    const upHtml = curUploads.map((t) => {
      const isErr = t.status === 'error';
      const pct = t.status === 'preparing' ? 8 : Math.max(2, Math.min(100, Number(t.progress || 0)));
      const thumbHtml = t.isImage && t.previewUrl
        ? `<div class="att-thumb-wrap"><img src="${esc(t.previewUrl)}" alt="${esc(t.name)}"></div>`
        : `<span style="display:inline-flex;align-items:center;padding:0 4px;color:var(--ink-secondary)">${ICON_CLIP}</span>`;
      const cancelLabel = isErr ? '移除' : '取消上传';
      const retryLabel = t.needFile ? '重新选择原文件' : t.workspace ? '确认放入工作区' : '重试上传';
      const actsHtml = t.status === 'importing' ? '' : isErr && !t.invalid && !t.legacy
        ? `<span class="att-act-group">` +
          `<button type="button" class="att-retry" onclick="retryPendingUpload('${esc(t.uid)}')" title="${retryLabel}" aria-label="${retryLabel}">${t.needFile ? UI.icon('folderOpen', { size: 16 }) : icoRetry}</button>` +
          `<button type="button" class="att-del" onclick="cancelPendingUpload('${esc(t.uid)}')" title="移除" aria-label="移除">${ICON_CLOSE_SM}</button>` +
          `</span>`
        : `<button type="button" class="att-del" onclick="cancelPendingUpload('${esc(t.uid)}')" title="${cancelLabel}" aria-label="${cancelLabel}">${ICON_CLOSE_SM}</button>`;
      const isInd = Boolean(t.indeterminate);
      const progBarHtml = isErr ? '' : `<div class="att-progress-track"><div class="att-progress-fill${isInd ? ' is-indeterminate' : ''}" style="width:${isInd ? 42 : pct}%"></div></div>`;
      return `<div class="att-item ${isErr ? 'is-error' : 'is-uploading'}" data-upload-uid="${esc(t.uid)}">` +
        thumbHtml +
        `<div class="att-info"><span class="att-name" title="${esc(t.name)}">${esc(t.name)}</span><span class="att-meta">${esc(uploadTaskMetaText(t))}</span></div>` +
        actsHtml +
        progBarHtml +
        `</div>`;
    }).join('');
    box.innerHTML = ctxHtml + attHtml + upHtml;
    function makePreview(el, inspect, remove) {
      el.tabIndex = 0;
      el.setAttribute('role', 'button');
      el.onclick = inspect;
      el.onkeydown = e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); inspect(); }
        else if (e.key === 'Delete' && remove) { e.preventDefault(); remove(); }
      };
    }
    box.querySelectorAll('.ctx-chip-body').forEach((el, idx) => {
      const ctx = pendingContexts[idx];
      makePreview(el, () => {
        if (ctx.kind === 'file' && ctx.path) return openLocalFileLink(ctx.path);
        const target = getSessionDraftKey();
        const modal = showUploadDialog(ctx.title || '引用', '<div class="qt-preview">' + esc(ctx.content || ctx.preview || '') + '</div>' +
          (ctx.source ? UI.button({id:'backToQuoted',label:'查看原文'}) : ''));
        if (ctx.source) modal.querySelector('#backToQuoted').onclick = () => {
          closeModal('uploadDialog');
          if (target === getSessionDraftKey()) readPage('jump',ctx.source);
        };
      }, () => window.removePendingContext(idx));
    });
    box.querySelectorAll('.att-info').forEach((el, idx) => {
      const item = pendingAtts[idx], task = curUploads[idx - pendingAtts.length];
      if (!item && !task) return;
      const device = nodeList.find(n => n.id === curNode)?.name || curNode;
      const transfer = !item ? '' : item.is_image && curTab === 'codex' ? '原生图片与文件路径' :
        item.is_image && curTab === 'agy' && item.size <= 15 * 1024 * 1024 ? '图片与文件路径' : '文件路径与内容说明';
      if (item) el.querySelector('.att-meta').textContent = fmtBytes(item.size) + ' · ' + transfer;
      makePreview(el, () => {
        const meta = item || task;
        const details = [device, fmtBytes(meta.size), item ? transfer : uploadTaskMetaText(task)];
        showUploadDialog(meta.name || '附件详情', '<div class="qt-preview">' + details.map(s => '<div>' + esc(s) + '</div>').join('') + '</div>');
      });
    });
  }
  window.removePendingContext = function (idx) { pendingContexts.splice(idx, 1); renderAttPreview(); saveDraft(); syncComposerActionBtn(); };
  window.removePendingAtt = function (idx) {
    const removed = pendingAtts.splice(idx, 1)[0];
    if (removed && removed.previewUrl && String(removed.previewUrl).startsWith('blob:')) {
      try { URL.revokeObjectURL(removed.previewUrl); } catch (e) {}
    }
    renderAttPreview(); saveDraft(); syncComposerActionBtn();
  };

  async function compressImageIfNeeded(file) {
    const original = { blob: file, name: file.name || 'file', mime: file.type || 'application/octet-stream' };
    if (!file.type?.startsWith('image/') || file.type === 'image/gif' || file.size <= 400 * 1024) return original;
    let url;
    try {
      url = URL.createObjectURL(file);
      const img = await new Promise((res, rej) => { const im = new Image(); im.onload = () => res(im); im.onerror = rej; im.src = url; });
      let w = img.naturalWidth || img.width, h = img.naturalHeight || img.height;
      const maxEdge = 1600;
      if (w > maxEdge || h > maxEdge) { const r = maxEdge / Math.max(w, h); w = Math.round(w * r); h = Math.round(h * r); }
      const cvs = document.createElement('canvas'); cvs.width = w; cvs.height = h;
      cvs.getContext('2d').drawImage(img, 0, 0, w, h);
      const blob = await new Promise((res) => cvs.toBlob(res, 'image/jpeg', 0.82));
      if (blob && blob.size < file.size) return { blob, name: (file.name || 'photo').replace(/\.[^.]+$/, '') + '.jpg', mime: 'image/jpeg' };
    } catch (e) {
      // Keep the original when this browser cannot decode or re-encode the image.
    } finally {
      if (url) URL.revokeObjectURL(url);
    }
    return original;
  }

  function removeUploadTaskFromMap(task) {
    if (!task) return;
    const arr = activeUploadsBySession.get(task.sessionKey);
    if (!arr) return;
    const next = arr.filter((x) => x !== task && x.uid !== task.uid);
    if (next.length) activeUploadsBySession.set(task.sessionKey, next);
    else activeUploadsBySession.delete(task.sessionKey);
    for (const other of next) uploader.save(other);
    window.BridgeInbox?.syncUploads?.();
  }

  function deliverUploadedAttToSession(task, meta) {
    if (!task || !meta) return;
    const cleanMeta = Object.assign({}, meta);
    // A later file can finish first on desktop or after a manual retry.
    function insert(atts) {
      if (atts.some(a => a?.id === meta.id)) return;
      const next = atts.findIndex(a => task.order.get(a?.id) > task.sequence);
      atts.splice(next < 0 ? atts.length : next, 0, cleanMeta);
    }
    const sameActive = Boolean(
      getSessionDraftKey() === task.sessionKey ||
      (curNode === task.nodeId && curTab === task.tab && cur === task.cid)
    );
    if (sameActive) {
      if (task.previewUrl) cleanMeta.previewUrl = task.previewUrl;
      insert(pendingAtts);
      renderAttPreview();
      saveDraft();
      syncComposerActionBtn();
      return;
    }
    if (task.previewUrl && String(task.previewUrl).startsWith('blob:')) {
      try { URL.revokeObjectURL(task.previewUrl); } catch (e) {}
      task.previewUrl = '';
    }
    const key = draftStorageKey(task.nodeId, task.tab, task.cid);
    try {
      const prev = JSON.parse(localStorage.getItem(key) || 'null') || {};
      const atts = Array.isArray(prev.atts) ? prev.atts : [];
      insert(atts);
      localStorage.setItem(key, JSON.stringify({
        text: prev.text || '',
        atts: sanitizeAttsForDraft(atts),
        ctxs: Array.isArray(prev.ctxs) ? prev.ctxs : [],
      }));
    } catch (e) {}
  }

  const uploader = window.BridgeUploads?.create({
    path: nodeApiPath,
    conservative: () => isMobile() || isCoarsePointer() || isWeakNetwork(),
    prepare: compressImageIfNeeded,
    change: updateUploadChipDom,
    notify: toast,
    async complete(task, meta) {
      if (task.workspace) {
        if (!task.authorized) throw new Error('请确认放入工作区');
        task.authorized = false;
        task.status = 'importing';
        if (task.sessionKey === getSessionDraftKey()) renderAttPreview();
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 45000);
        let res;
        try {
          res = await api('/api/fs/import-attachment', {
            nodeId: task.nodeId, method: 'POST', signal: controller.signal,
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ agent: task.tab, id: task.cid, ws: task.workspace,
              attachmentId: meta.id, name: task.name, confirmed: true, copy: !!task.asCopy }),
          });
        } catch (_) { throw new Error('请核对工作区后重试'); }
        finally { clearTimeout(timer); }
        if (!res?.ok) {
          task.conflict = !!res?.conflict;
          throw new Error(task.conflict ? '同名文件，请另存' : res?.error || '工作区导入失败');
        }
        removeUploadTaskFromMap(task);
        if (task.sessionKey === getSessionDraftKey()) {
          renderAttPreview();
          syncComposerActionBtn();
          if (wsDrawerOpen && wsTab === 'files') refreshWsDrawer();
        }
        toast('已放入工作区 · ' + res.path);
        return;
      }
      task.order.set(meta.id, task.sequence);
      removeUploadTaskFromMap(task);
      deliverUploadedAttToSession(task, meta);
      if (getSessionDraftKey() !== task.sessionKey) toast('附件已保存到原会话草稿');
    },
    fail(task, message) {
      task.status = 'error';
      task.indeterminate = false;
      task.error = message;
      window.BridgeInbox?.syncUploads?.();
      if (getSessionDraftKey() === task.sessionKey) {
        renderAttPreview();
        syncComposerActionBtn();
        document.querySelector('#attPreview .att-item.is-error')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
        toast(message);
      }
    },
  });

  function restoreSessionUploads(cid) {
    if (!uploader || !cid || cur !== cid || isEditingQueueActive()) return;
    const key = getSessionDraftKey();
    const active = getSessionUploads(key);
    const order = active[0]?.order || new Map();
    for (const row of uploader.restore(curNode, curTab, cid)) {
      if (active.some(t => t.serverUid === row.serverUid)) continue;
      for (const [id, pos] of row.order) order.set(id, pos);
      uploadSeq = Math.max(uploadSeq, row.sequence, ...order.values());
      const task = { ...row, sessionKey: key, order, uid: 'up_' + (++uploadSeq), progress: 0 };
      active.push(task);
      activeUploadsBySession.set(key, active);
      uploader.enqueue(task);
    }
  }

  if (window.BridgeUploads) window.BridgeUploads.failures = () => {
    const result = new Map();
    for (const row of BridgeUploads.records()) {
      if (row.error) result.set(row.serverUid, { ...row, error: '待恢复' });
    }
    for (const tasks of activeUploadsBySession.values()) {
      for (const task of tasks) {
        if (task.status === 'error') result.set(task.serverUid || task.uid, task);
        else result.delete(task.serverUid);
      }
    }
    return Array.from(result.values(), ({ nodeId, tab, cid, name, error }) => ({ nodeId, tab, cid, name, error }));
  };

  function findUploadTask(uid) {
    for (const arr of activeUploadsBySession.values()) {
      const hit = arr.find((x) => x && x.uid === uid);
      if (hit) return hit;
    }
    return null;
  }

  window.cancelPendingUpload = function (uid) {
    const task = findUploadTask(uid);
    if (!task || task.status === 'importing') return;
    uploader.cancel(task);
    removeUploadTaskFromMap(task);
    if (task.previewUrl && String(task.previewUrl).startsWith('blob:')) {
      try { URL.revokeObjectURL(task.previewUrl); } catch (e) {}
    }
    if (getSessionDraftKey() === task.sessionKey) {
      renderAttPreview();
      syncComposerActionBtn();
    }
  };

  window.retryPendingUpload = function (uid) {
    const task = findUploadTask(uid);
    if (!task || task.invalid || task.legacy || task.status !== 'error') return;
    const retry = () => {
      if (task.cancelled || task.sessionKey !== getSessionDraftKey() || task.status !== 'error') return;
      task.error = '';
      uploader.enqueue(task);
      window.BridgeInbox?.syncUploads?.();
      renderAttPreview();
      syncComposerActionBtn();
    };
    const proceed = () => {
      task.authorized = true;
      if (task.conflict) task.asCopy = true;
      if (task.needFile) {
        pickSingleFile(files => {
          task.file = files[0];
          retry();
        });
      } else retry();
    };
    if (task.workspace) confirmWorkspace([task], task.workspace, proceed, task.conflict);
    else proceed();
  };

  async function uploadFiles(fileList, workspace = '') {
    if (!uploader) { toast('附件组件未加载，请刷新后重试'); return; }
    const files = Array.from(fileList || []);
    if (!files.length) return;
    if (!cur) { toast('请先选择或新建一个会话'); return; }
    const nodeSnap = curNode;
    const tabSnap = curTab;
    const cidSnap = cur;
    const sessKey = getSessionDraftKey(nodeSnap, tabSnap, cidSnap);
    const order = getSessionUploads(sessKey)[0]?.order || new Map();
    const created = [];
    for (const f of files) {
      const invalid = !f.size ? '文件为空，请重新选择' : f.size > 25 * 1024 * 1024 ? '文件超过 25 MiB，请移除后换个文件' : '';
      const isImg = Boolean(f.type && f.type.startsWith('image/'));
      let blobUrl = '';
      if (isImg && !invalid && !workspace) {
        try { blobUrl = URL.createObjectURL(f); } catch (e) {}
      }
      const sequence = ++uploadSeq;
      const task = {
        uid: 'up_' + sequence,
        sequence,
        order,
        persist: !isEditingQueueActive(),
        workspace,
        authorized: Boolean(workspace),
        file: f,
        name: f.name || 'file',
        size: Number(f.size || 0),
        isImage: isImg,
        previewUrl: blobUrl,
        status: invalid ? 'error' : 'queued',
        progress: 0,
        invalid: Boolean(invalid),
        error: invalid,
        cancelled: false,
        nodeId: nodeSnap,
        tab: tabSnap,
        cid: cidSnap,
        sessionKey: sessKey,
      };
      if (!activeUploadsBySession.has(sessKey)) activeUploadsBySession.set(sessKey, []);
      activeUploadsBySession.get(sessKey).push(task);
      created.push(task);
    }
    if (!created.length) return;
    renderAttPreview();
    syncComposerActionBtn();
    for (const task of created) {
      if (!task.invalid) uploader.enqueue(task);
    }
  }

  function pickSingleFile(accept, multiple = false) {
    const key = getSessionDraftKey();
    const picker = document.createElement('input');
    picker.type = 'file';
    picker.multiple = multiple;
    picker.onchange = () => {
      if (!picker.files?.length) return;
      if (getSessionDraftKey() !== key) { toast('会话已切换，请重新选择文件'); return; }
      accept(Array.from(picker.files));
    };
    picker.click();
  }

  function showUploadDialog(title, body) {
    let modal = document.getElementById('uploadDialog');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'uploadDialog';
      modal.className = 'ab-modal';
      modal.addEventListener('click', e => { if (e.target === modal) closeModal(modal.id); });
      document.body.appendChild(modal);
    }
    modal.innerHTML = '<div class="ab-dialog" role="dialog" aria-modal="true" aria-labelledby="uploadTitle">' +
      '<div class="ab-dialog-head"><span id="uploadTitle">' + esc(title) + '</span>' +
      UI.iconButton({ icon: 'close', title: '关闭', onclick: "closeModal('uploadDialog')" }) +
      '</div><div class="ab-dialog-body">' + body + '</div></div>';
    openModal(modal.id);
    return modal;
  }

  function confirmWorkspace(files, workspace, proceed, conflict = false) {
    if (!cur || !workspace || workspace !== curWsPath) { toast('请先打开有工作区的会话'); return; }
    if (isEditingQueueActive()) { toast('请先结束排队消息编辑'); return; }
    const key = getSessionDraftKey();
    const node = nodeList.find(n => n.id === curNode)?.name || (curNode === 'local' ? '本机' : curNode);
    const title = conflict ? '另存同名文件' : '放入工作区';
    const modal = showUploadDialog(title,
      '<div class="upload-destination">' + esc(node) + ' · ' + esc(workspace) + '/BridgeImports</div>' +
      '<ul class="upload-selection">' + files.map(f => '<li>' + esc(f.name) + ' · ' + fmtBytes(f.size) + '</li>').join('') + '</ul>' +
      '<p>' + (conflict ? '保留已有文件，新文件名会附加编号。' : '按原文件保存，不覆盖同名文件，不会自动发送。') + '</p>' +
      '<div class="upload-dialog-actions">' +
      UI.button({ label: '取消', onclick: "closeModal('uploadDialog')" }) +
      UI.button({ id: 'uploadConfirm', label: conflict ? '另存副本' : '确认放入', variant: 'primary' }) + '</div>');
    const confirm = modal.querySelector('#uploadConfirm');
    confirm.onclick = () => {
      confirm.disabled = true;
      closeModal(modal.id);
      if (key === getSessionDraftKey() && workspace === curWsPath && !isEditingQueueActive()) proceed();
      else toast('目标已变化，请重新选择');
    };
    // Release any selected Files on dismiss. Forward navigation must not replay the write.
    const observer = new MutationObserver(() => {
      if (!modal.classList.contains('on') || !confirm.isConnected) {
        observer.disconnect();
        confirm.onclick = null;
        if (confirm.isConnected) {
          confirm.disabled = true;
          confirm.textContent = '请重新选择';
        }
      }
    });
    observer.observe(modal, { attributes: true, attributeFilter: ['class'], childList: true });
  }

  function showUploadOptions() {
    closePopMenus();
    const modal = showUploadDialog('附件恢复',
      UI.switchRow({ id: 'retainUploads', title: '在此浏览器暂存未完成文件', checked: BridgeUploads.remember(),
        desc: '开启后，刷新页面可自动续传新选择的附件。最多暂存 50 MB，最长 24 小时。完成、取消或关闭开关时清除文件。' }) +
      '<p>默认只记住上传记录，刷新后先核对服务器回执。没有暂存时，未传完的附件需重新选择。排队编辑中的附件不暂存。</p>');
    modal.querySelector('#retainUploads').onchange = e => {
      const enabled = e.target.checked;
      e.target.checked = BridgeUploads.setRemember(enabled);
      if (enabled !== e.target.checked) toast('浏览器不支持保存此设置');
    };
  }

  function onFileTarget(action, files = []) {
    closePopMenus();
    if (!cur || webMode) return;
    if (action === 'attach') { uploadFiles(files); return; }
    if (!curWsPath) { toast('该会话未绑定工作区'); return; }
    if (action === 'ref') {
      wsFileFilter = files.length === 1 ? files[0].name : '';
      switchWsTab('files');
      toggleWsDrawer(true);
      toast('点文件旁的引用按钮，不会上传本地文件');
    } else if (action === 'workspace') {
      const ws = curWsPath;
      const accept = picked => confirmWorkspace(picked, ws, () => uploadFiles(picked, ws));
      if (files.length) accept(files);
      else pickSingleFile(accept, true);
    }
  }

  window.toggleAttMenu = function (ev) {
    if (ev && ev.stopPropagation) ev.stopPropagation();
    const m = document.getElementById('attMenu');
    const btn = document.getElementById('attBtn');
    const willOpen = m && !m.classList.contains('on');
    if (willOpen && Date.now() - lastSessionEnterTs < 320) return;
    closePopMenus();
    if (willOpen && m) {
      if (!m.querySelector('#workspaceImport')) {
        m.children[2].insertAdjacentHTML('afterend',
          UI.menuItem({ id: 'workspaceImport', icon: 'folder', label: '放入工作区' }) +
          UI.menuItem({ id: 'workspaceRef', icon: 'at', label: '引用已有文件' }));
        m.insertAdjacentHTML('beforeend', UI.menuItem({id:'flowDelegate',icon:'split',label:'交给其他 Agent'}));
        m.insertAdjacentHTML('beforeend', UI.menuItem({ id: 'uploadOptions', icon: 'refresh', label: '附件恢复' }));
        bindMenuKeys(m);
        m.querySelector('#flowDelegate').onclick = () => { closePopMenus(); BridgeFlow.delegate(); };
        m.querySelector('#workspaceImport').onclick = () => onFileTarget('workspace');
        m.querySelector('#workspaceRef').onclick = () => onFileTarget('ref');
        m.querySelector('#uploadOptions').onclick = showUploadOptions;
      }
      m.querySelector('[onclick*="setGoalFromComposer"]').hidden = !apiBase().goal;
      m.querySelector('[onclick*="cam"]').hidden = !isCoarsePointer();
      m.classList.add('on');
      if (btn) btn.classList.add('open');
    }
  };
  window.closePopMenus = function () {
    ['nodePop', 'sideMorePop', 'attMenu', 'modePop', 'slashPop', 'modelPop', 'chatMorePop'].forEach((id) => {
      document.getElementById(id)?.classList.remove('on');
    });
    ['nodeSel', 'sideMoreBtn', 'attBtn', 'compModeBtn', 'hdrModelBtn', 'moreBtn'].forEach((id) => {
      document.getElementById(id)?.classList.remove('open');
    });
    if (window.BridgeMounts && BridgeMounts.closeMenus) BridgeMounts.closeMenus();
  };
  window.pickAttachment = function (kind) {
    closePopMenus();
    const el = document.getElementById({ img: 'fileInpImg', cam: 'fileInpCam', any: 'fileInpAny' }[kind]);
    if (el) { el.dataset.target = getSessionDraftKey(); el.value = ''; el.click(); }
  };

  // Outbox via IndexedDB
  let outboxCache = [];
  let flushingQ = false;
  async function syncOutboxUI() {
    if (window.BridgeIDB) outboxCache = await BridgeIDB.getOutbox();
    window.BridgeInbox?.invalidate();
    syncComposerActionBtn();
    const bar = document.getElementById('queueBar');
    const cnt = document.getElementById('queueCnt');
    if (bar && cnt) {
      bar.classList.toggle('on', outboxCache.length > 0);
      cnt.textContent = String(outboxCache.length);
    }
  }

  // Record the exact target before dispatch. On reconnect we only read receipts.
  // Replaying POST on transport errors can start a second turn on legacy nodes.
  const deliveryBusy = new Map();
  const receiptStates = new Map();
  const nextReceiptCheck = new Map();
  function deliveryOffline(node) {
    return navigator.onLine === false || window.BridgeRemote?.isOffline(node);
  }
  function newMessageId() {
    return window.crypto?.randomUUID?.() || Date.now().toString(36) + Math.random().toString(36).slice(2);
  }
  function samePending(p, id = cur, node = curNode, tab = curTab) {
    return p && p.cid === id && p.node === node && p.tab === tab;
  }
  function normalizeOutbox(row) {
    if (row.body && row.node && Object.hasOwn(AGENTS, row.tab)) return row;
    // Legacy outbox rows only stored a relative URL. Don't trust it as a fetch target.
    const m = /^\/api\/(?:n\/([^/]+)\/)?(?:(codex|workbuddy)\/)?send$/.exec(row.url || '');
    if (!m) return { ...row, legacy: true };
    try {
      return { ...row, node: decodeURIComponent(m[1] || 'local'), tab: m[2] || 'agy', legacy: true };
    } catch (_) { return { ...row, legacy: true }; }
  }
  function outboxPending(row) {
    return { mid: row.mid, node: row.node, tab: row.tab, cid: row.cid, text: row.text,
      rawText: row.body?.rawText ?? row.text, attachments: row.atts || [], ts: row.ts, submittedAt: row.ts,
      done: false, queued: true };
  }
  async function forgetDelivery(it) {
    receiptStates.delete(it.mid);
    nextReceiptCheck.delete(it.mid);
    await window.BridgeIDB?.changeOutbox?.(it.mid, null);
    await syncOutboxUI();
  }
  async function checkReceipt(it) {
    if (deliveryOffline(it.node) || !it.tab || !it.node || !it.cid) return null;
    const ctl = new AbortController();
    const timer = setTimeout(() => ctl.abort(), 8000);
    try {
      const q = new URLSearchParams({ mid: it.mid, agent: it.tab, id: it.cid });
      const r = await api('/api/send-status?' + q, { nodeId: it.node, cache: 'no-store', signal: ctl.signal });
      if (r?.ok && r.mid === it.mid && r.agent === it.tab && r.id === it.cid) return r;
    } catch (_) { /* Older nodes cannot prove non-delivery. */ }
    finally { clearTimeout(timer); }
    return null;
  }
  function promoteDelivery(it, nextId) {
    const { node, tab, cid } = it;
    recordDelivery(node, tab, cid);
    if (!nextId || nextId === cid) return;
    recordDelivery(node, tab, nextId);
    const oldKey = draftStorageKey(node, tab, cid);
    const newKey = draftStorageKey(node, tab, nextId);
    if (inMemoryDrafts.has(oldKey)) {
      inMemoryDrafts.set(newKey, inMemoryDrafts.get(oldKey));
      inMemoryDrafts.delete(oldKey);
    }
    try {
      const oldHistory = historyKey(node, tab, cid);
      const stored = localStorage.getItem(oldHistory);
      if (stored) {
        localStorage.setItem(historyKey(node, tab, nextId), stored);
        localStorage.removeItem(oldHistory);
      }
      const draft = localStorage.getItem(oldKey);
      if (draft && !localStorage.getItem(newKey)) {
        localStorage.setItem(newKey, draft);
        localStorage.removeItem(oldKey);
      }
    } catch (_) {}
    window.BridgeFlow?.transfer(node,tab,cid,nextId);
    const src = getSessionDraftKey(node, tab, cid);
    const dst = getSessionDraftKey(node, tab, nextId);
    const moved = activeUploadsBySession.get(src) || [];
    activeUploadsBySession.delete(src);
    moved.forEach((task) => {
      task.cid = nextId;
      task.sessionKey = dst;
      uploader?.save(task);
    });
    if (moved.length) activeUploadsBySession.set(dst, (activeUploadsBySession.get(dst) || []).concat(moved));
    if (currentQueueSession(node, tab, cid)) {
      cur = nextId;
      replaceNavState(buildHash(tab, nextId, node), !!history.state?.fromList);
    }
    if (splitTarget?.node === node && splitTarget.tab === tab && splitTarget.id === cid) {
      splitTarget = { ...splitTarget, id: nextId };
    }
    if (curNode === node) loadList({ tab, expandActive: true, silent: true, force: true });
  }
  // Main and split submit the same immutable envelope. Keep the original ID
  // until the target positively acknowledges or explicitly rejects this send.
  async function submitMessage(it) {
    deliveryBusy.set(it.mid, it);
    try {
      if (!await window.BridgeIDB?.changeOutbox(it.mid, it)) {
        return { ok: false, error: '无法在此设备保存消息回执，请检查浏览器存储空间' };
      }
      const ctl = new AbortController();
      const timer = setTimeout(() => ctl.abort(), 45000);
      let reply;
      const startedAt = performance.now();
      try {
        if (deliveryOffline(it.node)) {
          reply = { ok: false, error: '设备已离线，消息未发出' };
        } else {
          const r = await fetch(nodeApiPath(it.node, AGENTS[it.tab].send), {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            signal: ctl.signal, body: JSON.stringify(it.body),
          });
          if (r.status < 500 && r.status !== 408) reply = await r.json();
          if (reply?.ok && !reply.replayed && !reply.deliveryUnknown && currentQueueSession(it.node, it.tab, it.cid)) {
            window.BridgeRemote?.ack(it.node, performance.now() - startedAt);
            window.BridgeFlow?.accepted(startedAt,reply);
          }
        }
      } catch (_) { /* Query the original target instead of posting twice. */ }
      finally { clearTimeout(timer); }
      if (!reply || ['pending', 'unknown'].includes(reply.receiptState)) {
        const receipt = await checkReceipt(it);
        if (receipt?.status === 'accepted') {
          reply = { ...receipt.result, ok: true, replayed: true };
        } else if (receipt?.status === 'rejected') {
          reply = { ok: false, error: '目标设备拒绝了这条消息' };
        } else {
          receiptStates.set(it.mid, receipt?.status || 'unknown');
          await syncOutboxUI();
          return { ok: false, uncertain: true, error: reply?.error };
        }
      }
      return reply;
    } finally {
      deliveryBusy.delete(it.mid);
    }
  }

  function refreshDelivery(it, nextId) {
    if (currentQueueSession(it.node, it.tab, nextId)) {
      renderMsgs();
      loadConv(nextId, { silent: true, forceRefresh: true });
    }
    if (splitTarget?.node === it.node && splitTarget.tab === it.tab && splitTarget.id === nextId) refreshSplitPane();
  }
  async function settleReceipt(it, result) {
    const target = result.id || it.cid;
    promoteDelivery(it, target);
    const p = pendingMsgs.find((p) => p.mid === it.mid);
    if (p && queueDeliveryNotice(result, it.tab)) pendingMsgs = pendingMsgs.filter((row) => row !== p);
    else if (p) Object.assign(p, { cid: target, queued: false, done: true, ts: Date.now() });
    await forgetDelivery(it);
    refreshDelivery(it, target);
  }
  window.flushSendQueue = async function (manual = false) {
    if (flushingQ || !window.BridgeIDB || navigator.onLine === false || (!manual && document.hidden)) return;
    flushingQ = true;
    try {
      for (const it of (await BridgeIDB.getOutbox()).map(normalizeOutbox)) {
        if (deliveryBusy.has(it.mid) || deliveryOffline(it.node)) continue;
        if (!manual && (nextReceiptCheck.get(it.mid) || 0) > Date.now()) continue;
        nextReceiptCheck.set(it.mid, Date.now() + 30000);
        const r = await checkReceipt(it);
        if (r?.status === 'accepted') {
          await settleReceipt(it, r.result || {});
        } else {
          receiptStates.set(it.mid, r?.status || 'unknown');
        }
      }
    } finally {
      flushingQ = false;
      await syncOutboxUI();
    }
  };

  function receiptRetryAllowed(it, status) {
    return status === 'missing' && !it.legacy && Date.now() - it.ts < 86400000 &&
      it.body?.id === it.cid && it.body?.mid === it.mid;
  }
  async function retryDelivery(it) {
    if (deliveryBusy.has(it.mid)) return;
    if (deliveryOffline(it.node)) return toast('目标设备离线，已保留原消息');
    const receipt = await checkReceipt(it);
    if (receipt?.status === 'accepted') return settleReceipt(it, receipt.result || {});
    if (deliveryBusy.has(it.mid) || !receiptRetryAllowed(it, receipt?.status)) {
      toast('回执无法确认，请检查原会话');
      return;
    }
    const reply = await submitMessage(it);
    if (reply.ok) {
      await settleReceipt(it, reply);
      toast(queueDeliveryNotice(reply, it.tab) || '原消息已送达');
    } else {
      toast(reply.error || '消息回执仍待核对');
    }
  }
  window.openQueueModal = async function () {
    await syncOutboxUI();
    const body = document.getElementById('queueBody');
    if (!body) return;
    const q = outboxCache.map(normalizeOutbox);
    const labels = { missing: '未查到回执', pending: '处理中', rejected: '已拒绝' };
    body.innerHTML = !q.length
      ? UI.emptyState({ title: '没有待核对的消息' })
      : '<div style="font-size:var(--text-md);color:var(--ink-secondary)">网络恢复时只核对回执。移除本地记录不会撤回已发消息。</div>' +
        UI.iconButton({ icon: 'refresh', title: '核对回执', onclick: 'flushSendQueue(true).then(openQueueModal)' }) +
        UI.listStack(q.map((it, idx) => {
          const state = receiptStates.get(it.mid);
          const device = nodeList.find((n) => n.id === it.node)?.name || (it.node === 'local' ? '本机' : it.node);
          const target = [device, AGENTS[it.tab]?.name].filter(Boolean).join(' · ');
          const actions = receiptRetryAllowed(it, state) ? UI.iconButton({ icon: 'sendUp', title: '用原消息编号重试', attrs: 'data-retry' }) : '';
          return '<div class="queue-row" data-idx="' + idx + '"><div style="min-width:0;flex:1;overflow-wrap:anywhere">' +
            esc(it.body?.rawText ?? it.text ?? '') + (!it.body?.rawText && it.atts?.length ? '（有附件）' : '') + '<div style="font-size:var(--text-md);color:var(--ink-muted)">' +
            esc(target) + ' · ' + (labels[state] || '待核对') + '</div></div>' + actions +
            UI.iconButton({ icon: 'copy', title: '复制消息', attrs: 'data-copy' }) +
            UI.iconButton({ icon: 'close', title: '移除本地记录', attrs: 'data-remove' }) + '</div>';
        }).join(''));
    body.querySelectorAll('.queue-row').forEach((el) => {
      const it = q[Number(el.dataset.idx)];
      el.onclick = async (e) => {
        if (e.target.closest('[data-copy]')) return copyPlainText(it.body?.rawText || it.text || '', '已复制');
        if (deliveryBusy.has(it.mid)) return;
        if (e.target.closest('[data-remove]')) {
          if (!confirm('移除这条本地记录？已被接收的操作仍可能继续。')) return;
          await forgetDelivery(it);
          pendingMsgs = pendingMsgs.filter((p) => p.mid !== it.mid);
          renderMsgs();
        } else if (e.target.closest('[data-retry]')) {
          await retryDelivery(it);
        } else return;
        if (document.getElementById('queueModal').classList.contains('on')) openQueueModal();
      };
    });
    openModal('queueModal');
  };

  function preservePendingQueue(rows) {
    const next = Array.isArray(rows) ? rows : [];
    const optimistic = curQueuedMsgs.filter((it) => it._optimistic && deliveryBusy.has(it.mid) &&
      !next.some((entry) => entry.mid === it.mid));
    return optimistic.length ? next.concat(optimistic) : next;
  }

  function isNativeQueueItem(it) {
    return Boolean(it && it.source === 'codex-native');
  }

  function hasWaitingMessages() {
    return curQueuePaused || curQueuedMsgs.length > 0;
  }

  function uncertainDuplicate(target, text, attIds) {
    for (const it of deliveryBusy.values()) {
      if (samePending(it, target.id, target.node, target.tab) && it.text === text &&
          JSON.stringify(it.body?.attachments || []) === JSON.stringify(attIds)) return true;
    }
    return pendingMsgs.some((p) => samePending(p, target.id, target.node, target.tab) && !p.done &&
      (p.text || '') === (text || '（已发送附件）') &&
      JSON.stringify((p.attachments || []).map((a) => a.id)) === JSON.stringify(attIds));
  }

  function pendingCodexDuplicate(text, attachmentIds) {
    if (curTab !== 'codex') return false;
    const matches = (item) => {
      if (String(item.text || '').trim() !== text) return false;
      const atts = item.attMetas?.length ? item.attMetas : (item.attachments || []);
      return (item.attCount || atts.length) === attachmentIds.length &&
        atts.every((a, i) => (a.id || a) === attachmentIds[i]);
    };
    return curPendingUserMessages.some((m) => m.deliveryUnknown && matches(m)) ||
      curQueuedMsgs.some((item) => item.mid && item.canStart === false && matches(item));
  }

  function isQueueItemReadonly(it) {
    return Boolean(it && (isNativeQueueItem(it) ? it.readonly !== false : it.readonly));
  }

  function isBridgeQueueItem(it) {
    return Boolean(it && !isNativeQueueItem(it) && !isQueueItemReadonly(it));
  }

  function expectedQueueVersion(items = curQueuedMsgs) {
    return items.find((it) => isBridgeQueueItem(it) && it.queueVersion)?.queueVersion;
  }

  function confirmStopAndSend() {
    return window.confirm('停止 ' + (AGENTS[curTab]?.name || curTab) + ' 当前回合并发送这条消息？当前工作会中断，停止未确认时保留消息。');
  }

  function canSendQueuedItem(it, running = isSessionRunningState(curLive)) {
    if (isQueueItemReadonly(it) || it.deliveryUnknown || it.dispatching || pendingStops.has(getSessionDraftKey())) return false;
    const caps = executionState();
    if (!caps.canSend) return false;
    if (!running) return it.canStart !== false;
    return (caps.canSteer && it.canSteer !== false) || (caps.canStopAndSend && it.canStopAndSend !== false && isBridgeQueueItem(it));
  }

  function currentQueueSession(node, tab, sid) {
    return curNode === node && curTab === tab && cur === sid;
  }

  function refreshQueueSession(node, tab, sid) {
    if (currentQueueSession(node, tab, sid)) loadConv(sid, { silent: true, forceRefresh: true });
  }

  function postQueueItemAction(nodeId, agent, id, action, it, fields = {}) {
    return api('/api/queue', {
      nodeId,
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        agent, id, action, itemId: it.id,
        ...(isNativeQueueItem(it) ? { expectedUpdatedAt: it.updatedAt } : {}),
        ...(action === 'steer' ? { expectedExecution: executionState().revision } : {}),
        ...fields,
      }),
    });
  }

  function editingNativeQueueItemChanged() {
    if (!isEditingQueueActive()) return false;
    const current = curQueuedMsgs.find(it => it.id === editingQueueId);
    return editLease?.state==='conflict' || !current || current.updatedAt !== (editingNativeQueueItem ? editingNativeQueueItem.updatedAt : editingBridgeVersion);
  }

  function queueFailureMessage(result, fallback) {
    if (result?.code === 'QUEUE_VERSION_CONFLICT') return '排队消息已在其他设备更新，请核对最新内容';
    if (result?.code === 'QUEUE_OPERATION_UNKNOWN') return '结果待确认，正在同步队列';
    if (result?.alreadyGone || result?.code === 'QUEUE_ITEM_GONE') return '该条目已离开队列';
    return result?.error || fallback;
  }

  function hasMutableQueuedMsgs() {
    return Array.isArray(curQueuedMsgs) && curQueuedMsgs.some(isBridgeQueueItem);
  }

  function queueItemMetaPillsHtml(it, mixedQueue) {
    if (!it) return '';
    const pills = [];
    if (mixedQueue) {
      pills.push(`<span class="qt-meta-pill">${isNativeQueueItem(it) ? 'Codex 已接收' : '等待投递'}</span>`);
    }
    const ctxs = Array.isArray(it.contexts) ? it.contexts : [];
    const icoAt = UI.icon('at', { size: 10 });
    const icoClip = UI.icon('clip', { size: 10 });
    ctxs.forEach((c) => {
      if (!c) return;
      if (c.kind === 'file' && c.path) {
        const lbl = c.title || String(c.path).split(/[\\/]/).pop() || c.path;
        pills.push(`<span class="qt-meta-pill" title="${esc(c.path)}">${icoAt}<span>${esc(lbl)}</span></span>`);
      } else {
        const lbl = c.title || (c.kind === 'plan' ? '修改计划' : (c.kind === 'code' ? '代码片段' : '引用上下文'));
        pills.push(`<span class="qt-meta-pill" title="${esc(c.meta || c.preview || lbl)}">${icoClip}<span>${esc(lbl)}</span></span>`);
      }
    });
    const attCnt = Number(it.attCount || (Array.isArray(it.attMetas) ? it.attMetas.length : (Array.isArray(it.attachments) ? it.attachments.length : 0))) || 0;
    if (attCnt > 0) {
      const names = (it.attMetas || []).map(a => a.name).filter(Boolean);
      const note = names.length ? names.join('、') : `附件 × ${attCnt}`;
      pills.push(`<span class="qt-meta-pill" title="${esc(note)}">${icoClip}<span>${esc(note)}</span></span>`);
    }
    return pills.length ? `<div class="qt-meta-pills">${pills.join('')}</div>` : '';
  }

  function renderComposerEditBar() {
    const bar = document.getElementById('composerEditBar');
    if (!bar) return;
    if (!isEditingQueueActive()) {
      bar.classList.remove('on');
      if (bar.innerHTML) bar.innerHTML = '';
      return;
    }
    const idx = curQueuedMsgs.findIndex((x) => String(x && x.id) === String(editingQueueId));
    const label = editLease?.state==='pending'?'正在核对编辑权限':editingNativeQueueItemChanged()
      ? '排队消息已变更，当前修改保留在输入框'
      : idx >= 0 ? `正在编辑第 ${idx + 1} 条` : '正在编辑排队消息';
    const commitBusy = busyQueueIds.has(editingQueueId);
    if (bar.classList.contains('on') && bar.dataset.rendered === label + commitBusy) return;
    bar.dataset.rendered = label + commitBusy;
    bar.innerHTML =
      `<div class="comp-edit-bar-left">${ICON_EDIT_SM}<span>${esc(label)}</span></div>` +
      `<button type="button" class="comp-edit-cancel" onclick="cancelEditQueuedTurn()" title="放弃修改并恢复原队列状态 (Esc)"${commitBusy ? ' disabled' : ''}>取消编辑</button>`;
    bar.classList.add('on');
  }

  function releaseEditingQueueBeforeLeave() {
    if (!editingQueueId) return;
    for (const task of getSessionUploads(editingQueueSessionKey)) window.cancelPendingUpload(task.uid);
    const qid = editingQueueId;
    const prevDraft = editingQueuePrevDraft;
    const wasNative = Boolean(editingNativeQueueItem);
    const lease = editLease;
    editLease=null;
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    editingNativeQueueItem = null;
    editingQueueId = '';
    editingQueueSessionKey = '';
    editingQueuePrevDraft = null;
    queueMutVer++;
    if (cidSnap) {
      persistDraftToStorage(nodeSnap, tabSnap, cidSnap, prevDraft || { text: '', atts: [], ctxs: [] });
      restoreDraft(cidSnap);
      if (!wasNative) releaseEditLease(lease);
    }
    renderComposerEditBar();
  }

  function applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j) {
    if (!j || typeof j !== 'object') return false;
    if (cur !== cidSnap || curTab !== tabSnap || curNode !== nodeSnap) return false;
    if (j.execution) acceptExecution(j.execution);
    let changed = false;
    if (Array.isArray(j.queuedMessages)) {
      curQueuedMsgs = preservePendingQueue(j.queuedMessages);
      changed = true;
    }
    if (typeof j.queuePaused === 'boolean') {
      curQueuePaused = j.queuePaused;
      changed = true;
    }
    if (typeof j.live === 'string' && j.live) {
      if (j.live === 'running') {
        curLive = 'running';
        curInterruptedInfo = null;
        window.curInterruptedReason = '';
        updateStopAndLiveUI();
        syncSseStream();
        changed = true;
      } else if (j.live === 'idle' && curLive === 'interrupted') {
        curLive = 'idle';
        curInterruptedInfo = null;
        window.curInterruptedReason = '';
        updateStopAndLiveUI();
        changed = true;
      }
    }
    if (changed) {
      queueMutVer++;
      syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
      renderQueuedTray({ skipHostSync: true });
      renderInteractiveHost();
    }
    return changed;
  }

  window.copyReadOnlyQueue = function (el) {
    const item = curQueuedMsgs.find((it) => it.id === el.closest('.qt-item')?.dataset.qid);
    if (!item || !isQueueItemReadonly(item) || isEditingQueueActive()) return;
    const ta = document.getElementById('inp');
    const text = item.rawText || item.text;
    if (!text) return;
    ta.value = [ta.value, text].filter(Boolean).join('\n');
    autoGrow(ta);
    saveDraft();
    syncComposerActionBtn();
    ta.focus();
    toast('正文已复制到草稿，原消息仍在队列中');
  };

  let expandedQueueKey = '';
  function updateQueueTray(tray, head, rows) {
    let list = tray.querySelector('.qt-list');
    if (!list) {
      list = document.createElement('div');
      list.className = 'qt-list';
      tray.appendChild(list);
    }
    if (tray._head !== head || !tray.querySelector('.qt-head')) {
      const old = tray.querySelector('.qt-head');
      const active = old?.contains(document.activeElement) && document.activeElement.getAttribute('aria-label');
      if (old) old.outerHTML = head;
      else list.insertAdjacentHTML('beforebegin', head);
      tray._head = head;
      if (active) Array.from(tray.querySelectorAll('.qt-head button')).find(b => b.getAttribute('aria-label') === active)?.focus({preventScroll:true});
    }
    const key = getSessionDraftKey();
    const prev = new Map(Array.from(list.children, el => [el._rowKey, el]));
    const more = rows.length > 2;
    let cursor = list.firstElementChild;
    rows.forEach((html, i) => {
      const item = curQueuedMsgs[i];
      const rowKey = JSON.stringify([key, item.mid || item.id]);
      const tpl = document.createElement('template');
      let el = prev.get(rowKey);
      prev.delete(rowKey);
      if (!el || el._rowSource !== html) {
        tpl.innerHTML = html;
        const next = tpl.content.firstElementChild;
        if (!el) el = next;
        else {
          const focused = el.contains(document.activeElement) && document.activeElement.getAttribute('aria-label');
          const drag = el.classList.contains('dragging');
          el.className = next.className;
          el.dataset.qid = next.dataset.qid;
          el.draggable = next.draggable;
          el.replaceChildren(...next.childNodes);
          if (drag) el.classList.add('dragging');
          if (focused) Array.from(el.querySelectorAll('button')).find(b => b.getAttribute('aria-label') === focused)?.focus({preventScroll:true});
        }
        el._rowKey = rowKey;
        el._rowSource = html;
      }
      el.hidden = more && expandedQueueKey !== key && i < rows.length - 1 && item.id !== editingQueueId;
      if (el !== cursor) list.insertBefore(el, cursor);
      cursor = el.nextElementSibling;
    });
    prev.forEach(el => el.remove());
  }

  function previewQueuedTurn(row) {
    const it = curQueuedMsgs.find(x => x.id === row.dataset.qid);
    if (!it) return;
    const body = document.getElementById('msgActionBody');
    const target = getSessionDraftKey();
    const ordered = curQueuedMsgs.filter(isBridgeQueueItem);
    const index = ordered.indexOf(it);
    const sortable = index >= 0 && ordered.length > 1 && !ordered.some(x => x._optimistic || x.deliveryUnknown || x.dispatching || x.canReorder === false) &&
      !isEditingQueueActive() && !isSessionQueueLocked(curNode, curTab, cur);
    body.innerHTML = '<div class="qt-preview"><strong>' + (isNativeQueueItem(it) ? 'Codex 已接收' : '工作台排队消息') + '</strong>' +
      '<div>' + esc(it.rawText ?? it.text ?? '') + '</div>' +
      (it.contexts || []).map(c => '<div>' + esc(c.content || c.path || c.title) + '</div>').join('') +
      (it.attMetas || []).map(a => '<div>' + UI.icon('clip') + esc(a.name || '已附加文件') + '</div>').join('') +
      '</div>' + (sortable && index > 0 ? UI.sheetItem({id:'queueUp',icon:'chevUp',label:'上移',chevron:false}) : '') +
      (sortable && index < ordered.length - 1 ? UI.sheetItem({id:'queueDown',icon:'chevDown',label:'下移',chevron:false}) : '');
    for (const [id, delta] of [['queueUp',-1],['queueDown',1]]) {
      const b = body.querySelector('#' + id);
      if (!b) continue;
      b.onclick = () => {
        closeSheet('msgActionSheet');
        if (getSessionDraftKey() !== target || expectedQueueVersion(ordered) !== expectedQueueVersion() ||
            curQueuedMsgs.filter(isBridgeQueueItem)[index]?.id !== it.id) return toast('队列已更新，请重新选择');
        applyReorderIds(it.id, ordered[index + delta].id);
      };
    }
    openTrackedSheet('msgActionSheet');
  }

  function renderQueuedTray(opt = {}) {
    const tray = document.getElementById('queuedTurnsTray');
    if (!tray) return;
    const recoverCardOn = Boolean(cur && !isSessionRunningState(curLive) && (curLive === 'interrupted' || curInterruptedInfo));
    if (!cur || !Array.isArray(curQueuedMsgs) || !curQueuedMsgs.length) {
      tray.classList.remove('on', 'is-busy');
      if (tray.childElementCount) tray.replaceChildren();
      expandedQueueKey = '';
      renderComposerEditBar();
      syncComposerActionBtn();
      if (recoverCardOn && !opt.skipHostSync) renderInteractiveHost();
      return;
    }
    const editingNow = isEditingQueueActive();
    const runningNow = isSessionRunningState(curLive);
    const trayBusy = isSessionQueueLocked(curNode, curTab, cur);
    tray.classList.toggle('qt-expanded', expandedQueueKey === getSessionDraftKey() || curQueuedMsgs.length === 2);
    const mutableItems = curQueuedMsgs.filter(isBridgeQueueItem);
    const needsReview = mutableItems.some(it => it.deliveryUnknown || it.dispatching || it._optimistic);
    const hasNative = curQueuedMsgs.some(isNativeQueueItem);
    const allNative = hasNative && curQueuedMsgs.every(isNativeQueueItem);
    const bridgeOnly = curTab === 'codex' && !hasNative;
    const waitingForOwner = curTab === 'codex' && mutableItems[0]?.canStart === false &&
      (!runningNow || executionState().owner === 'desktop');
    const icoPause = UI.icon('pause', { size: 12 });
    const icoPlay = UI.icon('play', { size: 12 });
    const replacing = runningNow && executionState().canStopAndSend;
    const itemsHtml = curQueuedMsgs.map((it, idx) => {
      const qid = String(it.id || '');
      const isNative = isNativeQueueItem(it);
      const readOnly = isQueueItemReadonly(it);
      const rawItemText = (it.rawText != null && String(it.rawText) !== '') ? it.rawText : (it.text != null ? it.text : it.content);
      const displayTxt = String(rawItemText || ((it.attCount || (it.attachments && it.attachments.length)) ? '（已添加附件）' : ''));
      const isEditing = Boolean(!readOnly && editingNow && String(editingQueueId) === qid);
      const isOpt = Boolean(!isNative && (it._optimistic || qid.startsWith('opt_')));
      const isBusy = trayBusy || isOpt || it.dispatching || busyQueueIds.has(qid) || (editingNow && !isEditing);
      const canSend = canSendQueuedItem(it, runningNow);
      const editTitle = it.canEdit === false ? '请在 Codex 桌面端编辑这条消息的附件或引用' : '放回输入框编辑';
      const disAttr = isBusy ? ' disabled' : '';
      const steerLabel = isOpt ? '提交中' : runningNow ? (replacing ? '停止后发送' : '引导') : '立即发';
      let steerTitle = runningNow ? (replacing ? '中断当前回合后发送此消息' : '追加到当前回合') : '立即发送此排队消息';
      if (isOpt) steerTitle = '正在同步到服务端队列，请稍候';
      if (!canSend) steerTitle = runningNow ? executionState().reason : '当前不可启动此条目';
      const bodyHtml = `<button type="button" class="qt-body" aria-label="查看排队消息"><span class="qt-text" title="${esc(displayTxt)}">${esc(displayTxt)}</span>${queueItemMetaPillsHtml(it, hasNative && !allNative)}</button>`;
      if (it.deliveryUnknown && !isNative) {
        return `<div class="qt-item" data-qid="${esc(qid)}" draggable="false">` +
          `<span class="qt-idx">${ICON_CLOCK_SM}</span>${bodyHtml}` +
          `<span class="qt-acts"><button type="button" class="qt-icon-btn" title="核对记录后移除" aria-label="核对后移除" onclick="removeQueuedTurn('${esc(qid)}')"${disAttr}>${ICON_CLOSE_SM}</button></span></div>`;
      }
      if (readOnly) {
        return `<div class="qt-item is-native" data-qid="${esc(qid)}" draggable="false">` +
          `<span class="qt-idx">#${idx + 1}</span>` +
          bodyHtml +
          `<span class="qt-acts"><span class="qt-state-pill" title="可在 Codex 桌面端操作这条消息">桌面端只读</span>${it.rawText || it.text ? '<button type="button" class="qt-icon-btn" title="将正文复制到草稿" aria-label="将正文复制到草稿" onclick="copyReadOnlyQueue(this)">' + UI.icon('copy', { size: 14 }) + '</button>' : ''}</span>` +
          `</div>`;
      }
      const actsHtml = isEditing
        ? `<span class="qt-editing-pill">编辑中</span>` +
          `<button type="button" class="qt-icon-btn" title="取消编辑队列 (Esc)" aria-label="取消编辑" onclick="cancelEditQueuedTurn()"${trayBusy ? ' disabled' : ''}>${ICON_CLOSE_SM}</button>`
        : `<button type="button" class="qt-steer-btn"${!canSend && !isOpt ? ' hidden' : ''} title="${esc(steerTitle)}" aria-label="${esc(steerLabel)}" onclick="steerQueuedTurn('${esc(qid)}')"${canSend ? disAttr : ' disabled'}>${esc(steerLabel)}</button>` +
          `<button type="button" class="qt-icon-btn" title="${editTitle}" aria-label="编辑" onclick="startEditQueuedTurn('${esc(qid)}')"${it.canEdit === false ? ' disabled' : disAttr}>${ICON_EDIT_SM}</button>` +
          `<button type="button" class="qt-icon-btn danger" title="删除这条排队消息" aria-label="删除排队消息" onclick="removeQueuedTurn('${esc(qid)}')"${it.canRemove === false ? ' disabled' : disAttr}>${ICON_CLOSE_SM}</button>`;
      return `<div class="qt-item${isEditing ? ' is-editing' : ''}${isBusy ? ' is-busy' : ''}" data-qid="${esc(qid)}" draggable="${(isNative || editingNow || isBusy) ? 'false' : 'true'}">` +
        (isNative || mutableItems.length < 2 || isOpt || needsReview || it.canReorder === false ? '' : `<span class="qt-grip" title="按住拖拽排序" aria-label="拖拽排序">${ICON_GRIP}</span>`) +
        `<span class="qt-idx">#${idx + 1}</span>` +
        bodyHtml +
        `<span class="qt-acts">${actsHtml}</span>` +
        `</div>`;
    });
    const title = allNative ? 'Codex 已接收' : (hasNative ? '排队消息' : (bridgeOnly && !runningNow ? '桥接队列' : '排队中'));
    let state = '';
    if (trayBusy) state = '恢复中…';
    else if (mutableItems.some(it => it.dispatching || it._optimistic)) state = '正在提交';
    else if (needsReview) state = '发送结果未知，请核对记录';
    else if (allNative) state = runningNow ? '等待当前回合完成' : '等待执行';
    else if (curQueuePaused) state = hasNative ? '桥接已暂停' : '已暂停';
    else if (bridgeOnly) state = waitingForOwner ? '等待桌面端释放会话' : runningNow ? '' : '等待投递';
    const statePillHtml = state ? `<span class="qt-state-pill${trayBusy ? ' is-syncing' : ''}">${state}</span>` : '';
    let pauseCtrlHtml = '';
    if (!trayBusy && mutableItems.length > 0) {
      if (curQueuePaused) {
        if (!recoverCardOn && !needsReview && !editingNow) {
          pauseCtrlHtml = `<button type="button" class="qt-icon-btn" title="恢复队列并发送下一条" aria-label="恢复队列" onclick="resumeQueuedTurns()">${icoPlay}</button>`;
        }
      } else if (runningNow || waitingForOwner) {
        pauseCtrlHtml = `<button type="button" class="qt-icon-btn" title="暂停队列自动发送" aria-label="暂停队列" onclick="pauseQueuedTurns()">${icoPause}</button>`;
      } else if (!recoverCardOn) {
        pauseCtrlHtml = `<button type="button" class="qt-icon-btn" title="立即发送队列中的下一条" aria-label="发送队列" onclick="resumeQueuedTurns()">${icoPlay}</button>`;
      }
    }
    const clearLabel = hasNative ? '清空工作台排队消息' : '清空排队消息';
    const headRightHtml = mutableItems.length > 0 && !needsReview
      ? `<span class="qt-head-right">${pauseCtrlHtml}<button type="button" class="qt-icon-btn danger" title="${clearLabel}" aria-label="${clearLabel}" onclick="clearQueuedTurns()"${trayBusy ? ' disabled' : ''}>${ICON_TRASH_SM}</button></span>`
      : '';
    const more = itemsHtml.length > 2;
    const expanded = expandedQueueKey === getSessionDraftKey();
    const expand = more ? `<button class="qt-more" type="button" aria-expanded="${expanded}">${expanded ? '收起' : '查看全部'}</button>` : '';
    updateQueueTray(tray, `<div class="qt-head"><span class="qt-head-left" role="status">${ICON_CLOCK_SM}<span>${title}</span>${statePillHtml}</span>${expand}${headRightHtml}</div>`, itemsHtml);
    tray.classList.add('on');
    tray.classList.toggle('is-busy', trayBusy);
    renderComposerEditBar();
    syncComposerActionBtn();
    if (recoverCardOn && !opt.skipHostSync) renderInteractiveHost();
  }

  async function commitQueueOrderArray(nextItems) {
    if (!cur || !Array.isArray(nextItems) || !nextItems.length) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    curQueuedMsgs = nextItems;
    queueMutVer++;
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'reorder', expectedQueueVersion: expectedQueueVersion(nextItems), order: nextItems.filter(isBridgeQueueItem).map((x) => x.id) }),
      });
      applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j);
      if (!j?.ok) {
        toast(queueFailureMessage(j, '队列排序同步失败'));
        refreshQueueSession(nodeSnap, tabSnap, cidSnap);
      }
    } catch (e) {
      toast('队列排序待确认，正在同步');
      refreshQueueSession(nodeSnap, tabSnap, cidSnap);
    }
  }

  function applyReorderIds(fromId, toId) {
    if (!fromId || !toId || fromId === toId) return;
    const fromIdx = curQueuedMsgs.findIndex((x) => String(x.id) === String(fromId));
    const toIdx = curQueuedMsgs.findIndex((x) => String(x.id) === String(toId));
    if (fromIdx < 0 || toIdx < 0 || fromIdx === toIdx) return;
    if (!isBridgeQueueItem(curQueuedMsgs[fromIdx]) || !isBridgeQueueItem(curQueuedMsgs[toIdx])) return;
    const mutable = curQueuedMsgs.filter(isBridgeQueueItem);
    if (mutable.some(x => x._optimistic || x.deliveryUnknown || x.dispatching || x.canReorder === false)) return;
    const destination = mutable.indexOf(curQueuedMsgs[toIdx]);
    mutable.splice(destination, 0, ...mutable.splice(mutable.indexOf(curQueuedMsgs[fromIdx]),1));
    let index = 0;
    commitQueueOrderArray(curQueuedMsgs.map(x => isBridgeQueueItem(x) ? mutable[index++] : x));
  }

  function initQueuedTrayEvents() {
    const tray = document.getElementById('queuedTurnsTray');
    if (!tray || tray.dataset.qtWired === '1') return;
    tray.dataset.qtWired = '1';
    tray.addEventListener('click', e => {
      if (e.target.closest('.qt-more')) {
        expandedQueueKey = expandedQueueKey === getSessionDraftKey() ? '' : getSessionDraftKey();
        renderQueuedTray();
      } else if (e.target.closest('.qt-body')) previewQueuedTurn(e.target.closest('.qt-item'));
    });

    const clearMarks = () => {
      tray.querySelectorAll('.qt-item.dragging, .qt-item.drag-over').forEach((el) => {
        el.classList.remove('dragging', 'drag-over');
      });
    };

    tray.addEventListener('dragstart', (e) => {
      const row = e.target && e.target.closest ? e.target.closest('.qt-item[data-qid]') : null;
      if (!row || editingQueueId || isSessionQueueLocked(curNode, curTab, cur) || row.classList.contains('is-busy')) return;
      queueDragId = row.dataset.qid || '';
      row.classList.add('dragging');
      if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = 'move';
        try { e.dataTransfer.setData('text/x-ab-queue-id', queueDragId); } catch (err) {}
      }
    });
    tray.addEventListener('dragover', (e) => {
      if (!queueDragId) return;
      const row = e.target && e.target.closest ? e.target.closest('.qt-item[data-qid]') : null;
      e.preventDefault();
      tray.querySelectorAll('.qt-item.drag-over').forEach((el) => el.classList.remove('drag-over'));
      if (row && row.dataset.qid && row.dataset.qid !== queueDragId) row.classList.add('drag-over');
    });
    tray.addEventListener('drop', (e) => {
      if (!queueDragId) return;
      e.preventDefault();
      const row = e.target && e.target.closest ? e.target.closest('.qt-item[data-qid]') : null;
      const toId = (row && row.dataset.qid) || '';
      const fromId = queueDragId;
      queueDragId = '';
      clearMarks();
      if (toId && toId !== fromId) applyReorderIds(fromId, toId);
    });
    tray.addEventListener('dragend', () => {
      queueDragId = '';
      clearMarks();
    });

    let touchFromId = '';
    let touchTargetId = '';
    tray.addEventListener('touchstart', (e) => {
      const grip = e.target && e.target.closest ? e.target.closest('.qt-grip') : null;
      const row = grip && grip.closest ? grip.closest('.qt-item[data-qid]') : null;
      if (!grip || !row || editingQueueId || isSessionQueueLocked(curNode, curTab, cur) || row.classList.contains('is-busy')) return;
      touchFromId = row.dataset.qid || '';
      touchTargetId = touchFromId;
      row.classList.add('dragging');
    }, { passive: true });
    tray.addEventListener('touchmove', (e) => {
      if (!touchFromId) return;
      const t = e.touches && e.touches[0];
      if (!t) return;
      e.preventDefault();
      const hit = document.elementFromPoint(t.clientX, t.clientY);
      const row = hit && hit.closest ? hit.closest('.qt-item[data-qid]') : null;
      tray.querySelectorAll('.qt-item.drag-over').forEach((el) => el.classList.remove('drag-over'));
      if (row && row.dataset.qid && row.dataset.qid !== touchFromId) {
        row.classList.add('drag-over');
        touchTargetId = row.dataset.qid;
      }
    }, { passive: false });
    const endTouchReorder = () => {
      if (!touchFromId) return;
      const fromId = touchFromId;
      const toId = touchTargetId;
      touchFromId = '';
      touchTargetId = '';
      clearMarks();
      if (toId && toId !== fromId) applyReorderIds(fromId, toId);
    };
    tray.addEventListener('touchend', endTouchReorder, { passive: true });
    tray.addEventListener('touchcancel', endTouchReorder, { passive: true });
  }

  window.startEditQueuedTurn = async function (itemId) {
    if (!cur || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const qid = String(itemId || '');
    let it = curQueuedMsgs.find((x) => String(x.id) === qid);
    if (!it || it._optimistic || isQueueItemReadonly(it) || it.canEdit === false || qid.startsWith('opt_') || busyQueueIds.has(qid)) return;
    const native = isNativeQueueItem(it);
    if (isEditingQueueActive()) return toast('请先保存或取消当前编辑');
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const ta = document.getElementById('inp');
    if (native) {
      busyQueueIds.add(qid);
      renderQueuedTray();
      try {
        const j = await postQueueItemAction(nodeSnap, tabSnap, cidSnap, 'edit_start', it);
        if (!currentQueueSession(nodeSnap, tabSnap, cidSnap)) return;
        applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j);
        const fresh = j?.item || curQueuedMsgs.find((item) => item.id === qid);
        if (!j?.ok || !fresh || isQueueItemReadonly(fresh) || fresh.canEdit === false) {
          toast(queueFailureMessage(j, '暂时无法编辑这条排队消息'));
          refreshQueueSession(nodeSnap, tabSnap, cidSnap);
          return;
        }
        if (isEditingQueueActive()) return;
        it = fresh;
      } catch (e) {
        if (currentQueueSession(nodeSnap, tabSnap, cidSnap)) toast('暂时无法读取该条目，正在同步队列');
        refreshQueueSession(nodeSnap, tabSnap, cidSnap);
        return;
      } finally {
        busyQueueIds.delete(qid);
        if (currentQueueSession(nodeSnap, tabSnap, cidSnap)) renderQueuedTray();
      }
    }
    if (!checkComposerUploads()) return;
    editingNativeQueueItem = native ? it : null;
    editingBridgeVersion = native ? null : it.updatedAt;
    editingQueuePrevDraft = {
      text: ta?.value || '', atts:sanitizeAttsForDraft(pendingAtts),
      ctxs:pendingContexts.map(c=>({...c})),
    };
    const lease = native ? null : {node:nodeSnap,tab:tabSnap,id:cidSnap,itemId:qid,editToken:newMessageId(),state:'pending'};
    editLease=lease;
    editingQueueId = qid;
    editingQueueSessionKey = getSessionDraftKey(nodeSnap, tabSnap, cidSnap);
    const itemText = String((it.rawText != null && it.rawText !== '') ? it.rawText : ((it.text != null ? it.text : it.content) || ''));
    if (ta) {
      ta.value = itemText;
      autoGrow(ta);
    }
    pendingAtts = Array.isArray(it.attMetas) ? it.attMetas.map((a) => Object.assign({}, a)) : [];
    pendingContexts = Array.isArray(it.contexts) ? it.contexts.map((c) => Object.assign({}, c)) : [];
    renderAttPreview();
    renderQueuedTray({ force: true });
    renderComposerEditBar();
    syncComposerActionBtn();
    if (ta) {
      ta.focus();
      try { ta.setSelectionRange(ta.value.length, ta.value.length); } catch (e) {}
    }
    queueMutVer++;
    if (native) return;
    let j;
    try {
      j = await api('/api/queue', {
        nodeId: nodeSnap, method:'POST',headers:{'Content-Type':'application/json'},
        body: JSON.stringify({agent:tabSnap,id:cidSnap,action:'edit_start',itemId:qid,expectedUpdatedAt:it.updatedAt,editToken:lease.editToken}),
      });
    } catch { /* A missing acknowledgement may still represent a live edit lock. */ }
    if (lease!==editLease || editingQueueId!==qid || !currentQueueSession(nodeSnap,tabSnap,cidSnap)) {
      releaseEditLease(lease);
      return;
    }
    lease.state=j?.ok?'active':'conflict';
    if (!j?.ok) {
      if (j) applyQueueSyncFromResponse(nodeSnap,tabSnap,cidSnap,j);
      toast(queueFailureMessage(j,'无法确认编辑权限，请保留修改并核对队列'));
      refreshQueueSession(nodeSnap,tabSnap,cidSnap);
    }
    renderComposerEditBar();
    syncComposerActionBtn();
  };

  window.cancelEditQueuedTurn = async function (opt = {}) {
    const qid = editingQueueId;
    if (!qid || busyQueueIds.has(qid)) return;
    for (const task of getSessionUploads(editingQueueSessionKey)) window.cancelPendingUpload(task.uid);
    const prevDraft = editingQueuePrevDraft;
    const wasNative = Boolean(editingNativeQueueItem);
    const lease = editLease;
    editLease=null;
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    editingNativeQueueItem = null;
    editingQueueId = '';
    editingQueueSessionKey = '';
    editingQueuePrevDraft = null;
    const ta = document.getElementById('inp');
    if (ta) {
      ta.value = (prevDraft && prevDraft.text) ? String(prevDraft.text) : '';
      autoGrow(ta);
    }
    pendingAtts = (prevDraft && Array.isArray(prevDraft.atts)) ? prevDraft.atts.map((a) => Object.assign({}, a)) : [];
    pendingContexts = (prevDraft && Array.isArray(prevDraft.ctxs)) ? prevDraft.ctxs.map((c) => Object.assign({}, c)) : [];
    renderAttPreview();
    saveDraft();
    renderQueuedTray({ force: true });
    renderComposerEditBar();
    syncComposerActionBtn();
    if (ta) ta.focus();
    if (qid && cidSnap && !wasNative && !(opt && opt.skipApi)) {
      queueMutVer++;
      try {
        const j = await api('/api/queue', {
          nodeId: nodeSnap,
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'edit_cancel', itemId: qid, editToken:lease?.editToken }),
        });
        if (j && j.ok && cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
          if (Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
          if (typeof j.queuePaused === 'boolean') curQueuePaused = j.queuePaused;
          queueMutVer++;
          syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
          renderQueuedTray({ force: true });
        }
      } catch (e) {}
    }
    if (!(opt && opt.silent)) toast('已取消编辑，保留原排队内容');
  };

  window.commitEditQueuedTurn = async function () {
    if (!cur || !isEditingQueueActive() || isSending() || busyQueueIds.has(editingQueueId)) return;
    if (!checkComposerUploads()) return;
    if (editLease?.state==='pending') return toast('正在核对编辑权限');
    if (editingNativeQueueItemChanged()) return toast('排队消息已变更，请核对最新内容');
    const qid = editingQueueId;
    if (deliveryOffline(curNode)) return toast('目标设备离线，修改已保留');
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const ta = document.getElementById('inp');
    const rawUserText = ((ta && ta.value) || '').trim();
    const ctxs = pendingContexts.slice();
    const atts = pendingAtts.slice();
    const attIds = atts.map((a) => a.id).filter(Boolean);
    if (!rawUserText && !ctxs.length && !attIds.length) {
      toast('排队内容不能为空（按 Esc 可取消编辑）');
      return;
    }
    const ctxBlocks = ctxs.map(formatContextForPrompt).filter(Boolean);
    const hasPlanRev = ctxs.some((c) => c.kind === 'plan');
    const parts = [];
    if (ctxBlocks.length) parts.push(ctxBlocks.join('\n\n'));
    if (rawUserText) parts.push(rawUserText);
    else if (hasPlanRev) parts.push('请按上述引用调整计划');
    const fullContent = parts.join('\n\n').trim() || '（已添加附件）';
    const cleanMetas = sanitizeAttsForDraft(atts);
    if (editingNativeQueueItem) {
      if (editingNativeQueueItemChanged()) {
        toast('排队消息已变更，当前修改保留在输入框');
        return;
      }
      const queuedItem = editingNativeQueueItem;
      busyQueueIds.add(qid);
      renderQueuedTray({ force: true });
      if (ta) ta.readOnly = true;
      let result;
      try {
        result = await postQueueItemAction(nodeSnap, tabSnap, cidSnap, 'edit', queuedItem, {
          content: fullContent, rawText: rawUserText, contexts: ctxs, attachments: attIds, attMetas: cleanMetas,
        });
      } catch (e) {
        result = { code: 'QUEUE_OPERATION_UNKNOWN' };
      } finally {
        busyQueueIds.delete(qid);
        if (ta) ta.readOnly = false;
      }
      if (currentQueueSession(nodeSnap, tabSnap, cidSnap) && editingQueueId === qid) {
        applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, result);
        if (result?.ok) {
          window.cancelEditQueuedTurn({ silent: true, skipApi: true });
          toast('已更新排队消息');
        } else {
          renderQueuedTray({ force: true });
          toast(queueFailureMessage(result, '更新排队消息失败，已保留修改'));
          refreshQueueSession(nodeSnap, tabSnap, cidSnap);
        }
      }
      return;
    }
    busyQueueIds.add(qid);
    queueMutVer++;
    renderQueuedTray({ force: true });
    if (ta) ta.readOnly = true;
    let result;
    try {
      result = await api('/api/queue', {
        nodeId: nodeSnap, method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          agent: tabSnap, id: cidSnap, action: 'edit', itemId: qid, editToken:editLease?.editToken, expectedUpdatedAt: editingBridgeVersion,
          content: fullContent, rawText: rawUserText, contexts: ctxs, attachments: attIds, attMetas: cleanMetas,
        }),
      });
    } catch (_) {
      result = { code: 'QUEUE_OPERATION_UNKNOWN' };
    } finally {
      busyQueueIds.delete(qid);
      if (ta) ta.readOnly = false;
    }
    if (!currentQueueSession(nodeSnap, tabSnap, cidSnap)) return;
    if (!result?.ok) {
      applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, result);
      renderQueuedTray({ force: true });
      toast(queueFailureMessage(result, '更新失败，已保留修改'));
      refreshQueueSession(nodeSnap, tabSnap, cidSnap);
      return;
    }
    if (editingQueueId === qid) window.cancelEditQueuedTurn({ silent: true, skipApi: true });
    if (handleQueuedDispatch(nodeSnap, tabSnap, cidSnap, result)) return;
    applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, result);
    const item = result.dispatchedItem || (result.dispatched ? result.item : null);
    if (item) {
      const mid = item.mid || ('qe_' + item.id);
      if (!pendingMsgs.some((p) => samePending(p, cidSnap) && (p.mid === mid || p.qid === item.id))) {
        pendingMsgs.push({ mid, qid: item.id, node: nodeSnap, tab: tabSnap, cid: cidSnap, text: item.text || '',
          rawText: item.rawText, attachments: item.attMetas || [], ts: Date.now(), done: true });
      }
      curLive = 'running';
      clearTurnPlanTransientState(cidSnap);
      curInterruptedInfo = null;
      window.curInterruptedReason = '';
      updateStopAndLiveUI();
      syncSseStream();
      renderMsgs();
      scrollToBottom(true);
    }
    toast(item ? '已更新并开始发送' : '已更新排队消息');
    refreshQueueSession(nodeSnap, tabSnap, cidSnap);
  };
  window.saveEditQueuedTurn = window.commitEditQueuedTurn;

  window.removeQueuedTurn = async function (itemId) {
    if (!cur || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const qid = String(itemId || '');
    const it = curQueuedMsgs.find((x) => String(x.id) === qid);
    if (!it || it._optimistic || isQueueItemReadonly(it) || it.canRemove === false || qid.startsWith('opt_') || busyQueueIds.has(qid)) return;
    if (!it.deliveryUnknown && !confirm('移除这条' + (isNativeQueueItem(it) ? '桌面端' : '工作台') + '排队消息？\n' + String(it.rawText || it.text || '附件').slice(0,140))) return;
    if (it.deliveryUnknown && !window.confirm('已核对会话记录？移除后不会重发，也不会撤销已接收的消息。')) return;
    if (editingQueueId && String(editingQueueId) === qid) {
      await window.cancelEditQueuedTurn({ silent: true, skipApi: true });
    }
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    if (isNativeQueueItem(it)) {
      return runNativeQueueItemAction(nodeSnap, tabSnap, cidSnap, 'remove', it);
    }
    const prev = curQueuedMsgs;
    const prevPaused = curQueuePaused;
    curQueuedMsgs = curQueuedMsgs.filter((x) => String(x.id) !== qid);
    if (!curQueuedMsgs.length) curQueuePaused = false;
    queueMutVer++;
    syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'remove', itemId: qid, expectedUpdatedAt: it.updatedAt }),
      });
      if (!applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j) && !j?.ok && currentQueueSession(nodeSnap, tabSnap, cidSnap)) {
        curQueuedMsgs = prev;
        curQueuePaused = prevPaused;
        queueMutVer++;
        syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
        renderQueuedTray();
      }
      if (!j?.ok) {
        toast(queueFailureMessage(j, '移除失败'));
        refreshQueueSession(nodeSnap, tabSnap, cidSnap);
      }
    } catch (e) {
      if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
        curQueuedMsgs = prev;
        curQueuePaused = prevPaused;
        queueMutVer++;
        syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
        renderQueuedTray();
      }
      toast('结果待确认，正在同步队列');
      refreshQueueSession(nodeSnap, tabSnap, cidSnap);
    }
  };
  window.clearQueuedTurns = async function () {
    if (!cur || !hasMutableQueuedMsgs() || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (curQueuedMsgs.some(q => q._optimistic || q.deliveryUnknown)) return toast('请先核对投递结果');
    if (!confirm('清空工作台的排队消息？原生队列中的消息会保留。')) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    if (editingQueueId) {
      await window.cancelEditQueuedTurn({ silent: true, skipApi: true });
    }
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const prev = curQueuedMsgs;
    const prevPaused = curQueuePaused;
    curQueuedMsgs = curQueuedMsgs.filter((x) => !isBridgeQueueItem(x));
    curQueuePaused = false;
    queueMutVer++;
    syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'clear', expectedQueueVersion: expectedQueueVersion(prev) }),
      });
      if (!applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j) && !j?.ok && currentQueueSession(nodeSnap, tabSnap, cidSnap)) {
        curQueuedMsgs = prev;
        curQueuePaused = prevPaused;
        queueMutVer++;
        syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
        renderQueuedTray();
      }
      if (!j?.ok) {
        toast(queueFailureMessage(j, '清空失败'));
        refreshQueueSession(nodeSnap, tabSnap, cidSnap);
      }
    } catch (e) {
      if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
        curQueuedMsgs = prev;
        curQueuePaused = prevPaused;
        queueMutVer++;
        syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
        renderQueuedTray();
      }
      toast('结果待确认，正在同步队列');
      refreshQueueSession(nodeSnap, tabSnap, cidSnap);
    }
  };
  window.recallQueuedTurn = async function (itemId) {
    if (!cur || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const qid = String(itemId || '');
    if (busyQueueIds.has(qid) || qid.startsWith('opt_')) return;
    const it = curQueuedMsgs.find((x) => String(x.id) === qid);
    if (!it || it._optimistic || it.dispatching || it.canRecall === false || !isBridgeQueueItem(it)) return;
    const ta = document.getElementById('inp');
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const prevQueued = curQueuedMsgs.slice();
    const prevPaused = curQueuePaused;
    busyQueueIds.add(qid);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'recall', itemId: qid, expectedUpdatedAt: it.updatedAt }),
      });
      if (!j || !j.ok) {
        applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j);
        toast((j && j.alreadyGone) ? '该排队消息已发出，队列已同步' : ((j && j.error) || '撤回失败'));
        if (cur === cidSnap) loadConv(cidSnap, { silent: true, forceRefresh: true });
        return;
      }
      if (cur !== cidSnap || curTab !== tabSnap || curNode !== nodeSnap) return;
      const recalled = j.item || j.recalledItem || it;
      curQueuedMsgs = Array.isArray(j.queuedMessages) ? j.queuedMessages : prevQueued.filter((x) => String(x.id) !== qid);
      if (typeof j.queuePaused === 'boolean') curQueuePaused = j.queuePaused;
      queueMutVer++;
      syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
      if (ta) {
        const recalledTxt = String((recalled.rawText != null && recalled.rawText !== '') ? recalled.rawText : ((recalled.text != null ? recalled.text : recalled.content) || '')).trim();
        const curDraft = (ta.value || '').trim();
        ta.value = (curDraft && recalledTxt) ? (curDraft + '\n\n' + recalledTxt) : (curDraft || recalledTxt);
      }
      if (Array.isArray(recalled.contexts)) {
        recalled.contexts.forEach((c) => {
          if (!c) return;
          const sig = `${c.kind}|${c.path || ''}|${(c.content || '').slice(0, 200)}`;
          if (!pendingContexts.some((x) => `${x.kind}|${x.path || ''}|${(x.content || '').slice(0, 200)}` === sig)) {
            pendingContexts.push(c);
          }
        });
      }
      if (Array.isArray(recalled.attMetas)) {
        recalled.attMetas.forEach((aMeta) => {
          if (!aMeta || !aMeta.id) return;
          if (!pendingAtts.some((x) => x.id === aMeta.id)) pendingAtts.push(aMeta);
        });
      }
      if (ta) autoGrow(ta);
      renderAttPreview();
      saveDraft();
      syncComposerActionBtn();
      renderInteractiveHost();
      if (ta) ta.focus();
      toast('已撤回至输入框');
    } catch (e) {
      if (cur === cidSnap) {
        curQueuedMsgs = prevQueued;
        curQueuePaused = prevPaused;
      }
      toast('撤回请求失败');
    } finally {
      busyQueueIds.delete(qid);
      if (cur === cidSnap) renderQueuedTray();
    }
  };
  window.pauseQueuedTurns = async function () {
    if (!cur) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const prevPaused = curQueuePaused;
    curQueuePaused = true;
    queueMutVer++;
    syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'pause', expectedQueueVersion: expectedQueueVersion() }),
      });
      if (j && j.ok) {
        if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
          if (Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
          curQueuePaused = typeof j.queuePaused === 'boolean' ? j.queuePaused : true;
          queueMutVer++;
          syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
          renderQueuedTray();
        }
        toast('已暂停队列自动发送');
      } else {
        if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
          curQueuePaused = prevPaused;
          renderQueuedTray();
        }
        toast((j && j.error) || '暂停失败');
      }
    } catch (e) {
      if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
        curQueuePaused = prevPaused;
        renderQueuedTray();
      }
      toast('暂停请求失败');
    }
  };
  window.resumeQueuedTurns = async function () {
    if (!cur || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    const next = curQueuedMsgs.find(isBridgeQueueItem);
    if (!next || curQueuedMsgs.some(q => q.deliveryUnknown || q._optimistic)) return toast('请先核对投递结果');
    if (!confirm('恢复工作台队列？下一条消息为\n' + String(next.rawText || next.text || '附件').slice(0,140))) return;
    const lockKey = queueSessionBusyKey(nodeSnap, tabSnap, cidSnap);
    const prevPaused = curQueuePaused;
    queueResumeBusyKeys.add(lockKey);
    curQueuePaused = false;
    queueMutVer++;
    syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'resume', expectedQueueVersion: expectedQueueVersion() }),
      });
      if (j && j.ok) {
        if (handleQueuedDispatch(nodeSnap, tabSnap, cidSnap, j)) return;
        const dItem = j.dispatchedItem || (j.dispatched ? j.item : null);
        if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
          if (Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
          curQueuePaused = Boolean(j.queuePaused);
          queueMutVer++;
          syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
          curInterruptedInfo = null;
          window.curInterruptedReason = '';
          if (dItem) {
            const dTxt = String((dItem.rawText != null && dItem.rawText !== '') ? dItem.rawText : ((dItem.text != null ? dItem.text : dItem.content) || ''));
            const dAtts = Array.isArray(dItem.attMetas) ? dItem.attMetas : [];
            const dQid = String(dItem.id || '');
            const dMid = dItem.mid || ('qr_' + (dQid || Date.now()));
            if ((dTxt || dAtts.length) && !pendingMsgs.some((p) => p.mid === dMid || (dQid && p.qid === dQid) || (samePending(p, cidSnap) && p.rawText === dTxt && (Date.now() - p.ts) < 20000))) {
              pendingMsgs.push({ node: curNode, tab: curTab, mid: dMid, qid: dQid, cid: cidSnap, text: dTxt || '（已添加附件）', rawText: dTxt, attachments: dAtts, ts: Date.now(), done: true });
              renderMsgs();
              scrollToBottom(true);
            }
            curLive = 'running';
            clearTurnPlanTransientState(cidSnap);
            updateStopAndLiveUI();
            syncSseStream();
          }
          renderInteractiveHost();
        }
        toast(dItem ? '已恢复队列并开始发送' : (j.alreadyRunning ? '当前回合运行中，完成后将自动继续队列' : (j.empty ? '待发送队列已清空' : '已恢复队列自动发送')));
      } else {
        if (!applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j) && cur === cidSnap) {
          curQueuePaused = prevPaused;
        }
        toast((j && j.error) || '恢复队列失败');
        if (cur === cidSnap) loadConv(cidSnap, { silent: true, forceRefresh: true });
      }
    } catch (e) {
      if (cur === cidSnap) { curQueuePaused = prevPaused; }
      toast('恢复请求失败，已尝试同步队列');
      if (cur === cidSnap) loadConv(cidSnap, { silent: true, forceRefresh: true });
    } finally {
      queueResumeBusyKeys.delete(lockKey);
      if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) renderQueuedTray();
    }
  };
  async function runNativeQueueItemAction(node, tab, sid, action, it) {
    const qid = String(it.id);
    busyQueueIds.add(qid);
    renderQueuedTray();
    try {
      const j = await postQueueItemAction(node, tab, sid, action, it);
      if (!currentQueueSession(node, tab, sid)) return;
      if (j?.ok && handleQueuedDispatch(node, tab, sid, j)) return;
      applyQueueSyncFromResponse(node, tab, sid, j);
      if (j?.ok) {
        toast(action === 'remove' ? '已删除排队消息' : (j.steered ? '已引导当前回合' : 'Codex 已受理'));
      } else {
        toast(queueFailureMessage(j, '队列操作失败'));
      }
      refreshQueueSession(node, tab, sid);
    } catch (e) {
      if (currentQueueSession(node, tab, sid)) toast('结果待确认，正在同步队列');
      refreshQueueSession(node, tab, sid);
    } finally {
      busyQueueIds.delete(qid);
      if (currentQueueSession(node, tab, sid)) renderQueuedTray();
    }
  }

  window.steerQueuedTurn = async function (itemId) {
    if (!cur || isSessionQueueLocked(curNode, curTab, cur)) return;
    if (deliveryOffline(curNode)) return toast('目标设备离线，队列已保留');
    const qid = String(itemId || '');
    if (!qid || qid.startsWith('opt_') || busyQueueIds.has(qid)) return;
    const it = curQueuedMsgs.find((x) => String(x.id) === qid);
    if (!it || it._optimistic || !canSendQueuedItem(it)) return;
    if (editingQueueId && String(editingQueueId) === qid) {
      await window.cancelEditQueuedTurn({ silent: true, skipApi: true });
    }
    const cidSnap = cur;
    const tabSnap = curTab;
    const nodeSnap = curNode;
    if (isNativeQueueItem(it)) {
      return runNativeQueueItemAction(nodeSnap, tabSnap, cidSnap, 'steer', it);
    }
    const caps = executionState();
    const confirmStop = caps.canStopAndSend && !caps.canSteer;
    if (confirmStop && !confirmStopAndSend()) return;
    busyQueueIds.add(qid);
    renderQueuedTray();
    try {
      const j = await api('/api/queue', {
        nodeId: nodeSnap,
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ agent: tabSnap, id: cidSnap, action: 'steer', itemId: qid, expectedUpdatedAt: it.updatedAt, expectedExecution: caps.revision, confirmStop }),
      });
      if (j && j.ok) {
        if (handleQueuedDispatch(nodeSnap, tabSnap, cidSnap, j)) return;
        if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) {
          if (typeof j.queuePaused === 'boolean') curQueuePaused = j.queuePaused;
          if (Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
          else curQueuedMsgs = curQueuedMsgs.filter((x) => String(x.id) !== qid);
          queueMutVer++;
          syncHotTranscriptQueue(nodeSnap, tabSnap, cidSnap, curQueuedMsgs, curQueuePaused);
          const steerTxt = it ? String((it.rawText != null && it.rawText !== '') ? it.rawText : ((it.text != null ? it.text : it.content) || '')) : '';
          const steerAtts = (it && Array.isArray(it.attMetas)) ? it.attMetas : [];
          const steerMid = (it && it.mid) || ('steer_' + qid);
          if ((steerTxt || steerAtts.length) && !pendingMsgs.some((p) => p.mid === steerMid || p.qid === qid || (samePending(p, cidSnap) && p.rawText === steerTxt && (Date.now() - p.ts) < 20000))) {
            pendingMsgs.push({ node: curNode, tab: curTab, mid: steerMid, qid, cid: cidSnap, text: steerTxt || '（已添加附件）', rawText: steerTxt, attachments: steerAtts, ts: Date.now(), done: true });
            renderMsgs();
            scrollToBottom(true);
          }
          curLive = 'running';
          clearTurnPlanTransientState(cidSnap);
          curInterruptedInfo = null;
          window.curInterruptedReason = '';
          updateStopAndLiveUI();
          syncSseStream();
          renderInteractiveHost();
        }
        toast(confirmStop ? '已提交停止后发送请求' : j.steered ? '已提交引导' : '已立即发送此消息');
        setTimeout(() => { if (cur === cidSnap) loadConv(cidSnap, { silent: true }); }, 650);
      } else {
        applyQueueSyncFromResponse(nodeSnap, tabSnap, cidSnap, j);
        if (j && (j.alreadyGone || j.code === 'QUEUE_ITEM_GONE')) {
          toast('该排队消息已发出，队列已同步');
        } else if (j && j.code === 'QUEUE_ITEM_SYNCING') {
          toast('排队消息仍在同步中，请稍候');
        } else {
          toast('操作失败：' + ((j && j.error) || '未知错误'));
        }
        if (cur === cidSnap) loadConv(cidSnap, { silent: true, forceRefresh: true });
      }
    } catch (e) {
      toast('请求失败，已尝试同步最新队列');
      if (cur === cidSnap) loadConv(cidSnap, { silent: true, forceRefresh: true });
    } finally {
      busyQueueIds.delete(qid);
      if (cur === cidSnap && curTab === tabSnap && curNode === nodeSnap) renderQueuedTray();
    }
  };

  function bindSendOptions() {
    const btn = document.getElementById('sendBtn');
    if (!btn) return;
    btn.insertAdjacentHTML('beforebegin', UI.iconButton({id:'composeIntent',icon:'chevDown',title:'选择这条消息的发送方式 (Alt+Enter)',attrs:'aria-haspopup="dialog" hidden'}));
    const tray = document.getElementById('queuedTurnsTray');
    tray.insertAdjacentHTML('beforebegin', '<div id="composeProgress" hidden>' +
      '<button type="button" class="compose-stage" aria-live="polite"></button>' +
      '<button type="button" class="compose-receipts" hidden>查看记录</button>' +
      '<button type="button" class="compose-stop" hidden>'+UI.icon('stopSq',{size:14})+'停止</button></div>');
    document.querySelector('.compose-stage').onclick = jumpToProgress;
    document.querySelector('.compose-stop').onclick = () => window.stopConv();
    document.querySelector('.compose-receipts').onclick = () => window.openQueueModal();
    // Prevent the software keyboard/nav change from moving a button between press and release.
    document.getElementById('composerWrap').addEventListener('mousedown', e => {
      if (isMobile() && document.activeElement?.id === 'inp' && e.target.closest('button')) e.preventDefault();
    });
    ['modePop','modelPop','slashPop'].forEach(id => bindMenuKeys(document.getElementById(id)));
    syncComposerActionBtn();
    let timer, consumed = false, start;
    const eligible = () => cur && !btn.disabled && btn.dataset.mode === 'send' && !isEditingQueueActive() &&
      !isSending() && !getSessionUploads().length && (executionState().canSteer || executionState().canStopAndSend);
    const cancel = () => { clearTimeout(timer); timer = null; };
    const choose = () => {
      cancel();
      if (!eligible()) return;
      const target = getSessionDraftKey();
      const body = document.getElementById('msgActionBody');
      const {canSteer, canStopAndSend, revision} = executionState();
      body.innerHTML = UI.sheetItem({id:'pickQueue',icon:'inboxGroup',label:'加入队列',chevron:false}) +
        UI.sheetItem({id:'pickGuide',icon:'exec',label:canSteer ? '引导当前回合' : '停止后发送',chevron:false});
      const act = steer => {
        closeSheet('msgActionSheet');
        if (target !== getSessionDraftKey() || !eligible() || executionState().revision !== revision) {
          toast('会话状态已变化，请重新确认');
          return;
        }
        window.send({steer});
      };
      const guide = body.querySelector('#pickGuide');
      guide.disabled = !(canSteer || canStopAndSend);
      guide.onclick = () => act(true);
      body.querySelector('#pickQueue').onclick = () => act(false);
      openTrackedSheet('msgActionSheet');
    };
    document.getElementById('composeIntent').onclick = choose;
    btn.addEventListener('pointerdown', e => {
      cancel(); consumed = false;
      if (!eligible() || e.button !== 0) return;
      start = {x:e.clientX,y:e.clientY,target:getSessionDraftKey(),revision:executionState().revision};
      timer = setTimeout(() => {
        consumed = true;
        if (start.target === getSessionDraftKey() && start.revision === executionState().revision) choose();
      },480);
    });
    btn.addEventListener('pointermove', e => {
      if (timer && Math.hypot(e.clientX-start.x,e.clientY-start.y) > 10) { consumed = true; cancel(); }
    });
    for (const name of ['pointercancel','pointerleave','pointerup']) btn.addEventListener(name,cancel);
    btn.addEventListener('contextmenu', e => {
      if (consumed || eligible()) { e.preventDefault(); if (!consumed) { consumed = true; choose(); } }
    });
    btn.addEventListener('click',e => {
      if (!consumed || !e.detail) return;
      consumed = false;
      e.preventDefault(); e.stopImmediatePropagation();
    },true);
    for (const el of [btn,document.getElementById('inp')]) el?.addEventListener('keydown', e => {
      if (e.key !== 'Enter' || !e.altKey || e.isComposing || !eligible()) return;
      e.preventDefault(); e.stopImmediatePropagation(); choose();
    },true);
  }

  window.onComposerPrimaryAction = function () {
    if (!cur) return;
    const ta = document.getElementById('inp');
    const editingNow = isEditingQueueActive();
    const hasInput = Boolean(((ta && ta.value) || '').trim() || pendingAtts.length > 0 || pendingContexts.length > 0 || getSessionUploads().length > 0);
    if (isSessionRunningState(curLive) && (!hasInput || isDotMain(cur)) && !editingNow && apiBase().stop) {
      stopConv();
      return;
    }
    send();
  };

  window.send = async function (opt = {}) {
    if (isDot(cur) && !isDotMain(cur)) return;
    if (isDotMain(cur) && pendingAtts.length) return toast('PHD Dot 暂仅支持文本消息');
    if (!cur || isSending()) return;
    if (deliveryOffline(curNode)) { saveDraft(); toast('目标设备离线，草稿已保留'); return; }
    if (!checkComposerUploads()) return;
    if (historyPage || pageLoading) latest();
    const wantSteer = Boolean(opt && opt.steer);
    const caps = executionState();
    const wantInterrupt = Boolean(opt?.interrupt || (wantSteer && caps.canStopAndSend && curTab === 'agy'));
    const confirmStop = (wantSteer || wantInterrupt) && caps.canStopAndSend && !caps.canSteer;
    if (pendingStops.has(getSessionDraftKey())) return toast('正在核对停止结果，请稍候');
    if (!caps.canSend && !isEditingQueueActive()) return toast(caps.reason);
    if ((wantSteer || wantInterrupt) && !caps.canSteer && !confirmStop) return toast('执行权限已变化，请重新确认');
    if (confirmStop && !confirmStopAndSend()) return;
    if (isEditingQueueActive() && !wantSteer && !wantInterrupt) {
      return window.commitEditQueuedTurn();
    }
    const ta = document.getElementById('inp');
    const rawUserText = (ta.value || '').trim();
    const ctxs = pendingContexts.slice();
    const atts = pendingAtts.slice();
    const attIds = atts.map((a) => a.id);
    if (!rawUserText && !ctxs.length && !attIds.length) return;

    const ctxBlocks = ctxs.map(formatContextForPrompt).filter(Boolean);
    const hasPlanRev = ctxs.some((c) => c.kind === 'plan');
    const combinedParts = [];
    if (ctxBlocks.length) combinedParts.push(ctxBlocks.join('\n\n'));
    if (rawUserText) combinedParts.push(rawUserText);
    else if (hasPlanRev) combinedParts.push('请按上述引用调整计划');
    const text = combinedParts.join('\n\n').trim();
    if (pendingCodexDuplicate(text, attIds) || uncertainDuplicate({ node: curNode, tab: curTab, id: cur }, text, attIds)) {
      toast('这条消息仍在等待处理，未重复发送');
      return;
    }

    closePopMenus();
    const sendingKey = getSessionDraftKey();
    sendingTargets.add(sendingKey);
    curSendErr = null;
    curInterruptedInfo = null;
    window.curInterruptedReason = '';
    const sendCur = cur;
    const sendNode = curNode;
    const sendTab = curTab;
    const isQueueCandidate = Boolean((isSessionRunningState(curLive) || hasWaitingMessages()) && !wantSteer && !wantInterrupt);
    const btn = document.getElementById('sendBtn');
    if (btn && !isQueueCandidate) btn.disabled = true;
    ta.value = '';
    pendingAtts = [];
    pendingContexts = [];
    autoGrow(ta); renderAttPreview(); saveDraft();
    if (rawUserText) pushPromptHistory(rawUserText);

    const mid = newMessageId();
    if (!isSessionRunningState(curLive)) {
      curLiveSteps = [];
      curLiveStepCount = 0;
      curTurnCommittedStepCount = 0;
      curLastActivityTs = Date.now();
      clearTurnPlanTransientState(sendCur);
      if (sseCid === sendCur) {
        sseState.text = '';
        sseState.steps = [];
        sseState.stepCount = 0;
      }
      curPendingInteractions = [];
      liveExtrasSig = '';
      sseLastEid = 0;
    }
    const submittedAt = Date.now();
    const pend = { mid, node: sendNode, tab: sendTab, cid: sendCur, text: text || '（已发送附件）', rawText: rawUserText || text, attachments: atts, ts: submittedAt, submittedAt, done: false };
    const optQid = 'opt_' + mid;
    const removeOptQueue = () => {
      if (!isQueueCandidate || !currentQueueSession(sendNode, sendTab, pend.cid)) return;
      curQueuedMsgs = curQueuedMsgs.filter((x) => String(x && x.id) !== optQid);
    };
    const dropPend = () => {
      pendingMsgs = pendingMsgs.filter((p) => p !== pend);
      if (currentQueueSession(sendNode, sendTab, sendCur)) renderMsgs();
    };
    if (isQueueCandidate) {
      curQueuedMsgs = curQueuedMsgs.concat([{
        id: optQid, mid,
        _optimistic: true,
        text: text || '（已添加附件）',
        rawText: rawUserText || text,
        contexts: ctxs,
        attCount: atts.length,
        attMetas: atts,
      }]);
      queueMutVer++;
      syncHotTranscriptQueue(curNode, curTab, sendCur, curQueuedMsgs, curQueuePaused);
      renderQueuedTray();
    } else {
      pendingMsgs.push(pend);
      renderMsgs();
      scrollToBottom(true);
    }

    const startedAt = performance.now();
    const queueSnapshot = queueMutVer;
    const body = { id: sendCur, content: text, rawText: rawUserText, contexts: ctxs, mid, attachments: attIds };
    if (wantSteer || wantInterrupt) body.expectedExecution = caps.revision;
    if (wantSteer) body.steer = true;
    if (wantInterrupt) body.interrupt = true;
    if (confirmStop) body.confirmStop = true;
    const it = { node: sendNode, tab: sendTab, cid: sendCur, ts: submittedAt, mid, text, body, atts: sanitizeAttsForDraft(atts) };
    const epoch = nodeEpoch;
    try {
      const j = await submitMessage(it);
      const nextId = j.id || sendCur;
      if (!j.uncertain) await forgetDelivery(it);
      if (j.ok) {
        pend.cid = nextId;
        promoteDelivery(it, nextId);
        if (j.replayed || epoch !== nodeEpoch || queueSnapshot !== queueMutVer || !currentQueueSession(sendNode, sendTab, nextId)) {
          removeOptQueue();
          if (currentQueueSession(sendNode, sendTab, nextId)) renderQueuedTray();
          if (queueDeliveryNotice(j, sendTab)) pendingMsgs = pendingMsgs.filter((p) => p !== pend);
          else {
            pend.done = true;
            if (!pendingMsgs.includes(pend)) pendingMsgs.push(pend);
          }
          refreshDelivery(it, nextId);
          toast(queueDeliveryNotice(j, sendTab) || '已送达目标设备');
          return;
        }
        pend.done = true; pend.ts = Date.now();
        pend.serverQueued = !!(j.steered || j.interrupted);
        const queueNotice = queueDeliveryNotice(j, sendTab);
        if (queueNotice) {
          pendingMsgs = pendingMsgs.filter((p) => p !== pend);
          if (currentQueueSession(sendNode, sendTab, nextId)) {
            removeOptQueue();
            if (!Array.isArray(j.queuedMessages)) {
              j.queuedMessages = j.queueItem ? curQueuedMsgs.concat(j.queueItem) : curQueuedMsgs;
            }
            applyQueuedDelivery(j, nextId, startedAt);
          }
          toast(queueNotice);
          return;
        }
        if (isQueueCandidate) pendingMsgs.push(pend);
        if (currentQueueSession(sendNode, sendTab, nextId)) {
          removeOptQueue();
          if (typeof j.queuePaused === 'boolean') curQueuePaused = j.queuePaused;
          if (Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
          if (isQueueCandidate || Array.isArray(j.queuedMessages)) {
            queueMutVer++;
            syncHotTranscriptQueue(sendNode, sendTab, nextId, curQueuedMsgs, curQueuePaused);
            renderQueuedTray();
          }
          renderMsgs();
          if (isQueueCandidate) scrollToBottom(true);
          if (!isOldCodexDesktopStatus(sendNode, sendTab, nextId, j.live, startedAt)) {
            if (j.execution) acceptExecution(j.execution);
            curLive = j.execution?.running===true ? 'running' :
              j.execution?.running===false ? (j.live && !isSessionRunningState(j.live)?j.live:'idle') : j.live || 'running';
            curLiveSource = j.execution?.owner || j.liveSource || (isSessionRunningState(curLive) ? (sendTab==='workbuddy'?'workbuddy':'bridge') : '');
            curLastActivityTs = isSessionRunningState(curLive) ? Date.now() : 0;
          }
          resetSseBackoff();
          updateStopAndLiveUI();
          syncSseStream();
        }
        toast(j.interrupted || confirmStop ? '已提交停止后发送请求' : j.steered ? '已引导当前回合' : '已发送');
        setTimeout(() => { if (currentQueueSession(sendNode, sendTab, nextId)) loadConv(nextId, { silent: true }); }, 750);
        setTimeout(() => { if (currentQueueSession(sendNode, sendTab, nextId)) loadConv(nextId, { silent: true }); loadList({ silent: true, force: true }); }, 2500);
      } else {
        if (isQueueCandidate && currentQueueSession(sendNode, sendTab, sendCur)) {
          removeOptQueue();
          queueMutVer++;
          syncHotTranscriptQueue(sendNode, sendTab, sendCur, curQueuedMsgs, curQueuePaused);
          renderQueuedTray();
        }
        if (j.uncertain) {
          pend.queued = true;
          if (!pendingMsgs.includes(pend)) pendingMsgs.push(pend);
          refreshDelivery(it, sendCur);
          toast(j.error || '正在核对回执，不会自动重发');
          return;
        }
        dropPend();
        // Never overwrite text typed after the request or restore into another target.
        if (currentQueueSession(sendNode, sendTab, sendCur)) {
          if (!ta.value && !pendingAtts.length && !pendingContexts.length && !isEditingQueueActive()) {
            ta.value = rawUserText;
            pendingAtts = atts;
            pendingContexts = ctxs;
            autoGrow(ta);
            renderAttPreview();
            saveDraft();
          } else {
            await BridgeIDB.changeOutbox(mid, it);
            await syncOutboxUI();
          }
          curSendErr = j;
          renderInteractiveHost();
        } else {
          await BridgeIDB.changeOutbox(mid, it);
          await syncOutboxUI();
        }
        toast('发送失败：' + (j.error || j.err?.detail || '请查看消息回执'));
      }
    } finally {
      sendingTargets.delete(sendingKey);
      if (splitTarget?.node === sendNode && splitTarget.tab === sendTab && splitTarget.id === pend.cid) refreshSplitPane();
      if (btn) btn.disabled = false;
      syncComposerActionBtn();
    }
  };

  // ---------- 15. Slash Templates & @file Autocomplete ----------
  // Bridge adapters do not advertise native slash command execution.
  const SLASH_TEMPLATES = [
    { cmd: '/plan', desc: '先列计划', prompt: '先提出详细的实施计划，等我确认后再执行。' },
    { cmd: '/goal', desc: '说明目标', prompt: '请围绕本条消息所述目标推进，并说明验收条件。' },
    { cmd: '/compact', desc: '总结上下文', prompt: '请归纳当前会话的目标、已确认事项和后续工作。' },
  ];
  let fileSearchTimer = null, completionGeneration = 0;

  function bindMenuKeys(menu) {
    if (!menu || menu.dataset.keyNav) return;
    menu.dataset.keyNav = '1';
    menu.addEventListener('keydown', e => {
      if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation(); closePopMenus(); document.getElementById('inp')?.focus(); return;
      }
      const step = ['ArrowDown','ArrowRight'].includes(e.key) ? 1 : ['ArrowUp','ArrowLeft'].includes(e.key) ? -1 : 0;
      if (!step) return;
      e.preventDefault();
      const opts = Array.from(menu.querySelectorAll('button:not(:disabled)')).filter(b => b.offsetHeight > 0);
      const i = opts.indexOf(document.activeElement);
      opts[(i + step + opts.length) % opts.length]?.focus();
    });
  }

  function completionKey(e) {
    const menu = document.querySelector('#slashPop.on');
    if (!menu || e.shiftKey || e.altKey || e.metaKey || e.ctrlKey || !['Escape','ArrowDown','ArrowUp','Enter'].includes(e.key)) return false;
    e.preventDefault(); e.stopPropagation();
    const rows = [...menu.querySelectorAll('[data-idx]')];
    if (e.key === 'Escape') { menu.classList.remove('on'); ++completionGeneration; return true; }
    const active = rows.findIndex(n => n.hasAttribute('data-active'));
    if (e.key === 'Enter') { rows[Math.max(active, 0)]?.click(); return true; }
    rows[active]?.removeAttribute('data-active');
    const i = (rows.length + active + (e.key === 'ArrowDown' ? 1 : -1)) % rows.length;
    rows[i]?.setAttribute('data-active','');
    rows[i]?.scrollIntoView({block:'nearest'});
    return true;
  }

  function showSlashMenu(items) {
    const pop = document.getElementById('slashPop');
    if (!pop) return;
    if (!items.length) { pop.classList.remove('on'); return; }
    pop.innerHTML = items.map((it, i) => UI.menuItem({ variant: 'pop', label: it.label, sub: it.sub || '', attrs: `data-idx="${i}"` })).join('');
    pop.querySelectorAll('.pop-item').forEach((btn, i) => {
      if (!i) btn.setAttribute('data-active','');
      btn.onmousedown = e => e.preventDefault();
      btn.onclick = () => { pop.classList.remove('on'); items[i]?.onSelect?.(); };
    });
    pop.classList.add('on');
  }

  window.openSlashMenu = function () {
    closePopMenus();
    const ta = document.getElementById('inp');
    ta?.focus();
    handleAutocompleteInput(true);
  };

  function handleAutocompleteInput(manual = false) {
    const ta = document.getElementById('inp');
    if (!ta) return;
    const val = ta.value;
    const cursor = ta.selectionStart ?? val.length;
    const before = val.slice(0, cursor);
    const gen = ++completionGeneration;
    const session = getSessionDraftKey(), workspace = curWsPath;
    const valid = () => session === getSessionDraftKey() && workspace === curWsPath &&
      gen === completionGeneration && ta.value === val && ta.selectionStart === cursor;
    const replace = (start, ctx) => {
      if (!valid()) return;
      ta.setRangeText('', start, cursor, 'end');
      const point = ta.selectionStart;
      addComposerContextChip(ctx);
      ta.setSelectionRange(point,point);
      autoGrow(ta); saveDraft();
    };
    clearTimeout(fileSearchTimer);
    document.getElementById('slashPop')?.classList.remove('on');
    const slash = before.match(/(?:^|\n)\/([^\s/]{0,24})$/);
    if (manual || slash) {
      const q = slash ? slash[1].toLowerCase() : '';
      const matched = SLASH_TEMPLATES.filter(t => t.cmd.includes(q) || t.desc.includes(q));
      showSlashMenu(matched.map(t => ({
        label: t.cmd, sub: '提示模板 · ' + t.desc,
        onSelect: () => replace(slash ? before.lastIndexOf('/') : cursor, {kind:'quote',title:t.desc,content:t.prompt}),
      })));
      return;
    }
    const m = before.match(/(?:^|\s)@([^\s@]{0,80})$/);
    if (m && workspace) {
      fileSearchTimer = setTimeout(async () => {
        if (!valid()) return;
        try {
          const j = await api('/api/fs/files?ws=' + encodeURIComponent(workspace) + '&q=' + encodeURIComponent(m[1]) + '&limit=20', { nodeId: curNode, signal: nodeAbortCtl.signal });
          if (!valid() || !j?.ok) return;
          showSlashMenu((j.files || []).map(fp => ({
            label: '@' + fp.split(/[\\/]/).pop(), sub: fp,
            onSelect: () => replace(before.lastIndexOf('@'), { kind: 'file', path: fp }),
          })));
        } catch (_) { /* Leave the original query intact. */ }
      },150);
    }
  }

  // ---------- 16. Goal / Stop / Quota ----------
  const GOAL_LABEL = { active: '进行中', paused: '已暂停', blocked: '受阻', usageLimited: '额度受限', budgetLimited: '预算受限', complete: '已完成', cancelled: '已取消' };
  function renderGoal() {
    const bar = document.getElementById('goalBar');
    if (!bar) return;
    const g = curGoal;
    bar.classList.toggle('on', !!(cur && g && g.objective));
    if (!(cur && g && g.objective)) return;
    document.getElementById('goalObj').textContent = g.objective;
    const summary = document.getElementById('goalObj');
    summary.title = g.objective;
    summary.setAttribute('role','button');
    summary.tabIndex = 0;
    summary.onclick = () => showUploadDialog('持久目标', '<div class="qt-preview">' + esc(g.objective) + '</div>');
    summary.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); summary.click(); } };
    const st = document.getElementById('goalSt');
    st.textContent = GOAL_LABEL[g.status] || g.status;
    let acts = '';
    if (curTab === 'codex') {
      if (g.status === 'active') acts += UI.iconButton({ icon: 'pause', iconSize: 13, title: '暂停目标', ariaLabel: '暂停目标', onclick: "goalAct('pause')" });
      else if (g.status !== 'complete') acts += UI.iconButton({ icon: 'play', iconSize: 13, title: '继续目标', ariaLabel: '继续目标', onclick: "goalAct('resume')" });
      acts += UI.iconButton({ icon: 'close', iconSize: 13, strokeWidth: 2.2, title: '清除目标', ariaLabel: '清除目标', onclick: "goalAct('clear')" });
    } else if (g.status === 'active') {
      acts += UI.iconButton({ icon: 'close', iconSize: 13, strokeWidth: 2.2, title: '取消目标', ariaLabel: '取消目标', onclick: "goalAct('clear')" });
    }
    document.getElementById('goalActs').innerHTML = acts;
  }

  async function goalPost(action, objective) {
    if (!apiBase().goal) { toast('当前客户端不支持 /goal 目标功能'); return false; }
    const target = getSessionDraftKey();
    const j = await api(apiBase().goal, { nodeId: curNode, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id: cur, action, objective: objective || '' }) });
    if (target !== getSessionDraftKey()) return false;
    if (!j.ok) { toast('目标操作失败：' + (j.error || '未知错误')); return false; }
    toast('已提交');
    const id = cur;
    [800, 2600].forEach((ms) => setTimeout(() => { if (cur === id) loadConv(id, { silent: true }); }, ms));
    return true;
  }
  window.goalAct = async function (action) {
    if (!cur) return;
    if (action === 'clear' && !confirm('清除此会话的持久目标？不会停止当前回合。')) return;
    await goalPost(action, '');
  };
  window.setGoal = async function () {
    if (!cur) return;
    const ta = document.getElementById('inp');
    const text = (ta.value || '').trim();
    if (!text) { toast('请先在输入框填写目标内容'); return; }
    if (await goalPost('set', text) && ta.value.trim() === text) { ta.value = ''; autoGrow(ta); saveDraft(); }
  };
  window.setGoalFromComposer = function () {
    closePopMenus();
    setGoal();
  };

  window.stopConv = async function () {
    if (!cur || !apiBase().stop) return;
    if (deliveryOffline(curNode)) { toast('目标设备离线，无法确认停止'); return; }
    const caps = executionState();
    const key = getSessionDraftKey();
    if (pendingStops.has(key)) return;
    if (!caps.canStop) return toast(caps.reason);
    const stopCur = cur, stopNode = curNode, stopTab = curTab, stopEpoch = nodeEpoch;
    const c = BridgeApp.flowContext(), children = BridgeFlow.related(c);
    if (children.length && confirm('同时暂停关联的协作任务和队列？取消则只停止当前会话。')) BridgeFlow.stopRelated(c,children);
    const stillCurrent = () => stopEpoch === nodeEpoch && currentQueueSession(stopNode, stopTab, stopCur);
    const request = {revision: caps.revision};
    pendingStops.set(key, request);
    syncComposerActionBtn();
    try {
      const j = await api(apiBase().stop, { nodeId: stopNode, method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: stopCur, expectedExecution: caps.revision }) });
      if (j?.ok) recordDelivery(stopNode, stopTab, stopCur);
      if (!stillCurrent() || pendingStops.get(key) !== request) return;
      if (!j?.ok) {
        pendingStops.delete(key);
        toast(j?.error || j?.result?.error || '暂未确认停止结果');
      } else {
        // A deferred stop is merely an acknowledgement. Keep streaming until an authoritative terminal snapshot.
        if (sseHasReceivedEvent && sseCid === stopCur) {
          sseStreamRenderedLen = 1e9;
          renderSseStream({flush:true});
        }
        toast(j.execution?.running === false ? '本轮已停止，草稿已保留' : '已提交停止请求，正在核对');
      }
    } catch (_) { if (stillCurrent()) toast('停止回执待核对'); }
    finally {
      if (stillCurrent()) {
        syncComposerActionBtn();
        for (const delay of [100,900,3000]) setTimeout(() => {
          if (stillCurrent()) loadConv(stopCur, {silent:true, forceRefresh:true});
        },delay);
      }
      setTimeout(() => {
        if (pendingStops.get(key) !== request) return;
        pendingStops.delete(key);
        if (stillCurrent()) {
          syncComposerActionBtn();
          toast('未确认本轮已停止，请检查执行端');
        }
      },12000);
    }
  };

  function quotaStoreKey(nodeId = curNode, tab = curTab) {
    return `${nodeId || 'local'}|${tab || ''}`;
  }
  function tabSupportsQuota(tab = curTab) {
    return Boolean(AGENTS[tab] && AGENTS[tab].quota);
  }
  function quotaEndpointForTab(tab = curTab) {
    return (AGENTS[tab] && AGENTS[tab].quota) || '';
  }
  function formatCodexPlanLabel(raw) {
    const s = String(raw || '').trim();
    if (!s) return '';
    const map = { pro: 'Pro', plus: 'Plus', team: 'Team', enterprise: 'Enterprise', edu: 'Edu', free: 'Free' };
    const low = s.toLowerCase();
    return map[low] || (s.length > 1 ? s[0].toUpperCase() + s.slice(1) : s.toUpperCase());
  }
  function formatQuotaCountdown(resetAtMs, nowMs = Date.now()) {
    if (!resetAtMs || resetAtMs <= nowMs) return '';
    const mins = Math.max(1, Math.round((resetAtMs - nowMs) / 60000));
    const hours = Math.floor(mins / 60);
    const remMins = mins % 60;
    if (hours >= 24) return `${Math.floor(hours / 24)}d ${hours % 24}h`;
    return hours > 0 ? `${hours}h ${remMins}m` : `${remMins}m`;
  }
  function fmtQuotaResetClock(ms) {
    if (!ms) return '';
    const d = new Date(ms);
    if (Number.isNaN(d.getTime())) return '';
    const now = new Date();
    const hm = d.toTimeString().slice(0, 5);
    return d.toDateString() === now.toDateString() ? hm : `${d.getMonth() + 1}/${d.getDate()} ${hm}`;
  }
  function computeQuotaPacePercent(metric, nowMs = Date.now()) {
    const ws = Number(metric && metric.windowSeconds);
    const rs = Number(metric && metric.resetAtMs);
    if (!Number.isFinite(ws) || ws <= 0 || !Number.isFinite(rs) || rs <= nowMs) return null;
    const ratio = Math.max(0, Math.min(1, (rs - nowMs) / (ws * 1000)));
    return Math.round(ratio * 1000) / 10;
  }
  function compactQuotaWindowLabel(title) {
    const t = String(title || '').trim();
    if (/每周|weekly/i.test(t)) return '每周';
    if (/5\s*小时|5h|five\s*hour/i.test(t)) return '5 小时';
    return t;
  }
  function sortQuotaMetricsList(metrics) {
    const gRank = (m) => {
      const g = String(m.group || '');
      const id = String(m.id || '');
      if (g === 'Gemini' || /^gemini/i.test(id)) return 0;
      if (g === 'Claude / GPT' || /^(?:3p-|claude-gpt)/i.test(id)) return 1;
      return 2;
    };
    const wRank = (m) => {
      const ws = Number(m.windowSeconds || 0);
      const hay = `${m.id || ''} ${m.title || ''}`;
      if (/weekly|每周/i.test(hay) || ws >= 5 * 86400) return 0;
      if (/5h|5\s*小时|five\s*hour/i.test(hay) || (ws > 0 && ws <= 6 * 3600)) return 1;
      return 2;
    };
    return [...metrics].sort((a, b) => gRank(a) - gRank(b) || wRank(a) - wRank(b));
  }
  function normalizeQuotaPayload(tab, resp, nodeId) {
    if (!resp || !tabSupportsQuota(tab)) return null;
    let planLabel = typeof resp.planLabel === 'string' ? resp.planLabel.trim() : '';
    const metrics = [];

    if (Array.isArray(resp.metrics)) {
      for (const raw of resp.metrics) {
        if (!raw || typeof raw !== 'object') continue;
        if (raw.kind && raw.kind !== 'quota') continue;
        const usedRaw = typeof raw.usedPercent === 'number'
          ? raw.usedPercent
          : (typeof raw.percent === 'number'
            ? raw.percent
            : (typeof raw.remainingPercent === 'number' ? 100 - raw.remainingPercent : NaN));
        if (!Number.isFinite(usedRaw)) continue;
        const usedPercent = Math.max(0, Math.min(100, Math.round(usedRaw * 10) / 10));
        const resetAtMs = Number(raw.resetAtMs || 0);
        const windowSeconds = Number(raw.windowSeconds || 0);
        metrics.push({
          id: String(raw.id || `m-${metrics.length}`),
          title: String(raw.title || '额度'),
          group: typeof raw.group === 'string' && raw.group.trim() ? raw.group.trim() : '',
          usedPercent,
          remainingPercent: Math.max(0, Math.min(100, Math.round((100 - usedPercent) * 10) / 10)),
          resetAtMs: Number.isFinite(resetAtMs) && resetAtMs > 0 ? resetAtMs : 0,
          windowSeconds: Number.isFinite(windowSeconds) && windowSeconds > 0 ? windowSeconds : 0,
          resetAt: typeof raw.resetAt === 'string' ? raw.resetAt : '',
        });
      }
    } else if (tab === 'codex' && Array.isArray(resp.quota)) {
      // Fallback for older remote nodes returning legacy quota buckets without metrics[]
      const multi = resp.quota.length > 1;
      resp.quota.forEach((b, idx) => {
        if (!b || typeof b !== 'object') return;
        if (!planLabel && b.plan) planLabel = formatCodexPlanLabel(b.plan);
        const grp = multi ? String(b.name || b.id || `pool-${idx}`).trim() : '';
        [['primary', b.primary], ['secondary', b.secondary]].forEach(([slot, w]) => {
          if (!w || typeof w !== 'object') return;
          const usedRaw = typeof w.usedPercent === 'number'
            ? w.usedPercent
            : (typeof w.remainingPercent === 'number' ? 100 - w.remainingPercent : NaN);
          if (!Number.isFinite(usedRaw)) return;
          const usedPercent = Math.max(0, Math.min(100, Math.round(usedRaw * 10) / 10));
          const winMins = Number(w.windowMins || 0);
          const windowSeconds = Number.isFinite(winMins) && winMins > 0 ? Math.round(winMins * 60) : 0;
          const title = windowSeconds > 0 && windowSeconds <= 6 * 3600
            ? '5 小时额度'
            : (windowSeconds >= 5 * 86400 ? '每周额度' : '阶段额度');
          const resetAtMs = Number(w.resetsAt || 0);
          metrics.push({
            id: grp ? `${b.id || idx}-${slot}` : slot,
            title,
            group: grp,
            usedPercent,
            remainingPercent: Math.max(0, Math.min(100, Math.round((100 - usedPercent) * 10) / 10)),
            resetAtMs: Number.isFinite(resetAtMs) && resetAtMs > 0 ? resetAtMs : 0,
            windowSeconds,
            resetAt: '',
          });
        });
      });
    }

    return {
      agent: tab,
      nodeId: nodeId || curNode,
      planLabel,
      metrics: sortQuotaMetricsList(metrics),
      note: typeof resp.note === 'string' ? resp.note.trim() : '',
      fetchedAt: Date.now(),
    };
  }
  function pickWeeklyRingMetric(tab, entry) {
    if (!tabSupportsQuota(tab) || !entry || !Array.isArray(entry.metrics) || !entry.metrics.length) return null;
    const is5h = (m) => {
      const hay = `${m.id || ''} ${m.title || ''}`;
      const ws = Number(m.windowSeconds || 0);
      return /5h|5\s*小时|five\s*hour/i.test(hay) || (ws > 0 && ws <= 6 * 3600);
    };
    const isWeekly = (m) => {
      if (is5h(m)) return false;
      const hay = `${m.id || ''} ${m.title || ''}`;
      return /weekly|每周/i.test(hay) || Number(m.windowSeconds || 0) >= 5 * 86400;
    };
    if (tab === 'agy') {
      const gemini = entry.metrics.filter((m) => String(m.group || '').trim() === 'Gemini' || /^gemini/i.test(String(m.id || '')));
      return gemini.find(isWeekly) || gemini.find((m) => !is5h(m)) || null;
    }
    if (tab === 'codex') {
      return entry.metrics.find(isWeekly) || null;
    }
    return null;
  }

  function getQuotaTooltipForTab(tab, nodeId = curNode) {
    if (!tabSupportsQuota(tab)) return '';
    const entry = quotaStore.get(quotaStoreKey(nodeId, tab));
    const m = pickWeeklyRingMetric(tab, entry);
    if (!m) return '';
    const nowMs = Date.now();
    const usedPct = Math.max(0, Math.min(100, Number(m.usedPercent != null ? m.usedPercent : 0)));
    const remPct = Math.round(Math.max(0, Math.min(100, 100 - usedPct)));
    const cdStr = formatQuotaCountdown(m.resetAtMs, nowMs) || (m.resetAt || '');
    const prefix = tab === 'agy' ? 'Gemini 周额度' : '周额度';
    return `${prefix} 剩余 ${remPct}%` + (cdStr ? ` · 重置还剩 ${cdStr}` : '');
  }

  function renderTabQuotaRing(tab, nodeId = curNode) {
    const svg = document.getElementById('qring-' + tab);
    if (!svg) return;
    if (!tabSupportsQuota(tab)) {
      svg.innerHTML = '';
      svg.style.display = 'none';
      return;
    }
    const entry = quotaStore.get(quotaStoreKey(nodeId, tab));
    const m = pickWeeklyRingMetric(tab, entry);
    if (!m) {
      svg.innerHTML = '';
      svg.style.display = 'none';
      return;
    }
    const usedPct = Math.max(0, Math.min(100, Number(m.usedPercent != null ? m.usedPercent : 0)));
    const pacePct = computeQuotaPacePercent(m, Date.now());
    svg.innerHTML = UI.quotaRingInnerSvg({ usedPct, pacePct });
    svg.style.display = 'block';
  }

  function renderAllQuotaRings() {
    AGENT_KEYS.forEach((t) => renderTabQuotaRing(t, curNode));
    syncAgentTabStates();
  }

  async function loadQuota(force = false, targetTab = null, opt = {}) {
    if (targetTab == null) {
      return loadAllVisibleQuotas(force);
    }
    const tabSnap = targetTab;
    const endpoint = quotaEndpointForTab(tabSnap);
    if (!endpoint || !isAgentInstalled(tabSnap, curNode)) {
      renderTabQuotaRing(tabSnap, curNode);
      return;
    }

    const nodeSnap = curNode;
    const epochSnap = nodeEpoch;
    const key = quotaStoreKey(nodeSnap, tabSnap);
    const cachedQ = quotaStore.get(key);
    if (cachedQ && !force && !(opt && opt.bypassClientCache) && (Date.now() - cachedQ.fetchedAt) < 60000) {
      renderTabQuotaRing(tabSnap, nodeSnap);
      return;
    }

    const prevCtl = quotaInflightByKey.get(key);
    if (prevCtl) { try { prevCtl.abort(); } catch (e) {} }
    const myCtl = new AbortController();
    quotaInflightByKey.set(key, myCtl);

    try {
      const reqPath = force ? `${endpoint}?fresh=1` : endpoint;
      const j = await api(reqPath, { nodeId: nodeSnap, signal: myCtl.signal });
      if (myCtl.signal.aborted || epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
      if (!j || !j.ok) {
        if (!quotaStore.has(key)) renderTabQuotaRing(tabSnap, nodeSnap);
        return;
      }
      const norm = normalizeQuotaPayload(tabSnap, j, nodeSnap);
      if (j.pending || j.refreshing) {
        if (norm && norm.metrics.length) {
          quotaStore.set(key, norm);
          renderTabQuotaRing(tabSnap, nodeSnap);
          syncAgentTabStates();
        } else if (!quotaStore.has(key)) {
          renderTabQuotaRing(tabSnap, nodeSnap);
        }
        if (Date.now() - (quotaPendingRetryAt.get(key) || 0) > 8000) {
          quotaPendingRetryAt.set(key, Date.now());
          setTimeout(() => {
            if (epochSnap === nodeEpoch && nodeSnap === curNode) {
              loadQuota(false, tabSnap, { bypassClientCache: true });
            }
          }, 3200);
        }
        return;
      }
      if (!norm || !norm.metrics.length) {
        quotaStore.delete(key);
        renderTabQuotaRing(tabSnap, nodeSnap);
        return;
      }
      quotaStore.set(key, norm);
      renderTabQuotaRing(tabSnap, nodeSnap);
      syncAgentTabStates();
    } catch (e) {
      if (myCtl.signal.aborted || epochSnap !== nodeEpoch || nodeSnap !== curNode) return;
      renderTabQuotaRing(tabSnap, nodeSnap);
    } finally {
      if (quotaInflightByKey.get(key) === myCtl) {
        quotaInflightByKey.delete(key);
      }
    }
  }

  async function loadAllVisibleQuotas(force = false) {
    const visible = getVisibleBarAgents();
    const targets = AGENT_KEYS.filter((t) => tabSupportsQuota(t) && visible.includes(t));
    if (!targets.length) {
      renderAllQuotaRings();
      return;
    }
    await Promise.all(targets.map((t) => loadQuota(force, t)));
  }

  // ---------- 17. Workspace Drawer / Split Pane / Overview / New Chat / CmdPalette ----------
  window.toggleWsDrawer = function (force) {
    wsDrawerOpen = typeof force === 'boolean' ? force : !wsDrawerOpen;
    if (wsDrawerOpen && window.innerWidth < 1600) {
      const sp = document.getElementById('splitPane');
      if (sp && sp.classList.contains('on')) toggleSplitPane(false);
    }
    const dr = document.getElementById('wsDrawer');
    const wasOpen = dr?.classList.contains('on');
    if (wsDrawerOpen !== wasOpen) window.BridgeRemote?.workspace(wsDrawerOpen);
    if (wsDrawerOpen) openMobileLayer('wsDrawer');
    if (dr) dr.classList.toggle('on', wsDrawerOpen);
    if (wsDrawerOpen) refreshWsDrawer();
    else if (wasOpen) finishMobileLayer('wsDrawer');
  };
  window.switchWsTab = function (t) {
    wsTab = t;
    document.querySelectorAll('.ws-tab').forEach((el) => el.classList.toggle('active', el.dataset.wtab === t));
    refreshWsDrawer();
  };
  window.refreshWsDrawer = async function () {
    const body = document.getElementById('wsDrawerBody');
    if (!body) return;
    if (!cur) { body.innerHTML = '<div class="side-empty">请先选择一个会话</div>'; return; }
    if (wsAbortCtl) { try { wsAbortCtl.abort(); } catch (e) {} }
    wsAbortCtl = new AbortController();
    const myCtl = wsAbortCtl;
    const nodeSnap = curNode;
    const tabSnap = curTab;
    const cidSnap = cur;
    const wsSnap = curWsPath;
    const epochSnap = nodeEpoch;
    if (wsTab==='artifacts' && curTab!=='agy') wsTab=wsSnap?'files':'git';
    for(const btn of document.querySelectorAll('.ws-tab')) {
      btn.hidden = btn.dataset.wtab==='artifacts' ? curTab!=='agy' : !wsSnap;
      btn.classList.toggle('active',btn.dataset.wtab===wsTab);
      btn.setAttribute('aria-pressed',String(btn.dataset.wtab===wsTab));
    }
    const stale = () => tabSnap!==curTab || wsSnap!==curWsPath || myCtl.signal.aborted || epochSnap !== nodeEpoch || nodeSnap !== curNode || cidSnap !== cur || !wsDrawerOpen;

    if (wsTab === 'git') {
      if (!wsSnap) { body.innerHTML = '<div class="side-empty">该会话未绑定本地工作区</div>'; return; }
      body.innerHTML = '<div class="side-empty">读取 Git 状态中…</div>';
      try {
        const j = await api('/api/fs/git-status?ws=' + encodeURIComponent(wsSnap), { nodeId: nodeSnap, signal: myCtl.signal });
        if (stale() || wsTab !== 'git') return;
        if (!j.ok) { body.innerHTML = `<div class="side-empty">${esc(j.error || '读取失败')}</div>`; return; }
        if (!j.is_git) { body.innerHTML = '<div class="side-empty">当前目录非 Git 仓库，请切换「文件」浏览</div>'; return; }
        const files = j.files || [];
        body.innerHTML = `<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:8px">${UI.badge({ text: j.branch || 'HEAD' })}${UI.iconButton({ icon: 'code', iconSize: 15, title: '查看全部 Diff', ariaLabel: '查看全部 Diff', onclick: "loadWsDiff('')" })}</div>` +
          (files.length ? UI.listStack(files.map((f) => `<div class="ws-file-row" data-file="${esc(f.path)}" tabindex="0" role="button" onclick="loadWsDiff(this.dataset.file)"><span class="ws-file-path">${esc(f.path)}</span><span style="font-size:11px"><span class="ws-stat-add">+${f.added || 0}</span> <span class="ws-stat-del">-${f.deleted || 0}</span></span></div>`).join('')) : UI.emptyState({ title: '工作区干净，暂无未提交变更' })) +
          `<div id="wsDiffView"></div>`;
      } catch (e) { if (!stale()) body.innerHTML = '<div class="side-empty">读取失败</div>'; }
    } else if (wsTab === 'files') {
      if (!wsSnap) { body.innerHTML = '<div class="side-empty">该会话未绑定本地工作区</div>'; return; }
      body.innerHTML = `<div style="margin-bottom:8px"><input id="wsFileSearch" type="search" aria-label="过滤工作区文件" value="${esc(wsFileFilter)}" placeholder="过滤工作区文件…" style="width:100%;padding:8px 12px;border-radius:12px;border:1px solid var(--line);background:var(--bg-app)" oninput="onWsFileSearch(this.value)"></div><div id="wsFilesList"><div class="side-empty">加载中…</div></div><div id="wsFilePreview"></div>`;
      loadWsFilesList();
    } else if (wsTab === 'artifacts') {
      if (tabSnap !== 'agy') { body.innerHTML = '<div class="side-empty">产物面板当前支持 Antigravity 会话</div>'; return; }
      body.innerHTML = '<div class="side-empty">扫描产物中…</div>';
      try {
        const j = await api('/api/artifacts/' + encodeURIComponent(cidSnap), { nodeId: nodeSnap, signal: myCtl.signal });
        if (stale() || wsTab !== 'artifacts' || tabSnap !== curTab) return;
        if (!j?.ok) {body.innerHTML='<div class="side-empty">未能读取产物，请刷新重试</div>';return;}
        const items = j.items || [];
        if (!items.length) { body.innerHTML = '<div class="side-empty">暂无产物文件</div>'; return; }
        body.innerHTML = UI.listStack(items.map((it) => {
          const url = nodeApiPath(nodeSnap, it.url);
          const kindIcon = it.kind === 'image' ? ICON_IMG : (it.kind === 'video' ? ICON_VIDEO : (it.kind === 'audio' ? ICON_AUDIO : (it.kind === 'code' ? ICON_CODE : ICON_FILE)));
          return `<div class="ws-file-row" tabindex="0" role="button" data-file="${esc(it.rel_path)}" data-kind="${esc(it.kind)}" data-url="${esc(url)}" onclick="openArtifactItem(this.dataset.file,this.dataset.kind,this.dataset.url)">` +
            `<span class="ws-file-path"><span class="dd-opt-row">${kindIcon}<span>${esc(it.rel_path)}</span></span></span>` +
            `<a class="icon-btn" href="${esc(url + (url.includes('?') ? '&' : '?') + 'download=1')}" onclick="event.stopPropagation()" target="_blank" title="下载产物" aria-label="下载产物">${ICON_DL}</a></div>`;
        }).join('')) + `<div id="wsArtView"></div>`;
      } catch (e) { if (!stale()) body.innerHTML = '<div class="side-empty">读取失败</div>'; }
    }
  };
  window.loadWsDiff = async function (file) {
    const box = document.getElementById('wsDiffView');
    if (!box) return;
    const diffToken = box._request = Symbol();
    const nodeSnap = curNode, cidSnap = cur, wsSnap = curWsPath, epochSnap = nodeEpoch;
    const sig = wsAbortCtl ? wsAbortCtl.signal : nodeAbortCtl.signal;
    box.innerHTML = '<div class="side-empty">加载 Diff 中…</div>';
    try {
      const j = await api('/api/fs/git-diff?ws=' + encodeURIComponent(wsSnap) + '&file=' + encodeURIComponent(file || ''), { nodeId: nodeSnap, signal: sig });
      if (epochSnap !== nodeEpoch || nodeSnap !== curNode || cidSnap !== cur || !box.isConnected) return;
      if (diffToken!==box._request || sig.aborted) return;
      if (!j.ok || !j.diff) { box.innerHTML = `<div class="side-empty">${esc(j.error || '无 Diff 内容')}</div>`; return; }
      box.innerHTML = `<div class="ws-preview-box"><div class="ws-preview-head"><span>${esc(file || '全量 Diff')}</span>${file ? `<button type="button" class="copy-code-btn" title="添加为引用胶囊" aria-label="引用路径" data-fp="${esc(file)}" onclick="BridgeApp.addFileRef(this.dataset.fp)">${UI.icon('at', { size: 13 })}</button>` : ''}</div><pre>${highlightCode(j.diff, 'diff')}</pre></div>`;
      if (j.version) BridgeFlow.diff(box.querySelector('pre'),j);
    } catch (e) { if (epochSnap === nodeEpoch && nodeSnap === curNode && cidSnap === cur && box.isConnected) box.innerHTML = '<div class="side-empty">加载失败</div>'; }
  };
  let wsSearchDeb = null;
  window.onWsFileSearch = function (v) { wsFileFilter = v; clearTimeout(wsSearchDeb); wsSearchDeb = setTimeout(loadWsFilesList, 180); };
  async function loadWsFilesList() {
    const query=wsFileFilter, sessionTab=curTab;
    const box = document.getElementById('wsFilesList');
    if (!box) return;
    const nodeSnap = curNode, cidSnap = cur, wsSnap = curWsPath, epochSnap = nodeEpoch;
    const sig = wsAbortCtl ? wsAbortCtl.signal : nodeAbortCtl.signal;
    try {
      const j = await api('/api/fs/files?ws=' + encodeURIComponent(wsSnap) + '&q=' + encodeURIComponent(wsFileFilter) + '&limit=50', { nodeId: nodeSnap, signal: sig });
      if (epochSnap !== nodeEpoch || nodeSnap !== curNode || cidSnap !== cur || !box.isConnected) return;
      if (query!==wsFileFilter || sessionTab!==curTab || sig.aborted) return;
      if (!j?.ok) {box.innerHTML=UI.emptyState({title:'读取失败，请刷新重试'});return;}
      const files = j.files || [];
      box.innerHTML = files.length
        ? UI.listStack(files.map((fp) => `<div class="ws-file-row" role="button" tabindex="0" data-fp="${esc(fp)}" onclick="loadWsFilePreview(this.dataset.fp)"><span class="ws-file-path">${esc(fp)}</span><button type="button" class="msg-tool-btn" title="添加为引用胶囊" aria-label="引用文件" data-fp="${esc(fp)}" onclick="event.stopPropagation();BridgeApp.addFileRef(this.dataset.fp)">${UI.icon('at', { size: 13 })}</button></div>`).join(''))
        : UI.emptyState({ title: '未匹配到文件' });
    } catch (e) { if (epochSnap === nodeEpoch && nodeSnap === curNode && cidSnap === cur && box.isConnected) box.innerHTML = '<div class="side-empty">加载失败</div>'; }
  }
  window.loadWsFilePreview = fp => openLocalFileLink(fp,{nodeId:curNode,agent:curTab,cid:cur,ws:curWsPath});
  window.openArtifactItem = async function (rel, kind, url) {
    if (kind === 'image') {
      const dl = url + (url.includes('?') ? '&' : '?') + 'download=1';
      const sourceKey = getSessionDraftKey();
      UI.lightbox.open(url, {
        name: rel.split('/').pop() || rel,
        rawPath: rel,
        downloadUrl: dl,
        onCopy: () => sourceKey === getSessionDraftKey() && copyPlainText(rel, '已复制路径'),
        onRef: () => sourceKey === getSessionDraftKey() && addComposerContextChip({kind:'file',path:rel}),
      });
      return;
    }
    openLocalFileLink(rel, { nodeId: curNode, agent: curTab, cid: cur, ws: curWsPath });
  };

  // Unified Local File & Media Preview Controller
  let fpAbortCtl = null;
  let fpActiveToken = 0;

  function renderLineNumberedCodeHtml(content, ext, windowStartLine, lineStart, lineEnd) {
    const lang = String(ext || '').replace(/^\./, '').toLowerCase();
    const isDiff = lang === 'diff' || lang === 'patch';
    const hlSet = new Set(['js', 'mjs', 'cjs', 'ts', 'tsx', 'jsx', 'py', 'json', 'jsonl', 'sh', 'bash', 'ps1', 'css', 'scss', 'sql', 'go', 'rs', 'java', 'c', 'cc', 'cpp', 'h', 'hpp', 'cs', 'rb', 'php', 'md', 'markdown', 'yaml', 'yml', 'toml', 'html', 'htm', 'xml']);
    const lines = String(content || '').replace(/\r\n/g, '\n').split('\n');
    const canHl = hlSet.has(lang) && lines.length <= 1500;
    const baseLn = Math.max(1, Number(windowStartLine || 1));
    const hiStart = Number(lineStart || 0);
    const hiEnd = Number(lineEnd || hiStart || 0);
    const rows = lines.map((ln, idx) => {
      const lnNo = baseLn + idx;
      const isTarget = hiStart > 0 && lnNo >= hiStart && lnNo <= hiEnd;
      let diffCls = '';
      if (isDiff) {
        if (ln.startsWith('+++') || ln.startsWith('---') || ln.startsWith('diff ') || ln.startsWith('index ')) diffCls = ' diff-meta';
        else if (ln.startsWith('@@')) diffCls = ' diff-hunk';
        else if (ln.startsWith('+')) diffCls = ' diff-add';
        else if (ln.startsWith('-')) diffCls = ' diff-del';
      }
      const htmlLn = canHl ? highlightLineCode(esc(ln)) : esc(ln);
      return `<div class="fp-line${isTarget ? ' is-target' : ''}${diffCls}" id="fpL${lnNo}"><span class="fp-ln">${lnNo}</span><span class="fp-lc">${htmlLn || ' '}</span></div>`;
    });
    return `<div class="fp-code-scroll">${rows.join('')}</div>`;
  }

  function renderFilePreviewBody(infoData, ctxObj, rawUrl, dlUrl, mdViewMode) {
    const bodyEl = document.getElementById('fpBody');
    if (!bodyEl) return;
    const kind = infoData.kind || 'file';
    const startLine = Number(infoData.windowStartLine) || 1;
    const endLine = startLine + (infoData.content || '').split('\n').length - 1;
    const paging = infoData.windowPaging ?? infoData.size <= 25 * 1024 * 1024;
    const pageHistory = ctxObj.pageHistory || [];
    const note = !paging ? ' · 只预览开头，可下载完整文件' : infoData.windowClipped ? ' · 超长行仅显示开头' : '';
    const noticeHtml = infoData.truncated
      ? `<div class="fp-notice-bar">第 ${startLine}–${endLine} 行 · ${fmtBytes(infoData.size)}${note}` +
        (startLine > 1 || pageHistory.length ? `<button type="button" data-jump="${Math.max(1, startLine - 150)}">上一段</button>` : '') +
        (paging && ((infoData.windowPaging == null && !infoData.lineStart) || endLine < infoData.totalLines) ? `<button type="button" data-jump="${endLine + 1}">下一段</button>` : '') + '</div>'
      : '';
    bodyEl.onmousedown = event => {
      if (event.target.closest('.fp-notice-bar button')) event.preventDefault();
    };
    bodyEl.onclick = infoData.truncated ? (event) => {
      const jump = event.target.closest('.fp-notice-bar button[data-jump]');
      if (!jump) return;
      const history = pageHistory.slice();
      const previous = Number(jump.dataset.jump) <= startLine;
      const back = previous && history.length ? history.pop() : null;
      const scroll = bodyEl.querySelector('.fp-code-scroll,.fp-md-scroll');
      if (!previous) {
        const range = window.getSelection();
        const endpoint = (node, offset) => {
          const cell = (node?.parentElement?.closest('.fp-lc') || node?.closest?.('.fp-lc'));
          if (!cell || !scroll?.contains(cell)) return null;
          const r = document.createRange();
          r.selectNodeContents(cell);
          r.setEnd(node, offset);
          return [cell.parentElement.id, r.toString().length];
        };
        const selection = range && !range.isCollapsed &&
          [endpoint(range.anchorNode, range.anchorOffset), endpoint(range.focusNode, range.focusOffset)];
        history.push({line:infoData.lineStart, end:infoData.lineEnd, top:scroll?.scrollTop, left:scroll?.scrollLeft,
          selection:selection && selection.every(Boolean) ? selection : null, mode:mdViewMode});
      }
      const line = back ? back.line : jump.dataset.jump;
      const suffix = line ? '#L' + line + (back?.end > line ? '-L' + back.end : '') : '';
      openLocalFileLink(infoData.absPath + suffix, { ...ctxObj, expectedMtime:infoData.mtime, pageHistory: history, restorePage:back });
    } : null;
    if (kind === 'video' || kind === 'audio') {
      const player = kind === 'video'
        ? `<video class="fp-video" controls playsinline preload="metadata" src="${esc(rawUrl)}"></video>`
        : `<div class="fp-audio-wrap">${UI.icon('audio', { size: 30, color: 'var(--accent)' })}<div class="fp-audio-name">${esc(infoData.name)}</div><audio controls preload="metadata" src="${esc(rawUrl)}"></audio></div>`;
      bodyEl.innerHTML = `<div class="fp-media-stage">${player}<span role="status"></span></div>`;
      const media = bodyEl.querySelector('audio, video');
      const status = bodyEl.querySelector('[role=status]');
      media.onwaiting = () => status.textContent = '缓冲中，已保留播放位置';
      media.onplaying = media.oncanplay = () => status.textContent = '';
      media.onerror = () => status.textContent = '不能播放，请尝试下载后打开';
      media.addEventListener('keydown', e => { if (e.code === 'Space') e.stopPropagation(); });
      return;
    }
    if (kind === 'pdf') {
      bodyEl.innerHTML = `<iframe class="fp-pdf-frame" src="${esc(rawUrl)}" title="${esc(infoData.name)}"></iframe>`;
      return;
    }
    if (kind === 'binary') {
      bodyEl.innerHTML = `<div style="padding:28px 20px">${UI.emptyState({
        compact: false,
        icon: 'file',
        title: `二进制文件 (${fmtBytes(infoData.size)})`,
        subtitle: `${infoData.mime || 'application/octet-stream'} · ${infoData.absPath || ''}`,

      })}</div>`;
      return;
    }
    if (kind === 'markdown' && mdViewMode !== 'source') {
      bodyEl.innerHTML = noticeHtml + `<div class="fp-md-scroll"><div class="bubble">${md(infoData.content || '', {
        nodeId: ctxObj.nodeId,
        agent: ctxObj.agent,
        cid: ctxObj.cid,
        ws: ctxObj.ws,
        baseFile: infoData.absPath || '',
      })}</div></div>`;
      decorateCodeBlocks(bodyEl);
      return;
    }
    bodyEl.innerHTML = noticeHtml + renderLineNumberedCodeHtml(
      infoData.content || '',
      infoData.ext || '',
      infoData.windowStartLine || 1,
      infoData.lineStart || 0,
      infoData.lineEnd || 0
    );
    if (infoData.lineStart > 0) {
      requestAnimationFrame(() => {
        const targetRow = document.getElementById('fpL' + infoData.lineStart);
        if (targetRow) targetRow.scrollIntoView({ block: 'center', behavior: 'instant' });
      });
    }
  }

  async function openLocalFileLink(rawHref, ctx) {
    const raw = String(rawHref || '').trim();
    if (!raw) return;
    fpAbortCtl?.abort();
    fpAbortCtl = new AbortController();
    const token = ++fpActiveToken, sourceKey = getSessionDraftKey();
    const valid = () => token === fpActiveToken && sourceKey === getSessionDraftKey();
    const cls = classifyLinkHref(raw);
    const ctxObj = {
      nodeId: (ctx && ctx.nodeId) || curNode || 'local',
      agent: (ctx && ctx.agent) || curTab || 'agy',
      cid: (ctx && ctx.cid) || cur || '',
      ws: (ctx && ctx.ws !== undefined) ? ctx.ws : (curWsPath || ''),
      baseFile: (ctx && ctx.baseFile) || '',
    };

    if (cls.type === 'bridge_asset') {
      const artMatch = /^\/api\/artifacts\/([^/?#]+)\/(.+)$/i.exec(raw);
      if (artMatch) {
        let artCid = artMatch[1];
        let artRel = artMatch[2].split('?')[0];
        try { artCid = decodeURIComponent(artCid); } catch (e) {}
        try { artRel = decodeURIComponent(artRel); } catch (e) {}
        return openLocalFileLink(artRel, { ...ctxObj, cid: artCid });
      }
      const assetUrl = nodeApiPath(ctxObj.nodeId, raw);
      const assetDl = assetUrl + (assetUrl.includes('?') ? '&' : '?') + 'download=1';
      if (cls.kindHint === 'image') {
        UI.lightbox.open(assetUrl, {
          name: cls.name || '图片预览',
          downloadUrl: assetDl,
          onCopy: () => valid() && copyPlainText(assetUrl, '已复制链接'),
        });
        return;
      }
      if (cls.kindHint === 'video' || cls.kindHint === 'audio' || cls.kindHint === 'pdf') {
        const iconEl = document.getElementById('fpHeadIcon');
        const nameEl = document.getElementById('fpHeadName');
        const metaEl = document.getElementById('fpHeadMeta');
        const actsEl = document.getElementById('fpHeadActs');
        if (iconEl) iconEl.innerHTML = UI.icon(cls.kindHint === 'pdf' ? 'file' : cls.kindHint, { size: 15 });
        if (nameEl) nameEl.textContent = cls.name || '附件预览';
        if (metaEl) metaEl.textContent = '';
        if (actsEl) {
          actsEl.innerHTML =
            UI.iconButton({ tag: 'a', size: 'sm', icon: 'external', iconSize: 14, href: assetUrl, target: '_blank', rel: 'noopener', title: '新标签页打开' }) +
            UI.iconButton({ tag: 'a', size: 'sm', icon: 'download', iconSize: 14, href: assetDl, target: '_blank', rel: 'noopener', title: '下载' }) +
            UI.iconButton({ size: 'sm', icon: 'close', iconSize: 14, title: '关闭', onclick: "closeModal('filePreviewModal')" });
        }
        renderFilePreviewBody({ kind: cls.kindHint, name: cls.name || '附件', size: 0 }, ctxObj, assetUrl, assetDl, 'render');
        openModal('filePreviewModal');
        return;
      }
    }

    const iconEl = document.getElementById('fpHeadIcon');
    const nameEl = document.getElementById('fpHeadName');
    const metaEl = document.getElementById('fpHeadMeta');
    const actsEl = document.getElementById('fpHeadActs');
    const bodyEl = document.getElementById('fpBody');

    const lineTag = cls.lineStart > 0
      ? `L${cls.lineStart}${cls.lineEnd && cls.lineEnd !== cls.lineStart ? '-' + cls.lineEnd : ''}`
      : '';
    if (iconEl) iconEl.innerHTML = UI.icon(cls.kindHint === 'video' ? 'video' : (cls.kindHint === 'audio' ? 'audio' : 'file'), { size: 15 });
    if (nameEl) { nameEl.textContent = cls.name || raw; nameEl.title = cls.path || raw; }
    if (metaEl) metaEl.textContent = lineTag;
    if (actsEl) actsEl.innerHTML = UI.iconButton({ size: 'sm', icon: 'close', iconSize: 14, title: '关闭', onclick: "closeModal('filePreviewModal')" });
    if (bodyEl) bodyEl.innerHTML = '<div class="side-empty" style="padding:36px">读取文件中…</div>';
    openModal('filePreviewModal');

    try {
      const resp = await fetch(buildLocalFileApiUrl(raw, 'info', ctxObj), { signal: fpAbortCtl.signal });
      const j = await resp.json().catch(() => null);
      if (!valid() || !document.getElementById('filePreviewModal')?.classList.contains('on')) return;
      if (!j || !j.ok) {
        const errTitle = ({ SENSITIVE_DENIED:'此文件受保护', SANDBOX_DENIED:'路径超出允许访问的范围', FILE_NOT_FOUND:'文件已移动或删除' })[j?.code] || j?.error || '无法预览该文件';
        const dispPath = cls.path || raw;
        if (bodyEl) {
          bodyEl.innerHTML = `<div style="padding:28px 20px">${UI.emptyState({
            compact: false,
            icon: 'warn',
            title: errTitle,
            subtitle: dispPath,

          })}</div>`;

        }
        return;
      }

      const canonTarget = j.absPath || raw;
      const canonRawUrl = buildLocalFileApiUrl(canonTarget, 'raw', ctxObj);
      const canonDlUrl = buildLocalFileApiUrl(canonTarget, 'raw', ctxObj, { download: true });
      if (j.kind === 'image') {
        if (!document.getElementById('filePreviewModal')?.classList.contains('on')) return;
        closeModal('filePreviewModal');
        const refImg = j.inWorkspace && j.relPath ? j.relPath : (j.absPath || cls.path || raw);
        UI.lightbox.open(canonRawUrl, {
          name: j.name || cls.name || '图片预览',
          rawPath: j.absPath || cls.path || raw,
          downloadUrl: canonDlUrl,
          onCopy: () => sourceKey === getSessionDraftKey() && copyPlainText(j.absPath || raw, '已复制路径'),
          onRef: () => {
            if (sourceKey !== getSessionDraftKey()) return;
            addComposerContextChip({ kind: 'file', path: refImg });
            toast('已添加引用芯片');
          },
        });
        return;
      }

      const changed = ctx?.expectedMtime && ctx.expectedMtime !== j.mtime;
      const restore = !changed && ctx?.restorePage;
      ctxObj.pageHistory = changed ? [] : ctx?.pageHistory;
      let mdMode = restore?.mode || ((j.kind === 'markdown' && j.lineStart > 0) ? 'source' : 'render');
      const lTag = j.lineStart > 0
        ? `L${j.lineStart}${j.lineEnd && j.lineEnd !== j.lineStart ? '-' + j.lineEnd : ''}`
        : fmtBytes(j.size || 0);
      const baseRef = (j.inWorkspace && j.relPath) ? j.relPath : (j.absPath || raw);
      const refPath = baseRef + (j.lineStart > 0 ? `#L${j.lineStart}${j.lineEnd && j.lineEnd !== j.lineStart ? '-L' + j.lineEnd : ''}` : '');

      if (iconEl) iconEl.innerHTML = UI.icon(j.kind === 'video' ? 'video' : (j.kind === 'audio' ? 'audio' : (j.kind === 'code' ? 'code' : 'file')), { size: 15 });
      if (nameEl) { nameEl.textContent = j.name || cls.name || raw; nameEl.title = j.absPath || raw; }
      if (changed) toast('文件已更新，请重新核对目标行');
      if (metaEl) metaEl.textContent = [baseRef, lTag, j.lineStart ? fmtBytes(j.size) : '', j.mtime ? new Date(j.mtime).toLocaleString() : ''].filter(Boolean).join(' · ');

      const renderBody = () => {
        try { renderFilePreviewBody(j, ctxObj, canonRawUrl, canonDlUrl, mdMode); }
        catch (err) {
          if (j.kind !== 'markdown' || mdMode !== 'render') throw err;
          mdMode = 'source';
          renderFilePreviewBody(j, ctxObj, canonRawUrl, canonDlUrl, mdMode);
          toast('无法渲染 Markdown，已切到源码');
        }
      };
      const renderActs = () => {
        if (!actsEl) return;
        const btns = [];
        if (j.kind === 'markdown') {
          btns.push(UI.button({
            id: 'fpMdModeBtn', label: mdMode === 'render' ? '源码' : '阅读',
            size: 'sm',
            icon: mdMode === 'render' ? 'code' : 'eye',
            iconSize: 14,
            title: mdMode === 'render' ? '切换为源码与行号' : '切换为渲染视图',
          }));
        }
        btns.push(UI.iconButton({ id: 'fpRefBtn', size: 'sm', icon: 'at', iconSize: 14, title: '添加到引用芯片' }));
        btns.push(UI.iconButton({
          id: 'fpCopyBtn',
          size: 'sm',
          icon: 'copy',
          iconSize: 14,
          title: (['markdown', 'code', 'text'].includes(j.kind) && j.content) ? (j.truncated ? '复制当前片段' : '复制文件内容') : '复制文件路径',
        }));
        if (['markdown', 'code', 'text'].includes(j.kind) && j.content) btns.push(UI.iconButton({ id: 'fpCopyPathBtn', icon: 'folder', size:'sm', iconSize:14, title:'复制文件路径' }));
        if (j.kind !== 'binary') btns.push(UI.iconButton({
          tag: 'a',
          size: 'sm',
          icon: 'external',
          iconSize: 14,
          href: canonRawUrl,
          target: '_blank',
          rel: 'noopener',
          title: '在新标签页打开',
        }));
        btns.push(UI.iconButton({
          tag: 'a',
          size: 'sm',
          icon: 'download',
          iconSize: 14,
          href: canonDlUrl,
          target: '_blank',
          rel: 'noopener',
          title: '下载文件',
        }));
        btns.push(UI.iconButton({ size: 'sm', icon: 'close', iconSize: 14, title: '关闭', onclick: "closeModal('filePreviewModal')" }));
        actsEl.innerHTML = btns.join('');

        const modeBtn = document.getElementById('fpMdModeBtn');
        modeBtn?.addEventListener('keydown', e => {
          if (!['ArrowLeft','ArrowRight'].includes(e.key)) return;
          e.preventDefault();
          if ((e.key === 'ArrowRight') === (mdMode === 'render')) modeBtn.click();
        });
        modeBtn?.addEventListener('click', () => {
          if (!valid()) return;
          const scroller = () => bodyEl.querySelector('.fp-md-scroll, .fp-code-scroll');
          const old = scroller();
          const ratio = old && old.scrollTop / Math.max(1, old.scrollHeight - old.clientHeight);
          mdMode = mdMode === 'render' ? 'source' : 'render';
          renderBody();
          renderActs();
          document.getElementById('fpMdModeBtn')?.focus({preventScroll:true});
          requestAnimationFrame(() => {
            const next = scroller();
            if (valid() && next && old) next.scrollTop = ratio * (next.scrollHeight - next.clientHeight);
          });
        });
        document.getElementById('fpCopyPathBtn')?.addEventListener('click', () => valid() && copyPlainText(j.absPath || raw, '已复制文件路径'));
        document.getElementById('fpRefBtn')?.addEventListener('click', () => {
          if (!valid()) return;
          addComposerContextChip({ kind: 'file', path: refPath });
          toast('已添加引用芯片');
        });
        document.getElementById('fpCopyBtn')?.addEventListener('click', () => {
          if (!valid()) return;
          if (['markdown', 'code', 'text'].includes(j.kind) && j.content) {
            copyPlainText(j.content, j.truncated ? '已复制当前片段' : '已复制文件内容');
          } else {
            copyPlainText(j.absPath || raw, '已复制文件路径');
          }
        });
      };

      renderBody();
      renderActs();
      if (restore) requestAnimationFrame(() => {
        if (!valid() || !bodyEl.closest('.on')) return;
        const scroll = bodyEl.querySelector('.fp-code-scroll,.fp-md-scroll');
        if (!scroll) return;
        if (restore.selection) {
          const points = restore.selection.map(([id,n]) => {
            const cell = scroll.querySelector('#' + id + ' .fp-lc');
            if (!cell) return;
            const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
            for (let t = walker.nextNode(); t; t = walker.nextNode()) {
              if (n <= t.length) return [t,n];
              n -= t.length;
            }
          });
          if (points.every(Boolean)) window.getSelection().setBaseAndExtent(...points.flat());
        }
        scroll.scrollTo(restore.left || 0, restore.top || 0);
      });
    } catch (e) {
      if (e && e.name === 'AbortError') return;
      if (!valid() || !document.getElementById('filePreviewModal')?.classList.contains('on')) return;
      if (bodyEl) {
        bodyEl.innerHTML = `<div style="padding:28px 20px">${UI.emptyState({
          compact: false,
          icon: 'warn',
          title: '读取文件失败',
          subtitle: cls.path || raw,
        })}</div>`;
      }
    }
  }

  // Split Pane
  window.toggleSplitPane = function (force) {
    const pane = document.getElementById('splitPane');
    const btn = document.getElementById('splitBtn');
    if (!pane) return;
    const on = typeof force === 'boolean' ? force : !pane.classList.contains('on');
    if (on && window.innerWidth < 1600 && wsDrawerOpen) toggleWsDrawer(false);
    pane.classList.toggle('on', on);
    BridgeRemote.refresh();
    if (btn) btn.classList.toggle('active', on);
    if (on && !splitTarget && cur) pinCurrentToSplit();
    else if (on && splitTarget) refreshSplitPane();
  };
  function syncSplitInput() {
    const pane = document.getElementById('splitPane');
    if (!pane || !splitTarget) return;
    const same = currentQueueSession(splitTarget.node,splitTarget.tab,splitTarget.id);
    const composer = pane.querySelector('.split-composer');
    composer.hidden = same || isDot(splitTarget.id, splitTarget.tab);
    const label = splitTarget.title + ' · ' + splitLabel(splitTarget);
    composer.querySelector('button').setAttribute('aria-label','发送至 '+label);
    document.getElementById('splitInp').placeholder='发给 '+label;
  }
  let splitRevision = 0;
  const splitDrafts = new Map();
  const splitDraftKey = (target) => getSessionDraftKey(target.node, target.tab, target.id);
  window.pinCurrentToSplit = function () {
    if (!cur) return;
    const input = document.getElementById('splitInp');
    if (splitTarget) {
      if (input.value) splitDrafts.set(splitDraftKey(splitTarget), input.value);
      else splitDrafts.delete(splitDraftKey(splitTarget));
    }
    splitTarget = { node: curNode, tab: curTab, id: cur, title: (document.getElementById('chatTitle') || {}).textContent || cur.slice(0, 8) };
    input.value = splitDrafts.get(splitDraftKey(splitTarget)) || '';
    syncSplitInput();
    document.getElementById('splitTitle').textContent = splitTarget.title;
    document.getElementById('splitSub').textContent = splitLabel(splitTarget);
    document.getElementById('splitMsgs').replaceChildren();
    refreshSplitPane();
  };
  function splitLabel(target, extra = '') {
    return [AGENTS[target.tab].name, target.node, extra].filter(Boolean).join(' · ');
  }
  window.refreshSplitPane = async function () {
    if (!splitTarget) return;
    const target = splitTarget, generation = ++splitRevision;
    const refreshButton = document.querySelector('#splitPane [onclick="refreshSplitPane()"]');
    if (refreshButton) refreshButton.disabled=true;
    syncSplitInput();
    const box = document.getElementById('splitMsgs');
    const sub = document.getElementById('splitSub');
    const { node, tab, id } = target;
    try {
      const shared = node === curNode && tab === curTab && id === cur && msgData.length;
      const r = shared ? {ok:true,data:{messages:msgData,ws:curWsPath,live:curLive,queuedMessages:curQueuedMsgs,pendingUserMessages:curPendingUserMessages}}
        : await fetchAndCacheTranscript(node,tab,id,{limit:12});
      const j = r.ok ? {...r.data,ok:true,messages:r.data.messages.slice(-12)} : null;
      if (splitTarget !== target || generation !== splitRevision) return;
      if (!j?.ok) throw new Error();
      Object.assign(box.dataset, { splitNode: node, splitTab: tab, splitId: id, splitWs: j.ws || '' });
      const mdCtx = { nodeId: node, agent: tab, cid: id, ws: j.ws || '' };
      const rows = (j.messages || []).filter((m) => m && !isHiddenInternalNoticeMsg(m));
      const queue = j.queuedMessages || [];
      const confirmed = new Set([...rows.map((m) => m.submissionMid), ...queue.map((it) => it.mid)].filter(Boolean));
      const pending = pendingMsgs.filter((p) => samePending(p, id, node, tab) && !confirmed.has(p.mid));
      const pendingIds = new Set(pending.map((p) => p.mid));
      for (const m of j.pendingUserMessages || []) {
        if (!confirmed.has(m.mid) && !pendingIds.has(m.mid)) rows.push({ ...m, role: 'user' });
      }
      for (const p of pending) {
        if (!p.done || !rows.some((m) => m.role === 'user' && m.ts >= p.submittedAt - 5000 && m.text === p.text)) {
          rows.push({ ...p, role: 'user', deliveryUnknown: p.queued });
        }
      }
      target.execution = j.execution || (shared ? executionState() : null);
      target.pending = queue.length>0 || isSessionRunningState(j.live);
      const submit = document.querySelector('#splitPane .split-composer button');
      submit.disabled = target.execution?.canSend===false;
      submit.textContent = submit.disabled?'受限':target.pending?'排队':'发送';
      submit.title = submit.disabled?(target.execution.reason || '请回到原会话处理'):submit.textContent+'至 '+target.title;
      target.sync=Date.now();
      const status = isSessionRunningState(j.live) ? '运行中' : j.live === 'interrupted' ? '已中断' : '';
      sub.textContent = splitLabel(target, [status, queue.length ? (j.queuePaused ? '队列已暂停' : '已排队') : ''].filter(Boolean).join(' · '));
      const atEnd = box.scrollHeight - box.clientHeight - box.scrollTop < 36;
      const html = rows.map((m) => {
        if (isSystemNoticeMsg(m)) {
          const cleanTxt = formatNoticeText(m.text);
          return '<div class="msg notice"><div class="notice-bar" onclick="this.classList.toggle(\'expanded\')"><span class="notice-txt">' + esc(cleanTxt) + '</span></div></div>';
        }
        const user = m.role === 'user';
        const text = user ? cleanUserDisplayText(m.text || '', Boolean(m.attachments?.length)) : (m.text || '');
        const foot = UI.msgFooter({ ts: m.ts || 0, showCopy: false, showQuote: false, statusHtml: m.deliveryUnknown ? '待核对' : '' });
        return '<div class="msg ' + (user ? 'user' : 'model') + '"><div class="bubble">' +
          msgAttsHtml(m.attachments, node) + (text ? md(text, mdCtx) : '') + '</div>' + foot + '</div>';
      }).concat(queue.map((it) => '<div class="queue-row">' + ICON_CLOCK_SM + '<span class="qt-text">' +
        esc(it.rawText || it.text || '（已添加附件）') + '</span></div>'));
      if (!html.length) html.push('<div class="side-empty">暂无记录</div>');
      html.forEach((markup, i) => {
        const old = box.children[i];
        if (old?._splitMarkup === markup) return;
        const tmp = document.createElement('template');
        tmp.innerHTML = markup;
        const el = tmp.content.firstElementChild;
        el._splitMarkup = markup;
        if (old) old.replaceWith(el);
        else box.append(el);
        decorateCodeBlocks(el);
      });
      while (box.children.length > html.length) box.lastElementChild.remove();
      if (atEnd) box.scrollTop = box.scrollHeight;
    } catch (_) {
      if (splitTarget === target && generation === splitRevision) sub.textContent = splitLabel(target, target.sync ? '同步中断，上次同步 '+UI.formatAgo(target.sync) : '暂时无法核对目标');
    } finally {
      if (refreshButton && generation===splitRevision) refreshButton.disabled=false;
    }
  };
  window.sendSplit = async function () {
    if (splitTarget && isDot(splitTarget.id, splitTarget.tab)) return;
    const target = splitTarget;
    if (!target) return;
    const inp = document.getElementById('splitInp');
    const text = (inp.value || '').trim();
    if (!text) return;
    const { node, tab, id } = target;
    if (currentQueueSession(node,tab,id)) {document.getElementById('inp').focus();return;}
    if (target.execution?.canSend===false) return toast(target.execution.reason || '请回到原会话处理');
    if (deliveryOffline(node)) return toast('目标设备离线，分屏草稿已保留');
    if (uncertainDuplicate(target, text, []) || (currentQueueSession(node, tab, id) && pendingCodexDuplicate(text, []))) {
      return toast('消息仍待确认，未重复发送');
    }
    const mid = newMessageId();
    const it = { node, tab, cid: id, ts: Date.now(), mid, text,
      body: { id, mid, content: text, rawText: text, attachments: [], contexts: [] } };
    const p = { ...outboxPending(it), queued: false };
    pendingMsgs.push(p);
    if (currentQueueSession(node, tab, id)) renderMsgs();
    inp.value = '';
    document.getElementById('splitSub').textContent = splitLabel(target, '发送中');
    const j = await submitMessage(it);
    if (j.ok) {
      if (!j.replayed && currentQueueSession(node, tab, id) && queueDeliveryNotice(j, tab)) applyQueuedDelivery(j, id);
      await settleReceipt(it, j);
      toast(queueDeliveryNotice(j, tab) || '分屏指令已送达');
      return;
    }
    if (j.uncertain) p.queued = true;
    else {
      pendingMsgs = pendingMsgs.filter((row) => row !== p);
      if (splitTarget === target && !inp.value) {
        inp.value = text;
        await forgetDelivery(it);
      } else await syncOutboxUI();
    }
    refreshDelivery(it, id);
    toast(j.error || (j.uncertain ? '正在核对分屏指令回执' : '分屏发送失败'));
  };

  // New Chat Modal
  function normWsMatch(p) {
    return cleanWsPath(p || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  }
  window.openNewChatModal = function (opt = {}) {
    if (hasKnownRunningSnapshot(curNode) && getInstalledAgents().length > 0 && !getVisibleBarAgents().length) {
      openZeroAgentGuide();
      toast('请先在引导页选择并启动一个 Agent');
      return;
    }
    const forcedAgent = (opt && opt.agent) ? String(opt.agent) : '';
    const picker = document.getElementById('ncNode');
    picker.replaceChildren(...getSwitchableNodes().map(n=>new Option(nodeSelLabel(n),n.id,false,n.id===curNode)));
    picker.onchange = () => {syncNewChatAgentSelect(); onNewChatAgentChange();};
    document.getElementById('ncHint').textContent='';
    syncNewChatAgentSelect(forcedAgent || curTab);
    onNewChatAgentChange(opt && opt.projId ? opt.projId : '');
    openModal('newChatModal');
  };
  window.onNewChatAgentChange = async function (forcedProjId = '') {
    const agent = document.getElementById('ncAgent').value;
    const nodeSnap = document.getElementById('ncNode').value;
    const reqSeq = ++newChatReqSeq;
    const hint=document.getElementById('ncHint');
    const submit=document.getElementById('ncSubmitBtn');
    submit.disabled = true;
    hint.textContent='正在读取项目…';
    document.getElementById('ncProj').replaceChildren();
    document.getElementById('ncCwd').value='';
    document.getElementById('ncModeWrap').style.display = agent === 'workbuddy' ? 'none' : '';
    document.getElementById('ncCwdWrap').style.display = agent === 'workbuddy' ? 'none' : '';
    if (!getSessionBucket(agent, nodeSnap, false)) {
      await loadList({ tab: agent, nodeId: nodeSnap, archived: false, silent: true }).catch(() => {});
      if (reqSeq !== newChatReqSeq || nodeSnap !== document.getElementById('ncNode').value || document.getElementById('ncAgent').value !== agent) return;
    }
    const bucket = getSessionBucket(agent, nodeSnap, false);
    const projs = (bucket?.projects || []).filter(p => !p.readOnly);
    const selP = document.getElementById('ncProj');
    document.getElementById('ncCwd').value = '';
    const offline = deliveryOffline(nodeSnap);
    const missing = agent==='workbuddy' && !projs.length;
    submit.disabled = offline || missing;
    hint.textContent = offline ? '目标设备离线，请恢复连接后再创建。' :
      missing ? 'WorkBuddy 未返回可用项目，请到原生端创建项目后重试。' :
      !projs.length ? '请填写目标设备上的工作区路径。' : '';
    selP.disabled = missing;
    selP.innerHTML = (missing ? '<option value="">暂无可用项目</option>' : '') +
      projs.map((p) => {
        let ws = cleanWsPath(p.workspace || p.path || (p.roots && p.roots[0] && p.roots[0].path) || '');
        return `<option value="${esc(p.id)}" data-ws="${esc(ws)}">${esc(p.name || p.id)}</option>`;
      }).join('') +
      (agent !== 'workbuddy' ? '<option value="__custom__">自定义工作区路径…</option>' : '');

    // Auto-select forced project, active session's project, or last used project (scoped per node + agent)
    if (projs.length) {
      let pickedId = (forcedProjId && projs.some((p) => p.id === forcedProjId)) ? forcedProjId : '';
      const activeBucket = getSessionBucket(curTab, nodeSnap, false);
      const activeMeta = (nodeSnap===curNode && cur && activeBucket && Array.isArray(activeBucket.all))
        ? activeBucket.all.find((x) => x.id === cur)
        : null;
      if (!pickedId && agent === curTab && activeMeta && activeMeta.project_id && projs.some((p) => p.id === activeMeta.project_id)) {
        pickedId = activeMeta.project_id;
      }
      if (!pickedId && curWsPath) {
        const curKey = normWsMatch(curWsPath);
        const hit = projs.find((p) => {
          const pw = normWsMatch(p.workspace || p.path || (p.roots && p.roots[0] && p.roots[0].path) || '');
          return pw && curKey && pw === curKey;
        });
        if (hit) pickedId = hit.id;
      }
      if (!pickedId && nodeSnap===curNode && curProjectName) {
        const hit = projs.find((p) => p.name && p.name.toLowerCase() === curProjectName.toLowerCase());
        if (hit) pickedId = hit.id;
      }
      if (!pickedId) {
        try {
          const lastId = localStorage.getItem(`bridge_last_proj_${nodeSnap}_${agent}`)
            || (nodeSnap === 'local' ? (localStorage.getItem('bridge_last_proj_' + agent) || '') : '');
          if (lastId && projs.some((p) => p.id === lastId)) pickedId = lastId;
        } catch (e) {}
      }
      if (pickedId) selP.value = pickedId;
    }
    onNewChatProjChange();
  };
  window.onNewChatProjChange = function () {
    const selP = document.getElementById('ncProj');
    const o = selP.options[selP.selectedIndex];
    const inp = document.getElementById('ncCwd');
    const custom = o?.value === '__custom__';
    document.getElementById('ncCwdWrap').hidden = !custom && Boolean(o?.dataset.ws);
    if (custom) { inp.value = ''; if(selP===document.activeElement) inp.focus(); return; }
    if (o && o.dataset && o.dataset.ws) inp.value = o.dataset.ws;
  };
  window.submitNewChat = async function () {
    const agent = document.getElementById('ncAgent').value;
    const nodeSnap = document.getElementById('ncNode').value;
    const epochSnap = nodeEpoch, formSeq=newChatReqSeq;
    const currentForm=()=>epochSnap===nodeEpoch && formSeq===newChatReqSeq &&
      document.getElementById('newChatModal').classList.contains('on') &&
      document.getElementById('ncNode').value===nodeSnap;
    const proj = document.getElementById('ncProj').value;
    const cwd = (document.getElementById('ncCwd').value || '').trim();
    const mode = document.getElementById('ncMode').value;
    const btn = document.getElementById('ncSubmitBtn');
    const hint=document.getElementById('ncHint');
    if (btn.disabled) return;
    if (deliveryOffline(nodeSnap)) {hint.textContent='目标设备离线，请恢复连接后再创建。';return;}
    if (agent!=='workbuddy' && (!cwd || /[\0\r\n]/.test(cwd))) {
      hint.textContent='请填写有效的工作区目录。';document.getElementById('ncCwd').focus();return;
    }
    btn.disabled = true; btn.textContent = '创建中…';
    try {
      if (proj && proj !== '__custom__') {
        try { localStorage.setItem(`bridge_last_proj_${nodeSnap}_${agent}`, proj); } catch (e) {}
      }
      const payload = agent === 'workbuddy' ? { project: proj } : { cwd, mode, model: 'auto' };
      const j = await api(AGENTS[agent].create, { nodeId: nodeSnap, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      if (!currentForm()) return;
      if (j && j.ok && j.id) {
        closeModal('newChatModal'); toast('已创建新会话');
        showArchived = false; syncArchUI();
        await jumpToSession(nodeSnap,agent,j.id);
      } else hint.textContent=j?.error || '创建失败，请检查项目或目录。';
    } catch (e) { if (currentForm()) hint.textContent='暂未确认创建结果，请先核对会话列表。'; }
    finally { if(formSeq===newChatReqSeq) btn.disabled = false; btn.textContent = '创建会话'; }
  };

  window.jumpToSession = async function (nodeId, tab, sid) {
    if (!sid || !validTargetNode(nodeId || curNode) || !Object.hasOwn(AGENTS, tab)) return;
    closeModal('cmdPalette');
    webMode = false;
    const targetNode = nodeId || curNode;
    const targetTab = (tab && AGENTS[tab]) ? tab : curTab;
    const nodeChanged = targetNode !== curNode;
    const tabChanged = targetTab !== curTab;
    if (nodeChanged) {
      performNodeSwitch(targetNode, { targetTab, skipHistoryPush: true, skipAutoFetch: true });
    } else if (tabChanged) {
      releaseEditingQueueBeforeLeave();
      closeSse({ silent: true });
      cur = '';
      curTab = targetTab;
      document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
      document.getElementById('tab-' + curTab).classList.add('active');
    }
    const epochSnap = nodeEpoch;
    if (nodeChanged || tabChanged) {
      loadQuota();
      ensureModelCatalog(curNode, curTab);
    }
    if (nodeChanged) checkAllHealth({ respectCooldown: true, preferTab: curTab });
    const selected = selectSession(sid, { fromAction: true });
    const existingJump = getSessionBucket(curTab, curNode, false);
    if (!existingJump || !existingJump.all || !existingJump.all.some((x) => x.id === sid)) {
      await loadList({ tab: curTab, nodeId: curNode, force: !existingJump, fresh: !!existingJump && curNode !== 'local', priority: 'high' });
    }
    if (epochSnap !== nodeEpoch || curNode !== targetNode || curTab !== targetTab || cur !== sid) return;
    ensureActiveGroupExpanded();
    renderGroups();
    return selected;
  };

  window.openUpdateModal = function () { if (window.BridgeUpdater) BridgeUpdater.openModal(); else openModal('updateModal'); };

  let cmdLookupTimer, cmdLookupCtl;
  window.openCmdPalette = function (within=false) {
    BridgeFlow.searchWithin(within===true && cur && !webMode);
    openModal('cmdPalette'); const inp = document.getElementById('cmdInput'); if (inp) { inp.value = ''; inp.focus(); } renderCmdPalette(); };
  window.renderCmdPalette = function () {
    const q = ((document.getElementById('cmdInput') || {}).value || '').trim().toLowerCase();
    const list = document.getElementById('cmdList');
    if (!list) return;
    clearTimeout(cmdLookupTimer); cmdLookupCtl?.abort();
    list.querySelector('#flowMatches')?.remove();
    if (window.BridgeFlow?.search(q,list)) return;
    const launchCmds = getInstalledAgents().reduce((acc, t) => {
      const st = getClientState(t, curNode);
      if (st.probed && !st.clientRunning && st.canLaunch) {
        acc.push({
          icon: agentBrandLogo(t),
          label: `启动 ${AGENTS[t].name} 客户端`,
          sub: 'Launch Client',
          fn: () => { closeModal('cmdPalette'); launchAgentClient(t); },
        });
      }
      return acc;
    }, []);
    const cmds = [
      ...launchCmds,
      ...(cur || webMode ? [{ icon: UI.icon('list', { size: 14 }), label: '返回会话列表', sub: 'Navigation', fn: () => { closeModal('cmdPalette'); backToList({ direct: true }); } }] : []),
      ...(!isMobile() ? [{
        icon: UI.icon(document.body.classList.contains('side-collapsed') ? 'panelLeftOpen' : 'panelLeftClose', { size: 14 }),
        label: document.body.classList.contains('side-collapsed') ? '展开侧边栏' : '收起侧边栏',
        sub: 'Ctrl+B',
        fn: () => { closeModal('cmdPalette'); toggleSidebarCollapsed(); },
      }] : []),
      { icon: ICON_GRID, label: '应用', sub: 'Action', fn: () => { closeModal('cmdPalette'); openWebMounts(); } },
      { icon: ICON_REFRESH, label: '检查更新与版本管理', sub: 'Action', fn: () => { closeModal('cmdPalette'); openUpdateModal(); } },
      { icon: ICON_NEW_CHAT, label: '新建会话', sub: 'Action', fn: () => { closeModal('cmdPalette'); openNewChatModal(); } },
      { icon: ICON_BELL, label: '通知设置', sub: 'Action', fn: () => { closeModal('cmdPalette'); openEventsModal('notify'); } },
      { icon: ICON_FOLDER, label: '打开工作区变更 / 产物', sub: 'Action', fn: () => { closeModal('cmdPalette'); toggleWsDrawer(true); } },
      { icon: ICON_ARCHIVE, label: showArchived ? '返回常规会话列表' : '查看已归档会话', sub: 'Action', fn: () => { closeModal('cmdPalette'); toggleArchivedFilter(); } },
      { icon: ICON_MOON, label: '切换浅色 / 深色主题', sub: 'Action', fn: () => { closeModal('cmdPalette'); toggleTheme(); } },
    ];
    const items = [];
    cmds.forEach((c) => { if (!q || c.label.toLowerCase().includes(q)) items.push(c); });
    if (window.BridgeMounts) {
      BridgeMounts.getAllMountsForCmd().forEach((wm) => {
        const m = wm.mount;
        const hay = `${m.name || ''} ${m.url || ''} ${m.group || ''} ${wm.nodeName || ''} ${m.id}`.toLowerCase();
        if (!q || hay.includes(q)) {
          items.push({
            icon: ICON_GRID,
            label: m.name || m.id,
            sub: `${wm.nodeName} · ${m.url}`,
            fn: () => {
              closeModal('cmdPalette');
              if (BridgeMounts.needsOwnTab(m)) BridgeMounts.openCardExternal(wm.nodeId, m.id);
              else openWebMounts(wm.nodeId, m.id);
            },
          });
        }
      });
    }
    const node = curNode, tab = curTab, sid = cur, ws = curWsPath;
    const nodes = getSwitchableNodes();
    const keys = new Set();
    const include = (n, t, sessions) => {
      for (const s of sessions || []) {
        const key = JSON.stringify([n.id,t,s.id]);
        const hay = [n.name, s.title, s.project, t].join(' ').toLowerCase();
        if (keys.has(key) || (q && !hay.includes(q))) continue;
        keys.add(key);
        items.push({
          label: s.title || s.id, sub: [n.name, AGENTS[t].name, s.project].filter(Boolean).join(' · '),
          fn: () => jumpToSession(n.id,t,s.id),
        });
      }
    };
    for (const n of nodes) {
      if (!q || [n.name, n.id, nodeSelLabel(n)].join(' ').toLowerCase().includes(q)) {
        items.push({ label: nodeSelLabel(n), icon: UI.icon('home'), sub: '切换设备',
          fn: () => { closeModal('cmdPalette'); switchNode(n.id); } });
      }
      for (const t of Object.keys(AGENTS)) include(n, t, getSessionBucket(t, n.id, false)?.all);
    }
    clearTimeout(cmdLookupTimer);
    cmdLookupCtl?.abort();
    cmdLookupCtl = new AbortController();
    const signal = cmdLookupCtl.signal;
    const active = () => !signal.aborted && node === curNode && tab === curTab && sid === cur &&
      document.getElementById('cmdPalette')?.classList.contains('on');
    function paint() {
      const results = list.querySelector('#flowMatches');
      list.innerHTML = items.length
        ? items.slice(0, 60).map((it, i) => UI.menuItem({ variant:'pop', iconHtml:it.icon || '', label:it.label, sub:it.sub, attrs:'data-ci="' + i + '"' })).join('')
        : UI.emptyState({ title:'无匹配项' });
      list.querySelectorAll('.pop-item').forEach((btn, i) => { btn.onclick = items[i].fn; });
      if (results) list.append(results);
    }
    if (q) {
      for (const n of nodes) {
        if (n.id === node || window.BridgeRemote?.isOffline(n.id)) continue;
        const entry = { label: '在 ' + nodeSelLabel(n) + ' 搜索', sub:'仅查询远端会话与项目', icon:UI.icon('search') };
        entry.fn = async () => {
          if (!active() || entry.busy) return;
          entry.busy = true; entry.sub = '正在查找…'; paint();
          let success = false;
          for (const t of Object.keys(AGENTS)) {
            if (!active()) return;
            try {
              const j = await api(AGENTS[t].sessions(false, '', true), { nodeId:n.id, signal, priority:'low' });
              if (!active()) return;
              if (j.ok && Array.isArray(j.sessions)) { success = true; include(n, t, j.sessions); }
            } catch (_) {}
          }
          entry.busy = false;
          entry.sub = success ? '远端会话已查找' : '暂时无法查询，点击重试';
          if (active()) paint();
        };
        items.unshift(entry);
      }
      if (ws && sid && !window.BridgeRemote?.isOffline(node)) {
        cmdLookupTimer = setTimeout(async () => {
          if (!active()) return;
          try {
            const query = new URLSearchParams({ws,q,limit:'6'});
            const data = await api('/api/fs/files?' + query, { nodeId:node, signal, priority:'low' });
            if (!active() || !data.ok || !Array.isArray(data.files)) return;
            for (const file of data.files.slice(0,6)) items.unshift({ label:file, icon:UI.icon('file'),
              sub:nodeSelLabel(nodes.find(n => n.id === node)) + ' · 当前项目文件',
              fn: () => { closeModal('cmdPalette'); openLocalFileLink(file,{nodeId:node,agent:tab,cid:sid,ws}); } });
            if (data.files.length) paint();
          } catch (_) {}
        }, 350);
      }
    }
    paint();
  };

  function syncMobileBottomNav() {
    const nav = document.getElementById('mobileBottomNav');
    if (!nav) return;
    const page = webMode ? 'apps' : 'chats';
    window.BridgeWorkbench.sync();
    for (const button of nav.querySelectorAll('[data-nav-page]')) {
      if (button.dataset.navPage === page) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
    const chatsBtn = nav.querySelector('[data-nav-page="chats"]');
    if (chatsBtn) {
      const backLabel = webMode && cur ? '回到上次会话' : (cur || webMode || wsDrawerOpen) ? '返回会话列表' : '对话';
      chatsBtn.title = backLabel;
      chatsBtn.setAttribute('aria-label', backLabel);
    }
    const sheetOpen = mobileSheetKind === 'more' && document.getElementById('mobileSheet')?.classList.contains('on');
    const expanded = String(Boolean(sheetOpen));
    nav.querySelector('[data-nav-page="actions"]')?.setAttribute('aria-expanded', expanded);
    document.getElementById('webViewerActionsBtn')?.setAttribute('aria-expanded', expanded);
  }

  function initMobileBottomNav() {
    document.getElementById('nodeSel')?.insertAdjacentHTML('afterend',
      UI.iconButton({ id:'rmSearch', icon:'search', title:'搜索设备、会话与文件', onclick:'openCmdPalette()' }));
    const nav = document.getElementById('mobileBottomNav');
    if (!nav) return;
    nav.innerHTML = [
      { id: 'chats', label: '对话', icon: 'quote' },
      { id: 'apps', label: '应用', icon: 'grid' },
      { id: 'actions', label: '操作', icon: 'sliders', dialogId: 'mobileSheet' },
    ].map(UI.bottomNavItem).join('');
    document.getElementById('webViewerMoreBtn')?.insertAdjacentHTML('afterend', UI.iconButton({
      id: 'webViewerActionsBtn',
      size: 'sm',
      className: 'mobile-only-btn',
      icon: 'sliders',
      title: '应用操作',
      attrs: 'aria-haspopup="dialog" aria-controls="mobileSheet" aria-expanded="false"',
      onclick: 'openMobileSheet(this)',
    }));
    syncMobileBottomNav();
    nav.addEventListener('click', (event) => {
      const button = event.target.closest('[data-nav-page]');
      if (!button) return;
      closePopMenus();
      switch (button.dataset.navPage) {
        case 'chats':
          if (wsDrawerOpen) toggleWsDrawer(false);
          else if (webMode) resumeChat();
          else if (cur && isMobile()) backToList({ direct: true });
          else document.getElementById('sideList').scrollTop = 0;
          break;
        case 'apps':
          if (webMode && !parseHash().mountId) return;
          if (webMode) BridgeMounts.showHome(true);
          else openWebMounts();
          break;
        case 'actions':
          openMobileSheet(button);
          break;
      }
    });
  }

  window.openMobileSheet = function (trigger = document.activeElement) {
    const sheet = document.getElementById('mobileSheet');
    const body = document.getElementById('mobileSheetBody');
    if (!sheet || !body) return;
    if (!sheet.classList.contains('on') || mobileSheetKind !== 'more') mobileActionsTrigger = trigger;
    mobileSheetKind = 'more';
    sheet.dataset.kind = 'actions';
    sheet.setAttribute('aria-label', '操作');
    let html = '<div class="mobile-action-heading"><div class="ab-sheet-title">操作</div>' +
      UI.iconButton({ icon: 'close', title: '关闭操作', onclick: "closeSheet('mobileSheet')" }) + '</div>';
    if (webMode && window.BridgeMounts) {
      html += `<div class="mobile-app-actions">${BridgeMounts.renderMoreActions()}</div>` + UI.menuDivider();
    }
    body.innerHTML = html + (webMode && document.body.dataset.webView==='viewer' ? '' : renderSideMorePopHtml(true));
    body.querySelector('.mobile-app-actions')?.addEventListener('click', (event) => {
      if (event.target.closest('button:not(:disabled)')) closeSheet('mobileSheet');
    }, true);
    openTrackedSheet('mobileSheet');
    syncMobileBottomNav();
    body.querySelector('button:not(:disabled)')?.focus({ preventScroll: true });
  };

  window.openModal = (id) => {
    openMobileLayer(id);
    UI.modal.open(id);
  };
  window.closeModal = (id) => {
    const wasOpen = document.getElementById(id)?.classList.contains('on');
    if (wasOpen && id === 'filePreviewModal') {
      document.querySelectorAll('#filePreviewModal audio,#filePreviewModal video').forEach(m => { m._previewSrc = m.getAttribute('src'); });
    }
    UI.modal.close(id);
    if (wasOpen) finishMobileLayer(id);
  };
  window.closeSheet = (id) => {
    const sheet = document.getElementById(id);
    if (!sheet?.classList.contains('on')) return;
    const returnFocus = id === 'mobileSheet' && mobileSheetKind === 'more' && sheet.contains(document.activeElement);
    UI.sheet.close(id);
    finishMobileLayer(id);
    if (id !== 'mobileSheet') return;
    syncMobileBottomNav();
    if (returnFocus) mobileActionsTrigger?.focus({ preventScroll: true });
    mobileActionsTrigger = null;
  };
  // All image entry points, including attachment thumbnails and preview links, share one history layer.
  const { open:showImage, close:hideImage } = UI.lightbox;
  let lastLightbox;
  UI.lightbox.open = (src,opt) => {
    if (!src) return;
    lastLightbox = [src,opt];
    openMobileLayer('imgLightbox');
    showImage(src,opt);
  };
  UI.lightbox.close = () => {
    hideImage();
    finishMobileLayer('imgLightbox');
  };
  window.openLightbox = function (src, opt) {
    const o = Object.assign({}, opt || {});
    if (!o.downloadUrl && src) o.downloadUrl = src;
    if (!o.onCopy && (o.rawPath || src)) {
      const sourceKey = getSessionDraftKey();
      o.onCopy = () => sourceKey === getSessionDraftKey() && copyPlainText(o.rawPath || src, o.rawPath ? '已复制图片路径' : '已复制图片链接');
    }
    UI.lightbox.open(src, o);
  };
  window.openAttLightbox = function (ev, el) {
    if (ev && (ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.button === 1)) {
      return true;
    }
    if (ev && ev.preventDefault) ev.preventDefault();
    if (!el) return false;
    const src = el.dataset.attSrc || el.getAttribute('src') || el.getAttribute('href') || '';
    const name = el.dataset.attName || el.getAttribute('alt') || '预览图';
    const rawPath = el.dataset.attPath || '';
    const dl = el.dataset.attDl || el.getAttribute('href') || src;
    if (src) window.openLightbox(src, { name, rawPath, downloadUrl: dl });
    return false;
  };
  window.toggleSidebarCollapsed = function (force) {
    const sb = document.getElementById('sidebar');
    if (!sb) return;
    const col = typeof force === 'boolean' ? force : !sb.classList.contains('collapsed');
    sb.classList.toggle('collapsed', col);
    document.body.classList.toggle('side-collapsed', col);
    try { localStorage.setItem('ab_side_collapsed', col ? '1' : '0'); } catch (e) {}
  };
  window.manualRefresh = async function () {
    const b2 = document.getElementById('remoteSignal');
    if (b2) b2.classList.add('spinning');
    try {
      await Promise.all([
        checkAllHealth({ force: true }),
        loadList({ silent: true, force: true, fresh: curNode !== 'local', bypassCooldown: true, priority: 'high' }),
        loadAllVisibleQuotas(true),
        cur ? loadConv(cur, { silent: false, forceRefresh: true }) : Promise.resolve(),
      ]);
      toast('已刷新');
    } finally { setTimeout(() => { if (b2) b2.classList.remove('spinning'); }, 350); }
  };

  // Export clean shared API to BridgeCards & BridgeWebhooks
  window.BridgeApp = {
    agentBrandLogo, esc, md, api, nodePath, toast, copyPlainText, switchNode, loadList, checkAllHealth, loadQuota,
    launchAgentClient, queueDeliveryNotice,
    jumpToSession, latest, nextPage, historyJump: t => readPage('jump', t),
    flowContext: () => ({node:curNode,agent:curTab,sid:cur,ws:curWsPath,project:curProjectName,
      live:curLive,web:webMode,past:!!historyPage,messages:historyPage?.messages || msgData}),
    flowFold: (n,t,id,expanded)=>{if(['pinned','none'].includes(id)||String(id).startsWith('p_')) gs(t,n)[id]=expanded;},
    flowSeen: (n,t,id,ts) => {const k=readKey(id,t,n); if (ts > (readMap[k] || 0)) { readMap[k]=ts; saveRead(); }},
    flowStatus: (nodeId,tab,id)=>api(buildTranscriptUrl(tab,id,1,'&fresh=1'),{nodeId,cache:'no-store'}),
    stopPath: agent=>AGENTS[agent].stop,
    refreshInboxList: () => isSideHoldActive() ? scheduleDeferredRenderGroups() : renderGroups(),
    syncInboxCards: renderInteractiveHost,
    getPendingDeliveries: () => outboxCache.map(normalizeOutbox),
    getInboxBucket: (n, a) => getSessionBucket(a, n, false),
    getInboxLive: (n, a, s) => n === curNode && a === curTab ? effectiveSessionLive(s) : s.live,
    getInboxListUrl: (a, ver) => AGENTS[a].sessions(false, ver || '', false),
    cacheInboxList: (n, a, j) => applySessionPayloadToCache(n, a, false, j.sessions, j.projects || [],
      { ver:j.ver, mirrored:j.mirrored }),
    isSessionRunningState, isMobile,
    getCurTab: () => curTab,
    getCurId: () => cur,
    getSessionTitle: (tab, id) => getSessionBucket(tab, curNode, false)?.all?.find(s => s.id === id)?.title,
    getNodeList: () => nodeList,
    getCurNode: () => curNode,
    syncWebHash,
    openWebMounts,
    reloadCurrent: () => cur && loadConv(cur, { silent: false, forceRefresh: true }),
    reloadCurrentSilent: () => cur && loadConv(cur, { silent: true, forceRefresh: true }),
    onRecoverPending: (agent, sid, action) => {
      const k = queueSessionBusyKey(curNode, agent || curTab, sid);
      recoverBusyByKey.set(k, action || 'continue');
      if (sid && sid === cur) renderQueuedTray({ skipHostSync: true });
    },
    onRecoverSettled: (agent, sid, action, j) => {
      const tabVal = agent || curTab;
      const k = queueSessionBusyKey(curNode, tabVal, sid);
      recoverBusyByKey.delete(k);
      if (sid && sid === cur && tabVal === curTab) {
        if (action === 'dismiss' && j && j.ok) {
          curInterruptedInfo = null;
          window.curInterruptedReason = '';
          if (curLive === 'interrupted') curLive = 'idle';
        }
        applyQueueSyncFromResponse(curNode, tabVal, sid, j);
        renderQueuedTray({ skipHostSync: true });
        renderInteractiveHost();
      }
    },
    onRecoverStarted: (sid, action, j) => {
      if (sid && sid === cur) {
        if (queueDeliveryNotice(j)) {
          curSendErr = null;
          applyQueuedDelivery(j, sid);
          return;
        }
        if (j && Array.isArray(j.queuedMessages)) curQueuedMsgs = preservePendingQueue(j.queuedMessages);
        if (j && typeof j.queuePaused === 'boolean') curQueuePaused = j.queuePaused;
        queueMutVer++;
        syncHotTranscriptQueue(curNode, curTab, sid, curQueuedMsgs, curQueuePaused);
        const dItem = j && (j.dispatchedItem || (j.dispatched ? j.item : null));
        if (dItem) {
          const dTxt = String((dItem.rawText != null && dItem.rawText !== '') ? dItem.rawText : ((dItem.text != null ? dItem.text : dItem.content) || ''));
          const dAtts = Array.isArray(dItem.attMetas) ? dItem.attMetas : [];
          const dQid = String(dItem.id || '');
          const dMid = dItem.mid || ('recq_' + (dQid || Date.now()));
          if ((dTxt || dAtts.length) && !pendingMsgs.some((p) => p.mid === dMid || (dQid && p.qid === dQid) || (samePending(p, sid) && p.rawText === dTxt && (Date.now() - p.ts) < 20000))) {
            pendingMsgs.push({ node: curNode, tab: curTab, mid: dMid, qid: dQid, cid: sid, text: dTxt || '（已添加附件）', rawText: dTxt, attachments: dAtts, ts: Date.now(), done: true });
            renderMsgs();
            scrollToBottom(true);
          }
        }
        if (!(j && j.empty && !j.alreadyRunning)) {
          curLive = 'running';
          curLiveSource = 'bridge';
        } else {
          curLive = 'idle';
        }
        clearTurnPlanTransientState(sid);
        curInterruptedInfo = null;
        window.curInterruptedReason = '';
        curSendErr = null;
        resetSseBackoff();
        updateStopAndLiveUI();
        renderQueuedTray({ skipHostSync: true });
        renderInteractiveHost();
        if (curLive === 'running') syncSseStream();
      }
    },
    addComposerContextChip,
    addFileRef: (fp) => addComposerContextChip({ kind: 'file', path: fp }),
    openLocalFileLink,
    focusComposerWith: (txt) => insertIntoComposer(txt),
    onPlanApproved: () => { curSessionMode = curTab === 'workbuddy' ? 'craft' : 'default'; updateModeTogglePill(); },
    isWeakNetwork: () => isWeakNetwork(),
  };

  // ---------- 18. Polling & DOM Events Boot ----------
  let tickCount = 0;
  async function silentPollTick() {
    if (document.hidden) return;
    tickCount++;
    if (cur && ((curLive === 'running' && !sseSource) || tickCount % 2 === 0)) loadConv(cur, { silent: true });
    if (hasActiveChat() && (activeChatFetchCount > 0 || isWeakNetwork())) {
      if (tickCount % 4 === 0) loadList({ silent: true });
      if (tickCount % 6 === 0) checkAdminStatus();
      return;
    }
    if ((!hasActiveChat() && hasRunningInTab(curTab)) || tickCount % 2 === 0) loadList({ silent: true });
    if (tickCount % 4 === 0) checkAdminStatus();
    if (tickCount % 5 === 0) {
      getInstalledAgents().filter((t) => t !== curTab).forEach((t) => loadList({ tab: t, silent: true }));
      checkAllHealth({ respectCooldown: true });
    }
  }

  function isComposerFocused() {
    const ae = document.activeElement;
    return !!(ae && ae.id === 'inp');
  }

  function isTextInputFocused() {
    const ae = document.activeElement;
    if (!ae) return false;
    const tag = ae.tagName;
    return tag === 'TEXTAREA' || tag === 'INPUT' || !!ae.isContentEditable;
  }

  function syncMobileViewport() {
    if (!isMobile()) {
      document.documentElement.style.removeProperty('--vvh');
      document.documentElement.style.removeProperty('--vvt');
      document.body.classList.remove('kb-open');
      lastVvHeight = window.innerHeight || 0;
      return;
    }
    const vv = window.visualViewport;
    const vvh = Math.max(200, Math.round(vv ? vv.height : window.innerHeight));
    const vvt = Math.max(0, Math.round(vv ? vv.offsetTop : 0));
    const vvw = Math.round(vv ? vv.width : window.innerWidth);
    if (Math.abs(vvw - lastVvWidth) > 40) {
      mobileBaseHeight = vvh;
      lastVvWidth = vvw;
    }
    if (!isTextInputFocused() && (vvh > mobileBaseHeight || vvh >= window.innerHeight - 20)) {
      mobileBaseHeight = Math.max(mobileBaseHeight, vvh, window.innerHeight);
    }
    const kbH = Math.max(window.innerHeight - vvh - vvt, mobileBaseHeight - vvh);
    const kbOpen = kbH > 105;
    const effVvt = kbOpen ? vvt : 0;
    document.documentElement.style.setProperty('--vvh', vvh + 'px');
    document.documentElement.style.setProperty('--vvt', effVvt + 'px');
    document.body.classList.toggle('kb-open', kbOpen);
    if (window.scrollY !== 0) {
      window.scrollTo(0, 0);
    }

    if (cur && !webMode) {
      const scroller = document.getElementById('msgScroll');
      if (scroller) {
        const curSh = scroller.clientHeight;
        const dh = (lastScrollerHeight > 0 ? lastScrollerHeight - curSh : 0) || (lastVvHeight - vvh);
        if (dh > 2 && curSh > 0) {
          const wasNearBottom = (scroller.scrollHeight - scroller.scrollTop - (curSh + dh)) < 140;
          if (isComposerFocused() || Date.now() < kbPinBottomUntil || wasNearBottom) {
            scrollToBottom(false);
          } else {
            scroller.scrollTop += dh;
          }
        } else if (Date.now() < kbPinBottomUntil && isComposerFocused()) {
          scrollToBottom(false);
        }
        lastScrollerHeight = curSh;
      }
      updateScrollBottomBtn();
    }
    lastVvHeight = vvh;
  }

  function scheduleMobileComposerBottomPin() {
    if (!isMobile() || !cur || webMode) return;
    kbPinBottomUntil = Date.now() + 550;
    const pinNow = () => {
      syncMobileViewport();
      if (isMobile() && cur && !webMode) scrollToBottom(false);
    };
    pinNow();
    requestAnimationFrame(() => {
      if (isComposerFocused() && Date.now() <= kbPinBottomUntil) pinNow();
    });
    [80, 180, 320].forEach((ms) => {
      setTimeout(() => {
        if (isComposerFocused() && Date.now() <= kbPinBottomUntil) pinNow();
      }, ms);
    });
  }

  function initGlobalTooltips() {
    if (window.ABUI) ABUI.tooltip.init();
  }

  window.addEventListener('DOMContentLoaded', async () => {
    window.BridgeRemote?.init({
      loadNodes, saveDraft, syncComposerActionBtn, isWeakNetwork,
      getContext: () => ({
        node: curNode, tab: curTab, sid: cur, live: curLive, running: isSessionRunningState(curLive),
        owner: typeof executionState === 'function' ? executionState().owner : curLiveSource,
        activity: curLastActivityTs, ws: curWsPath, queued: curQueuedMsgs.length, web: webMode,
      }),
      getOutputs: () => getCurrentTurnModelMsgs(historyPage?.messages || msgData).map(m => m.text || m.content || '').join('\n'),
      restore: () => {
        if (cur && !webMode) {
          resetSseBackoff();
          loadConv(cur, { silent: true, forceRefresh: true });
        }
        window.BridgeInbox?.refresh();
      },
    });
    initMobileBottomNav();
    BridgeWorkbench.init({getSwitchableNodes,nodeSelLabel,getInstalledAgents,getVisibleBarAgents,getClientState,
      getQuotaTooltipForTab,applyThemeUI,openTrackedSheet,closeMobileLayer,dismissMobileLayer,
      isArchived:()=>showArchived});
    bindSendOptions();
    for (const sheet of document.querySelectorAll('#mobileSheet, #msgActionSheet')) {
      let pressedBackdrop = false;
      sheet.addEventListener('pointerdown', (e) => { pressedBackdrop = e.target === sheet; });
      sheet.addEventListener('pointercancel', () => { pressedBackdrop = false; });
      sheet.addEventListener('click', (e) => {
        if (pressedBackdrop && e.target === sheet) closeSheet(sheet.id);
        pressedBackdrop = false;
      });
    }
    const emptyPaneEl = document.getElementById('emptyPane');
    if (emptyPaneEl && !defaultEmptyPaneHtml) defaultEmptyPaneHtml = emptyPaneEl.innerHTML;
    initQueuedTrayEvents();
    initGlobalTooltips();
    applyThemeUI();
    updateComposerHint();
    document.getElementById('msgScroll')?.addEventListener('scroll', updateScrollBottomBtn, { passive: true });

    const init = parseHash();
    if (init.web) {
      webMode = true;
      navDepth = 0;
      replaceNavState(buildWebHash(init.node, init.mountId));
      syncAgentTabsUI({ silentBoot: true });
      syncLayoutState();
    } else {
      if (init.node) { curNode = init.node; localStorage.setItem('bridge_node', curNode); }
      if (AGENTS[init.tab]) {
        curTab = init.tab;
        document.querySelectorAll('.agent-tab').forEach((x) => x.classList.remove('active'));
        document.getElementById('tab-' + curTab).classList.add('active');
      }
      cur = init.id || '';
      navDepth = 0;
      replaceNavState(buildHash(curTab, cur, curNode));
      syncAgentTabsUI({ silentBoot: true });
      syncLayoutState();
    }

    // Restore sidebar sizing & collapse
    const sb = document.getElementById('sidebar');
    try {
      const savedW = Number(localStorage.getItem('ab_side_w') || 0);
      if (sb && savedW >= 292 && savedW <= 560 && !isMobile()) { sb.style.width = savedW + 'px'; sb.style.flex = `0 0 ${savedW}px`; }
      if (localStorage.getItem('ab_side_collapsed') === '1' && !isMobile()) toggleSidebarCollapsed(true);
    } catch (e) {}

    const handle = document.getElementById('sideResize');
    if (handle && sb) {
      handle.addEventListener('mousedown', (e) => {
        e.preventDefault(); sb.classList.add('resizing'); handle.classList.add('active');
        const onMove = (ev) => { const w = Math.max(292, Math.min(540, ev.clientX)); sb.style.width = w + 'px'; sb.style.flex = `0 0 ${w}px`; };
        const onUp = () => {
          sb.classList.remove('resizing'); handle.classList.remove('active');
          window.removeEventListener('mousemove', onMove); window.removeEventListener('mouseup', onUp);
          try { localStorage.setItem('ab_side_w', String(sb.getBoundingClientRect().width)); } catch (err) {}
        };
        window.addEventListener('mousemove', onMove); window.addEventListener('mouseup', onUp);
      });
    }

    ['fileInpImg', 'fileInpCam', 'fileInpAny'].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.addEventListener('change', () => {
        if (el.dataset.target && el.dataset.target !== getSessionDraftKey()) toast('会话已切换，请重新选择文件');
        else uploadFiles(el.files);
        el.value = '';
      });
    });

    const inp = document.getElementById('inp');
    if (inp) {
      inp.addEventListener('focus', scheduleMobileComposerBottomPin);
      inp.addEventListener('click', () => {
        if (isMobile() && cur && !webMode && isComposerFocused()) {
          scheduleMobileComposerBottomPin();
        }
      });
      inp.addEventListener('input', () => { saveDraft(); handleAutocompleteInput(); });
      inp.addEventListener('paste', (e) => {
        const dt = e.clipboardData; if (!dt) return;
        const files = [];
        for (const it of (dt.items || [])) { if (it.kind === 'file') { const f = it.getAsFile(); if (f) files.push(f); } }
        if (files.length) { e.preventDefault(); uploadFiles(files); }
      });
      inp.addEventListener('keydown', (e) => {
        if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || inp.value || isEditingQueueActive() || pendingAtts.length || pendingContexts.length || getSessionUploads().length) return;
        if (e.key === 'ArrowUp' && e.altKey && !e.shiftKey && !e.ctrlKey && !e.metaKey && hasMutableQueuedMsgs()) {
          const lastQ = curQueuedMsgs.slice().reverse().find((x) => x && x.id && isBridgeQueueItem(x));
          if (lastQ && lastQ.id) {
            e.preventDefault();
            recallQueuedTurn(lastQ.id);
          }
          return;
        }
        if (e.key === 'ArrowUp' && !inp.value && !isCoarsePointer()) {
          try {
            const arr = JSON.parse(localStorage.getItem(historyKey()) || '[]');
            if (arr.length) { e.preventDefault(); histCursor = Math.min(arr.length - 1, histCursor + 1); inp.value = arr[histCursor]; autoGrow(inp); saveDraft(); }
          } catch (err) {}
        }
      });
    }

    // Drag & Drop files
    const ov = document.getElementById('dropOverlay');
    let dragDepth = 0, dropTarget = '';
    const isFileDrag = e => Array.from(e.dataTransfer?.types || []).includes('Files');
    const finishDrop = () => { dragDepth = 0; dropTarget = ''; ov?.classList.remove('on'); };
    if (ov) ov.innerHTML = [['attach', 'clip', '附到消息'], ['workspace', 'folder', '放入工作区'], ['ref', 'at', '引用已有文件']]
      .map(([key, icon, label]) => '<div data-file-action="' + key + '">' + UI.icon(icon, { size: 26 }) + label + '</div>').join('');
    document.addEventListener('dragenter', e => {
      if (!cur || webMode || !isFileDrag(e)) return;
      if (!dragDepth++) {
        dropTarget = getSessionDraftKey();
        ov?.classList.add('on');
      }
    });
    document.addEventListener('dragover', e => {
      if (!isFileDrag(e)) return;
      e.preventDefault();
      const active = e.target.closest?.('[data-file-action]')?.dataset.fileAction || 'attach';
      for (const el of ov?.children || []) el.classList.toggle('over', el.dataset.fileAction === active);
    });
    document.addEventListener('dragleave', e => { if (isFileDrag(e) && --dragDepth <= 0) finishDrop(); });
    document.addEventListener('dragend', finishDrop);
    document.addEventListener('drop', e => {
      const target = dropTarget;
      finishDrop();
      if (!e.dataTransfer?.files.length) return;
      e.preventDefault();
      if (target && target !== getSessionDraftKey()) { toast('会话已切换，请重新选择文件'); return; }
      onFileTarget(e.target.closest?.('[data-file-action]')?.dataset.fileAction || 'attach', Array.from(e.dataTransfer.files));
    });

    document.addEventListener('click', (e) => {
      const t = e.target;
      if (!t || !t.closest) { closePopMenus(); return; }
      if (!t.closest('#nodePop') && !t.closest('#nodeSel')) {
        document.getElementById('nodePop')?.classList.remove('on');
        document.getElementById('nodeSel')?.classList.remove('open');
      }
      if (!t.closest('#sideMorePop') && !t.closest('#sideMoreBtn')) {
        document.getElementById('sideMorePop')?.classList.remove('on');
        document.getElementById('sideMoreBtn')?.classList.remove('open');
      }
      if (!t.closest('#attMenu') && !t.closest('#attBtn')) {
        document.getElementById('attMenu')?.classList.remove('on');
        document.getElementById('attBtn')?.classList.remove('open');
      }
      if (!t.closest('#modePop') && !t.closest('#compModeBtn')) {
        document.getElementById('modePop')?.classList.remove('on');
        document.getElementById('compModeBtn')?.classList.remove('open');
      }
      if (!t.closest('#slashPop') && !t.closest('#inp') && !t.closest('#attMenu')) {
        document.getElementById('slashPop')?.classList.remove('on');
      }
      if (!t.closest('#modelPop') && !t.closest('#hdrModelBtn')) {
        document.getElementById('modelPop')?.classList.remove('on');
        document.getElementById('hdrModelBtn')?.classList.remove('open');
      }
      if (!t.closest('#chatMorePop') && !t.closest('#moreBtn')) {
        document.getElementById('chatMorePop')?.classList.remove('on');
        document.getElementById('moreBtn')?.classList.remove('open');
      }
      if (!t.closest('#webHomeMorePop') && !t.closest('#webHomeMoreBtn') && !t.closest('#webViewerMorePop') && !t.closest('#webViewerMoreBtn') && !t.closest('#webCardMorePop') && !t.closest('.web-card-more')) {
        if (window.BridgeMounts && BridgeMounts.closeMenus) BridgeMounts.closeMenus();
      }
      const convLink = t.closest('a.ab-conv-link[data-conv-id]');
      if (convLink) {
        e.preventDefault();
        e.stopPropagation();
        const cidTarget = convLink.dataset.convId;
        if (cidTarget) {
          closeModal('filePreviewModal');
          jumpToSession(convLink.closest('#splitMsgs')?.dataset.splitNode || curNode, 'agy', cidTarget);
        }
        return;
      }
      const localLink = t.closest('a[data-local-href]');
      if (localLink) {
        e.preventDefault();
        e.stopPropagation();
        const splitBox = localLink.closest('#splitMsgs');
        const localCtx = splitBox
          ? {
              nodeId: splitBox.dataset.splitNode || curNode,
              agent: splitBox.dataset.splitTab || curTab,
              cid: splitBox.dataset.splitId || cur,
              ws: splitBox.dataset.splitWs || '',
              baseFile: localLink.dataset.localBase || '',
            }
          : { baseFile: localLink.dataset.localBase || '' };
        openLocalFileLink(localLink.dataset.localHref, localCtx);
        return;
      }
      const inlineImg = t.closest('img.md-inline-img');
      if (inlineImg && !inlineImg.classList.contains('is-broken')) {
        e.preventDefault();
        e.stopPropagation();
        const ref = inlineImg.dataset.localRef || '';
        if (ref) {
          const parsed = parseClientLocalTarget(ref);
          const src = inlineImg.currentSrc || inlineImg.src;
          const dl = src + (src.includes('?') ? '&' : '?') + 'download=1';
          const sourceKey = getSessionDraftKey();
          UI.lightbox.open(src, {
            name: parsed.name || '图片预览',
            rawPath: parsed.path || ref,
            downloadUrl: dl,
            onCopy: () => sourceKey === getSessionDraftKey() && copyPlainText(parsed.path || ref, '已复制路径'),
            onRef: () => {
              if (sourceKey !== getSessionDraftKey()) return;
              addComposerContextChip({ kind: 'file', path: parsed.path || parsed.cleanPath || ref });
              toast('已添加引用芯片');
            },
          });
        } else if (inlineImg.src) {
          UI.lightbox.open(inlineImg.src);
        }
      }
    });

    window.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openCmdPalette(); }
      else if ((e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === 'b') {
        if (e.target && e.target.closest && e.target.closest('input, textarea, select, [contenteditable]')) return;
        if (!isMobile()) {
          e.preventDefault();
          toggleSidebarCollapsed();
        } else if (cur || webMode || wsDrawerOpen) {
          e.preventDefault();
          if (wsDrawerOpen) toggleWsDrawer(false);
          else backToList({ direct: true });
        }
      } else if (e.key === 'Escape') {
        if (e.defaultPrevented) return;
        if (!history.state?.layer && !document.querySelector('.dd-menu.on,.pop-menu.on,.ab-modal.on,.ab-sheet.on') && document.getElementById('splitPane').classList.contains('on')) { toggleSplitPane(false); return; }
        if (document.getElementById('uploadDialog')?.classList.contains('on')) {
          closeModal('uploadDialog');
          return;
        }
        if (UI.lightbox && UI.lightbox.isOpen && UI.lightbox.isOpen()) {
          UI.lightbox.close();
          return;
        }
        if ((isMobile() || history.state?.layer) && dismissMobileLayer()) {
          e.preventDefault();
          return;
        }
        closePopMenus();
        ['cmdPalette', 'newChatModal', 'queueModal', 'codeFullModal', 'filePreviewModal', 'eventsModal', 'webMountModal', 'updateModal', 'remotePanel', 'inboxModal', 'flowPanel'].forEach(closeModal);
        closeSheet('msgActionSheet'); closeSheet('mobileSheet');
        if (webMode && window.BridgeMounts && BridgeMounts.isFullscreen()) BridgeMounts.toggleFullscreen(false);
      }
    }, true);

    // Long-press (mobile) & Right-click (PC) Pin/Archive menu
    const sideList = document.getElementById('sideList');
    if (sideList) {
      let startX = 0, startY = 0;
      const endSideTouch = () => {
        sideTouchActive = false;
        lastSideTouchTs = Date.now();
        cancelSideLongPress();
      };
      sideList.addEventListener('touchstart', (e) => {
        cancelSideLongPress();
        if (e.touches && e.touches.length > 1) {
          sideTouchActive = false;
          return;
        }
        const item = e.target && e.target.closest ? e.target.closest('.session-item[data-sid]') : null;
        const t = e.touches && e.touches[0];
        if (!item || !t || (e.target.closest && e.target.closest('button:not(.s-open)'))) {
          sideTouchActive = false;
          return;
        }
        sideTouchActive = true;
        sideTouchStartTs = Date.now();
        lastSideTouchTs = sideTouchStartTs;
        sidePressEl = item; startX = t.clientX; startY = t.clientY;
        item.classList.add('pressing');
        const sid = item.dataset.sid;
        item.addEventListener('touchend', endSideTouch, { once: true, passive: true });
        item.addEventListener('touchcancel', endSideTouch, { once: true, passive: true });
        sideLpTimer = setTimeout(() => {
          sideLpTimer = null;
          if (sidePressEl) { sidePressEl.classList.remove('pressing'); sidePressEl = null; }
          if (!sideTouchActive || !item.isConnected || (isMobile() && (cur || webMode || document.body.getAttribute('data-view') !== 'list'))) {
            return;
          }
          window._abSuppressSessionClickUntil = Date.now() + 700;
          if (navigator.vibrate) try { navigator.vibrate(15); } catch (err) {}
          openSessionActionSheet(sid);
        }, 550);
      }, { passive: true });
      sideList.addEventListener('touchmove', (e) => {
        if (!sideLpTimer) return;
        const t = e.touches && e.touches[0];
        if (!t || Math.hypot(t.clientX - startX, t.clientY - startY) > 8) cancelSideLongPress();
      }, { passive: true });
      sideList.addEventListener('touchend', endSideTouch, { passive: true });
      sideList.addEventListener('touchcancel', endSideTouch, { passive: true });
      sideList.addEventListener('scroll', () => {
        if (sideLpTimer) cancelSideLongPress();
      }, { passive: true });
      window.addEventListener('touchend', endSideTouch, { passive: true });
      window.addEventListener('touchcancel', endSideTouch, { passive: true });
      window.addEventListener('pointercancel', endSideTouch, { passive: true });
      sideList.addEventListener('contextmenu', (e) => {
        const gh = e.target && e.target.closest ? e.target.closest('.group-header[data-gkey]') : null;
        if (gh) {
          e.preventDefault();
          if ((e.pointerType && e.pointerType !== 'mouse') || isCoarsePointer() || Date.now() - lastSideTouchTs < 1200) return;
          openGroupActionSheet(gh.dataset.gkey, gh.dataset.glabel || '', gh.dataset.gtype || '');
          return;
        }
        const item = e.target && e.target.closest ? e.target.closest('.session-item[data-sid]') : null;
        if (!item) return;
        e.preventDefault();
        if ((e.pointerType && e.pointerType !== 'mouse') || isCoarsePointer() || Date.now() - lastSideTouchTs < 1200) {
          return;
        }
        cancelSideLongPress();
        openSessionActionSheet(item.dataset.sid);
      });

      // Unified PC-mouse & Mobile long-press (500ms) on .group-header to mark group all read
      let grpLpTimer = null;
      let grpPressEl = null;
      let grpStartX = 0;
      let grpStartY = 0;
      const cancelGrpLp = () => {
        grpHoldActive = false;
        if (grpLpTimer) {
          clearTimeout(grpLpTimer);
          grpLpTimer = null;
        }
        if (grpPressEl) {
          grpPressEl.classList.remove('pressing');
          grpPressEl = null;
        }
      };
      sideList.addEventListener('pointerdown', (e) => {
        cancelGrpLp();
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        const gh = e.target && e.target.closest ? e.target.closest('.group-header[data-gkey]') : null;
        if (!gh || (e.target.closest && e.target.closest('.group-acts, button'))) return;
        grpHoldActive = true;
        grpHoldStartTs = Date.now();
        grpPressEl = gh;
        grpStartX = e.clientX;
        grpStartY = e.clientY;
        gh.classList.add('pressing');
        const gkey = gh.dataset.gkey;
        const glabel = gh.dataset.glabel || '';
        grpLpTimer = setTimeout(() => {
          grpLpTimer = null;
          grpHoldActive = false;
          if (grpPressEl) { grpPressEl.classList.remove('pressing'); grpPressEl = null; }
          if (!gkey || !document.getElementById('sideList')) return;
          window._abSuppressGroupClickKey = gkey;
          window._abSuppressGroupClickUntil = Date.now() + 650;
          if (navigator.vibrate) try { navigator.vibrate(15); } catch (err) {}
          markGroupAllRead(gkey, glabel);
        }, 500);
      }, { passive: true });
      sideList.addEventListener('pointermove', (e) => {
        if (!grpLpTimer) return;
        if (Math.hypot(e.clientX - grpStartX, e.clientY - grpStartY) > 8) cancelGrpLp();
      }, { passive: true });
      sideList.addEventListener('pointerup', cancelGrpLp, { passive: true });
      sideList.addEventListener('pointercancel', cancelGrpLp, { passive: true });
      sideList.addEventListener('scroll', cancelGrpLp, { passive: true });
      window.addEventListener('pointerup', cancelGrpLp, { passive: true });
      window.addEventListener('pointercancel', cancelGrpLp, { passive: true });
    }

    // Mobile visualViewport keyboard follow, swipe-down blur & edge-swipe back
    syncMobileViewport();
    if (window.visualViewport) {
      window.visualViewport.addEventListener('resize', syncMobileViewport);
      window.visualViewport.addEventListener('scroll', syncMobileViewport);
    }
    window.addEventListener('resize', syncMobileViewport);
    window.addEventListener('orientationchange', () => setTimeout(syncMobileViewport, 80));

    const msgScrollEl = document.getElementById('msgScroll');
    if (msgScrollEl) {
      let msStartX = 0, msStartY = 0;
      msgScrollEl.addEventListener('touchstart', (e) => {
        const t = e.touches && e.touches[0];
        if (!t || !isMobile()) return;
        msStartX = t.clientX;
        msStartY = t.clientY;
      }, { passive: true });
      msgScrollEl.addEventListener('touchmove', (e) => {
        if (!isMobile() || !isComposerFocused()) return;
        if (e.target && e.target.closest && e.target.closest('#convCardsHost input, #convCardsHost textarea, #convCardsHost select')) return;
        const t = e.touches && e.touches[0];
        if (!t) return;
        const dx = t.clientX - msStartX;
        const dy = t.clientY - msStartY;
        if (dy > 24 && Math.abs(dy) > Math.abs(dx) * 1.3) {
          kbPinBottomUntil = 0;
          document.getElementById('inp')?.blur();
        }
      }, { passive: true });
    }

    let edgeSwipe = null;
    const clearEdgeSwipe = () => { edgeSwipe = null; };
    document.addEventListener('touchstart', (e) => {
      clearEdgeSwipe();
      if (!isMobile() || e.touches.length !== 1 ||
          e.target.closest?.('input, textarea, select, [contenteditable], pre, .att-preview, .table-wrap, table, .qt-grip, #webFloatCtrl')) return;
      const touch = e.touches[0];
      const direction = touch.clientX <= 36 ? 1 : (touch.clientX >= window.innerWidth - 36 ? -1 : 0);
      if (direction) edgeSwipe = { id: touch.identifier, x: touch.clientX, y: touch.clientY, direction };
    }, { capture: true, passive: true });
    document.addEventListener('touchmove', (e) => {
      if (edgeSwipe && (e.touches.length !== 1 || Math.abs(e.touches[0].clientY - edgeSwipe.y) >= 48)) clearEdgeSwipe();
    }, { capture: true, passive: true });
    document.addEventListener('touchcancel', clearEdgeSwipe, { capture: true, passive: true });
    window.addEventListener('popstate', clearEdgeSwipe);
    document.addEventListener('touchend', (e) => {
      const swipe = edgeSwipe;
      clearEdgeSwipe();
      if (!swipe) return;
      const touch = Array.from(e.changedTouches).find((item) => item.identifier === swipe.id);
      if (!touch) return;
      const dx = (touch.clientX - swipe.x) * swipe.direction;
      const dy = Math.abs(touch.clientY - swipe.y);
      if (dx < 64 || dy >= 48 || dx < dy * 1.5) return;
      if (swipe.direction < 0) history.forward();
      else if (!dismissMobileLayer()) {
        if (navDepth > 0) history.back();
        else if (cur || webMode) backToList();
      }
    }, { capture: true, passive: true });

    // Offline Outbox restore
    if (window.BridgeIDB) {
      const q = await BridgeIDB.getOutbox();
      q.map(normalizeOutbox).forEach((it) => pendingMsgs.push(outboxPending(it)));
      if (q.length) setTimeout(() => flushSendQueue(), 1000);
      await syncOutboxUI();

      // Instant render from IndexedDB before network responds (guarded by epoch/context snapshot)
      await hydrateBucketFromIDB(curNode, curTab, showArchived, nodeEpoch, { skipRevalidate: true });
    }

    if (window.BridgeInbox) BridgeInbox.init();
    if (window.BridgeWebhooks) BridgeWebhooks.init();
    if (window.BridgeUpdater) BridgeUpdater.init();
    if (window.BridgeMounts) {
      BridgeMounts.init({ deferLoad: IS_EMBEDDED_FRAME && !init.web });
      if (init.web) BridgeMounts.open(init.node || '', init.mountId || '', false);
    }

    window.addEventListener('online', () => {
      resetSseBackoff();
      flushSendQueue();
      if (cur && !webMode && isSessionRunningState(curLive) && !sseSource) {
        syncSseStream();
      }
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        resetSseBackoff();
        flushSendQueue();
        loadNodes();
        checkAllHealth({ respectCooldown: true });
        loadList({ silent: true });
        if (cur) {
          loadConv(cur, { silent: true });
          if (!webMode && isSessionRunningState(curLive) && !sseSource) syncSseStream();
        }
        renderAllQuotaRings();
        loadAllVisibleQuotas();
      }
    });
    window.addEventListener('resize', updateComposerHint);

    const bootEpoch2 = nodeEpoch;
    const bootNode2 = curNode;
    const bootTab2 = curTab;
    const pBootHealth = checkAllHealth({ preferTab: bootTab2 });
    const pBootList = loadList({ tab: curTab, nodeId: curNode, archived: showArchived, expandActive: !!cur, priority: 'high', fresh: false });
    if (cur) loadConv(cur);
    setTimeout(() => {
      loadNodes().then(() => { setInterval(() => { if (!document.hidden) loadNodes(); }, 15000); });
      if (bootEpoch2 !== nodeEpoch || bootNode2 !== curNode) return;
      checkAdminStatus();
      if (!isWeakNetwork()) loadAllVisibleQuotas();
      if (!quotaUiTimer) {
        quotaUiTimer = setInterval(() => {
          renderAllQuotaRings();
          refreshMessageAgoLabels();
          if (cur && isSessionRunningState(curLive) && !sseSource && !isLiveExecutionActive()) {
            renderSseStream();
            renderInteractiveHost();
            renderMsgs();
          }
        }, 30000);
      }
      if (cur) ensureModelCatalog(bootNode2, bootTab2);
    }, 35);
    await Promise.all([pBootList, pBootHealth]);

    if (bootEpoch2 === nodeEpoch && bootNode2 === curNode) {
      setTimeout(() => {
        if (bootEpoch2 !== nodeEpoch || bootNode2 !== curNode) return;
        const others = getVisibleBarAgents(bootNode2).filter((t) => t !== curTab);
        others.forEach((t) => {
          if (!getSessionBucket(t, bootNode2, false)) {
            loadList({ tab: t, nodeId: bootNode2, archived: false, silent: true, fresh: false, priority: 'low' });
          }
        });
      }, bootNode2 === 'local' ? 50 : 250);
    }

    (function pollLoop() {
      setTimeout(async () => {
        try { await silentPollTick(); } catch (e) {}
        flushSendQueue();
        pollLoop();
      }, pollDelay());
    })();
  });
})();
