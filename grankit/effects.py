""""Edit"-style effects for short videos, modelled on viral reaction edits:

- bright, warm colour grade
- a few punch-in zooms on the strongest moments (not constant motion)
- glow flashes and motion-blur "whips" at jump cuts
- a punchline ending: warm meme grade, slow push-in, one of the last words said shown huge, and a boom
- music under everything, ducked while people talk (see music.py)

compose() returns the extra FFmpeg inputs and filter-graph parts to add to a render.
"""
import os
import random
import re
from pathlib import Path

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
    "irl": dict(label="IRL edit: louder audio, smooth wide camera that cuts to whoever talks, bright grade, "
                      "green glow on key words, white flash on cuts",
                gap=99, amp=0, shake_every=0, sfx_vol=0.45, grade=(1.32, 1.08, 0.05), progress=True,
                loud=True, smooth=True, shorts=True),
}
ENDING_EMOJIS = {"word": "Big word (one of the last words said)", "none": "Nothing",
                 "💀": "💀 Skull emoji", "😂": "😂 Laughing emoji", "😱": "😱 Shocked emoji", "🔥": "🔥 Fire emoji"}
# words worth shouting at the end, and words never worth it
_PUNCH = set("""no nah bro bruh yo what wait stop run go wow god yes why crazy insane what's huh dude
chat bye help oh ayo fire wild lit goat w l""".split())
_STOP = set("""the a an and or but so to of in on at for with is are was were be been it its it's i i'm im
you you're your he she they we me my our this that there their them his her just like um uh gonna
wanna yeah okay ok do does did have has had not don't can can't will would could should get got
might must may really know think thought going want need see saw said say says make made take took here then
than when where who how all some any one two also still even very much more most out up down off over about
from into been being because cause gotta lemme let let's""".split())
# never shown big (the audience is often kids): swears, slurs-adjacent and crude words
_BLOCK = re.compile(r"(fuck|shit|bitch|damn|hell|ass|dick|pussy|cock|cunt|nigg|fag|retard|whore|slut|bastard|"
                    r"piss|crap|sex|porn|kill|die|dead|gun)")
FPS = 30

STRONG = set("""amazing awesome insane crazy unbelievable incredible shocking secret never always worst best
biggest huge massive wow omg boom dangerous scary hilarious funny wild perfect epic giant tiny strong
indestructible impossible destroyed broke break""".split())



def _clean(word):
    return re.sub(r"[^a-z0-9']", "", word.lower())


def _ending_emoji(words, choice):
    """An emoji, or None (choice "word"/"auto" means a big word instead; see ending_word)."""
    return choice if choice in ENDING_EMOJIS and choice not in ("word", "none") else None


def ending_word(words, ending):
    """The word to show big at the punchline: a punchy one from the last few seconds said, or None."""
    best, best_s = None, 0.0
    for w in words:
        if not ending - 4.0 <= w["start"] <= ending + 2.5:
            continue
        raw = w["word"].strip()
        c = _clean(raw)
        if not c or c in _STOP or _BLOCK.search(c) or not re.fullmatch(r"[a-z0-9'$%]+", c):
            continue  # skip filler, and scripts the title font may not have
        sc = 1.0 + (3 if c in STRONG else 0) + (2.5 if c in _PUNCH else 0) + (1.5 if raw.endswith(("!", "?")) else 0)
        sc += min(1.5, len(c) / 4) + (w["start"] - (ending - 4.0)) / 4  # longer and later is better
        if sc > best_s:
            best, best_s = (c.upper() + ("?" if raw.endswith("?") else "!" if raw.endswith("!") else "")), sc
    return best


