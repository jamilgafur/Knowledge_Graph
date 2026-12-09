"""Pure-logic tests (no LLM, no external services). Run: python tests/test_core.py"""

import json
import os
import sys
import tempfile
from pathlib import Path

# app.config reads these at import time: point the whole test run at a throwaway sandbox
_DATA = tempfile.mkdtemp(prefix="brain-test-data-")
_SRCS = tempfile.mkdtemp(prefix="brain-test-srcs-")
os.environ.setdefault("BRAIN_DATA_DIR", _DATA)
os.environ.setdefault("BRAIN_SOURCES_ROOT", _SRCS)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.ingest.chunker import _split_headings, chunk_text
from app.ingest.drill import parse_ideas
from app.ingest.notes import extractive_note, slugify
from app.ingest.scanner import _ignored, diff, safe_upload_name

ok = 0


def check(name: str, cond: bool) -> None:
    """Assert one condition and count it toward the run total; the name identifies the failure."""
    global ok
    assert cond, f"FAIL: {name}"
    ok += 1
    print(f"  ok {name}")


# --- chunker ---
sections = _split_headings("preamble\n# Intro\nhello world\n# Methods\n" + "x" * 5000)
check("splits on headings", len(sections) == 3 and sections[1][0] == "Intro")
chunks = chunk_text("# A\n" + "word " * 3000, chunk_chars=2000, overlap=200)
check("windows + keeps heading", len(chunks) > 1 and all(c["heading_path"] == "A" for c in chunks))
check(
    "overlap exists",
    chunks[0]["text"][-150:][:50] in chunks[1]["text"][: len(chunks[0]["text"][-100:])]
    or chunks[0]["text"][-100:] in chunks[1]["text"],
)
small = chunk_text("tiny text")
check("small doc -> 1 chunk", len(small) == 1 and small[0]["text"] == "tiny text")

# --- scanner diff (pure) ---
manifest = {
    "a.pdf": {"sha256": "1", "mtime": 1, "size": 1, "ext": ".pdf"},
    "b.md": {"sha256": "2", "mtime": 1, "size": 1, "ext": ".md"},
    "c.txt": {"sha256": "3-new", "mtime": 1, "size": 1, "ext": ".txt"},
}
manifest["broken.pdf"] = {"sha256": "4", "mtime": 1, "size": 1, "ext": ".pdf"}
known = {
    "a.pdf": ("1", "indexed"),
    "c.txt": ("3-old", "indexed"),
    "gone.html": ("9", "indexed"),
    "broken.pdf": ("4", "error"),
}
d = diff(manifest, known)
check("diff new", d["new"] == ["b.md"])
check("diff changed", d["changed"] == ["c.txt"])
check("diff unchanged", d["unchanged"] == ["a.pdf"])
check("diff missing", d["missing"] == ["gone.html"])

# --- upload name validation (trust boundary) ---
check("upload strips traversal", safe_upload_name("../../etc/passwd.pdf") == "passwd.pdf")
check("upload strips backslash traversal", safe_upload_name("..\\..\\evil.pdf") == "evil.pdf")
check("upload keeps plain name", safe_upload_name("notes 2024.pdf") == "notes 2024.pdf")
for bad in ("", "   ", "..", "run.exe", "noext", ".pdf", "../../x"):
    try:
        safe_upload_name(bad)
    except ValueError:
        continue
    raise AssertionError(f"FAIL: upload accepts {bad!r}")
ok += 1
print("  ok upload rejects bad names")
check("diff retries errored file with same hash", d["retry"] == ["broken.pdf"])

# --- .brainignore (gitignore-lite) ---
check("ignore glob match", _ignored("build/report.pdf", ["*.pdf"]))
check("ignore dir prefix", _ignored("tmp/x.pdf", ["tmp/"]))
check("ignore nested dir", _ignored(".git/objects/x.md", [".git/*"]))
check("ignore no match", not _ignored("notes/a.pdf", ["*.md"]))

# --- slugify ---
check("slug basic", slugify("Attention Is All You Need!") == "attention-is-all-you-need")
check("slug strips unicode", slugify("Café Über Étude.pdf") == "cafe-uber-etudepdf")
check("slug empty -> untitled", slugify("!!!") == "untitled")
check("slug len cap", len(slugify("x " * 200)) <= 80)

# --- Tier-0 extractive note (no generator) ---
_e = extractive_note("First sentence here. Second one follows. Third should be cut.", "My Doc")
check("extractive title falls back to hint", _e["title"] == "My Doc")
check("extractive summary takes two sentences", _e["summary"] == "First sentence here. Second one follows.")
check("extractive has no model fields", _e["wikilinks"] == [] and _e["suggested_tags"] == [])
check("extractive claims no generator", _e["generated"] is False)
check(
    "extractive body carries title + summary",
    _e["body_md"].startswith("# My Doc") and _e["summary"] in _e["body_md"],
)
check("extractive empty text -> empty summary", extractive_note("", "T")["summary"] == "")
check("extractive no hint -> untitled", extractive_note("Some text. More.", "")["title"] == "untitled")
_long = extractive_note("word " * 200, "L")
check("extractive summary is bounded", len(_long["summary"]) <= 300)

# --- synthesize_note must survive a missing/down generator (never fail the file) ---
import asyncio  # noqa: E402

from app.ingest import notes as _notes  # noqa: E402

_file_row = {"title": "Report", "path": "docs/report.md"}


async def _raising_chat(*a, **kw):
    raise RuntimeError("ollama down")


_orig_chat = _notes.chat
_notes.chat = _raising_chat
try:
    _s = asyncio.run(_notes.synthesize_note(_file_row, "Alpha is here. Beta follows. Gamma.", []))
finally:
    _notes.chat = _orig_chat
check("down generator -> extractive note, no raise", _s["summary"] == "Alpha is here. Beta follows.")
check("down generator keeps the file title", _s["title"] == "Report")
check("degraded note claims no generator", _s["generated"] is False)

_seen = []


async def _recording_chat(*a, **kw):
    _seen.append(1)
    return '{"title": "Hallucinated", "summary": "Made up."}'


_notes.chat = _recording_chat
try:
    _stub = asyncio.run(_notes.synthesize_note(_file_row, "", []))
finally:
    _notes.chat = _orig_chat
check("empty text never reaches the model (no hallucination)", _seen == [])
check("empty text note is a stub from the filename", _stub["title"] == "Report" and _stub["summary"] == "")

# generator disabled via config -> no model call, extractive note
from app import config as _cfg  # noqa: E402

_saved = _cfg.get()["models"]["chat"]
_cfg.get()["models"]["chat"] = ""
try:
    _d = asyncio.run(_notes.synthesize_note(_file_row, "One. Two. Three.", []))
finally:
    _cfg.get()["models"]["chat"] = _saved
check("disabled generator -> extractive note", _d["summary"] == "One. Two.")

