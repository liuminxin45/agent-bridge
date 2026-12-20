# Agent Bridge UI 设计系统与内部组件库规范

本文档定义 Agent Bridge Web/PWA 界面的设计原则、全量设计令牌、纯矢量图标库、内部 UI 组件库（[`static/app/ui.css`](../static/app/ui.css) 与 [`static/app/ui.js`](../static/app/ui.js)）、活体组件调试台（[`/static/ui-kit.html`](../static/ui-kit.html)）及发版约束；全站零闪烁更新与交互契约详见姊妹文档 [`INTERACTION_SPEC.md`](INTERACTION_SPEC.md)。两份文档共同作为后续功能开发与 UI 评审的唯一事实来源。

---

## 1. 设计理念与前端分层架构

### 1.1 核心设计原则
Agent Bridge 参考 **Google Material Design 3 (M3)**、**Gemini Web / Google AI Studio** 与 **Antigravity** 极简交互体系：
- **内容优先、边界退隐**：以纯白 Light 画布（`#ffffff`）或深色画布（`#131314`）配合无边界渐隐浮动顶栏（`border-bottom: none`）取代生硬分割线；**AI 回复取消背景气泡、边框与阴影**，让长文与代码块自然融于画布。
- **消息极简元数据**：隐藏每条消息顶部的角色名与绝对时钟栏（`.m-meta` 已废弃），统一在底部引用操作右侧仅展示 Antigravity 风格相对时间（`just now`、`22m ago`、`1d ago`）。
- **零视觉冗余（Anti-Redundancy）**：杜绝无意义百分比、括号计数及内部路由 ID 噪音——计划卡片仅显示 `done/total`（如 `2/5`），筛选胶囊/组标题/队列标题/代码折叠条均不额外堆积计数或百分比。
- **图标即语义**：工具栏、行内动作与状态控制优先使用 **纯 SVG 图标 + 轻量 M3 Tooltip** 传达意图，杜绝 Unicode Emoji 与冗余文字胶囊。
- **零抖动与同心几何**：锁定导航行高、保证弹出菜单条目间距（`4px`）与内外同心圆角（`16px` 外圆角 − `6px` 内边距 = `10px` 条目圆角），消除悬停加粗、闪烁及高亮贴连碰撞。

### 1.2 前端架构分层（禁止跨层耦合）
1. **底层组件样式层**：[`static/app/ui.css`](../static/app/ui.css)（必须先于 `theme.css` 加载）——定义全量设计令牌（Light/Dark）、基础重置、按钮、菜单间距、分段控件、标签/状态点/额度环、表单控件、5+3 类卡片、导航树、浮层、Toast/Tooltip 与 Queued Tray。
2. **业务领域与布局层**：[`static/app/theme.css`](../static/app/theme.css)（紧随 `ui.css` 加载）——仅承载 `.app-shell`、侧栏缩放/折叠、Agent 三栏切换条、消息气泡/代码块/步骤时间线、Capsule Composer、Web Viewer 与 `@media (max-width: 820px)` 移动端适配覆盖。
3. **内部 UI 组件库 JS**：[`static/app/ui.js`](../static/app/ui.js)（导出 `window.ABUI`，须先于 `cards.js` / `webhooks.js` / `mounts.js` / `updater.js` / `main.js` 加载）——集中管理 SVG 图标注册表、品牌 Logo、HTML 组件构建器以及交互控制器（Toast / M3 Tooltip / Modal / Sheet / Lightbox / Popover / Theme）。
4. **活体组件库调试台**：[`static/ui-kit.html`](../static/ui-kit.html)（运行期直接访问 `/static/ui-kit.html`）——实时渲染全部 Tokens、SVG 图标库、常驻展开菜单间距对照、卡片、树形导航、排队托盘与可交互浮层。

---

## 2. 全量设计令牌体系（Design Tokens）

全部变量声明于 [`static/app/ui.css`](../static/app/ui.css) 的 `:root` 与 `html[data-theme="dark"]`，严禁在组件或内联样式中硬编码颜色值。

### 2.1 Color & Surface Tokens（Light / Dark）

