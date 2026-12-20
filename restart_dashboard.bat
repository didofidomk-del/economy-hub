@echo off
cd /d "%~dp0"
python scripts\server_control.py restart
timeout /t 2 >nul
