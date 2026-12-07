"""Quota collection, normalization, and pace-marker calculation for Antigravity & Codex (stdlib-only)."""

import base64
import copy
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import glob
import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request

from .web_proxy import resolve_proxy_for_url

AGY_CLOUDCODE_BASE = "https://daily-cloudcode-pa.googleapis.com"
AGY_AICODE_QUOTA_URL = "https://aicode.googleapis.com/v1alpha:fetchQuotaStatus"
AGY_KEYRING_TARGET = "gemini:antigravity"
AGY_MIN_CLI_VERSION = "1.5.21"
CODEX_WHAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"

_ISO_FRAC_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$",
    re.IGNORECASE,
)
_SEMVER_RE = re.compile(r"\b(\d+)\.(\d+)\.(\d+)\b")
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_QUOTA_CACHE_TTL_S = 45.0
_AGY_ACCOUNT_META_TTL_S = 1800.0
_AGY_REFRESH_COOLDOWN_S = 30.0

_state_lock = threading.RLock()
_cache_by_agent = {}      # agent -> {"ts": float, "payload": dict}
_last_good_by_agent = {}  # agent -> dict
_cooldown_by_agent = {}   # agent -> {"until": float, "strikes": int}
_inflight_events = {}     # agent -> threading.Event
_inflight_results = {}    # agent -> dict

_agy_token_cache = None   # {"access_token": str, "expiry_ms": int}
_agy_account_meta = None  # {"project_id": str | None, "plan_label": str, "cached_at": float}
_last_agy_refresh_s = 0.0
_agy_refresh_lock = threading.Lock()


def _now_ms():
    return int(time.time() * 1000)


def _round_half_up_int(value):
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


def _round_pct_1dp(value):
    val = max(0.0, min(100.0, float(value)))
    rounded = round(val * 10.0) / 10.0
    if abs(rounded - round(rounded)) < 1e-9:
        return int(round(rounded))
    return rounded


def parse_reset_at_ms(raw, now_ms=None, reset_after_seconds=None):
    """Parse epoch seconds/ms, ISO8601 timestamp (including >6 fractional digits), or relative seconds."""
    if now_ms is None:
        now_ms = _now_ms()
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        val = float(raw)
        if val > 0:
            return int(round(val)) if val > 1e12 else int(round(val * 1000.0))
    elif isinstance(raw, str):
        s = raw.strip()
        if s:
            m = _ISO_FRAC_RE.match(s)
            if m:
                base, frac, tz = m.groups()
                base = base.replace(" ", "T")
                frac_part = f".{(frac + '000000')[:6]}" if frac else ""
                if not tz or tz.upper() == "Z":
                    tz_part = "+00:00"
                elif ":" not in tz:
                    tz_part = f"{tz[:3]}:{tz[3:]}"
                else:
                    tz_part = tz
                iso_norm = f"{base}{frac_part}{tz_part}"
            else:
                iso_norm = s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s
            try:
                parsed_dt = dt.datetime.fromisoformat(iso_norm)
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=dt.timezone.utc)
                return int(round(parsed_dt.timestamp() * 1000.0))
            except Exception:
                pass
    if isinstance(reset_after_seconds, (int, float)) and not isinstance(reset_after_seconds, bool):
        sec = float(reset_after_seconds)
        if sec > 0:
            return int(round(now_ms + sec * 1000.0))
    return None


def format_reset_countdown(reset_at_ms_or_raw, now_ms=None, reset_after_seconds=None):
    """Format reset countdown string matching phd ('Xd Yh', 'Xh Ym', or 'Xm')."""
    if now_ms is None:
        now_ms = _now_ms()
    target_ms = parse_reset_at_ms(reset_at_ms_or_raw, now_ms, reset_after_seconds)
    if target_ms is None or target_ms <= now_ms:
        return None
    mins = max(1, _round_half_up_int((target_ms - now_ms) / 60_000.0))
    hours = mins // 60
    rem_mins = mins % 60
    if hours >= 24:
        return f"{hours // 24}d {hours % 24}h"
    if hours > 0:
        return f"{hours}h {rem_mins}m"
    return f"{rem_mins}m"


def compute_quota_pace_percent(metric, display_mode="remaining", now_ms=None):
    """Compute time-pace marker percentage matching phd preferences.ts:computeQuotaPacePercent."""
    if not isinstance(metric, dict):
        return None
    if now_ms is None:
        now_ms = _now_ms()
    win_sec = metric.get("windowSeconds")
    reset_ms = metric.get("resetAtMs")
    if (
        not isinstance(win_sec, (int, float))
        or isinstance(win_sec, bool)
        or win_sec <= 0
        or not isinstance(reset_ms, (int, float))
        or isinstance(reset_ms, bool)
        or reset_ms <= now_ms
    ):
        return None
    remaining_ratio = max(0.0, min(1.0, (float(reset_ms) - float(now_ms)) / (float(win_sec) * 1000.0)))
    if display_mode == "used":
        return round((1.0 - remaining_ratio) * 1000.0) / 10.0
    return round(remaining_ratio * 1000.0) / 10.0


def sort_quota_metrics(metrics):
    """Sort metrics deterministically: Gemini -> Claude / GPT -> other; weekly -> 5h -> other."""
    def _group_rank(m):
        grp = str(m.get("group") or "")
        mid = str(m.get("id") or "")
        if grp == "Gemini" or re.match(r"^gemini", mid, re.I):
            return 0
        if grp == "Claude / GPT" or re.match(r"^(?:3p-|claude-gpt)", mid, re.I):
            return 1
        return 2

    def _window_rank(m):
        mid = str(m.get("id") or "")
        title = str(m.get("title") or "")
        ws = m.get("windowSeconds")
        if re.search(r"weekly|每周", f"{mid} {title}", re.I) or (isinstance(ws, (int, float)) and ws >= 5 * 86400):
            return 0
        if re.search(r"5h|5\s*小时|five\s*hour", f"{mid} {title}", re.I) or (
            isinstance(ws, (int, float)) and 0 < ws <= 6 * 3600
        ):
            return 1
        return 2

    return sorted(list(metrics or ()), key=lambda m: (_group_rank(m), _window_rank(m)))


def format_codex_plan_label(raw):
    s = str(raw or "").strip()
    if not s:
        return "Codex"
    mapping = {
        "pro": "Pro",
        "plus": "Plus",
        "team": "Team",
        "enterprise": "Enterprise",
        "edu": "Edu",
        "free": "Free",
    }
    low = s.lower()
    return mapping.get(low, s[:1].upper() + s[1:] if len(s) > 1 else s.upper())


