"""Recover tool snapshots and explicitly scoped, assistant-linked raster previews."""
import base64
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

MAGIC = {"png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff", "gif": b"GIF", "webp": b"RIFF"}


def key(path):
    if path.startswith("file:///"):
        path = unquote(urlsplit(path).path)
    return os.path.normcase(os.path.normpath(re.sub(r"^/([A-Za-z]:/)", r"\1", path)))


def decode(url):
    header, _, data = url.partition(",")
    match = re.fullmatch(r"data:image/(png|jpeg|gif|webp);base64", header)
    if not match or len(data) > 16 * 1024 * 1024:
        return
    kind = match[1]
    raw = base64.b64decode(data, validate=True)
    if raw.startswith(MAGIC[kind]) and (kind != "webp" or raw[8:12] == b"WEBP"):
        return raw, "image/" + kind


SOURCE_FILE = Path(__file__).resolve().parents[1] / "data/private/preview-sources.json"
INLINE_IMAGE = re.compile(r"!\[[^\]\n]*\]\(([^)\n]+)\)")
MAX_IMAGE = 12 * 1024 * 1024


@lru_cache(maxsize=4)
def _linked_images(rollout, stamp, cid):
    """Index exact links once per transcript revision, never tool text or user input."""
    links = set()
    matched = False
    with open(rollout, "rb") as stream:
        for line in stream:
            if b"session_meta" not in line and b"![" not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            p = record.get("payload") or {}
            if record.get("type") == "session_meta":
                if p.get("id") != cid:
                    return frozenset()
                matched = True
            if (matched and record.get("type") == "response_item" and p.get("type") == "message"
                    and p.get("role") == "assistant" and p.get("status", "completed") == "completed"):
                for part in p.get("content") or ():
                    if isinstance(part, dict) and part.get("type") == "output_text":
                        links.update(key(unquote(href)) for href in INLINE_IMAGE.findall(part.get("text") or ""))
    return frozenset(links)


def _linked_raster(rollout, stamp, cid, target):
    # Only a local administrator can configure an export directory. Neither the
    # client workspace hint nor a Markdown link alone may expand access.
    import workspace_fs as wfs
    try:
        roots = json.loads(SOURCE_FILE.read_text(encoding="utf-8-sig")).get(cid)
        if not isinstance(roots, list) or not roots or not os.path.isabs(target):
            return
        if target.startswith(("\\\\", "//")) or ":" in os.path.splitdrive(target)[1]:
            return
        if not target.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
            return
        if not any(isinstance(r, str) and os.path.isabs(r) and Path(r).parent != Path(r)
                   and Path(target).is_relative_to(Path(r)) for r in roots):
            return
        if target not in _linked_images(rollout, stamp, cid):
            return
        # Reject junctions and links, including an allowed folder replaced later.
        if key(os.path.realpath(target)) != target or wfs._is_sensitive_path(target):
            return
        meta = wfs.resolve_local_file(target, allowed_roots=roots)
        if key(meta["abs_path"]) != target:
            return
        with open(meta["abs_path"], "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_nlink != 1 or st.st_size > MAX_IMAGE:
                return
            raw = f.read(MAX_IMAGE + 1)
        if len(raw) != st.st_size:
            return
        for kind, prefix in MAGIC.items():
            if meta["mime"] == "image/" + kind and raw.startswith(prefix):
                if kind != "webp" or raw[8:12] == b"WEBP":
                    return raw, "image/" + kind
    except (OSError, ValueError, TypeError, AttributeError):
        return


def lookup(rollout, stamp, cid, target):
    return _linked_raster(rollout, stamp, cid, target) or _snapshot(rollout, stamp, cid, target)


@lru_cache(maxsize=4)
def _snapshot(rollout, stamp, cid, target):
    # The structured ImageView event and its tool result must agree in order and count.
    paths = []
    call = None
    result = None
    with open(rollout, "rb") as stream:
        for line in stream:
            if not any(k in line for k in (b'ImageView', b'tool_call', b'function_call', b'session_meta')):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            p = record.get("payload") or {}
            kind = p.get("type")
            if record.get("type") == "session_meta" and p.get("id") != cid:
                return
            if record.get("type") == "event_msg" and kind == "item_completed":
                item = p.get("item") or {}
                if item.get("type") == "ImageView" and p.get("thread_id") == cid:
                    paths.append(key(item["path"]))
            if record.get("type") != "response_item":
                continue
            if kind in ("custom_tool_call", "function_call"):
                call, paths = p.get("call_id"), []
            elif kind in ("custom_tool_call_output", "function_call_output"):
                if call and call == p.get("call_id") and target in paths:
                    images = [v["image_url"] for v in p["output"] if isinstance(v, dict) and v.get("type") == "input_image"]
                    if len(images) == len(paths) == 1:
                        result = decode(images[0])
                call, paths = None, []
    return result
