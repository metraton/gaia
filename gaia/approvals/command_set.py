"""Plan-first COMMAND_SET validation and immutable command fingerprints.

Requests contain Bash invocations that have already been shown to the user.
The runtime accepts an ordered sequence of steps, each a single program or a
pipeline whose highest stage decides its tier, holding at least one exact T3
command; a step that does not classify T3 is kept as an unsigned step of the
same sequence. Chains, protected paths, interactive programs, unquoted
parentheses, permanently blocked commands and gaia writes naming no caller
are rejected before an approval row can be minted: a request the runtime
could only refuse after the user signed is refused here instead.

A signature covers what a signed step executes, not only its bytes: each file
the step runs or reads is sealed by content or by stat identity
(:func:`sealed_files`) and must be unchanged when the item is matched
(:func:`files_unchanged`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Iterable


class CommandSetValidationError(ValueError):
    """Raised when a proposed request-set is not eligible for COMMAND_SET."""


# Separators are read on the unquoted projection, since `python -c "a; b"` is
# one program; substitution runs even inside double quotes, so it is read raw.
_CHAIN = re.compile(r"(?:&&|\|\||;|\n)")
_SUBSTITUTION = re.compile(r"(?:`|\$\()")
_NAME = r"[A-Za-z_][A-Za-z0-9_]*="
_PLAIN_ASSIGNMENT = re.compile(_NAME + r"(?:\$\{?\w+\}?|[^\s$`'\"\\;&|<>()]*)(?=[ \t])")
_BODY = r"\$\(([^$`'\"\\;&|<>()\n]+)\)"
_SUBSTITUTION_ASSIGNMENT = re.compile(_NAME + _BODY + r"(?=[ \t])")
_QUOTED_SUBSTITUTION_ASSIGNMENT = re.compile(_NAME + '"' + _BODY + '"' + r"(?=[ \t])")
_ENV = re.compile(r"env[ \t]+")


def split_assignment_prefix(command: str) -> tuple[list[str], str]:
    """Split the leading ``NAME=value`` words off ``command``, past a bare ``env``: (substitution bodies, remainder).

    A value is a plain word, ``$VAR`` or ``$(body)``, bare or double-quoted, with a body that is one
    simple command; under ``env`` only quoted, since the shell splits it into words there. Anything
    else stops the split and stays in the remainder, where the chain and substitution checks refuse it.
    """
    bodies: list[str] = []
    under_env = _ENV.match(command)
    rest = command[under_env.end():] if under_env else command
    shapes = (_QUOTED_SUBSTITUTION_ASSIGNMENT,) if under_env else (
        _QUOTED_SUBSTITUTION_ASSIGNMENT, _SUBSTITUTION_ASSIGNMENT,
    )
    while True:
        match = next((found for found in (shape.match(rest) for shape in shapes) if found), None)
        if match:
            bodies.append(match.group(1).strip())
        else:
            match = _PLAIN_ASSIGNMENT.match(rest)
            if not match:
                return bodies, rest
        rest = rest[match.end():].lstrip(" \t")
_INTERACTIVE = re.compile(
    r"^(?:sudo\s+)?(?:vim?|nano|emacs|less|more|top|htop|watch|mysql|psql)(?![-\w])"
)
_SSH_VALUE_LETTERS = frozenset("BbcDEeFIiJLlmOoPpQRSWw")
_REQUESTS_TTY = re.compile(r"(?i)^\s*requesttty\s*(?:=|\s)\s*(?:yes|force)\b")
# An interpreter is interactive only when it is left to open its REPL: no
# program argument (script, -c/-e/-p code, -m module) or an explicit -i.
_INTERPRETER = re.compile(r"^(?:python(?:\d+(?:\.\d+)*)?|node)$")
_PROGRAM_FLAGS = frozenset({"-c", "-e", "--eval", "-p", "--print", "-m"})
_REPL_FLAGS = frozenset({"-i", "--interactive"})


def _blank_quoted(command: str) -> str:
    """Return ``command`` with quoted and escaped characters blanked, same length.

    What survives is what the shell itself reads as syntax. Raises
    CommandSetValidationError for a quote left open.
    """
    out: list[str] = []
    quote = None
    escaped = False
    for char in command:
        if escaped:
            out.append(" ")
            escaped = False
        elif char == "\\" and quote != "'":
            out.append(" ")
            escaped = True
        elif quote:
            out.append(char if char == quote else " ")
            if char == quote:
                quote = None
        else:
            if char in "'\"":
                quote = char
            out.append(char)
    if quote or escaped:
        raise CommandSetValidationError("has an unterminated quote or escape")
    return "".join(out)


def pipe_stages(command: str) -> list[str]:
    """Split ``command`` at its unquoted pipes; a command with none is one stage."""
    stages, start = [], 0
    for position, char in enumerate(_blank_quoted(command)):
        if char == "|":
            stages.append(command[start:position].strip())
            start = position + 1
    stages.append(command[start:].strip())
    return stages


def _unquoted_parenthesis_argument(command: str) -> str | None:
    """Name the argument holding an unquoted parenthesis, or None when there is none.

    A value token is named by the flag before it (``--title``), so the reason
    points at the argument the requester wrote rather than a fragment of it.
    """
    projection = _blank_quoted(command)
    spans = [match.span() for match in re.finditer(r"\S+", projection)]
    for index, (start, end) in enumerate(spans):
        if "(" in projection[start:end] or ")" in projection[start:end]:
            token = command[start:end]
            previous = command[slice(*spans[index - 1])] if index else ""
            if previous.startswith("-") and not token.startswith("-"):
                return previous.split("=", 1)[0]
            return token.split("=", 1)[0]
    return None


def _opens_repl(stage: str) -> bool:
    """True when an interpreter stage would start an interactive session."""
    tokens = shlex.split(stage)
    if tokens and tokens[0] == "sudo":
        tokens = tokens[1:]
    if not tokens or not _INTERPRETER.match(Path(tokens[0]).name):
        return False
    for token in tokens[1:]:
        if token in _REPL_FLAGS:
            return True
        if token in _PROGRAM_FLAGS or not token.startswith("-"):
            return False
    return True


def _opens_remote_session(stage: str) -> bool:
    """True when an ssh stage runs no remote command, or asks for a terminal by an option read before that command."""
    tokens = shlex.split(stage)
    if tokens and tokens[0] == "sudo":
        tokens = tokens[1:]
    if not tokens or Path(tokens[0]).name != "ssh":
        return False
    destination, index = None, 1
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            break
        if not token.startswith("-") or token == "-":
            if destination is not None:
                return False
            destination = token
            continue
        for position, letter in enumerate(token[1:], start=1):
            if letter == "t":
                return True
            if letter in _SSH_VALUE_LETTERS:
                value = token[position + 1:]
                if not value and index < len(tokens):
                    value, index = tokens[index], index + 1
                if letter == "o" and _REQUESTS_TTY.match(value):
                    return True
                break
    if destination is None and index < len(tokens):
        index += 1
    return index >= len(tokens)


#: The largest file sealed by its content. Hashing streams, so the bound is not
#: memory: it keeps the hook's match of a signed item fast, and a larger file
#: is sealed by its stat identity instead.
SEALED_FILE_MAX_BYTES = 64 * 1024 * 1024
_SCRIPT_RUNNER = re.compile(
    r"^(?:(?:ba|z|da|k)?sh|python(?:\d+(?:\.\d+)*)?|node|ruby|perl|php)$"
)
_INLINE_PROGRAM_FLAGS = _PROGRAM_FLAGS | {"-"}
#: Flags whose value may be a file or not (``git push -f origin``): a value that
#: is not a file yet is sealed as absent, so creating it later breaks the match.
_MAYBE_FILE_FLAGS = frozenset({"-f", "--file", "--filename", "--values"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_]\w*=")


def _file_operands(stage: str) -> list[tuple[str, bool]]:
    """Name each file ``stage`` runs or reads, with whether it must already exist.

    A file the stage surely runs or reads must exist: an interpreter's script,
    a program given as a path, the value of a ``--<name>-file`` flag and a
    ``< file`` stdin, which the shell fails to open before the program starts.
    A ``-f``-style value may be a file or a word, so it need not.
    """
    tokens = shlex.split(stage)
    while tokens and (tokens[0] == "sudo" or _ASSIGNMENT.match(tokens[0])):
        tokens = tokens[1:]
    if not tokens:
        return []
    operands: list[tuple[str, bool]] = []
    if "/" in tokens[0]:
        operands.append((tokens[0], True))
    elif _SCRIPT_RUNNER.match(tokens[0]):
        for token in tokens[1:]:
            if token in _INLINE_PROGRAM_FLAGS:
                break
            if not token.startswith("-"):
                operands.append((token, True))
                break
    for position, token in enumerate(tokens[1:], start=1):
        name, has_value, value = token.partition("=")
        if not has_value:
            value = tokens[position + 1] if position + 1 < len(tokens) else ""
        if not name.startswith("-") or not value or value == "-":
            continue
        if name.startswith("--") and name.endswith("-file"):
            operands.append((value, True))
        elif name in _MAYBE_FILE_FLAGS and (has_value or not value.startswith("-")):
            operands.append((value, False))
    operands.extend((target, True) for target in _stdin_files(stage))
    return operands


def _stdin_files(stage: str) -> list[str]:
    """The file each unquoted ``< file`` of ``stage`` feeds to stdin; heredocs, here-strings, ``<>``, ``<&`` and ``<(`` name none."""
    projection = _blank_quoted(stage)
    files: list[str] = []
    for position, char in enumerate(projection):
        before, after = projection[position - 1:position], projection[position + 1:position + 2]
        if char == "<" and before != "<" and after not in ("<", ">", "&", "("):
            files.extend(shlex.split(stage[position + 1:])[:1])
    return files


def _content_digest(path: str) -> str:
    """The sha256 of the file at ``path``."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _is_compiled(path: str) -> bool:
    """True for an ELF binary."""
    with open(path, "rb") as handle:
        return handle.read(4) == b"\x7fELF"


def _file_seal(path: str) -> dict:
    """How the file at ``path`` is sealed now: by content, by stat identity, or as absent.

    ``{"path", "sha256"}`` holds the content digest, None when nothing is
    there. An ELF binary and a file past SEALED_FILE_MAX_BYTES are sealed as
    ``{"path", "stat"}``: device, inode, size, mtime_ns and ctime_ns. An ELF
    is an installed program rather than something the requester wrote, so
    what must hold is that it is the same file; ctime cannot be set from user
    space, so a replacement or an in-place rewrite always changes the identity.
    Raises CommandSetValidationError for a directory or other non-regular file.
    """
    if not os.path.lexists(path):
        return {"path": path, "sha256": None}
    if not os.path.isfile(path):
        raise CommandSetValidationError(
            f"reads {path}, which is not a regular file; name the files it holds"
        )
    info = os.stat(path)
    if info.st_size > SEALED_FILE_MAX_BYTES or _is_compiled(path):
        identity = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]
        return {"path": path, "stat": identity}
    return {"path": path, "sha256": _content_digest(path)}


