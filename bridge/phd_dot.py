"""PHD Core owns Dot's profile, model, permissions, tools and conversation epochs."""
import hashlib
import http.client
import io
import ipaddress
import json
import os
import re
import threading
import uuid
from concurrent.futures import Future
from contextlib import contextmanager
from urllib.parse import urlencode

MAIN = "dot:main"
PREFIX = "phd-main-"


def trusted_connection(peer, local):
    """The Bridge has no login. Do not expose enterprise commands on the LAN."""
    peer, local = ipaddress.ip_address(peer), ipaddress.ip_address(local)
    if peer.is_loopback or peer == local:
        return True
    return any(peer in subnet and local in subnet for subnet in (
        ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")))


class Pipe:
    def __init__(self, file):
        self.file = file

    def makefile(self, mode):
        return io.BufferedReader(self.file)


@contextmanager
def request(method, route, body=None):
    # Same local HTTP transport as PHD Electron. Never accept a pipe or URL from a client.
    descriptor = os.path.join(os.environ.get("APPDATA", ""), "phd", "runtime", "core-runtime.json")
    with open(descriptor, encoding="utf-8-sig") as f:
        path = json.load(f).get("apiSocketPath", "")
    if not re.fullmatch(r"\\\\\.\\pipe\\phd-api-[0-9a-f]+", path):
        raise OSError("PHD Core 通道不可用")
    data = json.dumps(body, ensure_ascii=False).encode() if body else b""
    header = (f"{method} /api/{route} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n"
              f"Content-Type: application/json\r\nContent-Length: {len(data)}\r\n\r\n")
    with open(path, "r+b", buffering=0) as file:
        packet = header.encode() + data
        if file.write(packet) != len(packet):
            raise OSError("PHD 请求未完整写入")
        with http.client.HTTPResponse(Pipe(file)) as response:
            response.begin()
            if response.status != 200:
                raise ValueError(f"PHD 拒绝请求（HTTP {response.status}），请在 PHD 核对")
            yield response


# A stalled Core must not block the Codex list indefinitely. Bound outstanding
# pipe reads even if the OS has not yet released a disconnected pipe.
_slots = threading.BoundedSemaphore(8)


def call(method, route, body=None):
    if not _slots.acquire(blocking=False):
        raise OSError("PHD Core 繁忙")
    result = Future()

    def read():
        try:
            with request(method, route, body) as response:
                result.set_result(json.loads(response.read()))
        except Exception as exc:
            result.set_exception(exc)
        finally:
            _slots.release()

    threading.Thread(target=read, daemon=True).start()
    return result.result(timeout=10 if method == "PATCH" else 3)


def key(profile):
    return PREFIX + hashlib.sha256(profile.encode()).hexdigest()[:24]


def identity(sid=None):
    profile = call("GET", "profile/me").get("profileId")
    if not isinstance(profile, str) or not profile or profile == "anonymous" or (sid and sid != key(profile)):
        raise ValueError("PHD 登录身份已变更，请刷新会话列表")
    return profile


def target(profile, rid):
    return dict(profileId=profile, conversationId=MAIN, requestId=rid)


def timeline(profile, limit, cursor=None):
    args = dict(profileId=profile, limit=limit)
    if cursor:
        args["beforeCursor"] = cursor
    page = call("GET", "workspace/dot-timeline?" + urlencode(args))
    if not page.get("ok") or not isinstance(page.get("items"), list):
        raise ValueError("PHD 主会话暂不可用")
    return page


class Dot:
    def __init__(self):
        self.lock = threading.RLock()
        self.active = {}
        self.notices = {}

    def turns(self):
        with self.lock:
            return [{"agent": "codex", "id": sid} for sid in self.active]

    def snapshot(self, sid=None, query=None, limit=100):
        profile = identity(sid)
        sid = key(profile)
        # The first screen and polls only need the tail. Older ranges use
        # full pages to minimize pipe round trips when walking backwards.
        history = query and any(k in query for k in ("before_idx", "around_idx", "idx"))
        size = 12 if query is None else (100 if history else max(12, min(limit, 100)))
        page = timeline(profile, size)
        items = page["items"]
        latest = items[-1] if items else {}
        stamp = latest.get("timestamp", 0)
        user = next((m for m in reversed(items) if m.get("role") == "user"), {})
        rid = user.get("requestId")
        with self.lock:
            active = self.active.get(sid)
            notice = self.notices.get(sid, "")
        status = "idle"
        if active:
            rid = active["rid"]
            status = "stopping" if active.get("stopping") else "running"
        elif rid:
            receipt = call("POST", "workspace/queue", dict(target(profile, rid), action="turn-status"))
            status = receipt.get("status", "unknown")
        running = status in ("running", "stopping")
        revision = hashlib.sha256(f"{sid}/{rid}/{running}".encode()).hexdigest()[:24]
        caps = dict(owner="phd", running=running, revision=revision, canStop=status == "running",
                    canSend=not running, canSteer=False, canStopAndSend=False,
                    reason="请等待 PHD 完成本次回复，或先停止任务")
        row = dict(id=sid, source="phd", title="PHD Dot 主会话", project="PHD Dot", project_id="phd-dot",
                   pinned=True, archived=False, readOnly=False, ws="", model="PHD", subagents=[],
                   live="running" if running else "idle", liveSource="phd", lastMsgTs=stamp,
                   lastProgressTs=stamp, progressSig=f"{stamp}:{status}", execution=caps)
        if query is None:
            return profile, rid, row
        total = page["totalCount"]
        start, end, delta = max(0, total-limit), total, False
        if "idx" in query:
            start = max(0, int(query["idx"][0]))
            end = min(total, start+1)
        elif "before_idx" in query:
            end = max(0, min(total, int(query["before_idx"][0])))
            start = max(0, end-limit)
        elif "around_idx" in query:
            start = max(0, min(total-limit, int(query["around_idx"][0])-limit//2))
            end = min(total, start+limit)
        elif "after_idx" in query:
            after = int(query["after_idx"][0])
            start, delta = max(0, min(total, after+1)), after >= 0
        while total-len(items) > start and page.get("hasMoreOlder") and page.get("oldestCursor"):
            older = timeline(profile, 100, page["oldestCursor"])
            if not older["items"] or older.get("oldestCursor") == page["oldestCursor"]:
                break
            page = older
            items = page["items"] + items
        messages = [dict(idx=i, role="user" if m["role"] == "user" else "model",
                         text=m.get("content", ""), ts=m.get("timestamp", 0))
                    for i, m in enumerate(items, total-len(items)) if start <= i < end]
        row.update(ok=True, messages=messages, totalCount=total, delta=delta, hasBefore=start > 0,
                   hasAfter=end < total, dotNotice=notice, dotText=active.get("text", "") if active else "")
        return profile, rid, row

    def send(self, data):
        sid = data["id"]
        text = data.get("content")
        if not isinstance(text, str) or not text.strip() or data.get("attachments") or not data.get("mid"):
            raise ValueError("PHD Dot 仅支持文本消息，请核对输入")
        if data.get("steer") or data.get("interrupt"):
            raise ValueError("请先停止当前任务")
        profile, _, row = self.snapshot(sid)
        if row["execution"]["running"]:
            raise ValueError("PHD 正在执行任务，请先停止或等待完成")
        rid = str(uuid.uuid4())
        state = dict(rid=rid, text="")
        with self.lock:
            if sid in self.active:
                raise ValueError("PHD 正在执行任务")
            self.active[sid] = state
            self.notices.pop(sid, None)
        body = dict(target(profile, rid), question=text, items=[], imagePaths=[], mode="ask")
        ready = threading.Event()
        threading.Thread(target=self._run, args=(sid, state, body, ready), daemon=True).start()
        if not ready.wait(10) or state.get("unknown"):
            raise RuntimeError("PHD 尚未确认接收，请核对主会话，勿重复发送")
        if state.get("error") and not state.get("accepted"):
            raise ValueError(state["error"])
        return dict(ok=True, id=sid, transport="phd", live="running", liveSource="phd")

    def _run(self, sid, state, body, ready):
        completed = False
        try:
            identity(sid)
            with request("POST", "workspace/chat-stream", body) as response:
                for line in response:
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if event.get("turnRequestId") not in (None, state["rid"]):
                        continue
                    kind = event.get("type")
                    if kind == "error":
                        completed = True
                        if not event.get("cancelled"):
                            state["error"] = "PHD 执行失败，请在 PHD 查看详情"
                        break
                    if kind == "text-delta":
                        state["text"] += event.get("delta", "")
                    if kind in ("approval-request", "question-request", "plan-approval"):
                        with self.lock:
                            self.notices[sid] = "请在 PHD 中处理待确认事项"
                    if kind in ("question-resolved", "plan-approval-resolved"):
                        with self.lock:
                            self.notices.pop(sid, None)
                    if kind == "chat-result":
                        completed = True
                    state["accepted"] = True
                    ready.set()
        except ValueError as exc:
            if not isinstance(exc, json.JSONDecodeError):
                state["error"] = str(exc)
        except (OSError, http.client.HTTPException):
            pass
        finally:
            with self.lock:
                if not completed and not state.get("error"):
                    state["unknown"] = True
                    state["error"] = "PHD 连接中断，请在 PHD 核对结果"
                self.active.pop(sid, None)
                self.notices[sid] = state.get("error", "")
            ready.set()

    def stop(self, sid, expected):
        profile, rid, row = self.snapshot(sid)
        caps = row["execution"]
        if not rid or not caps["canStop"] or expected != caps["revision"]:
            raise ValueError("PHD 回合已变化，请刷新后重试")
        result = call("PATCH", "workspace/conversations", dict(target(profile, rid), action="cancel-turn"))
        if result.get("cancelled") is not True:
            raise ValueError("PHD 未确认停止，任务可能已结束")
        with self.lock:
            state = self.active.get(sid)
            if state and state["rid"] == rid:
                state["stopping"] = True
        return dict(ok=True, result=dict(ok=True, deferred=True))
