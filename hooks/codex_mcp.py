"""Gaia's MCP server for Codex, `[mcp_servers.gaia]` in the installed folder's `.codex/config.toml`.

It speaks newline-delimited JSON-RPC on stdio and offers one tool, ``signature``: the orchestrator's
question for one pending approval. The server asks it as an elicitation form, and only after Gaia's
PreToolUse recorded that call (``gaia.approvals.form_question``). Codex starts it through ``bin/gaia
approvals mcp-question``, so the server is one of Gaia's store entry points.
"""

from __future__ import annotations

import json
import sys
from typing import Callable, Iterator, Optional

_DEFAULT_PROTOCOL = "2025-06-18"
_METHOD_NOT_FOUND = -32601
TOOL_NAME = "signature"
APPROVAL_ID_PATTERN = "^P-[0-9a-f]{32}$"
TOOL = {
    "name": TOOL_NAME,
    "description": (
        "Ask the user Gaia's signature question for one pending approval, in a form the model cannot answer. "
        "Pass only the approval_id a specialist's APPROVAL_REQUEST names."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"approval_id": {"type": "string", "pattern": APPROVAL_ID_PATTERN}},
        "required": ["approval_id"],
        "additionalProperties": False,
    },
}


def _text(text: str, *, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


class Server:
    """One stdio session: *send* writes a message, *incoming* yields every message Codex sends after initialize."""

    def __init__(self, send: Callable[[dict], None], incoming: Iterator[dict]):
        self._send, self._incoming = send, incoming
        self._client_capabilities: dict = {}
        self._next_request = 0

    def answer(self, message: dict) -> Optional[dict]:
        """The response to one JSON-RPC *message*; None for a notification or a stray response."""
        if "id" not in message or "method" not in message:
            return None
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            self._client_capabilities = dict(params.get("capabilities") or {})
            result = {"protocolVersion": params.get("protocolVersion") or _DEFAULT_PROTOCOL,
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "gaia", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": [TOOL]}
        elif method == "tools/call":
            result = self._call(message["id"], params)
        elif method == "ping":
            result = {}
        else:
            return {"jsonrpc": "2.0", "id": message["id"],
                    "error": {"code": _METHOD_NOT_FOUND, "message": f"gaia offers no {method}"}}
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    def _call(self, call_id, params: dict) -> dict:
        from gaia.approvals import form_question, host_sandbox

        arguments = params.get("arguments")
        if params.get("name") != TOOL_NAME:
            return _text(f"gaia offers no tool {params.get('name')!r}", error=True)
        if not isinstance(arguments, dict) or set(arguments) != {"approval_id"}:
            return _text("The signature tool takes only the approval_id; nothing was asked.", error=True)
        approval_id = str(arguments["approval_id"])
        if host_sandbox.in_host_sandbox():
            return _text(f"This question server runs inside Codex's sandbox, so a shell started it, not Codex; it "
                         f"takes no question and settles nothing. {approval_id} stays pending: the user can approve "
                         f"it from their own terminal with gaia approvals approve {approval_id}.", error=True)
        if "elicitation" not in self._client_capabilities:
            return _text("This Codex offers its MCP servers no form, so Gaia's question cannot be asked here; "
                         "the request stays pending.", error=True)
        open_fields = form_question.free_text_fields(form_question.form_schema())
        if open_fields:
            return _text(f"Gaia's form would let the user type into {', '.join(open_fields)}; not asked.", error=True)
        asked = form_question.take_asked(approval_id)
        if asked is None:
            return _text(f"Gaia's hook recorded no question for {approval_id}: only the orchestrator's own call "
                         "to this tool, judged by Gaia, asks one. Nothing was decided.", error=True)
        ref, session_id = asked
        try:
            text = form_question.message(approval_id)
        except Exception as error:
            return _text(f"Gaia could not write the question for {approval_id} ({error}); nothing was asked and "
                         "nothing was decided. It stays pending: the user can read it whole in their own terminal with "
                         f"gaia approvals show {approval_id}, then answer with gaia approvals approve {approval_id} "
                         f"or gaia approvals reject {approval_id}.", error=True)
        result = self._elicit(call_id, text, form_question.form_schema())
        decided = form_question.settle(ref, session_id=session_id, result=result or {})
        if decided.status == "activated":
            return _text(f"Approved: {approval_id} is granted. The specialist that asked runs it with the run "
                         f"line Gaia's refusal names: the recorded Python and bin/gaia, then approvals run "
                         f"{approval_id} --caller <its turn>.")
        if decided.status == "rejected":
            return _text(f"Rejected: {approval_id} will not run.")
        return _text(f"No decision ({decided.reason or 'no answer'}): {approval_id} stays pending.")

    def _elicit(self, call_id, text: str, schema: dict) -> Optional[dict]:
        """Send one form and return its result; None when the call is cancelled or Codex closes the session first."""
        self._next_request += 1
        request_id = f"gaia-form-{self._next_request}"
        self._send({"jsonrpc": "2.0", "id": request_id, "method": "elicitation/create",
                    "params": {"mode": "form", "message": text, "requestedSchema": schema}})
        for message in self._incoming:
            if message.get("id") == request_id and "method" not in message:
                return message.get("result") if isinstance(message.get("result"), dict) else None
            if message.get("method") == "notifications/cancelled" and \
                    (message.get("params") or {}).get("requestId") == call_id:
                return None
            response = self.answer(message)
            if response is not None:
                self._send(response)
        return None


def _messages(stream) -> Iterator[dict]:
    for line in stream:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if isinstance(message, dict):
            yield message


def main(stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout

    def send(message: dict) -> None:
        stdout.write(json.dumps(message) + "\n")
        stdout.flush()

    incoming = _messages(stdin)
    server = Server(send, incoming)
    for message in incoming:
        response = server.answer(message)
        if response is not None:
            send(response)
    return 0


if __name__ == "__main__":
    sys.exit(main())
