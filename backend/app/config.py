"""Config: per-user TOML (/data/users/<slug>/config.toml) over a shared global file
(/data/config.toml) over DEFAULTS. Source folders are read-only by contract."""

from __future__ import annotations

import json
import os
import threading
import tomllib
from pathlib import Path

DATA_DIR = Path(os.environ.get("BRAIN_DATA_DIR", "/data"))
SOURCE_DIR = Path(os.environ.get("BRAIN_SOURCE_DIR", "/data/source"))
GLOBAL_CONFIG_PATH = DATA_DIR / "config.toml"

DEFAULTS = {
    "models": {"chat": "llama3.1:8b", "embed": "nomic-embed-text"},
    "ollama_url": os.environ.get("OLLAMA_URL", "http://ollama:11434"),
    # nomic-embed-text task prefixes: retrieval quality drops without them. Empty both for
    # embedding models trained without task prompts.
    "embed_query_prefix": "search_query: ",
    "embed_document_prefix": "search_document: ",
    # vector-hit floor (gretta ADR-020): an unrelated query injects nothing, not the
    # least-bad chunk. Calibrated on our corpus: off-topic top hits score <=0.565 cosine,
    # on-topic >=0.573. shortcut: max-of-N drifts up as the corpus grows — re-measure then
    "threshold_vector_hit": 0.55,
    "threshold_semantic_edge": 0.75,
    # passage-level similarity runs lower than title/summary similarity for the same
    # relatedness, so cross-document links get their own (lower) bar
    "threshold_xdoc_edge": 0.65,
    "semantic_top_k": 5,
    "retag_shortlist": 150,
    "scan_interval_sec": 60,
    "chunk_chars": 2000,
    "chunk_overlap": 200,
    # retrievable child size: parents tile the document, children tile the parent —
    # search matches small precise units, chat reads the whole parent. Changing this
    # auto-rechunks the index (see pipeline.rechunk_needed)
    "child_chars": 500,
    "chat_top_k": 8,
    # frame budget: max files ingested per scan pass; remainder retried on the next scan
    "scan_batch_limit": 50,
}

_lock = threading.Lock()
_cfg: dict[str, dict] = {}  # per user slug


def config_path() -> Path:
    """The current user's config.toml (their private overrides file, not the shared global one)."""
    from . import identity  # lazy: identity imports config at module level

    return identity.user_dir() / "config.toml"


def _read(path: Path) -> dict:
    return tomllib.loads(path.read_text()) if path.exists() else {}


def load() -> dict:
    """Load DEFAULTS <- global file <- per-user file, cached per user."""
    with _lock:
        slug = _slug()
        cfg = {**DEFAULTS}
        cfg.update(_read(GLOBAL_CONFIG_PATH))
        up = config_path()
        if up != GLOBAL_CONFIG_PATH:
            cfg.update(_read(up))
        cfg["models"] = {**DEFAULTS["models"], **cfg.get("models", {})}
        _cfg[slug] = cfg
        return cfg


def _slug() -> str:
    from . import identity

    return identity.current_user.get()


def get() -> dict:
    """The current user's merged config from the per-user cache; falls back to load() on the
    first access (or for a user never seen since the last load)."""
    slug = _slug()
    return _cfg.get(slug) or load()


def patch(updates: dict) -> dict:
    """Merge updates, persist to the current user's TOML, return full config."""
    cfg = get()
    for k, v in updates.items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown setting: {k}")
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        elif isinstance(DEFAULTS[k], float) and isinstance(v, (int, float)):
            cfg[k] = v
        elif not isinstance(v, type(DEFAULTS[k])):
            raise ValueError(f"{k} must be {type(DEFAULTS[k]).__name__}, got {type(v).__name__}")
        else:
            cfg[k] = v
    _write_toml(config_path(), cfg)
    return load()


def _write_toml(path: Path, cfg: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scalars = {k: v for k, v in cfg.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in cfg.items() if isinstance(v, dict)}
    lines = []
    for k, v in scalars.items():
        lines.append(f"{k} = {json.dumps(v) if isinstance(v, str) else v}")
    for k, v in tables.items():
        lines.append(f"[{k}]")
        lines += [f"{sk} = {json.dumps(sv)}" for sk, sv in v.items()]
    path.write_text("\n".join(lines) + "\n")


def public_settings() -> dict:
    """Subset exposed over the API (matches frontend contract)."""
    c = get()
    return {
        "models": c["models"],
        "threshold_vector_hit": c["threshold_vector_hit"],
        "threshold_semantic_edge": c["threshold_semantic_edge"],
        "retag_shortlist": c["retag_shortlist"],
        "scan_interval_sec": c["scan_interval_sec"],
        "scan_batch_limit": c["scan_batch_limit"],
    }