| 语义分类 | 变量名 | Light 值 | Dark 值 | 用途说明 |
| :--- | :--- | :--- | :--- | :--- |
| 画布底色 | `--bg-app` | `#ffffff` | `#131314` | 主工作区、无气泡 AI 回复画布与滚动容器 |
| 侧栏底色 | `--bg-sidebar` | `#f0f4f9` | `#1e1f20` | 侧边栏、应用工具栏背景 |
| 表面/浮层 | `--bg-surface` / `--bg-elevated` | `#ffffff` / `#ffffff` | `#1e1f20` / `#282a2c` | 卡片、弹窗、菜单、悬浮球表面 |
| 次级表面 / 输入舱 | `--bg-surface-2` / `--bg-composer` | `#f0f4f9` / `#f4f7fc` | `#282a2c` / `#1e1f20` | 思考滚动容器、芯片、分组卡、底栏胶囊输入舱 |
| 用户消息 & 停止控件 | `--user-bg` / `--stop-bg` / `--stop-fg` | `#edf2fa` / `#eceff3` / `#e5484d` | `#282a2c` / `#2b2d31` / `#f28b82` | 无边框 Tonal 用户气泡、Antigravity 柔灰停止圆与珊瑚红方块 |
| 加载黑屏幕布 | `--curtain-bg` | `#131314` | `#131314` | 首屏预渲染防白闪底色与挂载网页过渡遮罩 |
| 分段槽/悬停/激活 | `--bg-segment` / `--bg-hover` / `--bg-active` | `#e2e7ef` / `rgba(31,31,31,0.055)` / `#d3e3fd` | `#131314` / `rgba(255,255,255,0.06)` / `rgba(168,199,250,0.18)` | 切换槽、条目 Hover 与激活背景 |
| 文本色阶 | `--ink` / `--ink-secondary` / `--ink-muted` / `--ink-faint` | `#1f1f1f` / `#444746` / `#747775` / `#9aa0a6` | `#e3e3e3` / `#c4c7c5` / `#8e918f` / `#5f6368` | 正文、副文、说明与弱信息 |
| 边框线条 | `--line` / `--line-subtle` / `--line-strong` | `#dde3ea` / `#edf1f7` / `#c4cdd8` | `#333537` / `#282a2c` / `#4a4d52` | 控件边界、微弱分隔与 Hover 强调边 |
| 主题强调 | `--accent` / `--accent-hover` / `--accent-soft` / `--accent-border` / `--accent-ink` | `#0b57d0` / `#0842a0` / `#d3e3fd` / `#a8c7fa` / `#041e49` | `#a8c7fa` / `#8ab4f8` / `rgba(168,199,250,0.16)` / `rgba(168,199,250,0.34)` / `#d3e3fd` | 主动作、Tonal 底色、选中胶囊 |
| 状态色系 | `--ok` / `--warn` / `--danger` / `--plan`（含 `*-bg` / `*-border` / `*-dot`） | `#137333` / `#b06000` / `#c5221f` / `#6750a4` | `#81c995` / `#fdd663` / `#f28b82` / `#d0bcff` | 健康状态、运行点、额度环、Plan 模式 |
| 渐变顶栏 & Tooltip | `--hdr-fade-top` / `--hdr-fade-mid` / `--tip-bg` / `--tip-ink` | `rgba(255,255,255,0.95)` / `.82` / `#2f3133` / `#f8fafd` | `rgba(19,19,20,0.94)` / `.78` / `#e3e3e3` / `#1f1f1f` | 无边界渐隐顶栏与高对比 Plain Tooltip |

### 2.2 Typography Scale & Font Family
- `--font-sans`：`"Plus Jakarta Sans", "HarmonyOS Sans SC", "PingFang SC", "Noto Sans SC", "Microsoft YaHei UI", system-ui, -apple-system, sans-serif`
- `--font-mono`：`"JetBrains Mono", "Cascadia Mono", ui-monospace, "SFMono-Regular", Consolas, monospace`
- 字号阶梯：`--text-xs: 11px` · `--text-sm: 12px` · `--text-md: 13px` · `--text-base: 14px` · `--text-lg: 15.5px` · `--text-xl: 18px` · `--text-2xl: 20px`。

### 2.3 Spacing, Density, Radii & Elevation
- **间距令牌**：`--space-1..6`（`4px` 步进至 `24px`）；菜单专项：`--menu-pad: 6px`、`--menu-item-gap: 4px`；列表专项：`--list-item-gap: 2px`。
- **控件与行高**：`--row-h-group: 30px`、`--row-h-session: 32px`、`--ctrl-h-sm: 28px`、`--ctrl-h-md: 32px`、`--ctrl-h-lg: 38px`。
- **圆角令牌**：`--radius-xs: 6px`、`--radius-sm: 10px`、`--radius-menu-item: 10px`、`--radius-md: 16px`、`--radius-lg: 22px`、`--radius-pill: 999px`。
- **阴影与 Z-Index 层级**：
  - 阴影：`--shadow-xs` / `--shadow-sm` / `--shadow-md` / `--shadow-menu`。
  - 层级：`--z-header: 6` < `--z-sidebar: 10` < `--z-drawer: 15` < `--z-pop: 50` < `--z-menu: 65` < `--z-fullscreen: 75` < `--z-modal: 80` < `--z-sheet: 90` < `--z-drop: 105` < `--z-lightbox: 110` < `--z-toast: 120` < `--z-tooltip: 220`。

