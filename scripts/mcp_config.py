#!/usr/bin/env python3
"""Emit MCP client config (Claude Desktop / OpenCode style) for every registered knowledge
graph, so an LLM can be pointed at each one.

    python scripts/mcp_config.py --registry /data/brains.toml \
        --command "docker exec -i brain-app python -m app.mcp_server"
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--registry", default=os.environ.get("BRAIN_REGISTRY", "/data/brains.toml"))
ap.add_argument(
    "--command",
    default=os.environ.get("BRAIN_MCP_COMMAND", "docker exec -i brain-app python -m app.mcp_server"),
    help="how the client spawns one MCP server process",
)
args = ap.parse_args()

os.environ["BRAIN_REGISTRY"] = args.registry  # must precede the import: path is bound at import
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app import brains  # noqa: E402

cmd = shlex.split(args.command)
servers = {
    f"brain-{name}": {
        "command": cmd[0],
        "args": cmd[1:] + ["--brain", name],
        "env": {"BRAIN_NAME": name},
        "description": e["description"],
    }
    for name, e in sorted(brains.registry().items())
}
print(json.dumps({"mcpServers": servers}, indent=2))
