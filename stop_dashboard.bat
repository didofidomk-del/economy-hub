@echo off
cd /d "%~dp0"
python scripts\server_control.py stop
timeout /t 2 >nul