### 2.4 Motion & Reduced Motion
- 曲线：`--ease-standard: cubic-bezier(0.2, 0, 0, 1)`、`--ease-decel: cubic-bezier(0.05, 0.7, 0.1, 1)`、`--ease-accel: cubic-bezier(0.3, 0, 0.8, 0.15)`。
- 时长：`--dur-fast: 160ms`（悬停/颜色）、`--dur-med: 240ms`（弹窗/抽屉/Toast 进场）、`--dur-slow: 340ms`（额度弧线进度）。
- 关键帧：`abPopIn`（菜单 `180ms`）、`abDialogIn`（对话框 `240ms`）、`abSheetIn`（底部面板 `260ms`）、`abDrawerIn`（抽屉 `240ms`）、`abTrayIn`（托盘）、`abCenterFabIn`（居中回到底部按钮 `180ms`）、`pulseDot` / `breatheRunDot` / `breatheTabDot`（`2.4s` 柔和呼吸）、`spin`（`0.9s`）。
- 进度条动效：`.ab-progress-fill` 固定 `transition: width 380ms var(--ease-decel)`，配合 `BridgeCards.updatePlanStepsCard()` 原地修改宽度，实现平滑推进动画。
- `@media (prefers-reduced-motion: reduce)` 强制将所有动画/过渡压缩至 `0.01ms !important`。

---

## 3. 图标、品牌资源与“图标+Tooltip”边界规则

### 3.1 零 Emoji 与统一 SVG 规范
- 全站所有操作、状态、折叠指示器（含 `<details><summary>`）必须使用纯 SVG 或品牌矢量/透明 PNG。
- **严禁** 在界面文案内使用 Unicode Emoji、输入法符号或几何三角（如 `⚡`、`🔄`、`🚀`、`✓`、`✕`、`▸`、`▾`、`•`、`←`）。
- 统一通过 `ABUI.ICONS` 维护 50+ 标准图标（含本地预览所需的 `video`、`audio`、`eye` 及队列撤回/恢复队列所需的 `undo`、`queueAdd`），调用 **`ABUI.icon(name, { size, strokeWidth, className, style, color, fill })`**，品牌图标调用 **`ABUI.brandLogo(agent, { size })`**。

### 3.2 “图标 + Tooltip 优先”边界规则
1. **必须使用纯 SVG 图标 + `title` + `aria-label`**：桌面侧栏顶栏按钮（仅「应用 / 更多 / 收起」；单节点下 `#agentTabsBar` 与 `.side-top-acts` 同行并排，多节点才自动换行）、应用页顶栏按钮（可折叠搜索 / Tonal `+` 添加 / `…` 更多；桌面嵌入式查看器隐藏顶部标题栏，在右上角悬浮 `.web-float-ctrl`「返回应用列表 + `…` 更多」双键胶囊）、应用卡片单颗 `…` 菜单按钮、零 Agent 启动图标、排队托盘操作（引导/撤回/编辑/移除/暂停/恢复/清空）、恢复与错误卡片动作、消息工具栏、工作区 Diff/下载/@引用、弹窗标题栏关闭与检查更新按钮。
2. **单一入口与零重复收敛（Single Source of Truth）**：
   - 每个 Agent 面板列表（`#sideList`）首行固定常驻 **`.side-new-chat-row`**（方形带斜笔 `ABUI.icon('newChat')` + `新建会话`），不再于侧栏顶栏或空白页 `#emptyPane`（删除 `.empty-icon-bar`）重复堆放新建按钮；
   - 桌面端会话保留右上角 **`#moreBtn`**。手机端长按会话打开置顶、归档及工作区入口；
   - 运行模式切换（`执行 / Plan`）、`+`（含 `设为持久目标`）与 **模型/思考深度选择器 `.comp-model-btn`** 统一收敛至底部输入舱 `.composer-bar` 两侧（模型按钮紧邻单槽位 `#sendBtn` 发送/停止主钮左侧，桌面端向上弹出 `.comp-model-pop`），执行模式、模型切换与设为目标统一由输入舱控件承接；
   - 桌面端沿用侧栏归档和应用菜单。移动端从会话列表首行右侧进入已归档视图。底栏「操作」提供 Agent 启动、通知中心、版本更新、主题和当前应用的操作。
