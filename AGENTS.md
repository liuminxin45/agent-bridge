# Agent Bridge 开发与部署规范

- **源码目录**：`D:\Leo\agent-bridge`（仅用于代码开发、Git 管理与本地测试）
- **线上运行目录**：`D:\Services\AgentBridge`（由计划任务 `AGY Bridge Keepalive` 运行 `bridge_supervisor.py` 守护 `agy_bridge.py`，监听 `8765`）

## 严禁事项（防止自杀与误杀活跃会话）

如果你正运行在 Agent Bridge（`8765`）托管的会话中，**严禁直接执行**以下操作：
- `Stop-ScheduledTask -TaskName "AGY Bridge Keepalive"`
- `Stop-Process` 强杀监听 `8765` 的 `pythonw.exe` / `agy_bridge.py` 进程

因为 `agy.exe acp` 是 `agy_bridge.py` 的子进程，直接强杀会立刻中断你自己的当前回复，并一并杀掉同时运行的其他会话。

## 正确部署方式

代码校验通过后，直接运行仓库根目录的部署脚本：

```powershell
.\deploy.ps1
```

该脚本会自动完成：
1. Python 编译检查与 `index.html` JS 语法校验；
2. 仅同步代码文件到 `D:\Services\AgentBridge`，自动写入最新版本号与 `build_info.json`（保留 `nodes.json`、`a2a_*.json*`、`data/` 等运行期数据）；
3. 调用 `POST http://127.0.0.1:8765/api/admin/restart` 预约**优雅排空重启**——立即返回成功，等你输出完整回复且所有活跃会话都结束后，由 `bridge_supervisor.py` 在 0.25 秒内自动拉起新版本。

## GitHub Release 发版规范

- **推送 `main` 自动触发发版**：每次 `git commit` 并 `git push origin main` 后，会自动同时运行 `CI` 预检与 `.github/workflows/release.yml` 自动构建，按当前最高 `v*` Tag 自动递增 patch 版本号（如 `v0.4.0` -> `v0.4.1`）并打包发布 `agent-bridge-vX.Y.Z.zip`、`SHA256SUMS.txt`、`release-manifest.json`（仅当提交信息包含 `[skip release]` 或 `[skip ci]` 时跳过自动发版）。
- **手动指定版本与校验**：需要显式升级 `minor`/`major`、指定版本号或校验已有制品时，可在仓库根目录执行：

```powershell
.\release.ps1                 # 默认递增 patch (如 0.4.0 -> 0.4.1) 并跟踪验收
.\release.ps1 -Bump minor     # 递增 minor
.\release.ps1 -Version 0.5.0  # 指定版本号
```

- **防重复触发与验收闭环**：`.\release.ps1` 会先运行 `scripts/build_release.py --check-only` 预检，提交 `VERSION` 时自动附加 `[skip release]` 避免分支与 `v*` Tag 重复触发，再实时跟踪 `release.yml` 执行状态并通过 `gh release view` 校验 3 个 Release 制品非空发布。
- **辅助参数**：`.\release.ps1 -DryRun` 仅做预检与版本号预览；`.\release.ps1 -VerifyOnly -Version 0.4.0` 仅校验指定 Release 制品是否完整。

## UI 与交互设计规范

- 全套设计令牌、纯 SVG 图标库、内部 UI 组件库（`static/app/ui.css` + `static/app/ui.js` 导出 `window.ABUI`）、菜单间距、无边界渐变顶栏、无气泡 AI 消息与 `xxx ago` 页脚、附件式上下文芯片及静态缓存版本同步规范均记录在 [docs/UI_DESIGN_SPEC.md](docs/UI_DESIGN_SPEC.md)。
- 实时零闪烁 DOM 原地协调、60fps 流式与原子完成交接、计划持久化常驻、全文无截断、`running > interrupted > unread` 互斥优先级、非破坏性上下文引用及 `#131314` 首屏/网页防白闪规范记录在 [docs/INTERACTION_SPEC.md](docs/INTERACTION_SPEC.md)。
- CloudEvents 1.0 事件总线、SSE 断点续传与 Webhook 协议/HMAC 验签规范记录在 [docs/WEBHOOK_PROTOCOL.md](docs/WEBHOOK_PROTOCOL.md)（前端通知中心不再展示协议 Tab）。
- **AI 开发强制守则**：改动任意 `index.html` / `static/app/*` / `static/brands/*` / `static/ui-kit.html` / `agy_bridge.py` 前须先阅读并遵守上述两份规范：
  1. 优先复用并扩展 `ABUI.*` 与 `BridgeCards.*`，严禁在 UI 中使用 Unicode Emoji 或几何三角，严禁在计划进度（仅 `done/total`）、筛选胶囊或标题旁堆叠冗余百分比/括号计数。
  2. 实时流（`#sseStreamHost`）、卡片列表（`#convCardsHost`）与步骤/计划更新（`BridgeCards.updatePlanStepsCard`）必须采用原地 DOM 协调，严禁 `innerHTML = ''` 全量重置造成界面或进度条闪烁。
  3. 严禁给 AI 回复重新引入 `brief` 截断或 `展开全文` 折叠；计划卡片完成后必须保持展开常驻。
  4. 引用消息、代码片段、`@文件` 与修改计划一律通过 `BridgeApp.addComposerContextChip` 渲染附件芯片，禁止向 `#inp` 倾倒原文；会话/分组点位严格执行 `running > interrupted > unread` 互斥。
  5. 每次前端改动同步更新 `index.html`、`static/sw.js`、`static/app/ui.js` 与 `static/ui-kit.html` 的 `?v=X.Y` 版本号，并通过 `/static/ui-kit.html` 与无头 Edge CDP 回归校验后上线。
