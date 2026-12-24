"""What a signature will do, one line per effect class and object, most severe first, from each step's sealed verdict and argv."""

from __future__ import annotations

import posixpath
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from gaia.approvals.core import ensure_hooks_importable, is_signed
from gaia.approvals.mcp_text import is_call_text, split_name

DELETE, PUBLISH, CHANGE, CREATE, LOCAL_DELETE, LOCAL_CREATE, LOCAL = range(7)
SYMBOLS = {DELETE: "✖", PUBLISH: "↑", CHANGE: "⚠", CREATE: "+", LOCAL_DELETE: "✖", LOCAL_CREATE: "+", LOCAL: "·"}
WHERE_MAX = 48
PATTERN_MAX = 40
NAMES_SHOWN = 3
# Seven effect lines under surface._request_text's five header lines keep the first screen at twelve.
LINES_SHOWN = 7
IN_PREVIEW = "in the Approve preview"
COUNT_UNKNOWN = "count unknown"

_DELETE_PROGRAMS = frozenset({"rm", "rmdir", "unlink", "shred", "srm"})
_CREATE_PROGRAMS = frozenset({"mkdir", "touch"})
_PATH_PROGRAMS = _DELETE_PROGRAMS | _CREATE_PROGRAMS | {"find"}
_MOVE_PROGRAMS = {"mv": "Moves", "cp": "Copies", "rsync": "Copies", "ln": "Links"}
_FOLDER_PROGRAMS = frozenset({"rmdir", "mkdir"})
_FILE_ONLY_PROGRAMS = frozenset({"touch", "unlink", "shred", "srm"})
_SEND_VERBS = frozenset({"send", "reply", "post", "comment", "submit"})
_FILE_NAME = re.compile(r"[\w-]\.[A-Za-z][A-Za-z0-9]{0,7}$")
_GLOB = re.compile(r"[*?[]")
_CHAIN = re.compile(r"--consent-chain[= ](v\d+)\.\.(v\d+)")
_PROTECTED_BRANCHES = frozenset({"main", "master"})
_UNKNOWN_TARGETS = ("none", "could not be determined")

_NODE_MANAGERS = frozenset({"npm", "pnpm", "yarn", "bun"})
_PYTHON_MANAGERS = frozenset({"pip", "pip3", "uv", "poetry"})
_INSTALL_ACTIONS = frozenset({"install", "i", "add", "ci", "it", "install-test", "sync"})
_UNINSTALL_ACTIONS = frozenset({"uninstall", "remove", "rm", "un", "r"})
_UPDATE_ACTIONS = frozenset({"update", "upgrade", "up"})
_PACKAGE_VALUE_OPTIONS = frozenset({
    "--prefix", "-C", "--dir", "--cwd", "--directory", "--registry", "--tag", "--filter",
    "-r", "--requirement", "-c", "--constraint", "-i", "--index-url", "--target", "--python",
})
_GIT_VALUE_OPTIONS = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"})
_FIND_ACTIONS = frozenset({"-delete", "-print", "-print0", "-depth", "-prune", "-quit", "-ls"})
_FIND_EXEC = frozenset({"-exec", "-execdir", "-ok", "-okdir"})
_FORGE_PROGRAMS = frozenset({"gh", "glab", "tea"})
_FORGE_REQUEST_VERBS = {
    "merge": (PUBLISH, "Merges"), "close": (CHANGE, "Closes"), "reopen": (CHANGE, "Reopens"),
    "comment": (PUBLISH, "Comments on"), "review": (PUBLISH, "Reviews"), "ready": (CHANGE, "Marks ready"),
    "delete": (DELETE, "Deletes"), "lock": (CHANGE, "Locks"),
}


@dataclass
class _Effect:
    """One step's effect: its class, the verb it shows and what it lands on."""

    rank: int
    verb: str
    note: str = ""
    noun: str = ""
    operands: list[str] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    patterns: list[str] = field(default_factory=list)
    where: str = ""
    detail: str = ""
    commands: int = 1

    def key(self) -> tuple:
        if self.operands:
            return (self.rank, self.verb, self.note, self.detail, "paths")
        kind = "patterns" if self.patterns else "names" if self.names else "phrase"
        return (self.rank, self.verb, self.note, self.detail, kind, self.noun, self.where)


def _words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    while words and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0]):
        words = words[1:]
    return words


def _program(words: Sequence[str]) -> str:
    return posixpath.basename(words[0]) if words else ""


