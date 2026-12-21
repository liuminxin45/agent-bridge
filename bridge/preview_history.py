"""Recover a raster image already returned to this thread, never read the linked path."""
import base64
import json
import os
import re
from functools import lru_cache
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


@lru_cache(maxsize=4)
def lookup(rollout, stamp, cid, target):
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
