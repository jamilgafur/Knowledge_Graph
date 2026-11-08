"""HTTP API. Matches the frontend contract exactly; all routes under /api."""

from __future__ import annotations

import asyncio
import csv
import io
import json
from typing import Optional

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from . import chat as chatmod
from . import config, db, organize, retrieval
from . import jobs as jobmod
from . import tags as tagmod
from .audit import audit
from .ollama_client import health as ollama_health

api = APIRouter(prefix="/api")


class ScanBody(BaseModel):
    paths: Optional[list[str]] = None


class TagBody(BaseModel):
    name: str
    description: str = ""


class TagUpdate(BaseModel):
    description: str = ""


class NoteTagBody(BaseModel):
    name: str


class SearchBody(BaseModel):
    query: str
    tags: Optional[list[str]] = None
    type: Optional[str] = None


class ChatBody(BaseModel):
    session_id: Optional[str] = None
    message: str


class ReindexBody(BaseModel):
    path: str


class OrganizeApplyBody(BaseModel):
    ids: Optional[list[int]] = None


class DrillBody(BaseModel):
    slugs: list[str]


class ReviewBody(BaseModel):
    note_slug: str
    suggestion: str
    reason: str = ""
    action: str  # accept | reject


# ---------- health / stats / settings ----------


@api.get("/health")
async def health():
    from . import __version__

    oh = await ollama_health()
    return {"ok": True, "version": __version__, "ollama": oh}


@api.get("/stats")
def stats():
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
    return config.public_settings()


