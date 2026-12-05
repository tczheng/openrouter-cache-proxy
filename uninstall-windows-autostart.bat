@echo off
rem Removes the Startup shortcut and stops a running proxy.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'OpenRouterCacheProxy.lnk'; if (Test-Path $lnk) { Remove-Item $lnk; Write-Host ('Removed: ' + $lnk) } else { Write-Host 'No startup shortcut found.' }; Get-CimInstance Win32_Process | Where-Object { $_.Name -match '^pyw?(thonw?)?\.exe$' -and $_.CommandLine -like '*openrouter_cache_proxy.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('Stopped PID ' + $_.ProcessId) }"
pause
