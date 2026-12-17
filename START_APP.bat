@echo off
cd /d "%~dp0"

if exist "%LocalAppData%\Programs\Python\Python312\python.exe" (
  "%LocalAppData%\Programs\Python\Python312\python.exe" run.py
) else (
  python run.py
)

if errorlevel 1 pause
