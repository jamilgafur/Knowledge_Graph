"""Named knowledge-graph registry: point an LLM at each brain by name.

A brain is identified by (data_dir, user) — its SQLite lives at
<data_dir>/users/<user>/brain.db. The registry maps friendly names to those pairs so an
MCP client can list the available graphs and spawn one server per graph.

Registry TOML (BRAIN_REGISTRY, default /data/brains.toml):

    [brains.harness]
    data_dir = "/data/brains/harness"
    user = "default"
    description = "harness project knowledge graph"
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

REGISTRY_PATH = Path(os.environ.get("BRAIN_REGISTRY", "/data/brains.toml"))


def registry() -> dict[str, dict]:
    """{name: {data_dir, user, description}}. The env-configured brain always exists."""
    brains: dict[str, dict] = {}
    if REGISTRY_PATH.exists():
        import tomllib

        raw = tomllib.loads(REGISTRY_PATH.read_text())
        for name, e in (raw.get("brains") or {}).items():
            brains[name] = {
                "data_dir": str(e.get("data_dir", "/data")),
                "user": str(e.get("user", "default")),
                "source_dir": str(e.get("source_dir", "")),
                "description": str(e.get("description", "")),
            }
    name = os.environ.get("BRAIN_NAME", "second-brain")
    brains.setdefault(
        name,
        {
            "data_dir": os.environ.get("BRAIN_DATA_DIR", "/data"),
            "user": os.environ.get("BRAIN_USER", "default"),
            "source_dir": os.environ.get("BRAIN_SOURCE_DIR", ""),
            "description": "the brain this server runs against",
        },
    )
    return brains


def resolve(name: str) -> dict:
    """Entry for one brain name, for --brain selection. Raises KeyError with the options."""
    brains = registry()
    if name not in brains:
        raise KeyError(f"unknown brain {name!r}; registered: {sorted(brains)}")
    return brains[name]


def _stats(data_dir: str, user: str) -> dict:
    """Read-only counts for one brain. Opens its DB read-only and never writes."""
    from .ingest.extractors import doc_date  # lazy: extractors pulls heavy imports

    p = Path(data_dir) / "users" / user / "brain.db"
    if not p.is_file():
        return {"documents": 0, "parts": 0, "edges": 0, "tags": 0, "date_span": None}
    try:
        c = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    except sqlite3.OperationalError:
        c = sqlite3.connect(p, timeout=5)  # WAL sidecars may need write access to open
    try:
        c.row_factory = sqlite3.Row
        one = lambda sql: c.execute(sql).fetchone()[0]  # noqa: E731
        dates = sorted(
            d
            for r in c.execute(
                "SELECT f.meta_json, f.mtime, n.created_at FROM notes n"
                " LEFT JOIN files f ON f.id=n.file_id WHERE n.stale=0 AND n.level=0"
            )
            if (d := doc_date(r["meta_json"] or "", r["mtime"] or 0, r["created_at"] or ""))
        )
        return {
            "documents": one("SELECT COUNT(*) FROM notes WHERE stale=0 AND level=0"),
            "parts": one("SELECT COUNT(*) FROM notes WHERE stale=0 AND level=1"),
            "edges": one("SELECT COUNT(*) FROM edges"),
            "tags": one("SELECT COUNT(*) FROM tags"),
            "date_span": [dates[0], dates[-1]] if dates else None,
        }
    finally:
        c.close()


def list_brains(current: str | None = None) -> list[dict]:
    """Every registered graph with quick stats and how to reach it via MCP."""
    out = []
    for name, e in sorted(registry().items()):
        out.append(
            {
                "name": name,
                "description": e["description"],
                "data_dir": e["data_dir"],
                "user": e["user"],
                "source_dir": e["source_dir"],
                "current": name == (current or os.environ.get("BRAIN_NAME", "second-brain")),
                "mcp": f"python -m app.mcp_server --brain {name}",
                **_stats(e["data_dir"], e["user"]),
            }
        )
    return out
