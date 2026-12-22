# Agent Bridge 交互体验与零闪烁工程规范

本文档与 [`UI_DESIGN_SPEC.md`](UI_DESIGN_SPEC.md) 配套，规范 Agent Bridge 的核心实时渲染机制、状态流转契约与前端性能底线，所有前后端改动均须满足下列约束。

---

## 1. 零闪烁原地 DOM 协调（Zero-Flicker In-Place Reconciliation）

**核心红线**：在实时 SSE 推送、轮询刷新（`loadConv`）、思考步骤追加或计划进度更新路径上，**严禁对仍活跃的容器执行粗暴的 `innerHTML = ''` 销毁重建**；必须复用已有 DOM 节点，保证滚动位置、折叠状态与 CSS 过渡动画连续不中断。

1. **实时流四槽位结构（`#sseStreamHost`）**：
   - [`static/app/main.js`](../static/app/main.js) 中 `renderSseStream()` 将实时流宿主锁定为固定 4 个槽位：`steps`（思考/工具折叠器）、`plan`（实时 `.ab-steps-card`）、`text`（`.msg.model` Markdown 正文，外加右侧 `ABUI.msgFooter`）、`foot`（占位/状态）。
   - 未更换会话时仅对比/更新受影响的槽位；切换会话时通过 `resetSseStreamDom()` 统一清理。
2. **计划进度卡原地推进（`BridgeCards.updatePlanStepsCard`）**：
   - [`static/app/cards.js`](../static/app/cards.js) 导出的 `BridgeCards.updatePlanStepsCard(cardEl, planSteps, opt)` 原地更新徽章文本（`${done}/${total}`）、`.ab-progress-fill` 宽度以及 `.ab-pstep-list` 子节点，保留卡片与进度条 DOM 引用不变，从而激活 `transition: width 380ms var(--ease-decel)` 平滑动画。
   - 会话外置卡片容器 `#convCardsHost` 与独立计划卡通过键值签名与 `BridgeCards.updatePlanStepsCard` 进行原地协调，杜绝轮询导致的整卡闪烁。
3. **思考披露组件协调（`reconcileStepsWrap`）**：
   - 保持 `.steps-wrap` 当前 `open` 状态（默认收起），仅增量更新 `.steps-summary`、`steps-latest`（如有）与 `.steps-list` 内部行内容；`.steps-list` 自带 `max-height: 196px; overflow-y: auto` 滚动区，新增步骤不引起外层对话流剧烈跳动。

---

## 2. 60fps 自适应流式与原子完成交接（Smooth Streaming & Atomic Handoff）

1. **Adaptive 60fps Typewriter**：
   - SSE 收到增量文本片段后写入 `sseStreamTargetText`，由基于 `requestAnimationFrame` 的自适应步进器平滑追赶 `sseStreamRenderedLen`：追赶差值小时逐字符温润推进，爆发大块增量或临近收尾时自动放大单帧步长，兼顾丝滑打字手感与及时完整输出。
2. **原子化 SSE -> Transcript 交接（`sseHandOffPending`）**：
   - 回合结束事件到达时：先刷新并渲染最终完整文本（`renderSseStream({ flush: true })`），设置 **`sseHandOffPending = true`** 并缓存已完成计划至 **`lastTurnCompletedPlan`**，保持实时流视觉在屏直至异步 `loadConv(targetId, { silent: true, forceRefresh: true })` 真正拿回包含最终消息的正式记录。
   - 在正式消息渲染完成后再于同一帧清空 `sseHandOffPending` 并隐藏 `#sseStreamHost`，彻底消除完成瞬间“内容闪没 -> 重现”的空白闪烁。
3. **ACP/Codex 故障容错、进程自愈续接、持久化队列与零闪断 SSE 重连**：
   - `agy_bridge.py` 在 `_agy_drive_acp_turn()` 收到 `session/prompt` 返回或子进程意外退出（`proc.poll()`/`line is None`）时，结合实时态与 `_agy_inspect_turn_tail()` 校验回合是否真正结束；若检测到工具输出后异常中止且尚余重连配额，支持**同进程续接或自动重连新开 ACP 会话**触发最多 `2` 次 **`AGY_AUTO_RESUME_MARKER`** 无缝续接（`read_transcript_bundle()` 自动隐藏内部提示并合并上下文）。
   - Codex 驱动 `_codex_drive_turn()` 增加空闲超时看门狗（`CODEX_IDLE_TIMEOUT_S`）与退出前全量 `_snapshot_codex_wal()` 快照保护（含 `planSteps`）；`session_recover()` 在发送恢复指令时不覆盖新回合 WAL，并在 `continue` 提示中附带计划完成进度上下文。
   - [`bridge/turn_queue.py`](../bridge/turn_queue.py) 为 `TurnQueueManager` 增加基于 [`bridge/wal.py`](../bridge/wal.py) 的 `data/turn_queues.json` 原子持久化（含 Windows 临时文件锁冲突退避重试与残余清理）；SSE 发送队列通过 `_put_sse_queue_ring()` 实行满队淘汰最旧项防丢失终态事件，`_serve_sse_local()` 在 `Last-Event-ID` 补发完终态或队列排空后准确投递中断/完成信号。
   - 前端 `syncSseStream()` 在 SSE 瞬断时执行 **`closeSse({ preserveDom: true })`**，保留 `#sseStreamHost` 已渲染正文与计划卡绝不闪白清空，并通过指数退避（`sseRetryAfterTs`）及 `online`/`visibilitychange` 事件自愈重连（带 `Last-Event-ID` 无缝续流）。

---

