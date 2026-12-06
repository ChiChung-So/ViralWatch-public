@echo off
chcp 65001 >nul
title 检查 ViralWatch 面板自启状态
echo === 开机自启检查 ===
echo.

set "VBS=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\ViralWatch-Panel.vbs"
if exist "%VBS%" (
  echo [√] 启动脚本已安装
) else (
  echo [X] 启动脚本不存在！
)

echo.
echo --- 最近的启动记录 ---
set "LOG=D:\Appdata\WorkBuddy\WorkSpace\2026-12-02-22-27-19\viralwatch-linux\logs\autostart.log"
if exist "%LOG%" (
  powershell -NoProfile -NonInteractive -WindowStyle Hidden -Command "Get-Content '%LOG%' -Tail 8"
) else (
  echo 还没有启动日志 —— 说明重启后脚本还没被触发过
)

echo.
echo --- 当前面板状态 ---
powershell -NoProfile -NonInteractive -WindowStyle Hidden -Command "try { $r=Invoke-WebRequest 'http://127.0.0.1:8946/api/health' -TimeoutSec 3 -UseBasicParsing; Write-Output ('[√] 面板正在运行: '+$r.Content) } catch { Write-Output '[X] 面板当前没在运行' }"

echo.
echo 系统开机时间：
powershell -NoProfile -NonInteractive -WindowStyle Hidden -Command "(Get-CimInstance Win32_OperatingSystem).LastBootUpTime"

echo.
pause
