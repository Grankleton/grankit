"""Workflow 3: a stream -> 10-15 s clips of the moments the audience reacted to.

Source: a Twitch replay link (or a channel name: its newest replay), or any video plus its chat log.
1. Viewer clips (official Twitch API) and chat spikes (chat replay) pick a shortlist. No tokens.
2. Only the audio around each shortlisted moment is downloaded and transcribed (tie-breakers, titles).
3. Claude judges just that shortlist (AI mode), or the audience score decides (free mode).
4. Only the final cuts' video is downloaded and rendered with the usual captions/effects/music.
"""
import json
import re
from pathlib import Path

from . import clipper, config, llm, moments, offline, reedit, reframe, twitch, youtube
from .media import ffmpeg, fmt_ts, probe, require_ffmpeg, thumbnail
from .transcribe import transcribe

CTX = 50  # seconds of context listened to on each side of a moment
SILENT = 30.0  # per-second RMS (16-bit scale) below this is digital silence: muted replay audio
EXCLAIM = set("no nah bro bruh yo what wait oh ayo stop run go help wow god yeah yes why how hey dude "
              "chat bye omg crazy insane".split())


def _shift(transcript, by):
    return {"language": transcript.get("language"), "segments": [
        dict(s, start=s["start"] + by, end=s["end"] + by,
             words=[dict(w, start=w["start"] + by, end=w["end"] + by) for w in s["words"]])
        for s in transcript["segments"]]}


def _words(transcript, start, end):
    return [w for s in transcript["segments"] for w in s["words"] if w["end"] > start and w["start"] < end]


def _vod_link(vod_url, t, vid=None):
    if vid and vid.get("platform") == "youtube":
        return youtube.link_at(vid["id"], t)
    t = int(max(0, t))
    return f"{vod_url}?t={t // 3600}h{t % 3600 // 60}m{t % 60}s"


def _no_signal(vid):
    need = []
    if vid and not twitch.has_api():
        need.append("add TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET to .env for viewer clips (free, dev.twitch.tv)")
    if vid and not twitch.chat_cli():
        need.append("install TwitchDownloaderCLI for the chat replay")
    need.append("or upload the stream's chat file (exported with TwitchDownloader as JSON)")
    return ("No audience signals for this stream: no viewer clips and no chat. To find moments, "
            + "; ".join(need) + ".")


def _context_audio(vid, local, start, end, work, k, job):
    if vid:
        return twitch.download_section(vid["url"], start, end, work / f"ctx_{k:02d}", True, job)
    wav = work / f"ctx_{k:02d}.wav"
    if not wav.exists():
        ffmpeg(["-ss", f"{start:.2f}", "-t", f"{end - start:.2f}", "-i", str(local), "-vn", "-ac", "1",
                "-ar", "16000", "-c:a", "pcm_s16le", wav])
    return wav