# --- drill idea parsing ---
good = parse_ideas(
    'some prose [{"title":"Attention","summary":"s","key_points":["a"],"related":["BN"]},'
    ' {"title":"BN"}] trailing'
)
check("parses ideas", len(good) == 2 and good[0]["title"] == "Attention" and good[0]["related"] == ["BN"])
check("idea default fields", good[1]["summary"] == "" and good[1]["key_points"] == [])
check("rejects garbage", parse_ideas("not json at all") == [])
check("rejects non-list", parse_ideas('{"title":"x"}') == [])
check("caps at 8", len(parse_ideas("[" + ",".join('{"title":"t%d"}' % i for i in range(12)) + "]")) == 8)

# --- multi-user / multi-folder (real sqlite in the sandbox) ---
from app import config, db, identity
from app.ingest import scanner

(Path(_SRCS) / "papers").mkdir()
(Path(_SRCS) / "books").mkdir()
db.init()  # seeds user "default" + a folder at the sources root
folders = identity.folders_for("default")
check("seeded one user", len(identity.list_users()) == 1)
check("seeded one folder", len(folders) == 1)

f1 = folders[0]["id"]
f2 = identity.add_folder("default", "papers", "papers")["id"]
info = {"sha256": "aa", "mtime": 1, "size": 1, "ext": ".md"}
i1 = scanner.upsert_file(f1, "same.md", info, "indexed")
i2 = scanner.upsert_file(f2, "same.md", info, "indexed")
check("same relpath in two folders -> two file rows", i1 != i2)
check(
    "known_hashes is folder-scoped",
    set(scanner.known_hashes(f2)) == {"same.md"},
)

# folder path safety (trust boundary)
try:
    identity.add_folder("default", "evil", "..")
    escaped = True
except ValueError:
    escaped = False
check("folder path escape rejected", escaped is False)
try:
    identity.add_folder("default", "missing", "no-such-dir")
    exists = True
except ValueError:
    exists = False
check("nonexistent folder rejected", exists is False)

# per-user isolation: tags, files, config
db.run("INSERT INTO tags(name) VALUES ('default-tag')")
config.patch({"retag_shortlist": 33})
identity.create_user("alice")
db.init()

try:
    identity.create_user("alice")
    dup = True
except ValueError:
    dup = False
check("duplicate user rejected", dup is False)

identity.current_user.set("alice")
check("new user starts with zero tags", db.one("SELECT COUNT(*) AS n FROM tags")["n"] == 0)
check("new user starts with zero files", db.one("SELECT COUNT(*) AS n FROM files")["n"] == 0)
check("new user gets default settings", config.get()["retag_shortlist"] == 150)
db.run("INSERT INTO tags(name) VALUES ('alice-tag')")

identity.current_user.set("default")
names = {r["name"] for r in db.q("SELECT name FROM tags")}
check("default user keeps only own tags", names == {"default-tag"})
check("per-user settings stick", config.get()["retag_shortlist"] == 33)
identity.current_user.set("alice")
alice_tags = {r["name"] for r in db.q("SELECT name FROM tags")}
check("alice sees only her tags", alice_tags == {"alice-tag"})
identity.current_user.set("default")

# jobs are global rows filtered per user
db.grun("INSERT INTO jobs(id, user_slug, kind) VALUES ('j1', 'alice', 'scan')")
hidden = db.gone("SELECT id FROM jobs WHERE id='j1' AND user_slug='default'")
check("alice's job hidden from default", hidden is None)
visible = db.gone("SELECT id FROM jobs WHERE id='j1' AND user_slug='alice'")
check("alice's job visible to alice", visible is not None)

# --- files rebuild interrupted mid-migration recovers (cost real data once) ---
from app.pipeline import _folders_to_scan

identity.create_user("bob")
db.init()
bob_fid = identity.add_folder("bob", "books", "books")["id"]
identity.current_user.set("bob")
with db.conn() as c:
    c.executescript(
        """DROP TABLE files;
        CREATE TABLE files_old (
          id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, sha256 TEXT NOT NULL,
          mtime REAL NOT NULL, size INTEGER NOT NULL, type TEXT NOT NULL, title TEXT,
          meta_json TEXT DEFAULT '{}', status TEXT NOT NULL DEFAULT 'new', error TEXT,
          added_at TEXT DEFAULT (datetime('now')), indexed_at TEXT);
        INSERT INTO files_old(path, sha256, mtime, size, type, status)
          VALUES ('a.md', 'h1', 1, 1, '.md', 'indexed'), ('b.pdf', 'h2', 1, 1, '.pdf', 'error');
        CREATE TABLE files (
          id INTEGER PRIMARY KEY,
          folder_id INTEGER NOT NULL DEFAULT 1,
          path TEXT NOT NULL,
          sha256 TEXT NOT NULL, mtime REAL NOT NULL, size INTEGER NOT NULL,
          type TEXT NOT NULL, title TEXT, meta_json TEXT DEFAULT '{}',
          status TEXT NOT NULL DEFAULT 'new', error TEXT,
          added_at TEXT DEFAULT (datetime('now')), indexed_at TEXT,
          UNIQUE(folder_id, path));"""
    )
db._init_current()  # must finish the stranded copy, then drop files_old
rows = db.q("SELECT path, folder_id, status FROM files ORDER BY path")
check("interrupted files rebuild recovered rows", [r["path"] for r in rows] == ["a.md", "b.pdf"])
check("recovered rows land on first folder", all(r["folder_id"] == bob_fid for r in rows))
check(
    "files_old dropped after recovery",
    db.one("SELECT name FROM sqlite_master WHERE name='files_old'") is None,
)

# --- scan skips folders whose root is missing (must not mark files stale) ---
with identity.gconn() as c:
    c.execute("INSERT INTO folders(user_slug, name, root) VALUES ('bob', 'gone', '/nonexistent-xyz')")
active, skipped = _folders_to_scan(None)
check("existing folder stays active", [f["name"] for f in active] == ["books"])
check("missing root is skipped", [f["name"] for f in skipped] == ["gone"])
_, skipped_only = _folders_to_scan(skipped[0]["id"])
check("folder_id targeting respected before skip", [f["name"] for f in skipped_only] == ["gone"])
identity.current_user.set("default")

# --- settings gate: wrong type rejected, quotes/backslashes round-trip through TOML ---
try:
    config.patch({"retag_shortlist": "33"})
    bad_type = True
except ValueError:
    bad_type = False
check("non-int setting rejected", bad_type is False)
check("rejected setting not persisted", config.get()["retag_shortlist"] == 33)
weird = 'x"\\yz'
config.patch({"models": {"chat": weird}})
check("quotes/backslashes survive TOML round-trip", config.load()["models"]["chat"] == weird)
config.patch({"models": {"chat": config.DEFAULTS["models"]["chat"]}})

# --- FTS search must not 500 on quotes in the query ---
from app.retrieval import _fts

check("quoted query does not raise", _fts('the "attention" mechanism', 20) == [])

# --- tagging one note must not fire a corpus-wide retag job ---
from app.tags import add_note_tag

