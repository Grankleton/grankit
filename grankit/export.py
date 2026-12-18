"""Pack GrankIT into one zip to share: the app itself, and optionally your finished projects and music.

Never included: .env (your API keys), the Python virtual environment, downloaded source videos,
work files and the Whisper model (these are re-created on the other computer when needed).
"""
import json
import re
import time
import zipfile
from pathlib import Path

from . import config, jobs

APP_FILES = ["README.md", "requirements.txt", "run.sh", "run.bat", ".env.example"]
STORED = {".mp4", ".jpg", ".png", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".webm", ".mov"}


def _add(z, path, arcname):
    z.write(path, arcname, compress_type=zipfile.ZIP_STORED if path.suffix.lower() in STORED else zipfile.ZIP_DEFLATED)


def build(include_projects=True, include_music=False, include_backgrounds=False):
    root = config.ROOT
    out_dir = config.DATA_DIR / "exports"
    out_dir.mkdir(exist_ok=True)
    for old in out_dir.glob("*.zip"):  # keep only the newest export on disk
        old.unlink(missing_ok=True)
    out = out_dir / f"GrankIT-{time.strftime('%Y-%m-%d')}.zip"
    top = "GrankIT"
    with zipfile.ZipFile(out, "w") as z:
        for name in APP_FILES:
            if (root / name).exists():
                z.write(root / name, f"{top}/{name}")
        for f in sorted((root / "grankit").rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc":
                z.write(f, f"{top}/{f.relative_to(root).as_posix()}")
        if include_projects:
            done = [j for j in (jobs.get(x["id"]) for x in jobs.all_jobs()) if j and j["status"] == "done"]
            for j in done:
                j["params"].pop("upload_path", None)  # points at a file on this computer only
                folder = config.OUTPUTS_DIR / j["id"]
                if folder.is_dir():
                    for f in sorted(folder.iterdir()):
                        if f.is_file() and not f.name.endswith((".recipe.json", ".npy", ".edit.mp4")):
                            _add(z, f, f"{top}/data/outputs/{j['id']}/{f.name}")
            z.writestr(f"{top}/data/jobs.json", json.dumps(done, indent=1))
        if include_music:
            for f in sorted(config.MUSIC_DIR.glob("*")):
                if f.is_file():
                    _add(z, f, f"{top}/data/music/{f.name}")
        if include_backgrounds:
            for f in sorted(config.BACKGROUNDS_DIR.glob("*")):
                if f.is_file():
                    _add(z, f, f"{top}/data/backgrounds/{f.name}")
    return out


def sizes():
    def total(paths):
        return sum(p.stat().st_size for p in paths if p.is_file())
    done_ids = {j["id"] for j in jobs.all_jobs() if j["status"] == "done"}
    projects = [f for d in config.OUTPUTS_DIR.iterdir() if d.name in done_ids for f in d.iterdir()] \
        if config.OUTPUTS_DIR.exists() else []
    return {"projects": total(projects), "projects_count": len(done_ids),
            "music": total(config.MUSIC_DIR.glob("*")), "backgrounds": total(config.BACKGROUNDS_DIR.glob("*"))}


def approved():
    """Zip of every approved clip plus a captions.txt with each title, caption and hashtags."""
    items = []
    for j in jobs.all_jobs():
        for i, o in enumerate(j["outputs"]):
            if o.get("review") == "approved":
                f = config.OUTPUTS_DIR / j["id"] / Path(o["file"].split("?")[0]).name
                if f.exists():
                    items.append((j, i, o, f))
    if not items:
        return None
    out_dir = config.DATA_DIR / "exports"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"GrankIT-approved-{time.strftime('%Y-%m-%d')}.zip"
    lines = []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as z:  # mp4s are already compressed
        for n, (j, i, o, f) in enumerate(items, 1):
            name = f"{n:02d}_{re.sub(r'[^A-Za-z0-9]+', '_', o['title'])[:40].strip('_') or 'clip'}.mp4"
            z.write(f, name)
            lines.append(f"{name}\n  {o['title']}\n  {o.get('description', '')} {' '.join(o.get('hashtags') or [])}"
                         + (f"\n  Source: {o['source_link']}" if o.get("source_link") else "") + "\n")
        z.writestr("captions.txt", "\n".join(lines))
    return path