3. **仅关键确认操作保留简短胶囊按钮（`.ab-btn.primary` / `.ab-btn.tonal` / `.ab-btn-primary` / `.qt-steer-btn`）**：新建会话「**创建**」、编辑应用/更新设置/Webhook「**保存**」、提问卡「**提交**」、实施计划「**批准**」、排队发送后的上下文自适应行内操作（`.qt-steer-btn`：运行态为「**引导**」、空闲/中断态为「**立即发**」、乐观入队同步中为禁用态「**同步中**」）以及恢复/暂停卡「**继续当前任务** / **继续生成** / **发送排队消息**」。
4. **高频外露、低频收拢入 `…` 菜单**：任意顶栏或卡片操作区禁止堆叠超出高频必需数量的图标按钮与纯展示文字胶囊（如内部路径/URL 徽标）；低频操作（刷新应用列表、节点筛选、网页后退/前进、编辑配置、直连地址复制、新标签打开、关闭标签及危险删除）在桌面端收敛至对应 `…` Popover，在移动端收敛至「操作」面板或对应应用卡片菜单。
5. **禁止超大饱和图标按钮**：单图标强调入口一律采用 `.icon-btn.tonal`（`32px–34px`）搭配 `15px–16px` SVG，禁用 `.icon-btn.lg.primary`。

---

## 4. 内部 UI 组件库规范（CSS + `window.ABUI`）

### 4.1 Buttons & IconButton Ladder
| 组件场景 | CSS 类名 | 尺寸 | `ABUI` Builder |
| :--- | :--- | :--- | :--- |
| 行内微按钮 | `.icon-btn.xs` / `.icon-btn.sm` / `.qt-icon-btn` | `24px` / `28px` / `26px` | `ABUI.iconButton({ size: 'sm', ... })` |
| 侧栏顶栏 / 应用工具栏 | `.side-top-acts .icon-btn` / `.web-home-acts .icon-btn` / `.ag-card-btn` | `28px` / `32px` | `ABUI.iconButton({ variant: 'tonal', ... })` |
| 标准图标按钮 | `.icon-btn`（默认 / `.tonal` / `.primary` / `.warn` / `.danger`） | `34px × 34px` | `ABUI.iconButton(...)` |
| 发送 / 停止 / 队列引导钮 | `.send-btn` / `.send-btn.is-stop`（单槽位发送与停止切换，柔灰圆底 `#eceff3`/`#2b2d31` + 珊瑚红圆角方块 `stopSq`） / `.qt-steer-btn` | `34px × 34px`（排队行内引导胶囊 `height: 24px`） | `ABUI.sendButton({ mode: 'send' \| 'stop', ... })` |
| 空白引导主入口 | `.icon-btn.lg` | `38px × 38px` | `ABUI.iconButton({ size: 'lg', ... })` |
| 胶囊按钮 & 主提交 | `.ab-btn [.tonal \| .primary \| .warn \| .danger]` / `.ab-btn-primary` | `height: 32px` / `34px` | `ABUI.button({ label, variant, ... })` |

### 4.2 Dropdown & Popover Menus（强制 `4px` 间隙规范）
- **核心约束**：所有菜单容器（`.dd-menu.on`、`.mp-list`、`.ab-menu-list`、`#cmdList`、`.pop-menu.on`、`.ab-list-stack`）必须使用 **`display: flex; flex-direction: column; gap: var(--menu-item-gap)`（`4px`）**，禁止使用导致条目 Hover/Active 胶囊相互粘连的 `display: block`。
- **防压缩约束**：上述容器直接子元素必须具备 `flex-shrink: 0`，确保可滚动长列表（如 `#modelPop`、`#chatMorePop`、`#sideMorePop`）条目高度不被挤压。
- **同心圆角**：外层菜单 `border-radius: 16px` + `padding: 6px`，内层菜单项（`.mp-opt`、`.hm-more-item`、`.pop-item`、`.sm-agent-row`）使用 `border-radius: 10px`。
- **JS API**：`ABUI.menuItem({ variant: 'opt' | 'more' | 'pop', icon, iconHtml, label, sub, active, danger, checkSlot, trailingHtml, onclick })`、`ABUI.menuSection(title, meta, variant)`、`ABUI.menuDivider(variant)`、`ABUI.menuList(html)`、`ABUI.listStack(html)`、`ABUI.popover.toggle(...)`。支持 `danger: true` 统一样式（`--danger` 文字与 `--danger-bg` 悬浮背景）。

### 4.3 Segmented Controls & Filter Chips
- CSS：`.mp-seg` / `.mp-seg-btn`（模型思考深度与模式切换）、`.ev-tabs` / `.ev-tab`（通知中心 `通知` | `Webhook` | `事件流` 分栏，原内嵌协议 Tab 已迁移至 [`WEBHOOK_PROTOCOL.md`](WEBHOOK_PROTOCOL.md)）、`.ws-tabs` / `.ws-tab`（工作区 Git/文件/产物）、`.web-filter-chip`（节点筛选胶囊）。
- JS API：`ABUI.segmented({ variant: 'mp' | 'ev' | 'ws', items })`。