def _make_quota_metric(
    metric_id,
    title,
    used_percent,
    *,
    reset_at_ms=None,
    window_seconds=None,
    group=None,
    now_ms=None,
):
    used = _round_pct_1dp(used_percent)
    rem = _round_pct_1dp(100.0 - float(used))
    item = {
        "id": metric_id,
        "title": title,
        "percent": used,
        "usedPercent": used,
        "remainingPercent": rem,
        "kind": "quota",
    }
    if group:
        item["group"] = group
    if isinstance(window_seconds, (int, float)) and not isinstance(window_seconds, bool) and window_seconds > 0:
        item["windowSeconds"] = int(window_seconds)
    if isinstance(reset_at_ms, (int, float)) and not isinstance(reset_at_ms, bool) and reset_at_ms > 0:
        item["resetAtMs"] = int(reset_at_ms)
        countdown = format_reset_countdown(int(reset_at_ms), now_ms=now_ms)
        if countdown:
            item["resetAt"] = countdown
    return item


def _http_json_request(url, method="GET", headers=None, body_obj=None, timeout=4.5):
    """Issue JSON HTTP request using dynamic system proxy first, falling back to direct on proxy/net errors."""
    req_headers = dict(headers or {})
    data = None
    if body_obj is not None:
        if isinstance(body_obj, (bytes, bytearray)):
            data = bytes(body_obj)
        elif isinstance(body_obj, str):
            data = body_obj.encode("utf-8")
        else:
            data = json.dumps(body_obj, ensure_ascii=False).encode("utf-8")

    proxy = resolve_proxy_for_url(url, use_system_proxy=True)
    attempts = []
    if proxy and proxy.lower().startswith(("http://", "https://")):
        attempts.append({"http": proxy, "https": proxy})
    attempts.append({})

    last_exc = None
    for proxy_map in attempts:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxy_map))
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read()
                hdrs = {str(k).lower(): str(v) for k, v in resp.headers.items()}
                return int(getattr(resp, "status", 200) or 200), hdrs, raw
        except urllib.error.HTTPError as e:
            raw = b""
            try:
                raw = e.read()
            except Exception:
                pass
            hdrs = {str(k).lower(): str(v) for k, v in (e.headers.items() if e.headers else ())}
            return int(e.code), hdrs, raw
        except Exception as e:
            last_exc = e
            continue
    raise last_exc or RuntimeError("HTTP 请求失败")


def _parse_json_bytes(raw_bytes):
    if not raw_bytes:
        return None
    try:
        return json.loads(raw_bytes.decode("utf-8", errors="replace"))
    except Exception:
        return None


def _read_json_file_safe(path, max_bytes=512 * 1024):
    try:
        st = os.stat(path)
        if st.st_size <= 0 or st.st_size > max_bytes:
            return None
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _parse_retry_after_seconds(headers, strikes):
    raw = str((headers or {}).get("retry-after") or "").strip()
    if raw.isdigit():
        return max(15.0, min(600.0, float(int(raw))))
    schedule = (60.0, 120.0, 300.0, 600.0)
    return schedule[min(max(0, strikes - 1), len(schedule) - 1)]


def _check_cooldown(agent, now_s):
    with _state_lock:
        cd = _cooldown_by_agent.get(agent)
        if not cd:
            return 0.0
        if now_s < cd.get("until", 0.0):
            return float(cd["until"])
        _cooldown_by_agent.pop(agent, None)
        return 0.0


def _record_rate_limit(agent, headers, now_s):
    with _state_lock:
        prev = _cooldown_by_agent.get(agent) or {"strikes": 0}
        strikes = int(prev.get("strikes", 0)) + 1
        delay = _parse_retry_after_seconds(headers, strikes)
        until = now_s + delay
        _cooldown_by_agent[agent] = {"until": until, "strikes": strikes}
        return until


def _clear_rate_limit(agent):
    with _state_lock:
        _cooldown_by_agent.pop(agent, None)


def _run_cached_singleflight(agent, force, ttl_s, worker_fn, fast_fallback_fn=None):
    """Run agent quota fetch with TTL cache, single-flight dedupe, and non-blocking SWR."""
    now_s = time.time()
    is_owner = False
    ev = None
    stale_payload = None
    last_good_payload = None

    with _state_lock:
        cached = _cache_by_agent.get(agent)
        if not force and cached and (now_s - cached["ts"]) < ttl_s:
            return copy.deepcopy(cached["payload"])
        if cached and cached.get("payload"):
            stale_payload = copy.deepcopy(cached["payload"])
        else:
            lg = _last_good_by_agent.get(agent)
            if lg:
                last_good_payload = copy.deepcopy(lg)

        inflight = _inflight_events.get(agent)
        if inflight is None:
            ev = threading.Event()
            _inflight_events[agent] = ev
            is_owner = True
        else:
            ev = inflight

    def _run_worker():
        result = None
        try:
            result = worker_fn()
            with _state_lock:
                _inflight_results[agent] = copy.deepcopy(result)
                if result.get("ok"):
                    _cache_by_agent[agent] = {"ts": time.time(), "payload": copy.deepcopy(result)}
                    if result.get("metrics") or result.get("customEndpoint"):
                        _last_good_by_agent[agent] = copy.deepcopy(result)
            return result
        except Exception as exc:
            err_res = {"ok": False, "agent": agent, "error": str(exc), "metrics": [], "quota": []}
            with _state_lock:
                _inflight_results[agent] = copy.deepcopy(err_res)
            return err_res
        finally:
            with _state_lock:
                cur_ev = _inflight_events.get(agent)
                if cur_ev is ev:
                    _inflight_events.pop(agent, None)
                ev.set()

    if not force:
        if is_owner:
            threading.Thread(target=_run_worker, daemon=True, name=f"quota-{agent}").start()
        if stale_payload is not None:
            stale_payload["refreshing"] = True
            return stale_payload
        if last_good_payload is not None:
            last_good_payload["stale"] = True
            last_good_payload["refreshing"] = True
            return last_good_payload
        if callable(fast_fallback_fn):
            try:
                fb = fast_fallback_fn()
                if fb and fb.get("ok"):
                    fb["refreshing"] = True
                    return fb
            except Exception:
                pass
        return {"ok": True, "agent": agent, "pending": True, "refreshing": True, "metrics": [], "quota": []}

    if not is_owner:
        ev.wait(timeout=12.0)
        with _state_lock:
            res = _inflight_results.get(agent)
            if res is not None:
                return copy.deepcopy(res)
            cached = _cache_by_agent.get(agent)
            if cached:
                return copy.deepcopy(cached["payload"])
        return {"ok": False, "agent": agent, "error": "配额查询超时", "metrics": [], "quota": []}

    return copy.deepcopy(_run_worker())