## 3. 计划进度持久化契约（Persistent Plan Lifecycle）

AI 完成回复、页面刷新、重开软件重进会话或守护进程重启后，计划进度卡片**不得消失或自发折叠**，也不得等待下一轮 `update_steps` 事件才重新绘制。

1. **后端多源解析与活跃回填（[`bridge/interactions.py`](../bridge/interactions.py)、[`agy_bridge.py`](../agy_bridge.py)）**：
   - `normalize_agy_steps()` / `normalize_codex_plan()` 与 `normalize_agy_ask_question()` 通过 `_coerce_json_list()` 兼容列表、JSON 编码字符串以及截断 JSON 对象恢复，确保 `transcript.jsonl` 与桌面端日志可直接解析出完整计划步骤。
   - `read_transcript_bundle()` 对带 `truncated_fields: ["tool_calls"]` 的记录通过 `transcript_full.jsonl` 基于 `step_index`/`created_at` 与 24 条滑窗环形缓冲的游标对齐读取未截断 `tool_calls`；在所有 `is_active`（含 Bridge 托管与桌面端运行）状态下均按 `live_state -> live_wal -> transcript -> turn_plans.json` 多级回填 `livePlanSteps`，并同步回写 `codex_transcript` 各历史/活跃回合的计划步骤。
   - `_serve_sse_local()` 在建立 SSE 连接下发首帧 `snapshot` 时，若内存实时态尚未写入 `planSteps`，自动回补 `live_wal` / `read_transcript_bundle` / `turn_plans.json`，保证重进进行中会话首屏即刻渲染当前计划卡；`_agy_progress_info` 与 Codex 元信息将 `_turn_plans_ver` 纳入 `progressSig` 感知。
   - 通过线程安全的 `_TURN_PLANS_LOCK` 与 `_TURN_PLANS_PATH`（`data/turn_plans.json`）提供 `_record_turn_plan(...)` 与 `_lookup_turn_plan(...)`，并在 `read_transcript_bundle` 与 `codex_transcript` 读取记录时回填每个会话回合的计划步骤及顶层 **`lastTurnPlanSteps`** 兜底。
2. **前端缓存持久化与重进还原（[`static/app/idb.js`](../static/app/idb.js)、[`static/app/main.js`](../static/app/main.js)）**：
   - `fetchAndCacheTranscript()` 与 `BridgeIDB.saveTranscript()`（`TRANSCRIPT_SCHEMA_VER = 2`）完整落盘并读取 `livePlanSteps`、`lastTurnPlanSteps`、`lastTurnPlanExplanation` 及消息内嵌 `planSteps`。
   - `hydratePlanStateFromPayload()` 同时服务于 `applyTranscriptUiState()` 与 `loadConv()` 缓存秒开/签名早退（`sigMatch`）路径；`curOrphanPlanSteps` 与 `lastTurnCompletedPlan` 在消息尚未落入正式记录的时间窗内维持计划卡片；`BridgeCards.renderPlanStepsCard` 移除完成即折叠逻辑，保持 `done/total`（如 `5/5`）常驻可见且不显示冗余百分比。
3. **新回合计划隔离防串台契约（`v6.8`）**：
   - 在上一轮已包含完成计划卡片（如 `6/6`）的会话中发出新消息后，在新 `USER_INPUT` / `userMessage` 落盘前的时间窗内，前端 `hydratePlanStateFromPayload()` **禁止**在 `isRunningNow` 状态下从 `activeTurnModelPlan` 回填上一轮已绑定到旧消息上的计划，同时按 `turnUserTs` 隔离 `lastTurnCompletedPlan` 并在发送/队列接管/引导/恢复启动时立即清空上轮瞬态计划；后端 `read_transcript_bundle()`、`codex_transcript()` 与 `_serve_sse_local()` 在检测到 `live_turn_ts` 超前于转录末轮时，先将旧轮计划锚定至旧模型消息并启用 `strict_min` / WAL 时间戳校验，杜绝旧计划短暂闪现到 `正在思考…` 下方后再消失。

---

## 4. 全文无截断契约（No Auto-Collapse）

- **禁止后端片段化截断与前端 `展开全文`**：
  - `AGENTS.agy.transcript` 与 `AGENTS.codex.transcript` 请求参数禁止携带 `brief=500`；[`agy_bridge.py`](../agy_bridge.py) 内 `read_transcript_bundle`、`_items_from_sqlite` 与 `_items_from_rollout` 文本上限统一提升至 `cap = 200000`，确保单轮完整回复直出、绝不在输出结束后自发折叠为 `"展开全文"`。
- **代码块紧凑折叠**：仅当单个代码块超过 `48` 行时提供展开按钮，标题栏不堆叠冗余行数文字。

---

## 5. 会话与项目状态严格互斥优先级

状态判定严格遵循单一优先级链：**`running > interrupted > unread`**。

1. **单会话条目（`.session-item`）**：
   - 当 `effectiveSessionLive(s)` 判定为运行中（显示 `.s-run-dot`）或等待确认中断（显示 `.s-int-dot`）时，[`isUnread(s)`](../static/app/main.js) **必须返回 `false`**，严禁同一会话同时渲染绿色呼吸点与未读蓝点（`.udot`）。
2. **项目分组头（`.group-header`）**：
   - 分组**展开（`.open`）**时，分组头始终不显示状态点或 `.udot`，避免与组内子会话点位重复；
   - 分组**收起**时，按组内所有会话的 `hasRun > hasInt > hasUnread` 至多展示一个指示点。

---

## 6. 非破坏性上下文引用（Context Chips over Text Stuffing）

