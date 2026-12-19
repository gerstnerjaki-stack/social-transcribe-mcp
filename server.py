"""Social media transcription MCP server.

A self-hosted take on the Transcript Magic MCP server's tool set
(transcribe, transcribe_many, list_videos, get_job_status,
list_saved_transcripts, get_saved_transcript), built on yt-dlp and
faster-whisper. It adds get_frames (look at the video) and get_comments
(caption plus comments, the creator's own replies marked), and it can use
your own logged-in browser cookies for login-walled posts such as
Instagram reels.

Environment:
  TRANSCRIBE_HOME             where downloads and transcripts are kept (default ~/.transcribe-mcp)
  TRANSCRIBE_COOKIES          path to a Netscape cookies.txt
  TRANSCRIBE_COOKIES_BROWSER  browser to read cookies from, e.g. "opera" or
                              "opera:C:/Users/me/AppData/Roaming/Opera Software/Opera GX Stable"
  WHISPER_MODEL               faster-whisper model (default "small")
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sys
import subprocess
import threading
import time
import uuid
from pathlib import Path

import numpy as np
import yt_dlp
from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError as _SDKToolError

HOME = Path(os.environ.get("TRANSCRIBE_HOME", Path.home() / ".transcribe-mcp")).expanduser()
HOME.mkdir(parents=True, exist_ok=True)


def _ffmpeg() -> str:
    """ffmpeg from FFMPEG_BINARY, else the PATH, else imageio-ffmpeg's copy. The .exe always uses its bundled copy."""
    if p := os.environ.get("FFMPEG_BINARY"):
        return p
    if not getattr(sys, "frozen", False) and (p := shutil.which("ffmpeg")):
        return p
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"
SYNC_WAIT = 45  # seconds before a long job is handed back as a job_id, like Transcript Magic

mcp = MCPServer(
    name="social-transcribe",
    title="Social media transcription",
    version="1.0.0",
    instructions=(
        "Transcribe videos from Instagram, TikTok, YouTube, Facebook, X, LinkedIn, Rumble, Twitch, Kick "
        "and podcasts. Use transcribe for a link, get_frames to see what is on screen, get_comments for "
        "the caption and comments. Quote transcripts as given; never fill gaps with guesses."
    ),
)

# ---------------------------------------------------------------- helpers

class ToolError(_SDKToolError):
    def __init__(self, code: str, msg: str, retry: bool):
        self.code, self.msg, self.retry = code, msg, retry
        super().__init__(f"{msg} [code: {code} · retry: {'yes' if retry else 'no'}]")


def _ydl_opts(**extra) -> dict:
    o = {"quiet": True, "no_warnings": True, "noprogress": True, "ffmpeg_location": _ffmpeg()}
    if c := os.environ.get("TRANSCRIBE_COOKIES"):
        o["cookiefile"] = os.path.expanduser(c)
    if b := os.environ.get("TRANSCRIBE_COOKIES_BROWSER"):
        name, _, profile = b.partition(":")
        o["cookiesfrombrowser"] = (name, profile or None, None, None)
    o.update(extra)
    return o


def _classify(e: Exception) -> ToolError:
    m = str(e)
    if "403" in m:
        return ToolError("forbidden",
                         "Instagram refused the video file (403). Click Log in again in the app, then retry. "
                         "If it keeps happening, the post may be private or region-locked.", True)
    if "429" in m or "too many requests" in m.lower():
        return ToolError("rate_limited",
                         "The site is rate-limiting this computer. Wait a while, or add login cookies "
                         "(TRANSCRIBE_COOKIES / TRANSCRIBE_COOKIES_BROWSER).", True)
    if "login" in m.lower() or "rate-limit" in m.lower() or "cookies" in m.lower():
        return ToolError("login_required",
                         "The site wants a login for this post. Set TRANSCRIBE_COOKIES or "
                         "TRANSCRIBE_COOKIES_BROWSER, or try again later.", True)
    if "private" in m.lower() or "unavailable" in m.lower() or "removed" in m.lower():
        return ToolError("unavailable", "The video is private, removed or unavailable.", False)
    if "unsupported url" in m.lower():
        return ToolError("unsupported_url", "That link isn't a supported video.", False)
    return ToolError("download_failed", f"Couldn't fetch the video: {m.splitlines()[-1][:300]}", True)