# ---------- Antigravity Helpers ----------

def build_agy_user_agent(detected_version=""):
    min_tuple = tuple(int(x) for x in AGY_MIN_CLI_VERSION.split("."))
    selected = AGY_MIN_CLI_VERSION
    m = _SEMVER_RE.search(str(detected_version or ""))
    if m:
        parsed = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if parsed >= min_tuple:
            selected = f"{parsed[0]}.{parsed[1]}.{parsed[2]}"
    return f"antigravity/cli/{selected}"


def _classify_agy_model_family(model_id):
    clean = str(model_id or "").strip()
    if not clean or re.match(r"^tab_", clean, re.I):
        return None
    if re.match(r"^(?:claude-|gpt-)", clean, re.I):
        return "claude-gpt"
    if re.match(r"^gemini-.*(?:pro|ultra|neon|carbon|argon)", clean, re.I):
        return "gemini-pro"
    if re.match(r"^gemini-", clean, re.I):
        return "gemini-flash"
    return "other"


def parse_agy_quota_buckets(buckets, now_ms=None):
    """Parse retrieveUserQuota per-model buckets (port of phd parseAgyQuotaBuckets)."""
    if not isinstance(buckets, list):
        return []
    if now_ms is None:
        now_ms = _now_ms()
    grouped = {}
    for row in buckets:
        if not isinstance(row, dict):
            continue
        family = _classify_agy_model_family(row.get("modelId"))
        if not family:
            continue
        raw_rem = row.get("remainingFraction")
        if not isinstance(raw_rem, (int, float)) or isinstance(raw_rem, bool):
            continue
        rem = max(0.0, min(1.0, float(raw_rem)))
        reset_raw = str(row.get("resetTime") or "").strip() or None
        reset_ms = parse_reset_at_ms(reset_raw, now_ms=now_ms) if reset_raw else None
        prev = grouped.get(family)
        if prev is None:
            grouped[family] = {"min_rem": rem, "min_reset_ms": reset_ms}
        else:
            prev["min_rem"] = min(prev["min_rem"], rem)
            if reset_ms is not None and (prev["min_reset_ms"] is None or reset_ms < prev["min_reset_ms"]):
                prev["min_reset_ms"] = reset_ms

    def _to_metric(mid, title, agg, group=None):
        used = round((1.0 - agg["min_rem"]) * 1000.0) / 10.0
        return _make_quota_metric(
            mid,
            title,
            used,
            reset_at_ms=agg["min_reset_ms"],
            window_seconds=5 * 3600,
            group=group,
            now_ms=now_ms,
        )

    out = []
    gp = grouped.get("gemini-pro")
    gf = grouped.get("gemini-flash")
    if gp and gf:
        same_rem = abs(gp["min_rem"] - gf["min_rem"]) < 0.001
        same_reset = gp["min_reset_ms"] == gf["min_reset_ms"]
        if same_rem and same_reset:
            out.append(_to_metric("gemini", "Gemini 额度", gp, "Gemini"))
        else:
            out.append(_to_metric("gemini-pro", "Gemini Pro 额度", gp, "Gemini"))
            out.append(_to_metric("gemini-flash", "Gemini Flash 额度", gf, "Gemini"))
    elif gp or gf:
        out.append(_to_metric("gemini", "Gemini 额度", gp or gf, "Gemini"))

    cg = grouped.get("claude-gpt")
    if cg:
        out.append(_to_metric("claude-gpt", "Claude / GPT 额度", cg, "Claude / GPT"))

    other = grouped.get("other")
    if other:
        out.append(_to_metric("other", "其他模型额度", other))
    return out


def parse_agy_available_models_quota(data, now_ms=None):
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, dict):
        return []
    buckets = []
    for model_id, meta in models.items():
        if not isinstance(meta, dict):
            continue
        qi = meta.get("quotaInfo")
        if not isinstance(qi, dict):
            continue
        raw_rem = qi.get("remainingFraction")
        if isinstance(raw_rem, (int, float)) and not isinstance(raw_rem, bool):
            entry = {"modelId": model_id, "remainingFraction": raw_rem}
            if isinstance(qi.get("resetTime"), str):
                entry["resetTime"] = qi["resetTime"]
            buckets.append(entry)
    return parse_agy_quota_buckets(buckets, now_ms=now_ms)


