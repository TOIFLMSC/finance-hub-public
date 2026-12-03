@echo off
cd /d "%~dp0"
python finance_hub.py --open-browser
if errorlevel 1 pause
