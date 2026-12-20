#!/usr/bin/env python3
"""只读工作区文件、Git 变更与 Antigravity Artifacts 访问模块（严格路径沙箱）。"""

import mimetypes
import os
import re
import subprocess
from urllib.parse import unquote

MAX_DIFF_BYTES = 250 * 1024
MAX_PREVIEW_BYTES = 200 * 1024
LOCAL_PREVIEW_MAX_BYTES = 1024 * 1024
LOCAL_WINDOW_SCAN_MAX_BYTES = 25 * 1024 * 1024
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".cache"}

RICH_MIMES = {
    ".md": "text/markdown; charset=utf-8",
    ".markdown": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".tsv": "text/tab-separated-values; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".jsonl": "application/x-ndjson; charset=utf-8",
    ".yaml": "text/yaml; charset=utf-8",
    ".yml": "text/yaml; charset=utf-8",
    ".toml": "text/plain; charset=utf-8",
    ".ini": "text/plain; charset=utf-8",
    ".cfg": "text/plain; charset=utf-8",
    ".conf": "text/plain; charset=utf-8",
    ".diff": "text/x-diff; charset=utf-8",
    ".patch": "text/x-diff; charset=utf-8",
    ".xml": "application/xml; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".bmp": "image/bmp",
    ".ico": "image/x-icon",
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".ogv": "video/ogg",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".ttf": "font/ttf",
    ".py": "text/x-python; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".cjs": "application/javascript; charset=utf-8",
    ".ts": "text/typescript; charset=utf-8",
    ".tsx": "text/typescript; charset=utf-8",
    ".jsx": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".scss": "text/css; charset=utf-8",
    ".sh": "text/x-shellscript; charset=utf-8",
    ".bash": "text/x-shellscript; charset=utf-8",
    ".ps1": "text/plain; charset=utf-8",
    ".bat": "text/plain; charset=utf-8",
    ".cmd": "text/plain; charset=utf-8",
    ".sql": "text/x-sql; charset=utf-8",
    ".go": "text/x-go; charset=utf-8",
    ".rs": "text/x-rust; charset=utf-8",
    ".java": "text/x-java; charset=utf-8",
    ".c": "text/x-c; charset=utf-8",
    ".cc": "text/x-c++; charset=utf-8",
    ".cpp": "text/x-c++; charset=utf-8",
    ".h": "text/x-c; charset=utf-8",
    ".hpp": "text/x-c++; charset=utf-8",
    ".cs": "text/x-csharp; charset=utf-8",
    ".rb": "text/x-ruby; charset=utf-8",
    ".php": "text/x-php; charset=utf-8",
    ".zip": "application/zip",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".bmp", ".ico"}
VIDEO_EXTS = {".mp4", ".m4v", ".webm", ".mov", ".ogv"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".m4a", ".aac", ".flac"}
CODE_EXTS = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".scss",
    ".sh", ".bash", ".ps1", ".bat", ".cmd", ".sql", ".go", ".rs", ".java",
    ".c", ".cc", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".json", ".jsonl",
    ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".diff", ".patch",
}
TEXT_EXTS = {".txt", ".log", ".ini", ".cfg", ".conf", ".csv", ".tsv"}
TEMP_SAFE_PREVIEW_EXTS = (
    IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | {".pdf", ".md", ".markdown", ".txt", ".json", ".html", ".htm", ".log"}
)
TEMP_TOOL_DIR_RE = re.compile(
    r"^(framelet|antigravity|agy|codex|agent[_-]?bridge|playwright|puppeteer|artifacts|recordings)",
    re.I,
)
ARTIFACT_EXTS = set(RICH_MIMES.keys()) - {".woff2", ".woff", ".ttf"}

SENSITIVE_BASENAMES = {
    ".env", ".env.local", ".env.development", ".env.production", ".env.test",
    ".npmrc", ".pypirc", ".netrc", "auth.json", "credentials.json",
    "client_secret.json", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "known_hosts", "authorized_keys", "nodes.json",
}
SENSITIVE_ENV_ALLOW = {".env.example", ".env.sample", ".env.template"}
SENSITIVE_EXTS = {".pem", ".key", ".pfx", ".p12", ".kdbx", ".jks"}
SENSITIVE_SEGMENTS = {".ssh", ".aws", ".gnupg", ".pki", ".azure", ".kube", ".agent-bridge-pending"}


