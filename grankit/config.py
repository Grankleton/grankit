"""Settings, loaded from environment variables or a .env file in the project root."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file():
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
if len(ANTHROPIC_API_KEY) < 20 or "..." in ANTHROPIC_API_KEY:
    ANTHROPIC_API_KEY = ""  # empty or still the .env.example placeholder: treat as not set
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small")  # tiny/base/small/medium/large-v3
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "auto")  # auto/cpu/cuda
PEXELS_API_KEY = os.environ.get("PEXELS_API_KEY", "")      # optional, for stock-footage style
# optional: your own Twitch developer app (dev.twitch.tv/console), for newest streams and viewer clips
TWITCH_CLIENT_ID = os.environ.get("TWITCH_CLIENT_ID", "").strip()
TWITCH_CLIENT_SECRET = os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
# optional: TwitchDownloaderCLI (github.com/lay295/TwitchDownloader), for downloading chat replays
TWITCHDOWNLOADER_CLI = os.environ.get("TWITCHDOWNLOADER_CLI", "TwitchDownloaderCLI").strip()
CAPTION_FONT = os.environ.get("CAPTION_FONT", "Arial")
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8000"))

DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
SOURCES_DIR = DATA_DIR / "sources"
OUTPUTS_DIR = DATA_DIR / "outputs"
WORK_DIR = DATA_DIR / "work"
MODELS_DIR = DATA_DIR / "models"
BACKGROUNDS_DIR = DATA_DIR / "backgrounds"  # your own looping footage for split-screen clips
MUSIC_DIR = DATA_DIR / "music"  # your music tracks, mixed under clips
for d in (SOURCES_DIR, OUTPUTS_DIR, WORK_DIR, MODELS_DIR, BACKGROUNDS_DIR, MUSIC_DIR):
    d.mkdir(parents=True, exist_ok=True)

ASPECTS = {"9:16": (1080, 1920), "1:1": (1080, 1080), "16:9": (1920, 1080), "4:5": (1080, 1350)}
