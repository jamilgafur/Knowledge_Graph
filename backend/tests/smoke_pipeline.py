"""Offline smoke: extraction -> chunks -> DB/FTS. No LLM required.
Run: BRAIN_DATA_DIR=/tmp/bd BRAIN_SOURCE_DIR=/tmp/corpus python tests/smoke_pipeline.py"""

import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("BRAIN_DATA_DIR", "/tmp/braindata")
os.environ.setdefault("BRAIN_SOURCE_DIR", "/tmp/corpus")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

shutil.rmtree("/tmp/braindata", ignore_errors=True)
src = Path(os.environ["BRAIN_SOURCE_DIR"])
# the corpus dir is wiped below: never let a mistyped BRAIN_SOURCE_DIR eat real documents
if src.is_dir() and any(src.iterdir()) and not str(src).startswith(("/tmp/", tempfile.gettempdir())):
    raise SystemExit(f"refusing to wipe a non-temp corpus dir: {src}")
shutil.rmtree(src, ignore_errors=True)
import subprocess

subprocess.run([sys.executable, str(Path(__file__).parent / "make_corpus.py"), str(src)], check=True)

from app import config, db, identity  # noqa: E402
from app.ingest import chunker, extractors, scanner  # noqa: E402
from app.ingest.notes import frontmatter, unique_slug  # noqa: E402

config.load()
db.init()
folder_id = identity.folders_for("default")[0]["id"]  # seeded from BRAIN_SOURCE_DIR
ok = 0


def check(name, cond):
    """Assert one condition and count it toward the run total; the name identifies the failure."""
    global ok
    assert cond, f"FAIL: {name}"
    ok += 1
    print(f"  ok {name}")


manifest = scanner.walk_source(src)
check("corpus found >=4 files", len(manifest) >= 4)
print("  files:", sorted(manifest))

up = identity.ensure_uploads_folder("default")
up2 = identity.ensure_uploads_folder("default")
check(
    "uploads folder ensured idempotent",
    up["id"] == up2["id"] and up["name"] == "uploads" and Path(up["root"]).is_dir(),
)

for rel, info in manifest.items():
    fid = scanner.upsert_file(folder_id, rel, info, "indexing")
    ext = extractors.extract(src / rel)
    check(f"extract {rel} -> text", len(ext["text"]) > 20)
    chunks = chunker.chunk_pages(ext["pages"], 2000, 200)
    with db.conn() as c:
        for ch in chunks:
            c.execute(
                "INSERT INTO chunks(file_id, seq, heading_path, text, page, offset_start)"
                " VALUES (?,?,?,?,?,?)",
                (fid, ch["seq"], ch["heading_path"], ch["text"], ch["page"], ch["offset_start"]),
            )
    db.run(
        "UPDATE files SET status='indexed', title=?, meta_json=? WHERE id=?",
        (ext["title"], json.dumps(ext["meta"]), fid),
    )

check(
    "fts finds graphene", len(db.q("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH '\"graphene\"'")) >= 2
)
check(
    "fts finds transformer",
    len(db.q("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH '\"transformer\"'")) >= 2,
)
check(
    "pdf titles extracted",
    db.one("SELECT title FROM files WHERE path='raman-graphene.pdf'")["title"] is not None,
)

slug = unique_slug("Raman Spectroscopy of Graphene")
slug2 = unique_slug("Raman Spectroscopy of Graphene")  # db empty -> same slug until inserted
db.run("INSERT INTO notes(slug, title) VALUES (?, 't')", (slug,))
check("unique_slug dedups", unique_slug("Raman Spectroscopy of Graphene") != slug)
fm = frontmatter({"source_path": "a/b.pdf", "tags": ["x", "y"], "model": "m1"})
check("frontmatter valid", fm.startswith("---") and 'tags: ["x", "y"]' in fm)

missing = scanner.diff({}, scanner.known_hashes(folder_id))["missing"]
check("missing detection", set(missing) == set(manifest))

stats = {t: db.one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in ("files", "chunks", "notes", "audit_log")}
print("  counts:", stats)
check("schema tables alive", stats["files"] >= 4 and stats["chunks"] > 5)

