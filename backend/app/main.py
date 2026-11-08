"""App entry: FastAPI + background watcher + static frontend."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.middleware.gzip import GZipMiddleware

from . import config, db
from . import jobs as jobmod
from .audit import audit
from .pipeline import dispatch
from .routes import api

log = logging.getLogger("brain")
logging.basicConfig(level=logging.INFO)

FRONTEND_DIR = Path(os.environ.get("BRAIN_FRONTEND_DIR", "/frontend/dist"))

app = FastAPI(title="second-brain")
app.add_middleware(GZipMiddleware, minimum_size=1000)  # graph/notes payloads are JSON, gzip ~5x
app.include_router(api)


def _warmup() -> None:
    """Load both models into VRAM at boot so the first real request isn't a cold 30-60s load."""
    import asyncio

    from .ollama_client import chat, embed

    try:
        asyncio.run(embed(["warmup"], purpose="warmup"))
        asyncio.run(chat("hi", purpose="warmup", temperature=0.0))
        log.info("model warmup done")
    except Exception as e:
        log.warning("model warmup skipped: %s", e)


def _watcher() -> None:
    """Interval rescan. Ugly but honest: cheap, robust, no inotify edge cases."""
    while True:
        interval = config.get()["scan_interval_sec"]
        time.sleep(max(10, interval))
        running = db.one("SELECT id FROM jobs WHERE kind IN ('scan','reindex') AND status='running'")
        if not running:
            jobmod.submit("scan", {})
        else:
            log.info("watcher: scan already running, skipping")


@app.on_event("startup")
def startup() -> None:
    config.load()
    db.init()
    (config.DATA_DIR / "vault").mkdir(parents=True, exist_ok=True)
    # worker threads can't outlive the process: interrupted jobs are dead, not "running"
    killed = db.run(
        "UPDATE jobs SET status='error', error='interrupted by app restart',"
        " finished_at=datetime('now') WHERE status IN ('queued','running')"
    )
    if killed:
        audit("system", "jobs_interrupted", "", {"count": killed})
    # Read-only contract check (compose mounts :ro; in dev we warn only)
    sentinel = config.SOURCE_DIR / ".brain_write_test"
    try:
        sentinel.touch()
        sentinel.unlink()
        log.warning("source dir is WRITABLE — the brain never writes to it, but mount it read-only")
        audit("system", "ro_contract_warning", str(config.SOURCE_DIR))
    except OSError:
        pass
    jobmod.register(dispatch)
    threading.Thread(target=_warmup, daemon=True).start()
    threading.Thread(target=_watcher, daemon=True).start()
    audit("system", "startup", "", {"data_dir": str(config.DATA_DIR)})


if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
