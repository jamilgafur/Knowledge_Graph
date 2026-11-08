"""Drill-down: decompose a level-0 note into level-1 'idea' child notes.
Idempotent: drilling again replaces the previous children. Parent stays the file note."""

from __future__ import annotations

import json

from .. import config, db
from ..audit import audit
from ..ollama_client import chat
from . import linker
from .notes import embed_note, frontmatter, unique_slug, vault_dir

PROMPT = """Break this document into its main ideas, so each becomes its own note in a knowledge base.

Document title: {title}
Document content (possibly truncated):
\"\"\"
{content}
\"\"\"

Respond with ONLY a JSON array of 3 to 8 ideas:
[
  {{
    "title": "short specific idea title",
    "summary": "1-2 sentence summary of this idea",
    "key_points": ["point 1", "point 2"],
    "related": ["titles of other ideas from YOUR list that this one connects to"]
  }}
]"""

MAX_CONTENT = 14000


def parse_ideas(raw: str) -> list[dict]:
    """Lenient JSON extraction -> [{title, summary, key_points, related}] (pure)."""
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
                "summary": str(d.get("summary", "")).strip(),
                "key_points": [str(p)[:200] for p in d.get("key_points", []) if p][:6],
                "related": [str(r) for r in d.get("related", []) if isinstance(r, str)],
            }
        )
    return ideas[:8]


async def drill_one(slug: str) -> dict:
    note = db.one("SELECT * FROM notes WHERE slug=? AND stale=0", (slug,))
    if not note:
        raise ValueError(f"unknown note: {slug}")
    if note["level"] != 0:
        raise ValueError("only top-level notes can be drilled (level must be 0)")
    chunks = db.q("SELECT text FROM chunks WHERE file_id=? ORDER BY seq", (note["file_id"],))
    text = "\n\n".join(c["text"] for c in chunks)
    if len(text) < 100:
        raise ValueError("not enough content to drill")
    content = (
        text
        if len(text) <= MAX_CONTENT
        else (text[: MAX_CONTENT * 2 // 3] + "\n\n[...middle truncated...]\n\n" + text[-MAX_CONTENT // 3 :])
    )
    raw = await chat(PROMPT.format(title=note["title"], content=content), purpose="drill", subject=slug)
    ideas = parse_ideas(raw)
    if not ideas:
        raise ValueError("LLM returned no parseable ideas")

    # idempotent re-drill: drop previous children (their edges/tags/delete-cascade)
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
        body = f"# {idea['title']}\n\n{idea['summary']}\n\n"
        if idea["key_points"]:
            body += "## Key points\n\n" + "\n".join(f"- {p}" for p in idea["key_points"]) + "\n\n"
        body += f"Part of [[{note['title']}]]"
        if links:
            body += " — relates to " + ", ".join(f"[[{t}]]" for t in links)
        body += "\n"
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO notes(slug, file_id, parent_id, level, title, summary, body_md)"
                " VALUES (?,?,?,1,?,?,?)",
                (child_slug, note["file_id"], note["id"], idea["title"], idea["summary"], body),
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
    audit("user", "drill", slug, {"children": made, "replaced": len(old)})
    return {"parent": slug, "children": made}


async def drill_job(slugs: list[str], job) -> None:
    wl = se = 0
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
    wl = linker.rebuild_wikilink_edges()
    se = linker.rebuild_semantic_edges()
    audit("system", "edges_rebuilt", "", {"wikilink": wl, "semantic": se, "after": "drill"})
    if failed:
        job.progress(1.0, f"done with {len(failed)} failures")
        raise ValueError(json.dumps(failed))
