"""Select explicitly pinned routes without moving the browser or replaying writes."""

import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler


TARGET_HEADER = "X-AB-Target-Instance"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def instance_id(value):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{7,95}", value) else ""


def _origin(value):
    if not isinstance(value, str) or not value or "\\" in value or re.search(r"[\s?#]", value):
        raise ValueError("节点入口必须是 HTTP(S) 根地址")
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.port == 0
            or url.username is not None or url.path not in ("", "/")):
        raise ValueError("节点入口必须是 HTTP(S) 根地址，不能含帐号、路径或查询参数")
    return value.rstrip("/")


def cache_key(node):
    if "instanceId" in node or "candidates" in node:
        return f"{node['id']}@{instance_id(node.get('instanceId'))}"
    return node["id"]


class NodeRoutes:
    def __init__(self, request, is_self, clock=time.monotonic):
        self.request = request
        self.is_self = is_self
        self.clock = clock
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._gates = [threading.Lock() for _ in range(32)]

    def _verified(self, origin, expected):
        try:
            status, raw, _ = self.request(origin + "/api/node/identity", timeout=(1.2, 1.5))
            if status != 200 or len(raw) > 4096:
                return False
            data = json.loads(raw)
            return (isinstance(data, dict) and data.get("ok") is True and
                    data.get("bridge") == "agent-bridge" and data.get("instanceId") == expected)
        except Exception:
            return False

    def resolve(self, node, method="GET"):
        # Preserve legacy nodes exactly. A malformed opt-in never falls back
        # to a single unverified URL, even if that URL happens to be reachable.
        if "instanceId" not in node and "candidates" not in node:
            return node
        expected = instance_id(node.get("instanceId"))
        candidates = node.get("candidates", [])
        if not expected or not isinstance(candidates, list) or len(candidates) > 3:
            raise ValueError("请核对节点配置的 instanceId 和 candidates")
        origins = tuple(dict.fromkeys(_origin(value) for value in [node["url"], *candidates]))
        if any(self.is_self(url) for url in origins):
            raise ValueError("远端节点不能指向本机")
        key = (node["id"], expected, origins)
        with self._gates[hash(key) % len(self._gates)]:
            now = self.clock()
            with self._lock:
                state = self._entries.pop(key, None) or {"current": "", "until": 0, "retry": {}}
                self._entries[key] = state
                while len(self._entries) > 64:
                    self._entries.popitem(last=False)
            current = state["current"]
            if current and method in ("GET", "HEAD") and now < state["until"]:
                return dict(node, url=current)
            # Revalidate every write. Only this read-only identity probe may
            # visit multiple origins. Business requests have one destination.
            order = list(origins)
            if current and now < state["sticky"]:
                order.remove(current)
                order.insert(0, current)
            for origin in order:
                if now < state["retry"].get(origin, 0):
                    continue
                if self._verified(origin, expected):
                    if current != origin:
                        state["sticky"] = self.clock() + 45
                    state.update(current=origin, until=self.clock() + 6)
                    state["retry"].pop(origin, None)
                    return dict(node, url=origin)
                state["retry"][origin] = self.clock() + 8
            state.update(current="", until=0)
            raise ConnectionError("无法验证目标设备的可用入口，已停止转发")
