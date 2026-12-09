"""Scan + ingest orchestration. One file flows: extract -> chunk -> embed -> note -> edges.
A scan covers every folder of the current user (or one folder when folder_id is given)."""

from __future__ import annotations

import base64
import json
import threading
from pathlib import Path

from . import adapt, config, db, identity
from . import patterns as patmod
from . import tags as tagmod
from .audit import audit
from .ingest import chunker, extractors, linker, notes, scanner
from .jobs import Job
from .ollama_client import embed

_INGEST_LOCK = threading.Lock()  # edge rebuilds are delete-all + re-insert; never two at once

EMBED_BATCH = 32  # bounded request size: a 500-chunk PDF must not become one huge embed call


def _batched_units(units: list[tuple], size: int = EMBED_BATCH):
    """Embed batches over (row_id, text, title, image_b64) units: bounded request size, and a
    vision unit (base64 picture) rides alone — a batch of full-size pictures blows up the payload."""
    batch: list[tuple] = []
    for u in units:
        if u[3] and batch:
            yield batch
            batch = []
        batch.append(u)
        if u[3] or len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def chunk_embed_title(path: str, heading_path: str) -> str:
    """The title slot of a chunk embedding ('File:' header context): where the passage lives."""
    return "\n".join(x for x in (path, heading_path) if x)


def chunk_embed_text(path: str, heading_path: str, text: str) -> str:
    """What a chunk embedding sees: the passage plus where it lives (ragbox 'File:' header
    trick) — location context pulls name/section queries toward the right passages."""
    head = chunk_embed_title(path, heading_path)
    return f"{head}\n\n{text}" if head else text


def _file_abs(folder_id: int, rel: str) -> Path | None:
    """Absolute source path of a file row (read-only roots), or None when it's gone or the
    path would escape its folder root."""
    from .organize import safe_source  # single, correct path-escape guard

    roots = {f["id"]: Path(f["root"]) for f in identity.folders_for()}
    root = roots.get(folder_id)
    if not root:
        return None
    try:
        p = safe_source(root, rel)
    except ValueError:
        return None
    return p if p.is_file() else None


def _image_b64(folder_id: int, rel: str) -> str | None:
    """Vision input for image files: the pixels, base64 for a multimodal embed model (text-only
    models see only the OCR text instead). None for non-images and vanished sources."""
    if Path(rel).suffix.lower() not in extractors.IMAGE_EXTS:
        return None
    p = _file_abs(folder_id, rel)
    return base64.b64encode(p.read_bytes()).decode() if p else None


def _sig() -> str:
    """The embedding space stored vectors belong to: model + document prefix. The query
    prefix is excluded — it never touches a stored vector."""
    cfg = config.get()
    return json.dumps({"model": cfg["models"]["embed"], "document_prefix": cfg["embed_document_prefix"]})


def _chunking_sig() -> str:
    """The child granularity the retrievable rows were cut at (chunker params that
    rechunk_all can heal from stored parent text). chunk_chars is deliberately absent:
    changing parent layout needs a re-extract, not a re-chunk."""
    return json.dumps({"version": "parent-child-v1", "child_chars": config.get()["child_chars"]})


def _write_sigs() -> None:
    db.run("INSERT OR REPLACE INTO embedding_meta(key, value) VALUES ('sig', ?)", (_sig(),))
    db.run("INSERT OR REPLACE INTO embedding_meta(key, value) VALUES ('chunking_sig', ?)", (_chunking_sig(),))


def reembed_needed() -> bool:
    """True when stored vectors were made in a different embedding space than the config asks
    for now (model or document prefix changed) and there is anything to re-embed. The watcher
    queues a reembed job on this, so a config change heals itself with no user action."""
    if not db.vec_enabled():
        return False
    stored = db.one("SELECT value FROM embedding_meta WHERE key='sig'")
    if stored and stored["value"] == _sig():
        return False
    return bool(db.one("SELECT 1 AS x FROM chunks LIMIT 1") or db.one("SELECT 1 AS x FROM notes LIMIT 1"))


