"""Append-only audit trail + LLM call logging. The two functions every module uses."""

from __future__ import annotations

import json

from . import db


def audit(actor: str, action: str, subject: str = "", payload: dict | None = None) -> None:
    """Append one event to the current user's audit_log; every user-visible change funnels through here."""
    db.run(
        "INSERT INTO audit_log(actor, action, subject, payload_json) VALUES (?,?,?,?)",
        (actor, action, subject, json.dumps(payload or {})),
    )


def llm_run(
    model: str,
    purpose: str,
    prompt: str,
    response: str,
    tokens_in: int = 0,
    tokens_out: int = 0,
    latency_ms: int = 0,
    subject: str = "",
) -> None:
    """Append one LLM/embedding call to llm_runs — model, tokens, latency, purpose — so every
    model use in the system is traceable (prompts/responses are stored truncated)."""
    db.run(
        "INSERT INTO llm_runs(model, purpose, prompt, response, tokens_in, tokens_out, latency_ms, subject)"
        " VALUES (?,?,?,?,?,?,?,?)",
        # truncate: prompts carry whole documents and the table (plus every backup) grows with them
        (model, purpose, prompt[:4000], response[:4000], tokens_in, tokens_out, latency_ms, subject),
    )