def _home_relative(path: str) -> str:
    home = str(Path.home())
    if home != "/" and (path == home or path.startswith(home + "/")):
        return "~" + path[len(home):]
    return path


def _elided(where: str, limit: int = WHERE_MAX) -> str:
    if len(where) <= limit:
        return where
    parts = where.split("/")
    if len(parts) > 4:
        head = "/".join([*parts[:3], "…", ""])
        if len(head) + len(parts[-1]) <= limit:
            return head + parts[-1]
        if limit - len(head) > 10:
            return head + parts[-1][:limit - len(head) - 1] + "…"
    half = (limit - 1) // 2
    return f"{where[:half]}…{where[-half:]}"


def _absolute(operand: str, cwd: Optional[str]) -> str:
    if operand.startswith("~"):
        operand = str(Path.home()) + operand[1:]
    if not operand.startswith("/") and cwd:
        operand = posixpath.join(cwd, operand)
    return posixpath.normpath(operand)


def _shown_path(path: str) -> str:
    return _elided(_home_relative(path))


def _operands(words: Sequence[str]) -> list[str]:
    operands, ended = [], False
    for word in words[1:]:
        if not ended and word == "--":
            ended = True
        elif ended or not word.startswith("-"):
            operands.append(word)
    return operands


def _parsed(args: Sequence[str], value_options: frozenset = frozenset()) -> tuple[set[str], list[str]]:
    flags: set[str] = set()
    positionals: list[str] = []
    index = 0
    while index < len(args):
        word = args[index]
        if word == "--":
            positionals += args[index + 1:]
            break
        if word.startswith("--"):
            name = word.split("=", 1)[0]
            flags.add(name)
            if name in value_options and "=" not in word:
                index += 1
        elif word.startswith("-") and len(word) > 1:
            flags.update(f"-{letter}" for letter in word[1:])
            if f"-{word[-1]}" in value_options:
                index += 1
        else:
            positionals.append(word)
        index += 1
    return flags, positionals


def _option(words: Sequence[str], *names: str) -> str:
    for index, word in enumerate(words):
        if word in names and index + 1 < len(words):
            return words[index + 1]
        for name in names:
            if name.startswith("--") and word.startswith(name + "="):
                return word[len(name) + 1:]
    return ""


def _recursive(words: Sequence[str]) -> bool:
    return any(
        word == "--recursive" or re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", word) is not None
        for word in words[1:]
    )


def _noun(program: str, operand: str, recursive: bool) -> str:
    if program in _FOLDER_PROGRAMS:
        return "folder"
    if program in _FILE_ONLY_PROGRAMS or _FILE_NAME.search(operand):
        return "file"
    return "folder" if recursive else "file"


def _plural(noun: str, count: int) -> str:
    if count == 1:
        return noun
    return noun + ("es" if noun.endswith(("sh", "ch", "s", "x")) else "s")


def _split_glob(path: str) -> tuple[str, str]:
    parts = path.split("/")
    first = next(index for index, part in enumerate(parts) if _GLOB.search(part))
    return "/".join(parts[:first]) or "/", _elided("/".join(parts[first:]), PATTERN_MAX)


def _path_effects(rank: int, verb: str, program: str, words: Sequence[str], cwd: Optional[str]) -> list[_Effect]:
    recursive = _recursive(words)
    exact: list[str] = []
    globbed: dict[str, list[str]] = {}
    for operand in _operands(words):
        path = _absolute(operand, cwd)
        if _GLOB.search(operand):
            folder, pattern = _split_glob(path)
            globbed.setdefault(folder, []).append(pattern)
        else:
            exact.append(path)
    effects = []
    if exact:
        effects.append(_Effect(rank, verb, operands=exact,
                               noun=",".join(_noun(program, path, recursive) for path in exact)))
    matched = "folders" if program in _FOLDER_PROGRAMS else "everything" if recursive else "files"
    for folder, patterns in globbed.items():
        effects.append(_Effect(rank, verb, noun=matched, patterns=patterns, where=_shown_path(folder)))
    return effects


