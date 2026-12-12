"""Your streamer list: check each streamer's newest replay and queue it for clipping.

Twitch deletes replays after a while, so clip soon after each stream. With "check automatically"
on, GrankIT checks once a day while it's running (it only queues replays it hasn't done yet).
"""
import json
import threading
import time

from . import config, jobs, twitch

FILE = config.DATA_DIR / "streamers.json"
AUTO_EVERY = 24 * 3600
_lock = threading.Lock()


def load():
    d = {"streamers": [], "auto": False, "last_check": 0, "processed": {}, "settings": {}}
    if FILE.exists():
        try:
            d.update(json.loads(FILE.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            pass
    return d


def save(d):
    tmp = FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def parse_list(text):
    names = []
    for part in (text or "").replace(",", "\n").splitlines():
        src = twitch.parse_source(part.strip())
        if src and src[0] == "channel" and src[1] not in names:
            names.append(src[1])
    return names


def update(streamers=None, auto=None, settings=None):
    with _lock:
        d = load()
        if streamers is not None:
            d["streamers"] = streamers
        if auto is not None:
            d["auto"] = bool(auto)
        if settings is not None:
            d["settings"] = settings
        save(d)
        return d


def check(submit, log=print):
    """Queue each listed streamer's newest replay that hasn't been clipped yet. Returns a report per streamer."""
    if not twitch.has_api():
        raise twitch.TwitchError("Checking streamers needs TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET in .env.")
    with _lock:
        d = load()
        report = []
        for login in d["streamers"]:
            try:
                vod = twitch.latest_vod(login)
            except twitch.TwitchError as e:
                report.append({"streamer": login, "status": "error", "detail": str(e)})
                continue
            done = d["processed"].setdefault(login, [])
            if vod["id"] in done or jobs.find(vod_id=vod["id"]):
                report.append({"streamer": login, "status": "already done", "detail": vod["title"]})
                continue
            params = dict(d["settings"], url=vod["url"], source_kind="stream")
            params.pop("chat_path", None)
            submit(params)
            done.append(vod["id"])
            d["processed"][login] = done[-50:]
            report.append({"streamer": login, "status": "queued", "detail": vod["title"]})
        d["last_check"] = time.time()
        save(d)
    log("Streamer check: " + ", ".join(f"{r['streamer']} {r['status']}" for r in report))
    return report


def start_auto(submit):
    """Background loop: once a day, if automatic checks are on and the Twitch API is set up."""
    def loop():
        while True:
            time.sleep(600)
            try:
                d = load()
                if d["auto"] and d["streamers"] and d["settings"] and twitch.has_api() \
                        and time.time() - d["last_check"] >= AUTO_EVERY:
                    check(submit)
            except Exception as e:  # noqa: BLE001 (keep the loop alive)
                print(f"Automatic streamer check failed: {e}")
    threading.Thread(target=loop, daemon=True, name="streamer-check").start()
