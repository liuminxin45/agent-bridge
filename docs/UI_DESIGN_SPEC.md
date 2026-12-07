# Agent Bridge UI & 交互设计规范

本文档定义 Agent Bridge Web/PWA 界面的视觉语言、组件尺度、图标体系、动效节奏与代码落地约束，作为后续功能迭代与 UI 评审的唯一事实来源。

---

## 1. 设计理念

Agent Bridge 参考 **Google Material Design 3 (M3)** 与 **Gemini Web / Google AI Studio** 极简交互体系：
- **内容优先、边界退隐**：以浅色调/暗色调渐变半透顶栏取代生硬分割线，让对话流与工作区拥有最大呼吸空间。
- **图标即语义**：工具栏、行内动作与状态控制优先使用 **纯 SVG 图标 + 轻量悬浮 Tooltip** 传达意图，杜绝冗余文字胶囊与大块饱和色按钮造成的视觉噪音。
- **零抖动微交互**：固定行高、统一动效曲线、柔和进场与呼吸节奏，确保桌面端高效精准、移动端触控舒适。

---

## 2. 色彩与表面令牌（Color & Surface Tokens）

全部颜色与层级均通过 [`static/app/theme.css`](../static/app/theme.css) 的 `:root`（浅色）与 `html[data-theme="dark"]`（深色）CSS 变量声明，严禁在组件中硬编码主题颜色：

| 语义分类 | 关键令牌 | Light 值 | Dark 值 | 用途说明 |
| :--- | :--- | :--- | :--- | :--- |
| 应用底色 | `--bg-app` | `#f8fafd` | `#131314` | 主画布与滚动区背景 |
| 侧栏底色 | `--bg-sidebar` | `#f0f4f9` | `#1e1f20` | 侧边栏与内嵌视图顶栏 |
| 卡片/浮层 | `--bg-surface` / `--bg-elevated` | `#ffffff` | `#1e1f20` / `#282a2c` | 对话气泡、弹窗、弹出菜单 |
| 次级表面 | `--bg-surface-2` / `--bg-hover` | `#f3f6fc` / `rgba(31,31,31,0.05)` | `#282a2c` / `rgba(255,255,255,0.06)` | 引导图标底板、悬停高亮 |
| 渐变顶栏 | `--hdr-fade-top` / `--hdr-fade-mid` | `rgba(248,250,253,0.94)` / `.78` | `rgba(19,19,20,0.94)` / `.78` | 无边界渐隐顶栏背景 |
| 主题强调色 | `--accent` / `--accent-soft` / `--accent-ink` | `#0b57d0` / `#d3e3fd` / `#041e49` | `#a8c7fa` / `rgba(168,199,250,0.16)` / `#d3e3fd` | 主动作、Tonal 按钮、激活态 |
| Tooltip | `--tip-bg` / `--tip-ink` | `#2f3133` / `#f8fafd` | `#e3e3e3` / `#1f1f1f` | M3 高对比反向胶囊提示 |
| 状态色 | `--ok` / `--warn` / `--danger` / `--plan` | Google M3 Green / Amber / Red / Purple | 同色系高明度暗色适配 | 运行点、额度环、Plan 模式 |

---

## 3. 顶栏与空间层次

### 3.1 无边界渐隐顶栏（Borderless Translucent Gradient Header）
- **AI 对话窗口顶栏（`.chat-header`）** 禁止使用 `border-bottom` 硬分割线：
  - 采用 `position: absolute; top: 0; left: 0; right: 0; border-bottom: none;` 浮于消息区顶部。
  - 背景使用自上而下的渐变半透（`linear-gradient(180deg, var(--hdr-fade-top) 0%, var(--hdr-fade-mid) 68%, transparent 100%)`），配合 `backdrop-filter: blur(10px)` 与底部羽化 `mask-image`，使滚动经过的文本自然渐隐消融。
  - 消息流顶部留白（`.msg-container` Desktop `calc(66px + env(safe-area-inset-top, 0px))` / Mobile `calc(56px + env(safe-area-inset-top, 0px))`）保证首条消息不被顶栏遮挡。
- **应用列表页顶栏（`.web-home-head`）** 同样移除底部边框，保持轻盈通透。

