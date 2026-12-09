"""GrankIT web server. Run with:  python -m grankit"""
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import captions, clipper, config, effects, export, generator, jobs, music
from .media import parse_ts

app = FastAPI(title="GrankIT")
jobs.load()
STATIC = Path(__file__).parent / "static"
app.mount("/files", StaticFiles(directory=config.OUTPUTS_DIR), name="files")

# Names this server answers to. Anything else is refused, which stops "DNS rebinding" (a web page
# pointing its own domain at 127.0.0.1 to read your projects). When HOST is 0.0.0.0 you chose to
# open GrankIT to your network, so any host name is accepted.
_LOCAL_HOSTS = {f"{h}:{config.PORT}" for h in ("127.0.0.1", "localhost", "[::1]", config.HOST)}


@app.middleware("http")
async def only_this_page(request: Request, call_next):
    """Only GrankIT's own page may use the API: other websites open in your browser could otherwise
    send forms to http://127.0.0.1:8000 and start downloads or spend your Claude credit."""
    host = request.headers.get("host", "").lower()
    if config.HOST not in ("0.0.0.0", "::") and host not in _LOCAL_HOSTS:
        return PlainTextResponse("Forbidden host", status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        # browsers always send Origin with a POST/DELETE; scripts like curl send none and are allowed
        origin = request.headers.get("origin")
        if origin is not None and origin.lower() not in (f"http://{host}", f"https://{host}"):
            return PlainTextResponse("Forbidden: request from another website", status_code=403)
    return await call_next(request)


def _check_time(value, label):
    try:
        t = parse_ts(value)
    except ValueError:
        raise HTTPException(400, f"{label}: '{value}' is not a time. Use e.g. 1:20 or 1:02:03.") from None
    if t is not None and t < 0:
        raise HTTPException(400, f"{label} can't be negative.")
    return t


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/options")
def options():
    try:
        import cairosvg  # noqa: F401
        has_cairo = True
    except Exception:
        has_cairo = False
    return {
        "claude_key": bool(config.ANTHROPIC_API_KEY), "model": config.CLAUDE_MODEL,
        "pexels_key": bool(config.PEXELS_API_KEY), "svg_renderer": has_cairo,
        "whisper_model": config.WHISPER_MODEL, "ffmpeg": bool(shutil.which("ffmpeg")),
        "aspects": list(config.ASPECTS), "styles": generator.STYLES, "voices": generator.VOICES,
        "caption_styles": {k: v["label"] for k, v in captions.PRESETS.items()},
        "effects": {k: v["label"] for k, v in effects.LEVELS.items()},
        "backgrounds": [b.name for b in clipper.background_videos()],
        "backgrounds_dir": str(config.BACKGROUNDS_DIR),
        "music": [t.name for t in music.tracks()], "music_dir": str(config.MUSIC_DIR),
        "ending_emojis": effects.ENDING_EMOJIS,
    }


@app.post("/api/clip")
async def create_clip_job(
    url: str = Form(""), file: UploadFile | None = File(None),
    num_clips: int = Form(5), min_len: float = Form(20), max_len: float = Form(60),
    aspect: str = Form("9:16"), reframe: str = Form("auto"), caption_style: str = Form("bold_yellow"),
    caption_pos: str = Form("lower"), topic: str = Form(""), language: str = Form(""),
    range_start: str = Form(""), range_end: str = Form(""), manual_ranges: str = Form(""),
    picker: str = Form("ai"), effects_level: str = Form("off"), layout: str = Form("full"),
    jumpcuts: str = Form(""), music_choice: str = Form("none"), music_volume: int = Form(60),
    ending_emoji: str = Form("auto"),
):
    params = dict(url=url.strip(), num_clips=max(1, min(20, num_clips)), min_len=min_len,
                  max_len=max(max_len, min_len + 5), aspect=aspect if aspect in config.ASPECTS else "9:16",
                  reframe=reframe, caption_style=caption_style, caption_pos=caption_pos, topic=topic.strip(),
                  language=language.strip(), range_start=range_start, range_end=range_end,
                  manual_ranges=manual_ranges.strip(), picker="free" if picker == "free" else "ai",
                  effects=effects_level if effects_level in effects.LEVELS else "off",
                  layout="split" if layout == "split" else "full", jumpcuts=jumpcuts in ("1", "on", "true"),
                  music=music_choice, music_volume=max(0, min(100, music_volume)),
                  ending_emoji=ending_emoji if ending_emoji in effects.ENDING_EMOJIS else "auto")
    if file is not None and file.filename:
        dest = config.SOURCES_DIR / f"up_{uuid.uuid4().hex[:8]}{Path(file.filename).suffix or '.mp4'}"
        with open(dest, "wb") as f:
            shutil.copyfileobj(file.file, f, length=4 * 1024 * 1024)
        params.update(upload_path=str(dest), upload_name=file.filename, url="")
    elif not params["url"]:
        raise HTTPException(400, "Paste a YouTube/video link or upload a file.")
    try:
        clipper.parse_manual_ranges(params["manual_ranges"])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    rs, re_ = _check_time(range_start, "Search from"), _check_time(range_end, "Search to")
    if rs is not None and re_ is not None and re_ <= rs:
        raise HTTPException(400, "The search window's end must be after its start.")
    if not config.ANTHROPIC_API_KEY:
        params["picker"] = "free"  # no key: pick clips on this computer instead of failing
    return jobs.submit("clip", params, clipper.run)


class GenerateReq(BaseModel):
    prompt: str
    style: str = "cinematic"
    style_extra: str = ""
    visual_mode: str = "illustrated"  # illustrated | stock | text
    duration: int = 30
    aspect: str = "9:16"
    voice: str = "en-US-AndrewMultilingualNeural"
    caption_style: str = "bold_yellow"
    caption_pos: str = "lower"
    effects: str = "off"  # off | edit | hype
    music: str = "none"   # none | random | a file name in data/music
    music_volume: int = 60
    ending_emoji: str = "auto"
    script_source: str = "ai"  # ai (Claude writes it) | own (the prompt is your finished script)


@app.post("/api/generate")
def create_generate_job(req: GenerateReq):
    if not req.prompt.strip():
        raise HTTPException(400, "Write your script." if req.script_source == "own" else "Describe your video idea.")
    if req.script_source != "own" and not config.ANTHROPIC_API_KEY:
        raise HTTPException(400, "No Anthropic API key, so Claude can't write the script. "
                                 "Switch to Free mode and write the script yourself.")
    if req.visual_mode == "stock" and not config.PEXELS_API_KEY:
        raise HTTPException(400, "Stock footage needs a free PEXELS_API_KEY in .env (pexels.com/api).")
    p = req.model_dump()
    p["duration"] = max(10, min(180, p["duration"]))
    if p["aspect"] not in config.ASPECTS:
        p["aspect"] = "9:16"
    return jobs.submit("generate", p, generator.run)


@app.post("/api/music")
async def upload_music(file: UploadFile = File(...)):
    name = music.safe_name(file.filename or "track.mp3")
    if not name.lower().endswith(music.EXTS):
        raise HTTPException(400, "Upload an audio file: " + ", ".join(music.EXTS))
    dest = config.MUSIC_DIR / name
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f, length=4 * 1024 * 1024)
    return {"ok": True, "name": name, "music": [t.name for t in music.tracks()]}


@app.delete("/api/music/{name}")
def delete_music(name: str):
    track = next((t for t in music.tracks() if t.name == name), None)
    if not track:
        raise HTTPException(404, "Not found")
    track.unlink()
    return {"ok": True, "music": [t.name for t in music.tracks()]}


@app.get("/api/export/info")
def export_info():
    return export.sizes()


@app.get("/api/export")
def export_zip(projects: int = 1, music_files: int = 0, backgrounds: int = 0):
    """Zip of the app (never .env / API keys), optionally with finished projects, music and backgrounds."""
    path = export.build(bool(projects), bool(music_files), bool(backgrounds))
    return FileResponse(path, media_type="application/zip", filename=path.name)


@app.get("/api/jobs")
def list_jobs():
    return jobs.all_jobs()


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    j = jobs.get(jid)
    if not j:
        raise HTTPException(404, "Not found")
    return j


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    """Deletes any project. A queued/running one is cancelled first and cleans up its files when it stops."""
    if not jobs.delete(jid):
        raise HTTPException(404, "Not found")
    return {"ok": True}
