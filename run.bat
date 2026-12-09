@echo off
REM Windows launcher: creates a virtual environment on first run, then starts GrankIT.
cd /d "%~dp0"
where ffmpeg >nul 2>nul || (echo FFmpeg is not installed. Run:  winget install Gyan.FFmpeg   then reopen this window. & pause & exit /b 1)
REM .venv\.installed is written only after every dependency installed, so a failed first install is retried
if not exist .venv\.installed (
  if not exist .venv python -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\pip install -r requirements.txt && type nul > .venv\.installed
)
if not exist .env (
  copy .env.example .env >nul
  echo Created .env. Free mode works now; add an ANTHROPIC_API_KEY there later for AI mode.
)
.venv\Scripts\pip install -q --upgrade yt-dlp
.venv\Scripts\python -m grankit
pause
