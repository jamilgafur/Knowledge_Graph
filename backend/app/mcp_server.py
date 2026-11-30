"""Minimal MCP stdio server (JSON-RPC 2.0 over stdin/stdout). No SDK dependency.
Exposes second-brain read tools + resources to any MCP client (Claude Desktop, OpenCode, ...).

Run against one knowledge graph:
    python -m app.mcp_server                  # the env-configured brain
    python -m app.mcp_server --brain harness  # any brain named in the registry (brains.toml)

One process serves one graph; list available graphs with the `list_brains` tool or the
`brain://manifest` resource. Use scripts/mcp_config.py to emit client config for all of them.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from . import adapt, brains, db, domain, identity
from .audit import audit
from .ingest.extractors import doc_date
from .ingest.linker import backlinks, connections
from .retrieval import search

SERVER_INFO = {"name": "second-brain", "version": "0.1.0"}

TOOLS = [
    {
        "name": "list_brains",
        "description": "List every knowledge graph this deployment knows about, with stats "
        "and the command to connect an MCP client to each. Start here to find the right graph.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "domain_overview",
        "description": "The map of this corpus: documents with dates and their breakdown "
        "parts (ideas, methods, metrics, related work), key ideas, strongest cross-document "
        "connections with quotes and pages, and tags. Call this first to understand a domain.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 50, "description": "max documents"}},
        },
    },
    {
        "name": "list_notes",
        "description": "Browse the note index: every document and drilled part with kind "
        "(idea/method/metric/related-work/...) and date. Filter by tag, level or kind.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string"},
                "level": {"type": "integer", "description": "0 = document note, 1 = drilled part"},
                "kind": {
                    "type": "string",
                    "description": "idea|claim|method|metric|result|related-work|question",
                },
                "sort": {"type": "string", "enum": ["date", "title"], "default": "title"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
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
        "name": "find_connections",
        "description": "Find the sources this note connects to and why: vector-discovered "
        "cross-document links, wikilinks and semantic neighbors, each with source file, page "
        "and (where the vector index found them) the connecting quotes. Use this to gather "
        "references for a claim.",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]},
    },
    {
        "name": "note_context",
        "description": "Provenance for a note: source path, content hash, page count, "
        "tags with rationale + confidence.",
        "inputSchema": {"type": "object", "properties": {"slug": {"type": "string"}}, "required": ["slug"]},
    },
]

RESOURCES = [
    {
        "uri": "brain://manifest",
        "name": "brain manifest",
        "description": "Which graph this is, its tools and its stats. Read first.",
        "mimeType": "application/json",
    },
    {
        "uri": "brain://notes",
        "name": "note index",
        "description": "Compact index of every document and drilled part with kind and date.",
        "mimeType": "application/json",
    },
    {
        "uri": "brain://domain",
        "name": "domain overview",
        "description": "The corpus map: documents, facets, key ideas, connections, tags.",
        "mimeType": "application/json",
    },
]


def _note_index(limit: int = 200) -> list[dict]:
    parents = {r["id"]: r["title"] for r in db.q("SELECT id, title FROM notes WHERE level=0")}
    rows = db.q(
        "SELECT n.slug, n.title, n.kind, n.level, n.parent_id, f.meta_json, f.mtime, n.created_at"
        " FROM notes n LEFT JOIN files f ON f.id=n.file_id"
        " WHERE n.stale=0 ORDER BY n.level, n.title LIMIT ?",
        (limit,),
    )
    return [
        {
            "slug": r["slug"],
            "title": r["title"],
            "level": r["level"],
            "kind": r["kind"] or "",
            "parent": parents.get(r["parent_id"]),
            "date": doc_date(r["meta_json"] or "", r["mtime"] or 0, r["created_at"] or ""),
        }
        for r in rows
    ]


async def call_tool(name: str, args: dict) -> str:
    """Run one MCP tool and return its result as JSON text. Missing notes/paths come back as
    plain text, not exceptions — only real failures propagate to handle() as JSON-RPC errors."""
    if name == "list_brains":
        return json.dumps(brains.list_brains())
    if name == "domain_overview":
        return json.dumps(domain.overview(int(args.get("limit", 50))))
    if name == "list_notes":
        rows = _note_index(min(int(args.get("limit", 50)), 200))
        if args.get("tag"):
            tagged = {
                r["slug"]
                for r in db.q(
                    "SELECT n.slug FROM notes n JOIN note_tags nt ON nt.note_id=n.id"
                    " JOIN tags t ON t.id=nt.tag_id WHERE t.name=? AND nt.pending=0",
                    (args["tag"],),
                )
            }
            rows = [r for r in rows if r["slug"] in tagged]
        if args.get("level") is not None:
            rows = [r for r in rows if r["level"] == int(args["level"])]
        if args.get("kind"):
            rows = [r for r in rows if r["kind"] == args["kind"]]
        if args.get("sort") == "date":
            rows.sort(key=lambda r: (r["date"] or "9999", r["title"]))
        else:
            rows.sort(key=lambda r: r["title"])
        return json.dumps(rows)
    if name == "search":
        rows = await search(args["query"], tags=args.get("tags"), limit=args.get("limit", 10))
        adapt.record(
            "search_hit",
            [r["note_slug"] for r in rows if r.get("note_slug")],
            session=adapt.norm_query(args["query"]),
            query=args["query"],
        )
        return json.dumps(rows)
    if name == "read_note":
        n = db.one(
            "SELECT slug, title, summary, body_md FROM notes WHERE slug=? AND stale=0", (args["slug"],)
        )
        if n:
            adapt.record("view", [n["slug"]])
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
    if name == "find_connections":
        n = db.one("SELECT id, title FROM notes WHERE slug=?", (args["slug"],))
        if not n:
            return f"note not found: {args['slug']}"
        return json.dumps({"note": dict(n), "connections": connections(n["id"])})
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


async def read_resource(uri: str) -> str:
    """Read a brain:// resource as JSON text; raises KeyError for unknown URIs (handle() maps
    that to a JSON-RPC error)."""
    if uri == "brain://manifest":
        current = os.environ.get("BRAIN_NAME", "second-brain")
        entry = next((b for b in brains.list_brains() if b["name"] == current), None)
        return json.dumps({"brain": entry, "tools": [t["name"] for t in TOOLS]})
    if uri == "brain://notes":
        return json.dumps(_note_index())
    if uri == "brain://domain":
        return json.dumps(domain.overview())
    raise KeyError(f"unknown resource: {uri}")


def reply(rid, result=None, error=None):
    """Serialize one JSON-RPC 2.0 response line (result XOR error) for stdout."""
    msg = {"jsonrpc": "2.0", "id": rid}
    if error is not None:
        msg["error"] = error
    else:
        msg["result"] = result
    return json.dumps(msg) + "\n"


async def handle(req: dict) -> str | None:
    """One JSON-RPC request -> one reply line (None for notifications). Testable without stdio."""
    method, rid, params = req.get("method"), req.get("id"), req.get("params") or {}
    if method == "initialize":
        return reply(
            rid,
            {
                "protocolVersion": "2024-11-05",
                "serverInfo": {
                    **SERVER_INFO,
                    "name": f"second-brain:{os.environ.get('BRAIN_NAME', 'second-brain')}",
                },
                "capabilities": {"tools": {}, "resources": {}},
            },
        )
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None  # JSON-RPC notifications carry no id: replying to one breaks the protocol
    if method == "ping":
        return reply(rid, {})
    if method == "tools/list":
        audit("mcp:client", "mcp_call", "tools/list")
        return reply(rid, {"tools": TOOLS})
    if method == "resources/list":
        return reply(rid, {"resources": RESOURCES})
    if method == "resources/templates/list":
        return reply(rid, {"resourceTemplates": []})
    if method == "resources/read":
        try:
            text = await read_resource(params.get("uri", ""))
            return reply(
                rid,
                {"contents": [{"uri": params.get("uri", ""), "mimeType": "application/json", "text": text}]},
            )
        except KeyError as e:
            return reply(rid, error={"code": -32002, "message": str(e)})
    if method == "prompts/list":
        return reply(rid, {"prompts": []})
    if method == "tools/call":
        tname, targs = params.get("name", ""), params.get("arguments") or {}
        audit("mcp:client", "mcp_call", tname, {"args": {k: str(v)[:100] for k, v in targs.items()}})
        try:
            text = await call_tool(tname, targs)
            return reply(rid, {"content": [{"type": "text", "text": text}]})
        except Exception as e:
            return reply(rid, error={"code": -32000, "message": str(e)})
    return reply(rid, error={"code": -32601, "message": f"no method {method}"})


async def main() -> None:
    """Serve one brain over stdio: one JSON-RPC request per line in, one reply line out, until
    stdin closes. BRAIN_USER picks whose brain (default "default"); an unknown one exits 1."""
    # one stdio process serves one brain: BRAIN_USER picks whose brain (default: "default")
    user = os.environ.get("BRAIN_USER", "default")
    identity.ensure()
    if not identity.user_exists(user):
        sys.stderr.write(f"unknown user: {user}\n")
        sys.exit(1)
    identity.current_user.set(user)
    db.init()
    loop = asyncio.get_event_loop()
    reader = sys.stdin
    out = sys.stdout
    while True:
        # readline() blocks: run it off the event loop so handle()'s awaits still work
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
        resp = await handle(req)
        if resp is not None:
            out.write(resp)
            out.flush()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--brain":
        # resolve the named graph and re-exec with its env: module-level config reads env
        # at import time, so a fresh process is the honest way to switch brains
        try:
            entry = brains.resolve(sys.argv[2])
        except KeyError as e:
            sys.stderr.write(f"{e}\n")
            sys.exit(1)
        env = {
            **os.environ,
            "BRAIN_NAME": sys.argv[2],
            "BRAIN_DATA_DIR": entry["data_dir"],
            "BRAIN_USER": entry["user"],
        }
        if entry.get("source_dir"):
            env["BRAIN_SOURCES_ROOT"] = entry["source_dir"]  # the knob add_folder/scan resolve against
            env["BRAIN_SOURCE_DIR"] = entry["source_dir"]  # legacy alias
        os.execvpe(sys.executable, [sys.executable, "-m", "app.mcp_server"], env)
    asyncio.run(main())
