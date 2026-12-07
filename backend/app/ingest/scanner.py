"""Read-only manifest walk, scoped to one folder. Pure diff logic (unit-testable without I/O)."""

from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path

from .. import db

SUPPORTED = {
    ".pdf",
    ".md",
    ".markdown",
    ".txt",
    ".docx",
    ".html",
    ".htm",
    ".png",
    ".jpg",
    ".jpeg",
    ".tiff",
    ".tif",
    ".bmp",
    ".webp",
}


def safe_upload_name(raw: str) -> str:
    """Basename + supported extension: the trust boundary for uploads. Anything else could
    escape the uploads dir (traversal into the writable /data volume) or pollute the manifest."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or Path(name).suffix.lower() not in SUPPORTED:
        raise ValueError(f"unsupported file name: {raw!r}")
    return name


def unique_upload_name(root: Path, name: str) -> str:
    """Never silently replace an earlier upload: notes.pdf -> notes-1.pdf -> notes-2.pdf."""
    if not (root / name).exists():
        return name
    stem, suffix = Path(name).stem, Path(name).suffix
    n = 1
    while (root / f"{stem}-{n}{suffix}").exists():
        n += 1
    return f"{stem}-{n}{suffix}"


def sha256_file(path: Path, block: int = 1 << 20) -> str:
    """Hex digest of a file, read in 1 MB blocks (uploads can be 200 MB)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(block):
            h.update(chunk)
    return h.hexdigest()


def _ignore_patterns(root: Path) -> list[str]:
    p = root / ".brainignore"
    if not p.is_file():
        return []
    return [
        ln.strip()
        for ln in p.read_text(errors="replace").splitlines()
        if ln.strip() and not ln.startswith("#")
    ]


# shortcut: fnmatch on the rel path and "dir/*" — no negation/anchoring like real gitignore;
# upgrade if a user asks for full gitignore semantics
def _ignored(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel, p.rstrip("/") + "/*") for p in patterns)


def walk_source(root: Path, known: dict[str, tuple] | None = None) -> dict[str, dict]:
    """Return {relpath: {sha256, mtime, size, ext}} for every supported file, read-only.
    known = known_hashes() of a previous scan: unchanged files reuse their stored hash
    instead of being read again, so an idle rescan is a stat() walk, not a full re-read."""
    root = Path(root)
    patterns = _ignore_patterns(root)
    out: dict[str, dict] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            # only plain files: a symlink (e.g. to /dev/zero) or FIFO would be read forever
            # while the ingest lock is held, wedging every job in the system
            if p.is_symlink() or not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext not in SUPPORTED:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            rel = str(p.relative_to(root))
            if _ignored(rel, patterns):
                continue
            prev = (known or {}).get(rel)
            # shortcut: (size, mtime) equality stands in for the hash — a file rewritten
            # with both preserved is missed; upgrade by always hashing if that ever matters
            if prev and prev[2] == st.st_mtime and prev[3] == st.st_size:
                sha = prev[0]
            else:
                sha = sha256_file(p)
            out[rel] = {"sha256": sha, "mtime": st.st_mtime, "size": st.st_size, "ext": ext}
    return out


def diff(manifest: dict[str, dict], known: dict[str, tuple]) -> dict[str, list[str]]:
    """known = {path: (sha256, status, mtime, size)}. Returns new/changed/unchanged/missing. Pure.
    Files whose content is unchanged but were never fully indexed (error/interrupted) are
    re-targeted so a crashed scan is retried on the next pass."""
    new, changed, unchanged, retry = [], [], [], []
    for p, info in manifest.items():
        if p not in known:
            new.append(p)
        elif known[p][0] != info["sha256"]:
            changed.append(p)
        elif known[p][1] == "indexed":
            unchanged.append(p)
        else:
            retry.append(p)
    missing = [p for p in known if p not in manifest]
    return {"new": new, "changed": changed, "unchanged": unchanged, "retry": retry, "missing": missing}


def tree_signature(root: Path) -> tuple:
    """Cheap change detector for the watcher: stat only, no hashing. Unchanged signature plus
    no un-indexed files means the scan has nothing to do — so it is not submitted at all and
    idle operation writes no job or audit rows."""
    n = size = 0
    newest = 0.0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if Path(name).suffix.lower() not in SUPPORTED:
                continue
            try:
                st = os.stat(Path(dirpath) / name)
            except OSError:
                continue
            n += 1
            size += st.st_size
            newest = max(newest, st.st_mtime)
    return (n, size, round(newest, 3))


def has_unindexed() -> bool:
    """Anything not fully indexed (new/changed/error/interrupted) still needs a scan pass."""
    return db.one("SELECT 1 AS x FROM files WHERE status != 'indexed' LIMIT 1") is not None


def known_hashes(folder_id: int) -> dict[str, tuple]:
    """{relpath: (sha256, status, mtime, size)} for one folder's files rows — the 'known' side
    that walk_source() reuses hashes from and diff() compares against."""
    return {
        r["path"]: (r["sha256"], r["status"], r["mtime"], r["size"])
        for r in db.q("SELECT path, sha256, status, mtime, size FROM files WHERE folder_id=?", (folder_id,))
    }


def upsert_file(folder_id: int, rel: str, info: dict, status: str) -> int:
    """Insert (or refresh) the files row for a relative path: on conflict the hash/mtime/size/
    status are updated and any stored error is cleared. Returns the row id."""
    db.run(
        "INSERT INTO files(folder_id, path, sha256, mtime, size, type, status) VALUES (?,?,?,?,?,?,?)"
        " ON CONFLICT(folder_id, path) DO UPDATE SET sha256=excluded.sha256, mtime=excluded.mtime,"
        " size=excluded.size, status=excluded.status, error=NULL",
        (folder_id, rel, info["sha256"], info["mtime"], info["size"], info["ext"], status),
    )
    return db.one("SELECT id FROM files WHERE folder_id=? AND path=?", (folder_id, rel))["id"]


def mark_missing(folder_id: int, paths: list[str]) -> None:
    """Batched: a vanished folder can be thousands of rows, and this used to be 2 queries each."""
    if not paths:
        return
    with db.conn() as c:
        c.executemany(
            "UPDATE files SET status='stale' WHERE folder_id=? AND path=?", [(folder_id, p) for p in paths]
        )
        c.executemany(
            "UPDATE notes SET stale=1 WHERE file_id=(SELECT id FROM files WHERE folder_id=? AND path=?)",
            [(folder_id, p) for p in paths],
        )