_SITES = r"(?:www\.|m\.)?(?:instagram\.com|instagr\.am|tiktok\.com|vm\.tiktok\.com|youtube\.com|youtu\.be|facebook\.com|fb\.watch|x\.com|twitter\.com|linkedin\.com|rumble\.com|twitch\.tv|kick\.com)"


def _clean_url(text: str) -> str:
    """Accept a link, a link without https://, short or share links, or pasted share text."""
    text = text.strip()
    m = re.search(r"https?://\S+", text) or re.search(_SITES + r"/\S+", text)
    if not m:
        if Path(text).expanduser().exists():
            return str(Path(text).expanduser())
        raise ToolError("no_link", "No link found in the text you passed.", False)
    url = m.group(0).rstrip(").,]>\"'")
    if not url.startswith("http"):
        url = "https://" + url
    url = re.sub(r"^https?://(?:www\.)?instagr\.am/", "https://www.instagram.com/", url)
    if re.search(r"instagram\.com/share/", url):  # share links redirect to the real /reel/ link
        try:
            with yt_dlp.YoutubeDL(_ydl_opts()) as ydl:
                final = ydl.urlopen(url).url
            if re.search(r"instagram\.com/(?:reel|reels|p|tv)/[\w-]+", final):
                url = final
        except Exception:
            pass
    if "instagram.com" in url or "tiktok.com" in url:
        url = url.split("?")[0]
    return url


