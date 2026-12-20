// A task owns one prepared Blob and one random upload ID across all its retries.
// Only the target node's acknowledgement advances the next slice.
(function () {
  'use strict';
  const KiB = 1024;
  const MAX_CHUNK = 512 * KiB;
  const IDLE_MS = 60000;
  const RETRY_DELAYS = [1000, 2500, 5000];

  function newId() {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
  }

  function failure(message, retryable = false) {
    return Object.assign(new Error(message), { retryable });
  }

  async function request(url, signal, body, probe = false) {
    let response, data;
    try {
      response = await fetch(url, { method: body ? 'POST' : 'GET', body, signal, cache: 'no-store' });
      data = await response.json();
    } catch (e) {
      throw failure('连接中断', true);
    }
    if (probe && response.status === 404 && data?.error === 'not found') return null;
    if (!response.ok || !data?.ok) {
      const code = response.status;
      const transient = [408, 409, 425, 429].includes(code) || code >= 500 ||
        data?.err?.recoverable === true || data?.err?.category === 'network';
      throw failure(data?.error || '上传失败', transient);
    }
    return data;
  }

  async function check(url, signal, probe = false) {
    const ctrl = new AbortController();
    const stop = () => ctrl.abort();
    const timer = setTimeout(stop, 12000);
    signal.addEventListener('abort', stop);
    try {
      if (signal.aborted) throw failure('已取消');
      return await request(url, ctrl.signal, undefined, probe);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', stop);
    }
  }

  function waitForRetry(ms, signal) {
    return new Promise(resolve => {
      const timer = setTimeout(finish, ms);
      function finish() {
        clearTimeout(timer);
        window.removeEventListener('online', finish);
        signal.removeEventListener('abort', finish);
        resolve();
      }
      window.addEventListener('online', finish);
      signal.addEventListener('abort', finish);
      if (signal.aborted) finish();
    });
  }

  // Do not count time spent making progress against the timeout. In particular,
  // an upload event from the browser may only mean its socket buffer is full.
  async function post(url, body, progressUrl, signal, report, offset, canRecover) {
    const ctrl = new AbortController();
    let last = offset, stage = '', completed = null, idleTimer, pollTimer;
    const stop = () => ctrl.abort();
    const renew = () => {
      clearTimeout(idleTimer);
      idleTimer = setTimeout(stop, IDLE_MS);
    };
    async function poll() {
      try {
        const state = await check(progressUrl, ctrl.signal);
        if (ctrl.signal.aborted || !state.found) return;
        if (canRecover && state.stage === 'done' && state.files?.length) {
          completed = state;
          stop();
          return;
        }
        if (state.received > last || (state.stage === 'forwarding' && stage !== 'forwarding')) {
          last = Math.max(last, state.received);
          stage = state.stage;
          renew();
          report(state);
        }
      } catch (e) {
        // Progress reads are advisory. A missing read must not cancel a good POST.
      } finally {
        if (!ctrl.signal.aborted) pollTimer = setTimeout(poll, 2500);
      }
    }
    if (signal.aborted) throw failure('已取消');
    signal.addEventListener('abort', stop);
    renew();
    pollTimer = setTimeout(poll, 1500);
    try {
      return await request(url, ctrl.signal, body);
    } catch (err) {
      if (completed) return completed;
      throw err;
    } finally {
      stop();
      clearTimeout(idleTimer);
      clearTimeout(pollTimer);
      signal.removeEventListener('abort', stop);
    }
  }

  // Small synchronous records let the composer block a partial send immediately on
  // reload. File bytes live in a separate opt-in, bounded IndexedDB store only.
  const KEY = 'ab_upload_v1_';
  const RETAIN = 'ab_remember_uploads';
  const TTL = 24 * 3600 * 1000;
  const budget = 50 * 1024 * 1024;
  const remember = () => {
    try { return localStorage.getItem(RETAIN) === '1'; } catch (_) { return false; }
  };
  let dbPromise;
  function cache(op, id, task) {
    try { if (!window.indexedDB) return Promise.resolve(null); }
    catch (_) { return Promise.resolve(null); }
    if (!dbPromise) dbPromise = new Promise(resolve => {
      const req = indexedDB.open('agent_bridge_uploads', 1);
      req.onupgradeneeded = () => req.result.createObjectStore('files');
      req.onsuccess = () => resolve(req.result);
      req.onerror = req.onblocked = () => resolve(null);
    });
    return dbPromise.then(db => !db ? null : new Promise(resolve => {
      let result = null;
      const tx = db.transaction('files', 'readwrite');
      const store = tx.objectStore('files');
      tx.oncomplete = () => resolve(result);
      tx.onabort = () => resolve(null);
      if (op === 'clear') store.clear();
      else if (op === 'delete') store.delete(id);
      else if (op === 'read') {
        const req = store.get(id);
        req.onsuccess = () => {
          const entry = req.result;
          if (entry?.expires > Date.now() && entry.session === task.sessionKey && remember()) result = entry.blob;
          else store.delete(id);
        };
      } else {
        let bytes = 0;
        const cursor = store.openCursor();
        cursor.onsuccess = () => {
          const row = cursor.result;
          if (row) {
            if (row.value.expires <= Date.now()) row.delete();
            else if (row.key !== id) bytes += row.value.blob.size;
            row.continue();
          } else if (op === 'put' && !task.cancelled && remember() &&
                     bytes + task.prepared.blob.size <= budget) {
            // A File may be backed by a path on the device. Copy the bytes into
            // a Blob so later filesystem edits cannot change a resumed slice.
            store.put({ expires: task.expires, session: task.sessionKey, blob: task.prepared.blob }, id);
            result = true;
          }
        };
      }
    })).catch(() => null);
  }
  function setRemember(on) {
    try { localStorage.setItem(RETAIN, on ? '1' : '0'); } catch (_) {}
    if (!on) cache('clear');
    return remember();
  }
  let saved = null;
  window.addEventListener('storage', e => {
    if (!e.key || e.key.startsWith(KEY)) saved = null;
  });
  function records() {
    if (saved) return saved.filter(t => t.expires > Date.now());
    const items = [];
    try {
      for (let i = localStorage.length - 1; i >= 0; i--) {
        const key = localStorage.key(i);
        if (!key?.startsWith(KEY)) continue;
        let row;
        try { row = JSON.parse(localStorage.getItem(key)); } catch (_) {}
        if (!row || !/^[0-9a-f]{32}$/.test(row.serverUid) || key !== KEY + row.serverUid ||
            !(row.expires > Date.now()) || !Number.isSafeInteger(row.sequence) || !row.cid ||
            !Array.isArray(row.order) || row.order.some(pair => !Array.isArray(pair) || !Number.isSafeInteger(pair[1]))) {
          localStorage.removeItem(key);
          continue;
        }
        items.push(row);
      }
    } catch (_) {}
    saved = items.sort((a, b) => a.sequence - b.sequence);
    return saved;
  }
  function save(task) {
    if (!task?.persist || task.cancelled || !task.serverUid || task.expires <= Date.now()) return;
    const { nodeId, tab, cid, sequence, serverUid, expires, name, size, workspace, legacy, preparedInfo, error } = task;
    saved = null;
    try {
      localStorage.setItem(KEY + serverUid, JSON.stringify({
        nodeId, tab, cid, sequence, serverUid, expires, name, size, workspace, legacy, preparedInfo,
        order: [...task.order.entries()], error: !!error,
      }));
    } catch (_) { /* Browser storage unavailable. Keep in-page retries available. */ }
  }
  function forget(task) {
    if (!task?.persist) return;
    saved = null;
    try { localStorage.removeItem(KEY + task.serverUid); } catch (_) {}
    if (task.cached || task.recovered) cache('delete', task.serverUid);
  }
  function cleanup() { saved = null; records(); cache(remember() ? 'prune' : 'clear'); }
  cleanup();
  setInterval(cleanup, 15 * 60 * 1000);

  async function fingerprint(blob) {
    if (!crypto.subtle) {
      // Tailscale IP addresses are often opened over HTTP. The worker only
      // reads bytes locally. If unavailable, require a new upload ID.
      return new Promise(resolve => {
        let worker, timeout;
        const finish = value => {
          clearTimeout(timeout);
          worker?.terminate();
          resolve(value || '');
        };
        try {
          worker = new Worker('/static/sha256-worker.js?v=' + window.ABUI.VERSION);
          timeout = setTimeout(() => finish(''), 30000);
          worker.onmessage = e => finish(e.data);
          worker.onerror = () => finish('');
          worker.postMessage(blob);
        } catch (_) { finish(''); }
      });
    }
    const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
    return Array.from(new Uint8Array(hash), x => x.toString(16).padStart(2, '0')).join('');
  }

  function create({ path, conservative, prepare, change, complete, fail, notify }) {
    const waiting = [];
    let running = 0;
    let slowUntil = 0;
    const serial = () => conservative() || Date.now() < slowUntil;

    async function transfer(task, signal) {
      const { blob, name, mime } = task.prepared;
      const uid = task.serverUid;
      const route = url => path(task.nodeId, url);
      const statusUrl = route('/api/upload-status?uid=' + uid);
      const localProgress = '/api/attachments/progress?uid=' + uid;
      const isLocal = !task.nodeId || task.nodeId === 'local';
      function report(state) {
        if (signal.aborted) return;
        const fraction = state.received / state.total;
        task.progress = Math.max(2, Math.min(95, Math.round(fraction * 95)));
        task.status = state.stage === 'forwarding' ? 'forwarding' :
          fraction >= 1 ? 'saving' : 'uploading';
        task.indeterminate = task.status !== 'uploading';
        change(task);
      }
      // Only old nodes use multipart. They cannot deduplicate ambiguous writes.
      async function legacy() {
        task.legacy = true;
        save(task);
        const form = new FormData();
        form.append('files', blob, name);
        task.status = 'transferring';
        change(task);
        const result = await post(route('/api/attachments?uid=' + uid), form,
          localProgress, signal, report, 0, false);
        if (!result.files?.[0]?.id) throw failure('未收到附件回执');
        return result.files[0];
      }

      let retries = 0, confirmed = 0, state = null;
      let size = (serial() ? 64 : 256) * KiB;
      while (!signal.aborted) {
        try {
          if (navigator.onLine === false) {
            task.status = 'offline';
            change(task);
            await waitForRetry(5000, signal);
            continue;
          }
          // An unreachable target must not monopolize the mobile upload slot
          // once the user explicitly switches to another machine.
          if (window.BridgeRemote?.isOffline?.(task.nodeId)) throw failure('目标离线，重连后重试');
          if (!state) {
            state = await check(statusUrl, signal, !task.started);
            if (signal.aborted) break;
            if (!state) return legacy();
          }
          if (state.found && (state.total !== blob.size || !Number.isSafeInteger(state.received) ||
              state.received < 0 || state.received > blob.size)) throw failure('上传记录不匹配');
          if (state.stage === 'done' && state.files?.[0]?.id) return state.files[0];
          const offset = state.found ? state.received : 0;
          if (offset > confirmed) retries = 0;
          confirmed = offset;
          if (offset === blob.size) throw failure('正在确认上传结果', true);
          const params = new URLSearchParams({ uid, offset, total: blob.size });
          if (!offset) {
            params.set('name', name);
            params.set('mime', mime || 'application/octet-stream');
          }
          const chunk = blob.slice(offset, offset + size, 'application/octet-stream');
          task.status = offset ? 'uploading' : 'transferring';
          task.indeterminate = !offset;
          if (offset) report(state);
          else change(task);
          task.started = true;
          const start = Date.now();
          state = await post(route('/api/upload-chunk?' + params), chunk,
            isLocal ? statusUrl : localProgress, signal, report, offset, isLocal);
          if (!state.found || !(state.received > offset)) throw failure('未确认上传进度', true);
          const elapsed = Date.now() - start;
          window.BridgeRemote?.uploaded(task.nodeId, state.received - offset, elapsed);
          if (elapsed > 6000) {
            slowUntil = Date.now() + 60000;
            size = Math.max(16 * KiB, size / 2);
          } else if (elapsed < 1500) {
            size = Math.min(MAX_CHUNK, size * 2);
          }
        } catch (err) {
          if (signal.aborted || !err.retryable || retries >= RETRY_DELAYS.length) throw err;
          state = null; // Query before replay, even if the last POST appeared to fail.
          slowUntil = Date.now() + 60000;
          size = Math.max(16 * KiB, size / 2);
          task.status = 'retrying';
          task.indeterminate = false;
          change(task);
          await waitForRetry(RETRY_DELAYS[retries++], signal);
        }
      }
    }

    async function recover(task, signal) {
      if (task.legacy) throw failure('旧节点回执未知，请核对');
      const info = task.preparedInfo;
      const url = path(task.nodeId, '/api/upload-status?uid=' + task.serverUid);
      const status = await check(url, signal, true);
      if (signal.aborted) return;
      if (status?.found && (!info || status.total !== info.size)) throw failure('上传记录不匹配');
      if (status?.stage === 'done') {
        const meta = status.files?.[0];
        if (!meta?.id || meta.size !== info?.size) throw failure('附件回执无效');
        return meta;
      }
      if (info && remember()) {
        const blob = await cache('read', task.serverUid, task);
        if (blob?.size === info.size && (!info.hash || await fingerprint(blob) === info.hash)) {
          task.prepared = { blob, name: info.name, mime: info.mime };
        }
      }
      if (!task.prepared) {
        task.needFile = true;
        throw failure(info?.hash ? '重选原文件续传' : '重选文件重新上传');
      }
    }

    async function prepareFile(task) {
      const f = task.file;
      const prepared = task.workspace ? { blob: f, name: f.name, mime: f.type } : await prepare(f);
      if (task.cancelled) return;
      if (task.persist) {
        const hash = await fingerprint(prepared.blob);
        if (task.cancelled) return;
        if (task.needFile) {
          const info = task.preparedInfo;
          if (f.name !== task.name || f.size !== task.size || (info?.hash && hash &&
              (info.hash !== hash || info.size !== prepared.blob.size || info.name !== prepared.name))) {
            task.file = null;
            throw failure('文件不同，请重选原件');
          }
          if (!info?.hash || !hash) {
            forget(task);
            task.serverUid = newId();
          }
          task.needFile = false;
        }
        task.preparedInfo = { hash, size: prepared.blob.size, name: prepared.name, mime: prepared.mime };
        save(task);
        if (remember()) {
          prepared.blob = new Blob([await prepared.blob.arrayBuffer()], { type: prepared.mime });
          task.prepared = prepared;
          task.cached = await cache('put', task.serverUid, task);
          if (!task.cached && !task.cancelled && remember()) notify?.('暂存空间不足，刷新后需重新选择文件');
        }
      }
      task.prepared = prepared;
    }

    async function run(task) {
      const ctrl = new AbortController();
      task.controller = ctrl;
      try {
        task.status = 'preparing';
        change(task);
        let meta;
        if (!task.file && !task.prepared) {
          task.status = 'checking';
          change(task);
          meta = await recover(task, ctrl.signal);
        }
        if (task.cancelled) return;
        if (!meta) {
          if (!task.prepared) await prepareFile(task);
          if (task.cancelled) return;
          task.status = 'transferring';
          task.indeterminate = true;
          change(task);
          meta = await transfer(task, ctrl.signal);
        }
        if (!task.cancelled) {
          await complete(task, meta);
          forget(task);
        }
      } catch (err) {
        if (!task.cancelled) {
          fail(task, task.legacy ? '旧节点回执未知，请核对' : err.retryable ? '连接中断，请重试' : err.message || '读取文件失败');
          save(task);
        }
      } finally {
        task.controller = null;
        running--;
        pump();
      }
    }

    function pump() {
      while (waiting.length && running < (serial() ? 1 : 2)) {
        const task = waiting.shift();
        if (task.cancelled) continue;
        running++;
        run(task);
      }
    }

    return {
      save,
      restore(nodeId, tab, cid) {
        return records().filter(t => t.nodeId === nodeId && t.tab === tab && t.cid === cid)
          .map(t => ({ ...t, persist: true, recovered: true, error: '', order: new Map(t.order) }));
      },
      enqueue(task) {
        if (!task.serverUid) {
          task.serverUid = newId();
          task.expires = Date.now() + TTL;
        }
        save(task);
        task.status = 'queued';
        task.indeterminate = false;
        waiting.push(task);
        pump();
      },
      cancel(task) {
        task.cancelled = true;
        forget(task);
        const index = waiting.indexOf(task);
        if (index >= 0) waiting.splice(index, 1);
        task.controller?.abort();
      },
    };
  }
  window.BridgeUploads = { create, remember, setRemember, records };
})();