**工程红线**：任何“引用 / 修改计划 / 添加工作区文件 / Slash 模板”操作均**不得清空或直接把大段 Markdown 塞入 `#inp` 文本框**。

1. 统一入口：`BridgeApp.addComposerContextChip(rawCtx)` 维护 `pendingContexts` 数组，并按消息维度持久化草稿。
2. UI 呈现：调用 `ABUI.contextChip({ idx, kind, title, meta, preview, tooltip })` 渲染可单独移除的紧凑芯片至 `#attPreview`（覆盖 `quote` 引用消息、`code` 代码片段、`file` 工作区 `@file` 引用、`plan` 实施计划修订）。
3. 发送编码：`send()` 时将 `pendingContexts` 序列化为结构化 `<referenced_context>` 前缀并与用户实际输入的 `#inp.value` 合并提交，彻底保持输入框纯净。

---

## 7. 首屏无白闪与暗色过渡幕布（Anti-White-Flash & Dark Curtain）

1. **首屏关键 CSS 与 Manifest**：
   - [`index.html`](../index.html) 与 [`static/ui-kit.html`](../static/ui-kit.html) `<head>` 顶部注入 `#abCriticalStyle`（`background: #131314; color: #e3e3e3;`）及 `#metaThemeColor`（默认 `#131314`），外部样式到达前即呈现暗色背景而非刺眼白屏；[`static/manifest.json`](../static/manifest.json) 同步使用 `#131314` 作为 `background_color` 与 `theme_color`。
2. **Versioned Cache-First Service Worker**：
   - [`static/sw.js`](../static/sw.js) 对所有携带 `?v=` 的静态资源、字体与 `marked.min.js` 采用 **Cache-First**；[`agy_bridge.py`](../agy_bridge.py) 对版本号匹配的静态资源下发 `Cache-Control: public, max-age=31536000, immutable`；对根 HTML 使用 `450ms` 超时竞争缓存兜底（`networkWithCacheFallback`），大幅缩短冷启动与弱网首屏等待。
3. **嵌入式网页黑屏幕布（`.web-frame-curtain`）**：
   - `.web-frame-host` 与 `iframe.web-frame` 背景统一采用 `--curtain-bg: #131314`；[`static/app/mounts.js`](../static/app/mounts.js) 通过 `ensureFrameCurtain()` 在首次加载及重新加载（`reload`）期间覆盖深灰黑幕与旋转指示器，并在 `load` / `error` 或兜底超时后柔和淡出，杜绝嵌入本地页面时的长白屏。

---

## 8. HTTP/1.1 连接预算、非阻塞 SWR 与防误报网络状态

浏览器对同源（`host:port`）HTTP/1.1 连接存在 6 条并发上限。自挂载本机（如在 `127.0.0.1:8765` 应用页内打开 `127.0.0.1:8765`）时若内外页同时占满长连接与慢接口，将导致加载阻塞与误判弱网。所有网络路径须遵守以下契约：

1. **后端非阻塞 SWR（[`bridge/quota.py`](../bridge/quota.py)、[`agy_bridge.py`](../agy_bridge.py)）**：
   - `fetch_agy_quota` / `fetch_codex_quota` 默认请求（`force=False`）走 `_run_cached_singleflight` 非阻塞模式：命中缓存、上次有效结果（`stale=True`）或本地 Codex JSONL 快照时立刻返回，冷启动无数据时立即返回 `{ ok: true, pending: true, refreshing: true, metrics: [] }`，仅在后台单飞线程异步拉取外部接口（单次 HTTP 超时收紧至 `4.5s`）。前端 `loadQuota()` 识别 `pending/refreshing` 后于 `3.2s` 后静音回补一次。
   - `build_all_mounts(force=False)`（`GET /api/mounts/all`）对本机挂载实时读取（`<1ms`），对远端节点使用 `20s` `_REMOTE_MOUNTS_CACHE` SWR 缓存并在后台并发探测；仅显式携带 `?fresh=1` 时同步探测远端。
   - `bridge/web_proxy.py` 的 `_stream_sse_body` 在透传 SSE 响应时放宽读取超时并在通道结束时优雅退出。
2. **前端 SSE 与内嵌限流（[`static/app/webhooks.js`](../static/app/webhooks.js)、[`static/app/main.js`](../static/app/main.js)）**：
   - `BridgeWebhooks` 仅在 `#eventsModal` 打开或（顶层窗口且用户开启桌面通知且已获授权）时连接 `/api/events/stream`；关闭弹窗且未开启桌面通知时主动断开，避免常态占用持久化 SSE 槽位。
   - 切入应用视图（`webMode = true`）时主动挂起会话 SSE 并停止后台对话预加载，离开应用视图切回运行中会话时自动恢复。
   - 当运行在内嵌 iframe（`IS_EMBEDDED_FRAME = window.self !== window.top`）中时，禁止重复注册 Service Worker、禁止后台对话预加载、延迟 `/api/mounts/all` 加载至实际打开应用页，并将后台轮询周期加倍。
3. **精准弱网评估与发送区分**：
   - `isRttSamplePath()` 仅对本机轻量 `GET` 控制面接口（剔除 `/quota`、`/mounts/all`、`/client/launch`、`/fs/`、`/local-file`、`/artifacts/`、`/attachments/`、`/transcript/` 及 `/api/n/*` 远端转发）采样 `rttEma`；本地响应 `<350ms` 立即清零 `weakNetUntil`。
   - `window.send()` 对话发送超时放宽至 `45000ms`（覆盖冷启动 ACP 会话握手）；遇到 `AbortError` 不重复提交且不写入离线队列，仅在 `navigator.onLine === false` 或 `/api/admin/status` 探活确实不可达时才写入 `BridgeIDB` `outbox` 并提示断网排队。

