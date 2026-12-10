"""Lightweight, stdlib-only local diagnostic JSONL logger with 7-day automatic retention.

Writes compact chronological JSONL records into ``<base_dir>/data/logs/bridge-YYYY-MM-DD.jsonl``
with automatic expired-file pruning, daily spillover rotation, credential redaction, and
per-key cooldown deduplication to avoid log floods.
"""

import datetime as dt
import os
import re
import threading
import time
import json

DEFAULT_RETENTION_DAYS = 7
DEFAULT_MAX_DAILY_BYTES = 20 * 1024 * 1024
DEFAULT_MAX_SPILL_FILES = 3
_DEDUPE_MAX_ENTRIES = 512

_LOG_FILE_RE = re.compile(r"^bridge-(\d{4}-\d{2}-\d{2})(?:\.(\d+))?\.jsonl$")
_LEVEL_RANK = {"INFO": 10, "WARN": 20, "ERROR": 30}
_LONG_FIELDS = {"err", "error", "detail", "reason", "tb", "stderr_tail"}

_REDACT_PATTERNS = (
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-+/=]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"([?&](?:token|csrf|csrf_token|api_?key|secret|password|auth|sig|signature)=)[^&\s]+", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:authorization|cookie|set-cookie|x-csrf-token|api_?key|secret|password)\s*[:=]\s*)[^\s,;]+", re.IGNORECASE), r"\1[REDACTED]"),
)


def redact_text(text):
    """Scrub credentials/tokens/cookies from log string values."""
    s = str(text or "")
    for pat, repl in _REDACT_PATTERNS:
        s = pat.sub(repl, s)
    return s


def _env_int(name, default, min_val=1):
    try:
        raw = os.environ.get(name, "").strip()
        if not raw:
            return default
        return max(min_val, int(raw))
    except Exception:
        return default


def _local_now():
    return dt.datetime.now().astimezone()


