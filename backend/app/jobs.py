"""DB-backed job queue. Threads instead of Redis: resumable, inspectable, zero services."""

from __future__ import annotations

import asyncio
import json
import threading
import traceback
import uuid
from typing import Any, Callable, Coroutine

from . import db
from .audit import audit

_runner: Callable[[str, dict, "Job"], Coroutine[Any, Any, None]] | None = None
_cancel: set[str] = set()


class Job:
    def __init__(self, job_id: str):
        self.id = job_id

    def progress(self, pct: float, message: str = "") -> None:
        db.run("UPDATE jobs SET progress=?, message=? WHERE id=?", (round(pct, 4), message, self.id))

    def check_cancelled(self) -> None:
        if self.id in _cancel:
            _cancel.discard(self.id)
            raise CancelledError()


class CancelledError(Exception):
    pass


def register(fn) -> None:
    global _runner
    _runner = fn


def submit(kind: str, payload: dict | None = None) -> str:
    job_id = uuid.uuid4().hex[:12]
    db.run(
        "INSERT INTO jobs(id, kind, payload_json) VALUES (?,?,?)", (job_id, kind, json.dumps(payload or {}))
    )
    audit("user", f"job_submit:{kind}", job_id, payload or {})
    threading.Thread(target=_run, args=(job_id, kind, payload or {}), daemon=True).start()
    return job_id


def _run(job_id: str, kind: str, payload: dict) -> None:
    db.run("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
    try:
        assert _runner, "no job runner registered"
        asyncio.run(_runner(kind, payload, Job(job_id)))
        db.run(
            "UPDATE jobs SET status='done', progress=1.0, finished_at=datetime('now') WHERE id=?", (job_id,)
        )
        audit("system", f"job_done:{kind}", job_id)
    except CancelledError:
        db.run("UPDATE jobs SET status='cancelled', finished_at=datetime('now') WHERE id=?", (job_id,))
        audit("system", f"job_cancelled:{kind}", job_id)
    except Exception as e:
        db.run(
            "UPDATE jobs SET status='error', error=?, finished_at=datetime('now') WHERE id=?",
            (f"{e}\n{traceback.format_exc()[-1500:]}", job_id),
        )
        audit("system", f"job_error:{kind}", job_id, {"error": str(e)})


def cancel(job_id: str) -> bool:
    row = db.one("SELECT status FROM jobs WHERE id=?", (job_id,))
    if row and row["status"] in ("queued", "running"):
        _cancel.add(job_id)
        return True
    return False


def get(job_id: str) -> dict | None:
    row = db.one("SELECT * FROM jobs WHERE id=?", (job_id,))
    return dict(row) if row else None
