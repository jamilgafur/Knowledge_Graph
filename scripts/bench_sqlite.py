#!/usr/bin/env python3
"""Reproducible SQLite pragma benchmark for the brain schema.

Builds a synthetic brain-shaped corpus (5k notes, 50k evidence-carrying edges) and
times the two hot query shapes (domain connections + recent notes) under each
pragma stack, 200 iterations warm. Run with plain CPython:

    python scripts/bench_sqlite.py

Numbers land in docs/performance.rst when a pragma choice changes.
"""

from __future__ import annotations

import os
import sqlite3
import statistics
import tempfile
import time

DB = tempfile.mktemp(suffix=".db")

Q_EDGES = (
    "SELECT e.weight, e.evidence, a.title, b.title FROM edges e "
    "JOIN notes a ON a.id=e.src_note JOIN notes b ON b.id=e.dst_note "
    "WHERE e.kind='related' ORDER BY e.weight DESC LIMIT 15"
)
Q_NOTES = "SELECT * FROM notes ORDER BY created_at DESC, id LIMIT 50"


def build() -> None:
    c = sqlite3.connect(DB)
    c.executescript(
        """
        CREATE TABLE notes (id INTEGER PRIMARY KEY, slug TEXT, file_id INTEGER,
          parent_id INTEGER, level INTEGER, kind TEXT DEFAULT '', title TEXT,
          summary TEXT DEFAULT '', body_md TEXT DEFAULT '', stale INTEGER DEFAULT 0,
          created_at TEXT DEFAULT (datetime('now')));
        CREATE TABLE edges (id INTEGER PRIMARY KEY, src_note INTEGER, dst_note INTEGER,
          kind TEXT, weight REAL, evidence TEXT);
        """
    )
    c.executemany(
        "INSERT INTO notes(slug, file_id, level, title) VALUES (?,?,?,?)",
        [(f"n{i}", i % 50, i % 3, f"note {i}") for i in range(5000)],
    )
    c.executemany(
        "INSERT INTO edges(src_note, dst_note, kind, weight, evidence) VALUES (?,?,?,?,?)",
        [(i % 5000, (i * 7) % 5000, "related", (i % 100) / 100, '{"a":"' + "quote text " * 20 + '"}') for i in range(50000)],
    )
    c.commit()
    c.close()


def bench(label: str, pragmas: list[str]) -> None:
    conn = sqlite3.connect(DB)
    for pr in pragmas:
        conn.execute(pr)
    conn.execute(Q_EDGES).fetchall()
    conn.execute(Q_NOTES).fetchall()  # warm
    ts = []
    for _ in range(200):
        t0 = time.perf_counter()
        conn.execute(Q_EDGES).fetchall()
        conn.execute(Q_NOTES).fetchall()
        ts.append((time.perf_counter() - t0) * 1000)
    conn.close()
    print(f"{label:36s} median {statistics.median(ts):7.3f} ms   p95 {sorted(ts)[189]:7.3f} ms")


if __name__ == "__main__":
    build()
    bench("defaults (pre-change)", [])
    bench("temp_store=MEMORY", ["PRAGMA temp_store=MEMORY"])
    bench("+ mmap 256MB", ["PRAGMA temp_store=MEMORY", "PRAGMA mmap_size=268435456"])
    bench(
        "+ synchronous=NORMAL (as shipped)",
        ["PRAGMA temp_store=MEMORY", "PRAGMA mmap_size=268435456", "PRAGMA synchronous=NORMAL"],
    )
    os.unlink(DB)
