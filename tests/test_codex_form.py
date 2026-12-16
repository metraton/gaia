import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex.form import FORM_SECONDS, TOOL, FormServer, Scope
from gaia.approvals import chain, core, store

ROOT = Path(__file__).resolve().parents[1]
SCOPE = Scope("test-session", "test-agent", "test-turn")


def rpc(message_id, method=None, **fields):
    packet = {"jsonrpc": "2.0", "id": message_id, **fields}
    if method:
        packet["method"] = method
    return packet


def result(packet):
    return json.loads(packet["result"]["content"][0]["text"])


def answer(form, choice):
    return rpc(form["id"], result={"action": "accept", "content": {"choice": choice}})


class FormTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.database = self.folder / "fixture.db"
        with closing(sqlite3.connect(self.database)) as con, con:
            con.executescript((ROOT / "gaia/store/schema.sql").read_text(encoding="utf-8"))
        self.first = self.seal("Write-Output 'Gaia form test A'")
        self.second = self.seal("Write-Output 'Gaia form test B'")
        self.server = FormServer(self.database, SCOPE)
        self.init = rpc(0, "initialize", params={"capabilities": {"elicitation": {"form": {}}}})
        self.server.receive(self.init)

    def seal(self, command, scope=SCOPE):
        payload = core.seal_request(
            "command",
            [{"command": command, "cwd": str(self.folder)}],
            what="Test form",
            question="Show this test request?",
            operation="fixture",
            session_id=scope.session_id,
            agent_id=scope.agent_id,
            turn=scope.turn,
        )
        with closing(sqlite3.connect(self.database)) as con, con:
            return store.insert_requested(
                payload,
                con=con,
                session_id=scope.session_id,
                agent_id=scope.agent_id,
            )

    def call(self, call_id, approval_id, **extra):
        return rpc(
            call_id,
            "tools/call",
            params={
                "name": TOOL,
                "arguments": {"approval_id": approval_id, **extra},
            },
        )

    def show(self, call_id, approval_id):
        return self.server.receive(self.call(call_id, approval_id))[0]

    def test_stdio_can_list_and_open_a_form(self):
        args = [
            sys.executable,
            "-m",
            "codex.form",
            "--database",
            str(self.database),
            "--session",
            SCOPE.session_id,
            "--agent",
            SCOPE.agent_id,
            "--turn",
            SCOPE.turn,
        ]
        packets = [self.init, rpc(1, "tools/list"), self.call(2, self.first)]
        process = subprocess.run(
            args,
            cwd=ROOT,
            input="".join(json.dumps(p) + "\n" for p in packets),
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
        )
        init, tools, form = map(json.loads, process.stdout.splitlines())
        self.assertEqual(init["result"]["capabilities"], {"tools": {}})
        self.assertEqual(tools["result"]["tools"][0]["name"], TOOL)
        self.assertEqual(form["method"], "elicitation/create")
        self.assertIn("Gaia form test A", form["params"]["message"])
        self.assertIn(json.dumps(str(self.folder)), form["params"]["message"])

    def test_reverse_responses_and_replay_leave_store_pending(self):
        first, second = self.show(1, self.first), self.show(2, self.second)
        before = self.database.read_bytes()
        for form, call_id in [(second, 2), (first, 1)]:
            (response,) = self.server.receive(answer(form, "approve"))
            self.assertEqual(response["id"], call_id)
            self.assertEqual(
                result(response),
                {
                    "status": "identity_unverified",
                    "authorized": False,
                },
            )
            self.assertEqual(self.server.receive(answer(form, "approve")), [])
        self.assertEqual(self.database.read_bytes(), before)

    def test_forged_fields_and_foreign_scope_fail(self):
        (forged,) = self.server.receive(self.call(1, self.first, choice="approve"))
        self.assertEqual(result(forged)["status"], "invalid_arguments")
        for scope in (
            Scope("other-session", SCOPE.agent_id, SCOPE.turn),
            Scope(SCOPE.session_id, "other-agent", SCOPE.turn),
            Scope(SCOPE.session_id, SCOPE.agent_id, "other-turn"),
        ):
            with self.subTest(scope=scope):
                foreign = self.seal("Write-Output 'foreign'", scope)
                self.assertEqual(result(self.show(2, foreign))["status"], "request_unavailable")

    def test_details_cancel_decline_and_incomplete_answers(self):
        form = self.show(1, self.first)
        (details,) = self.server.receive(answer(form, "details"))
        self.assertNotEqual(details["id"], form["id"])
        self.assertIn("Gaia form test A", details["params"]["message"])
        self.assertIn("How to undo", details["params"]["message"])
        self.assertEqual(self.server.receive(answer(form, "approve")), [])
        for call_id, action in enumerate(("cancel", "decline", "accept"), 1):
            form = details if call_id == 1 else self.show(call_id, self.first)
            (response,) = self.server.receive(rpc(form["id"], result={"action": action}))
            self.assertFalse(result(response)["authorized"])

    def test_changed_request_is_blocked_even_with_new_fingerprint(self):
        for field, value in (("command", "Write-Output 'changed'"), ("cwd", str(ROOT))):
            with self.subTest(field=field):
                form = self.show(1, self.first)
                with closing(sqlite3.connect(self.database)) as con, con:
                    row = store.get_by_id(self.first, con)
                    payload = json.loads(row["payload_json"])
                    payload["items"][0][field] = value
                    con.execute(
                        "UPDATE approvals SET payload_json = ?, fingerprint = ? WHERE id = ?",
                        (json.dumps(payload), chain.fingerprint_payload(payload), self.first),
                    )
                (response,) = self.server.receive(answer(form, "approve"))
                self.assertEqual(result(response)["status"], "request_changed")

    def test_expired_and_cancelled_forms_ignore_late_answers(self):
        with patch("codex.form.time.monotonic", return_value=1):
            form = self.show(1, self.first)
        with patch("codex.form.time.monotonic", return_value=FORM_SECONDS + 1):
            (response,) = self.server.receive(answer(form, "approve"))
        self.assertEqual(result(response)["status"], "expired")
        form = self.show(2, self.first)
        self.server.receive(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": 2},
            }
        )
        self.assertEqual(self.server.receive(answer(form, "approve")), [])

    def test_client_without_form_support_cannot_open_a_form(self):
        server = FormServer(self.database, SCOPE)
        server.receive(rpc(0, "initialize", params={"capabilities": {"elicitation": {"url": {}}}}))
        (response,) = server.receive(self.call(1, self.first))
        self.assertEqual(result(response)["status"], "form_unavailable")


if __name__ == "__main__":
    unittest.main()
