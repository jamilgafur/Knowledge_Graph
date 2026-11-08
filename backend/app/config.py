"""Config: TOML file + in-memory singleton. Source dir is read-only by contract."""

from __future__ import annotations

import os
import threading
import tomllib
from pathlib import Path

DATA_DIR = Path(os.environ.get("BRAIN_DATA_DIR", "/data"))
SOURCE_DIR = Path(os.environ.get("BRAIN_SOURCE_DIR", "/data/source"))
CONFIG_PATH = DATA_DIR / "config.toml"

DEFAULTS = {
    "models": {"chat": "llama3.1:8b", "embed": "nomic-embed-text"},
    "ollama_url": os.environ.get("OLLAMA_URL", "http://ollama:11434"),
    "threshold_semantic_edge": 0.75,
    "semantic_top_k": 5,
    "retag_shortlist": 150,
    "scan_interval_sec": 60,
    "chunk_chars": 2000,
    "chunk_overlap": 200,
    "chat_top_k": 8,
    # frame budget: max files ingested per scan pass; remainder retried on the next scan
    "scan_batch_limit": 50,
}

_lock = threading.Lock()
_cfg: dict | None = None


def load() -> dict:
    global _cfg
    with _lock:
        cfg = {**DEFAULTS}
        if CONFIG_PATH.exists():
            cfg.update(tomllib.loads(CONFIG_PATH.read_text()))
        cfg["models"] = {**DEFAULTS["models"], **cfg.get("models", {})}
        _cfg = cfg
        return _cfg


def get() -> dict:
    return _cfg or load()


def patch(updates: dict) -> dict:
    """Merge updates, persist to TOML, return full config."""
    cfg = get()
    for k, v in updates.items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown setting: {k}")
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    _write_toml(cfg)
    return load()


def _write_toml(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    scalars = {k: v for k, v in cfg.items() if not isinstance(v, dict)}
    tables = {k: v for k, v in cfg.items() if isinstance(v, dict)}
    lines = []
    for k, v in scalars.items():
        lines.append(f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}")
    for k, v in tables.items():
        lines.append(f"[{k}]")
        lines += [f'{sk} = "{sv}"' for sk, sv in v.items()]
    CONFIG_PATH.write_text("\n".join(lines) + "\n")


def public_settings() -> dict:
    """Subset exposed over the API (matches frontend contract)."""
    c = get()
    return {
        "models": c["models"],
        "threshold_semantic_edge": c["threshold_semantic_edge"],
        "retag_shortlist": c["retag_shortlist"],
        "scan_interval_sec": c["scan_interval_sec"],
        "scan_batch_limit": c["scan_batch_limit"],
    }
