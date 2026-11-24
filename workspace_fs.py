#!/usr/bin/env python3
"""只读工作区文件、Git 变更与 Antigravity Artifacts 访问模块（严格路径沙箱）。"""

import mimetypes
import os
import subprocess

MAX_DIFF_BYTES = 250 * 1024
MAX_PREVIEW_BYTES = 200 * 1024
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".cache"}
ARTIFACT_EXTS = {
    ".md", ".markdown", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".html", ".htm", ".pdf", ".json", ".txt", ".csv", ".log",
}


def _norm_ws(ws):
    p = os.path.normpath(str(ws or "").strip())
    if not p or not os.path.isdir(p):
        raise ValueError("工作区目录不存在或不可访问")
    return os.path.realpath(p)


def _safe_resolve(root_real, rel_path):
    """严格将相对路径限制在 root_real 内部，拒绝越权路径与符号链接逃逸。"""
    rel = str(rel_path or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or (len(rel) >= 2 and rel[1] == ":"):
        raise ValueError("非法路径：仅允许工作区相对路径")
    if ".." in rel.split("/"):
        raise ValueError("非法路径：禁止父目录跳转")
    target = os.path.realpath(os.path.join(root_real, rel))
    try:
        if os.path.commonpath([root_real, target]) != root_real:
            raise ValueError("非法路径：超出工作区范围")
    except ValueError:
        raise ValueError("非法路径：超出工作区范围")
    return target


def _run_git(root_real, args, timeout=8):
    return subprocess.run(
        ["git", "-C", root_real] + args,
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def git_status(ws):
    """返回工作区 Git 分支与变更文件清单（含增删行数）。"""
    root = _norm_ws(ws)
    r = _run_git(root, ["status", "--porcelain=v1", "-b"])
    if r.returncode != 0:
        err = (r.stderr or "").strip()
        if "not a git repository" in err.lower():
            return {"ok": True, "is_git": False, "ws": root, "branch": "", "files": []}
        raise RuntimeError(err or "git status 执行失败")

    branch = ""
    files = []
    for line in (r.stdout or "").splitlines():
        if line.startswith("## "):
            b = line[3:].strip()
            branch = b.split("...")[0].strip()
            continue
        if len(line) < 4:
            continue
        xy = line[:2]
        path_raw = line[3:].strip()
        if " -> " in path_raw:
            path_raw = path_raw.split(" -> ", 1)[1].strip()
        path_raw = path_raw.strip('"')
        staged = xy[0] not in (" ", "?")
        st = "untracked" if xy == "??" else xy.strip()
        files.append({"path": path_raw, "status": st, "staged": staged, "added": 0, "deleted": 0})

    stats = {}
    for extra in ([], ["--cached"]):
        nr = _run_git(root, ["diff", "--numstat"] + extra)
        if nr.returncode == 0:
            for ln in (nr.stdout or "").splitlines():
                parts = ln.split("\t", 2)
                if len(parts) == 3:
                    a = int(parts[0]) if parts[0].isdigit() else 0
                    d = int(parts[1]) if parts[1].isdigit() else 0
                    p = parts[2].strip('"')
                    prev = stats.get(p, [0, 0])
                    stats[p] = [prev[0] + a, prev[1] + d]
    for f in files:
        if f["path"] in stats:
            f["added"], f["deleted"] = stats[f["path"]]
    return {"ok": True, "is_git": True, "ws": root, "branch": branch, "files": files}


def git_diff(ws, rel_path=""):
    """返回指定文件或全量工作区的 Git Diff（支持未跟踪文本文件）。"""
    root = _norm_ws(ws)
    target_rel = ""
    if rel_path:
        resolved = _safe_resolve(root, rel_path)
        target_rel = os.path.relpath(resolved, root).replace("\\", "/")

    chunks = []
    for extra in (["--cached"], []):
        cmd = ["diff", "--no-color"] + extra
        if target_rel:
            cmd += ["--", target_rel]
        r = _run_git(root, cmd, timeout=10)
        if r.returncode != 0:
            err = (r.stderr or "").strip()
            if "not a git repository" in err.lower():
                return {"ok": False, "error": "当前工作区不是 Git 仓库"}
            raise RuntimeError(err or "git diff 执行失败")
        out = r.stdout or ""
        if out.strip():
            chunks.append(out)

    diff_text = "\n".join(chunks).strip()
    if not diff_text and target_rel:
        # 若为未跟踪文件，构造预览 diff
        resolved = _safe_resolve(root, target_rel)
        if os.path.isfile(resolved):
            with open(resolved, "rb") as f:
                raw = f.read(MAX_PREVIEW_BYTES + 1)
            if b"\x00" not in raw[:4096]:
                lines = raw[:MAX_PREVIEW_BYTES].decode("utf-8", errors="replace").splitlines()
                body = "\n".join("+" + ln for ln in lines)
                diff_text = f"--- /dev/null\n+++ b/{target_rel}\n@@ -0,0 +1,{len(lines)} @@\n{body}"

    raw_bytes = diff_text.encode("utf-8", errors="replace")
    truncated = len(raw_bytes) > MAX_DIFF_BYTES
    if truncated:
        diff_text = raw_bytes[:MAX_DIFF_BYTES].decode("utf-8", errors="replace") + "\n... (Diff 过长已截断)"
    return {"ok": True, "ws": root, "file": target_rel, "diff": diff_text, "truncated": truncated}


def list_files(ws, query="", limit=60):
    """列出工作区文件（用于 @file 自动补全与文件浏览器）。"""
    root = _norm_ws(ws)
    q = str(query or "").strip().lower()
    lim = max(1, min(int(limit or 60), 200))
    items = []

    r = _run_git(root, ["ls-files", "-co", "--exclude-standard"], timeout=8)
    if r.returncode == 0:
        for ln in (r.stdout or "").splitlines():
            p = ln.strip()
            if not p:
                continue
            if q and q not in p.lower():
                continue
            items.append(p.replace("\\", "/"))
            if len(items) >= lim:
                break
        return {"ok": True, "ws": root, "files": items}

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace("\\", "/")
            if q and q not in rel.lower():
                continue
            items.append(rel)
            if len(items) >= lim:
                return {"ok": True, "ws": root, "files": items}
    return {"ok": True, "ws": root, "files": items}


def read_file_preview(ws, rel_path, max_bytes=MAX_PREVIEW_BYTES):
    """只读预览工作区文件。"""
    root = _norm_ws(ws)
    target = _safe_resolve(root, rel_path)
    if not os.path.isfile(target):
        raise FileNotFoundError("文件不存在")
    size = os.path.getsize(target)
    with open(target, "rb") as f:
        raw = f.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    sample = raw[:4096]
    binary = b"\x00" in sample
    if binary:
        return {"ok": True, "path": os.path.relpath(target, root).replace("\\", "/"),
                "size": size, "binary": True, "truncated": truncated, "content": "", "lines": 0}
    text = raw[:max_bytes].decode("utf-8", errors="replace")
    return {
        "ok": True,
        "path": os.path.relpath(target, root).replace("\\", "/"),
        "size": size,
        "binary": False,
        "truncated": truncated,
        "lines": text.count("\n") + (1 if text else 0),
        "content": text,
    }


def _brain_roots(cid, agy_dirs):
    roots = []
    for base in agy_dirs:
        b = os.path.join(base, "brain", cid)
        if os.path.isdir(b):
            roots.append(os.path.realpath(b))
    return roots


def list_artifacts(cid, agy_dirs):
    """扫描 Antigravity 会话产物（md 计划/报告、图片、scratch 等，排除内部日志）。"""
    roots = _brain_roots(cid, agy_dirs)
    seen = {}
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root).replace("\\", "/")
            # 跳过内部系统目录（但保留顶层及 scratch）
            dirnames[:] = [d for d in dirnames if not d.startswith(".system_generated") and not d.startswith(".")]
            if rel_dir.startswith(".system_generated"):
                continue
            for fn in filenames:
                if fn.endswith(".resolved") or ".resolved." in fn:
                    continue
                ext = os.path.splitext(fn)[1].lower()
                if ext not in ARTIFACT_EXTS:
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root).replace("\\", "/")
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                mime, _ = mimetypes.guess_type(fn)
                mime = mime or "application/octet-stream"
                kind = "image" if mime.startswith("image/") else ("markdown" if ext in (".md", ".markdown") else "file")
                prev = seen.get(rel)
                if not prev or st.st_mtime > prev["mtime"]:
                    seen[rel] = {
                        "name": fn,
                        "rel_path": rel,
                        "kind": kind,
                        "mime": mime,
                        "size": st.st_size,
                        "mtime": int(st.st_mtime * 1000),
                        "url": f"/api/artifacts/{cid}/{rel}",
                    }
    items = sorted(seen.values(), key=lambda x: x["mtime"], reverse=True)
    return {"ok": True, "items": items}


def resolve_artifact(cid, rel_path, agy_dirs):
    """严格沙箱化解析 artifact 文件绝对路径与 MIME。"""
    for root in _brain_roots(cid, agy_dirs):
        try:
            target = _safe_resolve(root, rel_path)
        except ValueError:
            continue
        if os.path.isfile(target):
            mime, _ = mimetypes.guess_type(target)
            return target, (mime or "application/octet-stream")
    return None, None
