"""App entry: FastAPI + background watcher + static frontend."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.types import Scope

from . import config, db, identity
from . import jobs as jobmod
from .audit import audit
from .ingest import scanner
from .pipeline import dispatch, rechunk_needed, reembed_needed
from .routes import api

log = logging.getLogger("brain")
logging.basicConfig(level=logging.INFO)


class SPAStaticFiles(StaticFiles):
    """html=True has no client-route fallback: a hard refresh of /graph must serve index.html.
    /api/* misses keep their real JSON 404 (the router runs before this mount, but the mount
    still sees any /api path no route claimed)."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        """Serve index.html for unknown non-API paths so client-side routes survive a hard
        refresh; /api misses keep their real JSON 404."""
        try:
            resp = await super().get_response(path, scope)
        except HTTPException as e:
            if e.status_code != 404 or path.startswith("api/"):
                raise
            resp = await super().get_response("index.html", scope)
            path = "index.html"
        # a cached shell outlives a redeploy and strands the browser on the old bundle
        # ("." is Starlette's normalized root path)
        if path in ("", ".") or path.endswith("/") or path.endswith(".html"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp


FRONTEND_DIR = Path(os.environ.get("BRAIN_FRONTEND_DIR", "/frontend/dist"))

app = FastAPI(title="second-brain")
app.add_middleware(GZipMiddleware, minimum_size=1000)  # graph/notes payloads are JSON, gzip ~5x


@app.middleware("http")
async def user_ctx(request: Request, call_next):
    """Scope the request to a project. The header is identity tagging, NOT auth (see SECURITY.md).
    `?brain_project=` is accepted as a fallback for browser downloads (window.open).
    (The DB column is still user_slug; the product concept is a project.)"""
    if not request.url.path.startswith("/api"):
        return await call_next(request)
    slug = (
        request.headers.get("x-brain-project")
        or request.headers.get("x-brain-user")
        or request.query_params.get("brain_project")
        or request.query_params.get("brain_user")
        or "default"
    )
    if slug != "default" and not identity.user_exists(slug):
        return JSONResponse({"detail": f"unknown project: {slug}"}, status_code=400)
    token = identity.current_user.set(slug)
    try:
        return await call_next(request)
    finally:
        identity.current_user.reset(token)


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


_last_scan: dict[str, float] = {}
_last_sig: dict[str, tuple] = {}
_last_heal: dict[str, float] = {}
_last_evolve: dict[str, float] = {}
_last_consolidate: dict[str, float] = {}
EVOLVE_INTERVAL_SEC = 600  # self-evolution pass: recompute connections when idle
HEAL_INTERVAL_SEC = 600  # how often the watcher chases errored/un-indexed files on an unchanged tree
CONSOLIDATE_INTERVAL_SEC = 86400  # the slow loop: community summaries + link prediction (LLM-heavy)


def _errored_recently(kind: str, slug: str) -> bool:
    """True when this user's last job of this kind failed within the hour (auto-heal backs
    off instead of re-queueing a known-broken job every beat)."""
    return bool(
        db.gone(
            "SELECT id FROM jobs WHERE kind=? AND user_slug=? AND status='error'"
            " AND finished_at > datetime('now', '-1 hour')",
            (kind, slug),
        )
    )


def _watcher() -> None:
    """Interval rescan per user (per-user interval honored via _last_scan), plus a
    periodic evolve pass so the graph refines itself with no user action.
    Ugly but honest: cheap, robust, no inotify edge cases."""
    while True:
        time.sleep(60)
        now = time.time()
        for u in identity.list_users():
            slug = u["slug"]
            if not identity.folders_for(slug):
                continue
            if db.gone(
                "SELECT id FROM jobs WHERE kind IN ('scan','reindex') AND status='running' AND user_slug=?",
                (slug,),
            ):
                continue
            token = identity.current_user.set(slug)
            try:
                interval = max(10, config.get()["scan_interval_sec"])
                if now - _last_scan.get(slug, 0) >= interval:
                    sig = tuple(
                        scanner.tree_signature(Path(f["root"]))
                        for f in identity.folders_for(slug)
                        if Path(f["root"]).is_dir()
                    )
                    # idle: nothing changed on disk and nothing is left to retry -> no job,
                    # no job row, no audit row. Un-indexed (errored) files are chased on a
                    # slower beat: a permanently broken file must not re-extract every tick.
                    if sig != _last_sig.get(slug):
                        jobmod.submit("scan", {})
                    elif scanner.has_unindexed() and now - _last_heal.get(slug, 0) >= HEAL_INTERVAL_SEC:
                        jobmod.submit("scan", {})
                        _last_heal[slug] = now
                    _last_sig[slug] = sig
                    _last_scan[slug] = now
                if now - _last_evolve.get(slug, 0) >= EVOLVE_INTERVAL_SEC:
                    if not db.gone(
                        "SELECT id FROM jobs WHERE kind='evolve' AND status IN ('queued','running')"
                        " AND user_slug=?",
                        (slug,),
                    ):
                        jobmod.submit("evolve", {})
                        _last_evolve[slug] = now
                if now - _last_consolidate.get(slug, 0) >= CONSOLIDATE_INTERVAL_SEC:
                    if not db.gone(
                        "SELECT id FROM jobs WHERE kind='consolidate' AND status IN ('queued','running')"
                        " AND user_slug=?",
                        (slug,),
                    ):
                        jobmod.submit("consolidate", {})
                        _last_consolidate[slug] = now
                # self-healing: the embedding model/prefix changed -> one re-embed pass;
                # child granularity changed -> one rechunk pass (it re-embeds itself).
                # submit dedupes to the running one; a kind whose last run just errored is
                # left alone (resubmitting every beat cannot fix a broken config and churns
                # the queue) — it retries after the hour, or on any manual run
                if rechunk_needed() and not _errored_recently("rechunk", slug):
                    jobmod.submit("rechunk", {})
                elif reembed_needed() and not _errored_recently("reembed", slug):
                    jobmod.submit("reembed", {})
            finally:
                identity.current_user.reset(token)


@app.on_event("startup")
def startup() -> None:
    """Init every user's DB, fail jobs orphaned by the restart (their threads died with it),
    warn about folders mounted writable (the read-only contract), then start the model warmup
    and the background watcher threads."""
    identity.ensure()
    db.init()
    # worker threads can't outlive the process: interrupted jobs are dead, not "running"
    killed = db.grun(
        "UPDATE jobs SET status='error', error='interrupted by app restart',"
        " finished_at=datetime('now') WHERE status IN ('queued','running')"
    )
    if killed:
        audit("system", "jobs_interrupted", "", {"count": killed})
    # Read-only contract check per folder (compose mounts :ro; in dev we warn only)
    for u in identity.list_users():
        token = identity.current_user.set(u["slug"])
        try:
            for f in identity.folders_for(u["slug"]):
                root = Path(f["root"]).resolve()
                if root.is_relative_to(identity.user_dir(u["slug"]).resolve()):
                    continue  # uploads/ is writable by design; only mounts get probed
                sentinel = root / ".brain_write_test"
                try:
                    sentinel.touch()
                    sentinel.unlink()
                    log.warning(
                        "folder %s is WRITABLE — the brain never writes to it; mount it read-only",
                        f["root"],
                    )
                    audit("system", "ro_contract_warning", f["root"])
                except OSError:
                    pass
        finally:
            identity.current_user.reset(token)
    jobmod.register(dispatch)
    threading.Thread(target=_warmup, daemon=True).start()
    threading.Thread(target=_watcher, daemon=True).start()
    audit("system", "startup", "", {"data_dir": str(config.DATA_DIR)})


if FRONTEND_DIR.is_dir():
    app.mount("/", SPAStaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")