class DiagLogger:
    """Thread-safe daily JSONL diagnostic logger with automatic expired file cleanup."""

    def __init__(self, base_dir, retention_days=None, max_daily_bytes=None):
        self.base_dir = os.path.abspath(str(base_dir or "."))
        self.log_dir = os.path.join(self.base_dir, "data", "logs")
        self.retention_days = (
            max(1, int(retention_days))
            if retention_days is not None
            else _env_int("AGY_LOG_RETENTION_DAYS", DEFAULT_RETENTION_DAYS, 1)
        )
        self.max_daily_bytes = (
            max(256, int(max_daily_bytes))
            if max_daily_bytes is not None
            else _env_int("AGY_LOG_MAX_DAILY_BYTES", DEFAULT_MAX_DAILY_BYTES, 1024)
        )
        self._lock = threading.Lock()
        self._dedupe = {}
        self._last_date_str = ""
        self._last_prune_ts = 0.0
        try:
            self.prune_expired()
        except Exception:
            pass

    def prune_expired(self, now_date=None):
        """Delete daily log files (including .N spill files) older than retention_days."""
        today = now_date if isinstance(now_date, dt.date) else _local_now().date()
        deleted = []
        with self._lock:
            if not os.path.isdir(self.log_dir):
                self._last_prune_ts = time.monotonic()
                return deleted
            try:
                entries = os.listdir(self.log_dir)
            except OSError:
                return deleted
            now_epoch = time.time()
            for fn in entries:
                fp = os.path.join(self.log_dir, fn)
                m = _LOG_FILE_RE.match(fn)
                if m:
                    try:
                        f_date = dt.date.fromisoformat(m.group(1))
                    except ValueError:
                        continue
                    if (today - f_date).days >= self.retention_days:
                        try:
                            os.remove(fp)
                            deleted.append(fn)
                        except OSError:
                            pass
                elif fn.endswith(".tmp"):
                    try:
                        st = os.stat(fp)
                        if (now_epoch - float(st.st_mtime)) >= 86400.0:
                            os.remove(fp)
                            deleted.append(fn)
                    except OSError:
                        pass
            self._last_prune_ts = time.monotonic()
        return deleted

    def _rotate_spill_locked(self, active_path):
        try:
            if not os.path.exists(active_path) or os.path.getsize(active_path) <= self.max_daily_bytes:
                return
        except OSError:
            return
        for idx in range(DEFAULT_MAX_SPILL_FILES, 0, -1):
            src = active_path if idx == 1 else f"{active_path[:-6]}.{idx - 1}.jsonl"
            dst = f"{active_path[:-6]}.{idx}.jsonl"
            if not os.path.exists(src):
                continue
            try:
                if idx == DEFAULT_MAX_SPILL_FILES and os.path.exists(dst):
                    os.remove(dst)
                os.replace(src, dst)
            except OSError:
                pass

    _RESERVED_FIELDS = {"ts", "lvl", "cat", "ev", "pid"}

    def _format_fields(self, fields):
        out = {}
        for k, v in fields.items():
            if k in self._RESERVED_FIELDS:
                continue
            if v is None or v == "":
                continue
            if isinstance(v, (list, tuple)) and not v:
                continue
            if isinstance(v, str):
                cap = 600 if k in _LONG_FIELDS else 320
                out[k] = redact_text(v)[:cap]
            elif isinstance(v, (list, tuple)):
                cleaned = []
                for item in v[:20]:
                    if isinstance(item, str):
                        cleaned.append(redact_text(item)[:200])
                    else:
                        cleaned.append(item)
                out[k] = cleaned
            else:
                out[k] = v
        return out

    def log(self, level, cat, event, /, *, dedupe_key="", cooldown_s=0.0, **fields):
        """Append a compact diagnostic event if not suppressed by cooldown deduplication."""
        lvl = str(level or "INFO").strip().upper()
        if lvl not in _LEVEL_RANK:
            lvl = "INFO"
        now_dt = _local_now()
        date_str = now_dt.strftime("%Y-%m-%d")
        ts_str = now_dt.isoformat(timespec="milliseconds")
        now_mono = time.monotonic()

        suppressed = 0
        with self._lock:
            if dedupe_key and cooldown_s and float(cooldown_s) > 0:
                dkey = str(dedupe_key)
                prev = self._dedupe.get(dkey)
                if prev is not None and (now_mono - prev["last_ts"]) < float(cooldown_s):
                    prev["suppressed"] = int(prev.get("suppressed") or 0) + 1
                    return False
                if prev is not None:
                    suppressed = int(prev.get("suppressed") or 0)
                if dkey not in self._dedupe and len(self._dedupe) >= _DEDUPE_MAX_ENTRIES:
                    oldest_k = min(self._dedupe.items(), key=lambda kv: kv[1]["last_ts"])[0]
                    self._dedupe.pop(oldest_k, None)
                self._dedupe[dkey] = {"last_ts": now_mono, "suppressed": 0}

            rec = {
                "ts": ts_str,
                "lvl": lvl,
                "cat": str(cat or "general"),
                "ev": str(event or "event"),
                "pid": os.getpid(),
            }
            if suppressed > 0:
                rec["suppressed"] = suppressed
            rec.update(self._format_fields(fields))
            line = json.dumps(rec, ensure_ascii=False) + "\n"

            need_prune = (
                (self._last_date_str and self._last_date_str != date_str)
                or (self._last_prune_ts == 0.0)
                or ((now_mono - self._last_prune_ts) >= 3600.0)
            )
            self._last_date_str = date_str

        if need_prune:
            self.prune_expired(now_date=now_dt.date())

        with self._lock:
            try:
                os.makedirs(self.log_dir, exist_ok=True)
                active_path = os.path.join(self.log_dir, f"bridge-{date_str}.jsonl")
                self._rotate_spill_locked(active_path)
                with open(active_path, "a", encoding="utf-8") as f:
                    f.write(line)
                return True
            except OSError:
                return False

    def info(self, cat, event, **fields):
        return self.log("INFO", cat, event, **fields)

    def warn(self, cat, event, **fields):
        return self.log("WARN", cat, event, **fields)

    def error(self, cat, event, **fields):
        return self.log("ERROR", cat, event, **fields)

    def list_files(self):
        """Return log file metadata sorted newest date first (active file before spill files)."""
        out = []
        with self._lock:
            if not os.path.isdir(self.log_dir):
                return out
            try:
                names = os.listdir(self.log_dir)
            except OSError:
                return out
            parsed = []
            for fn in names:
                m = _LOG_FILE_RE.match(fn)
                if not m:
                    continue
                fp = os.path.join(self.log_dir, fn)
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                parsed.append((
                    m.group(1),
                    int(m.group(2) or 0),
                    {
                        "name": fn,
                        "date": m.group(1),
                        "size": int(st.st_size),
                        "mtime_ms": int(st.st_mtime * 1000),
                    },
                ))
            parsed.sort(key=lambda x: (x[0], -x[1]), reverse=True)
            out = [x[2] for x in parsed]
        return out

    def query(self, *, days=1, level="", cat="", q="", limit=200):
        """Read matching entries across recent days, returned in chronological order."""
        try:
            days_n = max(1, min(self.retention_days, int(days or 1)))
        except Exception:
            days_n = 1
        try:
            lim = max(1, min(1000, int(limit or 200)))
        except Exception:
            lim = 200
        lvl_req = str(level or "").strip().upper()
        min_rank = _LEVEL_RANK.get(lvl_req, 0)
        cat_req = str(cat or "").strip().lower()
        q_req = str(q or "").strip().lower()

        today = _local_now().date()
        cutoff = today - dt.timedelta(days=days_n - 1)
        files = self.list_files()
        target_files = [f for f in files if f["date"] >= cutoff.isoformat()]

        # Read newest-to-oldest until limit collected, then reverse for chronological view.
        collected = []
        for fmeta in target_files:
            fp = os.path.join(self.log_dir, fmeta["name"])
            try:
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
            except OSError:
                continue
            for raw_line in reversed(lines):
                s = raw_line.strip()
                if not s:
                    continue
                try:
                    rec = json.loads(s)
                except Exception:
                    continue
                if min_rank and _LEVEL_RANK.get(str(rec.get("lvl") or "").upper(), 0) < min_rank:
                    continue
                if cat_req and str(rec.get("cat") or "").lower() != cat_req:
                    continue
                if q_req and q_req not in s.lower():
                    continue
                collected.append(rec)
                if len(collected) >= lim:
                    break
            if len(collected) >= lim:
                break

        collected.reverse()
        return {
            "dir": self.log_dir,
            "retentionDays": self.retention_days,
            "files": files,
            "count": len(collected),
            "entries": collected,
        }


