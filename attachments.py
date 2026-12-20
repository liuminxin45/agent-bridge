#!/usr/bin/env python3
"""附件管理与多模态提示词构造（图片 + 任意文档/文本附件）。

存储位置：data/uploads/<YYYY-MM>/<aid>_<safe_name>，索引 data/uploads/index.json，
消息关联 sidecar：data/msg_attachments.json（用于历史记录展示缩略图/文件标签）。
"""

import base64
import datetime as dt
import email.parser
import email.policy
import json
import mimetypes
import os
import re
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
INDEX_PATH = os.path.join(UPLOADS_DIR, "index.json")
MSG_ATT_PATH = os.path.join(DATA_DIR, "msg_attachments.json")

MAX_FILE_BYTES = 25 * 1024 * 1024   # 25 MB 单文件上限
MAX_CHUNK_BYTES = 512 * 1024
UPLOAD_TTL = 24 * 3600
MAX_PARTIAL_UPLOADS = 32
MAX_UPLOAD_RECEIPTS = 2048
MAX_IMAGE_INLINE_BYTES = 15 * 1024 * 1024
MAX_AGY_TEXT_EXCERPT = 64 * 1024
MAX_CLI_TEXT_EXCERPT = 16 * 1024
PRUNE_DAYS = 30

IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".log", ".json", ".jsonl", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".csv", ".tsv", ".xml", ".html", ".htm", ".css", ".scss",
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".py", ".go", ".rs", ".java", ".c",
    ".cc", ".cpp", ".h", ".hpp", ".cs", ".rb", ".php", ".sh", ".bash", ".zsh", ".ps1",
    ".bat", ".cmd", ".sql", ".env", ".gitignore", ".diff", ".patch", ".svg",
}

_lock = threading.RLock()
_last_prune_ts = 0.0


def _ensure_dirs():
    os.makedirs(UPLOADS_DIR, exist_ok=True)


