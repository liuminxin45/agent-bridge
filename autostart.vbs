' Antigravity 桥接服务开机自启（无窗口）
' 用系统 Python 的 pythonw 静默启动，wscript 不弹控制台窗口。
'
' 路径说明：
'   - Python 走 %LOCALAPPDATA%（不写死用户名，摆脱 WorkBuddy 内置 Python 的版本号目录）
'   - 项目目录固定为 D:\leo\agent-bridge
'
' 本文件是仓库源文件；实际生效副本在：
'   %APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\agy_bridge_autostart.vbs
' 改其一后需同步另一份。
Option Explicit
Dim py, script, ws, cmd, localApp, scriptDir

localApp = CreateObject("WScript.Shell").ExpandEnvironmentStrings("%LOCALAPPDATA%")
py = localApp & "\Programs\Python\Python311\pythonw.exe"
scriptDir = "D:\leo\agent-bridge"
script = scriptDir & "\agy_bridge.py"

Set ws = CreateObject("WScript.Shell")
cmd = """" & py & """ """ & script & """ serve --port 8765 --host 0.0.0.0"
ws.CurrentDirectory = scriptDir
ws.Run cmd, 0, False
