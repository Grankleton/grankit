"""Workflow 2: text prompt + visual style -> finished short video with voiceover and captions."""
import asyncio
import json
import random
import urllib.parse
import urllib.request
from pathlib import Path

from . import captions, config, effects, llm, music, offline
from .media import ass_filter, ass_path, ffmpeg, probe, require_ffmpeg, thumbnail

STYLES = {
    "cinematic": "cinematic, moody, high contrast, film look",
    "minimal": "clean minimal flat design, lots of negative space, soft pastel colors",
    "neon": "neon cyberpunk, dark background, glowing pink/cyan/purple",
    "bold_pop": "bold pop-art, saturated primary colors, thick shapes",
    "vintage": "vintage retro, warm paper textures, muted earthy colors",
    "documentary": "serious documentary, natural muted tones, realistic",
    "kids": "playful cartoon for kids, bright friendly colors, rounded shapes",
}

VOICES = {
    "en-US-AndrewMultilingualNeural": "Andrew (US, male)",
    "en-US-AvaMultilingualNeural": "Ava (US, female)",
    "en-US-GuyNeural": "Guy (US, male, narrator)",
    "en-US-JennyNeural": "Jenny (US, female)",
    "en-GB-RyanNeural": "Ryan (UK, male)",
    "en-GB-SoniaNeural": "Sonia (UK, female)",
    "en-AU-WilliamNeural": "William (AU, male)",
    "es-ES-AlvaroNeural": "Alvaro (Spanish, male)",
    "fr-FR-DeniseNeural": "Denise (French, female)",
    "de-DE-ConradNeural": "Conrad (German, male)",
    "none": "No voiceover (text only)",
}

FPS = 30


# ------------------------------------------------------------------ voice

