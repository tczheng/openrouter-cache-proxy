' OpenRouter Cache Proxy - start without a console window (for the Startup folder).
' Log file: proxy.log in this folder.
Option Explicit
Dim sh, fso, dir, env
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set env = sh.Environment("PROCESS")
env("LOG_FILE") = dir & "\proxy.log"
sh.CurrentDirectory = dir
' Runs: cmd /c ""<dir>\start-windows.bat""   (window style 0 = hidden)
sh.Run "cmd /c """"" & dir & "\start-windows.bat""""", 0, False
