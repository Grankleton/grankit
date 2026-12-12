""""Edit"-style effects for short videos, modelled on viral reaction edits:

- bright, warm colour grade
- a few punch-in zooms on the strongest moments (not constant motion)
- glow flashes and motion-blur "whips" at jump cuts
- a punchline ending: warm meme grade, slow push-in, one big emoji (💀 by default) and a boom
- music under everything, ducked while people talk (see music.py)

compose() returns the extra FFmpeg inputs and filter-graph parts to add to a render.
"""
import os
import random
import re

from . import config
from .media import ffmpeg

LEVELS = {
    "off": dict(label="Off"),
    "edit": dict(label="Edit style: warm grade, glow flashes, whip cuts, punchline ending", gap=3.5, amp=0.09,
                 shake_every=0, sfx_vol=0.35, grade=(1.18, 1.05, 0.03), progress=False),
    "hype": dict(label="Edit style + extra hype: more zooms, progress bar", gap=1.8, amp=0.11, shake_every=0,
                 sfx_vol=0.45, grade=(1.3, 1.07, 0.04), progress=True),
    # IRL clips get this automatically when effects are on: everything smooth, nothing choppy. The
    # camera work comes from the wide, speaker-following crop (reframe.follow_streamer).
    "irl": dict(label="IRL edit: louder audio, smooth wide camera that pans to whoever talks, warm grade",
                gap=99, amp=0, shake_every=0, sfx_vol=0.45, grade=(1.2, 1.05, 0.03), progress=True,
                loud=True, smooth=True),
}
ENDING_EMOJIS = {"auto": "Auto (matches the clip)", "💀": "💀 Skull", "😂": "😂 Laughing", "😱": "😱 Shocked",
                 "🤯": "🤯 Mind blown", "🔥": "🔥 Fire", "😭": "😭 Crying", "none": "No emoji"}
FPS = 30

STRONG = set("""amazing awesome insane crazy unbelievable incredible shocking secret never always worst best
biggest huge massive wow omg boom dangerous scary hilarious funny wild perfect epic giant tiny strong
indestructible impossible destroyed broke break""".split())



