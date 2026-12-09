"""HTTP API. Matches the frontend contract exactly; all routes under /api."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
import sqlite3
import tarfile
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import adapt, config, db, identity, organize, retrieval
from . import chat as chatmod
from . import domain as domainmod
from . import jobs as jobmod
from . import tags as tagmod
from .audit import audit
from .ingest.extractors import doc_date
from .ingest.scanner import safe_upload_name, unique_upload_name
from .ollama_client import health as ollama_health

api = APIRouter(prefix="/api")


class ScanBody(BaseModel):
    """POST /scan body: optional paths (folder-relative) + folder_id; both absent = full rescan."""

    paths: Optional[list[str]] = None
    folder_id: Optional[int] = None


class UserBody(BaseModel):
    """POST /users and /projects body: slug is the identity (and data dir name), display_name is cosmetic."""

    slug: str
    display_name: str = ""


class FolderBody(BaseModel):
    """POST /folders body: display name + a path relative to the mounted sources root ('.' = that root)."""

    name: str = ""
    path: str = "."  # relative to the mounted sources root


class TagBody(BaseModel):
    """POST /tags body: new tag name (cleaned to [a-z0-9-]) plus the meaning the retag LLM judges by."""

    name: str
    description: str = ""


class TagUpdate(BaseModel):
    """PUT /tags/{name} body: replacement description (re-tagging re-judges every note against it)."""

    description: str = ""


class NoteTagBody(BaseModel):
    """POST /notes/{slug}/tags body: tag name to attach, created on the spot when it is new."""

    name: str


class SearchBody(BaseModel):
    """POST /search body: query text plus optional tag names and a file-type filter."""

    query: str
    tags: Optional[list[str]] = None
    type: Optional[str] = None


class ChatBody(BaseModel):
    """POST /chat body: the user message; pass session_id to continue a chat, omit it to start one."""

    session_id: Optional[str] = None
    message: str


class ReindexBody(BaseModel):
    """POST /files/reindex body: one file's folder-relative path (folder_id disambiguates same names)."""

    path: str
    folder_id: Optional[int] = None


class OrganizeApplyBody(BaseModel):
    """POST /organize/apply body: proposal ids to apply; empty/omitted applies every pending proposal."""

    ids: Optional[list[int]] = None


class DrillBody(BaseModel):
    """POST /notes/drill body: slugs of the notes to decompose into part notes."""

    slugs: list[str]


class RefineBody(BaseModel):
    """POST /refine body: note slugs to validate; omit (or send {}) to validate every
    file-backed note without a verdict yet."""

    slugs: Optional[list[str]] = None


class ReviewBody(BaseModel):
    """POST /review body: one swipe — the suggestion shown, why, and action accept|reject."""

    note_slug: str
    suggestion: str
    reason: str = ""
    action: str  # accept | reject


class ClaimConfirmBody(BaseModel):
    """POST /claims/{id}/confirm body: optional endpoint overrides (note titles or slugs)
    for claims the normalizer could not bridge on its own."""

    src: Optional[str] = None
    dst: Optional[str] = None


# ---------- users / folders ----------


@api.get("/users")
def list_users():
    """Every user as {slug, display_name, created_at} (identity tagging, not authentication)."""
    return identity.list_users()


@api.post("/users")
def create_user(body: UserBody):
    """Register a user and create their data dir + empty brain; 400 on a bad slug or a duplicate."""
    try:
        identity.create_user(body.slug, body.display_name)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db.init()  # apply schema to the new user's DB (idempotent for the rest)
    audit("user", "user_create", body.slug)
    return {"slug": body.slug, "display_name": body.display_name}


@api.delete("/users/{slug}")
def delete_user(slug: str, confirm: str = ""):
    """Delete the user and ALL their data. Requires ?confirm=<slug>; 400 without it or for 'default'."""
    if confirm != slug:
        raise HTTPException(400, f"pass ?confirm={slug} to delete this user and ALL their data")
    try:
        identity.delete_user(slug)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    db._paths.pop(slug, None)
    audit("user", "user_delete", slug)
    return {"ok": True}


# ---------- projects ----------
# The product concept is a project (an isolated brain), not a user: thin aliases over the
# handlers above. The DB column stays user_slug; only the surface changes.


