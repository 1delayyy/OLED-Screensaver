@echo off
set "APP=%LOCALAPPDATA%\Programs\OLED Screensaver\OLED Screensaver.exe"
if not exist "%APP%" goto missing
start "" "%APP%" --uninstall
exit /b 0

:missing
echo OLED Screensaver does not appear to be installed.
echo You can also remove it from Settings, then Apps.
pause
exit /b 1
