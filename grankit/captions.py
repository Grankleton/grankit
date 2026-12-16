"""Animated burned-in captions, written as an ASS subtitle file for FFmpeg/libass."""
import re

from . import config

# Colors are &HBBGGRR (ASS order).
PRESETS = {
    "bold_yellow": dict(label="Bold (yellow highlight)", size=0.075, primary="&H00FFFFFF", highlight="&H0000E5FF",
                        outline="&H00000000", outline_w=0.006, shadow=0.003, bold=True, upper=True,
                        words=3, pop=True, box=False),
    "karaoke_green": dict(label="Karaoke (green highlight)", size=0.07, primary="&H00FFFFFF", highlight="&H0055FF3C",
                          outline="&H00000000", outline_w=0.006, shadow=0.0, bold=True, upper=True,
                          words=4, pop=False, box=False),
    "one_word": dict(label="One word at a time", size=0.095, primary="&H00FFFFFF", highlight="&H00FFFFFF",
                     outline="&H00000000", outline_w=0.007, shadow=0.004, bold=True, upper=True,
                     words=1, pop=True, box=False),
    "boxed": dict(label="White on black box", size=0.06, primary="&H00FFFFFF", highlight="&H0000E5FF",
                  outline="&H99000000", outline_w=0.012, shadow=0.0, bold=True, upper=False,
                  words=5, pop=False, box=True),
    "minimal": dict(label="Minimal", size=0.05, primary="&H00FFFFFF", highlight="&H00FFFFFF",
                    outline="&H00000000", outline_w=0.003, shadow=0.002, bold=False, upper=False,
                    words=7, pop=False, box=False),
    "edit_glow": dict(label="Edit style (words build up, key words glow green/red)", size=0.068, primary="&H00FFFFFF",
                      outline="&H00000000", outline_w=0.005, words=5),
    "kids_pop": dict(label="Kids pop (big, bouncy, rainbow)", size=0.11, primary="&H00FFFFFF", highlight="&H0000E5FF",
                     outline="&H00000000", outline_w=0.013, shadow=0.008, bold=True, upper=True,
                     words=2, pop=True, box=False, rainbow=True),
    "shorts_pop": dict(label="Shorts pop (1-2 big words, key words green)", size=0.112, outline_w=0.012, words=2),
    "none": dict(label="No captions"),
}


# bright colours for kids_pop, in ASS &HBBGGRR order: yellow, cyan, lime, pink, orange
RAINBOW = ["&H0000E5FF", "&H00FFE100", "&H003CFF5A", "&H00C84BFF", "&H00008CFF"]


def _esc(text):
    return text.replace("\\", "").replace("{", "(").replace("}", ")").replace("\n", " ")


