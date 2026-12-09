"""Tiny persistent job queue. Heavy work runs one job at a time in a background thread.

Jobs can be deleted at any time. Deleting a queued or running job sets a cancel flag; the
worker notices it at the next checkpoint (any progress/log update, or while an FFmpeg
subprocess is running), stops, and removes the job's files.
"""
import json
import shutil
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config

_jobs = {}
_cancel = {}            # job id -> threading.Event, for jobs that are queued or running
_lock = threading.Lock()
_save_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=1)
_DB = config.DATA_DIR / "jobs.json"
_current = threading.local()  # the cancel Event of the job running on this thread


class Cancelled(Exception):
    """Raised inside a worker when its job has been deleted."""


def cancel_requested():
    """True if the job running on the current thread has been deleted (used by media.run)."""
    ev = getattr(_current, "event", None)
    return bool(ev and ev.is_set())


_SAVE_EVERY = 1.0      # seconds between writes of jobs.json for progress/log updates
_last_save = 0.0


def _save(force=False):
    """Write jobs.json. Progress ticks and log lines arrive many times a second (e.g. during a
    download), so those writes are limited to one a second; the page reads jobs from memory and
    stays live anyway. Status changes and deletions (force=True) are always written at once."""
    global _last_save
    with _save_lock:
        now = time.monotonic()
        if not force and now - _last_save < _SAVE_EVERY:
            return
        _last_save = now
        with _lock:
            data = json.dumps(list(_jobs.values()), indent=1)
        tmp = _DB.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(_DB)


def load():
    if _DB.exists():
        try:
            for j in json.loads(_DB.read_text(encoding="utf-8")):
                if j["status"] in ("queued", "running"):
                    j["status"], j["error"] = "failed", "Interrupted (server restarted)"
                _jobs[j["id"]] = j
        except Exception:
            pass


class Job:
    def __init__(self, data, event):
        self.data = data
        self._event = event

    @property
    def id(self):
        return self.data["id"]

    def check(self):
        if self._event.is_set():
            raise Cancelled()

    def update(self, **kw):
        self.check()
        with _lock:
            self.data.update(kw)
        _save(force="status" in kw)

    def log(self, msg):
        self.check()
        with _lock:
            self.data["log"].append(f"{time.strftime('%H:%M:%S')} {msg}")
            self.data["log"] = self.data["log"][-200:]
        _save()

    def stage(self, message, progress=None):
        kw = {"message": message}
        if progress is not None:
            kw["progress"] = round(progress, 3)
        self.update(**kw)
        self.log(message)

    def add_output(self, out):
        self.check()
        with _lock:
            self.data["outputs"].append(out)
        _save()


def _remove_files(data):
    jid = data["id"]
    shutil.rmtree(config.OUTPUTS_DIR / jid, ignore_errors=True)
    shutil.rmtree(config.WORK_DIR / jid, ignore_errors=True)
    upload = (data.get("params") or {}).get("upload_path")
    if upload:
        p = Path(upload)
        if p.parent.resolve() == config.SOURCES_DIR.resolve():
            p.unlink(missing_ok=True)


def submit(kind, params, fn):
    jid = uuid.uuid4().hex[:10]
    data = {"id": jid, "type": kind, "status": "queued", "progress": 0, "message": "Waiting in queue",
            "params": params, "outputs": [], "log": [], "error": None, "created": time.time()}
    event = threading.Event()
    with _lock:
        _jobs[jid] = data
        _cancel[jid] = event
    _save(force=True)
    job = Job(data, event)

    def runner():
        _current.event = event
        try:
            job.update(status="running", message="Starting")
            fn(job, params)
            job.update(status="done", progress=1, message="Finished")
        except Exception as e:  # noqa: BLE001
            if event.is_set():
                pass  # deleted by the user; cleanup happens below
            else:
                with _lock:
                    data["log"].append(traceback.format_exc()[-3000:])
                    data.update(status="failed", error=str(e)[:2000], message="Failed")
                _save(force=True)
        finally:
            _current.event = None
            with _lock:
                _cancel.pop(jid, None)
            if event.is_set():
                _remove_files(data)  # done after the work stopped, so no file is still open

    _pool.submit(runner)
    return data


def get(jid):
    with _lock:
        j = _jobs.get(jid)
        return json.loads(json.dumps(j)) if j else None


def all_jobs():
    with _lock:
        return sorted((dict(j, log=j["log"][-3:]) for j in _jobs.values()), key=lambda j: -j["created"])


def delete(jid):
    """Remove a job. Queued/running jobs are cancelled and clean up their own files when they stop."""
    with _lock:
        j = _jobs.pop(jid, None)
        event = _cancel.get(jid)
        if event:
            event.set()
    _save(force=True)
    if j and not event:
        _remove_files(j)
    return j