### 4.4 Badges, Status Dots & Weekly Quota Ring
- CSS：`.tag`（`.run`/`.ok`/`.warn`/`.kill`/`.bad`/`.plan`/`.sub`）、`.upd-pill`、`.ev-type-pill`、`.health-dot`（`.ok`/`.warn`/`.bad`）、`.udot`、`.tab-status`、`.tab-quota-ring`（仅展示周额度单环与时间步进刻度，Gemini 仅统计 Gemini 模型额度）。
- JS API：`ABUI.badge({ text, variant, pill })`、`ABUI.statusDot(status, title)`、`ABUI.quotaRingInnerSvg({ usedPct, pacePct })`。

### 4.5 Forms, Select, Checkboxes, Switch Row & Disclosure
- CSS：`.ab-field`、`.ctl-select`（无边框浅底配 SVG 下拉箭头）、`.web-search-wrap`、**Google Material Design 3 复选框** `.ab-chk` / `.ab-chk-box` / `.ab-chk-card` / `.ab-chk-grid`（禁止裸用未样式化原生 `<input type="checkbox">`）、`.upd-switch-row` / `.upd-toggle`（含 `.upd-toggle.sm` 紧凑行内开关） / `.upd-slider`、`details > summary`（`mask-image` SVG 折叠箭头）。
- JS API：`ABUI.checkbox({ id, label, desc, checked, card, disabled, onchange })`、`ABUI.switchRow({ id, title, desc, checked, onchange })`。

### 4.6 Cards & Progress
- 5 大对话交互卡（`cards.js`）：`.ab-err-card`、`.ab-recover-card`（含用户手动暂停生成的冷静中性分支 `.ab-recover-card.is-paused`；存在待发送队列时主按钮明确为「继续当前任务」且同排提供 Tonal「发送排队消息」，同时自动隐藏排队托盘头部重复的播放按钮，杜绝双「恢复队列」入口混淆；点击任一恢复按钮即刻锁定卡片与排队托盘为「恢复中…」态，消息页脚对应显示柔和 `<span class="tag sub">已暂停</span>`）、`.ab-steps-card`（`.ab-progress-track` / `.ab-progress-fill`）、`.ab-q-card`（`.ab-opt-chip`）、`.ab-plan-card`。
- **计划进度卡片规范**：右上角徽章仅展示 `done/total`（如 `2/5`），严禁出现 `(XX%)`；回合完成或服务重启后必须常驻保留（**禁止默认自动折叠**）；更新步骤必须优先调用 **`BridgeCards.updatePlanStepsCard(cardEl, planSteps, opt)`** 原地刷新，使进度条平稳动画前进。
- 领域卡片：`.web-card`（`mounts.js`，横向紧凑三段布局：左侧应用图标 + 中间 `.web-card-body` 名称/状态点/地址 + 右侧悬浮显示单颗 `…` `.web-card-more` 弹出 `#webCardMorePop`，禁止铺开多枚操作按钮及冗余路径/代理文案）、`.ev-card` / `.ev-notif-banner`（`webhooks.js`：通知中心「通知 / Webhook / 事件流」三页，自适应 WebToApp/HTTP 与浏览器权限并提供应用内浮层通知 `#abNotifStack` + 提示音 + Webhook 编辑/开关/投递记录及零闪烁事件流前置插入）、`.upd-node-card`（`updater.js`）、`.ag-card`（零 Agent 启动引导）。
- JS API：`ABUI.progressBar(pct)`、`BridgeCards.renderPlanStepsCard(planSteps, opt)`、`BridgeCards.updatePlanStepsCard(cardEl, planSteps, opt)`。

### 4.7 Navigation Tree, List Stack, Empty States & Skeletons
- **纯缩进项目树与首行常驻新建会话**：`#sideList` 在所有 Agent 面板（加载骨架 / 空列表 / 常规会话）首行常驻 **`.side-new-chat-row`**（`34px` 桌面 / `44px` 移动，直接触发当前 Agent 新建会话）；桌面端 `.group-body` `padding: 2px 0 2px 24px; gap: 2px;`，无左侧竖线；`.group-header` 固定 `height: 30px`，`.session-item` 固定 `height: 32px`，Hover 禁止改变 `font-weight`。项目分组标题不展示条目数字。
- **状态互斥优先级（`running > interrupted > unread`）**：运行中会话（`.s-run-dot`）或待确认中断会话（`.s-int-dot`）**绝不与未读蓝点（`.udot`）共存**；项目分组折叠且含状态时仅按同一优先级展示单一点，展开后分组头始终不显示点。长按项目行 `500ms` 触发进度条并将该项目全部会话置为已读。
- **队列/文件列表**：`.ws-file-row` 与 `.queue-row` 包裹在 `.ab-list-stack` 内保持 `4px` 间隔；排队头 `待发送队列` 与侧栏头部均不堆叠括号计数。
- **JS API**：`ABUI.emptyState({ icon, title, subtitle, compact, actionHtml })`、`ABUI.skeletonList(widths)`。