def _t(sec):
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int(sec % 3600 // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _group(words, max_words):
    groups, cur = [], []
    for w in words:
        cur.append(w)
        ends_sentence = w["word"][-1:] in ".?!,;:"
        if len(cur) >= max_words or ends_sentence:
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    # split on long pauses too
    out = []
    for g in groups:
        part = [g[0]]
        for prev, w in zip(g, g[1:]):
            if w["start"] - prev["end"] > 0.8:
                out.append(part)
                part = []
            part.append(w)
        out.append(part)
    return out


GREEN, RED, YELLOW = "&H0040FF3C", "&H002828FF", "&H0000E1FF"   # ASS &HBBGGRR
_NEG = set("""no not never dont don't can't cant won't wont stop break broke broken throw kill dead die worst wrong
bad hate fail failed lose lost crazy insane destroy destroyed indestructible impossible danger dangerous scary
fight hit smash crash fake lie""".split())
_POS = set("""yes yeah okay ok strong win won best good great love amazing awesome perfect easy real true
nice cool beautiful legend goat""".split())
_STOP = set("""the a an and or but to of in on at for with is it's its was were be are i you he she they we
my your his her their our this that these those so just like um uh oh""".split())


def _emphasis(group):
    """Index of the word to colour in a caption group, and its colour."""
    best, best_i = 0.0, None
    for i, w in enumerate(group):
        c = re.sub(r"[^a-z']", "", w["word"].lower())
        if not c or c in _STOP:
            continue
        s = len(c) / 4 + (3 if c in _NEG or c in _POS else 0) + (1.5 if w["word"].endswith(("!", "?")) else 0)
        if s > best:
            best, best_i = s, i
    if best_i is None:
        return None, None
    c = re.sub(r"[^a-z']", "", group[best_i]["word"].lower())
    if c in _NEG or group[best_i]["word"].endswith(("?", "!")) and c not in _POS:
        return best_i, RED
    return best_i, (GREEN if c in _POS or best_i % 2 == 0 else YELLOW)


def _at(position):
    if isinstance(position, str) and position.startswith("at:"):
        try:
            return min(0.95, max(0.05, float(position[3:])))
        except ValueError:
            return None
    return None


def _build_edit(words, width, height, position, font, headlines=None):
    """Captions like viral edits: words appear one by one, the key word glows green/red/yellow."""
    p = PRESETS["edit_glow"]
    base = min(width, height)
    size = int(base * p["size"])
    marginv = {"lower": int(height * 0.25), "upper": int(height * 0.14)}.get(position, 0)
    align = {"lower": 2, "upper": 8}.get(position, 5)
    at = _at(position)  # "at:0.66": centred on that height (e.g. the seam of a stacked layout)
    side = int(width * 0.12)
    style_line = (f"{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,1,0,1,"
                  f"{max(2, int(base * p['outline_w']))},0,{align},{side},{side},{marginv},1")
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{style_line}", f"Style: Glow,{style_line}",
        f"Style: Head,{font},{int(base * 0.085)},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,"
        f"{max(2, int(base * 0.006))},{int(base * 0.004)},8,{side},{side},{int(height * 0.14)},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    for h in headlines or []:  # scene headlines go at the top so they never collide with the captions
        lines.append(f"Dialogue: 2,{_t(h['start'])},{_t(h['end'])},Head,,0,0,0,,{{\\fad(200,200)}}{_esc(h['text']).upper()}")
    hidden = "{\\1a&HFF&\\3a&HFF&}"
    # pin both layers to the same spot, otherwise libass pushes the glow layer out of the way
    pos_y = int(height * at) if at else {"lower": height - marginv, "upper": marginv}.get(position, height // 2)
    pin = f"{{\\an{align}\\pos({width // 2},{pos_y})}}"
    groups = _group(words, p["words"])
    for gi, g in enumerate(groups):
        emph, color = _emphasis(g)
        texts = [_esc(w["word"].upper()) for w in g]
        g_end = g[-1]["end"] + 0.15
        if gi + 1 < len(groups):  # never overlap the next phrase (both are pinned to the same spot)
            g_end = min(g_end, groups[gi + 1][0]["start"])
        for i, w in enumerate(g):
            st = w["start"]
            en = g[i + 1]["start"] if i + 1 < len(g) else g_end
            if en - st < 0.04:
                continue
            crisp, glow = [], []
            for j, t in enumerate(texts):
                if j > i:  # not spoken yet: keep its space so the line doesn't jump around
                    crisp.append(f"{hidden}{t}")
                    glow.append(f"{hidden}{t}")
                    continue
                new = "{\\blur6\\t(0,110,\\blur0.6)}" if j == i else "{\\blur0.6}"
                if j == emph:
                    crisp.append(f"{new}{{\\1a&H00&\\3a&H00&\\c{color}}}{t}{{\\c&HFFFFFF&}}")
                    glow.append(f"{{\\1c{color}\\1a&H30&\\3a&H50&\\3c{color}\\bord{int(size * 0.22)}"
                                f"\\blur{int(size * 0.3)}}}{t}")
                else:
                    crisp.append(f"{new}{{\\1a&H00&\\3a&H00&}}{t}")
                    glow.append(f"{hidden}{t}")
            if emph is not None and emph <= i:
                lines.append(f"Dialogue: 0,{_t(st)},{_t(en)},Glow,,0,0,0,,{pin}{' '.join(glow)}")
            lines.append(f"Dialogue: 1,{_t(st)},{_t(en)},Cap,,0,0,0,,{pin}{' '.join(crisp)}")
    return "\n".join(lines) + "\n"


LIME = "&H003CFF8C"  # #8CFF3C


def _short_groups(words, max_words=2):
    """1-2 words per caption, breaking at pauses and punctuation like hand-made Shorts captions."""
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or w["start"] - cur[-1]["end"] > 0.3
                    or cur[-1]["word"].rstrip().endswith((".", "!", "?", ","))
                    or len(" ".join(x["word"] for x in cur + [w])) > 16):
            groups.append(cur)
            cur = []
        cur.append(w)
    if cur:
        groups.append(cur)
    return groups


def _build_shorts(words, width, height, position):
    """Captions like hand-edited Shorts: 1-2 condensed words, white with a heavy outline, the key word
    lime green, each caption popping in."""
    p = PRESETS["shorts_pop"]
    base = min(width, height)
    size = int(base * p["size"])
    at = _at(position) or {"lower": 0.72, "upper": 0.2}.get(position, 0.5)
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "", "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,Anton,{size},&H00FFFFFF,&H000000FF,&H00000000,&H90000000,0,0,0,0,100,100,1,0,1,"
        f"{max(3, int(base * p['outline_w']))},{max(2, int(base * 0.005))},5,0,0,0,1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    pin = f"{{\\an5\\pos({width // 2},{int(height * at)})}}"
    groups = _short_groups(words, p["words"])
    for gi, g in enumerate(groups):
        st = g[0]["start"]
        en = g[-1]["end"] + 0.12
        if gi + 1 < len(groups):
            en = min(en, groups[gi + 1][0]["start"])
        if en - st < 0.06:
            continue
        emph, _ = _emphasis(g)
        strong = emph is not None and (re.sub(r"[^a-z']", "", g[emph]["word"].lower()) in _NEG | _POS
                                       or g[emph]["word"].endswith(("!", "?")) or len(g) == 1 and gi % 3 == 0)
        parts = []
        for j, w in enumerate(g):
            t = _esc(w["word"].upper().strip())
            parts.append(f"{{\\c{LIME}}}{t}{{\\c&HFFFFFF&}}" if strong and j == emph else t)
        pop = "{\\fscx70\\fscy70\\t(0,70,\\fscx108\\fscy108)\\t(70,140,\\fscx100\\fscy100)}"
        lines.append(f"Dialogue: 0,{_t(st)},{_t(en)},Cap,,0,0,0,,{pin}{pop}{' '.join(parts)}")
    return "\n".join(lines) + "\n"


# Swears and slurs are masked in captions (the audience is often kids). Whole-word checks, so "class" or
# "Niagara" are left alone; mishearings that come out as a slur are masked too.
_MASK = re.compile(r"^(fuck\w*|motherfuck\w*|shit\w*|bullshit|bitch\w*|nigg\w*|cunt\w*|fag\w*|retard\w*|"
                   r"whore\w*|slut\w*|pussy|pussies|dick|dicks|cock|cocks|ass|asshole\w*|dumbass|bastard\w*)$")


def bad_spans(words, pad=0.1):
    """(start, end) output times of swears and slurs, so the audio can be muted there. Generous, since
    Whisper's word timings can be a little short."""
    return [(max(0.0, w["start"] - pad), max(w["end"] + pad, w["start"] + 0.4)) for w in words
            if _MASK.match(re.sub(r"[^A-Za-z]", "", w.get("word", "")).lower() or "-")]


def censor(words):
    out = []
    for w in words:
        raw = w.get("word", "")
        core = re.sub(r"[^A-Za-z]", "", raw).lower()
        if core and _MASK.match(core):
            lead = re.match(r"^\W*", raw).group(0)
            tail = re.search(r"\W*$", raw).group(0)
            w = dict(w, word=lead + "*" * min(5, max(3, len(core))) + tail)
        out.append(w)
    return out



def build_ass(words, width, height, style="bold_yellow", position="lower", headlines=None, font=None,
              headline_align=8):
    """words: [{start, end, word}] in output-video time. headlines: [{start, end, text}] big title text."""
    words = censor(words)
    if style == "shorts_pop":
        return _build_shorts(words, width, height, position)
    if style == "edit_glow":
        return _build_edit(words, width, height, position, font or config.CAPTION_FONT, headlines)
    p = PRESETS.get(style) or PRESETS["bold_yellow"]
    font = font or config.CAPTION_FONT
    base = min(width, height)
    size = int(base * p.get("size", 0.07)) if style != "none" else 60
    marginv = {"lower": int(height * 0.22), "middle": int(height * 0.45), "upper": int(height * 0.12)}.get(position, int(height * 0.22))
    align = 8 if position == "upper" else 2
    if position == "middle":
        align, marginv = 5, 0
    if _at(position):
        align, marginv = 2, max(0, int(height * (1 - _at(position)) - size * 0.6))
    border_style = 3 if p.get("box") else 1
    lines = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{font},{size},{p.get('primary', '&H00FFFFFF')},&H000000FF,{p.get('outline', '&H00000000')},&H80000000,"
        f"{-1 if p.get('bold') else 0},0,0,0,100,100,0,0,{border_style},{max(1, int(base * p.get('outline_w', 0.005)))},"
        f"{int(base * p.get('shadow', 0))},{align},{int(width * 0.08)},{int(width * 0.08)},{marginv},1",
        f"Style: Head,{font},{int(base * 0.085)},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,"
        f"{max(2, int(base * 0.006))},{int(base * 0.004)},{headline_align},{int(width * 0.08)},{int(width * 0.08)},"
        f"{0 if headline_align == 5 else int(height * 0.14)},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    for h in headlines or []:
        txt = _esc(h["text"]).upper()
        lines.append(f"Dialogue: 1,{_t(h['start'])},{_t(h['end'])},Head,,0,0,0,,{{\\fad(200,200)}}{txt}")

    if style != "none" and words:
        upper = p.get("upper")
        hl = p.get("highlight")
        for gi, g in enumerate(_group(words, p.get("words", 3))):
            texts = [_esc(w["word"].upper() if upper else w["word"]) for w in g]
            if p.get("rainbow"):  # each group a new bright colour, current word scaled up, slight tilt
                hl = RAINBOW[gi % len(RAINBOW)]
            g_end = g[-1]["end"]
            for i, w in enumerate(g):
                st = w["start"]
                en = g[i + 1]["start"] if i + 1 < len(g) else g_end
                if en - st < 0.05:
                    continue
                parts = []
                for j, t in enumerate(texts):
                    if j == i and p.get("rainbow"):
                        parts.append(f"{{\\c{hl}\\fscx118\\fscy118}}{t}{{\\c{p['primary']}\\fscx100\\fscy100}}")
                    elif j == i and hl != p.get("primary"):
                        parts.append(f"{{\\c{hl}}}{t}{{\\c{p['primary']}}}")
                    else:
                        parts.append(t)
                pop = ""
                if p.get("rainbow") and i == 0:
                    tilt = (-4, 3, -2, 4)[gi % 4]
                    pop = (f"{{\\frz{tilt}\\fscx55\\fscy55\\t(0,80,\\fscx122\\fscy122)"
                           f"\\t(80,170,\\fscx96\\fscy96)\\t(170,230,\\fscx100\\fscy100)}}")
                elif p.get("rainbow"):
                    pop = f"{{\\frz{(-4, 3, -2, 4)[gi % 4]}}}"
                elif p.get("pop") and i == 0:
                    pop = "{\\fscx80\\fscy80\\t(0,90,\\fscx105\\fscy105)\\t(90,160,\\fscx100\\fscy100)}"
                lines.append(f"Dialogue: 0,{_t(st)},{_t(en)},Cap,,0,0,0,,{pop}{' '.join(parts)}")
    return "\n".join(lines) + "\n"