vec = db.vec_enabled()
print(f"  sqlite-vec available: {vec}")
if vec:
    with db.conn() as c:
        c.execute("INSERT INTO vec_notes(rowid, embedding) VALUES (1, ?)", (json.dumps([0.1] * 768),))
        r = c.execute(
            "SELECT rowid FROM vec_notes WHERE embedding MATCH ? AND k = 1", (json.dumps([0.1] * 768),)
        ).fetchall()
    check("vec match works", len(r) == 1)

# --- note rename must not orphan the old vault markdown ---
from app.ingest.notes import vault_dir, write_note

fid = scanner.upsert_file(
    folder_id, "vault-test.md", {"sha256": "v1", "mtime": 1, "size": 1, "ext": ".md"}, "indexed"
)
file_row = dict(db.one("SELECT * FROM files WHERE id=?", (fid,)))
synth = {"title": "Old Title", "summary": "s", "body_md": "# Old Title\n"}
nid, old_slug = write_note(file_row, synth, model="m")
check("vault file written", (vault_dir() / f"{old_slug}.md").exists())
_, new_slug = write_note(file_row, {**synth, "title": "New Title"}, existing_note_id=nid, model="m")
check("rename removes old vault file", not (vault_dir() / f"{old_slug}.md").exists())
check("rename writes new vault file", (vault_dir() / f"{new_slug}.md").exists())

# --- semantic edges threshold true cosine (sqlite-vec MATCH distance is L2!) ---
if vec:
    from app.ingest import linker

    with db.conn() as c:
        c.execute("DELETE FROM vec_notes")
    vectors = {
        "cos-a": [1.0] + [0.0] * 767,
        "cos-b": [0.85, 0.52678] + [0.0] * 766,  # cosine ~0.85 -> above the 0.75 threshold
        "cos-c": [0.0, 1.0] + [0.0] * 766,  # 0.0 to a, 0.53 to b -> neither reaches threshold
    }
    for s, v in vectors.items():
        db.run("INSERT INTO notes(slug, title) VALUES (?, ?)", (s, s))
        note_id = db.one("SELECT id FROM notes WHERE slug=?", (s,))["id"]
        with db.conn() as c:
            c.execute("INSERT INTO vec_notes(rowid, embedding) VALUES (?, ?)", (note_id, json.dumps(v)))
    linker.rebuild_semantic_edges()
    slug_of = {r["id"]: r["slug"] for r in db.q("SELECT id, slug FROM notes")}
    pairs = {
        tuple(sorted((slug_of[e["src_note"]], slug_of[e["dst_note"]])))
        for e in db.q("SELECT src_note, dst_note FROM edges WHERE kind='similar'")
    }
    check("semantic edge at cosine 0.85", ("cos-a", "cos-b") in pairs)
    check("no semantic edge below threshold", not pairs - {("cos-a", "cos-b")})