def _clean(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _ending_emoji(words, choice):
    if choice in ENDING_EMOJIS and choice != "auto":
        return None if choice == "none" else choice
    text = " ".join(_clean(w["word"]) for w in words)
    if re.search(r"\b(haha\w*|lol|laugh\w*|funny|hilarious|joke)\b", text):
        return "😂"
    if re.search(r"\b(omg|scary|scared|afraid|shock\w*)\b", text):
        return "😱"
    if re.search(r"\b(insane|crazy|mind|unbelievable|impossible)\b", text):
        return "🤯"
    return "💀"


# ------------------------------------------------------------------ planning

def ending_time(duration, level):
    """When the punchline ending starts (or None)."""
    if level not in LEVELS or level == "off" or duration < 6:
        return None
    return round(duration - min(2.6, max(1.6, duration * 0.12)), 2)


def plan(words, duration, level, cuts=(), seed=0):
    """Choose zoom hits and the punchline ending. words: [{start, end, word}] in output time."""
    cfg = LEVELS.get(level)
    if not cfg or level == "off":
        return {"pulses": [], "ending": None, "cuts": []}
    rnd = random.Random(seed)
    ending = round(duration - min(2.6, max(1.6, duration * 0.12)), 2) if duration >= 6 else None
    limit = (ending or duration) - 0.4
    words = [w for w in words if 0.4 <= w["start"] < limit]

    scored = []
    for i, w in enumerate(words):
        raw, c = w["word"], _clean(w["word"])
        s = 0.0
        if c in STRONG:
            s += 3
        if raw.endswith(("!", "?")):
            s += 1.5
        if re.search(r"\d", raw):
            s += 1
        if i == 0 or w["start"] - words[i - 1]["end"] > 0.35:
            s += 1
        if len(c) >= 7:
            s += 0.5
        if s >= 1:
            scored.append((s + rnd.random() * 0.3, w["start"]))
    picked = []
    for s, t in sorted(scored, reverse=True):
        near = 0.5
        if cfg.get("smooth"):
            break
        if all(abs(t - q[1]) >= cfg["gap"] for q in picked) and all(abs(t - c) > near for c in cuts):
            picked.append((s, t))
    picked.sort(key=lambda q: q[1])
    pulses = []
    for k, (s, t) in enumerate(picked):
        shake = bool(cfg["shake_every"]) and k % cfg["shake_every"] == cfg["shake_every"] - 1
        pulses.append({"t": round(t, 3), "amp": cfg["amp"] * (1.2 if s >= 3 else 1.0), "shake": shake})
    return {"pulses": pulses[:60], "ending": ending,
            "cuts": [c for c in cuts if 0.3 < c < (ending or duration) - 0.3][:60]}


# ------------------------------------------------------------------ assets

_SFX = {
    "bass": "aevalsrc='0.9*sin(2*PI*(50+140*exp(-t*28))*t)*exp(-t*8)':d=0.45:s=44100",
    "whoosh": "anoisesrc=d=0.4:c=pink:a=0.5:r=44100,bandpass=f=1800:w=1600,"
              "afade=t=in:d=0.15,afade=t=out:st=0.15:d=0.25",
    "boom": "aevalsrc='1.0*sin(2*PI*(38+160*exp(-t*14))*t)*exp(-t*2.6)':d=1.6:s=44100,lowpass=f=300",
}


def sfx_file(kind, log=None):
    d = config.DATA_DIR / "sfx"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{kind}_v2.wav"
    if not path.exists():
        ffmpeg(["-f", "lavfi", "-i", _SFX[kind], "-ac", "2", path], log)
    return path


def emoji_png(char, size, out_path):
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    font_path = next((p for p in ("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
                                  "/usr/share/fonts/noto/NotoColorEmoji.ttf",
                                  "/System/Library/Fonts/Apple Color Emoji.ttc",
                                  "C:/Windows/Fonts/seguiemj.ttf") if os.path.exists(p)), None)
    if not font_path:
        return None
    try:
        font = ImageFont.truetype(font_path, 109)  # Noto Color Emoji only has a 109px bitmap
    except OSError:
        font = ImageFont.truetype(font_path, 96)
    im = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((10, 10), char, font=font, embedded_color=True)
    box = im.getbbox()
    if not box:
        return None
    im = im.crop(box)
    im = im.resize((size, int(size * im.height / im.width)), Image.LANCZOS)
    # soft white glow behind it, like the meme edits
    pad = size // 6
    canvas = Image.new("RGBA", (im.width + 2 * pad, im.height + 2 * pad), (0, 0, 0, 0))
    glow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    glow.paste((255, 255, 240, 170), (pad, pad), im.split()[3])
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(pad / 2)))
    canvas.alpha_composite(im, (pad, pad))
    canvas.save(out_path)
    return out_path


# ------------------------------------------------------------------ filter graph

def _sum(terms):
    return "+".join(terms) if terms else "0"


