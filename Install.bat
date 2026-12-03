@echo off
cd /d "%~dp0"
set "SRC=dist\OLED Screensaver\OLED Screensaver.exe"
if exist "%SRC%" goto run
set "SRC=OLED Screensaver.exe"
if exist "%SRC%" goto run

echo The program was not found. Run build_exe.bat first to create it - it ends up in
echo "dist\OLED Screensaver".
pause
exit /b 1

:run
start "" "%SRC%" --install
exit /b 0
