"""Note synthesis (LLM) + vault writing. One note per source file, Obsidian-style."""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .. import db, identity
from ..ollama_client import chat, embed

MAX_INPUT_CHARS = 12000  # 8B context discipline: summarize long docs from head+tail

PROMPT = """You are building a personal knowledge base (Obsidian-style) from documents.

Document title: {title}
Existing note titles you may link to: {known_titles}

Document content (possibly truncated):
\"\"\"
{content}
\"\"\"

Respond with ONLY a JSON object, no prose:
{{
  "title": "short specific title",
  "summary": "2-3 sentence summary",
  "key_points": ["point 1", "point 2", "point 3"],
  "wikilinks": ["exact titles from the provided list that this document relates to"],
  "suggested_tags": ["2-4 lowercase tags describing this document"]
}}"""


def vault_dir() -> Path:
    """The current user's vault/ dir, created on demand — where the .md note files are written."""
    p = identity.user_dir() / "vault"
    p.mkdir(parents=True, exist_ok=True)
    return p


def slugify(title: str) -> str:
    """ASCII, lowercase, hyphenated, capped at 80 chars; 'untitled' when nothing survives.
    The result doubles as the note slug and the vault filename."""
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-zA-Z0-9\s-]", "", s).strip().lower()
    s = re.sub(r"[\s_]+", "-", s)[:80].strip("-")
    return s or "untitled"


def unique_slug(title: str, ignore_note_id: int | None = None) -> str:
    """slugify + a -2/-3/... suffix until the slug is free in the notes table. ignore_note_id
    lets a re-ingested note keep its own slug instead of colliding with itself."""
    base = slugify(title)
    slug, n = base, 2
    while True:
        row = db.one("SELECT id FROM notes WHERE slug=?", (slug,))
        if not row or (ignore_note_id and row["id"] == ignore_note_id):
            return slug
        slug, n = f"{base}-{n}", n + 1


def frontmatter(fields: dict) -> str:
    """YAML frontmatter block (--- ... ---); lists/dicts are JSON-encoded so they survive a
    YAML read of the vault file."""
    lines = ["---"]
    for k, v in fields.items():
        lines.append(f"{k}: {json.dumps(v) if isinstance(v, (list, dict)) else v}")
    lines.append("---\n")
    return "\n".join(lines)


async def synthesize_note(file_row, text: str, known_titles: list[str]) -> dict:
    """One LLM call turning a file's text into {title, summary, body_md, wikilinks, suggested_tags}.
    Long input is truncated head+tail (MAX_INPUT_CHARS). A non-JSON reply degrades to the file's
    own title and empty fields; wikilinks are kept only when they match a known title
    (case-insensitively), so links never dangle."""
    content = (
        text
        if len(text) <= MAX_INPUT_CHARS
        # head 2/3 + tail 1/3: the opening states the claims, the ending holds conclusions
        else (
            text[: MAX_INPUT_CHARS * 2 // 3]
            + "\n\n[...middle truncated...]\n\n"
            + text[-MAX_INPUT_CHARS // 3 :]
        )
    )
    raw = await chat(
        PROMPT.format(
            title=file_row["title"] or file_row["path"],
            known_titles=", ".join(known_titles[-200:]) or "(none yet)",
            content=content,
        ),
        purpose="synthesize_note",
        subject=file_row["path"],
    )
    try:
        data = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
    except (ValueError, json.JSONDecodeError):
        data = {}
    title = (data.get("title") or file_row["title"] or Path(file_row["path"]).stem).strip()
    summary = (data.get("summary") or "").strip()
    key_points = [str(p) for p in data.get("key_points", [])][:8]
    existing = {t.lower(): t for t in known_titles}
    wikilinks = [
        existing[w.lower()] for w in data.get("wikilinks", []) if isinstance(w, str) and w.lower() in existing
    ]
    tags = [
        re.sub(r"[^a-z0-9-]", "", str(t).lower().replace(" ", "-")) for t in data.get("suggested_tags", [])
    ][:6]
    body = f"# {title}\n\n{summary}\n\n"
    if key_points:
        body += "## Key points\n\n" + "\n".join(f"- {p}" for p in key_points) + "\n\n"
    if wikilinks:
        body += "## Related\n\n" + "\n".join(f"- [[{w}]]" for w in wikilinks) + "\n"
    return {
        "title": title,
        "summary": summary,
        "body_md": body,
        "wikilinks": wikilinks,
        "suggested_tags": [t for t in tags if t],
    }


def write_note(
    file_row, synth: dict, existing_note_id: int | None = None, tags: list[str] | None = None, model: str = ""
) -> tuple[int, str]:
    """Upsert the notes row + vault markdown with provenance frontmatter."""
    slug = unique_slug(synth["title"], ignore_note_id=existing_note_id)
    file_id = file_row["id"]
    meta = json.loads(file_row["meta_json"] or "{}")
    if existing_note_id:
        old = db.one("SELECT slug FROM notes WHERE id=?", (existing_note_id,))
        if old and old["slug"] != slug:  # renamed: the old vault file would orphan
            (vault_dir() / f"{old['slug']}.md").unlink(missing_ok=True)
        db.run(
            "UPDATE notes SET slug=?, title=?, summary=?, body_md=?, stale=0, version=version+1 WHERE id=?",
            (slug, synth["title"], synth["summary"], synth["body_md"], existing_note_id),
        )
        note_id = existing_note_id
    else:
        with db.conn() as c:
            cur = c.execute(
                "INSERT INTO notes(slug, file_id, title, summary, body_md) VALUES (?,?,?,?,?)",
                (slug, file_id, synth["title"], synth["summary"], synth["body_md"]),
            )
            note_id = cur.lastrowid
    fm = frontmatter(
        {
            "source_path": file_row["path"],
            "sha256": file_row["sha256"],
            "type": file_row["type"],
            "tags": tags or [],
            "model": model,
            "author": meta.get("author", ""),
            "page_count": meta.get("page_count", 1),
        }
    )
    (vault_dir() / f"{slug}.md").write_text(fm + synth["body_md"] + "\n")
    return note_id, slug


def stale_children(file_id: int) -> int:
    """Ideas drilled from a file's OLD content: mark them stale when the file changes, so the
    graph stops presenting them as current. Re-drilling the note replaces them."""
    return db.run(
        "UPDATE notes SET stale=1 WHERE level=1 AND stale=0"
        " AND parent_id IN (SELECT id FROM notes WHERE file_id=?)",
        (file_id,),
    )


async def embed_note(note_id: int, title: str, summary: str) -> None:
    """Note-level embedding: drives semantic edges + retag shortlist."""
    from ..db import vec_enabled

    if not vec_enabled():
        return
    vecs = await embed([f"{title}\n{summary}"], subject=f"note:{note_id}")
    if len(vecs) != 1:
        raise RuntimeError("note embedding failed (model down?) — left un-indexed for retry")
    with db.conn() as c:
        c.execute("DELETE FROM vec_notes WHERE rowid=?", (note_id,))
        c.execute("INSERT INTO vec_notes(rowid, embedding) VALUES (?, ?)", (note_id, json.dumps(vecs[0])))
