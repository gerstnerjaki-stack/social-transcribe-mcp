# Social media transcription MCP server

A free, self-hosted rebuild of the [Transcript Magic MCP server](https://github.com/mcp/com.transcriptmagic/transcript-magic).
It has the same tools under the same names, runs on your own computer, and needs no account or credits. It also does two
things the hosted one can't: it **shows Claude the video** (`get_frames`) and it **reads posts behind a login**
(Instagram reels) with your own browser's cookies.

Transcript Magic's repository holds no code, only a pointer to their hosted server
(`https://mcp.transcriptmagic.com/mcp`, Google sign-in, 1 credit per video). This server rebuilds its behaviour
from the documented tool list, using [yt-dlp](https://github.com/yt-dlp/yt-dlp) to fetch videos and
[faster-whisper](https://github.com/SYSTRAN/faster-whisper) to turn speech into text.

## Windows app (easiest)

Download **ReelTranscriber.exe** from the
[latest release](https://github.com/gerstnerjaki-stack/social-transcribe-mcp/releases/tag/app-latest) and
double-click it. Nothing else to install: Python, ffmpeg and the speech-to-text engine are inside.

1. Click **Log in to Instagram** at the top. Instagram opens in a small window of the app; log in there once.
   The window closes by itself, and the app keeps that login (renewed each time you start it).
   **Your browser can stay open**: the app has its own login and never reads Opera's cookies.
2. Paste a reel link and press **Transcribe**: transcript, frames and comments, as in the browser version.

Everything is kept in `%LOCALAPPDATA%\ReelTranscriber` (transcripts, the Instagram login, `app.log`).
**Log out** in the app deletes the saved login. The first transcription downloads the speech model (about 480 MB).

Windows may warn "Windows protected your PC" because the app isn't signed: click **More info → Run anyway**.

The exe is built by GitHub Actions on a Windows machine (`.github/workflows/build-windows.yml`) each time
`main` changes; the build runs `ReelTranscriber.exe --selftest` (ffmpeg, Whisper, web page) before publishing.

## Browser version

**Windows:** double-click `start.bat`. The first time, it installs Python, ffmpeg and the transcription tools
(if it installs Python or ffmpeg, it asks you to double-click it once more), then opens
**http://127.0.0.1:8765** in your browser. Paste a reel link and press **Transcribe**. You get:

- the transcript with timestamps, and buttons to copy it with times, as plain text or as SRT subtitles
- frames from the video, one every 2 seconds; click one to enlarge it
- **Load comments**: the caption and comments, with the creator's replies highlighted, and a switch to show only
  the creator's answers and the questions they answered
- **Saved transcripts**: everything you've transcribed, searchable

If Opera GX is installed, `start.bat` uses its Instagram login automatically. **Close Opera GX before you start
it**, or Windows may keep the login locked. Keep the black window open while you use the page; close it to stop.

macOS / Linux: run `./start.sh`.

The page only runs on your computer (127.0.0.1) and refuses requests from other websites.

## Tools (for Claude)

| Tool | What it does | From Transcript Magic? |
|---|---|---|
| `transcribe` | Transcript of one link or local video file. Header with title, creator, date, views. `format`: timestamps / text / srt. Long ones come in parts (`max_chars`, `offset`); after ~45 s you get a `job_id`. Uses the platform's captions when there are any, otherwise speech-to-text. | yes |
| `transcribe_many` | Up to 10 links at once, in parallel | yes |
| `get_job_status` | Result or progress of a long job | yes |
| `list_videos` | Newest videos of a YouTube channel, TikTok profile or Instagram profile | yes |
| `list_saved_transcripts` | Search everything transcribed so far, with the text around each match | yes |
| `get_saved_transcript` | One saved transcript, by id or link | yes |
| `get_frames` | Still frames from across the video, as images, so Claude can read on-screen text and charts | **new** |
| `get_comments` | Caption plus comments, with the creator's own replies marked `[AUTHOR]` | **new** |

Prompts: `twitter_thread`, `linkedin_post`, `blog_post`, `reddit_post`, `instagram_caption`,
`youtube_description`, `email_newsletter`, `faq` (as in Transcript Magic), plus `strategy_notes`, which writes
trading rules with each one tagged by where it was said, or UNKNOWN.

Errors end with `[code: … · retry: yes|no]`, as in Transcript Magic, so Claude knows whether to try again.

## Install (Windows, macOS or Linux)

1. Install **Python 3.10+** and **ffmpeg**:
   - Windows: `winget install Python.Python.3.12` and `winget install Gyan.FFmpeg`
   - macOS: `brew install python ffmpeg`
2. In this folder: `pip install -r requirements.txt`
3. Add it to Claude:
   - **Claude Code**: this folder's `.mcp.json` already declares it. Open Claude Code here and approve
     the `social-transcribe` server. Or register it for every project:
     `claude mcp add social-transcribe -- python3 /full/path/to/server.py`
   - **Claude Desktop**: in `claude_desktop_config.json` (Windows: `%APPDATA%\Claude\claude_desktop_config.json`):
     ```json
     { "mcpServers": { "social-transcribe": {
         "command": "python",
         "args": ["C:\\path\\to\\transcribe-mcp\\server.py"],
         "env": { "TRANSCRIBE_COOKIES_BROWSER": "opera:C:\\Users\\YOU\\AppData\\Roaming\\Opera Software\\Opera GX Stable" }
     } } }
     ```
     Then restart Claude Desktop.
4. Ask Claude: *"Transcribe https://www.instagram.com/reel/… and show me the frames."*

The first transcription downloads the Whisper model (about 480 MB for `small`). Set `WHISPER_MODEL` to `base`
for speed or `medium` for accuracy.

## Instagram and other login-walled posts

Instagram often refuses logged-out downloads ("rate-limit", "login page", HTTP 429). Give the server your login,
in one of two ways:

- `TRANSCRIBE_COOKIES_BROWSER=opera:<Opera GX profile folder>`: reads cookies straight from your browser. On
  Windows, close Opera first if it says the cookie database is locked.
- `TRANSCRIBE_COOKIES=<path to cookies.txt>`: a file exported with a browser extension such as
  "Get cookies.txt LOCALLY".

Cookies are your login: keep them on your own computer and never commit them.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `TRANSCRIBE_HOME` | `~/.transcribe-mcp` | Where videos, frames and transcripts are saved |
| `TRANSCRIBE_COOKIES` | none | Path to a cookies.txt |
| `TRANSCRIBE_COOKIES_BROWSER` | none | `browser` or `browser:profile-path` |
| `WHISPER_MODEL` | `small` | faster-whisper model |

## Test

`python tests/smoke.py` starts the server, connects as an MCP client and calls the tools.
