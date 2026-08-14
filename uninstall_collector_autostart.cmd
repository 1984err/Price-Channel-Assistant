@echo off
setlocal
cd /d "%~dp0"

".venv\Scripts\python.exe" -c "from research_service import set_autostart,stop_service; print(set_autostart(False)[1]); print(stop_service()[1])"
endlocal