db.run("INSERT INTO notes(slug, title) VALUES ('tnote', 'Test note')")
n_retag = db.gone("SELECT COUNT(*) AS n FROM jobs WHERE kind='retag'")["n"]
add_note_tag("tnote", "My Tag!")
check(
    "note tagging fires no retag job",
    db.gone("SELECT COUNT(*) AS n FROM jobs WHERE kind='retag'")["n"] == n_retag,
)
linked = db.one(
    "SELECT actor, pending FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug='tnote')"
    " AND tag_id=(SELECT id FROM tags WHERE name='my-tag')"
)
check("tag cleaned + linked to the note", linked["actor"] == "user" and linked["pending"] == 0)

# --- a running scan blocks a second overlapping one (edge rebuilds would tear) ---
from app.jobs import submit

db.grun("INSERT INTO jobs(id, user_slug, kind, status) VALUES ('f1', 'default', 'scan', 'running')")
check("second scan returns the running job", submit("scan") == "f1")
targeted = submit("scan", {"paths": ["x.md"]})
check("targeted ingest is never swallowed", targeted != "f1")
check("full scan not deduped to a targeted one", submit("scan") == "f1")
db.grun("DELETE FROM jobs WHERE id IN ('f1', ?)", (targeted,))

# --- one backlink row per note even when both edge kinds connect the pair ---
from app.ingest.linker import backlinks

db.run("INSERT INTO notes(slug, title) VALUES ('bl-a', 'A')")
db.run("INSERT INTO notes(slug, title) VALUES ('bl-b', 'B')")
bl_ids = {r["slug"]: r["id"] for r in db.q("SELECT id, slug FROM notes WHERE slug LIKE 'bl-%'")}
for kind in ("link", "similar"):
    db.run(
        "INSERT INTO edges(src_note, dst_note, kind) VALUES (?, ?, ?)",
        (bl_ids["bl-a"], bl_ids["bl-b"], kind),
    )
one_row = [r for r in backlinks(bl_ids["bl-b"]) if r["slug"] == "bl-a"]
check(
    "backlinks dedupe across kinds",
    len(one_row) == 1 and "link" in one_row[0]["kind"] and "similar" in one_row[0]["kind"],
)

# --- review swipe undo must restore the exact prior tag state ---
from app.review import record, undo


def tag_row(tag: str):
    """note_tags actor/pending for the test note 'tnote' + the given tag, None when unlinked."""
    return db.one(
        "SELECT actor, pending FROM note_tags WHERE note_id=(SELECT id FROM notes WHERE slug='tnote')"
        " AND tag_id=(SELECT id FROM tags WHERE name=?)",
        (tag,),
    )


record("tnote", "swipe-tag", "because", "accept")
check("accept applies tag", tag_row("swipe-tag") is not None)
undo()
check("undo accept removes it", tag_row("swipe-tag") is None)
record("tnote", "my-tag", "not a fit", "reject")
check("reject removes existing tag", tag_row("my-tag") is None)
undo()
restored = tag_row("my-tag")
check("undo reject restores prior row", restored is not None and restored["actor"] == "user")

# --- legacy tables with dangling 'files_old' FK refs get rewritten in place ---
identity.create_user("carol")
db.init()
identity.current_user.set("carol")
with db.conn() as c:
    c.executescript("""
        PRAGMA foreign_keys=OFF;
        DROP TABLE notes;
        DROP TABLE chunks;
        CREATE TABLE notes (
          id INTEGER PRIMARY KEY, slug TEXT UNIQUE NOT NULL,
          file_id INTEGER REFERENCES "files_old"(id) ON DELETE SET NULL,
          parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE, level INTEGER DEFAULT 0,
          title TEXT NOT NULL, summary TEXT DEFAULT '', body_md TEXT DEFAULT '',
          version INTEGER DEFAULT 1, stale INTEGER DEFAULT 0, created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE chunks (
          id INTEGER PRIMARY KEY,
          file_id INTEGER NOT NULL REFERENCES "files_old"(id) ON DELETE CASCADE,
          seq INTEGER NOT NULL, heading_path TEXT DEFAULT '', text TEXT NOT NULL,
          page INTEGER, offset_start INTEGER DEFAULT 0
        );
        INSERT INTO notes(slug, title) VALUES ('carol-note', 'Carol');
        INSERT INTO chunks(file_id, seq, text) VALUES (1, 0, 'carol chunk');
        PRAGMA foreign_keys=ON;
    """)
db._init_current()
notes_sql = db.one("SELECT sql FROM sqlite_master WHERE name='notes'")["sql"]
check("files_old FK rewritten", '"files_old"' not in notes_sql and '"files"' in notes_sql)
db.run("INSERT INTO notes(slug, title) VALUES ('carol-2', 'Carol 2')")
check("notes insert works post-repair", db.one("SELECT COUNT(*) AS n FROM notes")["n"] == 2)
identity.current_user.set("default")

# --- uploads never silently replace an earlier upload ---
from app.ingest.scanner import has_unindexed, tree_signature, unique_upload_name  # noqa: E402

up = Path(tempfile.mkdtemp())
(up / "notes.pdf").write_text("first")
check("upload keeps an unused name", unique_upload_name(up, "other.pdf") == "other.pdf")
check("upload suffixes a clashing name", unique_upload_name(up, "notes.pdf") == "notes-1.pdf")
(up / "notes-1.pdf").write_text("second")
check("upload suffixes again on another clash", unique_upload_name(up, "notes.pdf") == "notes-2.pdf")

# --- one retag job per tag at a time ---
db.grun(
    "INSERT INTO jobs(id, user_slug, kind, status, payload_json) VALUES ('r1','default','retag','running',?)",
    (json.dumps({"tag": "dupe"}),),
)
same = submit("retag", {"tag": "dupe"})
check("second retag for the same tag joins the running one", same == "r1")
other = submit("retag", {"tag": "else"})
check("a different tag starts its own retag", other != "r1")
db.grun("DELETE FROM jobs WHERE id IN ('r1', ?)", (other,))

# --- search must keep 1-char terms (CJK queries need them) ---
from app.retrieval import _fts  # noqa: E402

_cjk_fid = db.one("SELECT id FROM files LIMIT 1")["id"]
db.run("INSERT INTO chunks(file_id, seq, text) VALUES (?, 99, ?)", (_cjk_fid, "知识图谱 self evolving"))
check("fts finds a 1-char CJK term", len(_fts("谱", 20)) == 1)

# --- health must tell 'models not pulled yet' from 'broken' ---
from app.ollama_client import _models_ready  # noqa: E402

_cfgm = {"chat": "llama3.1:8b", "embed": "nomic-embed-text"}
check("readiness detects a missing model", not _models_ready(["llama3.1:8b"], _cfgm))
check("readiness accepts :latest names", _models_ready(["llama3.1:8b", "nomic-embed-text:latest"], _cfgm))

