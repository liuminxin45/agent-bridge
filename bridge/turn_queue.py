"""Thread-safe per-session native turn queue manager (stdlib-only) with durable JSON backing."""

import copy
import os
import threading
import time
import uuid

from .wal import atomic_json_save, safe_json_load


class TurnQueueManager:
    """Durable per-(agent, session_id) FIFO queue supporting drag reorder, edit, extract, and steer."""

    def __init__(self, persist_path=""):
        self._lock = threading.RLock()
        self._queues = {}  # (agent, sid) -> list[dict]
        self._persist_path = str(persist_path or "").strip()
        if self._persist_path:
            with self._lock:
                self._load_locked()

    def bind_persist_path(self, persist_path):
        p = str(persist_path or "").strip()
        if not p:
            return
        with self._lock:
            if self._persist_path == p:
                return
            self._persist_path = p
            disk_queues = self._read_disk_queues()
            changed = False
            for k, arr in disk_queues.items():
                cur = self._queues.setdefault(k, [])
                seen_ids = {it.get("id") for it in cur if isinstance(it, dict)}
                for it in arr:
                    if it.get("id") not in seen_ids:
                        cur.append(it)
                        seen_ids.add(it.get("id"))
                        changed = True
            if changed:
                self._save_locked()

    def _read_disk_queues(self):
        if not self._persist_path:
            return {}
        raw = safe_json_load(self._persist_path, {"queues": {}})
        qmap = raw.get("queues") if isinstance(raw, dict) else {}
        out = {}
        if isinstance(qmap, dict):
            for k_str, arr in qmap.items():
                if not isinstance(k_str, str) or ":" not in k_str or not isinstance(arr, list):
                    continue
                ag, sid = k_str.split(":", 1)
                k = self._key(ag, sid)
                clean = [copy.deepcopy(it) for it in arr if isinstance(it, dict) and it.get("id")]
                if clean:
                    out[k] = clean
        return out

    def _load_locked(self):
        self._queues = self._read_disk_queues()

    def _save_locked(self):
        if not self._persist_path:
            return
        try:
            serialized = {
                f"{ag}:{sid}": copy.deepcopy(items)
                for (ag, sid), items in self._queues.items()
                if ag and sid and items
            }
            atomic_json_save(self._persist_path, {"queues": serialized}, indent=1)
        except Exception:
            pass

    @staticmethod
    def _key(agent, sid):
        return (str(agent or "").strip().lower(), str(sid or "").strip())

    @staticmethod
    def to_public(item):
        if not isinstance(item, dict):
            return None
        atts = list(item.get("attachments") or [])
        return {
            "id": str(item.get("id") or ""),
            "mid": str(item.get("mid") or ""),
            "text": str(item.get("text") or ""),
            "attachments": atts,
            "attCount": len(atts),
            "createdAt": int(item.get("createdAt") or 0),
        }

    def list_items(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            return [self.to_public(it) for it in (self._queues.get(k) or ())]

    def enqueue(self, agent, sid, *, text="", attachments=None, att_metas=None, mid="", prefs=None, front=False):
        k = self._key(agent, sid)
        clean_mid = str(mid or "").strip()
        atts = list(attachments or [])
        metas = copy.deepcopy(list(att_metas or []))
        prefs_copy = copy.deepcopy(dict(prefs or {}))
        with self._lock:
            q = self._queues.setdefault(k, [])
            if clean_mid:
                for idx, existing in enumerate(q):
                    if existing.get("mid") == clean_mid:
                        if front and idx > 0:
                            q.pop(idx)
                            q.insert(0, existing)
                            self._save_locked()
                        return self.to_public(existing), [self.to_public(it) for it in q]
            item = {
                "id": "q_" + uuid.uuid4().hex[:12],
                "mid": clean_mid,
                "text": str(text or ""),
                "attachments": atts,
                "attMetas": metas,
                "prefs": prefs_copy,
                "createdAt": int(time.time() * 1000),
            }
            if front:
                q.insert(0, item)
            else:
                q.append(item)
            self._save_locked()
            return self.to_public(item), [self.to_public(it) for it in q]

    def pop_next(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            q = self._queues.get(k)
            if not q:
                return None, []
            item = copy.deepcopy(q.pop(0))
            if not q:
                self._queues.pop(k, None)
                self._save_locked()
                return item, []
            self._save_locked()
            return item, [self.to_public(it) for it in q]

    def extract(self, agent, sid, item_id):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        if not target:
            return None, self.list_items(agent, sid)
        with self._lock:
            q = self._queues.get(k)
            if not q:
                return None, []
            for idx, it in enumerate(q):
                if it.get("id") == target:
                    removed = copy.deepcopy(q.pop(idx))
                    if not q:
                        self._queues.pop(k, None)
                        self._save_locked()
                        return removed, []
                    self._save_locked()
                    return removed, [self.to_public(x) for x in q]
            return None, [self.to_public(x) for x in q]

    def reorder(self, agent, sid, ordered_ids):
        k = self._key(agent, sid)
        ids = [str(x or "").strip() for x in (ordered_ids or []) if str(x or "").strip()]
        with self._lock:
            q = self._queues.get(k)
            if not q:
                return []
            by_id = {it["id"]: it for it in q}
            new_q = []
            seen = set()
            for qid in ids:
                if qid in by_id and qid not in seen:
                    new_q.append(by_id[qid])
                    seen.add(qid)
            for it in q:
                if it["id"] not in seen:
                    new_q.append(it)
                    seen.add(it["id"])
            self._queues[k] = new_q
            self._save_locked()
            return [self.to_public(it) for it in new_q]

    def update_text(self, agent, sid, item_id, text):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        with self._lock:
            q = self._queues.get(k) or []
            for it in q:
                if it.get("id") == target:
                    it["text"] = str(text or "")
                    self._save_locked()
                    return self.to_public(it), [self.to_public(x) for x in q]
            return None, [self.to_public(x) for x in q]

    def clear(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            if k in self._queues:
                self._queues.pop(k, None)
                self._save_locked()
        return []

    def transfer_session(self, agent, old_sid, new_sid):
        k_old = self._key(agent, old_sid)
        k_new = self._key(agent, new_sid)
        if k_old == k_new:
            return
        with self._lock:
            old_q = self._queues.pop(k_old, None)
            if not old_q:
                return
            dst = self._queues.setdefault(k_new, [])
            seen_ids = {it.get("id") for it in dst}
            for it in old_q:
                if it.get("id") not in seen_ids:
                    dst.append(it)
            self._save_locked()


_GLOBAL_TURN_QUEUE = None
_GLOBAL_TURN_QUEUE_LOCK = threading.Lock()


def get_turn_queue(base_dir=""):
    global _GLOBAL_TURN_QUEUE
    persist_path = os.path.join(base_dir, "data", "turn_queues.json") if base_dir else ""
    with _GLOBAL_TURN_QUEUE_LOCK:
        if _GLOBAL_TURN_QUEUE is None:
            _GLOBAL_TURN_QUEUE = TurnQueueManager(persist_path=persist_path)
        elif persist_path and not _GLOBAL_TURN_QUEUE._persist_path:
            _GLOBAL_TURN_QUEUE.bind_persist_path(persist_path)
        return _GLOBAL_TURN_QUEUE
