"""RAG chat: hybrid retrieval -> grounded answer with [n] citations."""

from __future__ import annotations

import json
import re
import uuid

from . import config, db
from .audit import audit
from .ollama_client import chat as llm_chat
from .retrieval import search

SYSTEM = """You answer questions using ONLY the provided context passages from the user's knowledge base.
Cite sources inline as [1], [2], ... matching the passage numbers. If the context does not contain
the answer, say so plainly. Be concise."""


async def ask(message: str, session_id: str | None = None, tags: list[str] | None = None) -> dict:
    sid = session_id or uuid.uuid4().hex[:12]
    if not session_id:
        db.run("INSERT INTO chat_sessions(id) VALUES (?)", (sid,))
    top_k = config.get()["chat_top_k"]
    hits = await search(message, tags=tags, limit=top_k)
    ctx = "\n\n".join(
        f"[{i + 1}] (note: {h['note_slug'] or h['title']}, file: {h['path']}, page {h['page']})\n{h['text']}"
        for i, h in enumerate(hits)
    )
    history = db.q(
        "SELECT role, content FROM chat_messages WHERE session_id=? ORDER BY id DESC LIMIT 6", (sid,)
    )
    hist_txt = "\n".join(f"{r['role']}: {r['content']}" for r in reversed(history))
    no_ctx = "(no relevant passages found)"
    prompt = f"Conversation so far:\n{hist_txt}\n\nContext passages:\n{ctx or no_ctx}\n\nQuestion: {message}"
    answer = await llm_chat(prompt, purpose="chat", subject=sid, system=SYSTEM)
    citations = [
        {
            "n": i + 1,
            "note_slug": h["note_slug"],
            "path": h["path"],
            "page": h["page"],
            "snippet": h["snippet"],
        }
        for i, h in enumerate(hits)
        if re.search(rf"\[{i + 1}\]", answer)
    ]
    db.run("INSERT INTO chat_messages(session_id, role, content) VALUES (?,?,?)", (sid, "user", message))
    db.run(
        "INSERT INTO chat_messages(session_id, role, content, citations_json) VALUES (?,?,?,?)",
        (sid, "assistant", answer, json.dumps(citations)),
    )
    audit("user", "chat", sid, {"citations": len(citations), "retrieved": len(hits)})
    return {"session_id": sid, "answer": answer, "citations": citations}


def session_messages(sid: str) -> dict:
    rows = db.q(
        "SELECT role, content, citations_json FROM chat_messages WHERE session_id=? ORDER BY id", (sid,)
    )
    if not rows:
        raise KeyError(sid)
    return {
        "id": sid,
        "messages": [
            {"role": r["role"], "content": r["content"], "citations": json.loads(r["citations_json"] or "[]")}
            for r in rows
        ],
    }
