# Agent Bridge

[![CI](https://github.com/liuminxin45/agent-bridge/actions/workflows/ci.yml/badge.svg)](https://github.com/liuminxin45/agent-bridge/actions/workflows/ci.yml)
[![Build and Release](https://github.com/liuminxin45/agent-bridge/actions/workflows/release.yml/badge.svg)](https://github.com/liuminxin45/agent-bridge/actions/workflows/release.yml)
[![GitHub Release](https://img.shields.io/github/v/release/liuminxin45/agent-bridge)](https://github.com/liuminxin45/agent-bridge/releases/latest)
![Zero Dependencies](https://img.shields.io/badge/Python-3.11%2B%20stdlib--only-blue)

零依赖跨节点多智能体 **Web / PWA** 统一工作台：无缝汇聚并流式操控 **Google Antigravity（`agy acp`）**、**OpenAI Codex（`codex app-server`）** 与 **WorkBuddy**，内置 Tailscale / 局域网多节点组网、子路径 Web 反向代理（Web Mounts）、CloudEvents 1.0 事件总线与签名 Webhook，以及面向长任务的无中断优雅排空热重启与自动热更新体系。

---

## 核心特性

### 1. 三大本地 AI 引擎原生汇聚
- **Google Antigravity（`agy acp`）**：基于官方 ACP JSON-RPC 长连接驱动，读取本地 SQLite 摘要与 `transcript.jsonl` / `transcript_full.jsonl`，支持多模型切换、Plan 模式切换、账号多维度配额与步速环统计。
- **OpenAI Codex（`codex app-server`）**：原生对接对话线程、增量思考/工具项事件、`thread/turn` 生命周期及多账号配额查询，支持推理强度（effort）与模式控制。
- **WorkBuddy**：通过 `wb_api.py` 与 `wb_bridge.py` / `wb_bridge.cjs` 对接本地桌面客户端会话、历史投影与附件发送。
- **统一桌面 / 移动端体验**：首条置顶“新建对话”入口、分组会话树、状态点互斥优先级（`running > interrupted > unread`）、移动端手势与键盘/安全区适配，并支持一键拉起对应桌面客户端。

### 2. 60fps 零闪烁流式与容错会话编排
- **原地 DOM 协调与 60fps 流式**：通过 `requestAnimationFrame` 自适应步进器平滑输出、`sseHandOffPending` 原子完成交接以及 `reconcileStepsWrap` / `BridgeCards.updatePlanStepsCard` 原地协调，消除完成闪烁与进度条重绘。
- **精确计步、重进一致与 5 分钟活跃扫光**：严格按“单次思考 / 单次工具调用 = +1 步”去重计数，结合内存态与增量转录消除退出重进后的步数回退；以后端完成态与 300 秒活跃窗口驱动思考横条扫光反馈，并在回合结束或超时后自动熄灭。
- **Codex 风格打断、插队与持久化消息队列**：支持执行中随时停止并保留已生成半截内容（`StreamWAL`），可一键 **继续 / 重试**、向运行中回合追加多条持久化队列指令（`data/turn_queues.json`，支持暂停/恢复/上移/下移/撤回回填编辑）或触发 **Steer 插队引导**。
- **交互卡、Plan 持久化与故障自愈**：完整支持提问卡与 Plan 审批卡多源恢复与重进常驻；ACP/Codex 异常中断支持上下文自动续接（最多 2 次），SSE 断连通过 `SseReplayBuffer` 与 `Last-Event-ID` 零闪断续流。
- **多模态附件与沙箱化预览**：支持 25MB 内图片/文档上传并自动注入提示词，支持工作区文件列表、Git Diff、Antigravity Artifacts 浏览，以及带路径沙箱校验与 HTTP `Range` 流媒体支持的文档 / Markdown / 代码 / 音视频应用内预览。

### 3. Tailscale / 局域网多节点对等组网
- 通过 `nodes.json` 挂载任意远程节点，主界面提供 `/n/<nodeId>/...` 透明路由与 HTTP/HTTPS Keep-Alive 连接池（`bridge/http_pool.py`），自动探测节点质量与网络状态。
- 支持节点作用域 **IndexedDB（`BridgeIDB`）SWR 缓存**与服务端 `mirror_cache.json` 只读离线镜像：远端休眠或弱网时仍可秒开最近会话历史并异步平滑刷新。

### 4. 零依赖子路径 Web 应用反向代理（Web Mounts）
- 纯 Python 标准库实现的 Scheme A 子路径反向代理引擎（`bridge/web_proxy.py`），通过 `/p/<mountId>/...` 与 `/n/<nid>/p/...` 1 跳跨节点中继把各设备本机或内网 Web 服务统一收敛到单个入口端口。
- 自动识别 Windows 系统代理并绕过本地/白名单目标，按需经由 HTTP、`HTTPS CONNECT` 或 SOCKS5（含远程 DNS）上游隧道连通。
- 完整重写 HTML / CSS / 重定向与 `Set-Cookie`，注入轻量 `PROXY_SHIM_JS` 运行时兼容层适配 SPA 路由，支持原始 **WebSocket 双向全双工透传**、大文件流式 `Range` 直通与无顶栏沉浸式应用视图。

### 5. CloudEvents 1.0 事件总线与签名 Webhook
- 内置 `EventBus`（`bridge/events.py`）覆盖 **21 类标准事件**（会话创建/置顶/归档、回合开始/完成/失败/中断、交互提问/Plan 审批、节点质量变化、服务重启与自动更新全周期），支持 SSE 实时订阅与游标回放；完整接口与验签契约见 [`docs/WEBHOOK_PROTOCOL.md`](docs/WEBHOOK_PROTOCOL.md)。
- 提供可配置 Webhook 投递，原生支持 `cloudevents`、`feishu`（飞书）、`slack`、`bark`、`ntfy` 五种负载格式与 HMAC 签名校验及密钥脱敏。

### 6. 零中断守护与自动热更新
- **`bridge_supervisor.py` 轻量守护**：监听退出码 `42`，在 0.25 秒内自动拉起新版本并支持守护进程自身哈希热切换。
- **永不误杀的优雅排空重启**：`/api/admin/restart` 采用无超时强杀限制的排空机制（除非显式传入 `force=true`），自动避让并等待所有活跃对话回合结束后再切换进程；僵尸子进程另由 `_reap_stale_turns_loop` 独立回收。
- **GitHub Release 任务避让自动更新**：`bridge/updater.py` 定期或按计划检查 GitHub Release，校验 `SHA256SUMS.txt` 与 `release-manifest.json` 并在空闲期安全应用升级，支持从主控节点向远端节点一键推送更新包。

---

## 系统架构

```mermaid
flowchart LR
    UI["Web / PWA Client (index.html + ABUI)"] --> HTTP["agy_bridge.py HTTP Server (:8765)"]
    HTTP --> AGY["Google Antigravity (agy acp + transcripts)"]
    HTTP --> CX["OpenAI Codex (codex app-server + rollout)"]
    HTTP --> WB["WorkBuddy (wb_api + wb_bridge)"]
    HTTP --> PROXY["Web Mounts Reverse Proxy (/p/* + WebSocket)"]
    HTTP --> RELAY["Multi-Node Peer Relay (/n/:nodeId/* + Pool)"]
    HTTP --> BUS["CloudEvents 1.0 EventBus + Webhooks"]
    SUP["bridge_supervisor.py (Exit Code 42 Hot Restart)"] --> HTTP
    UPD["UpdateManager (GitHub Release + SHA-256 Verify)"] --> SUP
```

---

## 目录结构

```text
agent-bridge/
├── agy_bridge.py               # 主服务入口：HTTP/SSE 路由、AGY/Codex 驱动、多节点镜像与 CLI
├── bridge_supervisor.py        # 守护进程：退出码 42 秒级热重启与自更新接管
├── attachments.py              # 25MB 附件上传存储、侧车索引与多模态提示词构造
├── workspace_fs.py             # 严格路径沙箱的工作区浏览、Git Diff、Artifact 与 Range 媒体预览
├── wb_api.py                   # WorkBuddy 状态缓存、会话投影与消息发送
├── wb_bridge.py / .cjs         # WorkBuddy 本地桌面协议桥接器
├── bridge/                     # 纯标准库核心子模块
│   ├── errors.py               # 结构化异常分类与自愈恢复动作映射
│   ├── events.py               # CloudEvents 1.0 事件总线与 5 种 Webhook 投递适配器
│   ├── http_pool.py            # HTTP/HTTPS Keep-Alive 持久连接池与 gzip 解压
│   ├── interactions.py         # 交互提问卡、Plan 解析与转写进度持久化
│   ├── quota.py                # Antigravity / Codex 多账号配额与步速计算
│   ├── sync.py                 # 列表版本哈希、增量转录切片与 SSE 重放缓冲
│   ├── turn_queue.py           # 线程安全、磁盘持久化的单会话任务队列
│   ├── updater.py              # 任务避让 GitHub Release SHA-256 自动更新器
│   ├── wal.py                  # 原子 JSON 写入、密钥脱敏与流式预写日志（WAL）
│   └── web_proxy.py            # Subpath Web 反向代理、系统代理探测与 WebSocket 隧道
├── static/
│   ├── app/                    # 零构建原生前端（ui.js ABUI 组件库、ui.css Tokens、theme.css、main.js 等）
│   ├── brands/ & fonts/        # 品牌 SVG/PNG 标识与 Plus Jakarta Sans / JetBrains Mono 字体
│   ├── ui-kit.html             # 运行期可访问的活体组件调试台（/static/ui-kit.html）
│   └── sw.js & manifest.json   # PWA 离线外壳与静态版本缓存管理
├── docs/
│   ├── UI_DESIGN_SPEC.md       # Google M3/Antigravity 设计系统、Tokens 与组件规范
│   ├── INTERACTION_SPEC.md     # 零闪烁协调、60fps 流式、队列与计划持久化工程规范
│   └── WEBHOOK_PROTOCOL.md     # CloudEvents 1.0 事件总线、SSE 与 Webhook 验签协议文档
├── scripts/build_release.py    # 语法预检与确定性 Release Zip / 清单打包脚本
├── deploy.ps1                  # 安全同步至 D:\Services\AgentBridge 并触发优雅排空重启
├── release.ps1                 # GitHub Release 版本管理与制品验收脚本
├── install_keepalive.ps1       # Windows 用户级计划任务保活（AGY Bridge Keepalive）
├── setup_firewall.ps1          # Tailscale 100.64.0.0/10 入站防火墙放行脚本（TCP 8765）
└── autostart.vbs               # Windows 开机静默自启脚本
```

---

## 快速开始

### 环境要求
- **Python 3.11+**（后端完全基于标准库，无需安装任何第三方 `pip` 依赖）
- **可选本地客户端 / 工具**：
  - `agy` CLI / Antigravity（接入 Google Antigravity）
  - `codex` CLI（接入 OpenAI Codex）
  - WorkBuddy（接入本地 WorkBuddy）
  - **Node.js 18+**（用于运行 `wb_bridge.cjs` 及执行前端 JS 语法预检）

### 本地开发运行

```powershell
# 1. 启动本地 Web 服务（默认监听 8765）
python agy_bridge.py serve --host 127.0.0.1 --port 8765
```

启动后在浏览器访问：
- 主工作台：`http://127.0.0.1:8765/`
- 活体 UI 组件库调试台：`http://127.0.0.1:8765/static/ui-kit.html`

> 其余 CLI 子命令（`python agy_bridge.py --help`）：`status`（静态快照）、`meta <id>`（查看会话元数据）、`send <id> <内容>`（发送指令）。

### Windows 生产部署与开机守护

推荐源码目录（如 `D:\Leo\agent-bridge`）与独立运行目录（`D:\Services\AgentBridge`）分离部署：

```powershell
# 1. 校验语法并部署代码至运行目录 D:\Services\AgentBridge（保留运行期 data/ 与 nodes.json）
.\deploy.ps1

# 2. 注册当前用户级计划任务 AGY Bridge Keepalive（由 bridge_supervisor.py 守护，无需管理员权限）
.\install_keepalive.ps1

# 3.（可选，管理员权限）仅向 Tailscale 网段 100.64.0.0/10 放行 TCP 8765 端口
.\setup_firewall.ps1
```

> 若通过托管在 Agent Bridge 内的会话开发本项目，严禁直接强杀 `pythonw.exe` / `agy_bridge.py` 或停止 `AGY Bridge Keepalive` 计划任务；请始终运行 `.\deploy.ps1` 通过 `POST /api/admin/restart` 执行零中断排空热重启。

### 多节点配置（`nodes.json`）

参照 [`nodes.example.json`](nodes.example.json) 在运行目录放置 `nodes.json` 即可在顶栏与侧栏切换多个远程主机节点：

```json
{
  "name": "本机显示名",
  "nodes": [
    {
      "id": "office",
      "name": "公司工作站",
      "url": "http://100.x.x.x:8765"
    }
  ]
}
```

---

## 开发规范、预检与发版

- **规范文档**：修改前端组件、交互逻辑或服务端事件契约前，请先阅读 [`docs/UI_DESIGN_SPEC.md`](docs/UI_DESIGN_SPEC.md)、[`docs/INTERACTION_SPEC.md`](docs/INTERACTION_SPEC.md) 与 [`AGENTS.md`](AGENTS.md)。
- **语法与打包预检**：

```powershell
python scripts/build_release.py --check-only
```

- **GitHub Release 发版**：
  - 向 `main` 分支推送提交会自动运行 CI 预检与 [`.github/workflows/release.yml`](.github/workflows/release.yml) 自动递增 patch 版本并发布 `agent-bridge-vX.Y.Z.zip`、`SHA256SUMS.txt` 与 `release-manifest.json`（提交信息含 `[skip release]` 或 `[skip ci]` 时跳过自动发版）。
  - 需要显式控制版本或校验发布制品时使用 [`release.ps1`](release.ps1)：

```powershell
.\release.ps1                 # 递增 patch 并等待 CI 发布校验
.\release.ps1 -Bump minor     # 递增 minor
.\release.ps1 -Version 0.5.0  # 指定自定义版本号
.\release.ps1 -DryRun         # 仅做预检与版本号预览
```

## PHD Dot 主会话（Windows）

在同一 Windows 用户下启动并登录 PHD，打开 Codex 置顶列表中的「PHD Dot 主会话」。历史线程保持只读，点击「前往 PHD Dot 主会话」可继续当前对话。主会话跟随 PHD 的登录身份和上下文轮换。

Bridge 通过本机 PHD Core 发送文本并读取时间线。工具、记忆、模型与权限由 PHD 决定，审批和提问请在 PHD 内处理。运行中可停止当前回合，暂不支持附件、排队或引导。连接中断时先核对主会话，避免重复发送。

Bridge 没有独立登录。仅向受信任的设备开放服务，并通过防火墙和 Tailscale 访问策略限制访问。Dot 的发送和停止限本机或 Tailscale 直连。代理转发时 Bridge 看到的是代理地址，代理本身必须限制访问。普通局域网用户仍可能读取历史。