def _title_font(size):
    from PIL import ImageFont
    for path in (str(Path(__file__).resolve().parent / "fonts" / "Anton-Regular.ttf"), "C:/Windows/Fonts/impact.ttf", "/System/Library/Fonts/Supplemental/Impact.ttf",
                 "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf", "/usr/share/fonts/truetype/anton/Anton-Regular.ttf",
                 "C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size)


def word_frames(text, w, h, out_dir, fps=30):
    """A short 'pop' animation of the big word as PNG frames on a fixed transparent canvas.

    Yellow, thick black outline, a soft shadow and slightly see-through, so the streamer still shows
    behind it. Returns (pattern, canvas_w, canvas_h) or None.
    """
    from PIL import Image, ImageDraw, ImageFilter
    out_dir.mkdir(parents=True, exist_ok=True)
    size = int(h * 0.17)
    font = _title_font(size)
    while size > 20:
        box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font, stroke_width=size // 9)
        if box[2] - box[0] <= w * 0.7:
            break
        size = int(size * 0.92)
        font = _title_font(size)
    stroke = max(4, size // 9)
    box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font, stroke_width=stroke)
    tw, th = box[2] - box[0], box[3] - box[1]
    pad = size // 4
    base = Image.new("RGBA", (tw + 2 * pad, th + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("RGBA", base.size, (0, 0, 0, 0))
    ImageDraw.Draw(shadow).text((pad - box[0] + size // 18, pad - box[1] + size // 14), text, font=font,
                                fill=(0, 0, 0, 160), stroke_width=stroke, stroke_fill=(0, 0, 0, 160))
    base = Image.alpha_composite(base, shadow.filter(ImageFilter.GaussianBlur(size / 14)))
    ImageDraw.Draw(base).text((pad - box[0], pad - box[1]), text, font=font, fill=(255, 225, 60, 255),
                              stroke_width=stroke, stroke_fill=(10, 10, 10, 255))
    cw, ch = int(base.width * 1.45) // 2 * 2, int(base.height * 1.45) // 2 * 2
    # overshoot pop: big and faint -> slightly small -> settle; then a gentle hold
    scales = [1.45, 1.3, 1.16, 1.05, 0.97, 0.94, 0.96, 0.99, 1.0]
    alphas = [0.35, 0.6, 0.8, 0.9, 0.9, 0.9, 0.9, 0.9, 0.9]
    for i, (sc, al) in enumerate(zip(scales, alphas)):
        im = base.resize((max(1, int(base.width * sc)), max(1, int(base.height * sc))), Image.LANCZOS)
        a = im.split()[3].point(lambda v, al=al: int(v * al))
        im.putalpha(a)
        canvas = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        canvas.alpha_composite(im, ((cw - im.width) // 2, (ch - im.height) // 2))
        canvas.save(out_dir / f"word_{i:03d}.png")
    return str(out_dir / "word_%03d.png"), cw, ch


def glow_times(words, ending, avoid=(), gap=3.2):
    """Key words that get a green glow and a soft zoom (Shorts style): strong, punchy or shouted words,
    at least `gap` seconds apart and clear of camera cuts and the ending."""
    limit = (ending or 1e9) - 0.8
    scored = []
    for i, w in enumerate(words):
        raw, c = w["word"].strip(), _clean(w["word"])
        if not c or c in _STOP or not 0.5 <= w["start"] < limit:
            continue
        sc = (3 if c in STRONG else 0) + (2 if c in _PUNCH else 0) + (1.5 if raw.endswith(("!", "?")) else 0)
        if sc >= 1.5:
            scored.append((sc + len(c) / 10, w["start"]))
    picked = []
    for sc, t in sorted(scored, reverse=True):
        if all(abs(t - q) >= gap for q in picked) and all(abs(t - c) > 0.7 for c in avoid):
            picked.append(t)
    return sorted(picked)[:6]


def shorts_word_frames(text, w, h, out_dir, fps=30):
    """The ending word, Shorts style: *WORD* in italic lime green with a glow, typed on letter by letter."""
    from PIL import Image, ImageDraw, ImageFilter
    out_dir.mkdir(parents=True, exist_ok=True)
    text = f"*{text}*"
    size = int(h * 0.075)
    font = _title_font(size)
    while size > 20:
        box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font)
        if box[2] - box[0] <= w * 0.72:
            break
        size = int(size * 0.92)
        font = _title_font(size)
    box = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    pad = size
    cw, ch = (tw + 2 * pad) // 2 * 2, (th + 2 * pad) // 2 * 2
    shear = 0.2
    n = max(2, len(text))
    frames = int(fps * 0.4)  # typed on over 0.4 s
    for i in range(frames + 1):
        k = max(1, round(n * i / frames))
        part = text[:k]
        layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        glow = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        xy = (pad - box[0], pad - box[1])
        ImageDraw.Draw(glow).text(xy, part, font=font, fill=(120, 255, 60, 255))
        glow = glow.filter(ImageFilter.GaussianBlur(size / 5))
        ImageDraw.Draw(layer).text(xy, part, font=font, fill=(150, 255, 70, 255),
                                   stroke_width=max(2, size // 22), stroke_fill=(10, 40, 0, 255))
        im = Image.alpha_composite(glow, layer)
        im = Image.alpha_composite(im, layer)
        im = im.transform(im.size, Image.AFFINE, (1, shear, -shear * ch / 2, 0, 1, 0), Image.BICUBIC)
        im.save(out_dir / f"word_{i:03d}.png")
    return str(out_dir / "word_%03d.png"), cw, ch


def title_png(text, w, h, out_path):
    """A white rounded box with the clip's title in black, for the top of the video (Shorts style)."""
    from PIL import Image, ImageDraw
    text = re.sub(r"[^\u0000-\uFFFF]", "", text)  # no colour emoji in the font
    text = re.sub(r"\s+", " ", text).strip(" -|")
    if not text:
        return None
    size = int(w * 0.05)
    font = None
    for path in ("C:/Windows/Fonts/arialbd.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
                 "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        if os.path.exists(path):
            from PIL import ImageFont
            font = ImageFont.truetype(path, size)
            break
    if font is None:
        from PIL import ImageFont
        font = ImageFont.load_default(size)
    d = ImageDraw.Draw(Image.new("L", (1, 1)))
    max_w = w * 0.8
    lines, cur = [], ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if d.textlength(trial, font=font) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    if len(lines) > 3:
        lines = lines[:3]
        lines[-1] = lines[-1].rstrip(".,") + "…"
    lh = int(size * 1.25)
    tw = int(max(d.textlength(l, font=font) for l in lines))
    px, py = int(size * 0.6), int(size * 0.4)
    bw, bh = tw + 2 * px, lh * len(lines) + 2 * py
    im = Image.new("RGBA", (bw + 8, bh + 8), (0, 0, 0, 0))
    dr = ImageDraw.Draw(im)
    dr.rounded_rectangle((4, 6, bw + 4, bh + 6), radius=int(size * 0.45), fill=(0, 0, 0, 70))
    dr.rounded_rectangle((2, 2, bw + 2, bh + 2), radius=int(size * 0.45), fill=(255, 255, 255, 255))
    for i, l in enumerate(lines):
        lw = d.textlength(l, font=font)
        dr.text((2 + (bw - lw) / 2, 2 + py + i * lh), l, font=font, fill=(15, 15, 15, 255))
    im.save(out_path)
    return out_path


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
            log=None, cuts=(), ending_emoji="auto", music=None, cam_cuts=(), title=None, ending_text=None,
            report=None):
    """Returns (extra_input_args, graph_parts, video_out_label, audio_map).

    video_in: a labelled pad such as "[base]". audio_in: a stream/label such as "0:a:0", or None.
    captions_vf: e.g. "ass='...'" or "". next_input: index the first extra input will get.
    cuts: output times of jump cuts. music: {"path", "volume" (0-1), "offset"} or None.
    cam_cuts: output times where the camera cuts to another speaker (white flash in Shorts style).
    title: text for a white title box at the top (Shorts style), or None.
    ending_text: your own ending word (overrides the automatic pick; "" for no word). report: a dict that
    gets the ending word actually used.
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
        shorts = bool(cfg.get("shorts"))
        glows = glow_times(words, E, avoid=cam_cuts) if shorts else []
        cam_cuts = [c for c in cam_cuts if 0.2 < c < (E or D) - 0.2] if shorts else []
        for t in glows:  # soft zoom with each green glow
            t0 = max(0.0, t - 0.1)
            z.append(f"0.07*0.5*(1-cos(2*PI*clip(({T}-{t0:.2f})/0.8,0,1)))")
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
        if shorts:
            chain += (f",eq=saturation={sat}:contrast={con}:brightness={bri}:gamma=1.08,"
                      f"colortemperature=temperature=6000:mix=0.15")
        else:
            chain += (f",eq=saturation={sat}:contrast={con}:brightness={bri}:gamma=1.03,"
                      f"colortemperature=temperature=5600:mix=0.35")
        if glows:
            # green glow on key words: eases in and out over ~0.6 s (Shorts style)
            g = "+".join(f"0.5*(1-cos(2*PI*clip((t-{t - 0.08:.2f})/0.6,0,1)))" for t in glows)
            chain += (f",eq=gamma_g='1+0.55*({g})':gamma_r='1-0.12*({g})':gamma_b='1-0.3*({g})':"
                      f"brightness='0.1*({g})':saturation='1+0.35*({g})':eval=frame")
            sfx_events += [(max(0.0, t - 0.05), "bass") for t in glows]
            if log:
                log(f"Green glow on {len(glows)} key word(s)")
        if cam_cuts:
            # a quick white flash that fades out on every cut to another speaker
            f = "+".join(f"between(t,{c - 0.03:.2f},{c + 0.25:.2f})*clip(1-(t-{c:.2f})/0.25,0,1)" for c in cam_cuts)
            chain += f",eq=brightness='0.55*({f})':contrast='1-0.3*({f})':eval=frame"
            sfx_events += [(max(0.0, c - 0.15), "whoosh") for c in cam_cuts]
        # glow flashes on cuts and zoom hits; motion-blur whip across each jump cut
        flash_t = sorted(set(p["cuts"]) | {q["t"] for q in p["pulses"]})
        if flash_t:
            en = "+".join(f"between(t,{t - 0.02:.2f},{t + 0.09:.2f})" for t in flash_t)
            chain += f",eq=brightness=0.22:contrast=0.88:saturation=1.2:enable='{en}'"
        if p["cuts"]:
            en = "+".join(f"between(t,{c - 0.05:.2f},{c + 0.06:.2f})" for c in p["cuts"])
            chain += f",avgblur=sizeX=2:sizeY={min(200, int(h * 0.05))}:enable='{en}'"
            sfx_events += [(max(0.0, c - 0.12), "whoosh") for c in p["cuts"]]
        if E and shorts:
            chain += (f",eq=saturation=0.55:brightness=-0.07:contrast=1.05:enable='gte(t,{E})',"
                      f"vignette=angle=PI/4:enable='gte(t,{E})'")
            sfx_events.append((E, "boom"))
        elif E:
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
        word = ending_word(words, E) if E and ending_emoji in ("word", "auto") else None
        if E and ending_text is not None and ending_emoji in ("word", "auto"):
            t = re.sub(r"\s+", " ", ending_text).strip().upper()[:24]
            word = t if t and not _BLOCK.search(re.sub(r"[^a-z]", "", t.lower())) else None
        if report is not None:
            report["ending_word"] = word or ""
        if word and shorts:
            frames = shorts_word_frames(word.rstrip("!?"), w, h, work_dir / "ending_word", FPS)
        else:
            frames = word_frames(word, w, h, work_dir / "ending_word", FPS) if word else None
        png = emoji_png(emoji, int(min(w, h) * 0.3), work_dir / "ending_emoji.png") if emoji else None
        if frames:
            # the big word pops in at the punchline, below the streamer's face, and holds to the end
            if log:
                log(f"Punchline word: {word}")
            inputs += ["-framerate", str(FPS), "-i", frames[0]]
            ey = 0.7 if cfg.get("smooth") else 0.62
            graph.append(f"[{idx}:v]format=rgba,tpad=stop_mode=clone:stop_duration={D:.2f},"
                         f"setpts=PTS+{E:.2f}/TB[word]")
            graph.append(f"{cur}[word]overlay=x='(W-w)/2':y='H*{ey}-h/2':eof_action=pass:"
                         f"enable='gte(t,{E:.2f})'[fx1]")
            cur, idx = "[fx1]", idx + 1
        elif png:
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{D:.2f}", "-i", str(png)]
            x = f"(W-w)/2+{int(w * 0.008)}*sin((t-{E})*5)"
            ey = 0.74 if cfg.get("smooth") else 0.52  # IRL: below the streamer's face, not over it
            y = f"H*{ey}-h/2+{int(h * 0.006)}*sin((t-{E})*3.3)"
            graph.append(f"{cur}[{idx}:v]overlay=x='{x}':y='{y}':enable='gte(t,{E + 0.05:.2f})'[fx1]")
            cur, idx = "[fx1]", idx + 1
        tpng = title_png(title, w, h, work_dir / "title.png") if (title and shorts) else None
        if tpng:
            inputs += ["-loop", "1", "-framerate", str(FPS), "-t", f"{D:.2f}", "-i", str(tpng)]
            graph.append(f"{cur}[{idx}:v]overlay=x='(W-w)/2':y='H*0.055':shortest=0:eof_action=pass[fxt]")
            cur, idx = "[fxt]", idx + 1
            if log:
                log(f"Title box: {title}")
        if cfg["progress"]:
            bar_h = max(8, int(h * 0.008))
            graph.append(f"{cur}drawbox=x=0:y=0:w='iw*t/{max(D, 0.1):.2f}':h={bar_h}:"
                         f"color=0xFFD400@0.95:t=fill[vout]")
        else:
            graph.append(f"{cur}null[vout]")

    # ---------------- audio: original sound + sound effects + ducked music
    loud = bool(on and cfg.get("loud") and audio_in)
    if not sfx_events and not music and not loud:
        return inputs, graph, "[vout]", (audio_in if not audio_in or ":" in audio_in else f"[{audio_in}]")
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
