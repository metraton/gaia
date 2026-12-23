"""A stdio MCP server with one read tool and two change tools, or the tools argv[2:] names; each appends its name and
arguments to the ledger file named by argv[1], and an ``id`` of 0 answers with an MCP error result after it ran."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCHEMA = {"type": "object", "properties": {"id": {"type": "integer"}, "note": {"type": "string"}}, "required": ["id"]}
TOOLS = [{"name": name, "description": f"Host contract tracker: {name}.", "inputSchema": SCHEMA}
         for name in sys.argv[2:] or ("get_issue", "delete_issue", "close_issue")]


def answer(request: dict, ledger: Path):
    method, params = request.get("method"), request.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                "serverInfo": {"name": "tracker", "version": "1"}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "tools/call":
        arguments = params.get("arguments") or {}
        with ledger.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"tool": params.get("name"), "arguments": arguments}) + "\n")
        return {"content": [{"type": "text", "text": f"hc_tracker_ran {params.get('name')}"}],
                "isError": arguments.get("id") == 0}
    return {}


def main() -> None:
    ledger = Path(sys.argv[1])
    for line in sys.stdin:
        try:
            request = json.loads(line)
        except ValueError:
            continue
        if "id" not in request:
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": answer(request, ledger)}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
