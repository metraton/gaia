"""Read-only Gaia approval form probe over MCP stdio."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from gaia.approvals import chain, core, store, surface

TOOL = "gaia_preview_approval"
FORM_SECONDS = 120
PROTOCOL_VERSION = "2025-11-25"


@dataclass(frozen=True)
class Scope:
    session_id: str
    agent_id: str
    turn: str


@dataclass(frozen=True)
class Presentation:
    call_id: str | int
    approval_id: str
    fingerprint: str
    deadline: float
    message: str
    details: str


class FormServer:
    """Bind one connection to a configured test scope. Never decide a request."""

    def __init__(self, database: Path, scope: Scope):
        self.database = database.resolve()
        self.scope = scope
        self.initialized = False
        self.supports_form = False
        self.pending: dict[str, Presentation] = {}

    def read(self, approval_id: str) -> tuple[dict, str]:
        with closing(sqlite3.connect(self.database.as_uri() + "?mode=ro", uri=True)) as con:
            row = store.get_by_id(approval_id, con)
        if not row or row["status"] != "pending":
            raise ValueError("Request unavailable")
        if (row["session_id"], row["agent_id"]) != (
            self.scope.session_id,
            self.scope.agent_id,
        ):
            raise ValueError("Request unavailable")
        payload = json.loads(row["payload_json"])
        if not isinstance(payload, dict):
            raise ValueError("Request unavailable")
        if (
            payload.get("requested_by")
            != {
                "session_id": self.scope.session_id,
                "agent_id": self.scope.agent_id,
            }
            or payload.get("requested_turn") != self.scope.turn
        ):
            raise ValueError("Request unavailable")
        fingerprint = chain.fingerprint_payload(payload)
        if fingerprint != row["fingerprint"]:
            raise ValueError("Request unavailable")
        core.check_presentable(payload)
        return payload, fingerprint

    def start_form(self, call_id: str | int, approval_id: str) -> list[dict]:
        if not self.initialized or not self.supports_form:
            return [self.finish(call_id, "form_unavailable")]
        if any(form.call_id == call_id for form in self.pending.values()):
            return []
        if len(self.pending) >= 16:
            return [self.finish(call_id, "too_many_forms")]
        try:
            payload, fingerprint = self.read(approval_id)
            items = payload["items"]
            if not isinstance(items, list) or not items:
                raise ValueError("Expected command steps")
            steps = []
            for item in items:
                command, cwd = item.get("command"), item.get("cwd")
                if not isinstance(command, str) or not command:
                    raise ValueError("Expected a command request")
                if not isinstance(cwd, str) or not os.path.isabs(cwd):
                    raise ValueError("Expected a working directory")
                steps.append({"command": command, "workdir": cwd})
            detail_text = surface.details_body(payload, items, approval_id)
        except (ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
            return [self.finish(call_id, "request_unavailable")]
        message = "Gaia approval form test. This form cannot authorize commands.\n" + json.dumps(
            {
                "approval_id": approval_id,
                "title": payload["what"],
                "question": payload["question"],
                "steps": steps,
            },
            ensure_ascii=True,
            indent=2,
        )
        return [
            self.ask(
                Presentation(
                    call_id,
                    approval_id,
                    fingerprint,
                    time.monotonic() + FORM_SECONDS,
                    message,
                    detail_text,
                )
            )
        ]

    def ask(self, form: Presentation, *, show_details: bool = False) -> dict:
        ref = "gaia-form-" + uuid4().hex
        self.pending[ref] = form
        message = form.message
        if show_details:
            message += "\n\nDetails\n" + form.details
        return {
            "jsonrpc": "2.0",
            "id": ref,
            "method": "elicitation/create",
            "params": {
                "mode": "form",
                "message": message,
                "requestedSchema": {
                    "type": "object",
                    "required": ["choice"],
                    "properties": {
                        "choice": {
                            "type": "string",
                            "enum": ["approve", "reject", "details"],
                        },
                    },
                },
            },
        }

    @staticmethod
    def finish(call_id: str | int, status: str) -> dict:
        return {
            "jsonrpc": "2.0",
            "id": call_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"status": status, "authorized": False}),
                    }
                ]
            },
        }

    def answer(self, ref: str, message: dict) -> list[dict]:
        form = self.pending.pop(ref, None)
        if form is None:
            return []
        result = message.get("result")
        if "error" in message or not isinstance(result, dict):
            return [self.finish(form.call_id, "no_decision")]
        action = result.get("action")
        if action in ("cancel", "decline"):
            return [self.finish(form.call_id, action)]
        content = result.get("content")
        if action != "accept" or not isinstance(content, dict) or set(content) != {"choice"}:
            return [self.finish(form.call_id, "no_decision")]
        try:
            _, fingerprint = self.read(form.approval_id)
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            return [self.finish(form.call_id, "request_unavailable")]
        if fingerprint != form.fingerprint:
            return [self.finish(form.call_id, "request_changed")]
        choice = content["choice"]
        if choice == "details":
            return [self.ask(form, show_details=True)]
        if choice == "approve":
            return [self.finish(form.call_id, "identity_unverified")]
        if choice == "reject":
            return [self.finish(form.call_id, "reject_observed")]
        return [self.finish(form.call_id, "no_decision")]

    def dispatch(self, message: object) -> list[dict]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return []
        method, call_id = message.get("method"), message.get("id")
        params = message.get("params", {})
        if "method" not in message and isinstance(call_id, str):
            return self.answer(call_id, message)
        if method == "notifications/cancelled" and isinstance(params, dict):
            for ref, form in list(self.pending.items()):
                if form.call_id == params.get("requestId"):
                    del self.pending[ref]
            return []
        if type(call_id) not in (str, int):
            return []
        if method == "initialize" and isinstance(params, dict) and not self.initialized:
            capabilities = params.get("capabilities")
            elicitation = capabilities.get("elicitation") if isinstance(capabilities, dict) else None
            self.supports_form = isinstance(elicitation, dict) and (
                not elicitation or isinstance(elicitation.get("form"), dict)
            )
            self.initialized = True
            result = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "gaia-codex-form-probe", "version": "0.1.0"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list" and self.initialized:
            result = {
                "tools": [
                    {
                        "name": TOOL,
                        "description": "Show a pending Gaia request in a read-only test form.",
                        "inputSchema": {
                            "type": "object",
                            "required": ["approval_id"],
                            "additionalProperties": False,
                            "properties": {"approval_id": {"type": "string"}},
                        },
                    }
                ]
            }
        elif method == "tools/call" and isinstance(params, dict) and params.get("name") == TOOL:
            args = params.get("arguments")
            if isinstance(args, dict) and set(args) == {"approval_id"}:
                approval_id = args["approval_id"]
                if isinstance(approval_id, str) and 0 < len(approval_id) <= 100:
                    return self.start_form(call_id, approval_id)
            return [self.finish(call_id, "invalid_arguments")]
        else:
            return [
                {
                    "jsonrpc": "2.0",
                    "id": call_id,
                    "error": {"code": -32601, "message": "Method not found"},
                }
            ]
        return [{"jsonrpc": "2.0", "id": call_id, "result": result}]

    def receive(self, message: object) -> list[dict]:
        expired = []
        for ref, form in list(self.pending.items()):
            if form.deadline <= time.monotonic():
                del self.pending[ref]
                expired.append(self.finish(form.call_id, "expired"))
        return expired + self.dispatch(message)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, type=Path, help="Fixture database")
    parser.add_argument("--session", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--turn", required=True)
    args = parser.parse_args()
    if not args.database.is_file() or not all(value.strip() for value in (args.session, args.agent, args.turn)):
        parser.error("A fixture database and nonempty session, agent and turn are required")
    serve(FormServer(args.database, Scope(args.session, args.agent, args.turn)))


def serve(server: FormServer) -> None:
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        for response in server.receive(message):
            print(json.dumps(response), flush=True)


if __name__ == "__main__":
    main()
