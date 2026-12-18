@echo off
chcp 65001 >nul
"%ComSpec%" /d /c ""%~dp0environment_menu.cmd""
if not errorlevel 1 exit /b 0
pause
exit /b 1
