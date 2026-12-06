# 注册当前用户级计划任务（无需管理员）：登录时启动，并每分钟检查一次，进程不在则拉起。
# MultipleInstances=IgnoreNew：已在运行时不会重复启动（端口占用也会让多余实例直接退出）。
# 运行目录默认指向独立部署目录 D:\Services\AgentBridge，通过 bridge_supervisor.py 守护，
# 支持优雅排空重启（agy_bridge.py 退出码 42 时 0.25s 秒级拉起新版本）。
param(
    [string]$DeployDir = "D:\Services\AgentBridge",
    [int]$Port = 8765,
    [string]$HostAddr = "0.0.0.0",
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"
$name = "AGY Bridge Keepalive"

$pyCandidates = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\pythonw.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\pythonw.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\pythonw.exe")
)
$py = $pyCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $py) {
    $cmdPy = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmdPy) { $py = $cmdPy.Source }
}
if (-not $py) { throw "未找到 pythonw.exe" }

$entry = if (Test-Path (Join-Path $DeployDir "bridge_supervisor.py")) {
    "bridge_supervisor.py --port $Port --host $HostAddr"
} else {
    "agy_bridge.py serve --port $Port --host $HostAddr"
}

$action = New-ScheduledTaskAction -Execute $py -Argument $entry -WorkingDirectory $DeployDir
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)

Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($t1, $t2) -Settings $set -Description "Keep agent-bridge running from $DeployDir" | Out-Null

if (-not $NoStart) {
    Start-ScheduledTask -TaskName $name
}
Get-ScheduledTask -TaskName $name | Select-Object TaskName, State
