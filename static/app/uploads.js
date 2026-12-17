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

  function create({ path, conservative, prepare, change, complete, fail }) {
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

    async function run(task) {
      const ctrl = new AbortController();
      task.controller = ctrl;
      try {
        task.status = 'preparing';
        change(task);
        if (!task.prepared) task.prepared = await prepare(task.file);
        if (task.cancelled) return;
        if (!task.serverUid) task.serverUid = newId();
        task.status = 'transferring';
        task.indeterminate = true;
        change(task);
        const meta = await transfer(task, ctrl.signal);
        if (!task.cancelled) complete(task, meta);
      } catch (err) {
        if (!task.cancelled) fail(task, err.retryable ? '连接中断，请重试' : err.message || '读取文件失败');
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
      enqueue(task) {
        task.status = 'queued';
        task.indeterminate = false;
        waiting.push(task);
        pump();
      },
      cancel(task) {
        task.cancelled = true;
        const index = waiting.indexOf(task);
        if (index >= 0) waiting.splice(index, 1);
        task.controller?.abort();
      },
    };
  }
  window.BridgeUploads = { create };
})();
