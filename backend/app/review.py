"""Swipe review: suggest a note+tag card, record accept/reject, undo by snapshot.
Cards come from pending LLM tag proposals first, then from on-the-fly LLM suggestions."""

from __future__ import annotations

import json

from . import db
from .audit import audit
from .ollama_client import chat

SUGGEST_PROMPT = """You help triage notes of a personal knowledge base into tags.

Existing tags (prefer these): {existing}
Note title: {title}
Note summary: {summary}
Current tags on this note: {current}

Pick the single best tag to add to this note. Only invent a new lowercase-hyphen tag if nothing existing fits.
Respond with ONLY a JSON object: {{"name": "tag", "reason": "one short line why"}}"""


async def next_card(exclude: list[str] | None = None) -> dict:
    exclude = exclude or []
    recent = {r["note_slug"] for r in db.q("SELECT note_slug FROM review_history ORDER BY id DESC LIMIT 50")}
    skip = set(exclude) | recent

    # 1) oldest pending proposal first
    prop = None
    for r in db.q(
        "SELECT nt.note_id, nt.rationale, t.name, n.slug, n.title, n.summary, n.level"
        " FROM note_tags nt JOIN tags t ON t.id=nt.tag_id JOIN notes n ON n.id=nt.note_id"
        " WHERE nt.pending=1 AND n.stale=0 ORDER BY nt.applied_at LIMIT 20"
    ):
        if r["slug"] not in skip:
            prop = r
            break
    if prop:
        return {
            "note": _note_view(prop["slug"]),
            "suggestion": {
                "name": prop["name"],
                "reason": prop["rationale"] or "suggested at ingest",
                "source": "proposal",
            },
        }

    # 2) LLM suggestion for a note not recently reviewed
    candidates = [
        r
        for r in db.q(
            "SELECT slug, title, summary FROM notes WHERE stale=0 AND level=0 ORDER BY RANDOM() LIMIT 40"
        )
        if r["slug"] not in skip
    ]
    if not candidates:
        return {"empty": True}
    note = candidates[0]
    existing = " | ".join(
        f"{r['name']}: {r['description']}" for r in db.q("SELECT name, description FROM tags LIMIT 60")
    )
    current = ", ".join(
        r["name"]
        for r in db.q(
            "SELECT t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            " WHERE nt.note_id=(SELECT id FROM notes WHERE slug=?) AND nt.pending=0",
            (note["slug"],),
        )
    )
    raw = await chat(
        SUGGEST_PROMPT.format(
            existing=existing or "(none)",
            title=note["title"],
            summary=note["summary"],
            current=current or "(none)",
        ),
        purpose="review_suggest",
        subject=note["slug"],
    )
    try:
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        data = {}
    name = _clean(str(data.get("name", "")))
    if not name:
        return {"empty": True}
    return {
        "note": _note_view(note["slug"]),
        "suggestion": {"name": name, "reason": str(data.get("reason", ""))[:200], "source": "llm"},
    }


def record(note_slug: str, suggestion: str, reason: str, action: str) -> dict:
    if action not in ("accept", "reject"):
        raise ValueError("action must be accept|reject")
    name = _clean(suggestion)
    note = db.one("SELECT id FROM notes WHERE slug=?", (note_slug,))
    if not note:
        raise ValueError(f"unknown note: {note_slug}")
    tag = db.one("SELECT id FROM tags WHERE name=?", (name,))
    snapshot: dict = {}
    if action == "accept":
        if not tag:
            db.run("INSERT INTO tags(name, description, created_by) VALUES (?, '', 'model')", (name,))
            tag = db.one("SELECT id FROM tags WHERE name=?", (name,))
        prior = db.one("SELECT * FROM note_tags WHERE note_id=? AND tag_id=?", (note["id"], tag["id"]))
        db.run(
            "INSERT OR REPLACE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
            " VALUES (?,?,?,?, 'user', 0)",
            (note["id"], tag["id"], 1.0, f"swiped right: {reason}"[:300]),
        )
        snapshot = {"note_id": note["id"], "tag_id": tag["id"], "prior": dict(prior) if prior else None}
    else:
        if tag:
            row = db.one("SELECT * FROM note_tags WHERE note_id=? AND tag_id=?", (note["id"], tag["id"]))
            if row:  # snapshot before removal so undo can restore exactly
                snapshot = {
                    "note_id": row["note_id"],
                    "tag_id": row["tag_id"],
                    "confidence": row["confidence"],
                    "rationale": row["rationale"],
                    "actor": row["actor"],
                    "pending": row["pending"],
                }
                db.run("DELETE FROM note_tags WHERE note_id=? AND tag_id=?", (note["id"], tag["id"]))
    db.run(
        "INSERT INTO review_history(note_slug, suggestion, reason, action, snapshot_json) VALUES (?,?,?,?,?)",
        (note_slug, name, reason[:300], action, json.dumps(snapshot)),
    )
    audit("user", f"review_{action}", note_slug, {"tag": name})
    return {"ok": True, "tag": name}


def undo() -> dict:
    row = db.one("SELECT * FROM review_history WHERE undone=0 ORDER BY id DESC LIMIT 1")
    if not row:
        return {"ok": False, "message": "nothing to undo"}
    snap = json.loads(row["snapshot_json"] or "{}")
    if row["action"] == "accept" and snap:
        prior = snap.get("prior")
        if prior:  # accept replaced an existing row (e.g. a pending proposal): restore it
            db.run(
                "INSERT OR REPLACE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
                " VALUES (?,?,?,?,?,?)",
                (
                    prior["note_id"],
                    prior["tag_id"],
                    prior["confidence"],
                    prior["rationale"],
                    prior["actor"],
                    prior["pending"],
                ),
            )
        else:
            db.run(
                "DELETE FROM note_tags WHERE note_id=? AND tag_id=? AND actor='user'",
                (snap["note_id"], snap["tag_id"]),
            )
    elif row["action"] == "reject" and snap:
        db.run(
            "INSERT OR IGNORE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
            " VALUES (?,?,?,?,?,?)",
            (
                snap["note_id"],
                snap["tag_id"],
                snap["confidence"],
                snap["rationale"],
                snap["actor"],
                snap["pending"],
            ),
        )
    db.run("UPDATE review_history SET undone=1 WHERE id=?", (row["id"],))
    audit("user", "review_undo", row["note_slug"], {"tag": row["suggestion"], "action": row["action"]})
    return {"ok": True, "undone": row["suggestion"], "note": row["note_slug"], "action": row["action"]}


def history(limit: int = 50, offset: int = 0) -> dict:
    rows = db.q("SELECT * FROM review_history ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset))
    total = db.one("SELECT COUNT(*) AS n FROM review_history")["n"]
    return {"rows": [dict(r) for r in rows], "total": total}


def _note_view(slug: str) -> dict:
    n = db.one("SELECT slug, title, summary, level FROM notes WHERE slug=?", (slug,))
    tags = [
        r["name"]
        for r in db.q(
            "SELECT t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            " WHERE nt.note_id=(SELECT id FROM notes WHERE slug=?) AND nt.pending=0",
            (slug,),
        )
    ]
    pending = [
        r["name"]
        for r in db.q(
            "SELECT t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            " WHERE nt.note_id=(SELECT id FROM notes WHERE slug=?) AND nt.pending=1",
            (slug,),
        )
    ]
    return {
        "slug": slug,
        "title": n["title"],
        "summary": n["summary"],
        "level": n["level"] or 0,
        "tags": tags,
        "pending_tags": pending,
    }


def _clean(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9-]", "", name.lower().strip().replace(" ", "-"))[:64]
