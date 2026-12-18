@echo off
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" goto missing
"%~dp0.venv\Scripts\python.exe" -u main.py
pause
exit /b
:missing
echo Run environment setup first.
pause
