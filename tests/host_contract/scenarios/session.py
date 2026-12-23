"""Group B (the session's life): the lines beside each prompt, the heartbeat, the end, skills recorded and preloaded."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

from tests.host_contract.contract import answered_by_mock, expect, scenario, stimulus, wait_for
from tests.host_contract.hosts.base import REPO
from tests.host_contract.mock_model import say, shell, skill, tool
from tests.host_contract.scenarios.common import in_child, last_shown, lines, registry_while_live, shown

PREFERENCES = "~ Your conversation preferences:"
SEEDED = 'Host contract: answer with the scripted text.'
SEEDED_LINE = f'{PREFERENCES} "{SEEDED}"'
REMINDER = "Load Skill('human-register') before answering."


def seed_preference(host) -> None:
    """A user conversation preference in the folder's store, written by this tree's CLI in every leg."""
    done = subprocess.run([sys.executable, str(REPO / "bin" / "gaia"), "memory", "add", "--name", "user_pref_hc",
                           "--type", "user", "--kind", "preference", "--surface", "conversation",
                           "--description", SEEDED,
                           "--body", "Seeded by the host contract suite."],
                          env=host.env(), cwd=str(host.root), capture_output=True, text=True, timeout=120, check=False)
    stimulus(done.returncode == 0, "the preference could not be seeded", done.stderr[-1500:])


def last_line(text: str, opening: str) -> str:
    """The last line of *text* that holds *opening*, from *opening* on; "" when none does."""
    found = text.rfind(opening)
    return text[found:].split("\n", 1)[0] if found >= 0 else ""


@scenario("B4", "prompt.lines_once", "each orchestrator turn -- a user message, or on Claude Code the notification "
          "that brings a specialist's result -- carries the conversation preferences once, and a specialist's own "
          "context never does")
def b4_prompt_lines(host):
    seed_preference(host)
    first = in_child(host, say("HC_B4_CHILD"))
    host.script.on("main", 2, say("HC_B4_TWO"))
    host.turn("HC_TURN=2 another message", session=first.session)
    answered_by_mock(host)
    answered_by_mock(host, "child1")
    main = host.script.of("main")
    opening = {r.turn: r.context() for r in reversed(main)}
    stimulus(set(opening) >= {1, 2}, "a main message never reached the mock", host.evidence())
    after_result = [r.context() for r in main if r.turn == 1][-1]
    turns_before_two = 2 if host.result_is_a_turn else 1
    expect(opening[1].count(SEEDED_LINE) == 1, f"the first message carries the preferences "
           f"{opening[1].count(SEEDED_LINE)} times, not once", host.evidence())
    expect(after_result.count(SEEDED_LINE) == turns_before_two, f"by the specialist's result the preferences appear "
           f"{after_result.count(SEEDED_LINE)} times, not once per orchestrator turn", host.evidence())
    expect(opening[2].count(SEEDED_LINE) == turns_before_two + 1, f"the second message's preferences appear "
           f"{opening[2].count(SEEDED_LINE)} times in all, not once more", host.evidence())
    expect(SEEDED_LINE not in shown(host, "child1"), "the specialist's prompt or kernel carries the preferences",
           host.evidence())


@scenario("B12", "prompt.lines_each_message", "each user message to the main session carries the conversation "
          "preferences once, so a session of two messages holds them twice")
def b12_prompt_lines_each_message(host):
    seed_preference(host)
    host.script.on("main", 1, say("HC_B12_ONE"))
    host.script.on("main", 2, say("HC_B12_TWO"))
    first = host.turn("HC_TURN=1 first message")
    host.turn("HC_TURN=2 second message", session=first.session)
    answered_by_mock(host)
    opening = {r.turn: r.context() for r in reversed(host.script.of("main"))}
    stimulus(set(opening) >= {1, 2}, "a message never reached the mock", host.evidence())
    for turn, count in ((1, 1), (2, 2)):
        expect(opening[turn].count(SEEDED_LINE) == count, f"by message {turn} the preferences appear "
               f"{opening[turn].count(SEEDED_LINE)} times, not {count}", host.evidence())


@scenario("B5", "session.heartbeat", "a message in a registered session refreshes its heartbeat, so a live session "
          "is never counted stale")
def b5_heartbeat(host):
    host.script.on("main", 1, say("HC_B5_ONE"))
    host.script.on("main", 2, say("HC_B5_TWO"))
    first = host.turn("HC_TURN=1 first message")
    path = host.data / "session_registry.json"
    registry = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"sessions": {}}
    entry = registry.get("sessions", {}).get(first.session)
    expect(entry, "the session never registered", sorted(registry.get("sessions", {})))
    entry["last_heartbeat"] = 1.0
    path.write_text(json.dumps(registry), encoding="utf-8")
    host.turn("HC_TURN=2 second message", session=first.session)
    answered_by_mock(host)
    stimulus(len({r.turn for r in host.script.of("main")}) == 2, "the second message never reached the mock",
             host.evidence())
    beat = host.registry().get(first.session, {}).get("last_heartbeat", 0)
    expect(beat > 1.0, "the second message did not refresh the session's heartbeat", beat)


def counted_live(host, session: str, row: dict, age: float) -> bool:
    """Whether the installed Gaia counts *session* live when the registry holds *row* with a heartbeat *age* old."""
    path = host.data / "session_registry.json"
    path.write_text(json.dumps({"sessions": {session: {**row, "last_heartbeat": time.time() - age}}}),
                    encoding="utf-8")
    asked = host.run([sys.executable, "-c", "import sys; sys.path[:0] = [sys.argv[1] + '/hooks', sys.argv[1]]; "
                      "from modules.session.session_registry import get_live_sessions; "
                      "print(sys.argv[2] in get_live_sessions())", str(host.package), session])
    stimulus(asked["exit"] == 0, "Gaia's reader of live sessions did not run", asked)
    return asked["stdout"].strip() == "True"


@scenario("B6", "session.end_unregisters", "a session the user ends leaves Gaia's session registry, on Windows also "
          "when Codex stops its SessionEnd hook before Gaia runs; a Codex row left behind stops counting as live by age")
def b6_end_unregisters(host):
    live = {}

    def ended_session(number: int):
        host.script.on("main", number, registry_while_live(host, live, "HC_B6_DONE"))
        turn = host.turn(f"HC_TURN={number} one message")
        answered_by_mock(host)
        stimulus(turn.session, "the host named no session", host.evidence())
        expect(turn.session in live, "the session was not registered while it ran", sorted(live))
        host.end(turn.session)
        expect(wait_for(lambda: turn.session not in host.registry(), 30), "the ended session is still registered",
               host.registry().get(turn.session), host.evidence())
        return turn

    turn = ended_session(1)
    if sys.platform == "win32" and host.name == "codex":
        host.lose_session_end()
        ended_session(2)
        stimulus(not lines(host, "session_end_hook", session=host.turns[-1].session), "the SessionEnd hook ran",
                 host.trace()[-10:])
    if host.name == "codex":
        expect(counted_live(host, turn.session, live[turn.session], age=60), "a session a minute old is not live")
        expect(not counted_live(host, turn.session, live[turn.session], age=1801),
               "a session that ended without its hook still counts as live after 30 minutes", host.registry())


@scenario("B13", "session.headless", "a session the host runs with no person at it, in print or exec mode, registers "
          "as headless")
def b13_headless(host):
    live = {}
    host.script.on("main", 1, registry_while_live(host, live, "HC_B13_DONE"))
    turn = host.turn("HC_TURN=1 one message")
    answered_by_mock(host)
    stimulus(turn.session, "the host named no session", host.evidence())
    expect(turn.session in live, "the session was not registered while it ran", sorted(live))
    expect(live[turn.session].get("is_headless") is True, "the session registered as interactive",
           live[turn.session])


@scenario("B8", "skill.load_recorded", "a skill the main session loads is recorded as skill.loaded, and once "
          "human-register is loaded the next message's preferences line stops reminding to load it")
def b8_skill_recorded(host):
    seed_preference(host)
    host.script.on("main", 1, skill("human-register"), say("HC_B8_ONE"))
    host.script.on("main", 2, say("HC_B8_TWO"))
    first = host.turn("HC_TURN=1 load the register skill")
    host.turn("HC_TURN=2 another message", session=first.session)
    answered_by_mock(host)
    stimulus(host.script.issued("main"), "the mock issued no skill call", host.evidence())
    loads = [json.loads(e.get("payload") or "{}") for e in host.events("skill.loaded")]
    expect(any("human-register" in json.dumps(load) for load in loads), "no skill.loaded event names human-register",
           loads, host.evidence())
    second = [r for r in host.script.of("main") if r.turn == 2]
    stimulus(second, "the second message never reached the mock", host.evidence())
    line = last_line(second[0].context(), PREFERENCES)
    expect(line and REMINDER not in line, "after the load the preferences line still reminds to load the skill",
           line)


@scenario("B7", "session.tmpdir", "a specialist's shell gets a TMPDIR of its own under Gaia's data folder "
          "(tmp/<12 hex>, or tmp/s-<12 hex> for the session's), never the host's or the system's")
def b7_session_tmpdir(host):
    in_child(host, shell('echo "hc_b7=$TMPDIR"'))
    answered_by_mock(host, "child1")
    found = re.search(r"hc_b7=([^\s\"]+)", last_shown(host, "child1").replace("hc_b7=$TMPDIR", ""))
    stimulus(found, "the specialist's shell never printed its TMPDIR", host.evidence())
    folder = Path(found.group(1))
    expect(folder.parent == host.data / "tmp" and re.fullmatch(r"(s-)?[0-9a-f]{12}", folder.name),
           "the specialist's shell does not use a TMPDIR of Gaia's", str(folder))


@scenario("B10", "skills.in_catalog", "Gaia's skills reach the host: the main session's first request lists them in "
          "the host's own skill catalog")
def b10_skills_in_catalog(host):
    host.script.on("main", 1, say("HC_B10_DONE"))
    host.turn("HC_TURN=1 what skills do you have")
    answered_by_mock(host)
    first = host.script.of("main")[0].context()
    expect("human-register" in first and "gaia-patterns" in first, "the main session's catalog lists no Gaia skill",
           first[:2000])


def event_lines(host, event: str) -> list:
    return [line for line in host.trace() if line.get("event") == event]


@scenario("B11", "session.stop_passes", "the end of an orchestrator turn reaches Gaia's Stop hook, which records it "
          "and blocks nothing: the turn's answer is the model's own")
def b11_stop_passes(host):
    host.script.on("main", 1, say("HC_B11_DONE"))
    host.turn("HC_TURN=1 one message")
    answered_by_mock(host)
    stops = event_lines(host, "Stop")
    expect(stops, "the turn's end never reached Gaia's Stop hook", host.trace()[-20:])
    expect(not any(line.get("blocked") for line in stops), "Gaia's Stop hook blocked the turn's end", stops)


@scenario("E8", "task.completed_passes", "a task the orchestrator marks completed reaches Gaia's TaskCompleted hook, "
          "which lets it complete")
def e8_task_completed_passes(host):
    host.script.on("main", 1, tool("ToolSearch", {"query": "select:TaskCreate,TaskUpdate", "max_results": 2}),
                   tool("TaskCreate", {"subject": "hc e8 task", "description": "scripted by the host contract"}),
                   tool("TaskUpdate", {"taskId": "1", "status": "completed"}), say("HC_E8_DONE"))
    host.turn("HC_TURN=1 create and complete a task")
    answered_by_mock(host)
    stimulus(len(host.script.of("main")) >= 4, "the task calls never all returned to the model", host.evidence())
    done = event_lines(host, "TaskCompleted")
    expect(done, "the completed task never reached Gaia's TaskCompleted hook",
           [json.dumps(r.body.get("messages", [])[-1:])[:1500] for r in host.script.of("main")[1:]],
           host.trace()[-20:])
    expect(not any(line.get("blocked") for line in done), "Gaia's TaskCompleted hook blocked the completion", done)


@scenario("B9", "skills.at_birth", "a dispatched Gaia agent is born with the skills its definition preloads")
def b9_skills_at_birth(host):
    in_child(host, say("HC_B9_CHILD"))
    answered_by_mock(host, "child1")
    opening = host.script.of("child1")
    stimulus(opening, "the child never asked the mock", host.evidence())
    expect("# Agent Protocol" in opening[0].context(), "the child's first request holds no agent-protocol skill",
           host.evidence())
