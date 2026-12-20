"""Per-session FIFO. Only a persisted claim may hand off a message to an agent."""

import copy
import hashlib
import json
import os
import threading
import time
import uuid
from contextlib import contextmanager

from .wal import atomic_json_save, safe_json_load
from .queue_store import QueueStore


class QueueVersionError(ValueError):
    code = "QUEUE_VERSION_CONFLICT"


def _check_version(item, expected):
    if expected is not None and int(item.get("updatedAt") or item.get("createdAt") or 0) != int(expected):
        raise QueueVersionError("排队消息已在其他设备更新，请核对最新内容")


class TurnQueueManager:
    """Durable per-(agent, session_id) FIFO queue supporting pause/resume, recall, drag reorder, edit, and steer."""

    def __init__(self, persist_path="", *, sqlite=False):
        self._lock = threading.RLock()
        self._queues = {}  # (agent, sid) -> list[dict]
        self._paused = set()  # set of (agent, sid)
        self._editing = {}  # (agent, sid) -> item_id -> (private browser token, deadline)
        self._claims = {}
        self._persist_path = str(persist_path or "").strip()
        self._store = QueueStore(self._persist_path) if sqlite and self._persist_path else None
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
        if self._store:
            self._queues, self._paused, self._claims = self._store.load()
        else:
            self._queues, self._paused = self._read_disk_state()
            raw = safe_json_load(self._persist_path, {}) or {}
            self._claims = {tuple(k.split(":", 1)): v for k, v in raw.get("claims", {}).items()}
        # The editing browser may not reconnect after restart. Pause rather than
        # silently dispatching the pre-edit text. Tokens are never persisted.
        for key, items in self._queues.items():
            for item in items:
                if item.pop("_editingActive", False):
                    self._paused.add(key)
        # No lease expiry: a write may have reached an external process before
        # we lost the ack. Only an explicit reconciliation may clear this.
        for key, claim in self._claims.items():
            claim["deliveryUnknown"] = True
            self._paused.add(key)

    def _save_locked(self, keys, alias=None):
        if self._store:
            self._store.save(keys, self._queues, self._paused, self._claims, alias)
            return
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
        claims = {f"{ag}:{sid}": it for (ag, sid), it in self._claims.items()}
        atomic_json_save(self._persist_path, {"queues": serialized, "paused": paused_list,
                                              "claims": claims}, indent=1)

    @contextmanager
    def _mutation(self, *keys, disk_state=None, alias=None):
        """Restore touched sessions if their synchronous write fails."""
        with self._lock:
            path = self._persist_path
            previous = {
                key: (copy.deepcopy(self._queues.get(key)),
                      key in self._paused, self._editing.get(key, {}).copy(),
                      copy.deepcopy(self._claims.get(key)))
                for key in keys
            }
            try:
                yield
                if disk_state is not None:
                    changed = (self._queues, self._paused) != disk_state
                else:
                    changed = any(
                        self._queues.get(key) != queue or (key in self._paused) != paused
                        or claim != self._claims.get(key)
                        for key, (queue, paused, _, claim) in previous.items()
                    )
                if changed or alias:
                    self._save_locked(keys, alias)
            except Exception:
                self._persist_path = path
                for key, (queue, paused, editing, claim) in previous.items():
                    if claim:
                        self._claims[key] = claim
                    else:
                        self._claims.pop(key, None)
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
            **({"deliveryUnknown": True, "canSteer": False, "canEdit": False,
                "canStart": False, "canRemove": True, "canRecall": False,
                "canReorder": False} if item.get("deliveryUnknown") else {}),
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
        items = [self.to_public(it, ed) for it in (self._queues.get(k) or ())]
        claim = self._claims.get(k)
        if claim and claim.get("deliveryUnknown"):
            items.insert(0, self.to_public(claim))
        return items

    def _version(self, key):
        order = [(it["id"], it.get("updatedAt")) for it in self._queues.get(key, ())]
        claim = self._claims.get(key, {})
        raw = [order, key in self._paused, claim.get("_claim"), claim.get("deliveryUnknown")]
        return hashlib.sha256(json.dumps(raw).encode()).hexdigest()[:24]

    def _check_queue_version(self, key, expected):
        if expected and self._version(key) != expected:
            raise QueueVersionError("队列已在其他设备更新，请核对后重试")

    def snapshot(self, agent, sid):
        key = self._key(agent, sid)
        self._expire_editors(key)
        with self._lock:
            items = self._public_list_locked(key)
            claim = self._claims.get(key)
            if claim and "_displayPosition" in claim and not claim.get("deliveryUnknown"):
                items.insert(claim["_displayPosition"], {
                    **self.to_public(claim), "dispatching": True, "canEdit": False, "canRemove": False,
                    "canRecall": False, "canReorder": False, "canSteer": False, "canStart": False,
                    "canStopAndSend": False,
                })
            return items, key in self._paused, self._version(key)

    def claim(self, agent, sid, item_id=None, *, expected=None, force=False, show_pending=False):
        """Atomically reserve one item. Only its token can settle this handoff."""
        key = self._key(agent, sid)
        self._expire_editors(key)
        with self._mutation(key):
            queue = self._queues.get(key, [])
            if key in self._claims or (key in self._paused and not force):
                return None, self._public_list_locked(key)
            index = next((i for i, it in enumerate(queue) if item_id is None or it["id"] == item_id), None)
            if index is None or queue[index]["id"] in self._editing.get(key, ()):
                return None, self._public_list_locked(key)
            item = queue[index]
            _check_version(item, expected)
            self._claims[key] = {**queue.pop(index), "_claim": uuid.uuid4().hex}
            if show_pending:
                self._claims[key]["_displayPosition"] = index
            if not queue:
                self._queues.pop(key, None)
            return copy.deepcopy(self._claims[key]), self._public_list_locked(key)

    def settle(self, agent, sid, item, outcome, *, confirmed=False):
        """Release only an explicit rejection. An ambiguous send freezes this FIFO."""
        if not item or not item.get("_claim"):
            return False
        key = self._key(agent, sid)
        with self._mutation(key):
            claim = self._claims.get(key)
            if not claim or claim["_claim"] != item["_claim"] or (claim.get("deliveryUnknown")
                    and (outcome == "unknown" or not confirmed)):
                return False
            if outcome == "unknown":
                claim["deliveryUnknown"] = True
                claim["updatedAt"] = max(int(time.time() * 1000), int(claim.get("updatedAt") or 0) + 1)
                self._paused.add(key)
            elif outcome in ("accepted", "rejected"):
                self._claims.pop(key)
                if outcome == "rejected":
                    claim.pop("_claim")
                    index = claim.pop("_displayPosition", 0)
                    self._queues.setdefault(key, []).insert(index, claim)
                elif not self._queues.get(key):
                    self._paused.discard(key)
            else:
                raise ValueError("无效的投递结果")
            return True

    def has_claim(self, agent, sid):
        with self._lock:
            return self._key(agent, sid) in self._claims

    def _clear_editing_id_locked(self, k, item_id):
        owners = self._editing.get(k)
        if not owners:
            return
        target = str(item_id or "").strip()
        owners.pop(target, None)
        for item in self._queues.get(k, ()):
            if item.get("id") == target:
                item.pop("_editingActive", None)
                break
        if not owners:
            self._editing.pop(k, None)

    def _expire_editors(self, k):
        with self._lock:
            now = time.monotonic()
            stale = [iid for iid, (_, end) in self._editing.get(k, {}).items() if now >= end]
            if stale:
                with self._mutation(k):
                    self._paused.add(k)
                    for iid in stale:
                        self._clear_editing_id_locked(k, iid)

    @staticmethod
    def _edit_token(value):
        if value is None:
            return ""  # legacy client
        if not isinstance(value, str) or not value.strip() or len(value) > 160:
            raise QueueVersionError("无效的排队编辑标识")
        return value

    def set_editing(self, agent, sid, item_id, editing=True, *, expected=None, token=None):
        """Only the editor which acquired a lease may release it."""
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        if not target:
            return False
        token = self._edit_token(token)
        self._expire_editors(k)
        with self._mutation(k):
            active = self._editing.get(k, {}).get(target)
            if not editing:
                if not active or token != active[0]:
                    return False
                self._clear_editing_id_locked(k, target)
                return True
            item = next((it for it in self._queues.get(k, ()) if it.get("id") == target), None)
            if not item:
                return False
            _check_version(item, expected)
            if active and token != active[0]:
                raise QueueVersionError("该条排队消息正在其他窗口编辑")
            self._editing.setdefault(k, {})[target] = (token, time.monotonic() + 1800)
            if token:
                item["_editingActive"] = True
            return True

    def is_item_editing(self, agent, sid, item_id):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        self._expire_editors(k)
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
                    if ag == agent and items and (ag, sid) not in self._paused
                    and (ag, sid) not in self._claims]

    def is_paused(self, agent, sid):
        k = self._key(agent, sid)
        with self._lock:
            return k in self._paused

    def set_paused(self, agent, sid, paused, *, expected=None):
        k = self._key(agent, sid)
        self._expire_editors(k)
        with self._mutation(k):
            self._check_queue_version(k, expected)
            if not paused and self._claims.get(k, {}).get("deliveryUnknown"):
                raise QueueVersionError("上一条投递结果未知，请核对记录并移除待核对项")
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
            claimed = self._claims.get(k)
            if claimed and clean_mid and clean_mid in (claimed.get("mid"), claimed.get("id")):
                return self.to_public(claimed), self._public_list_locked(k)
            q = self._queues.setdefault(k, [])
            if clean_mid:
                for idx, existing in enumerate(q):
                    if existing.get("mid") == clean_mid:
                        if front and idx > 0:
                            q.pop(idx)
                            q.insert(0, existing)
                        return self.to_public(existing), self._public_list_locked(k)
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
            return self.to_public(item), self._public_list_locked(k)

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
        if raw_item.get("_claim"):
            # Only a pending steer that has not been written can be restored.
            # A completed or unknown token cannot be released by a late caller.
            self.settle(agent, sid, raw_item, "rejected")
            return None, self.list_items(agent, sid)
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

    def extract(self, agent, sid, item_id, *, expected=None, dismiss=False):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        if not target:
            return None, self.list_items(agent, sid)
        self._expire_editors(k)
        with self._mutation(k):
            if target in self._editing.get(k, {}):
                raise QueueVersionError("该消息正在编辑，请先结束编辑")
            claim = self._claims.get(k)
            if claim and claim["id"] == target:
                if not (dismiss and claim.get("deliveryUnknown") and expected is not None):
                    raise QueueVersionError("消息正在交接或待核对，不能执行该操作")
                _check_version(claim, expected)
                self._claims.pop(k)
                if not self._queues.get(k):
                    self._paused.discard(k)
                return claim, self._public_list_locked(k)
            q = self._queues.get(k)
            if not q:
                return None, self._public_list_locked(k)
            for idx, it in enumerate(q):
                if it.get("id") == target:
                    _check_version(it, expected)
                    removed = copy.deepcopy(q.pop(idx))
                    self._clear_editing_id_locked(k, target)
                    if not q:
                        self._queues.pop(k, None)
                        if k not in self._claims:
                            self._paused.discard(k)
                        self._editing.pop(k, None)
                        return removed, []
                    return removed, self._public_list_locked(k)
            return None, self._public_list_locked(k)

    def reorder(self, agent, sid, ordered_ids, *, expected=None):
        k = self._key(agent, sid)
        ids = [str(x or "").strip() for x in (ordered_ids or []) if str(x or "").strip()]
        self._expire_editors(k)
        with self._mutation(k):
            self._check_queue_version(k, expected)
            if self._editing.get(k):
                raise QueueVersionError("有消息正在编辑，无法重排队列")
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

    def update_item(self, agent, sid, item_id, *, text=None, raw_text=None, contexts=None, attachments=None, att_metas=None, expected=None, token=None):
        k = self._key(agent, sid)
        target = str(item_id or "").strip()
        token = self._edit_token(token)
        self._expire_editors(k)
        with self._mutation(k):
            active = self._editing.get(k, {}).get(target)
            if (active and active[0] != token) or (not active and token):
                raise QueueVersionError("编辑已失效或由另一窗口持有，请保留修改并重新编辑")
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

    def clear(self, agent, sid, *, expected=None):
        k = self._key(agent, sid)
        self._expire_editors(k)
        with self._mutation(k):
            self._check_queue_version(k, expected)
            if self._editing.get(k):
                raise QueueVersionError("有消息正在编辑，无法清空队列")
            if k in self._claims:
                raise QueueVersionError("正在交接或待核对的消息不可批量清除")
            self._queues.pop(k, None)
            self._paused.discard(k)
            self._editing.pop(k, None)
        return []

    def transfer_session(self, agent, old_sid, new_sid):
        k_old = self._key(agent, old_sid)
        k_new = self._key(agent, new_sid)
        if k_old == k_new:
            return
        with self._mutation(k_old, k_new, alias=(k_old, k_new)):
            if k_old in self._claims:
                if k_new in self._claims:
                    raise QueueVersionError("目标会话已有消息正在交接")
                self._claims[k_new] = self._claims.pop(k_old)
            old_q = self._queues.pop(k_old, None)
            was_paused = k_old in self._paused
            old_editing = self._editing.pop(k_old, None)
            self._paused.discard(k_old)
            if was_paused:
                self._paused.add(k_new)
            if not old_q:
                return
            dst = self._queues.setdefault(k_new, [])
            seen_ids = {it.get("id") for it in dst}
            for it in old_q:
                if it.get("id") not in seen_ids:
                    dst.append(it)
            if old_editing:
                self._editing.setdefault(k_new, {}).update(old_editing)


_GLOBAL_TURN_QUEUE = None
_GLOBAL_TURN_QUEUE_LOCK = threading.Lock()


def get_turn_queue(base_dir=""):
    global _GLOBAL_TURN_QUEUE
    persist_path = os.path.join(base_dir, "data", "turn_queues.json") if base_dir else ""
    with _GLOBAL_TURN_QUEUE_LOCK:
        if _GLOBAL_TURN_QUEUE is None:
            _GLOBAL_TURN_QUEUE = TurnQueueManager(persist_path=persist_path, sqlite=True)
        elif persist_path and not _GLOBAL_TURN_QUEUE._persist_path:
            _GLOBAL_TURN_QUEUE.bind_persist_path(persist_path)
        return _GLOBAL_TURN_QUEUE
