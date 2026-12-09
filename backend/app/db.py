"""SQLite access. Per-user DB resolved from the request context (identity.current_user):
every query lands in /data/users/<slug>/brain.db, so scope is the connection itself.
Global helpers (gq/gone/grun) hit identity.global.db for users/folders/jobs."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import identity

_schema = Path(__file__).with_name("schema.sql").read_text()

KIND_RENAMES = {  # edge kinds renamed for readability; applied to stored rows in _migrate
    "wikilink": "link",
    "semantic": "similar",
    "xdoc": "related",
    "usage": "used-together",
    "inferred": "guessed",
}
_paths: dict[str, Path] = {}
_vec_available: dict[str, bool] = {}
_vec_lock = threading.Lock()


def db_path() -> Path:
    """brain.db of the current user; memoized per slug since every query resolves it."""
    slug = identity.current_user.get()
    if slug not in _paths:
        _paths[slug] = identity.user_dir(slug) / "brain.db"
    return _paths[slug]


_local = threading.local()


@contextmanager
def conn():
    """One SQLite connection per thread, reused across queries. Opening a connection and
    loading the sqlite-vec extension on EVERY query was the hot-path cost (every request and
    every ingest step issues many queries). Nested uses share it and only the outermost
    commits or rolls back, so a nested block keeps the outer transaction atomic."""
    p = db_path()
    st = getattr(_local, "st", None)
    if st is None or st["path"] != p:
        if st is not None:
            st["conn"].close()
        p.parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(p, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA synchronous = NORMAL")  # safe under WAL; big batch-write win
        c.execute("PRAGMA mmap_size = 268435456")  # 256MB mmap: reads come from memory
        c.execute("PRAGMA temp_store = MEMORY")  # sort/join scratch in RAM: no temp files to open or fsync
        _load_vec(c)
        st = {"path": p, "conn": c, "depth": 0}
        _local.st = st
    c = st["conn"]
    st["depth"] += 1
    ok = False
    try:
        yield c
        ok = True
    finally:
        st["depth"] -= 1
        if st["depth"] == 0:
            c.commit() if ok else c.rollback()


_sqlite_vec_mod = None


def _load_vec(c: sqlite3.Connection) -> bool:
    """Load vec0 into THIS connection; cache only module import success globally."""
    global _sqlite_vec_mod
    slug = identity.current_user.get()
    if _vec_available.get(slug) is False:
        return False
    with _vec_lock:
        if _sqlite_vec_mod is None:
            try:
                import sqlite_vec  # type: ignore

                _sqlite_vec_mod = sqlite_vec
            except Exception:
                _vec_available[slug] = False
                return False
        try:
            c.enable_load_extension(True)
            _sqlite_vec_mod.load(c)
            c.enable_load_extension(False)
            _vec_available[slug] = True
            return True
        except Exception:
            _vec_available[slug] = False
            return False


def vec_enabled() -> bool:
    """Whether sqlite-vec loaded for the current user. Probes on the first call per user (the
    probe opens a connection and runs _load_vec), so vector code paths can be skipped entirely
    on installs without the extension."""
    slug = identity.current_user.get()
    if _vec_available.get(slug) is None:
        with conn():  # conn() probes the extension on every fresh connection
            pass
    return bool(_vec_available.get(slug))


def init() -> None:
    """Apply schema idempotently to EVERY user's DB; vec tables only if extension present."""
    identity.ensure()
    for u in identity.list_users():
        token = identity.current_user.set(u["slug"])
        try:
            _init_current()
        finally:
            identity.current_user.reset(token)


def _init_current() -> None:
    slug = identity.current_user.get()
    schema = _schema
    with conn() as c:
        if not vec_enabled():
            schema = "\n".join(
                ln
                for ln in _schema.splitlines()
                if "vec0(" not in ln and "CREATE VIRTUAL TABLE IF NOT EXISTS vec_" not in ln
            )
        c.executescript(schema)
        _migrate(c)
    (identity.user_dir(slug) / "vault").mkdir(parents=True, exist_ok=True)