# --- cross-document connections discovered by the vector index (the evolving graph) ---
if vec:
    from app.ingest import linker

    xdoc_docs = {
        "related-a": ("related-a.md", 1, "the raman 2D band marks monolayer graphene", [1.0] + [0.0] * 767),
        # cosine(a,b)~0.73: above threshold_xdoc_edge (0.72) but under the note-level 0.75
        # bar on purpose — only the lower cross-document bar lets this passage link through
        "related-b": (
            "related-b.md",
            7,
            "2D band in raman of monolayer graphene",
            [0.73, 0.6834] + [0.0] * 766,
        ),
        "related-c": (
            "related-c.md",
            3,
            "a recipe for tomato soup with basil",
            [0.0, 0.0, 1.0] + [0.0] * 765,
        ),
    }
    xnote = {}
    for slug, (path, page, text, vec_v) in xdoc_docs.items():
        fid = scanner.upsert_file(
            folder_id, path, {"sha256": slug, "mtime": 1, "size": 1, "ext": ".md"}, "indexed"
        )
        db.run("INSERT INTO notes(slug, file_id, title, level) VALUES (?,?,?,0)", (slug, fid, slug))
        nid = db.one("SELECT id FROM notes WHERE slug=?", (slug,))["id"]
        xnote[nid] = slug
        db.run("INSERT INTO chunks(file_id, seq, text, page) VALUES (?,?,?,?)", (fid, 0, text, page))
        cid = db.one("SELECT id FROM chunks WHERE file_id=?", (fid,))["id"]
        with db.conn() as c:
            c.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (cid, json.dumps(vec_v)))
    made = linker.rebuild_xdoc_edges()
    xpairs = {
        tuple(sorted((xnote[e["src_note"]], xnote[e["dst_note"]])))
        for e in db.q("SELECT src_note, dst_note FROM edges WHERE kind='related'")
    }
    check("vector index finds the cross-document link", ("related-a", "related-b") in xpairs)
    check("unrelated document stays unconnected", not any("related-c" in p for p in xpairs))
    check("one connection per document pair", made == 1)
    ev = json.loads(db.one("SELECT evidence FROM edges WHERE kind='related'")["evidence"])
    check(
        "connection carries both quotes + pages as evidence",
        "graphene" in ev["a"]["quote"]
        and "graphene" in ev["b"]["quote"]
        and sorted([ev["a"]["page"], ev["b"]["page"]]) == [1, 7],
    )
    anid = db.one("SELECT id FROM notes WHERE slug='related-a'")["id"]
    conn = linker.connections(anid)
    check(
        "connections() returns a citable reference",
        any(
            c["slug"] == "related-b" and c["path"] == "related-b.md" and c["kind"] == "related" for c in conn
        ),
    )

# --- the evolve job path must run: this is what keeps the graph evolving on its own ---
from app.jobs import Job  # noqa: E402
from app.pipeline import dispatch  # noqa: E402

asyncio.run(dispatch("evolve", {}, Job("smoke-evolve")))
check(
    "evolve job recomputes connections",
    db.one("SELECT COUNT(*) AS n FROM edges WHERE kind='related'")["n"] == 1,
)

# --- retrieval must not surface chunks of vanished sources ---
from app.retrieval import _hydrate  # noqa: E402

gone_fid = scanner.upsert_file(
    folder_id, "gone.md", {"sha256": "gone", "mtime": 1, "size": 1, "ext": ".md"}, "stale"
)
db.run("INSERT INTO chunks(file_id, seq, text) VALUES (?,?,?)", (gone_fid, 0, "vanished source text"))
gone_cid = db.one("SELECT id FROM chunks WHERE file_id=?", (gone_fid,))["id"]
live_cid = db.one("SELECT id FROM chunks WHERE file_id=(SELECT id FROM files WHERE path='readme.txt')")["id"]
rows = _hydrate([gone_cid, live_cid], {gone_cid: 0.5, live_cid: 0.5}, {}, None, None)
check("vanished source is not a citation", [r["chunk_id"] for r in rows] == [live_cid])

# --- idle rescans must not re-hash unchanged files (the watcher rescans every 60s) ---
import app.ingest.scanner as sc  # noqa: E402

hashed: list = []
_real_sha = sc.sha256_file
sc.sha256_file = lambda p, block=1 << 20: (hashed.append(p), _real_sha(p, block))[1]
again = sc.walk_source(src, sc.known_hashes(folder_id))
check("unchanged files are not re-hashed", not hashed and again == manifest)
(src / "readme.txt").write_text("changed content\n")
hashed.clear()
sc.walk_source(src, sc.known_hashes(folder_id))
check("changed file is re-hashed", [p.name for p in hashed] == ["readme.txt"])
sc.sha256_file = _real_sha

# --- a failed embedding must fail the file, not hide it behind a half-indexed row ---
import app.pipeline as pl  # noqa: E402

(src / "embed-fail.md").write_text("# embed fail\nsome text here\n")
_real_embed = pl.embed


async def _short_embed(texts, **kw):
    return [[0.1] * 768 for _ in texts[:-1]]  # one vector short: model flaked mid-batch


