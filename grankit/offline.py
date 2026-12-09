"""Free mode: everything that normally asks Claude, done on this computer with simple heuristics.

- pick_highlights(): scores every possible clip in the transcript by audio energy, speaking pace,
  hook phrasing, emotional words, sentence completeness and topic match.
- script_from_text(): turns a script the user wrote into scenes for the generator.
"""
import math
import re
import wave
from collections import Counter

from .llm import snap_to_words
from .media import ffmpeg

STOPWORDS = set("""
a about above after again against all also am an and any are aren't as at be because been before being
below between both but by can can't cannot could couldn't did didn't do does doesn't doing don't down
during each even ever every few for from further get gets getting go goes going gonna got had hadn't has
hasn't have haven't having he he'd he'll he's her here here's hers herself him himself his how how's i
i'd i'll i'm i've if in into is isn't it it's its itself just know let let's like lot make many me more
most much must my myself no nor not now of off oh ok okay on once one only or other ought our ours
ourselves out over own really right said same say says see she she'd she'll she's should shouldn't so
some something still such take than that that's the their theirs them themselves then there there's
these they they'd they'll they're they've thing things think this those though through to too um uh
under until up us very want wanna was wasn't way we we'd we'll we're we've well were weren't what
what's when when's where where's which while who who's whom why why's will with won't would wouldn't
yeah yes you you'd you'll you're you've your yours yourself yourselves going actually basically kind
sort mean maybe gonna gotta stuff anything everything nothing someone somebody people time
good great nice better little pretty first last next back around guys feel looks look
""".split())

FILLERS = {"um", "uh", "erm", "hmm", "like", "basically", "literally", "actually", "so", "yeah"}
LEAD_FILLERS = {"so", "and", "um", "uh", "like", "yeah", "but", "okay", "ok", "well", "anyway", "right"}

HOOK_PHRASES = [
    "here's", "here is", "the secret", "the truth", "the problem", "the reason", "the biggest", "the best",
    "the worst", "the number one", "nobody", "no one", "everyone", "most people", "what if", "imagine",
    "listen", "stop", "never", "always", "i never", "i was", "let me tell you", "the thing is", "did you know",
    "you need", "you have to", "you should", "you won't", "how to", "why you", "this is why", "the craziest",
    "i can't believe", "true story", "the moment", "the mistake", "don't",
]
STRONG_WORDS = set("""
amazing awesome insane crazy unbelievable incredible shocking secret secrets truth lie lies mistake mistakes
never always worst best biggest hate love money rich broke million millions billion dangerous scary
afraid fear died death dead kill killed fight fired quit failed failure success successful huge massive
wrong stupid genius ridiculous wild hilarious funny laugh laughing cried crying angry mad shocked surprised
honestly seriously literally absolutely problem free hack trick proof disaster wow
""".split())


def _tokens(text):
    return re.findall(r"[a-z0-9']+", text.lower())


def _keywords(text, doc_freq=None, n=3):
    words = [w for w in _tokens(text) if len(w) > 3 and w not in STOPWORDS and not w.isdigit()]
    if not words:
        return []
    tf = Counter(words)
    if doc_freq:
        score = {w: c * math.log(1 + doc_freq["__total__"] / (1 + doc_freq.get(w, 0))) for w, c in tf.items()}
    else:
        score = dict(tf)
    return [w for w, _ in sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))[:n]]


def _first_sentence(text):
    m = re.match(r"(.+?[.!?])(\s|$)", text.strip())
    return (m.group(1) if m else text).strip()


def _clean_lead(text):
    words = text.split()
    while words and words[0].lower().strip(",.") in LEAD_FILLERS:
        words.pop(0)
    out = " ".join(words)
    return out[:1].upper() + out[1:] if out else text


def _shorten(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(",;:- ") + "…"


def _zscores(values):
    if not values:
        return []
    mean = sum(values) / len(values)
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values)) or 1.0
    return [(v - mean) / sd for v in values]


# --------------------------------------------------------------------------- audio energy

def loudness_per_second(src, work_dir, log=None):
    """RMS loudness for each second of the video's audio (list of floats), or [] if unavailable."""
    work_dir.mkdir(parents=True, exist_ok=True)
    wav = work_dir / "energy.wav"
    try:
        ffmpeg(["-i", src, "-vn", "-ac", "1", "-ar", "4000", "-c:a", "pcm_s16le", wav], log)
        import numpy as np
        out = []
        with wave.open(str(wav), "rb") as w:
            rate = w.getframerate()
            while True:
                data = w.readframes(rate * 60)  # a minute at a time keeps memory small
                if not data:
                    break
                a = np.frombuffer(data, dtype=np.int16).astype(np.float32)
                for i in range(0, len(a), rate):
                    chunk = a[i:i + rate]
                    out.append(float(np.sqrt(np.mean(chunk * chunk))) if len(chunk) else 0.0)
        return out
    except Exception as e:  # noqa: BLE001
        from .jobs import Cancelled
        if isinstance(e, Cancelled):
            raise
        if log:
            log(f"Couldn't measure loudness ({e}); scoring on the transcript only")
        return []
    finally:
        wav.unlink(missing_ok=True)


