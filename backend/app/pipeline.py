"""Scan + ingest orchestration. One file flows: extract -> chunk -> embed -> note -> edges."""

from __future__ import annotations

import json

from . import config, db
from . import tags as tagmod
from .audit import audit
from .ingest import chunker, extractors, linker, notes, scanner
from .jobs import Job
from .ollama_client import embed


async def scan_and_ingest(job: Job, paths: list[str] | None = None) -> None:
    """Full rescan diff (or explicit relative paths), ingesting what changed."""
    job.progress(0.02, "walking source")
    manifest = scanner.walk_source()
    known = scanner.known_hashes()
    d = scanner.diff(manifest, known)
    if paths:
        targets = [p for p in paths if p in manifest]
        missing = []
    else:
        targets = d["new"] + d["changed"] + d["retry"]
        missing = d["missing"]
    # frame budget: cap LLM work per pass; the rest is retried by the next scan (hash-gated,
    # so "indexed" files are never re-dozed — interrupted/errored ones come back automatically)
    batch_limit = config.get().get("scan_batch_limit", 50)
    skipped = max(0, len(targets) - batch_limit)
    targets = targets[:batch_limit]
    scanner.mark_missing(missing)
    audit(
        "system",
        "scan",
        f"{len(targets)} to ingest",
        {"new": len(d["new"]), "changed": len(d["changed"]), "missing": len(missing)},
    )
    if not targets:
        job.progress(1.0, "nothing to do")
        return
    for i, rel in enumerate(targets):
        job.check_cancelled()
        job.progress(0.05 + 0.9 * i / len(targets), rel)
        try:
            await ingest_one(rel, manifest[rel])
        except Exception as e:  # keep batch going; error is on the file row
            db.run("UPDATE files SET status='error', error=? WHERE path=?", (str(e)[:500], rel))
            audit("system", "ingest_error", rel, {"error": str(e)})
    job.progress(0.96, "rebuilding edges")
    wl = linker.rebuild_wikilink_edges()
    se = linker.rebuild_semantic_edges()
    audit("system", "edges_rebuilt", "", {"wikilink": wl, "semantic": se})
    tail = f" ({skipped} more queued for the next scan)" if skipped else ""
    job.progress(1.0, f"done: {len(targets)} ingested{tail}")


async def ingest_one(rel: str, info: dict) -> None:
    from .organize import safe_source  # single, correct path-escape guard (see audit notes)

    path = safe_source(rel)
    file_id = scanner.upsert_file(rel, info, status="indexing")
    # 1. extract
    ext = extractors.extract(path)
    db.run(
        "UPDATE files SET title=?, meta_json=? WHERE id=?", (ext["title"], json.dumps(ext["meta"]), file_id)
    )
    # 2. chunks (replace set for this file)
    cfg = config.get()
    chunks = chunker.chunk_pages(ext["pages"], cfg["chunk_chars"], cfg["chunk_overlap"])
    with db.conn() as c:
        old_ids = [r["id"] for r in c.execute("SELECT id FROM chunks WHERE file_id=?", (file_id,)).fetchall()]
        if old_ids:
            marks = ",".join("?" * len(old_ids))
            c.execute(f"DELETE FROM chunks WHERE id IN ({marks})", old_ids)
            if db.vec_enabled():
                c.execute(f"DELETE FROM vec_chunks WHERE rowid IN ({marks})", old_ids)
        c.executemany(
            "INSERT INTO chunks(file_id, seq, heading_path, text, page, offset_start) VALUES (?,?,?,?,?,?)",
            [
                (file_id, ch["seq"], ch["heading_path"], ch["text"], ch["page"], ch["offset_start"])
                for ch in chunks
            ],
        )
        chunk_ids = [
            r["id"]
            for r in c.execute("SELECT id FROM chunks WHERE file_id=? ORDER BY seq", (file_id,)).fetchall()
        ]
    # 3. embed chunks
    if db.vec_enabled() and chunk_ids:
        vecs = await embed([c["text"] for c in chunks], subject=rel)
        if vecs:
            with db.conn() as c:
                c.executemany(
                    "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
                    [(cid, json.dumps(v)) for cid, v in zip(chunk_ids, vecs)],
                )
    # 4. note synthesis
    known_titles = [r["title"] for r in db.q("SELECT title FROM notes WHERE stale=0")]
    synth = await notes.synthesize_note(
        db.one("SELECT * FROM files WHERE id=?", (file_id,)), ext["text"], known_titles
    )
    prior = db.one("SELECT id FROM notes WHERE file_id=?", (file_id,))
    note_id, slug = notes.write_note(
        db.one("SELECT * FROM files WHERE id=?", (file_id,)),
        synth,
        existing_note_id=prior["id"] if prior else None,
        tags=synth["suggested_tags"],
        model=cfg["models"]["chat"],
    )
    # 5. note embedding + tag proposals
    await notes.embed_note(note_id, synth["title"], synth["summary"])
    await tagmod.propose_tags(note_id, synth["suggested_tags"])
    db.run("UPDATE files SET status='indexed', indexed_at=datetime('now') WHERE id=?", (file_id,))
    audit("system", "ingest", rel, {"note": slug, "chunks": len(chunks)})


async def dispatch(kind: str, payload: dict, job: Job) -> None:
    """Job runner registered with jobs.submit."""
    from . import organize
    from .ingest import drill

    if kind in ("scan", "reindex"):
        await scan_and_ingest(job, payload.get("paths"))
    elif kind == "retag":
        await tagmod.retag_job(payload["tag"], job)
    elif kind == "drill":
        await drill.drill_job(payload["slugs"], job)
    elif kind == "organize":
        await organize.apply_job(payload, job)
    else:
        raise ValueError(f"unknown job kind {kind}")
