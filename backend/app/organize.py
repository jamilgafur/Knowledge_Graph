"""LLM-assisted organization: proposes a folder tree, COPIES files into the user's
organized/. Sources stay read-only; every apply writes file_organization + audit rows."""

from __future__ import annotations

import shutil
from pathlib import Path

from . import db, identity
from .audit import audit
from .jobs import Job
from .ollama_client import chat

PROPOSE_PROMPT = """Suggest an organized folder path (max 3 levels, lowercase-hyphenated) for this file:

Current path: {path}
Title: {title}
Summary: {summary}

Answer with ONLY the folder path, e.g.: research/machine-learning/attention
"""


async def propose(count: int = 50) -> int:
    """Propose organized locations for notes without one. Returns proposals made."""
    notes = db.q(
        "SELECT n.id, n.slug, n.title, n.summary, f.path, f.folder_id FROM notes n"
        " JOIN files f ON f.id=n.file_id WHERE n.stale=0"
        " AND NOT EXISTS (SELECT 1 FROM file_organization o WHERE o.src_path=f.path"
        "   AND o.folder_id=f.folder_id AND o.status!='rejected')"
        " LIMIT ?",
        (count,),
    )
    made = 0
    for n in notes:
        raw = await chat(
            PROPOSE_PROMPT.format(path=n["path"], title=n["title"], summary=n["summary"]),
            purpose="organize",
            subject=n["slug"],
        )
        folder = _clean_path(raw)
        if not folder:
            continue
        db.run(
            "INSERT INTO file_organization(action, src_path, dst_path, rationale, folder_id)"
            " VALUES ('propose',?,?,?,?)",
            (n["path"], f"{folder}/{Path(n['path']).name}", f"note: {n['title']}", n["folder_id"]),
        )
        made += 1
    audit("system", "organize_propose", "", {"proposals": made})
    return made


async def apply_job(payload: dict, job: Job) -> None:
    """Copy approved proposals into the user's organized tree. Never touches a source mount."""
    ids = payload.get("ids")
    if ids:
        marks = ",".join("?" * len(ids))
        rows = db.q(f"SELECT * FROM file_organization WHERE id IN ({marks}) AND status='proposed'", ids)
    else:
        rows = db.q("SELECT * FROM file_organization WHERE status='proposed'")
    dst_root = identity.user_dir() / "organized"
    done = 0
    for i, r in enumerate(rows):
        job.progress(i / max(1, len(rows)), r["src_path"])
        folder = identity.folder_by_id(r["folder_id"])
        if not folder:
            db.run("UPDATE file_organization SET status='rejected' WHERE id=?", (r["id"],))
            continue
        try:
            src = safe_source(Path(folder["root"]), r["src_path"])
        except ValueError:
            db.run("UPDATE file_organization SET status='rejected' WHERE id=?", (r["id"],))
            continue
        dst = (dst_root / r["dst_path"]).resolve()
        if not dst.is_relative_to(dst_root.resolve()) or not src.exists():
            db.run("UPDATE file_organization SET status='rejected' WHERE id=?", (r["id"],))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        db.run("UPDATE file_organization SET status='applied' WHERE id=?", (r["id"],))
        done += 1
    audit("user", "organize_apply", "", {"applied": done, "of": len(rows)})
    job.progress(1.0, f"copied {done} files into organized tree")


def safe_source(root: Path, rel: str) -> Path:
    """Resolve a relative path and guarantee it stays inside the (read-only) folder root."""
    base = Path(root).resolve()
    p = (base / rel).resolve()
    if not p.is_relative_to(base):
        raise ValueError(f"path escapes folder root: {rel}")
    return p


def _clean_path(raw: str) -> str:
    folder = raw.strip().splitlines()[0].strip().strip('"').strip("/")
    if ".." in folder or not folder or len(folder) > 120:
        return ""
    return folder