# --------------------------------------------------------------------------- clip picking

def _candidates(segments, min_len, max_len, range_start, range_end):
    target = (min_len + max_len) / 2
    out = []
    for i, first in enumerate(segments):
        if first["start"] < range_start or first["start"] >= range_end:
            continue
        best = None
        for j in range(i, len(segments)):
            last = segments[j]
            if last["end"] > range_end + 1:
                break
            dur = last["end"] - first["start"]
            if dur > max_len and j > i:
                break
            if dur >= min_len or (j == i and dur > max_len):
                complete = last["text"].rstrip().endswith((".", "!", "?"))
                rank = (0 if complete else 1, abs(dur - target))
                if best is None or rank < best[0]:
                    best = (rank, j)
        if best is not None:
            out.append((i, best[1]))
    return out


def pick_highlights(transcript, num_clips, min_len, max_len, topic="", range_start=0.0, range_end=None,
                    loudness=None, log=None):
    segments = [s for s in transcript["segments"] if s["text"].strip()]
    if not segments:
        raise RuntimeError("No speech was detected, so there is nothing to score. Use manual time ranges.")
    range_end = range_end if range_end is not None else segments[-1]["end"]
    cands = _candidates(segments, min_len, max_len, range_start, range_end)
    if not cands:
        raise RuntimeError("No stretch of speech fits that clip length. Try a wider min/max length or search range.")
    if log:
        log(f"Scoring {len(cands)} possible clips on this computer (free mode)")

    doc_freq = Counter()
    for s in segments:
        doc_freq.update(set(_tokens(s["text"])))
    doc_freq["__total__"] = len(segments)
    topic_words = [w for w in _tokens(topic) if w not in STOPWORDS and len(w) > 2]
    loud = loudness or []
    loud_mean = (sum(loud) / len(loud)) if loud else 0

    feats = []
    for i, j in cands:
        segs = segments[i:j + 1]
        start, end = segs[0]["start"], segs[-1]["end"]
        dur = max(1.0, end - start)
        text = " ".join(s["text"].strip() for s in segs)
        toks = _tokens(text)
        n = max(1, len(toks))
        opener = _first_sentence(segs[0]["text"]).lower()
        f = {
            "i": i, "j": j, "start": start, "end": end, "text": text,
            "rate": len(toks) / dur,
            "energy": (sum(loud[int(start):int(end) + 1]) / max(1, len(loud[int(start):int(end) + 1]))
                       if loud else 0.0),
            "hook": (1.0 if "?" in opener else 0) + (1.0 if any(opener.startswith(h) or f" {h}" in opener[:60]
                                                                 for h in HOOK_PHRASES) else 0)
                    + (0.5 if re.search(r"\d", opener) else 0) + (0.3 if re.search(r"\byou\b", opener) else 0),
            "emotion": (sum(t in STRONG_WORDS for t in toks) + 2 * text.count("!")
                        + 3 * len(re.findall(r"\b(ha){2,}|\[laugh", text.lower()))) / n * 100,
            "complete": (1.0 if text.rstrip().endswith((".", "!", "?")) else 0)
                        + (0.5 if i == 0 or segments[i - 1]["text"].rstrip().endswith((".", "!", "?")) else 0),
            "filler": sum(t in FILLERS for t in toks) / n,
            "topic": sum(any(t.startswith(w[:5]) for t in toks) for w in topic_words),
        }
        feats.append(f)

    if topic_words and any(f["topic"] for f in feats):
        feats = [f for f in feats if f["topic"]]
    elif topic_words and log:
        log(f"Nothing mentions '{topic}'; picking the best moments overall instead")

    z_rate = _zscores([f["rate"] for f in feats])
    z_energy = _zscores([f["energy"] for f in feats]) if loud else [0.0] * len(feats)
    z_emotion = _zscores([f["emotion"] for f in feats])
    for f, zr, ze, zm in zip(feats, z_rate, z_energy, z_emotion):
        f["zr"], f["ze"], f["zm"] = zr, ze, zm
        f["raw"] = (1.0 * ze + 0.6 * max(-1.5, min(zr, 2.0)) + 1.1 * f["hook"] + 0.7 * zm
                    + 0.6 * f["complete"] - 6.0 * f["filler"] + 1.5 * min(f["topic"], 3))
    z_raw = _zscores([f["raw"] for f in feats])
    for f, z in zip(feats, z_raw):
        f["score"] = int(max(5, min(97, round(58 + 11 * z))))

    clips = []
    for f in sorted(feats, key=lambda f: -f["raw"]):
        start, end = snap_to_words(segments, f["start"], f["end"], min_len, max_len)
        if end - start < 3 or any(start < c["end"] and end > c["start"] for c in clips):
            continue
        clips.append(_describe(f, start, end, doc_freq, loud_mean))
        if len(clips) >= num_clips:
            break
    return sorted(clips, key=lambda c: -c["virality_score"])


