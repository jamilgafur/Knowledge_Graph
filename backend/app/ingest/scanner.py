"""Read-only manifest walk. Pure diff logic (unit-testable without I/O)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .. import config, db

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


def sha256_file(path: Path, block: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(block):
            h.update(chunk)
    return h.hexdigest()


def walk_source(root: Path | None = None) -> dict[str, dict]:
    """Return {relpath: {sha256, mtime, size, ext}} for every supported file, read-only."""
    root = root or config.SOURCE_DIR
    out: dict[str, dict] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            ext = p.suffix.lower()
            if ext not in SUPPORTED:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            rel = str(p.relative_to(root))
            out[rel] = {"sha256": sha256_file(p), "mtime": st.st_mtime, "size": st.st_size, "ext": ext}
    return out


def diff(manifest: dict[str, dict], known: dict[str, tuple[str, str]]) -> dict[str, list[str]]:
    """known = {path: (sha256, status)}. Returns new/changed/unchanged/missing. Pure.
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


def known_hashes() -> dict[str, tuple[str, str]]:
    return {r["path"]: (r["sha256"], r["status"]) for r in db.q("SELECT path, sha256, status FROM files")}


def upsert_file(rel: str, info: dict, status: str) -> int:
    db.run(
        "INSERT INTO files(path, sha256, mtime, size, type, status) VALUES (?,?,?,?,?,?)"
        " ON CONFLICT(path) DO UPDATE SET sha256=excluded.sha256, mtime=excluded.mtime,"
        " size=excluded.size, status=excluded.status, error=NULL",
        (rel, info["sha256"], info["mtime"], info["size"], info["ext"], status),
    )
    return db.one("SELECT id FROM files WHERE path=?", (rel,))["id"]


def mark_missing(paths: list[str]) -> None:
    for p in paths:
        db.run("UPDATE files SET status='stale' WHERE path=?", (p,))
        db.run("UPDATE notes SET stale=1 WHERE file_id=(SELECT id FROM files WHERE path=?)", (p,))
