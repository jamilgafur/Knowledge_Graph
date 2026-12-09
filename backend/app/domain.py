"""Domain map: what this corpus is about, for an LLM (or a human) to orient fast.

Composed deterministically from what ingest already knows — documents with dates, the
facet breakdown of each (idea / method / metric / related-work / ...), the strongest
cross-document connections with their quotes, and tags. No LLM call: it is instant and
always consistent with the graph.
"""

from __future__ import annotations

import json

from . import adapt, config, db
from .ingest.extractors import doc_date

KINDS_OF_INTEREST = ("idea", "claim", "metric", "result", "question")


def overview(limit: int = 50) -> dict:
    """The whole corpus map in one dict: stats + date span, per-document dates/tags/parts,
    key ideas ranked by edge count, strongest cross-document connections with their quotes,
    and top tags. limit caps the documents (max 200). Pure DB reads — no LLM call."""
    cfg = config.get()
    docs = []
    for r in db.q(
        "SELECT n.id, n.slug, n.title, n.summary, n.created_at, f.path, f.meta_json, f.mtime"
        " FROM notes n LEFT JOIN files f ON f.id=n.file_id"
        " WHERE n.stale=0 AND n.level=0 ORDER BY n.title LIMIT ?",
        (min(limit, 200),),
    ):
        tags = [
            t["name"]
            for t in db.q(
                "SELECT t.name FROM note_tags nt JOIN tags t ON t.id=nt.tag_id"
                " WHERE nt.note_id=? AND nt.pending=0 ORDER BY t.name",
                (r["id"],),
            )
        ]
        parts = db.q(
            "SELECT title, kind FROM notes WHERE parent_id=? AND level=1 AND stale=0 ORDER BY id",
            (r["id"],),
        )
        docs.append(
            {
                "slug": r["slug"],
                "title": r["title"],
                "path": r["path"],
                "date": doc_date(r["meta_json"] or "", r["mtime"] or 0, r["created_at"] or ""),
                "summary": (r["summary"] or "")[:240],
                "tags": tags,
                "parts": [{"title": p["title"], "kind": p["kind"] or "idea"} for p in parts],
            }
        )

    parts_by_kind = {
        (r["kind"] or "idea"): r["n"]
        for r in db.q("SELECT kind, COUNT(*) AS n FROM notes WHERE stale=0 AND level=1 GROUP BY kind")
    }
    key_ideas = [
        {
            "title": r["title"],
            "kind": r["kind"] or "idea",
            "parent": r["parent"],
            "slug": r["slug"],
            "links": r["links"],
        }
        for r in db.q(
            "SELECT n.title, n.kind, n.slug, p.title AS parent,"
            " (SELECT COUNT(*) FROM edges e WHERE e.src_note=n.id OR e.dst_note=n.id) AS links"
            " FROM notes n LEFT JOIN notes p ON p.id=n.parent_id"
            " WHERE n.stale=0 AND n.level=1 AND (n.kind IN ({}) OR n.kind='')"
            " ORDER BY links DESC LIMIT 15".format(",".join("?" * len(KINDS_OF_INTEREST))),
            KINDS_OF_INTEREST,
        )
    ]
    connections = []
    for r in db.q(
        "SELECT e.weight, e.evidence, a.title AS atitle, b.title AS btitle"
        " FROM edges e JOIN notes a ON a.id=e.src_note JOIN notes b ON b.id=e.dst_note"
        " WHERE e.kind='related' ORDER BY e.weight DESC LIMIT 15"
    ):
        ev = json.loads(r["evidence"] or "{}")
        connections.append(
            {
                "between": [r["atitle"], r["btitle"]],
                "similarity": r["weight"],
                "quote_a": (ev.get("a") or {}).get("quote", "")[:200],
                "source_a": f"{(ev.get('a') or {}).get('path', '')} p.{(ev.get('a') or {}).get('page', '')}",
                "quote_b": (ev.get("b") or {}).get("quote", "")[:200],
                "source_b": f"{(ev.get('b') or {}).get('path', '')} p.{(ev.get('b') or {}).get('page', '')}",
            }
        )
    tags = [
        dict(r)
        for r in db.q(
            "SELECT t.name, t.description, COUNT(nt.note_id) AS notes FROM tags t"
            " LEFT JOIN note_tags nt ON nt.tag_id=t.id AND nt.pending=0 GROUP BY t.id"
            " ORDER BY notes DESC LIMIT 30"
        )
    ]
    dated = sorted((d for d in (doc["date"] for doc in docs) if d))
    communities = [
        {
            "label": r["label"],
            "summary": r["summary"],
            "size": r["size"],
            "level": r["level"] or 0,
            "members": json.loads(r["members_json"] or "[]")[:8],
        }
        for r in db.q("SELECT * FROM communities ORDER BY level, size DESC LIMIT 12")
    ]
    return {
        "stats": {
            "documents": len(docs),
            "parts": sum(parts_by_kind.values()),
            "edges": db.one("SELECT COUNT(*) AS n FROM edges")["n"],
            "date_span": [dated[0], dated[-1]] if dated else None,
        },
        "parts_by_kind": parts_by_kind,
        "documents": docs,
        "key_ideas": key_ideas,
        "connections": connections,
        "communities": communities,  # cluster summaries (rebuilt by the consolidate job)
        "usage": adapt.interest(5),  # what the corpus is being used for right now
        "tags": tags,
        "settings": {
            "chat_model": cfg["models"]["chat"],
        },
    }
