"""Delta sync helpers (version hashes, incremental transcript slices, SSE replay buffer)."""

import hashlib
import json
import threading
import time
from collections import deque
from contextlib import contextmanager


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


def transcript_page(messages, query, limit):
    """Page a contiguous, zero-based transcript without renumbering its rows.

    Legacy after_idx requests deliberately return the entire missing suffix.
    """
    total = len(messages)
    limit = max(1, min(100, int(limit)))
    start, end, delta = max(0, total - limit), total, False
    if "before_idx" in query:
        end = max(0, min(total, int(query["before_idx"][0])))
        start = max(0, end - limit)
    elif "around_idx" in query:
        pivot = int(query["around_idx"][0])
        start = max(0, min(total - limit, pivot - limit // 2))
        end = min(total, start + limit)
    elif "after_idx" in query:
        after = int(query["after_idx"][0])
        start = max(0, min(total, after + 1))
        delta = after >= 0
    return {"messages": messages[start:end], "totalCount": total, "delta": delta,
            "hasBefore": start > 0, "hasAfter": end < total}


class _Observation:
    def __init__(self):
        self.lock = threading.Lock()
        self.watchers = 0
        self.expires = 0
        self.value = None

    def sample(self, read, interval=0.85):
        # Only the first subscriber in a polling interval reads the source.
        # Network writes and sleeps always happen outside this lock.
        with self.lock:
            if time.monotonic() >= self.expires:
                self.value = read()
                self.expires = time.monotonic() + interval
            return self.value


class DesktopObservers:
    """Share one demand-driven observation per source and release it on detach."""
    def __init__(self):
        self._lock = threading.Lock()
        self._active = {}

    @contextmanager
    def watch(self, key):
        with self._lock:
            observer = self._active.setdefault(key, _Observation())
            observer.watchers += 1
        try:
            yield observer
        finally:
            with self._lock:
                observer.watchers -= 1
                if not observer.watchers:
                    del self._active[key]


class SseReplayBuffer:
    """Per-session bounded ring buffer assigning monotonic event_id for Last-Event-ID resume."""

    def __init__(self, maxlen=150):
        self.maxlen = int(maxlen)
        self._lock = threading.Lock()
        self._seq = {}      # key -> int
        self._watermark = 0
        self._buf = {}      # key -> deque[(eid, dict)]
        self._updated = {}  # key -> float

    def record(self, key, ev):
        now = time.time()
        with self._lock:
            self._prune_unlocked(now)
            dq = self._buf.get(key)
            if not dq or dq[-1][1].get("type") in ("done", "error") or (ev or {}).get("type") == "turn_handoff":
                # Retain numeric Last-Event-ID compatibility (JS safe integer).
                # A previous process, expired ring or terminal turn cannot resume.
                # Leave a gap between generations, including clear/expiry.
                self._seq[key] = max(time.time_ns() // 1000, self._watermark + 2)
                dq = deque(maxlen=self.maxlen)
                self._buf[key] = dq
            eid = self._seq[key] + 1
            self._watermark = max(self._watermark, eid)
            self._seq[key] = eid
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
            if last_event_id > latest or last_event_id + 1 < oldest_id:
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
