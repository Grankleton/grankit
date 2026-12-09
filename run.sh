#!/usr/bin/env bash
# macOS / Linux launcher: creates a virtual environment on first run, then starts GrankIT.
set -e
cd "$(dirname "$0")"
if ! command -v ffmpeg >/dev/null; then
  echo "FFmpeg is not installed. macOS: brew install ffmpeg   Ubuntu: sudo apt install ffmpeg"; exit 1
fi
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip
  .venv/bin/pip install -r requirements.txt
fi
[ -f .env ] || { cp .env.example .env; echo "Created .env. Free mode works now; add an ANTHROPIC_API_KEY there later for AI mode."; }
.venv/bin/pip install -q --upgrade yt-dlp   # YouTube changes often; keep the downloader fresh
.venv/bin/python -m grankit