---

## 9. 单一入口收敛、首行新建会话与移动端零顶部空白契约

1. **单一入口与零重复收敛**：
   - 底部输入舱 `.composer-bar` 独占运行模式（`#compModeBtn`）、快捷工具与持久目标（`#attBtn` -> `#attMenu`）以及模型/思考深度切换（`#hdrModelBtn` 紧邻 `#sendBtn` 左侧，桌面向上展开 `.comp-model-pop`）；
   - 桌面端沿用会话右上角 `#moreBtn`，左侧边栏常驻提供会话、工作区与 `#webMountsBtn` 应用切换（支持在应用首页与对话/应用页之间往返切换）；折叠侧栏后由 `.side-expand-btn` 及嵌入式查看器 `#webViewerMorePop`「展开侧边栏」恢复。桌面端支持 `Ctrl+B`（非输入焦点）收起/展开侧栏（`<= 820px` 窄窗下返回会话列表）并在 `Ctrl+K` 命令面板提供「返回会话列表」与「收起/展开侧边栏」动作；移动端底栏提供「对话、应用、操作」，长按会话可以置顶、归档或打开该会话的工作区；
   - 侧栏列表首行 `.side-new-chat-row` 保留「新建会话」。「已归档」在会话列表首行右侧。底栏面板提供 Agent 启动、通知中心、版本更新、主题和当前应用操作。
2. **移动端零顶部空白与单行顶栏**：
   - 页面 `<meta name="viewport">` 不启用 `viewport-fit=cover`，全站顶栏不使用 `env(safe-area-inset-top)`，防止系统状态栏下方重复预留顶部空白；
   - [`syncMobileViewport()`](../static/app/main.js) 在非键盘弹出态将 `--vvt` 钳位为 `0px` 并重置 `window.scrollTo(0, 0)`，同步更新 `#metaThemeColor` 匹配当前移动端视图（列表 `--bg-sidebar` / 对话与网页 `--bg-app`）；
   - 移动端保留顶部 Agent 与节点选择。底栏占用独立空间，滚动区、输入舱和工作区抽屉均在其上方结束。键盘打开时收起底栏。打开嵌入式应用时收起桥的底栏并释放占用高度，由悬浮控件提供返回应用列表和应用操作。返回列表后恢复底栏。工作区始终绑定长按选中的会话。

3. **移动端零顶部返回键、手势与浮层历史（`v7.15`）**：移除应用页（`#webHomeView`）与 AI 对话顶栏（`.chat-header`）左上角 `.back-btn` 返回小按钮，统一由系统侧滑返回、页面水平边缘滑动手势（`36px` 触发带，`>= 64px` 横向判定，避开附件芯片与宽表格）以及底栏「对话」承接返回（嵌入式应用保留 `#webFloatCtrl` 悬浮胶囊避免 iframe 截获手势）。操作面板、长按菜单、模型面板、常用对话框和工作区抽屉跟随浏览器历史。返回先关闭最上层的浮层，连续返回再切换页面。在同一页面前进时恢复对应浮层，保留应用查看器及会话状态。面板内指令直接打开另一页面或对话框时，目的地接用该历史位置。页面边缘水平手势与浏览器前进、返回使用同一条历史。

---

## 10. 本地超链接与多媒体应用内安全预览契约（Local Links & Range Media）

现代浏览器严禁从 `http(s)://` 页面跳转 `file://` 本地协议，且手机/Tailscale 远程访问与多节点代理时本地文件位于宿主节点。系统遵循以下安全拦截与流式预览契约：

1. **受控白名单与敏感路径隔离（[`workspace_fs.py`](../workspace_fs.py)、[`agy_bridge.py`](../agy_bridge.py)）**：
   - `GET/HEAD /api/local-file` 通过 `resolve_local_file()` 与 `_collect_local_file_roots()` 严格限定只读访问服务端已知工作区、Antigravity `brain` / `builtin` / `browser_recordings`、`~/.agents`、Codex 受限子目录、附件 `uploads` 与临时目录（安全媒体/文档后缀或已知工具目录）；拒绝系统盘越权（`403 SANDBOX_DENIED`），并拦截 `.env*`（放行 `.env.example`/`.sample`/`.template`）、`.pem`/`.key`/`.pfx` 与 `.ssh`/`.aws`/`auth.json` 等敏感凭据（`403 SENSITIVE_DENIED`）。
   - Codex 项目外的截图优先存入工作区或附件。已有外置导出目录可由本机维护者在运行目录 `data/private/preview-sources.json` 按会话 ID 配置绝对目录列表。仅允许该线程助手消息已内嵌引用、内容与格式匹配的本地位图，单张上限 12 MiB。用户文字、工具输出中的路径和工作区提示不授权。原工具快照仍可独立恢复。移除配置即撤销外置文件读取，不改变已保存在历史中的快照。
   - 对 `text/html` 与 `image/svg+xml` 原始内容下发 `Content-Security-Policy: sandbox; ...` 与 `X-Content-Type-Options: nosniff`。
2. **HTTP `206 Partial Content` 分片流与多节点透明代理**：
   - `_serve_file` 统一支持 `Accept-Ranges: bytes`、`Range` 单段分片流（64KB chunk streaming，返回 `206` 或越界 `416`）、RFC 5987 非 ASCII 中文文件名 `Content-Disposition` 编码，并安全吞掉播放器拖拽引发的 `BrokenPipeError`/`ConnectionResetError`。
   - `_node_route` 通过 `_proxy_stream_remote` 对远端节点 `/api/local-file?mode=raw`、`/api/attachments/` 与 `/api/artifacts/` 透传 `Range`、`If-None-Match` 与 `HEAD` 请求。
