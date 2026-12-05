@echo off
setlocal
rem Creates a shortcut in your Startup folder so the proxy starts (hidden) when you log in.
cd /d "%~dp0"
set "TARGET=%~dp0start-windows-hidden.vbs"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ws = New-Object -ComObject WScript.Shell; $lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'OpenRouterCacheProxy.lnk'; $s = $ws.CreateShortcut($lnk); $s.TargetPath = Join-Path $env:WINDIR 'System32\wscript.exe'; $s.Arguments = '\"' + $env:TARGET + '\"'; $s.WorkingDirectory = (Split-Path -Parent $env:TARGET); $s.Save(); Write-Host ('Created: ' + $lnk)"
if errorlevel 1 (
  echo Failed to create the shortcut. Do it manually: Win+R, type shell:startup, and put a shortcut to start-windows-hidden.vbs there.
  pause
  exit /b 1
)
echo The proxy will start automatically at next login (no window; log: %~dp0proxy.log).
echo Starting it now in the background...
wscript.exe "%TARGET%"
timeout /t 3 >nul
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://127.0.0.1:8787/health).Content } catch { 'Proxy not reachable on 8787 yet - check proxy.log' }"
pause
