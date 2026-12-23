#!/usr/bin/env python3
"""
Antigravity 中间代理 (agy_bridge)  v2

子命令：
  serve [--port 8765]   启动本地 Web 服务（前端页面 + API 代理），主入口
  status [--out] [--json]  一次性生成静态报表（兼容旧用法）
  meta <id>             查看会话元数据
  send <id> <内容>       发指令（默认直发；--dry-run 预览）

Antigravity 指令发送与会话控制通过官方 Antigravity CLI (`agy acp`) 实现，
无需从 language_server.exe 命令行抓取 CSRF token；仅在未安装 `agy` 且显式提供
ANTIGRAVITY_LS_ADDRESS / ANTIGRAVITY_CSRF_TOKEN 环境变量时回退旧版 agentapi。

数据源：
  - 会话清单/状态：~/.gemini/{antigravity,antigravity-cli}/conversation_summaries.db
  - 归档标记：~/.gemini/{antigravity,antigravity-cli}/annotations/<id>.pbtxt (archived:true)
  - 对话内容：~/.gemini/{antigravity,antigravity-cli}/brain/<id>/.system_generated/logs/transcript.jsonl
  - 发指令：官方 Antigravity CLI (agy acp JSON-RPC)

边界：Antigravity 无实时运行状态接口，页面状态来自本地快照；网络断开无直接信号，
仅由节点可达性与官方 CLI 可用性间接反映。
"""

import argparse
import hashlib
import base64
from collections import deque
import copy
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import glob
import html
import json
import http.client
import logging
import os
import pathlib
import queue
import re
import shutil
import socket
import sqlite3
import subprocess

# pythonw 无控制台：子进程默认会各弹一个控制台窗口，统一加 CREATE_NO_WINDOW
if os.name == "nt":
    _orig_popen_init = subprocess.Popen.__init__

    def _popen_no_window(self, *a, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000
        _orig_popen_init(self, *a, **kw)

    subprocess.Popen.__init__ = _popen_no_window
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, unquote, urlencode, quote

from bridge.history_tail import TurnCache
from bridge import phd_dot
from bridge.node_routes import NodeRoutes, NoRedirect, TARGET_HEADER, instance_id, cache_key as _node_cache_key
from bridge.sync import DesktopObservers, transcript_page
from bridge import (
    BridgeError,
    NetworkMonitor,
    StreamWAL,
    atomic_json_save,
    classify_exception,
    compute_ver,
    diag_log,
    dispatch_web_proxy,
    err_response,
    fetch_agy_quota,
    fetch_codex_quota,
    get_diag_logger,
    get_event_bus,
    get_interaction_manager,
    get_sse_buffer,
    get_turn_queue,
    get_update_manager,
    get_web_mount_store,
    init_diag_logger,
    pool_request,
    probe_mount_url,
    safe_json_load,
)
from bridge.interactions import (
    CODEX_APPROVALS, InteractionConflict, codex_review_details, codex_review_result,
    build_codex_rpc_answers,
    normalize_agy_ask_question,
    agy_review_details,
    normalize_agy_steps,
    normalize_codex_plan,
    normalize_codex_user_input,
)
from bridge.wal import redact
from bridge.send_receipts import SendReceipts
from bridge.turn_queue import QueueVersionError

TZH8 = dt.timezone(dt.timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
AUDIT_LOG_PATH = os.path.join(DATA_DIR, "audit.jsonl")
_audit_lock = threading.RLock()
init_diag_logger(HERE)
_net_monitor_lock = threading.Lock()
_net_monitor = None


def _diag():
    return get_diag_logger(HERE)


def _get_net_monitor():
    global _net_monitor
    with _net_monitor_lock:
        if _net_monitor is None:
            _net_monitor = NetworkMonitor(_diag(), load_nodes_fn=load_nodes)
        return _net_monitor


_wal = StreamWAL(os.path.join(DATA_DIR, "live_wal"), flush_interval_s=1.0)
_TURN_PLANS_LOCK = threading.RLock()
_TURN_PLANS_PATH = os.path.join(DATA_DIR, "turn_plans.json")
_TURN_PLANS_MEM = None


def _load_turn_plans_locked():
    global _TURN_PLANS_MEM
    if _TURN_PLANS_MEM is None:
        raw = safe_json_load(_TURN_PLANS_PATH, {"bySession": {}})
        by_sess = raw.get("bySession") if isinstance(raw, dict) else {}
        _TURN_PLANS_MEM = by_sess if isinstance(by_sess, dict) else {}
    return _TURN_PLANS_MEM


def _record_turn_plan(agent, sid, plan_steps, explanation="", ts_ms=0, turn_ts=0):
    if not agent or not sid or not plan_steps:
        return
    now_ms = int(ts_ms or time.time() * 1000)
    t_ts = int(turn_ts or now_ms)
    key = f"{agent}:{sid}"
    entry = {
        "turnTs": t_ts,
        "ts": now_ms,
        "planSteps": copy.deepcopy(list(plan_steps)),
        "explanation": str(explanation or "").strip(),
    }
    with _TURN_PLANS_LOCK:
        store = _load_turn_plans_locked()
        arr = list(store.get(key) or ())
        replaced = False
        for i in range(len(arr) - 1, -1, -1):
            rec = arr[i]
            if not isinstance(rec, dict):
                continue
            if (turn_ts and int(rec.get("turnTs") or 0) == t_ts) or (not turn_ts and abs(now_ms - int(rec.get("ts") or 0)) < 120000):
                arr[i] = entry
                replaced = True
                break
        if not replaced:
            arr.append(entry)
        store.pop(key, None)
        store[key] = arr[-12:]
        while len(store) > 300:
            store.pop(next(iter(store)), None)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            atomic_json_save(_TURN_PLANS_PATH, {"bySession": store})
        except Exception:
            pass


def _lookup_turn_plan(agent, sid, min_ts=0, max_ts=0, strict_min=False):
    if not agent or not sid:
        return [], ""
    key = f"{agent}:{sid}"
    lo = int(min_ts) if (min_ts and strict_min) else ((int(min_ts) - 5000) if min_ts else 0)
    hi = int(max_ts) if max_ts else 0
    with _TURN_PLANS_LOCK:
        store = _load_turn_plans_locked()
        arr = store.get(key) or []
        for rec in reversed(arr):
            if not isinstance(rec, dict) or not rec.get("planSteps"):
                continue
            r_ts = int(rec.get("ts") or rec.get("turnTs") or 0)
            if lo and r_ts and r_ts < lo:
                continue
            if hi and r_ts and r_ts >= hi:
                continue
            return copy.deepcopy(list(rec["planSteps"])), str(rec.get("explanation") or "")
    return [], ""


def _turn_plans_ver(agent, sid):
    if not agent or not sid:
        return (0, 0)
    key = f"{agent}:{sid}"
    with _TURN_PLANS_LOCK:
        store = _load_turn_plans_locked()
        arr = store.get(key) or []
        if not arr:
            return (0, 0)
        last = arr[-1] if isinstance(arr[-1], dict) else {}
        return (len(arr), int(last.get("ts") or 0))


def _bus():
    return get_event_bus(HERE)


def _ix_mgr():
    return get_interaction_manager(HERE)


def _sse_buf():
    return get_sse_buffer()


def _turn_q():
    return get_turn_queue(HERE)


_ext_queue_lock = threading.Lock()
_ext_queue_watchers = set()


def _execution_revision(agent, sid, owner, turn_id):
    raw = json.dumps([agent, sid, owner, turn_id], ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _session_execution(agent, sid, *, wb_state=None, native=False, external_running=None):
    """Advisory UI snapshot. Recheck the same target inside the writer before acting."""
    owner, running, turn_id = "unknown", None, ""
    stop = steer = replace = False
    send, reason = True, ""
    if agent in ("agy", "codex"):
        # Snapshots are also built from the stream inside the turn lock.
        active = (_agy_active_turns if agent == "agy" else _codex_active_turns).get(sid)
        if active is not None:
            owner, running = "bridge", True
            turn_id = active.get("turn_id") or ""
            if active.get("cancel_sent"):
                send, reason = False, "正在停止，等待执行端确认"
            elif active.get("respawning"):
                send, reason = False, "正在恢复执行端"
            else:
                stop = True
                steer = agent == "codex" and bool(turn_id) and not active.get("pending_steers")
                replace = agent == "agy" and bool(turn_id)
        else:
            if agent == "codex":
                held = _codex_writer_lock_held(sid)
                running = _codex_desktop_run_state(sid) if external_running is None else external_running
                remote = bool(held or running or native)
                if remote and _codex_prefs_get(sid).get("reviewPolicy") in ("workspace", "readonly"):
                    send, reason = False, "此会话有权限限制，请等桌面端释放后再发送"
            else:
                running = _agy_transcript_tail_running(sid) if external_running is None else external_running
                remote = bool(running)
            owner = "desktop" if remote else "bridge"
            if remote and not reason:
                reason = "请在桌面端停止，手机可排队" if running else "由桌面端接收排队消息"
    elif agent == "workbuddy":
        import wb_api
        running, turn_id = wb_state if wb_state is not None else wb_api.execution(sid)
        owner = "workbuddy"
        stop = replace = bool(running and turn_id)
        if running and not stop:
            reason = "未取得唯一活动请求，请在 WorkBuddy 内停止"
    if running is None:
        owner, send, reason = "unknown", False, "正在核对执行状态，草稿已保留"
    return {"owner": owner, "running": running, "canStop": stop, "canSteer": steer,
            "canStopAndSend": replace, "canSend": send, "reason": reason,
            "revision": _execution_revision(agent, sid, owner, turn_id)}


def _check_execution(execution, expected):
    if expected is not None and execution["revision"] != expected:
        raise _QueuePreflightError("当前回合已变化，未执行操作，请核对后重试")


def _queue_state_dict(agent, sid, *, wb_state=None, external_running=None):
    ag = str(agent or "").strip().lower()
    items, paused, version = _turn_q().snapshot(agent, sid)
    native = []
    if ag == "codex" and sid:
        native = _codex_native_queue_items(sid)
        if native:
            native_mids = {it["mid"] for it in native if it.get("mid")}
            items = native + [it for it in items if it.get("mid") not in native_mids]
    execution = _session_execution(ag, sid, wb_state=wb_state, native=bool(native),
                                   external_running=external_running)
    reviewing = any(item.get("deliveryUnknown") for item in items)
    for item in items:
        item["queueVersion"] = version
        if item.get("source") == "codex-native":
            item.update(canStart=bool(item.get("canStart") and execution["running"] is False),
                        canSteer=False, canStopAndSend=False, canRecall=False, canReorder=False)
            continue
        enabled = not (reviewing or item.get("editing") or item.get("dispatching"))
        item.update(canStart=enabled and execution["running"] is False and execution["owner"] != "desktop",
                    canSteer=enabled and execution["canSteer"],
                    canStopAndSend=enabled and execution["canStopAndSend"])
        if reviewing:
            item["canReorder"] = False
    return {
        "execution": execution,
        "queuedMessages": items,
        "queuePaused": paused,
        "queueVersion": version,
    }


def _emit_queue_state(agent, sid, ev_type="queue_updated", **extra):
    snapshot = _queue_state_dict(agent, sid)
    payload = {"type": ev_type, **snapshot, **extra}
    if agent == "codex":
        _codex_stream_emit(sid, payload)
    elif agent == "agy":
        _agy_stream_emit(sid, payload)
    return snapshot["queuedMessages"]


def _notify_queue_dispatch(agent, sid, item, result):
    if result.get("queued") or result.get("transport") == "codex-queue":
        _emit_queue_state(agent, sid, "queue_updated")
        return False
    _emit_queue_state(agent, sid, "queued_dispatched", item=item)
    return True


def _is_agent_busy(agent, sid):
    ag = str(agent or "agy").strip().lower()
    if ag == "agy":
        return _agy_is_running(sid) or _agy_is_externally_running(sid)
    if ag == "codex":
        return _codex_is_running(sid) or _codex_is_externally_running(sid) or bool(_codex_active_turn(sid))
    if ag == "workbuddy":
        try:
            import wb_api
            return wb_api.is_running(sid) is not False
        except Exception:
            return True
    return False


class _QueuePreflightError(ValueError):
    """Agent write was not attempted."""


def _dispatch_queued_item(agent, sid, item, steer=False, *, confirm_stop=False, expected=None):
    """Settle one durable reservation regardless of which wake-up fired."""
    try:
        result = _send_claimed_item(agent, sid, item, steer, confirm_stop, expected)
    except (_CodexDesktopLocked, _QueuePreflightError):
        _turn_q().settle(agent, sid, item, "rejected")
        raise
    except Exception:
        _turn_q().settle(agent, sid, item, "unknown")
        raise
    # Native Codex owns a separate persisted intent keyed by client id.
    external = result.get("transport") == "codex-queue"
    target = result.get("id") or sid
    unknown = result.get("deliveryUnknown") and not external
    if not result.get("_awaitingAck"):
        # An agent may have become busy since the idle check. Keep the original
        # claim at the front in this case instead of creating a second item.
        requeued = result.get("queued") and not external
        _turn_q().settle(agent, target, item, "unknown" if unknown else "rejected" if requeued else "accepted")
        if requeued:
            result.update(_queue_state_dict(agent, target))
    if agent == "workbuddy" and _turn_q().list_items(agent, target):
        _ensure_external_queue_watcher(agent, target)
    return result


def _send_claimed_item(agent, sid, item, steer, confirm_stop, expected=None):
    ag = str(agent or "agy").strip().lower()
    text = item.get("text", "")
    raw_text = item.get("rawText")
    contexts = item.get("contexts") or []
    atts = item.get("attachments") or []
    mid = item.get("mid", "") or item.get("id", "") or ""
    if ag == "agy":
        res = agy_send(sid, text, attachments=atts, interrupt=bool(steer), mid=mid, raw_text=raw_text,
                       contexts=contexts, claim=item.get("_claim"), confirm_stop=confirm_stop, expected=expected)
    elif ag == "codex":
        res = codex_send(sid, text, attachments=atts, steer=bool(steer), mid=mid,
                         raw_text=raw_text, contexts=contexts, from_queue=True, claim=item.get("_claim"), expected=expected)
    elif ag == "workbuddy":
        import wb_api
        with wb_api.send_guard(sid):
            try:
                if steer:
                    _wb_stop_before_send(sid, expected, confirm_stop)
                else:
                    wb_api.require_idle(sid)
            except ValueError as exc:
                raise _QueuePreflightError(str(exc)) from exc
            res = wb_api.send(sid, text, mid=mid or ("wb_" + uuid.uuid4().hex[:10]), attachments=atts)
        res["steered"] = bool(steer and res.get("ok"))
        if res.get("ok"):
            _emit_bus_event("session.turn.started", subject=f"workbuddy:{sid}", agent="workbuddy", sessionId=sid)
    else:
        raise ValueError(f"未知 Agent 类型: {ag}")
    if isinstance(res, dict) and res.get("ok") is False:
        raise RuntimeError(res.get("error") or "发送排队消息失败")
    _turn_clear_interrupted(ag, sid)
    if ag == "codex" and res.get("transport") == "codex-queue" and _turn_q().list_items(ag, sid):
        if res.get("deliveryUnknown"):
            _turn_q().set_paused(ag, sid, True)
        elif not _turn_q().is_paused(ag, sid):
            _ensure_external_queue_watcher(ag, sid)
    return res


def _wb_stop_before_send(sid, expected, confirmed):
    import wb_api
    status = wb_api.execution(sid)
    execution = _session_execution("workbuddy", sid, wb_state=status)
    _check_execution(execution, expected)
    if not confirmed or not execution["canStopAndSend"]:
        raise _QueuePreflightError("请核对并确认要停止的 WorkBuddy 回合，未发送")
    try:
        wb_api.require_idle(sid, confirm_stop=True, expected=status[1])
    except ValueError:
        if _turn_q().has_claim("workbuddy", sid) or _turn_q().list_items("workbuddy", sid):
            _turn_q().set_paused("workbuddy", sid, True)
        raise


def _ensure_external_queue_watcher(agent, sid):
    """Watch external/async agent run for finish and auto-dispatch unpaused queued messages in order."""
    ag = str(agent or "").strip().lower()
    if ag not in ("agy", "codex", "workbuddy"):
        return
    key = (ag, sid)
    with _ext_queue_lock:
        if key in _ext_queue_watchers:
            return
        _ext_queue_watchers.add(key)

    def _watch():
        try:
            idle_streak = 0
            lock_retries = 0
            while True:
                if (ag == "agy" and _agy_is_running(sid)) or (ag == "codex" and _codex_is_running(sid)):
                    return
                if not _turn_q().list_items(ag, sid) or _turn_q().is_paused(ag, sid):
                    return
                # A desktop writer consumes native queue items itself, even
                # while a turn is running. Never try to take its writer lock.
                desktop = ag == "codex" and _codex_writer_lock_held(sid)
                if desktop or not _is_agent_busy(ag, sid):
                    idle_streak += 1
                    if idle_streak >= 2:
                        nxt, _ = _turn_q().claim(ag, sid)
                        if nxt:
                            try:
                                result = _dispatch_queued_item(ag, sid, nxt, steer=False)
                            except _CodexDesktopLocked:
                                lock_retries += 1
                                if lock_retries >= 3:
                                    _turn_q().set_paused(ag, sid, True)
                                    _emit_queue_state(ag, sid, "queue_updated")
                                    diag_log("WARN", "turn", "codex.delivery_paused", sid=sid)
                                    return
                                _emit_queue_state(ag, sid, "queue_updated")
                                idle_streak = 0
                                time.sleep(5 * lock_retries)
                                continue
                            except Exception:
                                _turn_q().set_paused(ag, sid, True)
                                _emit_queue_state(ag, sid, "queue_updated")
                                return
                            if ag == "codex" and result.get("transport") == "codex-queue":
                                lock_retries = 0
                                _emit_queue_state(ag, sid, "queue_updated")
                                continue
                            _emit_queue_state(ag, sid, "queued_dispatched", item=_turn_q().to_public(nxt))
                            if ag == "workbuddy":
                                idle_streak = 0
                                time.sleep(0.8)
                                continue
                        elif _turn_q().list_items(ag, sid):
                            # The oldest item can be temporarily held by the editor.
                            time.sleep(0.8)
                            continue
                        return
                else:
                    idle_streak = 0
                time.sleep(0.8)
        except Exception:
            pass
        finally:
            with _ext_queue_lock:
                _ext_queue_watchers.discard(key)

    threading.Thread(target=_watch, daemon=True).start()


def _mounts():
    return get_web_mount_store(HERE)


def _updater():
    return get_update_manager(
        HERE,
        schedule_restart_fn=_schedule_bridge_restart,
        emit_event_fn=_emit_bus_event,
        get_active_turns_fn=_active_all_tasks,
        audit_fn=audit,
    )


def _emit_bus_event(event_type, subject="", **data):
    try:
        _turn_samples.event(event_type,data)
    except Exception:
        pass
    try:
        return _bus().emit(event_type, subject=subject, data=data, node_id="local")
    except Exception:
        return None
HOME = os.path.expanduser("~")
AGY = os.path.join(HOME, ".gemini", "antigravity")
AGY_CLI_HOME = os.path.join(HOME, ".gemini", "antigravity-cli")
AGY_CLI_EXE = (
    os.path.join(os.environ.get("LOCALAPPDATA", ""), "agy", "bin", "agy.exe")
    if os.name == "nt"
    else os.path.join(HOME, ".local", "bin", "agy")
)
LS_EXE = os.path.join(
    os.environ.get("LOCALAPPDATA", ""),
    "Programs", "antigravity", "resources", "bin", "language_server.exe",
)
CODEX_HOME = os.path.join(HOME, ".codex")
CODEX_EXE = os.path.join(
    os.environ.get("LOCALAPPDATA", ""),
    "Programs", "OpenAI", "Codex", "bin", "codex.exe",
)
CODEX_STATE = os.path.join(CODEX_HOME, "state_5.sqlite")
CODEX_HISTORY = os.path.join(CODEX_HOME, "thread_history_1.sqlite")
CODEX_QUEUE_DB = os.path.join(CODEX_HOME, "queue_1.sqlite")
CODEX_WRITER_LOCKS_DIR = os.path.join(CODEX_HOME, "thread-writer-locks")
CODEX_SUBMISSIONS_PATH = os.path.join(HERE, "data", "codex_submissions.json")
_CODEX_SUBMISSIONS_LOCK = threading.Lock()


def codex_conn():
    if not (os.path.exists(CODEX_STATE) and os.path.exists(CODEX_HISTORY)):
        raise RuntimeError("未发现 Codex 数据文件，Codex 是否安装/运行过？")
    s = _sqlite_ro(CODEX_STATE, row_factory=sqlite3.Row)
    h = _sqlite_ro(CODEX_HISTORY, row_factory=sqlite3.Row)
    return s, h


def _sqlite_ro(db_path, row_factory=None):
    c = sqlite3.connect("file:" + db_path + "?mode=ro", uri=True, timeout=3.0)
    try:
        c.execute("PRAGMA busy_timeout=3000")
    except Exception:
        pass
    if row_factory is not None:
        c.row_factory = row_factory
    return c

# ---------- Windows 进程命令行读取 ----------
class UNICODE_STRING(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.c_void_p)]


class PROCESS_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("Reserved1", ctypes.c_void_p), ("PebBaseAddress", ctypes.c_void_p),
        ("Reserved2", ctypes.c_void_p * 2), ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


def _cmdline(pid):
    ntdll, k32 = ctypes.WinDLL("ntdll"), ctypes.WinDLL("kernel32")
    h = k32.OpenProcess(0x0400 | 0x0010, False, pid)
    if not h:
        return None
    try:
        pbi = PROCESS_BASIC_INFORMATION()
        if ntdll.NtQueryInformationProcess(h, 0, ctypes.byref(pbi), ctypes.sizeof(pbi), None) != 0:
            return None
        if not pbi.PebBaseAddress:
            return None
        pp = ctypes.c_void_p()
        k32.ReadProcessMemory(h, ctypes.c_void_p(pbi.PebBaseAddress + 0x20), ctypes.byref(pp), 8, None)
        if not pp.value:
            return None
        us = UNICODE_STRING()
        k32.ReadProcessMemory(h, ctypes.c_void_p(pp.value + 0x70), ctypes.byref(us), ctypes.sizeof(us), None)
        if not us.Buffer:
            return None
        buf = ctypes.create_unicode_buffer(us.Length // 2 + 1)
        k32.ReadProcessMemory(h, ctypes.c_void_p(us.Buffer), buf, us.Length, None)
        return buf.value
    finally:
        k32.CloseHandle(h)


def _find_session_exes(exe_names):
    """Windows 下通过 Toolhelp32 枚举当前交互会话中指定进程名的去重可执行文件路径列表。"""
    if os.name != "nt":
        return []
    if isinstance(exe_names, str):
        targets = {exe_names.lower()}
    else:
        targets = {str(n).lower() for n in (exe_names or ()) if n}
    if not targets:
        return []
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD),
            ("th32ProcessID", wt.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", wt.LONG),
            ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260),
        ]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
    k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32FirstW.restype = wt.BOOL
    k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.restype = wt.BOOL
    k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    k32.OpenProcess.restype = wt.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    k32.QueryFullProcessImageNameW.restype = wt.BOOL
    k32.ProcessIdToSessionId.argtypes = [wt.DWORD, ctypes.POINTER(wt.DWORD)]
    k32.ProcessIdToSessionId.restype = wt.BOOL
    k32.CloseHandle.argtypes = [wt.HANDLE]
    k32.CloseHandle.restype = wt.BOOL

    my_sid = wt.DWORD(0)
    filter_sid = bool(k32.ProcessIdToSessionId(os.getpid(), ctypes.byref(my_sid)))

    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return []
    found = []
    seen = set()
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(pe)
        if not k32.Process32FirstW(snap, ctypes.byref(pe)):
            return []
        while True:
            if pe.szExeFile.lower() in targets:
                sid_ok = True
                if filter_sid:
                    proc_sid = wt.DWORD(0)
                    if k32.ProcessIdToSessionId(pe.th32ProcessID, ctypes.byref(proc_sid)):
                        sid_ok = (proc_sid.value == my_sid.value)
                if sid_ok:
                    h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pe.th32ProcessID)
                    if h:
                        try:
                            buf = ctypes.create_unicode_buffer(1024)
                            sz = wt.DWORD(len(buf))
                            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                                path = buf.value
                                if path and os.path.exists(path):
                                    key = os.path.normcase(os.path.realpath(path))
                                    if key not in seen:
                                        seen.add(key)
                                        found.append(path)
                        finally:
                            k32.CloseHandle(h)
            if not k32.Process32NextW(snap, ctypes.byref(pe)):
                break
    finally:
        k32.CloseHandle(snap)
    return found


def _find_running_exes(exe_name):
    """Windows 下通过 Toolhelp32 枚举运行中进程并返回去重后的可执行文件路径列表。"""
    return _find_session_exes((exe_name,))


def _find_running_exe(exe_name):
    """Windows 下通过 Toolhelp32 枚举运行中进程并返回首个存在的可执行文件路径。"""
    exes = _find_running_exes(exe_name)
    return exes[0] if exes else None


def resolve_ls_exe():
    env_exe = os.environ.get("ANTIGRAVITY_AGENTAPI_EXE", "").strip()
    if env_exe and os.path.exists(env_exe):
        return env_exe
    return LS_EXE


_agy_cli_lock = threading.Lock()
_agy_ver_cache = {}  # (exe_path, mtime) -> version str (only non-empty cached)
_agy_cli_last_ok_ver = ""
_agy_cli_cache = (None, 0.0)


def _agy_cli_version_detail(exe_path):
    """读取 `agy --version`，返回 (version_str, timed_out)；绝不永久缓存空值/失败。"""
    global _agy_cli_last_ok_ver
    try:
        mtime = os.path.getmtime(exe_path)
    except OSError:
        return "", False
    cache_key = (os.path.normcase(os.path.realpath(exe_path)), mtime)
    with _agy_cli_lock:
        cached = _agy_ver_cache.get(cache_key)
    if cached:
        return cached, False
    ver = ""
    timed_out = False
    try:
        r = subprocess.run(
            [exe_path, "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "").strip() or (r.stderr or "").strip()
        if r.returncode == 0 and out:
            ver = out.splitlines()[0].strip()
    except subprocess.TimeoutExpired:
        timed_out = True
        ver = ""
    except Exception:
        ver = ""
    if ver:
        with _agy_cli_lock:
            _agy_ver_cache[cache_key] = ver
            _agy_cli_last_ok_ver = ver
    return ver, timed_out


def _agy_cli_version(exe_path):
    """读取 `agy --version` 并按路径+mtime 缓存有效版本（失败不缓存）。"""
    ver, _ = _agy_cli_version_detail(exe_path)
    return ver


def resolve_agy_cli():
    """查找官方 Antigravity CLI (agy.exe) 路径，带 60 秒缓存。"""
    global _agy_cli_cache
    for env_key in ("AGY_CLI_EXE", "ANTIGRAVITY_CLI_EXE"):
        env_exe = os.environ.get(env_key, "").strip()
        if env_exe and os.path.exists(env_exe):
            return env_exe
    now = time.time()
    with _agy_cli_lock:
        cached_path, cached_ts = _agy_cli_cache
        if cached_path and os.path.exists(cached_path) and (now - cached_ts) < 60:
            return cached_path

    candidates = [
        AGY_CLI_EXE,
        shutil.which("agy.exe"),
        shutil.which("agy"),
        *_find_running_exes("agy.exe"),
        os.path.join(HOME, ".local", "bin", "agy.exe"),
        os.path.join(HOME, ".local", "bin", "agy"),
    ]
    found = None
    for p in candidates:
        if p and os.path.exists(p):
            found = p
            break
    if found:
        with _agy_cli_lock:
            _agy_cli_cache = (found, time.time())
    return found


_codex_exe_lock = threading.Lock()
_codex_ver_cache = {}  # (exe_path, mtime) -> version tuple
_codex_exe_cache = (None, 0.0)


def _find_codex_msix_package():
    """查找 Windows Store / MSIX 版 OpenAI Codex 桌面客户端信息，避免枚举受限的 WindowsApps 目录。"""
    if os.name != "nt":
        return None
    try:
        import winreg
        import xml.etree.ElementTree as ET
    except Exception:
        return None

    reg_path = r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages"
    best = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path) as k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                    i += 1
                except OSError:
                    break
                if not sub.lower().startswith("openai.codex_"):
                    continue
                try:
                    with winreg.OpenKey(k, sub) as sk:
                        pkg_root, _ = winreg.QueryValueEx(sk, "PackageRootFolder")
                except OSError:
                    continue
                if not pkg_root or not os.path.isdir(pkg_root):
                    continue
                parts = sub.split("_")
                ver_parts = parts[1].split(".") if len(parts) > 1 else []
                ver_key = tuple(int(x) for x in ver_parts if x.isdigit())
                pub_id = sub.split("__", 1)[1] if "__" in sub else parts[-1]
                pfn = f"{parts[0]}_{pub_id}" if pub_id else sub
                if best is None or ver_key > best[0]:
                    best = (ver_key, pfn, pkg_root)
    except OSError:
        return None

    if not best:
        return None
    _, pfn, pkg_root = best
    app_id, app_exe = "App", "ChatGPT.exe"
    manifest = os.path.join(pkg_root, "AppxManifest.xml")
    if os.path.isfile(manifest):
        try:
            root = ET.parse(manifest).getroot()
            for el in root.iter():
                if el.tag.endswith("Application") and el.attrib.get("Id") and el.attrib.get("Executable"):
                    app_id = el.attrib["Id"]
                    app_exe = el.attrib["Executable"]
                    break
        except Exception:
            pass
    cli_exe = os.path.join(pkg_root, "app", "resources", "codex.exe")
    return {
        "pfn": pfn,
        "root": pkg_root,
        "app_id": app_id,
        "exe_name": os.path.basename(app_exe),
        "cli_exe": cli_exe if os.path.exists(cli_exe) else "",
    }


def _codex_version_key(exe_path):
    """解析 `codex.exe --version` 输出为可比较元组，正式版优先于同版本预发布版。"""
    try:
        mtime = os.path.getmtime(exe_path)
    except OSError:
        return (0, 0, 0, 0, 0)
    cache_key = (os.path.normcase(os.path.realpath(exe_path)), mtime)
    with _codex_exe_lock:
        cached = _codex_ver_cache.get(cache_key)
    if cached is not None and cached != (0, 0, 0, 0, 0):
        return cached
    ver = (0, 0, 0, 0, 0)
    try:
        r = subprocess.run(
            [exe_path, "--version"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (r.stdout or "") + "\n" + (r.stderr or "")
        m = re.search(r"(\d+)\.(\d+)\.(\d+)(?:-([^\s]+))?", out)
        if m:
            pre = m.group(4) or ""
            pre_num = 0
            if pre:
                pm = re.search(r"(\d+)", pre)
                if pm:
                    pre_num = int(pm.group(1))
            ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0 if pre else 1, pre_num)
    except Exception:
        ver = (0, 0, 0, 0, 0)
    if ver != (0, 0, 0, 0, 0):
        with _codex_exe_lock:
            _codex_ver_cache[cache_key] = ver
    return ver


def resolve_codex_exe():
    global _codex_exe_cache
    env_exe = os.environ.get("CODEX_EXE", "").strip()
    if env_exe and os.path.exists(env_exe):
        return env_exe
    now = time.time()
    with _codex_exe_lock:
        cached_path, cached_ts = _codex_exe_cache
        if cached_path and os.path.exists(cached_path) and (now - cached_ts) < 60:
            return cached_path

    candidates = []
    seen = set()

    def add_candidate(p):
        if p and os.path.exists(p):
            key = os.path.normcase(os.path.realpath(p))
            if key not in seen:
                seen.add(key)
                candidates.append(p)

    for p in _find_running_exes("codex.exe"):
        add_candidate(p)
    add_candidate(shutil.which("codex.exe"))

    which_cmd = shutil.which("codex")
    if which_cmd and os.path.exists(which_cmd):
        low = which_cmd.lower()
        if low.endswith(".exe"):
            add_candidate(which_cmd)
        elif low.endswith((".cmd", ".bat")):
            rel_bin = os.path.join(
                "node_modules", "@openai", "codex", "node_modules",
                "@openai", "codex-win32-x64", "vendor", "x86_64-pc-windows-msvc", "bin", "codex.exe",
            )
            for base_dir in (os.path.dirname(which_cmd), os.path.dirname(os.path.realpath(which_cmd))):
                add_candidate(os.path.join(base_dir, rel_bin))

    add_candidate(CODEX_EXE)
    msix_info = _find_codex_msix_package()
    if msix_info and msix_info.get("cli_exe"):
        add_candidate(msix_info["cli_exe"])

    best = max(candidates, key=_codex_version_key) if candidates else None
    if not best and which_cmd and os.path.exists(which_cmd):
        best = which_cmd
    if best:
        with _codex_exe_lock:
            _codex_exe_cache = (best, time.time())
    return best


def is_agy_installed():
    """检测本机是否安装了 Antigravity（CLI / 桌面服务端 / 会话数据库 / 显式环境变量任一存在）。"""
    return bool(
        resolve_agy_cli()
        or os.path.exists(resolve_ls_exe())
        or _agy_summary_dbs()
        or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        or resolve_client_launch_target("agy")
    )


def is_codex_installed():
    """检测本机是否安装了 Codex（codex.exe / MSIX 桌面端 / 本地状态数据库任一存在）。"""
    return bool(resolve_codex_exe() or os.path.exists(CODEX_STATE) or resolve_client_launch_target("codex"))


# ---------- 三端桌面客户端发现、存活探测与交互式拉起 ----------
_CLIENT_LABELS = {
    "agy": "Antigravity",
    "codex": "Codex",
    "workbuddy": "WorkBuddy",
}
_client_target_lock = threading.Lock()
_client_target_cache = {}  # agent -> (spec_or_none, ts)
_client_launch_lock = threading.Lock()
_client_launch_ts = {}  # agent -> monotonic ts


def _clean_reg_exe_path(raw_val):
    s = str(raw_val or "").strip()
    if not s:
        return ""
    if s.startswith('"') and '"' in s[1:]:
        s = s[1:s.index('"', 1)]
    elif "," in s:
        s = s.split(",", 1)[0]
    s = os.path.expandvars(s.strip().strip('"'))
    if not s.lower().endswith(".exe") or "unins" in os.path.basename(s).lower():
        return ""
    return s if os.path.isfile(s) else ""


def _find_uninstall_exe(keywords, preferred_names=()):
    """从 Windows Uninstall 注册表搜索桌面端可执行文件（排除 CLI 目录）。"""
    if os.name != "nt":
        return ""
    try:
        import winreg
    except Exception:
        return ""
    kws = [k.lower() for k in keywords if k]
    subkeys = (
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    bad_segments = ("\\bin\\", "\\resources\\", "\\node_modules\\")
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for sp in subkeys:
            try:
                with winreg.OpenKey(hive, sp) as root_k:
                    i = 0
                    while True:
                        try:
                            entry_name = winreg.EnumKey(root_k, i)
                            i += 1
                        except OSError:
                            break
                        try:
                            with winreg.OpenKey(root_k, entry_name) as ek:
                                try:
                                    disp = str(winreg.QueryValueEx(ek, "DisplayName")[0] or "")
                                except OSError:
                                    disp = ""
                                hay = f"{disp} {entry_name}".lower()
                                if not any(k in hay for k in kws):
                                    continue
                                try:
                                    inst = str(winreg.QueryValueEx(ek, "InstallLocation")[0] or "").strip().strip('"')
                                except OSError:
                                    inst = ""
                                if inst and os.path.isdir(inst):
                                    for pn in preferred_names:
                                        cand = os.path.join(inst, pn)
                                        if os.path.isfile(cand):
                                            return cand
                                try:
                                    icon_val = winreg.QueryValueEx(ek, "DisplayIcon")[0]
                                except OSError:
                                    icon_val = ""
                                exe = _clean_reg_exe_path(icon_val)
                                if exe and not any(seg in exe.lower() for seg in bad_segments):
                                    return exe
                        except OSError:
                            continue
            except OSError:
                continue
    return ""


def _resolve_client_launch_target_uncached(agent):
    local_app = os.environ.get("LOCALAPPDATA", "")
    prog_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    if agent == "workbuddy":
        try:
            import wb_bridge
            wb_exe = wb_bridge.install_path()
            if wb_exe and os.path.exists(wb_exe):
                return {"kind": "exe", "target": str(wb_exe)}
        except Exception:
            pass
        if sys.platform == "darwin":
            for ap in ("/Applications/WorkBuddy.app", os.path.join(HOME, "Applications", "WorkBuddy.app")):
                if os.path.exists(ap):
                    return {"kind": "mac_app", "target": ap}
        return None

    if agent == "agy":
        for env_key in ("ANTIGRAVITY_DESKTOP_EXE", "AGY_DESKTOP_EXE"):
            p = os.environ.get(env_key, "").strip().strip('"')
            if p and os.path.isfile(p):
                return {"kind": "exe", "target": p}
        if os.name == "nt":
            cands = []
            for p in _find_session_exes(("Antigravity.exe",)):
                cands.append(p)
            cands.extend([
                os.path.join(local_app, "Programs", "antigravity", "Antigravity.exe"),
                os.path.join(prog_files, "Antigravity", "Antigravity.exe"),
                os.path.abspath(os.path.join(os.path.dirname(resolve_ls_exe()), "..", "..", "..", "..", "..", "Antigravity.exe")),
            ])
            for c in cands:
                if c and os.path.isfile(c):
                    return {"kind": "exe", "target": c}
            reg_exe = _find_uninstall_exe(("antigravity",), ("Antigravity.exe",))
            if reg_exe:
                return {"kind": "exe", "target": reg_exe}
        elif sys.platform == "darwin":
            for ap in ("/Applications/Antigravity.app", os.path.join(HOME, "Applications", "Antigravity.app")):
                if os.path.exists(ap):
                    return {"kind": "mac_app", "target": ap}
        else:
            b = shutil.which("antigravity")
            if b:
                return {"kind": "exe", "target": b}
        return None

    if agent == "codex":
        env_p = os.environ.get("CODEX_DESKTOP_EXE", "").strip().strip('"')
        if env_p and os.path.isfile(env_p):
            return {"kind": "exe", "target": env_p}
        if os.name == "nt":
            msix = _find_codex_msix_package()
            if msix:
                return {
                    "kind": "shell_aumid",
                    "target": f"shell:AppsFolder\\{msix['pfn']}!{msix['app_id']}",
                    "root": msix["root"],
                    "exe_name": msix["exe_name"],
                }
            for c in (
                os.path.join(local_app, "Programs", "OpenAI", "Codex", "Codex.exe"),
                os.path.join(local_app, "Programs", "codex", "Codex.exe"),
                os.path.join(prog_files, "OpenAI", "Codex", "Codex.exe"),
            ):
                if os.path.isfile(c):
                    return {"kind": "exe", "target": c}
            reg_exe = _find_uninstall_exe(("codex",), ("Codex.exe", "ChatGPT.exe"))
            if reg_exe:
                return {"kind": "exe", "target": reg_exe}
        elif sys.platform == "darwin":
            for ap in ("/Applications/Codex.app", os.path.join(HOME, "Applications", "Codex.app")):
                if os.path.exists(ap):
                    return {"kind": "mac_app", "target": ap}
        return None
    return None


def resolve_client_launch_target(agent, force=False):
    """查找可交互拉起的桌面客户端目标（正结果缓存 60 秒）。"""
    ag = str(agent or "").strip().lower()
    if ag not in _CLIENT_LABELS:
        return None
    now = time.time()
    with _client_target_lock:
        ent = _client_target_cache.get(ag)
        if not force and ent and ent[0] is not None and (now - ent[1]) < 60:
            return dict(ent[0])
    spec = _resolve_client_launch_target_uncached(ag)
    if spec:
        with _client_target_lock:
            _client_target_cache[ag] = (dict(spec), time.time())
    return spec


def is_agent_client_running(agent):
    """检测对应桌面端 GUI 客户端当前是否在交互会话中运行（不把 CLI 子进程误判为桌面端）。"""
    ag = str(agent or "").strip().lower()
    if ag == "workbuddy":
        try:
            import wb_bridge
            return bool(wb_bridge.native_pid())
        except Exception:
            return False
    if ag == "agy":
        if os.name == "nt":
            return bool(_find_session_exes(("Antigravity.exe",)))
        try:
            pat = r"Antigravity\.app/Contents/MacOS/Electron|antigravity"
            return subprocess.run(["pgrep", "-f", pat], capture_output=True, timeout=3).returncode == 0
        except Exception:
            return False
    if ag == "codex":
        if os.name == "nt":
            spec = resolve_client_launch_target("codex")
            msix_root = os.path.normcase(os.path.realpath(spec["root"])) if (spec and spec.get("root") and os.path.exists(spec["root"])) else ""
            bad_segments = ("\\bin\\", "\\resources\\", "\\node_modules\\")
            for p in _find_session_exes(("ChatGPT.exe", "Codex.exe")):
                norm = os.path.normcase(os.path.realpath(p))
                base = os.path.basename(norm)
                if base == "chatgpt.exe":
                    if "openai.codex_" in norm or (msix_root and norm.startswith(msix_root + os.sep)):
                        return True
                elif base == "codex.exe":
                    if not any(seg in norm for seg in bad_segments):
                        return True
            return False
        try:
            return subprocess.run(["pgrep", "-f", r"Codex\.app/Contents/MacOS"], capture_output=True, timeout=3).returncode == 0
        except Exception:
            return False
    return False


def _shell_launch_target(spec):
    """通过系统 Shell 交互式拉起桌面客户端，完全脱离 agy_bridge 子进程组与 CREATE_NO_WINDOW 限制。"""
    kind = spec.get("kind", "exe")
    target = spec.get("target", "")
    if not target:
        raise RuntimeError("客户端启动路径为空")
    if os.name == "nt":
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int]
        shell32.ShellExecuteW.restype = ctypes.c_ssize_t
        if kind == "shell_aumid":
            ret = int(shell32.ShellExecuteW(None, "open", target, None, None, 1))
            if ret <= 32:
                ret = int(shell32.ShellExecuteW(None, "open", "explorer.exe", target, HOME, 1))
        else:
            work_dir = os.path.dirname(target) or HOME
            ret = int(shell32.ShellExecuteW(None, "open", target, None, work_dir, 1))
        if ret <= 32:
            raise RuntimeError(f"桌面客户端拉起失败 (ShellExecute={ret})")
        return True
    if kind == "mac_app" or sys.platform == "darwin":
        subprocess.Popen(["open", "-a", target], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    subprocess.Popen([target], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def _invalidate_agent_caches(agent):
    if agent == "agy":
        with _agy_health_lock:
            _agy_health_cache.update(ts=0.0, val=None)
        _invalidate_collect_cache()
    elif agent == "codex":
        _COLLECT_CACHE["ts"] = 0
    elif agent == "workbuddy":
        try:
            import wb_api
            wb_api.reset_status_cache()
        except Exception:
            pass


def launch_agent_client(agent, wait_s=8.0):
    """拉起未运行的本地桌面 Agent 客户端并等待进程/通信通道就绪（幂等 + 短冷却防重）。"""
    ag = str(agent or "").strip().lower()
    if ag not in _CLIENT_LABELS:
        raise ValueError(f"不支持的客户端类型: {agent or '(空)'}")
    label = _CLIENT_LABELS[ag]

    def _probe_ready():
        running = is_agent_client_running(ag)
        if ag == "workbuddy":
            try:
                import wb_api
                st = wb_api.status(force=True)
                state_str = str(st.get("state") or ("ready" if st.get("running") else "not_running"))
                return bool(running or st.get("running")), state_str == "ready", state_str, bool(st.get("authenticated"))
            except Exception:
                return running, False, ("starting" if running else "not_running"), False
        if ag == "agy":
            ok = bool(agy_health(force=True).get("ok"))
            return running, bool(running and ok), ("ready" if running else "not_running"), True
        ok = bool(resolve_codex_exe()) and os.path.exists(CODEX_STATE)
        return running, bool(running and ok), ("ready" if running else "not_running"), True

    if is_agent_client_running(ag):
        running, ready, state_str, auth = _probe_ready()
        _invalidate_agent_caches(ag)
        return {
            "ok": True,
            "agent": ag,
            "alreadyRunning": True,
            "launched": False,
            "clientRunning": running,
            "ready": ready,
            "state": state_str,
            "authenticated": auth,
        }

    spec = resolve_client_launch_target(ag, force=True)
    if not spec:
        raise BridgeError(
            "CLIENT_NOT_INSTALLED",
            "client",
            f"未找到可启动的 {label} 客户端",
            "请确认目标电脑已安装桌面客户端。",
            recoverable=False,
        )

    should_spawn = True
    now_m = time.monotonic()
    with _client_launch_lock:
        last_m = _client_launch_ts.get(ag, 0.0)
        if (now_m - last_m) < 3.5:
            should_spawn = False
        else:
            _client_launch_ts[ag] = now_m

    if should_spawn:
        _shell_launch_target(spec)

    deadline = time.monotonic() + max(0.0, min(float(wait_s if wait_s is not None else 8.0), 15.0))
    running, ready, state_str, auth = False, False, "starting", ag != "workbuddy"
    while True:
        running = is_agent_client_running(ag)
        if running:
            if ag == "workbuddy":
                try:
                    import wb_api
                    wb_api.reset_status_cache()
                    wb_st = wb_api.status(force=True)
                    state_str = str(wb_st.get("state") or "starting")
                    auth = bool(wb_st.get("authenticated"))
                    ready = (state_str == "ready")
                    if state_str in ("ready", "needs_login"):
                        break
                except Exception:
                    pass
            else:
                ready = bool(agy_health(force=True).get("ok")) if ag == "agy" else (bool(resolve_codex_exe()) and os.path.exists(CODEX_STATE))
                state_str = "ready"
                break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.4)

    running, ready, state_str, auth = _probe_ready()
    _invalidate_agent_caches(ag)
    try:
        audit("client_launched", agent=ag, already=False, running=running, ready=ready, state=state_str)
    except Exception:
        pass
    _emit_bus_event(
        "client.launched",
        subject=f"client:{ag}",
        agent=ag,
        clientRunning=running,
        ready=ready,
        state=state_str,
    )
    return {
        "ok": True,
        "agent": ag,
        "launched": True,
        "alreadyRunning": False,
        "clientRunning": running,
        "ready": ready,
        "state": state_str,
        "authenticated": auth,
    }


def _ls_pids():
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq language_server.exe", "/FO", "CSV", "/NH"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout
    return [int(m.group(1)) for m in re.finditer(r'"language_server\.exe","(\d+)"', out)]


def find_ls():
    pids = _ls_pids()
    pid_set = {str(p) for p in pids}
    tokens, ports = [], []
    for pid in pids:
        cmd = _cmdline(pid) or ""
        t = re.search(r"--csrf_token[=\s]+([\w-]+)", cmd)
        if t and t.group(1) not in tokens:
            tokens.append(t.group(1))
        hb = re.search(r"--host_bridge_url=http://127\.0\.0\.1:(\d+)", cmd)
        if hb and hb.group(1) not in ports:
            ports.append(hb.group(1))
    # language_server 自身监听的本地端口（agentapi gRPC 端口随机，每次重启都会变）
    if pid_set:
        try:
            ns = subprocess.run(
                ["netstat", "-ano", "-p", "TCP"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
            ).stdout
            for line in ns.splitlines():
                parts = line.split()
                if len(parts) >= 5 and parts[3].upper() == "LISTENING" and parts[4] in pid_set:
                    m = re.search(r":(\d+)$", parts[1])
                    if m and m.group(1) not in ports:
                        ports.append(m.group(1))
        except Exception:
            pass
    return (tokens[0] if tokens else None), (["5000"] + [p for p in ports if p != "5000"])


_conn_cache = {"addr": None, "token": None, "ts": 0}


def _probe_ls(ls_exe, addr, token):
    env = os.environ.copy()
    env["ANTIGRAVITY_LS_ADDRESS"] = addr
    env["ANTIGRAVITY_CSRF_TOKEN"] = token
    try:
        r = subprocess.run(
            [ls_exe, "agentapi", "get-conversation-metadata", "probe"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=4,
        )
        j = json.loads(r.stdout)
        err = j.get("error", "")
        return not err or not any(
            k in err for k in ("Unavailable", "dial", "refused", "Unauthenticated", "PermissionDenied")
        )
    except Exception:
        return False


def resolve_conn(force=False):
    import time
    now = time.time()
    if not force and _conn_cache["addr"] and now - _conn_cache["ts"] < 20:
        return _conn_cache["addr"], _conn_cache["token"]
    ls_exe = resolve_ls_exe()
    env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
    env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
    if env_addr and env_token and _probe_ls(ls_exe, env_addr, env_token):
        _conn_cache.update(addr=env_addr, token=env_token, ts=now)
        return env_addr, env_token
    token, ports = find_ls()
    if not token:
        if _ls_pids():
            raise RuntimeError(
                "检测到 Antigravity (language_server.exe) 已运行，但新版客户端不再通过命令行暴露 --csrf_token，"
                "无法自动提取鉴权令牌。请在包含 ANTIGRAVITY_LS_ADDRESS 和 ANTIGRAVITY_CSRF_TOKEN 的环境中启动桥接，"
                "或改用官方 Antigravity CLI / SDK。"
            )
        raise RuntimeError("未发现 language_server.exe，Antigravity 是否在运行？")
    addr = None
    for port in ports:
        cand = f"http://127.0.0.1:{port}"
        if _probe_ls(ls_exe, cand, token):
            addr = cand
            break
    if not addr:
        raise RuntimeError(f"agentapi 探测失败，候选：{ports}")
    _conn_cache.update(addr=addr, token=token, ts=now)
    return addr, token


def agentapi(args, addr, token, timeout=20, extra_env=None):
    env = os.environ.copy()
    env["ANTIGRAVITY_LS_ADDRESS"] = addr
    env["ANTIGRAVITY_CSRF_TOKEN"] = token
    if extra_env:
        env.update(extra_env)
    r = subprocess.run([resolve_ls_exe(), "agentapi"] + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env, timeout=timeout)
    try:
        return json.loads(r.stdout)
    except Exception:
        return {"raw": r.stdout or r.stderr}


# ---------- 官方 Antigravity CLI (agy acp) 与双目录数据定位 ----------
def _agy_summary_dbs():
    return [
        os.path.join(base, "conversation_summaries.db")
        for base in (AGY, AGY_CLI_HOME)
        if os.path.exists(os.path.join(base, "conversation_summaries.db"))
    ]


def _agy_dir_mtime(base, cid):
    best = 0.0
    for p in (
        os.path.join(base, "conversations", f"{cid}.db"),
        os.path.join(base, "conversations", f"{cid}.pb"),
        os.path.join(base, "brain", cid, ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(base, "brain", cid),
    ):
        try:
            if os.path.exists(p):
                best = max(best, os.path.getmtime(p))
        except OSError:
            pass
    return best


def _agy_app_data_dir(cid):
    """判定会话所属的 app-data-dir（antigravity 桌面端 vs antigravity-cli）。"""
    prefs = _agy_prefs_get(cid)
    if prefs.get("app_data_dir") in ("antigravity", "antigravity-cli"):
        return prefs["app_data_dir"]
    in_app = (
        os.path.exists(os.path.join(AGY, "conversations", f"{cid}.db"))
        or os.path.exists(os.path.join(AGY, "conversations", f"{cid}.pb"))
        or os.path.exists(os.path.join(AGY, "brain", cid))
    )
    in_cli = (
        os.path.exists(os.path.join(AGY_CLI_HOME, "conversations", f"{cid}.db"))
        or os.path.exists(os.path.join(AGY_CLI_HOME, "conversations", f"{cid}.pb"))
        or os.path.exists(os.path.join(AGY_CLI_HOME, "brain", cid))
    )
    if in_app and in_cli:
        return "antigravity" if _agy_dir_mtime(AGY, cid) >= _agy_dir_mtime(AGY_CLI_HOME, cid) else "antigravity-cli"
    if in_app:
        return "antigravity"
    if in_cli:
        return "antigravity-cli"
    return "antigravity"


_AGY_TP_LOCK = threading.Lock()
_AGY_TP_CACHE = {}  # cid -> (monotonic_ts, path)


def _agy_transcript_path(cid):
    """在 ~/.gemini/antigravity 与 ~/.gemini/antigravity-cli 中定位最新 transcript.jsonl（非运行会话带 15s 缓存）。"""
    if cid not in _agy_active_turns:
        now = time.monotonic()
        with _AGY_TP_LOCK:
            hit = _AGY_TP_CACHE.get(cid)
            if hit and (now - hit[0]) < 15.0:
                return hit[1]
    cands = []
    for base in (AGY, AGY_CLI_HOME):
        p = os.path.join(base, "brain", cid, ".system_generated", "logs", "transcript.jsonl")
        try:
            st = os.stat(p)
            cands.append((st.st_mtime, p))
        except OSError:
            pass
    best = sorted(cands, reverse=True)[0][1] if cands else os.path.join(AGY, "brain", cid, ".system_generated", "logs", "transcript.jsonl")
    with _AGY_TP_LOCK:
        if len(_AGY_TP_CACHE) >= 2048:
            _AGY_TP_CACHE.pop(next(iter(_AGY_TP_CACHE)), None)
        _AGY_TP_CACHE[cid] = (time.monotonic(), best)
    return best


def _agy_decode_ws_uri(raw_ws):
    """解析 conversation_summaries.workspace_uris，提取本地工作区目录。"""
    if not raw_ws:
        return ""
    uris = []
    try:
        parsed = json.loads(raw_ws)
        if isinstance(parsed, list):
            uris = [str(x) for x in parsed if x]
    except Exception:
        pass
    if not uris:
        m = re.search(r"file:///?[^\"\]\s]+", str(raw_ws))
        if m:
            uris = [m.group(0)]
    for u in uris:
        if u.startswith("file://"):
            p = unquote(u[len("file://"):])
            p = re.sub(r"^/+([A-Za-z]:)", r"\1", p)
            if os.name == "nt":
                p = p.replace("/", "\\")
            p = os.path.normpath(p)
            if p:
                return p
    return ""


def _normalize_input_cwd(cwd):
    """标准化用户输入或 project URI 传入的工作区路径并校验目录存在。"""
    raw = str(cwd or "").strip()
    if not raw:
        return HOME
    decoded = _agy_decode_ws_uri(raw)
    if decoded:
        raw = decoded
    target = os.path.normpath(raw)
    if not os.path.isdir(target):
        raise ValueError(f"指定的工作区目录不存在: {target}")
    return target


def _agy_session_cwd(cid, *, fallback_home=True):
    """从 summary DB 查找会话的工作区目录，不存在或不可用时回退会话偏好或 HOME。"""
    best_ts, best_ws = "", ""
    for db_path in _agy_summary_dbs():
        try:
            c = _sqlite_ro(db_path)
            try:
                row = c.execute(
                    "select workspace_uris, last_modified_time from conversation_summaries where conversation_id=?",
                    (cid,),
                ).fetchone()
            finally:
                c.close()
            if row and row[0]:
                ts = row[1] or ""
                if not best_ws or ts >= best_ts:
                    best_ts, best_ws = ts, row[0]
        except Exception:
            continue
    path = _agy_decode_ws_uri(best_ws)
    if path and os.path.isdir(path):
        return path
    pref_cwd = str(_agy_prefs_get(cid).get("cwd") or "").strip()
    if pref_cwd and os.path.isdir(pref_cwd):
        return pref_cwd
    return HOME if fallback_home else ""


_agy_turns_lock = threading.Lock()
_agy_active_turns = {}  # cid -> active ACP turn state
_agy_cid_locks = {}     # cid -> Lock (serializes handshake/spawn per cid)
_agy_health_lock = threading.Lock()
_agy_health_cache = {"ts": 0.0, "val": None}

AGY_PREFS_PATH = os.path.join(HERE, "data", "agy_session_prefs.json")
_agy_prefs_lock = threading.RLock()
CODEX_PREFS_PATH = os.path.join(HERE, "data", "codex_session_prefs.json")
_codex_prefs_lock = threading.RLock()
BRIDGE_DRAFTS_PATH = os.path.join(HERE, "data", "bridge_drafts.json")
_drafts_lock = threading.RLock()
_draft_redirects = {}  # draft_id -> (real_id, ts)
_agy_models_lock = threading.Lock()
_agy_models_cache = {"ts": 0.0, "val": None}

MAX_TURN_STEPS_KEEP = 500
ACTIVE_EXEC_WINDOW_S = 300

_agy_stream_lock = threading.Lock()
_agy_stream_subs = {}   # cid -> set[queue.Queue]
_agy_live_state = {}    # cid -> {"text": str, "steps": list, "ts": int}

# ---------- 优雅排空重启与异常中断状态持久化 ----------
RESTART_EXIT_CODE = 42
ACTIVE_TURNS_PATH = os.path.join(HERE, "data", "active_turns.json")
INTERRUPTED_TURNS_PATH = os.path.join(HERE, "data", "interrupted_turns.json")
_turn_persist_lock = threading.RLock()
_interrupted_cache = None  # key -> {"agent", "id", "started_ms", "interrupted_ms", "reason"}

_bridge_server_ref = {"srv": None, "host": "localhost", "port": 8765, "started_ms": 0}
_restart_lock = threading.Lock()
_restart_state = {
    "pending": False,
    "restarting": False,
    "requested_ms": 0,
    "reason": "",
    "force": False,
    "grace_s": 2.0,
    "waiting_turns": [],
}


def _interrupted_map():
    global _interrupted_cache
    with _turn_persist_lock:
        if _interrupted_cache is None:
            raw = _jload(INTERRUPTED_TURNS_PATH, {})
            _interrupted_cache = raw if isinstance(raw, dict) else {}
        return _interrupted_cache


def _save_interrupted_map(mp):
    os.makedirs(os.path.dirname(INTERRUPTED_TURNS_PATH), exist_ok=True)
    _jsave(INTERRUPTED_TURNS_PATH, mp)


def _turn_mark_active(agent, sid):
    if not sid:
        return
    if agent == "agy":
        _invalidate_collect_cache()
    key = f"{agent}:{sid}"
    now_ms = int(time.time() * 1000)
    with _turn_persist_lock:
        act = _jload(ACTIVE_TURNS_PATH, {})
        if not isinstance(act, dict):
            act = {}
        act[key] = {"agent": agent, "id": sid, "pid": os.getpid(), "started_ms": now_ms}
        os.makedirs(os.path.dirname(ACTIVE_TURNS_PATH), exist_ok=True)
        _jsave(ACTIVE_TURNS_PATH, act)
        mp = _interrupted_map()
        if key in mp:
            mp.pop(key, None)
            _save_interrupted_map(mp)


def _turn_mark_done(agent, sid):
    if not sid:
        return
    if agent == "agy":
        _invalidate_collect_cache()
    key = f"{agent}:{sid}"
    with _turn_persist_lock:
        act = _jload(ACTIVE_TURNS_PATH, {})
        if isinstance(act, dict) and key in act:
            ent = act.get(key) or {}
            if not ent.get("pid") or ent.get("pid") == os.getpid():
                act.pop(key, None)
                os.makedirs(os.path.dirname(ACTIVE_TURNS_PATH), exist_ok=True)
                _jsave(ACTIVE_TURNS_PATH, act)


def _turn_clear_interrupted(agent, sid):
    if not sid:
        return
    key = f"{agent}:{sid}"
    with _turn_persist_lock:
        mp = _interrupted_map()
        if key in mp:
            mp.pop(key, None)
            _save_interrupted_map(mp)


def _turn_interrupted_info(agent, sid, last_progress_ms=0, *, read_only=False):
    if not sid:
        return None
    key = f"{agent}:{sid}"
    with _turn_persist_lock:
        mp = _interrupted_map()
        ent = mp.get(key)
        if not isinstance(ent, dict):
            return None
        inter_ms = int(ent.get("interrupted_ms") or 0)
        if last_progress_ms and inter_ms and int(last_progress_ms) > inter_ms + 5000:
            if not read_only:
                mp.pop(key, None)
                _save_interrupted_map(mp)
            return None
        return dict(ent)


def _turn_mark_interrupted(agent, sid, reason, wal_rec=None, started_ms=0, user_stopped=False):
    if not sid:
        return None
    now_ms = int(time.time() * 1000)
    key = f"{agent}:{sid}"
    if wal_rec is None:
        try:
            wal_rec = _wal.read(agent, sid)
        except Exception:
            wal_rec = None
    entry = {
        "agent": str(agent),
        "id": str(sid),
        "started_ms": int(started_ms or (wal_rec or {}).get("started_ms") or 0),
        "interrupted_ms": now_ms,
        "reason": str(reason or "因异常中断，未输出完整回复"),
        "userStopped": bool(user_stopped),
    }
    if isinstance(wal_rec, dict):
        if wal_rec.get("text"):
            entry["partialText"] = str(wal_rec["text"])[-60000:]
        if wal_rec.get("steps"):
            entry["partialSteps"] = list(wal_rec["steps"])[-MAX_TURN_STEPS_KEEP:]
            entry["partialStepCount"] = len(wal_rec["steps"])
        if wal_rec.get("planSteps"):
            entry["partialPlanSteps"] = list(wal_rec["planSteps"])[-MAX_TURN_STEPS_KEEP:]
        if wal_rec.get("planReview"):
            entry["partialPlanReview"] = wal_rec["planReview"]
    with _turn_persist_lock:
        mp = _interrupted_map()
        mp[key] = entry
        _save_interrupted_map(mp)
    try:
        _wal.clear(agent, sid)
    except Exception:
        pass
    try:
        _ix_mgr().expire_session(agent, sid)
    except Exception:
        pass
    q_paused = False
    q_cnt = 0
    try:
        q_items = _turn_q().list_items(agent, sid)
        q_cnt = len(q_items)
        if q_items and not _turn_q().is_paused(agent, sid):
            _turn_q().set_paused(agent, sid, True)
            _emit_queue_state(agent, sid, "queue_updated")
        q_paused = bool(_turn_q().is_paused(agent, sid)) if q_cnt else False
    except Exception:
        pass
    _diag().log(
        "INFO" if user_stopped else "WARN",
        "turn",
        "turn.interrupted",
        agent=agent,
        sid=sid,
        user_stopped=bool(user_stopped),
        reason=entry["reason"],
        queued_count=q_cnt,
        queue_paused=q_paused,
        has_partial=bool(entry.get("partialText") or entry.get("partialSteps")),
    )
    _emit_bus_event(
        "session.turn.interrupted",
        subject=f"{agent}:{sid}",
        agent=agent,
        sessionId=sid,
        title=sid[:8],
        reason=entry["reason"],
        hasPartial=bool(entry.get("partialText") or entry.get("partialSteps")),
    )
    return entry


def _turn_recover_interrupted_on_startup():
    """启动时检查上次进程未正常结束的活跃会话与残留 WAL，合并半截内容并标记为异常中断。"""
    now_ms = int(time.time() * 1000)
    recovered = []
    seen_keys = set()
    with _turn_persist_lock:
        act = _jload(ACTIVE_TURNS_PATH, {})
        if not isinstance(act, dict):
            act = {}
        mp = _interrupted_map()
        cutoff = now_ms - 7 * 86400 * 1000
        stale_keys = [k for k, v in mp.items() if int((v or {}).get("interrupted_ms") or 0) < cutoff]
        for k in stale_keys:
            mp.pop(k, None)
        changed_mp = bool(stale_keys)
        remaining = {}
        for k, v in act.items():
            if not isinstance(v, dict):
                continue
            if int(v.get("pid") or 0) == os.getpid():
                remaining[k] = v
                continue
            agent = str(v.get("agent") or "agy")
            sid = str(v.get("id") or "")
            if not sid:
                continue
            seen_keys.add(f"{agent}:{sid}")
            wal_rec = _wal.read(agent, sid)
            entry = {
                "agent": agent,
                "id": sid,
                "started_ms": int(v.get("started_ms") or (wal_rec or {}).get("started_ms") or 0),
                "interrupted_ms": now_ms,
                "reason": "因服务重启中断，未输出完整回复",
            }
            if isinstance(wal_rec, dict):
                if wal_rec.get("text"):
                    entry["partialText"] = str(wal_rec["text"])[-60000:]
                if wal_rec.get("steps"):
                    entry["partialSteps"] = list(wal_rec["steps"])[-MAX_TURN_STEPS_KEEP:]
                    entry["partialStepCount"] = len(wal_rec["steps"])
                if wal_rec.get("planSteps"):
                    entry["partialPlanSteps"] = list(wal_rec["planSteps"])[-MAX_TURN_STEPS_KEEP:]
                if wal_rec.get("planReview"):
                    entry["partialPlanReview"] = wal_rec["planReview"]
            _wal.clear(agent, sid)
            mp[f"{agent}:{sid}"] = entry
            recovered.append(entry)
            changed_mp = True
        for wal_rec in _wal.scan_orphans(os.getpid()):
            agent = str(wal_rec.get("agent") or "agy")
            sid = str(wal_rec.get("id") or "")
            key = f"{agent}:{sid}"
            if not sid or key in seen_keys:
                _wal.clear(agent, sid)
                continue
            entry = {
                "agent": agent,
                "id": sid,
                "started_ms": int(wal_rec.get("started_ms") or 0),
                "interrupted_ms": now_ms,
                "reason": "因服务异常中止，已保留已输出片段",
            }
            if wal_rec.get("text"):
                entry["partialText"] = str(wal_rec["text"])[-60000:]
            if wal_rec.get("steps"):
                entry["partialSteps"] = list(wal_rec["steps"])[-MAX_TURN_STEPS_KEEP:]
                entry["partialStepCount"] = len(wal_rec["steps"])
            if wal_rec.get("planSteps"):
                entry["partialPlanSteps"] = list(wal_rec["planSteps"])[-MAX_TURN_STEPS_KEEP:]
            if wal_rec.get("planReview"):
                entry["partialPlanReview"] = wal_rec["planReview"]
            _wal.clear(agent, sid)
            mp[key] = entry
            recovered.append(entry)
            changed_mp = True
        if act != remaining:
            os.makedirs(os.path.dirname(ACTIVE_TURNS_PATH), exist_ok=True)
            _jsave(ACTIVE_TURNS_PATH, remaining)
        if changed_mp:
            _save_interrupted_map(mp)
    if recovered:
        try:
            audit("bridge_recovered_interrupted", count=len(recovered), ids=[r["id"] for r in recovered])
        except Exception:
            pass
        _diag().warn("lifecycle", "bridge.recovered_interrupted", count=len(recovered), ids=[f"{r['agent']}:{r['id'][:12]}" for r in recovered])
        for r in recovered:
            try:
                if _turn_q().list_items(r["agent"], r["id"]) and not _turn_q().is_paused(r["agent"], r["id"]):
                    _turn_q().set_paused(r["agent"], r["id"], True)
            except Exception:
                pass
            _emit_bus_event(
                "session.turn.interrupted",
                subject=f"{r['agent']}:{r['id']}",
                agent=r["agent"],
                sessionId=r["id"],
                title=r["id"][:8],
                reason=r["reason"],
                hasPartial=bool(r.get("partialText") or r.get("partialSteps")),
            )
    try:
        with _turn_persist_lock:
            persisted_int = list(_interrupted_map().values())
        for ent in persisted_int:
            if isinstance(ent, dict) and ent.get("id"):
                ag = str(ent.get("agent") or "agy")
                esid = str(ent.get("id") or "")
                if _turn_q().list_items(ag, esid) and not _turn_q().is_paused(ag, esid):
                    _turn_q().set_paused(ag, esid, True)
    except Exception:
        pass
    return recovered


def _reap_stale_turns_loop():
    """定时检查托管的子进程是否已退出或取消/引导超时但状态未回收，防止僵尸会话卡死重启排空与后续发送。"""
    next_upload_cleanup = 0
    while True:
        time.sleep(5)
        now = time.time()
        now_mono = time.monotonic()
        if now_mono >= next_upload_cleanup:
            next_upload_cleanup = now_mono + 1800
            try:
                import attachments
                attachments.prune_uploads()
            except OSError as exc:
                diag_log("WARN", "upload", "upload.cleanup_error", err=type(exc).__name__)
        reaped = []
        try:
            with _agy_turns_lock:
                for cid, state in list(_agy_active_turns.items()):
                    proc = state.get("proc")
                    respawning = bool(state.get("respawning") and (now_mono - float(state.get("respawn_ts") or now_mono)) < 45.0)
                    cancel_hung = bool(state.get("cancel_sent") and state.get("cancel_ts") is not None and (now_mono - float(state.get("cancel_ts") or 0)) >= 15.0)
                    if cancel_hung and proc and proc.poll() is None:
                        _agy_acp_close_proc(proc, state.get("stdin_lock"))
                    proc_dead = bool((not respawning) and proc and proc.poll() is not None)
                    if cancel_hung or proc_dead:
                        ex = state.setdefault("_exited_at", now)
                        if cancel_hung or (now - ex >= 4.0):
                            _agy_active_turns.pop(cid, None)
                            reaped.append(("agy", cid, state))
            with _codex_turns_lock:
                for tid, state in list(_codex_active_turns.items()):
                    proc = state.get("proc")
                    cancel_hung = bool(state.get("cancel_sent") and state.get("cancel_ts") is not None and (now_mono - float(state.get("cancel_ts") or 0)) >= 15.0)
                    if cancel_hung and proc and proc.poll() is None:
                        _codex_close_proc(proc, state.get("stdin_lock"))
                    if cancel_hung or (proc and proc.poll() is not None):
                        ex = state.setdefault("_exited_at", now)
                        if cancel_hung or (now - ex >= 4.0):
                            _codex_active_turns.pop(tid, None)
                            reaped.append(("codex", tid, state))
            for agent, sid, state in reaped:
                for pending in state.pop("pending_steers", {}).values():
                    _turn_q().settle(agent, sid, pending, "unknown")
                    pending["event"].set()
                _turn_mark_done(agent, sid)
                _ix_mgr().expire_session(agent, sid)
                wal_rec = _wal.read(agent, sid)
                if wal_rec and not state.get("cancel_sent"):
                    _turn_mark_interrupted(agent, sid, "后台执行进程意外退出，已保存现场状态", wal_rec=wal_rec)
                else:
                    _wal.clear(agent, sid)
                try:
                    audit("stale_turn_reaped", agent=agent, id=sid)
                except Exception:
                    pass
                _diag().warn(
                    "turn",
                    "turn.reaped",
                    agent=agent,
                    sid=sid,
                    cancel_sent=bool(state.get("cancel_sent")),
                )
        except Exception:
            pass


def session_recover(agent, sid, action, prompt=""):
    """处理中断/暂停会话的自愈操作：continue（接着完成）、resume_queue（继续排队）、retry（重发上次指令）、dismiss（清除提示）。"""
    agent = str(agent or "agy").strip().lower()
    sid = _draft_resolve_id(str(sid or "").strip())
    if not sid:
        raise ValueError("缺少会话 ID")
    act = str(action or "continue").strip().lower()
    if act not in ("continue", "retry", "dismiss", "resume_queue"):
        raise ValueError("不支持的恢复操作")
    info = _turn_interrupted_info(agent, sid) or {}
    if act == "dismiss":
        _turn_clear_interrupted(agent, sid)
        _wal.clear(agent, sid)
        _diag().info("turn", "turn.recover", agent=agent, sid=sid, action="dismiss", ok=True)
        return {
            "ok": True,
            "id": sid,
            "agent": agent,
            "action": "dismiss",
            "live": "running" if _is_agent_busy(agent, sid) else "idle",
            **_queue_state_dict(agent, sid),
        }

    if act == "resume_queue":
        native_resume = _codex_resume_native_only(agent, sid)
        if native_resume is not None:
            return {"ok": True, "id": sid, "agent": agent, "action": act, **native_resume}
        _turn_clear_interrupted(agent, sid)
        _turn_q().set_paused(agent, sid, False)
        if _is_agent_busy(agent, sid):
            _emit_queue_state(agent, sid, "queue_updated")
            if not ((agent == "agy" and _agy_is_running(sid)) or (agent == "codex" and _codex_is_running(sid))):
                _ensure_external_queue_watcher(agent, sid)
            _diag().info("turn", "turn.recover", agent=agent, sid=sid, action="resume_queue", ok=True, already_running=True, dispatched=False)
            return {
                "ok": True,
                "id": sid,
                "agent": agent,
                "action": "resume_queue",
                "dispatched": False,
                "alreadyRunning": True,
                **_queue_state_dict(agent, sid),
            }
        nxt, _ = _turn_q().claim(agent, sid)
        if not nxt:
            _emit_queue_state(agent, sid, "queue_updated")
            _diag().info("turn", "turn.recover", agent=agent, sid=sid, action="resume_queue", ok=True, dispatched=False, empty=True)
            return {
                "ok": True,
                "id": sid,
                "agent": agent,
                "action": "resume_queue",
                "dispatched": False,
                "alreadyRunning": bool(_is_agent_busy(agent, sid)),
                "empty": True,
                **_queue_state_dict(agent, sid),
            }
        pub_nxt = _turn_q().to_public(nxt)
        _emit_queue_state(agent, sid, "queue_updated")
        try:
            res = _dispatch_queued_item(agent, sid, nxt, steer=False)
        except Exception as rec_err:
            _turn_q().set_paused(agent, sid, True)
            _emit_queue_state(agent, sid, "queue_updated")
            _diag().warn("turn", "turn.recover", agent=agent, sid=sid, action="resume_queue", ok=False, err=str(rec_err))
            raise
        dispatched = _notify_queue_dispatch(agent, sid, pub_nxt, res)
        _diag().info("turn", "turn.recover", agent=agent, sid=sid, action="resume_queue", ok=True, dispatched=dispatched, item_id=pub_nxt.get("id"))
        return {
            "ok": True,
            "id": res.get("id", sid),
            "agent": agent,
            "action": "resume_queue",
            "dispatched": dispatched,
            "item": pub_nxt,
            "dispatchedItem": pub_nxt,
            "result": res,
            **_queue_state_dict(agent, sid),
        }

    send_text = str(prompt or "").strip()
    retry_atts = []
    if not send_text and _is_agent_busy(agent, sid):
        _turn_clear_interrupted(agent, sid)
        _diag().info("turn", "turn.recover", agent=agent, sid=sid, action=act, ok=True, already_running=True)
        return {
            "ok": True,
            "id": sid,
            "agent": agent,
            "action": act,
            "alreadyRunning": True,
            **_queue_state_dict(agent, sid),
        }
    if act == "continue" and not send_text:
        p_steps = info.get("partialPlanSteps") or []
        plan_hint = ""
        if isinstance(p_steps, list) and p_steps:
            done_n = sum(1 for x in p_steps if isinstance(x, dict) and x.get("status") == "completed")
            active_step = next((str(x.get("step") or "") for x in p_steps if isinstance(x, dict) and x.get("status") == "in_progress"), "")
            plan_hint = f"（原计划已完成 {done_n}/{len(p_steps)} 步" + (f"，当前步骤：「{active_step}」" if active_step else "") + "）"
        partial = str(info.get("partialText") or "").strip()
        if info.get("userStopped"):
            tail_part = f"，上次输出停在：「{partial[-180:].replace(chr(10), ' ')}」" if partial else ""
            send_text = f"上一轮执行已手动暂停{plan_hint}{tail_part}。请检查当前上下文与工作区现状，不要重复已完成的操作，直接从断点继续完成剩余任务。"
        elif partial:
            tail = partial[-180:].replace("\n", " ")
            send_text = f"上一轮回复因服务重启/连接中断停在：「{tail}」{plan_hint}。请检查上下文与工作区现状，不要重复已完成步骤，从断点继续完成剩余工作。"
        else:
            send_text = f"上一轮执行因连接或服务中断未完成{plan_hint}，请检查上下文与当前状态，不要重复已完成步骤并继续完成。"
    elif act == "retry" and not send_text:
        msgs = []
        if agent == "agy":
            msgs = read_transcript(sid, 20)
        elif agent == "codex":
            msgs = (codex_transcript(sid, 20) or {}).get("messages") or []
        else:
            import wb_api
            msgs = (wb_api.transcript(sid, 20) or {}).get("messages") or []
        last_u_msg = next(
            (m for m in reversed(msgs) if isinstance(m, dict) and m.get("role") == "user" and ((m.get("text") or "").strip() or m.get("attachments"))),
            None,
        )
        if not last_u_msg:
            raise ValueError("未找到上一条可重发的用户消息")
        send_text = str(last_u_msg.get("text") or "").strip()
        retry_atts = [a.get("id") for a in (last_u_msg.get("attachments") or []) if isinstance(a, dict) and a.get("id")]

    if agent == "agy":
        res = agy_send(sid, send_text, attachments=retry_atts or None, recovery=True)
    elif agent == "codex":
        res = codex_send(sid, send_text, attachments=retry_atts or None)
    elif agent == "workbuddy":
        import wb_api
        with wb_api.send_guard(sid):
            wb_api.require_idle(sid)
            res = wb_api.send(sid, send_text, mid="rec_" + uuid.uuid4().hex[:10], attachments=retry_atts or None)
    else:
        raise ValueError("未知 Agent 类型")
    ok = bool(res.get("ok", True))
    if ok:
        _turn_clear_interrupted(agent, sid)
    _diag().log(
        "INFO" if ok else "WARN",
        "turn",
        "turn.recover",
        agent=agent,
        sid=sid,
        action=act,
        ok=ok,
        err=res.get("error", ""),
    )
    return {
        "ok": ok,
        "id": res.get("id", sid),
        "agent": agent,
        "action": act,
        "error": res.get("error", ""),
        "result": res,
        **_queue_state_dict(agent, sid),
    }


def _active_bridge_turns():
    """返回当前由本桥接进程托管的所有活跃 AGY / Codex 会话。"""
    turns = []
    with _agy_turns_lock:
        for cid in list(_agy_active_turns.keys()):
            turns.append({"agent": "agy", "id": cid})
    with _codex_turns_lock:
        for tid in list(_codex_active_turns.keys()):
            turns.append({"agent": "codex", "id": tid})
    return turns + _phd.turns()


def _active_all_tasks(include_workbuddy=True):
    """返回所有活跃任务（AGY + Codex + 可选 WorkBuddy 正在生成的会话），用于自动更新安全避让。"""
    turns = _active_bridge_turns()
    if include_workbuddy:
        try:
            import wb_api
            st = wb_api.status()
            if isinstance(st, dict) and st.get("state") == "ready":
                res = wb_api.sessions()
                for s in (res.get("sessions") or []):
                    live = str(s.get("live") or "").lower()
                    if live in ("streaming", "pending", "running"):
                        turns.append({"agent": "workbuddy", "id": str(s.get("id") or "")})
        except Exception:
            pass
    return turns


def _is_local_client(addr):
    return str(addr or "").strip() in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")


def _bridge_admin_status():
    turns = _active_bridge_turns()
    with _restart_lock:
        rs = dict(_restart_state)
    rs["waiting_turns"] = turns
    upd = _updater()
    dl = _diag()
    net_snap = _get_net_monitor().snapshot()
    return {
        "ok": True,
        "pid": os.getpid(),
        "here": HERE,
        "version": upd.running_version,
        "host": _bridge_server_ref.get("host", "localhost"),
        "port": _bridge_server_ref.get("port", 8765),
        "started_ms": _bridge_server_ref.get("started_ms", 0),
        "supervised": os.environ.get("AGY_BRIDGE_SUPERVISED") == "1",
        "active_turns": turns,
        "active_count": len(turns),
        "restart": rs,
        "update": upd.get_brief_status(),
        "network": net_snap,
        "logs": {
            "dir": dl.log_dir,
            "retentionDays": dl.retention_days,
            "fileCount": len(dl.list_files()),
        },
    }


def _drain_and_restart_worker():
    """后台等待所有活跃会话排空后优雅重启桥接服务，绝不误杀进行中的会话。"""
    idle_since = None
    while True:
        with _restart_lock:
            if not _restart_state["pending"]:
                return
            force = bool(_restart_state["force"])
            grace_s = max(0.2, float(_restart_state.get("grace_s", 2.0)))
            req_ms = int(_restart_state["requested_ms"] or 0)
            reason = str(_restart_state.get("reason") or "api")

        turns = _active_bridge_turns()
        with _restart_lock:
            _restart_state["waiting_turns"] = turns
        elapsed_s = max(0.0, (time.time() * 1000 - req_ms) / 1000.0)

        ready = False
        if force:
            ready = elapsed_s >= min(0.5, grace_s)
        elif not turns:
            if idle_since is None:
                idle_since = time.time()
            if time.time() - idle_since >= grace_s:
                ready = True
        else:
            idle_since = None

        if not ready:
            time.sleep(0.35)
            continue

        if not force:
            turns = _active_bridge_turns()
            if turns:
                with _restart_lock:
                    _restart_state["waiting_turns"] = turns
                idle_since = None
                time.sleep(0.35)
                continue

        with _restart_lock:
            if _restart_state["restarting"]:
                return
            _restart_state["restarting"] = True

        try:
            audit("bridge_restarting", reason=reason, force=force, active_count=len(turns),
                  supervised=(os.environ.get("AGY_BRIDGE_SUPERVISED") == "1"))
        except Exception:
            pass
        _diag().info(
            "lifecycle",
            "bridge.restarting",
            reason=reason,
            force=force,
            active_count=len(turns),
            supervised=(os.environ.get("AGY_BRIDGE_SUPERVISED") == "1"),
        )

        srv = _bridge_server_ref.get("srv")
        if srv is not None:
            try:
                srv.shutdown()
            except Exception:
                pass
            return

        if os.environ.get("AGY_BRIDGE_SUPERVISED") == "1":
            os._exit(RESTART_EXIT_CODE)
        os._exit(0)


def _schedule_bridge_restart(reason="deploy", force=False, grace_s=2.0, **_ignored):
    turns = _active_bridge_turns()
    with _restart_lock:
        already = bool(_restart_state["pending"])
        _restart_state["pending"] = True
        _restart_state["requested_ms"] = _restart_state["requested_ms"] or int(time.time() * 1000)
        _restart_state["reason"] = str(reason or "deploy")
        _restart_state["force"] = bool(force) or bool(_restart_state["force"])
        _restart_state["grace_s"] = max(0.2, float(grace_s if grace_s is not None else 2.0))
        _restart_state["waiting_turns"] = turns
        start_thread = not already
    try:
        audit("bridge_restart_scheduled", reason=reason, force=bool(force), active_count=len(turns))
    except Exception:
        pass
    _diag().info(
        "lifecycle",
        "bridge.restart_scheduled",
        reason=reason,
        force=bool(force),
        active_count=len(turns),
        already_pending=already,
    )
    _emit_bus_event("bridge.restart_scheduled", subject="bridge:local", reason=str(reason or "deploy"),
                    force=bool(force), activeCount=len(turns))
    if start_thread:
        threading.Thread(target=_drain_and_restart_worker, daemon=True).start()
    return {
        "ok": True,
        "scheduled": True,
        "already_pending": already,
        "pid": os.getpid(),
        "here": HERE,
        "supervised": os.environ.get("AGY_BRIDGE_SUPERVISED") == "1",
        "active_turns": turns,
        "active_count": len(turns),
        "mode": "force" if force else ("immediate" if not turns else "drain"),
    }


def _agy_prefs_get(cid):
    if not cid:
        return {}
    with _agy_prefs_lock:
        d = _jload(AGY_PREFS_PATH, {})
        return dict(d.get(cid) or {})


def _agy_prefs_set(cid, patch):
    if not cid:
        return {}
    with _agy_prefs_lock:
        d = _jload(AGY_PREFS_PATH, {})
        cur = dict(d.get(cid) or {})
        for k in ("model", "effort", "mode", "app_data_dir", "cwd", "title"):
            if k in patch and patch[k] is not None:
                v = str(patch[k]).strip()
                if v:
                    cur[k] = v
                else:
                    cur.pop(k, None)
        d[cid] = cur
        os.makedirs(os.path.dirname(AGY_PREFS_PATH), exist_ok=True)
        _jsave(AGY_PREFS_PATH, d)
        return cur


def _codex_prefs_get(tid):
    if not tid:
        return {}
    with _codex_prefs_lock:
        d = _jload(CODEX_PREFS_PATH, {})
        return dict(d.get(tid) or {})


def _codex_prefs_set(tid, patch):
    if not tid:
        return {}
    with _codex_prefs_lock:
        d = _jload(CODEX_PREFS_PATH, {})
        cur = dict(d.get(tid) or {})
        for k in ("model", "effort", "mode", "cwd", "title", "reviewPolicy", "reviewVersion"):
            if k in patch and patch[k] is not None:
                v = str(patch[k]).strip()
                if v:
                    cur[k] = v
                else:
                    cur.pop(k, None)
        d[tid] = cur
        os.makedirs(os.path.dirname(CODEX_PREFS_PATH), exist_ok=True)
        _jsave(CODEX_PREFS_PATH, d)
        return cur


def _drafts_load_unlocked():
    d = _jload(BRIDGE_DRAFTS_PATH, {})
    now = int(time.time() * 1000)
    cutoff = now - 7 * 86400 * 1000
    changed = False
    for sid in list(d.keys()):
        if int((d[sid] or {}).get("created_ms") or 0) < cutoff:
            d.pop(sid, None)
            changed = True
    if changed:
        os.makedirs(os.path.dirname(BRIDGE_DRAFTS_PATH), exist_ok=True)
        _jsave(BRIDGE_DRAFTS_PATH, d)
    return d


def _draft_create(agent, cwd, model="", effort="", mode="", title="新会话"):
    sid = f"draft-{agent}-{uuid.uuid4().hex[:12]}"
    now = int(time.time() * 1000)
    rec = {
        "id": sid,
        "agent": agent,
        "cwd": cwd,
        "model": str(model or "").strip(),
        "effort": str(effort or "").strip(),
        "mode": str(mode or "").strip(),
        "title": str(title or "新会话").strip() or "新会话",
        "created_ms": now,
        "updated_ms": now,
    }
    with _drafts_lock:
        d = _drafts_load_unlocked()
        d[sid] = rec
        os.makedirs(os.path.dirname(BRIDGE_DRAFTS_PATH), exist_ok=True)
        _jsave(BRIDGE_DRAFTS_PATH, d)
    return rec


def _draft_get(agent, sid):
    if not sid or not str(sid).startswith(f"draft-{agent}-"):
        return None
    with _drafts_lock:
        d = _drafts_load_unlocked()
        rec = d.get(sid)
        return dict(rec) if (rec and rec.get("agent") == agent) else None


def _draft_update(agent, sid, patch):
    with _drafts_lock:
        d = _drafts_load_unlocked()
        rec = d.get(sid)
        if not rec or rec.get("agent") != agent:
            return None
        for k in ("model", "effort", "mode", "title", "cwd"):
            if k in patch and patch[k] is not None:
                v = str(patch[k]).strip()
                if v:
                    rec[k] = v
                else:
                    rec[k] = ""
        rec["updated_ms"] = int(time.time() * 1000)
        d[sid] = rec
        _jsave(BRIDGE_DRAFTS_PATH, d)
        return dict(rec)


def _draft_delete(agent, sid, replaced_by=""):
    with _drafts_lock:
        d = _drafts_load_unlocked()
        if sid in d:
            d.pop(sid, None)
            _jsave(BRIDGE_DRAFTS_PATH, d)
        if replaced_by:
            now = time.time()
            for k in [k for k, (_, ts) in _draft_redirects.items() if now - ts > 600]:
                _draft_redirects.pop(k, None)
            _draft_redirects[sid] = (replaced_by, now)


def _draft_resolve_id(sid):
    with _drafts_lock:
        ent = _draft_redirects.get(sid)
        if ent and (time.time() - ent[1]) <= 600:
            return ent[0]
    if isinstance(sid, str) and sid.startswith(("draft-codex-", "draft-agy-")):
        return SendReceipts(DATA_DIR).resolve(sid.split("-", 2)[1], sid)
    return sid


def _draft_list(agent):
    with _drafts_lock:
        d = _drafts_load_unlocked()
        items = [dict(v) for v in d.values() if isinstance(v, dict) and v.get("agent") == agent]
    items.sort(key=lambda x: int(x.get("updated_ms") or x.get("created_ms") or 0), reverse=True)
    return items


def _put_sse_queue_ring(q, ev_with_id):
    """Push an SSE event into a subscriber queue, evicting oldest on slow-client overflow."""
    try:
        q.put_nowait(ev_with_id)
    except queue.Full:
        try:
            q.get_nowait()
        except queue.Empty:
            pass
        try:
            q.put_nowait(ev_with_id)
        except Exception:
            pass
        diag_log("WARN", "sse", "sse.queue_overflow", dedupe_key="sse_q_ovf", cooldown_s=60.0)
    except Exception:
        pass


def _agy_stream_emit(cid, ev):
    with _agy_stream_lock:
        _, ev_with_id = _sse_buf().record(f"agy:{cid}", ev)
        for q in _agy_stream_subs.get(cid) or ():
            _put_sse_queue_ring(q, ev_with_id)


def _agy_extract_update_text(upd):
    c = upd.get("content")
    if isinstance(c, dict):
        return str(c.get("text") or "")
    if isinstance(c, list):
        return "".join(str(x.get("text") or "") for x in c if isinstance(x, dict))
    if isinstance(c, str):
        return c
    return str(upd.get("textDelta") or upd.get("text") or "")


def _parse_json_maybe(val):
    if isinstance(val, dict):
        return val
    if isinstance(val, str) and val.strip().startswith("{"):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}
    return {}


def _agy_handle_session_update(cid, params):
    upd = (params or {}).get("update") if isinstance(params, dict) else None
    if not isinstance(upd, dict):
        upd = params if isinstance(params, dict) else {}
    kind = str(upd.get("sessionUpdate") or upd.get("type") or "")
    now_ms = int(time.time() * 1000)
    if kind in ("agent_message_chunk", "agentMessageChunk"):
        txt = _agy_extract_update_text(upd)
        if txt:
            with _agy_stream_lock:
                st = _agy_live_state.setdefault(cid, {
                    "text": "", "steps": [], "planSteps": [], "planReview": None,
                    "ts": now_ms, "seq": 0, "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
                })
                st["thought_open"] = False
                st["bgSummary"] = ""
                if st.get("msg_boundary"):
                    if st["text"] and not st["text"].endswith("\n") and not txt.startswith("\n"):
                        txt = "\n\n" + txt
                    st["msg_boundary"] = False
                st["text"] += txt
                st["ts"] = now_ms
                st["seq"] = int(st.get("seq") or 0) + 1
                snap_text, snap_steps, snap_plan, snap_rev = st["text"], list(st["steps"]), list(st.get("planSteps") or []), st.get("planReview")
            _wal.update("agy", cid, text=snap_text, steps=snap_steps, plan_steps=snap_plan, plan_review=snap_rev)
            _agy_stream_emit(cid, {"type": "delta", "text": txt, "ts": now_ms})
    elif kind in ("agent_thought_chunk", "agentThoughtChunk"):
        txt = _agy_extract_update_text(upd)
        if txt:
            with _agy_stream_lock:
                st = _agy_live_state.setdefault(cid, {
                    "text": "", "steps": [], "planSteps": [], "planReview": None,
                    "ts": now_ms, "seq": 0, "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
                })
                st["bgSummary"] = ""
                if st.get("thought_open") and st["steps"] and st["steps"][-1].get("kind") == "thought":
                    st["steps"][-1]["summary"] = (st["steps"][-1]["summary"] + txt.replace("\n", " "))[:160]
                    st["steps"][-1]["ts"] = now_ms
                    emitted_step = dict(st["steps"][-1])
                else:
                    st["step_seq"] = int(st.get("step_seq") or 0) + 1
                    st["step_count"] = max(int(st.get("step_count") or 0), len(st["steps"])) + 1
                    emitted_step = {
                        "id": f"agy_th_{st['step_seq']}",
                        "kind": "thought",
                        "name": "思考",
                        "summary": txt.replace("\n", " ")[:140],
                        "ts": now_ms,
                    }
                    st["steps"].append(emitted_step)
                    if len(st["steps"]) > MAX_TURN_STEPS_KEEP:
                        st["steps"] = st["steps"][-MAX_TURN_STEPS_KEEP:]
                    st["thought_open"] = True
                    emitted_step = dict(emitted_step)
                step_cnt = max(int(st.get("step_count") or 0), len(st["steps"]))
                st["ts"] = now_ms
                st["seq"] = int(st.get("seq") or 0) + 1
                snap_text, snap_steps, snap_plan, snap_rev = st["text"], list(st["steps"]), list(st.get("planSteps") or []), st.get("planReview")
            _wal.update("agy", cid, text=snap_text, steps=snap_steps, plan_steps=snap_plan, plan_review=snap_rev)
            _agy_stream_emit(cid, {"type": "step", "step": emitted_step, "stepCount": step_cnt, "ts": now_ms})
    elif kind in ("plan", "plan_update", "planUpdate"):
        raw_steps = upd.get("entries") or upd.get("steps") or []
        plan_steps = normalize_agy_steps({"steps": raw_steps})
        if plan_steps:
            with _agy_stream_lock:
                st = _agy_live_state.setdefault(cid, {"text": "", "steps": [], "planSteps": [], "planReview": None, "ts": now_ms, "turnTs": now_ms, "seq": 0})
                st["bgSummary"] = ""
                st["planSteps"] = plan_steps
                st["ts"] = now_ms
                st["seq"] = int(st.get("seq") or 0) + 1
                turn_ts = int(st.get("turnTs") or now_ms)
                snap_text, snap_steps, snap_rev = st["text"], list(st["steps"]), st.get("planReview")
            _record_turn_plan("agy", cid, plan_steps, "", ts_ms=now_ms, turn_ts=turn_ts)
            _wal.update("agy", cid, text=snap_text, steps=snap_steps, plan_steps=plan_steps, plan_review=snap_rev)
            _agy_stream_emit(cid, {"type": "plan_steps", "planSteps": plan_steps, "ts": now_ms})
    elif kind in ("tool_call", "toolCall", "tool_call_update", "toolCallUpdate"):
        title = str(upd.get("title") or upd.get("name") or upd.get("toolName") or "tool")
        status = str(upd.get("status") or "")
        tc_id = str(upd.get("toolCallId") or upd.get("id") or "")
        ck = str(upd.get("kind") or "").lower()
        low_title = title.lower()
        raw_in = _parse_json_maybe(upd.get("rawInput") or upd.get("args") or upd.get("input") or upd.get("arguments"))
        if ("update_steps" in low_title or "steps" in raw_in) and raw_in.get("steps"):
            plan_steps = normalize_agy_steps(raw_in)
            if plan_steps:
                with _agy_stream_lock:
                    st = _agy_live_state.setdefault(cid, {"text": "", "steps": [], "planSteps": [], "planReview": None, "ts": now_ms, "turnTs": now_ms, "seq": 0})
                    st["planSteps"] = plan_steps
                    st["ts"] = now_ms
                    st["seq"] = int(st.get("seq") or 0) + 1
                    turn_ts = int(st.get("turnTs") or now_ms)
                _record_turn_plan("agy", cid, plan_steps, "", ts_ms=now_ms, turn_ts=turn_ts)
                _wal.update("agy", cid, plan_steps=plan_steps)
                _agy_stream_emit(cid, {"type": "plan_steps", "planSteps": plan_steps, "ts": now_ms})
        elif "exit_plan_mode" in low_title and raw_in.get("plan"):
            if str(_agy_prefs_get(cid).get("mode") or "default").strip() == "plan":
                pr_obj = {"plan": str(raw_in["plan"]), "ts": now_ms}
                with _agy_stream_lock:
                    st = _agy_live_state.setdefault(cid, {"text": "", "steps": [], "planSteps": [], "planReview": None, "ts": now_ms, "seq": 0})
                    st["planReview"] = pr_obj
                    st["ts"] = now_ms
                    st["seq"] = int(st.get("seq") or 0) + 1
                _wal.update("agy", cid, plan_review=pr_obj)
                _agy_stream_emit(cid, {"type": "plan_review", "planReview": pr_obj, "ts": now_ms})
                _emit_bus_event("session.interaction.plan_ready", subject=f"agy:{cid}", agent="agy", sessionId=cid)
        elif "ask_question" in low_title and raw_in.get("questions"):
            qs = normalize_agy_ask_question(raw_in, now_ms)
            if qs:
                rec = _ix_mgr().upsert_static(f"agy_q_{cid}_{tc_id or now_ms}", "agy", cid, "question", qs, created_ms=now_ms)
                _agy_stream_emit(cid, {"type": "interaction", "interaction": rec, "ts": now_ms})
                _emit_bus_event("session.interaction.question", subject=f"agy:{cid}", agent="agy", sessionId=cid,
                                interactionId=rec["interactionId"], question=qs[0].get("question", ""))

        if isinstance(raw_in, dict) and raw_in:
            summ = _agy_summarize_tool_call({"name": title, "args": raw_in})
            step_kind = summ["kind"]
            step_name = summ["name"]
            rich_sum = summ["summary"]
        else:
            step_kind = "cmd" if ("exec" in ck or "bash" in ck or "cmd" in ck or "command" in low_title) else (
                "file" if ("edit" in ck or "write" in ck or "read" in ck or "file" in low_title) else "tool"
            )
            step_name = title[:60]
            rich_sum = ""
        clean_status = "" if status.strip().lower() in ("", "pending", "in_progress", "completed", "success", "running", "ok") else status.strip()[:160]
        is_non_plan_tool = not any(k in low_title for k in ("exit_plan_mode", "enter_plan_mode", "ask_question"))
        auto_resolved_pr = None
        with _agy_stream_lock:
            st = _agy_live_state.setdefault(cid, {
                "text": "", "steps": [], "planSteps": [], "planReview": None,
                "ts": now_ms, "seq": 0, "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
            })
            st["thought_open"] = False
            st["bgSummary"] = ""
            if kind in ("tool_call", "toolCall") and st.get("text"):
                st["msg_boundary"] = True
            if is_non_plan_tool and isinstance(st.get("planReview"), dict) and not st["planReview"].get("approved"):
                st["planReview"] = {**st["planReview"], "status": "resolved", "approved": True}
                auto_resolved_pr = dict(st["planReview"])
            if tc_id:
                step_id = f"tc_{tc_id}"
            elif kind in ("tool_call", "toolCall"):
                st["step_seq"] = int(st.get("step_seq") or 0) + 1
                step_id = f"agy_tc_{st['step_seq']}"
                st["last_anon_tc_id"] = step_id
            else:
                step_id = st.get("last_anon_tc_id") or ""
                if not step_id:
                    st["step_seq"] = int(st.get("step_seq") or 0) + 1
                    step_id = f"agy_tc_{st['step_seq']}"
                    st["last_anon_tc_id"] = step_id
            idx = next((i for i, x in enumerate(st["steps"]) if x.get("id") == step_id), -1)
            if idx >= 0:
                existing_st = st["steps"][idx]
                if step_name and step_name != "tool":
                    existing_st["name"] = step_name
                if step_kind and (existing_st.get("kind") in ("", "tool") or step_kind != "tool"):
                    existing_st["kind"] = step_kind
                if rich_sum:
                    existing_st["summary"] = rich_sum
                elif clean_status:
                    existing_st["summary"] = clean_status
                elif not existing_st.get("summary") and title != "tool":
                    existing_st["summary"] = title[:160]
                existing_st["ts"] = now_ms
                emitted_step = dict(existing_st)
            else:
                init_sum = rich_sum or clean_status or ("" if title == "tool" else title[:160])
                new_step = {"id": step_id, "kind": step_kind, "name": step_name or "tool", "summary": init_sum, "ts": now_ms}
                st["step_count"] = max(int(st.get("step_count") or 0), len(st["steps"])) + 1
                st["steps"].append(new_step)
                if len(st["steps"]) > MAX_TURN_STEPS_KEEP:
                    st["steps"] = st["steps"][-MAX_TURN_STEPS_KEEP:]
                emitted_step = dict(new_step)
            step_cnt = max(int(st.get("step_count") or 0), len(st["steps"]))
            st["ts"] = now_ms
            st["seq"] = int(st.get("seq") or 0) + 1
            snap_text, snap_steps = st["text"], list(st["steps"])
        _wal.update("agy", cid, text=snap_text, steps=snap_steps, plan_review=auto_resolved_pr)
        if auto_resolved_pr:
            _agy_stream_emit(cid, {"type": "plan_review", "planReview": auto_resolved_pr, "ts": now_ms})
        _agy_stream_emit(cid, {"type": "step", "step": emitted_step, "stepCount": step_cnt, "ts": now_ms})


def _agy_cid_lock(cid):
    with _agy_turns_lock:
        lk = _agy_cid_locks.get(cid)
        if lk is None:
            lk = threading.Lock()
            _agy_cid_locks[cid] = lk
        return lk


def _agy_is_running(cid):
    with _agy_turns_lock:
        state = _agy_active_turns.get(cid)
        if not state:
            return False
        proc = state.get("proc")
        if proc and proc.poll() is not None and not state.get("queue"):
            return False
        return True


AGY_AUTO_RESUME_MARKER = "[AGENT_BRIDGE_AUTO_RESUME]"


def _agy_inspect_turn_tail(cid):
    """Inspect transcript.jsonl tail to tell whether the latest turn ended cleanly or mid-tool."""
    tp = _agy_transcript_path(cid)
    if not tp:
        return {"complete": True, "last_type": "EMPTY", "last_ts": 0}
    try:
        st = os.stat(tp)
    except OSError:
        return {"complete": True, "last_type": "EMPTY", "last_ts": 0}
    if st.st_size <= 0:
        return {"complete": True, "last_type": "EMPTY", "last_ts": 0}
    try:
        read_bytes = min(int(st.st_size), 65536)
        with open(tp, "rb") as f:
            if st.st_size > read_bytes:
                f.seek(st.st_size - read_bytes)
            chunk = f.read().decode("utf-8", errors="replace")
    except OSError:
        return {"complete": True, "last_type": "IO_ERROR", "last_ts": 0}
    lines = chunk.splitlines()
    if st.st_size > read_bytes and lines:
        lines = lines[1:]
    for raw in reversed(lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            o = json.loads(raw)
        except Exception:
            continue
        typ = str(o.get("type") or "")
        src = str(o.get("source") or "")
        ts = _iso_ms(o.get("created_at"))
        if typ in ("SYSTEM_MESSAGE", "CHECKPOINT"):
            continue
        if typ == "PLANNER_RESPONSE":
            tcs = o.get("tool_calls") or []
            has_interactive = False
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                tn = str(tc.get("name") or "").lower()
                if tn in ("ask_question", "exit_plan_mode"):
                    has_interactive = True
                    break
                if tn in ("write_file", "edit_file"):
                    targs = _parse_json_maybe(tc.get("args"))
                    art_meta = _parse_json_maybe(targs.get("ArtifactMetadata"))
                    if isinstance(art_meta, dict) and art_meta.get("RequestFeedback") is True:
                        has_interactive = True
                        break
            if tcs:
                if has_interactive:
                    return {"complete": True, "last_type": "PLANNER_RESPONSE_INTERACTIVE", "last_ts": ts}
                return {"complete": False, "last_type": "PLANNER_RESPONSE_TOOL_ONLY", "last_ts": ts}
            if (o.get("content") or "").strip():
                return {"complete": True, "last_type": "PLANNER_RESPONSE_TEXT", "last_ts": ts}
            return {"complete": False, "last_type": "PLANNER_RESPONSE_TOOL_ONLY", "last_ts": ts}
        if typ in ("USER_INPUT", "GENERIC", "ERROR_MESSAGE"):
            if typ == "USER_INPUT" and src != "USER_EXPLICIT":
                continue
            return {"complete": False, "last_type": typ, "last_ts": ts}
    return {"complete": True, "last_type": "EMPTY", "last_ts": 0}


_AGY_GLOG_TS_RE = re.compile(r"^[IWEF](\d{2})(\d{2})\s+(\d{2}):(\d{2}):(\d{2})(?:\.(\d+))?\s")
_AGY_BENIGN_ACP_LOG_SUBSTRS = (
    "you are not logged into antigravity",
    "failed to poll listexperiments",
    "unable to start git event watcher",
    "error recording trajectory segment analytics",
    "failed to load cli settings",
    "skipping empty or temp file",
)


def _agy_glog_line_ts_ms(line, ref_ms=0):
    """Parse glog local timestamp prefix into epoch ms, or 0 if unmatched."""
    m = _AGY_GLOG_TS_RE.match(str(line or ""))
    if not m:
        return 0
    try:
        ref_s = (int(ref_ms) / 1000.0) if ref_ms else time.time()
        ref_dt = dt.datetime.fromtimestamp(ref_s)
        month, day = int(m.group(1)), int(m.group(2))
        hour, minute, second = int(m.group(3)), int(m.group(4)), int(m.group(5))
        usec = int((m.group(6) or "0")[:6].ljust(6, "0"))
        year = ref_dt.year
        if month == 12 and ref_dt.month == 1:
            year -= 1
        elif month == 1 and ref_dt.month == 12:
            year += 1
        parsed = dt.datetime(year, month, day, hour, minute, second, usec)
        return int(parsed.timestamp() * 1000)
    except (ValueError, OSError, OverflowError):
        return 0


def _agy_looks_like_acp_error_text(text):
    """Detect unambiguous short ACP executor/transport error banners streamed as text."""
    s = str(text or "").strip()
    if not s or len(s) > 1200:
        return False
    low = s.lower()
    if "agent execution terminated due to error" in low:
        return True
    if "agent executor error:" in low or "generating and executing: transport error" in low:
        return True
    if re.search(
        r"\b(not_found|resource_exhausted|internal|unavailable|deadline_exceeded|permission_denied)\s*\(code\s*\d{3}\)",
        low,
    ):
        if len(s) < 400 or "requested entity was not found" in low or "http " in low:
            return True
    if low.startswith("error:") and any(
        k in low
        for k in ("transport error", "http 404", "http 500", "http 502", "http 503", "not_found", "resource_exhausted", "deadline_exceeded")
    ):
        return True
    return False


def _agy_err_needs_respawn(err_text):
    """Return True when an ACP error indicates session/transport state should be respawned."""
    low = str(err_text or "").lower()
    return any(
        k in low
        for k in (
            "404",
            "not_found",
            "requested entity was not found",
            "transport error",
            "context canceled",
            "connection reset",
            "broken pipe",
            "unexpected eof",
        )
    )


def _agy_recent_acp_error(stderr_lines=None, since_ms=0, pid=0):
    """Extract the most recent ACP transport/executor error from stderr or acp-server-*.log."""
    since_ms = int(since_ms or 0)
    err_markers = (
        "agent executor error",
        "generating and executing:",
        "transport error",
        "not_found (code 404)",
        "resource_exhausted",
        "deadline_exceeded",
        "internal (code 500)",
        "unavailable (code 503)",
    )
    for ln in reversed(list(stderr_lines or ())):
        s = str(ln or "").strip()
        if not s:
            continue
        low = s.lower()
        if any(b in low for b in _AGY_BENIGN_ACP_LOG_SUBSTRS):
            continue
        line_ts = _agy_glog_line_ts_ms(s, ref_ms=since_ms)
        if since_ms > 0 and line_ts > 0 and line_ts < since_ms - 500:
            continue
        if any(k in low for k in err_markers) or ("errorreport.go" in low and s.startswith("E")):
            msg = s.split("] ", 1)[1] if "] " in s else s
            return msg.strip()[:220]

    min_mtime = (max(0, since_ms - 2000)) / 1000.0 if since_ms else 0.0
    now_s = time.time()
    pid_suffix = f"-{int(pid)}.log" if pid else ""
    pid_cands = []
    other_cands = []
    for base in (AGY, AGY_CLI_HOME):
        if not base:
            continue
        log_dir = os.path.join(base, "log")
        try:
            for fn in os.listdir(log_dir):
                if not fn.startswith("acp-server-") or not fn.endswith(".log"):
                    continue
                fp = os.path.join(log_dir, fn)
                st = os.stat(fp)
                if st.st_mtime < min_mtime:
                    continue
                if pid_suffix and fn.endswith(pid_suffix):
                    pid_cands.append((st.st_mtime, st.st_size, fp))
                elif (now_s - st.st_mtime) <= 30.0:
                    other_cands.append((st.st_mtime, st.st_size, fp))
        except OSError:
            continue
    scan_cands = sorted(pid_cands, reverse=True)[:2] if pid_cands else sorted(other_cands, reverse=True)[:2]
    for mtime, sz, fp in scan_cands:
        try:
            read_bytes = min(int(sz), 32768)
            with open(fp, "rb") as f:
                if sz > read_bytes:
                    f.seek(sz - read_bytes)
                chunk = f.read().decode("utf-8", errors="replace")
            ref_ms = since_ms or int(mtime * 1000)
            for ln in reversed(chunk.splitlines()):
                line_ts = _agy_glog_line_ts_ms(ln, ref_ms=ref_ms)
                if since_ms > 0 and line_ts > 0 and line_ts < since_ms - 500:
                    break
                low = ln.lower()
                if any(b in low for b in _AGY_BENIGN_ACP_LOG_SUBSTRS):
                    continue
                if any(k in low for k in err_markers) or ("errorreport.go" in low and ln.startswith("E")):
                    msg = ln.split("] ", 1)[1] if "] " in ln else ln
                    return msg.strip()[:220]
        except OSError:
            continue
    return ""


def _agy_inspect_db_tail_error(cid, since_ms=0):
    """Inspect the latest step in conversations/<cid>.db (read-only) for silent ERROR_MESSAGE (step_type=17)."""
    if not cid:
        return ""
    since_ms = int(since_ms or 0)
    cands = []
    for base in (AGY, AGY_CLI_HOME):
        if not base:
            continue
        dbp = os.path.join(base, "conversations", f"{cid}.db")
        try:
            db_st = os.stat(dbp)
        except OSError:
            continue
        eff_ms = int(db_st.st_mtime * 1000)
        try:
            wal_st = os.stat(dbp + "-wal")
            eff_ms = max(eff_ms, int(wal_st.st_mtime * 1000))
        except OSError:
            pass
        cands.append((eff_ms, dbp))
    if not cands:
        return ""
    cands.sort(reverse=True)
    eff_ms, dbp = cands[0]
    if since_ms > 0 and eff_ms < since_ms - 500:
        return ""
    con = None
    try:
        uri = pathlib.Path(dbp).as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=0.4)
        row = con.execute("SELECT idx, step_type, status, step_payload FROM steps ORDER BY idx DESC LIMIT 1").fetchone()
    except Exception:
        return ""
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    if not row or int(row[1] or 0) != 17:
        return ""
    payload = row[3]
    txt = bytes(payload).decode("utf-8", errors="ignore") if isinstance(payload, (bytes, bytearray)) else str(payload or "")
    if not txt:
        return "Agent execution terminated due to error."
    m = re.search(
        r"((?:NOT_FOUND|RESOURCE_EXHAUSTED|INTERNAL|UNAVAILABLE|DEADLINE_EXCEEDED|PERMISSION_DENIED|[A-Z_]+)\s*\(code\s*\d{3}\)[^\x00-\x1f]{0,180})",
        txt,
    )
    if m:
        return m.group(1).strip()[:220]
    m2 = re.search(r'"message"\s*:\s*"([^"]+)"', txt)
    if m2:
        return m2.group(1).strip()[:220]
    if "agent execution terminated due to error" in txt.lower():
        return "Agent execution terminated due to error."
    return ""


def _agy_collect_acp_error(cid, stderr_lines=None, since_ms=0, pid=0):
    """Collect recent ACP error from stderr/logs, falling back to session SQLite tail."""
    return _agy_recent_acp_error(stderr_lines, since_ms=since_ms, pid=pid) or _agy_inspect_db_tail_error(cid, since_ms=since_ms)


def _agy_transcript_tail_running(cid, max_age_s=ACTIVE_EXEC_WINDOW_S):
    """通过 transcript.jsonl 尾部快速识别桌面端（或外部 CLI）是否正在进行尚未完成的一轮对话。"""
    tp = _agy_transcript_path(cid)
    if not tp:
        return False
    full_p = os.path.join(os.path.dirname(tp), "transcript_full.jsonl")
    st = None
    max_mtime = 0.0
    max_size = 0
    for idx_f, fp_cand in enumerate((tp, full_p)):
        try:
            f_st = os.stat(fp_cand)
            if idx_f == 0:
                st = f_st
            max_mtime = max(max_mtime, float(f_st.st_mtime))
            max_size = max(max_size, int(f_st.st_size))
        except OSError:
            pass
    if st is None:
        return False
    age = time.time() - max_mtime
    if age < -5 or age > max_age_s or st.st_size <= 0:
        return False
    if _turn_interrupted_info("agy", cid, int(max_mtime * 1000)):
        return False
    try:
        read_bytes = min(int(st.st_size), 65536)
        with open(tp, "rb") as f:
            if st.st_size > read_bytes:
                f.seek(st.st_size - read_bytes)
            chunk = f.read().decode("utf-8", errors="replace")
    except OSError:
        return False
    lines = chunk.splitlines()
    if st.st_size > read_bytes and lines:
        lines = lines[1:]
    for raw in reversed(lines):
        raw = raw.strip()
        if not raw:
            continue
        try:
            o = json.loads(raw)
        except Exception:
            continue
        typ = str(o.get("type") or "")
        src = str(o.get("source") or "")
        if typ in ("SYSTEM_MESSAGE", "CHECKPOINT"):
            continue
        if typ == "PLANNER_RESPONSE":
            tcs = o.get("tool_calls") or []
            if tcs:
                has_interactive = False
                for tc in tcs:
                    if not isinstance(tc, dict):
                        continue
                    tn = str(tc.get("name") or "").lower()
                    if tn in ("ask_question", "exit_plan_mode"):
                        has_interactive = True
                        break
                    if tn in ("write_file", "edit_file"):
                        targs = _parse_json_maybe(tc.get("args"))
                        art_meta = _parse_json_maybe(targs.get("ArtifactMetadata"))
                        if isinstance(art_meta, dict) and art_meta.get("RequestFeedback") is True:
                            has_interactive = True
                            break
                return not has_interactive
            if (o.get("content") or "").strip():
                return False
            return True
        if typ == "USER_INPUT" and src == "USER_EXPLICIT":
            return True
        if typ == "GENERIC":
            return True
        if typ == "ERROR_MESSAGE":
            return age < 45
    return False


def _agy_is_externally_running(cid, summary_dict=None):
    """判断会话是否正在桥接之外（如 Antigravity 桌面端）运行中。"""
    if _agy_is_running(cid):
        return False
    if isinstance(summary_dict, dict):
        if "RUNNING" in str(summary_dict.get("status") or "") or bool(summary_dict.get("not_fully_idle")):
            return True
    return _agy_transcript_tail_running(cid)


def _agy_acp_cmd(agy_exe, app_data_dir, mode=""):
    # Permission prompts must reach the owner, including for planning mode.
    return [agy_exe, "acp", "--app-data-dir", app_data_dir]


def _agy_wait_approval(proc, stdin_lock, cid, state, msg, requested_turn=None):
    """Reply to this particular ACP request, without blocking its reader thread."""
    rid = msg["id"]
    params = msg.get("params") or {}
    turn_id = state.get("turn_id") if requested_turn is None else requested_turn
    rec, chosen = None, None

    def valid():
        return (proc.poll() is None and state.get("proc") is proc and not state.get("cancel_sent")
                and state.get("turn_id") == turn_id and _agy_active_turns.get(cid) is state)

    try:
        if not turn_id or not valid() or params.get("sessionId") != cid:
            return
        review, options = agy_review_details(params, state.get("cwd"))
        rec, _ = _ix_mgr().create_live("agy", cid, "permission", [], turn_id=turn_id, rpc_id=rid,
                                       review=review, timeout_s=600, guard=valid)
        iid = rec["interactionId"]
        _agy_stream_emit(cid, {"type": "approval_pending", "interactionId": iid})
        _emit_bus_event("session.interaction.permission", subject=f"agy:{cid}", agent="agy",
                        sessionId=cid, turnId=turn_id, interactionId=iid, expiresMs=rec["expiresMs"])
        answer = _ix_mgr().wait_for_response(iid, timeout_s=600, abort_check=lambda: not valid())
        if answer:
            chosen = options.get(answer.get("action"))
    finally:
        try:
            with stdin_lock:
                if proc.stdin and not proc.stdin.closed:
                    decision = ({"outcome": "selected", "optionId": chosen}
                                if chosen and valid() else {"outcome": "cancelled"})
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": {"outcome": decision}}) + "\n")
                    proc.stdin.flush()
        finally:
            if rec:
                _ix_mgr().expire_by_id(rec["interactionId"])
                _agy_stream_emit(cid, {"type": "interaction_resolved", "interactionId": rec["interactionId"]})


def _agy_acp_send_json(proc, stdin_lock, obj):
    payload = json.dumps(obj, ensure_ascii=False) + "\n"
    with stdin_lock:
        if not proc.stdin or proc.stdin.closed:
            raise RuntimeError("ACP 标准输入已关闭")
        proc.stdin.write(payload)
        proc.stdin.flush()


def _agy_acp_handle_server_request(proc, stdin_lock, msg, cid="", mode="", state=None):
    rid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if method == "session/request_permission":
        if cid and state is not None:
            threading.Thread(target=_agy_wait_approval, args=(proc, stdin_lock, cid, state, msg, state.get("turn_id") or ""),
                             daemon=True).start()
            return
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"outcome": {"outcome": "cancelled"}}}
    else:
        resp = {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"Method not supported: {method}"}}
    try:
        _agy_acp_send_json(proc, stdin_lock, resp)
    except Exception:
        pass


def _agy_acp_close_proc(proc, stdin_lock=None, cid=None, close_id=None):
    if cid and close_id and proc.poll() is None:
        try:
            _agy_acp_send_json(
                proc, stdin_lock or threading.Lock(),
                {"jsonrpc": "2.0", "id": close_id, "method": "session/close", "params": {"sessionId": cid}},
            )
        except Exception:
            pass
    try:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=4)
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _agy_acp_err_text(resp, fallback="ACP 调用失败"):
    if not resp:
        return fallback
    err = resp.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or json.dumps(err, ensure_ascii=False)
        data = err.get("data")
        if data:
            msg = f"{msg} ({data})"
        return msg[:400]
    return (str(err) if err else fallback)[:400]


def _agy_acp_apply_prefs(call_fn, cid, prefs, next_id, session_info=None):
    """在 ACP 会话上应用 model / effort / mode 设置，返回 (next_id, merged_config)。"""
    if not prefs:
        return next_id, session_info or {}
    merged = dict(session_info or {})
    model = str(prefs.get("model") or "").strip()
    effort = str(prefs.get("effort") or "").strip()
    mode = str(prefs.get("mode") or "").strip()

    if model:
        r = call_fn(next_id, "session/set_config_option",
                    {"sessionId": cid, "configId": "model", "value": model}, call_timeout=8)
        next_id += 1
        if r and "error" in r:
            full_id = f"{model}-{effort}" if effort and not model.endswith(f"-{effort}") else model
            r2 = call_fn(next_id, "session/set_model", {"sessionId": cid, "modelId": full_id}, call_timeout=8)
            next_id += 1
            if r2 and "result" in r2 and isinstance(r2["result"], dict):
                merged.update(r2["result"])
        elif r and "result" in r and isinstance(r["result"], dict):
            merged.update(r["result"])

    if effort is not None:
        if str(effort).strip():
            r = call_fn(next_id, "session/set_config_option",
                        {"sessionId": cid, "configId": "thought_level", "value": effort}, call_timeout=8)
            next_id += 1
            if r and "result" in r and isinstance(r["result"], dict):
                merged.update(r["result"])

    if mode:
        r = call_fn(next_id, "session/set_config_option",
                    {"sessionId": cid, "configId": "mode", "value": mode}, call_timeout=8)
        next_id += 1
        if r and "error" in r:
            r2 = call_fn(next_id, "session/set_mode", {"sessionId": cid, "modeId": mode}, call_timeout=8)
            next_id += 1
            if r2 and "result" in r2 and isinstance(r2["result"], dict):
                merged.update(r2["result"])
        elif r and "result" in r and isinstance(r["result"], dict):
            merged.update(r["result"])
    return next_id, merged


def _agy_acp_open_session(agy_exe, app_data_dir, cid, cwd, timeout=25, mode="", prefs=None, create_new=False):
    """启动 agy acp 并完成 initialize + session/resume（或 session/new）。"""
    open_t0 = time.monotonic()
    proc = subprocess.Popen(
        _agy_acp_cmd(agy_exe, app_data_dir, mode=mode),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1, cwd=cwd,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    stdin_lock = threading.Lock()
    msg_q = queue.Queue()
    stderr_lines = deque(maxlen=20)

    def _drain_stderr():
        try:
            for line in proc.stderr:
                s = line.strip()
                if s:
                    stderr_lines.append(s)
        except Exception:
            pass

    def _read_stdout():
        try:
            for line in proc.stdout:
                s = line.strip()
                if s:
                    msg_q.put(s)
        except Exception:
            pass
        finally:
            msg_q.put(None)

    threading.Thread(target=_drain_stderr, daemon=True).start()
    threading.Thread(target=_read_stdout, daemon=True).start()

    def _call(rid, method, params, call_timeout=15):
        _agy_acp_send_json(proc, stdin_lock, {"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.time() + call_timeout
        while time.time() < end:
            rem = max(0.05, min(0.5, end - time.time()))
            try:
                line = msg_q.get(timeout=rem)
            except queue.Empty:
                if proc.poll() is not None and msg_q.empty():
                    tail = " | ".join(stderr_lines)
                    raise RuntimeError(f"ACP 进程退出 (code={proc.returncode}): {tail or '无输出'}")
                continue
            if line is None:
                tail = " | ".join(stderr_lines)
                raise RuntimeError(f"ACP 进程提前结束: {tail or '无输出'}")
            try:
                o = json.loads(line)
            except Exception:
                continue
            if "id" in o and "method" in o:
                _agy_acp_handle_server_request(proc, stdin_lock, o)
                continue
            if o.get("id") == rid:
                return o
        raise RuntimeError(f"ACP {method} 超时 ({call_timeout}s)")

    try:
        r_init = _call(
            1, "initialize",
            {"protocolVersion": 1, "clientCapabilities": {}, "clientInfo": {"name": "agy-bridge", "version": "2.0"}},
            call_timeout=min(20, timeout),
        )
        if "error" in r_init:
            raise RuntimeError(_agy_acp_err_text(r_init, "ACP initialize 失败"))

        if create_new:
            r_new = _call(2, "session/new", {"cwd": cwd, "mcpServers": []}, call_timeout=min(25, timeout))
            next_id = 3
            if "error" in r_new:
                tail = " | ".join(stderr_lines)
                msg = _agy_acp_err_text(r_new, "创建会话失败")
                raise RuntimeError(f"{msg}" + (f" [{tail}]" if tail else ""))
            session_info = r_new.get("result") or {}
            cid = session_info.get("sessionId") or cid
        else:
            r_res = _call(2, "session/resume", {"sessionId": cid, "cwd": cwd, "mcpServers": []}, call_timeout=min(25, timeout))
            next_id = 3
            if "error" in r_res:
                r_load = _call(3, "session/load", {"sessionId": cid, "cwd": cwd, "mcpServers": []}, call_timeout=min(25, timeout))
                next_id = 4
                if "error" in r_load:
                    tail = " | ".join(stderr_lines)
                    msg = _agy_acp_err_text(r_load, _agy_acp_err_text(r_res, "打开会话失败"))
                    raise RuntimeError(f"{msg}" + (f" [{tail}]" if tail else ""))
                session_info = r_load.get("result") or {}
            else:
                session_info = r_res.get("result") or {}

        if prefs and cid:
            next_id, session_info = _agy_acp_apply_prefs(_call, cid, prefs, next_id, session_info)
        return proc, stdin_lock, msg_q, stderr_lines, next_id, session_info
    except Exception as e:
        diag_log(
            "ERROR",
            "turn",
            "acp.open_failed",
            sid=cid,
            create_new=bool(create_new),
            ms=int((time.monotonic() - open_t0) * 1000),
            err=str(e),
            stderr_tail=" | ".join(list(stderr_lines)[-6:]),
        )
        _agy_acp_close_proc(proc, stdin_lock)
        raise


def _agy_probe_background_activity(cid, since_ms=0):
    """只读探测当前会话及其派生子代理/后台任务的最近文件写入与活跃状态，防止等待子代理期间被误判静默超杀。"""
    now_ms = int(time.time() * 1000)
    since = int(since_ms or 0)
    latest_mtime_ms = 0
    total_bytes = 0
    active_tasks = 0
    active_subagents = 0
    subagent_steps = 0
    visited = {str(cid or "").strip()}

    def _scan_dir_logs(dir_path, count_recent=False):
        nonlocal latest_mtime_ms, total_bytes, active_tasks
        try:
            with os.scandir(dir_path) as it:
                for ent in it:
                    if not ent.is_file():
                        continue
                    try:
                        st = ent.stat(follow_symlinks=False)
                        mt_ms = int(st.st_mtime * 1000)
                        if mt_ms >= since - 5000:
                            total_bytes += int(st.st_size)
                            if mt_ms > latest_mtime_ms:
                                latest_mtime_ms = mt_ms
                        if count_recent and (now_ms - mt_ms) <= 180000 and (not since or mt_ms >= since - 2000):
                            active_tasks += 1
                    except OSError:
                        pass
        except OSError:
            pass

    def _stat_file(fp):
        nonlocal latest_mtime_ms, total_bytes
        try:
            st = os.stat(fp)
            mt_ms = int(st.st_mtime * 1000)
            if mt_ms > latest_mtime_ms:
                latest_mtime_ms = mt_ms
            total_bytes += int(st.st_size)
            return mt_ms
        except OSError:
            return 0

    child_db_info = {}  # sub_cid -> {"running": bool, "steps": int, "lm_ms": int}
    for db_path in _agy_summary_dbs():
        conv = None
        try:
            conv = _sqlite_ro(db_path, row_factory=sqlite3.Row)
            for row in conv.execute(
                "SELECT conversation_id, parent_conversation_id, status, not_fully_idle, step_count, last_modified_time "
                "FROM conversation_summaries WHERE parent_conversation_id = ? ORDER BY last_modified_time DESC LIMIT 24",
                (cid,),
            ):
                scid = str(row["conversation_id"] or "").strip()
                if not scid or scid in visited:
                    continue
                lm_ms = _iso_ms(row["last_modified_time"] or "")
                is_run = bool(row["not_fully_idle"] or ("RUNNING" in str(row["status"] or "")))
                steps_n = int(row["step_count"] or 0)
                prev = child_db_info.get(scid)
                if not prev or lm_ms >= prev["lm_ms"]:
                    child_db_info[scid] = {"running": is_run, "steps": steps_n, "lm_ms": lm_ms}
        except Exception:
            pass
        finally:
            if conv is not None:
                try:
                    conv.close()
                except Exception:
                    pass

    # Inspect parent brain logs/tasks/messages & collect child subagent queue
    bfs_queue = []
    for base in (AGY, AGY_CLI_HOME):
        if not base:
            continue
        p_sys = os.path.join(base, "brain", str(cid), ".system_generated")
        for fn in ("transcript.jsonl", "transcript_full.jsonl"):
            _stat_file(os.path.join(p_sys, "logs", fn))
        _scan_dir_logs(os.path.join(p_sys, "tasks"), count_recent=True)
        for msg_p in (os.path.join(p_sys, "messages"), os.path.join(p_sys, "messages", "undelivered")):
            try:
                mt_ms = int(os.stat(msg_p).st_mtime * 1000)
                if mt_ms >= since - 5000 and mt_ms > latest_mtime_ms:
                    latest_mtime_ms = mt_ms
            except OSError:
                pass

    discovered_children = list(child_db_info.keys())
    seed_parents = [(str(cid), 0)]
    seen_scan = set()
    while seed_parents and len(visited) < 25:
        cur_id, depth = seed_parents.pop(0)
        if (cur_id, depth) in seen_scan or depth >= 3:
            continue
        seen_scan.add((cur_id, depth))
        sub_cands = []
        for base in (AGY, AGY_CLI_HOME):
            if not base:
                continue
            sub_dir = os.path.join(base, "brain", cur_id, ".system_generated", "subagents")
            try:
                with os.scandir(sub_dir) as it:
                    for ent in it:
                        if not ent.is_file() or not ent.name.endswith(".json"):
                            continue
                        try:
                            st = ent.stat(follow_symlinks=False)
                            mt_ms = int(st.st_mtime * 1000)
                            if since and mt_ms < since - 60000:
                                continue
                            sub_cands.append((mt_ms, ent.path))
                        except OSError:
                            pass
            except OSError:
                pass
        sub_cands.sort(reverse=True)
        for mt_ms, jp in sub_cands[:16]:
            if len(visited) >= 25:
                break
            try:
                with open(jp, "r", encoding="utf-8", errors="replace") as jf:
                    obj = json.load(jf)
                scid = str((obj or {}).get("conversationId") or "").strip()
            except Exception:
                scid = ""
            if not scid or scid in visited:
                continue
            visited.add(scid)
            bfs_queue.append((scid, mt_ms))
            seed_parents.append((scid, depth + 1))

    for scid in discovered_children:
        if scid and scid not in visited and len(visited) < 25:
            visited.add(scid)
            info_d = child_db_info.get(scid) or {}
            if info_d.get("running") or not since or info_d.get("lm_ms", 0) >= since - 60000:
                bfs_queue.append((scid, int(info_d.get("lm_ms") or 0)))

    for scid, hint_ms in bfs_queue:
        c_max_ms = int(hint_ms or 0)
        if c_max_ms > latest_mtime_ms and (not since or c_max_ms >= since - 5000):
            latest_mtime_ms = c_max_ms
        for base in (AGY, AGY_CLI_HOME):
            if not base:
                continue
            c_sys = os.path.join(base, "brain", scid, ".system_generated")
            for fn in ("transcript.jsonl", "transcript_full.jsonl"):
                mt = _stat_file(os.path.join(c_sys, "logs", fn))
                if mt > c_max_ms:
                    c_max_ms = mt
            _scan_dir_logs(os.path.join(c_sys, "tasks"), count_recent=False)
            c_tasks = os.path.join(c_sys, "tasks")
            try:
                with os.scandir(c_tasks) as it:
                    for ent in it:
                        if ent.is_file():
                            mt = int(ent.stat(follow_symlinks=False).st_mtime * 1000)
                            if mt > c_max_ms:
                                c_max_ms = mt
            except OSError:
                pass
        db_row = child_db_info.get(scid) or {}
        db_running = bool(db_row.get("running")) and (not since or db_row.get("lm_ms", 0) >= since - 600000)
        file_recent = bool(c_max_ms > 0 and (now_ms - c_max_ms) <= 180000 and (not since or c_max_ms >= since - 5000))
        if db_running or file_recent:
            active_subagents += 1
            subagent_steps += int(db_row.get("steps") or 0)

    sig = f"{latest_mtime_ms}:{total_bytes}:{active_subagents}:{active_tasks}:{subagent_steps}"
    summary = ""
    if active_subagents > 0:
        summary = f"{active_subagents} 个子代理运行中（{subagent_steps} 步）" if subagent_steps > 0 else f"{active_subagents} 个子代理运行中"
    elif active_tasks > 0:
        summary = f"{active_tasks} 个后台任务运行中"
    return {
        "latest_mtime_ms": int(latest_mtime_ms or 0),
        "signature": sig,
        "active_subagents": int(active_subagents),
        "active_tasks": int(active_tasks),
        "subagent_steps": int(subagent_steps),
        "summary": summary,
    }


def _agy_drive_acp_turn(cid, state, cur_prompt_id, cur_done_ev, cur_res, accepted_ev):
    """后台线程：消费 ACP 输出、推送 SSE 增量事件、处理排队提示词，并在结束后清理进程。"""
    proc = state["proc"]
    stdin_lock = state["stdin_lock"]
    msg_q = state["msg_q"]
    stderr_lines = state["stderr_lines"]
    turn_started_ms = int(time.time() * 1000)
    leg_started_ms = turn_started_ms
    last_activity_ts = time.monotonic()
    last_bg_probe_ts = 0.0
    last_bg_mtime_ms = turn_started_ms
    last_bg_sig = ""
    last_hb_emit_ts = 0.0
    auto_resume_count = 0
    cancel_deadline = 0.0
    def acknowledge():
        # Do not report an RPC write as accepted until this session sends evidence.
        claimed = state.pop("delivery_claim", None)
        if not accepted_ev.is_set():
            state["first_acked"] = True
            accepted_ev.set()
            if not claimed:
                _confirm_send_receipt("agy", cid, state.get("first_mid"), "accepted", transport="agy-acp")
        if claimed:
            _turn_q().settle("agy", cid, claimed, "accepted")
            _emit_queue_state("agy", cid)

    raw_idle = str(os.environ.get("AGY_ACP_IDLE_TIMEOUT_S", "") or "").strip()
    try:
        idle_limit = max(2.0, float(raw_idle)) if raw_idle else 1800.0
    except Exception:
        idle_limit = 1800.0
    bg_silent_trigger = min(20.0, max(0.35, idle_limit * 0.25))
    bg_probe_interval = min(15.0, max(0.35, idle_limit * 0.2))

    def _snapshot_live_wal():
        w = _wal.read("agy", cid) or {}
        with _agy_stream_lock:
            st_cur = dict(_agy_live_state.get(cid) or {})
        merged = dict(w) if isinstance(w, dict) else {}
        if st_cur.get("text") and len(str(st_cur.get("text") or "")) >= len(str(merged.get("text") or "")):
            merged["text"] = str(st_cur["text"])
        if st_cur.get("steps"):
            merged["steps"] = list(st_cur["steps"])
        if st_cur.get("planSteps"):
            merged["planSteps"] = list(st_cur["planSteps"])
        if st_cur.get("planReview"):
            merged["planReview"] = st_cur["planReview"]
        return merged

    def _fail_turn_interrupted(reason_msg):
        if cur_done_ev.is_set():
            return
        w_snap = _snapshot_live_wal()
        _turn_mark_interrupted("agy", cid, reason_msg, wal_rec=w_snap, started_ms=turn_started_ms)
        cur_res.update({"ok": False, "error": reason_msg, "interrupted": True})
        _agy_stream_emit(cid, {
            "type": "error",
            "interrupted": True,
            "error": reason_msg,
            "err": err_response(RuntimeError(reason_msg), agent="agy")["err"],
            **_queue_state_dict("agy", cid),
        })
        _emit_bus_event("session.turn.failed", subject=f"agy:{cid}", agent="agy", sessionId=cid, error=reason_msg)
        cur_done_ev.set()

    def _try_auto_resume(err_detail, need_respawn=False):
        nonlocal proc, stdin_lock, msg_q, stderr_lines, cur_prompt_id, auto_resume_count, last_activity_ts, leg_started_ms
        if auto_resume_count >= 2 or state.get("cancel_sent") or _restart_state.get("restarting"):
            return False, err_detail
        auto_resume_count += 1
        now_ms = int(time.time() * 1000)
        with _agy_stream_lock:
            st_r = _agy_live_state.setdefault(cid, {
                "text": "", "steps": [], "planSteps": [], "planReview": None,
                "ts": now_ms, "seq": 0, "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
            })
            st_r["thought_open"] = False
            st_r["step_seq"] = int(st_r.get("step_seq") or 0) + 1
            retry_step = {
                "id": f"agy_retry_{auto_resume_count}_{st_r['step_seq']}",
                "kind": "error",
                "name": f"上游接口/进程瞬态中断，自动续接 ({auto_resume_count}/2)",
                "summary": str(err_detail or "")[:140],
                "ts": now_ms,
            }
            st_r["step_count"] = max(int(st_r.get("step_count") or 0), len(st_r["steps"])) + 1
            st_r["steps"].append(retry_step)
            if len(st_r["steps"]) > MAX_TURN_STEPS_KEEP:
                st_r["steps"] = st_r["steps"][-MAX_TURN_STEPS_KEEP:]
            retry_step_cnt = max(int(st_r.get("step_count") or 0), len(st_r["steps"]))
            st_r["ts"] = now_ms
            st_r["seq"] = int(st_r.get("seq") or 0) + 1
            snap_txt, snap_st, snap_ps, snap_pr = st_r["text"], list(st_r["steps"]), list(st_r.get("planSteps") or []), st_r.get("planReview")
        _wal.update("agy", cid, text=snap_txt, steps=snap_st, plan_steps=snap_ps, plan_review=snap_pr)
        _agy_stream_emit(cid, {"type": "step", "step": retry_step, "stepCount": retry_step_cnt, "ts": now_ms})
        try:
            audit("agy_acp_auto_resume", id=cid, attempt=auto_resume_count, respawn=bool(need_respawn), reason=str(err_detail)[:200])
        except Exception:
            pass
        diag_log(
            "WARN",
            "turn",
            "turn.auto_resume",
            agent="agy",
            sid=cid,
            attempt=auto_resume_count,
            respawn=bool(need_respawn),
            reason=str(err_detail)[:240],
        )
        wait_end = time.monotonic() + (1.2 * auto_resume_count)
        while time.monotonic() < wait_end:
            if state.get("cancel_sent") or _restart_state.get("restarting"):
                return False, err_detail
            time.sleep(0.2)
        if state.get("cancel_sent") or _restart_state.get("restarting"):
            return False, err_detail
        if need_respawn or (proc and proc.poll() is not None):
            agy_exe_path = state.get("agy_exe") or resolve_agy_cli()
            if not agy_exe_path:
                return False, err_detail
            with _agy_turns_lock:
                state["respawning"] = True
                state["respawn_ts"] = time.monotonic()
            try:
                _agy_acp_close_proc(proc, stdin_lock)
                try:
                    new_proc, new_stdin_lock, new_msg_q, new_stderr, new_next_id, _ = _agy_acp_open_session(
                        agy_exe_path,
                        state["app_data_dir"],
                        cid,
                        state.get("cwd") or HOME,
                        timeout=25,
                        mode=state.get("mode", ""),
                        prefs=state.get("prefs"),
                        create_new=False,
                    )
                except Exception as re_err:
                    return False, f"{err_detail} (重连 ACP 失败: {re_err})"
                with _agy_turns_lock:
                    proc, stdin_lock, msg_q, stderr_lines = new_proc, new_stdin_lock, new_msg_q, new_stderr
                    state["proc"] = new_proc
                    state["stdin_lock"] = new_stdin_lock
                    state["msg_q"] = new_msg_q
                    state["stderr_lines"] = new_stderr
                    state["next_id"] = new_next_id
            finally:
                with _agy_turns_lock:
                    state["respawning"] = False
        leg_started_ms = int(time.time() * 1000)
        resume_text = (
            f"{AGY_AUTO_RESUME_MARKER}\n"
            f"系统检测到上一步模型生成因上游接口/进程瞬态错误中断（{str(err_detail)[:120]}），"
            f"此前已执行的工具调用与结果均已保存在会话上下文中。请勿重复已完成的操作，"
            f"直接紧接上一步工具结果继续执行剩余任务并输出完整回复。"
        )
        with _agy_turns_lock:
            if state.get("cancel_sent") or _agy_active_turns.get(cid) is not state:
                return False, "会话已暂停，未自动续接"
            state["turn_id"] = uuid.uuid4().hex
        cur_prompt_id = state["next_id"]
        state["next_id"] += 1
        try:
            _agy_acp_send_json(
                proc, stdin_lock,
                {"jsonrpc": "2.0", "id": cur_prompt_id, "method": "session/prompt",
                 "params": {"sessionId": cid, "prompt": [{"type": "text", "text": resume_text}]}},
            )
            last_activity_ts = time.monotonic()
            last_bg_probe_ts = 0.0
            last_bg_mtime_ms = turn_started_ms
            last_bg_sig = ""
            last_hb_emit_ts = 0.0
            return True, ""
        except Exception as send_err:
            return False, f"{err_detail} (自动续接发送失败: {send_err})"

    stop_recorded = False

    def _record_user_stop_and_emit():
        nonlocal stop_recorded
        if stop_recorded:
            return
        stop_recorded = True
        by_user = bool(state.get("cancel_by_user"))
        w_snap = _snapshot_live_wal()
        if by_user:
            _turn_mark_interrupted(
                "agy",
                cid,
                "已手动暂停当前回合，可随时继续或输入新指令",
                wal_rec=w_snap,
                started_ms=turn_started_ms,
                user_stopped=True,
            )
        else:
            _wal.clear("agy", cid)
        with _agy_turns_lock:
            if _agy_active_turns.get(cid) is state:
                _agy_active_turns.pop(cid, None)
        cur_res.update({"ok": True, "transport": "agy-acp", "interrupted": True, "userStopped": by_user})
        _agy_stream_emit(cid, {"type": "done", "interrupted": True, "userStopped": by_user, **_queue_state_dict("agy", cid)})
        cur_done_ev.set()

    def _handoff_to_queued_item(first_item):
        nonlocal proc, stdin_lock, msg_q, stderr_lines, cur_prompt_id, cur_done_ev, cur_res, turn_started_ms, leg_started_ms, auto_resume_count, last_activity_ts, last_bg_probe_ts, last_bg_mtime_ms, last_bg_sig, last_hb_emit_ts
        import attachments as att_mod
        nxt = first_item
        state["delivery_claim"] = nxt
        with _agy_turns_lock:
            if state.get("cancel_sent") or _agy_active_turns.get(cid) is not state:
                _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "rejected")
                _turn_q().set_paused("agy", cid, True)
                return False
            state["turn_id"] = uuid.uuid4().hex
        try:
            next_blocks, next_metas = att_mod.build_agy_prompt_blocks(nxt.get("text", ""), nxt.get("attachments") or [])
            if not next_blocks:
                raise ValueError("消息或附件不可用")
        except Exception:
            _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "rejected")
            _turn_q().set_paused("agy", cid, True)
            _fail_turn_interrupted("排队消息或附件不可用，已暂停队列")
            return False
        if not cur_done_ev.is_set():
            cur_res.update({"ok": True, "transport": "agy-acp", "interrupted": False})
            cur_done_ev.set()
        if next_metas:
            att_mod.record_msg_attachments(cid, nxt.get("text", ""), next_metas)
        with _agy_turns_lock:
            waiter = (state.get("waiters") or {}).pop(nxt["id"], None)
        if waiter:
            cur_done_ev, cur_res = waiter
        else:
            cur_done_ev = threading.Event()
            cur_res = {}
        pub_nxt = _turn_q().to_public(nxt)
        _emit_queue_state("agy", cid, "queue_updated")
        diag_log("INFO", "turn", "turn.handoff", agent="agy", sid=cid, steered=False, item_id=pub_nxt.get("id"))
        _agy_stream_emit(cid, {"type": "turn_handoff", "steered": False, "item": pub_nxt, **_queue_state_dict("agy", cid)})
        turn_started_ms = int(time.time() * 1000)
        leg_started_ms = turn_started_ms
        auto_resume_count = 0
        with _agy_stream_lock:
            _agy_live_state[cid] = {
                "text": "", "steps": [], "planSteps": [], "planReview": None,
                "ts": turn_started_ms, "turnTs": turn_started_ms, "seq": 0,
                "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
            }
        _wal.clear("agy", cid)
        _turn_clear_interrupted("agy", cid)
        try:
            if proc is None or proc.poll() is not None:
                agy_exe_path = state.get("agy_exe") or resolve_agy_cli()
                if not agy_exe_path:
                    raise RuntimeError("未找到 agy CLI")
                with _agy_turns_lock:
                    state["respawning"] = True
                    state["respawn_ts"] = time.monotonic()
                try:
                    _agy_acp_close_proc(proc, stdin_lock)
                    new_proc, new_stdin_lock, new_msg_q, new_stderr, new_next_id, _ = _agy_acp_open_session(
                        agy_exe_path,
                        state["app_data_dir"],
                        cid,
                        state.get("cwd") or HOME,
                        timeout=25,
                        mode=state.get("mode", ""),
                        prefs=state.get("prefs"),
                        create_new=False,
                    )
                    with _agy_turns_lock:
                        proc, stdin_lock, msg_q, stderr_lines = new_proc, new_stdin_lock, new_msg_q, new_stderr
                        state["proc"] = new_proc
                        state["stdin_lock"] = new_stdin_lock
                        state["msg_q"] = new_msg_q
                        state["stderr_lines"] = new_stderr
                        state["next_id"] = new_next_id
                finally:
                    with _agy_turns_lock:
                        state["respawning"] = False
            cur_prompt_id = state["next_id"]
            state["next_id"] += 1
            _emit_bus_event("session.turn.started", subject=f"agy:{cid}", agent="agy", sessionId=cid, mode=state.get("mode", "default"))
            with _agy_turns_lock:
                if state.get("cancel_sent") or _agy_active_turns.get(cid) is not state:
                    _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "rejected")
                    _turn_q().set_paused("agy", cid, True)
                    return False
                _agy_acp_send_json(
                    proc, stdin_lock,
                    {"jsonrpc": "2.0", "id": cur_prompt_id, "method": "session/prompt",
                     "params": {"sessionId": cid, "prompt": next_blocks}},
                )
            last_activity_ts = time.monotonic()
            last_bg_probe_ts = 0.0
            last_bg_mtime_ms = turn_started_ms
            last_bg_sig = ""
            last_hb_emit_ts = 0.0
            return True
        except Exception as send_err:
            _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "unknown")
            _emit_queue_state("agy", cid, "queue_updated")
            _fail_turn_interrupted(f"发送排队消息失败: {send_err}")
            return False

    _emit_bus_event("session.turn.started", subject=f"agy:{cid}", agent="agy", sessionId=cid, mode=state.get("mode", "default"))
    try:
        while True:
            try:
                line = msg_q.get(timeout=1.0)
            except queue.Empty:
                now_mono = time.monotonic()
                if state.get("cancel_sent"):
                    if not cancel_deadline:
                        cancel_deadline = float(state.get("cancel_ts") or now_mono) + 8.0
                    if now_mono >= cancel_deadline:
                        _record_user_stop_and_emit()
                        break
                if proc.poll() is not None and msg_q.empty():
                    if state.get("cancel_sent"):
                        _record_user_stop_and_emit()
                        break
                    if not cur_done_ev.is_set() and not state.get("cancel_sent"):
                        tail_chk = _agy_inspect_turn_tail(cid)
                        if tail_chk["complete"] and tail_chk["last_type"] != "EMPTY" and tail_chk["last_ts"] >= turn_started_ms - 2000:
                            cur_res.update({"ok": True, "transport": "agy-acp", "result": {}})
                            _wal.clear("agy", cid)
                            cur_done_ev.set()
                            nxt_unp, _ = _turn_q().claim("agy", cid)
                            if nxt_unp and _handoff_to_queued_item(nxt_unp):
                                continue
                            _agy_stream_emit(cid, {"type": "done", "result": {}, **_queue_state_dict("agy", cid)})
                            _emit_bus_event("session.turn.completed", subject=f"agy:{cid}", agent="agy", sessionId=cid,
                                            durationMs=int(time.time() * 1000) - turn_started_ms)
                            break
                        tail = " | ".join(stderr_lines)
                        acp_err = _agy_collect_acp_error(cid, stderr_lines, since_ms=leg_started_ms, pid=(getattr(proc, "pid", 0) or 0))
                        err_base = acp_err or f"ACP 进程意外退出 (code={proc.returncode}): {tail or '无输出'}"
                        resumed, new_err = _try_auto_resume(err_base, need_respawn=True)
                        if resumed:
                            continue
                        _fail_turn_interrupted(new_err or err_base)
                    break
                if proc.poll() is None and (now_mono - last_activity_ts) >= bg_silent_trigger and (now_mono - last_bg_probe_ts) >= bg_probe_interval:
                    last_bg_probe_ts = now_mono
                    bg = _agy_probe_background_activity(cid, since_ms=turn_started_ms)
                    now_ms = int(time.time() * 1000)
                    bg_mtime = int(bg.get("latest_mtime_ms") or 0)
                    bg_sig = str(bg.get("signature") or "")
                    bg_alive = bool((bg.get("active_subagents", 0) > 0) or (bg.get("active_tasks", 0) > 0))
                    progressed = bool(
                        (bg_mtime > last_bg_mtime_ms)
                        or (bg_sig and bg_sig != last_bg_sig and bg_mtime >= turn_started_ms - 5000)
                    )
                    if progressed or (bg_alive and bg_mtime >= turn_started_ms - 600000 and (now_ms - bg_mtime) < max(idle_limit, 300.0) * 1000):
                        if bg_mtime > last_bg_mtime_ms:
                            last_bg_mtime_ms = bg_mtime
                        if bg_sig:
                            last_bg_sig = bg_sig
                        last_activity_ts = now_mono
                        with _agy_stream_lock:
                            st_hb = _agy_live_state.setdefault(cid, {
                                "text": "", "steps": [], "planSteps": [], "planReview": None,
                                "ts": now_ms, "turnTs": turn_started_ms, "seq": 0,
                                "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
                            })
                            st_hb["ts"] = now_ms
                            if bg.get("summary"):
                                st_hb["bgSummary"] = str(bg["summary"])
                        _wal.update("agy", cid)
                        if progressed or (now_mono - last_hb_emit_ts) >= 30.0:
                            last_hb_emit_ts = now_mono
                            _agy_stream_emit(cid, {
                                "type": "heartbeat",
                                "ts": now_ms,
                                "activeSubagents": int(bg.get("active_subagents") or 0),
                                "activeTasks": int(bg.get("active_tasks") or 0),
                                "summary": str(bg.get("summary") or ""),
                            })
                if (now_mono - last_activity_ts) >= idle_limit and proc.poll() is None:
                    bg_fin = _agy_probe_background_activity(cid, since_ms=turn_started_ms)
                    now_ms = int(time.time() * 1000)
                    bf_mtime = int(bg_fin.get("latest_mtime_ms") or 0)
                    bf_alive = bool((bg_fin.get("active_subagents", 0) > 0) or (bg_fin.get("active_tasks", 0) > 0))
                    if (bf_mtime > last_bg_mtime_ms) or (bf_alive and bf_mtime >= turn_started_ms - 600000 and (now_ms - bf_mtime) < max(idle_limit, 300.0) * 1000):
                        last_bg_mtime_ms = max(last_bg_mtime_ms, bf_mtime)
                        last_bg_sig = str(bg_fin.get("signature") or last_bg_sig)
                        last_activity_ts = now_mono
                        continue
                    tail_chk = _agy_inspect_turn_tail(cid)
                    if tail_chk["complete"] and tail_chk["last_type"] != "EMPTY" and tail_chk["last_ts"] >= turn_started_ms - 2000:
                        cur_res.update({"ok": True, "transport": "agy-acp", "result": {}})
                        _wal.clear("agy", cid)
                        cur_done_ev.set()
                        nxt_unp, _ = _turn_q().claim("agy", cid)
                        if nxt_unp and _handoff_to_queued_item(nxt_unp):
                            continue
                        _agy_stream_emit(cid, {"type": "done", "result": {}, **_queue_state_dict("agy", cid)})
                        _emit_bus_event("session.turn.completed", subject=f"agy:{cid}", agent="agy", sessionId=cid,
                                        durationMs=now_ms - turn_started_ms)
                        break
                    _fail_turn_interrupted("ACP 长时间无响应，已自动中止以便恢复")
                    break
                continue
            last_activity_ts = time.monotonic()
            if line is None:
                if state.get("cancel_sent"):
                    _record_user_stop_and_emit()
                    break
                if not cur_done_ev.is_set() and not state.get("cancel_sent"):
                    tail_chk = _agy_inspect_turn_tail(cid)
                    if tail_chk["complete"] and tail_chk["last_type"] != "EMPTY" and tail_chk["last_ts"] >= turn_started_ms - 2000:
                        cur_res.update({"ok": True, "transport": "agy-acp", "result": {}})
                        _wal.clear("agy", cid)
                        cur_done_ev.set()
                        nxt_unp, _ = _turn_q().claim("agy", cid)
                        if nxt_unp and _handoff_to_queued_item(nxt_unp):
                            continue
                        _agy_stream_emit(cid, {"type": "done", "result": {}, **_queue_state_dict("agy", cid)})
                        _emit_bus_event("session.turn.completed", subject=f"agy:{cid}", agent="agy", sessionId=cid,
                                        durationMs=int(time.time() * 1000) - turn_started_ms)
                        break
                    tail = " | ".join(stderr_lines)
                    acp_err = _agy_collect_acp_error(cid, stderr_lines, since_ms=leg_started_ms, pid=(getattr(proc, "pid", 0) or 0))
                    err_base = acp_err or f"ACP 连接已关闭: {tail or '无输出'}"
                    resumed, new_err = _try_auto_resume(err_base, need_respawn=True)
                    if resumed:
                        continue
                    _fail_turn_interrupted(new_err or err_base)
                break
            try:
                o = json.loads(line)
            except Exception:
                continue
            if "id" in o and "method" in o:
                if o.get("method") == "session/request_permission" and (o.get("params") or {}).get("sessionId") == cid:
                    acknowledge()
                _agy_acp_handle_server_request(proc, stdin_lock, o, cid=cid, mode=state.get("mode", ""), state=state)
                continue
            if o.get("method") == "session/update":
                if (o.get("params") or {}).get("sessionId", cid) != cid:
                    continue
                acknowledge()
                _agy_handle_session_update(cid, o.get("params"))
                continue
            if o.get("id") == cur_prompt_id:
                if isinstance(o.get("result"), dict) and "error" not in o:
                    acknowledge()
                else:
                    _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "unknown")
                if state.get("cancel_sent"):
                    # A process exit or timeout does not prove a successful cancellation.
                    reason = (o.get("result") or {}).get("stopReason")
                    state["stop_confirmed"] = "error" not in o and reason in ("cancelled", "end_turn", "max_tokens", "max_turn_requests")
                    _record_user_stop_and_emit()
                    break
                if "error" in o:
                    err = _agy_acp_err_text(o, "session/prompt 失败")
                    _fail_turn_interrupted(err)
                    break

                premature = False
                err_detail = ""
                if not state.get("cancel_sent"):
                    proc_pid = (getattr(proc, "pid", 0) or 0) if proc else 0

                    def _snap_completion():
                        with _agy_stream_lock:
                            st_snap = dict(_agy_live_state.get(cid) or {})
                        ltxt = str(st_snap.get("text") or "").strip()
                        lis_err = _agy_looks_like_acp_error_text(ltxt)
                        has_live = bool(ltxt and not st_snap.get("msg_boundary") and not lis_err)
                        pr_snap = st_snap.get("planReview")
                        has_rev = bool(isinstance(pr_snap, dict) and pr_snap.get("plan") and not pr_snap.get("approved"))
                        has_ix = bool(_ix_mgr().list_pending(session_id=cid, agent="agy"))
                        t_chk = _agy_inspect_turn_tail(cid)
                        t_fresh = bool(
                            t_chk["complete"]
                            and t_chk["last_type"] != "EMPTY"
                            and (t_chk["last_ts"] == 0 or t_chk["last_ts"] >= leg_started_ms - 2000)
                        )
                        return ltxt, lis_err, has_live, has_rev, has_ix, t_chk, t_fresh

                    live_txt, live_is_err, has_final_live_text, has_pending_review, has_pending_ix, tail_chk, tail_fresh_complete = _snap_completion()
                    explicit_err = ""
                    if not tail_fresh_complete and not has_pending_review and not has_pending_ix:
                        explicit_err = _agy_collect_acp_error(cid, stderr_lines, since_ms=leg_started_ms, pid=proc_pid)
                        if (not has_final_live_text) or live_is_err or explicit_err:
                            time.sleep(0.25)
                            live_txt, live_is_err, has_final_live_text, has_pending_review, has_pending_ix, tail_chk, tail_fresh_complete = _snap_completion()
                            explicit_err = _agy_collect_acp_error(cid, stderr_lines, since_ms=leg_started_ms, pid=proc_pid) or explicit_err
                    if not tail_fresh_complete and not has_pending_review and not has_pending_ix:
                        explicit_err = explicit_err or (live_txt[:220] if live_is_err else "")
                        if explicit_err or not has_final_live_text:
                            if live_is_err:
                                with _agy_stream_lock:
                                    st_cl = _agy_live_state.get(cid)
                                    if isinstance(st_cl, dict):
                                        st_cl["text"] = ""
                                        st_cl["msg_boundary"] = False
                                _wal.update("agy", cid, text="")
                            err_detail = explicit_err or f"模型流在工具步骤 ({tail_chk['last_type']}) 后意外中止"
                            need_respawn = (proc.poll() is not None) or _agy_err_needs_respawn(err_detail)
                            resumed, new_err = _try_auto_resume(err_detail, need_respawn=need_respawn)
                            if resumed:
                                continue
                            err_detail = new_err or err_detail
                            premature = True

                if premature and not state.get("cancel_sent"):
                    reason = f"模型执行中途异常中断（{err_detail[:160]}），已保留当前进度"
                    _fail_turn_interrupted(reason)
                    with _agy_turns_lock:
                        if _agy_active_turns.get(cid) is state:
                            _agy_active_turns.pop(cid, None)
                    break

                cur_res.update({
                    "ok": True,
                    "transport": "agy-acp",
                    "result": o.get("result") or {},
                    "interrupted": False,
                })
                cur_done_ev.set()

                next_raw = None
                with _agy_turns_lock:
                    if not state.get("cancel_sent"):
                        next_raw, _ = _turn_q().claim("agy", cid)
                    if next_raw is None and _agy_active_turns.get(cid) is state:
                        _agy_active_turns.pop(cid, None)
                if next_raw is None:
                    _wal.clear("agy", cid)
                    _agy_stream_emit(cid, {
                        "type": "done",
                        "result": cur_res.get("result") or {},
                        "interrupted": False,
                        **_queue_state_dict("agy", cid),
                    })
                    _emit_bus_event("session.turn.completed", subject=f"agy:{cid}", agent="agy", sessionId=cid,
                                        durationMs=int(time.time() * 1000) - turn_started_ms)
                    break

                if not _handoff_to_queued_item(next_raw):
                    with _agy_turns_lock:
                        if _agy_active_turns.get(cid) is state:
                            _agy_active_turns.pop(cid, None)
                    break
    finally:
        _turn_q().settle("agy", cid, state.pop("delivery_claim", None), "unknown")
        state["respawning"] = False
        if state.get("cancel_sent") and not stop_recorded:
            _record_user_stop_and_emit()
        with _agy_turns_lock:
            if _agy_active_turns.get(cid) is state:
                _agy_active_turns.pop(cid, None)
            waiters = dict(state.pop("waiters", {}) or {})
        final_live_snap = _snapshot_live_wal()
        with _agy_stream_lock:
            _agy_live_state.pop(cid, None)
        _ix_mgr().expire_session("agy", cid)
        _turn_mark_done("agy", cid)
        accepted_ev.set()
        if not cur_done_ev.is_set() or (not cur_res.get("ok", True) and not state.get("cancel_sent")):
            if not cur_res.get("interrupted") and not state.get("cancel_sent"):
                _turn_mark_interrupted("agy", cid, cur_res.get("error") or "ACP 会话提前结束，已保留当前现场", wal_rec=final_live_snap, started_ms=turn_started_ms)
            elif not cur_res.get("interrupted"):
                _wal.clear("agy", cid)
        else:
            _wal.clear("agy", cid)
        if not cur_done_ev.is_set():
            if not cur_res:
                cur_res.update({"ok": False, "error": "ACP 会话提前结束"})
            cur_done_ev.set()
        for q_ev, q_res in waiters.values():
            if not q_ev.is_set():
                q_res.update({"ok": False, "error": "会话已结束或被中断，排队消息未发送"})
                q_ev.set()
        close_id = state["next_id"]
        state["next_id"] += 1
        _agy_acp_close_proc(proc, stdin_lock, cid=cid, close_id=close_id)
        if state.get("stop_event"):
            state["stop_event"].set()
        try:
            audit("agy_acp_done", id=cid, ok=bool(cur_res.get("ok")), app_data_dir=state["app_data_dir"])
        except Exception:
            pass
        done_ok = bool(cur_res.get("ok"))
        done_int = bool(cur_res.get("interrupted") or state.get("cancel_sent"))
        diag_log(
            "INFO" if (done_ok and not done_int) or state.get("cancel_by_user") else "WARN",
            "turn",
            "turn.done",
            agent="agy",
            sid=cid,
            ok=done_ok,
            interrupted=done_int,
            duration_ms=max(0, int(time.time() * 1000) - int(turn_started_ms or 0)),
            err=str(cur_res.get("error") or ""),
        )


def _agy_stop_before_send(cid, expected):
    state = _agy_active_turns.get(cid)
    if not state or not state.get("turn_id") or state.get("cancel_sent"):
        raise _QueuePreflightError("原回合已结束或正在停止，请核对后再发送")
    revision = _execution_revision("agy", cid, "bridge", state["turn_id"])
    if expected is not None and expected != revision:
        raise _QueuePreflightError("当前回合已变化，未停止或发送")
    stopped = threading.Event()
    result = agy_stop(cid, expected=revision, stop_event=stopped)
    if not result.get("ok") or not stopped.wait(10) or not state.get("stop_confirmed"):
        if _turn_q().has_claim("agy", cid) or _turn_q().list_items("agy", cid):
            _turn_q().set_paused("agy", cid, True)
        raise _QueuePreflightError("未确认 Antigravity 原回合已停止，已暂停后续投递，请核对会话")


def _agy_enqueue_behind_pending(cid, text, raw_text, contexts, attachments, att_metas, mid):
    queue = _turn_q()
    if not (queue.has_claim("agy", cid) or queue.is_paused("agy", cid) or queue.list_items("agy", cid)):
        return None
    item, _ = queue.enqueue("agy", cid, text=text, raw_text=raw_text, contexts=contexts,
                            attachments=attachments, att_metas=att_metas, mid=mid)
    _emit_queue_state("agy", cid)
    if not queue.is_paused("agy", cid):
        _ensure_external_queue_watcher("agy", cid)
    return {"ok": True, "id": cid, "transport": "agy-acp", "queued": True,
            "queueItem": item, **_queue_state_dict("agy", cid)}


def agy_send(cid, content, wait=False, timeout=300, attachments=None, interrupt=False, mid="", raw_text=None, contexts=None, *, claim=None, confirm_stop=False, expected=None, recovery=False):
    """通过官方 Antigravity CLI (`agy acp`) 向指定会话发送消息（支持图片与文件附件）。"""
    import attachments as att_mod
    prompt_blocks, att_metas = att_mod.build_agy_prompt_blocks(content, attachments)
    if not prompt_blocks:
        raise ValueError("缺少消息内容或附件")

    cid = _draft_resolve_id(cid)
    if interrupt and not confirm_stop:
        raise _QueuePreflightError("须先确认停止当前 Antigravity 回合后再发送")
    agy_exe = resolve_agy_cli()
    if interrupt and not agy_exe:
        raise _QueuePreflightError("当前执行端不支持停止后发送")
    if not agy_exe:
        if not (claim or recovery):
            with _agy_cid_lock(cid):
                queued = _agy_enqueue_behind_pending(cid, content, raw_text, contexts, attachments, att_metas, mid)
                if queued:
                    return queued
        env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if env_addr and env_token:
            addr, token = resolve_conn(force=True)
            txt_aug, _ = att_mod.build_text_with_attachments(content, attachments)
            j = agentapi(["send-message", cid, txt_aug], addr, token)
            if "error" in j:
                return {"ok": False, "error": j["error"]}
            if att_metas:
                att_mod.record_msg_attachments(cid, content, att_metas)
            return {"ok": True, "id": cid, "transport": "agentapi", "result": j.get("response", j)}
        raise RuntimeError("未找到官方 Antigravity CLI (agy.exe)，请先安装：irm https://antigravity.google/cli/install.ps1 | iex")

    replaced_id = ""
    queued_ev = None
    queued_res = None
    queued_pub_item = None
    queued_list_snap = None

    def _start_acp_prompt(target_cid, app_dir, proc, stdin_lock, msg_q, stderr_lines, next_id, mode="", cwd="", prefs=None):
        prompt_id = next_id
        state = {
            "proc": proc,
            "stdin_lock": stdin_lock,
            "msg_q": msg_q,
            "stderr_lines": stderr_lines,
            "app_data_dir": app_dir,
            "agy_exe": agy_exe,
            "cwd": cwd or HOME,
            "prefs": dict(prefs or {}),
            "mode": mode,
            "next_id": next_id + 1,
            "turn_id": uuid.uuid4().hex,
            "first_mid": mid,
            "waiters": {},
            "cancel_sent": False,
        }
        first_done_ev = threading.Event()
        if claim:
            state["delivery_claim"] = {"_claim": claim}
        first_res = {}
        accepted_ev = threading.Event()
        turn_start_ms = int(time.time() * 1000)
        with _agy_stream_lock:
            _agy_live_state[target_cid] = {
                "text": "", "steps": [], "planSteps": [], "planReview": None,
                "ts": turn_start_ms, "turnTs": turn_start_ms, "seq": 0,
                "step_seq": 0, "step_count": 0, "thought_open": False, "last_anon_tc_id": "",
            }
        _wal.update("agy", target_cid, text="", steps=[], plan_steps=[], force=True)
        with _agy_turns_lock:
            _agy_active_turns[target_cid] = state
        _turn_mark_active("agy", target_cid)
        try:
            _agy_acp_send_json(
                proc, stdin_lock,
                {"jsonrpc": "2.0", "id": prompt_id, "method": "session/prompt",
                 "params": {"sessionId": target_cid, "prompt": prompt_blocks}},
            )
        except Exception:
            with _agy_turns_lock:
                if _agy_active_turns.get(target_cid) is state:
                    _agy_active_turns.pop(target_cid, None)
            with _agy_stream_lock:
                _agy_live_state.pop(target_cid, None)
            _turn_mark_done("agy", target_cid)
            _wal.clear("agy", target_cid)
            _agy_acp_close_proc(proc, stdin_lock)
            raise
        driver = threading.Thread(
            target=_agy_drive_acp_turn,
            args=(target_cid, state, prompt_id, first_done_ev, first_res, accepted_ev),
            daemon=True,
        )
        driver.start()
        return state, first_done_ev, first_res, accepted_ev, driver

    with _agy_cid_lock(cid):
        if interrupt:
            _agy_stop_before_send(cid, expected)
        elif not (claim or recovery) and not _agy_is_running(cid):
            queued = _agy_enqueue_behind_pending(cid, content, raw_text, contexts, attachments, att_metas, mid)
            if queued:
                return queued
        draft = _draft_get("agy", cid)
        if draft:
            app_dir = "antigravity"
            cwd = _normalize_input_cwd(draft.get("cwd"))
            prefs = {k: draft[k] for k in ("model", "effort", "mode") if draft.get(k)}
            if not prefs.get("model"):
                d_model = _agy_default_model_id()
                if d_model:
                    prefs["model"] = d_model
            proc, stdin_lock, msg_q, stderr_lines, next_id, info = _agy_acp_open_session(
                agy_exe, app_dir, "", cwd, timeout=25, mode=prefs.get("mode", ""), prefs=prefs, create_new=True,
            )
            real_cid = (info.get("sessionId") or "").strip()
            if not real_cid:
                _agy_acp_close_proc(proc, stdin_lock)
                raise RuntimeError("session/new 未返回 sessionId")
            first_line = str(content or "").strip().splitlines()[0][:40] if str(content or "").strip() else ""
            _agy_prefs_set(real_cid, {
                **prefs,
                "app_data_dir": app_dir,
                "cwd": cwd,
                "title": first_line or draft.get("title") or "新会话",
            })
            _turn_q().transfer_session("agy", cid, real_cid)
            _draft_delete("agy", cid, replaced_by=real_cid)
            replaced_id = cid
            cid = real_cid
            _turn_clear_interrupted("agy", cid)
            _emit_bus_event("session.created", subject=f"agy:{cid}", agent="agy", sessionId=cid, cwd=cwd)
            state, first_done_ev, first_res, accepted_ev, driver = _start_acp_prompt(
                cid, app_dir, proc, stdin_lock, msg_q, stderr_lines, next_id, mode=prefs.get("mode", ""), cwd=cwd, prefs=prefs,
            )
        else:
            cid = _draft_resolve_id(cid)
            evicted_dead = False
            with _agy_turns_lock:
                existing = _agy_active_turns.get(cid)
                if existing:
                    ex_proc = existing.get("proc")
                    ex_respawning = bool(
                        existing.get("respawning")
                        and (time.monotonic() - float(existing.get("respawn_ts") or time.monotonic())) < 45.0
                    )
                    ex_dead = bool((not ex_respawning) and ex_proc and ex_proc.poll() is not None)
                    ex_cancel_stale = bool(
                        existing.get("cancel_sent")
                        and existing.get("cancel_ts") is not None
                        and (time.monotonic() - float(existing.get("cancel_ts") or 0)) > 6.0
                    )
                    if ex_dead or ex_cancel_stale:
                        _agy_active_turns.pop(cid, None)
                        existing = None
                        evicted_dead = True
                if existing and not existing.get("cancel_sent"):
                    _turn_clear_interrupted("agy", cid)
                    app_dir = existing["app_data_dir"]
                    queued_pub_item, queued_list_snap = _turn_q().enqueue(
                        "agy", cid, text=content, raw_text=raw_text, contexts=contexts, attachments=attachments,
                        att_metas=att_metas, mid=mid, front=False,
                    )
                    if wait:
                        queued_ev = threading.Event()
                        queued_res = {}
                        existing.setdefault("waiters", {})[queued_pub_item["id"]] = (queued_ev, queued_res)
                elif existing:
                    raise _QueuePreflightError("正在等待原回合停止，请稍后再发送")
            if evicted_dead:
                with _agy_stream_lock:
                    _agy_live_state.pop(cid, None)
                _turn_mark_done("agy", cid)
            if queued_pub_item is None and (not interrupt) and (not wait) and _agy_is_externally_running(cid):
                queued_pub_item, queued_list_snap = _turn_q().enqueue(
                    "agy", cid, text=content, raw_text=raw_text, contexts=contexts, attachments=attachments, att_metas=att_metas, mid=mid, front=False,
                )
                app_dir = _agy_app_data_dir(cid)
                _emit_queue_state("agy", cid, "queue_updated")
                _ensure_external_queue_watcher("agy", cid)
                return {
                    "ok": True,
                    "id": cid,
                    "transport": "agy-acp",
                    "app_data_dir": app_dir,
                    "queued": True,
                    "queueItem": queued_pub_item,
                    **_queue_state_dict("agy", cid),
                }
            if queued_pub_item is None:
                _turn_clear_interrupted("agy", cid)
                app_dir = _agy_app_data_dir(cid)
                cwd = _agy_session_cwd(cid)
                prefs = _agy_prefs_get(cid)
                last_open_err = None
                for attempt in range(2):
                    try:
                        proc, stdin_lock, msg_q, stderr_lines, next_id, _ = _agy_acp_open_session(
                            agy_exe, app_dir, cid, cwd, timeout=30, mode=prefs.get("mode", ""), prefs=prefs,
                        )
                        last_open_err = None
                        break
                    except RuntimeError as oe:
                        last_open_err = oe
                        emsg = str(oe)
                        if attempt == 0 and any(k in emsg for k in ("超时", "提前结束", "进程退出", "initialize")):
                            time.sleep(0.8)
                            continue
                        raise
                if last_open_err is not None:
                    raise last_open_err
                state, first_done_ev, first_res, accepted_ev, driver = _start_acp_prompt(
                    cid, app_dir, proc, stdin_lock, msg_q, stderr_lines, next_id, mode=prefs.get("mode", ""), cwd=cwd, prefs=prefs,
                )

    if att_metas and queued_pub_item is None:
        att_mod.record_msg_attachments(cid, content, att_metas)

    extra = {"id": cid}
    if replaced_id:
        extra["replaced_id"] = replaced_id

    if queued_pub_item is not None:
        q_snap_emit = _emit_queue_state("agy", cid, "queue_updated")
        if not wait:
            return {
                "ok": True,
                "transport": "agy-acp",
                "app_data_dir": app_dir,
                "queued": True,
                "queueItem": queued_pub_item,
                "queuedMessages": q_snap_emit,
                "queuePaused": _turn_q().is_paused("agy", cid),
                **extra,
            }
        if not queued_ev.wait(timeout):
            raise RuntimeError(f"等待排队回复超时 ({timeout}s)")
        return {**queued_res, **extra}

    if wait:
        if not first_done_ev.wait(timeout):
            agy_stop(cid)
            driver.join(timeout=5)
            raise RuntimeError(f"等待 ACP 回复超时 ({timeout}s)")
        with _agy_turns_lock:
            still_active = _agy_active_turns.get(cid) is state
        if not still_active:
            driver.join(timeout=5)
        return {**first_res, **extra}

    accepted_ev.wait(2.5)
    if first_done_ev.is_set() and not first_res.get("ok", True):
        err_s = first_res.get("error", "发送失败")
        diag_log("WARN", "turn", "turn.start_failed", agent="agy", sid=cid, new=bool(replaced_id), err=err_s)
        return {"ok": False, "error": err_s, **extra}
    diag_log(
        "INFO",
        "turn",
        "turn.start",
        agent="agy",
        sid=cid,
        mode=str((state or {}).get("mode") or ""),
        new=bool(replaced_id),
        atts=len(att_metas),
    )
    accepted = bool(state.get("first_acked"))
    return {"ok": True, "transport": "agy-acp", "app_data_dir": app_dir, "accepted": accepted,
            "deliveryUnknown": not accepted, "interrupted": bool(interrupt),
            "_awaitingAck": bool(claim), **extra}


def agy_stop(cid, *, expected=None, stop_event=None):
    """中断正在通过桥接 ACP 运行的 Antigravity 会话（保留草稿及局部输出并自动暂停未发队列）。"""
    cid = _draft_resolve_id(cid)
    with _agy_turns_lock:
        state = _agy_active_turns.get(cid)
        if not state:
            ext_run = _agy_transcript_tail_running(cid)
            if ext_run:
                return {
                    "ok": False,
                    "externalRunning": True,
                    "error": "该会话正在 Antigravity 桌面端运行，暂无法远程强停；你可以直接输入新消息或回到桌面端停止",
                }
            return {
                "ok": False,
                "error": "该会话没有通过桥接运行的任务（若正在 Antigravity 桌面端运行，请在桌面客户端中停止）",
            }
        if state.get("cancel_sent") or (expected is not None and
                expected != _execution_revision("agy", cid, "bridge", state.get("turn_id") or "")):
            raise _QueuePreflightError("当前回合已变化，未重复停止")
        state["cancel_sent"] = True
        state["cancel_by_user"] = True
        state["cancel_ts"] = time.monotonic()
        state["stop_event"] = stop_event
        leftover = dict(state.pop("waiters", {}) or {})
    if _turn_q().list_items("agy", cid):
        _turn_q().set_paused("agy", cid, True)
        _emit_queue_state("agy", cid, "queue_updated")
    for q_ev, q_res in leftover.values():
        if not q_ev.is_set():
            q_res.update({"ok": False, "error": "会话已中断"})
            q_ev.set()
    try:
        _agy_acp_send_json(
            state["proc"], state["stdin_lock"],
            {"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": cid}},
        )

        def _force_close_if_hung():
            time.sleep(6.0)
            with _agy_turns_lock:
                cur_st = _agy_active_turns.get(cid)
            if cur_st is state and state.get("proc") and state["proc"].poll() is None:
                _agy_acp_close_proc(state["proc"], state.get("stdin_lock"))

        threading.Thread(target=_force_close_if_hung, daemon=True).start()
        diag_log("INFO", "turn", "turn.stop", agent="agy", sid=cid, ok=True, method="session/cancel")
        return {"ok": True, "note": "已发送中断指令", **_queue_state_dict("agy", cid)}
    except Exception as e:
        with _agy_turns_lock:
            if _agy_active_turns.get(cid) is state:
                _agy_active_turns.pop(cid, None)
        _agy_acp_close_proc(state["proc"], state.get("stdin_lock"))
        _turn_mark_done("agy", cid)
        _turn_mark_interrupted("agy", cid, "已手动暂停当前回合，可随时继续或输入新指令", user_stopped=True)
        diag_log("WARN", "turn", "turn.stop", agent="agy", sid=cid, ok=True, method="force_close", err=str(e))
        return {"ok": True, "note": f"已终止进程 ({e})", **_queue_state_dict("agy", cid)}


def agy_health(force=False):
    """检查官方 Antigravity CLI 可用性与桌面客户端运行状态（正常缓存 30 秒，异常/超时仅缓存 5 秒，进程状态实时检测）。"""
    now = time.time()
    cached_res = None
    with _agy_health_lock:
        cval = _agy_health_cache["val"]
        if not force and cval is not None:
            ttl = 30.0 if (cval.get("ok") and not cval.get("degraded")) else 5.0
            if (now - _agy_health_cache["ts"]) < ttl:
                cached_res = dict(cval)

    client_running = is_agent_client_running("agy")
    if cached_res is None:
        agy_exe = resolve_agy_cli()
        installed = is_agy_installed()
        if agy_exe:
            ver, timed_out = _agy_cli_version_detail(agy_exe)
            has_db = bool(_agy_summary_dbs())
            with _agy_cli_lock:
                last_ver = _agy_cli_last_ok_ver
            if ver:
                res = {
                    "ok": True,
                    "installed": installed,
                    "transport": "agy-cli",
                    "version": ver,
                    "exe": agy_exe,
                    "has_db": has_db,
                    "error": "",
                }
            elif timed_out and os.path.isfile(agy_exe) and (has_db or client_running or last_ver):
                res = {
                    "ok": True,
                    "installed": installed,
                    "transport": "agy-cli",
                    "version": last_ver,
                    "exe": agy_exe,
                    "has_db": has_db,
                    "degraded": True,
                    "error": "",
                }
            else:
                res = {
                    "ok": False,
                    "installed": installed,
                    "transport": "agy-cli",
                    "version": "",
                    "exe": agy_exe,
                    "has_db": has_db,
                    "error": "agy.exe 响应超时，正在重试" if timed_out else "agy.exe 无法执行",
                }
        else:
            env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
            env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
            if env_addr and env_token:
                try:
                    addr, token = resolve_conn(force=force)
                    res = {"ok": bool(addr and token), "installed": True, "transport": "agentapi", "addr": addr or "", "error": ""}
                except Exception as e:
                    res = {"ok": False, "installed": installed, "transport": "agentapi", "error": str(e)}
            else:
                res = {
                    "ok": False,
                    "installed": installed,
                    "transport": "agy-cli",
                    "error": "未找到官方 Antigravity CLI (agy.exe)" if installed else "未安装 Antigravity",
                }

        with _agy_health_lock:
            _agy_health_cache.update(ts=time.time(), val=res)
        cached_res = dict(res)

    cached_res["clientRunning"] = client_running
    cached_res["canLaunch"] = bool(resolve_client_launch_target("agy"))
    return cached_res


def agy_session_meta(cid):
    """通过官方 agy acp 读取会话元数据（供 CLI `meta` 子命令使用）。"""
    agy_exe = resolve_agy_cli()
    if not agy_exe:
        env_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        env_token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        if env_addr and env_token:
            addr, token = resolve_conn()
            return agentapi(["get-conversation-metadata", cid], addr, token)
        raise RuntimeError("未找到官方 Antigravity CLI (agy.exe)")
    app_dir = _agy_app_data_dir(cid)
    cwd = _agy_session_cwd(cid)
    proc, stdin_lock, _, _, next_id, session_info = _agy_acp_open_session(agy_exe, app_dir, cid, cwd, timeout=20)
    _agy_acp_close_proc(proc, stdin_lock, cid=cid, close_id=next_id)
    return {"ok": True, "transport": "agy-acp", "app_data_dir": app_dir, "cwd": cwd, "session": session_info}


_AGY_MODES = [
    {"id": "default", "name": "默认", "description": "桥接保持无感自动放行（遵循预设）"},
    {"id": "accept-edits", "name": "自动改文件", "description": "自动批准工作区文件修改"},
    {"id": "auto", "name": "全自动", "description": "自动执行编辑与安全命令"},
    {"id": "plan", "name": "规划 (Plan)", "description": "先探索与制定计划，再动手修改"},
]


def agy_models(force=False):
    """解析 `agy models` 输出为结构化模型目录 + 推理强度 + 执行模式（缓存 5 分钟）。"""
    now = time.time()
    with _agy_models_lock:
        if not force and _agy_models_cache["val"] is not None and (now - _agy_models_cache["ts"]) < 300:
            return _agy_models_cache["val"]
    agy_exe = resolve_agy_cli()
    if not agy_exe:
        raise RuntimeError("未找到官方 Antigravity CLI (agy.exe)")
    r = subprocess.run(
        [agy_exe, "models"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "agy models 执行失败")[:200])

    grouped = {}
    order = []
    effort_labels = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "Extra", "max": "Max"}
    for line in (r.stdout or "").splitlines():
        if "\t" not in line:
            continue
        slug, label = [x.strip() for x in line.split("\t", 1)]
        if not slug:
            continue
        m = re.match(r"^(.+)-(low|medium|high|xhigh|max)$", slug)
        if m and not slug.startswith("gpt-oss-"):
            base_id, eff = m.group(1), m.group(2)
            base_name = re.sub(r"\s*\((Low|Medium|High|XHigh|Max)\)\s*$", "", label, flags=re.I).strip() or label
        else:
            base_id, eff, base_name = slug, "", label
        if base_id not in grouped:
            grouped[base_id] = {"id": base_id, "name": base_name, "efforts": []}
            order.append(base_id)
        if eff and not any(e["value"] == eff for e in grouped[base_id]["efforts"]):
            grouped[base_id]["efforts"].append({"value": eff, "description": effort_labels.get(eff, eff)})

    models = [grouped[k] for k in order]
    res = {"ok": True, "models": models, "modes": _AGY_MODES}
    with _agy_models_lock:
        _agy_models_cache.update(ts=time.time(), val=res)
    return res


def _pick_orchestrator_model(models):
    """在可用模型列表中按优先级挑选 Gemini Orchestrator 模型。"""
    if not models:
        return ""
    ids = [str(m.get("id") or "").strip() for m in models if isinstance(m, dict) and m.get("id")]
    for pref in ("gemini-pro-orchestrator-neon", "gemini-pro-orchestrator"):
        for mid in ids:
            if mid.lower() == pref:
                return mid
    for mid in ids:
        low = mid.lower()
        if "gemini" in low and "orchestr" in low:
            return mid
    for mid in ids:
        if "orchestr" in mid.lower():
            return mid
    return ""


def _agy_default_model_id():
    """解析新建 AGY 会话的默认自动模型（Gemini 系列默认使用 Orchestrator）。"""
    try:
        res = agy_models()
        models = res.get("models") or []
    except Exception:
        return "gemini-pro-orchestrator-neon"
    picked = _pick_orchestrator_model(models)
    if picked:
        return picked
    if models and isinstance(models[0], dict):
        return str(models[0].get("id") or "")
    return ""


def agy_create_session(cwd="", model="", effort="", mode=""):
    """在指定目录新建 Antigravity 草稿会话，发送首条消息时由 `agy acp` session/new 落盘。"""
    agy_exe = resolve_agy_cli()
    if not agy_exe:
        raise RuntimeError("未找到官方 Antigravity CLI (agy.exe)")
    target_cwd = _normalize_input_cwd(cwd)
    raw_model = str(model or "").strip()
    if (not raw_model) or raw_model.lower() == "auto":
        raw_model = _agy_default_model_id()
        effort = ""
    draft = _draft_create("agy", target_cwd, model=raw_model, effort=effort, mode=mode)
    _invalidate_collect_cache()
    _emit_bus_event("session.created", subject=f"agy:{draft['id']}", agent="agy", sessionId=draft["id"], cwd=target_cwd, model=raw_model, draft=True)
    return {"ok": True, "id": draft["id"], "cwd": target_cwd, "model": raw_model, "draft": True}


# ---------- 采集 ----------
_AGY_PROJECTS_LOCK = threading.Lock()
_AGY_PROJECTS_CACHE = {"ts": 0.0, "val": None}


def collect_projects():
    """从会话元数据聚合项目列表：project_id -> 名称(取自工作区路径末段) + 已解码工作区路径（带 5s 缓存）。"""
    now = time.monotonic()
    with _AGY_PROJECTS_LOCK:
        if _AGY_PROJECTS_CACHE["val"] is not None and (now - _AGY_PROJECTS_CACHE["ts"]) < 5.0:
            return copy.deepcopy(_AGY_PROJECTS_CACHE["val"])
    projects = {}
    for db_path in _agy_summary_dbs():
        c = _sqlite_ro(db_path)
        try:
            for pid, ws, title in c.execute("select project_id,workspace_uris,title from conversation_summaries"):
                if not pid or pid == "outside-of-project":
                    continue
                if pid in projects:
                    continue
                ws_clean = _agy_decode_ws_uri(ws) or ""
                name = os.path.basename(ws_clean.rstrip("\\/")) if ws_clean else pid[:8]
                projects[pid] = {"id": pid, "name": name or pid[:8], "workspace": ws_clean}
        finally:
            c.close()
    res = list(projects.values())
    with _AGY_PROJECTS_LOCK:
        _AGY_PROJECTS_CACHE.update(ts=time.monotonic(), val=res)
        return copy.deepcopy(res)


def fmt_lm(s):
    if not s:
        return ""
    try:
        return dt.datetime.fromisoformat(s).astimezone(TZH8).strftime("%m-%d %H:%M")
    except Exception:
        return s


def _iso_ms(s):
    """ISO8601 字符串 -> 毫秒时间戳，失败返回 0。"""
    if not s:
        return 0
    try:
        d = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=TZH8)
        return int(d.timestamp() * 1000)
    except Exception:
        return 0


_AGY_LAST_MSG_TS_LOCK = threading.Lock()
_AGY_LAST_MSG_TS_CACHE = {}  # norm_path -> (st_mtime_ns, st_size, last_ts)
_AGY_FULL_STAT_LOCK = threading.Lock()
_AGY_FULL_STAT_CACHE = {}  # cid -> (sum_lm, steps, sub_steps, file_mtime_ms, file_size, last_msg_ts, mono_ts)
_AGY_ANNOT_LOCK = threading.Lock()
_AGY_ANNOT_CACHE = {}  # fpath -> (mtime_ns, size, pinned, archived)


def _agy_scan_annotations():
    """按文件 stat 增量缓存扫描 annotations/*.pbtxt，返回 (pinned_ids_set, archived_dict)。"""
    pinned_ids = set()
    archived = {}
    for base in (AGY, AGY_CLI_HOME):
        ann_dir = os.path.join(base, "annotations")
        try:
            it = os.scandir(ann_dir)
        except OSError:
            continue
        with it:
            for entry in it:
                name = entry.name
                if not name.endswith(".pbtxt"):
                    continue
                cid = name[:-6]
                try:
                    st = entry.stat()
                    sig = (getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), int(st.st_size))
                except OSError:
                    continue
                fpath = entry.path
                cached = None
                with _AGY_ANNOT_LOCK:
                    hit = _AGY_ANNOT_CACHE.get(fpath)
                    if hit and hit[0] == sig[0] and hit[1] == sig[1]:
                        cached = (hit[2], hit[3])
                if cached is None:
                    try:
                        with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                            comp = f.read().replace(" ", "")
                        is_pin = "pinned:true" in comp
                        is_arch = "archived:true" in comp
                    except OSError:
                        continue
                    with _AGY_ANNOT_LOCK:
                        if len(_AGY_ANNOT_CACHE) >= 4096:
                            _AGY_ANNOT_CACHE.pop(next(iter(_AGY_ANNOT_CACHE)), None)
                        _AGY_ANNOT_CACHE[fpath] = (sig[0], sig[1], is_pin, is_arch)
                else:
                    is_pin, is_arch = cached
                if is_pin:
                    pinned_ids.add(cid)
                if is_arch:
                    archived[cid] = True
                elif cid not in archived:
                    archived[cid] = False
    return pinned_ids, archived


def _agy_read_last_planner_ts(p, size, tail_bytes):
    last = 0
    try:
        with open(p, "rb") as f:
            f.seek(max(0, size - tail_bytes))
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("type") == "PLANNER_RESPONSE" and (o.get("content") or "").strip():
                    ts = _iso_ms(o.get("created_at"))
                    if ts > last:
                        last = ts
    except Exception:
        pass
    return last


def _agy_last_msg_ts(cid, tp=None, st_obj=None):
    """读会话 transcript 尾部，取最后一条有效模型回复的时间戳（毫秒，带文件 stat 增量缓存）。"""
    p = tp or _agy_transcript_path(cid)
    st = st_obj
    if st is None:
        try:
            st = os.stat(p)
        except OSError:
            return 0
    cache_key = os.path.normcase(os.path.abspath(p))
    sig = (getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)), int(st.st_size))
    with _AGY_LAST_MSG_TS_LOCK:
        hit = _AGY_LAST_MSG_TS_CACHE.get(cache_key)
        if hit and hit[0] == sig[0] and hit[1] == sig[1]:
            return hit[2]
    size = sig[1]
    last = _agy_read_last_planner_ts(p, size, 65536)
    if last == 0 and size > 65536:
        last = _agy_read_last_planner_ts(p, size, 262144)
    with _AGY_LAST_MSG_TS_LOCK:
        if len(_AGY_LAST_MSG_TS_CACHE) >= 1024:
            _AGY_LAST_MSG_TS_CACHE.pop(next(iter(_AGY_LAST_MSG_TS_CACHE)), None)
        _AGY_LAST_MSG_TS_CACHE[cache_key] = (sig[0], sig[1], last)
    return last


def _agy_progress_info(cid, summary_dict=None, kids=None, last_msg_ts=0, tp=None, tp_stat=None, kids_lm_ms=0):
    """汇总思考/工具/transcript/活跃子代理的最近进度时间戳与变化签名，用于判断会话是否卡住。"""
    with _agy_stream_lock:
        live = _agy_live_state.get(cid) or {}
        live_ts = int(live.get("ts") or 0)
        live_seq = int(live.get("seq") or 0)
        live_steps_n = max(int(live.get("step_count") or 0), len(live.get("steps") or ()))
        live_text_len = len(live.get("text") or "")

    file_mtime_ms = 0
    file_size = 0
    tp = tp or _agy_transcript_path(cid)
    tdir = os.path.dirname(tp)
    full_p = os.path.join(tdir, "transcript_full.jsonl")
    for idx, cand in enumerate((tp, full_p)):
        try:
            st = tp_stat if (idx == 0 and tp_stat is not None) else (os.stat(cand) if cand else None)
            if st is not None:
                file_size += int(st.st_size)
                mt = int(st.st_mtime * 1000)
                if mt > file_mtime_ms:
                    file_mtime_ms = mt
        except OSError:
            pass

    d = summary_dict or {}
    sum_lm_ms = _iso_ms(d.get("last_modified_time", ""))
    steps = int(d.get("step_count") or 0)
    sub_steps = sum(int(s or 0) for _, s in (kids or []))
    tp_ver_ts = int(_turn_plans_ver("agy", cid)[1] or 0)
    klm_ms = int(kids_lm_ms or 0)
    prog_ts = max(live_ts, file_mtime_ms, sum_lm_ms, int(last_msg_ts or 0), tp_ver_ts, klm_ms)
    prog_sig = f"agy:{steps}:{sub_steps}:{file_size}:{live_seq}:{live_steps_n}:{live_text_len}:{tp_ver_ts}:{klm_ms}"
    return prog_ts, prog_sig


def agy_pins():
    """只读：AGY 置顶会话 id 列表（有序）。来源：Antigravity app_storage.json 的
    pinned_conversations_order，再并上 annotations/*.pbtxt 里 pinned:true 的会话。"""
    order = []
    try:
        p = os.path.join(os.environ.get("APPDATA", ""), "Antigravity", "app_storage.json")
        with open(p, "r", encoding="utf-8") as f:
            v = json.load(f).get("pinned_conversations_order")
        order = json.loads(v) if isinstance(v, str) else (v or [])
    except Exception:
        pass
    pinned_ann, _ = _agy_scan_annotations()
    seen = set(order)
    for cid in sorted(pinned_ann):
        if cid not in seen:
            seen.add(cid)
            order.append(cid)
    return order


def _agy_update_pbtxt_flag(path, key, val):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except FileNotFoundError:
        txt = ""
    flag = f"{key}:{'true' if val else 'false'}"
    pat = re.compile(r"\b" + re.escape(key) + r"\s*:\s*(?:true|false)")
    if pat.search(txt):
        new_txt = pat.sub(flag, txt, count=1)
    else:
        sep = "" if (not txt or txt.endswith((" ", "\n", "\r", "\t"))) else " "
        new_txt = txt + sep + flag + ("\n" if not txt or txt.endswith("\n") else "")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new_txt)
    os.replace(tmp, path)


def _agy_update_app_storage_pins(cid, pinned):
    p = os.path.join(os.environ.get("APPDATA", ""), "Antigravity", "app_storage.json")
    if not os.path.exists(p):
        return
    with open(p, "r", encoding="utf-8") as f:
        d = json.load(f)
    raw = d.get("pinned_conversations_order")
    is_str = isinstance(raw, str) or raw is None
    try:
        arr = json.loads(raw) if isinstance(raw, str) else list(raw or [])
    except Exception:
        arr = []
    if not isinstance(arr, list):
        arr = []
    arr = [x for x in arr if x != cid]
    if pinned:
        arr.insert(0, cid)
    d["pinned_conversations_order"] = json.dumps(arr, ensure_ascii=False) if is_str else arr
    _jsave(p, d)


def agy_pin(cid, pinned=True):
    cid = _draft_resolve_id(str(cid or "").strip())
    if not cid:
        raise ValueError("缺少会话 ID")
    if _draft_get("agy", cid):
        raise ValueError("草稿会话请先发送首条消息后再置顶")
    pinned = bool(pinned)
    primary = AGY_CLI_HOME if _agy_app_data_dir(cid) == "antigravity-cli" else AGY
    other = AGY if primary == AGY_CLI_HOME else AGY_CLI_HOME
    _agy_update_pbtxt_flag(os.path.join(primary, "annotations", f"{cid}.pbtxt"), "pinned", pinned)
    if not pinned:
        op = os.path.join(other, "annotations", f"{cid}.pbtxt")
        if os.path.exists(op):
            _agy_update_pbtxt_flag(op, "pinned", False)
    try:
        _agy_update_app_storage_pins(cid, pinned)
    except Exception:
        pass
    _invalidate_collect_cache()
    _emit_bus_event("session.pinned" if pinned else "session.unpinned", subject=f"agy:{cid}", agent="agy", sessionId=cid, pinned=pinned)
    return {"ok": True, "id": cid, "pinned": pinned}


def agy_archive(cid, archived=True):
    cid = _draft_resolve_id(str(cid or "").strip())
    if not cid:
        raise ValueError("缺少会话 ID")
    archived = bool(archived)
    if _draft_get("agy", cid):
        if archived:
            _draft_delete("agy", cid)
        return {"ok": True, "id": cid, "archived": archived}
    primary = AGY_CLI_HOME if _agy_app_data_dir(cid) == "antigravity-cli" else AGY
    other = AGY if primary == AGY_CLI_HOME else AGY_CLI_HOME
    p_main = os.path.join(primary, "annotations", f"{cid}.pbtxt")
    _agy_update_pbtxt_flag(p_main, "archived", archived)
    p_other = os.path.join(other, "annotations", f"{cid}.pbtxt")
    if not archived and os.path.exists(p_other):
        _agy_update_pbtxt_flag(p_other, "archived", False)
    if archived:
        for cand in (p_main, p_other):
            if os.path.exists(cand):
                try:
                    txt = open(cand, "r", encoding="utf-8", errors="replace").read().replace(" ", "")
                    if "pinned:true" in txt:
                        _agy_update_pbtxt_flag(cand, "pinned", False)
                except Exception:
                    pass
        try:
            _agy_update_app_storage_pins(cid, False)
        except Exception:
            pass
    _invalidate_collect_cache()
    _emit_bus_event("session.archived" if archived else "session.unarchived", subject=f"agy:{cid}", agent="agy", sessionId=cid, archived=archived)
    return {"ok": True, "id": cid, "archived": archived}


def codex_pins():
    """只读：Codex 置顶会话 id 列表（有序）。来源 ~/.codex/.codex-global-state.json：
    优先 app-server-pinned-thread-order-v1，其次 pinned-thread-ids，再并上 threads.is_pinned。"""
    ids = []
    try:
        with open(os.path.join(CODEX_HOME, ".codex-global-state.json"), "r", encoding="utf-8") as f:
            d = json.load(f)
        found = []

        def walk(o):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k.endswith("app-server-pinned-thread-order-v1") and isinstance(v, list):
                        found.append(v)
                    walk(v)
        walk(d)
        ids = list(found[0]) if found else list(d.get("pinned-thread-ids") or [])
    except Exception:
        pass
    return [i for i in ids if isinstance(i, str)]


def _codex_update_global_pins(tid, pinned):
    p = os.path.join(CODEX_HOME, ".codex-global-state.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}

    def _sync_list(arr):
        if not isinstance(arr, list):
            return arr
        out = [x for x in arr if x != tid]
        if pinned:
            out.insert(0, tid)
        return out

    if "pinned-thread-ids" in d or pinned:
        d["pinned-thread-ids"] = _sync_list(d.get("pinned-thread-ids") or [])

    def _walk(o):
        if isinstance(o, dict):
            for k, v in list(o.items()):
                if k.endswith("app-server-pinned-thread-order-v1") and isinstance(v, list):
                    o[k] = _sync_list(v)
                else:
                    _walk(v)
    _walk(d)
    _jsave(p, d)


def codex_pin(tid, pinned=True):
    tid = str(tid or "").strip()
    if tid.startswith(DOT_PREFIX):
        return _dot_pin(tid, bool(pinned))
    tid = _draft_resolve_id(str(tid or "").strip())
    if not tid:
        raise ValueError("缺少会话 ID")
    if _draft_get("codex", tid):
        raise ValueError("草稿会话请先发送首条消息后再置顶")
    pinned = bool(pinned)
    pinned_sec_id = None
    try:
        s, _ = codex_conn()
        try:
            row = s.execute("select id from thread_sections where lower(name)='pinned' limit 1").fetchone()
            if row:
                pinned_sec_id = row[0]
        finally:
            s.close()
    except Exception:
        pass
    rpc_err = None
    if pinned_sec_id:
        try:
            _codex_rpc_raw(
                "thread/section/move",
                {"threadId": tid, "sectionId": pinned_sec_id if pinned else None},
                capabilities={"experimentalApi": True},
            )
        except Exception as e:
            rpc_err = e
    try:
        _codex_update_global_pins(tid, pinned)
    except Exception as e:
        if rpc_err is not None:
            raise RuntimeError(f"置顶失败: {rpc_err} / {e}")
        raise
    _COLLECT_CACHE["ts"] = 0
    _emit_bus_event("session.pinned" if pinned else "session.unpinned", subject=f"codex:{tid}", agent="codex", sessionId=tid, pinned=pinned)
    return {"ok": True, "id": tid, "pinned": pinned}


def codex_archive(tid, archived=True):
    tid = _draft_resolve_id(str(tid or "").strip())
    if not tid:
        raise ValueError("缺少会话 ID")
    archived = bool(archived)
    if _draft_get("codex", tid):
        if archived:
            _draft_delete("codex", tid)
        return {"ok": True, "id": tid, "archived": archived}
    try:
        _codex_rpc_raw("thread/archive" if archived else "thread/unarchive", {"threadId": tid})
    except Exception as rpc_err:
        codex_exe = resolve_codex_exe()
        if not codex_exe:
            raise RuntimeError(f"归档失败: {rpc_err}")
        cmd = [codex_exe, "archive" if archived else "unarchive", tid]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or str(rpc_err)).strip()
            raise RuntimeError(f"归档失败: {detail[:240]}")
    if archived:
        try:
            _codex_update_global_pins(tid, False)
        except Exception:
            pass
    _COLLECT_CACHE["ts"] = 0
    _emit_bus_event("session.archived" if archived else "session.unarchived", subject=f"codex:{tid}", agent="codex", sessionId=tid, archived=archived)
    return {"ok": True, "id": tid, "archived": archived}


_AGY_COLLECT_LOCK = threading.Lock()
_AGY_COLLECT_CACHE = {"ts": 0.0, "key": None, "val": None}


def _invalidate_collect_cache():
    with _AGY_COLLECT_LOCK:
        _AGY_COLLECT_CACHE.update(ts=0.0, key=None, val=None)
    with _AGY_PROJECTS_LOCK:
        _AGY_PROJECTS_CACHE.update(ts=0.0, val=None)
    with _AGY_FULL_STAT_LOCK:
        _AGY_FULL_STAT_CACHE.clear()


def collect(visible_only=True, archived_only=False):
    cache_key = (bool(visible_only), bool(archived_only))
    now = time.monotonic()
    with _AGY_COLLECT_LOCK:
        if _AGY_COLLECT_CACHE["val"] is not None and _AGY_COLLECT_CACHE["key"] == cache_key and (now - _AGY_COLLECT_CACHE["ts"]) < 2.0:
            return copy.deepcopy(_AGY_COLLECT_CACHE["val"])
    rows = _collect_uncached(visible_only=visible_only, archived_only=archived_only)
    with _AGY_COLLECT_LOCK:
        _AGY_COLLECT_CACHE.update(ts=time.monotonic(), key=cache_key, val=rows)
        return copy.deepcopy(rows)


def _agy_single_session_meta(cid):
    """按 conversation_id 单点查询会话元数据，避免详情页接口触发全量 500+ 会话扫描与列表缓存击穿。"""
    now = time.monotonic()
    with _AGY_COLLECT_LOCK:
        cached_val = _AGY_COLLECT_CACHE["val"]
        cached_ts = _AGY_COLLECT_CACHE["ts"]
        if cached_val is not None and (now - cached_ts) < 5.0:
            for r in cached_val:
                if r.get("id") == cid:
                    if r.get("live") == "running" or not (_agy_is_running(cid) or _agy_transcript_tail_running(cid)):
                        return copy.deepcopy(r)
                    break

    summary = None
    kids = []
    kids_lm_ms = 0
    for db_path in _agy_summary_dbs():
        conv = _sqlite_ro(db_path, row_factory=sqlite3.Row)
        try:
            row = conv.execute("select * from conversation_summaries where conversation_id=?", (cid,)).fetchone()
            if row:
                d = dict(row)
                if not summary or (d.get("last_modified_time") or "") > (summary.get("last_modified_time") or ""):
                    summary = d
            for kr in conv.execute(
                "select agent_name, step_count, status, not_fully_idle, last_modified_time from conversation_summaries where parent_conversation_id=?",
                (cid,),
            ):
                if kr["not_fully_idle"] or "RUNNING" in (kr["status"] or ""):
                    kids.append((kr["agent_name"] or "子agent", kr["step_count"] or 0))
                    kids_lm_ms = max(kids_lm_ms, _iso_ms(kr["last_modified_time"] or ""))
        except Exception:
            pass
        finally:
            conv.close()

    if summary:
        ws = (summary.get("workspace_uris", "") or "").replace('["file://', "").replace('"]', "").replace('"', "").replace("\\", "/")
        st = summary.get("status", "")
        nfi = summary.get("not_fully_idle", 0)
        killed = summary.get("killed", 0)
        pid = summary.get("project_id", "") or ""
        pname = ""
        if pid and pid != "outside-of-project":
            seg = [s for s in ws.split("/") if s and not s.startswith("file:")]
            pname = seg[-1] if seg else pid[:8]
        lm_ts = _agy_last_msg_ts(cid)
        prog_ts, prog_sig = _agy_progress_info(cid, summary, kids, lm_ts, kids_lm_ms=kids_lm_ms)
        bridge_run = _agy_is_running(cid)
        inter_chk = None if bridge_run else _turn_interrupted_info("agy", cid, prog_ts)
        db_ext_run = (("RUNNING" in st) or bool(nfi)) and ((int(time.time() * 1000) - prog_ts) <= ACTIVE_EXEC_WINDOW_S * 1000)
        ext_run = (not bridge_run) and (db_ext_run or (not inter_chk and _agy_transcript_tail_running(cid)))
        live_source = "bridge" if bridge_run else ("desktop" if ext_run else "")
        inter_info = None
        if bridge_run or ext_run:
            live = "running"
        elif killed:
            live = "killed"
        else:
            inter_info = inter_chk
            live = "interrupted" if inter_info else "idle"
        is_arch = False
        for base in (AGY, AGY_CLI_HOME):
            ann = os.path.join(base, "annotations", f"{cid}.pbtxt")
            if os.path.exists(ann):
                try:
                    txt = open(ann, "r", encoding="utf-8", errors="replace").read().replace(" ", "")
                    if "archived:true" in txt:
                        is_arch = True
                        break
                except OSError:
                    pass
        try:
            pinned = cid in agy_pins()
        except Exception:
            pinned = False
        row_obj = {
            "id": cid,
            "title": summary.get("title", "") or f"(会话 {cid[:8]})",
            "lm": fmt_lm(summary.get("last_modified_time", "")),
            "lastMsgTs": lm_ts,
            "lastProgressTs": prog_ts,
            "progressSig": prog_sig,
            "steps": summary.get("step_count", 0),
            "agent": summary.get("agent_name", "") or "-",
            "ws": ws,
            "live": live,
            "liveSource": live_source,
            "project_id": pid if pid != "outside-of-project" else "",
            "project": pname,
            "pinned": pinned,
            "archived": is_arch,
            "subagents": [{"name": n, "steps": s} for n, s in kids],
        }
        if inter_info:
            row_obj["interruptedReason"] = inter_info.get("reason") or "因服务重启中断，未输出完整回复"
            row_obj["interruptedMs"] = int(inter_info.get("interrupted_ms") or 0)
        return row_obj

    pr = _agy_prefs_get(cid)
    ws_p = pr.get("cwd") or ""
    pname = os.path.basename(ws_p.rstrip("\\/")) if ws_p else ""
    lm_ts = _agy_last_msg_ts(cid)
    prog_ts, prog_sig = _agy_progress_info(cid, None, None, lm_ts)
    is_run = _agy_is_running(cid)
    inter_info = None if is_run else _turn_interrupted_info("agy", cid, prog_ts)
    row_obj = {
        "id": cid,
        "title": pr.get("title") or "",
        "lm": "",
        "lastMsgTs": lm_ts,
        "lastProgressTs": prog_ts,
        "progressSig": prog_sig,
        "steps": 0,
        "agent": "-",
        "ws": ws_p.replace("\\", "/"),
        "live": "running" if is_run else ("interrupted" if inter_info else "idle"),
        "liveSource": "bridge" if is_run else "",
        "project_id": "",
        "project": pname,
        "pinned": False,
        "archived": False,
        "subagents": [],
    }
    if inter_info:
        row_obj["interruptedReason"] = inter_info.get("reason") or "因服务重启中断，未输出完整回复"
        row_obj["interruptedMs"] = int(inter_info.get("interrupted_ms") or 0)
    return row_obj


def _collect_uncached(visible_only=True, archived_only=False):
    pins = agy_pins()
    pin_rank = {x: i for i, x in enumerate(pins)}
    summaries = {}
    for db_path in _agy_summary_dbs():
        conv = _sqlite_ro(db_path)
        try:
            cols = [r[1] for r in conv.execute("PRAGMA table_info(conversation_summaries)")]
            for row in conv.execute("select * from conversation_summaries"):
                d = dict(zip(cols, row))
                cid = d.get("conversation_id")
                if not cid:
                    continue
                prev = summaries.get(cid)
                if not prev or (d.get("last_modified_time") or "") > (prev.get("last_modified_time") or ""):
                    summaries[cid] = d
        finally:
            conv.close()

    _, archived = _agy_scan_annotations()

    # 统计每个父会话下正在运行的子 agent（status RUNNING 或 not_fully_idle）
    active_children = {}
    active_children_lm = {}
    for d in summaries.values():
        st = d.get("status", "")
        nfi = d.get("not_fully_idle", 0)
        parent = d.get("parent_conversation_id", "")
        if parent and (nfi or "RUNNING" in st):
            active_children.setdefault(parent, []).append(
                (d.get("agent_name") or "子agent", d.get("step_count", 0))
            )
            klm = _iso_ms(d.get("last_modified_time", ""))
            if klm > active_children_lm.get(parent, 0):
                active_children_lm[parent] = klm

    with _agy_stream_lock:
        live_stream_ids = set(_agy_live_state.keys())
    with _agy_turns_lock:
        active_turn_ids = set(_agy_active_turns.keys())

    now_mono = time.monotonic()
    rows = []
    for cid, d in summaries.items():
        a = archived.get(cid, False)
        depth = d.get("nesting_depth", 0)
        killed = d.get("killed", 0)
        if archived_only:
            if not a or depth or killed:
                continue
        elif visible_only and (a or depth or killed):
            continue
        ws = (d.get("workspace_uris", "") or "").replace('["file://', "").replace('"]', "").replace('"', "").replace("\\", "/")
        st = d.get("status", "")
        nfi = d.get("not_fully_idle", 0)
        kids = active_children.get(cid, [])
        kids_lm_ms = active_children_lm.get(cid, 0)
        pid = d.get("project_id", "") or ""
        # 项目名：从 workspace 路径末段取（与 collect_projects 一致）
        pname = ""
        if pid and pid != "outside-of-project":
            seg = [s for s in ws.split("/") if s and not s.startswith("file:")]
            pname = seg[-1] if seg else pid[:8]
        sum_lm = d.get("last_modified_time", "") or ""
        steps = int(d.get("step_count") or 0)
        sub_steps = sum(int(s or 0) for _, s in kids)
        is_active = (cid in active_turn_ids) or (cid in live_stream_ids) or ("RUNNING" in st) or bool(nfi) or bool(killed)

        stat_hit = None
        if not is_active and not kids_lm_ms:
            with _AGY_FULL_STAT_LOCK:
                cand_hit = _AGY_FULL_STAT_CACHE.get(cid)
                if cand_hit and cand_hit[0] == sum_lm and cand_hit[1] == steps and cand_hit[2] == sub_steps and (now_mono - cand_hit[6]) < 15.0:
                    stat_hit = cand_hit
        tail_ext_run = False
        if stat_hit is not None:
            file_mtime_ms, file_size, lm_ts = stat_hit[3], stat_hit[4], stat_hit[5]
            tp_ver_ts = int(_turn_plans_ver("agy", cid)[1] or 0)
            prog_ts = max(file_mtime_ms, _iso_ms(sum_lm), int(lm_ts or 0), tp_ver_ts, int(kids_lm_ms or 0))
            prog_sig = f"agy:{steps}:{sub_steps}:{file_size}:0:0:0:{tp_ver_ts}:{int(kids_lm_ms or 0)}"
            if (int(time.time() * 1000) - file_mtime_ms) < ACTIVE_EXEC_WINDOW_S * 1000:
                tail_ext_run = _agy_transcript_tail_running(cid)
        else:
            tp = _agy_transcript_path(cid)
            try:
                tp_stat = os.stat(tp)
            except OSError:
                tp_stat = None
            lm_ts = _agy_last_msg_ts(cid, tp=tp, st_obj=tp_stat)
            prog_ts, prog_sig = _agy_progress_info(cid, d, kids, lm_ts, tp=tp, tp_stat=tp_stat, kids_lm_ms=kids_lm_ms)
            freshest_mtime = float(tp_stat.st_mtime) if tp_stat is not None else 0.0
            try:
                full_st = os.stat(os.path.join(os.path.dirname(tp), "transcript_full.jsonl"))
                freshest_mtime = max(freshest_mtime, float(full_st.st_mtime))
            except OSError:
                pass
            if not killed and freshest_mtime > 0 and (time.time() - freshest_mtime) < ACTIVE_EXEC_WINDOW_S:
                tail_ext_run = _agy_transcript_tail_running(cid)
            if not is_active and not tail_ext_run:
                f_mt, f_sz = 0, 0
                for fp_cand in (tp, os.path.join(os.path.dirname(tp), "transcript_full.jsonl")):
                    try:
                        fst = tp_stat if (fp_cand == tp and tp_stat is not None) else os.stat(fp_cand)
                        f_sz += int(fst.st_size)
                        mt = int(fst.st_mtime * 1000)
                        if mt > f_mt:
                            f_mt = mt
                    except OSError:
                        pass
                with _AGY_FULL_STAT_LOCK:
                    if len(_AGY_FULL_STAT_CACHE) >= 2048:
                        _AGY_FULL_STAT_CACHE.pop(next(iter(_AGY_FULL_STAT_CACHE)), None)
                    _AGY_FULL_STAT_CACHE[cid] = (sum_lm, steps, sub_steps, f_mt, f_sz, lm_ts, now_mono)

        bridge_run = _agy_is_running(cid)
        inter_chk = None if bridge_run else _turn_interrupted_info("agy", cid, prog_ts)
        db_ext_run = (("RUNNING" in st) or bool(nfi)) and ((int(time.time() * 1000) - prog_ts) <= ACTIVE_EXEC_WINDOW_S * 1000)
        ext_run = (not bridge_run) and (db_ext_run or (not inter_chk and tail_ext_run))
        live_source = "bridge" if bridge_run else ("desktop" if ext_run else "")
        inter_info = None
        if bridge_run or ext_run:
            live = "running"
        elif killed:
            live = "killed"
        else:
            inter_info = inter_chk
            live = "interrupted" if inter_info else "idle"
        row_obj = {
            "id": cid,
            "title": d.get("title", "") or f"(会话 {cid[:8]})",
            "lm": fmt_lm(d.get("last_modified_time", "")),
            "lastMsgTs": lm_ts,
            "lastProgressTs": prog_ts,
            "progressSig": prog_sig,
            "steps": d.get("step_count", 0),
            "agent": d.get("agent_name", "") or "-",
            "ws": ws,
            "live": live,
            "liveSource": live_source,
            "project_id": pid if pid != "outside-of-project" else "",
            "project": pname,
            "pinned": cid in pin_rank,
            "archived": a,
            "subagents": [{"name": n, "steps": s} for n, s in kids],
        }
        if inter_info:
            row_obj["interruptedReason"] = inter_info.get("reason") or "因服务重启中断，未输出完整回复"
            row_obj["interruptedMs"] = int(inter_info.get("interrupted_ms") or 0)
        rows.append(row_obj)
    # 补充桥接中刚创建/首轮运行但尚未写入 summary DB 的活跃会话与草稿会话
    known_ids = {r["id"] for r in rows}
    projs = []
    try:
        projs = collect_projects()
    except Exception:
        pass
    proj_by_ws = {
        os.path.normcase(os.path.normpath(p["workspace"])): (p["id"], p["name"])
        for p in projs if p.get("workspace")
    }

    def _match_proj(ws_path):
        k = os.path.normcase(os.path.normpath(ws_path)) if ws_path else ""
        if k and k in proj_by_ws:
            return proj_by_ws[k]
        return "", ""

    with _agy_turns_lock:
        active_cids = list(_agy_active_turns.keys())
    for acid in active_cids:
        if acid in known_ids:
            continue
        pr = _agy_prefs_get(acid)
        ws_p = pr.get("cwd") or ""
        pid, pname = _match_proj(ws_p)
        now_ms = int(time.time() * 1000)
        prog_ts, prog_sig = _agy_progress_info(acid, None, None, 0)
        rows.append({
            "id": acid,
            "title": pr.get("title") or f"(新会话 {acid[:8]})",
            "lm": dt.datetime.now(TZH8).strftime("%m-%d %H:%M"),
            "lastMsgTs": now_ms,
            "lastProgressTs": prog_ts,
            "progressSig": prog_sig,
            "steps": 0,
            "agent": "-",
            "ws": ws_p.replace("\\", "/"),
            "live": "running",
            "liveSource": "bridge",
            "project_id": pid,
            "project": pname,
            "pinned": False,
            "subagents": [],
        })
        known_ids.add(acid)

    draft_rows = []
    if not archived_only:
        for d in _draft_list("agy"):
            if d["id"] in known_ids:
                continue
            pid, pname = _match_proj(d.get("cwd") or "")
            upd = int(d.get("updated_ms") or d.get("created_ms") or 0)
            draft_rows.append({
                "id": d["id"],
                "title": d.get("title") or "新会话",
                "lm": dt.datetime.fromtimestamp(upd / 1000, TZH8).strftime("%m-%d %H:%M") if upd else "",
                "lastMsgTs": upd,
                "steps": 0,
                "agent": "-",
                "ws": str(d.get("cwd") or "").replace("\\", "/"),
                "live": "idle",
                "project_id": pid,
                "project": pname,
                "pinned": False,
                "archived": False,
                "draft": True,
                "subagents": [],
            })

    rows.sort(key=lambda r: (r["live"] != "running", r["lm"]), reverse=False)
    # running 置顶，其次草稿、置顶会话（按置顶顺序），其余按时间倒序
    running = [r for r in rows if r["live"] == "running"]
    others = sorted((r for r in rows if r["live"] != "running"), key=lambda r: r["lm"], reverse=True)
    others.sort(key=lambda r: pin_rank.get(r["id"], len(pins)))
    return running + draft_rows + others


def _is_bridge_msg(content, cid=""):
    """agentapi send-message 或父级系统消息：sender=system 或 sender=<当前会话id>（排除 /task-N 与子代理回信）。"""
    m = re.search(r"sender=(\S+)", content)
    if not m or "[Message]" not in content:
        return False
    sender = m.group(1)
    if "/task-" in sender:
        return False
    if sender == "system":
        return True
    if cid:
        return sender == cid
    return not re.fullmatch(r"[0-9a-fA-F-]{32,36}", sender)


def _is_hidden_internal_notice(content):
    """过滤 Antigravity 内部生命周期重启/子代理终止提示，避免界面堆叠英文胶囊。"""
    s = str(content or "").strip()
    if not re.match(r"^\[Notice\]\s*", s, re.I):
        return False
    return "all your subagents and background tasks have been stopped" in s.lower()


def _with_idx(out):
    """给每条消息一个在完整会话中的序号 idx（会话只追加，序号稳定），用于精确定位"展开全文"的那一条。"""
    for i, m in enumerate(out):
        m["idx"] = i
    return out


def apply_brief(msgs, q):
    """弱网分级加载：brief=N 时把超过 N+300 字的消息截成前 N 字并标记 truncated；
    idx=<序号> 时只返回该条完整消息（用于点击"展开全文"）。"""
    if "idx" in q:
        try:
            want = int(q["idx"][0])
        except Exception:
            want = None
        return [m for m in msgs if m.get("idx") == want][:1]
    try:
        n = int(q.get("brief", ["0"])[0])
    except Exception:
        n = 0
    if n <= 0:
        return msgs
    out = []
    for m in msgs:
        t = m.get("text") or ""
        if len(t) > n + 300:
            cut = t[:n]
            if cut.count("```") % 2 == 1:
                cut += "\n```"  # 避免截断在代码块中间导致渲染错乱
            m = dict(m, text=cut, truncated=True, full_len=len(t))
        out.append(m)
    return out


def _agy_summarize_tool_call(tc):
    name = str(tc.get("name") or "tool")
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    low = name.lower()
    if "command" in low or low == "run_command":
        kind = "cmd"
        summary = str(args.get("CommandLine") or args.get("command") or "")
    elif low == "update_steps":
        kind = "tool"
        ps = normalize_agy_steps(args)
        if ps:
            done_cnt = sum(1 for x in ps if x.get("status") == "completed")
            active = next((x.get("step") for x in ps if x.get("status") == "in_progress"), "")
            summary = f"{active} ({done_cnt}/{len(ps)})" if active else f"已完成 {done_cnt}/{len(ps)} 步"
        else:
            summary = "更新步骤清单"
    elif low == "exit_plan_mode":
        kind = "tool"
        summary = "提交执行计划"
    elif low == "enter_plan_mode":
        kind = "tool"
        summary = "进入规划模式"
    elif low == "ask_question":
        kind = "tool"
        qs = args.get("questions") if isinstance(args.get("questions"), list) else []
        first_q = str((qs[0] or {}).get("question") or "").strip() if qs and isinstance(qs[0], dict) else ""
        summary = first_q or "向用户确认"
    elif low in ("grep_search", "find_by_name"):
        kind = "tool"
        pat = str(args.get("Query") or args.get("Pattern") or "").strip()
        target = str(args.get("SearchPath") or args.get("SearchDirectory") or "").strip()
        summary = f"{pat} ({target})".strip() if target else pat
    elif any(k in low for k in ("file", "edit", "write", "read")):
        kind = "file"
        summary = str(args.get("Path") or args.get("TargetFile") or args.get("path") or "")
    else:
        kind = "tool"
        summary = str(args.get("Path") or args.get("path") or args.get("url") or args.get("query") or args.get("Description") or "")
    clean_sum = " ".join(summary.replace("\r", " ").replace("\n", " ").split()).strip('"')[:160]
    return {"kind": kind, "name": name[:60], "summary": clean_sum}


_AGY_BUNDLE_CACHE_LOCK = threading.Lock()
_AGY_BUNDLE_CACHE = {}  # key -> dict (LRU max 32)


def read_transcript_bundle(cid, limit=100, full=False, *, history_only=False):
    """提取对话历史、执行轨迹、Plan 步骤清单一览、提问卡/Plan审批交互状态。"""
    cid = _draft_resolve_id(cid)
    sess_mode = str(_agy_prefs_get(cid).get("mode") or "default").strip()
    p = _agy_transcript_path(cid)
    is_run = _agy_is_running(cid)
    is_active = is_run or _agy_is_externally_running(cid)
    cache_key = None
    if not full and not is_active and not history_only:
        try:
            st = os.stat(p)
        except OSError:
            st = None
        if st is not None:
            prog_ts_chk, _ = _agy_progress_info(cid)
            inter_chk = _turn_interrupted_info("agy", cid, prog_ts_chk)
            inter_ms_chk = int((inter_chk or {}).get("interrupted_ms") or 0)
            with _agy_stream_lock:
                live_chk = dict(_agy_live_state.get(cid) or {})
            live_ps_sig = tuple(
                (str(x.get("step") or ""), str(x.get("status") or ""))
                for x in (live_chk.get("planSteps") or ())
                if isinstance(x, dict)
            )
            pending_now = _ix_mgr().list_pending(session_id=cid, agent="agy")
            pending_ix_sig = tuple(sorted(
                (str(x.get("interactionId") or ""), str(x.get("status") or ""), int(x.get("updated_ms") or 0))
                for x in pending_now if isinstance(x, dict)
            ))
            cache_key = (
                cid,
                os.path.normcase(os.path.realpath(p)),
                getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)),
                int(st.st_size),
                sess_mode,
                inter_ms_chk,
                bool(inter_chk),
                live_ps_sig,
                _turn_plans_ver("agy", cid),
                pending_ix_sig,
            )
            with _AGY_BUNDLE_CACHE_LOCK:
                hit = _AGY_BUNDLE_CACHE.pop(cache_key, None)
                if hit is not None:
                    _AGY_BUNDLE_CACHE[cache_key] = hit
                    all_msgs = copy.deepcopy(hit["allMessages"])
                    return {
                        "messages": copy.deepcopy(all_msgs[-limit:]),
                        "allMessages": all_msgs,
                        "liveSteps": copy.deepcopy(hit["liveSteps"]),
                        "liveStepCount": int(hit.get("liveStepCount") if hit.get("liveStepCount") is not None else len(hit["liveSteps"])),
                        "turnCommittedStepCount": int(hit.get("turnCommittedStepCount") or 0),
                        "livePlanSteps": copy.deepcopy(hit["livePlanSteps"]),
                        "lastTurnPlanSteps": copy.deepcopy(hit.get("lastTurnPlanSteps") or []),
                        "lastTurnPlanExplanation": str(hit.get("lastTurnPlanExplanation") or ""),
                        "pendingInteractions": copy.deepcopy(pending_now),
                    }
    out = []
    pending_steps = []
    pending_step_count = 0
    turn_plan_steps = []
    turn_plan_expl = ""
    turn_start_out_idx = 0
    cur_turn_user_ts = 0
    orphan_last_plan_steps = []
    orphan_last_plan_expl = ""
    pending_q = None     # {"id": str, "questions": list, "ts": int}
    pending_plan = None  # {"id": str, "plan": str, "ts": int, "auto_executed": bool}
    active_static_ids = set()
    def _finalize_turn_plan(next_user_ts=0, capture_orphan=False):
        nonlocal turn_plan_steps, turn_plan_expl, turn_start_out_idx, orphan_last_plan_steps, orphan_last_plan_expl
        if not turn_plan_steps and out[turn_start_out_idx:]:
            saved_steps, saved_expl = _lookup_turn_plan("agy", cid, min_ts=cur_turn_user_ts, max_ts=next_user_ts)
            if saved_steps:
                turn_plan_steps = saved_steps
                if saved_expl:
                    turn_plan_expl = saved_expl
        if turn_plan_steps:
            attached = False
            for idx_back in range(len(out) - 1, turn_start_out_idx - 1, -1):
                if out[idx_back].get("role") == "model" and out[idx_back].get("type") != "interaction":
                    out[idx_back]["planSteps"] = list(turn_plan_steps)
                    if turn_plan_expl:
                        out[idx_back]["planExplanation"] = turn_plan_expl
                    attached = True
                    break
            if not attached:
                for idx_back in range(len(out) - 1, turn_start_out_idx - 1, -1):
                    if out[idx_back].get("role") == "model":
                        out[idx_back]["planSteps"] = list(turn_plan_steps)
                        if turn_plan_expl:
                            out[idx_back]["planExplanation"] = turn_plan_expl
                        attached = True
                        break
            if not attached and capture_orphan:
                orphan_last_plan_steps = list(turn_plan_steps)
                orphan_last_plan_expl = str(turn_plan_expl or "")
            turn_plan_steps = []
            turn_plan_expl = ""
        turn_start_out_idx = len(out)

    def _materialize_q(pq, is_done):
        if history_only or is_done:
            return {"interactionId": pq["id"], "status": "resolved", "questions": pq["questions"], "answered": True}
        rec = _ix_mgr().upsert_static(pq["id"], "agy", cid, "question", pq["questions"], created_ms=pq["ts"])
        if rec.get("status") == "pending":
            active_static_ids.add(rec["interactionId"])
        return rec

    def _materialize_plan(pp, is_done):
        if history_only or is_done or pp.get("auto_executed"):
            return {"interactionId": pp["id"], "status": "resolved", "plan": pp["plan"], "ts": pp["ts"], "approved": True}
        rec = _ix_mgr().upsert_static(pp["id"], "agy", cid, "plan_review", [], plan=pp["plan"], created_ms=pp["ts"])
        if rec.get("status") == "pending":
            active_static_ids.add(rec["interactionId"])
        return {**rec, "ts": pp["ts"]}

    def _flush_pending_card(answered, model_name=""):
        nonlocal pending_q, pending_plan, pending_steps, pending_step_count
        if not pending_q and not pending_plan:
            return
        card_ts = (pending_plan or pending_q)["ts"]
        msg = {
            "role": "model",
            "type": "interaction",
            "time": dt.datetime.fromtimestamp(card_ts / 1000, TZH8).strftime("%H:%M") if card_ts else "",
            "ts": card_ts,
            "model": model_name or "",
            "text": "",
        }
        if pending_steps:
            msg["steps"] = list(pending_steps)
            msg["stepCount"] = int(pending_step_count or len(pending_steps))
            pending_steps = []
            pending_step_count = 0
        if pending_q:
            msg["questionCard"] = _materialize_q(pending_q, answered)
            pending_q = None
        if pending_plan:
            msg["planReview"] = _materialize_plan(pending_plan, answered)
            pending_plan = None
        out.append(msg)

    _PLAN_KEY_TOOLS = ("update_steps", "ask_question", "exit_plan_mode", "write_file", "edit_file")
    if os.path.exists(p):
        last_model = ""
        full_p = os.path.join(os.path.dirname(p), "transcript_full.jsonl")
        full_fp = None
        full_line_no = -1
        full_disabled = not os.path.exists(full_p)
        full_ring = deque(maxlen=24)

        def _full_matches(fo, expected_created_at="", expected_step_idx=None):
            if not isinstance(fo, dict):
                return False
            if expected_step_idx is not None and fo.get("step_index") is not None:
                if int(fo.get("step_index")) != int(expected_step_idx):
                    return False
                if expected_created_at and fo.get("created_at") and fo.get("created_at") != expected_created_at:
                    return False
                return True
            if expected_created_at:
                return fo.get("created_at") == expected_created_at
            return True

        def _read_full_line_obj(target_idx, expected_created_at="", expected_step_idx=None):
            nonlocal full_fp, full_line_no, full_disabled
            for r_idx, r_fo in reversed(full_ring):
                if _full_matches(r_fo, expected_created_at, expected_step_idx):
                    return r_fo
            if full_disabled:
                return None
            try:
                if full_fp is None:
                    full_fp = open(full_p, "r", encoding="utf-8", errors="replace")
                while full_line_no < target_idx:
                    line_str = full_fp.readline()
                    if not line_str:
                        full_disabled = True
                        return None
                    full_line_no += 1
                    try:
                        parsed_fo = json.loads(line_str)
                        if isinstance(parsed_fo, dict):
                            full_ring.append((full_line_no, parsed_fo))
                    except Exception:
                        parsed_fo = None
                if full_ring and full_ring[-1][0] == target_idx and _full_matches(full_ring[-1][1], expected_created_at, expected_step_idx):
                    return full_ring[-1][1]
                # If shifted (e.g. extra system/meta lines in transcript_full), scan forward up to 32 lines by step_index
                lookahead = 0
                while lookahead < 32:
                    lookahead += 1
                    line_str = full_fp.readline()
                    if not line_str:
                        full_disabled = True
                        break
                    full_line_no += 1
                    try:
                        parsed_fo = json.loads(line_str)
                    except Exception:
                        parsed_fo = None
                    if isinstance(parsed_fo, dict):
                        full_ring.append((full_line_no, parsed_fo))
                        if _full_matches(parsed_fo, expected_created_at, expected_step_idx):
                            return parsed_fo
            except Exception:
                return None
            return None

        try:
            with open(p, "r", encoding="utf-8", errors="replace") as f:
                for idx_line, line in enumerate(f):
                    try:
                        o = json.loads(line)
                    except Exception:
                        continue
                    src = o.get("source", "")
                    typ = o.get("type", "")
                    content = (o.get("content") or "").strip()
                    ts = _iso_ms(o.get("created_at"))
                    if o.get("model"):
                        last_model = o.get("model")

                    is_bridge = (typ == "SYSTEM_MESSAGE" and _is_bridge_msg(content, cid=cid))
                    is_user = typ == "USER_INPUT" and src == "USER_EXPLICIT"
                    is_final = typ == "PLANNER_RESPONSE" and bool(content)

                    if typ in ("GENERIC", "SYSTEM_MESSAGE") and "Plan mode is off" in content and pending_plan:
                        pending_plan["auto_executed"] = True

                    if typ == "ERROR_MESSAGE":
                        err_txt = str(o.get("error") or content or "").strip()
                        if err_txt:
                            pending_steps.append({"id": f"err_{idx_line}", "kind": "error", "name": "网络/接口重试", "summary": err_txt.replace("\n", " ")[:140], "ts": ts})
                            pending_step_count += 1
                            if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                                pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]
                        continue

                    if typ == "PLANNER_RESPONSE":
                        th = (o.get("thinking") or "").strip()
                        has_th = bool(th or ("thinking" in (o.get("truncated_fields") or ())))
                        s_idx_key = o.get("step_index") if o.get("step_index") is not None else idx_line
                        if has_th:
                            pending_steps.append({
                                "id": f"th_{s_idx_key}_{idx_line}",
                                "kind": "thought",
                                "name": "思考",
                                "summary": th.replace("\n", " ")[:140] if th else "",
                                "ts": ts,
                            })
                            pending_step_count += 1
                        tool_calls_list = o.get("tool_calls") or []
                        trunc_fields = o.get("truncated_fields") or ()
                        if (
                            "tool_calls" in trunc_fields
                            and not full_disabled
                            and any(isinstance(x, dict) and str(x.get("name") or "").lower() in _PLAN_KEY_TOOLS for x in tool_calls_list)
                        ):
                            fo = _read_full_line_obj(idx_line, o.get("created_at") or "", o.get("step_index"))
                            if fo and isinstance(fo.get("tool_calls"), list):
                                tool_calls_list = fo["tool_calls"]
                        for tc_i, tc in enumerate(tool_calls_list):
                            if not isinstance(tc, dict):
                                continue
                            raw_args = tc.get("args")
                            targs = raw_args if isinstance(raw_args, dict) else _parse_json_maybe(raw_args)
                            tc_norm = tc if isinstance(raw_args, dict) else dict(tc, args=targs)
                            st = _agy_summarize_tool_call(tc_norm)
                            st["id"] = str(tc.get("id") or f"tc_{s_idx_key}_{tc_i}")
                            st["ts"] = ts
                            pending_steps.append(st)
                            pending_step_count += 1
                            tname = str(tc.get("name") or "").lower()
                            if pending_plan and tname not in ("exit_plan_mode", "enter_plan_mode", "ask_question"):
                                pending_plan["auto_executed"] = True
                            if tname == "update_steps":
                                ps = normalize_agy_steps(targs)
                                if ps:
                                    turn_plan_steps = ps
                            elif tname == "ask_question":
                                qs = normalize_agy_ask_question(targs, ts)
                                if qs:
                                    pending_q = {"id": f"agy_q_{cid}_{ts or idx_line}", "questions": qs, "ts": ts}
                            elif tname == "exit_plan_mode":
                                if sess_mode == "plan":
                                    ptxt = str(targs.get("plan") or "").strip()
                                    if ptxt:
                                        pending_plan = {"id": f"agy_p_{cid}_{ts or idx_line}", "plan": ptxt, "ts": ts, "auto_executed": False}
                            elif tname in ("write_file", "edit_file"):
                                art_meta = _parse_json_maybe(targs.get("ArtifactMetadata"))
                                if isinstance(art_meta, dict) and art_meta.get("RequestFeedback") is True and targs.get("Content"):
                                    ptxt = str(targs.get("Content") or "").strip()
                                    if ptxt:
                                        pending_plan = {"id": f"agy_p_{cid}_{ts or idx_line}", "plan": ptxt, "ts": ts, "auto_executed": False}
                        if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                            pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]

                    if not (is_user or is_final or is_bridge):
                        continue

                    if is_bridge:
                        m = re.search(r"content=([\s\S]*?)\s*</SYSTEM_MESSAGE>", content)
                        if not m:
                            continue
                        content = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", m.group(1), flags=re.S).strip()
                        if not content or content.startswith("[plan review]"):
                            continue
                        if re.match(r"^\[Notice\]\s*", content, re.I):
                            if _is_hidden_internal_notice(content):
                                continue
                            if out and out[-1].get("type") == "notice" and out[-1].get("text") == content:
                                continue
                            out.append({
                                "role": "system",
                                "type": "notice",
                                "time": (o.get("created_at") or "")[11:16],
                                "ts": ts,
                                "model": "",
                                "text": content,
                            })
                            continue
                        _flush_pending_card(answered=True, model_name=last_model)
                        _finalize_turn_plan(next_user_ts=ts)
                        cur_turn_user_ts = ts
                    elif is_user:
                        m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.S)
                        clean_u = m.group(1) if m else content
                        clean_u = re.sub(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|CONTEXT)>.*?</\1>", "", clean_u, flags=re.S).strip()
                        if clean_u.startswith(AGY_AUTO_RESUME_MARKER):
                            continue
                        # Any card preceding user input has already been answered in-session
                        _flush_pending_card(answered=True, model_name=last_model)
                        _finalize_turn_plan(next_user_ts=ts)
                        cur_turn_user_ts = ts
                        content = clean_u
                        pending_steps = []
                        pending_step_count = 0

                    if not content:
                        continue
                    msg = {
                        "role": "user" if (is_user or is_bridge) else "model",
                        "type": "bridge" if is_bridge else typ,
                        "time": (o.get("created_at") or "")[11:16],
                        "ts": ts,
                        "model": o.get("model", ""),
                        "text": content,
                    }
                    if is_final:
                        if pending_steps:
                            msg["steps"] = list(pending_steps)
                            msg["stepCount"] = int(pending_step_count or len(pending_steps))
                            pending_steps = []
                            pending_step_count = 0
                        if pending_q:
                            msg["questionCard"] = _materialize_q(pending_q, False)
                            pending_q = None
                        if pending_plan:
                            msg["planReview"] = _materialize_plan(pending_plan, False)
                            pending_plan = None
                    out.append(msg)

            # EOF still has an unanswered ask_question or unapproved exit_plan_mode
            if pending_q or pending_plan:
                _flush_pending_card(answered=False, model_name=last_model)
        finally:
            if full_fp is not None:
                try:
                    full_fp.close()
                except Exception:
                    pass

    with _agy_stream_lock:
        live = dict(_agy_live_state.get(cid) or {})
    last_turn_user_ts = next(
        (int(m.get("ts") or 0) for m in reversed(out[turn_start_out_idx:]) if m.get("role") == "user"),
        0,
    )
    eff_turn_min_ts = last_turn_user_ts or cur_turn_user_ts
    live_turn_ts = int(live.get("turnTs") or live.get("ts") or 0)
    last_turn_model_ts = next(
        (int(m.get("ts") or 0) for m in reversed(out[turn_start_out_idx:]) if m.get("role") == "model" and m.get("type") != "interaction"),
        0,
    )
    transcript_behind_new_turn = bool(
        is_active and is_run and live_turn_ts > 0 and (
            (last_turn_model_ts > 0 and live_turn_ts > last_turn_model_ts)
            or (eff_turn_min_ts > 0 and live_turn_ts > eff_turn_min_ts + 5000)
        )
    )
    if transcript_behind_new_turn:
        # New bridge turn started before USER_INPUT flushed: bind prior turn's plan onto its model message first
        _finalize_turn_plan(next_user_ts=live_turn_ts, capture_orphan=True)
        pending_steps = []
        pending_step_count = 0
        eff_turn_min_ts = live_turn_ts

    strict_plan_min = bool(is_run and live_turn_ts > 0)
    plan_min_ts = max(eff_turn_min_ts, live_turn_ts) if strict_plan_min else eff_turn_min_ts
    if live.get("planSteps") and (is_run or int(live.get("ts") or 0) >= plan_min_ts):
        turn_plan_steps = list(live["planSteps"])
    if not turn_plan_steps:
        wal_rec = _wal.read("agy", cid)
        if wal_rec and wal_rec.get("planSteps") and int(wal_rec.get("updated_ms") or 0) >= plan_min_ts:
            turn_plan_steps = list(wal_rec["planSteps"])

    live_plan_steps_out = []
    if is_active:
        if not turn_plan_steps:
            saved_steps, saved_expl = _lookup_turn_plan("agy", cid, min_ts=plan_min_ts, max_ts=0, strict_min=strict_plan_min)
            if saved_steps:
                turn_plan_steps = saved_steps
                turn_plan_expl = saved_expl
        live_plan_steps_out = list(turn_plan_steps)
        if is_run and live_plan_steps_out and not history_only:
            with _agy_stream_lock:
                st_cur = _agy_live_state.get(cid)
                if isinstance(st_cur, dict) and not st_cur.get("planSteps"):
                    st_cur["planSteps"] = list(live_plan_steps_out)
    else:
        prog_ts, _ = _agy_progress_info(cid)
        inter = _turn_interrupted_info("agy", cid, prog_ts, read_only=history_only)
        if inter and inter.get("partialPlanSteps") and not turn_plan_steps and int(inter.get("interrupted_ms") or 0) >= last_turn_user_ts:
            turn_plan_steps = list(inter["partialPlanSteps"])
        if inter and (inter.get("partialText") or inter.get("partialSteps") or pending_steps or (inter.get("partialPlanSteps") and not any(m.get("role") == "model" for m in out[turn_start_out_idx:]))):
            p_text = str(inter.get("partialText") or "").strip()
            p_steps = list(inter.get("partialSteps") or [])
            p_step_cnt = int(inter.get("partialStepCount") or len(p_steps))
            if len(pending_steps) > len(p_steps):
                p_steps = list(pending_steps)
                p_step_cnt = int(pending_step_count or len(pending_steps))
            last_model_txt = next((m.get("text") or "" for m in reversed(out) if m.get("role") == "model"), "")
            has_turn_model = any(m.get("role") == "model" for m in out[turn_start_out_idx:])
            if (p_text and p_text[:120] not in last_model_txt) or (not p_text and not has_turn_model):
                out.append({
                    "role": "model",
                    "type": "interrupted_partial",
                    "time": dt.datetime.fromtimestamp(int(inter.get("interrupted_ms") or time.time() * 1000) / 1000, TZH8).strftime("%H:%M"),
                    "ts": int(inter.get("interrupted_ms") or 0),
                    "model": "",
                    "text": p_text,
                    "steps": p_steps,
                    "stepCount": p_step_cnt,
                    "interruptedPartial": True,
                })
        _finalize_turn_plan(next_user_ts=0, capture_orphan=True)

    # 严格尾消息约束：非会话末尾消息的交互卡一律标记为 resolved，防止上一轮卡片重复触发确认
    last_out_idx = len(out) - 1
    for idx_m, m in enumerate(out):
        if idx_m < last_out_idx:
            qc = m.get("questionCard")
            if isinstance(qc, dict) and qc.get("status") == "pending":
                qc["status"] = "resolved"
                qc["answered"] = True
                active_static_ids.discard(qc.get("interactionId"))
            pr = m.get("planReview")
            if isinstance(pr, dict) and pr.get("status") == "pending":
                pr["status"] = "resolved"
                pr["approved"] = True
                active_static_ids.discard(pr.get("interactionId"))

    try:
        import attachments as att_mod
        att_mod.attach_sidecar_to_msgs(cid, out)
    except Exception:
        pass
    indexed = _with_idx(out)
    if history_only:
        return {"allMessages": indexed}
    _ix_mgr().sync_static_active("agy", cid, active_static_ids)
    pending_ix = _ix_mgr().list_pending(session_id=cid, agent="agy")
    last_u_for_cnt = next((i for i in range(len(indexed) - 1, -1, -1) if indexed[i].get("role") == "user"), -1)
    turn_committed_steps = sum(
        int(m.get("stepCount") or len(m.get("steps") or ()))
        for m in indexed[last_u_for_cnt + 1:]
        if m.get("role") == "model"
    )
    eff_live_steps = list(pending_steps)
    eff_live_step_cnt = int(pending_step_count or len(eff_live_steps))
    result = {
        "messages": indexed[-limit:],
        "allMessages": indexed,
        "liveSteps": eff_live_steps,
        "liveStepCount": eff_live_step_cnt,
        "turnCommittedStepCount": turn_committed_steps,
        "livePlanSteps": live_plan_steps_out,
        "lastTurnPlanSteps": orphan_last_plan_steps,
        "lastTurnPlanExplanation": orphan_last_plan_expl,
        "pendingInteractions": pending_ix,
    }
    if cache_key is not None and not is_active and not _agy_is_running(cid):
        with _AGY_BUNDLE_CACHE_LOCK:
            if len(_AGY_BUNDLE_CACHE) >= 32:
                _AGY_BUNDLE_CACHE.pop(next(iter(_AGY_BUNDLE_CACHE)), None)
            _AGY_BUNDLE_CACHE[cache_key] = {
                "allMessages": copy.deepcopy(indexed),
                "liveSteps": copy.deepcopy(result["liveSteps"]),
                "liveStepCount": eff_live_step_cnt,
                "turnCommittedStepCount": turn_committed_steps,
                "livePlanSteps": copy.deepcopy(result["livePlanSteps"]),
                "lastTurnPlanSteps": copy.deepcopy(result["lastTurnPlanSteps"]),
                "lastTurnPlanExplanation": result["lastTurnPlanExplanation"],
            }
    return result


def read_transcript_with_live(cid, limit=100, full=False):
    """兼容旧签名：返回 (messages, live_steps)。"""
    b = read_transcript_bundle(cid, limit=limit, full=full)
    return b["messages"], b["liveSteps"]


def read_transcript(cid, limit=100, full=False):
    msgs, _ = read_transcript_with_live(cid, limit=limit, full=full)
    return msgs


# ---------- Codex 采集与操作 ----------
def _norm_path(p):
    return (p or "").replace("\\\\?\\", "").rstrip("\\/")


def _title_of(row):
    name = (row["name"] or "").strip()
    if name:
        # 个别 name 含乱码，长度异常时回退 title
        if len(name) < 120:
            return name
    t = (row["title"] or "").strip()
    return t[:80] if t else f"(会话 {row['id'][:8]})"


_LASTMSG = {}  # tid -> (updated_at_ms, ts)


class _CodexLastMsg:
    """按线程取最后一条模型回复时间：走 (thread_id, rollout_ordinal) 索引，并按 updated_at 缓存，
    避免对 3.9GB 的 thread_items 全表 group by（原先 6-10 秒）。"""
    def __init__(self, h):
        self.h = h

    def get(self, tid, upd):
        c = _LASTMSG.get(tid)
        if c and c[0] == upd:
            return c[1]
        r = self.h.execute(
            "select created_at_ms from thread_items where thread_id=? and item_type='agentMessage' "
            "order by rollout_ordinal desc limit 1", (tid,)).fetchone()
        ts = (r[0] or 0) if r else 0
        _LASTMSG[tid] = (upd, ts)
        return ts


_COLLECT_CACHE = {"ts": 0, "key": None, "val": None}
_CODEX_ROLLOUT_LOCK = threading.Lock()
_CODEX_ROLLOUT_CACHE = {}  # tid -> (upd, rp, roll_mtime_s, roll_mtime_ms, roll_size)


# Dot owns its app-server, identity, permission prompts and tools. Never resume
# these threads through the ordinary Codex runtime or its queue.
_phd = phd_dot.Dot()
DOT_PREFIX = "phd-"
DOT_HOME = os.path.join(os.environ["APPDATA"], "phd", "codex-home") if os.getenv("APPDATA") else ""


DOT_PINS_PATH = os.path.join(HERE, "data", "dot_pins.json")
_DOT_PIN_LOCK = threading.Lock()


def _dot_pins():
    try:
        with open(DOT_PINS_PATH, encoding="utf-8") as f:
            return json.load(f)["pinned"]
    except FileNotFoundError:
        return []


def _dot_pin(sid, pinned):
    _dot_thread(sid)
    with _DOT_PIN_LOCK:
        ids = [item for item in _dot_pins() if item != sid]
        if pinned:
            ids.insert(0, sid)
        atomic_json_save(DOT_PINS_PATH, {"pinned": ids})
        _COLLECT_CACHE["ts"] = 0
    return {"ok": True, "id": sid, "pinned": pinned}


def _dot_available():
    return bool(DOT_HOME and os.path.isfile(os.path.join(DOT_HOME, "state_5.sqlite")))


def _dot_only():
    return _dot_available() and not (os.path.exists(CODEX_STATE) and os.path.exists(CODEX_HISTORY))


def _dot_rows(archived=False, sid=None, *, with_history=False):
    from contextlib import ExitStack, closing
    if not _dot_available():
        return []
    with ExitStack() as stack:
        def connect(name):
            db = _sqlite_ro(os.path.join(DOT_HOME, name), row_factory=sqlite3.Row)
            return stack.enter_context(closing(db))

        state = connect("state_5.sqlite")
        try:
            history = connect("thread_history_1.sqlite")
        except sqlite3.Error:
            history = None
        query = "select id,title,cwd,model,archived,updated_at_ms,rollout_path from threads where source='vscode' and "
        if sid:
            query += "id=?"
            args = (sid[len(DOT_PREFIX):],)
        else:
            query += "archived=? order by updated_at_ms desc"
            args = (int(archived),)
        rows = []
        now = time.time() * 1000
        ranks = {key: i for i, key in enumerate(_dot_pins())}
        for t in state.execute(query, args):
            tid = t["id"]
            updated = int(t["updated_at_ms"] or 0)
            path = t["rollout_path"]
            turn = None
            if history is not None:
                try:
                    turn = _codex_latest_native_turn(history, tid)
                except sqlite3.Error:
                    pass
            running, progress = False, updated
            if sid or updated >= now - ACTIVE_EXEC_WINDOW_S * 1000 or (turn and turn["status"] == "inProgress"):
                running, progress = _codex_desktop_turn_status(tid, path, updated, turn, may_have_writer=False)
            row = dict(id=DOT_PREFIX + tid, source="phd", project="PHD Dot", project_id="phd-dot",
                       title=t["title"] or "PHD Dot", ws=_norm_path(t["cwd"] or ""), model=t["model"] or "",
                       readOnly=True, archived=bool(t["archived"]), pinned=DOT_PREFIX + tid in ranks, subagents=[],
                       live="running" if running else "idle", liveSource="desktop" if running else "",
                       lastMsgTs=updated, lastProgressTs=progress, progressSig=str(progress),
                       lm=dt.datetime.fromtimestamp(updated / 1000, TZH8).strftime("%m-%d %H:%M"))
            if with_history:
                messages = []
                if history is not None:
                    try:
                        messages, steps, count = _items_from_sqlite(history, tid, None, history_only=True, dot=True)
                    except sqlite3.Error:
                        pass
                if not messages:
                    messages, steps, count = _items_from_rollout(path, None, tid_hint=sid)
                row.update(messages=messages, liveSteps=steps if running else [],
                           liveStepCount=count if running else 0)
            rows.append(row)
        return sorted(rows, key=lambda row: ranks.get(row["id"], len(ranks)))


def _dot_thread(sid, *, with_history=False):
    rows = _dot_rows(sid=sid, with_history=with_history)
    if not rows:
        raise ValueError("找不到 PHD Dot 会话")
    return rows[0]


def codex_collect(visible_only=True, archived_only=False):
    """带 3 秒缓存的包装（列表、详情、轮询会频繁调用）。"""
    now = time.time()
    c = _COLLECT_CACHE
    cache_key = (bool(visible_only), bool(archived_only))
    if c["val"] is not None and c["key"] == cache_key and now - c["ts"] < 3:
        return c["val"]
    v = [] if _dot_only() else _codex_collect(visible_only=visible_only, archived_only=archived_only)
    try:
        dot = _dot_rows(archived_only)
    except (OSError, sqlite3.Error, ValueError) as exc:
        logging.warning("PHD Dot discovery failed: %s", exc)
        dot = []
    if not archived_only and DOT_HOME and os.path.isfile(os.path.join(os.path.dirname(DOT_HOME), "runtime", "core-runtime.json")):
        try:
            dot.insert(0, _phd.snapshot()[2])
        except (OSError, ValueError, KeyError, http.client.HTTPException):
            pass  # Core offline: keep the independent read-only archive available.
    v = [r for r in dot if r["pinned"]] + v + [r for r in dot if not r["pinned"]]
    c.update(ts=time.time(), key=cache_key, val=v)
    return v


def _codex_writer_locked_tids():
    """List thread writer lock candidates without probing each lock."""
    out = set()
    if not CODEX_WRITER_LOCKS_DIR or not os.path.isdir(CODEX_WRITER_LOCKS_DIR):
        return out
    try:
        for fn in os.listdir(CODEX_WRITER_LOCKS_DIR):
            if fn.endswith(".lock") and not fn.startswith("."):
                out.add(fn[:-5])
    except OSError:
        pass
    return out


def _codex_writer_lock_held(tid):
    """Distinguish a live writer from a lock file left behind after exit."""
    if not isinstance(tid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", tid):
        return False
    path = os.path.join(CODEX_WRITER_LOCKS_DIR, tid + ".lock")
    try:
        if os.name == "nt":
            class Overlapped(ctypes.Structure):
                _fields_ = (
                    ("internal", ctypes.c_size_t), ("internal_high", ctypes.c_size_t),
                    ("offset", wt.DWORD), ("offset_high", wt.DWORD), ("event", wt.HANDLE),
                )

            kernel = ctypes.WinDLL("kernel32", use_last_error=True)
            create_file = kernel.CreateFileW
            create_file.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID, wt.DWORD, wt.DWORD, wt.HANDLE)
            create_file.restype = wt.HANDLE
            lock_file = kernel.LockFileEx
            lock_file.argtypes = (wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.POINTER(Overlapped))
            unlock_file = kernel.UnlockFileEx
            unlock_file.argtypes = (wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.POINTER(Overlapped))
            close_handle = kernel.CloseHandle
            close_handle.argtypes = (wt.HANDLE,)
            # GENERIC_READ, share read/write/delete, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL.
            handle = create_file(path, 0x80000000, 7, None, 3, 0x80, None)
            if handle == ctypes.c_void_p(-1).value:
                return ctypes.get_last_error() in (32, 33)  # sharing or lock violation
            overlap = Overlapped()
            try:
                # Probe an overlapping byte with a shared, nonblocking lock.
                if not lock_file(handle, 1, 0, 1, 0, ctypes.byref(overlap)):
                    return ctypes.get_last_error() == 33
                unlock_file(handle, 0, 1, 0, ctypes.byref(overlap))
            finally:
                close_handle(handle)
        else:
            import fcntl

            with open(path, "rb") as f:
                try:
                    fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
    except OSError:
        pass
    return False


def _codex_submission_fingerprint(text, attachments):
    upload_ids = sorted({a["id"] for a in (attachments or ()) if str(a.get("id") or "").startswith("att_")})
    return compute_ver([str(text or "").replace("\r\n", "\n").strip(), upload_ids])


def _codex_public_submission(rec):
    return {k: rec[k] for k in ("mid", "ts", "text", "attachments", "queueItemId", "deliveryUnknown") if k in rec}


def _codex_submissions(tid):
    with _CODEX_SUBMISSIONS_LOCK:
        return safe_json_load(CODEX_SUBMISSIONS_PATH, {}).get(tid, [])


def _codex_save_submission(tid, receipt, *, forget=False):
    """Write ahead of add. A lost acknowledgement must never cause another add."""
    with _CODEX_SUBMISSIONS_LOCK:
        store = safe_json_load(CODEX_SUBMISSIONS_PATH, {})
        rows = [r for r in store.get(tid, []) if r["mid"] != receipt["mid"]]
        if not forget:
            rows.append(receipt)
        store[tid] = rows[-80:]
        atomic_json_save(CODEX_SUBMISSIONS_PATH, store)


def _codex_native_delivery(tid, receipt):
    state = _queue_state_dict("codex", tid)
    items = state["queuedMessages"]
    item = next((row for row in items if row["id"] == receipt["queueItemId"]
                 or (receipt.get("clientId") and row.get("clientId") == receipt["clientId"])), None)
    if item and receipt.get("deliveryUnknown"):
        receipt.update(queueItemId=item["id"], deliveryUnknown=False)
        try:
            _codex_save_submission(tid, receipt)
        except OSError:
            diag_log("WARN", "turn", "codex.receipt_update_failed", sid=tid)
    return {
        "id": tid, "transport": "codex-queue", "queued": bool(item),
        "deliveryUnknown": bool(receipt.get("deliveryUnknown")),
        "submission": _codex_public_submission(receipt), "queueItem": item,
        **state,
    }


def _codex_submit_to_owner(tid, mid, blocks, text, metas, raw_text, contexts):
    """Use the shared native queue without resuming, steering or replacing its writer."""
    from bridge.codex_native_queue import QueueRPCError, queue_operation

    mid = mid or uuid.uuid4().hex
    client_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"agent-bridge:codex:{tid}:{mid}"))
    receipt = {
        "mid": mid, "clientId": client_id, "ts": int(time.time() * 1000),
        "text": text, "attachments": _turn_q()._sanitize_att_metas(metas),
        "rawText": raw_text if raw_text is not None else text, "contexts": list(contexts or []),
        "fingerprint": _codex_submission_fingerprint(text, metas),
        "queueItemId": "", "deliveryUnknown": True,
    }
    inputs = [{**b, "text_elements": []} if b.get("type") == "text" else b for b in blocks]
    exe = resolve_codex_exe()
    _codex_save_submission(tid, receipt)
    try:
        ack = queue_operation(exe, tid, "add", client_id=client_id, inputs=inputs)
    except QueueRPCError as exc:
        if exc.stage != "unknown":
            # Only an explicit rejection or pre-send failure permits a retry.
            _codex_save_submission(tid, receipt, forget=True)
            diag_log("WARN", "turn", "codex.queue_unavailable", sid=tid, code=exc.code)
            raise _CodexDesktopLocked("Codex 暂未接收消息，已保留在桥接队列") from exc
        diag_log("WARN", "turn", "codex.queue_ack_unknown", sid=tid)
    else:
        receipt.update(queueItemId="cxq_" + ack["queuedSubmission"]["id"], deliveryUnknown=False)
        try:
            _codex_save_submission(tid, receipt)
        except OSError:
            # The persisted intent still blocks resends and identifies the item.
            diag_log("WARN", "turn", "codex.receipt_update_failed", sid=tid)
        diag_log("INFO", "turn", "codex.queued_native", sid=tid, atts=len(metas))
    _COLLECT_CACHE["ts"] = 0
    result = _codex_native_delivery(tid, receipt)
    _codex_stream_emit(tid, {"type": "queue_updated", "queuedMessages": result["queuedMessages"],
                             "queuePaused": result["queuePaused"]})
    _ensure_codex_native_watcher(tid)
    return result


def _codex_unconfirmed_submissions(tid, messages):
    receipts = [rec for rec in _codex_submissions(tid) if not rec.get("cancelled")]
    if not receipts:
        return []
    earliest = min(rec["ts"] for rec in receipts)
    by_fingerprint = {}
    by_client = {}
    for msg in messages:
        ts = int(msg.get("ts") or 0)
        if msg.get("role") == "user" and msg.get("codexClientId"):
            by_client[msg["codexClientId"]] = msg
        elif msg.get("role") == "user" and ts >= earliest:
            key = _codex_submission_fingerprint(msg.get("text"), msg.get("attachments"))
            by_fingerprint.setdefault(key, deque()).append((ts, msg))
    queued = _codex_native_queue_items(tid)
    queued_ids = {item["id"] for item in queued}
    queued_clients = {item["clientId"]: item["id"] for item in queued if item.get("clientId")}
    pending = []
    for rec in sorted(receipts, key=lambda r: r["ts"]):
        key = rec.get("clientId")
        if rec.get("deliveryUnknown") and (key in by_client or key in queued_clients):
            try:
                _codex_change_queue_receipt(tid, queued_clients.get(key), client_id=key)
            except OSError:
                diag_log("WARN", "turn", "codex.receipt_update_failed", sid=tid)
            rec["deliveryUnknown"] = False
        if key in by_client:
            msg = by_client[key]
            msg["submissionMid"] = rec["mid"]
            if rec["attachments"] and not msg.get("attachments"):
                msg["attachments"] = rec["attachments"]
            continue
        if key in queued_clients:
            rec.update(queueItemId=queued_clients[key], deliveryUnknown=False)
        if rec["queueItemId"] in queued_ids:
            pending.append(_codex_public_submission(rec))
            continue
        candidates = by_fingerprint.get(rec["fingerprint"])
        while candidates and candidates[0][0] < rec["ts"]:
            candidates.popleft()
        if candidates:
            _, msg = candidates.popleft()
            msg["submissionMid"] = rec["mid"]
        else:
            pending.append(_codex_public_submission(rec))
    return pending


def _codex_parse_native_queue_payload(payload_json):
    """Return the user's visible text and file metadata from a native queue item."""
    try:
        obj = json.loads(payload_json or "{}")
    except ValueError:
        obj = {}
    if not isinstance(obj, dict):
        return "", [], 0
    ui = obj.get("UserInput") if isinstance(obj.get("UserInput"), dict) else obj
    content = ui.get("content")
    att_count = 0
    if isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") in ("text", "input_text"):
                parts.append(str(block.get("text") or ""))
            elif block.get("type") in ("image", "input_image", "localImage", "local_image"):
                att_count += 1
        raw_text = "\n".join(parts).strip()
    else:
        raw_text = str(obj.get("message") or "").strip()
    import attachments as att_mod
    clean_text = _clean_codex_user_text(raw_text, has_atts=bool(att_count))
    text, attached = att_mod.strip_prompt_attachment_scaffolding(clean_text)
    return text, attached, max(att_count, len(attached))


def _codex_native_queue_items(tid, *, strict=False, include_input=False):
    """读取原生队列快照。修改须通过 Codex RPC。"""
    from bridge.codex_native_queue import queued_input

    if not tid or not CODEX_QUEUE_DB or not os.path.exists(CODEX_QUEUE_DB):
        return []
    con = None
    try:
        con = _sqlite_ro(CODEX_QUEUE_DB, row_factory=sqlite3.Row)
        rows = con.execute(
            "select id, payload_json, queue_order, created_at_ms, updated_at_ms "
            "from queued_items where thread_id=? order by queue_order asc, created_at_ms asc",
            (tid,),
        ).fetchall()
        out = []
        locked = bool(rows) and _codex_writer_lock_held(tid)
        receipts = {r["clientId"]: r for r in _codex_submissions(tid) if r.get("clientId")} if rows else {}
        for r in rows:
            nid = str(r["id"] or "").strip()
            if not nid:
                continue
            payload_json = r["payload_json"]
            clean_text, attached, att_count = _codex_parse_native_queue_payload(payload_json)
            client_id = ""
            try:
                content = queued_input(payload_json)
                client_id = json.loads(payload_json)["UserInput"].get("client_id") or ""
            except (ValueError, KeyError, TypeError):
                content = None
            plain_text = (
                isinstance(content, list) and len(content) == 1
                and isinstance(content[0], dict) and content[0].get("type") == "text"
                and not (content[0].get("text_elements") or content[0].get("textElements"))
                and not att_count and bool(clean_text)
                and content[0].get("text", "").strip() == clean_text
            )
            expected_input = content if isinstance(content, list) else None
            receipt = receipts.get(client_id, {})
            # Restore Bridge-only editor fields only when the native content
            # still matches. A desktop edit must win over the saved draft.
            owned = bool(receipt and expected_input and
                         receipt["fingerprint"] == _codex_submission_fingerprint(clean_text, attached)
                         and len(receipt["attachments"]) == att_count)
            created_ms = int(r["created_at_ms"] or 0)
            updated_ms = int(r["updated_at_ms"] or created_ms or 0)
            out.append({
                "id": f"cxq_{nid}",
                "nativeId": nid,
                "mid": receipt.get("mid", ""),
                "clientId": client_id,
                "text": clean_text,
                "rawText": receipt.get("rawText", clean_text) if owned else clean_text,
                "contexts": receipt.get("contexts", []) if owned else [],
                "attachments": [m["id"] for m in receipt["attachments"]] if owned else [],
                "attMetas": attached,
                "attCount": int(att_count),
                "editing": False,
                "readonly": False,
                "canEdit": bool(plain_text or owned),
                "canStart": not out and not locked,
                "canSteer": False,
                "source": "codex-native",
                **({"_nativeInput": expected_input} if include_input else {}),
                "createdAt": created_ms,
                "updatedAt": updated_ms,
            })
        return out
    except Exception:
        if strict:
            raise _NativeQueueActionError("暂时无法读取 Codex 队列，请刷新后重试", "QUEUE_ACTION_UNAVAILABLE")
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


class _NativeQueueActionError(ValueError):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def _codex_change_queue_receipt(tid, item_id, *, client_id=None, text=None, attachments=(),
                                raw_text=None, contexts=(), removed=False):
    """Apply a confirmed native change to the receipt used for transcript matching."""
    with _CODEX_SUBMISSIONS_LOCK:
        store = safe_json_load(CODEX_SUBMISSIONS_PATH, {})
        changed = False
        for rec in store.get(tid, ()):
            if not ((item_id and rec.get("queueItemId") == item_id)
                    or (client_id and rec.get("clientId") == client_id)):
                continue
            if item_id:
                rec["queueItemId"] = item_id
            rec["deliveryUnknown"] = False
            if removed:
                rec["cancelled"] = True
            elif text is not None:
                rec.update(text=text, attachments=attachments, rawText=raw_text if raw_text is not None else text,
                           contexts=list(contexts or []),
                           fingerprint=_codex_submission_fingerprint(text, attachments))
            changed = True
        if changed:
            atomic_json_save(CODEX_SUBMISSIONS_PATH, store)


def _codex_native_queue_action(tid, action, data):
    from bridge.codex_native_queue import QueueRPCError, queue_operation

    item_id = str(data.get("itemId") or "").strip()
    with _codex_cid_lock(tid):
        items = _codex_native_queue_items(tid, strict=True, include_input=True)
        item = next((row for row in items if row["id"] == item_id), None)
        if action == "edit_cancel":
            return {"dispatched": False}
        if not item:
            raise _NativeQueueActionError("这条消息已发送或已移除，已更新队列", "QUEUE_ITEM_GONE")
        if action == "recall":
            raise _NativeQueueActionError("请使用编辑按钮修改这条消息", "QUEUE_ACTION_UNAVAILABLE")
        if action in ("edit_start", "edit") and not item["canEdit"]:
            raise _NativeQueueActionError("这条消息包含只能在 Codex 桌面端编辑的附件或引用", "QUEUE_ACTION_UNAVAILABLE")
        if data.get("expectedUpdatedAt") is not None and data["expectedUpdatedAt"] != item["updatedAt"]:
            raise _NativeQueueActionError("这条消息已在另一端修改，请核对最新内容", "QUEUE_ITEM_CHANGED")
        if action == "edit_start":
            return {"item": {key: value for key, value in item.items() if key != "_nativeInput"}}
        if action == "edit" and data.get("expectedUpdatedAt") != item["updatedAt"]:
            raise _NativeQueueActionError("这条消息已在另一端修改，请核对最新内容", "QUEUE_ITEM_CHANGED")

        executable = resolve_codex_exe()
        try:
            if action == "remove":
                queue_operation(executable, tid, "delete", item["nativeId"], expected_input=item["_nativeInput"])
                _codex_change_queue_receipt(tid, item_id, client_id=item.get("clientId"), removed=True)
            elif action == "edit":
                content = str(data.get("content") or "").strip()
                raw_text = str(data.get("rawText", content) or "").strip()
                attachment_ids = data.get("attachments") or []
                if not isinstance(attachment_ids, list) or any(not isinstance(value, str) for value in attachment_ids):
                    raise ValueError("无效附件")
                if attachment_ids:
                    import attachments as att_mod
                    if any(not att_mod.get_attachment(value)[0] for value in attachment_ids):
                        raise ValueError("附件已失效，请重新上传")
                blocks, metas, augmented = _codex_build_input_blocks(content, attachment_ids)
                if not blocks:
                    raise ValueError("消息内容为空")
                for block in blocks:
                    if block.get("type") == "text":
                        block["text_elements"] = []
                queue_operation(executable, tid, "update", item["nativeId"],
                                inputs=blocks, expected_input=item["_nativeInput"])
                import attachments as att_mod
                display_text, _ = att_mod.strip_prompt_attachment_scaffolding(augmented, metas)
                _codex_change_queue_receipt(tid, item_id, client_id=item.get("clientId"), text=display_text, attachments=metas,
                                            raw_text=raw_text, contexts=data.get("contexts"))
                if metas:
                    att_mod.record_msg_attachments(tid, raw_text, metas)
            elif action == "steer":
                _check_execution(_session_execution("codex", tid, native=True), data.get("expectedExecution"))
                if _codex_writer_lock_held(tid):
                    raise _NativeQueueActionError("Codex 已接收，正在等待桌面端执行", "QUEUE_OWNER_BUSY")
                if not item["canStart"]:
                    raise _NativeQueueActionError("请先发送或取消上一条 Codex 消息", "QUEUE_ACTION_UNAVAILABLE")
                if _is_agent_busy("codex", tid):
                    raise _NativeQueueActionError("当前 Codex 回合运行中，请在桌面端引导或等待回合完成", "QUEUE_OWNER_BUSY")
                return _codex_start_native_queue_item(tid, item)
            else:
                raise ValueError("未知原生队列操作")
        except QueueRPCError as exc:
            if exc.stage == "unknown":
                raise _NativeQueueActionError("Codex 操作回执尚未确认，请核对队列状态", "QUEUE_OPERATION_UNKNOWN") from exc
            if exc.stage == "conflict":
                raise _NativeQueueActionError(str(exc), exc.code) from exc
            raise _NativeQueueActionError("Codex 暂时无法执行这项操作，请核对当前会话", "QUEUE_ACTION_UNAVAILABLE") from exc
        except OSError as exc:
            raise _NativeQueueActionError("队列或回执同步失败，请核对队列状态", "QUEUE_OPERATION_UNKNOWN") from exc
        finally:
            _COLLECT_CACHE["ts"] = 0
    return {"dispatched": False}


def _codex_start_native_queue_item(tid, item):
    """Start the existing native item through the app-server that will drive it."""
    try:
        _, turn_id = _codex_start_app_server_turn(
            tid, "", [], prefs=_codex_prefs_get(tid), native_queue_id=item["nativeId"],
        )
    except _CodexDesktopLocked as exc:
        raise _NativeQueueActionError("Codex 桌面端仍管理此会话，请在桌面端发送或稍后重试", "QUEUE_OWNER_BUSY") from exc
    _turn_clear_interrupted("codex", tid)
    return {"dispatched": bool(turn_id), "turn": turn_id}


def _codex_resume_native_only(agent, sid):
    if agent != "codex" or _turn_q().list_items(agent, sid):
        return None
    items = _codex_native_queue_items(sid, strict=True)
    if not items:
        return None
    result = _codex_native_queue_action(sid, "steer", {"itemId": items[0]["id"]})
    _turn_clear_interrupted(agent, sid)
    _emit_queue_state(agent, sid, "queue_updated")
    return {**result, **_queue_state_dict(agent, sid)}


def _ensure_codex_native_watcher(tid):
    """If the desktop goes away before consuming a Bridge item, start that ID only."""
    key = ("codex-native", tid)
    with _ext_queue_lock:
        if key in _ext_queue_watchers:
            return
        _ext_queue_watchers.add(key)

    def watch():
        try:
            unlocked = 0
            delay = 2
            attempted = set()
            while True:
                time.sleep(delay)
                if _restart_state.get("restarting") or _turn_q().is_paused("codex", tid):
                    return
                if _codex_writer_lock_held(tid) and tid in _codex_native_queue_summary_map():
                    # No RPC retries while a writer is present. Probe only
                    # metadata so large queued images aren't decoded repeatedly.
                    delay = min(delay * 2, 30)
                    unlocked = 0
                    continue
                with _codex_cid_lock(tid):
                    items = _codex_native_queue_items(tid, strict=True)
                    if not items or not items[0].get("mid"):
                        _COLLECT_CACHE["ts"] = 0
                        _emit_queue_state("codex", tid)
                        return
                    if _turn_interrupted_info("codex", tid):
                        return
                    if not items[0]["canStart"] or _is_agent_busy("codex", tid):
                        delay = min(delay * 2, 30)
                        unlocked = 0
                        continue
                    delay = 2
                    unlocked += 1
                    if unlocked >= 2:
                        if items[0]["id"] in attempted:
                            return
                        attempted.add(items[0]["id"])
                        unlocked = 0
                        try:
                            _codex_start_native_queue_item(tid, items[0])
                        except _NativeQueueActionError:
                            if not _codex_is_running(tid):
                                raise
        except Exception as exc:
            # Never re-add. The original ID remains under Codex control.
            diag_log("WARN", "turn", "codex.native_start_unconfirmed", sid=tid,
                     code=getattr(exc, "code", type(exc).__name__))
        finally:
            with _ext_queue_lock:
                _ext_queue_watchers.discard(key)

    threading.Thread(target=watch, daemon=True).start()


def _resume_codex_queues():
    """Recover pending deliveries, leaving paused and interrupted sessions alone."""
    for tid in _turn_q().pending_sessions("codex"):
        if not _turn_interrupted_info("codex", tid):
            _ensure_external_queue_watcher("codex", tid)
    receipts = safe_json_load(CODEX_SUBMISSIONS_PATH, {})
    for tid in _codex_native_queue_summary_map():
        if tid in receipts and not _turn_interrupted_info("codex", tid):
            _ensure_codex_native_watcher(tid)


def _resume_bridge_queues():
    for agent in ("agy", "workbuddy"):
        for sid in _turn_q().pending_sessions(agent):
            if not _turn_interrupted_info(agent, sid):
                _ensure_external_queue_watcher(agent, sid)
    _resume_codex_queues()


def _codex_native_queue_summary_map():
    """批量只读查询各会话在 Codex 原生 queue_1.sqlite 中的待执行条数及最新更新时间。"""
    if not CODEX_QUEUE_DB or not os.path.exists(CODEX_QUEUE_DB):
        return {}
    con = None
    try:
        con = _sqlite_ro(CODEX_QUEUE_DB)
        out = {}
        for r in con.execute(
            "select thread_id, count(*), coalesce(max(updated_at_ms), max(created_at_ms), 0) "
            "from queued_items group by thread_id"
        ):
            if r and r[0]:
                out[str(r[0])] = (int(r[1] or 0), int(r[2] or 0))
        return out
    except Exception:
        return {}
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _codex_rollout_tail_status(rp, updated_at_ms=0):
    """Read the latest lifecycle marker and effective progress time from the rollout tail."""
    eff_ms = int(updated_at_ms or 0)
    if not rp:
        return "", "", 0, eff_ms
    try:
        st = os.stat(rp)
    except OSError:
        return "", "", 0, eff_ms
    eff_ms = max(eff_ms, int(st.st_mtime * 1000))
    activity = None
    for win_bytes in (65536, 524288):
        offset = max(0, st.st_size - win_bytes)
        try:
            with open(rp, "rb") as f:
                if offset:
                    f.seek(offset - 1)
                    if f.read(1) != b"\n":
                        f.readline(win_bytes)
                remaining = st.st_size - f.tell()
                lines = f.read(remaining).splitlines() if remaining > 0 else ()
        except OSError:
            return "", "", 0, eff_ms
        for raw in reversed(lines):
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(o, dict):
                continue
            ts_ms = _iso_ms(o.get("timestamp"))
            eff_ms = max(eff_ms, ts_ms)
            typ = o.get("type")
            p = o.get("payload") if isinstance(o.get("payload"), dict) else {}
            ptyp = p.get("type")
            turn_id = p.get("turn_id") or ""
            if typ == "event_msg" and ptyp in ("task_complete", "turn_aborted", "shutdown"):
                return "idle", turn_id, ts_ms, eff_ms
            if typ == "event_msg" and ptyp == "task_started":
                return "running", turn_id, ts_ms, eff_ms
            if typ == "event_msg" and ptyp in ("item_started", "item_completed", "exec_command_begin", "agent_reasoning", "agent_message"):
                activity = activity or (turn_id, ts_ms)
            elif typ == "response_item" and (
                ptyp in ("reasoning", "function_call", "custom_tool_call", "function_call_output", "custom_tool_call_output", "agent_message")
                or (ptyp == "message" and p.get("role") in ("user", "assistant"))
            ):
                activity = activity or (turn_id, ts_ms)
        if not offset:
            break
    if activity:
        return "activity", *activity, eff_ms
    return "", "", 0, eff_ms


def _codex_latest_native_turn(h_conn, tid):
    return h_conn.execute(
        "select turn_id, status, started_at, completed_at from thread_turns "
        "where thread_id=? order by rollout_ordinal desc limit 1", (tid,),
    ).fetchone()


def _codex_desktop_turn_status(tid, rp, updated_at_ms, native_turn, may_have_writer=True):
    marker, marker_id, marker_ms, progress_ms = _codex_rollout_tail_status(rp, updated_at_ms)
    native_id, status, started_at, completed_at = tuple(native_turn) if native_turn else ("", "", 0, 0)
    started_ms = int(started_at or 0) * 1000
    completed_ms = int(completed_at or 0) * 1000
    in_progress = status == "inProgress"
    if marker == "idle" and (not in_progress or marker_id == native_id or (not marker_id and marker_ms >= started_ms)):
        return False, progress_ms
    if status in ("completed", "interrupted", "failed", "cancelled", "aborted"):
        newer_turn = marker == "running" and marker_id != native_id and marker_ms >= (completed_ms or started_ms)
        if not newer_turn:
            return False, progress_ms
    now_ms = int(time.time() * 1000)
    recent = -60000 <= now_ms - progress_ms <= ACTIVE_EXEC_WINDOW_S * 1000
    if marker in ("running", "activity") and recent:
        return True, progress_ms
    if in_progress:
        recent_start = -60000 <= now_ms - started_ms <= ACTIVE_EXEC_WINDOW_S * 1000
        return recent_start or (may_have_writer and _codex_writer_lock_held(tid)), progress_ms
    return False, progress_ms


def _codex_desktop_run_state(tid):
    """Return None on read failures so a stream can reconnect without claiming completion."""
    if str(tid).startswith(DOT_PREFIX):
        try:
            return _dot_thread(tid)["live"] == "running"
        except (OSError, ValueError, sqlite3.Error):
            return None
    if not os.path.exists(CODEX_STATE):
        return False
    try:
        s, h = codex_conn()
        try:
            r = s.execute("select rollout_path, updated_at_ms, updated_at from threads where id=?", (tid,)).fetchone()
            if not r:
                return False
            rp = _norm_path(r["rollout_path"])
            upd = int(r["updated_at_ms"] or (r["updated_at"] or 0) * 1000)
            native_turn = _codex_latest_native_turn(h, tid)
            return _codex_desktop_turn_status(tid, rp, upd, native_turn)[0]
        finally:
            s.close()
            h.close()
    except (OSError, RuntimeError, sqlite3.Error):
        return None


def _codex_is_externally_running(tid):
    return not _codex_is_running(tid) and _codex_desktop_run_state(tid) is True


def _codex_single_session_meta(tid, t_row, s_conn, h_conn):
    """单点查询 Codex 会话元数据与进度签名，避免 codex_transcript 触发全量扫描或返回过期运行态缓存。"""
    cached_project = ""
    c = _COLLECT_CACHE
    if c["val"] is not None and (time.time() - c["ts"]) < 30.0:
        for r in c["val"]:
            if r.get("id") == tid:
                cached_project = r.get("project") or ""
                break

    upd = t_row["updated_at_ms"] or (t_row["updated_at"] or 0) * 1000
    native_turn = _codex_latest_native_turn(h_conn, tid)

    pname = cached_project
    if not pname and t_row["project_id"]:
        try:
            pr = s_conn.execute("select name from projects where id=?", (t_row["project_id"],)).fetchone()
            if pr:
                pname = pr["name"] or ""
        except Exception:
            pass
    if not pname and t_row["cwd"]:
        c_low = _norm_path(t_row["cwd"]).lower().rstrip("\\/")
        try:
            for r in s_conn.execute(
                "select pr.path, p.name from project_roots pr join projects p on p.id=pr.project_id order by length(pr.path) desc"
            ):
                p_low = _norm_path(r["path"]).lower().rstrip("\\/")
                if c_low and p_low and (c_low == p_low or c_low.startswith(p_low + "\\")):
                    pname = r["name"] or ""
                    break
        except Exception:
            pass

    rp = _norm_path(t_row["rollout_path"])
    roll_mtime_ms = 0
    roll_size = 0
    if rp and os.path.exists(rp):
        try:
            rst = os.stat(rp)
            roll_mtime_ms = int(rst.st_mtime * 1000)
            roll_size = int(rst.st_size)
        except OSError:
            pass
    is_bridge_run = _codex_is_running(tid)
    ext_running = False
    roll_tail_ms = 0
    if not is_bridge_run:
        ext_running, roll_tail_ms = _codex_desktop_turn_status(tid, rp, upd, native_turn)
    lm_ts = _CodexLastMsg(h_conn).get(tid, upd)
    native_q = _codex_native_queue_items(tid)
    nq_cnt = len(native_q)
    nq_ts = max((int(it.get("updatedAt") or it.get("createdAt") or 0) for it in native_q), default=0)
    with _codex_turns_lock:
        live_meta = dict(_codex_live_ts.get(tid) or {})
        live_steps_n = max(int(_codex_live_step_counts.get(tid) or 0), len(_codex_live_steps.get(tid) or ()))
    tp_ver_ts = int(_turn_plans_ver("codex", tid)[1] or 0)
    prog_ts = max(int(live_meta.get("ts") or 0), roll_mtime_ms, roll_tail_ms, int(upd or 0), int(lm_ts or 0), tp_ver_ts, nq_ts)
    prog_sig = f"codex:{roll_size}:{upd}:{int(live_meta.get('seq') or 0)}:{live_steps_n}:{tp_ver_ts}:nq{nq_cnt}:{nq_ts}"
    inter_info = None
    if is_bridge_run or ext_running:
        live = "running"
    else:
        inter_info = _turn_interrupted_info("codex", tid, prog_ts)
        live = "interrupted" if inter_info else "idle"
    live_source = "bridge" if is_bridge_run else ("desktop" if ext_running else "")
    return {
        "id": tid,
        "ws": _norm_path(t_row["cwd"]),
        "project": pname,
        "live": live,
        "liveSource": live_source,
        "lastMsgTs": lm_ts,
        "lastProgressTs": prog_ts,
        "progressSig": prog_sig,
        "interruptedReason": (inter_info or {}).get("reason") or ("因服务重启中断，未输出完整回复" if inter_info else ""),
    }


def _codex_collect(visible_only=True, archived_only=False):
    """List Codex sessions, using the same desktop run state as transcript and SSE."""
    cpins = codex_pins()
    cpin_rank = {x: i for i, x in enumerate(cpins)}
    s, h = codex_conn()
    try:
        # 子 agent 线程（spawn edge 的 child）不显示
        child_ids = {r[0] for r in s.execute("select child_thread_id from thread_spawn_edges")}
        # 每个线程最新 turn 状态（利用 thread_id, rollout_ordinal 索引聚合最大序号）
        latest = {}
        try:
            for r in h.execute(
                "select t.thread_id, t.turn_id, t.status, t.started_at, t.completed_at from thread_turns t "
                "join (select thread_id, max(rollout_ordinal) as mx from thread_turns group by thread_id) m "
                "on t.thread_id=m.thread_id and t.rollout_ordinal=m.mx"
            ):
                latest[r[0]] = tuple(r)[1:]
        except Exception:
            for r in h.execute(
                "select thread_id, turn_id, status, started_at, completed_at from thread_turns "
                "order by thread_id,rollout_ordinal desc"
            ):
                if r["thread_id"] not in latest:
                    latest[r["thread_id"]] = tuple(r)[1:]
        # 每个线程最后一条模型回复时间（未读判定用）
        last_msg = _CodexLastMsg(h)
        # Codex 的 threads.project_id 全为空，项目归属靠 cwd 反查 project_roots（最长路径优先）
        roots = [
            (_norm_path(r["path"]).lower().rstrip("\\/"), r["project_id"], r["name"])
            for r in s.execute(
                "select pr.project_id, pr.path, p.name from project_roots pr "
                "join projects p on p.id=pr.project_id order by length(pr.path) desc"
            )
        ]
        proj_by_id = {r[0]: (r[1] or "") for r in s.execute("select id, name from projects")}

        def project_of(cwd):
            c = _norm_path(cwd).lower().rstrip("\\/")
            if not c:
                return "", ""
            for path, pid, name in roots:
                if c == path or c.startswith(path + "\\"):
                    return pid, name
            return "", ""

        goals = codex_goals()
        try:
            pinned_sec_ids = {r[0] for r in s.execute("select id from thread_sections where lower(name)='pinned'")}
        except Exception:
            pinned_sec_ids = set()
        now_ms = int(time.time() * 1000)
        now_s = time.time()
        locked_tids = _codex_writer_locked_tids()
        native_q_map = _codex_native_queue_summary_map()
        with _codex_turns_lock:
            codex_live_tid_set = set(_codex_live_ts.keys())
        rows = []
        seen_ids = set()
        for t in s.execute("select * from threads"):
            tid = t["id"]
            if t["thread_source"] == "subagent" or tid in child_ids:
                continue
            is_arch = bool(t["archived"])
            if archived_only:
                if not is_arch:
                    continue
            elif visible_only and is_arch:
                continue
            native_turn = latest.get(tid)
            st = native_turn[1] if native_turn else ""
            upd = t["updated_at_ms"] or (t["updated_at"] or 0) * 1000
            # Windows NTFS 下桌面端持有 rollout 句柄写入时 st_mtime 可能冻结；
            # 因此结合 thread-writer-locks、SQLite updated_at_ms、文件大小变化与 rollout 尾部真实时间戳联合判定。
            rp = _norm_path(t["rollout_path"])
            roll_age = 1e9
            roll_mtime_ms = 0
            roll_size = 0
            prev_size = -1
            cached_rc = None
            is_bridge_run = _codex_is_running(tid)
            with _CODEX_ROLLOUT_LOCK:
                hit_rc = _CODEX_ROLLOUT_CACHE.get(tid)
                if hit_rc:
                    prev_size = int(hit_rc[4] or 0)
                    if (
                        tid not in locked_tids
                        and tid not in native_q_map
                        and st != "inProgress"
                        and tid not in codex_live_tid_set
                        and not is_bridge_run
                        and hit_rc[0] == upd
                        and hit_rc[1] == rp
                        and (now_ms - int(upd or 0)) > ACTIVE_EXEC_WINDOW_S * 1000
                        and (now_s - hit_rc[2]) > ACTIVE_EXEC_WINDOW_S
                    ):
                        cached_rc = hit_rc
            if cached_rc is not None:
                roll_mtime_ms, roll_size = cached_rc[3], cached_rc[4]
                roll_age = now_s - cached_rc[2]
            elif rp:
                try:
                    rst = os.stat(rp)
                    roll_age = now_s - rst.st_mtime
                    roll_mtime_ms = int(rst.st_mtime * 1000)
                    roll_size = int(rst.st_size)
                    with _CODEX_ROLLOUT_LOCK:
                        if len(_CODEX_ROLLOUT_CACHE) >= 2048:
                            _CODEX_ROLLOUT_CACHE.pop(next(iter(_CODEX_ROLLOUT_CACHE)), None)
                        _CODEX_ROLLOUT_CACHE[tid] = (upd, rp, rst.st_mtime, roll_mtime_ms, roll_size)
                except OSError:
                    pass
            fresh = (
                (roll_age <= ACTIVE_EXEC_WINDOW_S)
                or (st == "inProgress")
                or (tid in locked_tids)
                or (upd and (now_ms - int(upd)) <= ACTIVE_EXEC_WINDOW_S * 1000)
                or (prev_size >= 0 and roll_size != prev_size)
            )
            pid, pname = project_of(t["cwd"])
            if t["project_id"] and t["project_id"] in proj_by_id:
                pid, pname = t["project_id"], proj_by_id[t["project_id"]]
            with _codex_turns_lock:
                live_meta = dict(_codex_live_ts.get(tid) or {})
                live_steps_n = max(int(_codex_live_step_counts.get(tid) or 0), len(_codex_live_steps.get(tid) or ()))
            lm_ts = last_msg.get(tid, upd)
            tp_ver_ts = int(_turn_plans_ver("codex", tid)[1] or 0)
            nq_cnt, nq_ts = native_q_map.get(tid, (0, 0))
            inter_info = None
            ext_running = False
            roll_tail_ms = 0
            if not is_bridge_run and fresh:
                ext_running, roll_tail_ms = _codex_desktop_turn_status(tid, rp, upd, native_turn, tid in locked_tids)
            prog_ts = max(int(live_meta.get("ts") or 0), roll_mtime_ms, roll_tail_ms, int(upd or 0), int(lm_ts or 0), tp_ver_ts, int(nq_ts or 0))
            prog_sig = f"codex:{roll_size}:{upd}:{int(live_meta.get('seq') or 0)}:{live_steps_n}:{tp_ver_ts}:nq{nq_cnt}:{nq_ts}"
            if is_bridge_run or ext_running:
                live = "running"
            else:
                inter_info = _turn_interrupted_info("codex", tid, prog_ts)
                live = "interrupted" if inter_info else "idle"
            live_source = "bridge" if is_bridge_run else ("desktop" if ext_running else "")
            t_keys = set(t.keys())
            is_sec_pinned = ("thread_section_id" in t_keys) and (t["thread_section_id"] in pinned_sec_ids)
            seen_ids.add(tid)
            row_obj = {
                "id": tid,
                "title": _title_of(t),
                "lm": dt.datetime.fromtimestamp(upd / 1000, TZH8).strftime("%m-%d %H:%M") if upd else "",
                "lastMsgTs": lm_ts,
                "lastProgressTs": prog_ts,
                "progressSig": prog_sig,
                "ws": _norm_path(t["cwd"]),
                "live": live,
                "liveSource": live_source,
                "project_id": pid,
                "project": pname,
                "model": t["model"] or "",
                "source": t["source"] or "",
                "originator": t["originator"] or "",
                "goal": (goals.get(tid) or {}).get("status", ""),
                "pinned": bool(t["is_pinned"]) or is_sec_pinned or (tid in cpin_rank),
                "archived": bool(t["archived"]),
                "subagents": [],
            }
            if inter_info:
                row_obj["interruptedReason"] = inter_info.get("reason") or "因服务重启中断，未输出完整回复"
                row_obj["interruptedMs"] = int(inter_info.get("interrupted_ms") or 0)
            rows.append(row_obj)

        with _codex_turns_lock:
            active_tids = list(_codex_active_turns.keys())
        for atid in active_tids:
            if atid in seen_ids:
                continue
            pr = _codex_prefs_get(atid)
            cwd_p = pr.get("cwd") or ""
            pid, pname = project_of(cwd_p)
            with _codex_turns_lock:
                live_meta = dict(_codex_live_ts.get(atid) or {})
                live_steps_n = max(int(_codex_live_step_counts.get(atid) or 0), len(_codex_live_steps.get(atid) or ()))
            seen_ids.add(atid)
            rows.append({
                "id": atid,
                "title": pr.get("title") or f"(新会话 {atid[:8]})",
                "lm": dt.datetime.now(TZH8).strftime("%m-%d %H:%M"),
                "lastMsgTs": now_ms,
                "lastProgressTs": int(live_meta.get("ts") or 0),
                "progressSig": f"codex-active:{int(live_meta.get('seq') or 0)}:{live_steps_n}",
                "ws": _norm_path(cwd_p),
                "live": "running",
                "liveSource": "bridge",
                "project_id": pid,
                "project": pname,
                "model": pr.get("model") or "",
                "source": "bridge",
                "originator": "agy-bridge",
                "goal": "",
                "pinned": False,
                "subagents": [],
            })

        draft_rows = []
        if not archived_only:
            for d in _draft_list("codex"):
                did = d["id"]
                if did in seen_ids:
                    continue
                pid, pname = project_of(d.get("cwd") or "")
                upd = int(d.get("updated_ms") or d.get("created_ms") or 0)
                draft_rows.append({
                    "id": did,
                    "title": d.get("title") or "新会话",
                    "lm": dt.datetime.fromtimestamp(upd / 1000, TZH8).strftime("%m-%d %H:%M") if upd else "",
                    "lastMsgTs": upd,
                    "ws": _norm_path(d.get("cwd") or ""),
                    "live": "idle",
                    "project_id": pid,
                    "project": pname,
                    "model": d.get("model") or "",
                    "source": "bridge-draft",
                    "originator": "agy-bridge",
                    "goal": "",
                    "pinned": False,
                    "archived": False,
                    "draft": True,
                    "subagents": [],
                })

        running = [r for r in rows if r["live"] == "running"]
        others = sorted((r for r in rows if r["live"] != "running"), key=lambda r: r["lm"], reverse=True)
        others.sort(key=lambda r: cpin_rank.get(r["id"], len(cpins)))
        return running + draft_rows + others
    finally:
        s.close()
        h.close()


def codex_projects():
    if _dot_only():
        return []
    s, _ = codex_conn()
    try:
        out = []
        for p in s.execute("select id,name from projects order by position"):
            root = s.execute(
                "select path from project_roots where project_id=? order by position limit 1",
                (p["id"],),
            ).fetchone()
            out.append({"id": p["id"], "name": p["name"], "workspace": _norm_path(root["path"]) if root else ""})
        return out
    finally:
        s.close()


def _append_unique_atts(dst, incoming):
    seen = {
        (a.get("id") or a.get("url") or a.get("rawPath"))
        for a in dst if isinstance(a, dict)
    }
    for a in (incoming or ()):
        if not isinstance(a, dict):
            continue
        k = a.get("id") or a.get("url") or a.get("rawPath")
        if k and k in seen:
            continue
        if k:
            seen.add(k)
        dst.append(a)


def _codex_image_gen_attachment(tid, obj):
    """将 Codex `imageGeneration` / `image_gen.generation` 条目转为标准图片附件元数据。"""
    if not isinstance(obj, dict):
        return None
    status = str(obj.get("status") or "").strip().lower()
    if status in ("failed", "error", "cancelled") and not obj.get("savedPath"):
        return None
    item_id = str(obj.get("id") or "").strip()
    saved_path = _norm_path(obj.get("savedPath") or "")
    if not saved_path and status not in ("completed", "done", "succeeded", ""):
        return None
    if saved_path and os.path.isfile(saved_path):
        try:
            import workspace_fs as wfs
            mime = wfs.guess_rich_mime(saved_path)
            sz = os.path.getsize(saved_path)
        except Exception:
            mime = "image/png"
            sz = 0
        q_path = quote(saved_path, safe="")
        q_tid = quote(str(tid or ""), safe="")
        raw_url = f"/api/local-file?path={q_path}&mode=raw&cid={q_tid}&agent=codex"
        dl_url = f"/api/local-file?path={q_path}&mode=raw&download=1&cid={q_tid}&agent=codex"
        return {
            "id": item_id or ("gen_" + os.path.basename(saved_path)),
            "name": os.path.basename(saved_path) or "preview.png",
            "mime": mime,
            "size": int(sz or 0),
            "is_image": True,
            "url": raw_url,
            "downloadUrl": dl_url,
            "rawPath": saved_path.replace("\\", "/"),
            "generated": True,
        }
    if (obj.get("hasResult") or obj.get("result")) and tid and item_id:
        q_tid = quote(str(tid), safe="")
        q_id = quote(item_id, safe="")
        raw_url = f"/api/codex/generated-image?tid={q_tid}&id={q_id}"
        return {
            "id": item_id,
            "name": f"{item_id}.png",
            "mime": "image/png",
            "size": 0,
            "is_image": True,
            "url": raw_url,
            "downloadUrl": raw_url + "&download=1",
            "rawPath": "",
            "generated": True,
        }
    return None


def _codex_local_image_attachment(tid, raw_path):
    """若 Codex userMessage `localImage` 位于安全根目录内，返回标准图片附件对象。"""
    clean = _norm_path(raw_path or "")
    if not clean or not os.path.isfile(clean):
        return None
    try:
        upload_id = re.match(r"(att_[a-f0-9]{16})_", os.path.basename(clean))
        if upload_id:
            import attachments as att_mod
            meta, upload_path = att_mod.get_attachment(upload_id.group(1))
            if meta and meta.get("is_image") and os.path.samefile(clean, upload_path):
                return att_mod._compact_meta(meta)
        import workspace_fs as wfs
        ws_resolved, allowed, temp_roots, brain_roots = _collect_local_file_roots(cid=str(tid or ""))
        meta = wfs.resolve_local_file(
            clean, ws=ws_resolved, allowed_roots=allowed, temp_roots=temp_roots, brain_roots=brain_roots,
        )
        if meta.get("kind") != "image":
            return None
        abs_p = meta["abs_path"]
        q_path = quote(abs_p, safe="")
        q_tid = quote(str(tid or ""), safe="")
        raw_url = f"/api/local-file?path={q_path}&mode=raw&cid={q_tid}&agent=codex"
        return {
            "id": "loc_" + os.path.basename(abs_p),
            "name": meta["name"],
            "mime": meta["mime"],
            "size": int(meta["size"] or 0),
            "is_image": True,
            "url": raw_url,
            "downloadUrl": raw_url + "&download=1",
            "rawPath": abs_p.replace("\\", "/"),
        }
    except Exception:
        return None


def _flush_pending_gen_atts(out, last_user_pos, pending_gen_atts, pending_steps=None, pending_step_count=0, fallback_ts=0):
    if not pending_gen_atts:
        return
    for idx_back in range(len(out) - 1, last_user_pos, -1):
        if out[idx_back].get("role") == "model":
            cur_atts = list(out[idx_back].get("attachments") or [])
            _append_unique_atts(cur_atts, pending_gen_atts)
            out[idx_back]["attachments"] = cur_atts
            return
    synth = {
        "role": "model",
        "type": "imageGeneration",
        "time": dt.datetime.fromtimestamp(fallback_ts / 1000, TZH8).strftime("%H:%M") if fallback_ts else "",
        "ts": fallback_ts,
        "model": "",
        "text": "",
        "attachments": list(pending_gen_atts),
    }
    if pending_steps:
        synth["steps"] = list(pending_steps)
        synth["stepCount"] = int(pending_step_count or len(pending_steps))
    out.append(synth)


def _codex_item_to_step(it_type, obj, ts_ms, fallback_id=""):
    if not isinstance(obj, dict):
        return None
    item_id = str(obj.get("id") or fallback_id or "")
    if it_type == "reasoning":
        sm = " ".join(str(x) for x in (obj.get("summary") or []) if x).replace("\n", " ").strip()
        return {"id": item_id, "kind": "thought", "name": "思考", "summary": sm[:140], "ts": ts_ms}
    if it_type == "commandExecution":
        return {"id": item_id, "kind": "cmd", "name": "执行命令", "summary": str(obj.get("command") or "")[:160], "ts": ts_ms}
    if it_type == "fileChange":
        chs = obj.get("changes") or []
        names = ", ".join(str(c.get("path") or c.get("file") or "") for c in chs[:4] if isinstance(c, dict))
        return {"id": item_id, "kind": "file", "name": "修改文件", "summary": (names or (f"{len(chs)} 个文件" if chs else "工作区变更"))[:160], "ts": ts_ms}
    if it_type in ("mcpToolCall", "webSearch"):
        nm = str(obj.get("tool") or obj.get("server") or ("搜索" if it_type == "webSearch" else "工具"))
        sm = str(obj.get("query") or obj.get("arguments") or "")[:140]
        return {"id": item_id, "kind": "tool", "name": nm[:60], "summary": sm, "ts": ts_ms}
    if it_type in ("subAgentActivity", "collabAgentToolCall"):
        if str(obj.get("kind") or "").lower() == "completed" or item_id.startswith("subagent-completed-"):
            return None
        ap = str(obj.get("agentPath") or obj.get("prompt") or obj.get("agentThreadId") or "").strip()
        return {"id": item_id, "kind": "tool", "name": "子智能体", "summary": ap[:140], "ts": ts_ms}
    if it_type == "imageView":
        p = str(obj.get("path") or "")
        return {"id": item_id, "kind": "file", "name": "查看图片", "summary": (os.path.basename(p) or p)[:140], "ts": ts_ms}
    if it_type == "imageGeneration" or (it_type == "Extension" and obj.get("kind") == "image_gen.generation"):
        sp = str(obj.get("savedPath") or "")
        rp = str(obj.get("revisedPrompt") or "").strip()
        return {"id": item_id, "kind": "tool", "name": "生成图片", "summary": (os.path.basename(sp) or rp)[:140], "ts": ts_ms}
    if it_type == "contextCompaction":
        return {"id": item_id, "kind": "tool", "name": "压缩上下文", "summary": "", "ts": ts_ms}
    if it_type == "sleep":
        dur = int(obj.get("durationMs") or 0)
        return {"id": item_id, "kind": "tool", "name": "等待", "summary": (f"{dur / 1000:g}s" if dur > 0 else ""), "ts": ts_ms}
    return None


_CODEX_INJECTED_TAG_RE = re.compile(
    r"^<(environment_context|INSTRUCTIONS|permissions instructions|collaboration_mode|turn_aborted|user_instructions)\b[\s\S]*?</(?:environment_context|INSTRUCTIONS|permissions instructions|collaboration_mode|turn_aborted|user_instructions)>\s*$",
    re.I,
)


def _is_codex_injected_user_text(text):
    """识别 Codex 注入的系统/指令伪 user 文本块，避免污染对话历史。"""
    t = str(text or "").strip()
    if not t:
        return False
    if t.startswith("<") and ">" in t[:200] and t.endswith(">"):
        return True
    if t.startswith("# AGENTS.md instructions for ") and "<INSTRUCTIONS>" in t:
        return True
    return bool(_CODEX_INJECTED_TAG_RE.match(t))


def _clean_codex_user_text(text, has_atts=False):
    """当用户消息附带图片时移除 Codex 自动拼接的 `<image name=[Image #N]>` 占位行。"""
    t = str(text or "").strip()
    if not has_atts or not t:
        return t
    t = re.sub(r"(?:^|\r?\n)<image\s+name=\[Image #\d+\]>\s*(?=\r?\n|$)", "\n", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


_codex_turn_cache = TurnCache()


def _items_from_sqlite(h, tid, limit, full=False, *, history_only=False, dot=False):
    codex_mode = "default" if dot else str(_codex_prefs_get(tid).get("mode") or "default").strip()

    def parse(start, anchors, base_index):
        return _parse_codex_sqlite(h, tid, codex_mode, start, anchors, base_index, history_only)

    if full:
        rows, steps, count = parse(None, None, 0)
        return _with_idx(rows)[-limit:] if limit is not None else _with_idx(rows), steps, count
    own_snapshot = not h.in_transaction
    try:
        if own_snapshot:
            h.execute("BEGIN")
        return _codex_turn_cache.sqlite(h, tid, (codex_mode, history_only), parse, limit)
    finally:
        if own_snapshot:
            h.rollback()


def _parse_codex_sqlite(h, tid, codex_mode, start, anchors, base_index, history_only):
    out = []
    pending_steps = []
    pending_step_count = 0
    seen_step_ids = set()
    pending_gen_atts = []
    last_gen_ts = 0
    last_user_pos = -1
    q = (
        "select item_type,"
        "case when item_type='imageGeneration' then "
        "json_object('id',json_extract(item_json,'$.id'),'status',json_extract(item_json,'$.status'),"
        "'savedPath',json_extract(item_json,'$.savedPath'),'revisedPrompt',substr(coalesce(json_extract(item_json,'$.revisedPrompt'),''),1,200),"
        "'failure',json_extract(item_json,'$.failure'),'hasResult',case when length(coalesce(json_extract(item_json,'$.result'),''))>16 then 1 else 0 end) "
        "else item_json end as item_json,"
        "created_at_ms,rollout_ordinal from thread_items "
        "where thread_id=? and item_type in ('userMessage','agentMessage','reasoning','commandExecution','fileChange','mcpToolCall','webSearch','subAgentActivity','collabAgentToolCall','imageView','imageGeneration','contextCompaction','sleep','plan') "
        + ("and rollout_ordinal>=? " if start is not None else "")
        + "order by rollout_ordinal,created_at_ms"
    )
    for r in h.execute(q, (tid, start) if start is not None else (tid,)):
        try:
            o = json.loads(r["item_json"])
        except Exception:
            continue
        it = r["item_type"]
        ms = int(r["created_at_ms"] or 0)
        if it in ("reasoning", "commandExecution", "fileChange", "mcpToolCall", "webSearch", "subAgentActivity", "collabAgentToolCall", "imageView", "imageGeneration", "contextCompaction", "sleep"):
            step = _codex_item_to_step(it, o, ms, fallback_id=f"sq_{r['rollout_ordinal']}")
            if step:
                sid_k = step.get("id") or ""
                if not sid_k or sid_k not in seen_step_ids:
                    if sid_k:
                        seen_step_ids.add(sid_k)
                    pending_steps.append(step)
                    pending_step_count += 1
                    if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                        pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]
            if it == "imageGeneration":
                att_obj = _codex_image_gen_attachment(tid, o)
                if att_obj:
                    _append_unique_atts(pending_gen_atts, [att_obj])
                    last_gen_ts = ms or last_gen_ts
            continue

        msg_atts = []
        if it == "userMessage":
            parts = []
            for c in o.get("content", []):
                if c.get("type") in ("text", "input_text"):
                    parts.append(c.get("text", ""))
                elif c.get("type") == "localImage":
                    loc_att = _codex_local_image_attachment(tid, c.get("path"))
                    if loc_att:
                        _append_unique_atts(msg_atts, [loc_att])
            text = "\n".join(parts).strip()
            text = _clean_codex_user_text(text, has_atts=bool(msg_atts))
            # 过滤系统注入的上下文消息
            if (not text and not msg_atts) or _is_codex_injected_user_text(text):
                continue
            if pending_gen_atts:
                _flush_pending_gen_atts(out, last_user_pos, pending_gen_atts, pending_steps, pending_step_count, last_gen_ts)
                pending_gen_atts = []
                last_gen_ts = 0
            role = "user"
            last_user_pos = len(out)
            if anchors is not None and r["rollout_ordinal"] is not None:
                anchors.append((len(out), r["rollout_ordinal"]))
            pending_steps = []
            pending_step_count = 0
            seen_step_ids = set()
        else:
            text = (o.get("text") or "").strip()
            if not text:
                continue
            role = "model"
            if pending_gen_atts:
                msg_atts = list(pending_gen_atts)
                pending_gen_atts = []
                last_gen_ts = 0
        msg = {
            "role": role,
            "type": it,
            "time": dt.datetime.fromtimestamp(ms / 1000, TZH8).strftime("%H:%M") if ms else "",
            "ts": ms,
            "model": "",
            "text": text,
        }
        if role == "user" and o.get("clientId"):
            msg["codexClientId"] = o["clientId"]
        if msg_atts:
            msg["attachments"] = msg_atts
        if role == "model":
            if it == "plan":
                msg["planReview"] = {"plan": text, "ts": ms}
            elif codex_mode == "plan":
                pm = re.search(r"<proposed_plan>([\s\S]*?)</proposed_plan>", text)
                if pm and pm.group(1).strip():
                    msg["planReview"] = {"plan": pm.group(1).strip(), "ts": ms}
            if pending_steps:
                msg["steps"] = list(pending_steps)
                msg["stepCount"] = int(pending_step_count or len(pending_steps))
                pending_steps = []
                pending_step_count = 0
                seen_step_ids = set()
        out.append(msg)
    if pending_gen_atts:
        _flush_pending_gen_atts(out, last_user_pos, pending_gen_atts, pending_steps, pending_step_count, last_gen_ts)
        pending_steps = []
        pending_step_count = 0
        seen_step_ids = set()
    # 仅 Plan 模式且位于会话末尾的计划卡片才可作为 pending 审批卡，其余（含历史轮次）一律标为 resolved
    active_codex_ids = set()
    last_out_idx = len(out) - 1
    for i, m in enumerate(out):
        pr = m.get("planReview")
        if pr and isinstance(pr, dict) and pr.get("plan"):
            pid = f"codex_p_{tid}_{m.get('ts') or (base_index + i)}"
            if not history_only and codex_mode == "plan" and i == last_out_idx:
                rec = _ix_mgr().upsert_static(pid, "codex", tid, "plan_review", [], plan=pr["plan"], created_ms=m.get("ts") or 0)
                m["planReview"] = {**rec, "ts": m.get("ts") or 0}
                if rec.get("status") == "pending":
                    active_codex_ids.add(rec["interactionId"])
            else:
                pr["interactionId"] = pid
                pr["status"] = "resolved"
                pr["approved"] = True
    if not history_only:
        _ix_mgr().sync_static_active("codex", tid, active_codex_ids)
    return out, list(pending_steps), int(pending_step_count or len(pending_steps))


def _items_from_rollout(path, limit, full=False, tid_hint=""):
    path = _norm_path(path)
    if not path or not os.path.isfile(path):
        return [], [], 0

    def parse(start, anchors, base_index):
        return _parse_codex_rollout(path, tid_hint, start, anchors)

    if full:
        rows, steps, count = parse(None, None, 0)
        return _with_idx(rows)[-limit:] if limit is not None else _with_idx(rows), steps, count
    return _codex_turn_cache.rollout(path, tid_hint, parse, limit)


def _parse_codex_rollout(path, tid_hint, start, anchors):
    """旧会话兜底：从 rollout jsonl 解析 user/assistant 消息、生成图片与执行步骤。"""
    out = []
    pending_steps = []
    pending_step_count = 0
    seen_ids = set()
    pending_gen_atts = []
    last_gen_ts = 0
    last_user_pos = -1
    path = _norm_path(path)
    if not path or not os.path.exists(path):
        return out, pending_steps, 0
    with open(path, "rb") as f:
        offset, line_no = start or (0, 0)
        f.seek(offset)
        for line_i, raw in enumerate(f, start=line_no):
            line_offset = offset
            offset += len(raw)
            try:
                o = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                continue
            otype = o.get("type")
            p = o.get("payload", {})
            ts = o.get("timestamp", "")
            ts_ms = _iso_ms(ts)
            if otype == "event_msg" and isinstance(p, dict) and p.get("type") == "item_completed":
                it_obj = p.get("item") or {}
                it_tp = str(it_obj.get("type") or "")
                if it_tp == "imageGeneration" or (it_tp == "Extension" and it_obj.get("kind") == "image_gen.generation"):
                    step_ig = _codex_item_to_step(it_tp, it_obj, ts_ms, fallback_id=f"ro_ig_{line_i}")
                    if step_ig:
                        sid_k = step_ig.get("id") or ""
                        if not sid_k or sid_k not in seen_ids:
                            if sid_k:
                                seen_ids.add(sid_k)
                            pending_steps.append(step_ig)
                            pending_step_count += 1
                            if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                                pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]
                    eff_tid = str(p.get("thread_id") or tid_hint or "").strip()
                    att_obj = _codex_image_gen_attachment(eff_tid, it_obj)
                    if att_obj:
                        _append_unique_atts(pending_gen_atts, [att_obj])
                        last_gen_ts = ts_ms or last_gen_ts
                continue
            if otype != "response_item":
                continue
            pt = str(p.get("type") or "")
            if pt == "reasoning":
                sm = " ".join(str(x.get("text") if isinstance(x, dict) else x) for x in (p.get("summary") or []) if x).replace("\n", " ").strip()
                sid_k = str(p.get("id") or f"ro_th_{line_i}")
                if sid_k not in seen_ids:
                    seen_ids.add(sid_k)
                    pending_steps.append({"id": sid_k, "kind": "thought", "name": "思考", "summary": sm[:140], "ts": ts_ms})
                    pending_step_count += 1
                    if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                        pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]
                continue
            if pt in ("function_call", "custom_tool_call"):
                nm = str(p.get("name") or "tool")
                args_str = str(p.get("arguments") or p.get("input") or "")
                parsed = _parse_json_maybe(args_str)
                st_obj = _agy_summarize_tool_call({"name": nm, "args": parsed if isinstance(parsed, dict) and parsed else {"input": args_str}})
                sid_k = str(p.get("call_id") or p.get("id") or f"ro_tc_{line_i}")
                if sid_k not in seen_ids:
                    seen_ids.add(sid_k)
                    st_obj["id"] = sid_k
                    st_obj["ts"] = ts_ms
                    pending_steps.append(st_obj)
                    pending_step_count += 1
                    if len(pending_steps) > MAX_TURN_STEPS_KEEP:
                        pending_steps = pending_steps[-MAX_TURN_STEPS_KEEP:]
                continue
            if pt != "message" or p.get("role") not in ("user", "assistant"):
                continue
            parts = []
            for c in p.get("content", []):
                if c.get("type") in ("input_text", "output_text", "text"):
                    parts.append(c.get("text", ""))
            text = "\n".join(parts).strip()
            is_u = (p["role"] == "user")
            msg_atts = []
            for c in p.get("content", []):
                if is_u and isinstance(c, dict) and c.get("type") in ("localImage", "local_image") and c.get("path"):
                    loc_att = _codex_local_image_attachment(tid_hint, c.get("path"))
                    if loc_att:
                        _append_unique_atts(msg_atts, [loc_att])
            if is_u:
                text = _clean_codex_user_text(text, has_atts=bool(msg_atts))
            if (not text and not msg_atts) or (is_u and _is_codex_injected_user_text(text)):
                continue
            if is_u:
                if pending_gen_atts:
                    _flush_pending_gen_atts(out, last_user_pos, pending_gen_atts, pending_steps, pending_step_count, last_gen_ts)
                    pending_gen_atts = []
                    last_gen_ts = 0
                last_user_pos = len(out)
                if anchors is not None:
                    anchors.append((len(out), (line_offset, line_i)))
                pending_steps = []
                pending_step_count = 0
                seen_ids = set()
            elif pending_gen_atts:
                msg_atts = list(pending_gen_atts)
                pending_gen_atts = []
                last_gen_ts = 0
            msg = {
                "role": "user" if is_u else "model",
                "type": "message",
                "time": ts[11:16] if ts else "",
                "ts": ts_ms,
                "model": "",
                "text": text,
            }
            if msg_atts:
                msg["attachments"] = msg_atts
            if not is_u and pending_steps:
                msg["steps"] = list(pending_steps)
                msg["stepCount"] = int(pending_step_count or len(pending_steps))
                pending_steps = []
                pending_step_count = 0
                seen_ids = set()
            out.append(msg)
    if pending_gen_atts:
        _flush_pending_gen_atts(out, last_user_pos, pending_gen_atts, pending_steps, pending_step_count, last_gen_ts)
        pending_steps = []
        pending_step_count = 0
        seen_ids = set()
    return out, list(pending_steps), int(pending_step_count or len(pending_steps))


_codex_turns_lock = threading.Lock()
_codex_active_turns = {}  # tid -> active app-server turn state
_codex_cid_locks = {}     # tid -> Lock
_codex_live_steps = {}    # tid -> list[step]
_codex_live_step_counts = {}  # tid -> int (uncapped true count)
_codex_live_ts = {}       # tid -> {"ts": int, "seq": int}
_codex_stream_lock = threading.Lock()
_codex_stream_subs = {}   # tid -> set[queue.Queue]
_codex_live_state = {}    # tid -> {"text": str, "steps": list, "planSteps": list, "planText": str, "planReview": dict|None, "ts": int, "seq": int}


_desktop_observers = DesktopObservers()


def _codex_stream_emit(tid, ev):
    with _codex_stream_lock:
        _, ev_with_id = _sse_buf().record(f"codex:{tid}", ev)
        for q in _codex_stream_subs.get(tid) or ():
            _put_sse_queue_ring(q, ev_with_id)


class _CodexDesktopLocked(RuntimeError):
    """Codex 桌面客户端正在持有该会话写锁。"""


def _codex_writer_conflict(message, tid):
    detail = message.lower()
    return ("already has an active writer" in detail or "thread-writer-locks" in detail
            or ("access is denied" in detail and _codex_writer_lock_held(tid)))


def _codex_cid_lock(tid):
    with _codex_turns_lock:
        lk = _codex_cid_locks.get(tid)
        if lk is None:
            lk = threading.Lock()
            _codex_cid_locks[tid] = lk
        return lk


def _codex_is_running(tid):
    with _codex_turns_lock:
        return tid in _codex_active_turns


def _codex_get_live_steps(tid):
    with _codex_turns_lock:
        return list(_codex_live_steps.get(tid) or ())


def _codex_get_live_step_count(tid):
    with _codex_turns_lock:
        return max(int(_codex_live_step_counts.get(tid) or 0), len(_codex_live_steps.get(tid) or ()))


def _codex_build_input_blocks(content, attachments=None):
    raw_content = str(content or "")
    if not attachments:
        t = raw_content.strip()
        if not t:
            return [], [], ""
        return [{"type": "text", "text": t}], [], raw_content
    import attachments as att_mod
    augmented, att_metas = att_mod.build_text_with_attachments(raw_content, attachments)
    blocks = []
    if augmented.strip():
        blocks.append({"type": "text", "text": augmented})
    for meta, abs_path in att_mod._resolve_ids(attachments):
        if meta.get("is_image") and abs_path:
            blocks.append({"type": "localImage", "path": abs_path})
    return blocks, att_metas, augmented


def _codex_review_mode(tid, change=None):
    if not re.fullmatch(r"[\w-]{1,128}", str(tid or "")):
        raise ValueError("请先选择 Codex 会话")
    with _codex_cid_lock(tid):
        if _draft_resolve_id(tid) != tid:
            raise InteractionConflict("草稿已转为正式会话，请重新打开待处理")
        prefs = _codex_prefs_get(tid)
        revision = prefs.get("reviewVersion") or "initial"
        if change is not None:
            if prefs.get("reviewPolicy") == "readonly":
                raise ValueError("协作评审为只读，不能在这里升级权限")
            if change.get("version") != revision:
                raise InteractionConflict("另一端已修改审批策略，请重新核对")
            if type(change.get("enabled")) is not bool or change.get("confirmed") is not True:
                raise ValueError("请明确确认本会话的执行权限")
            revision = uuid.uuid4().hex
            prefs = _codex_prefs_set(tid, {"reviewPolicy": "workspace" if change["enabled"] else "full",
                                           "reviewVersion": revision})
        with _codex_turns_lock:
            st = _codex_active_turns.get(tid)
            active = ("workspace" if st.get("manual_review") else "full") if st else ""
        if not active and _codex_writer_lock_held(tid):
            active = "desktop"
        return {"sessionId": tid, "version": revision, "readOnly": prefs.get("reviewPolicy") == "readonly",
                "enabled": prefs.get("reviewPolicy") == "workspace",
                "active": active}


def _codex_access_params(manual, *, turn=False):
    if manual == "readonly":
        return {"approvalPolicy": "never", **({"sandboxPolicy": {"type":"readOnly", "networkAccess":False}} if turn else {"sandbox":"read-only"})}
    if turn:
        sandbox = {"sandboxPolicy": {"type": "workspaceWrite", "networkAccess": False}
                   if manual else {"type": "dangerFullAccess"}}
    else:
        sandbox = {"sandbox": "workspace-write" if manual else "danger-full-access"}
    if manual:
        return {**sandbox, "approvalPolicy": "on-request", "approvalsReviewer": "user"}
    return {**sandbox, "approvalPolicy": "never"}


def _verify_codex_review(response, policy=True):
    result = response.get("result") or {}
    if policy == "readonly":
        sandbox = result.get("sandbox") or {}
        if result.get("approvalPolicy") != "never" or sandbox.get("type") != "readOnly" or sandbox.get("networkAccess"):
            raise ValueError("当前 Codex 没有确认只读沙箱，已停止提交")
        return
    if (result.get("approvalPolicy") != "on-request" or result.get("approvalsReviewer") != "user"
            or (result.get("sandbox") or {}).get("type") != "workspaceWrite"):
        raise ValueError("当前 Codex 未确认工作区权限及人工审批，已停止提交")


def _codex_wait_approval(proc, stdin_lock, tid, state, msg, requested_turn=None):
    """Keep the JSON-RPC read loop alive while an individual request awaits the owner."""
    rid, method, params = msg["id"], msg["method"], msg.get("params") or {}
    original = state.get("turn_id") if requested_turn is None else requested_turn
    turn_id = str(params.get("turnId") or original or "")
    item_id = str(params.get("itemId") or "")
    rec, allow = None, False

    def valid():
        return (proc.poll() is None and not state.get("cancel_sent")
                and state.get("turn_id") == turn_id and _codex_active_turns.get(tid) is state)

    try:
        if not (turn_id and valid() and str(params.get("threadId") or params.get("conversationId") or tid) == tid):
            return
        info = {**params, "changes": (state.get("approval_changes") or {}).get(item_id)}
        review = codex_review_details(method, info, state.get("cwd"))
        rec, _ = _ix_mgr().create_live("codex", tid, "permission", [], turn_id=turn_id, rpc_id=rid,
                                       review=review, timeout_s=600, guard=valid)
        iid = rec["interactionId"]
        # No command, path, version or token in the replayable stream or webhook.
        _codex_stream_emit(tid, {"type": "approval_pending", "interactionId": iid})
        _emit_bus_event("session.interaction.permission", subject=f"codex:{tid}",
                        agent="codex", sessionId=tid, turnId=turn_id, interactionId=iid, expiresMs=rec["expiresMs"])
        answer = _ix_mgr().wait_for_response(iid, timeout_s=600, abort_check=lambda: not valid())
        allow = bool(answer and answer.get("action") == "allow_once")
    finally:
        try:
            with stdin_lock:
                if proc.stdin and not proc.stdin.closed:
                    result = codex_review_result(method, params, granted=allow and valid())
                    proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "result": result}, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
        finally:
            if rec:
                _ix_mgr().expire_by_id(rec["interactionId"])
                _codex_stream_emit(tid, {"type": "interaction_resolved", "interactionId": rec["interactionId"]})


def _codex_handle_server_request(proc, stdin_lock, msg, tid="", state=None):
    rid = msg.get("id")
    method = str(msg.get("method") or "")
    params = msg.get("params") or {}
    if method in CODEX_APPROVALS:
        if tid and state is not None:
            threading.Thread(target=_codex_wait_approval, args=(proc, stdin_lock, tid, state, msg, state.get("turn_id") or ""),
                             daemon=True).start()
            return
        resp = {"jsonrpc": "2.0", "id": rid, "result": codex_review_result(method, params)}
    elif method == "mcpServer/elicitation/request":
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"action": "decline"}}
    elif method == "item/tool/requestUserInput":
        questions = normalize_codex_user_input(params)
        if questions and tid and state is not None:
            turn_id = str(params.get("turnId") or state.get("turn_id") or "")

            def _wait_user_input():
                rec, _ = _ix_mgr().create_live("codex", tid, "question", questions, turn_id=turn_id, rpc_id=rid)
                _codex_stream_emit(tid, {"type": "interaction", "interaction": rec})
                _emit_bus_event(
                    "session.interaction.question",
                    subject=f"codex:{tid}",
                    agent="codex",
                    sessionId=tid,
                    turnId=turn_id,
                    interactionId=rec["interactionId"],
                    question=questions[0].get("question", ""),
                )
                ans = _ix_mgr().wait_for_response(
                    rec["interactionId"],
                    timeout_s=900,
                    abort_check=lambda: proc.poll() is not None or state.get("cancel_sent"),
                )
                if isinstance(ans, dict):
                    rpc_ans = build_codex_rpc_answers(questions, ans.get("answers"))
                else:
                    rpc_ans = {"answers": {}}
                reply = {"jsonrpc": "2.0", "id": rid, "result": rpc_ans}
                try:
                    with stdin_lock:
                        if proc.stdin and not proc.stdin.closed:
                            proc.stdin.write(json.dumps(reply, ensure_ascii=False) + "\n")
                            proc.stdin.flush()
                    _codex_stream_emit(tid, {"type": "interaction_resolved", "interactionId": rec["interactionId"]})
                except Exception:
                    pass

            threading.Thread(target=_wait_user_input, daemon=True).start()
            return
        resp = {"jsonrpc": "2.0", "id": rid, "result": {"answers": {}}}
    else:
        resp = {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Unsupported server request: {method}"}}
    try:
        with stdin_lock:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.write(json.dumps(resp, ensure_ascii=False) + "\n")
                proc.stdin.flush()
    except Exception:
        pass


def _codex_close_proc(proc, stdin_lock=None):
    try:
        with (stdin_lock or threading.Lock()):
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def _codex_extract_thread_id(params):
    """Extract threadId from Codex app-server JSON-RPC notification/request params."""
    if not isinstance(params, dict):
        return ""
    for k in ("threadId", "thread_id"):
        v = params.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    for sub_k in ("turn", "item", "msg"):
        sub = params.get(sub_k)
        if isinstance(sub, dict):
            for k in ("threadId", "thread_id"):
                v = sub.get(k)
                if isinstance(v, str) and v.strip():
                    return v.strip()
    th = params.get("thread")
    if isinstance(th, dict):
        v = th.get("id")
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _codex_record_notification_step(tid, method, params):
    notif_tid = _codex_extract_thread_id(params)
    if notif_tid and notif_tid != tid:
        return
    now_ms = int(time.time() * 1000)
    if method:
        with _codex_turns_lock:
            cur_meta = _codex_live_ts.get(tid) or {}
            _codex_live_ts[tid] = {"ts": now_ms, "seq": int(cur_meta.get("seq") or 0) + 1}

    if method == "item/agentMessage/delta":
        delta = str((params or {}).get("delta") or "")
        if delta:
            with _codex_stream_lock:
                st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                st["thought_open"] = False
                st["bgSummary"] = ""
                if st.get("msg_boundary"):
                    if st["text"] and not st["text"].endswith("\n") and not delta.startswith("\n"):
                        delta = "\n\n" + delta
                    st["msg_boundary"] = False
                st["text"] += delta
                st["ts"] = now_ms
                st["seq"] = int(st.get("seq") or 0) + 1
                snap_text, snap_steps, snap_ps, snap_pr = st["text"], list(st["steps"]), list(st.get("planSteps") or []), st.get("planReview")
            _wal.update("codex", tid, text=snap_text, steps=snap_steps, plan_steps=snap_ps, plan_review=snap_pr)
            _codex_stream_emit(tid, {"type": "delta", "text": delta, "ts": now_ms})
        return

    if method == "turn/plan/updated":
        plan_steps, expl = normalize_codex_plan(params)
        with _codex_stream_lock:
            st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "turnTs": now_ms, "seq": 0})
            st["planSteps"] = plan_steps
            st["ts"] = now_ms
            st["seq"] = int(st.get("seq") or 0) + 1
            turn_ts = int(st.get("turnTs") or now_ms)
        if plan_steps:
            _record_turn_plan("codex", tid, plan_steps, expl, ts_ms=now_ms, turn_ts=turn_ts)
        _wal.update("codex", tid, plan_steps=plan_steps)
        _codex_stream_emit(tid, {"type": "plan_steps", "planSteps": plan_steps, "explanation": expl, "ts": now_ms})
        return

    if method == "item/plan/delta":
        delta = str((params or {}).get("delta") or "")
        if delta and str(_codex_prefs_get(tid).get("mode") or "default").strip() == "plan":
            with _codex_stream_lock:
                st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                st["planText"] = str(st.get("planText") or "") + delta
                st["planReview"] = {"plan": st["planText"], "ts": now_ms}
                st["ts"] = now_ms
                st["seq"] = int(st.get("seq") or 0) + 1
                full_plan = st["planText"]
            _wal.update("codex", tid, plan_review={"plan": full_plan, "ts": now_ms})
            _codex_stream_emit(tid, {"type": "plan_delta", "delta": delta, "planReview": {"plan": full_plan, "ts": now_ms}, "ts": now_ms})
        return

    if method == "item/completed":
        it = (params or {}).get("item") or {}
        it_type = str(it.get("type") or "")
        if it_type == "reasoning":
            it_id = str(it.get("id") or "")
            sm = " ".join(str(x) for x in (it.get("summary") or []) if x).replace("\n", " ").strip()
            if it_id and sm:
                updated_step = None
                with _codex_turns_lock:
                    arr = _codex_live_steps.get(tid) or []
                    for x in arr:
                        if x.get("id") == it_id:
                            x["summary"] = sm[:160]
                            x["ts"] = now_ms
                            updated_step = dict(x)
                            break
                    steps_copy = list(arr)
                    step_cnt = max(int(_codex_live_step_counts.get(tid) or 0), len(arr))
                if updated_step:
                    with _codex_stream_lock:
                        st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                        st["bgSummary"] = ""
                        st["steps"] = steps_copy
                        st["step_count"] = step_cnt
                        st["ts"] = now_ms
                    _wal.update("codex", tid, steps=steps_copy)
                    _codex_stream_emit(tid, {"type": "step", "step": updated_step, "stepCount": step_cnt, "ts": now_ms})
            return
        if it_type == "imageGeneration" or (it_type == "Extension" and it.get("kind") == "image_gen.generation"):
            it_id = str(it.get("id") or "")
            step_ig = _codex_item_to_step(it_type, it, now_ms, fallback_id=it_id or f"cx_ig_{now_ms}")
            if step_ig:
                with _codex_turns_lock:
                    arr = _codex_live_steps.setdefault(tid, [])
                    cnt = int(_codex_live_step_counts.get(tid) or len(arr))
                    existing_st = next((x for x in arr if it_id and x.get("id") == it_id), None)
                    if existing_st is not None:
                        existing_st.update({k: v for k, v in step_ig.items() if v != ""})
                        emitted_st = dict(existing_st)
                    else:
                        cnt += 1
                        arr.append(step_ig)
                        _codex_live_step_counts[tid] = cnt
                        if len(arr) > MAX_TURN_STEPS_KEEP:
                            _codex_live_steps[tid] = arr[-MAX_TURN_STEPS_KEEP:]
                        emitted_st = dict(step_ig)
                    steps_copy = list(_codex_live_steps[tid])
                    step_cnt = max(int(_codex_live_step_counts.get(tid) or 0), len(steps_copy))
                with _codex_stream_lock:
                    st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "attachments": [], "ts": now_ms, "seq": 0})
                    st["steps"] = steps_copy
                    st["step_count"] = step_cnt
                    st["ts"] = now_ms
                _wal.update("codex", tid, steps=steps_copy)
                _codex_stream_emit(tid, {"type": "step", "step": emitted_st, "stepCount": step_cnt, "ts": now_ms})
            att_obj = _codex_image_gen_attachment(tid, it)
            if att_obj:
                with _codex_stream_lock:
                    st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "attachments": [], "ts": now_ms, "seq": 0})
                    atts_list = st.setdefault("attachments", [])
                    _append_unique_atts(atts_list, [att_obj])
                    st["ts"] = now_ms
                    st["seq"] = int(st.get("seq") or 0) + 1
                _codex_stream_emit(tid, {"type": "media", "attachment": att_obj, "ts": now_ms})
            return
        if it_type == "agentMessage":
            with _codex_stream_lock:
                st = _codex_live_state.get(tid)
                if st and st.get("text"):
                    st["msg_boundary"] = True
            return
        if it_type == "plan":
            ptxt = str(it.get("text") or "").strip()
            if ptxt and str(_codex_prefs_get(tid).get("mode") or "default").strip() == "plan":
                rec = _ix_mgr().upsert_static(f"codex_p_{tid}_{now_ms}", "codex", tid, "plan_review", [], plan=ptxt, created_ms=now_ms)
                pr_obj = {**rec, "ts": now_ms}
                with _codex_stream_lock:
                    st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                    st["planText"] = ptxt
                    st["planReview"] = pr_obj
                    st["ts"] = now_ms
                _wal.update("codex", tid, plan_review=pr_obj, force=True)
                _codex_stream_emit(tid, {"type": "plan_review", "planReview": pr_obj, "ts": now_ms})
                _emit_bus_event("session.interaction.plan_ready", subject=f"codex:{tid}", agent="codex", sessionId=tid)
        return

    if method in ("item/reasoning/summaryTextDelta", "item/reasoning/textDelta"):
        delta = str((params or {}).get("delta") or "").replace("\n", " ").strip()
        if delta:
            item_id = str((params or {}).get("itemId") or "")
            with _codex_turns_lock:
                arr = _codex_live_steps.setdefault(tid, [])
                cnt = int(_codex_live_step_counts.get(tid) or len(arr))
                target = None
                if item_id:
                    target = next((x for x in arr if x.get("id") == item_id), None)
                if target is not None:
                    target["summary"] = (f"{target.get('summary') or ''} {delta}".strip())[:160]
                    target["ts"] = now_ms
                    step = dict(target)
                elif not item_id and arr and arr[-1].get("kind") == "thought":
                    with _codex_stream_lock:
                        t_open = bool((_codex_live_state.get(tid) or {}).get("thought_open"))
                    if t_open:
                        arr[-1]["summary"] = (f"{arr[-1].get('summary') or ''} {delta}".strip())[:160]
                        arr[-1]["ts"] = now_ms
                        step = dict(arr[-1])
                    else:
                        cnt += 1
                        step = {"id": f"cx_th_{cnt}", "kind": "thought", "name": "思考", "summary": delta[:140], "ts": now_ms}
                        arr.append(step)
                        _codex_live_step_counts[tid] = cnt
                        step = dict(step)
                else:
                    cnt += 1
                    step = {"id": item_id or f"cx_th_{cnt}", "kind": "thought", "name": "思考", "summary": delta[:140], "ts": now_ms}
                    arr.append(step)
                    _codex_live_step_counts[tid] = cnt
                    step = dict(step)
                if len(arr) > MAX_TURN_STEPS_KEEP:
                    _codex_live_steps[tid] = arr[-MAX_TURN_STEPS_KEEP:]
                steps_copy = list(_codex_live_steps[tid])
                step_cnt = max(int(_codex_live_step_counts.get(tid) or 0), len(steps_copy))
            with _codex_stream_lock:
                st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": True, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                st["bgSummary"] = ""
                st["steps"] = steps_copy
                st["step_count"] = step_cnt
                st["thought_open"] = True
                st["ts"] = now_ms
            _wal.update("codex", tid, steps=steps_copy)
            _codex_stream_emit(tid, {"type": "step", "step": step, "stepCount": step_cnt, "ts": now_ms})
        return
    if method == "item/started":
        it = (params or {}).get("item") or {}
        tp = str(it.get("type") or "")
        step = _codex_item_to_step(tp, it, now_ms, fallback_id=f"cx_{now_ms}_{int(time.monotonic() * 1000) % 100000}")
        if step:
            sid_k = step.get("id") or ""
            with _codex_turns_lock:
                arr = _codex_live_steps.setdefault(tid, [])
                cnt = int(_codex_live_step_counts.get(tid) or len(arr))
                existing = next((x for x in arr if sid_k and x.get("id") == sid_k), None)
                if existing is not None:
                    existing.update({k: v for k, v in step.items() if v != ""})
                    emitted = dict(existing)
                else:
                    cnt += 1
                    arr.append(step)
                    _codex_live_step_counts[tid] = cnt
                    if len(arr) > MAX_TURN_STEPS_KEEP:
                        _codex_live_steps[tid] = arr[-MAX_TURN_STEPS_KEEP:]
                    emitted = dict(step)
                steps_copy = list(_codex_live_steps[tid])
                step_cnt = max(int(_codex_live_step_counts.get(tid) or 0), len(steps_copy))
            with _codex_stream_lock:
                st = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                st["bgSummary"] = ""
                st["steps"] = steps_copy
                st["step_count"] = step_cnt
                st["thought_open"] = (tp == "reasoning")
                st["ts"] = now_ms
            _wal.update("codex", tid, steps=steps_copy)
            _codex_stream_emit(tid, {"type": "step", "step": emitted, "stepCount": step_cnt, "ts": now_ms})


def _codex_apply_mode_to_turn_params(turn_params, prefs, fallback_model=""):
    mode = str((prefs or {}).get("mode") or "").strip().lower()
    if mode not in ("plan", "default"):
        return
    if mode == "plan":
        mdl = str((prefs or {}).get("model") or fallback_model or "").strip()
        if mdl:
            turn_params["collaborationMode"] = {
                "mode": "plan",
                "settings": {
                    "model": mdl,
                    "reasoning_effort": (prefs or {}).get("effort") or None,
                    "developer_instructions": None,
                },
            }


def _codex_probe_background_activity(tid, since_ms=0):
    """只读探测 Codex 父线程及其子智能体 rollout 文件写入与活跃状态，防止子代理运行期间超时误杀。"""
    now_ms = int(time.time() * 1000)
    since = int(since_ms or 0)
    latest_mtime_ms = 0
    total_bytes = 0
    active_subagents = 0

    def _norm_path(rp):
        s = str(rp or "").strip()
        if s.startswith("\\\\?\\"):
            s = s[4:]
        return s

    s = None
    child_rows = []
    parent_rp = ""
    try:
        s = _sqlite_ro(CODEX_STATE, row_factory=sqlite3.Row)
        prow = s.execute("SELECT rollout_path, updated_at_ms, updated_at FROM threads WHERE id = ?", (tid,)).fetchone()
        if prow:
            parent_rp = _norm_path(prow[0])
            um = int(prow[1] or (int(prow[2] or 0) * 1000))
            if um > latest_mtime_ms and (not since or um >= since - 5000):
                latest_mtime_ms = um
        like_pat = f'%"parent_thread_id":"{tid}"%'
        for cr in s.execute(
            "SELECT id, rollout_path, updated_at_ms, updated_at FROM threads "
            "WHERE attached_thread_parent_id = ? OR source LIKE ? "
            "ORDER BY COALESCE(updated_at_ms, updated_at * 1000) DESC LIMIT 16",
            (tid, like_pat),
        ):
            child_rows.append((
                str(cr[0] or ""),
                _norm_path(cr[1]),
                int(cr[2] or (int(cr[3] or 0) * 1000)),
            ))
    except Exception:
        pass
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

    for rp in ([parent_rp] if parent_rp else []):
        try:
            st = os.stat(rp)
            mt_ms = int(st.st_mtime * 1000)
            total_bytes += int(st.st_size)
            if mt_ms > latest_mtime_ms:
                latest_mtime_ms = mt_ms
        except OSError:
            pass

    for _, rp, um in child_rows:
        c_ms = int(um or 0)
        if rp:
            try:
                st = os.stat(rp)
                mt_ms = int(st.st_mtime * 1000)
                total_bytes += int(st.st_size)
                if mt_ms > c_ms:
                    c_ms = mt_ms
            except OSError:
                pass
        if c_ms > latest_mtime_ms and (not since or c_ms >= since - 5000):
            latest_mtime_ms = c_ms
        if c_ms > 0 and (now_ms - c_ms) <= 180000 and (not since or c_ms >= since - 5000):
            active_subagents += 1

    sig = f"{latest_mtime_ms}:{total_bytes}:{active_subagents}"
    summary = f"{active_subagents} 个子代理运行中" if active_subagents > 0 else ""
    return {
        "latest_mtime_ms": int(latest_mtime_ms or 0),
        "signature": sig,
        "active_subagents": int(active_subagents),
        "active_tasks": 0,
        "summary": summary,
    }


def _codex_drive_turn(tid, state):
    proc = state["proc"]
    stdin_lock = state["stdin_lock"]
    msg_q = state["msg_q"]
    turn_started_ms = int(time.time() * 1000)
    last_activity_ts = time.monotonic()
    last_bg_probe_ts = 0.0
    last_bg_mtime_ms = turn_started_ms
    last_bg_sig = ""
    last_hb_emit_ts = 0.0
    raw_idle = str(os.environ.get("CODEX_IDLE_TIMEOUT_S", "") or "").strip()
    try:
        idle_limit = max(2.0, float(raw_idle)) if raw_idle else 1800.0
    except Exception:
        idle_limit = 1800.0
    bg_silent_trigger = min(20.0, max(0.35, idle_limit * 0.25))
    bg_probe_interval = min(15.0, max(0.35, idle_limit * 0.2))
    turn_completed_clean = False
    interrupted_recorded = False
    turn_error_msg = ""

    def _snapshot_codex_wal():
        w = _wal.read("codex", tid) or {}
        with _codex_turns_lock:
            ls_steps = list(_codex_live_steps.get(tid) or ())
        with _codex_stream_lock:
            st_cur = dict(_codex_live_state.get(tid) or {})
        merged = dict(w) if isinstance(w, dict) else {}
        if st_cur.get("text") and len(str(st_cur.get("text") or "")) >= len(str(merged.get("text") or "")):
            merged["text"] = str(st_cur["text"])
        eff_steps = st_cur.get("steps") or ls_steps
        if eff_steps:
            merged["steps"] = list(eff_steps)
        if st_cur.get("planSteps"):
            merged["planSteps"] = list(st_cur["planSteps"])
        if st_cur.get("planReview"):
            merged["planReview"] = st_cur["planReview"]
        return merged

    _emit_bus_event("session.turn.started", subject=f"codex:{tid}", agent="codex", sessionId=tid, turnId=state.get("turn_id", ""))
    try:
        while True:
            try:
                line = msg_q.get(timeout=1.0)
            except queue.Empty:
                now_mono = time.monotonic()
                if state.get("cancel_sent"):
                    c_ts = state.get("cancel_ts")
                    if c_ts is None:
                        state["cancel_ts"] = now_mono
                        c_ts = now_mono
                    if (now_mono - float(c_ts)) >= 8.0:
                        _codex_close_proc(proc, stdin_lock)
                        break
                if proc.poll() is not None and msg_q.empty():
                    break
                if proc.poll() is None and (now_mono - last_activity_ts) >= bg_silent_trigger and (now_mono - last_bg_probe_ts) >= bg_probe_interval:
                    last_bg_probe_ts = now_mono
                    bg = _codex_probe_background_activity(tid, since_ms=turn_started_ms)
                    now_ms = int(time.time() * 1000)
                    bg_mtime = int(bg.get("latest_mtime_ms") or 0)
                    bg_sig = str(bg.get("signature") or "")
                    bg_alive = bool(bg.get("active_subagents", 0) > 0)
                    progressed = bool(
                        (bg_mtime > last_bg_mtime_ms)
                        or (bg_sig and bg_sig != last_bg_sig and bg_mtime >= turn_started_ms - 5000)
                    )
                    if progressed or (bg_alive and bg_mtime >= turn_started_ms - 600000 and (now_ms - bg_mtime) < max(idle_limit, 300.0) * 1000):
                        if bg_mtime > last_bg_mtime_ms:
                            last_bg_mtime_ms = bg_mtime
                        if bg_sig:
                            last_bg_sig = bg_sig
                        last_activity_ts = now_mono
                        with _codex_stream_lock:
                            st_hb = _codex_live_state.setdefault(tid, {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": now_ms, "seq": 0})
                            st_hb["ts"] = now_ms
                            if bg.get("summary"):
                                st_hb["bgSummary"] = str(bg["summary"])
                        _wal.update("codex", tid)
                        if progressed or (now_mono - last_hb_emit_ts) >= 30.0:
                            last_hb_emit_ts = now_mono
                            _codex_stream_emit(tid, {
                                "type": "heartbeat",
                                "ts": now_ms,
                                "activeSubagents": int(bg.get("active_subagents") or 0),
                                "activeTasks": 0,
                                "summary": str(bg.get("summary") or ""),
                            })
                if (now_mono - last_activity_ts) >= idle_limit and proc.poll() is None:
                    bg_fin = _codex_probe_background_activity(tid, since_ms=turn_started_ms)
                    now_ms = int(time.time() * 1000)
                    bf_mtime = int(bg_fin.get("latest_mtime_ms") or 0)
                    bf_alive = bool(bg_fin.get("active_subagents", 0) > 0)
                    if (bf_mtime > last_bg_mtime_ms) or (bf_alive and bf_mtime >= turn_started_ms - 600000 and (now_ms - bf_mtime) < max(idle_limit, 300.0) * 1000):
                        last_bg_mtime_ms = max(last_bg_mtime_ms, bf_mtime)
                        last_bg_sig = str(bg_fin.get("signature") or last_bg_sig)
                        last_activity_ts = now_mono
                        continue
                    turn_error_msg = "Codex 长时间无响应，已自动中止以便恢复"
                    _turn_mark_interrupted("codex", tid, turn_error_msg, wal_rec=_snapshot_codex_wal(), started_ms=turn_started_ms, user_stopped=False)
                    interrupted_recorded = True
                    _codex_stream_emit(tid, {
                        "type": "error",
                        "interrupted": True,
                        "error": turn_error_msg,
                        "err": err_response(RuntimeError(turn_error_msg), agent="codex")["err"],
                        **_queue_state_dict("codex", tid),
                    })
                    _emit_bus_event("session.turn.failed", subject=f"codex:{tid}", agent="codex", sessionId=tid, error=turn_error_msg)
                    break
                continue
            last_activity_ts = time.monotonic()
            if line is None:
                break
            try:
                o = json.loads(line)
            except Exception:
                continue
            if "id" in o and "method" in o:
                _codex_handle_server_request(proc, stdin_lock, o, tid=tid, state=state)
                continue
            if "id" in o and "method" not in o:
                if state.get("delivery_claim") and o["id"] == state.get("delivery_rid"):
                    rejected = "error" in o
                    _turn_q().settle("codex", tid, state.pop("delivery_claim"),
                                     "rejected" if rejected else "accepted")
                    if rejected:
                        _turn_q().set_paused("codex", tid, True)
                        _emit_queue_state("codex", tid)
                        turn_error_msg = "Codex 未接收排队消息，已暂停队列"
                        break
                with _codex_turns_lock:
                    pending = (state.get("pending_steers") or {}).pop(o.get("id"), None)
                if pending:
                    # A rejected steer must never be silently upgraded to interrupt.
                    result = o.get("result")
                    matches = isinstance(result, dict) and result.get("turnId", pending["turn"]) == pending["turn"]
                    pending["result"] = "rejected" if "error" in o else "accepted" if matches else "unknown"
                    if pending.get("_claim") and pending["result"] == "rejected":
                        _turn_q().set_paused("codex", tid, True)
                    _turn_q().settle("codex", tid, pending, pending["result"],
                                     confirmed=pending["result"] != "unknown")
                    pending["event"].set()
                    if not pending.get("_claim") and pending["result"] != "unknown":
                        _confirm_send_receipt("codex", tid, pending.get("mid"), pending["result"],
                                              steered=pending["result"] == "accepted", transport="codex-app-server")
                    _emit_queue_state("codex", tid, "steered" if pending["result"] == "accepted" else "queue_updated")
                continue
            method = o.get("method", "")
            params = o.get("params") or {}
            notif_tid = _codex_extract_thread_id(params)
            if notif_tid and notif_tid != tid:
                with _codex_turns_lock:
                    cur_meta = _codex_live_ts.get(tid) or {}
                    _codex_live_ts[tid] = {"ts": int(time.time() * 1000), "seq": int(cur_meta.get("seq") or 0)}
                continue
            if method:
                if method in ("item/started", "item/completed"):
                    item = params.get("item") or {}
                    if item.get("type") == "fileChange" and item.get("id"):
                        files = state.setdefault("approval_changes", {})
                        if method == "item/started":
                            files[item["id"]] = item.get("changes")
                        else:
                            files.pop(item["id"], None)
                _codex_record_notification_step(tid, method, params)
            if method == "turn/started":
                _turn_q().settle("codex", tid, state.pop("delivery_claim", None), "accepted")
                turn_obj = params.get("turn") or {}
                deferred_int_tid = ""
                deferred_int_rid = 0
                with _codex_turns_lock:
                    if turn_obj.get("id"):
                        state["turn_id"] = turn_obj["id"]
                    if (state.pop("interrupt_on_turn_started", False) or state.get("cancel_sent")) and state.get("turn_id"):
                        state["next_id"] += 1
                        deferred_int_rid = state["next_id"]
                        deferred_int_tid = state["turn_id"]
                if deferred_int_tid:
                    try:
                        with stdin_lock:
                            proc.stdin.write(json.dumps({
                                "jsonrpc": "2.0",
                                "id": deferred_int_rid,
                                "method": "turn/interrupt",
                                "params": {"threadId": tid, "turnId": deferred_int_tid},
                            }) + "\n")
                            proc.stdin.flush()
                    except Exception:
                        pass
                    continue
                _emit_queue_state("codex", tid)
            elif method == "turn/completed" or (method == "error" and not params.get("willRetry")):
                turn_obj = params.get("turn") or {}
                ev_turn_id = str(turn_obj.get("id") or params.get("turnId") or "").strip()
                cur_turn_id = str(state.get("turn_id") or "").strip()
                if method == "turn/completed" and ev_turn_id and cur_turn_id and ev_turn_id != cur_turn_id and not state.get("cancel_sent"):
                    diag_log(
                        "WARN",
                        "turn",
                        "codex.ignored_mismatched_turn_completed",
                        sid=tid,
                        expected_turn=cur_turn_id,
                        got_turn=ev_turn_id,
                        status=str(turn_obj.get("status") or ""),
                    )
                    continue
                by_user = bool(state.get("cancel_by_user"))
                turn_status = str(turn_obj.get("status") or "").strip().lower()
                raw_err = (method == "error" or turn_status in ("failed", "interrupted", "aborted", "cancelled"))
                is_err = bool(raw_err and not state.get("cancel_sent"))
                if state.get("cancel_sent"):
                    if by_user:
                        _turn_mark_interrupted("codex", tid, "已手动暂停当前回合，可随时继续或输入新指令", wal_rec=_snapshot_codex_wal(), started_ms=turn_started_ms, user_stopped=True)
                        interrupted_recorded = True
                    with _codex_turns_lock:
                        if _codex_active_turns.get(tid) is state:
                            _codex_active_turns.pop(tid, None)
                    _codex_stream_emit(tid, {"type": "done", "interrupted": True, "userStopped": by_user, **_queue_state_dict("codex", tid)})
                    break
                if is_err:
                    err_info = params.get("error") or turn_obj.get("error") or {}
                    default_err = "Codex 回合意外中断，可点击继续恢复" if turn_status in ("interrupted", "aborted", "cancelled") else "Codex turn failed"
                    turn_error_msg = str(err_info.get("message") if isinstance(err_info, dict) else (err_info or default_err))[:300]
                    _turn_mark_interrupted("codex", tid, turn_error_msg, wal_rec=_snapshot_codex_wal(), started_ms=turn_started_ms, user_stopped=False)
                    interrupted_recorded = True
                    with _codex_turns_lock:
                        if _codex_active_turns.get(tid) is state:
                            _codex_active_turns.pop(tid, None)
                    _codex_stream_emit(tid, {
                        "type": "error",
                        "interrupted": True,
                        "error": turn_error_msg,
                        "err": err_response(RuntimeError(turn_error_msg), agent="codex")["err"],
                        **_queue_state_dict("codex", tid),
                    })
                    _emit_bus_event("session.turn.failed", subject=f"codex:{tid}", agent="codex", sessionId=tid, error=turn_error_msg)
                    break

                next_raw = None
                with _codex_turns_lock:
                    # The old turn is no longer a valid target, even during handoff.
                    state["turn_id"] = ""
                    for pending in state.pop("pending_steers", {}).values():
                        _turn_q().settle("codex", tid, pending, "unknown")
                        pending["event"].set()
                    next_raw, _ = _turn_q().claim("codex", tid)
                    if next_raw is None and _codex_active_turns.get(tid) is state:
                        _codex_active_turns.pop(tid, None)
                _COLLECT_CACHE["ts"] = 0
                if next_raw is None:
                    turn_completed_clean = True
                    _wal.clear("codex", tid)
                    _codex_stream_emit(tid, {"type": "done", "interrupted": False, **_queue_state_dict("codex", tid)})
                    _emit_bus_event("session.turn.completed", subject=f"codex:{tid}", agent="codex", sessionId=tid,
                                        turnId=ev_turn_id or cur_turn_id,
                                        durationMs=int(time.time() * 1000) - turn_started_ms)
                    break

                next_blocks = []
                next_metas = []
                state["delivery_claim"] = next_raw
                try:
                    next_blocks, next_metas, _ = _codex_build_input_blocks(next_raw.get("text", ""), next_raw.get("attachments") or [])
                    if not next_blocks:
                        raise ValueError("消息或附件不可用")
                except Exception:
                    _turn_q().settle("codex", tid, state.pop("delivery_claim"), "rejected")
                    _turn_q().set_paused("codex", tid, True)
                    _emit_queue_state("codex", tid)
                    turn_error_msg = "排队消息或附件不可用，已暂停队列"
                    break
                if next_metas:
                    try:
                        import attachments as att_mod
                        att_mod.record_msg_attachments(tid, next_raw.get("text", ""), next_metas)
                    except Exception:
                        pass
                latest_prefs = _codex_prefs_get(tid)
                next_prefs = dict(next_raw.get("prefs") or latest_prefs or {})
                policies = (latest_prefs.get("reviewPolicy"), next_prefs.get("reviewPolicy"), state.get("manual_review"))
                state["manual_review"] = "readonly" if "readonly" in policies else "workspace" in policies
                state["approval_changes"] = {}
                pub_nxt = _turn_q().to_public(next_raw)
                _emit_queue_state("codex", tid, "queue_updated")
                diag_log("INFO", "turn", "turn.handoff", agent="codex", sid=tid, steered=False, item_id=pub_nxt.get("id"))
                _codex_stream_emit(tid, {"type": "turn_handoff", "steered": False, "item": pub_nxt, **_queue_state_dict("codex", tid)})
                turn_completed_clean = False
                interrupted_recorded = False
                turn_error_msg = ""
                turn_started_ms = int(time.time() * 1000)
                last_activity_ts = time.monotonic()
                last_bg_probe_ts = 0.0
                last_bg_mtime_ms = turn_started_ms
                last_bg_sig = ""
                last_hb_emit_ts = 0.0
                with _codex_turns_lock:
                    _codex_live_steps[tid] = []
                    _codex_live_step_counts[tid] = 0
                with _codex_stream_lock:
                    _codex_live_state[tid] = {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": turn_started_ms, "turnTs": turn_started_ms, "seq": 0}
                _wal.clear("codex", tid)
                _turn_clear_interrupted("codex", tid)
                state["next_id"] += 1
                rid = state["next_id"]
                t_params = {
                    "threadId": tid,
                    "input": next_blocks,
                    **_codex_access_params(state["manual_review"], turn=True),
                }
                if next_prefs.get("cwd"):
                    t_params["cwd"] = next_prefs["cwd"]
                if next_prefs.get("model"):
                    t_params["model"] = next_prefs["model"]
                if next_prefs.get("effort"):
                    t_params["effort"] = next_prefs["effort"]
                _codex_apply_mode_to_turn_params(t_params, next_prefs, fallback_model=state.get("fallback_model", ""))
                state["delivery_rid"] = rid
                try:
                    with _codex_turns_lock:
                        if state.get("cancel_sent") or _codex_active_turns.get(tid) is not state:
                            _turn_q().settle("codex", tid, state.pop("delivery_claim", None), "rejected")
                            _turn_q().set_paused("codex", tid, True)
                            break
                        with stdin_lock:
                            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": rid, "method": "turn/start", "params": t_params}, ensure_ascii=False) + "\n")
                            proc.stdin.flush()
                    _emit_bus_event("session.turn.started", subject=f"codex:{tid}", agent="codex", sessionId=tid)
                except Exception as send_err:
                    _turn_q().settle("codex", tid, state.pop("delivery_claim", None), "unknown")
                    _emit_queue_state("codex", tid, "queue_updated")
                    turn_error_msg = f"发送排队消息失败: {send_err}"
                    break
    finally:
        final_codex_snap = _snapshot_codex_wal()
        _turn_q().settle("codex", tid, state.pop("delivery_claim", None), "unknown")
        with _codex_turns_lock:
            unacked_steers = list(state.pop("pending_steers", {}).values())
            if _codex_active_turns.get(tid) is state:
                _codex_active_turns.pop(tid, None)
            _codex_live_steps.pop(tid, None)
            _codex_live_step_counts.pop(tid, None)
            _codex_live_ts.pop(tid, None)
        for pending in unacked_steers:
            _turn_q().settle("codex", tid, pending, "unknown")
            pending["event"].set()
        if unacked_steers:
            _emit_queue_state("codex", tid, "queue_updated")
        with _codex_stream_lock:
            _codex_live_state.pop(tid, None)
        _ix_mgr().expire_session("codex", tid)
        _turn_mark_done("codex", tid)
        if state.get("cancel_by_user") and not interrupted_recorded:
            _turn_mark_interrupted("codex", tid, "已手动暂停当前回合，可随时继续或输入新指令", wal_rec=final_codex_snap, started_ms=turn_started_ms, user_stopped=True)
            _codex_stream_emit(tid, {"type": "done", "interrupted": True, "userStopped": True, **_queue_state_dict("codex", tid)})
        elif not turn_completed_clean and not state.get("cancel_sent"):
            if not interrupted_recorded:
                _turn_mark_interrupted("codex", tid, turn_error_msg or "Codex 进程提前结束，已保留执行进度", wal_rec=final_codex_snap, started_ms=turn_started_ms)
        else:
            _wal.clear("codex", tid)
        _COLLECT_CACHE["ts"] = 0
        _codex_close_proc(proc, stdin_lock)
        c_int = bool(state.get("cancel_by_user") or (not turn_completed_clean and not state.get("cancel_sent")))
        diag_log(
            "INFO" if (turn_completed_clean or state.get("cancel_by_user")) else "WARN",
            "turn",
            "turn.done",
            agent="codex",
            sid=tid,
            ok=bool(turn_completed_clean),
            interrupted=c_int,
            duration_ms=max(0, int(time.time() * 1000) - int(turn_started_ms or 0)),
            err=str(turn_error_msg or ""),
        )


def _codex_start_app_server_turn(tid, cwd, input_blocks, prefs=None, create_new=False, *, native_queue_id=None):
    if str(tid).strip().startswith(DOT_PREFIX):
        raise ValueError("PHD Dot 会话只读")
    open_t0 = time.monotonic()
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    prefs = dict(prefs or {})
    manual = "readonly" if prefs.get("reviewPolicy") == "readonly" else prefs.get("reviewPolicy") == "workspace"
    proc = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    stdin_lock = threading.Lock()
    msg_q = queue.Queue()
    stderr_lines = deque(maxlen=20)
    threading.Thread(target=lambda: [stderr_lines.append(l.strip()) for l in proc.stderr if l.strip()], daemon=True).start()

    def _read():
        try:
            for l in proc.stdout:
                s = l.strip()
                if s:
                    msg_q.put(s)
        except Exception:
            pass
        finally:
            msg_q.put(None)

    threading.Thread(target=_read, daemon=True).start()

    def _send(obj):
        with stdin_lock:
            if not proc.stdin or proc.stdin.closed:
                raise RuntimeError("app-server 标准输入已关闭")
            proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proc.stdin.flush()

    def _call(rid, method, params, timeout=15):
        _send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        end = time.time() + timeout
        buffered = []
        try:
            while time.time() < end:
                try:
                    raw = msg_q.get(timeout=min(0.4, max(0.05, end - time.time())))
                except queue.Empty:
                    if proc.poll() is not None and msg_q.empty():
                        tail = " | ".join(stderr_lines)
                        raise RuntimeError(f"Codex app-server 退出 (code={proc.returncode}): {tail or '无输出'}")
                    continue
                if raw is None:
                    tail = " | ".join(stderr_lines)
                    raise RuntimeError(f"Codex app-server 连接关闭: {tail or '无输出'}")
                try:
                    o = json.loads(raw)
                except Exception:
                    continue
                if "id" in o and "method" in o:
                    _codex_handle_server_request(proc, stdin_lock, o)
                    continue
                if o.get("id") == rid:
                    return o
                buffered.append(raw)
            raise RuntimeError(f"Codex {method} 超时 ({timeout}s)")
        finally:
            for b in buffered:
                msg_q.put(b)

    try:
        r_init = _call(1, "initialize", {
            "clientInfo": {"name": "agy-bridge", "version": "3.0"},
            "protocolVersion": "0.2.0",
            "capabilities": {"experimentalApi": True},
        }, timeout=12)
        if "error" in r_init:
            raise RuntimeError(f"app-server 握手失败: {json.dumps(r_init['error'], ensure_ascii=False)[:200]}")
        _send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

        next_id = 2
        thread_model = ""
        resume_outcome_unknown = False
        if create_new:
            ts_params = {
                "cwd": cwd or HOME,
                "ephemeral": False,
                **_codex_access_params(manual),
                "serviceName": "agy-bridge",
            }
            if prefs.get("model"):
                ts_params["model"] = prefs["model"]
            if prefs.get("effort"):
                ts_params["config"] = {"model_reasoning_effort": prefs["effort"]}
            r_start = _call(next_id, "thread/start", ts_params, timeout=25)
            next_id += 1
            if "error" in r_start:
                raise RuntimeError(f"thread/start 失败: {json.dumps(r_start['error'], ensure_ascii=False)[:300]}")
            if manual:
                _verify_codex_review(r_start, manual)
            res = r_start.get("result") or {}
            th = res.get("thread") or res
            real_tid = (th.get("id") if isinstance(th, dict) else None) or res.get("threadId") or ""
            thread_model = (th.get("model") if isinstance(th, dict) else "") or ""
            if not real_tid:
                raise RuntimeError("Codex thread/start 未返回线程 ID")
        else:
            real_tid = tid
            try:
                r_res = _call(next_id, "thread/resume", {
                    "threadId": real_tid,
                    "excludeTurns": True,
                    **_codex_access_params(manual),
                }, timeout=25)
            except (RuntimeError, OSError):
                if not native_queue_id:
                    raise
                # Resume can itself begin the native queue, even if its reply is lost.
                r_res = {}
                resume_outcome_unknown = True
            next_id += 1
            if "error" in r_res:
                emsg_first = json.dumps(r_res["error"], ensure_ascii=False)
                if not manual and not native_queue_id and not _codex_writer_conflict(emsg_first, real_tid):
                    r_res = _call(next_id, "thread/resume", {"threadId": real_tid, "excludeTurns": True}, timeout=25)
                    next_id += 1
            if "error" in r_res:
                emsg = json.dumps(r_res["error"], ensure_ascii=False)
                if _codex_writer_conflict(emsg, real_tid):
                    raise _CodexDesktopLocked(emsg)
                raise RuntimeError(f"thread/resume 失败: {emsg[:300]}")
            if manual and not resume_outcome_unknown:
                _verify_codex_review(r_res, manual)
            th_res = (r_res.get("result") or {}).get("thread") or {}
            thread_model = str(th_res.get("model") or (r_res.get("result") or {}).get("model") or "")

        start_outcome_unknown = False
        if native_queue_id:
            r_turn = {}
            if not resume_outcome_unknown:
                try:
                    r_turn = _call(next_id, "thread/queue/start", {
                        "threadId": real_tid, "queuedSubmissionId": native_queue_id,
                    }, timeout=15)
                except (RuntimeError, OSError):
                    # Keep reading the original connection for any accepted turn.
                    start_outcome_unknown = True
            if "error" in r_turn:
                if not any(row["nativeId"] == native_queue_id for row in _codex_native_queue_items(real_tid, strict=True)):
                    # Resume or another owner may already have taken the item.
                    r_turn = {}
                    start_outcome_unknown = True
                else:
                    raise _NativeQueueActionError("当前无法启动这条消息，已保留排队记录", "QUEUE_ACTION_UNAVAILABLE")
            turn_id = ((r_turn.get("result") or {}).get("turn") or {}).get("id") or ""
            start_outcome_unknown = start_outcome_unknown or not turn_id
        else:
            turn_params = {
                "threadId": real_tid,
                "input": input_blocks,
                **_codex_access_params(manual, turn=True),
            }
            if cwd:
                turn_params["cwd"] = cwd
            if prefs.get("model"):
                turn_params["model"] = prefs["model"]
            if prefs.get("effort"):
                turn_params["effort"] = prefs["effort"]
            _codex_apply_mode_to_turn_params(turn_params, prefs, fallback_model=thread_model)

            r_turn = _call(next_id, "turn/start", turn_params, timeout=15)
            if "error" in r_turn and _codex_writer_conflict(str(r_turn["error"]), real_tid):
                raise _CodexDesktopLocked(str(r_turn["error"]))
            if "error" in r_turn and "collaborationMode" in turn_params:
                # Older Codex CLI binary might reject experimental collaborationMode; fallback with explicit prefix
                turn_params.pop("collaborationMode", None)
                if prefs.get("mode") == "plan" and turn_params.get("input"):
                    b0 = dict(turn_params["input"][0])
                    if b0.get("type") == "text":
                        b0["text"] = "[PLAN MODE] 请仅探索代码并制定详细实施计划（使用 update_steps / plan 梳理步骤）等待用户确认后再修改文件。\n\n" + b0.get("text", "")
                        turn_params["input"] = [b0] + list(turn_params["input"][1:])
                next_id += 1
                r_turn = _call(next_id, "turn/start", turn_params, timeout=15)
            if "error" in r_turn:
                emsg = json.dumps(r_turn["error"], ensure_ascii=False)
                if _codex_writer_conflict(emsg, real_tid):
                    raise _CodexDesktopLocked(emsg)
                raise RuntimeError(f"turn/start 失败: {emsg[:300]}")
            turn_res = r_turn.get("result") or {}
            turn_id = ((turn_res.get("turn") or {}).get("id")) or turn_res.get("turnId") or ""

        state = {
            "proc": proc,
            "stdin_lock": stdin_lock,
            "msg_q": msg_q,
            "next_id": next_id + 1,
            "turn_id": turn_id,
            "manual_review": manual,
            "cwd": cwd or prefs.get("cwd") or "",
            "fallback_model": thread_model or prefs.get("model") or "",
            "queue": deque(),
            "cancel_sent": False,
            "pending_steers": {},
        }
        with _codex_turns_lock:
            _codex_active_turns[real_tid] = state
            _codex_live_steps[real_tid] = []
            _codex_live_step_counts[real_tid] = 0
        turn_start_ms = int(time.time() * 1000)
        with _codex_stream_lock:
            _codex_live_state[real_tid] = {"text": "", "steps": [], "step_count": 0, "thought_open": False, "planSteps": [], "planText": "", "planReview": None, "ts": turn_start_ms, "turnTs": turn_start_ms, "seq": 0}
        _wal.update("codex", real_tid, text="", steps=[], plan_steps=[], force=True)
        _turn_mark_active("codex", real_tid)
        threading.Thread(target=_codex_drive_turn, args=(real_tid, state), daemon=True).start()
    except Exception as e:
        if isinstance(e, _CodexDesktopLocked):
            diag_log(
                "INFO",
                "turn",
                "codex.desktop_locked_fallback",
                sid=tid,
                ms=int((time.monotonic() - open_t0) * 1000),
            )
        else:
            diag_log(
                "ERROR",
                "turn",
                "codex.open_failed",
                sid=tid,
                create_new=bool(create_new),
                ms=int((time.monotonic() - open_t0) * 1000),
                err=str(e),
                stderr_tail=" | ".join(list(stderr_lines)[-6:]),
            )
        _codex_close_proc(proc, stdin_lock)
        raise
    if start_outcome_unknown:
        raise _NativeQueueActionError("Codex 发送回执尚未确认，正在同步会话状态", "QUEUE_OPERATION_UNKNOWN")
    return real_tid, turn_id



def _history_items(agent, sid):
    """Read source messages without creating or resolving approval requests."""
    if not sid:
        return []
    if agent == "agy":
        return read_transcript_bundle(sid, full=True, history_only=True)["allMessages"]
    if agent == "workbuddy":
        import wb_api
        try:
            return wb_api.transcript(sid, full=True, history_only=True)["messages"]
        except wb_api.WBError as exc:
            raise RuntimeError(str(exc)) from exc
    if agent != "codex":
        raise ValueError("未知 Agent")
    if sid.startswith(DOT_PREFIX):
        return _dot_thread(sid, with_history=True)["messages"]
    sid = _draft_resolve_id(sid)
    s, h = codex_conn()
    try:
        t = s.execute("select rollout_path from threads where id=?", (sid,)).fetchone()
        if not t:
            return []
        messages, _, _ = _items_from_sqlite(h, sid, None, history_only=True)
        if not messages:
            messages, _, _ = _items_from_rollout(t["rollout_path"], None, tid_hint=sid)
        import attachments as att_mod
        return att_mod.attach_sidecar_to_msgs(sid, messages)
    finally:
        s.close()
        h.close()


def _history_page(agent, sid, query, limit):
    """Reading a previous page must not synchronize the active conversation."""
    page = transcript_page(_history_items(agent, sid), query, limit)
    return {"ok": True, **page, "messages": apply_brief(page["messages"], query)}


def codex_transcript(tid, limit=100, full=False, *, observe=False):
    if str(tid).startswith(DOT_PREFIX):
        result = _dot_thread(tid, with_history=True)
        messages = result["messages"]
        result.update(allMessages=messages, totalCount=len(messages))
        if not full and limit is not None:
            result["messages"] = messages[-limit:]
        return result
    tid = _draft_resolve_id(tid)
    draft = _draft_get("codex", tid)
    if draft:
        cwd = _norm_path(draft.get("cwd") or "")
        pname = os.path.basename(cwd.rstrip("\\/")) if cwd else ""
        try:
            for p in codex_projects():
                pw = _norm_path(p.get("workspace") or "").lower()
                if pw and cwd and (cwd.lower() == pw or cwd.lower().startswith(pw + "\\")):
                    pname = p.get("name") or pname
                    break
        except Exception:
            pass
        m = draft.get("model") or ""
        if not m:
            try:
                m = codex_model_current("").get("model") or ""
            except Exception:
                m = ""
        return {
            "title": draft.get("title") or "新会话",
            "ws": cwd,
            "project": pname,
            "model": m,
            "mode": draft.get("mode") or "default",
            "live": "idle",
            "liveSource": "",
            "liveSteps": [],
            "livePlanSteps": [],
            "pendingInteractions": [],
            "goal": None,
            "messages": [],
            "lastMsgTs": 0,
            "lastProgressTs": 0,
            "progressSig": "",
            "draft": True,
        }

    s, h = codex_conn()
    try:
        t = s.execute("select * from threads where id=?", (tid,)).fetchone()
        if not t:
            if _codex_is_running(tid):
                pr = _codex_prefs_get(tid)
                with _codex_stream_lock:
                    live_st = dict(_codex_live_state.get(tid) or {})
                    live_meta = dict(_codex_live_ts.get(tid) or {})
                return {
                    "title": pr.get("title") or f"(新会话 {tid[:8]})",
                    "ws": _norm_path(pr.get("cwd") or ""),
                    "project": "",
                    "model": pr.get("model") or "",
                    "mode": pr.get("mode") or "default",
                    "live": "running",
                    "liveSource": "bridge",
                    "liveSteps": _codex_get_live_steps(tid),
                    "liveStepCount": _codex_get_live_step_count(tid),
                    "turnCommittedStepCount": 0,
                    "livePlanSteps": list(live_st.get("planSteps") or []),
                    "pendingInteractions": _ix_mgr().list_pending(session_id=tid, agent="codex"),
                    "goal": None,
                    "messages": [],
                    "lastMsgTs": 0,
                    "lastProgressTs": int(live_meta.get("ts") or 0),
                    "progressSig": f"codex-active:{int(live_meta.get('seq') or 0)}:{_codex_get_live_step_count(tid)}",
                }
            raise RuntimeError("会话不存在")
        read_limit = limit if observe else None
        all_items, live_steps, live_step_count = _items_from_sqlite(h, tid, read_limit, full=full)
        if not all_items:
            all_items, live_steps, live_step_count = _items_from_rollout(t["rollout_path"], read_limit, full=full, tid_hint=tid)
        if observe and all_items and all_items[0]["idx"] and not any(m["role"] == "user" for m in all_items):
            # A long active turn can exceed the visible page. Keep its original
            # boundary so committed steps are never counted twice.
            all_items, live_steps, live_step_count = _items_from_sqlite(h, tid, None, full=full)
            if not all_items:
                all_items, live_steps, live_step_count = _items_from_rollout(t["rollout_path"], None, full=full, tid_hint=tid)
        info = _codex_single_session_meta(tid, t, s, h)
        is_run = _codex_is_running(tid)
        live = "running" if is_run else info.get("live", "")
        with _codex_stream_lock:
            live_st = dict(_codex_live_state.get(tid) or {})
        last_user_idx = next((i for i in range(len(all_items) - 1, -1, -1) if all_items[i].get("role") == "user"), -1)
        last_user_ts = int(all_items[last_user_idx].get("ts") or 0) if last_user_idx >= 0 else 0
        is_active_codex = (live == "running")
        live_turn_ts = int(live_st.get("turnTs") or live_st.get("ts") or 0)
        last_turn_model_ts = next(
            (int(m.get("ts") or 0) for m in reversed(all_items[last_user_idx + 1:]) if m.get("role") == "model" and m.get("type") != "interaction"),
            0,
        )
        codex_behind_new_turn = bool(
            is_active_codex and is_run and live_turn_ts > 0 and (
                (last_turn_model_ts > 0 and live_turn_ts > last_turn_model_ts)
                or (last_user_ts > 0 and live_turn_ts > last_user_ts + 5000)
            )
        )
        orphan_last_plan_steps = []
        orphan_last_plan_expl = ""
        u_spans = []
        plan_ts = []
        if not observe:
            with _TURN_PLANS_LOCK:
                plan_ts = [int(rec.get("ts") or rec.get("turnTs") or 0)
                           for rec in _load_turn_plans_locked().get(f"codex:{tid}", ())
                           if isinstance(rec, dict) and rec.get("planSteps")]
        u_indices = [m["idx"] for m in all_items if m.get("role") == "user"] if plan_ts else []
        if not u_indices:
            if all_items and plan_ts:
                u_spans.append((-1, len(all_items), 0, 0))
        else:
            first_plan = min(plan_ts)
            for pos, uidx in enumerate(u_indices):
                end_i = u_indices[pos + 1] if (pos + 1) < len(u_indices) else len(all_items)
                min_t = int(all_items[uidx].get("ts") or 0)
                max_t = int(all_items[u_indices[pos + 1]].get("ts") or 0) if (pos + 1) < len(u_indices) else 0
                if max_t and max_t <= first_plan:
                    continue
                u_spans.append((uidx, end_i, min_t, max_t))
        for span_idx, (uidx, end_i, min_t, max_t) in enumerate(u_spans):
            is_last_span = (span_idx == len(u_spans) - 1)
            if is_active_codex and is_last_span and not codex_behind_new_turn:
                continue
            span_max_t = live_turn_ts if (codex_behind_new_turn and is_last_span) else max_t
            saved_ps, saved_expl = _lookup_turn_plan("codex", tid, min_ts=min_t, max_ts=span_max_t)
            if saved_ps:
                attached_span = False
                for idx_back in range(end_i - 1, uidx, -1):
                    if all_items[idx_back].get("role") == "model":
                        all_items[idx_back]["planSteps"] = list(saved_ps)
                        if saved_expl:
                            all_items[idx_back]["planExplanation"] = saved_expl
                        attached_span = True
                        break
                if not attached_span and is_last_span:
                    orphan_last_plan_steps = list(saved_ps)
                    orphan_last_plan_expl = saved_expl

        turn_committed_steps = sum(
            int(m.get("stepCount") or len(m.get("steps") or ()))
            for m in all_items[last_user_idx + 1:]
            if m.get("role") == "model"
        )
        if is_active_codex:
            if codex_behind_new_turn:
                live_steps = []
                live_step_count = 0
                turn_committed_steps = 0
            strict_cx_min = bool(is_run and live_turn_ts > 0)
            eff_cx_min = max(last_user_ts, live_turn_ts) if strict_cx_min else last_user_ts
            live_plan_steps = list(live_st.get("planSteps") or [])
            if not live_plan_steps:
                wal_rec = _wal.read("codex", tid)
                if wal_rec and wal_rec.get("planSteps") and int(wal_rec.get("updated_ms") or 0) >= eff_cx_min:
                    live_plan_steps = list(wal_rec["planSteps"])
            if not live_plan_steps:
                saved_ps, _ = _lookup_turn_plan("codex", tid, min_ts=eff_cx_min, max_ts=0, strict_min=strict_cx_min)
                if saved_ps:
                    live_plan_steps = saved_ps
            if live_plan_steps and is_run:
                with _codex_stream_lock:
                    st_codex = _codex_live_state.get(tid)
                    if isinstance(st_codex, dict) and not st_codex.get("planSteps"):
                        st_codex["planSteps"] = list(live_plan_steps)
            committed_ids = {
                st_it.get("id")
                for m in ([] if codex_behind_new_turn else all_items[last_user_idx + 1:])
                if m.get("role") == "model"
                for st_it in (m.get("steps") or ())
                if isinstance(st_it, dict) and st_it.get("id")
            }
            live_mem = [st_it for st_it in _codex_get_live_steps(tid) if not st_it.get("id") or st_it.get("id") not in committed_ids]
            mem_total = _codex_get_live_step_count(tid)
            if live_mem:
                merged_live = list(live_steps)
                seen_l = {st_it.get("id") for st_it in merged_live if isinstance(st_it, dict) and st_it.get("id")}
                for st_it in live_mem:
                    sid_s = st_it.get("id") if isinstance(st_it, dict) else ""
                    if not sid_s or sid_s not in seen_l:
                        if sid_s:
                            seen_l.add(sid_s)
                        merged_live.append(st_it)
                live_steps = merged_live[-MAX_TURN_STEPS_KEEP:]
                live_step_count = max(int(live_step_count or 0), len(live_steps), max(0, mem_total - turn_committed_steps))
            if observe:
                return {
                    "live": live, "liveSource": "bridge" if is_run else (info.get("liveSource") or "desktop"),
                    "liveSteps": live_steps, "liveStepCount": live_step_count,
                    "livePlanSteps": live_plan_steps,
                    "pendingInteractions": _ix_mgr().list_pending(session_id=tid, agent="codex"),
                    "totalCount": all_items[-1]["idx"] + 1 if all_items else 0,
                    "lastMsgTs": info.get("lastMsgTs", 0), "lastProgressTs": info.get("lastProgressTs", 0),
                }
        else:
            if observe:
                return {"live": live}
            live_plan_steps = []
            cand_plan = list(live_st.get("planSteps") or []) if int(live_st.get("ts") or 0) >= last_user_ts else []
            inter = _turn_interrupted_info("codex", tid, info.get("lastProgressTs", 0))
            if inter and inter.get("partialPlanSteps") and not cand_plan and int(inter.get("interrupted_ms") or 0) >= last_user_ts:
                cand_plan = list(inter["partialPlanSteps"])
            if inter and (inter.get("partialText") or inter.get("partialSteps") or live_steps or (cand_plan and not any(m.get("role") == "model" for m in all_items[last_user_idx + 1:]))):
                p_text = str(inter.get("partialText") or "").strip()
                p_steps = list(inter.get("partialSteps") or [])
                p_step_cnt = int(inter.get("partialStepCount") or len(p_steps))
                if len(live_steps) > len(p_steps):
                    p_steps = list(live_steps)
                    p_step_cnt = int(live_step_count or len(live_steps))
                last_model_txt = next((m.get("text") or "" for m in reversed(all_items) if m.get("role") == "model"), "")
                has_turn_model = any(m.get("role") == "model" for m in all_items[last_user_idx + 1:])
                if (p_text and p_text[:120] not in last_model_txt) or (not p_text and not has_turn_model):
                    all_items.append({
                        "role": "model",
                        "type": "interrupted_partial",
                        "time": dt.datetime.fromtimestamp(int(inter.get("interrupted_ms") or time.time() * 1000) / 1000, TZH8).strftime("%H:%M"),
                        "ts": int(inter.get("interrupted_ms") or 0),
                        "model": "",
                        "text": p_text,
                        "steps": p_steps,
                        "stepCount": p_step_cnt,
                        "interruptedPartial": True,
                    })
            if cand_plan:
                attached_cand = False
                for idx_back in range(len(all_items) - 1, last_user_idx, -1):
                    if all_items[idx_back].get("role") == "model":
                        all_items[idx_back]["planSteps"] = list(cand_plan)
                        attached_cand = True
                        break
                if not attached_cand:
                    orphan_last_plan_steps = list(cand_plan)
        all_items = _with_idx(all_items)
        try:
            import attachments as att_mod
            att_mod.attach_sidecar_to_msgs(tid, all_items)
        except Exception:
            pass
        pr = _codex_prefs_get(tid)
        return {
            "title": _title_of(t),
            "ws": _norm_path(t["cwd"]),
            "project": info.get("project", ""),
            "model": t["model"] or pr.get("model") or "",
            "mode": pr.get("mode") or "default",
            "live": live,
            "liveSource": "bridge" if is_run else (info.get("liveSource") or ("desktop" if live == "running" else "")),
            "interruptedReason": info.get("interruptedReason", ""),
            "lastMsgTs": info.get("lastMsgTs", 0),
            "lastProgressTs": info.get("lastProgressTs", 0),
            "progressSig": info.get("progressSig", ""),
            "liveSteps": live_steps,
            "liveStepCount": int(live_step_count or len(live_steps)),
            "turnCommittedStepCount": turn_committed_steps,
            "livePlanSteps": live_plan_steps,
            "lastTurnPlanSteps": orphan_last_plan_steps,
            "lastTurnPlanExplanation": orphan_last_plan_expl,
            "pendingInteractions": _ix_mgr().list_pending(session_id=tid, agent="codex"),
            "goal": codex_goals(tid),
            "pendingUserMessages": _codex_unconfirmed_submissions(tid, all_items),
            "allMessages": all_items,
            "messages": all_items[-limit:],
        }
    finally:
        s.close()
        h.close()


def _codex_request_steer(tid, state, inputs, claim, expected, mid):
    """Caller holds _codex_turns_lock. Native turn id is also checked by Codex."""
    turn = state.get("turn_id")
    if (not turn or state.get("pending_steers") or state.get("cancel_sent") or
            (expected is not None and expected != _execution_revision("codex", tid, "bridge", turn))):
        raise _QueuePreflightError("当前回合已变化或上一条引导待确认，请核对后再试")
    state["next_id"] += 1
    rid = state["next_id"]
    pending = {"event": threading.Event(), "_claim": claim, "mid": mid, "turn": turn}
    state.setdefault("pending_steers", {})[rid] = pending
    try:
        with state["stdin_lock"]:
            state["proc"].stdin.write(json.dumps({
                "jsonrpc": "2.0", "id": rid, "method": "turn/steer",
                "params": {"threadId": tid, "expectedTurnId": turn, "input": inputs},
            }, ensure_ascii=False) + "\n")
            state["proc"].stdin.flush()
    except Exception as exc:
        state["pending_steers"].pop(rid, None)
        raise RuntimeError("引导结果未知，请核对 Codex 会话记录") from exc
    return pending


def codex_send(tid, content, attachments=None, steer=False, mid="", raw_text=None, contexts=None, *, from_queue=False, claim=None, expected=None):
    if str(tid).strip().startswith(DOT_PREFIX):
        raise ValueError("PHD Dot 会话只读")
    input_blocks, att_metas, augmented = _codex_build_input_blocks(content, attachments)
    if not input_blocks:
        raise RuntimeError("消息内容为空")

    raw_content = str(content or "")
    tid = _draft_resolve_id(tid)
    replaced_id = ""
    transport = "codex-app-server"
    record_atts_now = True

    with _codex_cid_lock(tid):
        prior = next((r for r in _codex_submissions(tid) if r["mid"] == mid), None) if mid else None
        if prior:
            if prior.get("cancelled"):
                raise ValueError("该排队消息已取消")
            return _codex_native_delivery(tid, prior)
        if not from_queue:
            if not _codex_is_running(tid) and _codex_prefs_get(tid).get("reviewPolicy") in ("workspace", "readonly") and (
                    _codex_writer_lock_held(tid) or _codex_native_queue_items(tid)):
                raise _QueuePreflightError("此会话启用了权限限制，请等桌面端释放后再发送")
            pending = _turn_q().list_items("codex", tid)
            prior_pending = next((item for item in pending if mid and item.get("mid") == mid), None)
            if prior_pending:
                return {"id": tid, "transport": transport, "queued": True,
                        "queueItem": prior_pending, **_queue_state_dict("codex", tid)}
            if (pending or _turn_q().is_paused("codex", tid) or _turn_q().has_claim("codex", tid)) and not steer and not _codex_is_running(tid):
                queued_item, _ = _turn_q().enqueue(
                    "codex", tid, text=raw_content, raw_text=raw_text, contexts=contexts,
                    attachments=attachments, att_metas=att_metas, mid=mid, prefs=_codex_prefs_get(tid),
                )
                _ensure_external_queue_watcher("codex", tid)
                messages = _emit_queue_state("codex", tid, "queue_updated")
                return {"id": tid, "transport": transport, "queued": True, "queueItem": queued_item,
                        "queuedMessages": messages, "queuePaused": _turn_q().is_paused("codex", tid)}
        if steer and not from_queue and not _codex_is_running(tid):
            raise _QueuePreflightError("当前会话没有可直接引导的桥接回合")
        draft = _draft_get("codex", tid)
        if draft:
            cwd = _normalize_input_cwd(draft.get("cwd"))
            prefs = {k: draft[k] for k in ("model", "effort", "mode") if draft.get(k)}
            prefs.update({k: v for k, v in _codex_prefs_get(tid).items() if k in ("reviewPolicy", "reviewVersion")})
            real_tid, turn_id = _codex_start_app_server_turn("", cwd, input_blocks, prefs=prefs, create_new=True)
            first_line = raw_content.strip().splitlines()[0][:40] if raw_content.strip() else ""
            _codex_prefs_set(real_tid, {**prefs, "cwd": cwd, "title": first_line or draft.get("title") or "新会话"})
            _turn_q().transfer_session("codex", tid, real_tid)
            _draft_delete("codex", tid, replaced_by=real_tid)
            replaced_id = tid
            tid = real_tid
            _turn_clear_interrupted("codex", tid)
            _COLLECT_CACHE["ts"] = 0
            _emit_bus_event("session.created", subject=f"codex:{tid}", agent="codex", sessionId=tid, cwd=cwd)
            diag_log("INFO", "turn", "turn.start", agent="codex", sid=tid, mode=prefs.get("mode", ""), new=True, atts=len(att_metas))
            res = {"id": tid, "replaced_id": replaced_id, "turn": turn_id, "transport": transport, "accepted": True}
        else:
            tid = _draft_resolve_id(tid)
            prefs = _codex_prefs_get(tid)
            res = None
            emit_ev = None
            with _codex_turns_lock:
                existing = _codex_active_turns.get(tid)
                if existing and not existing.get("cancel_sent"):
                    _turn_clear_interrupted("codex", tid)
                    if steer:
                        pending_steer = _codex_request_steer(tid, existing, input_blocks, claim, expected, mid)
                    else:
                        q_pub, q_snap = _turn_q().enqueue(
                            "codex", tid,
                            text=raw_content, raw_text=raw_text, contexts=contexts, attachments=attachments, att_metas=att_metas, mid=mid, prefs=prefs, front=False,
                        )
                        record_atts_now = False
                        res = {"id": tid, "transport": transport, "queued": True, "queueItem": q_pub, "queuedMessages": q_snap}
                        emit_ev = "queue_updated"
                elif existing or (steer and (not from_queue or expected is not None)):
                    raise _QueuePreflightError("原回合已变化，未发送，请核对后再试")
            if existing and steer:
                pending_steer["event"].wait(10)
                outcome = pending_steer.get("result")
                if outcome == "rejected":
                    raise _QueuePreflightError("Codex 未接收引导，当前任务未中断")
                if outcome != "accepted":
                    raise RuntimeError("引导结果未知，请核对 Codex 会话记录，勿重复发送")
                res = {"id": tid, "transport": transport, "steered": True, "accepted": True}
                diag_log("INFO", "turn", "turn.steer", agent="codex", sid=tid)
            if emit_ev:
                res["queuedMessages"] = _emit_queue_state("codex", tid, emit_ev)
                res["queuePaused"] = _turn_q().is_paused("codex", tid)
            if existing is None:
                cwd = prefs.get("cwd") or ""
                if not cwd:
                    try:
                        s = _sqlite_ro(CODEX_STATE, row_factory=sqlite3.Row)
                        try:
                            row = s.execute("select cwd from threads where id=?", (tid,)).fetchone()
                            if row:
                                cwd = _norm_path(row["cwd"])
                        finally:
                            s.close()
                    except Exception:
                        pass
                try:
                    # Check the live writer, not the mere existence of its lock
                    # file. A different client can also acquire it during resume.
                    owner = _codex_writer_lock_held(tid) or bool(_codex_native_queue_items(tid))
                    if not owner:
                        try:
                            real_tid, turn_id = _codex_start_app_server_turn(
                                tid, cwd or HOME, input_blocks, prefs=prefs, create_new=False)
                        except _CodexDesktopLocked:
                            owner = True
                    if owner:
                        if prefs.get("reviewPolicy") in ("workspace", "readonly"):
                            raise _QueuePreflightError("此会话启用了权限限制，无法交给桌面端。请等桌面端释放后再发送")
                        res = _codex_submit_to_owner(tid, mid, input_blocks, raw_content, att_metas, raw_text, contexts)
                    else:
                        _COLLECT_CACHE["ts"] = 0
                        diag_log("INFO", "turn", "turn.start", agent="codex", sid=real_tid, mode=prefs.get("mode", ""), new=False, atts=len(att_metas))
                        res = {"id": real_tid, "turn": turn_id, "transport": transport, "accepted": True}
                    _turn_clear_interrupted("codex", tid)
                except _CodexDesktopLocked:
                    if from_queue:
                        raise
                    queued_item, _ = _turn_q().enqueue(
                        "codex", tid, text=raw_content, raw_text=raw_text, contexts=contexts,
                        attachments=attachments, att_metas=att_metas, mid=mid, prefs=prefs,
                    )
                    record_atts_now = False
                    _ensure_external_queue_watcher("codex", tid)
                    diag_log("INFO", "turn", "codex.queued_bridge", sid=tid, atts=len(att_metas))
                    _emit_queue_state("codex", tid, "queue_updated")
                    res = {"id": tid, "transport": transport, "queued": True,
                           "queueItem": queued_item, **_queue_state_dict("codex", tid)}

    if att_metas and record_atts_now:
        try:
            import attachments as att_mod
            att_mod.record_msg_attachments(tid, raw_content, att_metas)
        except Exception:
            pass
    return res


def codex_create_session(cwd="", model="", effort="", mode=""):
    """在指定目录新建 Codex 草稿会话，首条消息时由 `thread/start` + `turn/start` 落盘。"""
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    target_cwd = _normalize_input_cwd(cwd)
    raw_model = str(model or "").strip()
    if raw_model.lower() == "auto":
        raw_model = ""
    draft = _draft_create("codex", target_cwd, model=raw_model, effort=effort, mode=mode)
    _COLLECT_CACHE["ts"] = 0
    _emit_bus_event("session.created", subject=f"codex:{draft['id']}", agent="codex", sessionId=draft["id"], cwd=target_cwd, draft=True)
    return {"ok": True, "id": draft["id"], "cwd": target_cwd, "draft": True}


def codex_stop(tid, *, expected=None):
    if str(tid).strip().startswith(DOT_PREFIX):
        raise ValueError("PHD Dot 会话只读")
    """停止 Codex 会话：支持转场窗口期延迟中断、自动暂停未发队列及僵尸进程兜底。"""
    tid = _draft_resolve_id(tid)
    with _codex_turns_lock:
        state = _codex_active_turns.get(tid)
        if state:
            if state.get("cancel_sent") or (expected is not None and
                    expected != _execution_revision("codex", tid, "bridge", state.get("turn_id") or "")):
                raise _QueuePreflightError("当前回合已变化，未重复停止")
            state["cancel_sent"] = True
            state["cancel_by_user"] = True
            state["cancel_ts"] = time.monotonic()
            turn_id = state.get("turn_id") or ""
            state["next_id"] += 1
            rid = state["next_id"]
            if not turn_id:
                state["interrupt_on_turn_started"] = True
            proc = state.get("proc")
            stdin_lock = state.get("stdin_lock")
    if state:
        if _turn_q().list_items("codex", tid):
            _turn_q().set_paused("codex", tid, True)
            _emit_queue_state("codex", tid, "queue_updated")

        def _force_close_codex_if_hung():
            time.sleep(5.0)
            with _codex_turns_lock:
                cur_st = _codex_active_turns.get(tid)
            if cur_st is state and proc and proc.poll() is None:
                _codex_close_proc(proc, stdin_lock)

        threading.Thread(target=_force_close_codex_if_hung, daemon=True).start()
        if not turn_id:
            diag_log("INFO", "turn", "turn.stop", agent="codex", sid=tid, ok=True, method="bridge-deferred")
            return {"ok": True, "method": "bridge-deferred", "note": "已发送中断", **_queue_state_dict("codex", tid)}
        try:
            with stdin_lock:
                proc.stdin.write(json.dumps({
                    "jsonrpc": "2.0", "id": rid, "method": "turn/interrupt",
                    "params": {"threadId": tid, "turnId": turn_id},
                }) + "\n")
                proc.stdin.flush()
            diag_log("INFO", "turn", "turn.stop", agent="codex", sid=tid, ok=True, method="bridge-rpc")
            return {"ok": True, "method": "bridge-rpc", "turn": turn_id, "note": "已发送中断", **_queue_state_dict("codex", tid)}
        except Exception as e:
            _codex_close_proc(proc, stdin_lock)
            _turn_mark_interrupted("codex", tid, "已手动暂停当前回合，可随时继续或输入新指令", user_stopped=True)
            diag_log("WARN", "turn", "turn.stop", agent="codex", sid=tid, ok=True, method="force_close", err=str(e))
            return {"ok": True, "note": f"已强制停止进程 ({e})", **_queue_state_dict("codex", tid)}
    return {"ok": False, "error": "没有可停止的桥接回合。桌面端持有的任务请在 Codex 客户端停止"}


def _codex_active_turn(tid):
    """从 rollout 文件尾部寻找最近未结束的 task_started turn_id。"""
    try:
        s = _sqlite_ro(CODEX_STATE, row_factory=sqlite3.Row)
        try:
            row = s.execute("select rollout_path from threads where id=?", (tid,)).fetchone()
        finally:
            s.close()
        rp = _norm_path(row["rollout_path"]) if row else ""
        if not rp or not os.path.exists(rp):
            return ""
        active = ""
        with open(rp, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 524288))
            for raw in f:
                try:
                    o = json.loads(raw)
                except Exception:
                    continue
                if o.get("type") != "event_msg":
                    continue
                p = o.get("payload") or {}
                pt = p.get("type", "")
                if pt == "task_started":
                    active = p.get("turn_id") or ""
                elif pt in ("task_complete", "task_interrupted", "turn_aborted"):
                    active = ""
        return active
    except Exception:
        return ""


def codex_interrupt(tid):
    """通过 app-server JSON-RPC 中断会话当前 turn。turnId 优先从 rollout 解析（权威），回退 thread/read。"""
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    active_turn = _codex_active_turn(tid)
    p = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    q = __import__("queue").Queue()

    def reader():
        for line in p.stdout:
            q.put(line.strip())
    threading.Thread(target=reader, daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait_resp(rid, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                o = json.loads(q.get(timeout=0.5))
                if o.get("id") == rid:
                    return o
            except Exception:
                continue
        return None

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "agy-bridge", "version": "1.0"},
                         "protocolVersion": "0.2.0"}})
        r = wait_resp(1, 12)
        if not r or "error" in r:
            raise RuntimeError(f"app-server 握手失败: {str(r)[:200]}")
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})

        # 先 resume 加入运行中的线程（thread_id 命中 running thread 时 app-server 会 rejoin），
        # 否则 turn/interrupt 会报 thread not found（桌面会话由另一个 app-server 持有）
        send({"jsonrpc": "2.0", "id": 2, "method": "thread/resume",
              "params": {"threadId": tid, "excludeTurns": True}})
        rr = wait_resp(2, 12)
        if rr and "error" in rr:
            # resume 失败不致命，继续尝试 interrupt
            pass

        turn_id = active_turn
        if not turn_id:
            # rollout 没解析到，回退 app-server thread/read
            send({"jsonrpc": "2.0", "id": 20, "method": "thread/read",
                  "params": {"threadId": tid, "includeTurns": True}})
            r = wait_resp(20, 12)
            turns = (r or {}).get("result", {}).get("thread", {}).get("turns", [])
            inprog = [t for t in turns if t.get("status") == "inProgress"]
            if inprog:
                turn_id = inprog[-1]["id"]
        if not turn_id:
            return {"ok": True, "note": "会话没有进行中的 turn，无需中断", "turn": ""}
        send({"jsonrpc": "2.0", "id": 3, "method": "turn/interrupt",
              "params": {"threadId": tid, "turnId": turn_id}})
        r = wait_resp(3, 12)
        if r and "error" in r:
            raise RuntimeError(f"turn/interrupt 失败: {json.dumps(r['error'], ensure_ascii=False)[:300]}")
        return {"ok": True, "turn": turn_id, "note": "已发送中断"}
    finally:
        try:
            p.stdin.close()
        except Exception:
            pass
        try:
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


# ---------- Goal（目标）适配 ----------
CODEX_GOALS = os.path.join(CODEX_HOME, "goals_1.sqlite")
_GOAL_STATUS_MAP = {"usage_limited": "usageLimited", "budget_limited": "budgetLimited"}


def _goal_row(r):
    return {
        "objective": r["objective"],
        "status": _GOAL_STATUS_MAP.get(r["status"], r["status"]),
        "tokenBudget": r["token_budget"],
        "tokensUsed": r["tokens_used"],
        "timeUsedSeconds": r["time_used_seconds"],
        "updatedAt": r["updated_at_ms"],
    }


def codex_goals(tid=None):
    """读 Codex goals_1.sqlite：tid 给定返回单个 goal(或 None)，否则返回 {thread_id: goal}。"""
    if not os.path.exists(CODEX_GOALS):
        return None if tid else {}
    c = _sqlite_ro(CODEX_GOALS, row_factory=sqlite3.Row)
    try:
        if tid:
            r = c.execute("select * from thread_goals where thread_id=?", (tid,)).fetchone()
            return _goal_row(r) if r else None
        return {r["thread_id"]: _goal_row(r) for r in c.execute("select * from thread_goals")}
    except Exception:
        return None if tid else {}
    finally:
        c.close()


def _codex_rpc_raw(method, params=None, capabilities=None):
    """起临时 app-server 调用一个不依赖线程的 RPC（如 model/list / config/read）。

    与 _codex_rpc 的区别：不 resume thread，可声明 capabilities（thread/settings/update
    需要 experimentalApi）。用于全局模型目录与配置的读取。
    """
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    p = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    q = __import__("queue").Queue()
    threading.Thread(target=lambda: [q.put(l.strip()) for l in p.stdout], daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait(rid, timeout=25):
        end = time.time() + timeout
        while time.time() < end:
            try:
                o = json.loads(q.get(timeout=0.5))
                if o.get("id") == rid:
                    return o
            except Exception:
                continue
        return None

    try:
        init_params = {"clientInfo": {"name": "agy-bridge", "version": "1.0"}, "protocolVersion": "0.2.0"}
        if capabilities:
            init_params["capabilities"] = capabilities
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init_params})
        r = wait(1)
        if not r or "error" in r:
            raise RuntimeError(f"app-server 握手失败: {str(r)[:200]}")
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}})
        r = wait(2)
        if r is None:
            raise RuntimeError("app-server 无响应")
        if "error" in r:
            raise RuntimeError(json.dumps(r["error"], ensure_ascii=False)[:300])
        return r.get("result") or {}
    finally:
        try:
            p.stdin.close()
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


_CODEX_MODES = [
    {"id": "default", "name": "执行", "description": "直接分析与修改代码"},
    {"id": "plan", "name": "Plan 规划", "description": "先探索制定实施计划并等待确认"},
]


def codex_models():
    """返回 Codex 可用模型目录 + 每个模型支持的推理强度 + 协作模式。"""
    d = _codex_rpc_raw("model/list", {})
    models = []
    for m in (d.get("data") or []):
        efforts = []
        for e in (m.get("supportedReasoningEfforts") or []):
            efforts.append({
                "value": e.get("reasoningEffort", ""),
                "description": e.get("description", ""),
            })
        models.append({
            "id": m.get("id") or m.get("model", ""),
            "name": m.get("displayName") or m.get("id") or "",
            "description": m.get("description", ""),
            "efforts": efforts,
            "hidden": bool(m.get("hidden")),
        })
    return {"ok": True, "models": models, "modes": _CODEX_MODES}


def codex_model_current(tid=""):
    """返回模型、推理强度与模式：给了 threadId 读草稿/会话级设置，否则读全局默认。"""
    if tid:
        tid = _draft_resolve_id(tid)
        draft = _draft_get("codex", tid)
        if draft:
            g = {}
            if not draft.get("model"):
                try:
                    g = codex_model_current("")
                except Exception:
                    g = {}
            return {
                "ok": True, "scope": "draft", "draft": True,
                "model": draft.get("model") or g.get("model") or "",
                "effort": draft.get("effort") if draft.get("model") else (draft.get("effort") or g.get("effort") or ""),
                "mode": draft.get("mode") or "default",
            }
        pr = _codex_prefs_get(tid)
        try:
            d = _codex_rpc(tid, "thread/read", {"includeTurns": False})
            th = d.get("thread") or d
            has_pm = bool(pr.get("model"))
            cm_obj = th.get("collaborationMode") if isinstance(th, dict) else None
            cm_mode = (cm_obj.get("mode") if isinstance(cm_obj, dict) else "") or ""
            return {
                "ok": True, "scope": "thread",
                "model": pr.get("model") or th.get("model") or "",
                "effort": (pr.get("effort") or "") if has_pm else (pr.get("effort") or th.get("reasoningEffort") or ""),
                "mode": pr.get("mode") or cm_mode or "default",
            }
        except Exception:
            try:
                s, _ = codex_conn()
                try:
                    row = s.execute("select model, reasoning_effort from threads where id=?", (tid,)).fetchone()
                finally:
                    s.close()
                if row:
                    has_pm = bool(pr.get("model"))
                    return {
                        "ok": True, "scope": "thread",
                        "model": pr.get("model") or row["model"] or "",
                        "effort": (pr.get("effort") or "") if has_pm else (pr.get("effort") or row["reasoning_effort"] or ""),
                        "mode": pr.get("mode") or "default",
                    }
            except Exception:
                pass
            if pr:
                return {"ok": True, "scope": "prefs", "model": pr.get("model", ""), "effort": pr.get("effort", ""), "mode": pr.get("mode") or "default"}
            raise
    d = _codex_rpc_raw("config/read", {"key": "model"})
    cfg = d.get("config") or {}
    return {
        "ok": True, "scope": "global",
        "model": cfg.get("model") or "",
        "effort": cfg.get("model_reasoning_effort") or "",
        "mode": "default",
    }


def codex_model_update(tid, model=None, effort=None, mode=None):
    """在已有会话或草稿上切换模型/推理强度/模式。需要 experimentalApi capability。"""
    tid = _draft_resolve_id(tid)
    patch = {}
    settings = {}
    if model is not None and str(model).strip():
        m = str(model).strip()
        patch["model"] = m
        settings["model"] = m
    if effort is not None:
        e = str(effort).strip()
        patch["effort"] = e
        if e:
            settings["reasoningEffort"] = e
    if mode is not None and str(mode).strip():
        md_val = str(mode).strip().lower()
        if md_val in ("default", "plan"):
            patch["mode"] = md_val
    if not patch:
        return {"ok": False, "error": "缺少 model、effort 或 mode"}

    draft = _draft_get("codex", tid)
    if draft:
        upd = _draft_update("codex", tid, patch) or {}
        return {
            "ok": True, "verified": True, "draft": True,
            "actual": {"model": upd.get("model", ""), "effort": upd.get("effort", ""), "mode": upd.get("mode") or "default"},
        }

    if _codex_is_running(tid):
        prefs = _codex_prefs_set(tid, patch)
        return {
            "ok": True, "deferred": True, "verified": False,
            "actual": {"model": prefs.get("model", ""), "effort": prefs.get("effort", ""), "mode": prefs.get("mode") or "default"},
            "note": "会话正在运行，新设置将在下条消息生效",
        }
    if patch == {"mode": patch.get("mode")}:
        prefs = _codex_prefs_set(tid, patch)
        return {
            "ok": True, "verified": True,
            "actual": {"model": prefs.get("model", ""), "effort": prefs.get("effort", ""), "mode": prefs.get("mode") or "default"},
        }
    result = {}
    if settings:
        try:
            result = _codex_rpc(tid, "thread/settings/update", {"settings": settings},
                                capabilities={"experimentalApi": True})
        except Exception as e:
            msg = str(e)
            if any(k in msg for k in ("already has an active writer", "thread-writer-locks", "Access is denied", "thread not found")):
                return {
                    "ok": False,
                    "error": "该会话当前由 Codex 桌面端持有，桥接无法从外部切换模型，请在 Codex 客户端中切换。",
                }
            raise
    prefs = _codex_prefs_set(tid, patch)
    actual = {}
    try:
        check = _codex_rpc(tid, "thread/read", {"includeTurns": False})
        th = check.get("thread") or check
        actual = {
            "model": prefs.get("model") or th.get("model", ""),
            "effort": prefs.get("effort") if "model" in prefs else (prefs.get("effort") or th.get("reasoningEffort", "")),
            "mode": prefs.get("mode") or "default",
            "thread_model": th.get("model", ""),
        }
    except Exception:
        actual = {"model": prefs.get("model", ""), "effort": prefs.get("effort", ""), "mode": prefs.get("mode") or "default"}
    verified = True
    th_model = actual.pop("thread_model", "")
    if "model" in settings and th_model and th_model != settings["model"]:
        actual["model"] = settings["model"]
    return {"ok": True, "result": result, "actual": actual, "verified": verified, "note": ""}


def _agy_split_model_slug(slug):
    s = str(slug or "").strip()
    m = re.match(r"^(.+)-(low|medium|high|xhigh|max)$", s)
    if m and not s.startswith("gpt-oss-"):
        return m.group(1), m.group(2)
    return s, ""


def agy_model_current(cid):
    """读取 AGY 会话偏好与 transcript 最近使用的模型/推理强度/模式。"""
    cid = _draft_resolve_id(cid)
    draft = _draft_get("agy", cid)
    if draft:
        d_model = draft.get("model") or _agy_default_model_id()
        return {
            "ok": True,
            "model": d_model,
            "effort": draft.get("effort") or "",
            "mode": draft.get("mode") or "default",
            "raw_model": "",
            "draft": True,
            "switchable": bool(resolve_agy_cli()),
        }
    prefs = _agy_prefs_get(cid)
    tp = _agy_transcript_path(cid)
    last = ""
    if os.path.exists(tp):
        try:
            with open(tp, "r", encoding="utf-8", errors="replace") as f:
                for raw in f:
                    try:
                        o = json.loads(raw)
                    except Exception:
                        continue
                    m = o.get("model") or ""
                    if m:
                        last = m
        except Exception:
            pass
    base, eff = _agy_split_model_slug(last)
    has_pref_model = bool(prefs.get("model"))
    return {
        "ok": True,
        "model": prefs.get("model") or base,
        "effort": (prefs.get("effort") or "") if has_pref_model else (prefs.get("effort") or eff or ""),
        "mode": prefs.get("mode") or "default",
        "raw_model": last,
        "switchable": bool(resolve_agy_cli()),
    }


def agy_model_update(cid, model=None, effort=None, mode=None):
    """切换并持久化 AGY 会话的模型、推理强度与执行模式（基于官方 agy acp）。"""
    cid = _draft_resolve_id(cid)
    patch = {}
    if model is not None and str(model).strip():
        patch["model"] = str(model).strip()
    if effort is not None:
        patch["effort"] = str(effort).strip()
    if mode is not None and str(mode).strip():
        patch["mode"] = str(mode).strip()
    if not patch:
        return {"ok": False, "error": "缺少 model、effort 或 mode"}

    draft = _draft_get("agy", cid)
    if draft:
        upd = _draft_update("agy", cid, patch) or {}
        actual = {
            "model": upd.get("model", ""),
            "effort": upd.get("effort", ""),
            "mode": upd.get("mode") or "default",
        }
        return {"ok": True, "actual": actual, "verified": True, "draft": True}

    prefs = _agy_prefs_set(cid, patch)
    agy_exe = resolve_agy_cli()
    if not agy_exe:
        return {"ok": False, "error": "未找到官方 Antigravity CLI (agy.exe)"}
    if _agy_is_running(cid):
        return {
            "ok": True, "deferred": True, "verified": False, "actual": prefs,
            "note": "会话正在运行，新设置已保存，将在下条消息生效",
        }
    app_dir = _agy_app_data_dir(cid)
    cwd = _agy_session_cwd(cid)
    proc, stdin_lock, _, _, next_id, info = _agy_acp_open_session(
        agy_exe, app_dir, cid, cwd, timeout=20, mode=prefs.get("mode", ""), prefs=prefs,
    )
    _agy_acp_close_proc(proc, stdin_lock, cid=cid, close_id=next_id)
    actual = dict(prefs)
    for opt in (info.get("configOptions") or []):
        oid = opt.get("id")
        val = opt.get("currentValue")
        if oid == "model" and val:
            actual["model"] = val
        elif oid == "thought_level" and val:
            actual["effort"] = val
        elif oid == "mode" and val:
            actual["mode"] = val
    cur_mid = ((info.get("models") or {}).get("currentModelId") or "").strip()
    if cur_mid and not actual.get("model"):
        actual["model"], actual["effort"] = _agy_split_model_slug(cur_mid)
    return {"ok": True, "actual": actual, "verified": True}


def _codex_rpc(tid, method, params, capabilities=None):
    """起临时 app-server，resume 线程后调用一个 RPC；桌面端持锁时给出明确错误。"""
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    p = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    q = __import__("queue").Queue()
    threading.Thread(target=lambda: [q.put(l.strip()) for l in p.stdout], daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait(rid, timeout=25):
        end = time.time() + timeout
        while time.time() < end:
            try:
                o = json.loads(q.get(timeout=0.5))
                if o.get("id") == rid:
                    return o
            except Exception:
                continue
        return None

    try:
        init_params = {"clientInfo": {"name": "agy-bridge", "version": "1.0"}, "protocolVersion": "0.2.0"}
        if capabilities:
            init_params["capabilities"] = capabilities
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init_params})
        r = wait(1)
        if not r or "error" in r:
            raise RuntimeError(f"app-server 握手失败: {str(r)[:200]}")
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        if method != "thread/read":
            send({"jsonrpc": "2.0", "id": 2, "method": "thread/resume",
                  "params": {"threadId": tid, "excludeTurns": True}})
            r2 = wait(2)
            if r2 is None:
                raise RuntimeError("app-server thread/resume 无响应")
            if "error" in r2:
                raise RuntimeError(json.dumps(r2["error"], ensure_ascii=False)[:300])
        send({"jsonrpc": "2.0", "id": 3, "method": method, "params": dict(params, threadId=tid)})
        r = wait(3)
        if r is None:
            raise RuntimeError("app-server 无响应")
        if "error" in r:
            raise RuntimeError(json.dumps(r["error"], ensure_ascii=False)[:300])
        return r.get("result") or {}
    finally:
        try:
            p.stdin.close()
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


def codex_goal_action(tid, action, objective=""):
    """action: set(设置/替换目标) / pause / resume / clear。"""
    def rpc_goal_set(params):
        # 不同 Codex 版本对参数校验不同：若返回 -32602（参数无效，如不认识 origin 字段），
        # 去掉可选的 origin 再试一次，最后只保留 status/objective 等必要字段
        try:
            return _codex_rpc(tid, "thread/goal/set", params)
        except Exception as e:
            if "-32602" in str(e) and "origin" in params:
                return _codex_rpc(tid, "thread/goal/set", {k: v for k, v in params.items() if k != "origin"})
            raise

    try:
        if action == "set":
            if not objective.strip():
                return {"ok": False, "error": "目标内容为空"}
            rpc_goal_set({"objective": objective.strip(), "status": "active", "origin": "user"})
        elif action == "pause":
            rpc_goal_set({"status": "paused", "origin": "user"})
        elif action == "resume":
            rpc_goal_set({"status": "active", "origin": "user"})
        elif action == "clear":
            _codex_rpc(tid, "thread/goal/clear", {})
        else:
            return {"ok": False, "error": "未知操作"}
        return {"ok": True, "goal": codex_goals(tid)}
    except Exception as e:
        msg = str(e)
        if "thread-writer-locks" in msg or "Access is denied" in msg or "thread not found" in msg:
            return {"ok": False, "error": "该会话由 Codex 桌面端持有，桥接无法从外部修改目标，请在 Codex 客户端用 /goal 操作。"}
        return {"ok": False, "error": msg[:300]}


AGY_GOAL_NOTE = (
    "The user has marked this task with /goal, indicating that this task is intended to run for a long time "
    "without user input, e.g. overnight. You should be extra thorough and only stop when you are confident the "
    "goal has been completely fulfilled. The system will force you to continue execution, prompting you to audit "
    "your work until completion. Once complete, include <!-- GOAL_COMPLETE --> in your response. If the user "
    "explicitly asked to stop or cancel this goal, include <!-- GOAL_CANCELLED --> in your response to cancel the goal."
)


def agy_goal(cid):
    """AGY 的 /goal 没有独立存储：从 transcript 找最后一条以 /goal 开头的用户输入，
    再看其后模型回复里的 GOAL_COMPLETE / GOAL_CANCELLED 标记判定状态。"""
    p = _agy_transcript_path(cid)
    if not os.path.exists(p):
        return None
    goal = None
    try:
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                typ, content = o.get("type", ""), o.get("content") or ""
                if typ == "USER_INPUT" and o.get("source") == "USER_EXPLICIT":
                    m = re.search(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", content, re.S)
                    txt = (m.group(1) if m else content)
                    txt = re.sub(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|CONTEXT)>.*?</\1>", "", txt, flags=re.S).strip()
                    if txt.startswith("/goal"):
                        goal = {"objective": txt[5:].strip(), "status": "active", "updatedAt": _iso_ms(o.get("created_at"))}
                elif typ == "SYSTEM_MESSAGE" and _is_bridge_msg(content, cid=cid) and "/goal" in content \
                        :
                    m = re.search(r"content=([\s\S]*?)\s*</SYSTEM_MESSAGE>", content)
                    t = re.sub(r"<ADDITIONAL_METADATA>.*?</ADDITIONAL_METADATA>", "", m.group(1) if m else "", flags=re.S).strip()
                    if t.startswith("/goal"):
                        goal = {"objective": t[5:].strip(), "status": "active", "updatedAt": _iso_ms(o.get("created_at"))}
                elif goal and typ == "PLANNER_RESPONSE":
                    if "<!-- GOAL_COMPLETE -->" in content:
                        goal["status"] = "complete"
                    elif "<!-- GOAL_CANCELLED -->" in content:
                        goal["status"] = "cancelled"
    except Exception:
        return None
    return goal


def agy_goal_set(cid, objective):
    """向 AGY 会话发送 /goal 指令（桥接消息不会触发斜杠命令，手工附带 goal 说明）。"""
    objective = objective.strip()
    if not objective:
        return {"ok": False, "error": "目标内容为空"}
    content = f"/goal {objective}\n\n<ADDITIONAL_METADATA>\n/goal is a [Slash Command]:\n{AGY_GOAL_NOTE}\n</ADDITIONAL_METADATA>"
    return agy_send(cid, content)


def agy_goal_cancel(cid):
    return agy_send(cid, "取消当前 /goal 目标，停止继续执行。请在回复中包含 <!-- GOAL_CANCELLED -->。")


def codex_quota():
    """额度余量：app-server account/rateLimits/read（官方协议）。返回各 bucket 的 5h/周窗口已用百分比与重置时间。"""
    codex_exe = resolve_codex_exe()
    if not codex_exe:
        raise RuntimeError("未找到 codex.exe（已检查默认安装路径、PATH 及运行中进程）")
    p = subprocess.Popen(
        [codex_exe, "app-server", "--stdio"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    q = __import__("queue").Queue()
    threading.Thread(target=lambda: [q.put(l.strip()) for l in p.stdout], daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait(rid, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            try:
                o = json.loads(q.get(timeout=0.5))
                if o.get("id") == rid:
                    return o
            except Exception:
                continue
        return None

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "agy-bridge", "version": "1.0"}, "protocolVersion": "0.2.0"}})
        if not wait(1):
            raise RuntimeError("app-server 握手失败")
        send({"jsonrpc": "2.0", "method": "initialized", "params": {}})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/rateLimits/read"})
        r = wait(2)
        if not r or "error" in r:
            raise RuntimeError(json.dumps((r or {}).get("error", "无响应"), ensure_ascii=False)[:200])
        res = r["result"]
    finally:
        try:
            p.stdin.close()
            p.terminate()
            p.wait(timeout=3)
        except Exception:
            pass

    def win(w):
        if not w:
            return None
        return {"usedPercent": w.get("usedPercent", 0), "remainingPercent": 100 - w.get("usedPercent", 0),
                "windowMins": w.get("windowDurationMins"), "resetsAt": (w.get("resetsAt") or 0) * 1000}

    buckets = res.get("rateLimitsByLimitId") or {"codex": res.get("rateLimits") or {}}
    out = []
    for k, v in buckets.items():
        cr = v.get("credits") or {}
        out.append({"id": k, "name": v.get("limitName") or v.get("normalModelSlug") or k,
                    "plan": v.get("planType"), "primary": win(v.get("primary")),
                    "secondary": win(v.get("secondary")),
                    "credits": cr.get("balance") if cr.get("hasCredits") else None,
                    "unlimited": bool(cr.get("unlimited"))})
    return out


def _agy_cli_version_safe():
    exe = resolve_agy_cli()
    return _agy_cli_version(exe) if exe else ""


def agy_quota(force=False):
    """获取 Antigravity 额度（Gemini / Claude-GPT 周与 5 小时窗口，动态跳过禁用窗口）。"""
    return fetch_agy_quota(
        home_dir=HOME,
        resolve_agy_cli_fn=resolve_agy_cli,
        cli_version_fn=_agy_cli_version_safe,
        force=force,
    )


def codex_quota_bundle(force=False):
    """获取 Codex 额度：优先快速 wham/usage 接口，失败自动回退 app-server 与本地会话缓存。"""
    return fetch_codex_quota(
        codex_home=CODEX_HOME,
        app_server_quota_fn=codex_quota,
        force=force,
    )


# ---------- 多节点聚合 ----------
NODES_PATH = os.path.join(HERE, "nodes.json")


def _load_cfg():
    try:
        with open(NODES_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


_LOCAL_SELF_HOSTS_CACHE = None


def _local_self_hosts():
    global _LOCAL_SELF_HOSTS_CACHE
    if _LOCAL_SELF_HOSTS_CACHE is not None:
        return _LOCAL_SELF_HOSTS_CACHE
    import socket
    hosts = {"127.0.0.1", "localhost", "::1"}
    try:
        hn = socket.gethostname().strip().lower()
        if hn:
            hosts.add(hn)
            hosts.add(hn.split(".")[0])
            try:
                _, aliases, ips = socket.gethostbyname_ex(hn)
                hosts.update(a.strip().lower() for a in aliases if a)
                hosts.update(ip.strip().lower() for ip in ips if ip)
            except Exception:
                pass
            try:
                for fam_info in socket.getaddrinfo(hn, None):
                    if fam_info and len(fam_info) >= 5 and fam_info[4]:
                        ip = str(fam_info[4][0]).split("%")[0].strip().lower()
                        if ip:
                            hosts.add(ip)
            except Exception:
                pass
    except Exception:
        pass
    _LOCAL_SELF_HOSTS_CACHE = hosts
    return hosts


def _is_self_node_url(raw_url):
    try:
        u = urlparse(str(raw_url or "").strip())
        host = (u.hostname or "").strip().lower()
        if not host:
            return False
        port = u.port or (443 if (u.scheme or "").lower() == "https" else 80)
        local_port = int(os.environ.get("AGY_BRIDGE_PORT") or _bridge_server_ref.get("port") or 8765)
        return port == local_port and host in _local_self_hosts()
    except Exception:
        return False


def _create_related(req):
    """Create a draft only. Sending still goes through the ordinary outbox."""
    from workspace_fs import _run_git
    agent, child, sid = req["agent"], req["childAgent"], req["sid"]
    action = req["action"]
    if child not in ("codex", "agy") or action not in ("branch", "isolated", "review"):
        raise ValueError("不支持的协作方式")
    if action == "review" and child != "codex":
        raise ValueError("该执行端尚不支持只读沙箱")
    if not any(r["id"] == sid for r in _reading_catalog(agent)):
        raise ValueError("会话已不可用")
    workspace = _import_session_workspace(agent, sid)
    if not workspace or not os.path.isdir(workspace):
        raise ValueError("找不到会话工作区")
    if not (resolve_codex_exe() if child=="codex" else resolve_agy_cli()):
        raise ValueError("请先在这台设备上安装目标 Agent")
    base = ""
    if action == "isolated":
        root = _run_git(workspace, ["rev-parse", "--show-toplevel"])
        revision = _run_git(workspace, ["rev-parse", "--verify", "HEAD"])
        if root.returncode or revision.returncode or not re.fullmatch("[0-9a-f]{40,64}", revision.stdout.strip()):
            raise ValueError("该项目没有可用的 Git 提交，未创建协作会话")
        base = revision.stdout.strip()
        root = os.path.realpath(root.stdout.strip())
        if os.path.normcase(os.path.realpath(workspace)) != os.path.normcase(root):
            raise ValueError("请从仓库根目录的会话发起隔离开发")
        new_path = os.path.join(os.path.dirname(root), os.path.basename(root)+"-ab-"+uuid.uuid4().hex[:12])
        result = _run_git(root, ["-c", "core.hooksPath="+os.devnull, "worktree", "add", "--detach", new_path, base], timeout=90)
        if result.returncode:
            raise ValueError("创建独立工作树失败，未回退到共用目录")
        workspace = new_path
    create = codex_create_session if child == "codex" else agy_create_session
    result = create(cwd=workspace, mode="default")
    if child == "codex":
        _codex_prefs_set(result["id"], {"reviewPolicy": "readonly" if action=="review" else "workspace",
                                         "reviewVersion": uuid.uuid4().hex})
    return {"id":result["id"], "base":base, "workspace":workspace}


from bridge.turn_evidence import TurnEvidence
_turn_samples = TurnEvidence(DATA_DIR, lambda a,s: _import_session_workspace(a,s))


def _source_evidence(req):
    from bridge.evidence import lookup
    agent, sid = req.get("agent"), req.get("sid")
    if (agent not in ("codex","agy","workbuddy") or not isinstance(sid, str)
            or not re.fullmatch(r"[\w.:@-]{1,256}", sid)):
        raise ValueError("请核对会话来源")
    if req.get("sample"):
        return {"sample":_turn_samples.lookup(agent,sid,int(req.get("ts") or 0),str(req.get("turnId") or ""))}
    workspace = _import_session_workspace(agent, sid)
    record = lookup(workspace, req.get("runId", ""))
    if record.get("playUrl"):
        mounts = [m for m in _mounts().list_mounts() if m.get("name") in ("Easel", "创作工作台", "Easel 创作台")
                  and urlparse(m.get("url") or "").hostname in ("localhost", "127.0.0.1", "::1")]
        if len(mounts) == 1:
            record["mountId"] = mounts[0]["id"]
    if req.get("bind"):
        if not record.get("connected") or req.get("expectedId") != record["runId"]:
            raise ValueError("未连接或记录已更新，请刷新核对")
        position = int(req.get("idx"))
        msg = next((m for m in _history_items(agent, sid) if m.get("idx")==position), None)
        if msg is None or int(msg.get("ts") or 0)!=int(req.get("ts") or 0):
            raise ValueError("原消息已变更，请先核对")
        return _reading.bind(req, record)
    return {"evidence": record}


def _reading_catalog(agent):
    if agent == "codex":
        return codex_collect(True)
    if agent == "agy":
        return collect(True)
    import wb_api
    result = wb_api.sessions()
    if not result.get("ok"):
        raise ValueError("WorkBuddy 暂时不可用")
    return result.get("sessions") or []


from bridge.reading import Reading
_reading = Reading(DATA_DIR, _reading_catalog, lambda agent, sid: _history_items(agent, sid), _create_related, _draft_resolve_id)


def load_nodes():
    """读取 nodes.json：{"name":"本机显示名","nodes":[{"id","name","url"}]}；缺失或仅指向本机则只有本机。
    访问边界由 Tailscale 保证，无应用层口令。"""
    cfg = _load_cfg()
    import socket
    nodes = [{"id": "local", "name": cfg.get("name") or socket.gethostname(), "url": ""}]
    for n in cfg.get("nodes", []):
        if n.get("id") and n.get("url") and n["id"] != "local" and not _is_self_node_url(n["url"]):
            node = {"id": n["id"], "name": n.get("name") or n["id"], "url": n["url"].rstrip("/")}
            if "instanceId" in n or "candidates" in n:
                node.update(instanceId=instance_id(n.get("instanceId")), candidates=n.get("candidates", []))
                if node["instanceId"] and node["instanceId"] == instance_id(cfg.get("instanceId")):
                    continue
            nodes.append(node)
    return nodes


_NO_PROXY = None


def _http(url, method="GET", body=None, timeout=15, content_type="application/json", *, expected=""):
    """直连其他节点（复用持久 Keep-Alive 连接池，支持 Gzip，绕过系统代理）。返回 (status, bytes, content_type)。"""
    return pool_request(url, method=method, body=body, timeout=timeout, content_type=content_type,
                        headers={TARGET_HEADER: expected} if expected else None)


_node_routes = NodeRoutes(lambda *args, **kwargs: _http(*args, **kwargs), _is_self_node_url)


NODE_PROBE_TIMEOUT_S = (3.5, 5.0)
NODE_DOWN_GRACE_S = 60.0  # 仅已成功连通过的节点短暂抖动时容忍 60s（poor），启动从未连通则立即判 down
_node_reach_lock = threading.Lock()
_node_reach = {}        # nid -> {"last_ok_ts": float, "first_fail_ts": float}
_node_quality_prev = {} # nid -> previous quality string


def _classify_remote_node(nid, ok, ms, t0, now):
    with _node_reach_lock:
        st = _node_reach.setdefault(nid, {"last_ok_ts": 0.0, "first_fail_ts": 0.0})
        if ok:
            st["last_ok_ts"] = now
            st["first_fail_ts"] = 0.0
            return True, ("good" if ms < 200 else "poor")
        if st["last_ok_ts"] <= 0.0:
            if st["first_fail_ts"] <= 0.0:
                st["first_fail_ts"] = t0
            return False, "down"
        if st["first_fail_ts"] <= 0.0:
            st["first_fail_ts"] = t0
        if now - st["first_fail_ts"] >= NODE_DOWN_GRACE_S:
            return False, "down"
        return True, "poor"


def _maybe_emit_node_quality_change(nid, name, quality, online, ms=None, probe_err=""):
    with _node_reach_lock:
        prev = _node_quality_prev.get(nid)
        _node_quality_prev[nid] = quality
    if prev and prev != quality:
        lvl = "ERROR" if quality == "down" else ("WARN" if quality == "poor" else "INFO")
        diag_log(
            lvl,
            "network",
            "node.quality_changed",
            node=nid,
            name=name,
            from_q=prev,
            to_q=quality,
            online=bool(online),
            ms=ms,
            err=str(probe_err or ""),
        )
        _emit_bus_event(
            "node.quality.changed",
            subject=f"node:{nid}",
            nodeId=nid,
            nodeName=name,
            previous=prev,
            quality=quality,
            online=online,
            latencyMs=ms,
        )


def nodes_status():
    """并发探测各节点在线状态（本机恒在线）。"""
    import time as _t
    nodes = load_nodes()
    out = [None] * len(nodes)
    batch_t0 = _t.time()

    def probe(i, n):
        ok, ms = True, 0
        probe_err = ""
        t0 = _t.time()
        if n["url"]:
            try:
                target = _node_routes.resolve(n)
                st, _, _ = _http(target["url"] + "/api/health", timeout=NODE_PROBE_TIMEOUT_S,
                                 expected=target.get("instanceId"))
                ok = st == 200
                if not ok:
                    probe_err = f"HTTP {st}"
            except Exception as e:
                ok = False
                probe_err = f"{e.__class__.__name__}: {e}"
            ms = int((_t.time() - t0) * 1000)
            online, quality = _classify_remote_node(n["id"], ok, ms, t0, _t.time())
            _maybe_emit_node_quality_change(n["id"], n["name"], quality, online, ms if ok else None, probe_err=probe_err)
        else:
            online, quality = True, "good"
        out[i] = {"id": n["id"], "name": n["name"], "online": online, "remote": bool(n["url"]),
                  "latency_ms": ms if n["url"] and ok else None, "quality": quality}

    ths = [threading.Thread(target=probe, args=(i, n)) for i, n in enumerate(nodes)]
    [th.start() for th in ths]
    [th.join(7.0) for th in ths]
    res = []
    for o, n in zip(out, nodes):
        if o is not None:
            res.append(o)
        else:
            online, quality = _classify_remote_node(n["id"], False, 0, batch_t0, _t.time())
            _maybe_emit_node_quality_change(n["id"], n["name"], quality, online, None, probe_err="probe_join_timeout")
            res.append({"id": n["id"], "name": n["name"], "online": online, "remote": bool(n["url"]),
                        "latency_ms": None, "quality": quality})
    return res


_nodes_cache = {"data": None, "ts": 0.0, "busy": False}


def nodes_status_cached():
    """立即返回上次探测结果（不阻塞）；过期则后台刷新。首次没有缓存时返回 unknown，避免慢节点拖住页面。"""
    import time as _t
    now = _t.time()
    if (now - _nodes_cache["ts"] > 8 or _nodes_cache["data"] is None) and not _nodes_cache["busy"]:
        _nodes_cache["busy"] = True

        def _refresh():
            try:
                _nodes_cache["data"] = nodes_status()
                _nodes_cache["ts"] = _t.time()
            finally:
                _nodes_cache["busy"] = False
        threading.Thread(target=_refresh, daemon=True).start()
    cur = load_nodes()
    data = _nodes_cache["data"]
    if data is None:
        return [{"id": n["id"], "name": n["name"], "online": False if n["url"] else True, "remote": bool(n["url"]),
                 "latency_ms": None, "quality": "good" if not n["url"] else "unknown"} for n in cur]
    by = {d["id"]: d for d in data}
    return [by.get(n["id"]) or {"id": n["id"], "name": n["name"], "online": False if n["url"] else True, "remote": bool(n["url"]),
                                "latency_ms": None, "quality": "unknown"} for n in cur]


# ---------- 持久化 / 审计日志 ----------
def _jload(path, default):
    return safe_json_load(path, default)


def _jsave(path, obj):
    atomic_json_save(path, obj)


def _append_jsonl(path, rec, max_bytes=2_000_000):
    with _audit_lock:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            if os.path.exists(path) and os.path.getsize(path) > max_bytes:
                os.replace(path, path + ".1")
        except OSError:
            pass
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass


def audit(event, **kw):
    rec = {"ts": int(time.time() * 1000), "event": event}
    for k, v in kw.items():
        rec[k] = redact(v)[:300] if isinstance(v, str) else v
    try:
        _append_jsonl(AUDIT_LOG_PATH, rec)
    except Exception:
        pass


_BAD_GOAL = {"blocked": "受阻", "usageLimited": "额度受限", "budgetLimited": "预算受限"}


# ---------- 镜像同步（C1）：远端节点只读快照缓存，弱链路下面板秒开 ----------
# 设计：stale-while-revalidate。远端 GET 会话/项目列表时先回缓存（毫秒级），
# 后台低频刷新真实数据；写操作（send/create/stop）不走缓存，仍直连转发。
# 回退：git revert 本段并还原 _node_route / cmd_serve 两处挂钩即回到实时转发。
MIRROR_PATH = os.path.join(HERE, "mirror_cache.json")
MIRROR_SESSION_ROUTES = ("/api/sessions", "/api/codex/sessions", "/api/workbuddy/sessions")
MIRROR_HEALTH_ROUTES = ("/api/health", "/api/codex/health", "/api/workbuddy/health")
MIRROR_AUX_ROUTES = (
    "/api/workbuddy/projects",
    "/api/models",
    "/api/agy/quota",
    "/api/codex/models",
    "/api/workbuddy/models",
    "/api/codex/quota",
)
MIRROR_ROUTES = MIRROR_SESSION_ROUTES + MIRROR_HEALTH_ROUTES + MIRROR_AUX_ROUTES
MIRROR_BG_ROUTES = MIRROR_SESSION_ROUTES + MIRROR_HEALTH_ROUTES
MIRROR_INTERVAL = 30   # 后台刷新间隔（秒）
MIRROR_STALE = 600     # 缓存超过该秒数标记为 stale（秒）
_mirror_lock = threading.RLock()
_mirror_refreshing = set()   # 正在后台刷新的 (nid, canon_key)
_mirror_inflight = {}        # (nid, canon_key) -> threading.Event
_mirror_inflight_res = {}    # (nid, canon_key) -> (data_or_None, err_or_None)
_mirror_mem = None
_mirror_mem_path = None


def _mirror_canon_key(key):
    u = urlparse(str(key or ""))
    path = u.path or "/"
    q = parse_qs(u.query, keep_blank_values=True)
    pairs = []
    for k in sorted(q.keys()):
        if k in ("fresh", "ver"):
            continue
        for v in q[k]:
            if k == "archived" and str(v).lower() in ("", "0", "false"):
                continue
            if k in ("project", "search") and not str(v):
                continue
            pairs.append((k, v))
    qs = urlencode(pairs)
    return path + ("?" + qs if qs else "")


def _mirror_prepare_data(canon_key, data, remote_has_ver=False):
    if not isinstance(data, dict):
        return data, bool(remote_has_ver)
    out = dict(data)
    out.pop("mirrored", None)
    out.pop("unchanged", None)
    base_path = urlparse(canon_key).path
    upstream_ver = bool(out.get("ver")) or bool(remote_has_ver)
    if base_path in MIRROR_SESSION_ROUTES and out.get("ok") and not out.get("ver"):
        out["ver"] = compute_ver({"sessions": out.get("sessions") or [], "projects": out.get("projects") or []})
    return out, upstream_ver


def _mirror_get_mem():
    global _mirror_mem, _mirror_mem_path
    with _mirror_lock:
        if _mirror_mem is not None and _mirror_mem_path == MIRROR_PATH:
            return _mirror_mem
        raw = _jload(MIRROR_PATH, {})
        cleaned = {}
        changed = False
        if isinstance(raw, dict):
            for nid, entries in raw.items():
                if not isinstance(entries, dict):
                    changed = True
                    continue
                node_map = cleaned.setdefault(nid, {})
                for raw_k, ent in entries.items():
                    if not isinstance(ent, dict):
                        changed = True
                        continue
                    ck = _mirror_canon_key(raw_k)
                    if ck != raw_k:
                        changed = True
                    data, rver = _mirror_prepare_data(ck, ent.get("data"), ent.get("remote_ver", False))
                    fms = int(ent.get("fetched_ms") or 0)
                    prev = node_map.get(ck)
                    if prev is None or fms >= int(prev.get("fetched_ms") or 0):
                        if isinstance(data, dict) and data != ent.get("data"):
                            changed = True
                        node_map[ck] = {"data": data, "fetched_ms": fms, "remote_ver": bool(rver)}
        if changed:
            try:
                _jsave(MIRROR_PATH, cleaned)
            except Exception:
                pass
        _mirror_mem = cleaned
        _mirror_mem_path = MIRROR_PATH
        return _mirror_mem


def _mirror_load():
    return _mirror_get_mem()


def _mirror_entry(nid, key):
    ck = _mirror_canon_key(key)
    with _mirror_lock:
        return (_mirror_get_mem().get(nid) or {}).get(ck)


def _mirror_save(nid, key, data, remote_has_ver=False):
    ck = _mirror_canon_key(key)
    clean_data, rver = _mirror_prepare_data(ck, data, remote_has_ver=remote_has_ver)
    with _mirror_lock:
        cache = _mirror_get_mem()
        node = cache.setdefault(nid, {})
        node[ck] = {"data": clean_data, "fetched_ms": int(time.time() * 1000), "remote_ver": bool(rver)}
        if len(node) > 16:  # 每节点最多 16 个规范化 key，防止膨胀
            oldest = sorted(node.items(), key=lambda kv: kv[1].get("fetched_ms", 0))
            for k, _ in oldest[:len(node) - 16]:
                del node[k]
        _jsave(MIRROR_PATH, cache)
    return clean_data


def _mirror_touch(nid, key):
    ck = _mirror_canon_key(key)
    with _mirror_lock:
        cache = _mirror_get_mem()
        node = cache.get(nid)
        if node and ck in node:
            node[ck]["fetched_ms"] = int(time.time() * 1000)
            node[ck]["remote_ver"] = True
            _jsave(MIRROR_PATH, cache)
            return node[ck]["data"]
    return None


def _mirror_invalidate(nid):
    with _mirror_lock:
        cache = _mirror_get_mem()
        if nid in cache:
            cache.pop(nid, None)
            _jsave(MIRROR_PATH, cache)


def _mirror_start_fetch(nid, url, key, expected=""):
    """Singleflight 拉取启动器：同一 (nid, canon_key) 并发请求复用同一上游通道并在守护线程完成后落盘。"""
    ck = _mirror_canon_key(key)
    full_key = (nid, ck)
    with _mirror_lock:
        ev = _mirror_inflight.get(full_key)
        if ev is not None:
            return ev, full_key
        ev = threading.Event()
        _mirror_inflight[full_key] = ev
        _mirror_refreshing.add(full_key)

    def _runner():
        data_res, err_res = None, None
        try:
            ent = _mirror_entry(nid, ck)
            base_path = urlparse(ck).path
            send_path = ck
            used_ver = False
            if base_path in MIRROR_SESSION_ROUTES and ent and ent.get("remote_ver") and isinstance(ent.get("data"), dict) and ent["data"].get("ver"):
                sep = "&" if "?" in ck else "?"
                send_path = f"{ck}{sep}ver={quote(str(ent['data']['ver']), safe='')}"
                used_ver = True
            if base_path in MIRROR_HEALTH_ROUTES:
                to = (3.5, 6.0)
            elif base_path in MIRROR_SESSION_ROUTES:
                to = (4.5, 28.0)
            elif base_path.endswith("/quota"):
                to = (4.0, 25.0)
            else:
                to = (4.0, 12.0)
            st, raw, _ = _http(url + send_path, timeout=to, expected=expected)
            if st == 200:
                parsed = json.loads(raw.decode("utf-8", "replace"))
                if isinstance(parsed, dict) and parsed.get("unchanged") and used_ver:
                    touched = _mirror_touch(nid, ck)
                    if touched is not None:
                        data_res = touched
                if data_res is None:
                    data_res = _mirror_save(
                        nid,
                        ck,
                        parsed,
                        remote_has_ver=bool(isinstance(parsed, dict) and parsed.get("ver")),
                    )
            else:
                err_res = BridgeError(
                    f"HTTP_{st}",
                    "upstream",
                    "远端响应异常",
                    f"上游返回 HTTP {st}",
                    http_status=502 if st >= 500 else st,
                )
        except Exception as e:
            err_res = e
        finally:
            with _mirror_lock:
                _mirror_inflight_res[full_key] = (data_res, err_res)
                _mirror_refreshing.discard(full_key)
                _mirror_inflight.pop(full_key, None)
                ev.set()

    threading.Thread(target=_runner, daemon=True).start()
    return ev, full_key


def _mirror_fetch_ex(nid, url, key, wait_timeout=28.0, expected=""):
    """等待 singleflight 上游拉取结果，返回 (data_or_None, err_or_None)。"""
    ev, full_key = _mirror_start_fetch(nid, url, key, expected)
    if not ev.wait(timeout=wait_timeout):
        return None, TimeoutError("远端节点同步超时")
    with _mirror_lock:
        return _mirror_inflight_res.get(full_key, (None, None))


def _mirror_fetch(nid, url, key, expected=""):
    """向远端拉一份快照并写缓存。成功返回 data，失败返回 None。"""
    data, _ = _mirror_fetch_ex(nid, url, key, wait_timeout=28.0, expected=expected)
    return data


def _mirror_maybe_refresh(nid, url, key, expected=""):
    """缓存距上次拉取超过 MIRROR_INTERVAL 则后台刷新（不阻塞响应）。"""
    ck = _mirror_canon_key(key)
    ent = _mirror_entry(nid, ck)
    if ent is None:
        return
    if time.time() - ent.get("fetched_ms", 0) / 1000 < MIRROR_INTERVAL:
        return
    with _mirror_lock:
        if (nid, ck) in _mirror_inflight:
            return
    _mirror_start_fetch(nid, url, ck, expected)


def _mirror_serve(nid, url, key, client_ver="", expected=""):
    """命中缓存 → 立即返回带 mirrored 标记的响应（支持 ?ver= 秒回 unchanged）；未命中 → None。"""
    ck = _mirror_canon_key(key)
    ent = _mirror_entry(nid, ck)
    if ent is None:
        return None
    _mirror_maybe_refresh(nid, url, ck, expected)
    data = dict(ent.get("data") or {})
    age = max(0, int(time.time() - ent.get("fetched_ms", 0) / 1000))
    with _mirror_lock:
        refreshing = (nid, ck) in _mirror_inflight
    mir_meta = {"age_s": age, "stale": age > MIRROR_STALE, "refreshing": refreshing}
    srv_ver = str(data.get("ver") or "")
    if client_ver and srv_ver and client_ver == srv_ver:
        return {"ok": True, "unchanged": True, "ver": srv_ver, "mirrored": mir_meta}
    data["mirrored"] = mir_meta
    return data


def mirror_loop():
    """后台预热与并发低频刷新：启动 2s 后立即预热，优先刷新健康检查与主会话列表。"""
    time.sleep(2.0)
    while True:
        try:
            for n in load_nodes():
                if not n["url"]:
                    continue
                try:
                    target = _node_routes.resolve(n)
                except (ConnectionError, ValueError):
                    continue
                nid, nurl = _node_cache_key(n), target["url"]
                mem_keys = set((_mirror_get_mem().get(nid) or {}).keys())
                raw_keys = set(MIRROR_BG_ROUTES) | mem_keys
                keys = sorted(set(_mirror_canon_key(k) for k in raw_keys if urlparse(k).path in MIRROR_ROUTES))
                todo = []
                for key in keys:
                    ent = _mirror_entry(nid, key)
                    if ent is not None and time.time() - ent.get("fetched_ms", 0) / 1000 < MIRROR_INTERVAL:
                        continue
                    todo.append(key)
                if todo:
                    def _prio(k):
                        p = urlparse(k).path
                        if p in MIRROR_HEALTH_ROUTES:
                            return 0
                        if p == "/api/sessions":
                            return 1
                        return 2
                    todo.sort(key=_prio)
                    q_todo = list(todo)
                    q_lock = threading.Lock()

                    def _worker(nid=nid, nurl=nurl, q_lock=q_lock, q_todo=q_todo, expected=n.get("instanceId")):
                        while True:
                            with q_lock:
                                if not q_todo:
                                    return
                                k = q_todo.pop(0)
                            if _mirror_fetch(nid, nurl, k, expected) is not None:
                                audit("mirror_sync", node=nid, key=k)

                    workers = [threading.Thread(target=_worker, daemon=True) for _ in range(min(2, len(todo)))]
                    for w in workers:
                        w.start()
                    for w in workers:
                        w.join(timeout=35.0)
        except Exception as e:
            audit("mirror_loop_error", error=str(e))
            diag_log("WARN", "network", "node.mirror_error", err=str(e), dedupe_key="mirror_loop", cooldown_s=60.0)
        time.sleep(MIRROR_INTERVAL)


def build_overview():
    """跨节点全局总览：并发汇聚所有节点的三端健康状态、进行中任务、近期会话与受阻目标。"""
    nodes = load_nodes()
    qual = {d["id"]: d for d in nodes_status_cached()}
    per_node = [None] * len(nodes)

    def _collect_node(idx, n):
        nid, name, url = n["id"], n["name"], n["url"]
        info = {"id": nid, "name": name, "remote": bool(url),
                "online": True if not url else bool((qual.get(nid) or {}).get("online", True)),
                "quality": (qual.get(nid) or {}).get("quality", "unknown"),
                "health": {}, "installed": {"agy": True, "codex": True, "workbuddy": True},
                "clientRunning": {"agy": None, "codex": None, "workbuddy": None},
                "canLaunch": {"agy": False, "codex": False, "workbuddy": False},
                "probeFailed": {"agy": False, "codex": False, "workbuddy": False},
                "sessions": {"agy": [], "codex": [], "workbuddy": []}}
        if not url:
            try:
                ag_h = agy_health()
                info["installed"]["agy"] = bool(ag_h.get("installed", is_agy_installed()))
                info["health"]["agy"] = bool(ag_h.get("ok"))
                info["clientRunning"]["agy"] = bool(ag_h.get("clientRunning"))
                info["canLaunch"]["agy"] = bool(ag_h.get("canLaunch"))
            except Exception:
                info["installed"]["agy"] = is_agy_installed()
                info["health"]["agy"] = False
                info["probeFailed"]["agy"] = True
            try:
                info["installed"]["codex"] = is_codex_installed()
                info["health"]["codex"] = _dot_available() or (bool(resolve_codex_exe()) and os.path.exists(CODEX_STATE))
                info["clientRunning"]["codex"] = is_agent_client_running("codex")
                info["canLaunch"]["codex"] = bool(resolve_client_launch_target("codex"))
            except Exception:
                info["installed"]["codex"] = False
                info["health"]["codex"] = False
                info["probeFailed"]["codex"] = True
            try:
                import wb_api
                wb_st = wb_api.status()
                info["installed"]["workbuddy"] = bool(wb_st.get("installed", wb_st.get("state") != "not_installed"))
                info["health"]["workbuddy"] = wb_st.get("state") == "ready"
                info["clientRunning"]["workbuddy"] = bool(wb_st.get("clientRunning", wb_st.get("running")))
                info["canLaunch"]["workbuddy"] = bool(wb_st.get("canLaunch", info["installed"]["workbuddy"]))
            except Exception:
                info["installed"]["workbuddy"] = False
                info["health"]["workbuddy"] = False
                info["probeFailed"]["workbuddy"] = True
            if info["installed"]["agy"]:
                try:
                    info["sessions"]["agy"] = collect(True)
                except Exception:
                    pass
            if info["installed"]["codex"]:
                try:
                    info["sessions"]["codex"] = codex_collect(True)
                except Exception:
                    pass
            if info["installed"]["workbuddy"]:
                try:
                    import wb_api
                    d = wb_api.sessions()
                    info["sessions"]["workbuddy"] = d.get("sessions") or [] if d.get("ok") else []
                except Exception:
                    pass
            per_node[idx] = info
            return

        try:
            url = _node_routes.resolve(n)["url"]
        except (ConnectionError, ValueError):
            info["online"] = False
            per_node[idx] = info
            return
        fail_cnt = 0
        for tab, hpath in (("agy", "/api/health"), ("codex", "/api/codex/health"), ("workbuddy", "/api/workbuddy/health")):
            try:
                st, raw, _ = _http(url + hpath, timeout=5, expected=n.get("instanceId"))
                j = json.loads(raw.decode("utf-8", "replace"))
                info["health"][tab] = (j.get("state") == "ready") if tab == "workbuddy" else bool(j.get("ok"))
                if isinstance(j.get("installed"), bool):
                    info["installed"][tab] = j["installed"]
                elif tab == "workbuddy":
                    info["installed"][tab] = j.get("state") != "not_installed"
                if isinstance(j.get("clientRunning"), bool):
                    info["clientRunning"][tab] = j["clientRunning"]
                elif tab == "workbuddy":
                    info["clientRunning"][tab] = bool(j.get("running"))
                if isinstance(j.get("canLaunch"), bool):
                    info["canLaunch"][tab] = j["canLaunch"]
            except Exception:
                fail_cnt += 1
                info["health"][tab] = False
                info["probeFailed"][tab] = True
        if fail_cnt == 3:
            info["online"] = False
        for tab, spath in (("agy", "/api/sessions"), ("codex", "/api/codex/sessions"), ("workbuddy", "/api/workbuddy/sessions")):
            if not info["installed"].get(tab, True):
                continue
            mir = _mirror_serve(_node_cache_key(n), url, spath, expected=n.get("instanceId"))
            if mir and mir.get("ok"):
                info["sessions"][tab] = mir.get("sessions") or []
                continue
            try:
                st, raw, _ = _http(url + spath, timeout=6, expected=n.get("instanceId"))
                j = json.loads(raw.decode("utf-8", "replace"))
                if st == 200 and j.get("ok"):
                    _mirror_save(_node_cache_key(n), spath, j)
                    info["sessions"][tab] = j.get("sessions") or []
            except Exception:
                pass
        per_node[idx] = info

    ths = [threading.Thread(target=_collect_node, args=(i, n)) for i, n in enumerate(nodes)]
    [th.start() for th in ths]
    [th.join(7) for th in ths]

    running, blocked_goals, recent = [], [], []
    counts = {"running": 0, "agy": 0, "codex": 0, "workbuddy": 0}
    node_summaries = []
    for info in per_node:
        if not info:
            continue
        node_summaries.append({
            "id": info["id"], "name": info["name"], "remote": info["remote"],
            "online": info["online"],
            "quality": info["quality"], "health": info["health"], "installed": info["installed"],
            "clientRunning": info["clientRunning"], "canLaunch": info["canLaunch"],
            "probeFailed": info["probeFailed"],
            "counts": {t: len(info["sessions"][t]) for t in ("agy", "codex", "workbuddy")},
        })
        for tab in ("agy", "codex", "workbuddy"):
            rows = info["sessions"][tab]
            counts[tab] += len(rows)
            for r in rows:
                item = {
                    "node": info["id"], "node_name": info["name"], "tab": tab,
                    "id": r.get("id", ""), "title": r.get("title") or "(无标题)",
                    "project": r.get("project") or "", "lm": r.get("lm") or "",
                    "lastMsgTs": int(r.get("lastMsgTs") or 0), "live": r.get("live") or "",
                    "goal": r.get("goal") or "", "pinned": bool(r.get("pinned")),
                }
                if item["live"] in ("running", "inProgress"):
                    running.append(item)
                    counts["running"] += 1
                if item["goal"] in _BAD_GOAL:
                    blocked_goals.append(item)
                recent.append(item)
    recent.sort(key=lambda x: x["lastMsgTs"], reverse=True)
    return {
        "ok": True,
        "nodes": node_summaries,
        "running": running[:40],
        "blocked_goals": blocked_goals[:20],
        "recent": recent[:40],
        "counts": counts,
        "pendingInteractions": len(_ix_mgr().list_pending()),
    }


_REMOTE_MOUNTS_LOCK = threading.Lock()
_REMOTE_MOUNTS_CACHE = {"ts": 0.0, "by_id": {}, "refreshing": False}
_REMOTE_MOUNTS_TTL_S = 20.0


def _probe_remote_mounts_sync(remote_nodes):
    """Probe remote node mounts concurrently and refresh cached entries."""
    results = {}

    def _collect_one(n):
        nid, name, url = n["id"], n["name"], n.get("url", "")
        entry = {
            "id": nid,
            "name": name,
            "url": url,
            "remote": True,
            "online": True,
            "supported": True,
            "mounts": [],
        }
        try:
            url = _node_routes.resolve(n)["url"]
            st, raw, _ = _http(url + "/api/mounts", timeout=1.5, expected=n.get("instanceId"))
            if st == 404:
                entry["supported"] = False
            elif st == 200:
                j = json.loads(raw.decode("utf-8", "replace"))
                if j.get("ok"):
                    entry["mounts"] = j.get("mounts") or []
                else:
                    entry["supported"] = False
            else:
                entry["online"] = False
        except Exception:
            entry["online"] = False
        results[_node_cache_key(n)] = entry

    try:
        ths = [threading.Thread(target=_collect_one, args=(n,), daemon=True) for n in remote_nodes]
        for th in ths:
            th.start()
        for th in ths:
            th.join(1.8)
    finally:
        with _REMOTE_MOUNTS_LOCK:
            if results:
                _REMOTE_MOUNTS_CACHE["by_id"].update(results)
            _REMOTE_MOUNTS_CACHE["ts"] = time.monotonic()
            _REMOTE_MOUNTS_CACHE["refreshing"] = False


def build_all_mounts(force=False):
    """跨节点聚合已挂载网页清单；远端使用 non-blocking SWR 缓存，防止阻塞本地请求。"""
    nodes = load_nodes()
    local_mounts = []
    try:
        local_mounts = _mounts().list_mounts()
    except Exception:
        pass

    remote_nodes = [n for n in nodes if n.get("url")]
    if remote_nodes:
        now = time.monotonic()
        if force:
            with _REMOTE_MOUNTS_LOCK:
                _REMOTE_MOUNTS_CACHE["refreshing"] = True
            _probe_remote_mounts_sync(remote_nodes)
        else:
            should_bg = False
            with _REMOTE_MOUNTS_LOCK:
                if (now - _REMOTE_MOUNTS_CACHE["ts"]) >= _REMOTE_MOUNTS_TTL_S and not _REMOTE_MOUNTS_CACHE["refreshing"]:
                    _REMOTE_MOUNTS_CACHE["refreshing"] = True
                    should_bg = True
            if should_bg:
                threading.Thread(target=_probe_remote_mounts_sync, args=(remote_nodes,), daemon=True).start()

    out = []
    with _REMOTE_MOUNTS_LOCK:
        cached_by_id = {k: dict(v) for k, v in _REMOTE_MOUNTS_CACHE["by_id"].items()}
    for n in nodes:
        nid, name, url = n["id"], n["name"], n.get("url", "")
        if not url:
            out.append({
                "id": nid,
                "name": name,
                "url": "",
                "remote": False,
                "online": True,
                "supported": True,
                "mounts": local_mounts,
            })
        else:
            cached = cached_by_id.get(_node_cache_key(n))
            if cached:
                cached["name"] = name
                cached["url"] = url
                out.append(cached)
            else:
                out.append({
                    "id": nid,
                    "name": name,
                    "url": url,
                    "remote": True,
                    "online": False,
                    "supported": True,
                    "mounts": [],
                })
    return {"ok": True, "nodes": out}


def build_all_updates(trigger_check=False):
    """跨节点聚合版本与自动更新状态；支持并发触发远端检查更新。"""
    nodes = load_nodes()
    out = [
        {
            "id": n["id"],
            "name": n["name"],
            "url": n.get("url", ""),
            "remote": bool(n.get("url", "")),
            "online": False,
            "supported": True,
        }
        for n in nodes
    ]

    def _collect(idx, n):
        nid, name, url = n["id"], n["name"], n.get("url", "")
        entry = {"id": nid, "name": name, "url": url, "remote": bool(url), "online": True, "supported": True}
        if not url:
            try:
                st = _updater().check_now(force=True) if trigger_check else _updater().get_status()
                entry.update({k: v for k, v in st.items() if k != "ok"})
            except Exception as e:
                entry["supported"] = False
                entry["lastError"] = str(e)
            out[idx] = entry
            return
        try:
            ep = "/api/admin/update/check" if trigger_check else "/api/admin/update/status"
            method = "POST" if trigger_check else "GET"
            body = b"{}" if trigger_check else None
            url = _node_routes.resolve(n, method)["url"]
            st_code, raw, _ = _http(url + ep, method=method, body=body, timeout=18 if trigger_check else 1.8,
                                    expected=n.get("instanceId"))
            if st_code == 404:
                entry["supported"] = False
            elif st_code == 200:
                j = json.loads(raw.decode("utf-8", "replace"))
                if j.get("ok"):
                    entry.update({k: v for k, v in j.items() if k != "ok"})
                else:
                    entry["lastError"] = j.get("error", "")
            else:
                entry["online"] = False
        except Exception as e:
            entry["online"] = False
            entry["lastError"] = str(e)
        out[idx] = entry

    ths = [threading.Thread(target=_collect, args=(i, n), daemon=True) for i, n in enumerate(nodes)]
    [th.start() for th in ths]
    [th.join(20 if trigger_check else 2.2) for th in ths]
    return {"ok": True, "nodes": [x for x in out if x is not None]}


def push_update_to_remote_node(nid, force_restart=False):
    """由本机从 GitHub 拉取更新包并校验后，经 Tailscale 直接推送安装到目标节点。"""
    node = next((n for n in load_nodes() if n.get("id") == nid and n.get("url")), None)
    if not node:
        raise ValueError(f"未找到远端节点: {nid}")
    upd = _updater()
    st = upd.check_now(force=True)
    lat = st.get("latest")
    if not lat:
        raise RuntimeError(st.get("lastError") or "本机未能获取最新 GitHub Release")
    zip_path, sha, tag = upd.download_release_bundle(lat)
    with open(zip_path, "rb") as f:
        raw_zip = f.read()
    payload = json.dumps({
        "zipBase64": base64.b64encode(raw_zip).decode("ascii"),
        "sha256": sha,
        "tag": tag,
        "forceRestart": bool(force_restart),
    }).encode("utf-8")
    node = _node_routes.resolve(node, "POST")
    code, resp_raw, _ = _http(
        node["url"] + "/api/admin/update/install-bundle",
        expected=node.get("instanceId"),
        method="POST",
        body=payload,
        timeout=90,
        content_type="application/json",
    )
    j = json.loads(resp_raw.decode("utf-8", "replace")) if resp_raw else {}
    if code != 200 or not j.get("ok"):
        raise RuntimeError(j.get("error") or f"远端安装返回 HTTP {code}")
    return j


# ---------- 前端 ----------
UI_HTML_PATH = os.path.join(HERE, "index.html")
STATIC_DIR = os.path.join(HERE, "static")


def load_ui_page():
    with open(UI_HTML_PATH, "rb") as f:
        return f.read()


def _guess_static_mime(path):
    try:
        import workspace_fs as wfs
        return wfs.guess_rich_mime(path)
    except Exception:
        pass
    ext = os.path.splitext(path)[1].lower()
    return {
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".html": "text/html; charset=utf-8",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".log": "text/plain; charset=utf-8",
    }.get(ext) or "application/octet-stream"


_LOCAL_ROOTS_LOCK = threading.RLock()
_LOCAL_ROOTS_CACHE = {"ts": 0.0, "roots": []}


def _import_session_workspace(agent, cid):
    """Resolve a write target from this machine's session data, never the client's ws hint."""
    if not cid or agent not in ("agy", "codex", "workbuddy"):
        return ""
    sid = _draft_resolve_id(cid)
    draft = _draft_get(agent, sid)
    if draft:
        return draft.get("cwd", "")
    if agent == "agy":
        return _agy_session_cwd(sid, fallback_home=False)
    if agent == "codex":
        db = _sqlite_ro(CODEX_STATE)
        try:
            row = db.execute("select cwd from threads where id=?", (sid,)).fetchone()
            return _norm_path(row[0]) if row else ""
        finally:
            db.close()
    import wb_api
    info = wb_api.client().call("conversationGet", [sid], timeout=8).get("info") or {}
    return (info.get("space") or {}).get("cwd", "") if info.get("id") == sid else ""


def _trusted_workspace_roots():
    """收集并短时缓存服务端可信工作区与产物根目录白名单（10s TTL）。"""
    now = time.monotonic()
    with _LOCAL_ROOTS_LOCK:
        if _LOCAL_ROOTS_CACHE["roots"] and (now - _LOCAL_ROOTS_CACHE["ts"]) < 10.0:
            return list(_LOCAL_ROOTS_CACHE["roots"])

    roots = []
    seen = set()

    def _add(p):
        if not p:
            return
        try:
            rp = os.path.realpath(str(p).strip())
        except Exception:
            return
        if not rp or not os.path.isdir(rp):
            return
        k = os.path.normcase(rp)
        if k not in seen:
            seen.add(k)
            roots.append(rp)

    _add(HERE)
    _add(os.path.join(DATA_DIR, "uploads"))
    try:
        import attachments as att_mod
        _add(att_mod.UPLOADS_DIR)
    except Exception:
        pass
    _add(os.path.join(AGY, "brain"))
    _add(os.path.join(AGY_CLI_HOME, "brain"))
    _add(os.path.join(AGY, "builtin"))
    _add(os.path.join(AGY, "browser_recordings"))
    _add(os.path.join(HOME, ".agents"))
    _add(os.path.join(CODEX_HOME, "memories"))
    _add(os.path.join(CODEX_HOME, "tmp"))
    _add(os.path.join(CODEX_HOME, "artifacts"))
    _add(os.path.join(CODEX_HOME, "generated_images"))

    try:
        for p in collect_projects():
            _add((p or {}).get("workspace"))
    except Exception:
        pass
    for db_path in _agy_summary_dbs():
        try:
            c = _sqlite_ro(db_path)
            try:
                for (raw_ws,) in c.execute("select distinct workspace_uris from conversation_summaries"):
                    _add(_agy_decode_ws_uri(raw_ws))
            finally:
                c.close()
        except Exception:
            pass
    try:
        with _drafts_lock:
            d = _drafts_load_unlocked()
            for rec in d.values():
                if isinstance(rec, dict):
                    _add(rec.get("cwd"))
    except Exception:
        pass
    try:
        for p in codex_projects():
            _add((p or {}).get("workspace"))
    except Exception:
        pass
    if os.path.exists(CODEX_STATE):
        try:
            s = _sqlite_ro(CODEX_STATE)
            try:
                for (cwd,) in s.execute("select distinct cwd from threads where cwd is not null and cwd != ''"):
                    _add(cwd)
            finally:
                s.close()
        except Exception:
            pass
    try:
        import wb_api
        cached_wb = wb_api._status.get("value")
        if isinstance(cached_wb, dict) and cached_wb.get("state") == "ready":
            for p in ((wb_api.projects() or {}).get("items") or []):
                if isinstance(p, dict):
                    _add(p.get("workspace") or p.get("path"))
    except Exception:
        pass

    with _LOCAL_ROOTS_LOCK:
        _LOCAL_ROOTS_CACHE["ts"] = time.monotonic()
        _LOCAL_ROOTS_CACHE["roots"] = list(roots)
    return roots


def _codex_preview_snapshot(cid, path):
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", cid) or not path.lower().endswith((".png", ".jpg", ".jpeg", ".gif", ".webp")):
        return None
    try:
        from bridge.preview_history import key, lookup
        db = _sqlite_ro(CODEX_STATE, row_factory=sqlite3.Row)
        try:
            row = db.execute("select rollout_path from threads where id=?", (cid,)).fetchone()
        finally:
            db.close()
        if row:
            rp = _norm_path(row["rollout_path"])
            st = os.stat(rp)
            return lookup(rp, (st.st_mtime_ns, st.st_size), cid, key(path))
    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError, AttributeError):
        return None


def _collect_local_file_roots(cid="", ws_hint=""):
    """构造 /api/local-file 校验上下文：(validated_ws, allowed_roots, temp_roots, brain_roots)。"""
    import workspace_fs as wfs
    allowed = _trusted_workspace_roots()
    brain_roots = []
    clean_cid = str(cid or "").strip()
    if clean_cid and "/" not in clean_cid and "\\" not in clean_cid and ".." not in clean_cid:
        for base in (AGY, AGY_CLI_HOME):
            cand_b = os.path.join(base, "brain", clean_cid)
            if os.path.isdir(cand_b):
                brain_roots.append(os.path.realpath(cand_b))

    ws_resolved = ""
    if ws_hint:
        try:
            cand_ws = os.path.realpath(str(ws_hint).strip())
            if os.path.isdir(cand_ws) and any(wfs._is_within_root(cand_ws, r) for r in allowed):
                ws_resolved = cand_ws
        except Exception:
            ws_resolved = ""

    temp_roots = []
    seen_t = set()
    for t_cand in (tempfile.gettempdir(), os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp") if os.environ.get("LOCALAPPDATA") else ""):
        if t_cand and os.path.isdir(t_cand):
            rt = os.path.realpath(t_cand)
            k = os.path.normcase(rt)
            if k not in seen_t:
                seen_t.add(k)
                temp_roots.append(rt)

    return ws_resolved, allowed, temp_roots, brain_roots


def _parse_range_header(range_hdr, file_size):
    spec_raw = str(range_hdr or "").strip()
    if not spec_raw.lower().startswith("bytes="):
        return None
    spec = spec_raw[6:].strip()
    if "," in spec:
        spec = spec.split(",", 1)[0].strip()
    m = re.match(r"^(\d*)-(\d*)$", spec)
    if not m or (not m.group(1) and not m.group(2)) or file_size <= 0:
        return ("invalid", 0, 0)
    if not m.group(1):
        suffix = int(m.group(2))
        if suffix <= 0:
            return ("invalid", 0, 0)
        start = max(0, file_size - suffix)
        end = file_size - 1
    else:
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else (file_size - 1)
        if start >= file_size or end < start:
            return ("invalid", 0, 0)
        end = min(end, file_size - 1)
    return ("ok", start, end)


_UPLOAD_PROGRESS_LOCK = threading.Lock()
_UPLOAD_PROGRESS = {}  # uid -> {"received": int, "total": int, "stage": str, "ts": float}
_UPLOAD_UID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _upload_prog_prune_locked(now_mono):
    expired = [k for k, v in _UPLOAD_PROGRESS.items() if (now_mono - float(v.get("ts") or 0.0)) > 60.0]
    for k in expired:
        _UPLOAD_PROGRESS.pop(k, None)


def _upload_prog_set(uid, received, total, stage="receiving"):
    if not uid or not _UPLOAD_UID_RE.match(uid):
        return
    now_mono = time.monotonic()
    with _UPLOAD_PROGRESS_LOCK:
        if len(_UPLOAD_PROGRESS) > 32:
            _upload_prog_prune_locked(now_mono)
        _UPLOAD_PROGRESS[uid] = {
            "received": int(max(0, received)),
            "total": int(max(0, total)),
            "stage": str(stage or "receiving"),
            "ts": now_mono,
        }


def _upload_prog_get(uid):
    if not uid or not _UPLOAD_UID_RE.match(uid):
        return None
    now_mono = time.monotonic()
    with _UPLOAD_PROGRESS_LOCK:
        ent = _UPLOAD_PROGRESS.get(uid)
        if not ent:
            return None
        if (now_mono - float(ent.get("ts") or 0.0)) > 60.0:
            _UPLOAD_PROGRESS.pop(uid, None)
            return None
        return {
            "received": ent["received"],
            "total": ent["total"],
            "stage": ent["stage"],
        }


def _upload_prog_clear(uid):
    if not uid:
        return
    with _UPLOAD_PROGRESS_LOCK:
        _UPLOAD_PROGRESS.pop(uid, None)


class Handler(BaseHTTPRequestHandler):
    # 弱网：HTTP/1.1 keep-alive + TCP_NODELAY，复用连接省去重复握手并消除 Nagle 延迟
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = 60  # 空闲连接 60 秒后释放线程

    def log_message(self, *a):
        pass

    def parse_request(self):
        if not super().parse_request():
            return False
        if TARGET_HEADER in self.headers:
            target = self.headers.get_all(TARGET_HEADER)
            del self.headers[TARGET_HEADER]
            own = instance_id(_load_cfg().get("instanceId"))
            if not own or target != [own]:
                self.close_connection = True
                self._json({"ok": False, "error": "目标实例不匹配"}, 409)
                return False
        return True

    def _resolve_remote_node(self, node, method):
        return _node_routes.resolve(node, method)

    def _accepts_gzip(self):
        return "gzip" in (self.headers.get("Accept-Encoding") or "")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        gz = len(body) > 600 and self._accepts_gzip()
        if gz:
            import gzip
            body = gzip.compress(body, 5)
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            if gz:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _err_json(self, exc, *, agent="", node_name="", context="", code=None):
        payload = err_response(exc, agent=agent, node_name=node_name, context=context)
        st = code if code is not None else (exc.http_status if isinstance(exc, BridgeError) else 200)
        err_meta = payload.get("err") if isinstance(payload.get("err"), dict) else {}
        err_code = str(err_meta.get("code") or "")
        err_cat = str(err_meta.get("category") or "")
        cmd = str(getattr(self, "command", "") or "")
        req_path = urlparse(str(getattr(self, "path", "") or "")).path
        ip = self.client_address[0] if getattr(self, "client_address", None) else ""
        lvl = "ERROR" if (int(st) >= 500 or err_cat == "internal") else "WARN"
        diag_log(
            lvl,
            "api",
            "api.error",
            method=cmd,
            path=req_path,
            ip=ip,
            agent=agent,
            node=node_name,
            code=err_code,
            err_cat=err_cat,
            err=str(exc),
            dedupe_key=f"api_err:{cmd}:{req_path}:{err_code}" if cmd == "GET" else "",
            cooldown_s=(600.0 if err_code == "CLIENT_NOT_RUNNING" else 20.0) if cmd == "GET" else 0.0,
        )
        self._json(payload, code=st)

    def _queue_err_json(self, exc, *, agent="", sid="", path="/api/queue", action="", code_str="", already_gone=False):
        payload = err_response(exc, agent=agent)
        if code_str:
            payload["code"] = code_str
        if action:
            payload["action"] = action
        if already_gone:
            payload["alreadyGone"] = True
        if agent in ("agy", "codex", "workbuddy") and sid:
            payload.update(_queue_state_dict(agent, sid))
            payload["live"] = (
                "running"
                if _is_agent_busy(agent, sid)
                else ("interrupted" if _turn_interrupted_info(agent, sid) else "idle")
            )
        try:
            audit("api_post_error", path=path, agent=agent, id=sid, action=action, error=str(exc)[:240])
        except Exception:
            pass
        diag_log(
            "WARN",
            "queue",
            "queue.error",
            agent=agent,
            sid=sid,
            action=action,
            code=code_str,
            already_gone=bool(already_gone),
            err=str(exc),
        )
        self._json(payload, code=200)

    def _build_content_disposition(self, disp_type, filename):
        base = os.path.basename(str(filename or "file"))
        stem, ext = os.path.splitext(base)
        ascii_stem = re.sub(r'[^A-Za-z0-9._-]+', "_", stem).strip("_.-") or "file"
        ascii_ext = re.sub(r'[^A-Za-z0-9.]+', "", ext)
        ascii_fb = (ascii_stem + ascii_ext)[:120]
        utf8_name = quote(base, safe="")
        return f'{disp_type}; filename="{ascii_fb}"; filename*=UTF-8\'\'{utf8_name}'

    def _serve_bytes(self, raw, mime, cache_ctrl="no-cache", download_name="", head_only=False):
        import hashlib, gzip
        etag = '"' + hashlib.md5(raw).hexdigest() + '"'
        if not download_name and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_ctrl)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        is_text_mime = mime.startswith("text/") or any(k in mime for k in ("javascript", "json", "svg", "xml", "markdown"))
        body = raw
        gz = (not head_only) and is_text_mime and len(raw) > 600 and self._accepts_gzip()
        if gz:
            body = gzip.compress(raw, 6)
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_ctrl)
        if download_name:
            self.send_header("Content-Disposition", self._build_content_disposition("attachment", download_name))
        if gz:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

    def _serve_file(self, abs_path, mime="", cache_ctrl="no-cache", download_name="", head_only=False, extra_headers=None):
        if not abs_path or not os.path.isfile(abs_path):
            self._json({"ok": False, "error": "文件不存在"}, 404)
            return
        st = os.stat(abs_path)
        file_size = int(st.st_size)
        mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        etag = f'"{file_size:x}-{mtime_ns:x}"'
        mime = mime or _guess_static_mime(abs_path)
        range_hdr = (self.headers.get("Range") or "").strip()
        parsed_range = _parse_range_header(range_hdr, file_size) if range_hdr else None

        if parsed_range and parsed_range[0] == "invalid":
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{file_size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if not parsed_range and not download_name and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_ctrl)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        is_text_mime = mime.startswith("text/") or any(k in mime for k in ("javascript", "json", "svg", "xml", "markdown"))

        if parsed_range and parsed_range[0] == "ok":
            _, start, end = parsed_range
            length = end - start + 1
            self.send_response(206)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_ctrl)
            self.send_header("X-Content-Type-Options", "nosniff")
            if download_name:
                self.send_header("Content-Disposition", self._build_content_disposition("attachment", download_name))
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.send_header("Content-Length", str(length))
            self.end_headers()
            if head_only or length <= 0:
                return
            try:
                with open(abs_path, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(65536, rem))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        rem -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return

        if (not head_only) and is_text_mime and 600 < file_size <= 524288 and self._accepts_gzip():
            import gzip
            with open(abs_path, "rb") as f:
                body = gzip.compress(f.read(), 6)
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache_ctrl)
            self.send_header("X-Content-Type-Options", "nosniff")
            if download_name:
                self.send_header("Content-Disposition", self._build_content_disposition("attachment", download_name))
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            return

        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache_ctrl)
        self.send_header("X-Content-Type-Options", "nosniff")
        if download_name:
            self.send_header("Content-Disposition", self._build_content_disposition("attachment", download_name))
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self.send_header("Content-Length", str(file_size))
        self.end_headers()
        if head_only or file_size <= 0:
            return
        try:
            with open(abs_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _asset_version_tag(self):
        base_ver = re.sub(r"[^0-9A-Za-z._-]", "", _updater().current_version or "0.4.0") or "0.4.0"
        max_mt = 0
        cands = [UI_HTML_PATH, os.path.join(STATIC_DIR, "sw.js")]
        app_dir = os.path.join(STATIC_DIR, "app")
        try:
            for fn in os.listdir(app_dir):
                cands.append(os.path.join(app_dir, fn))
        except OSError:
            pass
        for fp in cands:
            try:
                mt = int(os.stat(fp).st_mtime)
                if mt > max_mt:
                    max_mt = mt
            except OSError:
                pass
        if not max_mt:
            return base_ver
        chars = "0123456789abcdefghijklmnopqrstuvwxyz"
        n = max_mt
        sfx = []
        while n or not sfx:
            sfx.append(chars[n % 36])
            n //= 36
        return f"{base_ver}-{''.join(reversed(sfx))}"

    def _serve_versioned_text(self, abs_path, mime, cache_ctrl="no-cache"):
        if not abs_path or not os.path.isfile(abs_path):
            self._json({"ok": False, "error": "文件不存在"}, 404)
            return
        with open(abs_path, "r", encoding="utf-8") as f:
            txt = f.read()
        ver = self._asset_version_tag()
        txt = re.sub(r"(/static/(?:app|brands)/[A-Za-z0-9_.-]+\.(?:css|js|svg|png)\?v=)[0-9A-Za-z._-]+", rf"\g<1>{ver}", txt)
        txt = re.sub(r"(agent-bridge-shell-v)[0-9A-Za-z._-]+", rf"\g<1>{ver}", txt)
        self._serve_bytes(txt.encode("utf-8"), mime, cache_ctrl=cache_ctrl)

    def _detect_stream_agent(self, sid, explicit=""):
        if explicit in ("agy", "codex"):
            return explicit
        if _codex_is_running(sid):
            return "codex"
        with _codex_stream_lock:
            if sid in _codex_live_state:
                return "codex"
        if _agy_is_running(sid):
            return "agy"
        with _agy_stream_lock:
            if sid in _agy_live_state:
                return "agy"
        if os.path.exists(_agy_transcript_path(sid)):
            return "agy"
        try:
            s, _ = codex_conn()
            try:
                if s.execute("select 1 from threads where id=?", (sid,)).fetchone():
                    return "codex"
            finally:
                s.close()
        except Exception:
            pass
        return "agy"

    def _watch_agy_desktop(self, sid, write_event, observer):
        def observe():
            path = _agy_transcript_path(sid)
            try:
                st = os.stat(path)
                sig = (path, st.st_ino, st.st_mtime_ns, st.st_size)
            except (OSError, TypeError):
                sig = None
            running = _agy_is_externally_running(sid)
            if sig and observer.value and observer.value[0] == sig:
                return sig, running, observer.value[2]
            bundle = read_transcript_bundle(sid, limit=12, full=False)
            return sig, running, {
                "type": "snapshot", "source": "desktop", "text": "",
                "steps": bundle["liveSteps"],
                "stepCount": int(bundle.get("liveStepCount") or len(bundle["liveSteps"])),
                "stepsFromTurnStart": False, "planSteps": bundle["livePlanSteps"],
                "pendingInteractions": bundle["pendingInteractions"],
                **_queue_state_dict("agy", sid),
            }

        last_snapshot = None
        last_ping = time.monotonic()
        while not _restart_state.get("restarting") and not _agy_is_running(sid):
            _, running, snapshot = observer.sample(observe, interval=0.7)
            if snapshot != last_snapshot:
                write_event(snapshot)
                last_snapshot = snapshot
                last_ping = time.monotonic()
            if not running:
                write_event({"type": "done", "source": "desktop"})
                return
            if time.monotonic() - last_ping >= 12.0:
                self.wfile.write(b": ping\n\n")
                self.wfile.flush()
                last_ping = time.monotonic()
            time.sleep(0.8)

    def _serve_codex_desktop_sse(self, sid, write_event):
        with _desktop_observers.watch(("codex", sid)) as observer:
            return self._watch_codex_desktop(sid, write_event, observer)

    def _watch_codex_desktop(self, sid, write_event, observer):
        def observe():
            running = _codex_desktop_run_state(sid)
            if running is not True:
                return running, None
            try:
                transcript = codex_transcript(sid, limit=12, full=False, observe=True)
            except (OSError, RuntimeError, sqlite3.Error):
                return running, None
            if not transcript or transcript.get("live") != "running" or transcript.get("liveSource") != "desktop":
                return running, None
            steps = transcript.get("liveSteps") or []
            return running, {
                "type": "snapshot", "source": "desktop", "live": "running", "text": "",
                "steps": steps, "stepCount": int(transcript.get("liveStepCount") or len(steps)),
                "stepsFromTurnStart": False, "planSteps": transcript.get("livePlanSteps") or [],
                "pendingInteractions": transcript.get("pendingInteractions") or [],
                "lastProgressTs": int(transcript.get("lastProgressTs") or 0),
                "msgCount": transcript.get("totalCount", len(transcript.get("allMessages") or ())),
                "lastMsgTs": int(transcript.get("lastMsgTs") or 0),
                **_queue_state_dict("codex", sid),
            }

        last_snapshot = None
        last_ping = time.monotonic()
        last_confirmed = last_ping
        attached = False
        while not _restart_state.get("restarting") and not _codex_is_running(sid):
            now = time.monotonic()
            running, snapshot = observer.sample(observe)
            if not attached and running is not True:
                # An idle desktop lets the caller resume a Bridge stream.
                # Indeterminate status must never replay a stale terminal event.
                return running is None
            if running is False:
                write_event({"type": "done", "source": "desktop", "live": "idle"})
                return True
            if running is True:
                attached = True
                last_confirmed = now
                if snapshot and snapshot != last_snapshot:
                    write_event(snapshot)
                    last_snapshot = snapshot
                    last_ping = now
            elif now - last_confirmed >= ACTIVE_EXEC_WINDOW_S:
                return True
            if now - last_ping >= 12.0:
                if running is True:
                    write_event({"type": "heartbeat", "source": "desktop", "live": "running", "ts": int(time.time() * 1000)})
                else:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                last_ping = now
            time.sleep(1.0)
        return True

    def _serve_sse_local(self, sid, agent="", last_event_id=None):
        agent = self._detect_stream_agent(sid, agent)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()

        q = queue.Queue(maxsize=240)
        buf_key = f"{agent}:{sid}"
        stream_lock = _codex_stream_lock if agent == "codex" else _agy_stream_lock
        stream_subs = _codex_stream_subs if agent == "codex" else _agy_stream_subs
        live_map = _codex_live_state if agent == "codex" else _agy_live_state
        is_running_fn = _codex_is_running if agent == "codex" else _agy_is_running

        with stream_lock:
            stream_subs.setdefault(sid, set()).add(q)
            snap = dict(live_map.get(sid) or {})
            can_resume, missed, latest_eid = _sse_buf().replay_since(buf_key, last_event_id)

        try:
            def _write_ev(ev):
                eid = ev.get("event_id")
                prefix = f"id: {eid}\n" if eid else ""
                line = (prefix + f"data: {json.dumps(ev, ensure_ascii=False)}\n\n").encode("utf-8")
                self.wfile.write(line)
                self.wfile.flush()

            if agent == "codex" and not is_running_fn(sid):
                # A desktop turn supersedes replay from the previous Bridge-owned turn.
                if self._serve_codex_desktop_sse(sid, _write_ev):
                    return

            external_agy = agent == "agy" and not is_running_fn(sid) and _agy_is_externally_running(sid)
            if external_agy:
                with _desktop_observers.watch(("agy", sid)) as observer:
                    self._watch_agy_desktop(sid, _write_ev, observer)
                return
            if can_resume:
                for mev in missed:
                    _write_ev(mev)
                    if mev.get("type") in ("done", "error"):
                        return
                if not missed and not is_running_fn(sid):
                    inter = _turn_interrupted_info(agent, sid)
                    if inter and (int(time.time() * 1000) - int(inter.get("interrupted_ms") or 0)) < 30000:
                        _write_ev({"type": "error", "interrupted": True, "error": inter.get("reason") or "执行已中断"})
                    else:
                        _write_ev({"type": "idle"})
                    return
            elif is_running_fn(sid) or snap or _ix_mgr().list_pending(session_id=sid, agent=agent) or _turn_q().list_items(agent, sid):
                snap_turn_ts = int((snap or {}).get("turnTs") or 0)
                snap_plan = list((snap or {}).get("planSteps") or [])
                if is_running_fn(sid) and not snap_plan:
                    wal_rec = _wal.read(agent, sid)
                    if wal_rec and wal_rec.get("planSteps") and (not snap_turn_ts or int(wal_rec.get("updated_ms") or 0) >= snap_turn_ts):
                        snap_plan = list(wal_rec["planSteps"])
                    elif agent == "agy":
                        try:
                            b = read_transcript_bundle(sid, limit=4, full=False)
                            snap_plan = list(b.get("livePlanSteps") or [])
                        except Exception:
                            snap_plan = []
                    elif agent == "codex" and snap_turn_ts > 0:
                        try:
                            saved_ps, _ = _lookup_turn_plan("codex", sid, min_ts=snap_turn_ts, max_ts=0, strict_min=True)
                            snap_plan = list(saved_ps or [])
                        except Exception:
                            snap_plan = []
                snap_steps_out = (snap or {}).get("steps", [])
                snap_step_cnt = max(int((snap or {}).get("step_count") or 0), len(snap_steps_out))
                if agent == "codex" and is_running_fn(sid) and not snap_steps_out:
                    snap_steps_out = _codex_get_live_steps(sid)
                    snap_step_cnt = max(snap_step_cnt, _codex_get_live_step_count(sid), len(snap_steps_out))
                _write_ev({
                    "type": "snapshot",
                    "event_id": latest_eid,
                    "source": "bridge",
                    "text": (snap or {}).get("text", ""),
                    "steps": snap_steps_out,
                    "stepCount": snap_step_cnt,
                    "stepsFromTurnStart": True,
                    "bgSummary": (snap or {}).get("bgSummary", ""),
                    "planSteps": snap_plan,
                    "planReview": (snap or {}).get("planReview"),
                    "attachments": list((snap or {}).get("attachments") or []),
                    "pendingInteractions": _ix_mgr().list_pending(session_id=sid, agent=agent),
                    **_queue_state_dict(agent, sid),
                })
            elif not is_running_fn(sid):
                _write_ev({"type": "idle"})
                return

            last_ping = time.monotonic()
            while True:
                if _restart_state.get("restarting"):
                    break
                try:
                    ev = q.get(timeout=2.0)
                    _write_ev(ev)
                    if ev.get("type") in ("done", "error"):
                        break
                except queue.Empty:
                    if _restart_state.get("restarting"):
                        break
                    if not is_running_fn(sid):
                        if agent == "codex":
                            if self._serve_codex_desktop_sse(sid, _write_ev):
                                return
                        saw_terminal = False
                        while True:
                            try:
                                ev2 = q.get_nowait()
                                _write_ev(ev2)
                                if ev2.get("type") in ("done", "error"):
                                    saw_terminal = True
                                    break
                            except queue.Empty:
                                break
                        if not saw_terminal:
                            inter = _turn_interrupted_info(agent, sid)
                            if inter and (int(time.time() * 1000) - int(inter.get("interrupted_ms") or 0)) < 30000:
                                _write_ev({"type": "error", "interrupted": True, "error": inter.get("reason") or "执行已中断"})
                            else:
                                _write_ev({"type": "done"})
                        break
                    now = time.monotonic()
                    if now - last_ping >= 12.0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = now
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with stream_lock:
                subs = stream_subs.get(sid)
                if subs:
                    subs.discard(q)
                    if not subs:
                        stream_subs.pop(sid, None)

    def _serve_events_sse(self, types_filter=None, last_seq=0):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        q, missed = _bus().subscribe(types=types_filter, last_seq=last_seq)
        try:
            def _send(ev):
                line = f"id: {ev.get('seq', 0)}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n".encode("utf-8")
                self.wfile.write(line)
                self.wfile.flush()

            for mev in missed:
                _send(mev)
            self.wfile.write(b": ready\n\n")
            self.wfile.flush()
            last_ping = time.monotonic()
            while True:
                if _restart_state.get("restarting"):
                    break
                try:
                    ev = q.get(timeout=2.0)
                    _send(ev)
                except queue.Empty:
                    if _restart_state.get("restarting"):
                        break
                    now = time.monotonic()
                    if now - last_ping >= 15.0:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = now
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            _bus().unsubscribe(q)

    def _proxy_sse_remote(self, url, expected=""):
        import urllib.request as ur
        global _NO_PROXY
        if _NO_PROXY is None:
            _NO_PROXY = ur.build_opener(ur.ProxyHandler({}))
        hdrs = {"Accept": "text/event-stream"}
        if expected:
            hdrs[TARGET_HEADER] = expected
        lei = self.headers.get("Last-Event-ID")
        if lei:
            hdrs["Last-Event-ID"] = lei
        req = ur.Request(url, headers=hdrs)
        try:
            opener = ur.build_opener(ur.ProxyHandler({}), NoRedirect) if expected else _NO_PROXY
            with opener.open(req, timeout=20) as resp:
                self.send_response(resp.status)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                while True:
                    chunk = resp.readline()
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    if chunk in (b"\n", b"\r\n"):
                        self.wfile.flush()
        except Exception as e:
            if not isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                base_u = str(url or "").split("?")[0]
                diag_log("WARN", "sse", "sse.remote_error", url=base_u, err=str(e), dedupe_key=f"sse_rem:{base_u}", cooldown_s=30.0)
            try:
                self._err_json(e, context="sse", code=502)
            except Exception:
                pass

    def _proxy_stream_remote(self, target_url, method="GET", expected=""):
        import urllib.request as ur
        import urllib.error as ue
        global _NO_PROXY
        if _NO_PROXY is None:
            _NO_PROXY = ur.build_opener(ur.ProxyHandler({}))
        hdrs = {TARGET_HEADER: expected} if expected else {}
        for hname in ("Range", "If-None-Match"):
            val = self.headers.get(hname)
            if val:
                hdrs[hname] = val
        req = ur.Request(target_url, headers=hdrs, method=method)

        def _relay_resp(resp):
            self.send_response(resp.status)
            for hname in (
                "Content-Type", "Content-Length", "Content-Range", "Accept-Ranges",
                "Content-Disposition", "ETag", "Cache-Control",
                "X-Content-Type-Options", "Content-Security-Policy",
            ):
                val = resp.headers.get(hname)
                if val is not None:
                    self.send_header(hname, val)
            self.end_headers()
            if method == "HEAD":
                return
            try:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass

        try:
            opener = ur.build_opener(ur.ProxyHandler({}), NoRedirect) if expected else _NO_PROXY
            with opener.open(req, timeout=30) as resp:
                _relay_resp(resp)
        except ue.HTTPError as he:
            try:
                _relay_resp(he)
            finally:
                try:
                    he.close()
                except Exception:
                    pass
        except Exception as e:
            if not isinstance(e, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
                base_u = str(target_url or "").split("?")[0]
                diag_log("WARN", "network", "node.stream_error", url=base_u, err=str(e), dedupe_key=f"nstream:{base_u}", cooldown_s=30.0)
            try:
                self._err_json(e, context="node", code=502)
            except Exception:
                pass

    def _node_route(self, method, body=None):
        """/api/n/<节点>/<rest> → 本机则改写路径继续处理；远端则转发。返回 True 表示已处理。"""
        u = urlparse(self.path)
        if u.path == "/api/nodes":
            self._json({"ok": True, "nodes": nodes_status_cached()})
            return True
        if not u.path.startswith("/api/n/"):
            return False
        parts = u.path[len("/api/n/"):].split("/", 1)
        nid, rest = parts[0], "/api/" + (parts[1] if len(parts) > 1 else "")
        if nid == "local":
            self.path = rest + ("?" + u.query if u.query else "")
            return False
        node = next((n for n in load_nodes() if n["id"] == nid), None)
        if not node:
            self._err_json(BridgeError("NODE_UNKNOWN", "network", "未知节点", f"未配置节点 {nid}", recoverable=False, http_status=404))
            return True
        try:
            node = self._resolve_remote_node(node, method)
        except (ValueError, ConnectionError) as exc:
            self._err_json(exc, node_name=node["name"], context="node", code=502)
            return True
        expected = node.get("instanceId")
        key = rest + ("?" + u.query if u.query else "")
        if method == "GET" and (rest.startswith("/api/stream/") or rest == "/api/events/stream"):
            self._proxy_sse_remote(node["url"] + key, expected=expected)
            return True
        # ---- 镜像（C1）：远端只读路由命中内存快照秒回，?fresh=1 走 singleflight 实时刷新 ----
        q = parse_qs(u.query, keep_blank_values=True)
        is_fresh = q.get("fresh", ["0"])[0] in ("1", "true")
        client_ver = q.get("ver", [""])[0]
        if is_fresh and u.query:
            clean_pairs = [(k, v) for k, vals in q.items() if k != "fresh" for v in vals]
            clean_q = urlencode(clean_pairs)
            forward_key = rest + ("?" + clean_q if clean_q else "")
        else:
            forward_key = key
        # 二进制文件与 HTTP Range 媒体流透明透传
        if method in ("GET", "HEAD") and (
            rest.startswith("/api/attachments/")
            or (rest.startswith("/api/artifacts/") and "/" in rest[len("/api/artifacts/"):].strip("/"))
            or (rest == "/api/local-file" and (q.get("mode", [""])[0] == "raw" or q.get("download", ["0"])[0] in ("1", "true") or method == "HEAD"))
            or rest == "/api/codex/generated-image"
        ):
            self._proxy_stream_remote(node["url"] + forward_key, method=method, expected=expected)
            return True
        canon_key = _mirror_canon_key(key)
        cache_eligible = (
            method == "GET"
            and rest in MIRROR_ROUTES
            and q.get("archived", ["0"])[0] not in ("1", "true")
            and not q.get("search", [""])[0]
            and not q.get("project", [""])[0]
        )
        if cache_eligible and not is_fresh:
            mirrored = _mirror_serve(_node_cache_key(node), node["url"], canon_key,
                                     client_ver=client_ver, expected=expected)
            if mirrored is not None:
                self._json(mirrored)
                return True
        if cache_eligible:
            fresh_data, fresh_err = _mirror_fetch_ex(_node_cache_key(node), node["url"], canon_key,
                                                     wait_timeout=26.0, expected=expected)
            if fresh_data is not None:
                srv_ver = str(fresh_data.get("ver") or "") if isinstance(fresh_data, dict) else ""
                if client_ver and srv_ver and client_ver == srv_ver:
                    self._json({"ok": True, "unchanged": True, "ver": srv_ver})
                else:
                    self._json(fresh_data)
                return True
            err_obj = fresh_err or TimeoutError("远端节点响应超时")
            diag_log(
                "WARN",
                "network",
                "node.forward_error",
                node=node["id"],
                name=node["name"],
                method=method,
                path=rest,
                err=str(err_obj),
                dedupe_key=f"nfwd:{node['id']}:{rest}",
                cooldown_s=30.0,
            )
            self._err_json(err_obj, node_name=node["name"], context="node")
            return True
        try:
            if method == "POST" and rest in ("/api/attachments", "/api/upload-chunk"):
                to = (5.0, 60.0)
            elif method in ("POST", "PATCH"):
                to = (5.0, 45.0)
            elif method == "GET" and rest.endswith("/health"):
                to = (3.5, 6.0)
            elif method == "GET" and (rest.endswith(("/sessions", "/models", "/model/current", "/quota", "/projects")) or "/transcript/" in rest):
                to = (4.5, 25.0)
            else:
                to = (4.5, 20.0)
            req_ct = self.headers.get("Content-Type") or "application/json"
            st, data, ct = _http(node["url"] + forward_key, method, body, timeout=to, content_type=req_ct,
                                 expected=expected)
            if method == "POST" and st == 200 and any(rest.endswith(suf) for suf in ("/pin", "/archive", "/create", "/recover", "/client/launch")):
                try:
                    _mirror_invalidate(_node_cache_key(node))
                except Exception:
                    pass
        except Exception as e:
            diag_log(
                "ERROR" if method in ("POST", "PATCH") else "WARN",
                "network",
                "node.forward_error",
                node=node["id"],
                name=node["name"],
                method=method,
                path=rest,
                err=str(e),
                dedupe_key=f"nfwd:{node['id']}:{rest}" if method == "GET" else "",
                cooldown_s=30.0 if method == "GET" else 0.0,
            )
            self._err_json(e, node_name=node["name"], context="node")
            return True
        self.send_response(st)
        self.send_header("Content-Type", ct)
        self.send_header("Cache-Control", "no-store")
        is_text_ct = any(k in (ct or "").lower() for k in ("text/", "json", "javascript", "svg"))
        if is_text_ct and len(data) > 600 and self._accepts_gzip():
            import gzip
            data = gzip.compress(data, 5)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        return True

    def _handle_local_file_api(self, q, head_only=False):
        raw_path = (q.get("path", [""])[0] or "").strip()
        ws_hint = (q.get("ws", [""])[0] or "").strip()
        cid = _draft_resolve_id((q.get("cid", [""])[0] or "").strip())
        base_path = (q.get("base", [""])[0] or "").strip()
        mode = (q.get("mode", ["info"])[0] or "info").strip().lower()
        dl_flag = q.get("download", ["0"])[0] in ("1", "true")
        if not raw_path:
            if head_only:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._json({"ok": False, "code": "EMPTY_PATH", "error": "缺少文件路径"}, 400)
            return
        try:
            import workspace_fs as wfs
            ws_resolved, allowed, temp_roots, brain_roots = _collect_local_file_roots(cid=cid, ws_hint=ws_hint)
            if mode == "raw" or dl_flag or head_only:
                meta = wfs.resolve_local_file(
                    raw_path,
                    ws=ws_resolved,
                    base_path=base_path,
                    allowed_roots=allowed,
                    temp_roots=temp_roots,
                    brain_roots=brain_roots,
                )
                extra_hdrs = {}
                mime_base = (meta["mime"] or "").split(";")[0].strip().lower()
                if not dl_flag and mime_base in ("text/html", "image/svg+xml"):
                    extra_hdrs["Content-Security-Policy"] = (
                        "sandbox; default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; media-src 'self'"
                    )
                dl_name = meta["name"] if dl_flag else ""
                self._serve_file(
                    meta["abs_path"],
                    meta["mime"],
                    "no-cache",
                    download_name=dl_name,
                    head_only=head_only,
                    extra_headers=extra_hdrs,
                )
            else:
                res = wfs.inspect_local_file(
                    raw_path,
                    ws=ws_resolved,
                    base_path=base_path,
                    allowed_roots=allowed,
                    temp_roots=temp_roots,
                    brain_roots=brain_roots,
                )
                self._json(res)
        except (PermissionError, FileNotFoundError) as e:
            missing = isinstance(e, FileNotFoundError)
            code_str = "FILE_NOT_FOUND" if missing else str(e) or "SANDBOX_DENIED"
            if code_str in ("SANDBOX_DENIED", "FILE_NOT_FOUND") and q.get("agent", [""])[0] == "codex":
                image = _codex_preview_snapshot(cid, raw_path)
                if image:
                    data, mime = image
                    name = os.path.basename(raw_path)
                    if mode == "raw" or dl_flag or head_only:
                        return self._serve_bytes(data, mime, "private, no-cache", name if dl_flag else "", head_only)
                    return self._json(dict(ok=True, kind="image", name=name, absPath=raw_path,
                                           mime=mime, size=len(data), binary=True, snapshot=True))
            if missing:
                if head_only:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json({"ok": False, "code": "FILE_NOT_FOUND", "error": "文件不存在或已被移动"}, 404)
                return
            if head_only:
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                msg = "涉及敏感凭据或配置文件，已禁止访问" if code_str == "SENSITIVE_DENIED" else "该路径不在允许预览的安全目录范围内"
                self._json({"ok": False, "code": code_str, "error": msg}, 403)
        except Exception as e:
            if head_only:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._err_json(e, code=500)

    def _handle_codex_generated_image_api(self, q, head_only=False):
        tid = _draft_resolve_id((q.get("tid", [""])[0] or "").strip())
        item_id = (q.get("id", [""])[0] or "").strip()
        dl_flag = q.get("download", ["0"])[0] in ("1", "true")
        if not tid or not item_id:
            if head_only:
                self.send_response(400)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._json({"ok": False, "error": "缺少 tid 或 id"}, 400)
            return
        try:
            _, h = codex_conn()
            try:
                row = h.execute(
                    "select json_extract(item_json,'$.result') as res_b64, json_extract(item_json,'$.savedPath') as sp "
                    "from thread_items where thread_id=? and item_id=? and item_type='imageGeneration' limit 1",
                    (tid, item_id),
                ).fetchone()
            finally:
                h.close()
            if not row:
                if head_only:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json({"ok": False, "error": "生成图片不存在"}, 404)
                return
            sp = _norm_path(row["sp"] or "")
            if sp and os.path.isfile(sp):
                import workspace_fs as wfs
                dl_name = os.path.basename(sp) if dl_flag else ""
                self._serve_file(sp, wfs.guess_rich_mime(sp), "public, max-age=3600", download_name=dl_name, head_only=head_only)
                return
            b64_val = str(row["res_b64"] or "").strip()
            if b64_val.startswith("data:") and "," in b64_val:
                b64_val = b64_val.split(",", 1)[1]
            if not b64_val:
                if head_only:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                else:
                    self._json({"ok": False, "error": "图片内容为空"}, 404)
                return
            raw_bytes = base64.b64decode(b64_val)
            if raw_bytes.startswith(b"\xff\xd8\xff"):
                mime, ext = "image/jpeg", ".jpg"
            elif raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
                mime, ext = "image/webp", ".webp"
            else:
                mime, ext = "image/png", ".png"
            dl_name = f"{re.sub(r'[^A-Za-z0-9._-]+', '_', item_id)}{ext}" if dl_flag else ""
            self._serve_bytes(raw_bytes, mime, "public, max-age=3600", download_name=dl_name, head_only=head_only)
        except Exception as e:
            if head_only:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self._err_json(e, code=500)

    def _maybe_handle_web_proxy(self, method):
        return dispatch_web_proxy(self, method, _mounts(), load_nodes)

    def do_GET(self):
        if self._maybe_handle_web_proxy("GET"):
            return
        if self._node_route("GET"):
            return
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        if path in ("/", "/index.html"):
            self._serve_versioned_text(UI_HTML_PATH, "text/html; charset=utf-8", "no-cache")
            return
        if path == "/manifest.json":
            self._serve_file(os.path.join(STATIC_DIR, "manifest.json"), "application/manifest+json; charset=utf-8", "public, max-age=3600")
            return
        if path == "/sw.js":
            self._serve_versioned_text(os.path.join(STATIC_DIR, "sw.js"), "application/javascript; charset=utf-8", "no-cache")
            return
        if path == "/icon.svg":
            self._serve_file(os.path.join(STATIC_DIR, "icon.svg"), "image/svg+xml", "public, max-age=86400")
            return
        if path.startswith("/static/"):
            rel = unquote(path[len("/static/"):]).lstrip("/")
            segs = [s for s in rel.replace("\\", "/").split("/") if s]
            static_root = os.path.realpath(STATIC_DIR)
            abs_target = os.path.realpath(os.path.join(static_root, *segs)) if segs else ""
            if not segs or ".." in segs or not abs_target.startswith(static_root + os.sep):
                self._json({"ok": False, "error": "invalid path"}, 404)
                return
            if rel == "sw.js":
                self._serve_versioned_text(abs_target, "application/javascript; charset=utf-8", "no-cache")
                return
            if rel == "ui-kit.html":
                self._serve_versioned_text(abs_target, "text/html; charset=utf-8", "no-cache")
                return
            v_param = (q.get("v") or [""])[0]
            is_ver_hit = bool(v_param and (rel.startswith("app/") or rel.startswith("brands/")) and v_param == self._asset_version_tag())
            is_immut = rel == "marked.min.js" or rel.startswith("fonts/") or is_ver_hit
            cc = "public, max-age=31536000, immutable" if is_immut else "no-cache"
            self._serve_file(abs_target, _guess_static_mime(abs_target), cc)
            return
        # ---- Standard Event Bus & Webhooks ----
        if path == "/api/events":
            try:
                after_seq = int(q.get("after_seq", q.get("after", ["0"]))[0] or 0)
                limit = int(q.get("limit", ["50"])[0] or 50)
                types_raw = q.get("types", [""])[0]
                types = [t.strip() for t in types_raw.split(",") if t.strip()] if types_raw else None
                self._json(_bus().list_events(after_seq=after_seq, limit=limit, types=types))
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/events/stream":
            types_raw = q.get("types", [""])[0]
            types = [t.strip() for t in types_raw.split(",") if t.strip()] if types_raw else None
            lei_raw = self.headers.get("Last-Event-ID") or q.get("last_event_id", ["0"])[0]
            try:
                last_seq = int(lei_raw or 0)
            except Exception:
                last_seq = 0
            self._serve_events_sse(types_filter=types, last_seq=last_seq)
            return
        if path == "/api/webhooks":
            try:
                self._json(_bus().list_webhooks())
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/interactions":
            try:
                sid = unquote(q.get("session_id", [""])[0])
                ag = q.get("agent", [""])[0]
                inbox = q.get("inbox") == ["1"]
                result = {"ok": True, "interactions": _ix_mgr().list_pending(
                    session_id=sid, agent=ag, include_review=inbox and q.get("details") == ["1"])}
                if inbox:
                    policy_sid = q.get("codex_session", [""])[0]
                    if policy_sid:
                        result["reviewMode"] = _codex_review_mode(policy_sid)
                    events = _bus().list_events(limit=50, types=[
                        "session.turn.completed", "session.turn.failed", "session.turn.interrupted",
                        "session.interaction.question", "session.interaction.plan_ready",
                        "session.interaction.permission",
                    ])
                    result["notifications"] = [
                        {"id": e["id"], "type": e["type"], "ts": e["ts_ms"],
                         **{k: (e.get("data") or {}).get(k) for k in ("sessionId", "agent", "turnId", "interactionId", "durationMs", "expiresMs")}}
                        for e in events["events"] if (e.get("data") or {}).get("sessionId")
                    ]
                self._json(result)
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/overview":
            try:
                self._json(build_overview())
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/mounts":
            try:
                self._json({"ok": True, "mounts": _mounts().list_mounts()})
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/mounts/all":
            try:
                fresh = q.get("fresh", ["0"])[0] in ("1", "true")
                self._json(build_all_mounts(force=fresh))
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/node/identity":
            own = instance_id(_load_cfg().get("instanceId"))
            self._json({"ok": bool(own), "bridge": "agent-bridge", "instanceId": own}, 200 if own else 404)
            return
        if path == "/api/health":
            try:
                self._json(agy_health())
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if path == "/api/workbench":
            from bridge.remote_workbench import describe
            facts = describe(self.client_address[0], load_nodes(), self.server.server_port)
            facts["tailscaleStatus"] = _get_net_monitor().snapshot()["tailscale"]["status"]
            self._json(facts)
            return
        if path == "/api/admin/status":
            self._json(_bridge_admin_status())
            return
        if path == "/api/admin/logs":
            try:
                dl = _diag()
                only_files = q.get("files", ["0"])[0] in ("1", "true")
                if only_files:
                    self._json({
                        "ok": True,
                        "dir": dl.log_dir,
                        "retentionDays": dl.retention_days,
                        "files": dl.list_files(),
                    })
                else:
                    days_v = q.get("days", ["1"])[0]
                    lvl_v = q.get("level", [""])[0]
                    cat_v = q.get("cat", [""])[0]
                    q_v = q.get("q", [""])[0]
                    lim_v = q.get("limit", ["200"])[0]
                    res = dl.query(days=days_v, level=lvl_v, cat=cat_v, q=q_v, limit=lim_v)
                    self._json({"ok": True, **res})
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/admin/update/status":
            try:
                self._json(_updater().get_status())
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/admin/update/all":
            try:
                self._json(build_all_updates(trigger_check=False))
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/send-status":
            try:
                agent, sid, mid = [q.get(k, [""])[0] for k in ("agent", "id", "mid")]
                receipt = _send_status(agent, sid, mid)
                self._json({"ok": True, "agent": agent, "id": sid, "mid": mid, **receipt})
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/queue":
            try:
                ag = (q.get("agent", ["agy"])[0] or "agy").strip().lower()
                sid = _draft_resolve_id(unquote(q.get("id", [""])[0]))
                self._json({"ok": True, **_queue_state_dict(ag, sid)})
            except Exception as e:
                self._err_json(e)
            return
        if path == "/api/sessions":
            try:
                archived = q.get("archived", ["0"])[0] in ("1", "true")
                payload = {"ok": True, "sessions": collect(visible_only=not archived, archived_only=archived), "projects": collect_projects()}
                ver = compute_ver(payload)
                if q.get("ver", [""])[0] == ver:
                    self._json({"ok": True, "unchanged": True, "ver": ver})
                else:
                    payload["ver"] = ver
                    self._json(payload)
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if path == "/api/models":
            try:
                self._json(agy_models())
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if path == "/api/agy/quota":
            try:
                fresh = q.get("fresh", ["0"])[0] in ("1", "true")
                self._json(agy_quota(force=fresh))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if path.startswith("/api/stream/"):
            cid = _draft_resolve_id(unquote(path[len("/api/stream/"):]))
            agent = q.get("agent", [""])[0]
            lei_raw = self.headers.get("Last-Event-ID") or q.get("last_event_id", ["0"])[0]
            try:
                lei = int(lei_raw or 0)
            except Exception:
                lei = 0
            self._serve_sse_local(cid, agent=agent, last_event_id=lei)
            return
        if path == "/api/local-file":
            self._handle_local_file_api(q, head_only=False)
            return
        if path == "/api/upload-status":
            import attachments as att
            try:
                self._json(att.resume_upload(att.upload_uid(q)))
            except att.UploadError as exc:
                self._json(exc.reply, exc.status)
            except OSError:
                self._json({"ok": False, "error": "暂时无法读取上传记录"}, 503)
            return
        if path == "/api/attachments/progress":
            uid = (q.get("uid", [""])[0] or "").strip()
            rec = _upload_prog_get(uid) if uid else None
            if rec:
                self._json({"ok": True, "found": True, **rec})
            else:
                self._json({"ok": True, "found": False})
            return
        if path.startswith("/api/attachments/"):
            aid = unquote(path[len("/api/attachments/"):]).split("?")[0]
            try:
                import attachments as att_mod
                meta, abs_path = att_mod.get_attachment(aid)
                if not meta or not abs_path:
                    self._json({"ok": False, "error": "附件不存在"}, 404)
                    return
                dl = meta["name"] if q.get("download", ["0"])[0] in ("1", "true") else ""
                self._serve_file(abs_path, meta.get("mime", ""), "public, max-age=3600", download_name=dl)
            except Exception as e:
                self._err_json(e, code=500)
            return
        if path.startswith("/api/fs/"):
            try:
                import workspace_fs as wfs
                ws = q.get("ws", [""])[0]
                if path == "/api/fs/git-status":
                    self._json(wfs.git_status(ws))
                elif path == "/api/fs/git-diff":
                    self._json(wfs.git_diff(ws, q.get("file", [""])[0]))
                elif path == "/api/fs/files":
                    self._json(wfs.list_files(ws, q.get("q", [""])[0], int(q.get("limit", ["60"])[0])))
                elif path == "/api/fs/read":
                    self._json(wfs.read_file_preview(ws, q.get("file", [""])[0]))
                else:
                    self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                self._err_json(e)
            return
        if path.startswith("/api/artifacts/"):
            rest = path[len("/api/artifacts/"):]
            parts = rest.split("/", 1)
            cid = unquote(parts[0])
            try:
                import workspace_fs as wfs
                if len(parts) == 1 or not parts[1]:
                    self._json(wfs.list_artifacts(cid, (AGY, AGY_CLI_HOME)))
                else:
                    rel = unquote(parts[1])
                    abs_path, mime = wfs.resolve_artifact(cid, rel, (AGY, AGY_CLI_HOME))
                    if not abs_path:
                        self._json({"ok": False, "error": "产物不存在"}, 404)
                        return
                    dl = os.path.basename(abs_path) if q.get("download", ["0"])[0] in ("1", "true") else ""
                    self._serve_file(abs_path, mime, "no-cache", download_name=dl)
            except Exception as e:
                self._err_json(e)
            return
        if path.startswith("/api/transcript/"):
            cid = _draft_resolve_id(unquote(path[len("/api/transcript/"):]))
            try:
                limit = min(int(q.get("limit", ["100"])[0]), 100)
                if "before_idx" in q or "around_idx" in q:
                    self._json(_history_page("agy", cid, q, limit))
                    return
                if "idx" in q:
                    msgs, _ = read_transcript_with_live(cid, 10 ** 6, full=True)
                    self._json({"ok": True, "messages": apply_brief(msgs, q)})
                    return
                draft = _draft_get("agy", cid)
                if draft:
                    cwd = draft.get("cwd") or ""
                    pname = os.path.basename(cwd.rstrip("\\/")) if cwd else ""
                    for p in collect_projects():
                        pw = p.get("workspace") or ""
                        if pw and cwd and os.path.normcase(os.path.normpath(pw)) == os.path.normcase(os.path.normpath(cwd)):
                            pname = p.get("name") or pname
                            break
                    self._json({
                        "ok": True,
                        "title": draft.get("title") or "新会话",
                        "ws": cwd.replace("\\", "/"),
                        "project": pname,
                        "model": draft.get("model") or _agy_default_model_id(),
                        "effort": draft.get("effort") or "",
                        "mode": draft.get("mode") or "default",
                        "live": "idle",
                        "liveSteps": [],
                        "livePlanSteps": [],
                        "pendingInteractions": [],
                        "subagents": [],
                        "goal": None,
                        "draft": True,
                        "totalCount": 0,
                        "hasBefore": False, "hasAfter": False,
                        "delta": False,
                        "messages": [],
                    })
                    return
                info = _agy_single_session_meta(cid)
                pr = _agy_prefs_get(cid)
                bundle = read_transcript_bundle(cid, limit, full=False)
                page = transcript_page(bundle["allMessages"], q, limit)
                live_steps = list(bundle["liveSteps"])
                live_step_count = int(bundle.get("liveStepCount") or len(live_steps))
                committed_n = int(bundle.get("turnCommittedStepCount") or 0)
                is_run = _agy_is_running(cid)
                ext_run = (not is_run) and (info.get("live") == "running" or _agy_is_externally_running(cid))
                live = "running" if (is_run or ext_run) else info.get("live", "")
                live_source = "bridge" if is_run else ("desktop" if ext_run else "")
                if is_run:
                    with _agy_stream_lock:
                        live_st = dict(_agy_live_state.get(cid) or {})
                        mem_steps = list(live_st.get("steps") or ())
                        mem_total = max(int(live_st.get("step_count") or 0), len(mem_steps))
                        if mem_total > committed_n:
                            uncommitted_cnt = mem_total - committed_n
                            if uncommitted_cnt >= live_step_count:
                                if len(mem_steps) >= mem_total:
                                    live_steps = mem_steps[committed_n:]
                                else:
                                    live_steps = mem_steps[-min(len(mem_steps), uncommitted_cnt):]
                                live_step_count = uncommitted_cnt
                        elif not mem_steps and live_steps:
                            cur_st = _agy_live_state.get(cid)
                            if isinstance(cur_st, dict):
                                cur_st["steps"] = list(live_steps)
                                cur_st["step_count"] = committed_n + live_step_count
                inter_info = _turn_interrupted_info("agy", cid, info.get("lastProgressTs", 0)) if live != "running" else None
                self._json({
                    "ok": True,
                    "title": info.get("title") or pr.get("title") or (f"(新会话 {cid[:8]})" if is_run else ""),
                    "ws": info.get("ws") or (pr.get("cwd") or "").replace("\\", "/"),
                    "project": info.get("project", ""),
                    "mode": pr.get("mode") or "default",
                    "live": live,
                    "liveSource": live_source,
                    "lastMsgTs": info.get("lastMsgTs", 0),
                    "lastProgressTs": info.get("lastProgressTs", 0),
                    "progressSig": info.get("progressSig", ""),
                    "interruptedReason": (inter_info or {}).get("reason") or info.get("interruptedReason", ""),
                    "interruptedInfo": inter_info,
                    "liveSteps": live_steps,
                    "liveStepCount": live_step_count,
                    "turnCommittedStepCount": committed_n,
                    "livePlanSteps": bundle["livePlanSteps"],
                    "lastTurnPlanSteps": bundle.get("lastTurnPlanSteps") or [],
                    "lastTurnPlanExplanation": bundle.get("lastTurnPlanExplanation") or "",
                    "pendingInteractions": bundle["pendingInteractions"],
                    **_queue_state_dict("agy", cid, external_running=ext_run),
                    "subagents": info.get("subagents", []),
                    "goal": agy_goal(cid),
                    **page,
                    "messages": apply_brief(page["messages"], q),
                })
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        # ---- WorkBuddy API ----
        if path == "/api/workbuddy/health":
            try:
                import wb_api
                self._json(wb_api.status())
            except Exception as e:
                import wb_bridge
                inst = bool(wb_bridge.install_path())
                self._json({"state": "unavailable", "installed": inst, "running": False,
                            "clientRunning": False, "canLaunch": inst,
                            "authenticated": False, "version": "", "capabilities": [], "detail": str(e)})
            return
        if path == "/api/workbuddy/projects":
            try:
                import wb_api
                self._json(wb_api.projects())
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        if path == "/api/workbuddy/sessions":
            try:
                import wb_api
                d = wb_api.sessions(q.get("project", [""])[0], q.get("search", [""])[0],
                                    q.get("archived", ["0"])[0] in ("1", "true"))
                if d.get("ok"):
                    try:
                        d["projects"] = wb_api.projects().get("items", [])
                    except Exception:
                        d["projects"] = []
                    ver = compute_ver({"sessions": d.get("sessions") or [], "projects": d.get("projects") or []})
                    if q.get("ver", [""])[0] == ver:
                        self._json({"ok": True, "unchanged": True, "ver": ver})
                        return
                    d["ver"] = ver
                self._json(d)
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        if path == "/api/workbuddy/models":
            try:
                import wb_api
                self._json(wb_api.models())
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        if path == "/api/workbuddy/model/current":
            try:
                import wb_api
                tid = unquote(q.get("id", [""])[0])
                if not tid:
                    self._err_json(ValueError("缺少 id"), agent="workbuddy")
                else:
                    self._json(wb_api.model_current(tid))
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        if path.startswith("/api/workbuddy/transcript/"):
            tid = unquote(path[len("/api/workbuddy/transcript/"):])
            try:
                import wb_api
                limit = min(int(q.get("limit", ["100"])[0]), 100)
                if "before_idx" in q or "around_idx" in q:
                    self._json(_history_page("workbuddy", tid, q, limit))
                    return
                is_idx = "idx" in q
                d = wb_api.transcript(tid, None, full=is_idx)
                if d.get("ok"):
                    msgs = d.get("messages") or []
                    d.update(transcript_page(msgs, q, limit))
                    if is_idx or "brief" in q:
                        d["messages"] = apply_brief(msgs if is_idx else d["messages"], q)
                    wb_inter = _turn_interrupted_info("workbuddy", tid) if d.get("live") not in ("inProgress", "running", "streaming", "pending") else None
                    d["interruptedInfo"] = wb_inter
                    d["interruptedReason"] = (wb_inter or {}).get("reason", "")
                    d.update(_queue_state_dict("workbuddy", tid, wb_state=d.pop("_execution", None)))
                self._json(d)
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        # ---- Codex API ----
        if path == "/api/codex/health":
            try:
                has_exe = bool(resolve_codex_exe())
                has_db = os.path.exists(CODEX_STATE)
                target = resolve_client_launch_target("codex")
                installed = has_exe or has_db or bool(target) or _dot_available()
                ok = (has_exe and has_db) or _dot_available()
                self._json({
                    "ok": ok,
                    "installed": installed,
                    "clientRunning": is_agent_client_running("codex"),
                    "canLaunch": bool(target),
                    "error": "" if ok else ("未安装 Codex" if not installed else "未发现 Codex CLI 或数据文件"),
                })
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if path == "/api/codex/dot-main":
            try:
                self._json({"ok": True, "id": phd_dot.key(phd_dot.identity())})
            except (OSError, ValueError, http.client.HTTPException):
                self._json({"ok": False, "error": "PHD 主会话不可用"})
            return
        if path == "/api/codex/sessions":
            try:
                archived = q.get("archived", ["0"])[0] in ("1", "true")
                payload = {"ok": True, "sessions": codex_collect(visible_only=not archived, archived_only=archived), "projects": codex_projects()}
                ver = compute_ver(payload)
                if q.get("ver", [""])[0] == ver:
                    self._json({"ok": True, "unchanged": True, "ver": ver})
                else:
                    payload["ver"] = ver
                    self._json(payload)
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if path == "/api/codex/quota":
            try:
                fresh = q.get("fresh", ["0"])[0] in ("1", "true")
                self._json(codex_quota_bundle(force=fresh))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if path == "/api/codex/models":
            try:
                self._json(codex_models())
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if path == "/api/codex/model/current":
            try:
                tid = unquote(q.get("id", [""])[0])
                self._json(codex_model_current(tid))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if path == "/api/model/current":
            try:
                cid = unquote(q.get("id", [""])[0])
                if not cid:
                    self._err_json(ValueError("缺少 id"), agent="agy")
                else:
                    self._json(agy_model_current(cid))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if path == "/api/codex/generated-image":
            self._handle_codex_generated_image_api(q, head_only=False)
            return
        if path.startswith("/api/codex/transcript/"):
            cid = unquote(path[len("/api/codex/transcript/"):])
            try:
                limit = min(int(q.get("limit", ["100"])[0]), 100)
                if cid.startswith(phd_dot.PREFIX):
                    self._json(_phd.snapshot(cid, q, max(1, limit))[2])
                    return
                if "before_idx" in q or "around_idx" in q:
                    self._json(_history_page("codex", cid, q, limit))
                    return
                is_idx = "idx" in q
                d = codex_transcript(cid, limit, full=is_idx)
                all_msgs = d.pop("allMessages", d.get("messages") or [])
                if is_idx:
                    self._json({"ok": True, "messages": apply_brief(all_msgs, q)})
                    return
                d.update(transcript_page(all_msgs, q, limit))
                d["messages"] = apply_brief(d["messages"], q)
                if not cid.startswith(DOT_PREFIX):
                    d["interruptedInfo"] = _turn_interrupted_info("codex", cid) if d.get("live") != "running" else None
                    d.update(_queue_state_dict("codex", cid, external_running=d.get("live") == "running"))
                d["ok"] = True
                self._json(d)
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def _read_json_body(self):
        n = int(self.headers.get("Content-Length", 0))
        if n > 35 * 1024 * 1024:
            self._json({"ok": False, "error": "请求体超过 35 MB 上限"}, 413)
            return None, None
        raw = self.rfile.read(n) if n else b""
        return raw, raw

    def do_PUT(self):
        if self._maybe_handle_web_proxy("PUT"):
            return
        self._json({"ok": False, "error": "method not allowed"}, 405)

    def do_HEAD(self):
        if self._maybe_handle_web_proxy("HEAD"):
            return
        if self._node_route("HEAD"):
            return
        u = urlparse(self.path)
        path = u.path
        q = parse_qs(u.query)
        if path == "/api/local-file":
            self._handle_local_file_api(q, head_only=True)
            return
        if path == "/api/codex/generated-image":
            self._handle_codex_generated_image_api(q, head_only=True)
            return
        if path == "/api/attachments/progress":
            uid = (q.get("uid", [""])[0] or "").strip()
            rec = _upload_prog_get(uid) if uid else None
            if rec:
                self._json({"ok": True, "found": True, **rec})
            else:
                self._json({"ok": True, "found": False})
            return
        if path.startswith("/api/attachments/"):
            aid = unquote(path[len("/api/attachments/"):]).split("?")[0]
            try:
                import attachments as att_mod
                meta, abs_path = att_mod.get_attachment(aid)
                if not meta or not abs_path:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                dl = meta["name"] if q.get("download", ["0"])[0] in ("1", "true") else ""
                self._serve_file(abs_path, meta.get("mime", ""), "public, max-age=3600", download_name=dl, head_only=True)
            except Exception:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
            return
        if path.startswith("/api/artifacts/"):
            rest = path[len("/api/artifacts/"):]
            parts = rest.split("/", 1)
            if len(parts) == 2 and parts[1]:
                cid = unquote(parts[0])
                rel = unquote(parts[1])
                try:
                    import workspace_fs as wfs
                    abs_path, mime = wfs.resolve_artifact(cid, rel, (AGY, AGY_CLI_HOME))
                    if not abs_path:
                        self.send_response(404)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    dl = os.path.basename(abs_path) if q.get("download", ["0"])[0] in ("1", "true") else ""
                    self._serve_file(abs_path, mime, "no-cache", download_name=dl, head_only=True)
                    return
                except Exception:
                    pass
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_OPTIONS(self):
        if self._maybe_handle_web_proxy("OPTIONS"):
            return
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_PATCH(self):
        if self._maybe_handle_web_proxy("PATCH"):
            return
        raw, _ = self._read_json_body()
        if raw is None or self._node_route("PATCH", raw):
            return
        u = urlparse(self.path)
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        if u.path.startswith("/api/mounts/"):
            mid = unquote(u.path[len("/api/mounts/"):]).strip("/")
            try:
                self._json({"ok": True, "mount": _mounts().update_mount(mid, data)})
            except Exception as e:
                self._err_json(e)
            return
        if u.path.startswith("/api/webhooks/"):
            wid = unquote(u.path[len("/api/webhooks/"):]).strip("/")
            try:
                self._json(_bus().update_webhook(wid, data))
            except Exception as e:
                self._err_json(e)
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def do_DELETE(self):
        if self._maybe_handle_web_proxy("DELETE"):
            return
        if self._node_route("DELETE", b""):
            return
        u = urlparse(self.path)
        if u.path.startswith("/api/mounts/"):
            mid = unquote(u.path[len("/api/mounts/"):]).strip("/")
            try:
                self._json({"ok": True, "deleted": _mounts().delete_mount(mid)})
            except Exception as e:
                self._err_json(e)
            return
        if u.path.startswith("/api/webhooks/"):
            wid = unquote(u.path[len("/api/webhooks/"):]).strip("/")
            try:
                self._json(_bus().delete_webhook(wid))
            except Exception as e:
                self._err_json(e)
            return
        self._json({"ok": False, "error": "not found"}, 404)

    def _receive_upload_chunk(self, url):
        """Checkpoint local reads immediately. A remote node commits each forwarded block."""
        import attachments as att
        remote = url.path not in ("/api/upload-chunk", "/api/n/local/upload-chunk")
        try:
            if self.headers.get_content_type() != "application/octet-stream":
                raise att.UploadError(415, "上传分块必须是二进制数据")
            if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length", [])) != 1:
                raise att.UploadError(400, "上传分块需要明确长度")
            length = self.headers["Content-Length"]
            if not re.fullmatch(r"[0-9]{1,12}", length):
                raise att.UploadError(400, "上传分块长度无效")
            length = int(length)
            query = parse_qs(url.query, keep_blank_values=True, max_num_fields=8)
            uid, offset, total, name, mime = att.upload_params(query, length)
        except ValueError as exc:
            # Do not treat a rejected request body as another keep-alive request.
            self.close_connection = True
            if isinstance(exc, att.UploadError):
                self._json(exc.reply, exc.status)
            else:
                self._json({"ok": False, "error": "上传参数无效"}, 400)
            return

        start = time.monotonic()
        read = 0
        rejected = None
        if remote:
            buf = bytearray()
            _upload_prog_set(uid, offset, total, "receiving")
        while read < length:
            try:
                data = self.rfile.read1(min(length - read, 32768))
                if not data:
                    raise EOFError()
            except (EOFError, OSError) as exc:
                if remote:
                    _upload_prog_clear(uid)
                self.close_connection = True
                diag_log("WARN", "upload", "upload.aborted", received=offset + read,
                         total=total, remote=remote, ms=int((time.monotonic() - start) * 1000),
                         err=type(exc).__name__)
                return
            if remote:
                buf.extend(data)
                _upload_prog_set(uid, offset + len(buf), total, "receiving")
            elif not rejected:
                try:
                    result = att.resume_upload(uid, offset + read, total, name, mime, data)
                except att.UploadError as exc:
                    # Drain this bounded block before replying. An early close can
                    # reset a TCP connection and discard the authoritative offset.
                    rejected = exc
                except OSError as exc:
                    self.close_connection = True
                    diag_log("ERROR", "upload", "upload.error", err=type(exc).__name__)
                    self._json({"ok": False, "error": "暂时无法保存上传分块"}, 503)
                    return
            read += len(data)
        if rejected:
            self._json(rejected.reply, rejected.status)
            return
        recv_ms = int((time.monotonic() - start) * 1000)
        if remote:
            # The gateway's progress is only a transfer hint. Only the destination
            # can acknowledge committed bytes and supply an attachment ID.
            _upload_prog_set(uid, offset + read, total, "forwarding")
            try:
                self._node_route("POST", bytes(buf))
            finally:
                _upload_prog_clear(uid)
        else:
            self._json(result)
        elapsed_ms = int((time.monotonic() - start) * 1000)
        if elapsed_ms >= 5000:
            diag_log("WARN", "upload", "upload.slow", total=total, offset=offset, chunk=read,
                     recv_ms=recv_ms, total_ms=elapsed_ms, remote=remote)

    def do_POST(self):
        if self._maybe_handle_web_proxy("POST"):
            return
        u = urlparse(self.path)
        if re.fullmatch(r"/api/(?:n/[^/]+/)?upload-chunk", u.path):
            self._receive_upload_chunk(u)
            return
        n = int(self.headers.get("Content-Length", 0))
        if n > 35 * 1024 * 1024:
            self._json({"ok": False, "error": "请求体超过 35 MB 上限"}, 413)
            return
        q_post = parse_qs(u.query, keep_blank_values=True) if u.query else {}
        is_att_upload = (u.path == "/api/attachments") or (u.path.startswith("/api/n/") and u.path.endswith("/attachments"))
        upload_uid = (q_post.get("uid", [""])[0] or "").strip() if is_att_upload else ""
        upload_t0 = time.monotonic() if is_att_upload else 0.0
        recv_ms = 0
        if is_att_upload and n > 0:
            if upload_uid:
                _upload_prog_set(upload_uid, 0, n, "receiving")
            buf = bytearray()
            rem = n
            aborted = False
            abort_reason = ""
            read_fn = getattr(self.rfile, "read1", None) or self.rfile.read
            try:
                while rem > 0:
                    chunk = read_fn(min(32768, rem))
                    if not chunk:
                        aborted = True
                        abort_reason = "EOF before content-length"
                        break
                    buf.extend(chunk)
                    rem -= len(chunk)
                    if upload_uid:
                        _upload_prog_set(upload_uid, len(buf), n, "receiving")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError) as rx_err:
                aborted = True
                abort_reason = str(rx_err)
            if aborted:
                if upload_uid:
                    _upload_prog_clear(upload_uid)
                diag_log(
                    "WARN",
                    "upload",
                    "upload.aborted",
                    ip=self.client_address[0],
                    uid=upload_uid,
                    received=len(buf),
                    total=n,
                    ms=int((time.monotonic() - upload_t0) * 1000),
                    err=abort_reason,
                )
                self.close_connection = True
                return
            raw = bytes(buf)
            recv_ms = int((time.monotonic() - upload_t0) * 1000)
        else:
            raw = self.rfile.read(n) if n else b""
        dot_control = False
        if re.fullmatch(r"/api/(?:n/[^/]+/)?codex/(?:send|stop)", u.path):
            try:
                dot_control = str(json.loads(raw).get("id", "")).strip().startswith(phd_dot.PREFIX)
            except (ValueError, AttributeError):
                pass
        if dot_control and not phd_dot.trusted_connection(self.client_address[0], self.connection.getsockname()[0]):
            self._json({"ok": False, "error": "请通过本机或 Tailscale 连接 PHD Dot"}, 403)
            return
        if dot_control or re.fullmatch(r"/api/(?:n/[^/]+/)?(?:interactions/(?:respond|policy)|fs/import-attachment|reading)", u.path):
            # Reject browser form/opaque cross-site submissions before forwarding to another node.
            origin = self.headers.get("Origin")
            if (self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json"
                    or self.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")
                    or (origin and urlparse(origin).netloc.lower() != self.headers.get("Host", "").lower())):
                self._json({"ok": False, "error": "请从当前桥接页面提交确认"}, 403)
                return
        is_remote_att = bool(is_att_upload and u.path.startswith("/api/n/") and not u.path.startswith("/api/n/local/"))
        if upload_uid and is_remote_att:
            _upload_prog_set(upload_uid, n, n, "forwarding")
        try:
            if self._node_route("POST", raw):
                if is_att_upload:
                    total_ms = int((time.monotonic() - upload_t0) * 1000)
                    if upload_uid:
                        _upload_prog_set(upload_uid, n, n, "done")
                    if total_ms >= 5000:
                        diag_log(
                            "WARN",
                            "upload",
                            "upload.slow",
                            ip=self.client_address[0],
                            uid=upload_uid,
                            total=n,
                            recv_ms=recv_ms,
                            total_ms=total_ms,
                            remote=True,
                        )
                return
        except Exception as fwd_err:
            if is_att_upload:
                diag_log(
                    "ERROR",
                    "upload",
                    "upload.error",
                    ip=self.client_address[0],
                    uid=upload_uid,
                    total=n,
                    ms=int((time.monotonic() - upload_t0) * 1000),
                    err=str(fwd_err),
                )
            if upload_uid:
                _upload_prog_clear(upload_uid)
            raise
        u = urlparse(self.path)
        if u.path == "/api/reading":
            try:
                req = json.loads(raw) if len(raw) <= 16384 else None
                if not isinstance(req, dict):
                    raise ValueError("请核对查询参数")
                result = _source_evidence(req) if req.get("op") == "evidence" else _reading.request(req)
                self._json({"ok": True, **result})
            except (ValueError, TypeError, OverflowError) as exc:
                self._json({"ok": False, "error": str(exc)}, 400)
            except Exception as exc:
                self._err_json(exc)
            return
        if u.path == "/api/attachments":
            try:
                if upload_uid:
                    _upload_prog_set(upload_uid, n, n, "saving")
                import attachments as att_mod
                ct = self.headers.get("Content-Type") or ""
                if "multipart/form-data" in ct.lower():
                    items = att_mod.parse_multipart(ct, raw)
                else:
                    data = json.loads(raw or b"{}")
                    items = att_mod.parse_json_uploads(data)
                if not items:
                    if upload_uid:
                        _upload_prog_clear(upload_uid)
                    self._err_json(ValueError("未收到附件内容"))
                    return
                saved = [att_mod.save_attachment(fn, mime, payload) for fn, mime, payload in items]
                if upload_uid:
                    _upload_prog_set(upload_uid, n, n, "done")
                total_ms = int((time.monotonic() - upload_t0) * 1000) if upload_t0 else 0
                if total_ms >= 5000:
                    diag_log(
                        "WARN",
                        "upload",
                        "upload.slow",
                        ip=self.client_address[0],
                        uid=upload_uid,
                        total=n,
                        recv_ms=recv_ms,
                        total_ms=total_ms,
                        remote=False,
                    )
                self._json({"ok": True, "files": saved})
            except Exception as e:
                if upload_uid:
                    _upload_prog_clear(upload_uid)
                diag_log(
                    "ERROR",
                    "upload",
                    "upload.error",
                    ip=self.client_address[0],
                    uid=upload_uid,
                    total=n,
                    ms=int((time.monotonic() - upload_t0) * 1000) if upload_t0 else 0,
                    err=str(e),
                )
                self._err_json(e)
            return
        try:
            data = json.loads(raw or b"{}")
        except Exception:
            data = {}
        sid = str(data.get("id") or "").strip()
        if sid.startswith(phd_dot.PREFIX) and u.path in ("/api/codex/send", "/api/codex/stop"):
            try:
                if u.path.endswith("/stop"):
                    result = _phd.stop(sid, data.get("expectedExecution"))
                else:
                    result = _send_with_receipt(data, lambda: _phd.send(data), agent="codex")
                _COLLECT_CACHE["ts"] = 0
                self._json(result)
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path != "/api/codex/pin" and sid.startswith(DOT_PREFIX) and (
            u.path.startswith("/api/codex/") or data.get("agent") == "codex"
            or u.path in ("/api/queue", "/api/sessions/recover")
        ):
            self._json({"ok": False, "error": "历史线程只读，请前往 PHD Dot 主会话发送消息"}, 403)
            return
        audit("api_post", path=u.path, ip=self.client_address[0], id=str(data.get("id", "")),
              mid=str(data.get("mid", "")), action=str(data.get("action", "")),
              preview=str(data.get("content") or data.get("objective") or "")[:80])

        if u.path == "/api/fs/import-attachment":
            import attachments
            try:
                ws = _import_session_workspace(data.get("agent"), data.get("id"))
                rel = attachments.import_to_workspace(ws, data)
                self._json({"ok": True, "path": rel})
            except attachments.UploadError as exc:
                self._json({"ok": False, "error": str(exc), "conflict": exc.status == 409}, exc.status)
            except Exception:
                self._json({"ok": False, "error": "请核对工作区和写入权限"}, 400)
            return

        # ---- Web Mounts (Tailscale Web Bookmarks) ----
        if u.path == "/api/mounts":
            try:
                self._json({"ok": True, "mount": _mounts().create_mount(data)})
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/mounts/test":
            try:
                embed_origin = str(data.get("embedOrigin") or self.headers.get("Origin") or "").strip()
                if not embed_origin and self.headers.get("Host"):
                    embed_origin = f"http://{self.headers.get('Host').strip()}"
                res = probe_mount_url(
                    data.get("url", ""),
                    use_system_proxy=data.get("useSystemProxy", True),
                    insecure_tls=data.get("insecureTls", True),
                    direct_url=data.get("directUrl", ""),
                    embed_origin=embed_origin,
                )
                self._json(res)
            except Exception as e:
                self._err_json(e)
            return

        # ---- Standard Event Bus & Webhooks ----
        if u.path == "/api/webhooks":
            try:
                self._json(_bus().create_webhook(data))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/webhooks/update":
            try:
                self._json(_bus().update_webhook(data.get("id", ""), data))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/webhooks/delete":
            try:
                self._json(_bus().delete_webhook(data.get("id", "")))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/webhooks/test":
            try:
                self._json(_bus().test_webhook(data.get("id", ""), message=data.get("message", "")))
            except Exception as e:
                self._err_json(e)
            return
        if u.path.startswith("/api/webhooks/") and u.path.endswith("/test"):
            wid = unquote(u.path[len("/api/webhooks/"):-len("/test")]).strip("/")
            try:
                self._json(_bus().test_webhook(wid, message=data.get("message", "")))
            except Exception as e:
                self._err_json(e)
            return

        # ---- Interactive Question Cards & Crash Recovery ----
        if u.path == "/api/interactions/policy":
            try:
                policy = _codex_review_mode(data.get("sessionId"), data)
                self._json({"ok": True, "reviewMode": policy})
            except InteractionConflict as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
            except Exception as exc:
                self._err_json(exc)
            return
        if u.path == "/api/interactions/respond":
            try:
                iid = str(data.get("interactionId") or "").strip()
                if not iid:
                    self._err_json(ValueError("缺少 interactionId"))
                    return
                action = str(data.get("action") or "submit").strip()
                note = str(data.get("note") or "")
                res = _ix_mgr().respond(iid, answers=data.get("answers"), action=action, note=note, expected=data)
                rec = res["record"]
                if res["already_resolved"]:
                    self._json({"ok": False, "alreadyResolved": True, "error": "此请求已在另一端处理"}, 409)
                    return
                _emit_bus_event(
                    "session.interaction.resolved",
                    subject=f"{rec['agent']}:{rec['sessionId']}",
                    agent=rec["agent"],
                    sessionId=rec["sessionId"],
                    interactionId=iid,
                    kind=rec["kind"],
                    action=rec.get("action", action),
                    liveDelivered=res["live_delivered"],
                )
                send_res = None
                if (not res["live_delivered"]) and res.get("fallback_text"):
                    ag = rec["agent"]
                    sid = rec["sessionId"]
                    if rec["kind"] == "plan_review":
                        _ix_mgr().sync_static_active(ag, sid, set())
                        if action.lower() in ("approve", "accept", "execute"):
                            try:
                                if ag == "agy":
                                    agy_model_update(sid, mode="default")
                                elif ag == "codex":
                                    codex_model_update(sid, mode="default")
                            except Exception:
                                pass
                    already_running = (
                        _agy_is_running(sid) if ag == "agy" else (_codex_is_running(sid) if ag == "codex" else False)
                    )
                    should_send = not (rec["kind"] == "plan_review" and already_running)
                    if should_send:
                        if ag == "agy":
                            send_res = agy_send(sid, res["fallback_text"])
                        elif ag == "codex":
                            send_res = codex_send(sid, res["fallback_text"])
                self._json({
                    "ok": True,
                    "liveDelivered": res["live_delivered"],
                    "alreadyResolved": res["already_resolved"],
                    "record": rec,
                    "sendResult": send_res,
                })
            except InteractionConflict as exc:
                self._json({"ok": False, "error": str(exc)}, 409)
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/sessions/recover":
            rec_ag = str(data.get("agent") or "agy").strip().lower()
            rec_sid = _draft_resolve_id(str(data.get("id") or "").strip())
            rec_act = str(data.get("action") or "continue").strip().lower()
            try:
                r = session_recover(rec_ag, rec_sid, rec_act, data.get("prompt", ""))
                if not r.get("ok"):
                    audit("api_post_error", path=u.path, agent=rec_ag, id=rec_sid, action=rec_act, error=str(r.get("error") or "")[:240])
                self._json(r)
            except Exception as e:
                self._queue_err_json(e, agent=rec_ag, sid=rec_sid, path=u.path, action=rec_act,
                                     code_str=getattr(e, "code", "") if isinstance(e, _NativeQueueActionError) else "")
            return

        if u.path == "/api/client/launch":
            ag = str(data.get("agent") or "").strip().lower()
            try:
                wait_s = float(data.get("wait_s") if data.get("wait_s") is not None else 8.0)
                self._json(launch_agent_client(ag, wait_s=wait_s))
            except Exception as e:
                self._err_json(e, agent=ag)
            return

        if u.path == "/api/admin/restart":
            if not _is_local_client(self.client_address[0]):
                self._json({"ok": False, "error": "仅允许本机触发服务重启"}, 403)
                return
            try:
                res = _schedule_bridge_restart(
                    reason=data.get("reason") or "deploy",
                    force=bool(data.get("force")),
                    grace_s=float(data.get("grace_s") if data.get("grace_s") is not None else 2.0),
                )
                self._json(res)
            except Exception as e:
                self._err_json(e, code=500)
            return
        if u.path == "/api/admin/update/check":
            try:
                if data.get("allNodes"):
                    self._json(build_all_updates(trigger_check=True))
                else:
                    self._json(_updater().check_now(force=True))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/admin/update/apply":
            try:
                push_nid = str(data.get("pushNodeId") or "").strip()
                if push_nid:
                    self._json(push_update_to_remote_node(push_nid, force_restart=bool(data.get("forceRestart"))))
                else:
                    self._json(_updater().apply_update(
                        force_git_dir=bool(data.get("forceGitDir")),
                        force_restart=bool(data.get("forceRestart")),
                        force_reinstall=bool(data.get("forceReinstall")),
                    ))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/admin/update/install-bundle":
            try:
                b64 = str(data.get("zipBase64") or "").strip()
                if not b64:
                    raise ValueError("缺少 zipBase64 更新包数据")
                zip_bytes = base64.b64decode(b64)
                self._json(_updater().apply_bundle_bytes(
                    zip_bytes,
                    expected_sha256=str(data.get("sha256") or ""),
                    tag=str(data.get("tag") or "peer-push"),
                    force_git_dir=bool(data.get("forceGitDir")),
                    force_restart=bool(data.get("forceRestart")),
                ))
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/admin/update/cancel":
            try:
                self._json(_updater().cancel_pending())
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/admin/update/config":
            try:
                self._json(_updater().update_config(data))
            except Exception as e:
                self._err_json(e)
            return
        # ---- WorkBuddy POST ----
        if u.path.startswith("/api/workbuddy/"):
            try:
                import wb_api
                op = u.path[len("/api/workbuddy/"):]
                if op == "send":
                    tid, text = data.get("id", ""), data.get("content", "")
                    atts = data.get("attachments") or []
                    mid_val = str(data.get("mid") or "")
                    steer_flag = bool(data.get("steer") or data.get("interrupt"))
                    raw_text_val = data.get("rawText") if "rawText" in data else None
                    ctxs_val = data.get("contexts") if isinstance(data.get("contexts"), list) else None
                    if not tid or (not text and not atts):
                        self._err_json(ValueError("缺少 id 或 content"), agent="workbuddy")
                        return

                    def _do_wb_send():
                        with wb_api.send_guard(tid):
                            return _do_wb_send_locked()

                    def _do_wb_send_locked():
                        if steer_flag:
                            if _turn_q().has_claim("workbuddy", tid):
                                raise ValueError("上一条消息正在交接或待核对")
                            _wb_stop_before_send(tid, data.get("expectedExecution"), data.get("confirmStop") is True)
                        else:
                            busy = wb_api.is_running(tid)
                            if busy is None:
                                raise ValueError("未确认 WorkBuddy 执行状态，未发送")
                            if busy or _turn_q().has_claim("workbuddy", tid) or _turn_q().list_items("workbuddy", tid):
                                import attachments as att_mod
                                att_metas = [att_mod._compact_meta(m) for m, _ in att_mod._resolve_ids(atts)]
                                q_pub, _ = _turn_q().enqueue(
                                    "workbuddy", tid,
                                    text=text, raw_text=raw_text_val, contexts=ctxs_val,
                                    attachments=atts, att_metas=att_metas, mid=mid_val, front=False,
                                )
                                _ensure_external_queue_watcher("workbuddy", tid)
                                return {"ok": True, "id": tid, "queued": True, "queueItem": q_pub, **_queue_state_dict("workbuddy", tid)}
                        res = wb_api.send(tid, text, mid_val, attachments=atts)
                        if res.get("ok"):
                            _turn_clear_interrupted("workbuddy", tid)
                            _emit_bus_event("session.turn.started", subject=f"workbuddy:{tid}", agent="workbuddy", sessionId=tid)
                        return {**res, "steered": bool(steer_flag and res.get("ok")), **_queue_state_dict("workbuddy", tid)}

                    r = _send_with_receipt(data, _do_wb_send, agent="workbuddy")
                    self._json(r)
                elif op == "create":
                    r = wb_api.create(data.get("project", ""))
                    if r.get("ok") and r.get("id"):
                        _emit_bus_event("session.created", subject=f"workbuddy:{r['id']}", agent="workbuddy", sessionId=r["id"])
                    self._json(r)
                elif op == "read":
                    self._json(wb_api.mark_read(data.get("id", "")))
                elif op == "stop":
                    tid = data.get("id", "")
                    if not tid:
                        raise ValueError("缺少会话编号")
                    with wb_api.send_guard(tid):
                        status = wb_api.execution(tid)
                        execution = _session_execution("workbuddy", tid, wb_state=status)
                        _check_execution(execution, data.get("expectedExecution"))
                        if not execution["canStop"]:
                            raise ValueError("未能核实要停止的回合，请刷新")
                        if _turn_q().list_items("workbuddy", tid):
                            _turn_q().set_paused("workbuddy", tid, True)
                        r = wb_api.stop(tid, expected=status[1])
                        snapshot = _queue_state_dict("workbuddy", tid)
                        if r.get("ok") and snapshot["execution"]["running"] is False:
                            _turn_mark_interrupted("workbuddy", tid, "已手动暂停当前回合，可随时继续或输入新指令", user_stopped=True)
                    self._json({**r, **snapshot})
                elif op == "status/refresh":
                    wb_api.reset_status_cache()
                    self._json(wb_api.status(force=True))
                elif op == "pin":
                    r = wb_api.pin(data.get("id", ""), bool(data.get("pinned", True)))
                    if r.get("ok"):
                        _emit_bus_event("session.pinned" if r.get("pinned") else "session.unpinned",
                                        subject=f"workbuddy:{r['id']}", agent="workbuddy", sessionId=r["id"], pinned=bool(r.get("pinned")))
                    self._json(r)
                elif op == "archive":
                    r = wb_api.archive(data.get("id", ""), bool(data.get("archived", True)))
                    if r.get("ok"):
                        _emit_bus_event("session.archived" if r.get("archived") else "session.unarchived",
                                        subject=f"workbuddy:{r['id']}", agent="workbuddy", sessionId=r["id"], archived=bool(r.get("archived")))
                    self._json(r)
                elif op == "model/update":
                    tid = data.get("id", "")
                    if not tid:
                        self._err_json(ValueError("缺少 id"), agent="workbuddy")
                        return
                    self._json(wb_api.model_update(
                        tid,
                        model=data.get("model"),
                        thought_level=data.get("thoughtLevel") or data.get("effort"),
                        mode=data.get("mode"),
                    ))
                else:
                    self._json({"ok": False, "error": "not found"}, 404)
            except Exception as e:
                self._err_json(e, agent="workbuddy")
            return
        if u.path == "/api/queue":
            ag = str(data.get("agent") or "agy").strip().lower()
            sid = _draft_resolve_id(str(data.get("id") or "").strip())
            action = str(data.get("action") or "").strip().lower()
            try:
                if ag not in ("agy", "codex", "workbuddy"):
                    self._queue_err_json(ValueError(f"不支持队列操作的 Agent: {ag}"), agent=ag, sid=sid, action=action)
                    return
                if not sid:
                    self._queue_err_json(ValueError("缺少会话 id"), agent=ag, sid=sid, action=action)
                    return
                if action in ("remove", "recall", "edit_start", "edit_cancel", "edit", "steer"):
                    chk_iid = str(data.get("itemId") or "").strip()
                    if chk_iid.startswith("opt_") and action in ("recall", "edit_start", "edit", "steer"):
                        self._queue_err_json(
                            ValueError("该排队消息仍在同步中，请稍候"),
                            agent=ag, sid=sid, action=action, code_str="QUEUE_ITEM_SYNCING", already_gone=False,
                        )
                        return
                    if chk_iid.startswith("cxq_"):
                        if ag != "codex":
                            raise ValueError("队列条目与会话不匹配")
                        try:
                            result = _codex_native_queue_action(sid, action, data)
                        except _NativeQueueActionError as exc:
                            self._queue_err_json(exc, agent=ag, sid=sid, action=action,
                                                 code_str=exc.code, already_gone=exc.code == "QUEUE_ITEM_GONE")
                            return
                        _emit_queue_state(ag, sid, "queue_updated")
                        self._json({"ok": True, **result, **_queue_state_dict(ag, sid)})
                        return
                if action == "reorder":
                    raw_order = data.get("order") if isinstance(data.get("order"), list) else []
                    order = [x for x in raw_order if not str(x or "").strip().startswith("cxq_")]
                    _turn_q().reorder(ag, sid, order, expected=data.get("expectedQueueVersion"))
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "remove":
                    item_id = str(data.get("itemId") or "").strip()
                    _turn_q().extract(ag, sid, item_id, expected=data.get("expectedUpdatedAt"), dismiss=True)
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "recall":
                    item_id = str(data.get("itemId") or "").strip()
                    extracted, _ = _turn_q().extract(ag, sid, item_id, expected=data.get("expectedUpdatedAt"))
                    if not extracted:
                        self._queue_err_json(
                            ValueError("该排队消息已发送或已移除"),
                            agent=ag, sid=sid, action="recall", code_str="QUEUE_ITEM_GONE", already_gone=True,
                        )
                        return
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, "item": _turn_q().to_public(extracted), **_queue_state_dict(ag, sid)})
                elif action == "clear":
                    _turn_q().clear(ag, sid, expected=data.get("expectedQueueVersion"))
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "pause":
                    _turn_q().set_paused(ag, sid, True, expected=data.get("expectedQueueVersion"))
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "resume":
                    native_resume = _codex_resume_native_only(ag, sid)
                    if native_resume is not None:
                        self._json({"ok": True, **native_resume})
                        return
                    _turn_q().set_paused(ag, sid, False, expected=data.get("expectedQueueVersion"))
                    _turn_clear_interrupted(ag, sid)
                    if _is_agent_busy(ag, sid):
                        _emit_queue_state(ag, sid, "queue_updated")
                        if not ((ag == "agy" and _agy_is_running(sid)) or (ag == "codex" and _codex_is_running(sid))):
                            _ensure_external_queue_watcher(ag, sid)
                        self._json({"ok": True, "dispatched": False, "alreadyRunning": True, **_queue_state_dict(ag, sid)})
                        return
                    nxt, _ = _turn_q().claim(ag, sid)
                    if not nxt:
                        _emit_queue_state(ag, sid, "queue_updated")
                        self._json({
                            "ok": True,
                            "dispatched": False,
                            "alreadyRunning": bool(_is_agent_busy(ag, sid)),
                            "empty": True,
                            **_queue_state_dict(ag, sid),
                        })
                        return
                    pub_nxt = _turn_q().to_public(nxt)
                    _emit_queue_state(ag, sid, "queue_updated")
                    try:
                        s_res = _dispatch_queued_item(ag, sid, nxt, steer=False)
                    except Exception:
                        _turn_q().set_paused(ag, sid, True)
                        _emit_queue_state(ag, sid, "queue_updated")
                        raise
                    dispatched = _notify_queue_dispatch(ag, sid, pub_nxt, s_res)
                    self._json({
                        "ok": True,
                        "dispatched": dispatched,
                        "item": pub_nxt,
                        "dispatchedItem": pub_nxt,
                        "sendResult": s_res,
                        **_queue_state_dict(ag, sid),
                    })
                elif action == "edit_start":
                    item_id = str(data.get("itemId") or "").strip()
                    if not item_id or not _turn_q().set_editing(ag, sid, item_id, True, expected=data.get("expectedUpdatedAt"),
                                                                  token=data.get("editToken")):
                        self._queue_err_json(
                            ValueError("该排队消息已发送或已移除"),
                            agent=ag, sid=sid, action="edit_start", code_str="QUEUE_ITEM_GONE", already_gone=True,
                        )
                        return
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "edit_cancel":
                    item_id = str(data.get("itemId") or "").strip()
                    released = _turn_q().set_editing(ag, sid, item_id, False, token=data.get("editToken"))
                    if released and (not _is_agent_busy(ag, sid)) and _turn_q().list_items(ag, sid) and (not _turn_q().is_paused(ag, sid)):
                        _turn_q().set_paused(ag, sid, True)
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, **_queue_state_dict(ag, sid)})
                elif action == "edit":
                    item_id = str(data.get("itemId") or "").strip()
                    content = str(data.get("content") or "").strip()
                    raw_text_val = data.get("rawText") if "rawText" in data else None
                    ctxs_val = data.get("contexts") if isinstance(data.get("contexts"), list) else None
                    atts_val = None
                    resolved_att_metas = None
                    if "attachments" in data and isinstance(data.get("attachments"), list):
                        import attachments as att_mod
                        atts_val = [str(x or "").strip() for x in data.get("attachments") if str(x or "").strip()]
                        resolved_att_metas = []
                        for aid in atts_val:
                            meta, _ = att_mod.get_attachment(aid)
                            if not meta:
                                raise ValueError("附件已过期或不可用，请重新上传，原排队内容未更改")
                            resolved_att_metas.append(att_mod._compact_meta(meta))
                    has_any_payload = bool(
                        content
                        or (raw_text_val and str(raw_text_val).strip())
                        or (ctxs_val and len(ctxs_val) > 0)
                        or (atts_val and len(atts_val) > 0)
                    )
                    if not item_id or not has_any_payload:
                        self._queue_err_json(ValueError("缺少 itemId 或排队内容"), agent=ag, sid=sid, action="edit")
                        return
                    upd, _ = _turn_q().update_item(
                        ag, sid, item_id, token=data.get("editToken"),
                        expected=data.get("expectedUpdatedAt"),
                        text=content or "（已添加附件）",
                        raw_text=raw_text_val,
                        contexts=ctxs_val,
                        attachments=atts_val,
                        att_metas=resolved_att_metas,
                    )
                    if not upd:
                        self._queue_err_json(
                            ValueError("该排队消息已发送或已移除"),
                            agent=ag, sid=sid, action="edit", code_str="QUEUE_ITEM_GONE", already_gone=True,
                        )
                        return
                    if (not _is_agent_busy(ag, sid)) and (not _turn_q().is_paused(ag, sid)):
                        nxt, _ = _turn_q().claim(ag, sid)
                        if nxt:
                            _turn_clear_interrupted(ag, sid)
                            pub_nxt = _turn_q().to_public(nxt)
                            _emit_queue_state(ag, sid, "queue_updated")
                            try:
                                s_res = _dispatch_queued_item(ag, sid, nxt, steer=False)
                            except Exception:
                                _turn_q().set_paused(ag, sid, True)
                                _emit_queue_state(ag, sid, "queue_updated")
                                raise
                            dispatched = _notify_queue_dispatch(ag, sid, pub_nxt, s_res)
                            self._json({
                                "ok": True,
                                "item": upd,
                                "dispatched": dispatched,
                                "dispatchedItem": pub_nxt,
                                "sendResult": s_res,
                                **_queue_state_dict(ag, sid),
                            })
                            return
                    _emit_queue_state(ag, sid, "queue_updated")
                    self._json({"ok": True, "item": upd, "dispatched": False, **_queue_state_dict(ag, sid)})
                elif action == "steer":
                    item_id = str(data.get("itemId") or "").strip()
                    execution = _session_execution(ag, sid)
                    _check_execution(execution, data.get("expectedExecution"))
                    was_busy = execution["running"]
                    if was_busy is None or execution["owner"] == "desktop":
                        raise ValueError("当前执行端不允许直接操作，请核对会话")
                    if was_busy and not execution["canSteer"] and not (
                            execution["canStopAndSend"] and data.get("confirmStop") is True):
                        raise ValueError("当前回合无法直接引导，停止后发送须再次确认")
                    extracted, _ = _turn_q().claim(ag, sid, item_id, expected=data.get("expectedUpdatedAt"),
                                                   force=True, show_pending=True)
                    if not extracted:
                        self._queue_err_json(
                            ValueError("该排队消息已发送或已移除"),
                            agent=ag, sid=sid, action="steer", code_str="QUEUE_ITEM_GONE", already_gone=True,
                        )
                        return
                    _turn_clear_interrupted(ag, sid)
                    pub_ext = _turn_q().to_public(extracted)
                    _emit_queue_state(ag, sid, "queue_updated")
                    try:
                        s_res = _dispatch_queued_item(ag, sid, extracted, steer=was_busy,
                                                      confirm_stop=data.get("confirmStop") is True,
                                                      expected=execution["revision"])
                    except Exception:
                        _emit_queue_state(ag, sid, "queue_updated")
                        raise
                    actual_steered = bool(was_busy and s_res.get("steered", False))
                    self._json({
                        "ok": True,
                        "steered": actual_steered,
                        "dispatched": not actual_steered and not s_res.get("queued") and s_res.get("transport") != "codex-queue",
                        "item": pub_ext,
                        "dispatchedItem": pub_ext,
                        "sendResult": s_res,
                        **_queue_state_dict(ag, sid),
                    })
                else:
                    self._queue_err_json(ValueError(f"未知队列操作: {action}"), agent=ag, sid=sid, action=action)
            except Exception as e:
                self._queue_err_json(e, agent=ag, sid=sid, action=action,
                                     code_str=e.code if isinstance(e, (_NativeQueueActionError, QueueVersionError)) else "")
            return
        # ---- Codex POST ----
        if u.path == "/api/codex/create":
            try:
                self._json(codex_create_session(
                    data.get("cwd", ""), data.get("model", ""), data.get("effort", ""), data.get("mode", ""),
                ))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path in ("/api/codex/send", "/api/codex/stop"):
            try:
                if u.path == "/api/codex/stop":
                    tid = data.get("id", "")
                    if not tid:
                        self._err_json(ValueError("缺少 id"), agent="codex")
                        return
                    r = codex_stop(tid, expected=data.get("expectedExecution"))
                    self._json({
                        "ok": bool(r.get("ok")),
                        "result": r,
                        **_queue_state_dict("codex", tid),
                        **({"error": r.get("error", ""), "err": err_response(RuntimeError(r["error"]), agent="codex")["err"]} if not r.get("ok") and r.get("error") else {}),
                    })
                    return
                tid, text = data.get("id", ""), data.get("content", "")
                atts = data.get("attachments") or []
                mid_val = str(data.get("mid") or "")
                steer_flag = bool(data.get("steer") or data.get("interrupt"))
                raw_text_val = data.get("rawText") if "rawText" in data else None
                ctxs_val = data.get("contexts") if isinstance(data.get("contexts"), list) else None
                if not tid or (not text and not atts):
                    self._err_json(ValueError("缺少 id 或 content"), agent="codex")
                    return

                def _do_codex_send():
                    res = codex_send(tid, text, attachments=atts, steer=steer_flag, mid=mid_val,
                                     raw_text=raw_text_val, contexts=ctxs_val, expected=data.get("expectedExecution"))
                    real_id = res.get("id", tid)
                    is_b = _codex_is_running(real_id)
                    is_ext = (not is_b) and _codex_is_externally_running(real_id)
                    return {
                        "ok": True,
                        "id": real_id,
                        "replaced_id": res.get("replaced_id", ""),
                        "transport": res.get("transport", ""),
                        "deliveryUnknown": bool(res.get("deliveryUnknown")),
                        "queued": bool(res.get("queued")),
                        "steered": bool(res.get("steered")),
                        "live": "running" if (is_b or is_ext) else "idle",
                        "liveSource": "bridge" if is_b else ("desktop" if is_ext else ""),
                        "queueItem": res.get("queueItem"),
                        "submission": res.get("submission"),
                        **_queue_state_dict("codex", real_id),
                        "result": res,
                    }

                r = _send_with_receipt(data, _do_codex_send, agent="codex")
                self._json(r)
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path == "/api/codex/model/update":
            try:
                tid = data.get("id", "")
                if not tid:
                    self._err_json(ValueError("缺少 id"), agent="codex")
                    return
                self._json(codex_model_update(
                    tid,
                    model=data.get("model") if "model" in data else None,
                    effort=data.get("effort") if "effort" in data else None,
                    mode=data.get("mode") if "mode" in data else None,
                ))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path == "/api/codex/pin":
            try:
                self._json(codex_pin(data.get("id", ""), bool(data.get("pinned", True))))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path == "/api/codex/archive":
            try:
                self._json(codex_archive(data.get("id", ""), bool(data.get("archived", True))))
            except Exception as e:
                self._err_json(e, agent="codex")
            return
        if u.path == "/api/create":
            try:
                self._json(agy_create_session(
                    data.get("cwd", ""), data.get("model", ""), data.get("effort", ""), data.get("mode", ""),
                ))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if u.path == "/api/pin":
            try:
                self._json(agy_pin(data.get("id", ""), bool(data.get("pinned", True))))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if u.path == "/api/archive":
            try:
                self._json(agy_archive(data.get("id", ""), bool(data.get("archived", True))))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if u.path == "/api/model/update":
            try:
                cid = data.get("id", "")
                if not cid:
                    self._err_json(ValueError("缺少 id"), agent="agy")
                    return
                self._json(agy_model_update(
                    cid,
                    model=data.get("model") if "model" in data else None,
                    effort=data.get("effort") if "effort" in data else None,
                    mode=data.get("mode") if "mode" in data else None,
                ))
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if u.path in ("/api/goal", "/api/codex/goal"):
            try:
                cid, action = data.get("id", ""), data.get("action", "set")
                obj = data.get("objective", "")
                if not cid:
                    self._err_json(ValueError("缺少 id"))
                    return
                if u.path == "/api/codex/goal":
                    self._json(codex_goal_action(cid, action, obj))
                elif action == "set":
                    self._json(agy_goal_set(cid, obj))
                elif action == "clear":
                    self._json(agy_goal_cancel(cid))
                else:
                    self._err_json(ValueError("AGY 仅支持设置/取消目标"), agent="agy")
            except Exception as e:
                self._err_json(e)
            return
        if u.path == "/api/stop":
            try:
                cid = data.get("id", "")
                if not cid:
                    self._err_json(ValueError("缺少 id"), agent="agy")
                    return
                r = agy_stop(cid, expected=data.get("expectedExecution"))
                self._json({"ok": bool(r.get("ok")), "result": r, "error": r.get("error", ""), **_queue_state_dict("agy", cid)})
            except Exception as e:
                self._err_json(e, agent="agy")
            return
        if u.path != "/api/send":
            self._json({"ok": False, "error": "not found"}, 404)
            return
        try:
            cid, content = data.get("id", ""), data.get("content", "")
            atts = data.get("attachments") or []
            intr = bool(data.get("interrupt") or data.get("steer"))
            mid_val = str(data.get("mid") or "")
            raw_text_val = data.get("rawText") if "rawText" in data else None
            ctxs_val = data.get("contexts") if isinstance(data.get("contexts"), list) else None

            def _do_send():
                result = agy_send(cid, content, attachments=atts, interrupt=intr, mid=mid_val,
                                  raw_text=raw_text_val, contexts=ctxs_val, expected=data.get("expectedExecution"),
                                  confirm_stop=data.get("confirmStop") is True)
                return {**result, **_queue_state_dict("agy", result.get("id") or cid)}

            if not cid or (not content and not atts):
                self._err_json(ValueError("缺少 id 或 content"), agent="agy")
                return
            r = _send_with_receipt(data, _do_send, agent="agy")
            if not r.get("ok"):
                audit("api_post_error", path=u.path, id=str(cid), mid=str(data.get("mid", "")), error=str(r.get("error") or "")[:240])
            self._json(r)
        except Exception as e:
            audit("api_post_error", path=u.path, id=str(data.get("id", "")), mid=str(data.get("mid", "")), error=str(e)[:240])
            self._err_json(e, agent="agy")


def _confirm_send_receipt(agent, sid, mid, state, **summary):
    if not mid:
        return
    try:
        SendReceipts(DATA_DIR).confirm(agent, sid, mid, state, **summary)
    except (ValueError, OSError, sqlite3.Error):
        diag_log("WARN", "turn", "delivery.receipt_update_failed", agent=agent, sid=sid)


def _send_status(agent, sid, mid):
    receipts = SendReceipts(DATA_DIR)
    status = receipts.lookup(agent, sid, mid)
    if agent == "codex" and status.get("status") in ("pending", "unknown"):
        target = receipts.resolve(agent, sid)
        rec = next((r for r in _codex_submissions(target) if r["mid"] == mid), None)
        if rec:
            delivery = _codex_native_delivery(target, rec)
            if not delivery.get("deliveryUnknown"):
                _confirm_send_receipt(agent, target, mid, "accepted", queued=delivery["queued"], transport="codex-queue")
                return receipts.lookup(agent, target, mid)
    return status


def _send_with_receipt(data, fn, agent):
    return SendReceipts(DATA_DIR).execute(agent, data, fn, lambda e: err_response(e, agent=agent))


def cmd_serve(args):
    # 默认绑 localhost（本机用）；--host 可绑 Tailscale IP 等，供远程访问
    host = args.host or "localhost"
    recovered = _turn_recover_interrupted_on_startup()
    class _BridgeHTTPServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = (os.name != "nt")

        def server_bind(self):
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                try:
                    self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                except OSError:
                    pass
            super().server_bind()

        def handle_error(self, request, client_address):
            exc = sys.exc_info()[1]
            if isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError)):
                return
            if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (10053, 10054):
                return
            diag_log(
                "ERROR",
                "lifecycle",
                "http.server_error",
                client=str(client_address[0] if client_address else ""),
                err=f"{exc.__class__.__name__ if exc else 'Unknown'}: {exc}",
            )

    def _on_thread_exception(t_args):
        if issubclass(t_args.exc_type, SystemExit):
            return
        import traceback
        tb_tail = "".join(traceback.format_exception(t_args.exc_type, t_args.exc_value, t_args.exc_traceback))[-500:]
        t_name = getattr(t_args.thread, "name", "") or "unknown"
        diag_log(
            "ERROR",
            "lifecycle",
            "thread.unhandled_exception",
            thread=t_name,
            err=f"{t_args.exc_type.__name__}: {t_args.exc_value}",
            tb=tb_tail,
        )

    threading.excepthook = _on_thread_exception

    srv = _BridgeHTTPServer((host, args.port), Handler)
    _bridge_server_ref.update({
        "srv": srv,
        "host": host,
        "port": int(args.port),
        "started_ms": int(time.time() * 1000),
    })
    threading.Thread(target=_reap_stale_turns_loop, daemon=True).start()
    threading.Thread(target=_resume_bridge_queues, daemon=True).start()
    threading.Thread(target=mirror_loop, daemon=True).start()  # 镜像同步：远端只读快照低频刷新（C1）
    _get_net_monitor().start()
    upd_mgr = _updater()
    upd_mgr.start_background_loop()
    _diag().info(
        "lifecycle",
        "bridge.start",
        version=upd_mgr.current_version,
        host=host,
        port=int(args.port),
        supervised=(os.environ.get("AGY_BRIDGE_SUPERVISED") == "1"),
        recovered_interrupted=len(recovered),
        remote_nodes=sum(1 for n in load_nodes() if n.get("url")),
    )
    _emit_bus_event(
        "bridge.started",
        subject="bridge:local",
        pid=os.getpid(),
        host=host,
        port=int(args.port),
        recoveredInterrupted=len(recovered),
    )
    print(f"Antigravity 桥接已启动: http://{host}:{args.port} (dir={HERE}, pid={os.getpid()})")
    print("Ctrl+C 停止")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        try:
            srv.server_close()
        except Exception:
            pass
    with _restart_lock:
        restarting = bool(_restart_state.get("restarting"))
    if restarting:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        if os.environ.get("AGY_BRIDGE_SUPERVISED") == "1":
            os._exit(RESTART_EXIT_CODE)
        # 非 supervisor 模式下兜底：端口已释放，拉起独立新进程
        try:
            flags = 0
            if os.name == "nt":
                flags = 0x08000000 | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                [sys.executable, os.path.abspath(__file__), "serve", "--port", str(args.port), "--host", host],
                cwd=HERE,
                close_fds=True,
                creationflags=flags,
            )
        except Exception:
            pass
        os._exit(0)


# ---------- 兼容旧子命令 ----------
CSS_OLD = """
:root{--bg:#f8f9fc;--card:#fff;--ink:#0f172a;--mut:#64748b;--line:#e2e8f0}
@media(prefers-color-scheme:dark){:root{--bg:#0d1017;--card:#181d2a;--ink:#f1f5f9;--mut:#8b9bb4;--line:#232a3b}}
*{box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC',sans-serif;background:var(--bg);color:var(--ink);margin:0;font-size:13.5px;line-height:1.5}
.banner{background:linear-gradient(120deg,#4f46e5,#6366f1 50%,#0ea5e9);color:#fff;padding:22px 28px}
.banner h1{margin:0;font-size:19px;font-weight:600}.banner p{margin:6px 0 0;opacity:.9;font-size:12px}
.wrap{max-width:1100px;margin:0 auto;padding:20px 24px 48px}
.tbl-box{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow-x:auto}
table{width:100%;border-collapse:collapse}
th,td{padding:10px 14px;text-align:left;border-bottom:1px solid var(--line)}
tr:last-child td{border-bottom:none}
th{background:rgba(148,163,184,.08);color:var(--mut);font-size:12px;font-weight:600;white-space:nowrap}
@media(max-width:680px){
  .banner{padding:18px 16px}.wrap{padding:14px 12px 36px}
  table,thead,tbody,tr,td{display:block;width:100%}
  thead{display:none}
  tr{padding:12px 14px;border-bottom:1px solid var(--line)}
  tr:last-child{border-bottom:none}
  td{padding:2px 0;border:none;font-size:13px}
  td:nth-child(1){font-size:11.5px;color:var(--mut)}
  td:nth-child(2){font-weight:600;font-size:14px;margin:2px 0}
  td:nth-child(3),td:nth-child(4){font-size:12px;color:var(--mut)}
}
"""


def cmd_status(args):
    rows = collect(False)
    ts = dt.datetime.now(TZH8).strftime("%Y-%m-%d %H:%M:%S")
    trs = "".join(
        f"<tr><td>{r['lm']}</td><td>{html.escape(r['title'][:60])}</td><td>步数 {r['steps']}</td><td>{html.escape(unquote(r['ws'])[:70])}</td></tr>"
        for r in rows
    )
    doc = (
        f"<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Antigravity 会话状态</title><style>{CSS_OLD}</style></head>"
        f"<body><div class='banner'><h1>Antigravity 会话状态</h1><p>{ts} · {len(rows)} 会话</p></div>"
        f"<div class='wrap'><div class='tbl-box'><table><thead><tr><th>时间</th><th>会话</th><th>步数</th><th>工作区</th></tr></thead>"
        f"<tbody>{trs}</tbody></table></div></div></body></html>"
    )
    out = args.out or os.path.join(HERE, "agy_report.html")
    open(out, "w", encoding="utf-8").write(doc)
    if args.json:
        json.dump(rows, open(args.json, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"OK sessions={len(rows)} report={out}")


def cmd_meta(args):
    print(json.dumps(agy_session_meta(args.id), ensure_ascii=False, indent=2))


def cmd_send(args):
    if args.dry_run:
        print(f"[DRY-RUN] send {args.id[:8]}: {args.content}")
        return
    print(json.dumps(agy_send(args.id, args.content, wait=True), ensure_ascii=False, indent=2))


def main():
    p = argparse.ArgumentParser(description="Antigravity 中间代理")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("serve", help="启动本地 Web 服务")
    ps.add_argument("--port", type=int, default=8765)
    ps.add_argument("--host", default="localhost", help="绑定地址，默认 localhost；远程访问传 Tailscale IP")
    ps.set_defaults(fn=cmd_serve)

    pst = sub.add_parser("status", help="生成静态报表")
    pst.add_argument("--out")
    pst.add_argument("--json")
    pst.set_defaults(fn=cmd_status)

    pm = sub.add_parser("meta")
    pm.add_argument("id")
    pm.set_defaults(fn=cmd_meta)

    psd = sub.add_parser("send")
    psd.add_argument("id")
    psd.add_argument("content")
    psd.add_argument("--dry-run", action="store_true")
    psd.set_defaults(fn=cmd_send)


    args = p.parse_args()
    try:
        args.fn(args)
    except Exception as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
