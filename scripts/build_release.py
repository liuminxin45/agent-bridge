#!/usr/bin/env python3
"""Deterministic release bundle builder and syntax preflight validator for Agent Bridge."""

import argparse
import datetime as dt
import hashlib
import json
import os
import py_compile
import shutil
import subprocess
import sys
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RUNTIME_ROOT_FILES = (
    "VERSION",
    "README.md",
    "agy_bridge.py",
    "bridge_supervisor.py",
    "index.html",
    "attachments.py",
    "workspace_fs.py",
    "wb_api.py",
    "wb_bridge.py",
    "wb_bridge.cjs",
    "install_keepalive.ps1",
    "autostart.vbs",
    "setup_firewall.ps1",
    "deploy.ps1",
    "nodes.example.json",
    "AGENTS.md",
)

RUNTIME_DIRS = ("bridge", "static", "docs")

RUNTIME_PY_FILES = (
    "agy_bridge.py",
    "bridge_supervisor.py",
    "attachments.py",
    "workspace_fs.py",
    "wb_api.py",
    "wb_bridge.py",
)

SKIP_DIR_NAMES = {"__pycache__", ".git", ".workbuddy", "dist", "data", "_releases"}
SKIP_EXTS = {".pyc", ".pyo"}
SKIP_FILE_NAMES = {".DS_Store", "Thumbs.db"}


def read_version(root_dir):
    vp = os.path.join(root_dir, "VERSION")
    if os.path.exists(vp):
        v = open(vp, "r", encoding="utf-8").read().strip()
        if v:
            return v.lstrip("v")
    return "0.0.0"


