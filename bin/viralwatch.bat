@echo off
REM 爆款哨兵入口（Windows）：bin\viralwatch.bat <login|once|run|serve|status|test>
setlocal
cd /d "%~dp0.."
set "PY=python"
where python >nul 2>&1 || set "PY=py -3"
%PY% viralwatch.py %*
endlocal