def _find_effects(words: Sequence[str], cwd: Optional[str]) -> list[_Effect]:
    args, index = list(words[1:]), 0
    while index < len(args) and (args[index] in ("-H", "-L", "-P") or args[index].startswith("-O")):
        index += 1
    roots = []
    while index < len(args) and not args[index].startswith(("-", "(", "!")):
        roots.append(args[index])
        index += 1
    roots, expression = roots or ["."], args[index:]
    tests, runs, position = [], [], 0
    while position < len(expression):
        word = expression[position]
        if word in _FIND_EXEC:
            end = next((i for i in range(position + 1, len(expression)) if expression[i] in (";", "+")),
                       len(expression))
            runs.append(expression[position + 1:end])
            position = end + 1
            continue
        if word not in _FIND_ACTIONS:
            tests.append(word)
        position += 1
    deletes = "-delete" in expression or any(run and posixpath.basename(run[0]) in _DELETE_PROGRAMS for run in runs)
    if not deletes and not runs:
        return []
    paths = [_absolute(root, cwd) for root in roots]
    if deletes and not tests and not runs:
        return [_Effect(DELETE, "Deletes", operands=paths, noun=",".join(_noun("find", p, True) for p in paths))]
    kind = {"f": "files", "d": "folders"}.get(_option(tests, "-type"), "everything")
    if "-type" in tests:
        at = tests.index("-type")
        del tests[at:at + 2]
    what = f"{kind} matching {_elided(shlex.join(tests), PATTERN_MAX)}" if tests else f"all {kind}"
    under = ", ".join(_shown_path(path) for path in paths)
    if deletes:
        return [_Effect(DELETE, "Deletes", where=f"{what} under {under}", detail=COUNT_UNKNOWN)]
    program = " ".join(runs[0][:2])
    return [_Effect(CHANGE, "Runs", where=f"{program} on {what} under {under}", detail=COUNT_UNKNOWN)]


def _move_effects(program: str, words: Sequence[str], cwd: Optional[str]) -> list[_Effect]:
    target = _option(words, "-t", "--target-directory")
    operands = [word for word in _operands(words) if word != target]
    sources, dest = (operands, target) if target else (operands[:-1], operands[-1] if operands else "")
    if not sources or not dest:
        return []
    globbed = [_split_glob(_absolute(source, cwd))[1] for source in sources if _GLOB.search(source)]
    exact = len(sources) - len(globbed)
    what = [f"{exact} {_plural('path', exact)}"] if exact else []
    if globbed:
        what.append("everything matching " + ", ".join(globbed))
    return [_Effect(CHANGE, _MOVE_PROGRAMS[program],
                    where=f"{' and '.join(what)} to {_shown_path(_absolute(dest, cwd))}")]


def _git_parts(words: Sequence[str], cwd: Optional[str]) -> tuple[str, str, list[str]]:
    repo, index = cwd or "", 1
    while index < len(words) and words[index].startswith("-"):
        if words[index] in _GIT_VALUE_OPTIONS and index + 1 < len(words):
            if words[index] == "-C":
                repo = _absolute(words[index + 1], repo or None)
            index += 1
        index += 1
    subcommand = words[index] if index < len(words) else ""
    return repo, subcommand, list(words[index + 1:])


