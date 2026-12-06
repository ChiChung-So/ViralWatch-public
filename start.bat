@echo off
chcp 65001 >nul
cd /d "%~dp0"
title ViralWatch - 爆款哨兵

echo ============================================
echo   ViralWatch - 爆款哨兵
echo ============================================
echo.

REM 探测 Python：优先系统 python，其次 WorkBuddy 内置
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY (
  where py >nul 2>&1 && set "PY=py"
)
if not defined PY (
  if exist "D:\Python312\python.exe" set "PY=D:\Python312\python.exe"
)
if not defined PY (
  if exist "%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python3.exe" (
    set "PY=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python3.exe"
  )
)
if not defined PY (
  echo [错误] 没找到 Python。请先安装 Python 3，或运行 bin\setup-chrome.ps1 时一并确认环境。
  pause
  exit /b 1
)

echo 使用 Python: %PY%
echo.

REM 检查独立 Chrome，没有就提示装（不强制，因为 B站账号不需要浏览器）
if not exist "bin\chrome-win64\chrome.exe" (
  echo [提示] 独立 Chrome 还没装。要抓抖音/快手等需登录的平台，请先运行：
  echo   powershell -ExecutionPolicy Bypass -File bin\setup-chrome.ps1
  echo.
)

echo 启动服务，面板将在浏览器打开 http://127.0.0.1:8946
echo 按 Ctrl+C 停止服务。
echo.
start "" "http://127.0.0.1:8946"

"%PY%" viralwatch.py run
if errorlevel 1 (
  echo.
  echo [服务退出] 上面是错误信息。检查 config.json 和 logs\ 目录。
  pause
)