@api.get("/projects")
def list_projects():
    """Every project (an isolated brain) as {slug, display_name, created_at} — the user rows."""
    return identity.list_users()


@api.post("/projects")
def create_project(body: UserBody):
    """Create a project; alias of POST /users (400 on a bad or duplicate slug)."""
    return create_user(body)


@api.delete("/projects/{slug}")
def delete_project(slug: str, confirm: str = ""):
    """Delete a project and ALL its data; ?confirm=<slug> required (400 otherwise)."""
    return delete_user(slug, confirm)


@api.get("/folders")
def list_folders():
    """The current user's source folders: id, name, root and last_scan_at."""
    return identity.folders_for()


@api.post("/folders")
def add_folder(body: FolderBody):
    """Register a folder under the sources root (path is relative to it) and return its row;
    400 if the path escapes the root or is not a directory."""
    try:
        row = identity.add_folder(identity.current_user.get(), body.name, body.path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except sqlite3.IntegrityError as e:  # UNIQUE(user_slug, root): adding it twice is a 400, not a 500
        raise HTTPException(400, "folder already registered") from e
    audit("user", "folder_add", row["root"], {"name": row["name"]})
    return row


@api.delete("/folders/{fid}")
def remove_folder(fid: int):
    """Unregister a folder; its files go stale and its notes follow (history is kept — re-adding
    the folder re-scans fresh). 404 when the folder is not this user's."""
    user = identity.current_user.get()
    folder = identity.folder_by_id(fid, user)
    if not folder:
        raise HTTPException(404, "folder not found")
    identity.remove_folder(user, fid)
    # keep history: files go stale (re-adding the folder re-scans fresh), notes follow
    db.run("UPDATE files SET status='stale' WHERE folder_id=?", (fid,))
    db.run("UPDATE notes SET stale=1 WHERE file_id IN (SELECT id FROM files WHERE folder_id=?)", (fid,))
    audit("user", "folder_remove", folder["root"])
    return {"ok": True}


@api.get("/backup")
def backup():
    """Consistent snapshot of the user's whole brain (SQLite backup API for the db, then tar.gz)."""
    user = identity.current_user.get()
    udir = identity.user_dir(user)

    def gen():
        tmp = tempfile.NamedTemporaryFile(prefix="brain-backup-", suffix=".db", delete=False)
        tmp.close()
        try:
            with db.conn() as src:
                dst = sqlite3.connect(tmp.name)
                src.backup(dst)  # online-consistent copy, safe while WAL is live
                dst.close()
            with tempfile.TemporaryFile() as buf:
                with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                    tar.add(tmp.name, arcname="brain.db")
                    # folder/user registry lives in global.db (shared); snapshot just this
                    # user's rows as JSON so a restore can re-register their folders
                    reg = json.dumps({"user": user, "folders": identity.folders_for(user)}).encode()
                    ti = tarfile.TarInfo("folders.json")
                    ti.size = len(reg)
                    tar.addfile(ti, io.BytesIO(reg))
                    for side in ("vault", "uploads", "organized", "config.toml"):
                        p = udir / side
                        if p.exists():
                            tar.add(p, arcname=side)
                buf.seek(0)
                while chunk := buf.read(1 << 20):
                    yield chunk
        finally:
            os.unlink(tmp.name)

    name = f"second-brain-{user}.tar.gz"
    return StreamingResponse(
        gen(),
        media_type="application/gzip",
        headers={"Content-Disposition": f"attachment; filename={name}"},
    )


# ---------- health / stats / settings ----------


@api.get("/health")
async def health():
    """Liveness + version + ollama status: ok, ready (configured models pulled yet) and the model list."""
    from . import __version__

    oh = await ollama_health()
    return {"ok": True, "version": __version__, "ollama": oh}


@api.get("/stats")
def stats():
    """Row counts in this brain: files, notes, chunks, tags, edges, llm_runs, audit_events."""

    def c(table):
        return db.one(f"SELECT COUNT(*) AS n FROM {table}")["n"]

    return {
        "files": c("files"),
        "notes": c("notes"),
        "chunks": c("chunks"),
        "tags": c("tags"),
        "edges": c("edges"),
        "llm_runs": c("llm_runs"),
        "audit_events": c("audit_log"),
    }


@api.get("/settings")
def get_settings():
    """The public subset of this user's config: models, thresholds, scan interval, graph layout."""
    return config.public_settings()


@api.put("/settings")
def put_settings(body: dict):
    """Merge and persist settings to the user's TOML and return the changed subset; 400 on an
    unknown key or a wrong type."""
    try:
        cfg = config.patch(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    audit("user", "settings_change", "", body)
    keys = (
        "models",
        "threshold_vector_hit",
        "threshold_semantic_edge",
        "retag_shortlist",
        "scan_interval_sec",
        "scan_batch_limit",
        "refine_on_ingest",
    )
    return {k: cfg[k] for k in keys}


# ---------- jobs ----------


@api.post("/scan")
def scan(body: ScanBody | None = None):
    """Queue a scan job and return {job_id}; without paths it is a full rescan (deduped to a
    running one), with paths it ingests exactly those files."""
    return {"job_id": jobmod.submit("scan", (body or ScanBody()).dict(exclude_none=True))}


@api.get("/jobs")
def list_jobs(limit: int = 20):
    """This user's jobs, newest first (up to limit): id, kind, status, progress, message, error."""
    return [
        dict(r)
        for r in db.gq(
            "SELECT * FROM jobs WHERE user_slug=? ORDER BY created_at DESC LIMIT ?",
            (identity.current_user.get(), limit),
        )
    ]


@api.get("/jobs/{job_id}")
def get_job(job_id: str):
    """One job's row (kind, status, progress 0..1, message, error); 404 if unknown or another user's."""
    j = jobmod.get(job_id, identity.current_user.get())
    if not j:
        raise HTTPException(404, "job not found")
    return j


@api.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    """Ask a queued/running job to stop (it halts at its next checkpoint); 400 when already done."""
    if not jobmod.cancel(job_id, identity.current_user.get()):
        raise HTTPException(400, "job not cancellable")
    return {"ok": True}


@api.get("/jobs/{job_id}/events")
async def job_events(job_id: str):
    """Server-sent events: {progress, message, status} once a second until the job finishes
    (capped ~100 min); an unknown job emits an error event and closes."""
    user = identity.current_user.get()

    async def stream():
        for _ in range(6000):  # ~100 min max
            j = jobmod.get(job_id, user)
            if not j:
                yield 'data: {"error": "not found"}\n\n'
                return
            payload = json.dumps({"progress": j["progress"], "message": j["message"], "status": j["status"]})
            yield f"data: {payload}\n\n"
            if j["status"] not in ("queued", "running"):
                return
            await asyncio.sleep(1)

    return StreamingResponse(stream(), media_type="text/event-stream")


# ---------- files ----------


@api.get("/files")
def list_files(folder_id: Optional[int] = None):
    """Every file (optionally one folder): path, type, size, status, sha256, error and the slug
    of its current note (null until indexed)."""
    folders = {f["id"]: f["name"] for f in identity.folders_for()}
    where, params = (" WHERE f.folder_id=?", (folder_id,)) if folder_id else ("", ())
    rows = db.q(
        "SELECT f.path, f.folder_id, f.type, f.size, f.status, f.sha256, f.error,"
        " n.slug AS note_slug"
        " FROM files f LEFT JOIN notes n ON n.file_id=f.id AND n.stale=0 AND n.level=0"
        + where
        + " ORDER BY f.path",
        params,
    )
    return [{**dict(r), "folder": folders.get(r["folder_id"], "?")} for r in rows]


@api.get("/files/duplicates")
def file_duplicates():
    """Content-identical files grouped by sha256 (stale copies excluded); each group lists
    folder + path per copy."""
    folders = {f["id"]: f["name"] for f in identity.folders_for()}
    rows = db.q(
        "SELECT sha256, folder_id, path FROM files WHERE status!='stale' AND sha256 IN"
        " (SELECT sha256 FROM files WHERE status!='stale' GROUP BY sha256 HAVING COUNT(*)>1)"
        " ORDER BY sha256, path"
    )
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(r["sha256"], []).append(
            {"folder": folders.get(r["folder_id"], "?"), "path": r["path"]}
        )
    return [{"sha256": k, "files": v} for k, v in groups.items()]


MAX_UPLOAD_BYTES = 200 * 1024 * 1024


@api.post("/files/upload")
async def upload_file(file: UploadFile):
    """Save into the user's uploads folder and ingest it like a scanned file."""
    try:
        name = safe_upload_name(file.filename or "")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    folder = identity.ensure_uploads_folder(identity.current_user.get())
    name = unique_upload_name(Path(folder["root"]), name)  # never replace an earlier upload
    dest = Path(folder["root"]) / name
    tmp = dest.with_name(dest.name + ".part")  # .part is ignored by the scanner walk
    size = 0
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, f"file exceeds {MAX_UPLOAD_BYTES >> 20} MB")
                out.write(chunk)
        tmp.replace(dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    audit("user", "file_upload", name, {"size": size, "folder": folder["name"]})
    return {
        "job_id": jobmod.submit("scan", {"paths": [name], "folder_id": folder["id"]}),
        "path": name,
        "folder_id": folder["id"],
    }


@api.post("/files/reindex")
def reindex(body: ReindexBody):
    """Queue a re-ingest of one known file and return {job_id}; 404 for an unknown path."""
    if body.folder_id:
        row = db.one(
            "SELECT id, folder_id FROM files WHERE folder_id=? AND path=?", (body.folder_id, body.path)
        )
    else:
        # same relpath in several folders: first row wins — folder_id is the disambiguator
        row = db.one("SELECT id, folder_id FROM files WHERE path=? LIMIT 1", (body.path,))
    if not row:
        raise HTTPException(404, "unknown file path")
    return {"job_id": jobmod.submit("reindex", {"paths": [body.path], "folder_id": row["folder_id"]})}


# ---------- notes / graph ----------


@api.get("/notes")
def list_notes():
    """Current (non-stale) notes: slug, title, summary, level, created_at, parent slug and the
    accepted tag names, ordered by level then newest."""
    rows = db.q(
        "SELECT n.slug, n.title, n.summary, n.level, n.created_at,"
        " p.slug AS parent,"
        " (SELECT json_group_array(t.name) FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
        "   WHERE nt.note_id=n.id AND nt.pending=0) AS tags"
        " FROM notes n LEFT JOIN notes p ON p.id=n.parent_id"
        " WHERE n.stale=0 ORDER BY n.level, n.created_at DESC"
    )
    return [{**dict(r), "tags": json.loads(r["tags"])} for r in rows]


@api.post("/notes/drill")
def drill_notes(body: DrillBody):
    """Queue a drill job decomposing the given notes into part notes (duplicates drill once);
    404 listing any unknown slug."""
    found = (
        db.q(f"SELECT slug FROM notes WHERE slug IN ({','.join('?' * len(body.slugs))})", body.slugs)
        if body.slugs
        else []
    )
    if {r["slug"] for r in found} != set(body.slugs):
        unknown = sorted(set(body.slugs) - {r["slug"] for r in found})
        raise HTTPException(404, f"unknown slugs: {unknown}")
    slugs = list(dict.fromkeys(body.slugs))  # a duplicated slug drills once, not twice
    return {"job_id": jobmod.submit("drill", {"slugs": slugs})}


# ---------- review (swipe) ----------


@api.get("/review/next")
async def review_next(exclude: Optional[str] = None):
    """Next review card — the oldest pending tag proposal first, else an LLM suggestion —
    skipping exclude (comma-separated slugs) and recently reviewed notes; {empty: true} when done."""
    from . import review

    return await review.next_card([s for s in (exclude or "").split(",") if s])


@api.post("/review")
def review_record(body: ReviewBody):
    """Record one swipe: accept links the tag (creating it if needed), reject removes it;
    undoable via /review/undo. 400 on a bad action or unknown note."""
    from . import review

    try:
        return review.record(body.note_slug, body.suggestion, body.reason, body.action)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.post("/review/undo")
def review_undo():
    """Undo the most recent swipe from its snapshot; ok=false when there is nothing to undo."""
    from . import review

    return review.undo()


@api.get("/review/history")
def review_history(limit: int = Query(50, le=200), offset: int = 0):
    """Swipes, newest first, paged by limit (max 200) and offset, with the running total."""
    from . import review

    return review.history(limit, offset)


# ---------- claims / patterns / enrichment (AI-layer review) ----------


@api.get("/claims")
def list_claims(status: str = "proposed", limit: int = Query(100, le=500)):
    """AI-extracted claims with one status — 'proposed' (the review queue) by default.
    Each row carries its raw terms, the bridged notes when known, and the quote evidence."""
    from . import normalize

    return normalize.queue(status, limit)


@api.post("/claims/{cid}/confirm")
def confirm_claim(cid: int, body: Optional[ClaimConfirmBody] = None):
    """Confirm a proposed claim: optionally override either endpoint (note title or slug),
    then it is bridged and projected into the graph as a typed edge."""
    from . import normalize

    try:
        return normalize.confirm(cid, body.src if body else None, body.dst if body else None)
    except KeyError as e:
        raise HTTPException(404, "claim not found") from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.post("/claims/{cid}/reject")
def reject_claim(cid: int):
    """Reject a proposed claim; it stays recorded (provenance) but never joins the graph."""
    from . import normalize

    try:
        return normalize.reject(cid)
    except KeyError as e:
        raise HTTPException(404, "claim not found") from e


@api.get("/patterns")
def list_patterns():
    """Relation chains that recur across several documents — mined weak signals."""
    from . import patterns

    return patterns.listing()


@api.get("/enrichment")
def list_enrichment(limit: int = Query(50, le=200)):
    """External concept layer: Wikipedia summaries for claim terms, bridged to notes."""
    from . import enrich

    return enrich.listing(limit)


@api.post("/enrichment")
def run_enrichment():
    """Queue the enrichment job (fetch external summaries for claim terms, bridge to notes)."""
    return {"job_id": jobmod.submit("enrich", {})}


# ---------- refinement (validation of notes against their sources) ----------


@api.get("/validations")
def list_validations(verdict: str = "", limit: int = Query(50, le=200)):
    """Latest validation per note, newest first; ?verdict=validated|questionable|refuted
    narrows to one verdict. Each row carries the issues found and the staged refined summary."""
    from . import refine

    return refine.listing(verdict, limit)


@api.post("/refine")
def run_refine(body: Optional[RefineBody] = None):
    """Queue the refinement phase: validate the given note slugs (or every file-backed note
    without a verdict yet) against their source text."""
    return {"job_id": jobmod.submit("refine", {"slugs": body.slugs if body else None})}


@api.get("/notes/{slug}/validation")
def note_validation(slug: str):
    """A note's latest refinement verdict, issues and staged refined summary (empty verdict
    when the note was never validated)."""
    from . import refine

    return refine.for_note(slug) or {"verdict": "", "issues": [], "refined_summary": "", "status": ""}


@api.post("/notes/{slug}/validate")
async def note_validate_now(slug: str):
    """Run the validation for one note now (instead of waiting for ingest/refine) and return
    the stored result. 404 on unknown notes; {skipped: reason} when nothing could be checked."""
    from . import refine

    n = db.one("SELECT id FROM notes WHERE slug=? AND stale=0", (slug,))
    if not n:
        raise HTTPException(404, "note not found")
    try:
        return await refine.validate_note(n["id"])
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.post("/validations/{vid}/accept")
async def accept_validation(vid: int):
    """Accept a staged refined summary: it replaces the note's summary, the note is
    re-embedded and the validation marked applied. 400 when missing or already resolved."""
    from . import refine

    try:
        return await refine.accept(vid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.post("/validations/{vid}/reject")
def reject_validation(vid: int):
    """Dismiss a staged refined summary; the note keeps its current wording. 400 when
    missing or already resolved."""
    from . import refine

    try:
        return refine.reject(vid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.get("/notes/{slug}")
def get_note(slug: str):
    """Full note: body markdown, accepted tags with confidence/rationale, backlinks, parent +
    children, and source provenance (path, sha256, page count). 404 when unknown."""
    n = db.one(
        "SELECT n.*, f.path AS src_path, f.sha256, f.meta_json FROM notes n"
        " LEFT JOIN files f ON f.id=n.file_id WHERE n.slug=?",
        (slug,),
    )
    if not n:
        raise HTTPException(404, "note not found")
    adapt.record("view", [slug])
    from .ingest.linker import backlinks

    meta = json.loads(n["meta_json"] or "{}")
    tags = [
        dict(r)
        for r in db.q(
            "SELECT t.name, nt.confidence, nt.rationale, nt.actor, nt.pending FROM note_tags nt"
            " JOIN tags t ON t.id=nt.tag_id WHERE nt.note_id=? AND nt.pending=0",
            (n["id"],),
        )
    ]
    children = [
        dict(r)
        for r in db.q(
            "SELECT slug, title, summary FROM notes WHERE parent_id=? AND stale=0 ORDER BY id", (n["id"],)
        )
    ]
    parent = db.one("SELECT slug, title FROM notes WHERE id=?", (n["parent_id"],)) if n["parent_id"] else None
    return {
        "slug": n["slug"],
        "title": n["title"],
        "summary": n["summary"],
        "body_md": n["body_md"],
        "tags": tags,
        "backlinks": backlinks(n["id"]),
        "level": n["level"] or 0,
        "parent": dict(parent) if parent else None,
        "children": children,
        "source": {"path": n["src_path"], "sha256": n["sha256"], "page_count": meta.get("page_count", 1)},
    }


@api.get("/notes/{slug}/path")
def note_path(slug: str, to: str = Query(...), max_hops: int = Query(4, le=6)):
    """Shortest chain of connections between two notes across every edge kind (multi-hop
    reasoning). 404 on unknown notes; hops=null when the pair is not connected in range."""
    from .ingest.linker import find_path

    a = db.one("SELECT id FROM notes WHERE slug=? AND stale=0", (slug,))
    b = db.one("SELECT id FROM notes WHERE slug=? AND stale=0", (to,))
    if not a or not b:
        raise HTTPException(404, f"note not found: {slug if not a else to}")
    return find_path(a["id"], b["id"], max_hops) or {"hops": None, "steps": []}


@api.get("/notes/{slug}/neighborhood")
def note_neighborhood(slug: str, hops: int = Query(1, le=3), kinds: Optional[str] = None):
    """Subgraph around a note up to N hops as Markdown triplets + node list. kinds is a
    comma-separated edge-kind filter (link, similar, related, used-together, a typed predicate)."""
    from .ingest.linker import neighborhood

    n = db.one("SELECT id FROM notes WHERE slug=? AND stale=0", (slug,))
    if not n:
        raise HTTPException(404, "note not found")
    klist = [k.strip() for k in kinds.split(",") if k.strip()] if kinds else None
    return neighborhood(n["id"], hops, klist)


@api.get("/graph")
def graph(tag: Optional[str] = None):
    """Graph payload {nodes, links} for the client. Nodes carry tags, level, parent, degree and
    a resolved date (metadata date > mtime > created_at); ?tag= limits nodes to one tag, and
    links are only the edges whose both endpoints are included."""
    note_sql = (
        "SELECT n.id, n.slug, n.title, n.level, n.created_at, n.validation_status, p.slug AS parent,"
        " f.meta_json, f.mtime"
        " FROM notes n LEFT JOIN notes p ON p.id=n.parent_id LEFT JOIN files f ON f.id=n.file_id"
        " WHERE n.stale=0"
    )
    params: list = []
    if tag:
        note_sql += (
            " AND n.id IN (SELECT nt.note_id FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            " WHERE t.name=? AND nt.pending=0)"
        )
        params.append(tag)
    notes = db.q(note_sql, params)
    # parent note's implied edge: parent<->child shown as structural link client-side
    ids = {n["id"] for n in notes}
    tag_rows = db.q(
        "SELECT nt.note_id, t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id WHERE nt.pending=0"
    )
    note_tags: dict[int, list[str]] = {}
    for r in tag_rows:
        note_tags.setdefault(r["note_id"], []).append(r["name"])
    edges = db.q(
        "SELECT e.src_note, e.dst_note, e.kind, e.weight, n1.slug AS src, n2.slug AS dst"
        " FROM edges e JOIN notes n1 ON n1.id=e.src_note JOIN notes n2 ON n2.id=e.dst_note"
    )
    degrees: dict[int, int] = {}
    links = []
    # degree counts only edges whose both ends survived the tag filter, so it matches
    # the graph the client actually renders
    for e in edges:
        if e["src_note"] in ids and e["dst_note"] in ids:
            links.append({"source": e["src"], "target": e["dst"], "kind": e["kind"], "weight": e["weight"]})
            degrees[e["src_note"]] = degrees.get(e["src_note"], 0) + 1
            degrees[e["dst_note"]] = degrees.get(e["dst_note"], 0) + 1
    nodes = [
        {
            "id": n["slug"],
            "title": n["title"],
            "tags": note_tags.get(n["id"], []),
            "level": n["level"] or 0,
            "parent": n["parent"],
            "degree": degrees.get(n["id"], 0),
            "validation": n["validation_status"] or "",
            "date": doc_date(n["meta_json"], n["mtime"] or 0, n["created_at"] or ""),
        }
        for n in notes
    ]
    return {"nodes": nodes, "links": links}


@api.post("/graph/evolve")
def graph_evolve():
    """Run the self-evolution pass now instead of waiting for the watcher's timer."""
    return {"job_id": jobmod.submit("evolve", {})}


@api.post("/graph/consolidate")
def graph_consolidate():
    """Run the slow consolidation pass now (community summaries + link prediction)
    instead of waiting for the daily watcher beat."""
    return {"job_id": jobmod.submit("consolidate", {})}


@api.get("/domain")
def domain_overview(limit: int = 50):
    """The corpus map: documents + dates, breakdown facets, key ideas, connections, tags."""
    return domainmod.overview(limit)


# ---------- search ----------


@api.post("/search")
async def search(body: SearchBody):
    """Hybrid full-text + semantic search; returns chunk hits with snippet, score, note slug,
    file path and page. tags/type narrow the results. Every search leaves usage signals."""
    rows = await retrieval.search(body.query, tags=body.tags, ftype=body.type)
    adapt.record(
        "search_hit",
        [r["note_slug"] for r in rows if r.get("note_slug")],
        session=adapt.norm_query(body.query),
        query=body.query,
    )
    return rows


# ---------- tags ----------


@api.get("/tags")
def list_tags():
    """Tags with description and accepted/pending note counts, most-used first."""
    return [
        dict(r)
        for r in db.q(
            "SELECT t.name, t.description, t.created_by,"
            " SUM(CASE WHEN nt.pending=0 THEN 1 ELSE 0 END) AS note_count,"
            " SUM(CASE WHEN nt.pending=1 THEN 1 ELSE 0 END) AS pending_count"
            " FROM tags t LEFT JOIN note_tags nt ON nt.tag_id=t.id"
            " GROUP BY t.id ORDER BY note_count DESC"
        )
    ]


@api.get("/tags/proposals")
def list_proposals():
    """Pending (unreviewed) tag proposals: note slug, note title, tag name."""
    return [
        dict(r)
        for r in db.q(
            "SELECT n.slug AS note_slug, n.title AS note_title, t.name FROM note_tags nt"
            " JOIN notes n ON n.id=nt.note_id JOIN tags t ON t.id=nt.tag_id WHERE nt.pending=1"
        )
    ]


@api.post("/tags")
def create_tag(body: TagBody):
    """Create a tag and queue a corpus-wide retag job that re-judges it against every note;
    returns {name, retag_job_id}."""
    name, job_id = tagmod.create_tag(body.name, body.description)
    return {"name": name, "retag_job_id": job_id}


@api.put("/tags/{name}")
def update_tag_ep(name: str, body: TagUpdate):
    """Replace a tag's description and queue a retag under the new meaning; 404 for unknown
    tags. Returns {name, retag_job_id}."""
    if not db.one("SELECT id FROM tags WHERE name=?", (name,)):
        raise HTTPException(404, "tag not found")
    _, job_id = tagmod.update_tag(name, body.description)
    return {"name": name, "retag_job_id": job_id}


@api.delete("/tags/{name}")
def delete_tag_ep(name: str):
    """Delete a tag and all its note links (cascade)."""
    tagmod.delete_tag(name)
    return {"ok": True}


@api.post("/tags/proposals/{note_slug}/{name}/accept")
def accept_proposal(note_slug: str, name: str):
    """Confirm a pending tag proposal: the link becomes user-accepted (pending=0)."""
    tagmod.resolve_proposal(note_slug, name, accept=True)
    return {"ok": True}


@api.post("/tags/proposals/{note_slug}/{name}/reject")
def reject_proposal(note_slug: str, name: str):
    """Drop a pending tag proposal (confirmed links survive this)."""
    tagmod.resolve_proposal(note_slug, name, accept=False)
    return {"ok": True}


@api.post("/notes/{slug}/tags")
def add_note_tag(slug: str, body: NoteTagBody):
    """Attach a tag to one note now (created if new) without a corpus-wide retag; 404 for
    unknown notes. Returns the cleaned {name}."""
    if not db.one("SELECT id FROM notes WHERE slug=?", (slug,)):
        raise HTTPException(404, "note not found")
    return {"name": tagmod.add_note_tag(slug, body.name)}


@api.delete("/notes/{slug}/tags/{name}")
def remove_note_tag(slug: str, name: str):
    """Detach a tag from a note (the tag itself stays in the catalog)."""
    tagmod.remove_note_tag(slug, name)
    return {"ok": True}


# ---------- chat ----------


@api.post("/chat")
async def chat_ep(body: ChatBody):
    """One RAG chat turn: retrieved context, a grounded answer with [n] citations, and the
    citations themselves. Continues body.session_id or starts a new chat when omitted."""
    return await chatmod.ask(body.message, body.session_id)


@api.get("/chat/sessions")
def chat_sessions():
    """Past chat sessions with message counts and last activity, newest first."""
    return chatmod.session_list()


@api.get("/chat/sessions/{sid}")
def chat_session(sid: str):
    """One session's messages in order with parsed citations; 404 for unknown sessions."""
    try:
        return chatmod.session_messages(sid)
    except KeyError:
        raise HTTPException(404, "session not found") from None


# ---------- audit ----------


@api.get("/audit")
def audit_list(
    actor: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    """Audit events, newest first, filterable by actor/action and paged (limit ≤ 1000); rows
    carry parsed payloads alongside the unfiltered total."""
    where, params = "", []
    if actor:
        where += " AND actor=?"
        params.append(actor)
    if action:
        where += " AND action=?"
        params.append(action)
    rows = db.q(
        f"SELECT * FROM audit_log WHERE 1=1{where} ORDER BY id DESC LIMIT ? OFFSET ?",
        (*params, limit, offset),
    )
    total = db.one(f"SELECT COUNT(*) AS n FROM audit_log WHERE 1=1{where}", params)["n"]
    return {"rows": [{**dict(r), "payload": json.loads(r["payload_json"])} for r in rows], "total": total}


@api.get("/audit/export")
def audit_export(format: str = "jsonl"):
    """Streams row-by-row: a year of audit events must not become one in-memory string."""

    def stream():
        with db.conn() as c:
            cur = c.execute("SELECT * FROM audit_log ORDER BY id")
            if format == "csv":
                buf = io.StringIO()
                w = csv.writer(buf)
                w.writerow(["id", "ts", "actor", "action", "subject", "payload"])
                batch = 0
                for r in cur:
                    w.writerow([r["id"], r["ts"], r["actor"], r["action"], r["subject"], r["payload_json"]])
                    batch += 1
                    if batch >= 1000:
                        yield buf.getvalue()
                        buf.seek(0)
                        buf.truncate(0)
                        batch = 0
                yield buf.getvalue()
            else:
                for r in cur:
                    yield json.dumps({k: r[k] for k in r.keys()}) + "\n"

    media = "text/csv" if format == "csv" else "application/x-ndjson"
    name = "audit.csv" if format == "csv" else "audit.jsonl"
    return StreamingResponse(
        stream(), media_type=media, headers={"Content-Disposition": f"attachment; filename={name}"}
    )


# ---------- organize ----------


@api.post("/organize/propose")
async def organize_propose(count: int = 25):
    """Ask the LLM for organized destinations for up to count unorganized notes and store them
    as proposals; returns how many were made."""
    made = await organize.propose(count)
    return {"proposals": made}


@api.get("/organize/proposals")
def organize_proposals():
    """Pending move proposals: id, src_path, dst_path, rationale (status='proposed' only)."""
    return [
        dict(r)
        for r in db.q(
            "SELECT id, src_path, dst_path, rationale, status FROM file_organization"
            " WHERE status='proposed' ORDER BY id DESC"
        )
    ]


@api.post("/organize/apply")
def organize_apply(body: OrganizeApplyBody):
    """Queue a job that copies the given proposals (or all pending) into the user's organized/
    tree — sources are never touched. Returns {job_id}."""
    return {"job_id": jobmod.submit("organize", {"ids": body.ids} if body.ids else {})}


@api.post("/organize/proposals/{pid}/reject")
def organize_reject(pid: int):
    """Mark one proposal rejected so it will never be applied."""
    db.run("UPDATE file_organization SET status='rejected' WHERE id=?", (pid,))
    audit("user", "organize_reject", str(pid))
    return {"ok": True}
