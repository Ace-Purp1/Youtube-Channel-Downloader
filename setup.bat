@echo off
cd /d "%~dp0"
title Channel Downloader - Setup
echo ===============================================
echo  YouTube Channel Downloader - one-time setup
echo ===============================================
echo.

call find_python.bat
if not defined PY (
    echo Python is not installed. Installing Python 3.12 now...
    winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
    call find_python.bat
)
if not defined PY (
    echo.
    echo Could not install Python automatically.
    echo Please install it from https://www.python.org/downloads/
    echo IMPORTANT: tick "Add python.exe to PATH" on the first screen of the installer.
    echo Then run setup.bat again.
    start https://www.python.org/downloads/
    pause
    exit /b 1
)
echo Using Python: %PY%
echo.

echo Installing / updating yt-dlp, theme and thumbnail support...
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install --upgrade "yt-dlp[default]" sv-ttk pillow
if errorlevel 1 (
    echo.
    echo Installing yt-dlp failed - check your internet connection and run setup.bat again.
    pause
    exit /b 1
)

echo.
where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo Installing ffmpeg - needed for 1080p+ and MP3...
    winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)
where deno >nul 2>nul
if errorlevel 1 (
    echo Installing Deno - JavaScript runtime yt-dlp uses for YouTube...
    winget install -e --id DenoLand.Deno --accept-source-agreements --accept-package-agreements
)

echo.
echo ===============================================
echo  Setup complete!
echo  Next: double-click build_exe.bat to make the .exe
echo        (or run.bat to open the app straight away)
echo  If ffmpeg or Deno were just installed, sign out and back in once.
echo ===============================================
pause
