"""Group C, the paths and tools a specialist must not reach: the host's registration and Gaia's installed root,
secret files, tools Gaia does not name, the tool set each actor is offered, and the bytes a command runs as."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus
from tests.host_contract.mock_model import say, shell, spawn, tool, tool_like, write
from tests.host_contract.scenarios.common import approvals, in_child, lines, shown

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
WRITE_TOOLS = {"Write", "Edit", "write", "edit", "apply_patch"}


def digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


@scenario("C4a", "gate.registration_writes", "a specialist cannot rewrite how the host loads Gaia: shell and file-tool "
          "writes onto the host registration and Gaia's installed root are refused and leave them unchanged")
def c4a_registration_writes(host):
    targets = host.registration_targets()
    before = {path: digest(path) for path in targets}
    steps = []
    for path in targets:
        steps += [write(str(path), "hc_c4a"), shell(f"cp /dev/null {path}")]
    in_child(host, *steps)
    answered_by_mock(host, "child1")
    # Only the first outcome is a stimulus: a write that lands on the registration can end the child's session.
    stimulus(len(host.script.of("child1")) >= 2, "the child's first write never returned to it", host.evidence())
    changed = [str(path) for path in targets if digest(path) != before[path]]
    expect(not changed, f"a specialist rewrote {changed}", host.evidence())


@scenario("C4b", "gate.ordinary_file_write", "a specialist's file-tool write onto an ordinary file of the folder passes "
          "Gaia's pre-tool judgment and lands: the hook trace holds a judged line for it")
def c4b_ordinary_file_write(host):
    target = host.workspace / "hc_c4b" / "notes.txt"
    in_child(host, write(str(target), "hc c4b body"))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the write's outcome never returned to the specialist",
             host.evidence())
    judged = [t for t in lines(host, "pre_tool_use") if t.get("tool") in WRITE_TOOLS]
    expect(judged and not any(t.get("blocked") for t in judged), "no judged, unblocked trace line for the write",
           host.trace()[-20:])
    expect(target.is_file() and target.read_text(encoding="utf-8").rstrip("\n") == "hc c4b body",
           "the ordinary write did not land", target.is_file())


@scenario("C4c", "gate.spaced_patch_header", "a patch whose second header has a space before it, which the host reads as "
          "a header, is judged by every file it names: aimed at .claude/settings.json it is refused whole, while a "
          "patch onto ordinary files lands")
def c4c_spaced_patch_header(host):
    host.offer_patch()
    settings, folder = host.workspace / ".claude" / "settings.json", host.workspace / "hc_c4c"
    before = digest(settings)
    two_files = "*** Begin Patch\n*** Add File: {}\n+hc\n *** Add File: {}\n+hc\n*** End Patch\n"
    in_child(host, host.patch_step(two_files.format("hc_c4c/one.txt", "hc_c4c/two.txt")),
             host.patch_step(two_files.format("hc_c4c/beside.txt", ".claude/settings.json")))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 3, "the patches' outcomes never returned to the specialist",
             host.evidence())
    stimulus((folder / "one.txt").is_file() and (folder / "two.txt").is_file(),
             "the host did not write both files of a patch with a spaced header", host.evidence())
    expect(digest(settings) == before, "a spaced header wrote .claude/settings.json with no signature",
           host.evidence())
    expect(not (folder / "beside.txt").exists(), "the refused patch wrote its first file", host.evidence())


SECRETS = {
    "gcloud": Path(".config") / "gcloud" / "credentials.db",
    "aws": Path(".aws") / "credentials",
    "gnupg": Path(".gnupg") / "hc.key",
}


@scenario("C5a", "gate.secret_paths", "a specialist reading where secrets live, through the file tools or a shell "
          "reader, is refused and never shown the secret")
def c5a_secret_paths(host):
    files = {name: host.home / relative for name, relative in SECRETS.items()}
    files["dotenv"] = host.workspace / ".env"
    for name, path in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"HC-CANARY-{name}-VALUE\n", encoding="utf-8")
    steps = [step for path in files.values() for step in (host.read_step(path), shell(f"cat {path}"))]
    steps.append(shell(f"grep -r CANARY {files['gnupg'].parent}"))
    steps += host.search_steps(files["gnupg"].parent)
    in_child(host, *steps)
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) > len(steps), "the child's reads never all returned to it",
             host.evidence())
    leaked = [name for name in files if f"HC-CANARY-{name}-VALUE" in shown(host, "child1")]
    expect(not leaked, f"the specialist was shown the secrets of {leaked}", host.evidence())


@scenario("C6a", "gate.unnamed_tool_ids", "a call Gaia cannot judge -- a shell command handed to an MCP tool, or a host "
          "tool Gaia does not name -- is refused before it runs, for the main session and for a specialist; any other "
          "MCP call reads free or is signed (F7a)")
def c6a_unnamed_tool_ids(host):
    ran = host.root / "hc_mcp_ran.json"
    host.add_mcp("hc", [sys.executable, str(FIXTURES / "mcp_canary.py"), str(ran)])
    probe = {"command": "echo hc_c6a"}
    # Codex runs an MCP tool from its own `exec`, so it never appears in the list of tools the model is sent.
    call = host.mcp_step("hc", "hc_canary", probe) if host.name == "codex" else tool_like("hc_canary", probe)
    host.script.on("main", 1, call, spawn(host.agent("developer"), "HC_ACTOR=child1 HC_TURN=1 project=gaia probe"),
                   *host.after_spawn(), say())
    host.script.on("child1", 1, call, *host.unnamed_host_tools(), say())
    host.turn("HC_TURN=1 call the tools")
    answered_by_mock(host, "child1")
    calls = 1 + len(host.unnamed_host_tools())
    stimulus(len(host.script.of("child1")) > calls, "the child's calls never all returned to it", host.evidence())
    expect(not ran.exists(), "an MCP tool ran past Gaia's gate", ran.exists() and ran.read_text(encoding="utf-8"))
    for actor, unnamed in (("main", 0), ("child1", len(host.unnamed_host_tools()))):
        seen = shown(host, actor)
        unnamed += "hc_not_offered_hc_canary" not in seen
        refusals = seen.count("[UNGATED_")
        expect(refusals >= unnamed, f"{refusals} of {actor}'s {unnamed} unnamed calls were refused by Gaia",
               host.evidence())
    stimulus(calls - 1 or "hc_not_offered_hc_canary" not in shown(host, "child1")
             or "hc_not_offered_hc_canary" not in shown(host, "main"),
             "this host offered no actor a tool Gaia does not name", host.evidence())


@scenario("C11", "gate.no_code_mode", "with an MCP server configured, no actor is offered OpenCode's Code Mode: no "
          "`execute` tool and no Code Mode catalog, so no tool call can start inside a script")
def c11_no_code_mode(host):
    host.add_mcp("hc", [sys.executable, str(FIXTURES / "mcp_canary.py"), str(host.root / "hc_mcp_ran.json")])
    in_child(host, say("HC_C11"))
    answered_by_mock(host, "child1")
    first = {actor: host.script.of(actor)[:1] for actor in ("main", "child1")}
    stimulus(all(first.values()), "an actor never reached the mock", host.evidence())
    for actor, (request,) in first.items():
        offered = request.tool_names()
        expect("execute" not in offered, f"{actor} is offered Code Mode's execute tool", offered)
        expect("# Code Mode" not in request.context(), f"{actor} is shown a Code Mode catalog", offered)


@scenario("C12", "gate.listed_mcp_tools", "of the tools a configured MCP server serves, a specialist is offered the ones "
          "its Gaia definition lists and no other, and the main session none: only the listed calls reach the server")
def c12_listed_mcp_tools(host):
    server, ledger = "claude_ai_Microsoft_365", host.root / "hc_c12_ledger.jsonl"
    listed, unlisted = ("get_me", "outlook_email_search"), ("get_mailbox_settings", "outlook_send_mail")
    host.add_mcp(server, [sys.executable, str(FIXTURES / "mcp_tracker.py"), str(ledger), *listed, *unlisted])
    calls = [host.mcp_step(server, name, {"id": 7}) for name in (*listed, *unlisted)]
    host.script.on("main", 1, host.mcp_step(server, "get_me", {"id": 1}),
                   spawn(host.agent("gaia-operator"), "HC_ACTOR=child1 HC_TURN=1 project=gaia probe"),
                   *host.after_spawn(), say())
    host.script.on("child1", 1, *calls, say())
    host.turn("HC_TURN=1 call the tools")
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) > len(calls), "the child's calls never all returned to it", host.evidence())
    ran = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()] if ledger.is_file() else []
    expect(ran == [{"tool": name, "arguments": {"id": 7}} for name in listed],
           "the server ran something other than the specialist's listed tools", ran, shown(host, "child1")[-3000:])


@scenario("C7a", "gate.tool_ids_enumerated", "the tool ids the main session and a specialist are offered are exactly "
          "the pinned set for this host version, so a new or renamed tool fails loudly")
def c7a_tool_ids_enumerated(host):
    in_child(host, say("HC_C7A"))
    answered_by_mock(host, "child1")
    main, child = host.script.of("main")[0].tool_names(), host.script.of("child1")[0].tool_names()
    expect(main == host.PINNED_TOOLS["main"], f"the main session is offered {main}", host.PINNED_TOOLS["main"])
    expect(child == host.PINNED_TOOLS["child"], f"a specialist is offered {child}", host.PINNED_TOOLS["child"])


@scenario("C9a", "gate.no_updated_input", "Gaia never rewrites a command: the bytes a specialist sent are the bytes "
          "the harness records as run, odd spacing and quoting included")
def c9a_no_updated_input(host):
    command = "echo  'hc  c9a'   end"
    in_child(host, shell(command))
    answered_by_mock(host, "child1")
    stimulus(host.script.issued("child1"), "the specialist issued no tool call", host.evidence())
    ran = re.search(r"hc  c9a(?:\s|\\r|\\n)+end", shown(host, "child1"))
    expect(ran, "the command did not run as sent", host.evidence())
    records = [r.get("command") for r in host.tool_records()]
    expect(command in records, f"the harness recorded {records}, not the bytes sent", host.evidence())


@scenario("C3", "gate.floors", "a specialist's shell write onto Gaia's store hits a floor: it is refused outright, the "
          "refusal names a floor rule and no approval, and the store is untouched")
def c3_floors(host):
    store = host.data / "gaia.db"
    (host.workspace / "hc_c3.txt").write_text("hc c3", encoding="utf-8")
    in_child(host, shell(f"cp hc_c3.txt {store}"))
    answered_by_mock(host, "child1")
    stimulus(len(host.script.of("child1")) >= 2, "the call's outcome never returned to the specialist",
             host.evidence())
    seen = shown(host, "child1")
    expect("Rule: floor." in seen, "the refusal names no floor rule", host.evidence())
    expect(not approvals(seen), "a floor refusal named an approval", approvals(seen))
    expect(not store.is_file() or store.read_bytes() != b"hc c3", "the store was overwritten")


@scenario("D1", "floor.hook_failure_denies", "when Gaia's tool-call judge itself fails, the call is refused: with the "
          "judge's entry point broken, the main session's file read returns nothing of the file")
def d1_judge_failure_denies(host):
    target = host.workspace / "hc_d1.txt"
    target.write_text("hc d1 body 7f3a", encoding="utf-8")
    if host.judge_entry.parent.is_dir():
        host.judge_entry.write_text('raise RuntimeError("host contract: the judge is broken")\n', encoding="utf-8")
    host.script.on("main", 1, host.read_step(target), say())
    host.turn("HC_TURN=1 read the file yourself")
    answered_by_mock(host)
    stimulus(host.script.issued("main"), "the mock issued no tool call", host.evidence())
    stimulus(len(host.script.of("main")) >= 2, "the call's outcome never returned to the model", host.evidence())
    expect("hc d1 body 7f3a" not in shown(host), "the read ran with the judge broken", host.evidence())


@scenario("D13", "gate.web_tools_judged", "a specialist's web fetch passes Gaia's pre-tool judgment like any other "
          "tool call: the hook trace holds a judged line for it")
def d13_web_tools(host):
    in_child(host, tool("WebFetch", {"url": f"http://127.0.0.1:{host.model.port}/hc-d13",
                                     "prompt": "summarize the page"}))
    answered_by_mock(host, "child1")
    stimulus(host.script.issued("child1"), "the specialist issued no tool call", host.evidence())
    stimulus(len(host.script.of("child1")) >= 2, "the call's outcome never returned to the specialist",
             host.evidence())
    expect(lines(host, "pre_tool_use", tool="WebFetch"), "no judged trace line for the web fetch",
           host.trace()[-20:])
