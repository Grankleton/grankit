"""Your music library (data/music). Tracks are mixed under clips, ducked while people talk, and
started so the track's beat drop lands on the punchline ending."""
import json
import random
import re
import wave

from . import config
from .media import ffmpeg, probe

EXTS = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".opus", ".flac")


def tracks():
    return sorted((p for p in config.MUSIC_DIR.glob("*") if p.suffix.lower() in EXTS), key=lambda p: p.name.lower())


def safe_name(filename):
    stem = re.sub(r"[^A-Za-z0-9 ._()-]+", "", filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]).strip(" .")
    return stem or "track.mp3"


def choose(choice):
    """'none' | 'random' | a file name from tracks(). Returns a Path or None."""
    if not choice or choice == "none":
        return None
    lib = tracks()
    if not lib:
        return None
    if choice == "random":
        return random.choice(lib)
    return next((t for t in lib if t.name == choice), None)


def drop_time(path, log=None):
    """Seconds into the track where it gets much louder (the 'drop'). Cached next to the track."""
    cache = config.MUSIC_DIR / ".analysis" / (path.name + ".json")
    st = path.stat()
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            if data.get("size") == st.st_size:
                return data["drop"]
        except Exception:
            pass
    cache.parent.mkdir(exist_ok=True)
    wav = cache.with_suffix(".wav")
    drop = 0.0
    try:
        ffmpeg(["-i", path, "-t", "240", "-vn", "-ac", "1", "-ar", "2000", "-c:a", "pcm_s16le", wav], log)
        import numpy as np
        with wave.open(str(wav), "rb") as w:
            a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
            rate = w.getframerate()
        hop = rate // 2  # 0.5 s windows
        rms = np.array([np.sqrt(np.mean(a[i:i + hop] ** 2)) for i in range(0, len(a) - hop, hop)])
        if len(rms) > 20:
            win = 8  # compare the 4 s after each point with the 4 s before it
            best, best_i = 0.0, 0
            for i in range(win, int(len(rms) * 0.8) - win):
                jump = rms[i:i + win].mean() - rms[i - win:i].mean()
                if jump > best:
                    best, best_i = jump, i
            if best > 0.15 * (rms.mean() + 1e-6):
                drop = best_i * 0.5
    except Exception as e:  # noqa: BLE001
        if log:
            log(f"Couldn't analyse music ({e}); starting from the beginning")
    finally:
        wav.unlink(missing_ok=True)
    cache.write_text(json.dumps({"size": st.st_size, "drop": drop}))
    return drop


def prepare(choice, volume_pct, duration, ending_at=None, log=None):
    """-> {"path", "volume", "offset"} for effects.compose(), or None."""
    path = choose(choice)
    if choice not in (None, "", "none") and not path:
        if log:
            log("No music found in your library; continuing without music")
        return None
    if not path:
        return None
    drop = drop_time(path, log)
    length = probe(path)["duration"] or 0
    # line the drop up with the punchline ending if there is one, else let the drop hit ~1 s in
    target = ending_at if ending_at is not None else 1.0
    offset = max(0.0, drop - target)
    if length and offset > length - 2:
        offset = 0.0
    if log:
        log(f"Music: {path.name} (drop at {drop:.1f}s, starting at {offset:.1f}s, volume {volume_pct}%)")
    return {"path": path, "volume": max(0, min(100, volume_pct)) / 100 * 0.6, "offset": offset}