# --- watcher idle check: tree signature + un-indexed files ---
bdir = Path(_SRCS) / "books"
sig0 = tree_signature(bdir)
(bdir / "new.md").write_text("hello")
check("tree signature sees a new file", sig0 != tree_signature(bdir))
db.run(
    "INSERT INTO files(folder_id, path, sha256, mtime, size, type, status)"
    " VALUES (1,'pending.md','h',1,1,'.md','new')"
)
check("un-indexed files keep the scan loop honest", has_unindexed() is True)

# --- changed source stales its drilled ideas ---
from app.ingest.notes import stale_children  # noqa: E402

_pfid = db.one("SELECT id FROM files LIMIT 1")["id"]
db.run("INSERT INTO notes(slug, file_id, title, level) VALUES ('p-note', ?, 'P', 0)", (_pfid,))
db.run(
    "INSERT INTO notes(slug, file_id, parent_id, title, level)"
    " VALUES ('c-note', ?, (SELECT id FROM notes WHERE slug='p-note'), 'C', 1)",
    (_pfid,),
)
check("changed source stales its drilled ideas", stale_children(_pfid) == 1)
check("idea is stale after the change", db.one("SELECT stale FROM notes WHERE slug='c-note'")["stale"] == 1)
check("parent note stays current", db.one("SELECT stale FROM notes WHERE slug='p-note'")["stale"] == 0)

# --- knowledge-graph registry: point an LLM at each brain by name ---
import sqlite3 as _sq  # noqa: E402

import app.brains as brains  # noqa: E402

bd = Path(tempfile.mkdtemp())
(bd / "users" / "default").mkdir(parents=True)
_c = _sq.connect(bd / "users" / "default" / "brain.db")
_c.executescript(
    """
    CREATE TABLE notes (id INTEGER PRIMARY KEY, slug TEXT, file_id INTEGER, parent_id INTEGER,
      level INTEGER DEFAULT 0, kind TEXT DEFAULT '', title TEXT, summary TEXT DEFAULT '',
      body_md TEXT DEFAULT '', stale INTEGER DEFAULT 0, created_at TEXT DEFAULT (datetime('now')));
    CREATE TABLE files (id INTEGER PRIMARY KEY, path TEXT, meta_json TEXT, mtime REAL);
    CREATE TABLE edges (id INTEGER PRIMARY KEY);
    CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT, description TEXT);
    """
)
_c.execute(
    "INSERT INTO files(id, path, meta_json, mtime) VALUES (1,'p.pdf','{\"created\": \"D:20170606\"}', 1)"
)
_c.execute("INSERT INTO notes(slug, file_id, level, title) VALUES ('a', 1, 0, 'A')")
_c.execute("INSERT INTO notes(slug, file_id, level, kind, title) VALUES ('a1', 1, 1, 'method', 'A m')")
_c.execute("INSERT INTO tags(name) VALUES ('x')")
_c.commit()
_c.close()
reg = Path(tempfile.mkdtemp()) / "brains.toml"
reg.write_text(
    "[brains.harness]\n"
    f"data_dir = {json.dumps(str(bd))}\n"
    'user = "default"\n'
    'description = "harness project graph"\n'
)
brains.REGISTRY_PATH = reg
_b = brains.registry()
check("registry lists named brains", "harness" in _b and "second-brain" in _b)
check("brain entry carries description", _b["harness"]["description"] == "harness project graph")
check("resolve finds a brain", brains.resolve("harness")["user"] == "default")
_miss = False
try:
    brains.resolve("nope")
except KeyError:
    _miss = True
check("unknown brain raises with the options", _miss)
_s = brains._stats(str(bd), "default")
check("brain stats count documents and parts", _s["documents"] == 1 and _s["parts"] == 1 and _s["tags"] == 1)
check("brain stats span the docs' real dates", _s["date_span"] == ["2017-06-06", "2017-06-06"])

# --- usage-signal session keys + validation ---
import app.adapt as adaptmod  # noqa: E402

check(
    "query session keys are normalized",
    adaptmod.norm_query(" Graphene  Synthesis ") == "graphene synthesis",
)
_badkind = False
try:
    adaptmod.record("bogus", ["x"])
except ValueError:
    _badkind = True
check("unknown signal kinds are rejected", _badkind)

# --- timeline dates ---
from app.ingest.extractors import _norm_date, doc_date  # noqa: E402

check("pdf D: date normalized", _norm_date("D:20170606123456+02'00'") == "2017-06-06")
check("iso date normalized", _norm_date("2017-06-06 12:00:00") == "2017-06-06")
check("junk date yields empty", _norm_date("sometime") == "")
check(
    "metadata date wins over mtime",
    doc_date('{"created": "D:20170606"}', 1700000000.0, "2026-01-01 00:00:00") == "2017-06-06",
)
check("created_at fallback for date", doc_date("{}", 0, "2026-01-01 00:00:00") == "2026-01-01")
bad_key = True
try:
    config.patch({"no_such_setting": 1})
except ValueError:
    bad_key = False
check("unknown setting rejected", bad_key is False)

# --- breakdown parts carry their facet kind ---
_p = parse_ideas('[{"title":"T","kind":"related-work","summary":"s"},{"title":"U","summary":"s"}]')
check("part keeps its kind", _p[0]["kind"] == "related-work")
check("part defaults to idea kind", _p[1]["kind"] == "idea")
check(
    "multi-facet kind collapses to the first",
    parse_ideas('[{"title":"T","kind":"idea | claim | method","summary":"s"}]')[0]["kind"] == "idea",
)

# --- edge provenance: confidence / is_inferred / created_at (new installs) ---
_ecols = {r[1] for r in db.q("PRAGMA table_info(edges)")}
check("edges carry provenance columns", {"confidence", "is_inferred", "created_at"} <= _ecols)
_tn = db.one("SELECT id FROM notes WHERE slug='tnote'")["id"]
db.run(
    "INSERT INTO edges(src_note, dst_note, kind, confidence, is_inferred) VALUES (?,?,?,0.5,1)",
    (_tn, _tn, "probe"),
)
_probe = db.one("SELECT confidence, is_inferred, created_at FROM edges WHERE kind='probe'")
check("edge provenance defaults land", _probe["confidence"] == 0.5 and _probe["is_inferred"] == 1)
check("edge created_at backfilled", bool(_probe["created_at"]))

# --- migration adds the provenance columns to a pre-upgrade edges table ---
identity.create_user("dave")
db.init()
identity.current_user.set("dave")
with db.conn() as c:
    c.executescript("""
        DROP TABLE edges;
        CREATE TABLE edges (
          src_note INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
          dst_note INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
          kind TEXT NOT NULL, weight REAL DEFAULT 1.0, evidence TEXT DEFAULT '',
          PRIMARY KEY (src_note, dst_note, kind));
        INSERT INTO notes(slug, title) VALUES ('d1', 'D1'), ('d2', 'D2');
        INSERT INTO edges(src_note, dst_note, kind) VALUES (1, 2, 'semantic');
    """)
