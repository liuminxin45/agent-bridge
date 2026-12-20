"""CloudEvents 1.0 standard event bus with SSE streams, cursor queries, and signed Webhooks."""

from collections import deque
import copy
import datetime as dt
import hashlib
import hmac
import json
import os
import queue
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse
import uuid

from .wal import atomic_json_save, redact, safe_json_load

TZH8 = dt.timezone(dt.timedelta(hours=8))

SUPPORTED_EVENT_TYPES = [
    {"type": "session.created", "desc": "新会话创建"},
    {"type": "session.pinned", "desc": "会话置顶"},
    {"type": "session.unpinned", "desc": "会话取消置顶"},
    {"type": "session.archived", "desc": "会话归档"},
    {"type": "session.unarchived", "desc": "会话取消归档"},
    {"type": "session.turn.started", "desc": "回合开始执行"},
    {"type": "session.turn.completed", "desc": "回合正常结束"},
    {"type": "session.turn.failed", "desc": "回合执行失败"},
    {"type": "session.turn.interrupted", "desc": "回合因异常中断并已保留半截内容"},
    {"type": "session.interaction.question", "desc": "Agent 发起交互提问卡等待输入"},
    {"type": "session.interaction.permission", "desc": "Agent 请求人工授权"},
    {"type": "session.interaction.plan_ready", "desc": "Agent 提交 Plan 计划等待审批"},
    {"type": "session.interaction.resolved", "desc": "交互提问或 Plan 已被响应"},
    {"type": "node.quality.changed", "desc": "远端节点网络可达性状态变化"},
    {"type": "bridge.started", "desc": "桥接服务进程启动完成"},
    {"type": "bridge.restart_scheduled", "desc": "收到优雅排空重启调度指令"},
    {"type": "bridge.update.available", "desc": "检测到 GitHub 新版本发布"},
    {"type": "bridge.update.waiting_idle", "desc": "新版本已就绪，正在等待活跃任务结束"},
    {"type": "bridge.update.applied", "desc": "新版本更新包已就绪并触发热重启"},
    {"type": "bridge.update.succeeded", "desc": "更新后健康自检通过"},
    {"type": "bridge.update.failed", "desc": "自动更新检查或预检失败"},
    {"type": "webhook.test", "desc": "Webhook 回调连通性测试事件"},
]

PAYLOAD_MODES = ("cloudevents", "feishu", "slack", "bark", "ntfy")


def _redact_obj(val):
    if isinstance(val, str):
        return redact(val)
    if isinstance(val, list):
        return [_redact_obj(x) for x in val]
    if isinstance(val, dict):
        return {k: _redact_obj(v) for k, v in val.items()}
    return val


def match_event_pattern(pattern, event_type):
    p = str(pattern or "").strip()
    if not p or p == "*":
        return True
    if p.endswith(".*"):
        return event_type.startswith(p[:-1])
    if p.endswith("*"):
        return event_type.startswith(p[:-1])
    return p == event_type


def matches_any(patterns, event_type):
    if not patterns:
        return True
    return any(match_event_pattern(p, event_type) for p in patterns)


def _validate_webhook_url(raw_url):
    url = str(raw_url or "").strip()
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("Webhook URL 必须以 http:// 或 https:// 开头并包含有效主机名")
    return url


def _format_summary(ev):
    data = ev.get("data") or {}
    title = data.get("title") or data.get("nodeName") or ev.get("subject") or ""
    msg = data.get("message") or data.get("reason") or data.get("error") or data.get("question") or ""
    parts = [p for p in (title, msg) if p]
    return " · ".join(str(x)[:160] for x in parts) or ev.get("type", "")


def _build_webhook_request_payload(hook, ev):
    mode = str(hook.get("payload_mode") or "cloudevents").lower()
    summary = _format_summary(ev)
    if mode == "feishu":
        body = json.dumps({
            "msg_type": "text",
            "content": {"text": f"[Agent Bridge] {ev['type']}\n对象: {ev.get('subject', '')}\n详情: {summary}"},
        }, ensure_ascii=False).encode("utf-8")
        ct = "application/json; charset=utf-8"
    elif mode == "slack":
        body = json.dumps({
            "text": f"[Agent Bridge] *{ev['type']}* (`{ev.get('subject', '')}`)\n{summary}",
        }, ensure_ascii=False).encode("utf-8")
        ct = "application/json; charset=utf-8"
    elif mode == "bark":
        body = json.dumps({
            "title": f"Agent Bridge · {ev['type']}",
            "body": f"{ev.get('subject', '')}\n{summary}".strip(),
            "group": "AgentBridge",
        }, ensure_ascii=False).encode("utf-8")
        ct = "application/json; charset=utf-8"
    elif mode == "ntfy":
        body = f"[{ev.get('subject', '')}] {summary}".encode("utf-8")
        ct = "text/plain; charset=utf-8"
    else:
        body = json.dumps(ev, ensure_ascii=False).encode("utf-8")
        ct = "application/cloudevents+json; charset=utf-8"
    return body, ct, mode


