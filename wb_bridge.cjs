/* WorkBuddy native bridge — runs INSIDE the existing Electron main process.
 * Migrated from ai-news-desk (2026-10-17 archive) into agent-bridge.
 *
 * Security model (unchanged from the audited original):
 *  - No HTTP server, no remote shell, no permission override.
 *  - Short-lived inspector (9229) is opened on the verified main PID, then closed.
 *  - Persistent transport is a current-user named pipe with a random 64-char token.
 *  - Only allow-listed methods; args are JSON-serialized, never spliced as code.
 *  - No arbitrary JavaScript / shell / SDK path from the client.
 */
'use strict';

const ALLOWED = ['getAppVersion', 'authStatus', 'protocolCapabilities', 'probe'];
const CHANNELS = {};
const SDK = {
  projectList:        ['workspaces', 'list'],
  conversationList:   ['conversations', 'list'],
  conversationGet:    ['conversations', 'get'],
  conversationCreate: ['conversations', 'create'],
  conversationPrompt: ['conversations', 'prompt'],
  conversationCancel: ['conversations', 'cancel'],
  conversationMarkRead: ['conversations', 'markRead'],
  conversationArtifacts: ['conversations', 'artifacts', 'list'],
  conversationPin:       ['conversations', 'pin'],
  conversationUnpin:     ['conversations', 'unpin'],
  conversationArchive:   ['conversations', 'archive'],
  conversationUnarchive: ['conversations', 'unarchive'],
};
ALLOWED.push('conversationInspect', 'conversationConfig', 'conversationSetConfig',
  'conversationQueue', 'conversationDeleteQueued', 'conversationSteer', 'conversationPause',
  'conversationResume', 'modelList');
ALLOWED.push('sdkShape', ...Object.keys(SDK));

// Executed by executeJavaScript in the renderer; globalThis.wb is the native SDK.
function nativeInvoke(method, channel, args, path) {
  if (method === 'protocolCapabilities') return (async () => {
    const wb = globalThis.wb;
    const root = {
      projectList: typeof wb?.workspaces?.list === 'function',
      conversationList: typeof wb?.conversations?.list === 'function',
      conversationGet: typeof wb?.conversations?.get === 'function',
      conversationCreate: typeof wb?.conversations?.create === 'function',
      conversationMarkRead: typeof wb?.conversations?.markRead === 'function',
      authStatus: typeof wb?.account?.status === 'function',
    };
    const result = { protocol: 1, root };
    if (args[0] && root.conversationGet) {
      const c = await wb.conversations.get(args[0]);
      result.conversation = {
        requestEntries: typeof c?.requestEntries === 'function',
        sendPrompt: typeof c?.sendPrompt === 'function',
        getPendingInfo: typeof c?.getPendingInfo === 'function',
        queueItems: typeof c?.queueManager?.items === 'function',
        cancel: typeof c?.cancel === 'function',
      };
    }
    return result;
  })();
  if (method === 'authStatus') return (async () => {
    const s = await globalThis.wb.account.status();
    return { status: String(s), authenticated: s === 'authenticated' };
  })();
  if (method === 'conversationCreate') return (async () => {
    const c = await globalThis.wb.conversations.create(args[0]);
    if (c?.errorCode) throw Error('native_create_rejected');
    return { info: c.info };
  })();
  if (method.startsWith('conversation') &&
      !['conversationList', 'conversationCreate', 'conversationMarkRead',
        'conversationPin', 'conversationUnpin', 'conversationArchive', 'conversationUnarchive'].includes(method)) return (async () => {
    const c = await globalThis.wb.conversations.get(args[0]);
    if (!c) throw Error('conversation_missing');
    if (method === 'conversationInspect') return { info: c.info, methods: Object.keys(c), queueMethods: Object.keys(c.queueManager || {}), configMethods: Object.keys(c.configManager || {}) };
    if (method === 'conversationConfig') return { mode: c.configManager.mode, model: c.configManager.model, permissionMode: c.configManager.permissionMode, thoughtLevel: c.configManager.thoughtLevel, useSandboxCLI: c.configManager.useSandboxCLI };
    if (method === 'conversationSetConfig') {
      const patch = args[1] || {};
      const cm = c.configManager;
      if (!cm) throw Error('method_unavailable');
      if (patch.model && typeof cm.setModel === 'function') await cm.setModel(patch.model);
      if (patch.mode && typeof cm.setMode === 'function') await cm.setMode(patch.mode);
      if (patch.thoughtLevel && typeof cm.setThoughtLevel === 'function') await cm.setThoughtLevel(patch.thoughtLevel);
      return { mode: cm.mode, model: cm.model, permissionMode: cm.permissionMode, thoughtLevel: cm.thoughtLevel, useSandboxCLI: cm.useSandboxCLI };
    }
    if (method === 'conversationGet') return { info: c.info, history: await c.requestEntries({ byteLength: 3 * 1024 * 1024, resultScope: 'page', ...(args[1] ? { beforeRequestId: args[1] } : {}) }), queue: c.queueManager.items(), pending: await c.getPendingInfo() };
    if (method === 'conversationPrompt') { const r = await c.sendPrompt(args[1], args[2]); if (r?.errorCode) throw Error('native_send_rejected'); return { accepted: true }; }
    if (method === 'conversationCancel') {
      const history = await c.requestEntries({ byteLength: 3 * 1024 * 1024, resultScope: 'page' });
      const running = history.requests?.find(r => ['streaming', 'pending', 'running'].includes(r.state));
      if (!args[1] || running?.id !== args[1]) throw Error('active_request_changed');
      await c.cancel(); return { ok: true };
    }
    if (method === 'conversationQueue') return c.queueManager.items();
    if (method === 'conversationDeleteQueued') return await c.queueManager.delete(args[1]);
    if (method === 'conversationSteer') return await c.queueManager.sendNow(args[1]);
    if (method === 'conversationPause') return await c.queueManager.pause();
    if (method === 'conversationResume') return await c.queueManager.resume();
    if (method === 'conversationArtifacts') return await c.fileManager.artifacts();
  })();
  if (method === 'modelList') return (async () => {
    const wb = globalThis.wb || {};
    const mns = wb.models || {};
    const vns = wb.modelVariants || {};
    const info = { modelKeys: Object.keys(mns), variantKeys: Object.keys(vns), raw: null, variantsRaw: null };
    for (const k of ['list', 'getAll', 'getAvailableModels', 'getModels', 'all', 'items', 'models']) {
      const fn = mns[k];
      if (typeof fn === 'function') {
        try { info.raw = await fn.call(mns); info.via = 'models.' + k; break; } catch (e) { info.err = String(e?.message || e); }
      } else if (Array.isArray(fn)) {
        info.raw = fn; info.via = 'models.' + k; break;
      }
    }
    for (const k of ['list', 'getAll', 'all', 'items']) {
      const fn = vns[k];
      if (typeof fn === 'function') {
        try { info.variantsRaw = await fn.call(vns); info.variantsVia = 'modelVariants.' + k; break; } catch (e) {}
      } else if (Array.isArray(fn)) {
        info.variantsRaw = fn; info.variantsVia = 'modelVariants.' + k; break;
      }
    }
    return info;
  })();
  if (method === 'sdkShape') return { namespaces: Object.keys(globalThis.wb || {}), conversations: Object.keys(globalThis.wb?.conversations || {}), projects: Object.keys(globalThis.wb?.projects || {}), workspaces: Object.keys(globalThis.wb?.workspaces || {}) };
  if (path) { let object = globalThis.wb; for (const key of path.slice(0, -1)) object = object?.[key]; const fn = object?.[path.at(-1)]; if (typeof fn !== 'function') throw Error('method_unavailable'); return fn.apply(object, args); }
  throw Error('method_unavailable');
}

