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

**Stream moments (Twitch and YouTube)**
- Choose *Source: Stream* on the clipping tab. Paste a Twitch replay link or channel name, or a YouTube live replay link or channel (`youtube.com/@name`), to use its newest replay. YouTube replays need their chat replay to still be available; some streams have it turned off.
- Moments are picked by how the audience reacted, not by what the streamer says. The signals, strongest first:
  - the viewer clips made from that replay, weighted by view count
  - chat spikes: chat suddenly running well above its own normal rate. The bar starts at 3x and lowers for very busy chats until enough moments are found.
  - the reaction type in chat: funny (KEKW, LUL, 哈哈), hype (W, POG, 666), fail (L, ???, F) or scary (monkaS), plus a bonus for "clip it" messages
  - the streamer's own reaction: moments where they're talking fast, loud or exclaiming rank higher, and moments where they barely speak rank lower
  - loudness and transcript hooks, as small tie-breakers only
- Moments with muted audio (Twitch mutes replays where copyrighted music played) are skipped. Each cut is shifted so the streamer's loudest moment lands near its end.
- **Facecam focus** layout (the default for streams): the streamer's face fills the top two-thirds, the gameplay sits below, and captions sit on the line between them. The facecam is found automatically in every clip (OpenCV's YuNet face detector, downloaded once). With no face it shows the whole frame.
- **IRL streams** (a moving camera, detected automatically) get a camera of their own:
  - GrankIT learns the streamer's face from the first few clips (OpenCV's SFace recogniser, downloaded once) and frames them, never a passer-by.
  - Shots are wide: the streamer's face takes about 15% of the frame, so the people and place around them stay in view.
  - When someone else in the conversation talks (their mouth is moving while there's speech), the camera pans to them, then back to the streamer once they stop. If both fit in one shot, it frames them together.
  - The camera ignores small wobbles and eases in and out of every move, with a speed limit. There are no jump cuts, shakes or flashes: each clip is one continuous take, with louder, evened-out audio and captions below the face.
  - Moments where the streamer is on camera less than about half the time are swapped for reserve moments.
- Cuts are 10–15 s: each starts 12 s before chat reacts and ends 2.5 s into the reaction. You can tune both on the form.
- Only the audio around shortlisted moments, and the video of the final cuts, is downloaded. A 6-hour replay is never downloaded whole.
- AI mode sends Claude only the shortlist (about a minute of transcript around each moment, plus a one-line chat summary), not the whole stream.
- The reaction type picks the edit: 😂 ending for funny moments, 🔥 and extra punch-ins for hype, 💀 for fails, 😱 for scares.
- **Signals need setup**:
  - Viewer clips and channel names need your own free Twitch developer app. Create it at dev.twitch.tv/console, then add `TWITCH_CLIENT_ID` and `TWITCH_CLIENT_SECRET` to `.env`.
  - Chat replays download automatically with [TwitchDownloaderCLI](https://github.com/lay295/TwitchDownloader/releases), if it is on your PATH. It uses Twitch's unofficial web API, so it can break when Twitch changes things. You can also upload a chat file yourself.
  - Any other video works too if you upload its chat log.
- **Streamer list**: save channel names, then click *Check newest streams now*. Each replay that hasn't been clipped yet is queued with the form's settings. With *Check automatically* on, GrankIT checks once a day while it's running. Twitch deletes replays after a while, so check soon after streams.

**Review before posting**
- Every clip has **Approve** / **Reject** buttons. Filter by *Waiting for review* or *Approved*.
- *Download approved clips* gives one zip with the clips and a `captions.txt` (titles, captions, hashtags, and a link to the moment in the stream). Upload it through your scheduler. GrankIT never posts anything itself.
- Reposted clips need real editing (a hook, context, effects) to meet YouTube's reused-content rules, and permission from the streamer helps with copyright. Prefer streamers with clipping programs.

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
- **Edit style**: bright warm grade, a few smooth zoom accents on the strongest moments (they ease in and out, never snap), and a punchline ending (golden grade, slow push-in, a boom and one big emoji: auto, 💀, 😂, 😱, 🤯, 🔥, 😭 or none). With jump cuts on, each cut also gets a glow flash and a motion-blur whip.
- **Edit style + extra hype**: more zoom accents and a progress bar.
- IRL stream clips automatically use a calmer IRL edit (see *Stream moments*).
- **Edit style captions**: words build up one by one in the middle, the key word glows green, red or yellow. There is also a big bouncy "Kids pop" caption style.
- **Cut out pauses** (clips, off by default): removes dead air between phrases with jump cuts. Never used on IRL clips.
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
| `TWITCH_CLIENT_ID` / `TWITCH_CLIENT_SECRET` | Your Twitch developer app, for stream moments: newest replays and viewer clips |
| `TWITCHDOWNLOADER_CLI` | Name or full path of TwitchDownloaderCLI, for chat replays |
| `CAPTION_FONT` | Any installed font, for example `Montserrat ExtraBold` or `Impact` |

## Troubleshooting

- **YouTube download fails**: YouTube changes often. Run `pip install -U yt-dlp` inside `.venv` (the launchers do this automatically on every start).
- **Illustrations come out as gradients on Windows**: cairosvg needs the Cairo library. Install GTK3 runtime (https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer), or use the Stock or Text visual types.
- **Voice fails**: Edge TTS needs internet access. For an offline robot voice, run `pip install pyttsx3`.
- **Slow transcription**: set `WHISPER_MODEL=base`, or use an NVIDIA GPU with `WHISPER_DEVICE=cuda`. With `auto`, GrankIT falls back to the CPU if the GPU's CUDA 12 libraries are missing.
- **Emojis missing on the punchline**: install an emoji font (Linux: `sudo apt install fonts-noto-color-emoji`; Windows and macOS have one built in).
- **YouTube stream moments are slow** (about 2 minutes per moment, plus about 3 minutes per stream hour for the chat, the first time): yt-dlp is throttled without a JavaScript runtime. Installing [Deno](https://deno.com) usually speeds it up.
- **"This YouTube video has no live chat replay"**: the stream had chat replay turned off, so there's nothing to find moments from. Pick another stream, or upload a chat file.
- Each project has a **Log** section with the exact error.

Only download videos you have the rights to use.