def guess_rich_mime(path):
    ext = os.path.splitext(str(path or ""))[1].lower()
    if ext in RICH_MIMES:
        return RICH_MIMES[ext]
    mime, _ = mimetypes.guess_type(str(path or ""))
    return mime or "application/octet-stream"


def classify_file_kind(path, mime=""):
    ext = os.path.splitext(str(path or ""))[1].lower()
    m = (mime or "").split(";")[0].strip().lower()
    if ext in IMAGE_EXTS or (m.startswith("image/") and ext != ".pdf"):
        return "image"
    if ext in VIDEO_EXTS or m.startswith("video/"):
        return "video"
    if ext in AUDIO_EXTS or m.startswith("audio/"):
        return "audio"
    if ext == ".pdf" or m == "application/pdf":
        return "pdf"
    if ext in (".md", ".markdown") or m == "text/markdown":
        return "markdown"
    if ext in CODE_EXTS:
        return "code"
    if ext in TEXT_EXTS or m.startswith("text/"):
        return "text"
    return "binary"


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
    import hashlib
    version = hashlib.sha256(diff_text.encode("utf-8")).hexdigest()[:16]
    return {"ok": True, "ws": root, "file": target_rel, "diff": diff_text, "truncated": truncated, "version": version}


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
                mime = guess_rich_mime(fn)
                kind = classify_file_kind(fn, mime)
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
            return target, guess_rich_mime(target)
    return None, None


_LINE_FRAG_RE = re.compile(r"^L?(\d+)(?:C\d+)?(?:-L?(\d+)(?:C\d+)?)?$", re.I)
_COLON_LINE_RE = re.compile(r"^(.*?):(\d+)(?:-(\d+))?(?::\d+)?$")


def parse_local_target(raw_ref):
    """解析 file:// URI、本地路径与 #L10-L20 / :10:5 行号锚点。"""
    raw = str(raw_ref or "").strip()
    if not raw:
        return {"raw": "", "clean_path": "", "line_start": 0, "line_end": 0}

    path_part = raw
    line_start = 0
    line_end = 0
    if "#" in path_part:
        p_head, frag = path_part.split("#", 1)
        frag_dec = unquote(frag).strip()
        m_frag = _LINE_FRAG_RE.match(frag_dec)
        if m_frag:
            line_start = int(m_frag.group(1) or 0)
            line_end = int(m_frag.group(2) or line_start or 0)
        path_part = p_head

    is_file_uri = bool(re.match(r"^file://", path_part, re.I))
    if is_file_uri:
        path_part = re.sub(r"^file://(?:localhost)?", "", path_part, count=1, flags=re.I)

    clean = unquote(path_part).strip()
    # Normalize file:///D:/... or /d:/... -> D:/... on Windows
    if re.match(r"^/[A-Za-z]:[/\\]", clean):
        clean = clean[1:]

    # Parse trailing :line[:col] or :start-end[:col] (never split Windows drive colon C:)
    m_col = _COLON_LINE_RE.match(clean)
    if m_col:
        prefix = m_col.group(1)
        if prefix and not (len(prefix) == 1 and prefix.isalpha()):
            clean = prefix
            if line_start <= 0:
                line_start = int(m_col.group(2) or 0)
                line_end = int(m_col.group(3) or line_start or 0)

    if clean.startswith("~/") or clean.startswith("~\\"):
        clean = os.path.expanduser(clean)

    return {
        "raw": raw,
        "clean_path": clean,
        "line_start": line_start,
        "line_end": line_end,
    }


def _is_within_root(real_target, real_root):
    if not real_target or not real_root:
        return False
    try:
        nr = os.path.normcase(os.path.realpath(real_root))
        nt = os.path.normcase(os.path.realpath(real_target))
        return os.path.commonpath([nr, nt]) == nr
    except ValueError:
        return False


def _is_sensitive_path(real_target):
    base = os.path.basename(real_target).lower()
    if base in SENSITIVE_BASENAMES:
        return True
    if base.startswith(".env.") and base not in SENSITIVE_ENV_ALLOW:
        return True
    ext = os.path.splitext(base)[1].lower()
    if ext in SENSITIVE_EXTS:
        return True
    parts = [p.lower() for p in re.split(r"[\\/]+", real_target) if p]
    if any(seg in SENSITIVE_SEGMENTS for seg in parts):
        return True
    return False