3. **Markdown 改写、分级预览器与生命周期清理（[`static/app/main.js`](../static/app/main.js)）**：
   - `preprocessCompactMd()` 自动为非代码块/非链接内的裸 `file:///...` 补齐 `<...>` 自动链接；`marked` `renderer.link` / `renderer.image` 接管 `file:///`、绝对本地路径、工作区相对路径与 `conversation://<cid>` 链接；内联本地图片直出受控代理 URL，点击弹出增强版 `ABUI.lightbox`（带标题、下载、复制路径与 `@引用芯片`）。
   - `openLocalFileLink()` 对视频（`.mp4/.webm/.mov`）、音频（`.mp3/.wav`）、PDF（`.pdf`）、Markdown（支持渲染/源码行号视图切换）及代码/文本（支持 `#L120-L145` / `:120:5` 行号高亮、1MB 以上目标行窗口切片与平滑滚动居中）统一在 `#filePreviewModal` 渲染；`ABUI.modal.close()` 关闭弹窗时强制暂停并卸载 `<video>` / `<audio>` 释放流连接。

---

## 11. 原生 Codex 风格会话打断与继续、引导（Steer）及容错消息队列契约

### 跨设备投递与消息回执

- 主会话与分屏共用发送流程。目标绑定设备、Agent 与会话，草稿、附件、乐观条目及回执按原目标处理。历史记录指向的设备即使暂时不在设备目录，也保留其目标。离线时只保存草稿，设备恢复后手动发送。
- 发出前在浏览器 IndexedDB 中写入原消息、附件编号、引用和 `mid`。目标服务在 `data/send_receipts.sqlite3` 预留 `(agent, sid, mid)`，再向 Agent 投递。保存内容指纹及必要状态，不保存正文或队列快照。新请求清理超过七天的记录。并发的同编号请求不得重复执行，内容冲突拒绝。
- 回包丢失、刷新、切换网络后，向原设备查询 `GET /api/send-status?agent=…&id=…&mid=…`。已接收则刷新原会话与队列。未确认时保留「待核对」，不自动重发。仅在目标明确返回 `missing` 时，对新协议、未满 24 小时的记录开放手动同编号重试。无法核实时可复制原文、移除本地记录。移除本地记录不会撤回已经发出的指令。
- 修改、移除、撤回和引导时携带条目原版本 `expectedUpdatedAt`。桥接队列在写锁中比对版本。并发冲突保留用户正在编辑的内容，回填服务端最新队列。桌面端只读条目可复制正文到草稿。通过 `tests/test_send_receipts.py` 和 `tests/send_receipts_browser.py` 回归。

参考 OpenAI Codex 原生会话控制流，系统在 Antigravity、Codex 与 WorkBuddy 三端统一执行以下打断、继续、引导与容错排队契约：

1. **原生单槽位输入舱主按钮与「发送后引导」多队列流（[`static/app/main.js`](../static/app/main.js)、[`index.html`](../index.html)）**：
   - **单一槽位 `#sendBtn`（发送与停止绝不并存，未发送前绝不预先出现「引导」按钮）**：
     - **运行中 + 空输入**：`#sendBtn` 维持圆形停止形态（`.is-stop`），点击立即执行暂停中断。
     - **运行中 + 已输入文本/附件/上下文**：`#sendBtn` 原地切换为向上发送箭头（「加入待发送队列（Enter）」）；按 `Enter` 提交后立即以乐观占位写入输入舱上方多条队列托盘 `#queuedTurnsTray`，清空输入框并将 `#sendBtn` 切回停止形态（`■`），支持连续排队多条消息（`#1`、`#2`、`#3`…）且不向 `#msgList` 闪烁插入临时气泡。
   - **快捷键与 Codex 式队列编辑**：桌面端按 `Enter` 发送或加入队列、`Shift+Enter` 换行；输入舱为空时按 `Alt+ArrowUp` 可将最后一条待发送消息快速撤回（`recall`）至输入舱继续编辑；每条已入队消息行右侧提供「引导」（`.qt-steer-btn`）、「编辑」（调用 `/api/queue` `edit_start` 锁定该条，暂存当前草稿并将该排队条目正文、附件与上下文芯片放回主输入舱 `#inp`，支持 `/` 斜杠技能与附件增删；按发送或 `Enter` 调用 `edit` 放回原位且序号顺序不变；按 `Esc` 或「取消编辑」调用 `edit_cancel` 恢复原草稿）与「取消」（移除该条排队）动作。
   - **附件上传与会话隔离（`v7.20`）**：选定附件后在 `#attPreview` 立即显示本地预览、等待或进度。手机、触屏与弱网逐个上传，其他设备最多同时传两个。按实际传输速度调整分块大小。发送、加入队列或保存排队编辑前检查当前会话的全部任务。上传失败须先重试或移除。上传绑定发起时的 `(nodeId, tab, cid)`，离开普通会话后完成的附件只写回原会话草稿。取消队列编辑会取消该编辑中尚未完成的上传。
   - **断线与结果恢复**。`static/app/uploads.js` 使用随机上传编号、`GET /api/upload-status` 和 `POST /api/upload-chunk`。收到新进度后重置 60 秒空闲计时。断网等待恢复，暂时性错误最多自动重试三次。普通会话按设备、Agent、会话和上传编号保存进度索引。刷新后先查询目标节点，已完成时只取回执。部分完成时重新选择原文件，使用 SHA-256 验证实际传输内容后续传。缺少 Web Crypto 的私网 HTTP 页面使用本地 Worker 验证。无法取得摘要时使用新编号重新上传。旧节点使用原 multipart 接口，回执不明时不自动重传。
   - **附件恢复与投放**。默认不持久化文件内容。可从输入舱的加号菜单开启「附件恢复」，按浏览器在 IndexedDB 暂存未完成的附件，合计上限 50 MB，有效期 24 小时。完成、取消或关闭开关时清除相应文件。排队编辑不使用持久化。桌面拖入文件可选择「附到消息」「放入工作区」「引用已有文件」。写入前确认目标，`POST /api/fs/import-attachment` 在目标节点核对会话工作区，只在其 `BridgeImports` 子目录排他创建文件。同名时由用户确认另存，恢复后需要重新确认写入。引用已有文件只打开工作区搜索并通过芯片引用，不上传。
   - **服务端回执**：每个分块最多 512 KiB，每个附件最多 25 MiB。入口转发的进度由 `/api/attachments/progress` 提示，以目标节点实际确认的位置为准。未完成文件和回执保留 24 小时，容量不足时可提前回收长时间空闲的记录。原生 Codex 图片步骤与历史附件仍由原有侧表合并显示。
    - **AI 专用提示词脚手架与内部通知渲染隐藏（`v7.6`）**：发送至 AI 的底层提示词仍完整保留 `[附件列表]` 路径清单及 `[附件文件内容:]` / `[附件预览:]` 摘录块以确保多模态/文件读取正常；前端与转录合并层（`attachments.strip_prompt_attachment_scaffolding()` 与 `cleanUserDisplayText()`）在渲染与复制/引用时自动剥离该脚手架文本与纯附件默认占位句并兜底恢复缺失芯片，用户气泡仅展示整洁图片/文件芯片与真实正文，同时过滤 Antigravity 内部生命周期重启 `[Notice]` 噪声、子代理回信与 Codex 注入伪用户指令并支持纯附件消息重试。
