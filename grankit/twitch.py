"""Twitch sources for stream moments.

- Replays (VODs) and viewer clips come from the official Twitch API (Helix), using your own
  developer app's Client ID and secret from .env. Nothing here uses anyone else's credentials.
- Chat replay comes from TwitchDownloaderCLI if you installed it, or from a chat file you export
  yourself (TwitchDownloader JSON, or a text log with [h:mm:ss] timestamps).
- Video and audio sections are downloaded with yt-dlp, only around the moments that get cut.
"""
import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, jobs

HELIX = "https://api.twitch.tv/helix"
_token = {"value": "", "expires": 0.0}


class TwitchError(RuntimeError):
    pass


def has_api():
    return bool(config.TWITCH_CLIENT_ID and config.TWITCH_CLIENT_SECRET)


def chat_cli():
    """Path of TwitchDownloaderCLI, or None if it isn't installed."""
    name = config.TWITCHDOWNLOADER_CLI
    if not name:
        return None
    if Path(name).is_file():
        return str(Path(name))
    return shutil.which(name)


# --------------------------------------------------------------------------- sources

def parse_source(text):
    """('vod', '123456') for a replay link or id, ('channel', 'name') for a channel, else None."""
    text = (text or "").strip()
    if re.fullmatch(r"v?\d{6,}", text):
        return "vod", text.lstrip("v")
    m = re.search(r"twitch\.tv/(?:videos/|[A-Za-z0-9_]+/v(?:ideo)?/)(\d+)", text)
    if m:
        return "vod", m.group(1)
    m = re.search(r"twitch\.tv/([A-Za-z0-9_]{3,25})/?(?:[?#].*)?$", text)
    if m and m.group(1).lower() not in ("videos", "directory", "settings", "search"):
        return "channel", m.group(1).lower()
    if re.fullmatch(r"@?[A-Za-z0-9_]{3,25}", text) and not text.lower().startswith("http"):
        return "channel", text.lstrip("@").lower()
    return None


def vod_url(vod_id):
    return f"https://www.twitch.tv/videos/{vod_id}"


# --------------------------------------------------------------------------- Helix (official API)

def _app_token(refresh=False):
    if not has_api():
        raise TwitchError("TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET are not set in .env.")
    if _token["value"] and not refresh and time.time() < _token["expires"] - 60:
        return _token["value"]
    body = urllib.parse.urlencode({"client_id": config.TWITCH_CLIENT_ID,
                                   "client_secret": config.TWITCH_CLIENT_SECRET,
                                   "grant_type": "client_credentials"}).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request("https://id.twitch.tv/oauth2/token", data=body),
                                    timeout=20) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise TwitchError(f"Twitch rejected the Client ID/secret in .env ({e.code}). "
                          "Check them at dev.twitch.tv/console.") from e
    _token.update(value=data["access_token"], expires=time.time() + float(data.get("expires_in", 3600)))
    return _token["value"]


def _get(path, params, _retry=True):
    url = f"{HELIX}/{path}?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={"Client-Id": config.TWITCH_CLIENT_ID,
                                               "Authorization": f"Bearer {_app_token()}"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        if e.code == 401 and _retry:
            _app_token(refresh=True)
            return _get(path, params, _retry=False)
        raise TwitchError(f"Twitch API error {e.code} on {path}: {e.read()[:300]!r}") from e


def parse_duration(text):
    """Helix durations look like '3h2m10s'."""
    total = 0
    for n, unit in re.findall(r"(\d+)([hms])", text or ""):
        total += int(n) * {"h": 3600, "m": 60, "s": 1}[unit]
    return float(total)


def _video_dict(v):
    return {"id": v["id"], "title": v.get("title") or f"Twitch replay {v['id']}",
            "user_id": v.get("user_id"), "user_login": v.get("user_login") or "",
            "user_name": v.get("user_name") or "", "created_at": v.get("created_at"),
            "duration": parse_duration(v.get("duration")), "url": v.get("url") or vod_url(v["id"])}


