@echo off
chcp 65001 >nul
setlocal
set "HERE=%~dp0"
set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%HERE%xqc.py" start
echo.
echo 按任意键关闭此窗口...
pause >nul
endlocal