def parse_agy_quota_summary_groups(data, now_ms=None):
    """Parse retrieveUserQuotaSummary / fetchQuotaStatus response (port of phd parseAgyQuotaSummaryGroups)."""
    if not isinstance(data, dict):
        return []
    if now_ms is None:
        now_ms = _now_ms()
    qs = data.get("quotaSummary") if isinstance(data.get("quotaSummary"), dict) else None
    groups = data.get("groups") if isinstance(data.get("groups"), list) else (
        qs.get("groups") if qs and isinstance(qs.get("groups"), list) else None
    )
    if not isinstance(groups, list):
        return []

    out = []
    seen_ids = set()
    for group in groups:
        if not isinstance(group, dict):
            continue
        raw_group_name = str(group.get("displayName") or "").strip()
        buckets = group.get("buckets")
        if not isinstance(buckets, list):
            continue
        for bucket in buckets:
            if not isinstance(bucket, dict):
                continue
            if bucket.get("disabled") is True:
                continue
            raw_rem = bucket.get("remainingFraction")
            if not isinstance(raw_rem, (int, float)) or isinstance(raw_rem, bool):
                continue
            rem = max(0.0, min(1.0, float(raw_rem)))

            bucket_id = str(bucket.get("bucketId") or "").strip()
            raw_window = str(bucket.get("window") or bucket.get("refreshWindowLabel") or "").strip().lower()
            bucket_display = str(bucket.get("displayName") or "").strip()

            is_gemini = bool(re.search(r"gemini", raw_group_name, re.I) or re.match(r"^gemini-", bucket_id, re.I))
            is_3p = bool(re.search(r"claude|gpt", raw_group_name, re.I) or re.match(r"^3p-", bucket_id, re.I))
            group_prefix = "Gemini" if is_gemini else ("Claude / GPT" if is_3p else (raw_group_name or "Antigravity"))
            group_slug = (
                "gemini"
                if is_gemini
                else ("3p" if is_3p else (re.sub(r"[^a-z0-9]+", "-", group_prefix.lower()).strip("-") or "other"))
            )

            is_weekly = (
                raw_window == "weekly"
                or bool(re.search(r"weekly", bucket_id, re.I))
                or bool(re.search(r"weekly", bucket_display, re.I))
            )
            is_5h = (
                raw_window == "5h"
                or bool(re.search(r"5h", bucket_id, re.I))
                or bool(re.search(r"five\s*hour", bucket_display, re.I))
            )
            win_label = "每周额度" if is_weekly else ("5 小时额度" if is_5h else "额度")
            win_slug = "weekly" if is_weekly else ("5h" if is_5h else "quota")

            base_id = bucket_id or f"{group_slug}-{win_slug}"
            if base_id in seen_ids:
                continue
            seen_ids.add(base_id)

            win_secs = 7 * 86400 if is_weekly else (5 * 3600 if is_5h else None)
            reset_ms = parse_reset_at_ms(bucket.get("resetTime"), now_ms=now_ms)
            used_pct = round((1.0 - rem) * 1000.0) / 10.0

            out.append(
                _make_quota_metric(
                    base_id,
                    f"{group_prefix} {win_label}",
                    used_pct,
                    reset_at_ms=reset_ms,
                    window_seconds=win_secs,
                    group=group_prefix,
                    now_ms=now_ms,
                )
            )
    return out


class _WIN_FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


class _WIN_CREDENTIALW(ctypes.Structure):
    _fields_ = [
        ("Flags", wt.DWORD),
        ("Type", wt.DWORD),
        ("TargetName", wt.LPWSTR),
        ("Comment", wt.LPWSTR),
        ("LastWritten", _WIN_FILETIME),
        ("CredentialBlobSize", wt.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
        ("Persist", wt.DWORD),
        ("AttributeCount", wt.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wt.LPWSTR),
        ("UserName", wt.LPWSTR),
    ]


def _decode_keyring_blob(raw_bytes, now_ms=None):
    if not raw_bytes:
        return None
    if now_ms is None:
        now_ms = _now_ms()
    text = raw_bytes.decode("utf-8", errors="ignore").lstrip("\ufeff").strip()
    if not text.startswith("{") and not text.startswith("go-keyring-base64:") and b"\x00" in raw_bytes:
        text = raw_bytes.decode("utf-16-le", errors="ignore").replace("\x00", "").strip()
    if text.startswith("go-keyring-base64:"):
        text = base64.b64decode(text[len("go-keyring-base64:"):]).decode("utf-8", errors="ignore").strip()
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        return None
    tok_obj = parsed.get("token") if isinstance(parsed.get("token"), dict) else parsed
    access_token = str(tok_obj.get("access_token") or "").strip()
    if not access_token:
        return None
    expiry_ms = parse_reset_at_ms(tok_obj.get("expiry"), now_ms=now_ms)
    if expiry_ms is None:
        expiry_ms = now_ms + 30 * 60_000
    return {"access_token": access_token, "expiry_ms": expiry_ms}


def read_windows_agy_keyring_token(now_ms=None, force_reload=False, target=AGY_KEYRING_TARGET):
    """Read Antigravity OAuth token from Windows Credential Manager in-process via advapi32."""
    global _agy_token_cache
    if now_ms is None:
        now_ms = _now_ms()
    with _state_lock:
        if not force_reload and _agy_token_cache and now_ms < _agy_token_cache["expiry_ms"] - 120_000:
            return {"status": "found", "token": dict(_agy_token_cache)}
    if os.name != "nt":
        return {"status": "missing"}
    try:
        advapi32 = ctypes.windll.advapi32
        advapi32.CredReadW.argtypes = [
            wt.LPCWSTR,
            wt.DWORD,
            wt.DWORD,
            ctypes.POINTER(ctypes.POINTER(_WIN_CREDENTIALW)),
        ]
        advapi32.CredReadW.restype = wt.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]

        cred_ptr = ctypes.POINTER(_WIN_CREDENTIALW)()
        if not advapi32.CredReadW(target, 1, 0, ctypes.byref(cred_ptr)):
            with _state_lock:
                _agy_token_cache = None
            return {"status": "missing"}
        try:
            blob_size = int(cred_ptr.contents.CredentialBlobSize or 0)
            raw_bytes = bytes(cred_ptr.contents.CredentialBlob[:blob_size]) if blob_size > 0 else b""
        finally:
            advapi32.CredFree(cred_ptr)

        tok = _decode_keyring_blob(raw_bytes, now_ms=now_ms)
        if not tok:
            with _state_lock:
                _agy_token_cache = None
            return {"status": "missing"}
        with _state_lock:
            _agy_token_cache = tok
        return {"status": "found", "token": dict(tok)}
    except Exception:
        return {"status": "error"}


def _should_retry_after_agy_refresh(prev_tok, next_tok, now_ms):
    if not next_tok or not next_tok.get("access_token"):
        return False
    if not prev_tok:
        return next_tok["expiry_ms"] > now_ms
    return (
        next_tok["access_token"] != prev_tok.get("access_token")
        or next_tok["expiry_ms"] > max(int(prev_tok.get("expiry_ms", 0)), now_ms)
    )


def _refresh_agy_token_via_cli(agy_cli_exe, now_s, force=False):
    global _last_agy_refresh_s
    if not agy_cli_exe or not os.path.exists(agy_cli_exe):
        return False
    with _agy_refresh_lock:
        if not force and (now_s - _last_agy_refresh_s) < _AGY_REFRESH_COOLDOWN_S:
            return False
        _last_agy_refresh_s = now_s
        env = dict(os.environ)
        env["DISABLE_AUTOUPDATER"] = "1"
        for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GEMINI_BASE_URL", "AGY_AUTH_TOKEN"):
            env.pop(k, None)
        proxy = resolve_proxy_for_url("https://oauth2.googleapis.com/token", use_system_proxy=True)
        if proxy:
            env.setdefault("HTTPS_PROXY", proxy)
            env.setdefault("HTTP_PROXY", proxy)
        try:
            subprocess.run(
                [agy_cli_exe, "models"],
                env=env,
                capture_output=True,
                timeout=20,
                creationflags=_CREATE_NO_WINDOW,
            )
            return True
        except Exception:
            return False


