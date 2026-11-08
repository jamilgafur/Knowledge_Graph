"""Minimal MCP stdio server (JSON-RPC 2.0 over stdin/stdout). No SDK dependency.
Exposes second-brain read tools to any MCP client (Claude Desktop, OpenCode, ...).
Run: python -m app.mcp_server
"""

from __future__ import annotations

import asyncio
import json
import sys

from . import db
from .audit import audit
from .ingest.linker import backlinks
from .retrieval import search

SERVER_INFO = {"name": "second-brain", "version": "0.1.0"}

TOOLS = [
    {
        "name": "search",
        "description": "Hybrid full-text + semantic search over all knowledge chunks. "
        "Returns snippets with note slug, file path, page.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "limit": {"type": "integer", "default": 10},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_note",
        "description": "Read a full knowledge note by slug (title, summary, body markdown, tags).",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]},
    },
    {
        "name": "get_by_path",
        "description": "Get the note for a source file path (relative path inside the source folder).",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    {
        "name": "list_tags",
        "description": "List all tags with description and note counts.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "backlinks",
        "description": "List notes linked to this note (inbound + outbound edges).",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]},
    },
    {
        "name": "note_context",
        "description": "Provenance for a note: source path, content hash, page count, "
        "tags with rationale + confidence.",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]},
    },
]


async def call_tool(name: str, args: dict) -> str:
    if name == "search":
        return json.dumps(await search(args["query"], tags=args.get("tags"), limit=args.get("limit", 10)))
    if name == "read_note":
        n = db.one(
            "SELECT slug, title, summary, body_md FROM notes WHERE slug=? AND stale=0", (args["slug"],)
        )
        return json.dumps(dict(n)) if n else f"note not found: {args['slug']}"
    if name == "get_by_path":
        n = db.one(
            "SELECT n.slug, n.title, n.summary, f.path, f.sha256 FROM notes n"
            " JOIN files f ON f.id=n.file_id WHERE f.path=?",
            (args["path"],),
        )
        return json.dumps(dict(n)) if n else f"no note for path: {args['path']}"
    if name == "list_tags":
        return json.dumps(
            [
                dict(r)
                for r in db.q(
                    "SELECT t.name, t.description, COUNT(nt.note_id) AS notes FROM tags t"
                    " LEFT JOIN note_tags nt ON nt.tag_id=t.id AND nt.pending=0 GROUP BY t.id"
                )
            ]
        )
    if name == "backlinks":
        n = db.one("SELECT id FROM notes WHERE slug=?", (args["slug"],))
        if not n:
            return f"note not found: {args['slug']}"
        return json.dumps(backlinks(n["id"]))
    if name == "note_context":
        n = db.one(
            "SELECT n.id, n.slug, n.title, f.path, f.sha256, f.meta_json FROM notes n"
            " LEFT JOIN files f ON f.id=n.file_id WHERE n.slug=?",
            (args["slug"],),
        )
        if not n:
            return f"note not found: {args['slug']}"
        tags = [
            dict(r)
            for r in db.q(
                "SELECT t.name, nt.confidence, nt.rationale, nt.actor FROM note_tags nt"
                " JOIN tags t ON t.id=nt.tag_id WHERE nt.note_id=? AND nt.pending=0",
                (n["id"],),
            )
        ]
        meta = json.loads(n["meta_json"] or "{}")
        return json.dumps(
            {
                "slug": n["slug"],
                "title": n["title"],
                "source_path": n["path"],
                "sha256": n["sha256"],
                "page_count": meta.get("page_count", 1),
                "tags": tags,
            }
        )
    return f"unknown tool: {name}"


def reply(rid, result=None, error=None):
    msg = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    return json.dumps(msg) + "\n"


async def main() -> None:
    db.init()
    loop = asyncio.get_event_loop()
    reader = sys.stdin
    out = sys.stdout
    while True:
        line = await loop.run_in_executor(None, reader.readline)
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        method, rid, params = req.get("method"), req.get("id"), req.get("params") or {}
        if method == "initialize":
            out.write(
                reply(
                    rid,
                    {
                        "protocolVersion": "2024-11-05",
                        "serverInfo": SERVER_INFO,
                        "capabilities": {"tools": {}},
                    },
                )
            )
        elif method == "notifications/initialized":
            continue
        elif method == "ping":
            out.write(reply(rid, {}))
        elif method == "tools/list":
            audit("mcp:client", "mcp_call", "tools/list")
            out.write(reply(rid, {"tools": TOOLS}))
        elif method == "tools/call":
            tname, targs = params.get("name", ""), params.get("arguments") or {}
            audit("mcp:client", "mcp_call", tname, {"args": {k: str(v)[:100] for k, v in targs.items()}})
            try:
                text = await call_tool(tname, targs)
                out.write(reply(rid, {"content": [{"type": "text", "text": text}]}))
            except Exception as e:
                out.write(reply(rid, error={"code": -32000, "message": str(e)}))
        else:
            if rid is not None:
                out.write(reply(rid, error={"code": -32601, "message": f"no method {method}"}))
        out.flush()


if __name__ == "__main__":
    asyncio.run(main())