def _dir_for(vid: str) -> Path:
    d = HOME / re.sub(r"[^A-Za-z0-9_.-]", "_", vid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def _index() -> list[dict]:
    out = []
    for f in HOME.glob("*/record.json"):
        try:
            out.append(json.loads(f.read_text()))
        except Exception:
            pass
    return sorted(out, key=lambda r: r.get("saved_at", 0), reverse=True)


def _find(id_or_url: str) -> dict | None:
    key = id_or_url.strip()
    for r in _index():
        if key in (r["id"], r.get("url"), r.get("webpage_url")) or (key.startswith("http") and r["id"] in key):
            return r
    return None


_model = None
_model_lock = threading.Lock()


def _whisper():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8")
    return _model


def _parse_vtt(text: str) -> list[dict]:
    segs, last = [], None
    for block in re.split(r"\n\s*\n", text):
        m = re.search(r"(\d+):(\d+):(\d+)[.,](\d+)\s*-->", block) or re.search(r"(\d+):(\d+)[.,](\d+)\s*-->", block)
        if not m:
            continue
        g = [int(x) for x in m.groups()]
        start = g[0] * 3600 + g[1] * 60 + g[2] + g[3] / 1000 if len(g) == 4 else g[0] * 60 + g[1] + g[2] / 1000
        lines = [re.sub(r"<[^>]+>", "", l).strip() for l in block.splitlines()[1:] if "-->" not in l]
        t = " ".join(l for l in lines if l)
        if t and t != last:  # auto-captions repeat rolling lines
            segs.append({"start": round(start, 1), "text": t})
            last = t
    return segs


def _captions(info: dict, ydl, language: str | None) -> tuple[list[dict], str] | None:
    for kind in ("subtitles", "automatic_captions"):
        subs = info.get(kind) or {}
        langs = [language] if language else []
        langs += [l for l in subs if l.startswith(info.get("language") or "en")] + list(subs)
        for lang in langs:
            for f in subs.get(lang) or []:
                if f.get("ext") == "vtt":
                    try:
                        vtt = ydl.urlopen(f["url"]).read().decode("utf-8", "replace")
                        segs = _parse_vtt(vtt)
                        if segs:
                            return segs, f"{'captions' if kind == 'subtitles' else 'auto-captions'} ({lang})"
                    except Exception:
                        pass
    return None


def _process(url: str, language: str | None, job: dict | None = None) -> dict:
    """Download, transcribe and pull frames for one link. Returns the saved record."""
    def step(s):
        if job is not None:
            job["progress"] = s

    if Path(url).exists():  # local file
        vid, info = Path(url).stem, {"title": Path(url).name, "extractor_key": "local"}
        d = _dir_for(vid)
        video = d / ("video" + Path(url).suffix)
        if not video.exists():
            shutil.copy(url, video)
    else:
        step("downloading")
        # Read the post and download the video in ONE session: Instagram's video links are signed for the
        # session that asked for them, and a second session can get "HTTP Error 403: Forbidden".
        info = caps = None
        last = None
        for attempt, fmt in enumerate(("b[ext=mp4]/bv*+ba/b", "bv*+ba/b")):
            opts = _ydl_opts(outtmpl=str(HOME / "%(extractor_key)s_%(id)s" / "video.%(ext)s"), format=fmt,
                             merge_output_format="mp4", noplaylist=True, playlist_items="1", retries=3,
                             fragment_retries=3)
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                    if info.get("_type") == "playlist" and info.get("entries"):
                        info = next(e for e in info["entries"] if e)
                    caps = _captions(info, ydl, language)
                break
            except Exception as e:
                last = e
                if "403" not in str(e) or attempt:
                    raise _classify(e) from e
                step("Instagram refused the video link; retrying with fresh links")
                time.sleep(3)
        vid = f"{info.get('extractor_key', 'video')}_{info['id']}"
        d = _dir_for(vid)
        video = next(d.glob("video.*"), None)
        if video is None:
            raise _classify(last or Exception("The video file wasn't saved."))
        info_small = {k: info.get(k) for k in ("title", "uploader", "uploader_id", "channel", "upload_date",
                                               "view_count", "like_count", "duration", "description",
                                               "webpage_url", "extractor_key", "language")}
        (d / "info.json").write_text(json.dumps(info_small, ensure_ascii=False, indent=1))

    segs, source = None, None
    if not Path(url).exists() and caps:
        segs, source = caps
    if segs is None:
        step("transcribing speech")
        raw = d / "audio.f32"
        subprocess.run([_ffmpeg(), "-loglevel", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000",
                        "-f", "f32le", str(raw)], check=True)
        audio = np.fromfile(raw, dtype=np.float32)
        raw.unlink(missing_ok=True)
        if audio.size == 0:
            segs, source = [], "no audio track"
        else:
            it, tinfo = _whisper().transcribe(audio, language=language, vad_filter=True)
            segs = [{"start": round(s.start, 1), "text": s.text.strip()} for s in it if s.text.strip()]
            source = f"speech-to-text (whisper, {tinfo.language})"

    step("extracting frames")
    fdir = d / "frames"
    if not any(fdir.glob("*.jpg")):
        fdir.mkdir(exist_ok=True)
        subprocess.run([_ffmpeg(), "-loglevel", "error", "-y", "-i", str(video), "-vf", "fps=1/2,scale=540:-2",
                        str(fdir / "f_%03d.jpg")], check=False)

    rec = {
        "id": vid, "url": url, "webpage_url": info.get("webpage_url") or url,
        "platform": info.get("extractor_key"), "title": info.get("title"),
        "creator": info.get("uploader") or info.get("channel"), "creator_id": info.get("uploader_id"),
        "date": info.get("upload_date"), "views": info.get("view_count"), "likes": info.get("like_count"),
        "duration": info.get("duration"), "caption": info.get("description"),
        "transcript_source": source, "segments": segs, "saved_at": time.time(),
    }
    (d / "record.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1))
    return rec


def _fmt_ts(s: float, srt: bool = False) -> str:
    h, m, sec = int(s // 3600), int(s % 3600 // 60), s % 60
    return f"{h:02d}:{m:02d}:{int(sec):02d},{int(sec % 1 * 1000):03d}" if srt else (
        f"{h}:{m:02d}:{int(sec):02d}" if h else f"{m}:{int(sec):02d}")


def _render(rec: dict, fmt: str, max_chars: int, offset: int) -> str:
    segs = rec["segments"]
    if fmt == "text":
        body = " ".join(s["text"] for s in segs)
    elif fmt == "srt":
        body = "\n".join(
            f"{i}\n{_fmt_ts(s['start'], True)} --> "
            f"{_fmt_ts(segs[i]['start'] if i < len(segs) else (rec.get('duration') or s['start'] + 3), True)}\n{s['text']}\n"
            for i, s in enumerate(segs, 1))
    else:
        body = "\n".join(f"[{_fmt_ts(s['start'])}] {s['text']}" for s in segs)
    if not segs:
        body = "(no speech found: the video may be music only; use get_frames to read on-screen text)"
    part = body[offset:offset + max_chars]
    head = [
        f"Title: {rec.get('title') or '-'}",
        f"Creator: {rec.get('creator') or '-'}" + (f" (@{rec['creator_id']})" if rec.get("creator_id") else ""),
        f"Platform: {rec.get('platform') or '-'} · Date: {rec.get('date') or '-'} · Views: {rec.get('views') if rec.get('views') is not None else '-'}"
        f" · Length: {rec.get('duration') or '-'} s",
        f"Link: {rec.get('webpage_url')}",
        f"Transcript from: {rec.get('transcript_source')} · id: {rec['id']}",
    ]
    tail = ""
    if offset + max_chars < len(body):
        tail = f"\n\n[part {offset // max_chars + 1}: {len(body) - offset - max_chars} more characters; call again with offset={offset + max_chars}]"
    return "\n".join(head) + "\n\n" + part + tail


JOBS: dict[str, dict] = {}


def _start_job(url: str, language: str | None) -> dict:
    job = {"id": uuid.uuid4().hex[:12], "url": url, "status": "running", "progress": "queued", "record": None, "error": None}
    JOBS[job["id"]] = job

    def run():
        try:
            job["record"] = _process(url, language, job)
            job["status"] = "done"
        except ToolError as e:
            job["status"], job["error"], job["exc"] = "failed", str(e), e
        except Exception as e:
            job["status"], job["error"] = "failed", str(e)
            job["exc"] = ToolError("failed", str(e)[:300], False)
    threading.Thread(target=run, daemon=True).start()
    return job

# ---------------------------------------------------------------- tools

@mcp.tool()
def transcribe(url: str, format: str = "timestamps", language: str | None = None,
               max_chars: int = 20000, offset: int = 0) -> str:
    """Transcript from a video link (Instagram, TikTok, YouTube, Facebook, X, LinkedIn, Rumble, Twitch, Kick,
    podcasts) or a local video file path. Share links and pasted share text work. The header has the title,
    creator, date and views. Uses the platform's own captions when there are any, otherwise speech-to-text.
    format: "timestamps" (default), "text" or "srt". language: optional code such as "en" or "de".
    Long transcripts come in parts (max_chars / offset). Videos that take longer than ~45 s return a job_id
    for get_job_status."""
    if format not in ("timestamps", "text", "srt"):
        raise ToolError("bad_format", 'format must be "timestamps", "text" or "srt".', False)
    url = _clean_url(url)
    if rec := _find(url):
        return _render(rec, format, max_chars, offset)
    job = _start_job(url, language)
    t0 = time.time()
    while job["status"] == "running" and time.time() - t0 < SYNC_WAIT:
        time.sleep(0.5)
    if job["status"] == "done":
        return _render(job["record"], format, max_chars, offset)
    if job["status"] == "failed":
        raise job["exc"]
    return f"Still working ({job['progress']}). job_id: {job['id']}. Call get_job_status with it in a minute."


@mcp.tool()
def transcribe_many(urls: list[str], format: str = "text", language: str | None = None) -> str:
    """Up to 10 links in one call, run in parallel. Each result has the same header as transcribe;
    unfinished ones give a job_id."""
    if len(urls) > 10:
        raise ToolError("too_many", "At most 10 links per call.", False)
    jobs, out = [], []
    for u in urls:
        try:
            u = _clean_url(u)
        except ToolError as e:
            out.append(f"### {u}\n{e}")
            continue
        rec = _find(u)
        jobs.append((u, None if rec else _start_job(u, language), rec))
    t0 = time.time()
    while any(j and j["status"] == "running" for _, j, _ in jobs) and time.time() - t0 < SYNC_WAIT:
        time.sleep(0.5)
    for u, j, rec in jobs:
        rec = rec or (j and j["record"])
        if rec:
            out.append(f"### {u}\n" + _render(rec, format, 20000, 0))
        elif j["status"] == "failed":
            out.append(f"### {u}\n{j['error']}")
        else:
            out.append(f"### {u}\nStill working ({j['progress']}). job_id: {j['id']}")
    return "\n\n".join(out)


@mcp.tool()
def get_job_status(job_id: str, format: str = "timestamps", max_chars: int = 20000, offset: int = 0) -> str:
    """The transcript of a long video once it's ready, or its progress."""
    job = JOBS.get(job_id)
    if not job:
        raise ToolError("unknown_job", "No job with that id (jobs are lost when the server restarts; "
                        "call transcribe again, finished ones are saved).", False)
    if job["status"] == "done":
        return _render(job["record"], format, max_chars, offset)
    if job["status"] == "failed":
        return f"Failed: {job['error']}"
    return f"Still working: {job['progress']}."


@mcp.tool()
def list_videos(url: str, limit: int = 10) -> str:
    """The newest videos of a YouTube channel, TikTok profile or Instagram profile, with dates, lengths and views."""
    url = _clean_url(url)
    try:
        with yt_dlp.YoutubeDL(_ydl_opts(extract_flat="in_playlist", playlistend=max(1, min(limit, 50)))) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise _classify(e) from e
    entries = [e for e in (info.get("entries") or []) if e][:limit]
    if not entries:
        return "No videos found on that page."
    rows = [f"{info.get('title') or info.get('uploader') or url}: {len(entries)} newest"]
    for e in entries:
        rows.append(" · ".join(str(x) for x in [
            e.get("title") or e.get("id"), e.get("upload_date") or e.get("timestamp") or "date ?",
            f"{e['duration']} s" if e.get("duration") else "length ?",
            f"{e['view_count']} views" if e.get("view_count") is not None else "views ?",
            e.get("url") or e.get("webpage_url")]))
    return "\n".join(rows)


@mcp.tool()
def list_saved_transcripts(query: str = "", platform: str = "", limit: int = 20) -> str:
    """Search saved transcripts by words, link or platform, with the text around each match."""
    q, out = query.lower().strip(), []
    for r in _index():
        if platform and platform.lower() not in (r.get("platform") or "").lower():
            continue
        text = " ".join(s["text"] for s in r["segments"])
        hay = " ".join(str(x) for x in (text, r.get("title"), r.get("caption"), r.get("url"), r.get("creator")))
        i = hay.lower().find(q) if q else 0
        if i < 0:
            continue
        snip = hay[max(0, i - 80): i + 120].replace("\n", " ") if q else text[:160]
        out.append(f"- {r['id']} · {r.get('creator') or '-'} · {r.get('platform')} · {r.get('webpage_url')}\n  …{snip}…")
        if len(out) >= limit:
            break
    return "\n".join(out) or "Nothing saved matches."


@mcp.tool()
def get_saved_transcript(id_or_url: str, format: str = "timestamps", max_chars: int = 20000, offset: int = 0) -> str:
    """One saved transcript in full, by id or link."""
    rec = _find(id_or_url)
    if not rec:
        raise ToolError("not_found", "Not saved yet: call transcribe first.", False)
    return _render(rec, format, max_chars, offset)


@mcp.tool()
def get_frames(id_or_url: str, count: int = 12) -> list:
    """Look at the video: up to `count` still frames spread across it (one every ~2 s taken), as images,
    for reading on-screen text, charts and captions. Transcribes the link first if needed."""
    rec = _find(id_or_url)
    if not rec:
        rec = _process(_clean_url(id_or_url), None)
    frames = sorted((HOME / rec["id"] / "frames").glob("*.jpg"))
    if not frames:
        raise ToolError("no_frames", "No frames could be taken from this video.", False)
    count = max(1, min(count, 30))
    pick = [frames[round(i * (len(frames) - 1) / max(1, count - 1))] for i in range(min(count, len(frames)))]
    out: list = [f"{len(pick)} of {len(frames)} frames (one every 2 s) from {rec['webpage_url']}"]
    for p in dict.fromkeys(pick):
        n = int(re.search(r"(\d+)", p.stem).group(1))
        out.append(f"t ≈ {_fmt_ts((n - 1) * 2)}")
        out.append(Image(path=p))
    return out


@mcp.tool()
def get_comments(url: str, max_comments: int = 200) -> str:
    """The post's caption and its comments, with replies by the creator marked [AUTHOR]. Comments may be
    incomplete without login cookies."""
    url = _clean_url(url)
    try:
        opts = _ydl_opts(getcomments=True, extractor_args={"youtube": {"max_comments": [str(max_comments)]}})
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:
        raise _classify(e) from e
    creator = {str(x).lower() for x in (info.get("uploader"), info.get("uploader_id"), info.get("channel")) if x}
    comments = (info.get("comments") or [])[:max_comments]
    lines = [f"Creator: {info.get('uploader')} (@{info.get('uploader_id')})",
             f"Caption: {info.get('description') or '-'}", f"Comments ({len(comments)}):"]
    for c in comments:
        is_author = c.get("author_is_uploader") or str(c.get("author", "")).lower() in creator
        reply = "   ↳ " if c.get("parent") not in (None, "root") else "- "
        lines.append(f"{reply}{'[AUTHOR] ' if is_author else ''}{c.get('author')}: {(c.get('text') or '').strip()}")
    if not comments:
        lines.append("(none returned: the post may have none, or the site hides them without a login)")
    return "\n".join(lines)

# ---------------------------------------------------------------- prompts (as in Transcript Magic)

def _prompt(kind: str, how: str):
    def f(url: str) -> str:
        return (f"Call transcribe on {url} (and get_frames if on-screen text matters), then write {how} "
                "using only what the video says. Don't add claims it doesn't make.")
    f.__name__ = kind
    mcp.prompt(name=kind, description=f"Turn a video into {how}.")(f)


for _k, _h in {
    "twitter_thread": "an X/Twitter thread", "linkedin_post": "a LinkedIn post", "blog_post": "a blog post",
    "reddit_post": "a Reddit post", "instagram_caption": "an Instagram caption",
    "youtube_description": "a YouTube description", "email_newsletter": "an email newsletter",
    "faq": "an FAQ", "strategy_notes": "trading-strategy notes: every rule tagged with where it was said "
    "(audio, on-screen, caption, comment) or UNKNOWN",
}.items():
    _prompt(_k, _h)


def main():
    import sys
    transport = sys.argv[1] if len(sys.argv) > 1 else "stdio"
    mcp.run(transport=transport)


if __name__ == "__main__":
    main()
