"""Offline smoke: extraction -> chunks -> DB/FTS. No LLM required.
Run: BRAIN_DATA_DIR=/tmp/bd BRAIN_SOURCE_DIR=/tmp/corpus python tests/smoke_pipeline.py"""

import json
import os
import shutil
import sys
from pathlib import Path

os.environ.setdefault("BRAIN_DATA_DIR", "/tmp/braindata")
os.environ.setdefault("BRAIN_SOURCE_DIR", "/tmp/corpus")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

shutil.rmtree("/tmp/braindata", ignore_errors=True)
src = Path(os.environ["BRAIN_SOURCE_DIR"])
shutil.rmtree(src, ignore_errors=True)
import subprocess

subprocess.run([sys.executable, str(Path(__file__).parent / "make_corpus.py"), str(src)], check=True)

from app import config, db  # noqa: E402
from app.ingest import chunker, extractors, scanner  # noqa: E402
from app.ingest.notes import frontmatter, unique_slug  # noqa: E402

config.load()
db.init()
ok = 0


def check(name, cond):
    global ok
    assert cond, f"FAIL: {name}"
    ok += 1
    print(f"  ok {name}")


manifest = scanner.walk_source(src)
check("corpus found >=4 files", len(manifest) >= 4)
print("  files:", sorted(manifest))

for rel, info in manifest.items():
    fid = scanner.upsert_file(rel, info, "indexing")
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

missing = scanner.diff({}, scanner.known_hashes())["missing"]
check("missing detection", set(missing) == set(manifest))

stats = {
    t: db.one(f"SELECT COUNT(*) AS n FROM {t}")["n"]
    for t in ("files", "chunks", "notes", "jobs", "audit_log")
}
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

print(f"\nSMOKE PASSED ({ok} checks)")