def git_sha(root_dir):
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            cwd=root_dir,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0:
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def run_preflight(root_dir):
    py_targets = [os.path.join(root_dir, f) for f in RUNTIME_PY_FILES if os.path.exists(os.path.join(root_dir, f))]
    bridge_dir = os.path.join(root_dir, "bridge")
    if os.path.isdir(bridge_dir):
        for fn in sorted(os.listdir(bridge_dir)):
            if fn.endswith(".py"):
                py_targets.append(os.path.join(bridge_dir, fn))
    self_script = os.path.abspath(__file__)
    if self_script not in py_targets:
        py_targets.append(self_script)

    for pf in py_targets:
        py_compile.compile(pf, doraise=True)
    print(f"[preflight] Python compile OK ({len(py_targets)} files)")

    node_exe = shutil.which("node")
    if not node_exe:
        print("[preflight] node not found on PATH; skipping JS syntax check")
        return

    for rel_html in ("index.html", os.path.join("static", "ui-kit.html")):
        hp = os.path.join(root_dir, rel_html)
        if not os.path.exists(hp):
            continue
        check_inline = r"""
const fs = require('fs');
const html = fs.readFileSync(process.env.AB_IDX_PATH, 'utf8');
const scripts = [...html.matchAll(/<script(?:\s[^>]*)?>([\s\S]*?)<\/script>/gi)];
let count = 0;
for (const m of scripts) {
  const code = m[1].trim();
  if (!code) continue;
  count++;
  new Function(code);
}
console.log('[preflight] ' + process.env.AB_REL_HTML + ' inline JS OK (' + count + ' scripts)');
"""
        env = os.environ.copy()
        env["AB_IDX_PATH"] = hp
        env["AB_REL_HTML"] = rel_html.replace("\\", "/")
        r = subprocess.run([node_exe, "-"], input=check_inline, text=True, env=env, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(f"{rel_html} JS check failed:\n{r.stderr or r.stdout}")
        if r.stdout.strip():
            print(r.stdout.strip())

    js_files = []
    for rel in ("wb_bridge.cjs", os.path.join("static", "sw.js")):
        p = os.path.join(root_dir, rel)
        if os.path.exists(p):
            js_files.append(p)
    app_dir = os.path.join(root_dir, "static", "app")
    if os.path.isdir(app_dir):
        for fn in sorted(os.listdir(app_dir)):
            if fn.endswith(".js"):
                js_files.append(os.path.join(app_dir, fn))
    for jf in js_files:
        r = subprocess.run([node_exe, "--check", jf], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"JS syntax check failed for {jf}:\n{r.stderr or r.stdout}")
    print(f"[preflight] JS files OK ({len(js_files)} files)")

    # Validate embedded PROXY_SHIM_JS syntax
    sys.path.insert(0, root_dir)
    from bridge.web_proxy import PROXY_SHIM_JS

    shim_check = "new Function(process.env.AB_SHIM_JS); console.log('[preflight] PROXY_SHIM_JS OK');"
    env2 = os.environ.copy()
    env2["AB_SHIM_JS"] = PROXY_SHIM_JS
    r2 = subprocess.run([node_exe, "-"], input=shim_check, text=True, env=env2, capture_output=True)
    if r2.returncode != 0:
        raise RuntimeError(f"PROXY_SHIM_JS syntax check failed:\n{r2.stderr or r2.stdout}")
    if r2.stdout.strip():
        print(r2.stdout.strip())


def collect_bundle_files(root_dir):
    files = []
    for rel in RUNTIME_ROOT_FILES:
        abs_p = os.path.join(root_dir, rel)
        if os.path.isfile(abs_p):
            files.append((rel.replace("\\", "/"), abs_p))

    for d in RUNTIME_DIRS:
        base_d = os.path.join(root_dir, d)
        if not os.path.isdir(base_d):
            continue
        for cur_root, dirs, names in os.walk(base_d):
            dirs[:] = sorted(x for x in dirs if x not in SKIP_DIR_NAMES)
            for fn in sorted(names):
                if fn in SKIP_FILE_NAMES or os.path.splitext(fn)[1].lower() in SKIP_EXTS:
                    continue
                abs_p = os.path.join(cur_root, fn)
                rel_p = os.path.relpath(abs_p, root_dir).replace("\\", "/")
                files.append((rel_p, abs_p))

    files.sort(key=lambda x: x[0])
    return files


def build_release(root_dir, version, out_dir):
    ver = str(version or "").strip().lstrip("v")
    if not ver:
        raise ValueError("Version cannot be empty")

    os.makedirs(out_dir, exist_ok=True)
    files = collect_bundle_files(root_dir)
    if not files:
        raise RuntimeError("No runtime files found to package")

    manifest_files = []
    version_bytes = (ver + "\n").encode("utf-8")
    for rel_p, abs_p in files:
        if rel_p == "VERSION":
            manifest_files.append({
                "path": rel_p,
                "size": len(version_bytes),
                "sha256": hashlib.sha256(version_bytes).hexdigest(),
            })
        else:
            manifest_files.append({
                "path": rel_p,
                "size": os.path.getsize(abs_p),
                "sha256": sha256_file(abs_p),
            })

    sha_str = git_sha(root_dir)
    built_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    zip_name = f"agent-bridge-v{ver}.zip"
    build_info = {
        "version": ver,
        "tag": f"v{ver}",
        "commit": sha_str,
        "short_commit": sha_str[:8],
        "built_at": built_at,
        "asset": zip_name,
    }
    build_info_bytes = (json.dumps(build_info, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    manifest = {
        "name": "agent-bridge",
        "version": ver,
        "tag": f"v{ver}",
        "built_at": built_at,
        "git_sha": sha_str,
        "file_count": len(manifest_files),
        "files": manifest_files,
    }
    manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")

    zip_path = os.path.join(out_dir, zip_name)
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel_p, abs_p in files:
            if rel_p == "VERSION":
                zf.writestr("VERSION", version_bytes)
            else:
                zf.write(abs_p, rel_p)
        zf.writestr("build_info.json", build_info_bytes)
        zf.writestr("release_manifest.json", manifest_bytes)

    zip_sha = sha256_file(zip_path)
    zip_size = os.path.getsize(zip_path)

    sums_path = os.path.join(out_dir, "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{zip_sha}  {zip_name}\n")

    manifest_out = os.path.join(out_dir, "release-manifest.json")
    manifest["archive"] = {"name": zip_name, "size": zip_size, "sha256": zip_sha}
    with open(manifest_out, "wb") as f:
        f.write((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    print(f"[build] version={ver} files={len(files)} archive={zip_path} size={zip_size} sha256={zip_sha}")
    return manifest


def main():
    ap = argparse.ArgumentParser(description="Build Agent Bridge release bundle")
    ap.add_argument("--version", default="", help="Release version (defaults to VERSION file)")
    ap.add_argument("--out", default=os.path.join(ROOT_DIR, "dist"), help="Output directory")
    ap.add_argument("--check-only", action="store_true", help="Only run syntax preflight checks")
    args = ap.parse_args()

    run_preflight(ROOT_DIR)
    if args.check_only:
        return 0

    ver = args.version.strip() or read_version(ROOT_DIR)
    build_release(ROOT_DIR, ver, os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