### 3.2 侧边栏项目树与零跳动原则
- **纯缩进层级，无左侧竖线**：`.group-body` 在桌面端使用 `margin-left: 0; padding: 2px 0 2px 24px;` 对齐项目标题文本起始列（`8px + 16px + 8px = 32px` 与 `24px + 8px = 32px` 精确对齐），不绘制 `border-left` 引导竖线。
- **严格锁定行高，悬停零加粗/跳动**：
  - 项目组行 `.group-header` 固定 `height: 30px; padding: 0 8px;`（悬停显示的 `22px × 22px` `.group-acts` 不会撑高行盒）。
  - 桌面端会话行 `.session-item` 固定 `height: 32px; padding: 0 8px;`；移动端 `@media (max-width: 820px)` 放开为 `height: auto; padding: 12px 13px;` 以适配触控卡片列表。
  - 悬停态禁止更改 `font-weight` 或增大字号。
- **未读去重原则**：项目折叠且内部含未读会话时仅在 `.group-header` 显示未读点；项目展开后只在具体未读 `.session-item` 显示未读点，避免重复干扰。

---

## 4. 图标与精简文案规范（Icon-First & Zero Emoji）

### 4.1 严禁非矢量符号
- **100% 内联 SVG 图标**：全站所有操作、状态、折叠箭头、思考/步骤/代码栏标识一律使用统一描边风格（`stroke-width: 1.75–2.3`、`stroke-linecap="round"`、`stroke-linejoin="round"`、`currentColor`）的内联 SVG 或品牌 Logo 矢量/透明资源。
- **严禁 Emoji 与输入法文本符号**：禁止在 HTML / JS / CSS 界面文案中使用 `⚡`、`🔄`、`🚀`、`✓`、`✕`、`▸`、`▾`、`•`、`←` 等 Unicode Emoji、几何三角或输入法符号替代图标（`<details><summary>` 已通过 CSS `mask-image` 统一替换为 SVG 箭头）。

### 4.2 “图标 + Tooltip 优先”边界规则
1. **一律采用纯 SVG 图标 + `title` Tooltip + `aria-label` 无障碍标签的场景**：
   - 侧边栏顶栏操作（新建会话、应用、`···`、收起侧栏）与空态快捷栏；
   - `应用` 页工具栏（刷新列表、添加应用）、卡片行内动作（直连、编辑、删除）、未启动 Agent 启动图标（`.sm-launch-ico`、`.ag-card-btn`）；
   - 排队托盘操作（`引导执行` 闪电图标、`编辑`、`移除`、`清空排队` 垃圾桶图标）；
   - 错误/中断恢复卡片动作（继续、重试、切换本机、刷新状态等所有已映射操作）；
   - 消息工具栏（复制、引用）、工作区面板动作（查看 Diff、下载、@引用）、弹窗右上角工具（检查更新、刷新、关闭）。
2. **保留简短 2 字 M3 填充胶囊按钮的例外场景**：
   - 表单最终提交确认与审批操作：**新建会话「创建」、编辑应用/更新配置/Webhook「保存」、提问卡「提交」、实施计划「批准」**，防止破坏性或不可逆操作误触。
3. **禁止超大实体强调按钮**：工具栏与空态中的单个图标按钮不得使用 `.icon-btn.lg.primary` 类超大高亮实心块；默认采用 `.icon-btn.tonal`（柔和浅强调底色）配 `32px–34px` 容器与 `15px–16px` SVG。

### 4.3 图标按钮尺寸阶梯（Icon Button Ladder）

| 场景层级 | 类名 | 尺寸 | 典型位置 |
| :--- | :--- | :--- | :--- |
| 行内/卡片微按钮 | `.icon-btn.sm` / `.qt-icon-btn` | `26px–28px` | 排队条操作、应用浏览栏、卡片操作、`.sm-launch-ico` |
| 侧栏顶栏（PC） | `.side-top-acts .icon-btn` | `30px × 30px` | 新建会话、应用、`···`、收起 |
| 面板/应用工具栏 | `.web-home-acts .icon-btn` / `.ag-card-btn` | `32px × 32px` | 应用刷新、添加应用（`.tonal`）、零 Agent 卡片启动（`.tonal`） |
| 标准图标按钮 | `.icon-btn` | `34px × 34px` | 对话顶栏、`Ctrl+K` 工具栏、空态添应用 |
| 空白引导主入口 | `.icon-btn.lg` | `38px × 38px` | `#emptyPane` 四大快捷入口 |

