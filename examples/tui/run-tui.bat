@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 exit /b 1
)
if not exist ".venv\.dependencies-installed" (
    ".venv\Scripts\python.exe" -m pip install -e "..\.." -r requirements.txt
    if errorlevel 1 exit /b 1
    type nul > ".venv\.dependencies-installed"
)
if not exist ".venv\libmpv-2.dll" (
    ".venv\Scripts\python.exe" -B setup_audio.py
    if errorlevel 1 exit /b 1
)
".venv\Scripts\python.exe" -B player.py
exit /b %errorlevel%
