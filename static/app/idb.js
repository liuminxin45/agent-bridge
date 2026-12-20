(function () {
  'use strict';

  const DB_NAME = 'agent_bridge_v3';
  const DB_VER = 1;
  const TRANSCRIPT_SCHEMA_VER = 2;
  const MAX_MSGS = 80;
  const MAX_TRANSCRIPTS = 40;
  let dbPromise = null;

  function openDb() {
    if (dbPromise) return dbPromise;
    dbPromise = new Promise((resolve) => {
      if (!window.indexedDB) {
        resolve(null);
        return;
      }
      try {
        const req = indexedDB.open(DB_NAME, DB_VER);
        req.onupgradeneeded = () => {
          const db = req.result;
          if (!db.objectStoreNames.contains('kv')) db.createObjectStore('kv');
          if (!db.objectStoreNames.contains('sessions')) db.createObjectStore('sessions');
          if (!db.objectStoreNames.contains('transcripts')) db.createObjectStore('transcripts');
          if (!db.objectStoreNames.contains('outbox')) db.createObjectStore('outbox');
        };
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => resolve(null);
      } catch (e) {
        resolve(null);
      }
    });
    return dbPromise;
  }

  async function idbGet(store, key) {
    const db = await openDb();
    if (!db) {
      try { return JSON.parse(localStorage.getItem(`idb_${store}_${key}`) || 'null'); } catch (e) { return null; }
    }
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(store, 'readonly');
        const req = tx.objectStore(store).get(key);
        req.onsuccess = () => resolve(req.result === undefined ? null : req.result);
        req.onerror = () => resolve(null);
      } catch (e) { resolve(null); }
    });
  }

  async function idbSet(store, key, val) {
    const db = await openDb();
    if (!db) {
      try { localStorage.setItem(`idb_${store}_${key}`, JSON.stringify(val)); } catch (e) {}
      return;
    }
    return new Promise((resolve) => {
      try {
        const tx = db.transaction(store, 'readwrite');
        tx.objectStore(store).put(val, key);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
      } catch (e) { resolve(); }
    });
  }

  function sessKey(node, tab, archived) {
    return `${node}|${tab}|${archived ? '1' : '0'}`;
  }
  function trKey(node, tab, sid) {
    return `${node}|${tab}|${sid}`;
  }

  window.BridgeIDB = {
    async getSessions(node, tab, archived) {
      const hit = await idbGet('sessions', sessKey(node, tab, archived));
      if (hit) return hit;
      // Fallback migration check from legacy localStorage cache
      if (!archived) {
        try {
          const old = JSON.parse(localStorage.getItem(`lc_${node}_${tab}`) || 'null');
          if (old && old.sessions) return old;
        } catch (e) {}
      }
      return null;
    },
    async saveSessions(node, tab, archived, data) {
      await idbSet('sessions', sessKey(node, tab, archived), {
        sessions: data.sessions || [],
        projects: data.projects || [],
        ver: data.ver || '',
        mirrored: data.mirrored || null,
        ts: Date.now(),
      });
    },
    async getTranscript(node, tab, sid) {
      const hit = await idbGet('transcripts', trKey(node, tab, sid));
      if (hit && hit.schemaVer === TRANSCRIPT_SCHEMA_VER) return hit;
      return null;
    },
    async saveTranscript(node, tab, sid, payload) {
      const key = trKey(node, tab, sid);
      const msgs = Array.isArray(payload.messages) ? payload.messages.slice(-MAX_MSGS) : [];
      await idbSet('transcripts', key, {
        schemaVer: TRANSCRIPT_SCHEMA_VER,
        title: payload.title || '',
        ws: payload.ws || '',
        project: payload.project || '',
        model: payload.model || '',
        mode: payload.mode || 'default',
        live: payload.live || '',
        liveSource: payload.liveSource || '',
        progressSig: payload.progressSig || '',
        lastProgressTs: Number(payload.lastProgressTs || 0),
        lastMsgTs: Number(payload.lastMsgTs || 0),
        syncStamp: payload.syncStamp || '',
        liveSteps: payload.liveSteps || [],
        liveStepCount: Number(payload.liveStepCount || 0),
        turnCommittedStepCount: Number(payload.turnCommittedStepCount || 0),
        livePlanSteps: payload.livePlanSteps || [],
        lastTurnPlanSteps: payload.lastTurnPlanSteps || [],
        lastTurnPlanExplanation: payload.lastTurnPlanExplanation || '',
        pendingInteractions: payload.pendingInteractions || [],
        pendingUserMessages: payload.pendingUserMessages || [],
        queuedMessages: Array.isArray(payload.queuedMessages) ? payload.queuedMessages : [],
        queuePaused: Boolean(payload.queuePaused),
        goal: payload.goal || null,
        subagents: payload.subagents || [],
        interruptedReason: payload.interruptedReason || '',
        interruptedInfo: payload.interruptedInfo || null,
        messages: msgs,
        ts: Date.now(),
      });
      // Bound LRU index
      const idx = (await idbGet('kv', 'tr_lru')) || [];
      const next = idx.filter((k) => k !== key);
      next.push(key);
      if (next.length > MAX_TRANSCRIPTS) {
        const drop = next.slice(0, next.length - MAX_TRANSCRIPTS);
        const db = await openDb();
        if (db) {
          try {
            const tx = db.transaction('transcripts', 'readwrite');
            drop.forEach((dk) => tx.objectStore('transcripts').delete(dk));
          } catch (e) {}
        }
      }
      await idbSet('kv', 'tr_lru', next.slice(-MAX_TRANSCRIPTS));
    },
    async getOutbox() {
      let arr = await idbGet('outbox', 'queue');
      if (!Array.isArray(arr)) {
        try {
          arr = JSON.parse(localStorage.getItem('sendq_v1') || '[]');
          if (Array.isArray(arr) && arr.length) {
            await idbSet('outbox', 'queue', arr);
            localStorage.removeItem('sendq_v1');
          }
        } catch (e) { arr = []; }
      }
      return Array.isArray(arr) ? arr : [];
    },
    async saveOutbox(list) {
      await idbSet('outbox', 'queue', Array.isArray(list) ? list : []);
    },
    // A split pane, two tabs and a delayed receipt may all finish together.
    // Read and modify the row inside one readwrite transaction.
    async changeOutbox(mid, item) {
      const change = (rows) => {
        const list = (Array.isArray(rows) ? rows : []).filter((entry) => entry.mid !== mid);
        if (item) list.push(item);
        return list;
      };
      const db = await openDb();
      if (!db) {
        try {
          const key = 'idb_outbox_queue';
          localStorage.setItem(key, JSON.stringify(change(JSON.parse(localStorage.getItem(key) || '[]'))));
          return true;
        } catch (_) { return false; }
      }
      return new Promise((resolve) => {
        try {
          const tx = db.transaction('outbox', 'readwrite');
          const store = tx.objectStore('outbox');
          const req = store.get('queue');
          req.onsuccess = () => store.put(change(req.result), 'queue');
          tx.oncomplete = () => resolve(true);
          tx.onabort = tx.onerror = () => resolve(false);
        } catch (_) { resolve(false); }
      });
    },
  };
})();
