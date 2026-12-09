# GrankIT

A personal AI short-form video tool that runs on your own computer. It has two workflows:

1. **AI clipping**: paste a YouTube link or upload a long video. GrankIT downloads it, transcribes it, asks Claude to pick the most viral moments, then cuts each one into a vertical clip with burned-in animated captions, a virality score, a title, a hook, and a social caption with hashtags.
2. **AI video generation**: describe an idea and pick a visual style. Claude writes the script and scenes, a neural voice reads it, each scene gets a visual (Claude-drawn illustration, stock footage, or animated text), and GrankIT renders the finished video with captions.

## Setup (one time)

1. Install **Python 3.10+**: https://python.org (on Windows, tick "Add Python to PATH").
2. Install **FFmpeg**:
   - Windows: `winget install Gyan.FFmpeg`
   - macOS: `brew install ffmpeg`
   - Linux: `sudo apt install ffmpeg`
3. Start it:
   - Windows: double-click `run.bat`
   - macOS / Linux: `./run.sh`

   The first run installs the dependencies and creates a `.env` file, then your browser opens at http://127.0.0.1:8000.
4. Optional: get a **Claude API key** (https://console.anthropic.com, billed separately from a Claude subscription), paste it into `.env` (`ANTHROPIC_API_KEY=...`) and restart. Without a key GrankIT runs in **Free mode** (see below).

The first clipping job also downloads the Whisper speech model (about 500 MB for `small`). This happens only once.

## Features

**Clipping**
- YouTube link (or any site yt-dlp supports) or a file upload
- Number of clips (1–20) and minimum and maximum clip length
- Aspect ratios 9:16, 1:1, 4:5 and 16:9
- Reframing: **Auto** follows the speaker's face, **Center** crops the middle, **Fit** shows the whole frame on a blurred background
- "Find moments about…" topic filter, and a time window to limit the search
- Caption styles: bold with yellow word highlight, karaoke green, one word at a time, boxed, minimal, or none. You can choose the position and the language.
- **Manual mode**: type time ranges such as `1:20-2:05, 10:00-10:45`. This needs no API key.
- Each clip comes with a virality score, title, hook, the reason it was chosen, a caption with hashtags, and an MP4 download. `transcript.txt` and `clips.json` are saved next to the clips.

**Generation**
- Prompt, length (10–180 s), aspect ratio
- Visual types: **AI illustrations** (Claude draws each scene as vector art), **Stock footage** (Pexels, needs a free key), **Animated text** on gradients
- Seven style presets plus free-text style notes
- Ten neural voices (Microsoft Edge TTS, free), or no voice
- Word-synced captions using the same caption styles

**Free mode (no API key)**
- Switch at the top of the page; it is selected automatically when there is no key.
- Clipping: clips are picked on your computer by scoring loudness, speaking pace, hook phrases, emotional words, complete thoughts and your topic. Titles, hooks, captions and hashtags come from the transcript.
- Generation: you write the script (blank line between scenes, optional `# Title` first line and `[Headline]` at the start of a scene). Voice, visuals and captions are added for you.

**Effects (both workflows)**
- **Edit style**: bright warm grade, a few punch-in zooms on the strongest moments, glow flashes, motion-blur whips with a whoosh at each cut, and a punchline ending (golden grade, slow push-in, a boom and one big emoji: auto, 💀, 😂, 😱, 🤯, 🔥, 😭 or none).
- **Edit style + extra hype**: more zooms, some camera shake and a progress bar.
- **Edit style captions**: words build up one by one in the middle, the key word glows green, red or yellow. There is also a big bouncy "Kids pop" caption style.
- **Cut out pauses** (clips): removes dead air between phrases for fast jump cuts.
- **Split screen** (clips): the clip on top, your own looping background footage below. Put videos in `data/backgrounds/`.

**Music**
- Add your own tracks in the page's *Music* section (stored in `data/music/`), then pick one or "Random".
- Music is ducked while people talk, and the track's beat drop is lined up with the punchline.
- Use music you are allowed to use (YouTube Audio Library, Pixabay Music, NCS), or videos may be muted or claimed.

**Export / share**
- *Export / share GrankIT* on the page downloads one zip of the app, optionally with your finished projects, music and backgrounds. Your `.env` (API keys) is never included.

Everything is saved in `data/outputs/<project-id>/`. Deleting a project that is still processing stops it and removes its files.

## Costs

- **Claude API**: the only paid part. Picking clips from a 1-hour video costs a few cents. Illustrated videos make one extra Claude call per scene.
- Whisper (captions), Edge TTS (voice), yt-dlp, FFmpeg and Pexels are free.

## Settings (`.env`)

| Setting | Meaning |
|---|---|
| `ANTHROPIC_API_KEY` | Optional. Enables AI mode (Claude picks clips and writes scripts) |
| `CLAUDE_MODEL` | Default `claude-sonnet-5-5`. Use `claude-opus-5-5` for better picks, or `claude-haiku-5-5` for a lower cost |
| `WHISPER_MODEL` | `tiny`, `base`, `small`, `medium` or `large-v3`. Larger is more accurate and slower |
| `WHISPER_DEVICE` | `auto`, `cpu` or `cuda` (an NVIDIA GPU makes transcription much faster) |
| `PEXELS_API_KEY` | Enables stock footage (free at pexels.com/api) |
| `CAPTION_FONT` | Any installed font, for example `Montserrat ExtraBold` or `Impact` |

## Troubleshooting

- **YouTube download fails**: YouTube changes often. Run `pip install -U yt-dlp` inside `.venv` (the launchers do this automatically on every start).
- **Illustrations come out as gradients on Windows**: cairosvg needs the Cairo library. Install GTK3 runtime (https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer), or use the Stock or Text visual types.
- **Voice fails**: Edge TTS needs internet access. For an offline robot voice, run `pip install pyttsx3`.
- **Slow transcription**: set `WHISPER_MODEL=base`, or use an NVIDIA GPU with `WHISPER_DEVICE=cuda`. With `auto`, GrankIT falls back to the CPU if the GPU's CUDA 12 libraries are missing.
- **Emojis missing on the punchline**: install an emoji font (Linux: `sudo apt install fonts-noto-color-emoji`; Windows and macOS have one built in).
- Each project has a **Log** section with the exact error.

Only download videos you have the rights to use.