_LOGGER_LOCK = threading.Lock()
_DEFAULT_LOGGER = None
_LOGGERS_BY_DIR = {}


def init_diag_logger(base_dir, retention_days=None, max_daily_bytes=None):
    """Initialize and set the process-wide default DiagLogger."""
    global _DEFAULT_LOGGER
    norm = os.path.abspath(str(base_dir or "."))
    with _LOGGER_LOCK:
        if retention_days is None and max_daily_bytes is None and norm in _LOGGERS_BY_DIR:
            _DEFAULT_LOGGER = _LOGGERS_BY_DIR[norm]
            return _DEFAULT_LOGGER
        inst = DiagLogger(norm, retention_days=retention_days, max_daily_bytes=max_daily_bytes)
        _LOGGERS_BY_DIR[norm] = inst
        _DEFAULT_LOGGER = inst
        return inst


def get_diag_logger(base_dir=None):
    """Return logger for base_dir (or process default initialized via init_diag_logger)."""
    global _DEFAULT_LOGGER
    if base_dir is not None:
        norm = os.path.abspath(str(base_dir))
        with _LOGGER_LOCK:
            inst = _LOGGERS_BY_DIR.get(norm)
            if inst is None:
                inst = DiagLogger(norm)
                _LOGGERS_BY_DIR[norm] = inst
                if _DEFAULT_LOGGER is None:
                    _DEFAULT_LOGGER = inst
            return inst
    with _LOGGER_LOCK:
        return _DEFAULT_LOGGER


def diag_log(level, cat, event, /, *, dedupe_key="", cooldown_s=0.0, **fields):
    """Safely emit a diagnostic log record to the default logger (no-op if uninitialized)."""
    logger = get_diag_logger()
    if logger is None:
        return False
    try:
        return logger.log(level, cat, event, dedupe_key=dedupe_key, cooldown_s=cooldown_s, **fields)
    except Exception:
        return False