db._init_current()
_mig = db.one("SELECT confidence, is_inferred, created_at FROM edges WHERE kind='similar'")
check("migrated edge gets defaults", _mig["confidence"] == 1.0 and _mig["is_inferred"] == 0)
check("migrated created_at backfilled", bool(_mig["created_at"]))
check("migrated edge kind renamed", db.one("SELECT COUNT(*) AS n FROM edges WHERE kind='semantic'")["n"] == 0)
identity.current_user.set("default")

# --- typed relation triples: predicates normalize + parse + resolve ---
from app.ingest.triples import normalize_predicate, parse_triples, resolve_triples  # noqa: E402

check("predicate normalized to snake_case", normalize_predicate("Causes Of Failure!") == "causes_of_failure")
check("predicate cap at 40", len(normalize_predicate("x_" * 50)) <= 40)
check("predicate empty -> dropped", normalize_predicate("!!!") == "")
check(
    "null-ish predicates are not relations",
    all(normalize_predicate(p) == "" for p in ("null", "None", "no relation")),
)
_tt = parse_triples(
    'junk [{"subject":"A","predicate":"Causes","object":"B","quote":"q","confidence":1.5}] tail'
)
check(
    "triple parses + clamps confidence",
    len(_tt) == 1 and _tt[0]["predicate"] == "causes" and _tt[0]["confidence"] == 1.0,
)
check(
    "triple without predicate dropped", parse_triples('[{"subject":"A","predicate":"","object":"B"}]') == []
)
check("triple garbage rejected", parse_triples("not json") == [])
check(
    "triples capped",
    len(
        parse_triples("[" + ",".join('{"subject":"A","predicate":"p","object":"B"}' for _ in range(20)) + "]")
    )
    == 12,
)
_rt = resolve_triples(
    [
        {"subject": "A", "predicate": "p", "object": "B"},
        {"subject": "A", "predicate": "p", "object": "A"},
        {"subject": "A", "predicate": "p", "object": "C"},
        {"subject": "a", "predicate": "p", "object": "b"},
    ],
    {"a": 1, "b": 2},
)
check(
    "dangling + self-loop + dup triple dropped", len(_rt) == 1 and _rt[0]["src"] == 1 and _rt[0]["dst"] == 2
)

# --- multi-hop traversal: fewest hops win, links break ties ---
from app.ingest.linker import find_path, neighborhood, path_in  # noqa: E402

check(
    "path prefers fewer hops",
    [s[0] for s in path_in([(1, 2, "a", 1.0), (2, 3, "b", 0.1), (1, 3, "c", 0.9)], 1, 3)] == [1, 3],
)
check(
    "equal hops -> stronger links win",
    [s[0] for s in path_in([(1, 2, "a", 0.9), (2, 3, "b", 0.9), (1, 4, "c", 0.1), (4, 3, "d", 0.1)], 1, 3)]
    == [1, 2, 3],
)
check("unconnected -> None", path_in([(1, 2, "a", 1.0)], 1, 9) is None)
check("max_hops respected", path_in([(1, 2, "a", 1.0), (2, 3, "b", 1.0)], 1, 3, max_hops=1) is None)
check("src == dst -> trivial path", path_in([], 5, 5) == [(5, None, None)])
for _s, _t in (("px", "PX"), ("py", "PY"), ("pz", "PZ")):
    db.run("INSERT INTO notes(slug, title) VALUES (?, ?)", (_s, _t))
_pids = {r["slug"]: r["id"] for r in db.q("SELECT id, slug FROM notes WHERE slug LIKE 'p_'")}
db.run(
    "INSERT INTO edges(src_note, dst_note, kind, weight) VALUES (?,?,?,1.0)",
    (_pids["px"], _pids["py"], "link"),
)
db.run(
    "INSERT INTO edges(src_note, dst_note, kind, weight) VALUES (?,?,?,1.0)",
    (_pids["py"], _pids["pz"], "causes"),
)
# same pair, two kinds: the filtered-out kind must not leak into the triplet output even
# when both of its endpoints are in range via the allowed kind
db.run(
    "INSERT INTO edges(src_note, dst_note, kind, weight) VALUES (?,?,?,1.0)",
    (_pids["px"], _pids["py"], "causes"),
)
_fp = find_path(_pids["px"], _pids["pz"])
check(
    "find_path walks the chain", _fp["hops"] == 2 and [s["slug"] for s in _fp["steps"]] == ["px", "py", "pz"]
)
check("path step names its relation", _fp["steps"][2]["via"] == "causes")
check("path yields no internal ids", all("id" not in s for s in _fp["steps"]))
_nb = neighborhood(_pids["py"], hops=1, kinds=["causes"])
check("neighborhood filters relations", "causes" in _nb["triplets"] and "[link " not in _nb["triplets"])
check("neighborhood formats triplets", "PY —[causes 1.00]→ PZ" in _nb["triplets"])
check("neighborhood node list has hops", {n["slug"] for n in _nb["nodes"]} == {"px", "py", "pz"})

# --- community detection + link prediction cores ---
from app.consolidate import adamic_adar, detect_communities  # noqa: E402

_comms = detect_communities([(1, 2, 1.0), (2, 3, 1.0), (3, 1, 1.0), (4, 5, 1.0)])
check("triangle clusters together", _comms[1] == _comms[2] == _comms[3])
check("separate component separate cluster", _comms[4] == _comms[5] and _comms[4] != _comms[1])
check("isolated node maps to itself", detect_communities([(1, 2, 1.0)]).get(9, 9) == 9)
_cand = adamic_adar([(1, 2, 1.0), (1, 3, 1.0), (1, 4, 1.0)])
check("aa proposes missing links", {(_c[0], _c[1]) for _c in _cand} == {(2, 3), (2, 4), (3, 4)})
check("aa skips existing edges", all((_c[0], _c[1]) not in ((1, 2), (1, 3), (1, 4)) for _c in _cand))
check("aa empty graph -> no candidates", adamic_adar([]) == [])

# --- commit_memory: gated MCP write path ---
import asyncio  # noqa: E402

import app.ingest.notes as _notesmod  # noqa: E402
from app.mcp_server import call_tool, writes_enabled  # noqa: E402


async def _fake_embed(texts, **kw):
    """Offline stub: CI has sqlite-vec but no ollama; asserted notes still get a vector."""
    return [[0.0] * 768 for _ in texts]


_notesmod.embed = _fake_embed  # never hit ollama from the unit gate