pl.embed = _short_embed
asyncio.run(dispatch("scan", {"paths": ["embed-fail.md"]}, Job("smoke-embed-fail")))
pl.embed = _real_embed
ef = db.one("SELECT id, status FROM files WHERE path='embed-fail.md'")
check("failed embedding fails the file", ef["status"] == "error")
check(
    "no vectors hide behind the error",
    db.one(
        "SELECT COUNT(*) AS n FROM vec_chunks v JOIN chunks c ON c.id=v.rowid WHERE c.file_id=?",
        (ef["id"],),
    )["n"]
    == 0,
)

# --- a picture with no OCR text still enters the index as one pixel-carrying unit ---
import base64  # noqa: E402

(src / "shot.png").write_bytes(
    base64.b64decode(  # 1x1 px, no text for OCR to find
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
)
_img_embeds: list = []


async def _recording_embed(texts, **kw):
    _img_embeds.append(kw.get("images"))
    return [[0.1] * 768 for _ in texts]


pl.embed = _recording_embed
from app.ingest import notes as notes_mod  # noqa: E402

notes_mod.embed = _recording_embed  # note vectors take the same fake
asyncio.run(dispatch("scan", {"paths": ["shot.png"]}, Job("smoke-img")))
pl.embed = _real_embed
notes_mod.embed = _real_embed
_shot = db.one("SELECT id, status FROM files WHERE path='shot.png'")
check("textless image indexes, not skipped", _shot["status"] == "indexed")
_img_chunks = db.q("SELECT id FROM chunks WHERE file_id=?", (_shot["id"],))
check("textless image gets its synthetic chunk", len(_img_chunks) == 1)
check("image chunk rides its pixels", any(ims and any(ims) for ims in _img_embeds))

# --- past chats must be listed so the Chat page can return to them ---
from app.chat import session_list  # noqa: E402

db.run("INSERT OR IGNORE INTO chat_sessions(id) VALUES ('s-old')")
db.run("INSERT OR IGNORE INTO chat_sessions(id) VALUES ('s-new')")
db.run("INSERT INTO chat_messages(session_id, role, content) VALUES ('s-new','user','hello')")
listed = {s["id"]: s for s in session_list()}
check("chat sessions listed", {"s-old", "s-new"} <= set(listed))
check("session counts its messages", listed["s-new"]["messages"] == 1)
check("most recently active session first", session_list()[0]["id"] == "s-new")

# --- citations carry a support flag, and unsupported ones never steer the usage graph ---
import app.chat as chatmod  # noqa: E402


class _AdaptStub:
    def __init__(self) -> None:
        self.cites: list[list[str]] = []

    def record(self, kind: str, slugs: list[str], session: str | None = None) -> None:
        if kind == "cite":
            self.cites.append(slugs)


async def _ask_llm(prompt, **kw):
    return "The G band appears at 1580 cm-1 [1]. Electrons are green [2]."


async def _ask_search(q, **kw):
    return [
        {
            "parent_id": None,
            "chunk_id": 701,
            "note_slug": "g-note",
            "title": "G",
            "path": "g.md",
            "page": 3,
            "text": "The G band appears at 1580 cm-1 in graphene.",
            "snippet": "The G band appears",
            "score": 0.9,
            "signals": ["term"],
        },
        {
            "parent_id": None,
            "chunk_id": 702,
            "note_slug": "g-note",
            "title": "G",
            "path": "g.md",
            "page": 4,
            "text": "Raman spectroscopy probes vibrational modes.",
            "snippet": "Raman spectroscopy",
            "score": 0.8,
            "signals": ["term"],
        },
    ]


_orig_llm, _orig_srch, _orig_adapt = chatmod.llm_chat, chatmod.search, chatmod.adapt
_stub = _AdaptStub()
chatmod.llm_chat, chatmod.search, chatmod.adapt = _ask_llm, _ask_search, _stub
try:
    _ask = asyncio.run(chatmod.ask("what is the g band?", "s-ask"))
finally:
    chatmod.llm_chat, chatmod.search, chatmod.adapt = _orig_llm, _orig_srch, _orig_adapt
check("grounded citation is supported", _ask["citations"][0]["supported"] is True)
check("hallucinated citation is flagged", _ask["citations"][1]["supported"] is False)
check("unsupported citation never steers the usage graph", _stub.cites == [["g-note"]])

# --- two-phase retag: the LLM is only asked about the ambiguous middle ---
import app.tags as tagsmod  # noqa: E402

db.run("INSERT INTO tags(name, description, created_by) VALUES ('graphene-raman', '', 'user')")
db.run(
    "INSERT INTO notes(slug, title, summary, body_md) VALUES"
    " ('t-yes', 'Graphene Raman', 'graphene raman spectrum', '')"
)
db.run("INSERT INTO notes(slug, title, summary, body_md) VALUES ('t-no', 'Transformers', 'attention', '')")
db.run("INSERT INTO notes(slug, title, summary, body_md) VALUES ('t-mid', 'Graphene', 'graphene layers', '')")
_asked: list[str] = []


async def _counting_chat(prompt, **kw):
    _asked.append(prompt)
    return "NO not really about both"


async def _all_short(tag, notes):
    return {n["id"] for n in notes}


_orig_tchat, _orig_short = tagsmod.chat, tagsmod._shortlist
tagsmod.chat, tagsmod._shortlist = _counting_chat, _all_short
try:
    asyncio.run(tagsmod.retag_job("graphene-raman", Job("smoke-retag")))
finally:
    tagsmod.chat, tagsmod._shortlist = _orig_tchat, _orig_short
check(
    "clear hit applies without the LLM",
    db.one(
        "SELECT confidence AS c FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug='t-yes')"
        " AND tag_id=(SELECT id FROM tags WHERE name='graphene-raman')"
    )["c"]
    == 0.8,
)
check(
    "clear miss clears without the LLM",
    db.one(
        "SELECT 1 AS x FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug='t-no')"
        " AND tag_id=(SELECT id FROM tags WHERE name='graphene-raman')"
    )
    is None,
)
check("only the ambiguous middle reaches the LLM", len(_asked) == 1 and "Graphene" in _asked[0])

# --- a document breaks down into structured parts (idea / method / metric / related-work / ...) ---
from app.ingest import drill as drill_mod  # noqa: E402


async def _fake_chat(prompt, **kw):
    return json.dumps(
        [
            {
                "title": "Spectral signature",
                "kind": "metric",
                "summary": "The 2D/G ratio marks layer count.",
                "key_points": ["above 2 means monolayer"],
                "related": ["Synthesis route"],
            },
            {
                "title": "Synthesis route",
                "kind": "method",
                "summary": "CVD on copper foil.",
                "key_points": [],
                "related": [],
            },
            {
                "title": "Prior Raman work",
                "kind": "related-work",
                "summary": "Builds on earlier Raman studies.",
                "key_points": [],
                "related": ["Spectral signature"],
            },
        ]
    )


async def _fake_embed_note(*a, **kw):
    return None


_real_chat, _real_ei = drill_mod.chat, drill_mod.embed_note
drill_mod.chat, drill_mod.embed_note = _fake_chat, _fake_embed_note
d_fid = scanner.upsert_file(
    folder_id, "drill-me.md", {"sha256": "d", "mtime": 1, "size": 1, "ext": ".md"}, "indexed"
)
db.run(
    "INSERT INTO chunks(file_id, seq, text) VALUES (?,?,?)",
    (
        d_fid,
        0,
        "The 2D/G ratio above 2 marks monolayer graphene grown by CVD on copper foil, "
        "and the transfer step uses PMMA support with FeCl3 etchant.",
    ),
)
db.run(
    "INSERT INTO notes(slug, file_id, title, summary, level)"
    " VALUES ('drill-parent', ?, 'Drill Parent', 's', 0)",
    (d_fid,),
)
drilled = asyncio.run(drill_mod.drill_one("drill-parent"))
check("breakdown creates one child per part", len(drilled["children"]) == 3)
bodies = [db.one("SELECT body_md FROM notes WHERE slug=?", (s,))["body_md"] for s in drilled["children"]]
check(
    "parts carry their kind label",
    any("`metric`" in b for b in bodies) and any("`related-work`" in b for b in bodies),
)
check(
    "breakdown parts store their kind",
    {"metric", "method", "related-work"}
    <= {
        r["kind"]
        for r in db.q(
            "SELECT kind FROM notes WHERE parent_id=(SELECT id FROM notes WHERE slug='drill-parent')"
        )
    },
)
check("parts link to each other", sum("relates to" in b for b in bodies) == 2)
asyncio.run(drill_mod.drill_one("drill-parent"))
check(
    "re-breakdown replaces children",
    db.one(
        "SELECT COUNT(*) AS n FROM notes WHERE parent_id=(SELECT id FROM notes WHERE slug='drill-parent')"
    )["n"]
    == 3,
)
drill_mod.chat, drill_mod.embed_note = _real_chat, _real_ei

# --- domain map + MCP surface (resources, multi-graph tools) through the protocol handler ---
import app.mcp_server as mcp  # noqa: E402
from app import domain  # noqa: E402

dom = domain.overview()
check(
    "domain map covers the corpus",
    dom["stats"]["documents"] >= 1
    and dom["parts_by_kind"].get("method", 0) >= 1
    and isinstance(dom["tags"], list),
)
check("domain map orders documents by date", all("date" in d for d in dom["documents"]))


async def _rpc(reqs):
    out = []
    for r in reqs:
        line = await mcp.handle(r)
        if line:
            out.append(json.loads(line))
    return out


_replies = asyncio.run(
    _rpc(
        [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "brain://notes"}},
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "domain_overview", "arguments": {}},
            },
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "list_notes", "arguments": {"kind": "method", "level": 1}},
            },
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "list_brains", "arguments": {}},
            },
        ]
    )
)
by_id = {r["id"]: r for r in _replies}
check("mcp advertises resources", "resources" in by_id[1]["result"]["capabilities"])
check(
    "mcp lists brain resources",
    {r["uri"] for r in by_id[2]["result"]["resources"]}
    == {"brain://manifest", "brain://notes", "brain://domain"},
)
_idx = json.loads(by_id[3]["result"]["contents"][0]["text"])
check("note index resource lists notes", any(r["slug"] == "drill-parent" for r in _idx))
_dom = json.loads(by_id[4]["result"]["content"][0]["text"])
check(
    "mcp serves the domain map",
    _dom["stats"]["documents"] >= 1 and _dom["parts_by_kind"].get("method", 0) >= 1,
)
_methods = json.loads(by_id[5]["result"]["content"][0]["text"])
check("list_notes filters by kind", _methods and all(r["kind"] == "method" for r in _methods))
_br = json.loads(by_id[6]["result"]["content"][0]["text"])
check("list_brains names the graphs", any(b["name"] == "second-brain" for b in _br))