### 4.8 Messages, Steps Disclosure, Context Chips & Center Scroll FAB
- **消息流呈现**：取消全部消息的 `.m-meta` 角色时间头；用户消息为无边框 Tonal 胶囊（`--user-bg`）；AI 回复彻底无气泡化（透明背景、无边框、无投影、`padding: 2px 0`），且**禁止对 AI 回复做 `展开全文` 自动截断折叠**；代码块仅在超过 `48` 行时折叠且不显示冗余行数统计。
- **底部动作与 `xxx ago`**：由 **`ABUI.msgFooter({ ts, agoText, showCopy, showQuote, statusHtml, onCopy, onQuote })`** 构建，通过 **`ABUI.formatAgo(ts)`**（`<45s -> just now`、`Xm ago`、`Xh ago`、`Xd ago`、`Xmo ago`、`Xy ago`）在引用按钮紧右侧展示相对时间（每 `30s` 自动原地刷新）。
- **无边框思考/执行折叠器与活跃扫光反馈**：由 **`ABUI.stepsDisclosure({ summary, latest, rowsHtml, open, live, collapsible, onclick })`** 构建。`.steps-toggle` 与 `.dd-trigger` 同源（无边框、透明底、摘要精确为 `已执行 N 步`），默认收起；`.steps-list` 内置 `max-height: 196px; overflow-y: auto` 有界滚动容器。当处于活跃执行窗口内（`live: true`）时挂载 `.steps-wrap.is-live`（0 步占位态加 `.is-placeholder` 显示 `正在思考…`/`正在输出…`），通过 `--steps-shimmer-bg`、105° 柔和光斑扫描 `@keyframes abStepsBarSweep`（`2.3s`）与文字微亮度渐变展现轻柔活跃扫光（遵守 `prefers-reduced-motion: reduce`）；更新步数与切换活跃态时必须由 `reconcileStepsWrap` 原地变更 DOM 与 class，严禁破坏性重建触发扫光闪断。
- **附件式上下文引用芯片**：引用消息、引用代码块、工作区 `@文件` 引用与「修改计划」统一通过 `BridgeApp.addComposerContextChip(...)` 渲染 **`ABUI.contextChip({ idx, kind, title, meta, preview, tooltip, onRemove })`** 至 `#attPreview`，**绝不将全文塞入或覆盖 `#inp` 输入框**。
- **居中回到底部按钮**：`.scroll-bottom-btn` 固定居中（`left: 50%; transform: translateX(-50%)`）、紧凑 `28px × 28px` 圆形配 `14px` `chevDown` 图标（移动端与桌面端一致）。

### 4.9 Overlays（Modal, Bottom Sheet, Drawer, Lightbox, File Previewer, Dropzone & Dark Curtain）
- CSS：`.ab-modal` / `.ab-dialog`（`.wide`、`.fp-dialog`）、`.fp-media-stage` / `.fp-video` / `.fp-audio-wrap` / `.fp-pdf-frame` / `.fp-code-scroll` / `.fp-line.is-target` / `.fp-md-scroll`、`.ab-sheet` / `.ab-sheet-card` / `.ab-sheet-body`（`gap: 6px`） / `.ab-sheet-btn`、`.ws-drawer` / `.split-pane`、`.img-lightbox` / `.img-lightbox-bar`、`.drop-overlay`、`.web-frame-host` / `.web-frame` / `.web-frame-curtain`（`background: var(--curtain-bg, #131314)` 消除网页挂载白屏闪烁）。
- JS API：`ABUI.modal.open/close`（关闭时自动暂停并卸载内部 `<video>`/`<audio>` 媒体流）、`ABUI.sheet.open/close`、`ABUI.lightbox.open(src, { name, rawPath, downloadUrl, onCopy, onRef })` / `ABUI.lightbox.close` / `ABUI.lightbox.isOpen`、`ABUI.sheetItem(...)`。
- Markdown 内联与本地链接样式：`.bubble a.ab-local-link`、`.bubble img.md-inline-img`、`.bubble video.md-inline-video`。