def compose(words, duration, w, h, level, work_dir, video_in, audio_in, captions_vf, next_input,
            log=None, cuts=(), ending_emoji="auto", music=None):
    """Returns (extra_input_args, graph_parts, video_out_label, audio_map).

    video_in: a labelled pad such as "[base]". audio_in: a stream/label such as "0:a:0", or None.
    captions_vf: e.g. "ass='...'" or "". next_input: index the first extra input will get.
    cuts: output times of jump cuts. music: {"path", "volume" (0-1), "offset"} or None.
    """
    cfg = LEVELS.get(level) or LEVELS["off"]
    on = level in LEVELS and level != "off"
    p = plan(words, duration, level, cuts, seed=int(duration * 1000) % 9973)
    inputs, graph, idx = [], [], next_input
    sfx_events = []

    if not on:
        graph.append(f"{video_in}{captions_vf or 'null'}[vout]")
    else:
        work_dir.mkdir(parents=True, exist_ok=True)
        E, D = p["ending"], duration
        if log:
            log(f"Effects ({level}): {len(p['pulses'])} zoom hits, {len(p['cuts'])} whip cuts"
                + (f", punchline ending at {E:.1f}s" if E else ""))
        T = "(in/30)"
        z = ["1"]
        for q in p["pulses"]:
            # a smooth zoom accent: eases in and back out over 0.9 s (no snaps, no shakes)
            t0 = max(0.0, q["t"] - 0.15)
            z.append(f"{q['amp']:.3f}*0.5*(1-cos(2*PI*clip(({T}-{t0:.2f})/0.9,0,1)))")
            sfx_events.append((q["t"], "bass"))
        if E:  # slow, eased push-in for the punchline
            u = f"clip(({T}-{E})/{D - E:.2f},0,1)"
            z.append(f"{0.07 if cfg.get('smooth') else 0.14}*{u}*{u}*(3-2*{u})")
        sat, con, bri = cfg["grade"]
        ay = 0.4 if cfg.get("smooth") else 0.5  # IRL: zoom towards the face (upper part), not the middle
        chain = f"{video_in}fps={FPS},scale={w}:{h},setsar=1"
        if len(z) > 1:
            # sub-pixel zoom (perspective), so slow zooms glide instead of jittering like zoompan
            Z = f"({_sum(z)})"
            x0, y0 = f"W*0.5*(1-1/{Z})", f"H*{ay}*(1-1/{Z})"
            chain += (f",perspective=x0='{x0}':y0='{y0}':x1='{x0}+W/{Z}':y1='{y0}':x2='{x0}':y2='{y0}+H/{Z}'"
                      f":x3='{x0}+W/{Z}':y3='{y0}+H/{Z}':eval=frame")
        chain += (f",eq=saturation={sat}:contrast={con}:brightness={bri}:gamma=1.03,"
                  f"colortemperature=temperature=5600:mix=0.35")
        # glow flashes on cuts and zoom hits; motion-blur whip across each jump cut
        flash_t = sorted(set(p["cuts"]) | {q["t"] for q in p["pulses"]})
        if flash_t:
            en = "+".join(f"between(t,{t - 0.02:.2f},{t + 0.09:.2f})" for t in flash_t)
            chain += f",eq=brightness=0.22:contrast=0.88:saturation=1.2:enable='{en}'"
        if p["cuts"]:
            en = "+".join(f"between(t,{c - 0.05:.2f},{c + 0.06:.2f})" for c in p["cuts"])
            chain += f",avgblur=sizeX=2:sizeY={min(200, int(h * 0.05))}:enable='{en}'"
            sfx_events += [(max(0.0, c - 0.12), "whoosh") for c in p["cuts"]]
        if E:
            chain += (f",colortemperature=temperature=3000:mix=0.9:enable='gte(t,{E})',"
                      f"colorbalance=rm=0.12:gm=0.04:bm=-0.12:rh=0.08:bh=-0.1:enable='gte(t,{E})',"
                      f"eq=brightness=0.04:saturation=1.35:contrast=1.1:enable='gte(t,{E})'"
                      + ("" if cfg.get("smooth") else f",eq=brightness=0.3:contrast=0.85:enable='between(t,{E},{E + 0.1:.2f})'"))
            sfx_events.append((E, "boom"))
        if captions_vf:
            chain += "," + captions_vf
        cur = "[fx0]"
        graph.append(chain + cur)

        emoji = _ending_emoji(words, ending_emoji) if E else None
        png = emoji_png(emoji, int(min(w, h) * 0.3), work_dir / "ending_emoji.png") if emoji else None
        if png:
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{D:.2f}", "-i", str(png)]
            x = f"(W-w)/2+{int(w * 0.008)}*sin((t-{E})*5)"
            ey = 0.74 if cfg.get("smooth") else 0.52  # IRL: below the streamer's face, not over it
            y = f"H*{ey}-h/2+{int(h * 0.006)}*sin((t-{E})*3.3)"
            graph.append(f"{cur}[{idx}:v]overlay=x='{x}':y='{y}':enable='gte(t,{E + 0.05:.2f})'[fx1]")
            cur, idx = "[fx1]", idx + 1
        if cfg["progress"]:
            bar_h = max(8, int(h * 0.008))
            graph.append(f"{cur}drawbox=x=0:y=0:w='iw*t/{max(D, 0.1):.2f}':h={bar_h}:"
                         f"color=0xFFD400@0.95:t=fill[vout]")
        else:
            graph.append(f"{cur}null[vout]")

    # ---------------- audio: original sound + sound effects + ducked music
    loud = bool(on and cfg.get("loud") and audio_in)
    if not sfx_events and not music and not loud:
        return inputs, graph, "[vout]", audio_in
    mix = []
    if audio_in:
        boost = ""
        if loud:
            # even out quiet talking and loud yelling, then a volume punch on every zoom hit
            hits = "+".join(f"between(t,{q['t']:.2f},{q['t'] + 0.5:.2f})" for q in p["pulses"]) or "0"
            boost = f",dynaudnorm=f=150:g=11:p=0.9:m=10,volume='1.15+0.4*({hits})':eval=frame"
        graph.append(f"[{audio_in}]aresample=44100,aformat=channel_layouts=stereo{boost},asplit=2[amain][akey]")
        mix.append("[amain]")
    by_kind = {}
    for t, kind in sfx_events:
        by_kind.setdefault(kind, []).append(t)
    for kind, times in by_kind.items():
        inputs += ["-i", str(sfx_file(kind, log))]
        labels = [f"[s{kind}{i}]" for i in range(len(times))]
        vol = cfg.get("sfx_vol", 0.35) * (1.4 if kind == "boom" else 1.0)
        graph.append(f"[{idx}:a]volume={vol:.2f},asplit={len(times)}{''.join(labels)}" if len(times) > 1
                     else f"[{idx}:a]volume={vol:.2f}{labels[0]}")
        for lab, t in zip(labels, times):
            out = lab.replace("[s", "[d")
            graph.append(f"{lab}adelay={int(t * 1000)}:all=1{out}")
            mix.append(out)
        idx += 1
    if music:
        inputs += ["-stream_loop", "-1", "-ss", f"{music.get('offset', 0):.2f}", "-i", str(music["path"])]
        fade_out = max(0.0, duration - 1.2)
        m = (f"[{idx}:a]aresample=44100,aformat=channel_layouts=stereo,volume={music['volume']:.2f},"
             f"atrim=0:{duration:.2f},afade=t=in:d=0.4,afade=t=out:st={fade_out:.2f}:d=1.2")
        if audio_in:  # duck the music while people are talking
            graph.append(m + "[mus]")
            graph.append("[mus][akey]sidechaincompress=threshold=0.04:ratio=5:attack=20:release=400[mduck]")
        else:
            graph.append(m + "[mduck]")
        mix.append("[mduck]")
        idx += 1
    elif audio_in:
        graph.append("[akey]anullsink")
    final = "loudnorm=I=-11:TP=-1:LRA=9,aresample=44100," if loud else ""  # loud like a phone edit
    if len(mix) == 1:
        graph.append(f"{mix[0]}{final}alimiter=limit=0.95[aout]")
    else:
        graph.append(f"{''.join(mix)}amix=inputs={len(mix)}:duration=longest:normalize=0,"
                     f"{final}alimiter=limit=0.95[aout]")
    return inputs, graph, "[vout]", "[aout]"