def _read_cached_agy_project_id(home_dir):
    p = os.path.join(home_dir, ".gemini", "antigravity-cli", "cache", "default_project_id.txt")
    try:
        st = os.stat(p)
        if st.st_size <= 4096:
            val = open(p, "r", encoding="utf-8", errors="replace").read().strip()
            return val or None
    except Exception:
        pass
    return None


def _query_agy_cloud_code(access_token, home_dir, user_agent, now_ms):
    global _agy_account_meta
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
        "User-Agent": user_agent,
        "Accept": "application/json",
    }

    now_s = now_ms / 1000.0
    with _state_lock:
        meta = dict(_agy_account_meta) if _agy_account_meta else None
    project_id = (meta.get("project_id") if meta else None) or _read_cached_agy_project_id(home_dir)
    plan_label = (meta.get("plan_label") if meta else None) or "Antigravity"

    if not meta or (now_s - float(meta.get("cached_at", 0.0))) >= _AGY_ACCOUNT_META_TTL_S:
        try:
            st, hdrs, raw = _http_json_request(
                f"{AGY_CLOUDCODE_BASE}/v1internal:loadCodeAssist",
                method="POST",
                headers=headers,
                body_obj={"metadata": {"ideType": "ANTIGRAVITY"}},
                timeout=4.5,
            )
            if st == 401:
                return {"unauthorized": True}
            if st == 429:
                return {"rate_limited": True, "headers": hdrs}
            if 200 <= st < 300:
                ca = _parse_json_bytes(raw) or {}
                if isinstance(ca.get("cloudaicompanionProject"), str) and ca["cloudaicompanionProject"].strip():
                    project_id = ca["cloudaicompanionProject"].strip()
                paid = ca.get("paidTier") if isinstance(ca.get("paidTier"), dict) else None
                curr = ca.get("currentTier") if isinstance(ca.get("currentTier"), dict) else None
                if paid and str(paid.get("name") or "").strip():
                    plan_label = str(paid["name"]).strip()
                elif curr and str(curr.get("name") or "").strip():
                    plan_label = str(curr["name"]).strip()
                with _state_lock:
                    _agy_account_meta = {"project_id": project_id, "plan_label": plan_label, "cached_at": now_s}
        except Exception:
            pass

    req_body = {"project": project_id} if project_id else {}
    last_status = None
    last_exc = None
    summary_metrics = []

    try:
        st, hdrs, raw = _http_json_request(
            f"{AGY_CLOUDCODE_BASE}/v1internal:retrieveUserQuotaSummary",
            method="POST",
            headers=headers,
            body_obj=req_body,
            timeout=4.5,
        )
        if st == 401:
            return {"unauthorized": True}
        if st == 429:
            return {"rate_limited": True, "headers": hdrs}
        if 200 <= st < 300:
            summary_metrics = parse_agy_quota_summary_groups(_parse_json_bytes(raw), now_ms=now_ms)
            has_gem = any(re.match(r"^gemini", str(q.get("id") or ""), re.I) for q in summary_metrics)
            has_3p = any(re.match(r"^3p-", str(q.get("id") or ""), re.I) for q in summary_metrics)
            if has_gem and has_3p:
                return {"ok": True, "plan_label": plan_label, "metrics": sort_quota_metrics(summary_metrics)}
        else:
            last_status = st
    except Exception as e:
        last_exc = e

    # Fallback 1: retrieveUserQuota
    rq_metrics = []
    rq_ok = False
    try:
        st, hdrs, raw = _http_json_request(
            f"{AGY_CLOUDCODE_BASE}/v1internal:retrieveUserQuota",
            method="POST",
            headers=headers,
            body_obj=req_body,
            timeout=4.5,
        )
        if st == 401:
            return {"unauthorized": True}
        if st == 429:
            return {"rate_limited": True, "headers": hdrs}
        if 200 <= st < 300:
            rq_ok = True
            rq_data = _parse_json_bytes(raw) or {}
            rq_metrics = parse_agy_quota_buckets(rq_data.get("buckets"), now_ms=now_ms)
        elif last_status is None:
            last_status = st
    except Exception as e:
        last_exc = e

    if summary_metrics or rq_metrics:
        has_gem = any(re.match(r"^gemini", str(q.get("id") or ""), re.I) for q in summary_metrics)
        has_3p = any(re.match(r"^3p-", str(q.get("id") or ""), re.I) for q in summary_metrics)
        merged = list(summary_metrics)
        for q in rq_metrics:
            qid = str(q.get("id") or "")
            if re.match(r"^gemini", qid, re.I) and has_gem:
                continue
            if qid == "claude-gpt" and has_3p:
                continue
            if qid == "gemini":
                q2 = dict(q)
                q2.update({"id": "gemini-5h", "title": "Gemini 5 小时额度", "group": "Gemini", "windowSeconds": 5 * 3600})
                merged.append(q2)
            else:
                merged.append(q)
        return {"ok": True, "plan_label": plan_label, "metrics": sort_quota_metrics(merged)}

    # Fallback 2: fetchAvailableModels
    try:
        st, hdrs, raw = _http_json_request(
            f"{AGY_CLOUDCODE_BASE}/v1internal:fetchAvailableModels",
            method="POST",
            headers=headers,
            body_obj=req_body,
            timeout=4.5,
        )
        if st == 401:
            return {"unauthorized": True}
        if st == 429:
            return {"rate_limited": True, "headers": hdrs}
        if 200 <= st < 300:
            metrics = sort_quota_metrics(parse_agy_available_models_quota(_parse_json_bytes(raw), now_ms=now_ms))
            if metrics:
                return {"ok": True, "plan_label": plan_label, "metrics": metrics}
        elif last_status is None:
            last_status = st
    except Exception as e:
        last_exc = e

    # Fallback 3: aicode:fetchQuotaStatus
    scope_notice = False
    location_restricted = False
    try:
        st, hdrs, raw = _http_json_request(
            AGY_AICODE_QUOTA_URL,
            method="GET",
            headers={
                "Authorization": f"Bearer {access_token}",
                "User-Agent": user_agent,
                "Accept": "application/json",
            },
            timeout=4.5,
        )
        if st == 401:
            return {"unauthorized": True}
        if st == 429:
            return {"rate_limited": True, "headers": hdrs}
        if 200 <= st < 300:
            metrics = sort_quota_metrics(parse_agy_quota_summary_groups(_parse_json_bytes(raw), now_ms=now_ms))
            return {"ok": True, "plan_label": plan_label, "metrics": metrics}
        if st == 403:
            txt = raw.decode("utf-8", errors="ignore")
            if re.search(r"LOCATION_NOT_ELIGIBLE", txt, re.I):
                location_restricted = True
            else:
                scope_notice = True
        if last_status is None:
            last_status = st
    except Exception as e:
        last_exc = e

    if location_restricted:
        return {"ok": True, "plan_label": plan_label, "metrics": [], "note": "当前代理地区暂不支持 Antigravity 配额查询"}
    if scope_notice:
        return {"ok": True, "plan_label": plan_label, "metrics": [], "note": "当前凭据缺少配额读取权限"}
    if last_status and not rq_ok:
        return {"error_status": last_status}
    if last_exc and not last_status:
        raise last_exc
    return {"error_status": last_status or 500}