### 4.10 Feedback, Translucent Header & Queued Turns Tray
- **无边界渐变顶栏 & 无顶栏直连应用查看器**：`.chat-header`（`position: absolute; border-bottom: none;` + `linear-gradient` + `backdrop-filter: blur(10px)` + `mask-image` 底部羽化，右侧仅保留单颗 `#moreBtn`）与单行 `.web-home-head`（常规态仅保留可折叠搜索图标、Tonal `+`、与 `…` 更多菜单三枚纯 SVG 按钮）；移除移动端应用页与 AI 对话顶栏左上角返回钮，仅保留桌面端折叠侧栏后的 `.side-expand-btn`。嵌入式查看器的 `#webFrameHost` 占满可用高度。可纵向拖拽的 `.web-float-ctrl` 提供「返回应用列表」与应用操作。桌面端浮在右上角，折叠侧栏时 `#webViewerMorePop` 补充「展开侧边栏」入口；移动端默认靠右停在应用底栏上方，使用 `44px` 点击区与 `sliders` 操作图标。运行中标签切换、模式标签 `.web-mode-badge`（「直连 / 兼容反代 / HTTPS 兼容反代 / 远端反代」）、一键模式切换、刷新、全屏、同源后退/前进、直连 URL 复制、新标签打开、编辑配置与关闭应用统一由桌面的 `#webViewerMorePop` 与移动端操作面板承接。`.web-mount-modal` 包含「地址」「名称」「打开方式」分段器（`.mp-seg`：`直连渲染` / `兼容反代`；直连态隐藏代理专用复选框）以及折叠「更多选项」`.wm-adv`，直连超时兜底提示由 `.web-direct-hint` 承接（移动端 `.web-direct-hint-txt` 与操作钮分两行横排，检测到本机防火墙阻断时追加「复制放行命令」）。`.msg-container` 顶部留白避让（Desktop `62px` / Mobile `50px`）。
- **消息生成图 & 上传进度芯片**：AI 消息内生成的图片统一使用 `.msg-att-media` 包裹 `.msg-att-img`（`object-fit: contain`）与可点击图片超链接 `.msg-att-link`（左键打开 `ABUI.lightbox.open` 预览，工具栏含下载原图与复制路径；中键/Ctrl+Click 支持浏览器新标签直开）；`.comp-edit-bar` 在队列编辑态提示当前编辑序号并提供「取消编辑」；`.att-item.is-uploading` / `.is-error` 展示图片本地 `blob:` 缩略图（`.att-thumb-wrap`）、`2.5px` 进度条（`.att-progress-track` / `.att-progress-fill` 及 `.is-indeterminate` `@keyframes abAttIndeterminate` 滑动进度条用于「传输中… / 同步至远端节点… / 服务器保存中…」阶段）与取消/重试按钮（`.att-retry`）。
- **零顶部空白移动端视口契约**：禁用 `viewport-fit=cover` 与顶栏 `env(safe-area-inset-top)` 虚假留白，避免系统状态栏下再空出一截；非键盘态下将 `--vvt` 锁为 `0px`，并随 `data-view`（`list` / `chat` / `web`）动态同步 `#metaThemeColor` 匹配顶栏底色。
- **排队托盘（Queued Turns Tray）**：`.queued-tray`（含恢复锁定态 `.is-busy`）> `.qt-head`（`.qt-head-left` 含暂停徽章 `.qt-state-pill` 与恢复同步态 `.qt-state-pill.is-syncing`「恢复中…」，桥接队列显示「等待投递」或「等待桌面端释放会话」。原生队列显示「Codex 已接收」与「等待执行 / 等待当前回合完成」，隐藏桥接批量操作。混合队列逐项标记来源。回执不明时显示「待 Codex 确认」。桌面持锁时禁用跨进程立即发和引导，保留可用的编辑与删除操作；`.qt-head-right` 含暂停/恢复队列及清空 `.qt-icon-btn`；当上方 `.ab-recover-card` 可见时不重复渲染播放钮）+ `.qt-list`（`gap: 2px; max-height: 224px; overflow-y: auto;`）> `.qt-item`（含 `.is-busy` / `.is-editing` / `.is-native` 与 `.qt-editing-pill`「编辑中」状态、`.qt-body` 展示 2 行 `.qt-text` 与 `.qt-meta-pills`/`.qt-meta-pill` 上下文/附件微徽章，点击编辑回到主输入框 `.composer` 并由 `.comp-edit-bar` 提示，以及上下文自适应 `.qt-steer-btn`（运行中「引导」/ 空闲或中断「立即发」/ 乐观同步禁用态「同步中」；桌面端只读项显示「桌面端队列」状态徽章并省略拖拽与改删钮）与编辑 `edit`、取消 `close` 纯 SVG 操作）。
- **M3 Plain Tooltip**：桌面精细指针环境（`@media (hover: hover) and (pointer: fine)`）由 `ABUI.tooltip.init()` 挂载唯一 `#abTooltip`，悬停前暂存并移除原生 `title` 防止双框重叠，默认下方 `7px` 自动避让视口与上翻，粗指针/触屏静默。
- **Toast**：`ABUI.toast(msg, durationMs)` 控制 `#toast` 顶置胶囊提示。