def sealed_files(command: str, cwd: str) -> list[dict]:
    """Seal every file ``command`` runs or reads, resolved from ``cwd`` (:func:`_file_seal`).

    Raises CommandSetValidationError for a required file that does not exist
    yet and for any file :func:`_file_seal` cannot seal.
    """
    seals: dict[str, dict] = {}
    for stage in pipe_stages(command):
        for operand, required in _file_operands(stage):
            path = os.path.normpath(os.path.join(cwd, os.path.expanduser(operand)))
            if path in seals:
                continue
            if required and not os.path.lexists(path):
                raise CommandSetValidationError(
                    f"runs or reads {operand}, which does not exist yet; write it before "
                    "requesting -- the signature seals its content"
                )
            try:
                seals[path] = _file_seal(path)
            except OSError as exc:
                raise CommandSetValidationError(f"cannot read {operand}: {exc.strerror}") from exc
    return list(seals.values())


def _seal_now(path: str) -> dict | None:
    try:
        return _file_seal(path)
    except (CommandSetValidationError, OSError):
        return None


def changed_files(item: dict) -> list[str]:
    """The paths sealed in ``item`` that no longer seal exactly as they did when signed."""
    return [seal["path"] for seal in item.get("files") or () if _seal_now(seal["path"]) != seal]