def _fallback_from_last_good(agent, note, error=""):
    with _state_lock:
        lg = copy.deepcopy(_last_good_by_agent.get(agent))
    if lg and lg.get("metrics"):
        lg["stale"] = True
        lg["note"] = note
        return lg
    return {"ok": False, "agent": agent, "error": error or note, "metrics": [], "quota": []}


def fetch_agy_quota(*, home_dir=None, resolve_agy_cli_fn=None, cli_version_fn=None, force=False):
    """Fetch Antigravity quota pools (Gemini + Claude/GPT weekly & 5h windows)."""
    global _agy_token_cache, _agy_account_meta
    base_home = home_dir or os.path.expanduser("~")

    def _work():
        now_ms = _now_ms()
        now_s = now_ms / 1000.0
        settings = _read_json_file_safe(os.path.join(base_home, ".gemini", "antigravity-cli", "settings.json")) or {}
        env_cfg = settings.get("env") if isinstance(settings.get("env"), dict) else {}
        if any(
            str(env_cfg.get(k) or "").strip()
            for k in ("GOOGLE_GEMINI_BASE_URL", "GEMINI_API_KEY", "GOOGLE_API_KEY")
        ):
            return {
                "ok": True,
                "agent": "agy",
                "planLabel": "API / 网关",
                "metrics": [],
                "quota": [],
                "customEndpoint": True,
            }

        cd_until = _check_cooldown("agy", now_s)
        if cd_until:
            return _fallback_from_last_good("agy", "接口限流冷却中（显示上次缓存）", "触发 429 限流，暂缓查询")

        agy_exe = resolve_agy_cli_fn() if callable(resolve_agy_cli_fn) else None
        keyring = read_windows_agy_keyring_token(now_ms=now_ms, force_reload=False)
        token = keyring.get("token") if keyring.get("status") == "found" else None
        if keyring.get("status") == "error" and not token:
            with _state_lock:
                if _agy_token_cache:
                    token = dict(_agy_token_cache)

        if (not token or now_ms >= token["expiry_ms"] - 60_000) and agy_exe:
            _refresh_agy_token_via_cli(agy_exe, now_s, force=bool(force))
            refreshed = read_windows_agy_keyring_token(now_ms=now_ms, force_reload=True)
            if refreshed.get("status") == "found":
                token = refreshed["token"]

        if not token:
            return {"ok": False, "agent": "agy", "error": "未检测到 Antigravity 登录凭据", "metrics": [], "quota": []}
        if now_ms >= token["expiry_ms"]:
            return _fallback_from_last_good("agy", "登录已过期，显示上次缓存", "Antigravity 登录已过期")

        ver_str = ""
        if callable(cli_version_fn):
            try:
                ver_str = cli_version_fn() or ""
            except Exception:
                ver_str = ""
        user_agent = build_agy_user_agent(ver_str)

        try:
            outcome = _query_agy_cloud_code(token["access_token"], base_home, user_agent, now_ms)
            if outcome.get("unauthorized") and agy_exe:
                prev_tok = dict(token)
                with _state_lock:
                    _agy_token_cache = None
                    _agy_account_meta = None
                _refresh_agy_token_via_cli(agy_exe, time.time(), force=True)
                retry_kr = read_windows_agy_keyring_token(now_ms=_now_ms(), force_reload=True)
                retry_tok = retry_kr.get("token") if retry_kr.get("status") == "found" else None
                if _should_retry_after_agy_refresh(prev_tok, retry_tok, _now_ms()):
                    outcome = _query_agy_cloud_code(retry_tok["access_token"], base_home, user_agent, _now_ms())

            if outcome.get("rate_limited"):
                _record_rate_limit("agy", outcome.get("headers"), time.time())
                return _fallback_from_last_good("agy", "接口限流冷却中（显示上次缓存）", "触发 429 限流")
            if outcome.get("unauthorized"):
                return {"ok": False, "agent": "agy", "error": "Antigravity 登录已过期，自动刷新失败", "metrics": [], "quota": []}
            if "error_status" in outcome:
                return _fallback_from_last_good("agy", "联网刷新失败，显示上次缓存", f"HTTP {outcome['error_status']}")

            _clear_rate_limit("agy")
            metrics = outcome.get("metrics") or []
            return {
                "ok": True,
                "agent": "agy",
                "planLabel": outcome.get("plan_label") or "Antigravity",
                "metrics": metrics,
                "quota": [],
                "fetchedAt": _now_ms(),
                **({"note": outcome["note"]} if outcome.get("note") else {}),
            }
        except Exception as e:
            return _fallback_from_last_good("agy", "配额接口连接失败，显示上次缓存", str(e))

    return _run_cached_singleflight("agy", force=bool(force), ttl_s=_QUOTA_CACHE_TTL_S, worker_fn=_work)


# ---------- Codex Helpers ----------

def _codex_window_seconds(win):
    if not isinstance(win, dict):
        return None
    for key, mult in (("limit_window_seconds", 1), ("window_minutes", 60), ("windowDurationMins", 60), ("windowMins", 60)):
        val = win.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0:
            return int(round(float(val) * mult))
    return None


def _codex_window_title(win_secs):
    if isinstance(win_secs, (int, float)):
        if win_secs <= 6 * 3600:
            return "5 小时额度"
        if win_secs >= 5 * 86400:
            return "每周额度"
    return "阶段额度"


