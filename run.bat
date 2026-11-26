@echo off
cd /d "%~dp0"
call find_python.bat
if not defined PY (
    echo Python isn't installed yet. Run setup.bat first.
    pause
    exit /b 1
)
"%PY%" -c "import yt_dlp" >nul 2>nul || (echo yt-dlp missing - run setup.bat first. & pause & exit /b 1)
start "" "%PY%" channel_downloader.py
