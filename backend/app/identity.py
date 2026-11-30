"""Users + folders registry (global.db) and per-user path resolution.

Everything user-scoped lives under /data/users/<slug>/ (brain.db, vault/, organized/,
config.toml). The active user slug rides in a ContextVar set by the HTTP middleware
(or explicitly in background threads); db/config resolve paths from it. The user
header is identity tagging, NOT authentication — see SECURITY.md.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from . import config

log = logging.getLogger("brain")

current_user: ContextVar[str] = ContextVar("brain_user", default="default")
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_initialized = False

GLOBAL_SCHEMA = """
PRAGMA journal_mode = WAL;
CREATE TABLE IF NOT EXISTS users (
  slug TEXT PRIMARY KEY,
  display_name TEXT DEFAULT '',
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS folders (
  id INTEGER PRIMARY KEY,
  user_slug TEXT NOT NULL,
  name TEXT NOT NULL,
  root TEXT NOT NULL,             -- absolute path inside the container (mounted :ro)
  last_scan_at TEXT,
  created_at TEXT DEFAULT (datetime('now')),
  UNIQUE(user_slug, root)
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  user_slug TEXT NOT NULL DEFAULT 'default',
  kind TEXT NOT NULL,
  payload_json TEXT DEFAULT '{}',
  status TEXT DEFAULT 'queued',
  progress REAL DEFAULT 0,
  message TEXT DEFAULT '',
  error TEXT,
  created_at TEXT DEFAULT (datetime('now')),
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_slug, status);
"""


def sources_root() -> Path:
    """The mounted sources root (BRAIN_SOURCES_ROOT, default /sources); folder paths are
    resolved under it and may not escape it."""
    return Path(os.environ.get("BRAIN_SOURCES_ROOT", "/sources"))


def global_db_path() -> Path:
    """global.db: the shared registry (users, folders, jobs) — deliberately outside any user's dir."""
    return config.DATA_DIR / "db" / "global.db"


def gconn():
    """Global registry connection, closed on exit. It used to be handed out raw and `with
    gconn()` relied on GC to close it (measured: 11 -> 105 open fds after 1000 calls)."""
    p = global_db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(p, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA synchronous = NORMAL")

    @contextmanager
    def _ctx():
        try:
            yield c
            c.commit()
        finally:
            c.close()

    return _ctx()


def user_dir(slug: str | None = None) -> Path:
    """Root of a user's private data (brain.db, vault/, uploads/, config.toml); defaults to the
    active user from the context var."""
    return config.DATA_DIR / "users" / (slug or current_user.get())


def slug_ok(slug: str) -> bool:
    """Slug format gate: 1-32 chars of [a-z0-9-] starting alphanumeric. The slug becomes a
    directory name under /data/users/, so nothing path-capable is allowed through."""
    return bool(_SLUG.match(slug))


# ---------- users ----------


def list_users() -> list[dict]:
    """Every registered user as {slug, display_name, created_at} (identity tagging, not auth)."""
    with gconn() as c:
        return [dict(r) for r in c.execute("SELECT slug, display_name, created_at FROM users ORDER BY slug")]


def user_exists(slug: str) -> bool:
    """Whether the slug is registered; the request middleware rejects unknown ones with 400."""
    with gconn() as c:
        return c.execute("SELECT 1 FROM users WHERE slug=?", (slug,)).fetchone() is not None


def create_user(slug: str, display_name: str = "") -> None:
    """Register a user and seed their vault/ dir. Raises ValueError on a bad slug or if the
    slug is already taken."""
    if not slug_ok(slug):
        raise ValueError("slug must be 1-32 chars of [a-z0-9-], starting alphanumeric")
    with gconn() as c:
        try:
            c.execute("INSERT INTO users(slug, display_name) VALUES (?,?)", (slug, display_name))
        except sqlite3.IntegrityError as e:
            raise ValueError(f"user already exists: {slug}") from e
    (user_dir(slug) / "vault").mkdir(parents=True, exist_ok=True)


def delete_user(slug: str) -> None:
    """Remove the user's rows from global.db and DELETE their whole data dir. Raises ValueError
    for 'default' — every install has one and it cannot be removed."""
    if slug == "default":
        raise ValueError("the default user cannot be deleted")
    with gconn() as c:
        c.execute("DELETE FROM users WHERE slug=?", (slug,))
        c.execute("DELETE FROM folders WHERE user_slug=?", (slug,))
        c.execute("DELETE FROM jobs WHERE user_slug=?", (slug,))
    shutil.rmtree(user_dir(slug), ignore_errors=True)


# ---------- folders ----------


def add_folder(user: str, name: str, rel: str) -> dict:
    """Register a source folder for the user and return the inserted row. rel is resolved under
    the sources root: escaping it or pointing at a non-directory raises ValueError."""
    base = sources_root().resolve()
    root = base if rel in ("", ".") else (base / rel).resolve()
    if not root.is_relative_to(base):
        raise ValueError(f"path escapes sources root: {rel}")
    if not root.is_dir():
        raise ValueError(f"not a directory: {rel}")
    with gconn() as c:
        cur = c.execute(
            "INSERT INTO folders(user_slug, name, root) VALUES (?,?,?)",
            (user, name or root.name or "root", str(root)),
        )
        row = c.execute("SELECT * FROM folders WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)


def folders_for(user: str | None = None) -> list[dict]:
    """The user's registered folders (id, name, root, last_scan_at) in registration order;
    defaults to the active user."""
    with gconn() as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM folders WHERE user_slug=? ORDER BY id", (user or current_user.get(),)
            )
        ]


def folder_by_id(fid: int, user: str | None = None) -> dict | None:
    """One folder row if it belongs to the user, else None — the cross-user ownership check."""
    with gconn() as c:
        r = c.execute(
            "SELECT * FROM folders WHERE id=? AND user_slug=?", (fid, user or current_user.get())
        ).fetchone()
        return dict(r) if r else None


def ensure_uploads_folder(user: str) -> dict:
    """The user's writable uploads dir, registered as a folder. Under /data (not a source
    mount) on purpose: sources stay read-only by contract."""
    root = user_dir(user) / "uploads"
    root.mkdir(parents=True, exist_ok=True)
    with gconn() as c:
        row = c.execute("SELECT * FROM folders WHERE user_slug=? AND root=?", (user, str(root))).fetchone()
        if not row:
            cur = c.execute(
                "INSERT INTO folders(user_slug, name, root) VALUES (?,?,?)", (user, "uploads", str(root))
            )
            row = c.execute("SELECT * FROM folders WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)


def remove_folder(user: str, fid: int) -> None:
    """Delete the registry row only; content rows are marked stale by the caller so
    notes/audit survive a folder removal (re-adding the folder re-scans fresh)."""
    with gconn() as c:
        c.execute("DELETE FROM folders WHERE id=? AND user_slug=?", (fid, user))


def touch_folder_scan(fid: int) -> None:
    """Stamp last_scan_at=now on the folder row (drives the UI's "last scanned" display)."""
    with gconn() as c:
        c.execute("UPDATE folders SET last_scan_at=datetime('now') WHERE id=?", (fid,))


# ---------- one-time legacy migration ----------


def _migrate_legacy() -> None:
    """Pre-multi-user installs kept /data/db/brain.db + /data/vault globally.
    Move them under users/default/ and carry job rows into the global table."""
    legacy_db = config.DATA_DIR / "db" / "brain.db"
    dest = user_dir("default")
    if not legacy_db.exists() or (dest / "brain.db").exists():
        return
    try:
        src = sqlite3.connect(legacy_db)
        src.row_factory = sqlite3.Row
        rows = [dict(r) for r in src.execute("SELECT * FROM jobs")]
        src.close()
    except sqlite3.Error:
        rows = []
    with gconn() as c:
        c.executemany(
            "INSERT OR IGNORE INTO jobs(id, user_slug, kind, payload_json, status, progress,"
            " message, error, created_at, finished_at) VALUES (?, 'default', ?,?,?,?,?,?,?,?)",
            [
                (
                    r["id"],
                    r["kind"],
                    r["payload_json"],
                    r["status"],
                    r["progress"],
                    r["message"],
                    r["error"],
                    r["created_at"],
                    r["finished_at"],
                )
                for r in rows
            ],
        )
    dest.mkdir(parents=True, exist_ok=True)
    for f in config.DATA_DIR.glob("db/brain.db*"):  # db + any -wal/-shh sidecars
        shutil.move(str(f), dest / f.name)
    for side in ("vault", "organized"):
        p = config.DATA_DIR / side
        if p.is_dir() and not (dest / side).exists():
            shutil.move(str(p), dest / side)
    log.info("migrated legacy brain.db/vault into users/default/")


def _is_empty(p: Path) -> bool:
    try:
        return not any(p.iterdir())
    except OSError:
        return True


def _seed_root() -> Path:
    """Pick the default folder root: the compose-mounted sources root wins;
    BRAIN_SOURCE_DIR is the legacy fallback (CI/dev without a /sources mount).
    An empty leftover dir never beats a non-empty candidate."""
    for cand in (sources_root(), config.SOURCE_DIR):
        if cand.is_dir() and not _is_empty(cand):
            return cand
    return sources_root() if sources_root().is_dir() else config.SOURCE_DIR


def ensure() -> None:
    """Create global schema + seed user/folder. Idempotent; called from db.init()."""
    global _initialized
    with gconn() as c:
        c.executescript(GLOBAL_SCHEMA)
    if not user_exists("default"):
        with gconn() as c:
            c.execute("INSERT INTO users(slug, display_name) VALUES ('default', 'Default user')")
    _migrate_legacy()
    preferred = _seed_root()
    existing = folders_for("default")
    if existing:
        row = existing[0]
        cur = Path(row["root"])
        # repair a seeded root that points at nothing useful (e.g. an empty leftover
        # dir inside the data volume taking priority over the real mount)
        if cur != preferred and (not cur.is_dir() or _is_empty(cur)) and preferred.is_dir():
            with gconn() as c:
                c.execute("UPDATE folders SET root=? WHERE id=?", (str(preferred), row["id"]))
            log.warning("default folder root %s unusable; repaired to %s", cur, preferred)
    else:
        with gconn() as c:
            c.execute(
                "INSERT INTO folders(user_slug, name, root) VALUES ('default', 'default', ?)",
                (str(preferred),),
            )
    if not _initialized:
        _initialized = True
