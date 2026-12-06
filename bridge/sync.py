"""Delta sync helpers (version hashes, incremental transcript slices, SSE replay buffer)."""

import hashlib
import json
import threading
import time
from collections import deque


def compute_ver(payload):
    """Compute compact 12-char SHA-1 hash for list/overview responses."""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:12]


def apply_delta_transcript(msgs, after_idx):
    """Slice transcript messages whose stable idx > after_idx."""
    total = len(msgs or ())
    if after_idx is None or after_idx < 0:
        return list(msgs or ()), total, False
    filtered = [m for m in (msgs or ()) if int(m.get("idx", -1)) > int(after_idx)]
    return filtered, total, True


class SseReplayBuffer:
    """Per-session bounded ring buffer assigning monotonic event_id for Last-Event-ID resume."""

    def __init__(self, maxlen=150):
        self.maxlen = int(maxlen)
        self._lock = threading.Lock()
        self._seq = {}      # key -> int
        self._buf = {}      # key -> deque[(eid, dict)]
        self._updated = {}  # key -> float

    def record(self, key, ev):
        now = time.time()
        with self._lock:
            self._prune_unlocked(now)
            eid = self._seq.get(key, 0) + 1
            self._seq[key] = eid
            dq = self._buf.get(key)
            if dq is None:
                dq = deque(maxlen=self.maxlen)
                self._buf[key] = dq
            item = dict(ev or {})
            item["event_id"] = eid
            dq.append((eid, item))
            self._updated[key] = now
            return eid, item

    def replay_since(self, key, last_event_id):
        """Return (can_resume: bool, missed_events: list[dict], latest_id: int)."""
        with self._lock:
            dq = self._buf.get(key)
            latest = self._seq.get(key, 0)
            if not dq or last_event_id is None or last_event_id <= 0:
                return False, [], latest
            oldest_id = dq[0][0]
            if last_event_id + 1 < oldest_id:
                return False, [], latest
            missed = [dict(ev) for eid, ev in dq if eid > last_event_id]
            return True, missed, latest

    def clear(self, key):
        with self._lock:
            self._buf.pop(key, None)
            self._seq.pop(key, None)
            self._updated.pop(key, None)

    def _prune_unlocked(self, now):
        cutoff = now - 3600
        stale = [k for k, ts in self._updated.items() if ts < cutoff]
        for k in stale:
            self._updated.pop(k, None)
            self._buf.pop(k, None)
            self._seq.pop(k, None)


_DEFAULT_SSE_BUF = None
_BUF_LOCK = threading.Lock()


def get_sse_buffer():
    global _DEFAULT_SSE_BUF
    if _DEFAULT_SSE_BUF is None:
        with _BUF_LOCK:
            if _DEFAULT_SSE_BUF is None:
                _DEFAULT_SSE_BUF = SseReplayBuffer()
    return _DEFAULT_SSE_BUF
