"""Drill-down: decompose a level-0 note into level-1 'idea' child notes.
Idempotent: drilling again replaces the previous children. Parent stays the file note."""

from __future__ import annotations

import json

from .. import config, db
from ..audit import audit
from ..ollama_client import chat
from . import linker
from .notes import embed_note, frontmatter, unique_slug, vault_dir

PROMPT = """Break this document into its main parts, so each becomes its own note in a knowledge base.

Document title: {title}
Document content (possibly truncated):
\"\"\"
{content}
\"\"\"

Cover the facets the document actually has, such as: key ideas or claims, methods or
approaches, metrics or results, related work it cites or builds on, and open questions.

Respond with ONLY a JSON array of 3 to 8 parts:
[
  {{
    "title": "short specific part title",
    "kind": "idea | claim | method | metric | result | related-work | question",
    "summary": "1-2 sentence summary of this part",
    "key_points": ["point 1", "point 2"],
    "related": ["titles of other parts from YOUR list that this one connects to"]
  }}
]"""

MAX_CONTENT = 14000


def parse_ideas(raw: str) -> list[dict]:
    """Lenient JSON extraction -> [{title, kind, summary, key_points, related}] (pure)."""
    try:
        data = json.loads(raw[raw.index("[") : raw.rindex("]") + 1])
    except (ValueError, json.JSONDecodeError):
        return []
    ideas = []
    for d in data if isinstance(data, list) else []:
        title = str(d.get("title", "")).strip()
        if not title:
            continue
        ideas.append(
            {
                "title": title[:120],
                # the prompt shows kinds as a menu ("idea | claim | ...") and models echo the
                # whole thing back: keep the first token only
                "kind": str(d.get("kind", "idea")).split("|")[0].strip().lower()[:20],
                "summary": str(d.get("summary", "")).strip(),
                "key_points": [str(p)[:200] for p in d.get("key_points", []) if p][:6],
                "related": [str(r) for r in d.get("related", []) if isinstance(r, str)],
            }
        )
    return ideas[:8]  # prompt asks for 3-8 parts; hard-cap whatever the model returns


