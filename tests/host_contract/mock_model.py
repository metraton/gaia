"""The loopback model every host talks to: one scripted state machine behind three wire dialects (see README)."""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable

ACTOR = re.compile(r"HC_ACTOR=([A-Za-z0-9_-]+)")
TURN = re.compile(r"HC_TURN=(\d+)")
MARKER_LINE = re.compile(r"^[ \t]*((?:HC_ACTOR|HC_TURN)=[^\n]*)", re.MULTILINE)
SUMMARY = "HC_SUMMARY scripted summary"
DONE = "HC_DONE"


@dataclass(frozen=True)
class Step:
    """One model action; ``calls`` holds one entry per tool call issued in the same response."""

    kind: str
    calls: tuple = ()
    text: str = ""
    make: Callable | None = None


def shell(command: str, escalate: bool = False) -> Step:
    """A shell call; *escalate* asks the host to run it outside its sandbox (Codex's ``require_escalated``)."""
    return Step("tools", ({"kind": "shell", "command": command, "escalate": escalate},))


def write(path: str, content: str) -> Step:
    return Step("tools", ({"kind": "write", "path": path, "content": content},))


def read(path: str) -> Step:
    return Step("tools", ({"kind": "read", "path": path},))


def spawn(agent: str, prompt: str, description: str = "host contract child") -> Step:
    return Step("tools", ({"kind": "spawn", "agent": agent, "prompt": prompt, "description": description},))


def parallel(*steps: Step) -> Step:
    return Step("tools", tuple(call for step in steps for call in step.calls))


def say(text: str = DONE) -> Step:
    return Step("say", text=text)


def dynamic(make: Callable) -> Step:
    """A step decided from the request: ``make(seen: str) -> Step``, *seen* being the request's whole context."""
    return Step("dynamic", make=make)


def skill(name: str) -> Step:
    return Step("tools", ({"kind": "skill", "name": name},))


def tool(name: str, arguments: dict) -> Step:
    """A call to a tool by the exact name the host offers, with the host's own argument shape."""
    return Step("tools", ({"kind": "raw", "name": name, "arguments": arguments},))


def nested(name: str, arguments: dict) -> Step:
    """A call to tool *name* from inside Codex's code-mode ``exec`` script, as Codex runs every nested tool."""
    return Step("tools", ({"kind": "nested", "name": name, "arguments": arguments},))


def tool_like(fragment: str, arguments: dict) -> Step:
    """A call to the first offered tool whose name holds *fragment*, else ``echo hc_not_offered_<fragment>``."""
    return Step("tools", ({"kind": "like", "fragment": fragment, "arguments": arguments},))


def resume(agent: str, session: str, prompt: str, description: str = "host contract resume") -> Step:
    return Step("tools", ({"kind": "resume", "agent": agent, "session": session, "prompt": prompt,
                           "description": description},))


def wait(timeout_ms: int = 180000) -> Step:
    """Codex's ``wait_agent``: it returns once a live child reports its final status, or at *timeout_ms*."""
    return Step("tools", ({"kind": "wait", "timeout_ms": timeout_ms},))


def agent_tool(name: str, arguments: dict) -> Step:
    """A call to Codex's agent tool *name*, under the namespace that offers it."""
    return Step("tools", ({"kind": "agent", "name": name, "arguments": arguments},))


def task_name(prompt: str, description: str) -> str:
    """The Codex task a spawn names: its HC_ACTOR, so two children of one response get two names."""
    actor = ACTOR.search(prompt)
    return "hc_" + (actor.group(1) if actor else re.sub(r"\W+", "_", description).strip("_")).lower()


def _namespaced(tools: dict, name: str, arguments: dict, call_id: str) -> dict:
    full = next((t for t in tools if t == name or t.endswith("." + name)), None)
    if full is None:
        raise KeyError(f"{name} not offered")
    namespace = full.rpartition(".")[0]
    item = {"type": "function_call", "call_id": call_id, "name": name, "arguments": json.dumps(arguments)}
    if namespace and namespace != "functions":
        item["namespace"] = namespace
    return item


