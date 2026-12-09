"""Everything that talks to the Claude API."""
import json
import re

from . import config


class LLMError(RuntimeError):
    pass


def _client():
    if not config.ANTHROPIC_API_KEY:
        raise LLMError("ANTHROPIC_API_KEY is not set. Add it to the .env file and restart.")
    import anthropic
    return anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)


def ask(system, user, max_tokens=8000):
    client = _client()
    with client.messages.stream(model=config.CLAUDE_MODEL, max_tokens=max_tokens, system=system,
                                messages=[{"role": "user", "content": user}]) as stream:
        msg = stream.get_final_message()
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def _extract_json(text):
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = text.find(opener), text.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(text[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError("Claude did not return valid JSON:\n" + text[:800])


# --------------------------------------------------------------------------- clipping

HIGHLIGHT_SYSTEM = """You are an expert short-form video editor who turns long videos into viral \
TikTok / YouTube Shorts / Instagram Reels clips. You read timestamped transcripts and choose the \
moments most likely to perform: strong hooks in the first 3 seconds, self-contained stories or \
insights, emotional peaks, humor, controversy, surprising facts, clear payoffs. Each clip must make \
sense on its own without the rest of the video, start at the beginning of a sentence and end after \
a complete thought. Never overlap clips. Respond with JSON only."""


def _transcript_text(segments, offset_from=0.0, offset_to=None):
    lines = []
    for s in segments:
        if s["end"] < offset_from or (offset_to is not None and s["start"] > offset_to):
            continue
        lines.append(f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}")
    return "\n".join(lines)


def pick_highlights(transcript, num_clips, min_len, max_len, topic="", range_start=0.0,
                    range_end=None, log=None):
    segments = transcript["segments"]
    if not segments:
        raise LLMError("The transcript is empty (no speech detected), so there is nothing to pick from. "
                       "Use manual time ranges instead.")
    text = _transcript_text(segments, range_start, range_end)
    # Very long transcripts: split into chunks, gather candidates from each, keep the best.
    max_chars = 350_000
    chunks = [text[i:i + max_chars] for i in range(0, len(text), max_chars)] or [text]
    candidates = []
    per_chunk = num_clips if len(chunks) == 1 else max(2, round(num_clips * 1.5 / len(chunks)) + 1)
    for idx, chunk in enumerate(chunks):
        if log:
            log(f"Asking Claude for highlights (part {idx + 1}/{len(chunks)})")
        focus = f"\nOnly pick moments about / matching: {topic}\n" if topic else ""
        user = f"""Transcript (format: [start-end seconds] text):

{chunk}

Pick the {per_chunk} best clips. Each clip must be between {min_len} and {max_len} seconds long.{focus}
Return JSON exactly like:
{{"clips": [{{"start": 12.3, "end": 58.0, "title": "short catchy title (max 60 chars)",
  "hook": "the opening line/idea that grabs attention", "reason": "why this will perform",
  "virality_score": 87, "description": "1-2 sentence social caption", "hashtags": ["#tag1", "#tag2", "#tag3"]}}]}}
virality_score is 0-100. Sort clips by virality_score descending."""
        data = _extract_json(ask(HIGHLIGHT_SYSTEM, user, max_tokens=6000))
        candidates.extend((data.get("clips") or []) if isinstance(data, dict) else data)

    candidates = [c for c in candidates if isinstance(c, dict)]
    for c in candidates:  # Claude may send null, "87" or "high"; keep the sort from crashing on it
        try:
            c["virality_score"] = max(0, min(100, int(float(c.get("virality_score")))))
        except (TypeError, ValueError):
            c["virality_score"] = 0
    clips = []
    for c in sorted(candidates, key=lambda c: -c["virality_score"]):
        try:
            start, end = float(c["start"]), float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        start, end = snap_to_words(segments, start, end, min_len, max_len)
        if end - start < 3:
            continue
        if any(start < o["end"] and end > o["start"] for o in clips):
            continue
        c["start"], c["end"] = start, end
        clips.append(c)
        if len(clips) >= num_clips:
            break
    return sorted(clips, key=lambda c: -c["virality_score"])


def snap_to_words(segments, start, end, min_len, max_len):
    """Move cut points onto word boundaries so clips never start/end mid-word."""
    words = [w for s in segments for w in s["words"]]
    if not words:
        return start, end
    starts = [w["start"] for w in words]
    ends = [w["end"] for w in words]
    s = min(starts, key=lambda t: abs(t - start))
    e = min(ends, key=lambda t: abs(t - end))
    if e - s > max_len:
        e = max([t for t in ends if t - s <= max_len] or [s + max_len])
    if e - s < min_len:
        later = [t for t in ends if t - s >= min_len]
        e = min(later) if later else e
    s = max(0.0, s - 0.15)  # tiny lead-in so the first syllable is not clipped
    return round(s, 2), round(e + 0.25, 2)


# --------------------------------------------------------------------------- generation

SCRIPT_SYSTEM = """You write scripts for short, punchy faceless social videos (TikTok, Shorts, Reels). \
Open with a scroll-stopping hook, keep sentences short and spoken, one idea per scene, end with a \
payoff or call to action. Respond with JSON only."""


def write_video_script(prompt, style, target_seconds, visual_mode, log=None):
    words = int(target_seconds * 2.5)
    n_scenes = max(3, min(14, round(target_seconds / 5)))
    visual_hint = {
        "stock": "For each scene give 2-4 concrete stock-footage search keywords (things a camera can film).",
        "illustrated": "For each scene describe a simple flat illustration (objects, colors, composition).",
        "text": "For each scene give a very short on-screen headline (max 6 words).",
    }[visual_mode]
    user = f"""Video idea: {prompt}
Visual style: {style}
Target length: about {target_seconds} seconds (~{words} spoken words), about {n_scenes} scenes.
{visual_hint}

Return JSON exactly like:
{{"title": "...", "description": "1-2 sentence social caption", "hashtags": ["#a", "#b", "#c"],
  "palette": ["#hex background", "#hex secondary", "#hex accent", "#hex text"],
  "scenes": [{{"narration": "what the voiceover says", "headline": "short on-screen text",
              "keywords": ["keyword one", "keyword two"], "visual": "description of the visual"}}]}}"""
    if log:
        log("Asking Claude to write the script")
    data = _extract_json(ask(SCRIPT_SYSTEM, user, max_tokens=6000))
    if not data.get("scenes"):
        raise LLMError("Claude returned a script with no scenes.")
    return data


SVG_SYSTEM = """You are an illustrator who draws clean, modern, flat vector illustrations as raw SVG \
code. Use only basic shapes, paths, gradients and groups. No text elements, no external images, no \
fonts, no scripts. Fill the whole canvas with a background. Respond with the SVG only."""


def draw_scene_svg(visual, style, palette, width, height):
    user = f"""Draw this scene: {visual}
Art style: {style}. Palette to use: {', '.join(palette or [])}.
Canvas: <svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">
Keep the main subject in the middle 70% of the canvas. Return only the complete SVG."""
    text = ask(SVG_SYSTEM, user, max_tokens=8000)
    m = re.search(r"<svg.*?</svg>", text, re.S | re.I)
    if not m:
        raise LLMError("No SVG returned")
    return m.group(0)
