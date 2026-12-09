#!/usr/bin/env python3
"""
Agent Bridge 轻量守护进程 (bridge_supervisor)

由计划任务 `AGY Bridge Keepalive` 或 `autostart.vbs` 启动，负责拉起并守护
`agy_bridge.py serve`。支持：
1. 优雅排空重启（退出码 42 时 0.25s 秒级拉起新版本）；
2. 守护进程自身热更新（检测脚本哈希变化并无缝交接 --wait-pid）。
"""

import argparse
import datetime as dt
import hashlib
import os
import py_compile
import signal
import socket
import subprocess
import sys
import time

try:
    from bridge.diag_log import init_diag_logger, diag_log
except Exception:
    init_diag_logger = None
    def diag_log(*_a, **_kw):
        return False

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
    "_staging",
}


def _log(log_path, msg):
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        try:
            if os.path.exists(log_path) and os.path.getsize(log_path) > 1_000_000:
                os.replace(log_path, log_path + ".1")
        except OSError:
            pass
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


def main():
    p = argparse.ArgumentParser(description="Agent Bridge 守护进程")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--wait-pid", type=int, default=0)
    args = p.parse_args()

    if args.wait_pid:
        _wait_pid_exit(args.wait_pid, timeout_s=10.0)

    log_path = os.path.join(HERE, "data", "supervisor.log")
    if init_diag_logger is not None:
        try:
            init_diag_logger(HERE)
        except Exception:
            pass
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
    diag_log("INFO", "lifecycle", "supervisor.start", host=args.host, port=args.port, dir=HERE)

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
                diag_log("ERROR", "lifecycle", "supervisor.spawn_failed", err=str(e))
                time.sleep(3.0)
                continue

            child_ref["proc"] = proc
            _log(log_path, f"spawned bridge child pid={proc.pid}")
            diag_log("INFO", "lifecycle", "supervisor.spawn", child_pid=proc.pid, port=args.port)

            rc = proc.wait()
            child_ref["proc"] = None
            uptime = time.time() - started_at

            if stop_requested["flag"]:
                _log(log_path, f"stop requested; bridge exited rc={rc}")
                diag_log("INFO", "lifecycle", "supervisor.stop", rc=rc, uptime_s=round(uptime, 1))
                break

            if rc == RESTART_EXIT_CODE:
                rapid_failures = 0
                new_self_hash = _file_sha256(self_path)
                if initial_self_hash and new_self_hash and new_self_hash != initial_self_hash:
                    try:
                        py_compile.compile(self_path, doraise=True)
                        _log(log_path, "bridge_supervisor.py updated; handing off to new supervisor")
                        diag_log("WARN", "lifecycle", "supervisor.self_handoff", uptime_s=round(uptime, 1))
                        subprocess.Popen(
                            [sys.executable, self_path, "--port", str(args.port), "--host", args.host, "--wait-pid", str(os.getpid())],
                            cwd=HERE,
                            creationflags=CREATE_NO_WINDOW,
                        )
                        break
                    except Exception as e:
                        _log(log_path, f"new bridge_supervisor.py compile failed ({e}); continuing with current supervisor")
                        diag_log("ERROR", "lifecycle", "supervisor.self_compile_failed", err=str(e))
                _log(log_path, f"graceful restart requested (rc={rc}, uptime={uptime:.1f}s); respawning")
                diag_log("INFO", "lifecycle", "supervisor.graceful_restart", rc=rc, uptime_s=round(uptime, 1))
                time.sleep(0.25)
                continue

            if rc == 0:
                _log(log_path, f"bridge exited cleanly (rc=0, uptime={uptime:.1f}s); supervisor stopping")
                diag_log("INFO", "lifecycle", "supervisor.exit_clean", rc=0, uptime_s=round(uptime, 1))
                break

            if uptime < 10.0:
                rapid_failures += 1
                if _port_in_use(args.host, args.port):
                    _log(log_path, f"bridge exited rc={rc} because port {args.port} is already in use; exiting")
                    diag_log("ERROR", "lifecycle", "supervisor.port_in_use", rc=rc, port=args.port)
                    break
            else:
                rapid_failures = 0
            delay = min(15.0, 2.0 * max(1, rapid_failures))
            _log(log_path, f"bridge exited unexpectedly rc={rc} uptime={uptime:.1f}s; respawning in {delay:.1f}s")
            diag_log("ERROR", "lifecycle", "supervisor.child_crashed", rc=rc, uptime_s=round(uptime, 1), delay_s=delay, rapid_failures=rapid_failures)
            time.sleep(delay)
    finally:
        _remove_pid(pid_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