// Runs in the existing Electron main process, never in an AI turn.
async function install(config) {
  if (process.pid !== config.pid || !/[\\/]WorkBuddy(?:-app)?\.exe$/i.test(process.execPath)) throw Error('wrong_process');
  const M = process.getBuiltinModule('module'), load = name => M._load(name, null, false);
  const E = load('electron'), N = load('node:net'), C = load('node:crypto'), Decoder = load('node:string_decoder').StringDecoder;
  const existing = globalThis.__aiDeskWorkBuddyBridge;
  if (existing) {
    // Re-takeover is safe: we verified process identity via the inspector before
    // reaching here. Close the old pipe server and rebind with the fresh token.
    await new Promise(r => { try { existing.server.close(r); } catch (e) { r(); } });
    delete globalThis.__aiDeskWorkBuddyBridge;
  }
  const names = new Set(config.methods), MAX = 8 * 1024 * 1024;
  const window = () => E.BrowserWindow.getAllWindows().find(w => !w.isDestroyed() && /\/renderer\/index\.html(?:[?#]|$)/i.test(w.webContents.getURL()));
  const equal = value => typeof value === 'string' && Buffer.byteLength(value) === Buffer.byteLength(config.token) && C.timingSafeEqual(Buffer.from(value), Buffer.from(config.token));
  const invoke = async (method, args) => {
    const w = window(); if (!w) throw Error('desktop_not_open');
    if (method === 'getAppVersion') return E.app.getVersion();
    if (method === 'probe') return { pid: process.pid, version: E.app.getVersion(), rendererWb: await w.webContents.executeJavaScript('typeof globalThis.wb') };
    if (!names.has(method) || !Array.isArray(args)) throw Error('method_not_allowed');
    return w.webContents.executeJavaScript(`(async()=>JSON.parse(JSON.stringify((await (${config.invoker})(${JSON.stringify(method)},${JSON.stringify(config.channels[method] || '')},${JSON.stringify(args)},${JSON.stringify(config.sdk[method] || null)}))??null)))()`);
  };
  const server = N.createServer(socket => {
    let buffer = '', authenticated = false; const decoder = new Decoder('utf8');
    socket.setTimeout(90000, () => socket.destroy());
    const send = value => { let text; try { text = JSON.stringify(value); } catch { socket.destroy(); return; } if (Buffer.byteLength(text) > MAX) text = JSON.stringify({ id: value.id, error: 'response_too_large' }); socket.write(text + '\n'); };
    socket.on('data', chunk => {
      buffer += decoder.write(chunk); if (Buffer.byteLength(buffer) > MAX) { socket.destroy(); return; }
      let split;
      while ((split = buffer.indexOf('\n')) >= 0) {
        const raw = buffer.slice(0, split); buffer = buffer.slice(split + 1); let q;
        try { q = JSON.parse(raw); } catch { socket.destroy(); return; }
        if (!authenticated) { if (!equal(q.token)) { socket.destroy(); return; } authenticated = true; send({ ok: true, bridgeVersion: 6 }); continue; }
        if (!q || typeof q.id !== 'string' || q.id.length > 100) { socket.destroy(); return; }
        invoke(q.method, q.args || []).then(result => send({ id: q.id, result: result ?? null })).catch(error => send({ id: q.id, error: /method_unavailable/.test(error.message) ? 'method_unavailable' : 'native_operation_failed' }));
      }
    });
    socket.on('error', () => {});
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen({ path: config.pipe, readableAll: false, writableAll: false }, () => {
      globalThis.__aiDeskWorkBuddyBridge = { server, token: config.token };
      resolve({ ok: true, pid: process.pid, version: E.app.getVersion() });
    });
  });
}

async function bootstrap(config) {
  if (!Number.isInteger(config.pid) || !/^\\\\\.\\pipe\\ai-desk-wb-[a-f0-9]{32}$/.test(config.pipe) || !/^[-_A-Za-z0-9]{64}$/.test(config.token)) throw Error('invalid_config');
  const existing = await fetch('http://127.0.0.1:9229/json/list', { redirect: 'error', signal: AbortSignal.timeout(1500) }).then(r => r.json()).catch(() => null);
  if (existing) throw Error('inspector_port_in_use');  // never hijack/close someone else's inspector
  process._debugProcess(config.pid);
  let targets;
  for (let n = 0; n < 60; n++) { targets = await fetch('http://127.0.0.1:9229/json/list', { redirect: 'error', signal: AbortSignal.timeout(500) }).then(r => r.json()).catch(() => null); if (targets) break; await new Promise(r => setTimeout(r, 100)); }
  if (!Array.isArray(targets) || targets.length !== 1 || targets[0].type !== 'node') throw Error('inspector_not_ready');
  const target = new URL(targets[0].webSocketDebuggerUrl);
  if (target.protocol !== 'ws:' || target.hostname !== '127.0.0.1' || target.port !== '9229' || target.username || target.password) throw Error('invalid_target');
  const ws = new WebSocket(target.href), pending = new Map(); let sequence = 0;
  ws.onmessage = event => { const value = JSON.parse(event.data); const p = pending.get(value.id); if (p) { pending.delete(value.id); clearTimeout(p.timer); value.error ? p.reject(Error('inspector_error')) : p.resolve(value.result); } };
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(Error('inspector_connection_failed')); });
  const call = (expression, awaitPromise = true) => new Promise((resolve, reject) => {
    const id = ++sequence, timer = setTimeout(() => { pending.delete(id); reject(Error('inspector_timeout')); }, 12000);
    pending.set(id, { resolve, reject, timer });
    ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true, awaitPromise } }));
  });
  let owned = false;
  try {
    const check = await call('({pid:process.pid,exe:process.execPath})');
    if (check.result?.value?.pid !== config.pid || !/[\\/]WorkBuddy(?:-app)?\.exe$/i.test(check.result.value.exe || '')) throw Error('wrong_process');
    owned = true;
    const result = await call(`(${install.toString()})(${JSON.stringify({ ...config, methods: ALLOWED, channels: CHANNELS, sdk: SDK, invoker: nativeInvoke.toString() })})`);
    if (result.exceptionDetails || !result.result?.value?.ok) throw Error('bootstrap_failed');
    return result.result.value;
  } finally {
    // Only close the inspector we verified we own.
    if (owned) await call("setTimeout(()=>process.getBuiltinModule('inspector').close(),200);true", false).catch(() => {});
    ws.close();
  }
}

let input = ''; process.stdin.setEncoding('utf8');
process.stdin.on('data', chunk => { input += chunk; if (input.length > 8192) process.exit(2); });
process.stdin.on('end', () => {
  bootstrap(JSON.parse(input)).then(result => process.stdout.write(JSON.stringify(result) + '\n')).catch(() => { process.stderr.write('WorkBuddy bridge initialization failed\n'); process.exitCode = 1; });
});