2. **非破坏性打断与温和恢复闭环（`stopConv` / `session_recover` / [`static/app/cards.js`](../static/app/cards.js)）**：
   - `window.stopConv()` **绝不清空 `#inp` 草稿、`pendingAtts` 与 `pendingContexts`**；当 SSE 存在已输出流式文本时先 `flush` 至视口并用 `sseHandOffPending` 等待 `/api/transcript` 原地合流，消除收尾闪烁；消息脚注显示柔和 **`<span class="tag sub">已暂停</span>`** 徽章。
   - 会话停止、异常中断或服务重启恢复现场（`_turn_mark_interrupted` / `_turn_recover_interrupted_on_startup`）后自动暂停非空队列（`curQueuePaused = true`），并在底部渲染 `.ab-recover-card`（手动停止为冷静 `.is-paused`「已暂停生成」）：存在待发送队列时明确区分主按钮 **「继续当前任务」**（`action: 'continue'`，无队列时为「继续生成 / 继续」）与 Tonal **「发送排队消息」**（`action: 'resume_queue'`）以及重试、忽略图标按钮；**当恢复卡片在屏时，排队托盘自动隐藏重复的「恢复队列」播放图标并按运行态切换每条按钮文案（运行中「引导」/ 非运行「立即发」/ 乐观入队禁用态「同步中」）**，点击任一恢复动作立即锁定卡片与排队托盘为「恢复中…」态，防止 ACP 冷启动期间误点已出队的旧条目。