# --- self-evolution: usage signals -> usage edges -> decay forgets them ---
import app.adapt as adapt  # noqa: E402

_sls = [r["slug"] for r in db.q("SELECT slug FROM notes WHERE level=0 LIMIT 2")]
for _ in range(2):  # two separate searches co-surfacing the same pair = two events
    adapt.record(
        "search_hit", _sls, session=adapt.norm_query(" Graphene  Synthesis "), query="Graphene Synthesis"
    )
adapt.record("view", _sls[:1])
_st = adapt.adapt()
check("usage signals are recorded", _st["signals"] >= 5 and _st["engaged_notes"] == 2)
_u = db.q("SELECT * FROM edges WHERE kind='used-together'")
check("repeated co-engagement forges a usage edge", len(_u) == 1)
check(
    "usage edge carries its evidence",
    json.loads(_u[0]["evidence"])["events"] == 2 and 0 < _u[0]["weight"] < 1,
)
check(
    "domain map surfaces current usage",
    any(n["slug"] == _sls[0] for n in domain.overview()["usage"]["notes"]),
)
db.run("UPDATE signals SET created_at='2020-01-01 00:00:00+00:00'")  # age the attention out
_st2 = adapt.adapt()
check(
    "the graph forgets stale usage",
    _st2["usage_edges"] == 0 and not db.q("SELECT 1 FROM edges WHERE kind='used-together'"),
)
_all = [r["slug"] for r in db.q("SELECT slug FROM notes")]
adapt.record("search_hit", _all)  # one oversized event: pair expansion must stay bounded
check("pair expansion is bounded per event", adapt.adapt()["pairs"] <= 20 * 19 // 2)


# --- re-embed heals the whole index (covsweep-lite): every passage retrievable again ---
async def _re_embed(texts, **kw):
    return [[float(len(t) % 7), 0.1] + [0.0] * 766 for t in texts]


pl.embed = _re_embed
asyncio.run(dispatch("reembed", {}, Job("smoke-reembed")))
pl.embed = _real_embed
if vec:
    _gap = db.one(
        "SELECT COUNT(*) AS n FROM chunks c WHERE rowid NOT IN (SELECT rowid FROM vec_chunks)"
        " AND c.id NOT IN (SELECT parent_id FROM chunks WHERE parent_id IS NOT NULL)"
    )["n"]
    check("re-embed gives every retrievable unit a vector", _gap == 0)
check(
    "re-embed records the embedding signature",
    db.one("SELECT value FROM embedding_meta WHERE key='sig'") is not None,
)

# --- the vector-hit floor: an unrelated query injects nothing, not the least-bad chunk ---
import math  # noqa: E402

import app.retrieval as rv  # noqa: E402

_readme = "SELECT id FROM files WHERE path='readme.txt'"
_near_id = db.one(f"SELECT id FROM chunks WHERE file_id=({_readme})")["id"]
db.run(f"INSERT INTO chunks(file_id, seq, text) VALUES (({_readme}), 99, 'far chunk')")
_far_id = db.one("SELECT id FROM chunks WHERE seq=99 AND text='far chunk'")["id"]
_near_v = [0.9, math.sqrt(1 - 0.9**2)] + [0.0] * 766  # cosine 0.9 to the query vector below
_far_v = [0.2, math.sqrt(1 - 0.2**2)] + [0.0] * 766  # cosine 0.2
with db.conn() as c:  # reembed already gave these rows vectors: replace, don't collide
    c.execute("DELETE FROM vec_chunks WHERE rowid IN (?, ?)", (_near_id, _far_id))
    c.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (_near_id, json.dumps(_near_v)))
    c.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (_far_id, json.dumps(_far_v)))