def _is_temp_authorized(real_target, temp_roots):
    ext = os.path.splitext(real_target)[1].lower()
    for tr in temp_roots or ():
        if not tr:
            continue
        real_tr = os.path.realpath(tr)
        if not _is_within_root(real_target, real_tr):
            continue
        rel = os.path.relpath(real_target, real_tr).replace("\\", "/")
        top_seg = rel.split("/", 1)[0] if rel and rel != "." else ""
        if top_seg and TEMP_TOOL_DIR_RE.match(top_seg):
            return True
        if ext in TEMP_SAFE_PREVIEW_EXTS:
            return True
    return False


def _is_authorized_target(real_target, norm_allowed, norm_temp):
    for root in norm_allowed:
        if _is_within_root(real_target, root):
            return True
    return _is_temp_authorized(real_target, norm_temp)


def resolve_local_file(raw_ref, *, ws="", base_path="", allowed_roots=(), temp_roots=(), brain_roots=()):
    """严格白名单解析本地文件链接，返回文件元信息或抛出 PermissionError / FileNotFoundError。"""
    parsed = parse_local_target(raw_ref)
    clean = parsed["clean_path"]
    if not clean:
        raise FileNotFoundError("EMPTY_PATH")

    norm_allowed = [os.path.realpath(r) for r in (allowed_roots or ()) if r]
    norm_temp = [os.path.realpath(t) for t in (temp_roots or ()) if t]

    real_ws = ""
    if ws:
        cand_ws = os.path.realpath(ws)
        if os.path.isdir(cand_ws) and _is_authorized_target(cand_ws, norm_allowed, norm_temp):
            real_ws = cand_ws

    base_dir = ""
    if base_path:
        b_parsed = parse_local_target(base_path)["clean_path"]
        if b_parsed:
            real_b = os.path.realpath(b_parsed)
            if os.path.isfile(real_b) and _is_authorized_target(real_b, norm_allowed, norm_temp):
                base_dir = os.path.dirname(real_b)
            elif os.path.isdir(real_b) and _is_authorized_target(real_b, norm_allowed, norm_temp):
                base_dir = real_b

    candidates = []
    seen_cands = set()

    def _add_cand(p):
        rp = os.path.realpath(p)
        k = os.path.normcase(rp)
        if k not in seen_cands:
            seen_cands.add(k)
            candidates.append(rp)

    is_win_drive = bool(re.match(r"^[A-Za-z]:[/\\]", clean))
    is_abs = os.path.isabs(clean) or is_win_drive or clean.startswith("\\\\")
    if is_abs:
        _add_cand(clean)
        # Support markdown links written like /docs/foo.md when ws is known
        if clean.startswith("/") and not is_win_drive and real_ws:
            _add_cand(os.path.join(real_ws, clean.lstrip("/")))
    else:
        rel = clean.lstrip("./\\")
        if base_dir:
            _add_cand(os.path.join(base_dir, rel))
        if real_ws:
            _add_cand(os.path.join(real_ws, rel))
        for br in (brain_roots or ()):
            if br and os.path.isdir(br):
                _add_cand(os.path.join(br, rel))
        if not base_dir and not real_ws and not brain_roots:
            raise PermissionError("SANDBOX_DENIED")

    authorized = [c for c in candidates if _is_authorized_target(c, norm_allowed, norm_temp)]
    if not authorized:
        raise PermissionError("SANDBOX_DENIED")

    for c in authorized:
        if _is_sensitive_path(c):
            raise PermissionError("SENSITIVE_DENIED")

    target = next((c for c in authorized if os.path.isfile(c)), None)
    if not target:
        raise FileNotFoundError("FILE_NOT_FOUND")

    st = os.stat(target)
    mime = guess_rich_mime(target)
    kind = classify_file_kind(target, mime)
    in_ws = bool(real_ws and _is_within_root(target, real_ws))
    rel_path = os.path.relpath(target, real_ws).replace("\\", "/") if in_ws else ""

    return {
        "abs_path": target,
        "name": os.path.basename(target),
        "rel_path": rel_path,
        "in_workspace": in_ws,
        "ext": os.path.splitext(target)[1].lower(),
        "mime": mime,
        "kind": kind,
        "size": int(st.st_size),
        "mtime": int(st.st_mtime * 1000),
        "line_start": parsed["line_start"],
        "line_end": parsed["line_end"],
    }