def files_unchanged(item: dict) -> bool:
    """True when every file sealed in ``item`` still seals exactly as it did when signed."""
    return not changed_files(item)


def reseal_protected_files(item: dict) -> list[str]:
    """Re-seal in place each changed file of ``item`` whose resolved path only a signed call can write; return those paths."""
    _hooks_importable()
    from modules.security.protected_paths import is_protected_hook_path

    resealed: list[str] = []
    for position, seal in enumerate(item.get("files") or ()):
        now = _seal_now(seal["path"])
        if now is None or now == seal or not is_protected_hook_path(os.path.realpath(seal["path"])):
            continue
        item["files"][position] = now
        resealed.append(seal["path"])
    return resealed


def command_fingerprint(command: str) -> str:
    """Return the hard byte fingerprint used at request and execution time."""
    return hashlib.sha256(command.encode("utf-8")).hexdigest()


def request_fingerprint(commands: Iterable[str]) -> str:
    """Return an order-sensitive fingerprint for an exact command sequence."""
    payload = json.dumps(list(commands), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hooks_importable() -> None:
    hooks_dir = str(Path(__file__).resolve().parents[2] / "hooks")
    if hooks_dir not in sys.path:
        sys.path.insert(0, hooks_dir)


def requester_scratch_owner() -> str:
    """The agent id the gate's local-work relief reads for this shell's requester: its sole live Claude Code dispatch row's, else ""."""
    from gaia.agent_identity import PLUGIN_NAMESPACE, dispatch_agent_from_env

    session_id, agent = os.environ.get("CLAUDE_CODE_SESSION_ID"), dispatch_agent_from_env()
    if os.environ.get("GAIA_HOST_SESSION_ID") or not (session_id and agent):
        return ""
    from gaia.store.writer import find_dispatched_row_by_agent_name

    try:
        for name in (agent, f"{PLUGIN_NAMESPACE}:{agent}"):
            row = find_dispatched_row_by_agent_name(session_id, name)
            if row is not None:
                return str(row.get("agent_id") or "")
    except Exception:
        return ""
    return ""


def validate_request_set(
    commands: list[str], *, cwd: str | None = None, cwds: list[str] | None = None,
    scratch_owner: str | None = None, turn: str | None = None,
) -> list[dict]:
    """Validate and normalize a plan-first set without minting or consuming grants.

    ``cwds`` gives each command the directory it will run in, so a relative
    script is read where it will execute; ``cwd`` applies one to all.
    ``scratch_owner`` defaults to :func:`requester_scratch_owner`. ``turn`` is
    the turn that will run the set, the main session when empty or ``main``.
    """
    if not isinstance(commands, list) or len(commands) < 1:
        raise CommandSetValidationError("COMMAND_SET requires at least one command")

    _hooks_importable()
    from gaia.agent_identity import MAIN_SESSION_CALLER
    from gaia.approvals.mcp_text import UnsignableCall, is_call_text, parse_text
    from modules.security.mcp_calls import judge, sealed_verdict as sealed_call_verdict
    from modules.security.blocked_commands import is_blocked_command
    from modules.security.cli_caller_guard import unnamed_write_refusal
    from modules.security.flag_classifiers import (
        OUTCOME_BLOCKED,
        OUTCOME_MUTATIVE,
        classify_by_flags,
    )
    from modules.security.mutative_verbs import detect_mutative_command
    from modules.security.protected_path_guard import check as check_protected
    from modules.security.protected_write_guard import check as check_protected_write
    from modules.security.sensitive_read_guard import check as check_sensitive_read
    from modules.tools.bash_validator import gate_forms, run_time_floor

    if scratch_owner is None:
        scratch_owner = requester_scratch_owner()
    runner = "" if turn in (None, MAIN_SESSION_CALLER) else turn.strip()
    normalized: list[dict] = []
    for index, raw in enumerate(commands):
        if not isinstance(raw, str) or not raw or raw != raw.strip():
            raise CommandSetValidationError(f"command[{index}] must be a non-empty exact string")
        if is_call_text(raw):
            try:
                call = judge(parse_text(raw)[0])
            except UnsignableCall as exc:
                raise CommandSetValidationError(f"command[{index}] {exc}") from exc
            if call.is_free:
                raise CommandSetValidationError(f"command[{index}] only reads, so it runs with no signature")
            normalized.append({"command": raw, "fingerprint": command_fingerprint(raw), "rationale": "",
                               "signed": True, "verdict": sealed_call_verdict(call)})
            continue
        bodies, program = split_assignment_prefix(raw)
        try:
            if _SUBSTITUTION.search(program) or _CHAIN.search(_blank_quoted(program)):
                raise CommandSetValidationError("must be one atomic program or pipeline, not a chain")
            parenthesized = _unquoted_parenthesis_argument(program)
            stages = pipe_stages(program)
            if any(not stage for stage in stages):
                raise CommandSetValidationError("has an empty pipeline stage")
            interactive = any(
                _INTERACTIVE.search(s) or _opens_repl(s) or _opens_remote_session(s) for s in stages
            )
        except (CommandSetValidationError, ValueError) as exc:
            raise CommandSetValidationError(f"command[{index}] {exc}") from exc
        if parenthesized:
            raise CommandSetValidationError(
                f"command[{index}] argument {parenthesized} has unquoted parentheses; "
                "quote its value -- the signed bytes are the bytes that run, "
                "so Gaia never re-quotes them"
            )
        if interactive:
            raise CommandSetValidationError(f"command[{index}] is interactive")
        protected_allowed, _protected_reason = check_protected(raw)
        if not protected_allowed or check_protected_write(raw) is not None:
            raise CommandSetValidationError(f"command[{index}] targets a protected path")
        if any(is_blocked_command(part).is_blocked for part in [raw, *stages]):
            raise CommandSetValidationError(f"command[{index}] is permanently blocked")
        run_form, classified = gate_forms(raw)
        if run_form != raw:
            raise CommandSetValidationError(
                f"command[{index}] must be requested as {run_form!r}: the hook denies nohup and a "
                "trailing &, so request that form -- the signed bytes are the bytes that run"
            )
        stage_cwd = cwds[index] if cwds else cwd
        floor = run_time_floor(raw, stage_cwd)
        if floor is not None:
            raise CommandSetValidationError(
                f"command[{index}] is refused at run time by {floor.rule}: {floor.reason.splitlines()[0]}"
            )
        unnamed = unnamed_write_refusal(raw, runner, stage_cwd)
        if unnamed is not None:
            raise CommandSetValidationError(f"command[{index}] is refused at run time by floor.cli-caller: {unnamed}")
        composition = _require_executable_pipeline(index, raw) if len(stages) > 1 else ""

        for body in bodies:
            body_flag = classify_by_flags(body)
            if (
                not check_sensitive_read(body, stage_cwd)[0]
                or is_blocked_command(body).is_blocked
                or detect_mutative_command(body, cwd=stage_cwd).is_mutative
                or (body_flag is not None and body_flag.outcome in (OUTCOME_BLOCKED, OUTCOME_MUTATIVE))
            ):
                raise CommandSetValidationError(
                    f"command[{index}] assignment substitution $({body}) must be a read-only command"
                )
        try:
            signer = (composition, "MUTATIVE", "", raw) if composition else _signed_by_gate(
                raw, classified, stage_cwd, scratch_owner)
        except CommandSetValidationError as exc:
            raise CommandSetValidationError(f"command[{index}] {exc}") from exc
        item = {"command": raw, "fingerprint": command_fingerprint(raw), "rationale": "",
                "signed": signer is not None}
        if signer is not None:
            verb, category, rule, words = signer
            item["verdict"] = sealed_verdict(words, stage_cwd, verb=verb, category=category, rule=rule)
            try:
                files = sealed_files(program, stage_cwd or os.getcwd())
            except (CommandSetValidationError, ValueError) as exc:
                raise CommandSetValidationError(f"command[{index}] {exc}") from exc
            if files:
                item["files"] = files
        normalized.append(item)
    if not any(item["signed"] for item in normalized):
        raise CommandSetValidationError("COMMAND_SET requires at least one command classified T3")
    return normalized


def sealed_verdict(command: str, cwd: str | None, *, verb: str, category: str, rule: str = "") -> dict:
    """The classifier verdict a signed item is sealed with: its verb, effect rule, resolved target and whether the effect can be undone.

    ``undoable`` is no unless Gaia can show the effect reversible, and no signed effect has such a proof today.
    """
    _hooks_importable()
    from modules.security.targets import resolved_target
    from modules.security.verdict import signing_rule

    return {"verb": verb, "rule": signing_rule(verb, category, command, rule)[0],
            "target": resolved_target(command, cwd=cwd), "undoable": False}


def _signed_by_gate(
    raw: str, classified: str, cwd: str | None, scratch_owner: str,
) -> tuple[str, str, str, str] | None:
    """The (verb, category, rule, words) of the first lane that signs ``raw``, else None; raises for a flag-blocked stage."""
    from modules.security.composition_rules import (
        build_composition_stages,
        fed_unknown_program,
        redirected_into_unknown,
    )
    from modules.security.flag_classifiers import OUTCOME_BLOCKED, OUTCOME_MUTATIVE, classify_by_flags
    from modules.security.mutative_verbs import LocalWorkCaller, local_work_callers
    from modules.security.signing_guards import signing_guard
    from modules.security.verdict import UNKNOWN_SPAN
    from modules.tools.bash_validator import command_verdict
    from modules.tools.stage_decomposer import StageDecomposer

    _, program = split_assignment_prefix(classified)
    assignments = classified[: len(classified) - len(program)]
    stages = [assignments + stage if position == 0 else stage
              for position, stage in enumerate(pipe_stages(program))]
    decomposer = StageDecomposer()
    if len(stages) == 1:
        callers = [LocalWorkCaller(scratch_owner, cwd)]
    else:
        callers = local_work_callers(classified, stages, cwd, scratch_owner)
    guard = signing_guard(raw, cwd, is_subagent=True)
    signer = None if guard is None else (guard.verb, "MUTATIVE", guard.rule, raw)
    if signer is None and (
        redirected_into_unknown(raw)
        or fed_unknown_program(build_composition_stages(decomposer.decompose(classified).stages))
    ):
        signer = ("unknown_sink", "MUTATIVE", UNKNOWN_SPAN, raw)
    for stage, caller, feeder in zip(stages, callers, decomposer.pipe_feeders(classified, stages)):
        flag = classify_by_flags(stage, caller, piped_from=feeder)
        if flag is not None and flag.outcome == OUTCOME_BLOCKED:
            raise CommandSetValidationError("is permanently blocked")
        if signer is not None:
            continue
        verdict = command_verdict(stage, cwd=cwd, caller=caller)
        if verdict.is_mutative:
            signer = (verdict.verb, verdict.category, verdict.rule, stage)
        elif flag is not None and flag.outcome == OUTCOME_MUTATIVE and not flag.command_family.startswith("git_"):
            signer = (flag.matched_pattern or flag.command_family, "MUTATIVE", "", stage)
    return signer


def _require_executable_pipeline(index: int, command: str) -> str:
    """Refuse a pipeline the Bash policy refuses before any grant is consulted; return the composition pattern that escalates it to a signature, else "".

    The Bash policy denies a piped cloud CLI output, a blocked stage
    composition and a secret read ahead of its COMMAND_SET match, so signing
    any of them could only end in a denial.
    """
    from modules.security.composition_rules import (
        CompositionDecision,
        build_composition_stages,
        check_composition,
    )
    from modules.security.sensitive_read_guard import check as check_sensitive_read
    from modules.tools.cloud_pipe_validator import validate_cloud_pipe
    from modules.tools.stage_decomposer import StageDecomposer

    if validate_cloud_pipe(command) is not None:
        raise CommandSetValidationError(
            f"command[{index}] pipes a cloud CLI, which the Bash policy refuses"
        )
    stages = build_composition_stages(StageDecomposer().decompose(command).stages)
    composition = check_composition(stages)
    if composition.decision == CompositionDecision.BLOCK:
        raise CommandSetValidationError(
            f"command[{index}] is a {composition.pattern} pipe composition, "
            "which the Bash policy refuses"
        )
    if not check_sensitive_read(command, None)[0]:
        raise CommandSetValidationError(
            f"command[{index}] reads a secret, which the Bash policy refuses"
        )
    if composition.decision != CompositionDecision.ESCALATE:
        return ""
    return composition.pattern or "composition"
