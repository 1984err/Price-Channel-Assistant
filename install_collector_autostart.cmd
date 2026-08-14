@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Project environment not found. Run setup.cmd first.
    exit /b 1
)

".venv\Scripts\python.exe" -c "from research_service import set_autostart,start_service; print(set_autostart(True)[1]); print(start_service()[1])"
if errorlevel 1 exit /b 1
endlocal