def _jload(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _jsave(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _sanitize_name(name):
    base = os.path.basename(str(name or "file").replace("\\", "/")).strip()
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
    if not base:
        base = "file"
    if len(base) > 120:
        stem, ext = os.path.splitext(base)
        base = stem[: 120 - len(ext)] + ext
    return base


def _detect_mime(name, mime):
    m = (mime or "").split(";")[0].strip().lower()
    if m == "image/jpg":
        m = "image/jpeg"
    if not m or m == "application/octet-stream":
        guessed, _ = mimetypes.guess_type(name)
        if guessed:
            m = guessed.lower()
    return m or "application/octet-stream"


def _is_text_like(name, mime, raw_bytes=None):
    ext = os.path.splitext(name)[1].lower()
    if ext in TEXT_EXTS:
        return True
    if mime.startswith("text/") or mime in (
        "application/json", "application/xml", "application/javascript",
        "application/x-javascript", "application/typescript", "application/x-sh",
    ):
        return True
    if raw_bytes is not None and b"\x00" not in raw_bytes[:4096]:
        try:
            raw_bytes[:4096].decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
    return False


def _prune_old_unlocked():
    global _last_prune_ts
    now = time.time()
    if now - _last_prune_ts < 3600:
        return
    _last_prune_ts = now
    cutoff = now - PRUNE_DAYS * 86400
    idx = _jload(INDEX_PATH, {})
    changed = False
    for aid in list(idx.keys()):
        meta = idx[aid]
        if (meta.get("created_ts") or now) < cutoff:
            p = os.path.join(HERE, meta.get("rel_path", ""))
            try:
                if os.path.exists(p):
                    os.remove(p)
            except OSError:
                pass
            idx.pop(aid, None)
            changed = True
    if changed:
        _jsave(INDEX_PATH, idx)


def save_attachment(name, mime, raw_bytes, *, _aid=None):
    """校验并落盘单个附件，返回元数据字典。"""
    if not isinstance(raw_bytes, (bytes, bytearray)):
        raise ValueError("附件数据必须是字节流")
    raw_bytes = bytes(raw_bytes)
    if not raw_bytes:
        raise ValueError("附件内容为空")
    if len(raw_bytes) > MAX_FILE_BYTES:
        raise ValueError(f"附件超过上限（最大 {MAX_FILE_BYTES // (1024 * 1024)} MB）")

    safe = _sanitize_name(name)
    norm_mime = _detect_mime(safe, mime)
    is_image = norm_mime in IMAGE_MIMES
    is_text = (not is_image) and _is_text_like(safe, norm_mime, raw_bytes)

    aid = _aid or "att_" + uuid.uuid4().hex[:16]
    if not re.fullmatch(r"att_[a-f0-9]{16}", aid):
        raise ValueError("附件编号无效")
    ym = dt.datetime.now().strftime("%Y-%m")
    rel_dir = os.path.join("data", "uploads", ym)
    abs_dir = os.path.join(HERE, rel_dir)
    os.makedirs(abs_dir, exist_ok=True)
    disk_name = f"{aid}_{safe}"
    rel_path = os.path.join(rel_dir, disk_name)
    abs_path = os.path.join(HERE, rel_path)
    with open(abs_path, "wb") as f:
        f.write(raw_bytes)

    meta = {
        "id": aid,
        "name": safe,
        "mime": norm_mime,
        "size": len(raw_bytes),
        "is_image": is_image,
        "is_text": is_text,
        "rel_path": rel_path.replace("\\", "/"),
        "path": abs_path,
        "url": f"/api/attachments/{aid}",
        "created_ts": int(time.time()),
    }
    with _lock:
        _ensure_dirs()
        _prune_old_unlocked()
        idx = _jload(INDEX_PATH, {})
        idx[aid] = meta
        _jsave(INDEX_PATH, idx)
    return dict(meta)


def get_attachment(aid):
    """按 ID 查找附件，返回 (meta, abs_path) 或 (None, None)。"""
    if not aid or not re.fullmatch(r"att_[a-f0-9]{16}", str(aid)):
        return None, None
    with _lock:
        idx = _jload(INDEX_PATH, {})
        meta = idx.get(aid)
    if not meta:
        return None, None
    abs_path = os.path.realpath(os.path.join(HERE, meta.get("rel_path", "")))
    uploads_root = os.path.realpath(UPLOADS_DIR)
    try:
        if os.path.commonpath([uploads_root, abs_path]) != uploads_root:
            return None, None
    except ValueError:
        return None, None
    if not os.path.isfile(abs_path):
        return None, None
    out = dict(meta)
    out["path"] = abs_path
    return out, abs_path


class UploadError(ValueError):
    def __init__(self, status, message, progress=None):
        super().__init__(message)
        self.status = status
        self.reply = {**(progress or {}), "ok": False, "error": message}


def import_to_workspace(workspace, request):
    """Copy one verified attachment after explicit confirmation. Never overwrite."""
    from workspace_fs import _is_sensitive_path
    import shutil

    if not workspace or request.get("confirmed") is not True or not os.path.isabs(workspace):
        raise UploadError(403, "未确认会话的工作区")
    root = Path(workspace).resolve(strict=True)
    if (not root.is_dir() or root == root.parent or not os.path.isabs(request.get("ws") or "")
            or root != Path(request["ws"]).resolve()):
        raise UploadError(403, "会话工作区已变化，请重新选择")
    meta, src = get_attachment(request.get("attachmentId"))
    if not meta:
        raise UploadError(404, "附件已失效，请重新上传")
    name = meta["name"]
    reserved = os.path.isreserved(name) if hasattr(os.path, 'isreserved') else Path(name).is_reserved()
    if (name != request.get("name") or name != _sanitize_name(name) or name.startswith(".")
            or reserved or _is_sensitive_path(str(root / name))):
        raise UploadError(400, "请检查文件名或敏感内容")
    if request.get("copy") is True:
        name = f"{Path(name).stem} ({meta['id'][-8:]}){Path(name).suffix}"

    # Keep imports out of executable search/config paths and disallow redirected folders.
    folder = root / "BridgeImports"
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or folder.resolve(strict=True) != folder:
        raise UploadError(403, "导入目录不能是链接")
    target = folder / name
    try:
        with open(src, "rb") as inp, target.open("xb") as out:
            try:
                shutil.copyfileobj(inp, out)
                out.flush()
            except OSError:
                out.close()
                target.unlink(missing_ok=True)
                raise
    except FileExistsError:
        raise UploadError(409, "工作区已存在同名文件")
    return target.relative_to(root).as_posix()


def upload_uid(query):
    values = query.get("uid", [])
    if len(values) != 1 or not re.fullmatch(r"[0-9a-f]{32}", values[0]):
        raise UploadError(400, "上传编号无效")
    return values[0]


def upload_params(query, length):
    uid = upload_uid(query)
    if any(len(v) != 1 for v in query.values()):
        raise UploadError(400, "上传参数重复")
    offset, total = (query.get(k, [""])[0] for k in ("offset", "total"))
    if not all(re.fullmatch(r"[0-9]{1,12}", v) for v in (offset, total)):
        raise UploadError(400, "缺少或无效的上传位置")
    offset, total = int(offset), int(total)
    if total > MAX_FILE_BYTES or length > MAX_CHUNK_BYTES:
        raise UploadError(413, "单个附件最多 25 MB，每块最多 512 KB")
    if length <= 0 or offset + length > total:
        raise UploadError(400, "上传分块长度无效")
    name = query.get("name", [""])[0]
    mime = query.get("mime", [""])[0]
    if not offset and (not name.strip() or not mime):
        raise UploadError(400, "首块缺少文件名或类型")
    if len(name) > 255 or re.search(r"[\x00-\x1f\x7f]", name):
        raise UploadError(400, "文件名无效")
    if len(mime) > 127 or (mime and not re.fullmatch(r"[\w.+!#$&^~-]+/[\w.+!#$&^~-]+", mime, re.ASCII)):
        raise UploadError(400, "文件类型无效")
    return uid, offset, total, _sanitize_name(name) if name else "", mime.lower()


def _pending_dir():
    return Path(UPLOADS_DIR) / ".agent-bridge-pending"


def prune_uploads(*, reserve=False):
    """Expire abandoned files and receipts, including interrupted atomic writes."""
    with _lock:
        directory = _pending_dir()
        if not directory.is_dir():
            return
        now = time.time()
        pending, receipts = [], []
        # Visit each .json before its .part, whose eviction also removes it.
        for path in sorted(directory.iterdir()):
            if not re.fullmatch(r"[0-9a-f]{32}\.(?:json(?:\.tmp)?|part)", path.name):
                continue
            if path.suffix == ".json" and path.with_suffix(".part").exists():
                continue  # Active uploads age by last data, not creation time.
            modified = path.stat().st_mtime
            if now - modified > UPLOAD_TTL:
                path.unlink()
                if path.suffix == ".part":
                    path.with_suffix(".json").unlink(missing_ok=True)
            elif path.suffix == ".part":
                pending.append((modified, path))
            elif path.suffix == ".json":
                receipts.append((modified, path))
        if not reserve:
            return
        # Under pressure, evict the oldest idle entry, never an active transfer.
        for group, limit in ((pending, MAX_PARTIAL_UPLOADS), (receipts, MAX_UPLOAD_RECEIPTS)):
            if len(group) >= limit:
                modified, victim = min(group)
                if now - modified < 120:
                    raise UploadError(429, "暂存上传过多，请稍后重试")
                victim.unlink()
                if victim.suffix == ".part":
                    victim.with_suffix(".json").unlink(missing_ok=True)


def resume_upload(uid, offset=0, total=0, name="", mime="", data=None):
    """Query a receipt or commit one socket read. Never hold the lock during network I/O."""
    if not re.fullmatch(r"[0-9a-f]{32}", uid):
        raise UploadError(400, "上传编号无效")
    receipt = _pending_dir() / (uid + ".json")
    part = receipt.with_suffix(".part")
    with _lock:
        try:
            with receipt.open(encoding="utf-8") as f:
                info = json.load(f)
        except FileNotFoundError:
            info = None
        except ValueError:
            raise UploadError(503, "上传记录暂不可用")
        meta = None
        if info:
            current = part if part.exists() else receipt
            if time.time() - current.stat().st_mtime > UPLOAD_TTL:
                info = None
            elif current == receipt:
                meta, _ = get_attachment(info["aid"])
                if not meta:  # Interrupted between creating the receipt and part.
                    info = None
        if not info:
            missing = {"ok": True, "found": False}
            if data is None:
                return missing
            if offset:
                raise UploadError(409, "上传记录不存在，请从头上传", missing)
            receipt.parent.mkdir(parents=True, exist_ok=True)
            prune_uploads(reserve=True)
            # Reserve the final ID before the first write. A restart between indexing
            # the attachment and removing the partial file must not make a second ID.
            info = {"total": total, "name": name, "mime": mime, "aid": "att_" + uuid.uuid4().hex[:16]}
            _jsave(str(receipt), info)
            part.write_bytes(b"")

        size = info["total"]
        received = size if meta else part.stat().st_size
        progress = {"ok": True, "found": True, "received": received, "total": size, "stage": "receiving"}
        if data is not None:
            if total != size or (name and name != info["name"]) or (mime and mime != info["mime"]):
                raise UploadError(409, "文件信息与上传记录不符", progress)
            if received < size:
                if offset != received:
                    raise UploadError(409, "上传位置已改变", progress)
                with part.open("ab") as out:
                    out.write(data)
                received += len(data)
                progress["received"] = received

        if received == size:
            if not meta:
                meta, _ = get_attachment(info["aid"])
            if not meta:
                meta = save_attachment(info["name"], info["mime"], part.read_bytes(), _aid=info["aid"])
            if part.exists():
                receipt.touch()
                part.unlink()
            progress.update(stage="done", files=[meta])
        return progress


def _parse_multipart_legacy(content_type, raw_bytes):
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(header + raw_bytes)
    if not msg.is_multipart():
        raise ValueError("无效的 multipart 请求体")
    files = []
    for part in msg.iter_parts():
        disp = part.get("Content-Disposition", "")
        if "form-data" not in disp:
            continue
        filename = part.get_filename()
        if not filename:
            continue
        payload = part.get_payload(decode=True) or b""
        ctype = part.get_content_type() or "application/octet-stream"
        files.append((filename, ctype, payload))
    return files


def _extract_disp_filename(disp_val):
    if not disp_val or "form-data" not in disp_val.lower():
        return ""
    m_star = re.search(r"filename\*\s*=\s*([^;]+)", disp_val, re.I)
    if m_star:
        raw_star = m_star.group(1).strip().strip('"')
        if "''" in raw_star:
            enc_charset, _, enc_val = raw_star.partition("''")
            try:
                return unquote(enc_val, encoding=(enc_charset.strip() or "utf-8"), errors="replace")
            except Exception:
                return unquote(enc_val)
        return unquote(raw_star)
    m_q = re.search(r'filename\s*=\s*"((?:\\.|[^"\\])*)"', disp_val, re.I)
    if m_q:
        return m_q.group(1).replace('\\"', '"').replace("\\\\", "\\")
    m_u = re.search(r"filename\s*=\s*([^;\r\n]+)", disp_val, re.I)
    if m_u:
        return m_u.group(1).strip().strip('"')
    return ""


def parse_multipart(content_type, raw_bytes):
    """快速二进制 multipart/form-data 解析（遇非 identity 编码自动回退 BytesParser）。返回 [(filename, mime, bytes), ...]。"""
    if not content_type or "multipart/form-data" not in content_type.lower():
        raise ValueError("Content-Type 必须为 multipart/form-data")
    m_b = re.search(r'boundary\s*=\s*(?:"([^"]+)"|([^;\s]+))', content_type, re.I)
    boundary = (m_b.group(1) or m_b.group(2)) if m_b else ""
    if not boundary:
        return _parse_multipart_legacy(content_type, raw_bytes)

    delim = b"--" + boundary.encode("latin-1", "replace")
    delim_len = len(delim)
    n_total = len(raw_bytes)
    pos = raw_bytes.find(delim)
    if pos < 0:
        return _parse_multipart_legacy(content_type, raw_bytes)

    files = []
    saw_end = False
    while pos >= 0:
        after = pos + delim_len
        if raw_bytes[after:after + 2] == b"--":
            saw_end = True
            break
        if raw_bytes[after:after + 2] == b"\r\n":
            hdr_start = after + 2
        elif raw_bytes[after:after + 1] == b"\n":
            hdr_start = after + 1
        elif after >= n_total:
            break
        else:
            pos = raw_bytes.find(delim, after)
            continue

        next_pos = raw_bytes.find(delim, hdr_start)
        if next_pos < 0:
            break

        sep_len = 4
        sep_idx = raw_bytes.find(b"\r\n\r\n", hdr_start, next_pos)
        if sep_idx < 0:
            sep_len = 2
            sep_idx = raw_bytes.find(b"\n\n", hdr_start, next_pos)
        if sep_idx < 0 or (sep_idx - hdr_start) > 16384:
            return _parse_multipart_legacy(content_type, raw_bytes)

        head_bytes = raw_bytes[hdr_start:sep_idx]
        body_start = sep_idx + sep_len
        body_end = next_pos
        if body_end - 2 >= body_start and raw_bytes[body_end - 2:body_end] == b"\r\n":
            body_end -= 2
        elif body_end - 1 >= body_start and raw_bytes[body_end - 1:body_end] == b"\n":
            body_end -= 1

        raw_lines = head_bytes.decode("utf-8", errors="replace").splitlines()
        hdrs = {}
        last_k = ""
        for ln in raw_lines:
            if (ln.startswith(" ") or ln.startswith("\t")) and last_k:
                hdrs[last_k] = hdrs[last_k] + " " + ln.strip()
            elif ":" in ln:
                k, _, v = ln.partition(":")
                last_k = k.strip().lower()
                hdrs[last_k] = v.strip()

        cte = hdrs.get("content-transfer-encoding", "").strip().lower()
        if cte and cte not in ("7bit", "8bit", "binary"):
            return _parse_multipart_legacy(content_type, raw_bytes)

        filename = _extract_disp_filename(hdrs.get("content-disposition", ""))
        if filename:
            ct = hdrs.get("content-type", "").split(";", 1)[0].strip().lower() or "application/octet-stream"
            files.append((filename, ct, raw_bytes[body_start:body_end]))

        pos = next_pos

    if not saw_end and not files:
        return _parse_multipart_legacy(content_type, raw_bytes)
    return files


def parse_json_uploads(data):
    """解析 JSON base64 附件上传：{name, mime, data_b64} 或 {files:[...]}。"""
    items = data.get("files") if isinstance(data.get("files"), list) else [data]
    out = []
    for it in items:
        if not isinstance(it, dict):
            continue
        b64 = str(it.get("data_b64") or "")
        if not b64:
            continue
        if b64.startswith("data:") and "," in b64:
            head, b64 = b64.split(",", 1)
            if not it.get("mime") and ";" in head:
                it["mime"] = head[5:].split(";", 1)[0]
        raw = base64.b64decode(b64, validate=True)
        out.append((it.get("name") or "file", it.get("mime") or "", raw))
    return out


def _compact_meta(meta):
    return {
        "id": meta["id"],
        "name": meta["name"],
        "mime": meta["mime"],
        "size": meta["size"],
        "is_image": bool(meta.get("is_image")),
        "url": meta["url"],
    }


def record_msg_attachments(cid, text, att_metas):
    """记录会话消息附带的附件元数据，供历史记录显示图片缩略图/文件标签。"""
    if not cid or not att_metas:
        return
    rec = {
        "ts": int(time.time() * 1000),
        "text_prefix": re.sub(r"\s+", " ", str(text or "")).strip()[:120],
        "attachments": [_compact_meta(m) for m in att_metas],
    }
    with _lock:
        db = _jload(MSG_ATT_PATH, {})
        arr = db.setdefault(cid, [])
        arr.append(rec)
        if len(arr) > 80:
            db[cid] = arr[-80:]
        _jsave(MSG_ATT_PATH, db)


def get_msg_attachments(cid):
    if not cid:
        return []
    with _lock:
        db = _jload(MSG_ATT_PATH, {})
        return list(db.get(cid) or [])


def _resolve_ids(attachment_ids):
    resolved = []
    for aid in (attachment_ids or []):
        if isinstance(aid, dict):
            aid = aid.get("id", "")
        meta, path = get_attachment(str(aid or "").strip())
        if meta and path:
            resolved.append((meta, path))
    return resolved


def _read_text_excerpt(path, limit):
    try:
        with open(path, "rb") as f:
            raw = f.read(limit + 1)
        truncated = len(raw) > limit
        txt = raw[:limit].decode("utf-8", errors="replace")
        return txt, truncated
    except Exception:
        return "", False


def _fmt_size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def build_agy_prompt_blocks(text, attachment_ids):
    """为官方 `agy acp` session/prompt 构造多模态内容块列表，返回 (blocks, metas)。"""
    items = _resolve_ids(attachment_ids)
    metas = [m for m, _ in items]
    clean_text = str(text or "").strip()
    blocks = []

    manifest_lines = []
    extra_text_blocks = []
    image_blocks = []

    for m, p in items:
        manifest_lines.append(f"- {m['name']} ({m['mime']}, {_fmt_size(m['size'])}) -> `{p}`")
        if m.get("is_image") and m["size"] <= MAX_IMAGE_INLINE_BYTES:
            try:
                with open(p, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode("ascii")
                image_blocks.append({"type": "image", "data": b64, "mimeType": m["mime"]})
            except Exception:
                pass
        elif m.get("is_text"):
            excerpt, trunc = _read_text_excerpt(p, MAX_AGY_TEXT_EXCERPT)
            if excerpt.strip():
                note = "（内容已截断，完整内容请读取上方路径）" if trunc else ""
                extra_text_blocks.append({
                    "type": "text",
                    "text": f"[附件文件内容: {m['name']}{note}]\n```\n{excerpt}\n```",
                })

    if not clean_text and items:
        clean_text = "请查看以下附件并结合上下文处理。"
    if manifest_lines:
        manifest = "\n".join(manifest_lines)
        main_text = f"{clean_text}\n\n[附件列表]\n{manifest}" if clean_text else f"[附件列表]\n{manifest}"
    else:
        main_text = clean_text

    if main_text:
        blocks.append({"type": "text", "text": main_text})
    blocks.extend(extra_text_blocks)
    blocks.extend(image_blocks)
    return blocks, metas


def build_text_with_attachments(text, attachment_ids):
    """为 Codex / WorkBuddy 构造带附件路径与轻量文本摘录的提示词，返回 (augmented_text, metas)。"""
    items = _resolve_ids(attachment_ids)
    metas = [m for m, _ in items]
    clean_text = str(text or "").strip()
    if not items:
        return clean_text, metas

    if not clean_text:
        clean_text = "请查看以下附件文件并处理。"

    lines = ["[附件列表]"]
    excerpts = []
    for m, p in items:
        kind = "图片" if m.get("is_image") else "文件"
        lines.append(f"- [{kind}] {m['name']} ({m['mime']}, {_fmt_size(m['size'])}) -> {p}")
        if m.get("is_text"):
            excerpt, trunc = _read_text_excerpt(p, MAX_CLI_TEXT_EXCERPT)
            if excerpt.strip():
                note = "（已截断，完整见上方路径）" if trunc else ""
                excerpts.append(f"[附件预览: {m['name']}{note}]\n```\n{excerpt}\n```")

    parts = [clean_text, "\n".join(lines), *excerpts]
    return "\n\n".join(p for p in parts if p), metas


_ATT_MANIFEST_BLOCK_RE = re.compile(
    r"(?:^|\r?\n)[ \t]*\[附件列表\][ \t]*\r?\n"
    r"((?:-[ \t]+(?:\[(?:图片|文件)\][ \t]+)?[^\r\n]+?[ \t]+\([^)\r\n]+?,[ \t]*[0-9]+(?:\.[0-9]+)?[ \t]*(?:B|KB|MB)\)[ \t]*->[ \t]*`?[^\r\n`]+?`?[ \t]*(?:\r?\n|$))+)"
)
_ATT_MANIFEST_LINE_RE = re.compile(
    r"^-[ \t]+(?:\[(?:图片|文件)\][ \t]+)?([^\r\n]+?)[ \t]+\(([^)\r\n]+?),[ \t]*([0-9]+(?:\.[0-9]+)?[ \t]*(?:B|KB|MB))\)[ \t]*->[ \t]*`?([^\r\n`]+?)`?[ \t]*$"
)
_ATT_EXCERPT_BLOCK_RE = re.compile(
    r"(?:^|\r?\n)\[附件(?:文件内容|预览):[ \t][^\r\n]+\]\r?\n```[^\r\n]*\r?\n[\s\S]*?\r?\n```[ \t]*(?=\r?\n|$)"
)
_ATT_ONLY_PLACEHOLDERS = {
    "请查看以下附件并结合上下文处理。",
    "请查看以下附件文件并处理。",
}


def _parse_size_str(size_str):
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB)\s*$", str(size_str or ""), re.I)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "KB":
        return int(round(val * 1024))
    if unit == "MB":
        return int(round(val * 1024 * 1024))
    return int(round(val))


def strip_prompt_attachment_scaffolding(text, existing_atts=None):
    """Strip AI-only `[附件列表]` & excerpt blocks from user message display text, recovering missing chips."""
    raw = str(text or "")
    if not raw or ("[附件列表]" not in raw and "[附件文件内容:" not in raw and "[附件预览:" not in raw and raw.strip() not in _ATT_ONLY_PLACEHOLDERS):
        return raw, []

    existing_ids = set()
    existing_sigs = set()
    for a in (existing_atts or []):
        if not isinstance(a, dict):
            continue
        if a.get("id"):
            existing_ids.add(str(a["id"]))
        if a.get("name"):
            existing_sigs.add((str(a.get("name") or ""), str(a.get("mime") or "").lower()))

    recovered = []
    rec_seen = set()

    def _on_manifest_block(match):
        block_lines = match.group(1).splitlines()
        for ln in block_lines:
            ml = _ATT_MANIFEST_LINE_RE.match(ln.strip())
            if not ml:
                continue
            name = ml.group(1).strip()
            mime = _detect_mime(name, ml.group(2).strip())
            size_b = _parse_size_str(ml.group(3))
            raw_path = ml.group(4).strip()
            m_aid = re.search(r"(?<![A-Za-z0-9_])(att_[a-f0-9]{16})(?=[_./\\]|$)", raw_path)
            aid = m_aid.group(1) if m_aid else ""

            att_obj = None
            if aid:
                if aid in existing_ids or aid in rec_seen:
                    continue
                meta, _ = get_attachment(aid)
                if meta:
                    att_obj = _compact_meta(meta)
            if att_obj is None:
                sig = (name, mime.lower())
                if (aid and aid in existing_ids) or sig in existing_sigs:
                    continue
                att_obj = {
                    "name": name,
                    "mime": mime,
                    "size": size_b,
                    "is_image": mime in IMAGE_MIMES,
                    "rawPath": raw_path,
                }
                if aid:
                    att_obj["id"] = aid
                if os.path.isfile(raw_path):
                    att_obj["url"] = "/api/local-file?path=" + quote(raw_path, safe="") + "&mode=raw"

            dedup_k = att_obj.get("id") or att_obj.get("url") or att_obj.get("rawPath") or f"{name}|{size_b}"
            if dedup_k not in rec_seen:
                rec_seen.add(dedup_k)
                recovered.append(att_obj)
        return "\n"

    cleaned = _ATT_MANIFEST_BLOCK_RE.sub(_on_manifest_block, raw)
    cleaned = _ATT_EXCERPT_BLOCK_RE.sub("\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()

    if (existing_atts or recovered) and cleaned in _ATT_ONLY_PLACEHOLDERS:
        cleaned = ""
    return cleaned, recovered


def attach_sidecar_to_msgs(cid, msgs):
    """把本地记录的附件元数据匹配回对应 user 消息，并清理面向 AI 的附件清单文本以还原整洁用户气泡。"""
    if not msgs:
        return msgs
    recs = get_msg_attachments(cid)
    user_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "user"]
    if recs:
        used = set()
        for m in user_msgs:
            ts = int(m.get("ts") or 0)
            txt = re.sub(r"\s+", " ", str(m.get("text") or "")).strip()
            best_i, best_score = -1, 1e18
            for i, rec in enumerate(recs):
                if i in used:
                    continue
                pref = rec.get("text_prefix") or ""
                if pref and pref not in txt and txt[:40] not in pref:
                    continue
                diff = abs(ts - int(rec.get("ts") or 0)) if ts else 0
                if ts and diff > 180000:
                    continue
                if diff < best_score:
                    best_score = diff
                    best_i = i
            if best_i >= 0:
                used.add(best_i)
                existing = list(m.get("attachments") or [])
                sidecar_atts = recs[best_i].get("attachments") or []
                if not existing:
                    m["attachments"] = list(sidecar_atts)
                else:
                    seen_k = {
                        (a.get("id") or a.get("url") or a.get("rawPath"))
                        for a in existing if isinstance(a, dict)
                    }
                    for a in sidecar_atts:
                        if not isinstance(a, dict):
                            continue
                        k = a.get("id") or a.get("url") or a.get("rawPath")
                        if k and k in seen_k:
                            continue
                        if k:
                            seen_k.add(k)
                        existing.append(a)
                    m["attachments"] = existing

    for m in user_msgs:
        clean_t, rec_atts = strip_prompt_attachment_scaffolding(
            m.get("text") or "",
            existing_atts=m.get("attachments"),
        )
        m["text"] = clean_t
        if rec_atts:
            existing = list(m.get("attachments") or [])
            seen_k = {
                (a.get("id") or a.get("url") or a.get("rawPath") or f"{a.get('name', '')}|{a.get('size', 0)}")
                for a in existing if isinstance(a, dict)
            }
            for a in rec_atts:
                if not isinstance(a, dict):
                    continue
                k = a.get("id") or a.get("url") or a.get("rawPath") or f"{a.get('name', '')}|{a.get('size', 0)}"
                if k in seen_k:
                    continue
                seen_k.add(k)
                existing.append(a)
            m["attachments"] = existing
    return msgs

