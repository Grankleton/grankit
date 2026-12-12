"""Find stream moments from how the audience reacted (no AI, no tokens).

Signals, strongest first:
  1. Viewer clips: viewers already clipped and watched the best moments (scaled by view count).
  2. Chat spikes: chat suddenly running several times its own normal rate.
  3. Reaction type in chat: funny / hype / fail / scary, and "clip it" messages.
  4./5. Loudness and transcript hooks: small tie-breakers, added later for the shortlist only.

Chat reacts a few seconds after the moment (stream delay + typing), so cuts start `lead`
seconds before the spike begins and end `tail` seconds into it.
"""
import math
import re
import unicodedata

import numpy as np

REACTIONS = {
    "funny": {"lul", "lulw", "kekw", "omegalul", "lmao", "lmfao", "lol", "kekl", "icant", "pepelaugh",
              "haha", "hahaha", "xd", "dead", "😂", "🤣", "kek", "lolol", "aware", "caught", "pepelaugh",
              "kekwait", "crying", "😭"},
    "hype": {"w", "pog", "pogchamp", "poggers", "pogu", "poggies", "letsgo", "lets go", "let's go", "hype",
             "clutch", "goated", "sheesh", "ez", "insane", "🔥", "gg", "peak", "cinema", "aura", "goat", "huge",
             "massive", "siu", "siuu", "suii", "sewey", "sewy", "🐐", "💪", "🙌", "👑", "ww", "fire", "666"},
    "fail": {"l", "f", "rip", "oof", "bruh", "ff", "throw", "throwing", "sadge", "💀", "copium", "unlucky"},
    "scary": {"monkas", "monkaw", "jumpscare", "scared", "ahh", "ahhh", "😱", "😨", "nope", "boggles", "boggled",
              "stare", "wtf", "wth", "omg", "holy", "😳", "😮"},
}
TYPE_LABEL = {"funny": "mostly laughing", "hype": "mostly hype", "fail": "mostly fail / L reactions",
              "scary": "mostly scared / shocked"}
TYPE_EMOJI = {"funny": "😂", "hype": "🔥", "fail": "💀", "scary": "😱"}
TYPE_TAGS = {"funny": ["#funny", "#lol"], "hype": ["#clutch", "#hype"], "fail": ["#fail", "#fails"],
             "scary": ["#jumpscare", "#scary"]}
CLIP_IT = re.compile(r"\bclip(?:\s+(?:it|that|this))?\b|\bclipped\b", re.I)


def _tokens(text):
    t = unicodedata.normalize("NFKC", text).lower()
    toks = re.findall(r"[a-z']+|[\U0001F300-\U0001FAFF]|\?{2,}", t)
    out = set()
    # Chinese chat (IRL streams abroad): laughing, hype and shock
    if re.search(r"哈{2,}|笑死|hhh+", t):
        out.add("haha")
    if re.search(r"6{3,}|牛|太强|厉害", t):
        out.add("666")
    if re.search(r"卧槽|我靠|我去|天哪|吓", t):
        out.add("wtf")
    for tok in toks:
        if re.fullmatch(r"w+", tok):
            tok = "w"
        elif re.fullmatch(r"l+", tok):
            tok = "l"
        elif re.fullmatch(r"(ha)+h?", tok) and len(tok) >= 4:
            tok = "haha"
        elif re.fullmatch(r"lo+l*|l+o+l+", tok):
            tok = "lol"
        elif re.fullmatch(r"lm+f?a+o+", tok):
            tok = "lmao"
        out.add(tok)
    if re.search(r"let'?s\s*go+", t):
        out.add("letsgo")
    return out


def classify(messages):
    """Reaction counts for a list of chat messages -> (type or None, counts, clip_it count)."""
    counts = {k: 0 for k in REACTIONS}
    clip_it = 0
    for m in messages:
        toks = _tokens(m)
        for kind, words in REACTIONS.items():
            if toks & words:
                counts[kind] += 1
        if "??" in m:
            counts["fail"] += 1  # "???" reads as a fail / what-just-happened moment
        if CLIP_IT.search(m):
            clip_it += 1
    best = max(counts, key=counts.get)
    n = max(1, len(messages))
    # chat is noisy and reactions are spread over many emotes, so a clear lead is enough
    kind = best if counts[best] >= 3 and counts[best] >= 0.1 * n else None
    return kind, counts, clip_it


def title_type(title):
    """Reaction type from a viewer clip's title (e.g. "LOL" -> funny), or None."""
    toks = _tokens(title or "")
    hits = [kind for kind, words in REACTIONS.items() if toks & words]
    return hits[0] if len(hits) == 1 else None


def chat_spikes(chat, duration, min_ratio=3.0, want=None, **kw):
    """Peaks where chat runs >= min_ratio x its own rolling normal. A huge chat is busy all the time, so
    few moments reach 3x: then the bar is lowered step by step (to 1.7x) until there are `want` peaks
    (default: one per 10 minutes, at least 12). The streamer's own reaction is checked later anyway.
    """
    if not chat:
        return []
    want = want or max(12, int(max(duration, chat[-1][0]) / 600))
    best = []
    for r in (min_ratio, 2.5, 2.1, 1.7):
        if r > min_ratio:
            continue
        best = [sp for sp in _spikes(chat, duration, min_ratio=r, **kw) if sp["peak"] >= 60]  # not the hellos
        if len(best) >= want:
            break
    return best


