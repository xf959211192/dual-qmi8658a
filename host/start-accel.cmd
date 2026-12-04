@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -B accel_app.py
) else (
    py -B accel_app.py
)
if errorlevel 1 pause