async def _query_vec(texts, **kw):
    return [[1.0, 0.0] + [0.0] * 766 for _ in texts]


rv.embed = _query_vec
got = asyncio.run(rv._vec("anything", 10))
check("floor keeps the on-topic vector", _near_id in got)
check("floor drops the unrelated vector", _far_id not in got)
config.patch({"threshold_vector_hit": 0.1})
got = asyncio.run(rv._vec("anything", 10))
check("the floor is what filters (low threshold passes both)", _far_id in got)
config.patch({"threshold_vector_hit": 0.64})

# --- OR-term precision: stopwords and lone ASCII letters must not match junk ---
db.run(f"INSERT INTO chunks(file_id, seq, text) VALUES (({_readme}), 97, 'the D band of physics')")
check(
    "stopword/1-char terms don't match 'the D band of physics'",
    rv._fts("symptoms of vitamin d deficiency", 6) == [],
)
check("meaningful terms still match", rv._fts("band physics", 6) != [])

# --- parent/child chunks: children retrieve, parents ship as expanded context ---
db.run(f"INSERT INTO chunks(file_id, seq, text) VALUES (({_readme}), 95, 'raman parent')")
_par_id = db.one("SELECT id FROM chunks WHERE text='raman parent'")["id"]
db.run(
    f"INSERT INTO chunks(file_id, seq, text, parent_id) VALUES (({_readme}), 95, 'raman child', ?)",
    (_par_id,),
)
_chi_id = db.one("SELECT id FROM chunks WHERE text='raman child'")["id"]
db.run(
    f"INSERT INTO chunks(file_id, seq, text, parent_id) VALUES (({_readme}), 95, 'raman sibling', ?)",
    (_par_id,),
)
_sib_id = db.one("SELECT id FROM chunks WHERE text='raman sibling'")["id"]
if vec:
    with db.conn() as c:
        c.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (_chi_id, json.dumps(_near_v)))
        c.execute("INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)", (_sib_id, json.dumps(_near_v)))


