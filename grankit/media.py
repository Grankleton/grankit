"""Thin FFmpeg / ffprobe helpers."""
from pathlib import Path
import json
import shutil
import subprocess
import time

from . import jobs


class MediaError(RuntimeError):
    pass


def require_ffmpeg():
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise MediaError(f"{tool} not found on PATH. Install FFmpeg (see README).")


def run(cmd, log=None, timeout=None):
    if log:
        log("$ " + " ".join(str(c) for c in cmd)[:400])
    p = subprocess.Popen([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    started = time.time()
    while True:  # poll so a deleted job can kill its FFmpeg process instead of waiting for it
        try:
            out, err = p.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if jobs.cancel_requested():
                p.kill()
                p.communicate()
                raise jobs.Cancelled() from None
            if timeout and time.time() - started > timeout:
                p.kill()
                p.communicate()
                raise MediaError(f"{cmd[0]} took longer than {timeout // 60} minutes and was stopped "
                                 "(the download may have stalled).") from None
    if p.returncode != 0:
        raise MediaError(f"Command failed: {cmd[0]}\n{err[-2500:]}")
    return out


def ffmpeg(args, log=None, timeout=None):
    return run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], log, timeout)


def probe(path):
    out = run(["ffprobe", "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", path])
    info = json.loads(out)
    v = next((s for s in info["streams"] if s["codec_type"] == "video"), None)
    a = next((s for s in info["streams"] if s["codec_type"] == "audio"), None)
    dur = float(info["format"].get("duration") or 0)
    res = {"duration": dur, "has_audio": a is not None, "width": 0, "height": 0, "fps": 30.0}
    if v:
        res["width"], res["height"] = int(v["width"]), int(v["height"])
        rot = 0
        for sd in v.get("side_data_list", []) or []:
            if "rotation" in sd:
                rot = abs(int(sd["rotation"]))
        if rot in (90, 270):
            res["width"], res["height"] = res["height"], res["width"]
        try:
            n, d = v.get("avg_frame_rate", "30/1").split("/")
            res["fps"] = float(n) / float(d) if float(d) else 30.0
        except Exception:
            pass
    return res


def ass_path(path):
    """Escape a filesystem path for use inside the ffmpeg ass= filter (Windows-safe)."""
    p = str(path).replace("\\", "/")
    p = p.replace(":", "\\:").replace("'", "\\'")
    return p


FONTS_DIR = Path(__file__).resolve().parent / "fonts"


def ass_filter(path):
    """The ffmpeg ass= filter for a subtitle file, with GrankIT's bundled fonts (Anton) available."""
    return f"ass='{ass_path(path)}':fontsdir='{ass_path(FONTS_DIR)}'"


def thumbnail(video, out_jpg, at=0.5):
    ffmpeg(["-ss", f"{at:.2f}", "-i", video, "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "4", out_jpg])


def fmt_ts(sec):
    sec = max(0, float(sec))
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def parse_ts(text):
    """'1:02:03', '2:05', '125', '125.5' -> seconds."""
    text = str(text).strip()
    if not text:
        return None
    parts = [float(p) for p in text.split(":")]
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return sec