3. **无损队列持久化、零失真编辑与并发容错（[`bridge/turn_queue.py`](../bridge/turn_queue.py)、[`agy_bridge.py`](../agy_bridge.py)）**：
   - 队列条目完整保存 `rawText`、`contexts`、`attachments` 与 `attMetas`（附件元数据），队列托盘在 `.qt-body` 中展示 2 行自适应正文与 `@文件`/附件微徽章（`.qt-meta-pill`）；Codex 式回箱编辑在后端 `TurnQueueManager` 维护 `_editing` 暂挂锁（防止当前条到达队首时在编辑中误触发自动派遣），并配合前端 `queueMutVer` 版本号与 `syncHotTranscriptQueue` 防止后台轮询还原过期文案；亦可通过 `Alt+ArrowUp` 调用 `POST /api/queue` `action: 'recall'` 无损还原原始正文、上下文芯片与附件。
   - `TurnQueueManager` 提供原子 `restore_front()`、`set_paused()` 与 `transfer_session()`（支持草稿 ID 晋升真实会话 ID 后无缝继承排队与暂停态）；`/api/queue` 执行 `steer` 或派遣下一步若遇 RPC/子进程失败，强制回滚至队首确保零丢指令。
   - **引导超时自愈、防重影队列与错误态自动对账（`v7.7`）**：
     - AGY 与 Codex 在运行态触发 `steer` 时将待切换指令暂存于当前活跃回合 `state["pending_steer_item"]`（或 Codex `pending_steer_on_start`），**不再以新 ID 重复留存在可见排队列表中制造双份重影**，并在 `agy_stop`/`codex_stop`/`finally`/僵尸回收路径确保异常中断时无损回退至队首；同时为 `steer_cancel` 增设看门狗超时（`AGY_STEER_CANCEL_TIMEOUT_S`，默认 `8s`）与 `respawning` 护栏，若底层 `session/cancel` 或 `turn/interrupt` 无响应则自动强关假死进程并重建会话无缝切换执行引导指令，杜绝 79 分钟级僵死挂起。
     - `session_recover()` 保持幂等（会话已运行直接清中断态并返回 `alreadyRunning: true`，`resume_queue` 出队即广播 `queue_updated` 且同时返回 `item` 与 `dispatchedItem`）；`POST /api/queue` 与 `POST /api/sessions/recover` 的全部错误响应均通过 `_queue_err_json` 携带权威 `queuedMessages`、`queuePaused`、`live` 及 `code`/`alreadyGone`（含拦截未落盘 `opt_*` 占位项），前端收到失败或 `QUEUE_ITEM_GONE` 时立即原子对账并静默刷新，自愈清理过期队列与卡片，不再滞留报错死按钮。
   - **Codex 早期停止护栏与连续回合 SSE 无缝交接**：当 Codex 会话尚未收到 `turn/started`（`turn_id == ""`）即收到停止指令时，`codex_stop` 返回 `method: "bridge-deferred"` 并标记 `interrupt_on_turn_started = True` + 5 秒进程看门狗兜底，严禁另起进程触发 `thread-writer-locks` 冲突；服务端连续消化队列下一条指令时发送 `{"type": "turn_handoff"}` 保持同一条 SSE 连接不中断。
   - **Codex 桌面端持锁时的跨端投递（`v7.18`）**：Bridge 自己管理的回合仍可引导和排队。桌面端持有写锁时，无论回合空闲还是运行中，Bridge 通过 `thread/queue/add` 投递文字、引用和图片。若锁在恢复会话时才出现，也走同一流程。以 `clientUserMessageId` 核对原生回执、队列和历史消息。投递前保存本地记录，回执不明时显示待确认并停止重发。仅在服务明确拒绝或尚未发出时退回桥接队列，后台重试三次仍失败则暂停队列。
   - **恢复与接续**：启动时恢复未暂停、未中断的 Codex 桥接积压。桌面端持锁期间只读观察原生队列，持锁者退出后只接续由桥投递且仍在队首的原生 ID。只在真实回合开始后显示运行、停止按钮与实时进度。原生项支持版本核对后编辑与删除，保留附件和引用。桌面端持锁时禁用跨进程引导与立即发。可执行 `python tests/codex_writer_e2e.py <codex.exe路径>` 进行隔离双进程回归，使用本地模型替身。

---

## 12. 精确执行步数统计、切出重进零截断及 5 分钟活跃扫光契约

1. **精确计量「一次思考 / 一次工具执行 = +1 步」**：
   - Antigravity ACP（`_agy_handle_session_update`）、Codex CLI/App Server（`_codex_record_notification_step`）与 WorkBuddy（`wb_api.py`）对流式连续 `thought` / `reasoning` chunk 赋予单段稳定 `step.id`，仅在同一思维块首次开启时计为 `+1` 步，严禁将流式 token 分片误算为多步导致步数虚高。
   - Antigravity `transcript.jsonl` 解析（`read_transcript_bundle`）取消 `and not is_final` 限制，保留全部 `PLANNER_RESPONSE` 中的真实思考步骤；Codex 解析（`_items_from_sqlite` / `_items_from_rollout`）即使在加密无摘要 `reasoning`（`summary: []`）或 `subAgentActivity` / `imageView` / `contextCompaction` / `sleep` 场景下亦精确记步并按稳定 `id` 与内存实时步骤去重融合。
2. **消除 `20 / 40 / 60` 截断与切出重进步数回退**：
   - 将前后端单轮保留上限统一提升至 `MAX_TURN_STEPS_KEEP = 500` 并透传未截断整数字段 `liveStepCount`、`stepCount` 与 `turnCommittedStepCount`，彻底根除 40 步切回首页重进跌回 20 步的问题；SSE 每收到 `step` / `snapshot` 即同步更新前端 `hotTranscript` 缓存，切回首页秒级重进时零延迟呈现最新精准步数。
   - `dedupeSseAgainstMessages()` 区分 `desktop` 与 `bridge` 数据源，采用 `committedById` + `stepCount` 准确对齐跨消息边界的实时步骤数。
3. **「真实状态 + 5 分钟活跃窗口」扫光反馈闭环与子代理静默保活（`v7.4`）**：
   - 统一 `ACTIVE_EXEC_WINDOW_S = 300`（`ACTIVE_SHIMMER_WINDOW_MS = 300000`）：Antigravity 检查 `transcript.jsonl` 与 `transcript_full.jsonl` 最新修改时间及尾部是否存在未完工具调用（优先校验 `tool_calls` 而非被中期 `content` 误判 idle），Codex 会话列表、详情与 SSE 使用同一套桌面回合判定（`v7.9`）。通过会话历史与 rollout 的回合 ID 和终态判断结束，结合 JSONL 末尾时间戳应对 NTFS 的 `st_mtime` 冻结。已超过活跃窗口的 `inProgress` 回合仍持有实际写锁时，继续显示运行中；单独存在的锁文件不算活跃证据。桌面回合优先发送当前快照与心跳，重连时不复用旧 Bridge 回合的终态。前端保持运行状态、步骤和停止钮，收到较新的会话终态后再完成交接。WorkBuddy 同步过滤超 5 分钟僵尸 `inProgress` 状态。
   - **子代理/后台任务防误杀保活与 SSE `heartbeat` 续航**：`AGY_ACP_IDLE_TIMEOUT_S` 与 `CODEX_IDLE_TIMEOUT_S` 默认放宽至 `1800s`（30 分钟）。主会话等待派生子代理或后台任务时，stdout 无新流式分片；`_agy_drive_acp_turn` 与 `_codex_drive_turn` 静默探测间隔通过只读 `_agy_probe_background_activity` / `_codex_probe_background_activity` 检查子代理对话（递归 `.system_generated/subagents/*.json` + `conversation_summaries` / Codex `threads`）及 `.system_generated/tasks/*.log` 文件写入与状态：只要存在活跃子代理/任务写入或运行态，即刷新 `last_activity_ts` 阻止超时误杀并下发 `{"type": "heartbeat", "summary": "..."}`（同步随 `snapshot.bgSummary` 下发）；并在 `_agy_progress_info` / `agy_session_meta` / `collect` 中计入活跃子代理 `last_modified_time`。
   - 运行中且距最近思考、输出、指令或子代理心跳活动 `<= 5 分钟` 时，思考/执行条带平滑保持 `.steps-wrap.is-live`（0 步阶段挂载 `.is-placeholder` 原地占位），前端收到 `heartbeat` 仅更新 `curLastActivityTs` 与 `sseState.bgSummary`，通过 `reconcileStepsWrap(..., { latestOverride })` 原地刷新 `.steps-latest` 摘要而不增加步数、不重建 DOM；收到实际 `delta`/`step`/`plan`/`done` 后自动清除 `bgSummary`；会话结束或静默超过 5 分钟即自动移除 `.is-live`。