async def _q_vec(texts, **kw):
    return [[1.0, 0.0] + [0.0] * 766 for _ in texts]


rv.embed = _q_vec
_rows = asyncio.run(rv.search("raman child"))
_rids = [r["chunk_id"] for r in _rows]
check("children are retrievable", _chi_id in _rids)
check("parents are not retrievable", _par_id not in _rids)
check(
    "siblings don't crowd the top-k (one hit per parent)",
    len([i for i in _rids if i in (_chi_id, _sib_id)]) == 1,
)
_exp = asyncio.run(rv.search("raman child", expand=True))
_chi_hit = next(r for r in _exp if r["chunk_id"] in (_chi_id, _sib_id))
check("expand ships the parent text", _chi_hit["text"] == "raman parent")
check("snippet stays the child", _chi_hit["snippet"] in ("raman child", "raman sibling"))

# --- multimodal extraction: tables and equations must reach the index (RAG-Anything) ---
# standalone fixtures outside the corpus: the graph checks above count exact edges
import tempfile  # noqa: E402

import docx as _docx  # noqa: E402
import fitz  # noqa: E402
from docx.oxml import parse_xml  # noqa: E402

_td = Path(tempfile.mkdtemp(prefix="brain-mm-"))
_dx = _docx.Document()
_dx.add_paragraph("Einstein showed ")
_p = _dx.paragraphs[-1]
_p._p.append(
    parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        "<m:r><m:t>E=mc</m:t></m:r></m:oMath>"
    )
)
_p.add_run(" in 1905.")
_tb = _dx.add_table(rows=2, cols=3)
for i, row in enumerate([["Method", "BLEU", "Speed"], ["ours", "41.2", "fast"]]):
    for j, cell in enumerate(row):
        _tb.rows[i].cells[j].text = cell