@api.put("/settings")
def put_settings(body: dict):
    try:
        cfg = config.patch(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    audit("user", "settings_change", "", body)
    return {k: cfg[k] for k in ("models", "threshold_semantic_edge", "retag_shortlist", "scan_interval_sec")}


# ---------- jobs ----------


@api.post("/scan")
def scan(body: ScanBody | None = None):
    return {"job_id": jobmod.submit("scan", (body or ScanBody()).dict(exclude_none=True))}


@api.get("/jobs")
def list_jobs(limit: int = 20):
    return [dict(r) for r in db.q("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))]


@api.get("/jobs/{job_id}")
def get_job(job_id: str):
    j = jobmod.get(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return j


@api.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    if not jobmod.cancel(job_id):
        raise HTTPException(400, "job not cancellable")
    return {"ok": True}


@api.get("/jobs/{job_id}/events")
async def job_events(job_id: str):
    async def stream():
        for _ in range(6000):  # ~100 min max
            j = jobmod.get(job_id)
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
def list_files():
    return [
        dict(r)
        for r in db.q(
            "SELECT f.path, f.type, f.size, f.status, f.sha256, f.error, n.slug AS note_slug"
            " FROM files f LEFT JOIN notes n ON n.file_id=f.id AND n.stale=0 ORDER BY f.path"
        )
    ]


@api.post("/files/reindex")
def reindex(body: ReindexBody):
    if not db.one("SELECT id FROM files WHERE path=?", (body.path,)):
        raise HTTPException(404, "unknown file path")
    return {"job_id": jobmod.submit("reindex", {"paths": [body.path]})}


# ---------- notes / graph ----------


@api.get("/notes")
def list_notes():
    rows = db.q(
        "SELECT n.slug, n.title, n.summary, n.level, n.created_at,"
        " p.slug AS parent,"
        " (SELECT json_group_array(t.name) FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
        "   WHERE nt.note_id=n.id AND nt.pending=0) AS tags"
        " FROM notes n LEFT JOIN notes p ON p.id=n.parent_id"
        " WHERE n.stale=0 ORDER BY n.level, n.created_at DESC"
    )
    return [{**dict(r), "tags": json.loads(r["tags"])} for r in rows]  # noqa: E501


@api.post("/notes/drill")
def drill_notes(body: DrillBody):
    found = (
        db.q(f"SELECT slug FROM notes WHERE slug IN ({','.join('?' * len(body.slugs))})", body.slugs)
        if body.slugs
        else []
    )
    if len(found) != len(body.slugs):
        unknown = sorted(set(body.slugs) - {r["slug"] for r in found})
        raise HTTPException(404, f"unknown slugs: {unknown}")
    return {"job_id": jobmod.submit("drill", {"slugs": body.slugs})}


# ---------- review (swipe) ----------


@api.get("/review/next")
async def review_next(exclude: Optional[str] = None):
    from . import review

    return await review.next_card([s for s in (exclude or "").split(",") if s])


@api.post("/review")
def review_record(body: ReviewBody):
    from . import review

    try:
        return review.record(body.note_slug, body.suggestion, body.reason, body.action)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@api.post("/review/undo")
def review_undo():
    from . import review

    return review.undo()


@api.get("/review/history")
def review_history(limit: int = Query(50, le=200), offset: int = 0):
    from . import review

    return review.history(limit, offset)


@api.get("/notes/{slug}")
def get_note(slug: str):
    n = db.one(
        "SELECT n.*, f.path AS src_path, f.sha256, f.meta_json FROM notes n"
        " LEFT JOIN files f ON f.id=n.file_id WHERE n.slug=?",
        (slug,),
    )
    if not n:
        raise HTTPException(404, "note not found")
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


@api.get("/graph")
def graph(tag: Optional[str] = None):
    note_sql = (
        "SELECT n.id, n.slug, n.title, n.level, p.slug AS parent"
        " FROM notes n LEFT JOIN notes p ON p.id=n.parent_id WHERE n.stale=0"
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
        }
        for n in notes
    ]
    return {"nodes": nodes, "links": links}


# ---------- search ----------


@api.post("/search")
async def search(body: SearchBody):
    return await retrieval.search(body.query, tags=body.tags, ftype=body.type)


# ---------- tags ----------


@api.get("/tags")
def list_tags():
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
    return [
        dict(r)
        for r in db.q(
            "SELECT n.slug AS note_slug, n.title AS note_title, t.name FROM note_tags nt"
            " JOIN notes n ON n.id=nt.note_id JOIN tags t ON t.id=nt.tag_id WHERE nt.pending=1"
        )
    ]


@api.post("/tags")
def create_tag(body: TagBody):
    name, job_id = tagmod.create_tag(body.name, body.description)
    return {"name": name, "retag_job_id": job_id}


@api.put("/tags/{name}")
def update_tag_ep(name: str, body: TagUpdate):
    if not db.one("SELECT id FROM tags WHERE name=?", (name,)):
        raise HTTPException(404, "tag not found")
    _, job_id = tagmod.update_tag(name, body.description)
    return {"name": name, "retag_job_id": job_id}


@api.delete("/tags/{name}")
def delete_tag_ep(name: str):
    tagmod.delete_tag(name)
    return {"ok": True}


@api.post("/tags/proposals/{note_slug}/{name}/accept")
def accept_proposal(note_slug: str, name: str):
    tagmod.resolve_proposal(note_slug, name, accept=True)
    return {"ok": True}


@api.post("/tags/proposals/{note_slug}/{name}/reject")
def reject_proposal(note_slug: str, name: str):
    tagmod.resolve_proposal(note_slug, name, accept=False)
    return {"ok": True}


@api.post("/notes/{slug}/tags")
def add_note_tag(slug: str, body: NoteTagBody):
    if not db.one("SELECT id FROM notes WHERE slug=?", (slug,)):
        raise HTTPException(404, "note not found")
    return {"name": tagmod.add_note_tag(slug, body.name)}


@api.delete("/notes/{slug}/tags/{name}")
def remove_note_tag(slug: str, name: str):
    tagmod.remove_note_tag(slug, name)
    return {"ok": True}


# ---------- chat ----------


@api.post("/chat")
async def chat_ep(body: ChatBody):
    return await chatmod.ask(body.message, body.session_id)


@api.get("/chat/sessions/{sid}")
def chat_session(sid: str):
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
    made = await organize.propose(count)
    return {"proposals": made}


@api.get("/organize/proposals")
def organize_proposals():
    return [
        dict(r)
        for r in db.q(
            "SELECT id, src_path, dst_path, rationale, status FROM file_organization"
            " WHERE status='proposed' ORDER BY id DESC"
        )
    ]


@api.post("/organize/apply")
def organize_apply(body: OrganizeApplyBody):
    return {"job_id": jobmod.submit("organize", {"ids": body.ids} if body.ids else {})}


@api.post("/organize/proposals/{pid}/reject")
def organize_reject(pid: int):
    db.run("UPDATE file_organization SET status='rejected' WHERE id=?", (pid,))
    audit("user", "organize_reject", str(pid))
    return {"ok": True}
