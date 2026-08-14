@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Project environment not found. Run setup.cmd first.
    exit /b 1
)
".venv\Scripts\python.exe" export_pattern_dataset.py