async def drill_one(slug: str) -> dict:
    """LLM-breakdown one level-0 note into level-1 part notes; returns {parent, children}.
    Idempotent: previous children (rows, vectors, vault files) are deleted first, and the parts
    inherit the parent's accepted tags. Raises ValueError for unknown/non-level-0 notes, too
    little content, or an unparseable LLM reply."""
    note = db.one("SELECT * FROM notes WHERE slug=? AND stale=0", (slug,))
    if not note:
        raise ValueError(f"unknown note: {slug}")
    if note["level"] != 0:
        raise ValueError("only top-level notes can be drilled (level must be 0)")
    chunks = db.q(
        "SELECT text FROM chunks WHERE file_id=? AND parent_id IS NULL ORDER BY seq", (note["file_id"],)
    )  # parents tile the document; children duplicate it retrievably
    text = "\n\n".join(c["text"] for c in chunks)
    if len(text) < 100:
        raise ValueError("not enough content to drill")
    # head 2/3 + tail 1/3: the opening states what the document claims, the ending holds the
    # conclusions — the middle is dropped first
    content = (
        text
        if len(text) <= MAX_CONTENT
        else (text[: MAX_CONTENT * 2 // 3] + "\n\n[...middle truncated...]\n\n" + text[-MAX_CONTENT // 3 :])
    )
    raw = await chat(PROMPT.format(title=note["title"], content=content), purpose="drill", subject=slug)
    ideas = parse_ideas(raw)
    if not ideas:
        raise ValueError("LLM returned no parseable ideas")

    # idempotent re-drill: drop previous children (their edges/tags go via the notes FK
    # delete-cascade). Delete BEFORE the insert loop so the new children reuse the same slugs —
    # unique_slug would otherwise drift to title-2 on every re-drill. vec_notes is a vec0
    # virtual table with no FK cascade: its rows must go by rowid while the ids are known.
    old = db.q("SELECT id, slug FROM notes WHERE parent_id=? AND level=1", (note["id"],))
    with db.conn() as c:
        for o in old:
            if db.vec_enabled():
                c.execute("DELETE FROM vec_notes WHERE rowid=?", (o["id"],))
        ids = [o["id"] for o in old]
        if ids:
            marks = ",".join("?" * len(ids))
            c.execute(f"DELETE FROM notes WHERE id IN ({marks})", ids)
    for o in old:
        (vault_dir() / f"{o['slug']}.md").unlink(missing_ok=True)

    parent_tags = db.q(
        "SELECT t.name, nt.actor FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
        " WHERE nt.note_id=? AND nt.pending=0",
        (note["id"],),
    )
    file_row = db.one("SELECT * FROM files WHERE id=?", (note["file_id"],))
    titles = {i["title"].lower(): i["title"] for i in ideas}

    made = []
    for idea in ideas:
        child_slug = unique_slug(idea["title"])
        links = [titles[r.lower()] for r in idea["related"] if r.lower() in titles]
        body = f"# {idea['title']}\n\n`{idea['kind']}` {idea['summary']}\n\n"
        if idea["key_points"]:
            body += "## Key points\n\n" + "\n".join(f"- {p}" for p in idea["key_points"]) + "\n\n"
        body += f"Part of [[{note['title']}]]"
        if links:
            body += " — relates to " + ", ".join(f"[[{t}]]" for t in links)
        body += "\n"
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO notes(slug, file_id, parent_id, level, kind, title, summary, body_md)"
                " VALUES (?,?,?,1,?,?,?,?)",
                (
                    child_slug,
                    note["file_id"],
                    note["id"],
                    idea["kind"],
                    idea["title"],
                    idea["summary"],
                    body,
                ),
            )
            child_id = cur.lastrowid
        fm = frontmatter(
            {
                "source_path": file_row["path"],
                "sha256": file_row["sha256"],
                "parent": slug,
                "level": 1,
                "model": config.get()["models"]["chat"],
                "tags": [t["name"] for t in parent_tags],
            }
        )
        (vault_dir() / f"{child_slug}.md").write_text(fm + body + "\n")
        for t in parent_tags:
            db.run(
                "INSERT OR IGNORE INTO note_tags(note_id, tag_id, confidence, rationale, actor, pending)"
                " VALUES (?, (SELECT id FROM tags WHERE name=?), 0.9, 'inherited from parent', ?, 0)",
                (child_id, t["name"], t["actor"]),
            )
        await embed_note(child_id, idea["title"], idea["summary"])
        made.append(child_slug)
    try:
        from . import triples

        await triples.extract_and_store(slug)  # typed relation edges between the parts
    except Exception as e:  # relations are enrichment; a failure must not fail the drill
        audit("system", "triples_error", slug, {"error": str(e)[:300]})
    audit("user", "drill", slug, {"children": made, "replaced": len(old)})
    return {"parent": slug, "children": made}


async def drill_job(slugs: list[str], job) -> None:
    """Drill a batch for a job: keeps going past per-note failures, rebuilds all edges at the
    end, then raises ValueError carrying the failure list so the job lands status='error' with
    the details (successes are already persisted)."""
    done, failed = [], []
    for i, slug in enumerate(slugs):
        job.check_cancelled()
        job.progress(i / len(slugs), slug)
        try:
            r = await drill_one(slug)
            done.append(r["parent"])
        except Exception as e:
            failed.append({"slug": slug, "error": str(e)[:200]})
            audit("system", "drill_error", slug, {"error": str(e)[:300]})
    job.progress(0.95, "rebuilding edges")
    counts = linker.rebuild_all()
    audit("system", "edges_rebuilt", "", {**counts, "after": "drill"})
    if failed:
        job.progress(1.0, f"done with {len(failed)} failures")
        raise ValueError(json.dumps(failed))
