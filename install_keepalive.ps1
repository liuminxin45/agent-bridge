# 注册当前用户级计划任务（无需管理员）：登录时启动，并每分钟检查一次，进程不在则拉起。
# MultipleInstances=IgnoreNew：已在运行时不会重复启动（端口占用也会让多余实例直接退出）。
$name = "AGY Bridge Keepalive"
$py   = "C:\Users\38482\AppData\Local\Programs\Python\Python311\pythonw.exe"
$dir  = "D:\Leo\agent-bridge"
$action = New-ScheduledTaskAction -Execute $py -Argument "agy_bridge.py serve --port 8765 --host 0.0.0.0" -WorkingDirectory $dir
$t1 = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
$set = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $name -Action $action -Trigger @($t1,$t2) -Settings $set -Description "Keep agent-bridge running" | Out-Null
Start-ScheduledTask -TaskName $name
Get-ScheduledTask -TaskName $name | Select TaskName,State
