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

---

## 3. 计划进度持久化契约（Persistent Plan Lifecycle）

AI 完成回复、页面刷新或守护进程重启后，计划进度卡片**不得消失或自发折叠**。

1. **后端持久化（[`agy_bridge.py`](../agy_bridge.py)）**：
   - 通过线程安全的 `_TURN_PLANS_LOCK` 与 `_TURN_PLANS_PATH`（`data/turn_plans.json`）提供 `_record_turn_plan(...)` 与 `_lookup_turn_plan(...)`，并由 `_turn_plans_ver` 驱动增量 ETag 感知。
   - 在 `_agy_handle_session_update` 与 `_codex_drive_turn` 收到计划更新时同步落盘；在 `read_transcript_bundle` 与 `codex_transcript` 读取记录时回填每个会话回合的计划步骤及顶层 **`lastTurnPlanSteps`** 兜底。
2. **前端常驻与兜底**：
   - `curOrphanPlanSteps` 与 `lastTurnCompletedPlan` 在消息尚未落入记录的时间窗内维持计划卡片；`BridgeCards.renderPlanStepsCard` 移除完成即折叠的 `startCollapsed` 逻辑，保持 `done/total`（如 `5/5`）常驻可见且不显示冗余百分比。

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