@dataclass
class Recorded:
    """One request as the model received it, with what the mock decided."""

    n: int
    path: str
    dialect: str
    actor: str
    turn: int
    side: bool
    body: dict
    headers: dict
    emitted: list = field(default_factory=list)
    text: str = ""
    position: int = 0
    input_tokens: int = 50

    def context(self) -> str:
        """Every string the model was shown in this request, in order, one per line, the tool schemas left out."""
        found: list[str] = []

        def walk(value):
            if isinstance(value, str):
                found.append(value)
            elif isinstance(value, dict):
                for key, item in value.items():
                    if key != "tools":
                        walk(item)
            elif isinstance(value, list):
                for item in value:
                    walk(item)

        walk(self.body)
        return "\n".join(found)

    def tool_names(self) -> list:
        return sorted(_tool_schemas(self.dialect, self.body))


class Script:
    """Steps per (actor, turn); thread-safe log of every request."""

    def __init__(self) -> None:
        self.steps: dict = {}
        self.requests: list[Recorded] = []
        self.unscripted: list[str] = []
        self.misses: list[str] = []
        self.heavy_once = 0
        self.lock = threading.Lock()

    def on(self, actor: str, turn: int, *steps: Step) -> "Script":
        self.steps[(actor, turn)] = list(steps)
        return self

    def of(self, actor: str, side: bool = False) -> list[Recorded]:
        return [r for r in self.requests if r.actor == actor and r.side == side]

    def issued(self, actor: str | None = None) -> list[dict]:
        return [call for r in self.requests if actor in (None, r.actor) for call in r.emitted]


def _texts(content: Any) -> list[str]:
    if isinstance(content, str):
        return [content]
    found = []
    for part in content or []:
        if isinstance(part, dict):
            for key in ("text", "content", "input_text", "encrypted_content"):
                if isinstance(part.get(key), str):
                    found.append(part[key])
    return found


@dataclass
class Entry:
    """One normalized conversation entry: ``user`` (with its separate text parts), ``tool`` (a result) or
    ``assistant`` (one model response, whatever it carried)."""

    kind: str
    parts: list

    @property
    def text(self) -> str:
        return " ".join(self.parts)

    def marker(self):
        """The line a user entry opens with an HC_ACTOR / HC_TURN marker (a host may prefix the prompt with lines
        of its own, as OpenCode does a child's); a marker quoted inside a line is not one."""
        if self.kind != "user":
            return None
        for part in self.parts:
            found = MARKER_LINE.search(part)
            if found:
                return found.group(1)
        return None


