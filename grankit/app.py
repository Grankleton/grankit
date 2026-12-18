"""GrankIT web server. Run with:  python -m grankit"""
import shutil
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import captions, clipper, config, effects, export, generator, jobs, music, reedit, stream, streamers, twitch, youtube

app = FastAPI(title="GrankIT")
jobs.load()
STATIC = Path(__file__).parent / "static"
app.mount("/files", StaticFiles(directory=config.OUTPUTS_DIR), name="files")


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
        "twitch_api": twitch.has_api(), "chat_cli": bool(twitch.chat_cli()),
    }


def _num(form, key, default, cast=float):
    try:
        return cast(form.get(key) or default)
    except (TypeError, ValueError):
        return default


def _clip_params(form):
    """Sanitised clip/stream settings from the clip form (also saved for automatic streamer checks)."""
    f = lambda k, d="": str(form.get(k) or d).strip()  # noqa: E731
    min_len = _num(form, "min_len", 20)
    effects_level, emoji = f("effects_level", "off"), f("ending_emoji", "word")
    return dict(
        url=f("url"), num_clips=max(1, min(20, _num(form, "num_clips", 5, int))), min_len=min_len,
        max_len=max(_num(form, "max_len", 60), min_len + 5),
        aspect=f("aspect") if f("aspect") in config.ASPECTS else "9:16",
        reframe=f("reframe", "auto"), caption_style=f("caption_style", "bold_yellow"),
        caption_pos=f("caption_pos", "lower"), topic=f("topic"), language=f("language"),
        range_start=f("range_start"), range_end=f("range_end"), manual_ranges=f("manual_ranges"),
        picker="ai" if f("picker") == "ai" and config.ANTHROPIC_API_KEY else "free",
        effects=effects_level if effects_level in effects.LEVELS else "off",
        layout=f("layout") if f("layout") in ("split", "facecam") else "full", jumpcuts=f("jumpcuts") in ("1", "on", "true"),
        title_box=f("title_box", "1") in ("1", "on", "true"),
        music=f("music_choice", "none"), music_volume=max(0, min(100, _num(form, "music_volume", 60, int))),
        ending_emoji=emoji if emoji in effects.ENDING_EMOJIS else "word",
        source_kind="stream" if f("source_kind") == "stream" else "video",
        lead=max(0.0, min(60.0, _num(form, "lead", 12))), tail=max(0.0, min(30.0, _num(form, "tail", 2.5))),
    )


def _save_upload(file, prefix, default_ext):
    dest = config.SOURCES_DIR / f"{prefix}_{uuid.uuid4().hex[:8]}{Path(file.filename).suffix or default_ext}"
    with open(dest, "wb") as out:
        shutil.copyfileobj(file.file, out, length=4 * 1024 * 1024)
    return dest


def _submit_clip(params):
    if params["source_kind"] == "stream":
        return jobs.submit("clip", params, stream.run)
    return jobs.submit("clip", params, clipper.run)


@app.post("/api/clip")
async def create_clip_job(request: Request):
    form = await request.form()
    params = _clip_params(form)
    file, chat = form.get("file"), form.get("chat_file")
    has_file = getattr(file, "filename", "")
    if params["source_kind"] == "stream":
        if not params["url"] and not has_file:
            raise HTTPException(400, "Paste a Twitch or YouTube replay link or channel, or upload the stream's video.")
        yt = youtube.is_youtube(params["url"])
        if params["url"] and not yt and not twitch.parse_source(params["url"]) and not getattr(chat, "filename", ""):
            raise HTTPException(400, "For a non-Twitch video, also upload its chat file so moments can be found.")
        if not params["url"] and not getattr(chat, "filename", ""):
            raise HTTPException(400, "For an uploaded stream video, also upload its chat file.")
        tw = twitch.parse_source(params["url"]) if params["url"] and not yt else None
        if tw and tw[0] == "channel" and not twitch.has_api():
            raise HTTPException(400, "A channel name needs TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET in .env "
                                     "(free at dev.twitch.tv). Or paste the replay's link instead.")
        if tw and not twitch.has_api() and not twitch.chat_cli() and not getattr(chat, "filename", ""):
            raise HTTPException(400, stream._no_signal({"id": tw[1]}))
    else:
        if not params["url"] and not has_file:
            raise HTTPException(400, "Paste a YouTube/video link or upload a file.")
        try:
            clipper.parse_manual_ranges(params["manual_ranges"])
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if has_file:
        dest = _save_upload(file, "up", ".mp4")
        params.update(upload_path=str(dest), upload_name=file.filename, url="")
    if params["source_kind"] == "stream" and getattr(chat, "filename", ""):
        params["chat_path"] = str(_save_upload(chat, "chat", ".json"))
    return _submit_clip(params)


