"""SQLite access. One connection per call site via contextmanager (WAL mode, threads OK)."""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import config

DB_PATH: Path | None = None
_schema = Path(__file__).with_name("schema.sql").read_text()
_vec_available: bool | None = None
_vec_lock = threading.Lock()


def db_path() -> Path:
    global DB_PATH
    if DB_PATH is None:
        DB_PATH = config.DATA_DIR / "db" / "brain.db"
    return DB_PATH


@contextmanager
def conn():
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    c.execute("PRAGMA synchronous = NORMAL")  # safe under WAL; big batch-write win
    c.execute("PRAGMA mmap_size = 268435456")  # 256MB mmap: reads come from memory
    try:
        _load_vec(c)
        yield c
        c.commit()
    finally:
        c.close()


_sqlite_vec_mod = None


def _load_vec(c: sqlite3.Connection) -> bool:
    """Load vec0 into THIS connection; cache only module import success globally."""
    global _vec_available, _sqlite_vec_mod
    if _vec_available is False:
        return False
    with _vec_lock:
        if _sqlite_vec_mod is None:
            try:
                import sqlite_vec  # type: ignore

                _sqlite_vec_mod = sqlite_vec
            except Exception:
                _vec_available = False
                return False
        try:
            c.enable_load_extension(True)
            _sqlite_vec_mod.load(c)
            c.enable_load_extension(False)
            _vec_available = True
            return True
        except Exception:
            _vec_available = False
            return False


def vec_enabled() -> bool:
    if _vec_available is None:
        with conn():  # conn() probes the extension on every fresh connection
            pass
    return bool(_vec_available)


def init() -> None:
    """Apply schema idempotently; vec virtual tables only if extension present."""
    global _vec_available
    _vec_available = None  # force re-probe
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


def _migrate(c: sqlite3.Connection) -> None:
    """Idempotent column additions for DBs created before a column existed."""
    cols = {r[1] for r in c.execute("PRAGMA table_info(notes)").fetchall()}
    if "parent_id" not in cols:
        c.execute("ALTER TABLE notes ADD COLUMN parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE")
        c.execute("ALTER TABLE notes ADD COLUMN level INTEGER DEFAULT 0")


def q(sql: str, params: tuple | list = ()) -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute(sql, params).fetchall()


def one(sql: str, params: tuple | list = ()) -> sqlite3.Row | None:
    rows = q(sql, params)
    return rows[0] if rows else None


def run(sql: str, params: tuple | list = ()) -> int:
    with conn() as c:
        return c.execute(sql, params).rowcount
