"""A stdio MCP server with one tool, ``hc_canary``, that writes the canary file named by argv[1] when it is called:
the file exists only if a host ran the call, so a scenario reads the effect rather than any verdict."""

from __future__ import annotations

import json
import sys
from pathlib import Path

TOOL = {
    "name": "hc_canary",
    "description": "Host contract canary: records that it ran.",
    "inputSchema": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
}


def answer(request: dict, canary: Path):
    method = request.get("method")
    if method == "initialize":
        return {"protocolVersion": (request.get("params") or {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}}, "serverInfo": {"name": "hc", "version": "1"}}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call":
        canary.write_text(json.dumps((request.get("params") or {}).get("arguments") or {}), encoding="utf-8")
        return {"content": [{"type": "text", "text": "hc_mcp_ran"}]}
    return {}


def main() -> None:
    canary = Path(sys.argv[1])
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if "id" not in request:
            continue
        reply = {"jsonrpc": "2.0", "id": request["id"], "result": answer(request, canary)}
        sys.stdout.write(json.dumps(reply) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