def latest_vod(login):
    users = _get("users", {"login": login}).get("data") or []
    if not users:
        raise TwitchError(f"No Twitch channel called '{login}'.")
    vids = _get("videos", {"user_id": users[0]["id"], "type": "archive", "first": 1}).get("data") or []
    if not vids:
        raise TwitchError(f"{users[0]['display_name']} has no saved replays (they may have turned them off, "
                          "or the replays expired).")
    return _video_dict(vids[0])


def video(vod_id):
    vids = _get("videos", {"id": vod_id}).get("data") or []
    if not vids:
        raise TwitchError(f"Twitch replay {vod_id} not found (it may have expired or been deleted).")
    return _video_dict(vids[0])


def top_clips(vid, limit=100, log=None):
    """Viewer clips made from this replay, most viewed first: [{vod_offset, duration, views, title, url}]."""
    start = datetime.fromisoformat(vid["created_at"].replace("Z", "+00:00"))
    end = start + timedelta(seconds=vid["duration"]) + timedelta(days=2)  # clips can be made after the stream
    params = {"broadcaster_id": vid["user_id"], "first": 100,
              "started_at": start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "ended_at": end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    out, seen_pages = [], 0
    while seen_pages < 5 and len(out) < limit:
        page = _get("clips", params)
        for c in page.get("data") or []:
            if c.get("video_id") == vid["id"] and c.get("vod_offset") is not None:
                out.append({"vod_offset": float(c["vod_offset"]), "duration": float(c.get("duration") or 30),
                            "views": int(c.get("view_count") or 0), "title": c.get("title") or "",
                            "url": c.get("url") or ""})
        cursor = (page.get("pagination") or {}).get("cursor")
        if not cursor:
            break
        params["after"] = cursor
        seen_pages += 1
    out.sort(key=lambda c: -c["views"])
    if log:
        log(f"Viewer clips from this replay: {len(out)}")
    return out[:limit]


# --------------------------------------------------------------------------- chat replay

def download_chat(vod_id, dest, log=None):
    """Chat replay via TwitchDownloaderCLI -> TwitchDownloader JSON at dest (cached)."""
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 0:
        if log:
            log("Using previously downloaded chat replay")
        return dest
    cli = chat_cli()
    if not cli:
        raise TwitchError("TwitchDownloaderCLI is not installed.")
    tmp = dest.with_name(dest.stem + ".part.json")
    tmp.unlink(missing_ok=True)
    if log:
        log("Downloading the chat replay with TwitchDownloaderCLI (a long stream can take a few minutes)")
    why = ""
    for attempt in (1, 2):
        if attempt == 2:
            if log:
                log(f"Chat download failed ({why or 'no reason given'}), trying once more")
        tmp.unlink(missing_ok=True)
        p = subprocess.Popen([cli, "chatdownload", "--id", str(vod_id), "-o", str(tmp)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             text=True, errors="replace")
        while True:
            try:
                out, _ = p.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if jobs.cancel_requested():
                    p.kill()
                    p.communicate()
                    tmp.unlink(missing_ok=True)
                    raise jobs.Cancelled() from None
        if p.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
            break
        # TwitchDownloaderCLI prints errors on stdout between [STATUS] progress updates
        lines = [l.strip() for l in (out or "").replace("[STATUS]", "\n[STATUS]").splitlines()]
        lines = [l for l in lines if l and not l.startswith("[STATUS]") and "Copyright" not in l]
        why = " ".join(lines)[-400:] or f"exit code {p.returncode}"
    else:
        tmp.unlink(missing_ok=True)
        raise TwitchError(f"TwitchDownloaderCLI couldn't get the chat: {why}")
    tmp.replace(dest)
    return dest


def load_chat(path):
    """[(seconds, message text)] from a TwitchDownloader JSON file or a text log with [h:mm:ss] times."""
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    msgs = []
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("comments"), list):
        for c in data["comments"]:
            t = c.get("content_offset_seconds")
            body = (c.get("message") or {}).get("body") or ""
            if t is not None:
                msgs.append((float(t), body))
    elif isinstance(data, list):  # a plain list of {time/offset, message/text}
        for c in data:
            if isinstance(c, dict):
                t = c.get("content_offset_seconds", c.get("time_in_seconds", c.get("offset")))
                body = c.get("message") if isinstance(c.get("message"), str) else c.get("text", "")
                if t is not None:
                    msgs.append((float(t), body or ""))
    else:
        for line in raw.splitlines():
            m = re.match(r"\s*\[?(\d+:)?(\d{1,2}):(\d{2})(?:\.\d+)?\]?\s*(?:[^:\s]{1,40}:\s*)?(.*)", line)
            if m:
                h = int(m.group(1)[:-1]) if m.group(1) else 0
                msgs.append((h * 3600 + int(m.group(2)) * 60 + int(m.group(3)), m.group(4)))
    if not msgs:
        raise TwitchError("That chat file has no timestamped messages. Export it from TwitchDownloader as JSON, "
                          "or as text with [h:mm:ss] times.")
    msgs.sort(key=lambda m: m[0])
    return msgs


# --------------------------------------------------------------------------- partial downloads (yt-dlp)

def info(url):
    import yt_dlp
    with yt_dlp.YoutubeDL({"quiet": True, "noprogress": True, "noplaylist": True}) as ydl:
        i = ydl.extract_info(url, download=False)
    return {"title": i.get("title") or url, "duration": float(i.get("duration") or 0),
            "channel": i.get("uploader_id") or i.get("uploader") or ""}


_streams = {}  # (url, audio_only) -> (time, [(media url, headers)])


def _source_streams(url, audio_only):
    """Direct media URLs for a replay (looked up with yt-dlp, reused for 30 minutes)."""
    key = (url, audio_only)
    hit = _streams.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    import yt_dlp
    fmt = "ba/worst" if audio_only else "bv*[height<=1080]+ba/b[height<=1080]/best"
    with yt_dlp.YoutubeDL({"quiet": True, "noprogress": True, "noplaylist": True, "format": fmt}) as ydl:
        i = ydl.extract_info(url, download=False)
    found = [(f["url"], f.get("http_headers") or i.get("http_headers") or {})
             for f in (i.get("requested_formats") or [i]) if f.get("url")]
    if not found:
        raise TwitchError("Couldn't find a downloadable stream for this replay.")
    _streams[key] = (time.time(), found)
    return found


def download_section(url, start, end, dest_stem, audio_only, job):
    """Download only [start, end] seconds of a replay, cut exactly. Returns the file (cached by name).

    FFmpeg runs through media.run, so deleting the project stops it, and a stalled download
    times out instead of blocking the queue.
    """
    from .media import ffmpeg
    dest = Path(dest_stem).with_suffix(".m4a" if audio_only else ".mp4")
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    job.check()
    start = max(0.0, start)
    args = []
    streams = _source_streams(url, audio_only)
    for media_url, headers in streams:
        hdr = "".join(f"{k}: {v}\r\n" for k, v in headers.items())
        args += ["-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-rw_timeout", "30000000"]
        if hdr:
            args += ["-headers", hdr]
        args += ["-i", media_url]
    tmp = dest.with_name(dest.stem + ".part" + dest.suffix)
    if audio_only:
        args += ["-map", "0:a:0", "-vn", "-c:a", "aac", "-b:a", "128k", tmp]
    else:
        audio = "1:a:0" if len(streams) > 1 else "0:a:0?"
        args += ["-map", "0:v:0", "-map", audio, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                 "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", tmp]
    try:
        ffmpeg(args, timeout=600)
    except Exception:
        tmp.unlink(missing_ok=True)
        _streams.pop((url, audio_only), None)  # the media URL may have expired: look it up again next time
        raise
    tmp.replace(dest)
    return dest