def rechunk_needed() -> bool:
    """True when stored chunks predate the current child granularity (or have none). The
    watcher queues a rechunk job on this — parent/child rollouts and child_chars changes
    heal themselves with no user action."""
    stored = db.one("SELECT value FROM embedding_meta WHERE key='chunking_sig'")
    if stored and stored["value"] == _chunking_sig():
        return False
    return bool(db.one("SELECT 1 AS x FROM chunks LIMIT 1"))


def _folders_to_scan(folder_id: int | None) -> tuple[list[dict], list[dict]]:
    """Folders eligible for a scan: owned by the user, matching folder_id, and with a
    root that exists right now. A missing root (unmounted drive, renamed dir) is skipped —
    an empty walk would otherwise diff every file in the folder as deleted and stamp all
    its notes stale."""
    active, skipped = [], []
    for f in identity.folders_for():
        if folder_id and f["id"] != folder_id:
            continue
        (active if Path(f["root"]).is_dir() else skipped).append(f)
    return active, skipped


async def scan_and_ingest(job: Job, paths: list[str] | None = None, folder_id: int | None = None) -> None:
    """Full rescan diff (or explicit relative paths), ingesting what changed, per folder."""
    folders, skipped_folders = _folders_to_scan(folder_id)
    for f in skipped_folders:
        audit("system", "folder_skip", f["root"], {"reason": "root missing", "folder": f["name"]})
    if not folders:
        names = ", ".join(f["name"] for f in skipped_folders)
        skipped = f" (skipped missing: {names})" if names else ""
        job.progress(1.0, f"no folders configured{skipped}")
        return
    batch_limit = config.get().get("scan_batch_limit", 50)
    plans = []  # (folder, manifest, targets, missing, skipped)
    for f in folders:
        known = scanner.known_hashes(f["id"])
        manifest = scanner.walk_source(Path(f["root"]), known)
        d = scanner.diff(manifest, known)
        if paths:
            targets = [p for p in paths if p in manifest]
            missing = []
        else:
            targets = d["new"] + d["changed"] + d["retry"]
            missing = d["missing"]
        # frame budget: cap LLM work per pass; the rest is retried by the next scan
        # (hash-gated, so "indexed" files are never re-done — errors come back automatically)
        skipped = max(0, len(targets) - batch_limit)
        scanner.mark_missing(f["id"], missing)
        plans.append((f, manifest, targets[:batch_limit], missing, skipped))
    audit(
        "system",
        "scan",
        f"{sum(len(p[2]) for p in plans)} to ingest",
        {
            "folders": len(plans),
            "new": sum(len(p[2]) for p in plans),
            "missing": sum(len(p[3]) for p in plans),
        },
    )
    total = sum(len(p[2]) for p in plans)
    if not total:
        for f, *_ in plans:
            identity.touch_folder_scan(f["id"])
        job.progress(1.0, "nothing to do")
        return
    done = 0
    for f, manifest, targets, _missing, _sk in plans:
        for rel in targets:
            job.check_cancelled()
            job.progress(0.05 + 0.9 * done / total, f"{f['name']}:{rel}")
            try:
                await ingest_one(f, rel, manifest[rel])
            except Exception as e:  # keep batch going; error is on the file row
                db.run(
                    "UPDATE files SET status='error', error=? WHERE folder_id=? AND path=?",
                    (str(e)[:500], f["id"], rel),
                )
                audit("system", "ingest_error", rel, {"error": str(e), "folder": f["name"]})
            done += 1
        identity.touch_folder_scan(f["id"])
    job.progress(0.96, "rebuilding edges")
    counts = linker.rebuild_all()
    audit("system", "edges_rebuilt", "", {**counts, "after": "scan"})
    skipped = sum(p[4] for p in plans)
    tail = f" ({skipped} more queued for the next scan)" if skipped else ""
    job.progress(1.0, f"done: {total} ingested{tail}")


