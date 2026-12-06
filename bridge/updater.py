"""Self-contained stdlib-only GitHub Release auto-updater with task-avoidance and rollback."""

import copy
import datetime as dt
import glob
import hashlib
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
import zipfile

from .wal import atomic_json_save, safe_json_load

DEFAULT_CODE_FILES = [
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
]
DEFAULT_CODE_DIRS = ["bridge", "static"]
DEFAULT_RUNTIME_PRESERVE = {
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

DEFAULT_CONFIG = {
    "repo": "liuminxin45/agent-bridge",
    "autoUpdate": True,
    "checkEnabled": True,
    "autoInstall": True,
    "scheduleTime": "04:00",
    "checkIntervalMin": 60,
    "idleGraceS": 15,
    "includeWorkbuddyIdleCheck": True,
    "includePrerelease": False,
    "allowInGitRepo": False,
}

_SEMVER_RE = re.compile(
    r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_GH_TOKEN_CACHE = {"token": "", "ts": 0.0}
_GH_TOKEN_LOCK = threading.Lock()


def parse_semver(raw):
    """Parse SemVer string into sortable (major, minor, patch, is_stable, prerelease_parts)."""
    s = str(raw or "").strip()
    m = _SEMVER_RE.match(s)
    if not m:
        return None
    maj, min_, pat = int(m.group(1)), int(m.group(2)), int(m.group(3))
    pre_raw = m.group(4) or ""
    if not pre_raw:
        return (maj, min_, pat, 1, ())
    parts = []
    for seg in pre_raw.split("."):
        if seg.isdigit():
            parts.append((0, int(seg), ""))
        else:
            parts.append((1, 0, seg))
    return (maj, min_, pat, 0, tuple(parts))


def normalize_version(raw):
    s = str(raw or "").strip()
    if s.lower().startswith("v"):
        s = s[1:].strip()
    return s


def is_newer_version(remote_v, local_v):
    """Return True if remote_v is strictly newer than local_v."""
    rp = parse_semver(remote_v)
    lp = parse_semver(local_v)
    if rp is None:
        return False
    if lp is None:
        return normalize_version(remote_v) != normalize_version(local_v)
    return rp > lp


def get_local_version(root_dir):
    """Read normalized local version string from VERSION file."""
    ver_path = os.path.join(root_dir, "VERSION")
    if os.path.isfile(ver_path):
        try:
            with open(ver_path, "r", encoding="utf-8", errors="replace") as f:
                txt = normalize_version(f.read())
                if txt:
                    return txt
        except OSError:
            pass
    return "0.4.0"


def get_version_info(root_dir):
    """Read local VERSION, optional build_info.json, and git-repo flag."""
    ver = get_local_version(root_dir)
    build_info = safe_json_load(os.path.join(root_dir, "build_info.json"), {}) or {}
    if not isinstance(build_info, dict):
        build_info = {}
    commit = str(build_info.get("commit") or "").strip()
    short_commit = str(build_info.get("short_commit") or (commit[:8] if commit else "")).strip()
    is_git = os.path.isdir(os.path.join(root_dir, ".git"))
    if not commit and is_git:
        try:
            r = subprocess.run(
                ["git", "rev-parse", "--short=8", "HEAD"],
                cwd=root_dir,
                capture_output=True,
                text=True,
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if r.returncode == 0 and r.stdout.strip():
                short_commit = r.stdout.strip()
        except Exception:
            pass
    return {
        "version": ver,
        "tag": f"v{ver}",
        "commit": commit,
        "short_commit": short_commit,
        "built_at": str(build_info.get("built_at") or ""),
        "is_git_repo": is_git,
    }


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


def _atomic_copy_file(src, dst):
    parent = os.path.dirname(os.path.abspath(dst))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{dst}.upd.{threading.get_ident()}"
    shutil.copy2(src, tmp)
    os.replace(tmp, dst)


def backup_live_code(root_dir, label="backup", keep=5):
    """Backup only whitelisted code files and dirs into _releases/."""
    rel_root = os.path.join(root_dir, "_releases")
    os.makedirs(rel_root, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    safe_lbl = re.sub(r"[^0-9A-Za-z._-]", "_", str(label or "backup"))[:40]
    snap_name = f"{stamp}_{safe_lbl}" if safe_lbl else stamp
    snap_dir = os.path.join(rel_root, snap_name)
    os.makedirs(snap_dir, exist_ok=True)

    for fname in DEFAULT_CODE_FILES:
        src = os.path.join(root_dir, fname)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(snap_dir, fname))
    for dname in DEFAULT_CODE_DIRS:
        src_d = os.path.join(root_dir, dname)
        if os.path.isdir(src_d):
            _copy_clean_dir(src_d, os.path.join(snap_dir, dname))

    try:
        snaps = sorted(
            [d for d in os.listdir(rel_root) if os.path.isdir(os.path.join(rel_root, d))],
            reverse=True,
        )
        for old in snaps[max(1, int(keep)):]:
            shutil.rmtree(os.path.join(rel_root, old), ignore_errors=True)
    except OSError:
        pass
    return snap_dir


def _sync_dir_in_place(src_dir, dst_dir):
    """Atomically sync src_dir into dst_dir in place without deleting active directory handles."""
    os.makedirs(dst_dir, exist_ok=True)
    expected_files = set()
    expected_dirs = set()

    for cur_root, dirs, names in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        rel_root = os.path.relpath(cur_root, src_dir)
        if rel_root != ".":
            expected_dirs.add(rel_root)
            os.makedirs(os.path.join(dst_dir, rel_root), exist_ok=True)
        for fn in names:
            if fn.endswith((".pyc", ".pyo")):
                continue
            rel_p = fn if rel_root == "." else os.path.join(rel_root, fn)
            expected_files.add(rel_p)
            _atomic_copy_file(os.path.join(cur_root, fn), os.path.join(dst_dir, rel_p))

    for cur_root, dirs, names in os.walk(dst_dir, topdown=False):
        if os.path.basename(cur_root) == "__pycache__":
            shutil.rmtree(cur_root, ignore_errors=True)
            continue
        rel_root = os.path.relpath(cur_root, dst_dir)
        for fn in names:
            if fn.endswith((".pyc", ".pyo")):
                continue
            rel_p = fn if rel_root == "." else os.path.join(rel_root, fn)
            if rel_p not in expected_files:
                try:
                    os.remove(os.path.join(cur_root, fn))
                except OSError:
                    pass
        if rel_root != "." and rel_root not in expected_dirs:
            try:
                if not os.listdir(cur_root):
                    os.rmdir(cur_root)
            except OSError:
                pass


def restore_code_from_dir(src_dir, dst_dir):
    """Copy ONLY whitelisted code files and dirs from src_dir to dst_dir, preserving runtime data."""
    extra_files = set(DEFAULT_CODE_FILES)
    manifest = safe_json_load(os.path.join(src_dir, "release_manifest.json"), {}) or {}
    if isinstance(manifest, dict):
        for ent in (manifest.get("files") or []):
            p = str((ent or {}).get("path") or "").replace("\\", "/")
            if p and "/" not in p and p not in DEFAULT_RUNTIME_PRESERVE:
                extra_files.add(p)

    for fname in sorted(extra_files):
        if fname in DEFAULT_RUNTIME_PRESERVE:
            continue
        src = os.path.join(src_dir, fname)
        if os.path.isfile(src):
            _atomic_copy_file(src, os.path.join(dst_dir, fname))

    for dname in DEFAULT_CODE_DIRS:
        if dname in DEFAULT_RUNTIME_PRESERVE:
            continue
        src_d = os.path.join(src_dir, dname)
        dst_d = os.path.join(dst_dir, dname)
        if os.path.isdir(src_d):
            _sync_dir_in_place(src_d, dst_d)


def run_preflight_checks(staged_dir):
    """Validate staged package syntax (Python + bridge import + Node/HTML JS) before touching live code."""
    entry = os.path.join(staged_dir, "agy_bridge.py")
    if not os.path.isfile(entry):
        raise RuntimeError("更新包缺少核心入口文件 agy_bridge.py")

    py_files = [
        p for p in (
            os.path.join(staged_dir, fn)
            for fn in ("agy_bridge.py", "bridge_supervisor.py", "attachments.py", "workspace_fs.py", "wb_api.py", "wb_bridge.py")
        )
        if os.path.isfile(p)
    ]
    bridge_dir = os.path.join(staged_dir, "bridge")
    if os.path.isdir(bridge_dir):
        py_files.extend(sorted(glob.glob(os.path.join(bridge_dir, "*.py"))))

    r = subprocess.run(
        [sys.executable, "-m", "py_compile", *py_files],
        cwd=staged_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=_CREATE_NO_WINDOW,
    )
    if r.returncode != 0:
        raise RuntimeError(f"更新包 Python 语法预检失败: {(r.stderr or r.stdout)[:300]}")

    env = os.environ.copy()
    env["PYTHONPATH"] = staged_dir
    r_imp = subprocess.run(
        [sys.executable, "-c", "import bridge"],
        cwd=staged_dir,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        creationflags=_CREATE_NO_WINDOW,
    )
    if r_imp.returncode != 0:
        raise RuntimeError(f"更新包 bridge 模块导入失败: {(r_imp.stderr or r_imp.stdout)[:300]}")

    node_exe = shutil.which("node")
    if node_exe:
        idx_path = os.path.join(staged_dir, "index.html")
        if os.path.isfile(idx_path):
            js_env = os.environ.copy()
            js_env["AGENT_BRIDGE_IDX_PATH"] = idx_path
            script_check = (
                "const fs=require('fs');"
                "const html=fs.readFileSync(process.env.AGENT_BRIDGE_IDX_PATH,'utf8');"
                "for(const m of html.matchAll(/<script(?:\\s[^>]*)?>([\\s\\S]*?)<\\/script>/gi)){"
                "const c=m[1].trim();if(c)new Function(c);}"
            )
            rn = subprocess.run(
                [node_exe, "-e", script_check],
                cwd=staged_dir,
                env=js_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
                creationflags=_CREATE_NO_WINDOW,
            )
            if rn.returncode != 0:
                raise RuntimeError(f"更新包 index.html JS 预检失败: {(rn.stderr or rn.stdout)[:300]}")

        js_files = []
        for cand in (
            os.path.join(staged_dir, "wb_bridge.cjs"),
            os.path.join(staged_dir, "static", "sw.js"),
        ):
            if os.path.isfile(cand):
                js_files.append(cand)
        app_dir = os.path.join(staged_dir, "static", "app")
        if os.path.isdir(app_dir):
            js_files.extend(sorted(glob.glob(os.path.join(app_dir, "*.js"))))
        for jf in js_files:
            rj = subprocess.run(
                [node_exe, "--check", jf],
                cwd=staged_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
            if rj.returncode != 0:
                raise RuntimeError(f"更新包 JS 预检失败 ({os.path.basename(jf)}): {(rj.stderr or rj.stdout)[:300]}")


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization header when GitHub redirects asset downloads to S3/objects host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old_host = urlparse(req.full_url).netloc.lower()
        new_host = urlparse(newurl).netloc.lower()
        if old_host != new_host:
            for hdr_map in (new_req.headers, new_req.unredirected_hdrs):
                for key in list(hdr_map.keys()):
                    if key.lower() in ("authorization", "x-github-api-version", "accept"):
                        hdr_map.pop(key, None)
            new_req.add_unredirected_header("Accept", "*/*")
        return new_req


_GITHUB_OPENER = urllib.request.build_opener(_StripAuthRedirectHandler)


def _mask_token(tok):
    s = str(tok or "").strip()
    if not s:
        return ""
    if len(s) <= 10:
        return "****"
    return f"{s[:4]}****{s[-4:]}"


def _safe_extract_zip(zip_path, dst_dir):
    os.makedirs(dst_dir, exist_ok=True)
    dst_real = os.path.realpath(dst_dir)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            name = info.filename.replace("\\", "/")
            if not name or name.startswith("/") or ":" in name.split("/")[0]:
                raise RuntimeError(f"更新包存在非法路径: {info.filename}")
            parts = [p for p in name.split("/") if p]
            if ".." in parts:
                raise RuntimeError(f"更新包存在越界路径: {info.filename}")
            target = os.path.realpath(os.path.join(dst_real, *parts))
            if target != dst_real and not target.startswith(dst_real + os.sep):
                raise RuntimeError(f"更新包路径逃逸: {info.filename}")
            if info.is_dir():
                os.makedirs(target, exist_ok=True)
            else:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info, "r") as src_f, open(target, "wb") as out_f:
                    shutil.copyfileobj(src_f, out_f)

    if os.path.isfile(os.path.join(dst_real, "agy_bridge.py")):
        return dst_real
    entries = [d for d in os.listdir(dst_real) if os.path.isdir(os.path.join(dst_real, d))]
    if len(entries) == 1:
        sub = os.path.join(dst_real, entries[0])
        if os.path.isfile(os.path.join(sub, "agy_bridge.py")):
            return sub
    return dst_real


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class UpdateManager:
    """Manages GitHub Release discovery, verification, task-avoidance swap, peer push, and rollback."""

    def __init__(
        self,
        root_dir,
        *,
        schedule_restart_fn=None,
        emit_event_fn=None,
        get_active_turns_fn=None,
        audit_fn=None,
    ):
        self.root_dir = os.path.abspath(root_dir)
        self.data_dir = os.path.join(self.root_dir, "data")
        self.private_dir = os.path.join(self.data_dir, "private")
        self.config_path = os.path.join(self.data_dir, "updater_config.json")
        self.state_path = os.path.join(self.data_dir, "updater_state.json")
        self.token_path = os.path.join(self.private_dir, "updater_token")
        self.pending_verify_path = os.path.join(self.data_dir, "update_pending_verify.json")
        self.rollback_notice_path = os.path.join(self.data_dir, "update_rollback_notice.json")
        self.staging_root = os.path.join(self.root_dir, "_staging")
        self.releases_root = os.path.join(self.root_dir, "_releases")

        self._schedule_restart_fn = schedule_restart_fn or (lambda **_kw: None)
        self._emit_event = emit_event_fn or (lambda *a, **kw: None)
        self._get_active_turns = get_active_turns_fn or (lambda include_workbuddy=True: [])
        self._audit = audit_fn or (lambda *a, **kw: None)

        self._lock = threading.RLock()
        self._apply_lock = threading.Lock()
        self._cancel_ev = threading.Event()
        self._worker_thread = None
        self._bg_started = False

        self._config = self._load_config()
        self._state = self._load_state()
        self._recompute_next_check_unlocked()

    @property
    def current_version(self):
        return get_local_version(self.root_dir)

    def _call_schedule_restart(self, *, reason, force=False, grace_s=0.5, allow_timeout_force=False):
        try:
            sig = inspect.signature(self._schedule_restart_fn)
            if "allow_timeout_force" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            ):
                return self._schedule_restart_fn(
                    reason=reason,
                    force=bool(force),
                    grace_s=grace_s,
                    allow_timeout_force=bool(allow_timeout_force),
                )
        except Exception:
            pass
        return self._schedule_restart_fn(reason=reason, force=bool(force), grace_s=grace_s)

    def _load_config(self):
        saved = safe_json_load(self.config_path, {}) or {}
        if not isinstance(saved, dict):
            saved = {}
        cfg = copy.deepcopy(DEFAULT_CONFIG)
        for k, dflt in DEFAULT_CONFIG.items():
            if k in saved and saved[k] is not None:
                if isinstance(dflt, bool):
                    cfg[k] = bool(saved[k])
                elif isinstance(dflt, int):
                    try:
                        cfg[k] = int(saved[k])
                    except Exception:
                        pass
                else:
                    cfg[k] = str(saved[k]).strip() or dflt
        # Keep unified autoUpdate in sync with checkEnabled & autoInstall
        if "autoUpdate" in saved and ("checkEnabled" not in saved and "autoInstall" not in saved):
            cfg["checkEnabled"] = cfg["autoInstall"] = bool(cfg["autoUpdate"])
        else:
            cfg["autoUpdate"] = bool(cfg.get("checkEnabled") and cfg.get("autoInstall"))
        cfg["idleGraceS"] = max(3, min(300, int(cfg["idleGraceS"])))
        cfg["checkIntervalMin"] = max(5, min(10080, int(cfg["checkIntervalMin"])))
        if not re.match(r"^\d{2}:\d{2}$", cfg["scheduleTime"]):
            cfg["scheduleTime"] = "04:00"
        return cfg

    def _save_config_unlocked(self):
        atomic_json_save(self.config_path, self._config)

    def _load_state(self):
        ver = self.current_version
        default_st = {
            "state": "idle",
            "latest": None,
            "lastCheckMs": 0,
            "nextCheckMs": 0,
            "lastUpdateMs": 0,
            "lastError": "",
            "targetVersion": "",
            "skippedVersion": "",
            "waitingTurns": [],
            "idleSinceMs": 0,
            "history": [],
        }
        saved = safe_json_load(self.state_path, {}) or {}
        if not isinstance(saved, dict):
            saved = {}
        st = {**default_st, **saved}
        if st.get("state") in ("checking", "downloading", "verifying", "waiting_idle", "applying"):
            st["state"] = "idle"
            st["waitingTurns"] = []
            st["idleSinceMs"] = 0
        if not isinstance(st.get("history"), list):
            st["history"] = []
        lat = st.get("latest")
        if isinstance(lat, dict) and lat.get("version"):
            if st["state"] in ("idle", "up_to_date", "available"):
                st["state"] = "available" if is_newer_version(lat["version"], ver) else "up_to_date"
        return st

    def _save_state_unlocked(self):
        atomic_json_save(self.state_path, self._state)

    def _append_history_unlocked(self, item):
        hist = list(self._state.get("history") or [])
        hist.insert(0, item)
        self._state["history"] = hist[:10]

    def _recompute_next_check_unlocked(self):
        if not (self._config.get("checkEnabled") or self._config.get("autoUpdate")):
            self._state["nextCheckMs"] = 0
            return
        last_ms = int(self._state.get("lastCheckMs") or 0)
        interval_min = int(self._config.get("checkIntervalMin") or 1440)
        now_ms = int(time.time() * 1000)

        # Daily mode (>= 24h): align to scheduleTime (default 04:00) with missed-window catch-up
        if interval_min >= 1440:
            hh, mm = 4, 0
            m = re.match(r"^(\d{1,2}):(\d{2})$", str(self._config.get("scheduleTime") or "04:00"))
            if m:
                hh, mm = min(23, int(m.group(1))), min(59, int(m.group(2)))
            now = dt.datetime.now()
            cand = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if last_ms > 0 and (now_ms - last_ms) >= interval_min * 60 * 1000:
                self._state["nextCheckMs"] = now_ms + 60 * 1000
                return
            if cand <= now:
                cand = cand + dt.timedelta(days=1)
            self._state["nextCheckMs"] = int(cand.timestamp() * 1000)
        else:
            if last_ms <= 0:
                self._state["nextCheckMs"] = now_ms + 60 * 1000
            else:
                self._state["nextCheckMs"] = max(now_ms + 15 * 1000, last_ms + interval_min * 60 * 1000)

    def _resolve_token(self):
        if os.path.isfile(self.token_path):
            try:
                with open(self.token_path, "r", encoding="utf-8", errors="replace") as f:
                    tok = f.read().strip()
                    if tok:
                        return tok, "config"
            except OSError:
                pass
        for env_key in ("AGENT_BRIDGE_GITHUB_TOKEN", "GITHUB_TOKEN"):
            env_tok = os.environ.get(env_key, "").strip()
            if env_tok:
                return env_tok, "env"
        now = time.time()
        with _GH_TOKEN_LOCK:
            if _GH_TOKEN_CACHE["token"] and (now - _GH_TOKEN_CACHE["ts"]) < 300:
                return _GH_TOKEN_CACHE["token"], "gh_cli"
        gh_exe = shutil.which("gh")
        if gh_exe:
            try:
                r = subprocess.run(
                    [gh_exe, "auth", "token"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if r.returncode == 0 and r.stdout.strip():
                    tok = r.stdout.strip()
                    with _GH_TOKEN_LOCK:
                        _GH_TOKEN_CACHE["token"] = tok
                        _GH_TOKEN_CACHE["ts"] = time.time()
                    return tok, "gh_cli"
            except Exception:
                pass
        return "", "none"

    def _github_headers(self, accept="application/vnd.github+json", token=""):
        hdrs = {
            "Accept": accept,
            "User-Agent": f"agent-bridge-updater/{self.current_version}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        return hdrs

    def _github_get_json(self, url, token="", timeout=15):
        req = urllib.request.Request(url, headers=self._github_headers(token=token), method="GET")
        with _GITHUB_OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))

    def _github_download_file(self, url, dst_path, token="", timeout=90):
        req = urllib.request.Request(
            url,
            headers=self._github_headers(accept="application/octet-stream", token=token),
            method="GET",
        )
        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
        tmp = f"{dst_path}.part"
        with _GITHUB_OPENER.open(req, timeout=timeout) as resp, open(tmp, "wb") as out_f:
            shutil.copyfileobj(resp, out_f, length=65536)
        os.replace(tmp, dst_path)

    def confirm_startup_healthy(self):
        """Run on bridge boot: confirm pending update success or record supervisor crash rollback."""
        cur_ver = self.current_version
        now_ms = int(time.time() * 1000)

        with self._lock:
            if os.path.isfile(self.rollback_notice_path):
                notice = safe_json_load(self.rollback_notice_path, {}) or {}
                bad_ver = str(notice.get("bad_version") or "")
                from_ver = str(notice.get("from_version") or cur_ver)
                reason = str(notice.get("reason") or "新版本启动自检失败，已自动回滚")
                self._state["state"] = "rolled_back"
                self._state["skippedVersion"] = bad_ver
                self._state["lastError"] = reason
                self._state["waitingTurns"] = []
                self._state["idleSinceMs"] = 0
                self._append_history_unlocked({
                    "ts": now_ms,
                    "action": "rollback",
                    "fromVersion": bad_ver,
                    "toVersion": from_ver,
                    "status": "rolled_back",
                    "note": reason,
                })
                self._save_state_unlocked()
                try:
                    os.remove(self.rollback_notice_path)
                except OSError:
                    pass
                self._audit("bridge_update_rolled_back", bad_version=bad_ver, restored_version=from_ver, reason=reason)
                self._emit_event(
                    "bridge.update.rolled_back",
                    subject="bridge:local",
                    badVersion=bad_ver,
                    restoredVersion=from_ver,
                    reason=reason,
                )
                return

            if os.path.isfile(self.pending_verify_path):
                pv = safe_json_load(self.pending_verify_path, {}) or {}
                from_ver = str(pv.get("from_version") or "")
                to_ver = str(pv.get("to_version") or cur_ver)
                self._state["state"] = "verified"
                self._state["lastUpdateMs"] = now_ms
                self._state["lastError"] = ""
                self._state["targetVersion"] = ""
                self._state["waitingTurns"] = []
                self._state["idleSinceMs"] = 0
                self._append_history_unlocked({
                    "ts": now_ms,
                    "action": "update",
                    "fromVersion": from_ver,
                    "toVersion": to_ver,
                    "status": "succeeded",
                    "note": "更新后健康自检通过",
                })
                self._save_state_unlocked()
                try:
                    os.remove(self.pending_verify_path)
                except OSError:
                    pass
                self._audit("bridge_update_succeeded", from_version=from_ver, to_version=to_ver)
                self._emit_event(
                    "bridge.update.succeeded",
                    subject="bridge:local",
                    fromVersion=from_ver,
                    toVersion=to_ver,
                )
                return

            if self._state.get("state") == "pending_restart":
                self._state["state"] = "up_to_date"
            self._save_state_unlocked()

    def list_backups(self):
        if not os.path.isdir(self.releases_root):
            return []
        items = []
        for name in sorted(os.listdir(self.releases_root), reverse=True):
            full = os.path.join(self.releases_root, name)
            if not os.path.isdir(full) or not os.path.isfile(os.path.join(full, "agy_bridge.py")):
                continue
            ver = ""
            vp = os.path.join(full, "VERSION")
            if os.path.isfile(vp):
                try:
                    ver = normalize_version(open(vp, "r", encoding="utf-8", errors="replace").read())
                except OSError:
                    pass
            try:
                mtime_ms = int(os.path.getmtime(full) * 1000)
            except OSError:
                mtime_ms = 0
            items.append({"name": name, "version": ver, "mtimeMs": mtime_ms})
        return items

    def _is_update_available_unlocked(self, cur_ver):
        lat = self._state.get("latest")
        return bool(isinstance(lat, dict) and lat.get("version") and is_newer_version(lat["version"], cur_ver))

    def get_brief_status(self):
        cur_ver = self.current_version
        with self._lock:
            lat = self._state.get("latest") or {}
            return {
                "currentVersion": cur_ver,
                "state": self._state.get("state", "idle"),
                "updateAvailable": self._is_update_available_unlocked(cur_ver),
                "latestVersion": str(lat.get("version") or ""),
                "targetVersion": str(self._state.get("targetVersion") or ""),
                "waitingCount": len(self._state.get("waitingTurns") or []),
                "autoUpdate": bool(self._config.get("autoUpdate")),
                "nextCheckMs": int(self._state.get("nextCheckMs") or 0),
                "lastError": str(self._state.get("lastError") or ""),
            }

    def get_status(self):
        ver_info = get_version_info(self.root_dir)
        cur_ver = ver_info["version"]
        tok, tok_src = self._resolve_token()
        snaps = self.list_backups()
        with self._lock:
            st = copy.deepcopy(self._state)
            cfg = copy.deepcopy(self._config)
        upd_avail = bool(
            isinstance(st.get("latest"), dict)
            and st["latest"].get("version")
            and is_newer_version(st["latest"]["version"], cur_ver)
        )
        cfg_view = {
            **cfg,
            "hasToken": bool(tok),
            "tokenSource": tok_src,
            "tokenPreview": _mask_token(tok),
        }
        return {
            "ok": True,
            "currentVersion": cur_ver,
            "versionInfo": ver_info,
            "isGitCheckout": ver_info["is_git_repo"],
            "state": st.get("state", "idle"),
            "updateAvailable": upd_avail,
            "latest": st.get("latest"),
            "lastCheckMs": int(st.get("lastCheckMs") or 0),
            "nextCheckMs": int(st.get("nextCheckMs") or 0),
            "lastUpdateMs": int(st.get("lastUpdateMs") or 0),
            "lastError": str(st.get("lastError") or ""),
            "targetVersion": str(st.get("targetVersion") or ""),
            "skippedVersion": str(st.get("skippedVersion") or ""),
            "waitingTurns": st.get("waitingTurns") or [],
            "idleSinceMs": int(st.get("idleSinceMs") or 0),
            "snapshots": snaps,
            "history": st.get("history") or [],
            "config": cfg_view,
        }

    def update_config(self, patch):
        if not isinstance(patch, dict):
            raise ValueError("配置参数无效")
        with self._lock:
            cfg = copy.deepcopy(self._config)
            if "repo" in patch and str(patch["repo"]).strip():
                repo = str(patch["repo"]).strip()
                if not re.match(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", repo):
                    raise ValueError("GitHub 仓库格式应为 owner/repo")
                cfg["repo"] = repo

            # Unified autoUpdate switch or split checkEnabled/autoInstall
            if "autoUpdate" in patch:
                en = bool(patch["autoUpdate"])
                cfg["autoUpdate"] = en
                cfg["checkEnabled"] = en if "checkEnabled" not in patch else bool(patch["checkEnabled"])
                cfg["autoInstall"] = en if "autoInstall" not in patch else bool(patch["autoInstall"])
            else:
                if "checkEnabled" in patch:
                    cfg["checkEnabled"] = bool(patch["checkEnabled"])
                if "autoInstall" in patch:
                    cfg["autoInstall"] = bool(patch["autoInstall"])
                cfg["autoUpdate"] = bool(cfg["checkEnabled"] and cfg["autoInstall"])

            if "includePrerelease" in patch:
                cfg["includePrerelease"] = bool(patch["includePrerelease"])
            if "includeWorkbuddyIdleCheck" in patch:
                cfg["includeWorkbuddyIdleCheck"] = bool(patch["includeWorkbuddyIdleCheck"])
            if "allowInGitRepo" in patch:
                cfg["allowInGitRepo"] = bool(patch["allowInGitRepo"])

            sched = patch.get("scheduleTime") or patch.get("schedule_time")
            if sched is not None and str(sched).strip():
                m = re.match(r"^(\d{1,2}):(\d{2})$", str(sched).strip())
                if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                    raise ValueError("每日检查时间格式应为 HH:MM（例如 04:00）")
                cfg["scheduleTime"] = f"{int(m.group(1)):02d}:{int(m.group(2)):02d}"

            if "checkIntervalMin" in patch and patch["checkIntervalMin"] is not None:
                cfg["checkIntervalMin"] = max(5, min(10080, int(patch["checkIntervalMin"])))
            if "idleGraceS" in patch and patch["idleGraceS"] is not None:
                cfg["idleGraceS"] = max(3, min(300, int(patch["idleGraceS"])))

            if patch.get("clearToken") or patch.get("clear_token"):
                try:
                    if os.path.isfile(self.token_path):
                        os.remove(self.token_path)
                except OSError:
                    pass
            else:
                tok_val = patch.get("githubToken") if "githubToken" in patch else patch.get("token")
                if tok_val is not None and str(tok_val).strip():
                    os.makedirs(self.private_dir, exist_ok=True)
                    tmp = f"{self.token_path}.tmp"
                    with open(tmp, "w", encoding="utf-8") as f:
                        f.write(str(tok_val).strip() + "\n")
                    os.replace(tmp, self.token_path)

            self._config = cfg
            self._save_config_unlocked()
            self._recompute_next_check_unlocked()
            self._save_state_unlocked()
        self._audit(
            "bridge_update_config",
            autoUpdate=cfg["autoUpdate"],
            scheduleTime=cfg["scheduleTime"],
            repo=cfg["repo"],
        )
        return self.get_status()

    def _fetch_latest_release(self):
        with self._lock:
            repo = self._config["repo"]
            inc_pre = bool(self._config.get("includePrerelease"))
        tok, tok_src = self._resolve_token()
        api_base = f"https://api.github.com/repos/{repo}"

        def _err_hint(exc):
            if isinstance(exc, urllib.error.HTTPError):
                code = exc.code
                if code in (401, 403):
                    return RuntimeError("GitHub 鉴权失败（401/403），请配置有效 PAT 或执行 gh auth login")
                if code == 404:
                    if tok_src == "none":
                        return RuntimeError(f"无法访问 {repo}（404）。私有仓库请先配置 GitHub PAT 或登录 gh CLI")
                    return RuntimeError(f"未找到仓库 {repo} 或尚无访问权限（404）")
                return RuntimeError(f"GitHub API 返回 HTTP {code}")
            return RuntimeError(f"连接 GitHub 失败: {exc}")

        rel = None
        if not inc_pre:
            try:
                rel = self._github_get_json(f"{api_base}/releases/latest", token=tok)
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    try:
                        arr = self._github_get_json(f"{api_base}/releases?per_page=5", token=tok)
                        if isinstance(arr, list):
                            rel = next((r for r in arr if not r.get("draft") and not r.get("prerelease")), None)
                            if rel is None:
                                return None
                    except Exception as e2:
                        raise _err_hint(e2) from e2
                else:
                    raise _err_hint(e) from e
            except Exception as e:
                raise _err_hint(e) from e
        else:
            try:
                arr = self._github_get_json(f"{api_base}/releases?per_page=10", token=tok)
                if isinstance(arr, list):
                    rel = next((r for r in arr if not r.get("draft")), None)
                    if rel is None:
                        return None
            except Exception as e:
                raise _err_hint(e) from e

        if not isinstance(rel, dict):
            return None
        assets = rel.get("assets") or []
        zip_asset = next((a for a in assets if str(a.get("name") or "").lower().endswith(".zip")), None)
        manifest_asset = next(
            (a for a in assets if str(a.get("name") or "").lower() in ("release-manifest.json", "manifest.json")),
            None,
        )
        sums_asset = next((a for a in assets if str(a.get("name") or "").lower() == "sha256sums.txt"), None)
        tag = str(rel.get("tag_name") or "").strip()
        ver = normalize_version(tag)
        return {
            "tag": tag,
            "version": ver,
            "name": str(rel.get("name") or tag),
            "publishedAt": str(rel.get("published_at") or ""),
            "body": str(rel.get("body") or "")[:4000],
            "htmlUrl": str(rel.get("html_url") or ""),
            "prerelease": bool(rel.get("prerelease")),
            "asset": {
                "name": str(zip_asset.get("name") or ""),
                "size": int(zip_asset.get("size") or 0),
                "url": str(zip_asset.get("url") or ""),
                "browserUrl": str(zip_asset.get("browser_download_url") or ""),
                "digest": str(zip_asset.get("digest") or ""),
            } if zip_asset else None,
            "manifestUrl": str(manifest_asset.get("url") or "") if manifest_asset else "",
            "sumsUrl": str(sums_asset.get("url") or "") if sums_asset else "",
        }

    def check_now(self, force=False):
        cur_ver = self.current_version
        now_ms = int(time.time() * 1000)
        with self._lock:
            if self._state.get("state") in ("downloading", "verifying", "applying", "pending_restart"):
                return self.get_status()
            if (not force) and self._state.get("lastCheckMs") and (now_ms - int(self._state["lastCheckMs"])) < 15000:
                return self.get_status()
            if self._state.get("state") != "waiting_idle":
                self._state["state"] = "checking"
            self._state["lastError"] = ""
            if force:
                self._state["skippedVersion"] = ""
            self._save_state_unlocked()

        try:
            rel = self._fetch_latest_release()
        except Exception as e:
            err_msg = str(e)
            with self._lock:
                self._state["lastCheckMs"] = int(time.time() * 1000)
                self._state["lastError"] = err_msg
                if self._state.get("state") == "checking":
                    self._state["state"] = "error"
                self._recompute_next_check_unlocked()
                self._save_state_unlocked()
            self._emit_event("bridge.update.failed", subject="bridge:local", stage="check", error=err_msg)
            return {**self.get_status(), "ok": False, "error": err_msg}

        now_ms = int(time.time() * 1000)
        with self._lock:
            self._state["lastCheckMs"] = now_ms
            self._state["lastError"] = ""
            if rel is None:
                self._state["latest"] = None
                if self._state.get("state") == "checking":
                    self._state["state"] = "up_to_date"
                self._recompute_next_check_unlocked()
                self._save_state_unlocked()
                st = self.get_status()
                st["note"] = "仓库尚无已发布的 GitHub Release"
                return st

            has_upd = is_newer_version(rel["version"], cur_ver)
            self._state["latest"] = rel
            if self._state.get("state") == "checking":
                self._state["state"] = "available" if has_upd else "up_to_date"
            self._recompute_next_check_unlocked()
            self._save_state_unlocked()

        if has_upd:
            self._audit("bridge_update_available", current=cur_ver, latest=rel["version"], tag=rel["tag"])
            self._emit_event(
                "bridge.update.available",
                subject="bridge:local",
                currentVersion=cur_ver,
                latestVersion=rel["version"],
                tag=rel["tag"],
            )
        return self.get_status()

    def _resolve_expected_sha(self, rel, stage_dir, zip_name, token=""):
        expected = ""
        m_url = rel.get("manifestUrl") or ""
        if m_url:
            m_path = os.path.join(stage_dir, "release_manifest_dl.json")
            try:
                self._github_download_file(m_url, m_path, token=token, timeout=30)
                m_obj = safe_json_load(m_path, {}) or {}
                arch = m_obj.get("archive") if isinstance(m_obj.get("archive"), dict) else {}
                expected = str(arch.get("sha256") or m_obj.get("sha256") or "").strip().lower()
            except Exception:
                pass
        if not expected and rel.get("sumsUrl"):
            s_path = os.path.join(stage_dir, "SHA256SUMS.txt")
            try:
                self._github_download_file(rel["sumsUrl"], s_path, token=token, timeout=30)
                with open(s_path, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        parts = line.strip().split()
                        if len(parts) >= 2 and parts[1].lstrip("*") == zip_name:
                            expected = parts[0].strip().lower()
                            break
            except Exception:
                pass
        asset = rel.get("asset") or {}
        if not expected and isinstance(asset.get("digest"), str):
            dig = asset["digest"].strip().lower()
            if dig.startswith("sha256:"):
                expected = dig.split(":", 1)[1].strip()
        return expected

    def download_release_bundle(self, latest_dict):
        """Download and SHA-256 verify release bundle into _staging; return (zip_path, sha256, tag)."""
        if not isinstance(latest_dict, dict):
            raise RuntimeError("缺少 Release 信息")
        asset = latest_dict.get("asset")
        if not isinstance(asset, dict) or not asset.get("url"):
            raise RuntimeError(f"Release {latest_dict.get('tag', '')} 中未找到 .zip 安装包")
        tag = str(latest_dict.get("tag") or f"v{latest_dict.get('version') or '0.0.0'}")
        tok, _ = self._resolve_token()
        stage_dir = os.path.join(self.staging_root, "dl_" + re.sub(r"[^0-9A-Za-z._-]", "_", tag))
        shutil.rmtree(stage_dir, ignore_errors=True)
        os.makedirs(stage_dir, exist_ok=True)
        zip_name = os.path.basename(str(asset.get("name") or f"agent-bridge-{tag}.zip"))
        zip_path = os.path.join(stage_dir, zip_name)
        self._github_download_file(asset["url"], zip_path, token=tok, timeout=120)
        actual_sha = _sha256_file(zip_path).lower()
        expected_sha = self._resolve_expected_sha(latest_dict, stage_dir, zip_name, token=tok)
        if expected_sha and actual_sha != expected_sha:
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise RuntimeError(f"安装包 SHA-256 校验失败（期望 {expected_sha[:12]}，实际 {actual_sha[:12]}）")
        return zip_path, actual_sha, tag

    def _stage_zip_path(self, zip_path, tag, expected_sha256=""):
        safe_tag = re.sub(r"[^0-9A-Za-z._-]", "_", str(tag or "update"))
        stage_dir = os.path.join(self.staging_root, f"stage_{safe_tag}_{int(time.time())}")
        shutil.rmtree(stage_dir, ignore_errors=True)
        os.makedirs(stage_dir, exist_ok=True)
        actual_sha = _sha256_file(zip_path).lower()
        if expected_sha256 and actual_sha != str(expected_sha256).strip().lower():
            shutil.rmtree(stage_dir, ignore_errors=True)
            raise RuntimeError("更新包 SHA-256 校验不匹配")
        with self._lock:
            self._state["state"] = "verifying"
            self._save_state_unlocked()
        extract_dir = os.path.join(stage_dir, "extracted")
        code_root = _safe_extract_zip(zip_path, extract_dir)
        run_preflight_checks(code_root)
        target_ver = get_local_version(code_root)
        return stage_dir, code_root, target_ver

    def _begin_idle_swap(
        self,
        *,
        source_dir,
        target_version,
        tag,
        reason,
        action,
        grace_s,
        force_restart=False,
        cleanup_dirs=(),
        write_pending_verify=True,
    ):
        with self._lock:
            if self._worker_thread and self._worker_thread.is_alive():
                raise RuntimeError("已有待应用的更新/回滚任务正在等待，请先取消后再试")
            self._cancel_ev.clear()
            self._state["state"] = "waiting_idle"
            self._state["targetVersion"] = str(target_version or tag)
            self._state["lastError"] = ""
            self._state["idleSinceMs"] = 0
            include_wb = bool(self._config.get("includeWorkbuddyIdleCheck", True))
            cur_turns = [] if force_restart else self._get_active_turns(include_workbuddy=include_wb)
            self._state["waitingTurns"] = cur_turns
            self._save_state_unlocked()

        if cur_turns:
            self._emit_event(
                "bridge.update.waiting_idle",
                subject="bridge:local",
                targetVersion=str(target_version),
                activeCount=len(cur_turns),
            )

        def _cleanup():
            for d in cleanup_dirs:
                if d and os.path.exists(d):
                    try:
                        if os.path.isdir(d):
                            shutil.rmtree(d, ignore_errors=True)
                        else:
                            os.remove(d)
                    except OSError:
                        pass

        def _worker():
            idle_since = None
            try:
                while not self._cancel_ev.is_set():
                    with self._lock:
                        include_wb_inner = bool(self._config.get("includeWorkbuddyIdleCheck", True))
                    turns = [] if force_restart else self._get_active_turns(include_workbuddy=include_wb_inner)
                    now_ms = int(time.time() * 1000)
                    if turns:
                        idle_since = None
                        with self._lock:
                            self._state["waitingTurns"] = turns
                            self._state["idleSinceMs"] = 0
                            self._save_state_unlocked()
                        self._cancel_ev.wait(1.0)
                        continue

                    if idle_since is None:
                        idle_since = time.time()
                        with self._lock:
                            self._state["waitingTurns"] = []
                            self._state["idleSinceMs"] = now_ms
                            self._save_state_unlocked()

                    if (time.time() - idle_since) < float(grace_s):
                        self._cancel_ev.wait(0.35)
                        continue

                    with self._apply_lock:
                        if not force_restart:
                            turns_recheck = self._get_active_turns(include_workbuddy=include_wb_inner)
                            if turns_recheck:
                                idle_since = None
                                with self._lock:
                                    self._state["waitingTurns"] = turns_recheck
                                    self._state["idleSinceMs"] = 0
                                    self._save_state_unlocked()
                                continue

                        if self._cancel_ev.is_set():
                            _cleanup()
                            return

                        with self._lock:
                            self._state["state"] = "applying"
                            self._save_state_unlocked()

                        cur_ver = self.current_version
                        backup_dir = ""
                        if action != "rollback":
                            backup_dir = backup_live_code(self.root_dir, label=cur_ver)

                        if write_pending_verify:
                            atomic_json_save(
                                self.pending_verify_path,
                                {
                                    "from_version": cur_ver,
                                    "to_version": str(target_version),
                                    "tag": str(tag),
                                    "backup_dir": backup_dir,
                                    "applied_ms": int(time.time() * 1000),
                                    "crash_count": 0,
                                },
                            )
                        else:
                            try:
                                if os.path.isfile(self.pending_verify_path):
                                    os.remove(self.pending_verify_path)
                            except OSError:
                                pass

                        restore_code_from_dir(source_dir, self.root_dir)
                        _cleanup()

                        with self._lock:
                            self._state["state"] = "pending_restart"
                            self._state["waitingTurns"] = []
                            self._append_history_unlocked({
                                "ts": int(time.time() * 1000),
                                "action": action,
                                "fromVersion": cur_ver,
                                "toVersion": str(target_version),
                                "status": "pending_restart",
                                "note": reason,
                            })
                            self._save_state_unlocked()

                    self._audit(
                        "bridge_update_applied",
                        action=action,
                        from_version=cur_ver,
                        to_version=str(target_version),
                        backup_dir=backup_dir,
                    )
                    self._emit_event(
                        "bridge.update.applied",
                        subject="bridge:local",
                        action=action,
                        fromVersion=cur_ver,
                        toVersion=str(target_version),
                        tag=str(tag),
                    )
                    self._call_schedule_restart(
                        reason=reason,
                        force=bool(force_restart),
                        grace_s=0.4,
                        allow_timeout_force=bool(force_restart),
                    )
                    return

                _cleanup()
            except Exception as e:
                err_msg = str(e)
                _cleanup()
                with self._lock:
                    self._state["state"] = "error"
                    self._state["lastError"] = err_msg
                    self._state["waitingTurns"] = []
                    self._state["idleSinceMs"] = 0
                    self._save_state_unlocked()
                self._emit_event("bridge.update.failed", subject="bridge:local", stage=action, error=err_msg)

        th = threading.Thread(target=_worker, daemon=True)
        with self._lock:
            self._worker_thread = th
        th.start()

    def apply_update(self, force_git_dir=False, force_restart=False, force_reinstall=False, auto=False):
        ver_info = get_version_info(self.root_dir)
        with self._lock:
            cfg = copy.deepcopy(self._config)
            if ver_info["is_git_repo"] and not (force_git_dir or cfg.get("allowInGitRepo")):
                raise RuntimeError("当前运行在 Git 源码目录，为防止覆盖未提交代码已拦截自动更新；请在独立部署目录 (D:\\Services\\AgentBridge) 执行。")
            if self._state.get("state") in ("downloading", "verifying", "waiting_idle", "applying", "pending_restart"):
                st = self.get_status()
                return {**st, "appliedTag": st.get("targetVersion") or "", "alreadyUpToDate": False, "note": "更新任务已在等待或执行中"}
            self._state["state"] = "downloading"
            self._state["lastError"] = ""
            self._save_state_unlocked()

        dl_dir = ""
        try:
            rel = self._fetch_latest_release()
            if rel is None:
                raise RuntimeError("仓库尚无已发布的 GitHub Release")
            with self._lock:
                self._state["latest"] = rel
                self._save_state_unlocked()
            if (not force_reinstall) and (not is_newer_version(rel["version"], ver_info["version"])):
                with self._lock:
                    self._state["state"] = "up_to_date"
                    self._save_state_unlocked()
                return {**self.get_status(), "alreadyUpToDate": True, "appliedTag": ""}
            if auto and rel["version"] == self._state.get("skippedVersion"):
                with self._lock:
                    self._state["state"] = "available"
                    self._save_state_unlocked()
                return {**self.get_status(), "alreadyUpToDate": False, "appliedTag": "", "note": f"已跳过曾回滚版本 {rel['version']}"}

            zip_path, sha256_hex, tag = self.download_release_bundle(rel)
            dl_dir = os.path.dirname(zip_path)
            stage_dir, code_root, target_ver = self._stage_zip_path(zip_path, tag, expected_sha256=sha256_hex)
            initially_idle = not self._get_active_turns(include_workbuddy=bool(cfg.get("includeWorkbuddyIdleCheck", True)))
            grace = 0.2 if force_restart else (2.0 if (not auto and initially_idle) else float(cfg.get("idleGraceS", 15)))
            self._begin_idle_swap(
                source_dir=code_root,
                target_version=target_ver or rel["version"],
                tag=tag,
                reason=f"{'auto' if auto else 'manual'}_update:{rel['version']}",
                action="update",
                grace_s=grace,
                force_restart=bool(force_restart),
                cleanup_dirs=(stage_dir, dl_dir),
                write_pending_verify=True,
            )
            st = self.get_status()
            return {**st, "appliedTag": tag, "alreadyUpToDate": False}
        except Exception as e:
            if dl_dir and os.path.isdir(dl_dir):
                shutil.rmtree(dl_dir, ignore_errors=True)
            err_msg = str(e)
            with self._lock:
                self._state["state"] = "error"
                self._state["lastError"] = err_msg
                self._save_state_unlocked()
            self._emit_event("bridge.update.failed", subject="bridge:local", stage="apply", error=err_msg)
            raise

    def apply_bundle_bytes(self, zip_bytes, expected_sha256="", tag="peer-push", force_git_dir=False, force_restart=False):
        ver_info = get_version_info(self.root_dir)
        with self._lock:
            cfg = copy.deepcopy(self._config)
            if ver_info["is_git_repo"] and not (force_git_dir or cfg.get("allowInGitRepo")):
                raise RuntimeError("目标节点运行在 Git 源码目录，禁止通过推送覆盖代码")
            if self._state.get("state") in ("downloading", "verifying", "waiting_idle", "applying", "pending_restart"):
                raise RuntimeError("目标节点已有更新任务在等待或执行中")
            self._state["state"] = "downloading"
            self._state["lastError"] = ""
            self._save_state_unlocked()

        os.makedirs(self.staging_root, exist_ok=True)
        bundle_path = os.path.join(self.staging_root, f"push_{int(time.time() * 1000)}.zip")
        try:
            with open(bundle_path, "wb") as f:
                f.write(zip_bytes)
            stage_dir, code_root, target_ver = self._stage_zip_path(bundle_path, tag, expected_sha256=expected_sha256)
            initially_idle = not self._get_active_turns(include_workbuddy=bool(cfg.get("includeWorkbuddyIdleCheck", True)))
            grace = 0.2 if force_restart else (2.0 if initially_idle else float(cfg.get("idleGraceS", 15)))
            self._begin_idle_swap(
                source_dir=code_root,
                target_version=target_ver or tag,
                tag=str(tag),
                reason=f"peer_push:{tag}",
                action="peer_push",
                grace_s=grace,
                force_restart=bool(force_restart),
                cleanup_dirs=(stage_dir, bundle_path),
                write_pending_verify=True,
            )
            st = self.get_status()
            return {**st, "appliedTag": str(tag), "alreadyUpToDate": False}
        except Exception as e:
            if os.path.isfile(bundle_path):
                try:
                    os.remove(bundle_path)
                except OSError:
                    pass
            err_msg = str(e)
            with self._lock:
                self._state["state"] = "error"
                self._state["lastError"] = err_msg
                self._save_state_unlocked()
            raise

    def cancel_pending(self):
        with self._lock:
            self._cancel_ev.set()
            th = self._worker_thread
        if th and th.is_alive():
            th.join(timeout=3.0)
        if os.path.isdir(self.staging_root):
            shutil.rmtree(self.staging_root, ignore_errors=True)
        with self._lock:
            cur_ver = self.current_version
            self._state["state"] = "available" if self._is_update_available_unlocked(cur_ver) else "idle"
            self._state["targetVersion"] = ""
            self._state["waitingTurns"] = []
            self._state["idleSinceMs"] = 0
            self._save_state_unlocked()
        return self.get_status()

    def rollback_latest(self, snapshot_name="", force_git_dir=False, force_restart=False):
        ver_info = get_version_info(self.root_dir)
        with self._lock:
            cfg = copy.deepcopy(self._config)
            if ver_info["is_git_repo"] and not (force_git_dir or cfg.get("allowInGitRepo")):
                raise RuntimeError("源码目录禁止自动回滚覆盖，请使用 git 操作")
            if self._state.get("state") in ("downloading", "verifying", "waiting_idle", "applying", "pending_restart"):
                raise RuntimeError("当前有更新任务正在进行，请先取消后再回滚")

        snaps = self.list_backups()
        if not snaps:
            raise RuntimeError("没有可用的历史快照可回滚")
        clean_name = os.path.basename(str(snapshot_name or "").strip())
        target = next((b for b in snaps if b["name"] == clean_name), None) if clean_name else snaps[0]
        if not target:
            raise RuntimeError(f"未找到指定快照: {clean_name}")

        snap_dir = os.path.join(self.releases_root, target["name"])
        run_preflight_checks(snap_dir)
        initially_idle = not self._get_active_turns(include_workbuddy=bool(cfg.get("includeWorkbuddyIdleCheck", True)))
        grace = 0.2 if force_restart else (1.0 if initially_idle else float(cfg.get("idleGraceS", 15)))
        self._begin_idle_swap(
            source_dir=snap_dir,
            target_version=target["version"] or target["name"],
            tag=f"rollback-{target['name']}",
            reason=f"rollback:{target['name']}",
            action="rollback",
            grace_s=grace,
            force_restart=bool(force_restart),
            cleanup_dirs=(),
            write_pending_verify=False,
        )
        return self.get_status()

    def start_background_loop(self):
        self.confirm_startup_healthy()
        with self._lock:
            if self._bg_started:
                return
            self._bg_started = True

        def _loop():
            time.sleep(45.0)
            while True:
                try:
                    with self._lock:
                        check_en = bool(self._config.get("checkEnabled") or self._config.get("autoUpdate"))
                        auto_inst = bool(self._config.get("autoInstall") or self._config.get("autoUpdate"))
                        next_ms = int(self._state.get("nextCheckMs") or 0)
                        st_name = self._state.get("state", "idle")
                        skipped = str(self._state.get("skippedVersion") or "")
                        is_git = os.path.isdir(os.path.join(self.root_dir, ".git"))
                        allow_git = bool(self._config.get("allowInGitRepo"))

                    now_ms = int(time.time() * 1000)
                    if check_en and next_ms > 0 and now_ms >= next_ms and st_name not in (
                        "checking", "downloading", "verifying", "waiting_idle", "applying", "pending_restart"
                    ):
                        res = self.check_now(force=False)
                        lat = res.get("latest") or {}
                        lat_ver = str(lat.get("version") or "")
                        if (
                            auto_inst
                            and res.get("ok")
                            and res.get("updateAvailable")
                            and lat_ver
                            and lat_ver != skipped
                            and (not is_git or allow_git)
                        ):
                            self.apply_update(auto=True)
                except Exception:
                    pass
                time.sleep(30.0)

        threading.Thread(target=_loop, daemon=True).start()


_MANAGERS = {}
_MANAGERS_LOCK = threading.Lock()


def get_update_manager(root_dir, **kwargs):
    key = os.path.abspath(root_dir)
    with _MANAGERS_LOCK:
        inst = _MANAGERS.get(key)
        if inst is None:
            inst = UpdateManager(key, **kwargs)
            _MANAGERS[key] = inst
        return inst


BridgeUpdater = UpdateManager
get_updater = get_update_manager
