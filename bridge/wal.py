"""Atomic JSON persistence, secret redaction, and streaming Write-Ahead Log (WAL)."""

import copy
import json
import os
import re
import threading
import time

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,})"
)

_IO_LOCK = threading.RLock()


def redact(text):
    """Mask common token/key shapes so logs and events never leak plaintext secrets."""
    return _SECRET_RE.sub("[REDACTED]", text) if isinstance(text, str) else text


def safe_json_load(path, default=None):
    """Load JSON file, falling back to .bak copy if the primary file is corrupt."""
    for candidate in (path, path + ".bak"):
        if not candidate or not os.path.exists(candidate):
            continue
        try:
            with open(candidate, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            continue
    return copy.deepcopy(default)


def atomic_json_save(path, obj, *, indent=1):
    """Atomically write JSON with flush, .bak rolling backup, and Windows lock-retry safety."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}.{threading.get_ident()}"
    bak = path + ".bak"
    with _IO_LOCK:
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=indent)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            if os.path.exists(path):
                try:
                    with open(path, "rb") as rf:
                        old = rf.read()
                    if old.strip():
                        with open(bak + ".tmp", "wb") as bf:
                            bf.write(old)
                            bf.flush()
                        os.replace(bak + ".tmp", bak)
                except OSError:
                    pass
            for attempt in range(4):
                try:
                    os.replace(tmp, path)
                    break
                except OSError:
                    if attempt < 3:
                        time.sleep(0.015 * (2 ** attempt))
                    else:
                        raise
        finally:
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except OSError:
                pass
            try:
                if os.path.exists(bak + ".tmp"):
                    os.remove(bak + ".tmp")
            except OSError:
                pass


def _safe_id(val):
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(val or ""))[:96] or "unknown"


class StreamWAL:
    """Throttled Write-Ahead Log preserving live thought/text/plan progress across crashes."""

    def __init__(self, wal_dir, flush_interval_s=1.0):
        self.wal_dir = wal_dir
        self.flush_interval_s = float(flush_interval_s)
        self._lock = threading.Lock()
        self._mem = {}         # (agent, sid) -> dict
        self._last_flush = {}  # (agent, sid) -> float monotonic

    def _path(self, agent, sid):
        return os.path.join(self.wal_dir, f"{_safe_id(agent)}_{_safe_id(sid)}.json")

    def update(self, agent, sid, *, text=None, steps=None, plan_steps=None, plan_review=None, force=False):
        if not agent or not sid:
            return
        key = (str(agent), str(sid))
        now_ms = int(time.time() * 1000)
        mono = time.monotonic()
        snapshot = None
        with self._lock:
            entry = self._mem.get(key)
            if entry is None:
                entry = {
                    "agent": key[0],
                    "id": key[1],
                    "pid": os.getpid(),
                    "started_ms": now_ms,
                    "updated_ms": now_ms,
                    "text": "",
                    "steps": [],
                    "planSteps": [],
                    "planReview": None,
                }
                self._mem[key] = entry
            if text is not None:
                entry["text"] = str(text)[-120000:]
            if steps is not None:
                entry["steps"] = list(steps)[-40:]
            if plan_steps is not None:
                entry["planSteps"] = list(plan_steps)[-60:]
            if plan_review is not None:
                entry["planReview"] = dict(plan_review) if isinstance(plan_review, dict) else plan_review
            entry["updated_ms"] = now_ms
            entry["pid"] = os.getpid()

            last = self._last_flush.get(key, 0.0)
            if force or (mono - last) >= self.flush_interval_s:
                self._last_flush[key] = mono
                snapshot = copy.deepcopy(entry)

        if snapshot is not None:
            try:
                os.makedirs(self.wal_dir, exist_ok=True)
                atomic_json_save(self._path(key[0], key[1]), snapshot, indent=None)
            except OSError:
                pass

    def flush(self, agent, sid):
        key = (str(agent), str(sid))
        with self._lock:
            entry = self._mem.get(key)
            if not entry:
                return
            self._last_flush[key] = time.monotonic()
            snapshot = copy.deepcopy(entry)
        try:
            os.makedirs(self.wal_dir, exist_ok=True)
            atomic_json_save(self._path(key[0], key[1]), snapshot, indent=None)
        except OSError:
            pass

    def read(self, agent, sid):
        if not agent or not sid:
            return None
        key = (str(agent), str(sid))
        with self._lock:
            if key in self._mem:
                return copy.deepcopy(self._mem[key])
        return safe_json_load(self._path(agent, sid), None)

    def clear(self, agent, sid):
        if not agent or not sid:
            return
        key = (str(agent), str(sid))
        with self._lock:
            self._mem.pop(key, None)
            self._last_flush.pop(key, None)
        p = self._path(agent, sid)
        base_tmp_prefix = os.path.basename(p) + ".tmp."
        for cand in (p, p + ".bak", p + ".tmp"):
            try:
                if os.path.exists(cand):
                    os.remove(cand)
            except OSError:
                pass
        if os.path.isdir(self.wal_dir):
            try:
                for fn in os.listdir(self.wal_dir):
                    if fn.startswith(base_tmp_prefix):
                        try:
                            os.remove(os.path.join(self.wal_dir, fn))
                        except OSError:
                            pass
            except OSError:
                pass

    def scan_orphans(self, current_pid=None):
        """Return WAL records left by previous bridge processes (older than 7d are pruned)."""
        if current_pid is None:
            current_pid = os.getpid()
        out = []
        if not os.path.isdir(self.wal_dir):
            return out
        cutoff_ms = int(time.time() * 1000) - 7 * 86400 * 1000
        for name in os.listdir(self.wal_dir):
            if not name.endswith(".json"):
                continue
            p = os.path.join(self.wal_dir, name)
            rec = safe_json_load(p, None)
            if not isinstance(rec, dict):
                continue
            if int(rec.get("updated_ms") or 0) < cutoff_ms:
                try:
                    os.remove(p)
                except OSError:
                    pass
                continue
            if int(rec.get("pid") or 0) != int(current_pid):
                out.append(rec)
        return out
