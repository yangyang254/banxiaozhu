@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   BanXiaoZhu - build standalone exe
echo ============================================
echo.

REM ---- 1. pick python: prefer the project venv ----
if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
    echo [1/5] venv found: .venv
) else (
    set "PY=python"
    echo [1/5] no .venv, fall back to system python
)
"%PY%" -c "import sys; print('      Python', sys.version.split()[0])" || goto :ERRPY

REM ---- 2. pyinstaller ----
echo [2/5] check PyInstaller ...
"%PY%" -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo       not installed, installing ...
    "%PY%" -m pip install "pyinstaller==6.22.3" -i https://pypi.tuna.tsinghua.edu.cn/simple || goto :ERRPIP
)

REM ---- 3. runtime deps, so the build env matches requirements.txt ----
echo [3/5] install runtime deps ...
"%PY%" -m pip install -q -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple || goto :ERRPIP

REM ---- 4. build ----
echo [4/5] building, first run takes 1-3 minutes ...
"%PY%" -m PyInstaller build.spec --noconfirm --clean || goto :ERRBUILD

REM ---- 5. verify output ----
echo [5/5] verify ...
if not exist "dist\banxiaozhu.exe" goto :ERREXE
for %%F in ("dist\banxiaozhu.exe") do echo       OK: dist\banxiaozhu.exe  %%~zF bytes

REM .env must never end up inside the package
if exist "dist\.env" (
    echo.
    echo [DANGER] dist\.env exists - your API key would ship with the exe. Do NOT send it out.
    goto :ERREXE
)
if exist ".env.example" copy /y ".env.example" "dist\.env.example" >nul

echo.
echo ============================================
echo   Done. dist\banxiaozhu.exe is a single file.
echo.
echo   Before running it the first time:
echo     1. copy .env next to the exe (put your DEEPSEEK_API_KEY there)
echo     2. double click the exe; a browser opens automatically
echo     3. data is saved to banxiaozhu.db in the same folder
echo ============================================
echo.
pause
exit /b 0

:ERRPY
echo [ERROR] Python not found. Install Python 3.10+ or create .venv first.
goto :FAILED

:ERRPIP
echo [ERROR] pip install failed. Check network, or try a mirror index.
goto :FAILED

:ERRBUILD
echo [ERROR] build failed. Scroll up for the PyInstaller error.
goto :FAILED

:ERREXE
echo [ERROR] dist\banxiaozhu.exe was not produced.

:FAILED
echo.
pause
exit /b 1