def _spikes(chat, duration, smooth=4, baseline=420, min_ratio=3.0, min_gap=60, top=40, min_msgs=6):
    """Peaks where chat runs >= min_ratio x its own rolling normal (last `baseline` seconds).

    chat: [(seconds, text)]. Returns [{start, peak, ratio, msgs, type, counts, clip_it}] strongest first.
    """
    if not chat:
        return []
    n = int(max(duration, chat[-1][0]) + 2)
    per_sec = np.zeros(n)
    for t, _ in chat:
        if 0 <= t < n:
            per_sec[int(t)] += 1
    kernel = np.ones(smooth) / smooth
    sm = np.convolve(per_sec, kernel, mode="same")
    csum = np.concatenate([[0.0], np.cumsum(per_sec)])
    overall = per_sec.mean() or 0.01
    base = np.empty(n)
    for i in range(n):
        a = max(0, i - smooth - baseline)
        b = max(0, i - smooth)
        span = b - a
        # early in the stream there is little history; lean on the whole stream's average
        hist = (csum[b] - csum[a]) / span if span else overall
        w = min(1.0, span / 120)
        base[i] = max(w * hist + (1 - w) * overall, 0.25 * overall, 0.05)
    ratio = sm / base

    picked = []
    for i in np.argsort(-ratio):
        r = float(ratio[i])
        if r < min_ratio or len(picked) >= top:
            break
        if sm[i] * smooth < min_msgs:
            continue
        if any(abs(i - p["peak"]) < min_gap for p in picked):
            continue
        start = int(i)
        while start > 0 and i - start < 20 and ratio[start - 1] > 1 + (min_ratio - 1) / 2:
            start -= 1
        picked.append({"start": float(start), "peak": float(i), "ratio": round(r, 1)})
    times = [t for t, _ in chat]
    for p in picked:
        lo = np.searchsorted(times, p["start"])
        hi = np.searchsorted(times, p["start"] + 20)
        msgs = [chat[k][1] for k in range(lo, hi)]
        p["msgs"] = len(msgs)
        p["type"], p["counts"], p["clip_it"] = classify(msgs)
    return picked


def candidates(spikes, clips, duration, lead=12.0, tail=2.5, max_keep=30):
    """Merge chat spikes and viewer clips into scored moments, strongest first.

    Each: {start, end, anchor, score, spike, clip, type, sources}. Score is 0-100-ish before tie-breakers.
    """
    max_views = max([c["views"] for c in clips] or [1])
    max_ratio = max([s["ratio"] for s in spikes] or [3.0])
    moments = []
    for s in spikes:
        moments.append({"anchor": s["start"], "spike": s, "clip": None})
    for c in clips:
        # a viewer clip ends right after the moment, like chat reacting, so treat its end as the reaction
        anchor = c["vod_offset"] + c["duration"] - 1.0
        near = min(moments, key=lambda m: abs(m["anchor"] - anchor), default=None)
        if near and abs(near["anchor"] - anchor) <= 25:
            if near["clip"] is None or c["views"] > near["clip"]["views"]:
                near["clip"] = c
            near.setdefault("more_clips", 0)
            near["more_clips"] += 1
        else:
            moments.append({"anchor": anchor, "spike": None, "clip": c, "more_clips": 1})

    out = []
    for m in moments:
        s, c = m["spike"], m["clip"]
        score = 0.0
        if c:
            score += 45 * math.sqrt(c["views"] / max_views)  # the most-viewed clip gets the full weight
            score += min(6, 2 * (m.get("more_clips", 1) - 1))  # several viewers clipped the same moment
        if s:
            score += 30 * math.log(s["ratio"]) / math.log(max(max_ratio, 3.0))
            score += min(12, 3 * s["clip_it"])
            if s["type"]:
                score += 5
        if s and c:
            score += 10  # both signals agree: almost always worth cutting
        start = max(0.0, m["anchor"] - lead)
        end = min(duration, m["anchor"] + tail) if duration else m["anchor"] + tail
        if end - start < 4:
            continue
        out.append({"start": round(start, 2), "end": round(end, 2), "anchor": m["anchor"],
                    "score": round(score, 1), "spike": s, "clip": c,
                    "type": (s or {}).get("type") or title_type((c or {}).get("title")),
                    "sources": [x for x, ok in (("viewer clip", c), ("chat spike", s)) if ok]})
    out.sort(key=lambda m: -m["score"])
    kept = []
    for m in out:
        if all(abs(m["anchor"] - k["anchor"]) >= 30 for k in kept):
            kept.append(m)
        if len(kept) >= max_keep:
            break
    return kept


def chat_summary(m):
    """One line for people and for Claude, e.g. 'chat 5.2x normal, mostly laughing, 12 "clip it"'."""
    parts = []
    s, c = m.get("spike"), m.get("clip")
    if s:
        parts.append(f"chat {s['ratio']}x normal ({s['msgs']} messages in 20 s)")
        if s["type"]:
            parts.append(TYPE_LABEL[s["type"]])
        if s["clip_it"]:
            parts.append(f"{s['clip_it']} \"clip it\" message{'s' if s['clip_it'] != 1 else ''}")
    if c:
        parts.append(f"viewer clip \"{c['title']}\" with {c['views']:,} views")
        if m.get("more_clips", 1) > 1:
            parts.append(f"{m['more_clips']} viewer clips of this moment")
    return ", ".join(parts) or "no audience signal"


def snap_to_words(words, start, end):
    """Nudge cut points out of the middle of words (words: absolute times)."""
    for w in words:
        if w["start"] < start < w["end"]:
            start = w["start"] - 0.05
        if w["start"] < end < w["end"]:
            end = w["end"] + 0.1
    return round(max(0.0, start), 2), round(end, 2)
