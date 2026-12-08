# Agent Bridge CloudEvents 1.0 事件总线与 Webhook 接入协议

本文档面向开发者与 AI 集成方，描述 Agent Bridge 事件总线（[`bridge/events.py`](../bridge/events.py)）与 HTTP/SSE 端点（[`agy_bridge.py`](../agy_bridge.py)）的完整接入契约。

---

## 1. 标准 CloudEvents 1.0 信封格式

所有事件（包括 SSE 推送、历史游标查询与 `cloudevents` 模式 Webhook）均采用统一的 **CloudEvents 1.0** 结构：

```json
{
  "specversion": "1.0",
  "id": "evt_1a2b3c4d5e6f7a8b",
  "seq": 42,
  "type": "session.turn.completed",
  "source": "agent-bridge://local",
  "subject": "codex:019c...",
  "time": "2026-12-08T13:30:00.123+08:00",
  "ts_ms": 1796707800123,
  "datacontenttype": "application/json",
  "data": {
    "agent": "codex",
    "sessionId": "019c..."
  }
}
```

| 字段 | 类型 | 说明 |
| :--- | :--- | :--- |
| `specversion` | string | 固定为 `"1.0"` |
| `id` | string | 单次事件唯一 ID（`evt_` + 16 位十六进制） |
| `seq` | integer | 单调递增事件序号，用于游标增量拉取与 SSE `Last-Event-ID` 断点续传 |
| `type` | string | 客观事件类型（见第 2 节） |
| `source` | string | 事件来源节点 URI（`agent-bridge://<nodeId>`） |
| `subject` | string | 目标对象标识（如 `agy:<sid>`、`codex:<sid>`、`node:<id>`、`webhook:<id>`） |
| `time` | string | ISO-8601 带时区时间戳（东八区毫秒精度） |
| `ts_ms` | integer | UTC 毫秒时间戳 |
| `datacontenttype` | string | 固定为 `"application/json"` |
| `data` | object | 已自动脱敏（`redact`）的事件上下文负载 |

> 事件总线仅发布客观生命周期与状态变更事件，不内置主观阈值判定。持久化环缓冲保留最近 `400` 条于内存，并追加落盘至 `data/events.jsonl`（超过 `4MB` 自动轮转为 `.1`）。

---

## 2. 支持的事件类型（`SUPPORTED_EVENT_TYPES`）与通配匹配

### 2.1 全量事件列表（21 类）

| 事件 `type` | 含义说明 |
| :--- | :--- |
| `session.created` | 新会话创建 |
| `session.pinned` | 会话置顶 |
| `session.unpinned` | 会话取消置顶 |
| `session.archived` | 会话归档 |
| `session.unarchived` | 会话取消归档 |
| `session.turn.started` | 回合开始执行 |
| `session.turn.completed` | 回合正常结束 |
| `session.turn.failed` | 回合执行失败 |
| `session.turn.interrupted` | 回合因异常中断并已保留半截内容 |
| `session.interaction.question` | Agent 发起交互提问卡等待输入 |
| `session.interaction.plan_ready` | Agent 提交 Plan 计划等待审批 |
| `session.interaction.resolved` | 交互提问或 Plan 已被响应 |
| `node.quality.changed` | 远端节点网络可达性状态变化 |
| `bridge.started` | 桥接服务进程启动完成 |
| `bridge.restart_scheduled` | 收到优雅排空重启调度指令 |
| `bridge.update.available` | 检测到 GitHub 新版本发布 |
| `bridge.update.waiting_idle` | 新版本已就绪，正在等待活跃任务结束 |
| `bridge.update.applied` | 新版本更新包已就绪并触发热重启 |
| `bridge.update.succeeded` | 更新后健康自检通过 |
| `bridge.update.failed` | 自动更新检查或预检失败 |
| `webhook.test` | Webhook 回调连通性测试事件 |

### 2.2 事件过滤通配规则（`match_event_pattern`）

- `*` 或空字符串：匹配全部事件；
- `<prefix>.*`（例如 `session.turn.*`、`session.interaction.*`）或 `<prefix>*`：前缀匹配；
- 精确字符串（例如 `node.quality.changed`）：精确匹配。

---

## 3. HTTP REST 与 SSE 接口参考

所有本机接口均可直接替换为 `/api/n/<nodeId>/...` 以透明代理操作远程组网节点。

### 3.1 Webhook 订阅管理

| 方法与路径 | 请求体 / 说明 |
| :--- | :--- |
| `GET /api/webhooks` | 返回 `{ ok, webhooks, event_types, payload_modes }`（视图已脱敏 `secret`，仅返 `has_secret` 与 `secret_preview`） |
| `POST /api/webhooks` | 注册订阅：`{ name?, url, events?: string[], payload_mode?, secret?, headers?, enabled?: bool }`（`url` 必填且须 `http(s)://`） |
| `PATCH /api/webhooks/<id>` | 更新指定订阅（或调用兼容路由 `POST /api/webhooks/update`，请求体带 `id`） |
| `DELETE /api/webhooks/<id>` | 删除指定订阅（或调用兼容路由 `POST /api/webhooks/delete`，请求体带 `id`） |
| `POST /api/webhooks/<id>/test` | 发射一条 `webhook.test` 事件并同步测试投递一次，返回 `{ ok, delivery, event }`（兼容 `POST /api/webhooks/test`） |

