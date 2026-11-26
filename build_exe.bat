@echo off
cd /d "%~dp0"
call find_python.bat
if not defined PY (
    echo Python isn't installed yet. Run setup.bat first, then this again.
    pause
    exit /b 1
)
echo Building ChannelDownloader.exe with %PY% ...
"%PY%" -m pip install --upgrade pyinstaller "yt-dlp[default]" sv-ttk pillow
"%PY%" -m PyInstaller --noconfirm --onefile --windowed --name ChannelDownloader --icon app.ico --add-data "app.ico;." --collect-data sv_ttk --collect-all yt_dlp_ejs channel_downloader.py
if not exist "dist\ChannelDownloader.exe" (
    echo.
    echo Build FAILED - scroll up to see the error, or send it to me.
    pause
    exit /b 1
)
echo.
echo Success! Your app: %~dp0dist\ChannelDownloader.exe
explorer "%~dp0dist"
pause