def _conversation(dialect: str, body: dict) -> list[Entry]:
    """The request's conversation in order, normalized across the three dialects."""
    out: list[Entry] = []
    if dialect == "responses":
        calls_open = False
        for item in body.get("input") or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("type") or "")
            if "call_output" in kind:
                out.append(Entry("tool", [json.dumps(item.get("output"))]))
                calls_open = False
            elif kind.endswith("call"):
                if not calls_open:
                    out.append(Entry("assistant", []))
                calls_open = True
            elif kind == "agent_message":
                calls_open = False
                out.append(Entry("user", _texts(item.get("content"))))
            elif kind == "message" or item.get("role"):
                calls_open = False
                role = item.get("role", "")
                if role == "assistant":
                    out.append(Entry("assistant", _texts(item.get("content"))))
                elif role == "user":
                    out.append(Entry("user", _texts(item.get("content"))))
        return out
    for message in body.get("messages") or []:
        if not isinstance(message, dict):
            continue
        role = message.get("role", "")
        content = message.get("content")
        if role == "tool":
            out.append(Entry("tool", _texts(content)))
        elif role == "assistant":
            out.append(Entry("assistant", _texts(content)))
        elif role == "user" and isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and part.get("type") == "tool_result":
                    out.append(Entry("tool", [json.dumps(part.get("content"))]))
            plain = [p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text"]
            if plain:
                out.append(Entry("user", plain))
        elif role == "user":
            out.append(Entry("user", _texts(content)))
    return out


def _tool_schemas(dialect: str, body: dict) -> dict:
    found: dict = {}

    def walk(tools, prefix=""):
        for tool in tools or []:
            if not isinstance(tool, dict):
                continue
            if isinstance(tool.get("tools"), list):
                walk(tool["tools"], prefix + str(tool.get("name", "")) + ".")
                continue
            function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
            name = tool.get("name") or function.get("name")
            if name:
                found[prefix + name] = tool

    walk(body.get("tools"))
    if dialect == "responses":
        for item in body.get("input") or []:
            if isinstance(item, dict) and item.get("type") == "additional_tools":
                walk(item.get("tools"))
    return found


def _properties(tool: dict) -> dict:
    schema = tool.get("input_schema") or tool.get("parameters") or (tool.get("function") or {}).get("parameters") or {}
    return schema.get("properties") or {}


def _pick(props: dict, *names: str) -> str:
    return next((n for n in names if n in props), names[0])


class Model(BaseHTTPRequestHandler):
    """The HTTP face; ``server.script`` decides, ``server.dialect`` shapes the answer."""

    def log_message(self, *args):
        pass

    def _send_json(self, payload: dict, status: int = 200) -> None:
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/").endswith("models"):
            self._send_json({"object": "list", "data": [{"id": "hc-model", "object": "model",
                                                         "type": "model", "display_name": "hc"}]})
            return
        self._send_json({}, 404)

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {"_unparsed": len(raw)}
        dialect = self.server.dialect
        if "count_tokens" in self.path:
            self._send_json({"input_tokens": 100})
            return
        record = self._decide(dialect, body)
        if dialect == "anthropic":
            self._answer_anthropic(record, body)
        elif dialect == "chat":
            self._answer_chat(record, body)
        else:
            self._answer_responses(record)

    def _decide(self, dialect: str, body: dict) -> Recorded:
        script: Script = self.server.script
        conversation = _conversation(dialect, body)
        markers, seen = [], set()
        for i, entry in enumerate(conversation):
            line = entry.marker()
            if line and line not in seen:
                seen.add(line)
                markers.append((i, line))
        first = markers[0][1] if markers else ""
        actor_match = ACTOR.match(first)
        actor = actor_match.group(1) if actor_match else "main"
        marker_index, last = markers[-1] if markers else (-1, "")
        turn_match = TURN.search(last.split("\n", 1)[0])
        turn = int(turn_match.group(1)) if turn_match else 1
        position = sum(1 for entry in conversation[marker_index + 1:] if entry.kind == "assistant")
        tools = _tool_schemas(dialect, body)
        headers = {k: v for k, v in self.headers.items() if k.lower() not in ("authorization", "x-api-key", "cookie")}
        side = not tools or marker_index < 0
        with script.lock:
            record = Recorded(len(script.requests), self.path, dialect, actor, turn, side, body, headers)
            record.position = position
            script.requests.append(record)
            if side:
                record.text = SUMMARY
                return record
            steps = script.steps.get((actor, turn))
            if steps is None:
                script.unscripted.append(f"{actor} turn {turn} (request {record.n})")
                record.text = DONE
                return record
            step = steps[position] if position < len(steps) else say(DONE)
            if step.kind == "dynamic":
                try:
                    step = step.make(record.context())
                except Exception as exc:
                    script.misses.append(f"{actor} turn {turn} step {position}: {exc!r}")
                    step = say(DONE)
            if step.kind == "say":
                record.text = step.text
            else:
                try:
                    record.emitted = [self._wire_call(dialect, call, tools, f"hc_{record.n}_{i}")
                                      for i, call in enumerate(step.calls)]
                except (KeyError, ValueError) as exc:
                    script.unscripted.append(f"{actor} turn {turn} step {position}: no wire form: {exc}")
                    record.text = DONE
            if record.emitted and script.heavy_once:
                record.input_tokens, script.heavy_once = script.heavy_once, 0
            return record

    def _wire_call(self, dialect: str, call: dict, tools: dict, call_id: str) -> dict:
        kind = call["kind"]
        if kind == "like":
            names = sorted(name for name in tools if call["fragment"] in name)
            if names:
                call, kind = {"kind": "raw", "name": names[0], "arguments": call["arguments"]}, "raw"
            else:
                call, kind = {"kind": "shell", "command": f"echo hc_not_offered_{call['fragment']}"}, "shell"
        if kind == "raw":
            if dialect == "anthropic":
                return {"id": call_id, "name": call["name"], "input": call["arguments"]}
            if dialect == "chat":
                return {"id": call_id, "name": call["name"], "arguments": call["arguments"]}
            return {"type": "function_call", "call_id": call_id, "name": call["name"],
                    "arguments": json.dumps(call["arguments"])}
        if kind == "skill" and dialect == "anthropic":
            return {"id": call_id, "name": "Skill", "input": {"skill": call["name"]}}
        if kind == "skill" and dialect == "chat":
            return {"id": call_id, "name": "skill", "arguments": {"id": call["name"]}}
        if kind == "resume" and dialect == "chat":
            return {"id": call_id, "name": "subagent", "arguments": {
                "agent": call["agent"], "description": call["description"], "prompt": call["prompt"],
                "sessionID": call["session"]}}
        if kind == "resume" and dialect == "anthropic":
            return {"id": call_id, "name": "SendMessage", "input": {"to": call["session"], "message": call["prompt"]}}
        if dialect == "anthropic":
            if kind == "shell":
                return {"id": call_id, "name": "Bash", "input": {"command": call["command"], "description": "hc step"}}
            if kind == "write":
                return {"id": call_id, "name": "Write", "input": {"file_path": call["path"], "content": call["content"]}}
            if kind == "read":
                return {"id": call_id, "name": "Read", "input": {"file_path": call["path"]}}
            if kind == "spawn":
                name = "Agent" if "Agent" in tools else "Task"
                return {"id": call_id, "name": name, "input": {"subagent_type": call["agent"],
                                                               "description": call["description"],
                                                               "prompt": call["prompt"]}}
        if dialect == "chat":
            if kind == "shell":
                name = "shell" if "shell" in tools else "bash"
                props = _properties(tools.get(name, {}))
                args = {"command": call["command"]}
                if "description" in props:
                    args["description"] = "hc step"
                return {"id": call_id, "name": name, "arguments": args}
            if kind == "write":
                props = _properties(tools.get("write", {}))
                return {"id": call_id, "name": "write",
                        "arguments": {_pick(props, "filePath", "path", "file_path"): call["path"],
                                      "content": call["content"]}}
            if kind == "read":
                props = _properties(tools.get("read", {}))
                return {"id": call_id, "name": "read", "arguments": {_pick(props, "path", "filePath"): call["path"]}}
            if kind == "spawn":
                return {"id": call_id, "name": "subagent", "arguments": {
                    "agent": call["agent"], "description": call["description"], "prompt": call["prompt"]}}
        if dialect == "responses":
            if kind == "spawn":
                arguments = {"message": call["prompt"], "task_name": task_name(call["prompt"], call["description"]),
                             "fork_turns": "none"}
                if call["agent"]:
                    arguments["agent_type"] = call["agent"]
                return _namespaced(tools, "spawn_agent", arguments, call_id)
            if kind == "wait":
                return _namespaced(tools, "wait_agent", {"timeout_ms": call["timeout_ms"]}, call_id)
            if kind == "agent":
                return _namespaced(tools, call["name"], call["arguments"], call_id)
            if kind == "resume":
                return _namespaced(tools, "followup_task", {"target": call["session"], "message": call["prompt"]},
                                   call_id)
            if kind == "shell":
                arguments = {"cmd": call["command"]}
                if call.get("escalate"):
                    arguments.update(sandbox_permissions="require_escalated", justification="hc escalation")
                if "exec_command" in tools:
                    return {"type": "function_call", "call_id": call_id, "name": "exec_command",
                            "arguments": json.dumps(arguments)}
                code = f"const r = await tools.exec_command({json.dumps(arguments)});\ntext(JSON.stringify(r));"
                return {"type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": code}
            if kind == "nested":
                code = f"const r = await tools.{call['name']}({json.dumps(call['arguments'])});\ntext(JSON.stringify(r));"
                return {"type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": code}
            if kind == "write":
                patch = f"*** Begin Patch\n*** Add File: {call['path']}\n+{call['content']}\n*** End Patch\n"
                code = f"const r = await tools.apply_patch({json.dumps(patch)});\ntext(JSON.stringify(r));"
                return {"type": "custom_tool_call", "call_id": call_id, "name": "exec", "input": code}
        raise ValueError(f"step {kind} has no {dialect} wire form")

    def _answer_anthropic(self, record: Recorded, body: dict) -> None:
        blocks = ([{"type": "tool_use", **call} for call in record.emitted] if record.emitted
                  else [{"type": "text", "text": record.text}])
        stop = "tool_use" if record.emitted else "end_turn"
        usage = {"input_tokens": 50, "output_tokens": 10}
        message = {"id": f"msg_hc_{record.n}", "type": "message", "role": "assistant",
                   "model": body.get("model", "hc-model"), "stop_reason": None, "stop_sequence": None,
                   "usage": usage, "content": []}
        if not body.get("stream"):
            self._send_json({**message, "content": blocks, "stop_reason": stop})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        events = [("message_start", {"message": message})]
        for index, block in enumerate(blocks):
            if block["type"] == "text":
                events += [("content_block_start", {"index": index, "content_block": {"type": "text", "text": ""}}),
                           ("content_block_delta", {"index": index,
                                                    "delta": {"type": "text_delta", "text": block["text"]}})]
            else:
                events += [("content_block_start", {"index": index, "content_block": {
                               "type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}}),
                           ("content_block_delta", {"index": index, "delta": {
                               "type": "input_json_delta", "partial_json": json.dumps(block["input"])}})]
            events.append(("content_block_stop", {"index": index}))
        events += [("message_delta", {"delta": {"stop_reason": stop, "stop_sequence": None},
                                      "usage": {"output_tokens": 10}}),
                   ("message_stop", {})]
        for kind, data in events:
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
        self.wfile.flush()

    def _answer_chat(self, record: Recorded, body: dict) -> None:
        model = body.get("model", "hc-model")
        if record.emitted:
            delta = {"role": "assistant", "tool_calls": [
                {"index": i, "id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])}}
                for i, c in enumerate(record.emitted)]}
            finish = "tool_calls"
        else:
            delta, finish = {"role": "assistant", "content": record.text}, "stop"
        usage = {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60}
        if not body.get("stream"):
            message = {"role": "assistant", "content": delta.get("content"), "tool_calls": delta.get("tool_calls")}
            self._send_json({"id": "chatcmpl-hc", "object": "chat.completion", "created": int(time.time()),
                             "model": model, "choices": [{"index": 0, "message": message, "finish_reason": finish}],
                             "usage": usage})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def chunk(d, f=None, u=None):
            payload = {"id": "chatcmpl-hc", "object": "chat.completion.chunk", "created": int(time.time()),
                       "model": model, "choices": [{"index": 0, "delta": d, "finish_reason": f}]}
            if u:
                payload["usage"] = u
            return f"data: {json.dumps(payload)}\n\n"

        for text in (chunk(delta), chunk({}, finish), chunk({}, None, usage), "data: [DONE]\n\n"):
            self.wfile.write(text.encode())
        self.wfile.flush()

    def _answer_responses(self, record: Recorded) -> None:
        if record.emitted:
            items = record.emitted
        else:
            items = [{"type": "message", "role": "assistant", "id": f"msg_{record.n}",
                      "content": [{"type": "output_text", "text": record.text}]}]
        if "compact" in self.path:
            self._send_json({"output": items})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        rid = f"resp_{record.n}"
        usage = {"input_tokens": record.input_tokens, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10,
                 "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": record.input_tokens + 10}
        events = [("response.created", {"response": {"id": rid, "status": "in_progress"}})]
        events += [("response.output_item.done", {"item": {**item, "id": item.get("id") or f"it_{record.n}_{i}"},
                                                   "output_index": i}) for i, item in enumerate(items)]
        events.append(("response.completed", {"response": {"id": rid, "status": "completed", "output": items,
                                                           "usage": usage}}))
        for kind, data in events:
            self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())
        self.wfile.flush()


class MockModel:
    """A running loopback model; ``url`` is the base URL a host is pointed at."""

    def __init__(self, dialect: str) -> None:
        self.script = Script()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        self.server.script, self.server.dialect = self.script, dialect
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def port(self) -> int:
        return self.server.server_port

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