示例：注册一个 Webhook

```bash
curl -X POST http://127.0.0.1:8765/api/webhooks \
  -H "Content-Type: application/json" \
  -d '{
    "name": "CI Dispatcher",
    "url": "http://127.0.0.1:9000/hook",
    "payload_mode": "cloudevents",
    "events": ["session.turn.*", "session.interaction.*"],
    "secret": "your-hmac-secret",
    "enabled": true
  }'
```

### 3.2 游标增量拉取（Cursor Polling）

```http
GET /api/events?after_seq=0&limit=50&types=session.turn.*,node.quality.changed
```

- `after_seq`（或 `after`）：为 `0` 时按倒序返回最近 `limit` 条（`1..300`，默认 `50`）；大于 `0` 时按正序返回 `seq > after_seq` 的增量事件。
- `types`：逗号分隔的事件过滤模式列表。

### 3.3 实时 SSE 事件流（`text/event-stream`）

```bash
curl -N -H "Last-Event-ID: 42" \
  "http://127.0.0.1:8765/api/events/stream?types=session.*,node.*"
```

- 同时支持查询参数 `last_event_id=<seq>` 与标准请求头 `Last-Event-ID`，建立连接后先补发积压事件，随后实时推送新事件（每条含 `id: <seq>` 与 `data: <CloudEvents JSON>`）。

---

## 4. Webhook 负载格式（`PAYLOAD_MODES`）

| `payload_mode` | `Content-Type` | 请求体结构 / 特殊头 |
| :--- | :--- | :--- |
| `cloudevents`（默认） | `application/cloudevents+json; charset=utf-8` | 完整 CloudEvents 1.0 JSON 对象 |
| `feishu` | `application/json; charset=utf-8` | `{"msg_type":"text","content":{"text":"[Agent Bridge] <type>\n对象: <subject>\n详情: <summary>"}}` |
| `slack` | `application/json; charset=utf-8` | `{"text":"[Agent Bridge] *<type>* (`<subject>`)\n<summary>"}` |
| `bark` | `application/json; charset=utf-8` | `{"title":"Agent Bridge · <type>","body":"<subject>\n<summary>","group":"AgentBridge"}` |
| `ntfy` | `text/plain; charset=utf-8` | 正文为 `[<subject>] <summary>`，额外附带请求头 `Title: Agent Bridge: <type>` |

---

## 5. 请求头、HMAC-SHA256 签名校验与投递策略

### 5.1 投递请求头

每次 Webhook `POST` 投递均携带以下请求头（外加用户在 `headers` 字段中自定义的头部）：

- `User-Agent`: `AgentBridge-Webhook/3.0`
- `X-AgentBridge-Event`: 事件类型（如 `session.turn.completed`）
- `X-AgentBridge-Delivery`: 单次投递唯一 ID（`dlv_<hex>`）
- `X-AgentBridge-Timestamp`: 签名使用的 UTC 毫秒时间戳字符串
- `X-AgentBridge-Signature-256`: 仅在配置非空 `secret` 时发送，格式为 `sha256=<hex>`

签名原文计算方式：`<X-AgentBridge-Timestamp>.`（UTF-8 字节）拼接 **HTTP 请求体原始字节（`raw_body`）**，使用 `secret` 做 `HMAC-SHA256`。

### 5.2 验签代码示例

**Python：**

```python
import hashlib
import hmac

def verify_agent_bridge_signature(secret: str, headers: dict, raw_body: bytes) -> bool:
    ts = headers.get("X-AgentBridge-Timestamp", "")
    sig = headers.get("X-AgentBridge-Signature-256", "")
    if not secret or not ts or not sig:
        return False
    msg = (ts + ".").encode("utf-8") + raw_body
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
```

**Node.js：**

```js
import crypto from 'node:crypto';

export function verifyAgentBridgeSignature(secret, headers, rawBodyBuffer) {
  const ts = headers['x-agentbridge-timestamp'] || '';
  const sig = headers['x-agentbridge-signature-256'] || '';
  if (!secret || !ts || !sig) return false;
  const payload = Buffer.concat([Buffer.from(`${ts}.`, 'utf8'), rawBodyBuffer]);
  const expected = 'sha256=' + crypto.createHmac('sha256', secret).update(payload).digest('hex');
  const a = Buffer.from(expected, 'utf8');
  const b = Buffer.from(sig, 'utf8');
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}
```

### 5.3 网络出口与重试机制

- **投递并发与超时**：由 `2` 个后台工作线程异步投递，单次请求超时 `10s`，HTTP 状态码 `2xx` 视为成功。
- **退避重试**：遇网络异常或 `5xx` 响应自动重试最多 `3` 次，延迟依次为 `1s`、`5s`、`25s`；结果记录于 `stats` 与最近 `15` 条 `recent_deliveries`，并持久化到 `data/webhooks.json`。
- **本地与 Tailscale 直通**：当目标主机为 `127.0.0.1`、`localhost`、`::1` 或 `100.*`（Tailscale）时，自动绕过系统 HTTP 代理直连目标。
