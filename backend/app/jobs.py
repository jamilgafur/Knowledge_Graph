"""DB-backed job queue in the global DB (jobs are tagged with their user).
Threads instead of Redis: resumable, inspectable, zero services."""

from __future__ import annotations

import asyncio
import json
import threading
import traceback
import uuid
from typing import Any, Callable, Coroutine

from . import db, identity
from .audit import audit

_runner: Callable[[str, dict, "Job"], Coroutine[Any, Any, None]] | None = None
_cancel: set[str] = set()


class Job:
    """Handle the worker thread uses to report progress and notice cancellation for one job."""

    def __init__(self, job_id: str):
        """Bind to the jobs row id — progress/cancel state is looked up by it."""
        self.id = job_id

    def progress(self, pct: float, message: str = "") -> None:
        """Overwrite progress (0..1) and message on the job row; the SSE endpoint polls these
        fields every second."""
        db.grun("UPDATE jobs SET progress=?, message=? WHERE id=?", (round(pct, 4), message, self.id))

    def check_cancelled(self) -> None:
        """Raise CancelledError if cancel() was requested; the flag is one-shot, so the raised
        error marks the cancellation as noticed."""
        if self.id in _cancel:
            _cancel.discard(self.id)
            raise CancelledError()


class CancelledError(Exception):
    """Raised inside a job when the user cancels it; _run records status='cancelled' for it."""


def register(fn) -> None:
    """Install the async runner (pipeline.dispatch) every job executes through; set once at startup."""
    global _runner
    _runner = fn


def submit(kind: str, payload: dict | None = None) -> str:
    """Queue a job for the current user and start it on a daemon thread; returns the job id.
    Dedupe rules: a full scan/reindex joins the running full one (targeted path jobs always run,
    their id must mean their file), and a retag joins the running job with the identical payload —
    so re-ingesting a hot tag cannot stack retag jobs."""
    user = identity.current_user.get()
    if kind in ("scan", "reindex") and not (payload or {}).get("paths"):
        # full scans dedupe to the running one; targeted ingests (upload/reindex) always run —
        # their job id must mean their file. Torn edge sets are prevented by the ingest lock
        # in pipeline.dispatch. NOT LIKE excludes targeted jobs from matching.
        running = db.gone(
            "SELECT id FROM jobs WHERE user_slug=? AND kind IN ('scan','reindex')"
            " AND status IN ('queued','running') AND payload_json NOT LIKE '%\"paths\"%'",
            (user,),
        )
        if running:
            return running["id"]
    if kind == "retag":
        # one retag per tag at a time: a hot tag can be submitted on every ingest
        running = db.gone(
            "SELECT id FROM jobs WHERE user_slug=? AND kind='retag' AND status IN ('queued','running')"
            " AND payload_json=?",
            (user, json.dumps(payload or {})),
        )
        if running:
            return running["id"]
    if kind in ("reembed", "rechunk"):
        # the watcher re-checks every beat; one index-wide rebuild at a time per user
        running = db.gone(
            "SELECT id FROM jobs WHERE user_slug=? AND kind=? AND status IN ('queued','running')",
            (user, kind),
        )
        if running:
            return running["id"]
    job_id = uuid.uuid4().hex[:12]
    db.grun(
        "INSERT INTO jobs(id, user_slug, kind, payload_json) VALUES (?,?,?,?)",
        (job_id, user, kind, json.dumps(payload or {})),
    )
    audit("user", f"job_submit:{kind}", job_id, payload or {})
    # daemon thread per job: nothing to join at shutdown — main.startup marks the orphans
    # 'interrupted' on the next boot
    threading.Thread(target=_run, args=(job_id, kind, payload or {}, user), daemon=True).start()
    return job_id


def _run(job_id: str, kind: str, payload: dict, user: str) -> None:
    identity.current_user.set(user)  # threads don't inherit the request context
    db.grun("UPDATE jobs SET status='running' WHERE id=?", (job_id,))
    try:
        assert _runner, "no job runner registered"
        asyncio.run(_runner(kind, payload, Job(job_id)))  # fresh event loop per thread: jobs stay independent
        db.grun(
            "UPDATE jobs SET status='done', progress=1.0, finished_at=datetime('now') WHERE id=?",
            (job_id,),
        )
        audit("system", f"job_done:{kind}", job_id)
    except CancelledError:
        db.grun("UPDATE jobs SET status='cancelled', finished_at=datetime('now') WHERE id=?", (job_id,))
        audit("system", f"job_cancelled:{kind}", job_id)
    except Exception as e:
        db.grun(
            "UPDATE jobs SET status='error', error=?, finished_at=datetime('now') WHERE id=?",
            (f"{e}\n{traceback.format_exc()[-1500:]}", job_id),
        )
        audit("system", f"job_error:{kind}", job_id, {"error": str(e)})


def cancel(job_id: str, user: str) -> bool:
    """Flag a queued/running job for cancellation — the runner raises CancelledError at its next
    check_cancelled(). False when the job is already finished or belongs to another user."""
    row = db.gone("SELECT status FROM jobs WHERE id=? AND user_slug=?", (job_id, user))
    if row and row["status"] in ("queued", "running"):
        _cancel.add(job_id)
        return True
    return False


def get(job_id: str, user: str) -> dict | None:
    """The job row (status, progress, message, error) as a dict if it is the user's, else None."""
    row = db.gone("SELECT * FROM jobs WHERE id=? AND user_slug=?", (job_id, user))
    return dict(row) if row else None