def _legacy_win_from_raw(win, now_ms):
    if not isinstance(win, dict):
        return None
    used = win.get("used_percent")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        used = win.get("usedPercent")
    if not isinstance(used, (int, float)) or isinstance(used, bool):
        rem_raw = win.get("remainingPercent")
        if isinstance(rem_raw, (int, float)) and not isinstance(rem_raw, bool):
            used = 100.0 - float(rem_raw)
        else:
            return None
    used_val = _round_pct_1dp(used)
    rem_val = _round_pct_1dp(100.0 - float(used_val))
    win_secs = _codex_window_seconds(win)
    win_mins = int(round(win_secs / 60.0)) if win_secs else None
    reset_ms = parse_reset_at_ms(
        win.get("reset_at") if win.get("reset_at") is not None else (
            win.get("resets_at") if win.get("resets_at") is not None else win.get("resetsAt")
        ),
        now_ms=now_ms,
        reset_after_seconds=win.get("reset_after_seconds"),
    )
    return {
        "usedPercent": used_val,
        "remainingPercent": rem_val,
        "windowMins": win_mins,
        "resetsAt": int(reset_ms) if reset_ms else 0,
    }


def _build_codex_metrics_from_windows(windows_by_slot, now_ms, group=None, id_prefix=""):
    metrics = []
    for slot_id, raw_win in windows_by_slot:
        if not isinstance(raw_win, dict):
            continue
        used = raw_win.get("used_percent")
        if not isinstance(used, (int, float)) or isinstance(used, bool):
            used = raw_win.get("usedPercent")
        if not isinstance(used, (int, float)) or isinstance(used, bool):
            rem_raw = raw_win.get("remainingPercent")
            if isinstance(rem_raw, (int, float)) and not isinstance(rem_raw, bool):
                used = 100.0 - float(rem_raw)
            else:
                continue
        win_secs = _codex_window_seconds(raw_win)
        reset_ms = parse_reset_at_ms(
            raw_win.get("reset_at") if raw_win.get("reset_at") is not None else (
                raw_win.get("resets_at") if raw_win.get("resets_at") is not None else raw_win.get("resetsAt")
            ),
            now_ms=now_ms,
            reset_after_seconds=raw_win.get("reset_after_seconds"),
        )
        title = _codex_window_title(win_secs)
        mid = f"{id_prefix}-{slot_id}" if id_prefix else slot_id
        metrics.append(
            _make_quota_metric(
                mid,
                title,
                used,
                reset_at_ms=reset_ms,
                window_seconds=win_secs,
                group=group,
                now_ms=now_ms,
            )
        )
    return metrics


def parse_codex_wham_payload(data, now_ms=None):
    """Parse ChatGPT backend wham/usage JSON into unified (plan_label, metrics, legacy_quota)."""
    if not isinstance(data, dict):
        return "Codex", [], []
    if now_ms is None:
        now_ms = _now_ms()

    plan_raw = str(data.get("plan_type") or "").strip()
    plan_label = format_codex_plan_label(plan_raw)
    rl = data.get("rate_limit") if isinstance(data.get("rate_limit"), dict) else {}
    pw = rl.get("primary_window")
    sw = rl.get("secondary_window")
    credits = data.get("credits") if isinstance(data.get("credits"), dict) else {}

    metrics = _build_codex_metrics_from_windows([("primary", pw), ("secondary", sw)], now_ms=now_ms)
    legacy = [{
        "id": "codex",
        "name": "codex",
        "plan": plan_raw or None,
        "primary": _legacy_win_from_raw(pw, now_ms),
        "secondary": _legacy_win_from_raw(sw, now_ms),
        "credits": credits.get("balance") if credits.get("has_credits") else None,
        "unlimited": bool(credits.get("unlimited")),
    }]

    extra = data.get("additional_rate_limits")
    if isinstance(extra, list):
        for idx, item in enumerate(extra):
            if not isinstance(item, dict):
                continue
            rl_sub = item.get("rate_limit") if isinstance(item.get("rate_limit"), dict) else {}
            epw = rl_sub.get("primary_window")
            esw = rl_sub.get("secondary_window")
            if not (isinstance(epw, dict) or isinstance(esw, dict)):
                continue
            sub_id = str(item.get("limit_name") or item.get("metered_feature") or f"extra-{idx}").strip()
            metrics.extend(
                _build_codex_metrics_from_windows(
                    [("primary", epw), ("secondary", esw)],
                    now_ms=now_ms,
                    group=sub_id,
                    id_prefix=sub_id.lower().replace(" ", "-"),
                )
            )
            legacy.append({
                "id": sub_id,
                "name": sub_id,
                "plan": plan_raw or None,
                "primary": _legacy_win_from_raw(epw, now_ms),
                "secondary": _legacy_win_from_raw(esw, now_ms),
                "credits": None,
                "unlimited": False,
            })

    return plan_label, sort_quota_metrics(metrics), legacy


def normalize_legacy_codex_quota_list(quota_list, now_ms=None):
    """Convert legacy codex_quota() bucket list into unified (plan_label, metrics)."""
    if not isinstance(quota_list, list) or not quota_list:
        return "Codex", []
    if now_ms is None:
        now_ms = _now_ms()
    multi = len(quota_list) > 1
    plan_label = "Codex"
    metrics = []
    for idx, b in enumerate(quota_list):
        if not isinstance(b, dict):
            continue
        if b.get("plan") and plan_label == "Codex":
            plan_label = format_codex_plan_label(b.get("plan"))
        grp = str(b.get("name") or b.get("id") or f"pool-{idx}").strip() if multi else None
        prefix = str(b.get("id") or f"pool-{idx}").strip() if multi else ""
        metrics.extend(
            _build_codex_metrics_from_windows(
                [("primary", b.get("primary")), ("secondary", b.get("secondary"))],
                now_ms=now_ms,
                group=grp,
                id_prefix=prefix,
            )
        )
    return plan_label, sort_quota_metrics(metrics)


