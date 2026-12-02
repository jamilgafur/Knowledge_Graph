"""Tag CRUD, ingest-time proposals, and the retag pipeline (embed shortlist -> LLM confirm)."""

from __future__ import annotations

import json

from . import config, db
from .audit import audit
from .jobs import Job, submit
from .ollama_client import chat, embed

CONFIRM_PROMPT = """Tag: {name}
Tag meaning: {description}

Note title: {title}
Note summary: {summary}

Does this note warrant the tag "{name}" given the tag's meaning?
Answer with ONLY: YES <one-line rationale>  or  NO <one-line rationale>"""


def create_tag(name: str, description: str, actor: str = "user") -> tuple[str, str | None]:
    """Create the tag if it is new (idempotent) and either way queue a corpus-wide retag job that
    re-judges the tag against every note. Returns the cleaned name + the job id."""
    name = _clean(name)
    existing = db.one("SELECT name FROM tags WHERE name=?", (name,))
    if not existing:
        db.run("INSERT INTO tags(name, description, created_by) VALUES (?,?,?)", (name, description, actor))
        audit(actor, "tag_create", name, {"description": description})
    retag_job_id = submit("retag", {"tag": name})
    return name, retag_job_id


def update_tag(name: str, description: str) -> tuple[str, str | None]:
    """Replace the tag's description and queue a retag so the new meaning is re-evaluated across
    the corpus. Returns name + the job id. (The tag must exist; callers 404 first.)"""
    db.run("UPDATE tags SET description=? WHERE name=?", (description, name))
    audit("user", "tag_update", name, {"description": description})
    return name, submit("retag", {"tag": name})


def delete_tag(name: str) -> None:
    """Delete the tag; its note links go with it (note_tags cascades on tag delete)."""
    db.run("DELETE FROM tags WHERE name=?", (name,))
    audit("user", "tag_delete", name)


def add_note_tag(note_slug: str, tag_name: str) -> str:
    """Link a tag to one note immediately (confidence 1.0, actor 'user'); unknown tags are
    created inline WITHOUT the corpus-wide retag job create_tag() would fire. Returns the
    cleaned tag name. (The note must exist; callers 404 first.)"""
    # ensure-tag inline: create_tag() submits a corpus-wide retag job (~150 LLM calls),
    # which belongs to the Tags page, not to tagging one note
    name = _clean(tag_name)
    if not db.one("SELECT name FROM tags WHERE name=?", (name,)):
        db.run("INSERT INTO tags(name, description, created_by) VALUES (?, '', 'user')", (name,))
        audit("user", "tag_create", name)
    note = db.one("SELECT id FROM notes WHERE slug=?", (note_slug,))
    db.run(
        "INSERT OR REPLACE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
        " VALUES (?, (SELECT id FROM tags WHERE name=?), 1.0, '', 'user', 0)",
        (note["id"], name),
    )
    audit("user", "tag_apply", note_slug, {"tag": name})
    return name


def remove_note_tag(note_slug: str, tag_name: str) -> None:
    """Unlink a tag from one note (no-op when absent); the tag itself stays in the catalog."""
    db.run(
        "DELETE FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug=?)"
        " AND tag_id=(SELECT id FROM tags WHERE name=?)",
        (note_slug, tag_name),
    )
    audit("user", "tag_remove", note_slug, {"tag": tag_name})


async def propose_tags(note_id: int, suggested: list[str]) -> None:
    """Ingest-time suggestions -> pending proposals (UI reviews accept/reject)."""
    for name in suggested:
        name = _clean(name)
        if not name:
            continue
        if not db.one("SELECT name FROM tags WHERE name=?", (name,)):
            db.run("INSERT INTO tags(name, description, created_by) VALUES (?, '', 'model')", (name,))
        db.run(
            "INSERT OR IGNORE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
            " VALUES (?, (SELECT id FROM tags WHERE name=?), 0.5, 'suggested at ingest', 'model', 1)",
            (note_id, name),
        )
    if suggested:
        slug = db.one("SELECT slug FROM notes WHERE id=?", (note_id,))["slug"]
        audit("system", "tag_propose", slug, {"tags": suggested})


def resolve_proposal(note_slug: str, tag_name: str, accept: bool) -> None:
    """Accept marks the link confirmed (pending=0, actor='user'); reject deletes the row, but
    only while it is still pending — confirmed links survive a reject."""
    if accept:
        db.run(
            "UPDATE note_tags SET pending=0, actor='user' WHERE note_id=(SELECT id FROM notes WHERE slug=?)"
            " AND tag_id=(SELECT id FROM tags WHERE name=?)",
            (note_slug, tag_name),
        )
    else:
        db.run(
            "DELETE FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug=?)"
            " AND tag_id=(SELECT id FROM tags WHERE name=?) AND pending=1",
            (note_slug, tag_name),
        )
    audit("user", "tag_proposal_" + ("accept" if accept else "reject"), note_slug, {"tag": tag_name})


async def retag_job(tag_name: str, job: Job) -> None:
    """(Re)apply one tag across the corpus. Resumable per-note via audit of applied rows."""
    cfg = config.get()
    tag = db.one("SELECT * FROM tags WHERE name=?", (tag_name,))
    if not tag:
        raise ValueError(f"tag not found: {tag_name}")
    job.progress(0.05, "shortlisting")
    notes = db.q("SELECT id, slug, title, summary FROM notes WHERE stale=0")
    shortlist = await _shortlist(tag, notes) if db.vec_enabled() else [n["id"] for n in notes]
    applied = cleared = 0
    for i, n in enumerate(notes):
        job.check_cancelled()
        job.progress(0.1 + 0.85 * i / max(1, len(notes)), n["slug"])
        if n["id"] not in shortlist:
            # not a candidate: make sure no stale model-assignment lingers
            r = db.run(
                "DELETE FROM note_tags WHERE note_id=? AND tag_id=? AND actor != 'user'", (n["id"], tag["id"])
            )
            cleared += r
            continue
        raw = await chat(
            CONFIRM_PROMPT.format(
                name=tag["name"],
                description=tag["description"] or tag["name"],
                title=n["title"],
                summary=n["summary"],
            ),
            purpose="retag_check",
            subject=f"{tag_name}:{n['slug']}",
        )
        verdict = raw.strip().upper()
        if verdict.startswith("YES"):
            db.run(
                "INSERT OR REPLACE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
                " VALUES (?,?,?,?,?,0)",
                (n["id"], tag["id"], 0.9, raw.strip()[3:].strip()[:300], cfg["models"]["chat"]),
            )
            applied += 1
        else:
            cleared += db.run(
                "DELETE FROM note_tags WHERE note_id=? AND tag_id=? AND actor != 'user'", (n["id"], tag["id"])
            )
    audit(
        "system",
        "retag",
        tag_name,
        {"applied": applied, "cleared": cleared, "shortlisted": len(shortlist), "corpus": len(notes)},
    )


async def _shortlist(tag, notes: list) -> set[int]:
    vecs = await embed([f"{tag['name']}: {tag['description']}"], subject=f"tag:{tag['name']}", kind="query")
    if not vecs:
        return {n["id"] for n in notes}
    with db.conn() as c:
        k = min(config.get()["retag_shortlist"], len(notes))
        rows = c.execute(
            "SELECT rowid FROM vec_notes WHERE embedding MATCH ? AND k = ? ORDER BY distance",
            (json.dumps(vecs[0]), k),
        ).fetchall()
    return {r["rowid"] for r in rows}


def _clean(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9-]", "", name.lower().strip().replace(" ", "-"))[:64]