async def evolve(job: Job) -> None:
    """Self-evolution pass: recompute every edge kind so the graph keeps refining its
    connections even when no document changed (vectors/notes drift as the corpus does)."""
    job.progress(0.1, "recomputing connections")
    counts = linker.rebuild_all()
    job.progress(0.6, "adapting to usage")
    usage = adapt.adapt()  # usage edges from engagement: the graph grows and forgets
    job.progress(0.8, "mining patterns")
    pat = patmod.refresh()  # recurring claim chains across documents (pure graph mining)
    audit("system", "edges_rebuilt", "", {**counts, **usage, **pat, "after": "evolve"})
    job.progress(1.0, f"graph evolved: {sum(counts.values())} edges, {usage['usage_edges']} used-together")


async def ingest_one(folder: dict, rel: str, info: dict) -> None:
    """Ingest one file end to end: extract -> replace chunks -> embed -> synthesize note ->
    propose tags -> auto-drill parts. Marks the file 'indexed' at the end. A failed embedding
    raises, leaving the file 'error' for the next scan to retry; a failed drill is only audited
    (the note itself is already good)."""
    from .organize import safe_source  # single, correct path-escape guard (see audit notes)

    path = safe_source(Path(folder["root"]), rel)
    prior = db.one("SELECT id, sha256 FROM files WHERE folder_id=? AND path=?", (folder["id"], rel))
    file_id = scanner.upsert_file(folder["id"], rel, info, status="indexing")
    if prior and prior["sha256"] != info["sha256"]:
        notes.stale_children(file_id)  # drilled ideas describe the OLD content now
    # 1. extract
    ext = extractors.extract(path)
    db.run(
        "UPDATE files SET title=?, meta_json=? WHERE id=?", (ext["title"], json.dumps(ext["meta"]), file_id)
    )
    # 2. chunks (replace set for this file): parents tile the document, children tile each
    # parent — children are the retrievable units (ragflow parent/child); a parent small
    # enough to be its own child stays the retrievable unit
    cfg = config.get()
    chunks = chunker.chunk_pages(ext["pages"], cfg["chunk_chars"], cfg["chunk_overlap"])
    if not chunks and Path(rel).suffix.lower() in extractors.IMAGE_EXTS:
        # a picture with no OCR text still needs one retrievable unit: its pixels ride this
        # chunk's embedding below, which is how search finds images by what they show
        chunks = [{"seq": 0, "heading_path": "", "text": Path(rel).name, "page": 1, "offset_start": 0}]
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
        parent_ids = [
            r["id"]
            for r in c.execute("SELECT id FROM chunks WHERE file_id=? ORDER BY seq", (file_id,)).fetchall()
        ]
        units: list[tuple] = []  # retrievable rows: (id, heading_path, text)
        kids: list[tuple] = []
        for ch, pid in zip(chunks, parent_ids):
            pieces = chunker.subsplit(ch["text"], cfg["child_chars"])
            if len(pieces) <= 1:
                units.append((pid, ch["heading_path"], ch["text"]))
                continue
            for off, piece in pieces:
                kids.append(
                    (file_id, ch["seq"], ch["heading_path"], piece, ch["page"], ch["offset_start"] + off, pid)
                )
        if kids:
            c.executemany(
                "INSERT INTO chunks(file_id, seq, heading_path, text, page, offset_start, parent_id)"
                " VALUES (?,?,?,?,?,?,?)",
                kids,
            )
            child_ids = [
                r["id"]
                for r in c.execute(
                    "SELECT id FROM chunks WHERE file_id=? AND parent_id IS NOT NULL ORDER BY id",
                    (file_id,),
                ).fetchall()
            ]
            units.extend((cid, k[2], k[3]) for cid, k in zip(child_ids, kids))  # insert order
    # 3. embed the retrievable units (bounded batches; a failed embedding must fail the file,
    # not hide it). Image files ride their pixels along — a multimodal embed model puts the
    # picture itself in the same vector space as text, so search finds it by what it shows.
    if db.vec_enabled() and units:
        vecs: list = []
        img = _image_b64(folder["id"], rel)
        rows = [
            (uid, chunk_embed_text(rel, h or "", t), chunk_embed_title(rel, h or ""), img)
            for uid, h, t in units
        ]
        for batch in _batched_units(rows):
            got = await embed(
                [r[1] for r in batch],
                subject=rel,
                titles=[r[2] for r in batch],
                images=[r[3] for r in batch],
            )
            if len(got) != len(batch):
                raise RuntimeError("embedding failed or short (model down?) — left un-indexed for retry")
            vecs.extend(got)
        with db.conn() as c:
            c.executemany(
                "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
                [(uid, json.dumps(v)) for (uid, *_), v in zip(rows, vecs)],
            )
    # always record the sigs — vec or not, empty file or not: an unwritten chunking_sig
    # makes rechunk_needed() true forever and the watcher re-submits rechunk every beat
    _write_sigs()  # these rows pin the index to the current embedding + chunking space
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
        model=cfg["models"]["chat"] if synth.get("generated", True) else "",
    )
    # 5. note embedding + tag proposals
    await notes.embed_note(note_id, synth["title"], synth["summary"])
    await tagmod.propose_tags(note_id, synth["suggested_tags"])
    db.run("UPDATE files SET status='indexed', indexed_at=datetime('now') WHERE id=?", (file_id,))
    # 6. refinement phase: check the synthesized note against its source and stage a verdict
    #    (+ refined summary) before the graph trusts it. Advisory: a validation failure is
    #    audited, never fails the file — the note itself is already good.
    if cfg.get("refine_on_ingest", True):
        from . import refine  # lazy: the refinement phase, not part of the extract path

        try:
            await refine.validate_note(note_id)
        except Exception as e:
            audit("system", "refine_error", slug, {"error": str(e)[:300], "auto": True})
    # 7. auto-breakdown: a document with substance becomes a parent note + its parts
    #    (methods, metrics, related work, ...) instead of one opaque node
    if sum(len(c["text"]) for c in chunks) >= 300:
        from .ingest.drill import drill_one

        try:
            await drill_one(slug)
        except Exception as e:  # the note is indexed; a breakdown failure must not fail the file
            audit("system", "drill_error", slug, {"error": str(e)[:300], "auto": True})
    audit("system", "ingest", rel, {"note": slug, "chunks": len(chunks), "folder": folder["name"]})