def _read_latest_codex_jsonl_rate_limits(codex_home, max_files=15):
    """Scan most recent Codex session JSONL files for latest token_count rate_limits snapshot."""
    roots = [os.path.join(codex_home, "sessions"), os.path.join(codex_home, "archived_sessions")]
    candidates = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        for fn in glob.iglob(os.path.join(root, "**", "*.jsonl"), recursive=True):
            try:
                candidates.append((os.path.getmtime(fn), fn))
            except OSError:
                continue
    candidates.sort(key=lambda x: x[0], reverse=True)

    latest = None
    for mtime_s, fn in candidates[:max_files]:
        try:
            with open(fn, "rb") as f:
                f.seek(0, os.SEEK_END)
                sz = f.tell()
                if sz > 512 * 1024:
                    f.seek(sz - 512 * 1024)
                else:
                    f.seek(0)
                chunk = f.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in chunk.splitlines():
            if not line or line[0] != "{" or "token_count" not in line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "event_msg":
                continue
            payload = obj.get("payload")
            if not isinstance(payload, dict) or payload.get("type") != "token_count":
                continue
            rl = payload.get("rate_limits")
            if not isinstance(rl, dict):
                continue
            ts_ms = parse_reset_at_ms(obj.get("timestamp"), now_ms=int(mtime_s * 1000)) or int(mtime_s * 1000)
            if latest is None or ts_ms >= latest["ts_ms"]:
                latest = {
                    "ts_ms": ts_ms,
                    "plan_type": rl.get("plan_type"),
                    "primary": rl.get("primary"),
                    "secondary": rl.get("secondary"),
                    "credits": rl.get("credits"),
                }
    return latest


def _read_codex_jsonl_fallback(codex_home, reason_note=""):
    """Read local Codex session JSONL files and normalize quota metrics without blocking subprocesses."""
    snap = _read_latest_codex_jsonl_rate_limits(codex_home)
    if not snap:
        return None
    plan_raw = str(snap.get("plan_type") or "").strip()
    plan_lbl = format_codex_plan_label(plan_raw)
    pw, sw, cr = snap.get("primary"), snap.get("secondary"), snap.get("credits") or {}
    now_ms = _now_ms()
    metrics = sort_quota_metrics(
        _build_codex_metrics_from_windows([("primary", pw), ("secondary", sw)], now_ms=now_ms)
    )
    if not metrics:
        return None
    legacy_fb = [{
        "id": "codex",
        "name": "codex",
        "plan": plan_raw or None,
        "primary": _legacy_win_from_raw(pw, now_ms),
        "secondary": _legacy_win_from_raw(sw, now_ms),
        "credits": cr.get("balance") if cr.get("has_credits") else None,
        "unlimited": bool(cr.get("unlimited")),
    }]
    return {
        "ok": True,
        "agent": "codex",
        "planLabel": plan_lbl,
        "metrics": metrics,
        "quota": legacy_fb,
        "stale": True,
        "source": "jsonl",
        "note": reason_note or "本地会话缓存",
        "fetchedAt": now_ms,
    }


def fetch_codex_quota(*, codex_home=None, app_server_quota_fn=None, force=False):
    """Fetch Codex quota via wham/usage HTTP fast path, falling back to app-server and local JSONL."""
    base_codex = codex_home or os.path.join(os.path.expanduser("~"), ".codex")

    def _work():
        now_ms = _now_ms()
        now_s = now_ms / 1000.0
        auth = _read_json_file_safe(os.path.join(base_codex, "auth.json")) or {}
        tokens = auth.get("tokens") if isinstance(auth.get("tokens"), dict) else {}
        access_token = str(tokens.get("access_token") or "").strip()
        account_id = str(tokens.get("account_id") or "").strip()

        def _try_fallbacks(reason_note=""):
            if callable(app_server_quota_fn):
                try:
                    legacy_list = app_server_quota_fn()
                    if isinstance(legacy_list, list) and legacy_list:
                        plan_lbl, metrics = normalize_legacy_codex_quota_list(legacy_list, now_ms=_now_ms())
                        if metrics:
                            return {
                                "ok": True,
                                "agent": "codex",
                                "planLabel": plan_lbl,
                                "metrics": metrics,
                                "quota": legacy_list,
                                "source": "app-server",
                                "fetchedAt": _now_ms(),
                            }
                except Exception:
                    pass

            return _read_codex_jsonl_fallback(base_codex, reason_note=reason_note)

        cd_until = _check_cooldown("codex", now_s)
        if cd_until:
            lg = _fallback_from_last_good("codex", "接口限流冷却中（显示上次缓存）")
            if lg.get("ok"):
                return lg
            fb = _try_fallbacks("接口限流冷却中（显示本地缓存）")
            if fb:
                return fb
            return {"ok": False, "agent": "codex", "error": "触发 429 限流，暂停请求", "metrics": [], "quota": []}

        if access_token:
            headers = {
                "Authorization": f"Bearer {access_token}",
                "User-Agent": "codex-cli",
                "Accept": "application/json",
            }
            if account_id:
                headers["ChatGPT-Account-Id"] = account_id
            try:
                st, hdrs, raw = _http_json_request(CODEX_WHAM_USAGE_URL, method="GET", headers=headers, timeout=4.5)
                if st == 429:
                    _record_rate_limit("codex", hdrs, time.time())
                    lg = _fallback_from_last_good("codex", "接口限流冷却中（显示上次缓存）")
                    if lg.get("ok"):
                        return lg
                    fb = _try_fallbacks("接口限流冷却中（显示本地缓存）")
                    if fb:
                        return fb
                    return {"ok": False, "agent": "codex", "error": "触发 429 限流，暂停请求", "metrics": [], "quota": []}
                if 200 <= st < 300:
                    data = _parse_json_bytes(raw)
                    if isinstance(data, dict):
                        _clear_rate_limit("codex")
                        plan_lbl, metrics, legacy = parse_codex_wham_payload(data, now_ms=_now_ms())
                        return {
                            "ok": True,
                            "agent": "codex",
                            "planLabel": plan_lbl,
                            "metrics": metrics,
                            "quota": legacy,
                            "source": "wham",
                            "fetchedAt": _now_ms(),
                        }
            except Exception:
                pass

        fb = _try_fallbacks("联网刷新失败，显示本地会话缓存")
        if fb:
            return fb

        if not access_token and not str(auth.get("OPENAI_API_KEY") or "").strip():
            return {"ok": False, "agent": "codex", "error": "未检测到 Codex 登录或凭据", "metrics": [], "quota": []}
        return _fallback_from_last_good("codex", "联网刷新失败，显示上次缓存", "无法获取 Codex 额度")

    return _run_cached_singleflight(
        "codex",
        force=bool(force),
        ttl_s=_QUOTA_CACHE_TTL_S,
        worker_fn=_work,
        fast_fallback_fn=lambda: _read_codex_jsonl_fallback(base_codex, "本地会话缓存"),
    )
