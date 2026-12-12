@echo off
setlocal
cd /d "%~dp0"
title BanXiaoZhu - BanXiaoZhu Launcher
chcp 936 >nul
set PYTHONIOENCODING=gbk

echo.
echo ========================================
echo    BanXiaoZhu  本地启动
echo ========================================
echo.

where python >nul 2>nul
if errorlevel 1 goto NOPY

python -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)" >nul 2>nul
if errorlevel 1 goto OLDPY

if not exist ".venv\Scripts\python.exe" goto MAKEVENV
goto CHECKDEPS

:MAKEVENV
echo [1/3] 第一次运行，正在创建虚拟环境 .venv ...
python -m venv .venv
if errorlevel 1 goto VENVFAIL
goto CHECKDEPS

:CHECKDEPS
echo [2/3] 检查依赖 ...
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, httpx, multipart" >nul 2>nul
if errorlevel 1 goto INSTALL
goto RUN

:INSTALL
echo       正在安装依赖，第一次大约需要 1 到 3 分钟 ...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt -q
if errorlevel 1 goto PIPFAIL
goto RUN

:RUN
echo [3/3] 启动服务: http://127.0.0.1:8000
echo       浏览器 3 秒后自动打开；关掉这个窗口 = 停止服务
echo.
if not defined BXZ_NO_BROWSER start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8000
echo.
echo 服务已停止。按任意键关闭窗口。
pause >nul
exit /b 0

:OLDPY
echo [错误] Python 版本过低：本项目需要 Python 3.10 或更高版本。
echo        原因：代码里用了 X ^| None 这种写法，Python 3.9 会在启动时直接报错。
echo        当前版本：
python -V
echo        请到 https://www.python.org/downloads/ 安装 3.10 及以上版本后重试。
echo.
pause
exit /b 1

:NOPY
echo [错误] 没找到 python。请先安装 Python 3.10 以上版本，
echo        安装时务必勾选 "Add Python to PATH"，然后重新双击本文件。
echo.
pause
exit /b 1

:VENVFAIL
echo [错误] 创建虚拟环境失败。请确认 Python 安装完整（可运行 python -m venv test）。
echo.
pause
exit /b 1

:PIPFAIL
echo [错误] 依赖安装失败，请检查网络后重试。
echo        手动执行: .venv\Scripts\python.exe -m pip install -r requirements.txt
echo.
pause
exit /b 1
