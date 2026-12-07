"""Thread-safe per-session native turn queue manager (stdlib-only)."""

import copy
import threading
import time
import uuid


class TurnQueueManager:
    """In-memory per-(agent, session_id) FIFO queue supporting drag reorder, edit, extract, and steer."""

    def __init__(self):
        self._lock = threading.RLock()
        self._queues = {}  # (agent, sid) -> list[dict]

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
                return item, []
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
                        return removed, []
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
            return [self.to_public(it) for it in new_q]

    def update_text(self, agent, sid, item_id, text):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        with self._lock:
            q = self._queues.get(k) or []
            for it in q:
                if it.get("id") == target:
                    it["text"] = str(text or "")
                    return self.to_public(it), [self.to_public(x) for x in q]
            return None, [self.to_public(x) for x in q]

    def clear(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            self._queues.pop(k, None)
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


_GLOBAL_TURN_QUEUE = None
_GLOBAL_TURN_QUEUE_LOCK = threading.Lock()


def get_turn_queue():
    global _GLOBAL_TURN_QUEUE
    with _GLOBAL_TURN_QUEUE_LOCK:
        if _GLOBAL_TURN_QUEUE is None:
            _GLOBAL_TURN_QUEUE = TurnQueueManager()
        return _GLOBAL_TURN_QUEUE
