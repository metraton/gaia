"""Gaia's MCP server for Codex, `[mcp_servers.gaia]` in the installed folder's `.codex/config.toml`.

It speaks newline-delimited JSON-RPC on stdio and offers no tool yet; registering it at install keeps
the project config stable when Gaia's consent tools join it.
"""

from __future__ import annotations

import json
import sys

_DEFAULT_PROTOCOL = "2025-06-18"
_METHOD_NOT_FOUND = -32601


def answer(message: dict) -> dict | None:
    """The response to one JSON-RPC *message*; None for a notification, which gets none."""
    if "id" not in message:
        return None
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        result = {"protocolVersion": params.get("protocolVersion") or _DEFAULT_PROTOCOL,
                  "capabilities": {"tools": {}}, "serverInfo": {"name": "gaia", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": []}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": message["id"],
                "error": {"code": _METHOD_NOT_FOUND, "message": f"gaia offers no {method}"}}
    return {"jsonrpc": "2.0", "id": message["id"], "result": result}


def main() -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        response = answer(message) if isinstance(message, dict) else None
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