---

## 5. 全局 Google M3 Tooltip 规范

- 桌面端精细指针环境（`@media (hover: hover) and (pointer: fine)`）由 `initGlobalTooltips()` 在 `document.body` 上挂载唯一浮层 `<div id="abTooltip" class="ab-tooltip" role="tooltip">`。
- **防双层重叠**：鼠标/键盘焦点触发元素 `title` 时，先将原生 `title` 暂存至 `dataset.abOrigTitle` 并临时移除原生 `title`，避免浏览器原生慢速黄/黑框同时弹出；离开、点击、滚动或按 `Esc` 后立即隐藏并恢复原生 `title`。
- **节奏与位置**：首次悬停延迟 `240ms` 显示（连续跨图标移动时缩短至 `80ms`）；默认居中置于目标下方 `7px`，底部空间不足自动翻转到上方，水平方向限制在视口 `[8px, window.innerWidth - 8px]` 内。
- **触屏静默**：粗指针/触屏设备不初始化悬浮 Tooltip，避免点击后残留遮挡。

---

## 6. M3 柔和动效与无障碍规范（Motion & Reduced Motion）

### 6.1 时间曲线与时长令牌
- `--ease-standard: cubic-bezier(0.2, 0, 0, 1)` — 状态切换、颜色、悬停反馈（`--dur-fast: 160ms`）。
- `--ease-decel: cubic-bezier(0.05, 0.7, 0.1, 1)` — 弹窗、菜单、抽屉、Toast、Tooltip 柔和进场（`--dur-med: 240ms`）。
- `--ease-accel: cubic-bezier(0.3, 0, 0.8, 0.15)` — 退场收起。

### 6.2 组件动效规范
- **弹出菜单（`.dd-menu.on`, `.pop-menu.on`）**：`abPopIn 180ms var(--ease-decel)`，从触发边微移 + 轻微放大（`scale(0.98) -> 1`）渐显。
- **居中弹窗（`.ab-modal.on` / `.ab-dialog`）**：遮罩淡入 `180ms`，对话框 `abDialogIn 240ms var(--ease-decel)`（`translateY(8px) scale(0.975)`）。
- **底部动作面板（`.ab-sheet.on` / `.ab-sheet-card`）**：`abSheetIn 260ms var(--ease-decel)` 自底轻柔上滑。
- **右侧抽屉/分屏（`.ws-drawer.on`, `.split-pane.on`）**：`abDrawerIn 240ms var(--ease-decel)` 右侧轻量滑入。
- **排队托盘 & 回到底部按钮**：`abTrayIn 180ms–240ms var(--ease-decel)`。
- **呼吸与旋转指示器**：运行态脉冲（`pulseDot` / `breatheRunDot` / `breatheTabDot`）放缓至 `2.4s ease-in-out`，透明度与缩放幅度克制（`0.58–1.0`、`scale(0.9–1.0)`）；加载旋转 `0.9s linear`。
- **减弱动态效果强制适配**：样式表末尾必须包含 `@media (prefers-reduced-motion: reduce)`，将所有动画与过渡压缩至 `0.01ms` 以尊重系统无障碍设置。

---

## 7. 前端缓存同步与上线检查清单

每次修改 `index.html`、`static/app/*` 或 `static/brands/*` 后，必须同步：
1. 递增静态资源查询版本号 `?v=X.Y`：
   - [`index.html`](../index.html)（CSS、品牌图标与 `static/app/*.js` 引用）
   - [`static/sw.js`](../static/sw.js)（`CACHE_NAME = 'agent-bridge-shell-vX.Y'` 与 `PRECACHE_URLS`）
   - [`static/app/main.js`](../static/app/main.js)（`ICON_BRAND_AGY` / `ICON_BRAND_CODEX` / `ICON_BRAND_WB`）
2. 执行 `python scripts/build_release.py --check-only` 通过全量语法校验。
3. 使用无头浏览器验证 Light/Dark 桌面端与移动端核心视图与交互。
4. 通过 `.\deploy.ps1` 部署至 `D:\Services\AgentBridge` 走优雅排空重启。