def _migrate(c: sqlite3.Connection) -> None:
    """Idempotent upgrades for DBs created by older versions."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(notes)").fetchall()}
    if "parent_id" not in cols:
        c.execute("ALTER TABLE notes ADD COLUMN parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE")
        c.execute("ALTER TABLE notes ADD COLUMN level INTEGER DEFAULT 0")
    if "kind" not in cols:
        c.execute("ALTER TABLE notes ADD COLUMN kind TEXT DEFAULT ''")
    if cols and "validation_status" not in cols:
        # refinement verdict stamp; '' = not yet validated (app/refine.py)
        c.execute("ALTER TABLE notes ADD COLUMN validation_status TEXT DEFAULT ''")
    fcols = {r[1] for r in c.execute("PRAGMA table_info(files)").fetchall()}
    ccols = {r[1] for r in c.execute("PRAGMA table_info(chunks)").fetchall()}
    if ccols and "parent_id" not in ccols:
        # parent/child chunks: existing rows are context parents (children get added by the
        # rechunk job the watcher queues on a chunking-sig mismatch)
        c.execute("ALTER TABLE chunks ADD COLUMN parent_id INTEGER REFERENCES chunks(id) ON DELETE CASCADE")
    if ccols:
        c.execute("CREATE INDEX IF NOT EXISTS idx_chunks_parent ON chunks(parent_id)")
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "signals" in tables and "event" not in {
        r[1] for r in c.execute("PRAGMA table_info(signals)").fetchall()
    }:
        c.execute("ALTER TABLE signals ADD COLUMN event TEXT DEFAULT ''")
    cmcols = {r[1] for r in c.execute("PRAGMA table_info(communities)").fetchall()}
    if cmcols and "level" not in cmcols:
        # multi-resolution community layer (consolidate writes level 0 coarse + level 1 fine)
        c.execute("ALTER TABLE communities ADD COLUMN level INTEGER DEFAULT 0")
    ecols = {r[1] for r in c.execute("PRAGMA table_info(edges)").fetchall()}
    if ecols and "confidence" not in ecols:
        # ALTER ADD COLUMN needs constant defaults, so created_at is backfilled after
        c.execute("ALTER TABLE edges ADD COLUMN confidence REAL DEFAULT 1.0")
        c.execute("ALTER TABLE edges ADD COLUMN is_inferred INTEGER DEFAULT 0")
        c.execute("ALTER TABLE edges ADD COLUMN created_at TEXT")
        c.execute("UPDATE edges SET created_at=datetime('now') WHERE created_at IS NULL")
    for old, new in KIND_RENAMES.items():
        # edge kinds renamed for readability; OR IGNORE: a user predicate already minted
        # under the new name wins and the stale row heals on the next edge rebuild
        c.execute("UPDATE OR IGNORE edges SET kind=? WHERE kind=?", (new, old))
    if "folder_id" in fcols and "files_old" in tables:
        # rebuild interrupted after the row copy (or before it): finish the copy for
        # any ids still missing, then drop. Leaving rows stranded here is how a real
        # install ended up serving an empty files table.
        folders = identity.folders_for()
        fid = folders[0]["id"] if folders else 1
        fcols_old = {r[1] for r in c.execute("PRAGMA table_info(files_old)").fetchall()}
        old_fid = "folder_id" if "folder_id" in fcols_old else str(int(fid))
        c.executescript(f"""
            PRAGMA foreign_keys=OFF;
            INSERT INTO files(id, folder_id, path, sha256, mtime, size, type, title,
                              meta_json, status, error, added_at, indexed_at)
              SELECT id, {old_fid}, path, sha256, mtime, size, type, title,
                     meta_json, status, error, added_at, indexed_at FROM files_old
              WHERE id NOT IN (SELECT id FROM files);
            DROP TABLE files_old;
            PRAGMA foreign_keys=ON;
        """)
    if "folder_id" not in fcols:
        # SQLite can't drop the path UNIQUE constraint: rebuild files (canonical recipe:
        # FK off, script executes outside a transaction), backfilling the user's first
        # folder (legacy installs had exactly one). Row ids are preserved.
        folders = identity.folders_for()
        fid = folders[0]["id"] if folders else 1
        c.executescript(f"""
            PRAGMA foreign_keys=OFF;
            DROP TABLE IF EXISTS files_old;
            ALTER TABLE files RENAME TO files_old;
            CREATE TABLE files (
              id INTEGER PRIMARY KEY,
              folder_id INTEGER NOT NULL DEFAULT 1,
              path TEXT NOT NULL,
              sha256 TEXT NOT NULL,
              mtime REAL NOT NULL,
              size INTEGER NOT NULL,
              type TEXT NOT NULL,
              title TEXT,
              meta_json TEXT DEFAULT '{{}}',
              status TEXT NOT NULL DEFAULT 'new',
              error TEXT,
              added_at TEXT DEFAULT (datetime('now')),
              indexed_at TEXT,
              UNIQUE(folder_id, path)
            );
            INSERT INTO files(id, folder_id, path, sha256, mtime, size, type, title,
                              meta_json, status, error, added_at, indexed_at)
              SELECT id, {int(fid)}, path, sha256, mtime, size, type, title,
                     meta_json, status, error, added_at, indexed_at FROM files_old;
            DROP TABLE files_old;
            PRAGMA foreign_keys=ON;
        """)
    gcols = {r[1] for r in c.execute("PRAGMA table_info(file_organization)").fetchall()}
    if "folder_id" not in gcols:
        folders = identity.folders_for()
        fid = folders[0]["id"] if folders else 1
        c.execute(f"ALTER TABLE file_organization ADD COLUMN folder_id INTEGER NOT NULL DEFAULT {int(fid)}")
    bad = [
        r
        for r in c.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall()
        if r[1] and '"files_old"' in r[1]
    ]
    if bad:
        # a pre-0.1 RENAME left dependent FKs pointing at the long-dropped files_old;
        # every notes/chunks insert then dies with "no such table: main.files_old".
        # FKs live in the CREATE TABLE text: rewrite the quoted name, touch nothing else.
        tables = ",".join(f"'{r[0]}'" for r in bad)
        c.executescript(f"""
            PRAGMA writable_schema = ON;
            UPDATE sqlite_master SET sql = REPLACE(sql, '"files_old"(id)', '"files"(id)')
              WHERE type='table' AND name IN ({tables});
            PRAGMA writable_schema = RESET;
        """)


# ---------- per-user query helpers ----------


def q(sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
    """Run a read in the current user's DB and return all rows (empty list when none match)."""
    with conn() as c:
        return c.execute(sql, params).fetchall()


def one(sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
    """First row of a query, or None when nothing matches — the common single-row lookup."""
    rows = q(sql, params)
    return rows[0] if rows else None


def run(sql: str, params: tuple | list = ()) -> int:
    """Execute a write in the current user's DB and return the rowcount. Commits only when the
    enclosing conn() block exits, so several run() calls can still be one transaction."""
    with conn() as c:
        return c.execute(sql, params).rowcount


# ---------- global DB query helpers (users / folders / jobs) ----------


def gq(sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
    """Read from global.db (users / folders / jobs) instead of the current user's brain.db."""
    with identity.gconn() as c:
        return c.execute(sql, params).fetchall()


def gone(sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
    """First global-DB row or None (job/folder existence checks)."""
    rows = gq(sql, params)
    return rows[0] if rows else None


def grun(sql: str, params: tuple | list = ()) -> int:
    """Write to the global DB and return the rowcount. Unlike run() it commits immediately —
    gconn() is a one-shot connection, not the thread-local transaction."""
    with identity.gconn() as c:
        cur = c.execute(sql, params)
        c.commit()
        return cur.rowcount
