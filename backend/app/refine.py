"""Refinement phase: every synthesized note is validated against the source text it came
from. The verdict and its issues are recorded per note; a refined summary (only statements
the source supports) is STAGED for the user to accept — validation never edits a note on
its own, matching the claims layer's staged-until-bridged rule."""

from __future__ import annotations

import json

from . import config, db
from .audit import audit
from .ingest.notes import embed_note, head_tail, write_note
from .ollama_client import chat

VALIDATE_PROMPT = """You validate a note of a personal knowledge base against the source document it was
synthesized from. The source is the only admissible evidence.

Note title: {title}
Note summary: {summary}
Note body:
\"\"\"
{body}
\"\"\"

Source document (possibly truncated):
\"\"\"
{evidence}
\"\"\"

Check every factual statement in the note (numbers, units, claims, attributions) against the source:
- "unsupported": the source never says it
- "contradicted": the source says something else
- "wrong-number": a figure/quantity differs from the source
- "vague": too unspecific to ever verify

Respond with ONLY a JSON object, no prose:
{{
  "verdict": "validated | questionable | refuted",
  "issues": [
    {{"statement": "the note statement at fault",
     "problem": "unsupported | contradicted | wrong-number | vague",
     "evidence": "short quote from the source, or empty"}}
  ],
  "refined_summary": "2-3 sentences keeping only statements the source supports (empty when clean)"
}}"""

# problem -> severity; two or more severe issues refute a note regardless of the model's verdict
SEVERITY = {"contradicted": 2, "wrong-number": 2, "unsupported": 1, "vague": 0}
_ORDER = {"validated": 0, "questionable": 1, "refuted": 2}
_KINDS = tuple(SEVERITY)


def _verdict(raw: str, issues: list[dict]) -> str:
    """Final verdict = the worst proven problem, never better than what the issues show. A
    model that answers 'validated' while listing contradictions has contradicted itself."""
    v = _ORDER.get(raw, 1 if issues else 0)
    severe = sum(1 for i in issues if SEVERITY.get(str(i.get("problem", "")), 1) >= 2)
    if severe >= 2:
        v = max(v, 2)
    elif issues:
        v = max(v, 1)
    return ("validated", "questionable", "refuted")[v]


def _issues(raw: list) -> list[dict]:
    """Sanitize the model's issue list: known problem kinds only, statements/evidence capped."""
    out = []
    for i in raw if isinstance(raw, list) else []:
        if not isinstance(i, dict):
            continue
        problem = str(i.get("problem", "")).strip().lower()
        out.append(
            {
                "statement": str(i.get("statement", ""))[:300],
                "problem": problem if problem in SEVERITY else "unsupported",
                "evidence": str(i.get("evidence", ""))[:300],
            }
        )
    return out


def _evidence(file_id: int) -> str:
    """The source text a note must stand on: its file's context-parent chunks, capped
    head+tail like note synthesis sees them."""
    text = "\n\n".join(
        r["text"]
        for r in db.q(
            "SELECT text FROM chunks WHERE file_id=? AND parent_id IS NULL ORDER BY seq", (file_id,)
        )
    )
    return head_tail(text)


async def validate_note(note_id: int) -> dict:
    """One LLM check of a note against its source chunks: stores a validations row and stamps
    notes.validation_status. {skipped: reason} (nothing stored) when there is no source text
    or no chat model to check with; raises only on an unknown note."""
    note = db.one(
        "SELECT n.*, f.title AS src_title FROM notes n LEFT JOIN files f ON f.id=n.file_id WHERE n.id=?",
        (note_id,),
    )
    if not note:
        raise ValueError(f"unknown note: {note_id}")
    if not note["file_id"]:
        return {"skipped": "note has no source file"}
    evidence = _evidence(note["file_id"])
    if not evidence.strip():
        return {"skipped": "no source text to validate against"}
    if not config.get()["models"].get("chat"):
        return {"skipped": "no chat model configured"}  # Tier-0 brains have no validator
    raw = await chat(
        VALIDATE_PROMPT.format(
            title=note["title"],
            summary=note["summary"] or "(none)",
            body=(note["body_md"] or "")[:4000],
            evidence=evidence,
        ),
        purpose="validate_note",
        subject=note["slug"],
    )
    try:
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        return {"skipped": "unparseable validation reply"}
    issues = _issues(data.get("issues", []))
    verdict = _verdict(str(data.get("verdict", "")), issues)
    refined = str(data.get("refined_summary", "")).strip()[:1000]
    with db.conn() as c:
        cur = c.execute(
            "INSERT INTO validations(note_id, verdict, issues_json, refined_summary, model)"
            " VALUES (?,?,?,?,?)",
            (note_id, verdict, json.dumps(issues), refined, config.get()["models"]["chat"]),
        )
        vid = cur.lastrowid
        c.execute("UPDATE notes SET validation_status=? WHERE id=?", (verdict, note_id))
    audit("system", "validate_note", note["slug"], {"verdict": verdict, "issues": len(issues)})
    return {"id": vid, "verdict": verdict, "issues": issues, "refined_summary": refined, "status": "proposed"}