async def _edge_tts(text, voice, mp3_path):
    import edge_tts
    comm = edge_tts.Communicate(text, voice, boundary="WordBoundary")
    words = []
    with open(mp3_path, "wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                st = chunk["offset"] / 1e7
                words.append({"start": st, "end": st + chunk["duration"] / 1e7, "word": chunk["text"]})
    return words


def _estimate_words(text, duration, lead=0.1):
    tokens = text.split()
    total = sum(len(t) + 2 for t in tokens) or 1
    t, out = lead, []
    span = max(0.5, duration - lead - 0.1)
    for tok in tokens:
        d = span * (len(tok) + 2) / total
        out.append({"start": t, "end": t + d * 0.9, "word": tok})
        t += d
    return out


def make_voice(text, voice, work, idx, log):
    """Returns (audio_path or None, duration, words)."""
    if voice == "none":
        dur = max(2.5, len(text.split()) / 2.6)
        return None, dur, _estimate_words(text, dur)
    mp3 = work / f"vo_{idx:02d}.mp3"
    words = []
    try:
        words = asyncio.run(_edge_tts(text, voice, mp3))
    except Exception as e:  # noqa: BLE001
        log(f"edge-tts failed ({e}); trying offline pyttsx3 voice")
        try:
            import pyttsx3
            wav = work / f"vo_{idx:02d}.wav"
            eng = pyttsx3.init()
            eng.save_to_file(text, str(wav))
            eng.runAndWait()
            mp3 = wav
        except Exception as e2:  # noqa: BLE001
            raise RuntimeError("Text-to-speech failed. edge-tts needs internet access; for offline voice "
                               f"run: pip install pyttsx3. Details: {e} / {e2}") from e2
    dur = probe(mp3)["duration"]
    # rejoin punctuation so captions read naturally (edge-tts drops it)
    if not words:
        words = _estimate_words(text, dur)
    else:
        src_tokens = text.split()
        if len(src_tokens) == len(words):
            for w, tok in zip(words, src_tokens):
                w["word"] = tok
    return mp3, dur, words


# ------------------------------------------------------------------ visuals

def _hex(c, default):
    try:
        c = c.strip().lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return default


def gradient_png(path, w, h, palette, seed):
    from PIL import Image, ImageDraw, ImageFilter
    rnd = random.Random(seed)
    c1 = _hex(palette[0] if palette else "", (20, 20, 40))
    c2 = _hex(palette[1] if len(palette) > 1 else "", (60, 30, 90))
    acc = _hex(palette[2] if len(palette) > 2 else "", (255, 80, 120))
    img = Image.new("RGB", (w, h))
    px = ImageDraw.Draw(img)
    for y in range(h):
        f = y / h
        px.line([(0, y), (w, y)], fill=tuple(int(c1[i] * (1 - f) + c2[i] * f) for i in range(3)))
    glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    g = ImageDraw.Draw(glow)
    for _ in range(5):
        r = rnd.randint(int(w * 0.15), int(w * 0.45))
        x, y = rnd.randint(0, w), rnd.randint(0, h)
        g.ellipse([x - r, y - r, x + r, y + r], fill=acc + (rnd.randint(40, 90),))
    glow = glow.filter(ImageFilter.GaussianBlur(w // 10))
    img.paste(glow, (0, 0), glow)
    img.save(path)


def svg_png(path, svg, w, h):
    import cairosvg
    cairosvg.svg2png(bytestring=svg.encode("utf-8"), write_to=str(path), output_width=w, output_height=h)


def pexels_video(keywords, w, h, used, work, idx, log):
    orient = "portrait" if h > w else ("square" if h == w else "landscape")
    for kw in keywords or []:
        q = urllib.parse.urlencode({"query": kw, "orientation": orient, "per_page": 8})
        req = urllib.request.Request(f"https://api.pexels.com/videos/search?{q}",
                                     headers={"Authorization": config.PEXELS_API_KEY, "User-Agent": "GrankIT"})
        try:
            data = json.loads(urllib.request.urlopen(req, timeout=20).read())
        except Exception as e:  # noqa: BLE001
            log(f"Pexels search failed for '{kw}': {e}")
            continue
        for v in data.get("videos", []):
            if v["id"] in used:
                continue
            files = [f for f in v.get("video_files", []) if f.get("file_type") == "video/mp4" and f.get("width")]
            if not files:
                continue
            best = min(files, key=lambda f: abs(min(f["width"], f["height"]) - min(w, h)))
            out = work / f"stock_{idx:02d}.mp4"
            try:
                urllib.request.urlretrieve(best["link"], out)
            except Exception as e:  # noqa: BLE001
                log(f"Download failed: {e}")
                continue
            used.add(v["id"])
            log(f"Scene {idx + 1}: stock clip for '{kw}'")
            return out
    return None


def render_scene_video(visual_path, is_video, dur, w, h, out, zoom_in, log):
    frames = int(round(dur * FPS))
    if is_video:
        ffmpeg(["-stream_loop", "-1", "-i", visual_path, "-t", f"{dur:.3f}", "-an",
                "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={FPS},setsar=1",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", out], log)
        return
    z = f"1+0.12*on/{frames}" if zoom_in else f"1.12-0.12*on/{frames}"
    ffmpeg(["-loop", "1", "-framerate", str(FPS), "-i", visual_path, "-frames:v", str(frames),
            "-vf", f"scale={w * 2}:{h * 2},zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                   f":d=1:s={w}x{h}:fps={FPS},setsar=1",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", out], log)


# ------------------------------------------------------------------ main

def run(job, p):
    require_ffmpeg()
    w, h = config.ASPECTS[p["aspect"]]
    mode = p["visual_mode"]
    own_script = p.get("script_source") == "own"
    if mode == "illustrated" and not config.ANTHROPIC_API_KEY:
        mode = "text"  # illustrations are drawn by Claude; without a key use animated text on gradients
    if mode == "stock" and not config.PEXELS_API_KEY:
        raise RuntimeError("Stock footage style needs a free PEXELS_API_KEY in .env (pexels.com/api).")
    style_desc = STYLES.get(p["style"], p["style"])
    if p.get("style_extra"):
        style_desc += ", " + p["style_extra"]
    out_dir = config.OUTPUTS_DIR / job.id
    work = config.WORK_DIR / job.id
    out_dir.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    # 1. script
    if own_script:
        job.stage("Reading your script", 0.02)
        script = offline.script_from_text(p["prompt"], p["style"])
        job.log(f"{len(script['scenes'])} scene(s) from your script")
    else:
        job.stage("Writing script with Claude", 0.02)
        script = llm.write_video_script(p["prompt"], style_desc, int(p["duration"]), mode, log=job.log)
    (out_dir / "script.json").write_text(json.dumps(script, indent=2), encoding="utf-8")
    scenes = script["scenes"]
    palette = script.get("palette") or []
    job.update(script_title=script.get("title", ""))

    # 2. per-scene voice + visual
    used, all_words, heads, seg_files = set(), [], [], []
    t0 = 0.0
    for i, sc in enumerate(scenes):
        job.stage(f"Scene {i + 1}/{len(scenes)}: voice and visuals", 0.1 + 0.75 * i / len(scenes))
        narration = (sc.get("narration") or sc.get("headline") or "").strip()
        audio, vdur, words = make_voice(narration, p["voice"], work, i, job.log)
        dur = vdur + 0.25

        visual, is_video = None, False
        if mode == "stock":
            visual = pexels_video(sc.get("keywords") or [sc.get("headline", "")], w, h, used, work, i, job.log)
            is_video = visual is not None
        elif mode == "illustrated":
            try:
                svg = llm.draw_scene_svg(sc.get("visual") or narration, style_desc, palette, w, h)
                visual = work / f"scene_{i:02d}.png"
                svg_png(visual, svg, w, h)
                (work / f"scene_{i:02d}.svg").write_text(svg, encoding="utf-8")
            except Exception as e:  # noqa: BLE001
                job.log(f"Illustration failed for scene {i + 1} ({e}); using gradient")
                visual = None
        if visual is None:
            visual = work / f"bg_{i:02d}.png"
            gradient_png(visual, w, h, palette, seed=i)

        silent = work / f"v_{i:02d}.mp4"
        render_scene_video(str(visual), is_video, dur, w, h, str(silent), zoom_in=(i % 2 == 0), log=job.log)
        seg = work / f"seg_{i:02d}.mp4"
        if audio:
            ffmpeg(["-i", silent, "-i", audio, "-filter_complex", f"[1:a]apad,atrim=0:{dur:.3f},aresample=44100[a]",
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ac", "2", seg], job.log)
        else:
            ffmpeg(["-i", silent, "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", f"{dur:.3f}",
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", seg], job.log)
        seg_files.append(seg)

        for wd in words:
            all_words.append({"start": wd["start"] + t0, "end": wd["end"] + t0, "word": wd["word"]})
        if mode == "text" or p["voice"] == "none":
            heads.append({"start": t0, "end": t0 + dur, "text": sc.get("headline") or ""})
        t0 += dur

    # 3. assemble + captions
    job.stage("Assembling final video", 0.9)
    lst = work / "concat.txt"
    lst.write_text("".join(f"file '{s.as_posix()}'\n" for s in seg_files), encoding="utf-8")
    joined = work / "joined.mp4"
    ffmpeg(["-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", joined], job.log)

    cap_style = p.get("caption_style", "bold_yellow")
    words_for_caps = all_words
    ending = effects.ending_time(t0, p.get("effects", "off"))
    if ending is not None and p.get("ending_emoji", "auto") != "none":  # the emoji takes over at the punchline
        words_for_caps = [dict(wd, end=min(wd["end"], ending)) for wd in all_words if wd["start"] < ending - 0.1]
        heads = [dict(hd, end=min(hd["end"], ending)) for hd in heads if hd["start"] < ending - 0.1]
    ass = work / "captions.ass"
    ass.write_text(captions.build_ass(words_for_caps, w, h, cap_style if words_for_caps else "none",
                                      p.get("caption_pos", "lower"), heads,
                                      headline_align=5 if mode == "text" else 8), encoding="utf-8")
    final = out_dir / "video.mp4"
    fx = p.get("effects", "off")
    mus = music.prepare(p.get("music", "none"), int(p.get("music_volume", 60)), t0, effects.ending_time(t0, fx),
                        log=job.log)
    extra, graph, v_out, a_out = effects.compose(all_words, t0, w, h, fx, work / "fx", "[0:v]", "0:a:0",
                                                 ass_filter(ass), next_input=1, log=job.log,
                                                 ending_emoji=p.get("ending_emoji", "auto"), music=mus)
    ffmpeg(["-i", joined, *extra, "-filter_complex", ";".join(graph), "-map", v_out, "-map", a_out,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "160k", "-t", f"{t0:.3f}", "-movflags", "+faststart", final], job.log)
    thumbnail(str(final), str(out_dir / "video.jpg"), at=1.0)
    job.add_output({
        "file": f"/files/{job.id}/video.mp4", "thumb": f"/files/{job.id}/video.jpg",
        "title": script.get("title", "Generated video"), "duration": round(t0, 1),
        "description": script.get("description", ""), "hashtags": script.get("hashtags", []),
        "script": "\n\n".join(s.get("narration", "") for s in scenes),
    })
