"""Workflow 1: long video (YouTube link or upload) -> several captioned short clips."""
import hashlib
import json
import re
from pathlib import Path

import random

from . import captions, config, effects, jobs, llm, music, offline, reframe
from .media import ass_filter, ass_path, fmt_ts, ffmpeg, parse_ts, probe, require_ffmpeg, thumbnail
from . import reedit
from .transcribe import transcribe, words_between


def download(url, job):
    import yt_dlp
    vid = hashlib.sha1(url.encode()).hexdigest()[:12]
    # only the final merged file counts (not yt_<id>.f399.mp4 leftovers from an interrupted download)
    existing = [config.SOURCES_DIR / f"yt_{vid}{ext}" for ext in (".mp4", ".mkv", ".webm")]
    existing = [p for p in existing if p.exists()]
    if existing:
        job.log("Using previously downloaded video")
        info_file = config.SOURCES_DIR / f"yt_{vid}.json"
        title = json.loads(info_file.read_text())["title"] if info_file.exists() else url
        return existing[0], title

    def hook(d):
        job.check()  # stops the download if the project was deleted
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                job.update(progress=round(0.15 * d.get("downloaded_bytes", 0) / total, 3))

    opts = {
        "format": "bv*[height<=1080][ext=mp4]+ba[ext=m4a]/bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(config.SOURCES_DIR / f"yt_{vid}.%(ext)s"),
        "progress_hooks": [hook], "quiet": True, "noprogress": True, "noplaylist": True,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception:
        if jobs.cancel_requested():
            for leftover in config.SOURCES_DIR.glob(f"yt_{vid}.*"):
                leftover.unlink(missing_ok=True)  # partial download of a deleted project
            raise jobs.Cancelled() from None
        raise
    (config.SOURCES_DIR / f"yt_{vid}.json").write_text(json.dumps({"title": info.get("title", url)}))
    path = next(p for p in (config.SOURCES_DIR / f"yt_{vid}{ext}" for ext in (".mp4", ".mkv", ".webm"))
                if p.exists())
    return path, info.get("title", url)


def _file_hash(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        h.update(f.read(4 * 1024 * 1024))
    h.update(str(Path(path).stat().st_size).encode())
    return h.hexdigest()[:16]


def parse_manual_ranges(text):
    """'1:20-2:05, 10:00-10:45' -> [(80, 125), (600, 645)]"""
    ranges = []
    for part in re.split(r"[,\n;]+", text or ""):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        s, e = parse_ts(a), parse_ts(b)
        if s is None or e is None or e <= s:
            raise ValueError(f"Bad time range: '{part}' (use start-end, e.g. 1:20-2:05)")
        ranges.append((s, e))
    return ranges


def background_videos():
    exts = (".mp4", ".mov", ".mkv", ".webm", ".m4v")
    return sorted(p for p in config.BACKGROUNDS_DIR.glob("*") if p.suffix.lower() in exts)


def _keep_ranges(words, dur, max_gap=0.3, pad_before=0.06, pad_after=0.14):
    """Stretches of the clip to keep when cutting out pauses (jump cuts), or None if not worth it."""
    if len(words) < 3:
        return None
    segs = []
    s, e = max(0.0, words[0]["start"] - pad_before), words[0]["end"] + pad_after
    for w in words[1:]:
        if w["start"] - pad_before - e > max_gap:
            segs.append((s, e))
            s = max(e, w["start"] - pad_before)
        e = max(e, w["end"] + pad_after)
    segs.append((s, min(e, dur)))
    if segs[0][0] < 0.5:
        segs[0] = (0.0, segs[0][1])
    if dur - segs[-1][1] < 0.5:
        segs[-1] = (segs[-1][0], dur)
    kept = sum(b - a for a, b in segs)
    return segs if dur - kept >= 0.4 and kept >= 3 else None


def _remap(t, segs):
    out = 0.0
    for a, b in segs:
        if t < a:
            return out
        if t <= b:
            return out + t - a
        out += b - a
    return out


def render_clip(src, info, start, end, out_path, transcript, aspect, mode, caption_style, caption_pos, job,
                fx="off", layout="full", jumpcuts=False, music_choice="none", music_volume=60,
                ending_emoji="auto", streamer=None, scene=None, title=None, ending_text=None, report=None, mute=()):
    """Render one clip. ending_text overrides the automatic ending word. report (a dict) gets what was
    actually used (ending word, effects level, caption style), so the clip can be edited later."""
    out_w, out_h = config.ASPECTS[aspect]
    dur = end - start
    cam, irl, follow = None, False, None
    if layout == "facecam":
        # streams: the streamer's reaction fills most of the screen, the gameplay sits below it
        cam_h = int(out_h * 0.64) // 2 * 2
        if scene == "camera":  # room/studio camera: no facecam box to crop, follow the streamer instead
            cam = {"full": True, "irl": True}
        else:
            cam = reframe.find_facecam(src, start, end, info["width"], info["height"], out_w / cam_h,
                                       log=job.log)
        if cam is None:
            mode, layout = "fit", "full"
            job.log("Facecam layout skipped for this clip: showing the whole frame instead")
        elif cam.get("full"):
            irl = bool(cam.get("irl"))
            mode, layout, cam = "follow", "full", None
    if irl:
        caption_pos = "at:0.66"  # under the streamer's face
    if irl:
        jumpcuts = False  # IRL: one continuous take, no jump cuts
        if fx != "off":
            fx = "irl"
            job.log("IRL clip: louder audio, smooth wide camera that cuts to whoever is talking")
            if caption_style == "edit_glow":
                caption_style = "shorts_pop"  # 1-2 big words, like hand-edited Shorts
    bgs = background_videos() if layout == "split" else []
    if layout == "split" and not bgs:
        job.log(f"Split screen skipped: no videos in {config.BACKGROUNDS_DIR}")
    split = bool(bgs)
    top_h = (out_h // 2) // 2 * 2 if split else out_h  # split: the clip fills the top half

    shots = None
    words = words_between(transcript, start, end) if transcript else []
    if mode == "follow":
        # the streamer's face is the subject: a smooth crop that follows them (recognised by face)
        follow = reframe.follow_streamer(src, start, end, info["width"], info["height"], out_w / top_h,
                                         streamer, log=job.log, words=words)
        mode = "auto"
    if follow:
        pass
    elif mode == "auto" and not cam and info["width"] / max(1, info["height"]) > out_w / top_h + 0.01:
        shots = reframe.face_track(src, start, end, info["width"], info["height"],
                                   int(info["height"] * out_w / top_h), log=job.log)
        job.log(f"Face tracking: {len(shots)} camera position(s)")
    vf = (reframe.follow_filter(follow, out_w, top_h) if follow
          else reframe.build_video_filter(mode, info["width"], info["height"], out_w, top_h, shots))

    # jump cuts: drop the pauses between phrases, then shift captions/effects onto the new timeline
    segs = _keep_ranges(words, dur) if jumpcuts else None
    sel, cuts, out_dur = "", [], dur
    if segs:
        sel = "+".join(f"between(t,{a:.3f},{b:.3f})" for a, b in segs)
        out_dur = sum(b - a for a, b in segs)
        acc = 0.0
        for a, b in segs[:-1]:
            acc += b - a
            cuts.append(round(acc, 3))
        words = [dict(w, start=_remap(w["start"], segs), end=_remap(w["end"], segs)) for w in words]
        job.log(f"Jump cuts: removed {dur - out_dur:.1f}s of pauses ({len(cuts)} cuts)")
    pick = f",select='{sel}',setpts=N/30/TB" if sel else ""

    inputs = ["-ss", f"{start:.3f}", "-to", f"{end:.3f}", "-i", src]
    if cam:
        game_h = out_h - cam_h
        graph = [f"[0:v]fps=30,split[cam][game]",
                 f"[cam]crop={cam['w']}:{cam['h']}:{cam['x']}:{cam['y']},scale={out_w}:{cam_h}:flags=lanczos,"
                 f"unsharp=5:5:0.6,setsar=1[top]",
                 f"[game]scale={out_w}:{game_h}:force_original_aspect_ratio=increase,crop={out_w}:{game_h},"
                 f"setsar=1[bot]",
                 f"[top][bot]vstack=inputs=2{pick}[base]"]
        caption_pos = f"at:{cam_h / out_h:.3f}"  # captions sit on the seam, never over the face
    elif split:
        bg = random.choice(bgs)
        bg_len = probe(bg)["duration"]
        bg_start = random.uniform(0, max(0.0, bg_len - out_dur - 1)) if bg_len > out_dur + 1 else 0.0
        job.log(f"Split screen background: {bg.name}")
        inputs += ["-stream_loop", "-1", "-ss", f"{bg_start:.2f}", "-i", str(bg)]
        graph = [f"[0:v]fps=30,{vf}{pick}[top]",
                 f"[1:v]scale={out_w}:{out_h - top_h}:force_original_aspect_ratio=increase,"
                 f"crop={out_w}:{out_h - top_h},setsar=1,fps=30[bot]",
                 "[top][bot]vstack=inputs=2:shortest=1[base]"]
        caption_pos = "middle"  # captions sit on the seam between the two halves
    else:
        graph = [f"[0:v]fps=30,{vf}{pick}[base]"]
    audio_in = None
    if info["has_audio"]:
        if sel:
            graph.append(f"[0:a:0]aselect='{sel}',asetpts=N/SR/TB[asel]")
            audio_in = "asel"
        else:
            audio_in = "0:a:0"
        bad = captions.bad_spans(words) + [((_remap(a, segs), _remap(b, segs)) if segs else (a, b))
                                           for a, b in mute]
        if bad:  # mute swears and slurs (the audience is often kids)
            on = "+".join(f"between(t,{a:.2f},{b:.2f})" for a, b in bad)
            src = f"[{audio_in}]" if not audio_in.startswith("[") else audio_in
            graph.append(f"{src}volume=0:enable='{on}'[aclean]")
            audio_in = "aclean"
            job.log(f"Muted {len(bad)} swear word(s) in the audio")

    captions_vf = ""
    ending = effects.ending_time(out_dur, fx)
    cap_words = [w for w in words if ending is None or ending_emoji == "none" or w["start"] < ending - 0.1]
    if ending is not None and ending_emoji != "none":
        cap_words = [dict(w, end=min(w["end"], ending)) for w in cap_words]
    if caption_style != "none" and cap_words:
        ass = Path(out_path).with_suffix(".ass")
        ass.write_text(captions.build_ass(cap_words, out_w, out_h, caption_style, caption_pos), encoding="utf-8")
        captions_vf = ass_filter(ass)

    mus = music.prepare(music_choice, music_volume, out_dur, effects.ending_time(out_dur, fx), log=job.log)
    extra, fx_graph, v_out, a_out = effects.compose(
        words, out_dur, out_w, out_h, fx, config.WORK_DIR / job.id / Path(out_path).stem, "[base]",
        audio_in, captions_vf, next_input=2 if split else 1, log=job.log, cuts=cuts,
        ending_emoji=ending_emoji, music=mus, cam_cuts=(follow or {}).get("cuts", ()) if not segs else (),
        title=title, ending_text=ending_text, report=report)
    if report is not None:
        report.update(fx=fx, caption_style=caption_style)
    args = inputs + extra + ["-filter_complex", ";".join(graph + fx_graph), "-map", v_out]
    if a_out:
        args += ["-map", a_out, "-c:a", "aac", "-b:a", "160k"]
    args += ["-t", f"{out_dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
             "-r", "30", "-movflags", "+faststart", out_path]
    ffmpeg(args, job.log)
    return out_dur


def run(job, p):
    require_ffmpeg()
    out_dir = config.OUTPUTS_DIR / job.id
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. source
    if p.get("url"):
        job.stage("Downloading video")
        src, title = download(p["url"], job)
    else:
        src, title = Path(p["upload_path"]), p.get("upload_name", "Uploaded video")
    job.update(source_title=title)
    info = probe(src)
    if not info["width"]:
        raise RuntimeError("That file has no video stream.")
    job.log(f"Source: {info['width']}x{info['height']}, {fmt_ts(info['duration'])}")

    range_start = parse_ts(p.get("range_start") or "") or 0.0
    range_end = parse_ts(p.get("range_end") or "") or info["duration"]
    manual = parse_manual_ranges(p.get("manual_ranges", ""))

    # 2. transcript (needed for captions and for AI picking)
    transcript = None
    need_transcript = p.get("caption_style") != "none" or not manual
    if need_transcript and info["has_audio"]:
        job.stage("Transcribing audio (first run downloads the Whisper model)", 0.15)
        cache = config.WORK_DIR / f"tx_{_file_hash(src)}_{p.get('language') or 'auto'}.json"
        transcript = transcribe(src, cache, p.get("language") or None,
                                progress=lambda f: job.update(progress=round(0.15 + 0.35 * f, 3)), log=job.log)
        (out_dir / "transcript.txt").write_text(
            "\n".join(f"[{fmt_ts(s['start'])}] {s['text']}" for s in transcript["segments"]), encoding="utf-8")
    elif not manual:
        raise RuntimeError("This video has no audio track, so moments can't be found automatically. "
                           "Enter manual time ranges instead.")

    # 3. pick moments
    if manual:
        clips = [{"start": s, "end": e, "title": f"Clip {i + 1} ({fmt_ts(s)}-{fmt_ts(e)})",
                  "virality_score": None, "description": "", "hashtags": []} for i, (s, e) in enumerate(manual)]
    elif p.get("picker") == "free" or not config.ANTHROPIC_API_KEY:
        job.stage("Finding the best moments on this computer (free mode)", 0.5)
        loud = offline.loudness_per_second(str(src), config.WORK_DIR / job.id, log=job.log)
        job.check()
        clips = offline.pick_highlights(transcript, int(p["num_clips"]), float(p["min_len"]), float(p["max_len"]),
                                        p.get("topic", ""), range_start, range_end, loudness=loud, log=job.log)
    else:
        job.stage("Finding the best moments with Claude", 0.5)
        clips = llm.pick_highlights(transcript, int(p["num_clips"]), float(p["min_len"]), float(p["max_len"]),
                                    p.get("topic", ""), range_start, range_end, log=job.log)
    if not clips:
        raise RuntimeError("No usable moments were found. Try a wider length range or no topic filter.")
    job.log(f"{len(clips)} clip(s) selected")

    # 4. render
    for i, c in enumerate(clips):
        job.stage(f"Rendering clip {i + 1}/{len(clips)}: {c.get('title', '')}", 0.55 + 0.45 * i / len(clips))
        name = f"clip_{i + 1:02d}"
        mp4 = out_dir / f"{name}.mp4"
        settings = dict(aspect=p["aspect"], mode=p["reframe"], caption_style=p["caption_style"],
                        caption_pos=p.get("caption_pos", "lower"), fx=p.get("effects", "off"),
                        layout=p.get("layout", "full"), jumpcuts=p.get("jumpcuts", False),
                        music_choice=p.get("music", "none"), music_volume=int(p.get("music_volume", 60)),
                        ending_emoji=p.get("ending_emoji", "auto"), scene=None, title=None)
        report = {}
        c_end = min(c["end"], info["duration"])
        out_dur = render_clip(str(src), info, c["start"], c_end, str(mp4), transcript,
                              settings["aspect"], settings["mode"], settings["caption_style"],
                              settings["caption_pos"], job, fx=settings["fx"], layout=settings["layout"],
                              jumpcuts=settings["jumpcuts"], music_choice=settings["music_choice"],
                              music_volume=settings["music_volume"], ending_emoji=settings["ending_emoji"],
                              report=report)
        reedit.save_recipe(job.id, name, src, c["start"], c_end, transcript, settings, report)
        thumbnail(str(mp4), str(out_dir / f"{name}.jpg"), at=min(1.0, (c["end"] - c["start"]) / 2))
        job.add_output({
            "file": f"/files/{job.id}/{name}.mp4", "thumb": f"/files/{job.id}/{name}.jpg",
            "title": c.get("title", name), "start": c["start"], "end": c["end"],
            "range": f"{fmt_ts(c['start'])} - {fmt_ts(c['end'])}", "duration": round(out_dur, 1),
            "score": c.get("virality_score"), "hook": c.get("hook", ""), "reason": c.get("reason", ""),
            "description": c.get("description", ""), "hashtags": c.get("hashtags", []),
        })
    (out_dir / "clips.json").write_text(json.dumps(job.data["outputs"], indent=2), encoding="utf-8")
