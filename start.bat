@echo off
rem Double-click to open the Reel transcriber in your browser.
cd /d "%~dp0"
title Reel transcriber

where python >nul 2>nul || (
  echo Installing Python...
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
  echo Python installed. Close this window and double-click start.bat again.
  pause & exit /b
)
where ffmpeg >nul 2>nul || (
  echo Installing ffmpeg...
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
  echo ffmpeg installed. Close this window and double-click start.bat again.
  pause & exit /b
)
python -c "import yt_dlp, faster_whisper, mcp" 2>nul || (
  echo First start: installing the transcription tools, this takes a few minutes...
  python -m pip install -r requirements.txt || (pause & exit /b)
)

rem Use your Opera GX Instagram login if Opera GX is installed (close Opera first).
if exist "%APPDATA%\Opera Software\Opera GX Stable" if not defined TRANSCRIBE_COOKIES_BROWSER (
  set "TRANSCRIBE_COOKIES_BROWSER=opera:%APPDATA%\Opera Software\Opera GX Stable"
)

python web.py
pause