---

## 13. 局域网 / Tailscale 直连优先应用挂载与混合内容自适应契约（`v7.0`）

1. **全量默认直连、零平台中转（[`bridge/web_proxy.py`](../bridge/web_proxy.py)、[`static/app/mounts.js`](../static/app/mounts.js)）**：
   - `WebMountStore` 新增 `openMode`（`'direct' | 'proxy'`），存量旧数据与新挂载应用默认均为 `'direct'`；直连模式下卡片 Favicon 与 `<iframe>` 直接请求目标 Origin，**完全不经由 `agy_bridge.py` 代理转发**，彻底消除与 `:8765` 的 HTTP/1.1 6 并发连接槽争抢及 HTML/CSS 重写开销。
   - 若挂载目标使用环回地址（`127.0.0.1` / `localhost` / `::1`），前端 `resolveDirectTargetUrl()` 自动将主机名替换为当前访问主机名（本机）或所属节点 `node.url` 主机名（远端），并完整保留原始端口（如 `:8443`、`:3000`）。
2. **`:8443` HTTPS 混合内容自动守护与兼容反代优化**：
   - 不硬编码端口：远端反代直连直接使用 `${node.url}/p/<mountId>/...`（同时兼容 `http://...:8765` 与 `https://...:8443`）。
   - `resolveEmbedPlan()` 在 `https://` 入口访问纯 `http://` 目标（或纯 `http://` 远端节点）时，自动安全退回同源 HTTPS 反代（`/p/<id>` 或 `/n/<nid>/p/<id>`）防止浏览器 Mixed Content 拦截；当目标与当前入口同为 `https://` 时直接零中转/去本机中继。
   - 跨域直连模式下隐藏无效的前进/后退菜单项、修复跨域 SPA `#hash` 重载。直连等待 4.5 秒后先撤下幕布，10 秒仍未完成加载才显示 `.web-direct-hint` 并发起连通性检测。慢加载不会自动切换或重载。「临时用反代」只对当前标签生效，关闭后重新打开仍按原设置连接。通过右上角 `…` 菜单手动切换才持久保存，临时反代设为默认时保留当前页面。用安装了 Playwright 和 Edge 的环境执行 `python tests/mount_retry_browser.py` 可验证以上行为。
   - `probe_mount_url` 自动识别 `X-Frame-Options` / `CSP frame-ancestors` 及 Windows 本机端口监听进程的 Defender 防火墙入站 `Block` 规则（返回 `firewallBlocked`、`firewallExe`、`firewallFixCmd`），在连通测试弹窗与直连超时浮层中提供「复制放行命令」并保留反代回退路径；兼容反代通道对 `> 1MB` 上传请求体采用 `_LimitedBodyReader` 64KB 流式直发上游。

3. **TailRemote 独立打开**。TailRemote 的私网 HTTPS 服务会拒绝 iframe。使用已识别的主机地址，或通过应用名和标识识别使用标准私网入口的 TailRemote 卡片。点击卡片、菜单直连和命令面板均直接在新标签打开原地址，保留工作台页面。已有的反代配置不触发内嵌或临时反代。旧链接、刷新、前进和后退只定位应用卡片，等待用户主动连接。运行 `python tests/tailremote_mount_browser.py` 验证手机与桌面端行为。

网页应用启动与刷新时，后台 Agent 可用性检查只调整对话页的默认选项，不得改写当前网页地址、隐藏网页或切回对话列表。

## 工作台 v0.4.41

消息阅读窗口独立于实时回合的接收和确认。拉取 before_idx 或 around_idx 使用只读路径，不改变队列、权限或中断状态。历史窗口通常保留不超过 80 条，选区、焦点和播放中的媒体阻止裁剪。阅读状态按设备、Agent 和会话区分。新的快照可以重置 SSE 代次。未知投递先核对，禁止后台自动重发。移动端浮层按层级返回，工作区先回详情，授权、发布和外部应用不能经前进手势自动触发。详见 [工作台上线说明](WORKBENCH_ROLLOUT.md)。

## 工作台 v0.4.42

执行控制按来源、回合版本和原生能力决定。停止后再发送须有明确确认，禁止将引导自动降级为停止。待核对消息保留原文和附件，按原标识查证。取消编辑只释放当前编辑者的保留。授权请求以来源回合为准，提醒只导航。操作面板、会话详情、子面板按层回退，系统前进不得触发提交。详见[工作台交付清单](WORKBENCH_UX_042.md)。
