@echo off
rem Starts the fxbox hub in the background and opens it in its own window.
rem hub.py installs missing packages by itself and shows any problem in a popup.
cd /d "%~dp0"
where pythonw >nul 2>nul && (start "" pythonw hub.py & exit /b)
where pyw >nul 2>nul && (start "" pyw hub.py & exit /b)
start "" python hub.py
