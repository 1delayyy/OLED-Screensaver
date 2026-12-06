@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install it from https://www.python.org/downloads/
    echo IMPORTANT: tick "Add python.exe to PATH" in the installer, then run this again.
    start https://www.python.org/downloads/
    pause
    exit /b 1
)

echo Installing the build tool, one time...
python -m pip install --upgrade pyinstaller
if errorlevel 1 (
    echo Could not install PyInstaller. Check your internet connection and try again.
    pause
    exit /b 1
)

echo Installing the optional tray icon packages...
python -m pip install --upgrade pystray pillow
if errorlevel 1 echo The tray icon packages could not be installed. The app will still work, just without a tray icon.

echo Creating the icon...
python make_icon.py
if errorlevel 1 echo The icon could not be created. Building without one.

echo Building the program (a folder: the .exe plus the files it needs)...
rem -y replaces the build that is already there: dist\OLED Screensaver is output, so a second run would otherwise stop
rem --exclude-module numpy: Pillow imports numpy where it has it, guarded, and PyInstaller bundles the whole of it -
rem twelve megabytes this program never uses at runtime. Excluded, the build stays the size it has always been.
if exist "oled.ico" (
    python -m PyInstaller --noconsole --onedir --clean -y --exclude-module numpy --hidden-import pystray._win32 --icon "oled.ico" --add-data "oled.ico;." --name "OLED Screensaver" --distpath "dist" --workpath "%TEMP%\oled_build" "idle_black_app.py"
) else (
    python -m PyInstaller --noconsole --onedir --clean -y --exclude-module numpy --hidden-import pystray._win32 --name "OLED Screensaver" --distpath "dist" --workpath "%TEMP%\oled_build" "idle_black_app.py"
)
if errorlevel 1 (
    echo Build failed. See the messages above.
    pause
    exit /b 1
)

rmdir /s /q "%TEMP%\oled_build" 2>nul
del "OLED Screensaver.spec" 2>nul
echo.
echo Done! The program is the folder "dist\OLED Screensaver" - keep the .exe and the "_internal" folder together.
echo Double-click Install.bat to install it with a Start menu entry and an easy uninstall, or just run
echo "dist\OLED Screensaver\OLED Screensaver.exe" from where it is.
if exist "OLED Screensaver.exe" (
    echo.
    echo Note: an older one-file "OLED Screensaver.exe" is still in this folder. Nothing uses it now - delete it
    echo once the new build is installed, so there is only one copy of the program on this PC.
)
pause