def _recentre(m):
    """Chat reacts a variable few seconds late: slide the cut (up to 6 s) so the streamer's loudest
    spoken moment near the reaction sits about 70% of the way in."""
    loud, cs = m.get("loud") or [], m["ctx_start"]
    voiced = sorted(x for x in loud if x >= SILENT)
    if not voiced:
        return
    med = voiced[len(voiced) // 2]
    words = _words(m["transcript"], m["anchor"] - 16, m["anchor"] + 4)
    best, peak = None, 1.3 * med
    for w in words:
        k = int(w["start"] - cs)
        if 0 <= k < len(loud) and loud[k] > peak:
            best, peak = w["start"], loud[k]
    if best is None:
        return
    length = m["end"] - m["start"]
    shift = max(-6.0, min(6.0, (best - 0.7 * length) - m["start"]))
    if abs(shift) >= 1.0:
        m["start"] = max(m["ctx_start"], m["start"] + shift)
        m["end"] = min(m["ctx_end"], m["start"] + length)


def _reaction(m):
    """How much the streamer is actually reacting in the cut: talking, getting loud, exclaiming.

    Returns (points, note). Muted audio (Twitch mutes copyrighted music in replays) returns a huge
    penalty: a clip with no sound is useless. A near-silent streamer gets a big penalty too.
    """
    loud, cs = m.get("loud") or [], m["ctx_start"]
    if not loud:
        return 0.0, ""
    cut = loud[max(0, int(m["start"] - cs)):int(m["end"] - cs) + 1]
    if not cut:
        return 0.0, ""
    if sum(1 for x in cut if x < SILENT) / len(cut) > 0.4:
        return -100.0, "muted"
    voiced = sorted(x for x in loud if x >= SILENT)
    med = voiced[len(voiced) // 2] or 1.0
    p90 = sorted(cut)[int(0.9 * (len(cut) - 1))]
    words = _words(m["transcript"], m["start"], m["end"])
    wps = len(words) / max(1.0, m["end"] - m["start"])
    toks = [re.sub(r"[^a-z']", "", w["word"].lower()) for w in words]
    excl = sum(1 for t in toks if t in EXCLAIM) + sum(1 for a, b in zip(toks, toks[1:]) if a and a == b)
    pts = min(14.0, 7.0 * wps) + min(14.0, 10.0 * max(0.0, p90 / med - 1.0)) + min(6.0, 1.5 * excl)
    note = f"{len(words)} words, {p90 / med:.1f}x louder than usual"
    if len(words) < 4:
        pts -= 20.0
        note = "streamer barely speaks"
    return round(pts, 1), note


def _tiebreak(m):
    """Small bonus from loudness and transcript hooks (never outweighs the audience signals)."""
    bonus = 0.0
    loud = m.get("loud") or []
    if loud:
        a, b = int(m["start"] - m["ctx_start"]), int(m["end"] - m["ctx_start"]) + 1
        cut = loud[max(0, a):max(a + 1, b)]
        mean = sum(loud) / len(loud) or 1.0
        if cut:
            bonus += min(4.0, max(0.0, 2.0 * (max(cut) / mean - 1.0)))  # screams, laughter, sudden loud
    text = " ".join(w["word"] for w in _words(m["transcript"], m["start"], m["end"])).lower()
    hooks = sum(1 for h in offline.HOOK_PHRASES if h in text)
    strong = sum(1 for t in re.findall(r"[a-z']+", text) if t in offline.STRONG_WORDS)
    bonus += min(3.0, hooks + 0.5 * strong)
    return round(bonus, 1)


_TITLE_WORDS = set("""the a an to of on in at for with about and his her their is was asks asked tries tried
gets got meets met reacts reacted talks shows when what why how after first""".split())


def _good_title(text):
    """A viewer's clip name worth showing in the title box: a readable English sentence, not "crazy boy"
    or a name in another language."""
    t = re.sub(r"[^\w\s'’.,!?:-]", "", text).strip()  # drop emoji
    words = t.split()
    if len(words) < 4 or not t.isascii():
        return False
    return any(w.lower().strip(".,!?:'’") in _TITLE_WORDS for w in words)


def _describe(m, channel, stream_title="", platform="twitch"):
    words = _words(m["transcript"], m["start"], m["end"])
    text = re.sub(r"\s+", " ", " ".join(w["word"].strip() for w in words)).strip()
    c, kind = m.get("clip"), m.get("type")
    named = c and len(c["title"]) > 3 and c["title"].strip().lower() != (stream_title or "").strip().lower()
    if named:  # an unrenamed viewer clip just carries the stream's title
        title = c["title"]  # viewers already named it
    elif len(text) > 12:
        title = offline._clean_lead(offline._first_sentence(text)).rstrip(".!")
    else:
        title = f"{(kind or 'big').capitalize()} moment at {fmt_ts(m['anchor'])}"
    tags = ["#" + re.sub(r"\W", "", channel)] if channel else []
    tags += moments.TYPE_TAGS.get(kind, []) + [f"#{platform}", "#shorts"]
    tags = [t for t in tags if t != "#twitch" or platform == "twitch"]
    return {
        "title": offline._shorten(title, 60),
        "hook": offline._shorten(offline._clean_lead(offline._first_sentence(text)), 140) if text else "",
        "reason": "Audience pick: " + m["summary"] + (f"; streamer: {m['react_note']}" if m.get("react_note") else "")
                  + ".",
        "description": offline._shorten(title + (f" {moments.TYPE_EMOJI[kind]}" if kind else ""), 180),
        "hashtags": list(dict.fromkeys(tags))[:5],
        "virality_score": max(5, min(99, round(m["score"]))),
        "title_box": c["title"].strip() if named and _good_title(c["title"]) else "",  # viewers' name, on top
    }


def _ask_claude(short, n, job):
    cands = [{"id": k, "start": m["start"], "end": m["end"], "ctx_start": m["ctx_start"], "ctx_end": m["ctx_end"],
              "summary": m["summary"],
              "transcript": llm._transcript_text(m["transcript"]["segments"], m["ctx_start"], m["ctx_end"])}
             for k, m in enumerate(short)]
    picks = []
    for c in llm.rank_stream_moments(cands, n, log=job.log):
        try:
            m = short[int(c["id"])]
            s, e = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError, IndexError):
            continue
        if any(p[0] is m for p in picks):
            continue
        s, e = max(m["ctx_start"], s), min(m["ctx_end"], e)
        if not 6 <= e - s <= 20:
            s, e = m["start"], m["end"]  # bad trim: keep the audience-based cut
        m["start"], m["end"] = s, e
        picks.append((m, c))
        if len(picks) >= n:
            break
    return picks


def run(job, p):
    require_ffmpeg()
    out_dir = config.OUTPUTS_DIR / job.id
    out_dir.mkdir(parents=True, exist_ok=True)
    work = config.WORK_DIR / job.id
    work.mkdir(parents=True, exist_ok=True)

    # 1. source
    vid, local, info = None, None, None
    url = (p.get("url") or "").strip()
    tw = twitch.parse_source(url) if url and not youtube.is_youtube(url) else None
    if url and youtube.is_youtube(url):
        if youtube.is_channel(url):
            job.stage("Finding the channel's newest live stream", 0.02)
            url = youtube.latest_stream(url)
        vid = youtube.video(url)
        duration, channel = vid["duration"], vid["user_name"]
        job.update(source_title=f"{channel + ': ' if channel else ''}{vid['title']}", vod_id=vid["id"],
                   channel=channel.lower())
        job.log(f"YouTube live replay {vid['id']}, {fmt_ts(duration)}")
    elif tw:
        kind, ident = tw
        if kind == "channel":
            if not twitch.has_api():
                raise RuntimeError("Finding a channel's newest stream needs TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET "
                                   "in .env (free at dev.twitch.tv). Or paste the replay's link instead.")
            job.stage(f"Finding {ident}'s newest replay", 0.02)
            vid = twitch.latest_vod(ident)
        elif twitch.has_api():
            vid = twitch.video(ident)
        else:
            i = twitch.info(twitch.vod_url(ident))
            vid = {"id": ident, "title": i["title"], "duration": i["duration"], "user_login": i["channel"],
                   "user_name": "", "url": twitch.vod_url(ident), "created_at": None}
        duration = vid["duration"]
        channel = vid.get("user_name") or vid.get("user_login") or ""
        job.update(source_title=f"{channel + ': ' if channel else ''}{vid['title']}", vod_id=vid["id"],
                   channel=(vid.get("user_login") or "").lower())
        job.log(f"Twitch replay {vid['id']}, {fmt_ts(duration)}")
    else:
        if p.get("url"):
            job.stage("Downloading video")
            local, title = clipper.download(p["url"], job)
        else:
            local, title = Path(p["upload_path"]), p.get("upload_name", "Uploaded stream")
        info = probe(local)
        duration, channel = info["duration"], ""
        job.update(source_title=title)

    # 2. audience signals (free, no tokens)
    clips = []
    yt = bool(vid and vid.get("platform") == "youtube")
    if vid and not yt and twitch.has_api() and vid.get("created_at"):
        job.stage("Getting the most-viewed viewer clips", 0.05)
        try:
            clips = twitch.top_clips(vid, log=job.log)
        except twitch.TwitchError as e:
            job.log(f"Viewer clips unavailable: {e}")
    chat = []
    if p.get("chat_path"):
        load = youtube.load_chat if youtube.is_chat_file(p["chat_path"]) else twitch.load_chat
        chat = load(p["chat_path"])
        job.log(f"Chat file: {len(chat):,} messages")
    elif yt:
        job.stage("Downloading the chat replay", 0.07)
        chat = youtube.load_chat(youtube.download_chat(vid, config.WORK_DIR / f"ytchat_{vid['id']}.live_chat.json",
                                                       log=job.log))
        job.log(f"Chat replay: {len(chat):,} messages")
    elif vid and twitch.chat_cli():
        job.stage("Downloading the chat replay", 0.07)
        try:
            chat = twitch.load_chat(twitch.download_chat(vid["id"], config.WORK_DIR / f"chat_{vid['id']}.json",
                                                         log=job.log))
            job.log(f"Chat replay: {len(chat):,} messages")
        except twitch.TwitchError as e:
            job.log(f"Chat replay unavailable: {e}")
    if not clips and not chat:
        raise RuntimeError(_no_signal(vid))

    job.stage("Scoring moments from chat and viewer clips (no AI)", 0.12)
    spikes = moments.chat_spikes(chat, duration) if chat else []
    if chat:
        low = min([sp["ratio"] for sp in spikes] or [3.0])
        job.log(f"Chat spikes: {len(spikes)} (busiest-chat moments, {low}x normal or more)")
    n = int(p["num_clips"])
    lead, tail = float(p.get("lead", 12)), float(p.get("tail", 2.5))
    short = moments.candidates(spikes, clips, duration, lead, tail, max_keep=min(30, max(3 * n, n + 6)))
    if not short:
        raise RuntimeError("Chat and viewer clips didn't point at any clear moments in this stream.")
    job.log(f"Shortlist: {len(short)} moments ("
            f"{sum(1 for m in short if m['spike'] and m['clip'])} where chat and viewer clips agree)")
    (out_dir / "moments.json").write_text(json.dumps(
        [{k: m[k] for k in ("start", "end", "score", "type", "sources")} for m in short], indent=1), "utf-8")

    # 3. listen to the shortlist only: transcript + loudness around each moment
    has_audio = info["has_audio"] if info else True
    for k, m in enumerate(short):
        job.stage(f"Listening to moment {k + 1}/{len(short)} at {fmt_ts(m['start'])}", 0.15 + 0.35 * k / len(short))
        cs = max(0.0, m["start"] - CTX)
        ce = min(duration, m["end"] + CTX) if duration else m["end"] + CTX
        m.update(ctx_start=cs, ctx_end=ce, summary=moments.chat_summary(m), loud=[],
                 transcript={"segments": []})
        if not has_audio:
            continue
        audio = _context_audio(vid, local, cs, ce, work, k, job)
        m["loud"] = offline.loudness_per_second(str(audio), work / f"loud_{k:02d}")
        tx = transcribe(str(audio), work / f"tx_{k:02d}.json", p.get("language") or None)
        m["transcript"] = _shift(tx, cs)
        _recentre(m)
        pts, note = _reaction(m)
        m["react_note"] = note
        m["score"] += pts + _tiebreak(m)
        job.log(f"  {fmt_ts(m['start'])}: " + ("skipped, the replay's audio is muted here" if note == "muted"
                                                else f"streamer reaction {pts:+.0f} ({note})" if note else "no audio"))

    # a muted clip has no sound at all, and a silent streamer isn't the reaction people want
    usable = [m for m in short if m.get("react_note") != "muted"]
    if not usable:
        raise RuntimeError("The replay's audio is muted at every moment the audience reacted to "
                           "(Twitch mutes copyrighted music in replays). Try another stream.")
    if len(usable) < len(short):
        job.log(f"Dropped {len(short) - len(usable)} moment(s) with muted audio")
    short = usable

    # 4. pick the final cuts
    short.sort(key=lambda m: -m["score"])
    picks = None
    if p.get("picker") == "ai" and config.ANTHROPIC_API_KEY:
        job.stage("Claude is judging the shortlist", 0.52)
        try:
            picks = _ask_claude(short, n, job)
        except Exception as e:  # noqa: BLE001
            from .jobs import Cancelled
            if isinstance(e, Cancelled):
                raise
            job.log(f"Claude step failed ({e}); using the audience ranking instead")
    if not picks:
        picks = [(m, None) for m in short[:n]]
    # the picks first, then the rest of the shortlist as reserves (used when a pick doesn't show the streamer)
    claude = {id(m): c for m, c in picks}
    queue = [m for m, _ in picks] + [m for m in short if id(m) not in claude]
    job.log(f"{len(picks)} clip(s) selected ({len(queue) - len(picks)} in reserve)")

    def prepare(m, k):
        """Snap the cut to words and get its video: (src, info, start, end, transcript) in src time."""
        m["start"], m["end"] = moments.snap_to_words(_words(m["transcript"], m["start"] - 1, m["end"] + 1),
                                                     m["start"], m["end"])
        if not vid:
            return local, info, m["start"], min(m["end"], info["duration"]), m["transcript"]
        sec_start = max(0.0, m["start"] - 0.5)
        src = twitch.download_section(vid["url"], sec_start, m["end"] + 0.5, work / f"cut_{k + 1:02d}", False, job)
        src_info = probe(src)
        return (src, src_info, m["start"] - sec_start, min(m["end"] - sec_start, src_info["duration"]),
                _shift(m["transcript"], -sec_start))

    # 5. get the first cuts' video and, for IRL streams, learn the streamer's face from them: the streamer
    # is the person in (nearly) every clip, so tracking follows them and never a passer-by
    ready = {}
    for k, m in enumerate(queue[:n + 1]):
        job.stage(f"Downloading clip {k + 1}/{min(len(queue), n + 1)}", 0.55 + 0.1 * k / (n + 1))
        ready[k] = prepare(m, k)
    ref = None
    out_w, out_h = config.ASPECTS[p["aspect"]]
    looks = [reframe.find_facecam(src, st, en, si["width"], si["height"], out_w / (out_h * 0.64))
             for src, si, st, en, _ in list(ready.values())[:3]]
    scene = None
    if p.get("layout") == "facecam":
        job.stage("Learning the streamer's face", 0.66)
        ref = reframe.streamer_ref([(src, st, en) for src, _, st, en, _ in ready.values()], log=job.log)
        if sum(1 for f in looks if f and f.get("irl")) >= min(2, len(looks)):
            scene = "irl"
        elif ref is not None:
            # a facecam box stays put for the whole stream; on a room or studio camera the streamer moves
            # around and shares the shot, so follow them with the wide camera and cut to whoever talks
            spots = [reframe.streamer_spot(src, st, en, ref) for src, _, st, en, _ in ready.values()]
            scene = reframe.scene_kind(spots)
            if scene == "camera":
                job.log("Room/studio camera (no facecam box): wide camera that follows the streamer and "
                        "cuts to whoever is talking")
        if scene == "facecam":
            ref = None  # gaming: the streamer may leave the facecam during gameplay; keep those moments

    # 6. render, swapping in a reserve when the streamer is barely on camera
    done, k = 0, 0
    while done < n and k < len(queue):
        m = queue[k]
        if k not in ready:
            job.stage(f"Downloading reserve clip {k + 1}", 0.7)
            ready[k] = prepare(m, k)
        src, src_info, start, end, tx = ready.pop(k)
        k += 1
        if ref is not None:
            seen = reframe.streamer_presence(src, start, end, ref)
            if seen < 0.45 and len(queue) - k >= n - done:
                job.log(f"Skipped the moment at {fmt_ts(m['start'])}: the streamer is on camera only {seen:.0%} of it")
                continue
        d = _describe(m, channel, vid["title"] if vid else "", "youtube" if yt else "twitch")
        c = claude.get(id(m))
        if c:
            d.update({x: c[x] for x in ("title", "hook", "reason", "description", "hashtags", "virality_score")
                      if c.get(x)})
            d["reason"] = f"{d['reason']} (Audience: {m['summary']}.)"
        i = done
        job.stage(f"Rendering clip {i + 1}/{n}: {d['title']}", 0.7 + 0.3 * i / n)
        name = f"clip_{i + 1:02d}"
        mp4 = out_dir / f"{name}.mp4"
        kind = m.get("type")
        emoji = p.get("ending_emoji", "word")
        fx = p.get("effects", "off")
        if fx == "edit" and kind == "hype":
            fx = "hype"  # hype moments get more punch-ins and shakes
        settings = dict(aspect=p["aspect"], mode=p["reframe"], caption_style=p["caption_style"],
                        caption_pos=p.get("caption_pos", "lower"), fx=fx, layout=p.get("layout", "full"),
                        jumpcuts=p.get("jumpcuts", False), music_choice=p.get("music", "none"),
                        music_volume=int(p.get("music_volume", 60)), ending_emoji=emoji, scene=scene,
                        title=d.get("title_box") if p.get("title_box", True) else None)
        report = {}
        out_dur = clipper.render_clip(str(src), src_info, start, end, str(mp4), tx if tx["segments"] else None,
                                      settings["aspect"], settings["mode"], settings["caption_style"],
                                      settings["caption_pos"], job, fx=fx, layout=settings["layout"],
                                      jumpcuts=settings["jumpcuts"], music_choice=settings["music_choice"],
                                      music_volume=settings["music_volume"], ending_emoji=emoji, streamer=ref,
                                      scene=scene, title=settings["title"], report=report)
        reedit.save_recipe(job.id, name, src, start, end, tx if tx["segments"] else None, settings, report,
                           streamer=ref)
        thumbnail(str(mp4), str(out_dir / f"{name}.jpg"), at=min(1.0, out_dur / 2))
        job.add_output({
            "file": f"/files/{job.id}/{name}.mp4", "thumb": f"/files/{job.id}/{name}.jpg",
            "title": d["title"], "start": m["start"], "end": m["end"],
            "range": f"{fmt_ts(m['start'])} - {fmt_ts(m['end'])}", "duration": round(out_dur, 1),
            "score": d["virality_score"], "hook": d["hook"], "reason": d["reason"],
            "description": d["description"], "hashtags": d["hashtags"],
            "reaction": kind, "audience": m["summary"],
            "source_link": _vod_link(vid["url"], m["start"], vid) if vid else "",
            "viewer_clip": (m.get("clip") or {}).get("url", ""), "review": "pending",
        })
        done += 1
    (out_dir / "clips.json").write_text(json.dumps(job.data["outputs"], indent=2), encoding="utf-8")
