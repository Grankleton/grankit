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


def _save():
    with _save_lock:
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
        _save()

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
    for key in ("upload_path", "chat_path"):  # files uploaded just for this project
        upload = (data.get("params") or {}).get(key)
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
    _save()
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
                _save()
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
    _save()
    if j and not event:
        _remove_files(j)
    return j


REVIEW_STATES = ("pending", "approved", "rejected")


def set_review(jid, index, state):
    """Approve or reject one clip of a project (the review step before anything gets posted)."""
    if state not in REVIEW_STATES:
        raise ValueError(state)
    with _lock:
        j = _jobs.get(jid)
        if not j or not 0 <= index < len(j["outputs"]):
            return False
        j["outputs"][index]["review"] = state
    _save()
    return True


def set_output_fields(jid, index, **fields):
    """Update fields of one clip of a project (used when a clip is edited and rendered again)."""
    with _lock:
        j = _jobs.get(jid)
        if not j or not 0 <= index < len(j["outputs"]):
            return False
        j["outputs"][index].update(fields)
    _save()
    return True


def find(**match):
    """Jobs whose fields equal all of `match` (e.g. vod_id='123')."""
    with _lock:
        return [dict(j) for j in _jobs.values() if all(j.get(k) == v for k, v in match.items())]