check("writes disabled by default", writes_enabled() is False)
_gate = asyncio.run(
    call_tool("commit_memory", {"subject": "A", "predicate": "p", "object": "B", "source": "s"})
)
check("commit_memory refuses when disabled", "disabled" in _gate)
os.environ["BRAIN_MCP_WRITES"] = "1"
_cm = json.loads(
    asyncio.run(
        call_tool(
            "commit_memory",
            {"subject": "Espresso", "predicate": "Pairs With!", "object": "Croissant", "source": "chat"},
        )
    )
)
check(
    "commit creates asserted notes",
    _cm["committed"] is True and _cm["created_notes"] == ["Espresso", "Croissant"],
)
_cm_edge = db.one("SELECT confidence, is_inferred FROM edges WHERE kind='pairs_with'")
check("committed edge lands as asserted", _cm_edge["confidence"] == 0.5 and _cm_edge["is_inferred"] == 0)
check(
    "asserted notes stay out of doc/idea views",
    db.one("SELECT level, kind FROM notes WHERE slug='espresso'")["level"] == 2,
)
asyncio.run(
    call_tool(
        "commit_memory",
        {"subject": "espresso", "predicate": "pairs_with", "object": "croissant", "source": "chat"},
    )
)
check(
    "re-commit corroborates",
    db.one("SELECT confidence FROM edges WHERE kind='pairs_with'")["confidence"] == 0.6,
)
check(
    "self-relation rejected",
    "same note"
    in asyncio.run(
        call_tool(
            "commit_memory", {"subject": "Espresso", "predicate": "x", "object": "espresso", "source": "s"}
        )
    ),
)
del os.environ["BRAIN_MCP_WRITES"]

# --- embedding task prefixes, chunk context header, and the re-embed signature ---
from app import pipeline as pl  # noqa: E402
from app.ollama_client import prefix_texts  # noqa: E402

check("query task prefix applied", prefix_texts(["q"], "query")[0] == "task: search result | query: q")
check(
    "document template fills title/text slots",
    prefix_texts(["d"], titles=["a/b.md Intro"])[0] == "title: a/b.md Intro | text: d",
)
check("document template title defaults to none", prefix_texts(["d"])[0] == "title: none | text: d")
config.patch({"embed_query_prefix": "", "embed_document_prefix": ""})
check(
    "empty prefixes pass text through",
    prefix_texts(["x"], "query") == ["x"] and prefix_texts(["y"]) == ["y"],
)
config.patch({"embed_query_prefix": "search_query: ", "embed_document_prefix": "search_document: "})
check("plain prefixes still prepend (nomic-style)", prefix_texts(["d"])[0] == "search_document: d")
config.patch({"embed_query_prefix": "task: search result | query: "})
config.patch({"embed_document_prefix": "title: {title} | text: {text}"})
check(
    "chunk embed text carries its location header",
    pl.chunk_embed_text("a/b.md", "Intro", "text") == "a/b.md\nIntro\n\ntext",
)
check("chunk embed text is bare without a header", pl.chunk_embed_text("", "", "t") == "t")
check("chunk embed title is just the header", pl.chunk_embed_title("a/b.md", "Intro") == "a/b.md\nIntro")

# --- table serialization keeps row/column relationships (RAG-Anything multimodal) ---
from app.ingest.extractors import _table_md  # noqa: E402

_md = _table_md([["Method", "BLEU"], ["ours", "41.2"]])
check(
    "table becomes a markdown grid",
    _md == "| Method | BLEU |\n|---|---|\n| ours | 41.2 |",
)
check(
    "pipes in cells are escaped",
    _table_md([["h1", "h2"], ["a|b", "c"]]).splitlines()[2] == "| a\\|b | c |",
)
check(
    "all-empty spacer columns are dropped",
    _table_md([["Method", "", "BLEU"], ["ours", "", "41.2"]])
    == "| Method | BLEU |\n|---|---|\n| ours | 41.2 |",
)
_trunc = _table_md([["h"], ["1"], ["2"], ["3"]], max_rows=2)
check("giant tables truncate with a marker", "more rows" in _trunc and "| 3 |" not in _trunc)
check("empty table serializes to nothing", _table_md([]) == "")

# --- parent/child chunking: children tile the parent at sentence bounds, offsets exact ---
from app.ingest.chunker import subsplit  # noqa: E402

_pc = "First sentence here. Second sentence follows! Third one? " + "Filler words go here. " * 20
_kids = subsplit(_pc, child_chars=80)
check("children split at sentence bounds", len(_kids) > 1)
check(
    "child offsets are exact into the parent",
    all(_pc[o : o + len(t)] == t for o, t in _kids),
)
check(
    "children tile the parent (only whitespace between them)",
    all(_pc[o1 + len(t1) : o2].strip() == "" for (o1, t1), (o2, _) in zip(_kids, _kids[1:])),
)

# --- composite chat query: follow-ups retrieve against the conversation tail ---
from app.chat import QUERY_CONTEXT_CHARS, composite_query  # noqa: E402

check("first turn queries the message alone", composite_query("what is raman?", []) == "what is raman?")
_h = [{"role": "user", "content": "raman band findings"}, {"role": "assistant", "content": "the D band"}]
check(
    "follow-up queries carry the conversation tail",
    composite_query("and the second one?", _h).endswith("the D band"),
)
_big = [{"role": "user", "content": "x" * (QUERY_CONTEXT_CHARS * 2)}]
check(
    "query context is capped",
    len(composite_query("q", _big)) == len("q\n") + QUERY_CONTEXT_CHARS,
)

# --- citation support: an answer sentence must draw its words from the cited passage ---
from app.chat import citation_support  # noqa: E402

_pa = "Prefix sharing across requests cuts time-to-first-token by up to 40% in our tests."
check("grounded citation passes", citation_support("Prefix sharing cuts time-to-first-token [1].", 1, _pa))
check("hallucinated claim is unsupported", not citation_support("Electrons are always green [1].", 1, _pa))
check(
    "fabricated figure is unsupported",
    not citation_support("Prefix sharing cuts latency by 90% [1].", 1, _pa),
)
check(
    "cited figure from the passage passes",
    citation_support("Prefix sharing cuts latency by 40% [1].", 1, _pa),
)
check("no marker is unsupported", not citation_support("Prefix sharing cuts latency.", 1, _pa))
check(
    "1-word sentence needs that word",
    citation_support("Raman [1]?", 1, "raman spectroscopy")
    and not citation_support("Xrd [1]?", 1, "raman spectroscopy"),
)

# --- two-phase tagging: local IDF decides the clear cases, the LLM gets the middle ---
from app.tags import idf_map, idf_verdict  # noqa: E402

_idf = idf_map([{"graphene", "raman", "spectrum"}, {"graphene", "layers"}, {"transformer", "attention"}])
check("rare terms weigh more than ubiquitous ones", _idf["transformer"] > _idf["graphene"])
check(
    "full tag containment applies locally",
    idf_verdict({"transformer", "attention"}, {"transformer", "attention", "extra"}, _idf) == "apply",
)
check("zero overlap clears locally", idf_verdict({"transformer"}, {"raman"}, _idf) == "clear")
check(
    "partial overlap goes to the LLM",
    idf_verdict({"transformer", "attention"}, {"transformer"}, _idf) == "ask",
)
check("small parent is its own child", subsplit("tiny text", 500) == [(0, "tiny text")])
check(
    "punctuation-free run stays whole (tables)",
    subsplit("| a | b |\n|---|---|\n| 1 | 2 |", 10) == [(0, "| a | b |\n|---|---|\n| 1 | 2 |")],
)

