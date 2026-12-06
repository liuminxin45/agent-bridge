' Antigravity 桥接服务开机自启（无窗口）
' 用系统 Python 的 pythonw 静默启动 bridge_supervisor.py，wscript 不弹控制台窗口。
'
' 路径说明：
'   - Python 走 %LOCALAPPDATA%（不写死用户名，摆脱 WorkBuddy 内置 Python 的版本号目录）
'   - 运行目录固定为独立部署目录 D:\Services\AgentBridge（源码目录在 D:\Leo\agent-bridge）
'
' 本文件是仓库源文件；如在开机启动目录放了副本：
'   %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\agy_bridge_autostart.vbs
' 改其一后需同步另一份。
Option Explicit
Dim py, script, ws, cmd, localApp, scriptDir

localApp = CreateObject("WScript.Shell").ExpandEnvironmentStrings("%LOCALAPPDATA%")
py = localApp & "\Programs\Python\Python311\pythonw.exe"
scriptDir = "D:\Services\AgentBridge"
script = scriptDir & "\bridge_supervisor.py"

Set ws = CreateObject("WScript.Shell")
cmd = """" & py & """ """ & script & """ --port 8765 --host 0.0.0.0"
ws.CurrentDirectory = scriptDir
ws.Run cmd, 0, False
