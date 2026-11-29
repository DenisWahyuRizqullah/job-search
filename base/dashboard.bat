@echo off
cd /d "%~dp0"
python scripts\store.py --serve
if errorlevel 1 pause
