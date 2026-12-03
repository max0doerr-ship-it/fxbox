@echo off
rem Same as "fxbox hub.bat" but keeps a window open so you can see any error.
cd /d "%~dp0"
python hub.py
pause