def _read_windowed_lines(abs_path, line_start, line_end, max_bytes=LOCAL_PREVIEW_MAX_BYTES):
    win_start = max(1, line_start - 150)
    win_end = max(line_start + 450, (line_end or line_start) + 150)
    kept = []
    byte_budget = 0
    total_lines = 0
    full = False
    clipped = False
    with open(abs_path, "r", encoding="utf-8", errors="replace") as f:
        for idx, line in enumerate(f, 1):
            total_lines = idx
            if not full and win_start <= idx <= win_end:
                clean_ln = line.rstrip("\r\n")
                enc_len = len(clean_ln.encode("utf-8", errors="replace")) + 1
                # Keep the requested line even when earlier lines fill the budget.
                # Never skip an oversized line and number the rest as if contiguous.
                if idx <= line_start:
                    while kept and byte_budget + enc_len > max_bytes:
                        byte_budget -= len(kept.pop(0).encode("utf-8")) + 1
                        win_start += 1
                if idx < line_start and enc_len > max_bytes:
                    # This long line precedes the requested one. Start after it.
                    win_start = idx + 1
                    continue
                if byte_budget + enc_len <= max_bytes:
                    kept.append(clean_ln)
                    byte_budget += enc_len
                else:
                    if not kept:
                        kept.append(clean_ln.encode("utf-8")[:max_bytes].decode("utf-8", "ignore"))
                        clipped = True
                    full = True
    return "\n".join(kept), win_start, total_lines, clipped


def inspect_local_file(raw_ref, *, ws="", base_path="", allowed_roots=(), temp_roots=(), brain_roots=()):
    """检查本地文件元数据并在安全体积内返回文本预览或精确行窗切片。"""
    meta = resolve_local_file(
        raw_ref,
        ws=ws,
        base_path=base_path,
        allowed_roots=allowed_roots,
        temp_roots=temp_roots,
        brain_roots=brain_roots,
    )
    kind = meta["kind"]
    size = meta["size"]
    abs_path = meta["abs_path"]
    line_start = meta["line_start"]
    line_end = meta["line_end"]

    binary = kind in ("image", "video", "audio", "pdf", "binary")
    truncated = False
    window_start_line = 1
    clipped = False
    total_lines = 0
    content = ""

    if not binary:
        with open(abs_path, "rb") as f:
            head = f.read(LOCAL_PREVIEW_MAX_BYTES + 1)
        if b"\x00" in head[:4096]:
            binary = True
            kind = "binary"
        elif len(head) <= LOCAL_PREVIEW_MAX_BYTES:
            content = head.decode("utf-8", errors="replace")
            total_lines = content.count("\n") + (1 if content else 0)
        else:
            truncated = True
            if size <= LOCAL_WINDOW_SCAN_MAX_BYTES:
                content, window_start_line, total_lines, clipped = _read_windowed_lines(
                    abs_path, max(1, line_start), line_end, max_bytes=LOCAL_PREVIEW_MAX_BYTES
                )
            else:
                preview = head[:LOCAL_PREVIEW_MAX_BYTES].decode("utf-8", errors="replace")
                content = "\n".join(preview.split("\n", 451)[:451])
                total_lines = content.count("\n") + (1 if content else 0)

    return {
        "ok": True,
        "name": meta["name"],
        "absPath": abs_path.replace("\\", "/"),
        "relPath": meta["rel_path"],
        "inWorkspace": meta["in_workspace"],
        "kind": kind,
        "ext": meta["ext"],
        "mime": meta["mime"],
        "size": size,
        "mtime": meta["mtime"],
        "binary": binary,
        "truncated": truncated,
        "totalLines": total_lines,
        "windowStartLine": window_start_line,
        "windowClipped": clipped,
        "windowPaging": truncated and size <= LOCAL_WINDOW_SCAN_MAX_BYTES,
        "content": content,
        "lineStart": line_start,
        "lineEnd": line_end,
    }
