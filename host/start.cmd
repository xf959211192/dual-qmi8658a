@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -B app.py
) else (
    py -B app.py
)
if errorlevel 1 pause
