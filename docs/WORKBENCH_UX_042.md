# Agent Bridge v0.4.42 工作台交付清单

日常路径是选设备和 Agent，进入对话，查看进展，处理原请求，再核对结果。应用只承担使用和管理挂载的职责。桥的对话、应用、操作共用一行导航。嵌入应用占满视口，外部桌面独立打开。

## 方案与实现对照

原方案的 181 条控件、状态及异常约束按以下 18 组组织。数字表示设计条目数。每组列出主实现和有代表性的检查，含复用的功能。测试脚本位于 tests/，前端模块位于 static/app/。

| 范围 | 条目 | 本版路径与行为 | 实现与检查入口 |
|---|---:|---|---|
| 主导航与通用手势 | 11 | 操作只含全局项。返回先关当前层，切回对话保留草稿和位置，键盘焦点回到触发点 | workbench.js、main.js、workbench_shell_browser.py |
| 范围、设备与连接 | 12 | 范围面板选择设备与客户端，断线时可查连接、远程桌面及阅读同步 | remote.js、inbox.js、remote_workbench_browser.py |
| 列表及整理 | 11 | 四项筛选。长按、右键、键盘打开会话菜单。跨设备汇总项先定位到来源会话再整理 | main.js、inbox.js、inbox_browser.py |
| 新建会话 | 5 | 明确目标、项目与目录，设备不可用或目录无效时留在表单，旧查询不能改写新选择 | main.js、agy_bridge.py、workbench_shell_browser.py |
| 搜索、收藏和命令 | 6 | 搜索支持当前会话，收藏和命中定位原文，命令走相同的导航 | main.js、flow.js、bridge/reading.py、test_reading.py |
| 应用列表、挂载与预览 | 14 | 保留已打开实例，检测绑定目标，新增挂载默认校验证书。TailRemote 单独打开 | mounts.js、bridge/web_proxy.py、tailremote_mount_browser.py、mount_retry_browser.py |
| 最近提醒与通知设置 | 12 | 铃铛直达最近提醒。先记录再合并提示，免打扰不清除待办。系统提醒隐藏正文，打开后核对来源 | webhooks.js、static/sw.js、notifications_browser.py |
| 高级事件与 Webhook | 9 | 设置下查看事件和回调，测试只投递给选定回调 | webhooks.js、bridge/events.py、test_notification_delivery.py |
| 版本、主题与分屏 | 12 | 运行版本和磁盘版本分开，定时与间隔分开。切换外观保留表单。对照同一目标只保留一个输入区 | updater.js、bridge/updater.py、main.js、test_update_schedule.py |
| 执行方与原生差异 | 6 | 由执行端声明可用动作。桌面写锁不抢占，授权或停止操作与回合绑定，未知能力保守处理 | agy_bridge.py、wb_api.py、test_native_execution.py、codex_writer_e2e.py |
| 会话顶部、正文与阅读 | 13 | 展示执行来源，保留原文和阅读位置，翻页与实时输出独立，引用进入芯片 | main.js、flow.js、flow_browser.py |
| 进度、问答、计划和权限卡 | 11 | 更新进度保留已有节点。已解决或过期的请求不继续授权，Antigravity 只接受明确的单次决定 | cards.js、bridge/interactions.py、codex_review_e2e.py |
| 输入、命令和模型 | 15 | 发送、排队、引导、停止按状态和权限变化，输入法选词不提交，草稿跟随会话 | main.js、composer.css、composer_browser.py |
| 附件与工作区写入 | 7 | 发送前核对上传状态，失败项阻止误发。工作区写入与附到消息的目标分开 | main.js、uploads.js、upload_browser.py |
| 队列与回执 | 8 | 区分桥接、原生和待核对。未知回执先查证。编辑标识隔离不同窗口，过期编辑暂停处理 | bridge/turn_queue.py、bridge/send_receipts.py、codex_delivery_browser.py、send_receipts_browser.py |
| 会话详情、工作区和交付 | 13 | 详情统一承载执行、权限、工作区、原回复和验收。阅读和验收分别记录 | main.js、remote.js、flow.js、flow_browser.py |
| 分支与协作 | 7 | 复用原会话目录及关联任务。分支以草稿开始，验收核对关联记录，决策回到来源 | flow.js、bridge/reading.py、test_reading.py |
| 代码、文件与媒体预览 | 9 | 统一文件预览，代码片段、Markdown、灯箱和媒体各按类型显示。大文件按连续行读取，回到上一段恢复源码选区，文件有改动时提示重查 | main.js、ui.js、workspace_fs.py、test_file_preview_window.py、composer_browser.py |

## 回归与上线

1. 在仓库根目录启用 `BRIDGE_HISTORY_BENCH=1` 后运行 `python -m unittest discover -s tests -v`。包含一万条历史的冷读、热读、追加性能采样。
2. 执行表内的 11 个 `*_browser.py` 脚本。Edge 使用隔离数据和真实页面资源。主界面覆盖 320、360、390、820、1024、1366 像素，交叉覆盖深浅色与组件库。单项场景使用脚本内指定尺寸。
3. 两个 `codex_*_e2e.py` 脚本传入本机 Codex 可执行文件路径，在临时工作区使用本地模型替身，检查跨进程持锁、重发去重、接续及拒绝越权。
4. 运行 `python tests/staged_workbench.py` 和 `python scripts/build_release.py --check-only`。用 `.\deploy.ps1` 预约优雅重启。记下旧进程号，用 `scripts/verify_workbench.py` 的 `--previous` 与 `--version` 同时核对进程切换和服务就绪。
5. 如果旧进程还在生成回复，等待自然排空。此时磁盘文件和运行服务可能显示不同的版本。避免强制重启，保留会话、原生队列、上传数据和阅读记录。

## 验证边界

- 手机系统锁屏、实体机软键盘与读屏、公司网络到家庭网络的实际延迟、真实 Antigravity 和 WorkBuddy 桌面端联调需要相应设备和任务。自动测试使用隔离输入，不向用户配置的外部 Webhook 发送消息。
- 超过 25 MiB 的文本只预览开头，可下载全文。超长单行在预览中标注截取。跨段回退仅在同一版本的源码预览中恢复选区。
- 原生代理必须提供对应能力才显示引导、单次授权或停止。新启动的 Antigravity 任务可能增加明确授权的步骤。应用内对外部页面的控制限于浏览器允许的范围。