# --- retrieval eval harness math (tests/eval_retrieval.py grades live ranking changes) ---
from eval_retrieval import metrics, ranks_for  # noqa: E402

_r = [
    {"title": "Other", "snippet": "unrelated text", "path": "x.md", "note_slug": "x"},
    {"title": "Raman Notes", "snippet": "the D band", "path": "g.md", "note_slug": "g"},
]
check("rank of first matching hit (case-insensitive)", ranks_for(_r, ["d band"]) == 2)
check("no match is a miss", ranks_for(_r, ["succulents"]) == 0)
_m = metrics([1, 2, 0])
check(
    "hit@k and MRR math",
    _m == {"hit@1": 0.333, "hit@3": 0.667, "hit@5": 0.667, "mrr": 0.5},
)

identity.create_user("reembed")
db.init()
identity.current_user.set("reembed")
db.run("INSERT INTO embedding_meta(key, value) VALUES ('sig', ?)", (pl._sig(),))
check("matching signature needs no re-embed", pl.reembed_needed() is False)
db.run("DELETE FROM embedding_meta")
check("no rows yet needs no re-embed", pl.reembed_needed() is False)
db.run("INSERT INTO notes(slug, title, summary, body_md) VALUES ('n1', 'Title', 'Sum', 'body')")
check("stale signature + rows needs a re-embed", pl.reembed_needed() is True)


class _FakeJob:
    def check_cancelled(self) -> None:
        pass

    def progress(self, pct: float, message: str = "") -> None:
        pass


async def _fake_embed(texts, purpose="embed", subject="", kind="doc", **kw):
    return [[float(len(t)), 0.0] + [0.0] * 766 for t in texts]


_orig_embed = pl.embed
pl.embed = _fake_embed
try:
    asyncio.run(pl.reembed_all(_FakeJob()))
finally:
    pl.embed = _orig_embed
check(
    "re-embed records the current signature",
    db.one("SELECT value FROM embedding_meta WHERE key='sig'")["value"] == pl._sig(),
)
check("re-embed settles the drift", pl.reembed_needed() is False)
if db.vec_enabled():
    check(
        "re-embed stores the note vector",
        db.one("SELECT rowid FROM vec_notes WHERE rowid=(SELECT id FROM notes WHERE slug='n1')") is not None,
    )

# --- rechunk heals child granularity from stored parent text (no re-extraction, no LLM) ---
db.run("INSERT INTO files(folder_id, path, sha256, mtime, size, type) VALUES (1, 'f.md', 'x', 0, 1, 'md')")
_fid = db.one("SELECT id FROM files WHERE path='f.md'")["id"]
_long = "".join(f"Sentence number {i} lives here. " for i in range(60))
db.run("INSERT INTO chunks(file_id, seq, text) VALUES (?, 0, ?)", (_fid, _long))
pl._write_sigs()
check("fresh chunking signature needs no rechunk", pl.rechunk_needed() is False)
db.run("DELETE FROM embedding_meta WHERE key='chunking_sig'")
check("stale chunking signature needs a rechunk", pl.rechunk_needed() is True)
pl.embed = _fake_embed
try:
    asyncio.run(pl.rechunk_all(_FakeJob()))
finally:
    pl.embed = _orig_embed
_pc = db.q("SELECT id FROM chunks WHERE file_id=? AND parent_id IS NULL", (_fid,))
_kc = db.q("SELECT id FROM chunks WHERE file_id=? AND parent_id IS NOT NULL", (_fid,))
check("rechunk derives children from stored parent text", len(_kc) > 1 and len(_pc) == 1)
check("rechunk settles the chunking drift", pl.rechunk_needed() is False)
if db.vec_enabled():
    check(
        "only retrievable units carry vectors after rechunk",
        db.one(
            "SELECT COUNT(*) AS n FROM vec_chunks v JOIN chunks c ON c.id=v.rowid"
            " WHERE c.file_id=? AND c.parent_id IS NULL",
            (_fid,),
        )["n"]
        == 0,
    )
# --- claims layer: bridging decisions, promotion, review ops, pattern mining ---
from app import normalize, patterns, querylib  # noqa: E402

identity.current_user.set("default")  # the px/py fixtures above live in default's brain
check("exact match auto-links", normalize.decide("exact", 0.0, 0.8) == "auto")
check("fuzzy above threshold auto-links", normalize.decide("fuzzy", 0.9, 0.8) == "auto")
check("fuzzy below threshold goes to review", normalize.decide("fuzzy", 0.5, 0.8) == "review")
_px = db.one("SELECT id FROM notes WHERE slug='px'")["id"]
_py = db.one("SELECT id FROM notes WHERE slug='py'")["id"]
with db.conn() as c:
    cur = c.execute(
        "INSERT INTO claims(src_text, dst_text, kind, quote, source, src_note, dst_note, match_kind, status)"
        " VALUES ('PX','PY','causes','quote text','src-doc', ?, ?, 'exact','confirmed')",
        (_px, _py),
    )
    _cid = cur.lastrowid
check("promote projects a claim into the graph", normalize.promote(_cid) is True)
_e = db.one("SELECT * FROM edges WHERE src_note=? AND dst_note=? AND kind='causes'", (_px, _py))
check(
    "promoted edge carries LLM provenance",
    _e is not None and json.loads(_e["evidence"])["actor"] == "llm" and _e["is_inferred"] == 0,
)
check("promote is idempotent", normalize.promote(_cid) is True)
db.run("INSERT INTO claims(src_text, dst_text, kind, source) VALUES ('Ghost','Nowhere','causes','s2')")
_cid2 = db.one("SELECT id FROM claims WHERE src_text='Ghost'")["id"]
check("reject keeps provenance but blocks the graph", normalize.reject(_cid2)["status"] == "rejected")
check("unresolved claim never promotes", normalize.promote(_cid2) is False)
check("review queue hides rejected claims", all(c["id"] != _cid2 for c in normalize.queue()))
try:
    normalize.confirm(_cid2, src="no-such-note")
    _bad = True
except ValueError:
    _bad = False
check("confirm rejects unknown note", _bad is False)
db.run("INSERT INTO notes(slug, title) VALUES ('py-2', 'PY Two')")
normalize.confirm(_cid2, src="px", dst="py-2")
check(
    "confirm with overrides bridges and projects",
    db.one("SELECT status FROM claims WHERE id=?", (_cid2,))["status"] == "confirmed"
    and db.one(
        "SELECT 1 AS x FROM edges WHERE kind='causes' AND dst_note=(SELECT id FROM notes WHERE slug='py-2')"
    )
    is not None,
)

