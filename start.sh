#!/bin/sh
# macOS / Linux: open the Reel transcriber in your browser.
cd "$(dirname "$0")"
python3 -c "import yt_dlp, faster_whisper, mcp" 2>/dev/null || python3 -m pip install -r requirements.txt
exec python3 web.py
