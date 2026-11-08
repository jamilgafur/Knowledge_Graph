"""Append-only audit trail + LLM call logging. The two functions every module uses."""

from __future__ import annotations

import json

from . import db


def audit(actor: str, action: str, subject: str = "", payload: dict | None = None) -> None:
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
    db.run(
        "INSERT INTO llm_runs(model, purpose, prompt, response, tokens_in, tokens_out, latency_ms, subject)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (model, purpose, prompt, response, tokens_in, tokens_out, latency_ms, subject),
    )
