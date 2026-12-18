"""Edit a finished clip: change its ending word, effects, captions, title box or music and render it again.

Every clip saves a small "recipe" next to its video (clip_01.recipe.json): the source video, the cut, the
transcript and the settings it was made with. Editing changes the recipe and renders the clip again from the
same source, so nothing is downloaded or transcribed twice.
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config, jobs
from .media import probe, thumbnail

_pool = ThreadPoolExecutor(max_workers=1)  # edits run beside (not behind) long projects
_busy = set()
_busy_lock = threading.Lock()

EDITABLE = ("ending_emoji", "ending_text", "fx", "caption_style", "title", "music_choice", "music_volume")


def _recipe_path(jid, index):
    return config.OUTPUTS_DIR / jid / f"clip_{index + 1:02d}.recipe.json"


def save_recipe(jid, name, src, start, end, transcript, settings, used, streamer=None):
    """Called right after a clip is rendered. settings: the render_clip keyword arguments."""
    out_dir = config.OUTPUTS_DIR / jid
    ref_path = None
    if streamer is not None:
        import numpy as np
        ref_path = out_dir / "streamer_ref.npy"
        if not ref_path.exists():
            np.save(ref_path, np.asarray(streamer))
    segs = [s for s in (transcript or {}).get("segments", []) if s["end"] >= start - 1 and s["start"] <= end + 1]
    from .captions import bad_spans
    from .transcribe import words_between
    mute = bad_spans(words_between({"segments": segs}, start, end)) if segs else []
    recipe = dict(settings, src=str(src), start=start, end=end, transcript={"segments": segs}, mute=mute,
                  streamer_ref=str(ref_path) if ref_path else None, ending_text=None, used=used or {})
    (out_dir / f"{name}.recipe.json").write_text(json.dumps(recipe), encoding="utf-8")


def load(jid, index):
    p = _recipe_path(jid, index)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def caption_lines(recipe):
    """The clip's captions as editable lines, one per phrase."""
    from .captions import censor
    lines = []
    for s in recipe["transcript"]["segments"]:
        ws = [w["word"].strip() for w in censor(s["words"]) if recipe["start"] < w["end"] and w["start"] < recipe["end"]]
        if ws:
            lines.append(" ".join(ws))
    return lines


def _apply_lines(recipe, lines):
    """Put edited caption lines back on the phrases' timings (words spread evenly when the count changes)."""
    segs = recipe["transcript"]["segments"]
    shown = [s for s in segs if any(recipe["start"] < w["end"] and w["start"] < recipe["end"] for w in s["words"])]
    if len(lines) != len(shown):
        raise ValueError(f"Keep one line per phrase: the clip has {len(shown)} caption lines, you sent {len(lines)}.")
    for s, line in zip(shown, lines):
        inside = [w for w in s["words"] if recipe["start"] < w["end"] and w["start"] < recipe["end"]]
        new = line.split()
        from .captions import censor
        if [w["word"].strip() for w in censor(inside)] == new:
            continue
        keep = [w for w in s["words"] if w not in inside]
        a, b = inside[0]["start"], inside[-1]["end"]
        if len(new) == len(inside):
            fresh = [dict(w, word=t) for w, t in zip(inside, new)]
        else:
            step = (b - a) / max(1, len(new))
            fresh = [{"start": a + i * step, "end": a + (i + 1) * step, "word": t} for i, t in enumerate(new)]
        s["words"] = sorted(keep + fresh, key=lambda w: w["start"])
        s["text"] = " ".join(w["word"] for w in s["words"])


def editable(jid, index):
    r = load(jid, index)
    if not r:
        return None
    used = r.get("used") or {}
    return {
        "ending_emoji": r.get("ending_emoji", "word"),
        "ending_text": r["ending_text"] if r.get("ending_text") is not None else used.get("ending_word", ""),
        "fx": r.get("fx", "off"), "caption_style": r.get("caption_style", "edit_glow"),
        "title": r.get("title") or "", "music_choice": r.get("music_choice", "none"),
        "music_volume": int(r.get("music_volume", 60)), "captions": caption_lines(r),
        "irl": used.get("fx") == "irl", "source_ok": Path(r["src"]).exists(),
    }


def start_edit(jid, index, changes):
    """Validate the changes, save them to the recipe and re-render the clip in the background."""
    r = load(jid, index)
    if not r:
        raise LookupError("This clip was made before editing existed, so it can't be edited. Make it again.")
    if not Path(r["src"]).exists():
        raise LookupError("This clip's source video has been cleaned up, so it can't be re-rendered.")
    key = (jid, index)
    with _busy_lock:
        if key in _busy:
            raise RuntimeError("This clip is already re-rendering.")
        _busy.add(key)
    try:
        for k in EDITABLE:
            if k in changes:
                r[k] = changes[k]
        if "title" in changes:
            r["title"] = (changes["title"] or "").strip()[:140] or None
        if "ending_text" in changes:
            r["ending_text"] = re.sub(r"\s+", " ", changes["ending_text"] or "").strip()[:24]
        if "music_volume" in changes:
            r["music_volume"] = max(0, min(100, int(changes["music_volume"])))
        if "captions" in changes:
            _apply_lines(r, [ln for ln in changes["captions"] if ln.strip()] if changes["captions"] else [])
    except Exception:
        with _busy_lock:
            _busy.discard(key)
        raise
    jobs.set_output_fields(jid, index, editing="running", edit_error="")
    _pool.submit(_render, jid, index, r)


def _render(jid, index, r):
    from . import clipper

    class _Log:
        id = jid

        def log(self, m):
            pass

        def check(self):
            pass

        def stage(self, *a, **k):
            pass

    key = (jid, index)
    name = f"clip_{index + 1:02d}"
    out_dir = config.OUTPUTS_DIR / jid
    tmp = out_dir / f"{name}.edit.mp4"
    try:
        ref = None
        if r.get("streamer_ref") and Path(r["streamer_ref"]).exists():
            import numpy as np
            ref = np.load(r["streamer_ref"])
        report = {}
        dur = clipper.render_clip(
            r["src"], probe(r["src"]), r["start"], r["end"], str(tmp), r["transcript"], r["aspect"], r["mode"],
            r["caption_style"], r["caption_pos"], _Log(), fx=r["fx"], layout=r["layout"],
            jumpcuts=r.get("jumpcuts", False), music_choice=r["music_choice"], music_volume=int(r["music_volume"]),
            ending_emoji=r["ending_emoji"], streamer=ref, scene=r.get("scene"), title=r.get("title"),
            ending_text=r.get("ending_text"), report=report, mute=[tuple(m) for m in r.get("mute", [])])
        tmp.replace(out_dir / f"{name}.mp4")
        thumbnail(str(out_dir / f"{name}.mp4"), str(out_dir / f"{name}.jpg"), at=min(1.0, dur / 2))
        r["used"] = report
        _recipe_path(jid, index).write_text(json.dumps(r), encoding="utf-8")
        v = int(time.time())
        jobs.set_output_fields(jid, index, editing="", duration=round(dur, 1),
                               file=f"/files/{jid}/{name}.mp4?v={v}", thumb=f"/files/{jid}/{name}.jpg?v={v}")
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        jobs.set_output_fields(jid, index, editing="failed", edit_error=str(e)[:500])
    finally:
        with _busy_lock:
            _busy.discard(key)