def _git_tag(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, names = _parsed(args, frozenset({
        "-m", "--message", "-F", "--file", "-u", "--local-user", "--cleanup", "--sort", "--format"}))
    if not names:
        return []
    if flags & {"-d", "--delete"}:
        return [_Effect(DELETE, "Deletes", noun="tag", names=names, where=where)]
    if flags & {"-f", "--force"}:
        return [_Effect(CHANGE, "Repoints", noun="tag", names=names[:1], where=where)]
    return [_Effect(CREATE, "Creates", noun="tag", names=names[:1], where=where)]


def _git_branch(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, names = _parsed(args, frozenset({"-u", "--set-upstream-to", "--format", "--sort", "--contains"}))
    if flags & {"-d", "-D", "--delete"} and names:
        return [_Effect(DELETE, "Deletes", noun="branch", names=names, where=where)]
    if flags & {"-m", "-M", "--move", "-c", "-C", "--copy"} and names:
        old, new = (names[0], names[1]) if len(names) > 1 else ("the checked-out branch", names[0])
        verb = "Copies" if flags & {"-c", "-C", "--copy"} else "Renames"
        old = old if old.startswith("the ") else f"branch {old}"
        detail = "overwrites an existing branch" if flags & {"-M", "-C"} else ""
        return [_Effect(CHANGE, verb, where=f"{old} to {new} {where}".strip(), detail=detail)]
    if flags & {"-f", "--force"} and names:
        start = names[1] if len(names) > 1 else "HEAD"
        return [_Effect(CHANGE, "Resets", where=f"branch {names[0]} to {start} {where}".strip())]
    if names:
        return [_Effect(CREATE, "Creates", noun="branch", names=names[:1], where=where)]
    return []


def _ref_name(ref: str) -> str:
    for prefix in ("refs/heads/", "refs/tags/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def _git_push(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, positionals = _parsed(args, frozenset({"--repo", "-o", "--push-option", "--receive-pack", "--exec"}))
    remote, refspecs = (positionals[0], positionals[1:]) if positionals else ("the upstream remote", [])
    if flags & {"--tags"}:
        return [_Effect(PUBLISH, "Publishes", where=f"every tag to {remote}")]
    if flags & {"--mirror", "--all", "--branches"}:
        mirror = "--mirror" in flags
        return [_Effect(DELETE if mirror else PUBLISH, "Mirrors" if mirror else "Publishes",
                        where=f"every branch to {remote}", detail="deletes what the remote has beyond it" if mirror else "")]
    forced_all = bool(flags & {"--force", "-f", "--force-with-lease", "--force-if-includes"})
    deleting = bool(flags & {"--delete", "-d"})
    target = str(verdict.get("target") or "")
    if not refspecs and target.endswith(" (branch)"):
        refspecs = [target[: -len(" (branch)")]]
    effects = []
    for spec in refspecs:
        forced, spec = spec.startswith("+") or forced_all, spec.lstrip("+")
        source, colon, destination = spec.partition(":")
        ref = f"{remote}/{_ref_name(destination or source)}"
        if deleting or (colon and not source):
            effects.append(_Effect(DELETE, "Deletes", noun="remote branch", names=[ref]))
        elif forced:
            effects.append(_Effect(DELETE, "Overwrites", noun="remote branch", names=[ref], detail="force push"))
        else:
            protected = _ref_name(destination or source) in _PROTECTED_BRANCHES
            effects.append(_Effect(PUBLISH, "Publishes", where=f"to {ref}",
                                   note="protected branch" if protected else ""))
    if not effects:
        effects.append(_Effect(DELETE if forced_all else PUBLISH, "Publishes",
                               where=f"the checked-out branch to {remote}",
                               detail="force push" if forced_all else ""))
    return effects


def _git_reset(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, positionals = _parsed(args)
    revision = positionals[0] if positionals else "HEAD"
    if flags & {"--hard", "--merge", "--keep"}:
        return [_Effect(DELETE, "Discards", where=f"uncommitted changes {where} and moves the branch to {revision}")]
    return [_Effect(CHANGE, "Moves", where=f"the checked-out branch to {revision} {where}".strip())]


def _git_checkout(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    created = _option(args, "-B", "-C", "--force-create")
    flags, positionals = _parsed(args, frozenset({"-b", "-B", "-c", "-C", "--force-create", "--orphan", "--conflict"}))
    if created:
        start = positionals[0] if positionals else "HEAD"
        return [_Effect(CHANGE, "Resets", where=f"branch {created} to {start} {where}".strip(),
                        detail="commits only it held are left behind")]
    if flags & {"-f", "--force", "--discard-changes"}:
        switched = f" and checks out {positionals[0]}" if positionals else ""
        return [_Effect(DELETE, "Discards", where=f"uncommitted changes {where}{switched}")]
    return []


def _git_clean(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, paths = _parsed(args, frozenset({"-e", "--exclude"}))
    if flags & {"-n", "--dry-run"}:
        return []
    kind = "ignored" if "-X" in flags else "untracked and ignored" if "-x" in flags else "untracked"
    what = f"{kind} files" + (" and folders" if "-d" in flags else "")
    place = f"under {', '.join(paths)} {where}" if paths else where
    return [_Effect(DELETE, "Deletes", where=f"{what} {place}".strip(), detail=COUNT_UNKNOWN)]


def _git_stash(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    action, rest = (args[0], args[1:]) if args else ("", [])
    if action == "drop":
        _, refs = _parsed(rest)
        return [_Effect(DELETE, "Deletes", noun="stash", names=refs[:1] or ["stash@{0}"], where=where)]
    if action == "clear":
        return [_Effect(DELETE, "Deletes", where=f"every stash {where}".strip(), detail=COUNT_UNKNOWN)]
    return []


def _git_worktree(args: list[str], repo: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    action, rest = (args[0], args[1:]) if args else ("", [])
    flags, paths = _parsed(rest, frozenset({"-b", "-B", "--reason"}))
    shown = [_shown_path(_absolute(path, repo or None)) for path in paths]
    if action == "remove" and shown:
        forced = bool(flags & {"-f", "--force"})
        return [_Effect(DELETE, "Deletes", noun="worktree", names=shown,
                        detail="its uncommitted work is lost" if forced else "")]
    if action == "move" and len(shown) == 2:
        return [_Effect(CHANGE, "Moves", where=f"worktree {shown[0]} to {shown[1]}")]
    if action == "add" and shown:
        return [_Effect(CREATE, "Creates", noun="worktree", names=shown[:1])]
    if action == "unlock" and shown:
        return [_Effect(CHANGE, "Unlocks", noun="worktree", names=shown)]
    return []


def _git_remote(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    action, rest = (args[0], args[1:]) if args else ("", [])
    _, values = _parsed(rest, frozenset({"-t", "-m"}))
    if action in ("remove", "rm") and values:
        return [_Effect(DELETE, "Deletes", noun="remote", names=values[:1], where=where)]
    if len(values) < 2:
        return []
    phrase = {"add": f"remote {values[0]} pointing at {values[1]}",
              "set-url": f"remote {values[0]} at {values[-1]}",
              "rename": f"remote {values[0]} to {values[1]}"}.get(action)
    verb = {"add": "Adds", "set-url": "Points", "rename": "Renames"}.get(action, "")
    return [_Effect(CHANGE, verb, where=f"{phrase} {where}".strip())] if phrase else []


def _git_rebase(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, positionals = _parsed(args, frozenset({"--onto", "-s", "--strategy", "-X", "--strategy-option", "-x", "--exec"}))
    if flags & {"--abort", "--quit"}:
        return [_Effect(CHANGE, "Abandons", where=f"the rebase in progress {where}".strip())]
    onto = _option(args, "--onto") or (positionals[0] if positionals else "its upstream")
    return [_Effect(CHANGE, "Rewrites", where=f"the history of the checked-out branch onto {onto} {where}".strip())]


def _git_merge(args: list[str], where: str, verdict: Mapping[str, Any]) -> list[_Effect]:
    flags, refs = _parsed(args, frozenset({"-m", "-F", "-s", "--strategy", "-X", "--strategy-option"}))
    if flags & {"--abort", "--quit"}:
        return [_Effect(CHANGE, "Abandons", where=f"the merge in progress {where}".strip())]
    if not refs:
        return []
    return [_Effect(CHANGE, "Merges", where=f"{', '.join(refs)} into the checked-out branch {where}".strip())]


_GIT_HANDLERS = {
    "tag": _git_tag, "branch": _git_branch, "push": _git_push, "reset": _git_reset,
    "checkout": _git_checkout, "switch": _git_checkout, "clean": _git_clean, "stash": _git_stash,
    "remote": _git_remote, "rebase": _git_rebase, "merge": _git_merge,
}


def _git_effects(words: Sequence[str], cwd: Optional[str], verdict: Mapping[str, Any]) -> list[_Effect]:
    repo, subcommand, args = _git_parts(words, cwd)
    where = f"in {_shown_path(repo)}" if repo else ""
    if subcommand == "worktree":
        return _git_worktree(args, repo, verdict)
    if subcommand == "mv":
        return _move_effects("mv", ["mv", *args], repo or cwd)
    handler = _GIT_HANDLERS.get(subcommand)
    effects = handler(args, where, verdict) if handler else []
    if effects:
        return effects
    _, positionals = _parsed(args)
    return [_verdict_effect(verdict, "git", [subcommand, *_leading_words(positionals)[:2]], where)]


def _package_effects(program: str, words: Sequence[str], cwd: Optional[str]) -> list[_Effect]:
    args = list(words[1:])
    tool = program
    if program == "uv" and args[:1] == ["pip"]:
        tool, args = "uv pip", args[1:]
    flags, positionals = _parsed(args, _PACKAGE_VALUE_OPTIONS)
    if not positionals and program == "yarn":
        positionals = ["install"]
    if not positionals:
        return []
    action, packages = positionals[0], positionals[1:]
    folder = _shown_path(_absolute(_option(words, "--prefix", "-C", "--dir", "--cwd", "--directory") or cwd or ".", cwd))
    python = tool == "uv pip" or (program in _PYTHON_MANAGERS and program != "uv")
    place = "globally" if flags & {"-g", "--global"} else "" if python else f"in {folder}"
    with_tool = f"{place} with {tool}".strip()
    if action in _INSTALL_ACTIONS:
        if packages:
            return [_Effect(CREATE, "Installs", noun="package", names=packages, where=with_tool)]
        listed = _option(words, "-r", "--requirement")
        source = f"the packages listed in {listed}" if listed else f"the dependencies of {folder}"
        return [_Effect(CREATE, "Installs", where=f"{source} with {tool}")]
    if action in _UNINSTALL_ACTIONS and packages:
        return [_Effect(DELETE, "Uninstalls", "reinstall to undo", noun="package", names=packages, where=with_tool)]
    if action in _UPDATE_ACTIONS:
        if packages:
            return [_Effect(CHANGE, "Updates", noun="package", names=packages, where=with_tool)]
        return [_Effect(CHANGE, "Updates", where=f"every dependency of {folder} with {tool}")]
    if action == "publish":
        registry = "npm registry" if program in _NODE_MANAGERS else "package index"
        return [_Effect(PUBLISH, "Publishes", where=f"the package in {folder} to the {registry}")]
    return []


def _gaia_source(program_word: str, cwd: Optional[str]) -> str:
    if "/" not in program_word:
        return "the running Gaia"
    path = _absolute(program_word, cwd)
    if path.endswith("/bin/gaia"):
        path = posixpath.dirname(posixpath.dirname(path))
    return _shown_path(path)


def _gaia_effects(words: Sequence[str], cwd: Optional[str]) -> list[_Effect]:
    group = words[1] if len(words) > 1 else ""
    action = words[2] if len(words) > 2 and not words[2].startswith("-") else ""
    workspace = _shown_path(_absolute(_option(words, "--workspace") or cwd or ".", cwd))
    if group == "dev":
        source = _option(words, "--from-worktree")
        source = _shown_path(_absolute(source, cwd)) if source else _gaia_source(words[0], cwd)
        channel = _option(words, "--channel") or _option(words, "--host")
        return [_Effect(CHANGE, "Installs Gaia", where=f"from {source} into {workspace}",
                        detail=f"{channel} channel" if channel else "")]
    if group in ("install", "update"):
        return [_Effect(CHANGE, f"{group.capitalize()}s Gaia", where=f"in {workspace}")]
    if group == "migrate" and action == "apply":
        chain = _CHAIN.search(" ".join(words))
        return [_Effect(CHANGE, "Migrates", where="the Gaia database" + (
            f" {chain.group(1)} → {chain.group(2)}" if chain else ""), note="restore from backup only")]
    if group == "migrate" and action == "restore":
        return [_Effect(CHANGE, "Restores", where="the Gaia database from a backup")]
    if group == "migrate" and action == "backup":
        return [_Effect(CREATE, "Backs up", where="the Gaia database")]
    approval = words[3][:10] if len(words) > 3 else "(id not shown)"
    if (group, action) == ("approvals", "approve"):
        return [_Effect(CHANGE, "Grants", where=f"approval {approval}")]
    if (group, action) == ("approvals", "replay"):
        return [_Effect(CHANGE, "Re-runs", where=f"the commands of approval {approval}")]
    if (group, action) == ("memory", "add") and "--replace" in words:
        return [_Effect(CHANGE, "Rewrites", where=f"memory row {_option(words, '--name') or '(name not shown)'} in place")]
    if (group, action) == ("memory", "link") and "--delete" in words:
        _, rows = _parsed(words[3:], frozenset({"--kind", "--workspace"}))
        return [_Effect(DELETE, "Deletes", where="the memory link " + " → ".join(rows[:2]))]
    if (group, action) == ("worktree", "prune-branches"):
        repo = _shown_path(_absolute(_option(words, "--repo") or cwd or ".", cwd))
        return [_Effect(DELETE, "Deletes", where=f"every local branch already merged in {repo}", detail=COUNT_UNKNOWN)]
    if (group, action) == ("context", "prune-workspaces"):
        return [_Effect(DELETE, "Deletes", where="stale workspace rows from the Gaia database", detail=COUNT_UNKNOWN)]
    return []


def _forge_effects(words: Sequence[str]) -> list[_Effect]:
    _, positionals = _parsed(words[1:], frozenset({"-R", "--repo", "-b", "--body", "-t", "--title", "-F",
                                                       "--body-file", "--ref", "-f", "--field"}))
    if len(positionals) < 3:
        return []
    noun, action, name = positionals[0], positionals[1], positionals[2]
    repo = _option(words, "-R", "--repo")
    where = f"in {repo}" if repo else ""
    request = {"pr": "pull request", "mr": "merge request", "issue": "issue"}.get(noun)
    number = f"#{name}" if name.isdigit() else name
    if request and action in _FORGE_REQUEST_VERBS:
        rank, verb = _FORGE_REQUEST_VERBS[action]
        return [_Effect(rank, verb, noun=request, names=[number], where=where)]
    if noun == "release" and action in ("create", "delete", "edit"):
        rank, verb = {"create": (PUBLISH, "Publishes"), "delete": (DELETE, "Deletes"), "edit": (CHANGE, "Edits")}[action]
        return [_Effect(rank, verb, noun="release", names=[name], where=where)]
    if noun == "workflow" and action == "run":
        return [_Effect(CHANGE, "Runs", noun="workflow", names=[name], where=where)]
    if noun == "run" and action in ("rerun", "cancel"):
        return [_Effect(CHANGE, "Re-runs" if action == "rerun" else "Cancels", noun="workflow run",
                        names=[name], where=where)]
    return []


def _verdict_lexicon() -> dict[str, frozenset]:
    ensure_hooks_importable()
    from modules.security.verb_lexicon import CHANGE_VERB_CLASSES

    return CHANGE_VERB_CLASSES


def _verb_class(verb: str) -> str:
    lexicon = _verdict_lexicon()
    for word in (verb, *verb.split("-")):
        for name, verbs in lexicon.items():
            if word in verbs:
                return name
    return ""


def _leading_words(args: Sequence[str]) -> list[str]:
    shown = []
    for word in args[:3]:
        if word.startswith("-"):
            break
        shown.append(_shown_path(word) if "/" in word else word)
    return shown


def _verdict_effect(verdict: Mapping[str, Any], program: str, told: Sequence[str], where: str = "") -> _Effect:
    verb, rule = str(verdict.get("verb") or ""), str(verdict.get("rule") or "")
    lexical = _verb_class(verb)
    target = str(verdict.get("target") or "")
    tool = f"with {program} ({' '.join(told)})" if told else f"with {program}"
    place = " ".join(filter(None, (f"on {target}" if target and target not in _UNKNOWN_TARGETS else "",
                                   tool, where)))
    detail = "target unknown" if target == "could not be determined" else ""
    if rule == "sign.destroys" or lexical == "delete":
        return _Effect(DELETE, "Deletes", where=place, detail=detail)
    if lexical == "publish" or (rule == "sign.speaks" and not lexical):
        return _Effect(PUBLISH, "Sends" if verb in _SEND_VERBS else "Publishes", where=place, detail=detail)
    if rule in ("sign.foreign-code", "sign.lifecycle-body-verb") or lexical == "exec":
        return _Effect(CHANGE, "Runs code", where=place, detail=detail)
    if rule.startswith("unknown."):
        return _Effect(CHANGE, "Runs a step Gaia could not fully judge", where=place, detail=detail)
    if lexical == "create":
        return _Effect(CREATE, "Creates", where=place, detail=detail)
    return _Effect(CHANGE, "Changes", where=place, detail=detail)


def _argv_effects(words: Sequence[str], cwd: Optional[str], verdict: Mapping[str, Any]) -> list[_Effect]:
    program = _program(words)
    if program in _DELETE_PROGRAMS:
        return _path_effects(DELETE, "Deletes", program, words, cwd)
    if program in _CREATE_PROGRAMS:
        return _path_effects(CREATE, "Creates", program, words, cwd)
    if program == "find":
        return _find_effects(words, cwd)
    if program in _MOVE_PROGRAMS:
        return _move_effects(program, words, cwd)
    if program == "git":
        return _git_effects(words, cwd, verdict)
    if program in _NODE_MANAGERS | _PYTHON_MANAGERS:
        return _package_effects(program, words, cwd)
    if program == "gaia":
        return _gaia_effects(words, cwd)
    if program in _FORGE_PROGRAMS:
        return _forge_effects(words)
    return []


def step_effects(item: Mapping[str, Any]) -> list[_Effect]:
    """The effects of one sealed step: a signed step from its argv and verdict, an unsigned one as local."""
    if "command" not in item:
        path = _shown_path(str(item.get("path") or ""))
        return [_Effect(CHANGE, "Changes the file", "Gaia cannot undo it", where=path)]
    if is_call_text(item["command"]):
        server, tool = split_name(str(item["command"]).partition(" ")[0])
        return [_Effect(CHANGE, "Calls", "Gaia cannot undo it", where=f"{tool} on {server}")]
    words, cwd = _words(str(item["command"])), item.get("cwd")
    if not is_signed(item):
        effects = _argv_effects(words, cwd, {}) if _program(words) in _PATH_PROGRAMS else []
        relabelled = {DELETE: (LOCAL_DELETE, "no signature needed"), CREATE: (LOCAL_CREATE, "no risk")}
        if effects and all(effect.rank in relabelled for effect in effects):
            for effect in effects:
                effect.rank, effect.note = relabelled[effect.rank]
            return effects
        return [_Effect(LOCAL, "Runs", "no risk", noun="local step")]
    verdict = item.get("verdict") or {}
    if not verdict:
        return [_Effect(CHANGE, "Runs an unjudged step", "verdict not sealed", where=f"with {_program(words)}")]
    effects = _argv_effects(words, cwd, verdict) or [
        _verdict_effect(verdict, _program(words), _leading_words(words[1:]))]
    for effect in effects:
        if verdict.get("rule") == "sign.destroys":
            effect.rank = min(effect.rank, DELETE)
        if not effect.note:
            effect.note = "cannot be undone" if effect.rank == DELETE else (
                "can be undone" if verdict.get("undoable") else "Gaia cannot undo it")
    return effects


def _merge(effects: Sequence[_Effect]) -> list[_Effect]:
    merged: dict[tuple, _Effect] = {}
    for effect in effects:
        key = effect.key()
        if key not in merged:
            merged[key] = _Effect(effect.rank, effect.verb, effect.note, effect.noun, list(effect.operands),
                                  list(effect.names), list(effect.patterns), effect.where, effect.detail,
                                  effect.commands)
            continue
        kept = merged[key]
        if effect.operands:
            kept.operands += effect.operands
            kept.noun = ",".join(filter(None, (kept.noun, effect.noun)))
        kept.names += [name for name in effect.names if name not in kept.names]
        kept.patterns += [pattern for pattern in effect.patterns if pattern not in kept.patterns]
        kept.commands += effect.commands
    return sorted(merged.values(), key=lambda effect: effect.rank)


def _counted(nouns: Sequence[str]) -> str:
    counts: dict[str, int] = {}
    for noun in nouns:
        counts[noun] = counts.get(noun, 0) + 1
    return " and ".join(f"{count} {_plural(noun, count)}" for noun, count in counts.items())


def _named(noun: str, names: Sequence[str]) -> str:
    shown = ", ".join(names[:NAMES_SHOWN])
    more = f" and {len(names) - NAMES_SHOWN} more" if len(names) > NAMES_SHOWN else ""
    return f"{_plural(noun, len(names))} {shown}{more}"


def _folder_of(operands: Sequence[str]) -> str:
    if len(operands) == 1:
        return posixpath.dirname(operands[0]) or "/"
    common = posixpath.commonpath(list(operands))
    return posixpath.dirname(common) if common in operands else common


def _line(effect: _Effect, previous_where: Optional[str]) -> tuple[str, str]:
    words, where = [SYMBOLS[effect.rank], effect.verb], ""
    if effect.operands or effect.patterns:
        if effect.operands:
            where = _shown_path(_folder_of(effect.operands))
            words.append(_counted(effect.noun.split(",")))
        else:
            where = effect.where
            words.append(f"{effect.noun} matching {', '.join(effect.patterns)}")
        words.append("there" if where == previous_where else f"in {where}")
    else:
        if effect.names:
            words.append(_named(effect.noun, effect.names))
        elif effect.noun:
            words.append(_counted([effect.noun] * effect.commands))
        if effect.where:
            words.append(effect.where)
        if not effect.names and not effect.noun and effect.commands > 1:
            words.append(f"({effect.commands} commands)")
    note = ", ".join(filter(None, (effect.detail, effect.note)))
    return " ".join(words) + f"  ({note})", where


def effect_lines(items: Sequence[Mapping[str, Any]]) -> list[str]:
    """``What will happen`` for a whole set: one line per class and object, most severe first, at most ``LINES_SHOWN``."""
    from gaia.redaction import mask_clear_secrets

    effects = _merge([effect for item in items for effect in step_effects(item)])
    shown, folded = (effects, []) if len(effects) <= LINES_SHOWN else (
        effects[:LINES_SHOWN - 1], effects[LINES_SHOWN - 1:])
    lines, previous = [], None
    for effect in shown:
        line, previous = _line(effect, previous)
        lines.append(mask_clear_secrets(line))
    if folded:
        lines.append(f"{SYMBOLS[folded[0].rank]} {len(folded)} more effects, each above its step {IN_PREVIEW}")
    return lines


def effect_line(item: Mapping[str, Any]) -> str:
    """The effect of one step on its own, the line (or lines) the Approve preview puts above its bytes."""
    return "\n".join(effect_lines([item]))