async def refine_job(job, slugs: list[str] | None = None) -> None:
    """Backfill validation: the given slugs, else every live file-backed note that has no
    verdict yet. A note that fails to validate is audited and retried on the next run."""
    if slugs:
        rows = [r for r in (db.one("SELECT id, slug FROM notes WHERE slug=?", (s,)) for s in slugs) if r]
    else:
        rows = db.q(
            "SELECT id, slug FROM notes WHERE stale=0 AND file_id IS NOT NULL AND validation_status=''"
            " ORDER BY id"
        )
    if not rows:
        job.progress(1.0, "nothing to validate")
        return
    done = 0
    for r in rows:
        job.check_cancelled()
        job.progress(done / len(rows), r["slug"])
        try:
            await validate_note(r["id"])
        except Exception as e:
            audit("system", "refine_error", r["slug"], {"error": str(e)[:300]})
        done += 1
    job.progress(1.0, f"validated {done} note(s)")


def for_note(slug: str) -> dict | None:
    """A note's latest validation (verdict, issues, staged refined summary + its state)."""
    row = db.one(
        "SELECT v.* FROM validations v JOIN notes n ON n.id=v.note_id"
        " WHERE n.slug=? ORDER BY v.id DESC LIMIT 1",
        (slug,),
    )
    return _view(row) if row else None


def listing(verdict: str = "", limit: int = 50) -> dict:
    """Latest validation per note, newest first; verdict filters to one verdict. This is the
    refinement queue the UI reviews (questionable/refuted first is the caller's sort)."""
    sql = (
        "SELECT v.*, n.slug, n.title FROM validations v JOIN notes n ON n.id=v.note_id"
        " WHERE v.id IN (SELECT MAX(id) FROM validations GROUP BY note_id)"
    )
    params: list = []
    if verdict:
        sql += " AND v.verdict=?"
        params.append(verdict)
    sql += " ORDER BY v.id DESC LIMIT ?"
    params.append(limit)
    return {"rows": [_view(r) for r in db.q(sql, params)]}


def _view(row) -> dict:
    d = dict(row)
    d["issues"] = json.loads(d.pop("issues_json") or "[]")
    return d


async def accept(vid: int) -> dict:
    """Apply a staged refined summary: the note's summary (and its paragraph in the body) is
    replaced, the vault file rewritten, the note re-embedded. The prior wording stays in
    llm_runs/audit. Raises on a missing or already-resolved validation."""
    row = db.one(
        "SELECT v.*, n.slug, n.title, n.body_md, n.file_id FROM validations v"
        " JOIN notes n ON n.id=v.note_id WHERE v.id=? AND v.status='proposed'",
        (vid,),
    )
    if not row:
        raise ValueError(f"no proposed validation: {vid}")
    refined = (row["refined_summary"] or "").strip()
    if not refined:
        raise ValueError("validation has no refined summary to apply")
    file_row = db.one("SELECT * FROM files WHERE id=?", (row["file_id"],)) if row["file_id"] else None
    if not file_row:
        raise ValueError("note has no source file to rewrite against")
    old = db.one("SELECT summary FROM notes WHERE id=?", (row["note_id"],))["summary"] or ""
    body = row["body_md"].replace(old, refined, 1) if old and old in row["body_md"] else row["body_md"]
    tags = [
        r["name"]
        for r in db.q(
            "SELECT t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
            " WHERE nt.note_id=? AND nt.pending=0",
            (row["note_id"],),
        )
    ]
    synth = {
        "title": row["title"],
        "summary": refined,
        "body_md": body,
        "wikilinks": [],
        "suggested_tags": tags,
        "generated": True,
    }
    note_id, slug = write_note(
        file_row, synth, existing_note_id=row["note_id"], tags=tags, model=row["model"]
    )
    await embed_note(note_id, row["title"], refined)
    db.run("UPDATE validations SET status='applied' WHERE id=?", (vid,))
    audit("user", "refine_accept", slug, {"validation": vid})
    return {"ok": True, "note": slug, "summary": refined}


def reject(vid: int) -> dict:
    """Dismiss a staged refined summary without touching the note. Raises when unknown or
    already resolved."""
    row = db.one("SELECT id FROM validations WHERE id=? AND status='proposed'", (vid,))
    if not row:
        raise ValueError(f"no proposed validation: {vid}")
    db.run("UPDATE validations SET status='rejected' WHERE id=?", (vid,))
    audit("user", "refine_reject", "", {"validation": vid})
    return {"ok": True, "id": vid, "status": "rejected"}