# --------------------------------------------------------------------------- streamer list

@app.get("/api/streamers")
def get_streamers():
    d = streamers.load()
    return {"streamers": d["streamers"], "auto": d["auto"], "last_check": d["last_check"],
            "has_settings": bool(d["settings"])}


def _settings_from(form):
    settings = _clip_params(form)
    settings.update(source_kind="stream", url="")
    return settings


@app.post("/api/streamers")
async def save_streamers(request: Request):
    form = await request.form()
    d = streamers.update(streamers.parse_list(str(form.get("streamers") or "")),
                         str(form.get("auto_check") or "") in ("1", "on", "true"), _settings_from(form))
    return {"streamers": d["streamers"], "auto": d["auto"]}


@app.post("/api/streamers/check")
async def check_streamers(request: Request):
    form = await request.form()
    streamers.update(streamers.parse_list(str(form.get("streamers") or "")),
                     str(form.get("auto_check") or "") in ("1", "on", "true"), _settings_from(form))
    try:
        return {"report": streamers.check(_submit_clip)}
    except twitch.TwitchError as e:
        raise HTTPException(400, str(e)) from e


streamers.start_auto(_submit_clip)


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
    ending_emoji: str = "word"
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


class ReviewReq(BaseModel):
    state: str  # pending | approved | rejected


@app.post("/api/jobs/{jid}/outputs/{index}/review")
def review_clip(jid: str, index: int, req: ReviewReq):
    if req.state not in jobs.REVIEW_STATES:
        raise HTTPException(400, "state must be pending, approved or rejected")
    if not jobs.set_review(jid, index, req.state):
        raise HTTPException(404, "Not found")
    return {"ok": True}


class EditReq(BaseModel):
    ending_emoji: str | None = None
    ending_text: str | None = None
    fx: str | None = None
    caption_style: str | None = None
    title: str | None = None
    music_choice: str | None = None
    music_volume: int | None = None
    captions: list[str] | None = None


@app.get("/api/jobs/{jid}/outputs/{index}/edit")
def get_edit(jid: str, index: int):
    """What can be changed on a finished clip, with its current values."""
    e = reedit.editable(jid, index)
    if e is None:
        raise HTTPException(404, "This clip was made before editing existed, so it can't be edited. Make it again.")
    return e


@app.post("/api/jobs/{jid}/outputs/{index}/edit")
def post_edit(jid: str, index: int, req: EditReq):
    """Change a finished clip (ending word, effects, captions, title box, music) and render it again."""
    changes = {k: v for k, v in req.model_dump().items() if v is not None}
    if "fx" in changes and changes["fx"] not in effects.LEVELS:
        raise HTTPException(400, "Unknown effects level")
    if "caption_style" in changes and changes["caption_style"] not in captions.PRESETS and changes["caption_style"] != "none":
        raise HTTPException(400, "Unknown caption style")
    if "ending_emoji" in changes and changes["ending_emoji"] not in effects.ENDING_EMOJIS:
        raise HTTPException(400, "Unknown ending")
    if changes.get("music_choice") not in (None, "none", "random") and changes["music_choice"] not in [t.name for t in music.tracks()]:
        raise HTTPException(400, "That track isn't in your music library")
    try:
        reedit.start_edit(jid, index, changes)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except (ValueError, RuntimeError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/approved")
def approved_zip():
    """All approved clips with their captions, ready to upload to your scheduler."""
    path = export.approved()
    if not path:
        raise HTTPException(404, "No approved clips yet. Approve clips in your projects first.")
    return FileResponse(path, media_type="application/zip", filename=path.name)


@app.delete("/api/jobs/{jid}")
def delete_job(jid: str):
    """Deletes any project. A queued/running one is cancelled first and cleans up its files when it stops."""
    if not jobs.delete(jid):
        raise HTTPException(404, "Not found")
    return {"ok": True}