def _describe(f, start, end, doc_freq, loud_mean):
    opener = _clean_lead(_first_sentence(f["text"]))
    reasons = []
    if f["ze"] > 0.8:
        reasons.append("louder, more energetic than most of the video")
    if f["zr"] > 0.8:
        reasons.append("fast, punchy delivery")
    if f["hook"] >= 1:
        reasons.append("opens with a hook" + (" (a question)" if "?" in opener else ""))
    if f["zm"] > 0.8:
        reasons.append("emotional / strong language")
    if f["complete"] >= 1.5:
        reasons.append("a complete, self-contained thought")
    if f["topic"]:
        reasons.append("matches your topic")
    if f["filler"] < 0.02:
        reasons.append("little filler")
    kws = _keywords(f["text"], doc_freq, n=4)
    sentences = re.findall(r"[^.!?]+[.!?]", f["text"]) or [f["text"]]
    return {
        "start": start, "end": end, "virality_score": f["score"],
        "title": _shorten(opener.rstrip(".!") if len(opener) > 12 else _clean_lead(f["text"]), 60),
        "hook": _shorten(opener, 140),
        "reason": ("Picked on this computer (free mode): " + ", ".join(reasons) + ".") if reasons
                  else "Picked on this computer (free mode): best overall balance of energy, pace and clarity.",
        "description": _shorten(_clean_lead(" ".join(s.strip() for s in sentences[:2])), 180),
        "hashtags": ["#" + k for k in kws[:3]] + ["#shorts"],
    }


# --------------------------------------------------------------------------- generation from your own script

STYLE_PALETTES = {
    "cinematic": ["#0f1115", "#2a2f3a", "#e0a84a", "#ffffff"],
    "minimal": ["#f4efe9", "#d9e4ec", "#e8a5a5", "#222222"],
    "neon": ["#0b0221", "#2a0a4a", "#ff2fd6", "#ffffff"],
    "bold_pop": ["#ffcc00", "#ff3b30", "#0057ff", "#111111"],
    "vintage": ["#3b2f2a", "#8a6a4f", "#e8c9a0", "#fff6e5"],
    "documentary": ["#1c2321", "#4b5a52", "#c9b78f", "#ffffff"],
    "kids": ["#5ec8ff", "#ffe066", "#ff7eb6", "#1b1b1b"],
}


def script_from_text(text, style="cinematic", words_per_scene=18):
    """Your script -> {"title", "description", "hashtags", "palette", "scenes": [...]}.

    Format (all optional): a first line '# My title' or 'Title: My title'; blank lines between scenes;
    a scene may start with '[Headline text]' to set its on-screen headline.
    """
    lines = text.strip().splitlines()
    title = ""
    if lines and re.match(r"^\s*(#|title\s*:)", lines[0], re.I):
        title = re.sub(r"^\s*(#+|title\s*:)\s*", "", lines.pop(0), flags=re.I).strip()
    body = "\n".join(lines).strip()
    if not body:
        raise RuntimeError("Your script is empty. Write what the voiceover should say.")

    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if len(paragraphs) == 1 and len(paragraphs[0].split()) > words_per_scene * 1.5:
        sentences = re.findall(r"[^.!?]+[.!?]+|[^.!?]+$", paragraphs[0])
        paragraphs, cur = [], ""
        for s in sentences:
            cur = (cur + " " + s.strip()).strip()
            if len(cur.split()) >= words_per_scene:
                paragraphs.append(cur)
                cur = ""
        if cur:
            paragraphs.append(cur)

    doc_freq = Counter()
    for p in paragraphs:
        doc_freq.update(set(_tokens(p)))
    doc_freq["__total__"] = len(paragraphs)
    scenes = []
    for p in paragraphs:
        m = re.match(r"^\[(.+?)\]\s*(.*)$", p, re.S)
        headline, narration = (m.group(1).strip(), m.group(2).strip()) if m else ("", p)
        narration = " ".join(narration.split()) or headline
        if not headline:
            first = _clean_lead(_first_sentence(narration)).rstrip(".!?")
            headline = " ".join(first.split()[:6]) + ("…" if len(first.split()) > 6 else "")
        kws = _keywords(narration, doc_freq, n=3)
        scenes.append({"narration": narration, "headline": headline, "keywords": kws or [headline],
                       "visual": narration})

    all_text = " ".join(s["narration"] for s in scenes)
    if not title:
        title = _shorten(_clean_lead(_first_sentence(all_text)).rstrip(".!?"), 60)
    return {
        "title": title,
        "description": _shorten(_first_sentence(all_text), 180),
        "hashtags": ["#" + k for k in _keywords(all_text, n=3)] + ["#shorts"],
        "palette": STYLE_PALETTES.get(style, STYLE_PALETTES["cinematic"]),
        "scenes": scenes,
    }
