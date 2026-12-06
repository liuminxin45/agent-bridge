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
2. 备份当前运行版本到 `D:\Services\AgentBridge\_releases\`（支持 `.\deploy.ps1 -Rollback` 一键回滚）；
3. 仅同步代码文件到 `D:\Services\AgentBridge`（保留 `nodes.json`、`a2a_*.json*`、`data/` 等运行期数据）；
4. 调用 `POST http://127.0.0.1:8765/api/admin/restart` 预约**优雅排空重启**——立即返回成功，等你输出完整回复且所有活跃会话都结束后，由 `bridge_supervisor.py` 在 0.25 秒内自动拉起新版本。

## GitHub Release 发版规范

- **常规提交禁止自动发版**：普通的 `git commit` 与 `git push origin main` 只会运行 `CI` 预检，**不得**自动触发 GitHub Release（`.github/workflows/release.yml` 仅监听 `v*` Tag 与手动 `workflow_dispatch`，严禁再添加 `branches: [main]`）。
- **主动发版调用方式**：仅当用户明确要求发布 GitHub Release 时，在仓库根目录执行：

```powershell
.\release.ps1                 # 默认递增 patch (如 0.4.0 -> 0.4.1)
.\release.ps1 -Bump minor     # 递增 minor
.\release.ps1 -Version 0.5.0  # 指定版本号
```

- **脚本自动完成的验收闭环**：`.\release.ps1` 会依次执行 `scripts/build_release.py --check-only` 预检、更新 `VERSION` 并推送 `v*` Tag、实时跟踪 `release.yml` Actions 执行状态（失败时自动拉取失败日志），并在构建完成后通过 `gh release view` 验证 `agent-bridge-vX.Y.Z.zip`、`SHA256SUMS.txt`、`release-manifest.json` 三个制品均已非空正式发布。
- **辅助参数**：`.\release.ps1 -DryRun` 仅做预检与版本号预览；`.\release.ps1 -VerifyOnly -Version 0.4.0` 仅校验指定 Release 制品是否完整。