---

## 5. 响应式与无障碍约束
- **断点 `<= 820px`**：采用单栏 `list` / `chat` / `web` 视图切换；`.group-body` 转为卡片式分组；`.session-item` 放开为 `height: auto; padding: 12px 13px`；隐藏 `.s-more-btn` 改为整行点击 / 长按弹出 `.ab-sheet`；`.scroll-bottom-btn` 同样保持底部正中 `28px × 28px`；启用 `visualViewport` 键盘避让与 `env(safe-area-inset-*)`。
- **移动端底栏**：`#mobileBottomNav` 内置「对话、应用、操作」三个等宽入口，复用 `ABUI.bottomNavItem()`、现有主题颜色和 SVG 图标。当前页面用 `aria-current` 与单个浅色图标底区标出，操作面板用 `aria-expanded` 表达开关状态。会话、工作区与应用列表预留底栏安全区及内容高度。键盘打开或进入嵌入式应用时收起桥的底栏。退出查看器时恢复底栏。
- **交互可及性**：所有仅图标按钮必须提供有意义的 `title` 与 `aria-label`；关键状态点、上下文芯片移除按钮与队列拖拽手柄同样支持 `aria-label` 与 Tooltip。

---

## 6. 工程落地与发版检查清单

1. **组件复用原则**：新增或修改 UI 时，优先扩展并调用 [`static/app/ui.css`](../static/app/ui.css) 与 [`static/app/ui.js`](../static/app/ui.js) 中的 `ABUI.*`，**严禁** 在业务 JS 中散落手写重复 SVG 字符串或绕过 `--menu-item-gap` 使用 `display: block` 菜单容器；新增通用组件须同步补充至 [`static/ui-kit.html`](../static/ui-kit.html) 与本文档。交互层渲染约束须同时遵守 [`INTERACTION_SPEC.md`](INTERACTION_SPEC.md)。
2. **静态资源缓存版本同步 `?v=X.Y`**：每次改动 `index.html`、`static/app/*` 或 `static/brands/*` 后，必须同步递增（当前基线 **`7.21`**）：
   - [`index.html`](../index.html)（`ui.css`、`theme.css`、品牌图标及 `idb/ui/cards/webhooks/mounts/updater/uploads/main.js`）
   - [`static/sw.js`](../static/sw.js)（`CACHE_NAME = 'agent-bridge-shell-vX.Y'` 与 `PRECACHE_URLS`）
   - [`static/app/ui.js`](../static/app/ui.js)（`VERSION = 'X.Y'`）
   - [`static/ui-kit.html`](../static/ui-kit.html)（`ui.css`、`theme.css`、`ui.js`、`cards.js`）
3. **验证与上线闭环**：
   - 执行 `python scripts/build_release.py --check-only` 通过全量 Python / JS / `index.html` / `static/ui-kit.html` / `PROXY_SHIM_JS` 语法校验；
   - 使用无头 Edge CDP 验证 Light/Dark 主应用与 `/static/ui-kit.html`（确认零控制台异常、组件间距/行高与十项交互契约达标）；
   - 通过 `.\deploy.ps1` 部署至 `D:\Services\AgentBridge` 走优雅排空重启。

## 工作台资源 7.22

沿用三项手机导航。对话列表承载原位筛选，原会话承载审批和回复验收。顶部标题与详情按钮打开同一会话详情，工作区内容作为子视图使用同一容器。应用页通过 TailRemote 卡打开独立标签。搜索、阅读位置、收藏、分支和验收共用 flow.js 与 flow.css。界面组件与静态版本在 index.html、static/sw.js、static/app/ui.js 和 static/ui-kit.html 同步维护。

## 工作台资源 7.23

三个主入口为对话、应用、操作。顶栏范围切换、搜索、最近提醒独立呈现。会话菜单提供行级操作。进入嵌入应用时隐藏工作台导航。控件焦点、深浅主题、安全区和触摸范围沿用 ABUI。工作台样式按 workbench.css、notifications.css、applications.css、composer.css 分组，随同一版本加载。详见[工作台交付清单](WORKBENCH_UX_042.md)。