async def reembed_all(job: Job) -> None:
    """Recompute every stored embedding from its source text (embeddings only, no LLM calls):
    the model or task prefixes changed, and one index must never mix two embedding spaces.
    Chunk texts go through the same chunk_embed_text() as ingest, notes as title+summary.
    Only retrievable units (leaf chunks) are embedded — context parents never carry vectors."""
    if not db.vec_enabled():
        _write_sigs()  # nothing to embed, but the chunking sig must still settle
        return
    chunk_rows = db.q(
        "SELECT c.id, c.text, c.heading_path, f.path, f.folder_id"
        " FROM chunks c JOIN files f ON f.id=c.file_id"
        " WHERE c.id NOT IN (SELECT parent_id FROM chunks WHERE parent_id IS NOT NULL)"
    )
    note_rows = db.q("SELECT id, title, summary FROM notes WHERE stale=0")
    work = [
        (
            "vec_chunks",
            [
                (
                    r["id"],
                    chunk_embed_text(r["path"], r["heading_path"] or "", r["text"]),
                    chunk_embed_title(r["path"], r["heading_path"] or ""),
                    _image_b64(r["folder_id"], r["path"]),
                )
                for r in chunk_rows
            ],
        ),
        (
            "vec_notes",
            [(r["id"], f"{r['title']}\n{r['summary'] or ''}", r["title"], None) for r in note_rows],
        ),
    ]
    total = sum(len(p) for _, p in work)
    if not total:
        _write_sigs()
        return
    with db.conn() as c:  # clear first: a partial run must not leave a mixed index behind
        c.execute("DELETE FROM vec_chunks")
        c.execute("DELETE FROM vec_notes")
    done = 0
    for table, rows in work:
        for batch in _batched_units(rows):
            job.check_cancelled()
            vecs = await embed(
                [u[1] for u in batch],
                subject="reembed",
                titles=[u[2] for u in batch],
                images=[u[3] for u in batch],
            )
            if len(vecs) != len(batch):
                raise RuntimeError(
                    "embedding failed or short (model down?) — re-embed left empty and retries"
                )
            with db.conn() as c:
                c.executemany(
                    f"INSERT INTO {table}(rowid, embedding) VALUES (?, ?)",
                    [(rid, json.dumps(v)) for (rid, *_), v in zip(batch, vecs)],
                )
            done += len(batch)
            job.progress(done / total, f"re-embedded {done}/{total} vectors")
    _write_sigs()
    audit("system", "reembed", "", {"vectors": total, "sig": json.loads(_sig())})


