#!/usr/bin/env bash
# macOS / Linux launcher: creates a virtual environment on first run, then starts GrankIT.
set -e
cd "$(dirname "$0")"
if ! command -v ffmpeg >/dev/null; then
  echo "FFmpeg is not installed. macOS: brew install ffmpeg   Ubuntu: sudo apt install ffmpeg"; exit 1
fi
# .venv/.installed is written only after every dependency installed, so a failed or
# interrupted first install is retried on the next start instead of leaving a broken setup
if [ ! -f .venv/.installed ]; then
  [ -d .venv ] || python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
  touch .venv/.installed
fi
[ -f .env ] || { cp .env.example .env; echo "Created .env. Free mode works now; add an ANTHROPIC_API_KEY there later for AI mode."; }
# YouTube changes often; keep the downloader fresh. Offline is fine: start with the current version.
.venv/bin/pip install -q --upgrade yt-dlp || echo "Couldn't update yt-dlp (offline?); starting anyway."
.venv/bin/python -m grankit
