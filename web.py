"""Browser version of the transcription server.

Run `python web.py` (or double-click start.bat on Windows). It opens
http://127.0.0.1:8765 in your browser: paste a reel or video link to get the
transcript, the frames and the comments. It runs only on your own computer
and listens on 127.0.0.1, so nothing outside your PC can reach it.
"""
from __future__ import annotations

import json
import mimetypes
import os
import re
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp

import server as core

PORT = int(os.environ.get("TRANSCRIBE_PORT", "8765"))
APP = None  # set by app.py: an object with status(), login() and logout()
PAGE = Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / "web.html"


def _public(rec: dict) -> dict:
    frames = sorted((core.HOME / rec["id"] / "frames").glob("*.jpg"))
    return {**{k: rec.get(k) for k in ("id", "webpage_url", "platform", "title", "creator", "creator_id", "date",
                                       "views", "likes", "duration", "caption", "transcript_source", "segments")},
            "frames": [f"/frames/{rec['id']}/{f.name}" for f in frames]}


def _comments(url: str) -> dict:
    opts = core._ydl_opts(getcomments=True)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(core._clean_url(url), download=False)
    except Exception as e:
        raise core._classify(e) from e
    creator = {str(x).lower() for x in (info.get("uploader"), info.get("uploader_id"), info.get("channel")) if x}
    out = []
    for c in (info.get("comments") or [])[:300]:
        out.append({"author": c.get("author"), "text": (c.get("text") or "").strip(),
                    "is_author": bool(c.get("author_is_uploader") or str(c.get("author", "")).lower() in creator),
                    "is_reply": c.get("parent") not in (None, "root"), "likes": c.get("like_count")})
    return {"caption": info.get("description"), "creator": info.get("uploader"), "comments": out}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _err(self, e: Exception):
        msg = getattr(e, "msg", None) or str(e)
        self._json({"error": msg, "code": getattr(e, "code", "failed"), "retry": getattr(e, "retry", False)}, 400)

    def _local_only(self) -> bool:
        # Refuse requests a web page on another site could send to this server.
        host = (self.headers.get("Host") or "").split(":")[0]
        origin = self.headers.get("Origin")
        if host not in ("127.0.0.1", "localhost") or (origin and not re.match(r"https?://(127\.0\.0\.1|localhost)(:\d+)?$", origin)):
            self._json({"error": "Only this computer's browser can use this page."}, 403)
            return False
        return True

    def do_GET(self):
        if not self._local_only():
            return
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if u.path == "/api/info":
                return self._json({"app": APP is not None, **(APP.status() if APP else {})})
            if u.path.startswith("/api/job/"):
                job = core.JOBS.get(u.path.rsplit("/", 1)[1])
                if not job:
                    return self._json({"error": "Unknown job (the server may have restarted)."}, 404)
                if job["status"] == "done":
                    return self._json({"status": "done", "record": _public(job["record"])})
                if job["status"] == "failed":
                    e = job.get("exc")
                    return self._json({"status": "failed", "error": getattr(e, "msg", None) or job["error"],
                                       "retry": getattr(e, "retry", False)})
                return self._json({"status": "running", "progress": job["progress"]})
            if u.path == "/api/saved":
                term = q.get("q", "").lower()
                rows = []
                for r in core._index():
                    hay = " ".join(str(x) for x in (r.get("title"), r.get("creator"), r.get("caption"), r.get("url"),
                                                    " ".join(s["text"] for s in r["segments"]))).lower()
                    if term in hay:
                        rows.append({"id": r["id"], "title": r.get("title"), "creator": r.get("creator"),
                                     "platform": r.get("platform"), "webpage_url": r.get("webpage_url"),
                                     "saved_at": r.get("saved_at")})
                return self._json(rows[:100])
            if u.path.startswith("/api/saved/"):
                rec = core._find(u.path.split("/api/saved/", 1)[1])
                return self._json(_public(rec)) if rec else self._json({"error": "Not found"}, 404)
            m = re.fullmatch(r"/frames/([A-Za-z0-9_.-]+)/(f_\d+\.jpg)", u.path)
            if m:
                f = core.HOME / m.group(1) / "frames" / m.group(2)
                if f.is_file():
                    return self._send(200, f.read_bytes(), "image/jpeg")
            self._json({"error": "Not found"}, 404)
        except Exception as e:
            self._err(e)

    def do_POST(self):
        if not self._local_only():
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path == "/api/transcribe":
                url = core._clean_url(body.get("url", ""))
                if rec := core._find(url):
                    return self._json({"status": "done", "record": _public(rec)})
                job = core._start_job(url, body.get("language") or None)
                return self._json({"status": "running", "job_id": job["id"]})
            if self.path in ("/api/login", "/api/logout") and APP:
                (APP.login if self.path == "/api/login" else APP.logout)()
                return self._json({"app": True, **APP.status()})
            if self.path == "/api/comments":
                return self._json(_comments(body.get("url", "")))
            self._json({"error": "Not found"}, 404)
        except Exception as e:
            self._err(e)


def make_server(port: int = PORT) -> ThreadingHTTPServer:
    try:
        return ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:  # port taken: let the system pick one
        return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def main():
    srv = make_server()
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    print(f"Transcriber running at {url}  (close this window to stop it)")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
