@echo off
setlocal
rem OpenRouter Cache Proxy - Windows launcher (double-click).
rem Settings: edit config.env in this folder (Notepad is fine).
cd /d "%~dp0"
title OpenRouter Cache Proxy

set "PYEXE="
rem Prefer the "py" launcher installed by python.org; then "python" (skip the Microsoft Store stub).
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=py -3"
if defined PYEXE goto found
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul
if not errorlevel 1 set "PYEXE=python"
if defined PYEXE goto found

echo.
echo Python 3.8+ was not found.
echo Install it from https://www.python.org/downloads/windows/  (tick "Add python.exe to PATH")
echo or run in a terminal:  winget install Python.Python.3.12
echo Then double-click this file again.
echo.
if not defined LOG_FILE pause
exit /b 1

:found
echo Using: %PYEXE%
%PYEXE% "%~dp0openrouter_cache_proxy.py" %*
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo The proxy exited with code %CODE%. See the messages above.
  if not defined LOG_FILE pause
)
endlocal & exit /b %CODE%