class EventBus:
    """Objective CloudEvents 1.0 bus with SSE streaming and retrying HTTP Webhook dispatch."""

    RETRY_DELAYS = (1.0, 5.0, 25.0)

    def __init__(self, base_dir):
        self.base_dir = base_dir
        self.data_dir = os.path.join(base_dir, "data")
        self.events_path = os.path.join(self.data_dir, "events.jsonl")
        self.webhooks_path = os.path.join(self.data_dir, "webhooks.json")
        self._lock = threading.RLock()
        self._subs = set()  # set of (queue.Queue, list[str]|None)
        self._ring = deque(maxlen=400)
        self._seq = 0
        self._hooks = {}
        self._delivery_q = queue.Queue(maxsize=1000)
        self._no_proxy_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._default_opener = urllib.request.build_opener()
        self._load_initial()
        self._start_workers()

    def _load_initial(self):
        os.makedirs(self.data_dir, exist_ok=True)
        if os.path.exists(self.events_path):
            try:
                with open(self.events_path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-400:]
                for ln in lines:
                    try:
                        ev = json.loads(ln)
                        if isinstance(ev, dict):
                            self._ring.append(ev)
                            self._seq = max(self._seq, int(ev.get("seq") or 0))
                    except Exception:
                        continue
            except OSError:
                pass
        raw_hooks = safe_json_load(self.webhooks_path, [])
        if isinstance(raw_hooks, list):
            for h in raw_hooks:
                if isinstance(h, dict) and h.get("id"):
                    self._hooks[h["id"]] = h

    def _save_hooks_unlocked(self):
        hooks = sorted(self._hooks.values(), key=lambda x: int(x.get("created_ms") or 0))
        atomic_json_save(self.webhooks_path, hooks)

    def _start_workers(self):
        for i in range(2):
            th = threading.Thread(target=self._delivery_worker, name=f"webhook-worker-{i}", daemon=True)
            th.start()

    def _append_event_file(self, ev):
        try:
            if os.path.exists(self.events_path) and os.path.getsize(self.events_path) > 4_000_000:
                bak = self.events_path + ".1"
                os.replace(self.events_path, bak)
        except OSError:
            pass
        try:
            with open(self.events_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def emit(self, event_type, *, subject="", data=None, node_id="local", dispatch=True):
        """Emit an objective CloudEvents 1.0 event to persistent log, SSE subscribers, and Webhooks."""
        now_ms = int(time.time() * 1000)
        iso_time = dt.datetime.fromtimestamp(now_ms / 1000.0, TZH8).isoformat(timespec="milliseconds")
        safe_data = _redact_obj(data if isinstance(data, dict) else ({} if data is None else {"value": data}))
        with self._lock:
            self._seq += 1
            seq = self._seq
            ev = {
                "specversion": "1.0",
                "id": "evt_" + uuid.uuid4().hex[:16],
                "seq": seq,
                "type": str(event_type),
                "source": f"agent-bridge://{node_id or 'local'}",
                "subject": str(subject or ""),
                "time": iso_time,
                "ts_ms": now_ms,
                "datacontenttype": "application/json",
                "data": safe_data,
            }
            self._ring.append(ev)
            self._append_event_file(ev)
            subs = list(self._subs)
            matching_hooks = [
                copy.deepcopy(h)
                for h in self._hooks.values()
                if dispatch and h.get("enabled") and matches_any(h.get("events") or ["*"], ev["type"])
            ]

        for q, filt in subs:
            if filt and not matches_any(filt, ev["type"]):
                continue
            try:
                q.put_nowait(ev)
            except queue.Full:
                pass

        for h in matching_hooks:
            try:
                self._delivery_q.put_nowait((h, ev, 0))
            except queue.Full:
                pass
        return ev

    def list_events(self, *, after_seq=0, limit=50, types=None):
        lim = max(1, min(int(limit or 50), 300))
        after = int(after_seq or 0)
        filt = [t.strip() for t in types if str(t).strip()] if types else None
        with self._lock:
            items = list(self._ring)
        if after > 0:
            items = [e for e in items if int(e.get("seq") or 0) > after]
        if filt and "*" not in filt:
            items = [e for e in items if matches_any(filt, e.get("type", ""))]
        if after <= 0:
            items = items[-lim:][::-1]
        else:
            items = items[:lim]
        latest_seq = self._seq
        return {"ok": True, "events": items, "latest_seq": latest_seq}

    def subscribe(self, types=None, last_seq=0):
        """Register an SSE subscriber queue and return (queue, missed_events)."""
        filt = [t.strip() for t in types if str(t).strip()] if types else None
        q = queue.Queue(maxsize=300)
        with self._lock:
            missed = []
            if last_seq and int(last_seq) > 0:
                for ev in self._ring:
                    if int(ev.get("seq") or 0) > int(last_seq):
                        if not filt or "*" in filt or matches_any(filt, ev.get("type", "")):
                            missed.append(ev)
            self._subs.add((q, tuple(filt) if filt else None))
        return q, missed

    def unsubscribe(self, q):
        with self._lock:
            for item in list(self._subs):
                if item[0] is q:
                    self._subs.discard(item)

    # ---------- Webhook Registry ----------
    @staticmethod
    def _public_hook_view(h):
        c = copy.deepcopy(h)
        sec = c.pop("secret", "")
        c["has_secret"] = bool(sec)
        c["secret_preview"] = (sec[:3] + "…" + sec[-3:]) if len(sec) >= 8 else ("已设置" if sec else "")
        return c

    def list_webhooks(self):
        with self._lock:
            hooks = [self._public_hook_view(h) for h in self._hooks.values()]
        hooks.sort(key=lambda x: int(x.get("created_ms") or 0), reverse=True)
        return {"ok": True, "webhooks": hooks, "event_types": SUPPORTED_EVENT_TYPES, "payload_modes": list(PAYLOAD_MODES)}

    def create_webhook(self, data):
        name = str(data.get("name") or "").strip()[:80] or "未命名回调"
        url = _validate_webhook_url(data.get("url"))
        events = [str(x).strip() for x in (data.get("events") or ["*"]) if str(x).strip()] or ["*"]
        mode = str(data.get("payload_mode") or "cloudevents").lower()
        if mode not in PAYLOAD_MODES:
            mode = "cloudevents"
        headers = {}
        if isinstance(data.get("headers"), dict):
            for k, v in list(data["headers"].items())[:20]:
                if str(k).strip():
                    headers[str(k).strip()[:80]] = str(v)[:500]
        now_ms = int(time.time() * 1000)
        wid = "wh_" + uuid.uuid4().hex[:12]
        hook = {
            "id": wid,
            "name": name,
            "url": url,
            "events": events[:40],
            "secret": str(data.get("secret") or "").strip()[:256],
            "headers": headers,
            "payload_mode": mode,
            "enabled": bool(data.get("enabled", True)),
            "created_ms": now_ms,
            "updated_ms": now_ms,
            "stats": {"ok_count": 0, "fail_count": 0, "last_status": None, "last_ts_ms": 0, "last_error": ""},
            "recent_deliveries": [],
        }
        with self._lock:
            self._hooks[wid] = hook
            self._save_hooks_unlocked()
            return {"ok": True, "webhook": self._public_hook_view(hook)}

    def update_webhook(self, wid, data):
        wid = str(wid or data.get("id") or "").strip()
        if not wid:
            raise ValueError("缺少 Webhook ID")
        with self._lock:
            hook = self._hooks.get(wid)
            if not hook:
                raise KeyError("Webhook 不存在")
            if "name" in data and str(data["name"]).strip():
                hook["name"] = str(data["name"]).strip()[:80]
            if "url" in data and str(data["url"]).strip():
                hook["url"] = _validate_webhook_url(data["url"])
            if "events" in data and isinstance(data["events"], list):
                ev = [str(x).strip() for x in data["events"] if str(x).strip()]
                hook["events"] = ev[:40] or ["*"]
            if "payload_mode" in data:
                mode = str(data["payload_mode"] or "cloudevents").lower()
                if mode in PAYLOAD_MODES:
                    hook["payload_mode"] = mode
            if "enabled" in data:
                hook["enabled"] = bool(data["enabled"])
            if "secret" in data and data["secret"] is not None:
                # Only update if caller sends explicit string (empty clears)
                hook["secret"] = str(data["secret"]).strip()[:256]
            if "headers" in data and isinstance(data["headers"], dict):
                hdrs = {}
                for k, v in list(data["headers"].items())[:20]:
                    if str(k).strip():
                        hdrs[str(k).strip()[:80]] = str(v)[:500]
                hook["headers"] = hdrs
            hook["updated_ms"] = int(time.time() * 1000)
            self._save_hooks_unlocked()
            return {"ok": True, "webhook": self._public_hook_view(hook)}

    def delete_webhook(self, wid):
        wid = str(wid or "").strip()
        if not wid:
            raise ValueError("缺少 Webhook ID")
        with self._lock:
            existed = self._hooks.pop(wid, None)
            if existed is None:
                raise KeyError("Webhook 不存在")
            self._save_hooks_unlocked()
        return {"ok": True, "id": wid, "deleted": True}

    def test_webhook(self, wid, *, message="Agent Bridge Webhook 测试回调"):
        wid = str(wid or "").strip()
        with self._lock:
            hook = copy.deepcopy(self._hooks.get(wid))
        if not hook:
            raise KeyError("Webhook 不存在")
        # Publish the audit record to readers without fanning out to '*' subscribers.
        # A test is a single synchronous attempt to the selected destination only.
        ev = self.emit("webhook.test", subject="webhook:" + wid,
                       data={"webhookId": wid, "message": str(message or "")[:200]}, dispatch=False)
        delivery = self._deliver_once(hook, ev)
        self._record_delivery(wid, delivery)
        return {"ok": delivery["ok"], "delivery": delivery, "event": ev}

    def _deliver_once(self, hook, ev):
        body, ct, mode = _build_webhook_request_payload(hook, ev)
        ts_ms = str(int(time.time() * 1000))
        delivery_id = "dlv_" + uuid.uuid4().hex[:12]
        headers = {
            "Content-Type": ct,
            "User-Agent": "AgentBridge-Webhook/3.0",
            "X-AgentBridge-Event": ev["type"],
            "X-AgentBridge-Delivery": delivery_id,
            "X-AgentBridge-Timestamp": ts_ms,
        }
        if mode == "ntfy":
            headers["Title"] = f"Agent Bridge: {ev['type']}"
        for k, v in (hook.get("headers") or {}).items():
            headers[str(k)] = str(v)
        secret = str(hook.get("secret") or "")
        if secret:
            msg = (ts_ms + ".").encode("utf-8") + body
            sig = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
            headers["X-AgentBridge-Signature-256"] = f"sha256={sig}"

        url = hook["url"]
        host = (urlparse(url).hostname or "").lower()
        opener = self._no_proxy_opener if host in ("127.0.0.1", "localhost", "::1") or host.startswith("100.") else self._default_opener
        req = urllib.request.Request(url, data=body, method="POST", headers=headers)
        t0 = time.monotonic()
        status = None
        err = ""
        ok = False
        try:
            with opener.open(req, timeout=10) as resp:
                status = int(resp.status)
                resp.read(1024)
                ok = 200 <= status < 300
        except urllib.error.HTTPError as e:
            status = int(e.code)
            err = f"HTTP {status}"
        except Exception as e:
            err = str(e)[:180]
        return {
            "deliveryId": delivery_id,
            "eventId": ev["id"],
            "eventType": ev["type"],
            "ok": ok,
            "status": status,
            "latencyMs": int((time.monotonic() - t0) * 1000),
            "ts_ms": int(time.time() * 1000),
            "error": err,
        }

    def _record_delivery(self, wid, delivery):
        with self._lock:
            hook = self._hooks.get(wid)
            if not hook:
                return
            st = hook.setdefault("stats", {"ok_count": 0, "fail_count": 0, "last_status": None, "last_ts_ms": 0, "last_error": ""})
            if delivery["ok"]:
                st["ok_count"] = int(st.get("ok_count") or 0) + 1
                st["last_error"] = ""
            else:
                st["fail_count"] = int(st.get("fail_count") or 0) + 1
                st["last_error"] = delivery.get("error") or f"HTTP {delivery.get('status')}"
            st["last_status"] = delivery.get("status")
            st["last_ts_ms"] = delivery.get("ts_ms") or int(time.time() * 1000)
            hist = list(hook.get("recent_deliveries") or [])
            hist.insert(0, delivery)
            hook["recent_deliveries"] = hist[:15]
            self._save_hooks_unlocked()

    def _delivery_worker(self):
        while True:
            hook, ev, attempt = self._delivery_q.get()
            try:
                delivery = self._deliver_once(hook, ev)
                self._record_delivery(hook["id"], delivery)
                # Retry on network error or 5xx up to 3 retries
                should_retry = (not delivery["ok"]) and (delivery["status"] is None or int(delivery["status"]) >= 500)
                if should_retry and attempt < len(self.RETRY_DELAYS):
                    delay = self.RETRY_DELAYS[attempt]

                    def _requeue(h=hook, e=ev, nxt=attempt + 1):
                        try:
                            self._delivery_q.put_nowait((h, e, nxt))
                        except queue.Full:
                            pass

                    timer = threading.Timer(delay, _requeue)
                    timer.daemon = True
                    timer.start()
            except Exception:
                pass
            finally:
                self._delivery_q.task_done()


_DEFAULT_BUS = None
_BUS_LOCK = threading.Lock()


def get_event_bus(base_dir=None):
    global _DEFAULT_BUS
    if _DEFAULT_BUS is None:
        with _BUS_LOCK:
            if _DEFAULT_BUS is None:
                root = base_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
                _DEFAULT_BUS = EventBus(root)
    return _DEFAULT_BUS