async def rechunk_all(job: Job) -> None:
    """Rebuild retrievable children from stored parent text at the current granularity —
    the heal for parent/child rollouts and child_chars changes. Parents and notes are
    untouched (no re-extraction, no LLM calls): children are derived data, so they are
    deleted wholesale and re-derived, then every vector is re-embedded via reembed_all."""
    cfg = config.get()
    parents = db.q("SELECT * FROM chunks WHERE parent_id IS NULL")
    kids: list[tuple] = []
    for p in parents:
        pieces = chunker.subsplit(p["text"], cfg["child_chars"])
        if len(pieces) <= 1:
            continue  # small parent stays its own retrievable unit
        for off, piece in pieces:
            kids.append(
                (
                    p["file_id"],
                    p["seq"],
                    p["heading_path"],
                    piece,
                    p["page"],
                    p["offset_start"] + off,
                    p["id"],
                )
            )
    with db.conn() as c:
        old = [r["id"] for r in c.execute("SELECT id FROM chunks WHERE parent_id IS NOT NULL").fetchall()]
        if old:
            marks = ",".join("?" * len(old))
            c.execute(f"DELETE FROM chunks WHERE id IN ({marks})", old)
            if db.vec_enabled():
                c.execute(f"DELETE FROM vec_chunks WHERE rowid IN ({marks})", old)
        if kids:
            c.executemany(
                "INSERT INTO chunks(file_id, seq, heading_path, text, page, offset_start, parent_id)"
                " VALUES (?,?,?,?,?,?,?)",
                kids,
            )
    job.progress(0.5, f"derived {len(kids)} child chunks from {len(parents)} parents")
    await reembed_all(job)  # re-embeds every retrievable unit (children + small parents)
    audit("system", "rechunk", "", {"parents": len(parents), "children": len(kids)})


async def dispatch(kind: str, payload: dict, job: Job) -> None:
    """Job runner registered with jobs.submit."""
    from . import organize
    from .ingest import drill

    if kind in ("scan", "reindex"):
        with _INGEST_LOCK:
            await scan_and_ingest(job, payload.get("paths"), payload.get("folder_id"))
    elif kind == "evolve":
        with _INGEST_LOCK:  # edge rebuilds are delete-all + re-insert
            await evolve(job)
    elif kind == "consolidate":
        from . import consolidate  # lazy: the daily job, not part of the ingest hot path

        # deliberately NO ingest lock: its writes are single atomic transactions (the
        # inferred-edge swap, the community rewrite) and share no rows with a scan —
        # holding the lock across the daily LLM calls starved every scan/reindex behind
        # a slow model (observed: 40 min of lock hold)
        await consolidate.run(job)
    elif kind == "reembed":
        with _INGEST_LOCK:  # rewrites the vec tables ingest writes
            await reembed_all(job)
    elif kind == "rechunk":
        with _INGEST_LOCK:  # rebuilds child rows + vec tables ingest writes
            await rechunk_all(job)
    elif kind == "retag":
        await tagmod.retag_job(payload["tag"], job)
    elif kind == "drill":
        with _INGEST_LOCK:  # drill rebuilds edges too
            await drill.drill_job(payload["slugs"], job)
    elif kind == "organize":
        await organize.apply_job(payload, job)
    elif kind == "refine":
        from . import refine  # lazy: the validation phase, not part of the ingest hot path

        await refine.refine_job(job, payload.get("slugs"))
    elif kind == "enrich":
        from . import enrich  # lazy: network fetch, not part of the ingest hot path

        await enrich.enrich()
        job.progress(1.0, "external concepts enriched")
    else:
        raise ValueError(f"unknown job kind {kind}")
