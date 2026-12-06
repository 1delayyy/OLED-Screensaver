@echo off
setlocal EnableDelayedExpansion
title OLED Screensaver - first-run check
echo.
echo  OLED Screensaver - first-run check
echo  ==================================
echo.

rem ---- Windows: this app is for 64-bit Windows 10 or 11 ----
echo  Windows:
ver
if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" (echo    64-bit: yes) else (echo    64-bit: no - this app needs 64-bit Windows.)
echo.

rem ---- Python: only for building from source; the downloaded .exe needs none ----
where python >nul 2>nul
if not errorlevel 1 goto have_python
echo  Python: not installed.
echo    It is only needed to build this app from source; the downloaded .exe runs without it.
choice /c YN /n /m "  Install Python now with winget? (Y/N) "
if errorlevel 2 goto no_winget
where winget >nul 2>nul
if errorlevel 1 goto no_winget
winget install -e --id Python.Python.3.12 --source winget --accept-package-agreements --accept-source-agreements
if errorlevel 1 goto no_winget
echo  Python installed. Open a new terminal so its PATH takes effect.
goto we_check
:no_winget
echo  So: open https://www.python.org/downloads/ and tick "Add python.exe to PATH" when it asks.
start "" "https://www.python.org/downloads/"
goto we_check
:have_python
for /f "delims=" %%v in ('python --version 2^>^&1') do echo  Python: %%v
echo.

rem ---- Wallpaper Engine: the one thing no script can install for you ----
set "WE_DIR="
if exist "%ProgramFiles(x86)%\Steam\steamapps\common\wallpaper_engine" set "WE_DIR=%ProgramFiles(x86)%\Steam\steamapps\common\wallpaper_engine"
if not defined WE_DIR if exist "%ProgramFiles%\Steam\steamapps\common\wallpaper_engine" set "WE_DIR=%ProgramFiles%\Steam\steamapps\common\wallpaper_engine"
echo  Wallpaper Engine:
if defined WE_DIR goto we_found
echo    not in the usual Steam folders.
if exist "%ProgramFiles(x86)%\Steam\steam.exe" goto we_steam
if exist "%ProgramFiles%\Steam\steam.exe" goto we_steam
goto we_web
:we_found
echo    found at !WE_DIR!
echo    The app finds it itself too - run it as the same user as this app.
goto done
:we_steam
echo    Steam is here but Wallpaper Engine is not. It is a paid Steam app: no script can
echo    install it for you, but one click can. I opened its Steam page.
start "" "steam://store/431960"
goto done
:we_web
echo    Neither Steam nor Wallpaper Engine is here, and it is a paid Steam app: no script
echo    can install it for you. I opened the maker's page, where one click starts the install.
start "" "https://www.wallpaperengine.io/"
goto done

:done
echo.
echo  Then:
echo    - downloaded the .exe?  Run it; nothing else to install.
echo    - building from source?  build_exe.bat, then Install.bat.
echo.
pause