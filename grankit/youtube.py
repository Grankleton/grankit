"""YouTube live replays as stream sources: live chat replay (via yt-dlp) as the audience signal.

YouTube has no public "viewer clips" list like Twitch, so chat spikes do the picking, and the
streamer's own reaction (loudness, speech) is checked afterwards in stream.py.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

from . import jobs

_YT = re.compile(r"(?:https?://)?(?:www\.|m\.)?(?:youtube\.com|youtu\.be)/", re.I)


class YouTubeError(RuntimeError):
    pass


def is_youtube(url):
    return bool(url and _YT.match(url.strip()))


def is_channel(url):
    return bool(re.search(r"youtube\.com/(@[\w.\-]+|channel/[\w\-]+|c/[\w\-]+)(/(streams|live|videos))?/?$",
                          url.strip(), re.I))


def _ydl(opts=None):
    import yt_dlp
    return yt_dlp.YoutubeDL({"quiet": True, "noprogress": True, "no_warnings": True, **(opts or {})})


def latest_stream(channel_url):
    """The newest finished live stream on a channel page (e.g. youtube.com/@name)."""
    base = re.sub(r"/(streams|live|videos)/?$", "", channel_url.strip().rstrip("/"))
    with _ydl({"extract_flat": True, "playlistend": 10}) as y:
        i = y.extract_info(base + "/streams", download=False)
    for e in i.get("entries") or []:
        if e.get("id") and e.get("live_status") not in ("is_live", "is_upcoming") and e.get("duration"):
            return f"https://www.youtube.com/watch?v={e['id']}"
    raise YouTubeError("Couldn't find a finished live stream on that channel's Live tab.")


def video(url):
    with _ydl({"noplaylist": True}) as y:
        i = y.extract_info(url, download=False)
    if not (i.get("subtitles") or {}).get("live_chat"):
        raise YouTubeError("This YouTube video has no live chat replay (it may not have been a live stream, "
                           "or chat was turned off). Upload its chat file instead.")
    return {"id": i["id"], "title": i.get("title") or url, "duration": float(i.get("duration") or 0),
            "user_login": i.get("channel") or i.get("uploader") or "", "user_name": i.get("channel") or "",
            "url": f"https://www.youtube.com/watch?v={i['id']}", "created_at": None, "platform": "youtube"}


def link_at(video_id, t):
    return f"https://www.youtube.com/watch?v={video_id}&t={int(max(0, t))}s"


def download_chat(vid, dest, log=None):
    """Live chat replay -> yt-dlp's live_chat JSON-lines file at dest (cached). Cancellable."""
    dest = Path(dest)
    if dest.exists() and dest.stat().st_size > 0:
        if log:
            log("Using previously downloaded chat replay")
        return dest
    stem = dest.with_name(dest.name.replace(".live_chat.json", "") + ".part")
    for f in dest.parent.glob(stem.name + "*"):
        f.unlink(missing_ok=True)
    if log:
        hrs = vid["duration"] / 3600
        log(f"Downloading the YouTube chat replay (about {max(1, round(hrs * 3))} min for a {hrs:.1f} h stream; "
            "it's saved for next time)")
    cmd = [sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "--skip-download", "--write-subs",
           "--sub-langs", "live_chat", "-o", str(stem), vid["url"]]
    p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         text=True, errors="replace")
    while True:
        try:
            _, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if jobs.cancel_requested():
                p.kill()
                p.communicate()
                for f in dest.parent.glob(stem.name + "*"):
                    f.unlink(missing_ok=True)
                raise jobs.Cancelled() from None
    out = Path(str(stem) + ".live_chat.json")
    if p.returncode != 0 or not out.exists():
        for f in dest.parent.glob(stem.name + "*"):
            f.unlink(missing_ok=True)
        raise YouTubeError(f"Couldn't get the YouTube chat: {(err or '').strip()[-400:]}")
    out.replace(dest)
    return dest


def _runs_text(runs):
    parts = []
    for r in runs or []:
        if "text" in r:
            parts.append(r["text"])
        elif "emoji" in r:
            e = r["emoji"]
            eid = e.get("emojiId") or ""
            if not e.get("isCustomEmoji") and len(eid) <= 8:
                parts.append(eid)  # a normal emoji: keep the character itself
            else:  # channel emote like :speedLaugh: -> its name
                sc = (e.get("shortcuts") or [""])[0]
                parts.append(" " + sc.strip(":") + " ")
    return "".join(parts)


def is_chat_file(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return '"replayChatItemAction"' in f.readline()
    except OSError:
        return False


def load_chat(path):
    """[(seconds, text)] from a yt-dlp live_chat file (one JSON object per line)."""
    msgs = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)["replayChatItemAction"]
            except (ValueError, KeyError, TypeError):
                continue
            t = int(d.get("videoOffsetTimeMsec") or 0) / 1000
            for a in d.get("actions") or []:
                item = (a.get("addChatItemAction") or {}).get("item") or {}
                r = item.get("liveChatTextMessageRenderer") or item.get("liveChatPaidMessageRenderer")
                if r:
                    msgs.append((t, _runs_text((r.get("message") or {}).get("runs"))))
    if not msgs:
        raise YouTubeError("That YouTube chat file has no messages.")
    msgs.sort(key=lambda m: m[0])
    return msgs
