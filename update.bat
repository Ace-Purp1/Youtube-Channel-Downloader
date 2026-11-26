@echo off
cd /d "%~dp0"
call find_python.bat
if not defined PY ( echo Run setup.bat first. & pause & exit /b 1 )
echo Updating yt-dlp...
"%PY%" -m pip install --upgrade "yt-dlp[default]" sv-ttk pillow
pause
