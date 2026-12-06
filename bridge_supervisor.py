#!/usr/bin/env python3
"""
Agent Bridge 轻量守护进程 (bridge_supervisor)

由计划任务 `AGY Bridge Keepalive` 或 `autostart.vbs` 启动，负责拉起并守护
`agy_bridge.py serve`。支持：
1. 优雅排空重启（退出码 42 时 0.25s 秒级拉起新版本）；
2. 守护进程自身热更新（检测脚本哈希变化并无缝交接 --wait-pid）；
3. 更新后启动健康自检与崩溃自动回滚（连续崩溃或 25s 内健康探活失败时从 _releases 恢复）。
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import py_compile
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RESTART_EXIT_CODE = 42
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_CODE_FILES = (
    "VERSION",
    "agy_bridge.py",
    "bridge_supervisor.py",
    "index.html",
    "attachments.py",
    "workspace_fs.py",
    "wb_api.py",
    "wb_bridge.py",
    "wb_bridge.cjs",
    "deploy.ps1",
    "install_keepalive.ps1",
    "autostart.vbs",
    "setup_firewall.ps1",
    "nodes.example.json",
    "AGENTS.md",
    "build_info.json",
)
_CODE_DIRS = ("bridge", "static")
_PRESERVE_NAMES = {
    "data",
    "nodes.json",
    "mirror_cache.json",
    "mirror_cache.json.bak",
    "a2a_state.json",
    "a2a_watch.json",
    "a2a_links.json",
    "a2a_events.jsonl",
    "a2a_audit.jsonl",
    "_releases",
    "_staging",
}


def _log(log_path, msg):
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _file_sha256(path):
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
    except Exception:
        return ""


def _port_in_use(host, port):
    probe = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.6)
    try:
        return s.connect_ex((probe, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _write_pid(path):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def _remove_pid(path):
    try:
        if os.path.exists(path) and open(path, encoding="utf-8").read().strip() == str(os.getpid()):
            os.remove(path)
    except Exception:
        pass


def _wait_pid_exit(pid, timeout_s=10.0):
    if not pid or pid <= 0 or pid == os.getpid():
        return
    if os.name == "nt":
        try:
            import ctypes
            k32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            h = k32.OpenProcess(SYNCHRONIZE, False, int(pid))
            if h:
                try:
                    k32.WaitForSingleObject(h, int(max(1.0, timeout_s) * 1000))
                finally:
                    k32.CloseHandle(h)
            return
        except Exception:
            pass
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            os.kill(int(pid), 0)
            time.sleep(0.15)
        except OSError:
            return


def _copy_clean_dir(src, dst):
    if os.path.exists(dst):
        shutil.rmtree(dst)
    os.makedirs(dst, exist_ok=True)
    for name in os.listdir(src):
        if name == "__pycache__" or name.endswith((".pyc", ".pyo")):
            continue
        s_item = os.path.join(src, name)
        d_item = os.path.join(dst, name)
        if os.path.isdir(s_item):
            shutil.copytree(
                s_item,
                d_item,
                ignore=lambda _d, names: [n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))],
            )
        elif os.path.isfile(s_item):
            shutil.copy2(s_item, d_item)


def _restore_snapshot_code(src_dir, dst_dir):
    for fname in _CODE_FILES:
        if fname in _PRESERVE_NAMES:
            continue
        s = os.path.join(src_dir, fname)
        if os.path.isfile(s):
            d = os.path.join(dst_dir, fname)
            tmp = f"{d}.rb.{os.getpid()}"
            shutil.copy2(s, tmp)
            os.replace(tmp, d)
    for dname in _CODE_DIRS:
        if dname in _PRESERVE_NAMES:
            continue
        s_d = os.path.join(src_dir, dname)
        d_d = os.path.join(dst_dir, dname)
        if os.path.isdir(s_d):
            _copy_clean_dir(s_d, d_d)


def _atomic_write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
    os.replace(tmp, path)


def _find_latest_backup(here):
    rel_root = os.path.join(here, "_releases")
    if not os.path.isdir(rel_root):
        return ""
    for name in sorted(os.listdir(rel_root), reverse=True):
        cand = os.path.join(rel_root, name)
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "agy_bridge.py")):
            return cand
    return ""


def _maybe_rollback_failed_update(here, log_path, reason_hint="", force_rollback=False):
    """If an unverified update crashes repeatedly or fails health probe, restore prior snapshot."""
    pv_path = os.path.join(here, "data", "update_pending_verify.json")
    notice_path = os.path.join(here, "data", "update_rollback_notice.json")
    if not os.path.isfile(pv_path):
        return False
    try:
        with open(pv_path, "r", encoding="utf-8") as f:
            pv = json.load(f) or {}
    except Exception:
        pv = {}

    crash_count = int(pv.get("crash_count") or 0) + 1
    pv["crash_count"] = crash_count
    if (not force_rollback) and crash_count < 2:
        try:
            _atomic_write_json(pv_path, pv)
        except Exception:
            pass
        _log(log_path, f"pending update crash_count={crash_count}; retrying once before rollback")
        return False

    backup_dir = str(pv.get("backup_dir") or "").strip()
    if not (backup_dir and os.path.isdir(backup_dir) and os.path.isfile(os.path.join(backup_dir, "agy_bridge.py"))):
        backup_dir = _find_latest_backup(here)
    if not backup_dir:
        _log(log_path, "update failed but no valid backup snapshot found in _releases/")
        return False

    try:
        _restore_snapshot_code(backup_dir, here)
        try:
            os.remove(pv_path)
        except OSError:
            pass
        reason = reason_hint or f"新版本 v{pv.get('to_version', '')} 启动失败，已自动回滚到 v{pv.get('from_version', '')}"
        _atomic_write_json(
            notice_path,
            {
                "from_version": str(pv.get("from_version") or ""),
                "bad_version": str(pv.get("to_version") or ""),
                "backup_dir": backup_dir,
                "reason": reason,
                "rolled_back_ms": int(time.time() * 1000),
            },
        )
        _log(log_path, f"AUTO ROLLBACK executed from {backup_dir}: {reason}")
        return True
    except Exception as e:
        _log(log_path, f"auto rollback failed: {e}")
        return False


def _probe_health(host, port):
    probe_host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    url = f"http://{probe_host}:{int(port)}/api/admin/status"
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode("utf-8", "replace"))
            return bool(data.get("ok"))
    except Exception:
        return False


def _start_update_watchdog(here, host, port, proc, log_path, stop_ev, hit_ev):
    pv_path = os.path.join(here, "data", "update_pending_verify.json")
    if not os.path.isfile(pv_path):
        return None

    def _watch():
        deadline = time.time() + 25.0
        time.sleep(5.0)
        while time.time() < deadline and not stop_ev.is_set():
            if proc.poll() is not None:
                return
            if not os.path.isfile(pv_path):
                return
            if _probe_health(host, port):
                return
            stop_ev.wait(2.0)

        if (not stop_ev.is_set()) and proc.poll() is None and os.path.isfile(pv_path) and not _probe_health(host, port):
            _log(log_path, "pending update failed /api/admin/status probe within 25s; terminating for auto-rollback")
            hit_ev.set()
            try:
                proc.terminate()
            except Exception:
                pass

    th = threading.Thread(target=_watch, daemon=True)
    th.start()
    return th


def main():
    p = argparse.ArgumentParser(description="Agent Bridge 守护进程")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--wait-pid", type=int, default=0)
    args = p.parse_args()

    if args.wait_pid:
        _wait_pid_exit(args.wait_pid, timeout_s=10.0)

    log_path = os.path.join(HERE, "data", "supervisor.log")
    pid_path = os.path.join(HERE, "data", f"supervisor_{args.port}.pid")
    bridge_py = os.path.join(HERE, "agy_bridge.py")
    self_path = os.path.abspath(__file__)
    initial_self_hash = _file_sha256(self_path)

    if _port_in_use(args.host, args.port):
        _log(log_path, f"port {args.port} already listening; supervisor exiting cleanly")
        return 0

    stop_requested = {"flag": False}
    child_ref = {"proc": None}

    def _on_signal(signum, _frame):
        stop_requested["flag"] = True
        proc = child_ref.get("proc")
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _on_signal)
        except Exception:
            pass

    _write_pid(pid_path)
    _log(log_path, f"supervisor started pid={os.getpid()} dir={HERE} host={args.host} port={args.port}")

    rapid_failures = 0
    try:
        while not stop_requested["flag"]:
            env = os.environ.copy()
            env["AGY_BRIDGE_SUPERVISED"] = "1"
            env["AGY_BRIDGE_SUPERVISOR_PID"] = str(os.getpid())
            cmd = [sys.executable, bridge_py, "serve", "--port", str(args.port), "--host", args.host]
            started_at = time.time()
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=HERE,
                    env=env,
                    creationflags=CREATE_NO_WINDOW,
                )
            except Exception as e:
                _log(log_path, f"failed to spawn agy_bridge.py: {e}")
                if _maybe_rollback_failed_update(HERE, log_path, reason_hint=f"启动进程异常: {e}"):
                    rapid_failures = 0
                    time.sleep(0.5)
                    continue
                time.sleep(3.0)
                continue

            child_ref["proc"] = proc
            _log(log_path, f"spawned bridge child pid={proc.pid}")
            wd_stop = threading.Event()
            wd_hit = threading.Event()
            _start_update_watchdog(HERE, args.host, args.port, proc, log_path, wd_stop, wd_hit)

            rc = proc.wait()
            wd_stop.set()
            child_ref["proc"] = None
            uptime = time.time() - started_at

            if stop_requested["flag"]:
                _log(log_path, f"stop requested; bridge exited rc={rc}")
                break

            if rc == RESTART_EXIT_CODE:
                rapid_failures = 0
                new_self_hash = _file_sha256(self_path)
                if initial_self_hash and new_self_hash and new_self_hash != initial_self_hash:
                    try:
                        py_compile.compile(self_path, doraise=True)
                        _log(log_path, "bridge_supervisor.py updated; handing off to new supervisor")
                        subprocess.Popen(
                            [sys.executable, self_path, "--port", str(args.port), "--host", args.host, "--wait-pid", str(os.getpid())],
                            cwd=HERE,
                            creationflags=CREATE_NO_WINDOW,
                        )
                        break
                    except Exception as e:
                        _log(log_path, f"new bridge_supervisor.py compile failed ({e}); continuing with current supervisor")
                _log(log_path, f"graceful restart requested (rc={rc}, uptime={uptime:.1f}s); respawning")
                time.sleep(0.25)
                continue

            if rc == 0 and not wd_hit.is_set():
                _log(log_path, f"bridge exited cleanly (rc=0, uptime={uptime:.1f}s); supervisor stopping")
                break

            if wd_hit.is_set() or uptime < 15.0:
                if wd_hit.is_set():
                    rolled = _maybe_rollback_failed_update(
                        HERE,
                        log_path,
                        reason_hint="新版本 25s 内未通过健康自检，已自动回滚到上一版本",
                        force_rollback=True,
                    )
                else:
                    rolled = _maybe_rollback_failed_update(
                        HERE,
                        log_path,
                        reason_hint=f"新版本启动后 {uptime:.1f}s 异常退出 (rc={rc})，已自动回滚",
                        force_rollback=False,
                    )
                if rolled:
                    rapid_failures = 0
                    time.sleep(0.4)
                    continue

            if uptime < 10.0:
                rapid_failures += 1
                if _port_in_use(args.host, args.port):
                    _log(log_path, f"bridge exited rc={rc} because port {args.port} is already in use; exiting")
                    break
            else:
                rapid_failures = 0
            delay = min(15.0, 2.0 * max(1, rapid_failures))
            _log(log_path, f"bridge exited unexpectedly rc={rc} uptime={uptime:.1f}s; respawning in {delay:.1f}s")
            time.sleep(delay)
    finally:
        _remove_pid(pid_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
