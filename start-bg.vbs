' Nieao-Token 后台静默启动器 —— 隐藏控制台运行，不弹任何黑窗
' 双击本文件即可后台启动服务；子进程（飞书/LLM 调用）继承隐藏控制台，也不闪窗。
' 停止：运行 stop.bat（按 8265 端口结束）。
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
backend = scriptDir & "\backend"
pyExe = "F:\minicaonda\python.exe"
If Not fso.FileExists(pyExe) Then pyExe = "python"
' cmd /c 设 PYTHONUTF8=1（否则中文日志写隐藏控制台会 UnicodeEncodeError 崩溃）
' 窗口参数 0 = 隐藏；子进程继承此隐藏控制台，飞书/LLM 调用不再闪窗
cmdLine = "cmd /c cd /d """ & backend & """ && set PYTHONUTF8=1 && """ & pyExe & """ app.py"
sh.Run cmdLine, 0, False