_dx.add_paragraph("Trailing paragraph.")
_dxpath = _td / "probe.docx"
_dx.save(_dxpath)
ext = extractors.extract(_dxpath)
check("docx table lands as a markdown grid", "| Method | BLEU | Speed |" in ext["text"])
check("docx table rows survive together", "| ours | 41.2 | fast |" in ext["text"])
check("docx equation text is not deleted", "E=mc" in ext["text"] and "1905" in ext["text"])
check("docx paragraphs keep their order", ext["text"].index("Einstein") < ext["text"].index("Trailing"))

_pdf = fitz.open()
_pg = _pdf.new_page(width=400, height=250)
_pg.insert_text(fitz.Point(40, 40), "Results are summarized below.")
_rows = [["Method", "BLEU", "Speed"], ["ours", "41.2", "fast"], ["base", "38.0", "slow"]]
_x0, _y0, _cw, _ch = 40, 60, 100, 30
for _i in range(4):
    _pg.draw_line(fitz.Point(_x0, _y0 + _i * _ch), fitz.Point(_x0 + 3 * _cw, _y0 + _i * _ch))
for _j in range(4):
    _pg.draw_line(fitz.Point(_x0 + _j * _cw, _y0), fitz.Point(_x0 + _j * _cw, _y0 + 3 * _ch))
for _i, _row in enumerate(_rows):
    for _j, _cell in enumerate(_row):
        _pg.insert_text(fitz.Point(_x0 + _j * _cw + 8, _y0 + _i * _ch + 20), _cell, fontsize=11)
_pdfpath = _td / "probe.pdf"
_pdf.save(_pdfpath)
_pdf.close()
ext = extractors.extract(_pdfpath)
check("pdf table lands as a markdown grid", "| Method | BLEU | Speed |" in ext["text"])
check("pdf table rows survive together", "| base | 38.0 | slow |" in ext["text"])
check("pdf text around the table survives", "Results are summarized below." in ext["text"])
check("pdf raw flattened table is replaced", "Method\nBLEU\nSpeed" not in ext["text"])

print(f"\nSMOKE PASSED ({ok} checks)")
