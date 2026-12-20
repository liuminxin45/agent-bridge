"""Thread-safe per-session native turn queue manager (stdlib-only) with durable JSON backing."""

import copy
import os
import threading
import time
import uuid
from contextlib import contextmanager

from .wal import atomic_json_save, safe_json_load


class QueueVersionError(ValueError):
    code = "QUEUE_VERSION_CONFLICT"


def _check_version(item, expected):
    if expected is not None and int(item.get("updatedAt") or item.get("createdAt") or 0) != int(expected):
        raise QueueVersionError("排队消息已在其他设备更新，请核对最新内容")


class TurnQueueManager:
    """Durable per-(agent, session_id) FIFO queue supporting pause/resume, recall, drag reorder, edit, and steer."""

    def __init__(self, persist_path=""):
        self._lock = threading.RLock()
        self._queues = {}  # (agent, sid) -> list[dict]
        self._paused = set()  # set of (agent, sid)
        self._editing = {}  # (agent, sid) -> set[item_id] (in-memory only)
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
            disk_queues, disk_paused = self._read_disk_state(p)
            with self._mutation(*disk_queues, disk_state=(disk_queues, disk_paused)):
                self._persist_path = p
                for k, arr in disk_queues.items():
                    cur = self._queues.setdefault(k, [])
                    seen_ids = {it.get("id") for it in cur if isinstance(it, dict)}
                    for it in arr:
                        if it.get("id") not in seen_ids:
                            cur.append(it)
                            seen_ids.add(it.get("id"))
                for k in disk_paused:
                    if self._queues.get(k) and k not in self._paused:
                        self._paused.add(k)

    def _read_disk_state(self, persist_path=None):
        path = self._persist_path if persist_path is None else persist_path
        if not path:
            return {}, set()
        raw = safe_json_load(path, {"queues": {}, "paused": []})
        qmap = raw.get("queues") if isinstance(raw, dict) else {}
        plist = raw.get("paused") if isinstance(raw, dict) else []
        out = {}
        paused = set()
        if isinstance(qmap, dict):
            for k_str, arr in qmap.items():
                if not isinstance(k_str, str) or ":" not in k_str or not isinstance(arr, list):
                    continue
                ag, sid = k_str.split(":", 1)
                k = self._key(ag, sid)
                clean = [copy.deepcopy(it) for it in arr if isinstance(it, dict) and it.get("id")]
                if clean:
                    out[k] = clean
        if isinstance(plist, list):
            for k_str in plist:
                if isinstance(k_str, str) and ":" in k_str:
                    ag, sid = k_str.split(":", 1)
                    k = self._key(ag, sid)
                    if out.get(k):
                        paused.add(k)
        return out, paused

    def _load_locked(self):
        self._queues, self._paused = self._read_disk_state()

    def _save_locked(self):
        if not self._persist_path:
            return
        serialized = {
            f"{ag}:{sid}": items
            for (ag, sid), items in self._queues.items()
            if ag and sid and items
        }
        paused_list = sorted(
            f"{ag}:{sid}"
            for (ag, sid) in self._paused
            if ag and sid and self._queues.get((ag, sid))
        )
        atomic_json_save(self._persist_path, {"queues": serialized, "paused": paused_list}, indent=1)

    @contextmanager
    def _mutation(self, *keys, disk_state=None):
        """Restore touched sessions if their synchronous write fails."""
        with self._lock:
            path = self._persist_path
            previous = {
                key: (copy.deepcopy(self._queues.get(key)),
                      key in self._paused, self._editing.get(key, set()).copy())
                for key in keys
            }
            try:
                yield
                if disk_state is not None:
                    changed = (self._queues, self._paused) != disk_state
                else:
                    changed = any(
                        self._queues.get(key) != queue or (key in self._paused) != paused
                        for key, (queue, paused, _) in previous.items()
                    )
                if changed:
                    self._save_locked()
            except Exception:
                self._persist_path = path
                for key, (queue, paused, editing) in previous.items():
                    if queue is None:
                        self._queues.pop(key, None)
                    else:
                        self._queues[key] = queue
                    if paused:
                        self._paused.add(key)
                    else:
                        self._paused.discard(key)
                    if editing:
                        self._editing[key] = editing
                    else:
                        self._editing.pop(key, None)
                raise

    @staticmethod
    def _key(agent, sid):
        return (str(agent or "").strip().lower(), str(sid or "").strip())

    @staticmethod
    def _sanitize_att_metas(att_metas):
        out = []
        for m in (att_metas or ()):
            if not isinstance(m, dict):
                continue
            out.append({
                "id": str(m.get("id") or ""),
                "name": str(m.get("name") or "file"),
                "size": int(m.get("size") or 0),
                "mime": str(m.get("mime") or ""),
                "is_image": bool(m.get("is_image")),
                "url": str(m.get("url") or (f"/api/attachments/{m.get('id')}" if m.get("id") else "")),
            })
        return out

    @classmethod
    def to_public(cls, item, editing_ids=None):
        if not isinstance(item, dict):
            return None
        atts = list(item.get("attachments") or [])
        metas = cls._sanitize_att_metas(item.get("attMetas"))
        text_val = str(item.get("text") or "")
        raw_val = str(item.get("rawText") if item.get("rawText") is not None else text_val)
        ctxs = copy.deepcopy(list(item.get("contexts") or []))
        created_ms = int(item.get("createdAt") or 0)
        iid = str(item.get("id") or "")
        return {
            "id": iid,
            "mid": str(item.get("mid") or ""),
            "text": text_val,
            "rawText": raw_val,
            "contexts": ctxs,
            "attachments": atts,
            "attMetas": metas,
            "attCount": max(len(atts), len(metas)),
            "editing": bool(editing_ids and iid in editing_ids),
            "createdAt": created_ms,
            "updatedAt": int(item.get("updatedAt") or created_ms),
        }

    def _public_list_locked(self, k):
        ed = self._editing.get(k) or ()
        return [self.to_public(it, ed) for it in (self._queues.get(k) or ())]

    def _clear_editing_id_locked(self, k, item_id):
        s = self._editing.get(k)
        if not s:
            return
        s.discard(str(item_id or "").strip())
        if not s:
            self._editing.pop(k, None)

    def set_editing(self, agent, sid, item_id, editing=True, *, expected=None):
        """标记/解除某条排队项的编辑锁定；锁定的队首项在编辑期间不会自动出队。"""
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        if not target:
            return False
        with self._lock:
            q = self._queues.get(k) or []
            if editing:
                item = next((it for it in q if it.get("id") == target), None)
                if not item:
                    return False
                _check_version(item, expected)
                self._editing.setdefault(k, set()).add(target)
                return True
            self._clear_editing_id_locked(k, target)
            return True

    def is_item_editing(self, agent, sid, item_id):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        with self._lock:
            return target in (self._editing.get(k) or ())

    def list_items(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            return self._public_list_locked(k)

    def pending_sessions(self, agent):
        """List durable, unpaused queues to resume after a clean restart."""
        with self._lock:
            return [sid for (ag, sid), items in self._queues.items()
                    if ag == agent and items and (ag, sid) not in self._paused]

    def is_paused(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            return k in self._paused

    def set_paused(self, agent, sid, paused):
        k = self._key(agent, sid)
        with self._mutation(k):
            if paused:
                self._paused.add(k)
            else:
                self._paused.discard(k)
            return k in self._paused

    def enqueue(self, agent, sid, *, text="", raw_text=None, contexts=None, attachments=None, att_metas=None, mid="", prefs=None, front=False):
        k = self._key(agent, sid)
        clean_mid = str(mid or "").strip()
        atts = list(attachments or [])
        metas = self._sanitize_att_metas(att_metas)
        ctxs = copy.deepcopy(list(contexts or []))
        prefs_copy = copy.deepcopy(dict(prefs or {}))
        text_str = str(text or "")
        raw_str = str(raw_text if raw_text is not None else text_str)
        now_ms = int(time.time() * 1000)
        with self._mutation(k):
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
                "text": text_str,
                "rawText": raw_str,
                "contexts": ctxs,
                "attachments": atts,
                "attMetas": metas,
                "prefs": prefs_copy,
                "createdAt": now_ms,
                "updatedAt": now_ms,
            }
            if front:
                q.insert(0, item)
            else:
                q.append(item)
            return self.to_public(item), [self.to_public(it) for it in q]

    def pop_next(self, agent, sid):
        k = self._key(agent, sid)
        with self._mutation(k):
            q = self._queues.get(k)
            if not q:
                self._paused.discard(k)
                self._editing.pop(k, None)
                return None, []
            item = copy.deepcopy(q.pop(0))
            self._clear_editing_id_locked(k, item.get("id"))
            if not q:
                self._queues.pop(k, None)
                self._paused.discard(k)
                self._editing.pop(k, None)
                return item, []
            return item, self._public_list_locked(k)

    def pop_next_if_unpaused(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            if k in self._paused:
                return None, self._public_list_locked(k)
            q = self._queues.get(k)
            if not q:
                self._paused.discard(k)
                self._editing.pop(k, None)
                return None, []
            ed = self._editing.get(k)
            if ed and q[0].get("id") in ed:
                return None, self._public_list_locked(k)
            return self.pop_next(agent, sid)

    def restore_front(self, agent, sid, raw_item):
        if not isinstance(raw_item, dict):
            return None, self.list_items(agent, sid)
        k = self._key(agent, sid)
        restored = copy.deepcopy(raw_item)
        if not restored.get("id"):
            restored["id"] = "q_" + uuid.uuid4().hex[:12]
        if restored.get("rawText") is None:
            restored["rawText"] = str(restored.get("text") or "")
        restored.setdefault("contexts", [])
        restored.setdefault("attachments", [])
        restored["attMetas"] = self._sanitize_att_metas(restored.get("attMetas"))
        restored.setdefault("createdAt", int(time.time() * 1000))
        restored["updatedAt"] = int(time.time() * 1000)
        with self._mutation(k):
            q = self._queues.setdefault(k, [])
            q[:] = [it for it in q if it.get("id") != restored["id"]]
            q.insert(0, restored)
            return self.to_public(restored), [self.to_public(it) for it in q]

    def extract(self, agent, sid, item_id, *, expected=None):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        if not target:
            return None, self.list_items(agent, sid)
        with self._mutation(k):
            q = self._queues.get(k)
            if not q:
                self._paused.discard(k)
                return None, []
            for idx, it in enumerate(q):
                if it.get("id") == target:
                    _check_version(it, expected)
                    removed = copy.deepcopy(q.pop(idx))
                    self._clear_editing_id_locked(k, target)
                    if not q:
                        self._queues.pop(k, None)
                        self._paused.discard(k)
                        self._editing.pop(k, None)
                        return removed, []
                    return removed, self._public_list_locked(k)
            return None, self._public_list_locked(k)

    def reorder(self, agent, sid, ordered_ids):
        k = self._key(agent, sid)
        ids = [str(x or "").strip() for x in (ordered_ids or []) if str(x or "").strip()]
        with self._mutation(k):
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

    def update_item(self, agent, sid, item_id, *, text=None, raw_text=None, contexts=None, attachments=None, att_metas=None, expected=None):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        with self._mutation(k):
            self._clear_editing_id_locked(k, target)
            q = self._queues.get(k) or []
            for it in q:
                if it.get("id") == target:
                    _check_version(it, expected)
                    if contexts is not None:
                        it["contexts"] = copy.deepcopy(list(contexts))
                    if text is not None:
                        it["text"] = str(text)
                    if raw_text is not None:
                        it["rawText"] = str(raw_text)
                    elif text is not None and not it.get("contexts"):
                        it["rawText"] = str(text)
                    if attachments is not None:
                        it["attachments"] = list(attachments)
                    if att_metas is not None:
                        it["attMetas"] = self._sanitize_att_metas(att_metas)
                    it["updatedAt"] = max(int(time.time() * 1000), int(it.get("updatedAt") or it.get("createdAt") or 0) + 1)
                    return self.to_public(it, self._editing.get(k)), self._public_list_locked(k)
            return None, self._public_list_locked(k)

    def update_text(self, agent, sid, item_id, text):
        return self.update_item(agent, sid, item_id, text=text)

    def clear(self, agent, sid):
        k = self._key(agent, sid)
        with self._mutation(k):
            self._queues.pop(k, None)
            self._paused.discard(k)
            self._editing.pop(k, None)
        return []

    def transfer_session(self, agent, old_sid, new_sid):
        k_old = self._key(agent, old_sid)
        k_new = self._key(agent, new_sid)
        if k_old == k_new:
            return
        with self._mutation(k_old, k_new):
            old_q = self._queues.pop(k_old, None)
            was_paused = k_old in self._paused
            old_editing = self._editing.pop(k_old, None)
            self._paused.discard(k_old)
            if not old_q:
                return
            dst = self._queues.setdefault(k_new, [])
            seen_ids = {it.get("id") for it in dst}
            for it in old_q:
                if it.get("id") not in seen_ids:
                    dst.append(it)
            if was_paused:
                self._paused.add(k_new)
            if old_editing:
                self._editing.setdefault(k_new, set()).update(old_editing)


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
