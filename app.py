"""Reel transcriber as a desktop app (built into ReelTranscriber.exe).

It opens the transcriber page in its own window. "Log in to Instagram" opens
Instagram in a second window of the app. Once you are signed in there, the
app saves that login to a cookies file and uses it for every download. It
never reads Opera's or any other browser's cookies, so your browser can stay
open.

  ReelTranscriber.exe              start the app
  ReelTranscriber.exe --selftest   check the bundle works (used by the build)
"""
from __future__ import annotations

import email.utils
import os
import sys
import threading
import time
from pathlib import Path

DATA = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "ReelTranscriber"
DATA.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("TRANSCRIBE_HOME", str(DATA / "transcripts"))
COOKIES = DATA / "instagram_cookies.txt"

# A windowed .exe has no console: send output to a log file so libraries that print don't crash.
if sys.stdout is None or sys.stderr is None:
    _log = open(DATA / "app.log", "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or _log
    sys.stderr = sys.stderr or _log
LOGIN_URL = "https://www.instagram.com/accounts/login/"

import server as core  # noqa: E402  (needs TRANSCRIBE_HOME set first)
import web  # noqa: E402


def to_netscape(cookies) -> str:
    """pywebview cookies (SimpleCookie objects) -> Netscape cookies.txt that yt-dlp reads."""
    lines = ["# Netscape HTTP Cookie File", "# Saved by Reel transcriber from its Instagram login window", ""]
    for jar in cookies:
        for name, m in jar.items():
            domain = m["domain"] or ".instagram.com"
            try:
                exp = int(email.utils.parsedate_to_datetime(m["expires"]).timestamp()) if m["expires"] else 0
            except Exception:
                exp = 0
            exp = max(exp, 0)
            prefix = "#HttpOnly_" if m["httponly"] else ""
            sub = "TRUE" if domain.startswith(".") else "FALSE"
            lines.append("\t".join([prefix + domain, sub, m["path"] or "/", "TRUE" if m["secure"] else "FALSE",
                                    str(exp), name, m.value]))
    return "\n".join(lines) + "\n"


def has_session(cookies) -> bool:
    return any("sessionid" in jar and jar["sessionid"].value for jar in cookies)


class App:
    def __init__(self):
        self.login_window = None
        self.message = ""
        if COOKIES.exists():
            os.environ["TRANSCRIBE_COOKIES"] = str(COOKIES)

    def status(self) -> dict:
        logged = COOKIES.exists()
        return {"logged_in": logged, "login_open": self.login_window is not None, "message": self.message,
                "saved_at": COOKIES.stat().st_mtime if logged else None}

    def _save(self, cookies) -> None:
        tmp = COOKIES.with_suffix(".tmp")
        tmp.write_text(to_netscape(cookies), encoding="utf-8")
        tmp.replace(COOKIES)
        os.environ["TRANSCRIBE_COOKIES"] = str(COOKIES)

    def login(self) -> None:
        import webview
        if self.login_window is not None:
            try:
                self.login_window.show()
                return
            except Exception:
                self.login_window = None
        self.message = "Log in to Instagram in the window that opened."
        w = webview.create_window("Log in to Instagram", LOGIN_URL, width=480, height=760)
        self.login_window = w
        w.events.closed += lambda: setattr(self, "login_window", None)
        threading.Thread(target=self._watch, args=(w,), daemon=True).start()

    def _watch(self, w) -> None:
        """Wait until the login window holds an Instagram session, save it, close the window."""
        deadline = time.time() + 15 * 60
        while time.time() < deadline and self.login_window is w:
            time.sleep(2)
            try:
                cookies = w.get_cookies()
            except Exception:
                continue
            if has_session(cookies):
                time.sleep(3)  # let Instagram finish setting its other cookies
                try:
                    cookies = w.get_cookies()
                except Exception:
                    pass
                self._save(cookies)
                self.message = "Logged in. Instagram reels now download with your login."
                try:
                    w.destroy()
                except Exception:
                    pass
                return
        if self.login_window is w:
            self.message = "Login window timed out. Click Log in to Instagram to try again."

    def logout(self) -> None:
        COOKIES.unlink(missing_ok=True)
        os.environ.pop("TRANSCRIBE_COOKIES", None)
        self.message = "Instagram login removed from this app."

    def refresh(self) -> None:
        """At start-up, quietly reload Instagram in a hidden window to renew the saved cookies."""
        import webview
        if not COOKIES.exists():
            return
        w = webview.create_window("refresh", "https://www.instagram.com/", hidden=True)

        def done():
            try:
                time.sleep(3)
                c = w.get_cookies()
                if has_session(c):
                    self._save(c)
            except Exception:
                pass
            finally:
                try:
                    w.destroy()
                except Exception:
                    pass
        w.events.loaded += lambda: threading.Thread(target=done, daemon=True).start()


def selftest() -> int:
    """Check the bundled tools: ffmpeg, yt-dlp, Whisper (tiny model) and the web server."""
    import json
    import subprocess
    import tempfile
    import urllib.request
    out = Path(os.environ.get("SELFTEST_OUT", DATA / "selftest.txt"))
    log = []
    try:
        ff = core._ffmpeg()
        log.append("ffmpeg: " + subprocess.run([ff, "-version"], capture_output=True, text=True).stdout.split("\n")[0])
        import yt_dlp
        log.append("yt-dlp: " + yt_dlp.version.__version__)
        os.environ["WHISPER_MODEL"] = "tiny"
        tmp = Path(tempfile.mkdtemp())
        clip = tmp / "selftest.mp4"
        subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "4", "-shortest", str(clip)], check=True)
        rec = core._process(str(clip), "en")
        frames = list((core.HOME / rec["id"] / "frames").glob("*.jpg"))
        log.append(f"whisper: ran ({rec['transcript_source']}), frames: {len(frames)}")
        assert frames, "no frames extracted"
        srv = web.make_server(0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        info = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/info"))
        page = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read()
        assert b"Reel transcriber" in page
        log.append(f"web: ok {info}")
        import webview  # noqa: F401
        log.append("pywebview: imported")
        log.append("SELFTEST OK")
        code = 0
    except Exception as e:
        import traceback
        log.append("SELFTEST FAILED: " + "".join(traceback.format_exception(e)))
        code = 1
    out.write_text("\n".join(log), encoding="utf-8")
    return code


def main() -> None:
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    import webview
    app = App()
    web.APP = app
    srv = web.make_server()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    webview.create_window("Reel transcriber", url, width=1240, height=880, min_size=(420, 600))
    # private_mode=False + storage_path keeps the Instagram login between starts.
    webview.start(app.refresh, private_mode=False, storage_path=str(DATA / "webview"))


if __name__ == "__main__":
    main()