# pattern mining: a chain seen in one doc is a fact, in several a pattern
_pm = patterns.mine_patterns(
    [
        (1, 2, "causes", "d1"),
        (2, 3, "improves", "d1"),
        (1, 2, "causes", "d2"),
        (2, 4, "improves", "d2"),
        (1, 5, "causes", "d3"),
        (5, 6, "cites", "d3"),
    ]
)
check(
    "chain recurring across docs is a pattern",
    _pm[0]["key"] == "causes>improves" and _pm[0]["support"] == 2,
)
check("one-doc chain is not a pattern", all(p["key"] != "causes>cites" for p in _pm))
check("patterns table rewrite works", patterns.refresh()["patterns"] >= 0)

# planner parsing + template param validation
check(
    "plan parses steps",
    querylib.parse_plan('x {"steps": [{"template": "patterns", "params": {}}]} y') == [("patterns", {})],
)
check(
    "plan caps at 3 steps",
    len(
        querylib.parse_plan(
            '{"steps": [{"template":"a","params":{}},{"template":"b","params":{}},'
            '{"template":"c","params":{}},{"template":"d","params":{}}]}'
        )
    )
    == 3,
)
check("plan garbage -> no steps", querylib.parse_plan("not json") == [])
check("unknown template rejected", querylib.validate("drop_tables", {}) is None)
check("search without query rejected", querylib.validate("search", {}) is None)
check("note param must resolve", querylib.validate("backlinks", {"note": "no-such-note"}) is None)
check(
    "hops clamp to bounds",
    querylib.validate("neighborhood", {"note": "px", "hops": 99}) == {"note": "px", "hops": 3},
)
check("unknown params dropped", querylib.validate("patterns", {"evil": "rm -rf"}) == {})

# community weight floor + settings bounds (audit fixes)
check("community weight floor filters edges", detect_communities([(1, 2, 0.1)], 0.5) == {})
for _label, _bad_settings in (
    ("tiny chunks", {"chunk_chars": 100}),
    ("full-overlap chunks", {"chunk_overlap": 5000}),
    ("zero batch", {"scan_batch_limit": 0}),
):
    try:
        config.patch(_bad_settings)
        _ok = True
    except ValueError:
        _ok = False
    check(f"settings reject {_label}", _ok is False)

# --- multimodal embed inputs: base64 pictures ride the text in one /api/embed request ---
import app.ollama_client as oc  # noqa: E402

_captured: dict = {}


async def _fake_post(url, payload):
    _captured.update(payload)
    return {"embeddings": [[0.0] * 768 for _ in payload["input"]]}


_oc_post = oc._post
oc._post = _fake_post
_mv = asyncio.run(oc.embed(["a red circle", ""], titles=["fig.png", "fig.png"], images=["<b64>", "<b64>"]))
check("embed returns one vector per input", len(_mv) == 2)
_m_in = _captured["input"]
check("image input becomes a map entry", isinstance(_m_in[0], dict) and _m_in[0]["image"] == "<b64>")
check(
    "image map entry carries its task-prefixed text",
    _m_in[0]["text"] == "title: fig.png | text: a red circle",
)
check("image-only entry omits the text slot", _m_in[1] == {"image": "<b64>"})
asyncio.run(oc.embed(["plain"]))
check("text-only input stays a string", _captured["input"] == ["title: none | text: plain"])

_attempts: list = []


async def _pick_post(url, payload):
    _attempts.append(payload["input"])
    if any(isinstance(b, dict) and "image" in b for b in payload["input"]):
        raise RuntimeError("501 Not Implemented")  # a text-only model saw a picture
    return {"embeddings": [[0.0] * 768 for _ in payload["input"]]}


oc._post = _pick_post
_fv = asyncio.run(oc.embed(["with pixels"], titles=["fig.png"], images=["<b64>"]))
check("picture call retries without the media", len(_fv) == 1)
check("retried input is text-only", _attempts[-1] == ["title: fig.png | text: with pixels"])
oc._post = _oc_post

# --- refinement phase: verdict clamping, issue hygiene, validation round trip ---
from app import refine  # noqa: E402

check("clean note validates", refine._verdict("validated", []) == "validated")
check(
    "contradiction demotes a validated verdict",
    refine._verdict("validated", [{"problem": "contradicted"}]) == "questionable",
)
check(
    "two severe issues refute",
    refine._verdict("validated", [{"problem": "contradicted"}, {"problem": "wrong-number"}]) == "refuted",
)
check(
    "unsupported issues make it questionable",
    refine._verdict("validated", [{"problem": "unsupported"}]) == "questionable",
)
check(
    "any real issue makes it questionable",
    refine._verdict("validated", [{"problem": "vague"}]) == "questionable",
)
check(
    "unknown problems read as unsupported",
    refine._issues([{"problem": "???"}])[0]["problem"] == "unsupported",
)
check("junk issue rows dropped", refine._issues([42, "x"]) == [])

db.run("INSERT INTO files(folder_id, path, sha256, mtime, size, type) VALUES (1, 'v.md', 'vh', 0, 1, 'md')")
_vfid = db.one("SELECT id FROM files WHERE path='v.md'")["id"]
db.run("INSERT INTO chunks(file_id, seq, text) VALUES (?, 0, 'The rate is 41.2 BLEU.')", (_vfid,))
db.run(
    "INSERT INTO notes(slug, file_id, title, summary, body_md)"
    " VALUES ('v-note', ?, 'V Note', 'The rate is 41.2 BLEU.', '# V Note')",
    (_vfid,),
)
_vid = db.one("SELECT id FROM notes WHERE slug='v-note'")["id"]


async def _fake_validate_chat(prompt, purpose="", **kw):
    return (
        'x {"verdict": "validated", "issues": [{"statement": "s", "problem": "unsupported",'
        ' "evidence": "e"}], "refined_summary": "clean"} y'
    )


_rc = refine.chat
refine.chat = _fake_validate_chat
_vr = asyncio.run(refine.validate_note(_vid))
refine.chat = _rc
check("validation clamps the model verdict to its issues", _vr["verdict"] == "questionable" and _vr["id"] > 0)
check(
    "validation stamps the note",
    db.one("SELECT validation_status FROM notes WHERE id=?", (_vid,))["validation_status"] == "questionable",
)
check(
    "validation shows in its queue",
    any(r["slug"] == "v-note" for r in refine.listing("questionable")["rows"]),
)
check("note without source text is skipped", "skipped" in asyncio.run(refine.validate_note(_px)))


async def _fake_embed_note(note_id, title, summary):
    pass


_ren = refine.embed_note
refine.embed_note = _fake_embed_note
_ar = asyncio.run(refine.accept(_vr["id"]))
refine.embed_note = _ren
check(
    "accept applies the refined summary",
    _ar["ok"] and db.one("SELECT summary FROM notes WHERE id=?", (_vid,))["summary"] == "clean",
)
check(
    "accepted validation is resolved",
    db.one("SELECT status FROM validations WHERE id=?", (_vr["id"],))["status"] == "applied",
)
try:
    asyncio.run(refine.accept(_vr["id"]))
    _bad = True
except ValueError:
    _bad = False
check("accept refuses resolved validations", _bad is False)

identity.current_user.set("default")

print(f"\n{ok} checks passed")
