"""Install Gaia assets in an explicit Codex project."""

import argparse
import hashlib
import json
import os
import re
import shlex
import stat
import sys
from pathlib import Path

SOURCE = Path(__file__).absolute().parent.parent
MANIFEST = ".codex/gaia-install.json"
LOCK = ".codex/gaia-install.lock"
EVENTS = (
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PostCompact",
    "Stop",
)
CODEX_RULES = (
    "These instructions run in Codex. Use the available Codex tools. Use spawn_agent "
    "to dispatch and followup_task to resume the same agent when those tools are available. "
    "Read the installed skill instructions from .agents/skills when needed. Codex may impose "
    "its own restrictions. A native Codex question is for clarification only. Gaia cannot "
    "verify a protected approval through it. Keep protected actions blocked and report the "
    "pending request. Treat host-specific examples below as reference for their named host."
)


def checked(path, expected):
    """Check every component without resolving links, including Windows junctions."""
    chain = (*reversed(path.parents), path)
    for part in chain:
        try:
            entry = part.lstat()
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(entry.st_mode) or (getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(f"Link or reparse point: {part}")
        wanted = expected if part == path else stat.S_ISDIR
        if not wanted(entry.st_mode):
            raise ValueError(f"Unexpected file type: {part}")
    return True


def read_file(path):
    if not checked(path, stat.S_ISREG):
        raise FileNotFoundError(path)
    return path.read_bytes()


def split_markdown(data):
    first, _, rest = data.decode("utf-8").partition("\n")
    header, separator, body = rest.replace("\r\n", "\n").partition("\n---\n")
    if first.rstrip() != "---" or not separator:
        raise ValueError("Expected Markdown front matter")
    return header.strip(), body.lstrip()


def adapt_instructions(body):
    return body.replace("`SendMessage`", "`followup_task`").replace(
        "AskUserQuestion: surface type", "a Codex clarification question: surface type"
    )


def skill_files(folder, relative):
    if not checked(folder, stat.S_ISDIR):
        raise FileNotFoundError(folder)
    for child in sorted(folder.iterdir()):
        if child.name == "__pycache__":
            continue
        if stat.S_ISDIR(child.lstat().st_mode):
            yield from skill_files(child, f"{relative}/{child.name}")
            continue
        data = read_file(child)
        if child == folder / "SKILL.md":
            header, body = split_markdown(data)
            if folder.name == "orchestrator-present-approval":
                body = (
                    "# Present Approval in Codex\n\n"
                    "Keep the protected action blocked. Report the pending request ID. "
                    "Gaia has no verified Codex approval surface in this build. "
                    "Chat responses and native clarification questions cannot authorize it.\n"
                )
            else:
                body = CODEX_RULES + "\n\n" + adapt_instructions(body)
            data = f"---\n{header}\n---\n\n{body}".encode("utf-8")
        yield f"{relative}/{child.name}", data


def hook_command(hook):
    args = (str(Path(sys.executable).absolute()), str(hook))
    if os.name != "nt":
        return shlex.join(args)
    if all(re.fullmatch(r"[a-zA-Z0-9_:\\.\/-]+", arg) for arg in args):
        return " ".join(args)
    # The Windows Codex session shell is PowerShell. Quote literal paths.
    return "& " + " ".join("'" + arg.replace("'", "''") + "'" for arg in args)


def installation_files():
    hook = SOURCE / "codex" / "hook.py"
    if not checked(hook, stat.S_ISREG):
        raise FileNotFoundError(hook)
    command = hook_command(hook)
    handler = {"type": "command", "command": command}
    hooks = {event: [{"hooks": [handler]}] for event in EVENTS}
    hooks["SessionEnd"] = [{"hooks": [dict(handler, timeout=3)]}]
    yield ".codex/hooks.json", json_bytes({"hooks": hooks})

    agents = SOURCE / "agents"
    if not checked(agents, stat.S_ISDIR):
        raise FileNotFoundError(agents)
    for agent in sorted(agents.glob("*.md")):
        if agent.name == "README.md":
            continue
        header, body = split_markdown(read_file(agent))
        description = re.search(r"^description: (.+)$", header, re.MULTILINE).group(1)
        fields = {
            "name": agent.stem,
            "description": description,
            "developer_instructions": CODEX_RULES + "\n\n" + adapt_instructions(body),
        }
        toml = "".join(f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in fields.items())
        yield f".codex/agents/{agent.stem}.toml", toml.encode("utf-8")

    skills = SOURCE / "skills"
    if not checked(skills, stat.S_ISDIR):
        raise FileNotFoundError(skills)
    for skill in sorted(skills.iterdir()):
        if not stat.S_ISDIR(skill.lstat().st_mode):
            if skill.is_symlink() or skill.is_junction():
                checked(skill, stat.S_ISDIR)
            continue
        if checked(skill / "SKILL.md", stat.S_ISREG):
            yield from skill_files(skill, f".agents/skills/{skill.name}")


def json_bytes(value):
    return (json.dumps(value, indent=2) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def create_file(path, data):
    with path.open("xb") as stream:
        try:
            stream.write(data)
            stream.flush()
        except OSError:
            stream.close()
            path.unlink()
            raise


def demo_config():
    return (
        "# Gaia demo. Only the temporary test request is available.\n"
        "[mcp_servers.gaia]\n"
        f"command = {json.dumps(sys.executable)}\n"
        'args = ["-m", "codex.demo"]\n'
        f"cwd = {json.dumps(str(SOURCE))}\n"
        "startup_timeout_sec = 30\n"
        "tool_timeout_sec = 150\n"
    ).encode("utf-8")


def install(project, *, demo=False):
    files = dict(installation_files())
    if demo:
        files[".codex/config.toml"] = demo_config()
    if not all(managed_path(name) for name in files):
        raise ValueError("Unsupported path in Gaia source assets")
    files[MANIFEST] = json_bytes({name: digest(data) for name, data in files.items()})
    for name in files:
        path = project / name
        if checked(path, stat.S_ISREG):
            raise FileExistsError(path)
    for name in files:
        parts = Path(name).parts
        if parts[:2] == (".agents", "skills"):
            skill = project.joinpath(*parts[:3])
            if checked(skill, stat.S_ISDIR):
                raise FileExistsError(skill)

    created_files = []
    created_dirs = []
    try:
        for name, data in files.items():
            path = project / name
            for parent in reversed(path.parents):
                if project in parent.parents and not checked(parent, stat.S_ISDIR):
                    parent.mkdir()
                    created_dirs.append(parent)
            create_file(path, data)
            created_files.append(path)
    except (OSError, ValueError):
        for path in reversed(created_files):
            if checked(path, stat.S_ISREG) and digest(read_file(path)) == digest(
                files[path.relative_to(project).as_posix()]
            ):
                path.unlink()
        for parent in reversed(created_dirs):
            if checked(parent, stat.S_ISDIR) and not any(parent.iterdir()):
                parent.rmdir()
        raise


def managed_path(name):
    parts = name.split("/")
    if any(not re.fullmatch(r"[\w.-]+", part) or part in (".", "..") or part.endswith(".") for part in parts):
        return False
    return (
        name in (".codex/hooks.json", ".codex/config.toml")
        or (len(parts) == 3 and parts[:2] == [".codex", "agents"] and name.endswith(".toml"))
        or (len(parts) >= 4 and parts[:2] == [".agents", "skills"])
    )


def uninstall(project):
    manifest = project / MANIFEST
    if not checked(manifest, stat.S_ISREG):
        return []
    inventory = json.loads(read_file(manifest))
    if not isinstance(inventory, dict) or any(
        not managed_path(name) or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
        for name, checksum in inventory.items()
    ):
        raise ValueError(f"Invalid Gaia manifest: {manifest}")
    kept = []
    skill_dirs = set()
    for name, checksum in inventory.items():
        path = project / name
        try:
            if checked(path, stat.S_ISREG):
                if digest(read_file(path)) != checksum:
                    kept.append(name)
                    continue
                path.unlink()
            if name.startswith(".agents/skills/"):
                skill_dirs.update(parent for parent in path.parents if project / ".agents" / "skills" in parent.parents)
        except (OSError, ValueError):
            kept.append(name)
    for folder in sorted(skill_dirs, key=lambda path: len(path.parts), reverse=True):
        try:
            if checked(folder, stat.S_ISDIR) and not any(folder.iterdir()):
                folder.rmdir()
        except (OSError, ValueError):
            pass
    if not kept:
        manifest.unlink()
    return kept


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "uninstall"))
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--demo", action="store_true", help="Include a read-only, local MCP form exercise")
    args = parser.parse_args(argv)
    project = Path(os.path.abspath(args.project))
    lock = project / LOCK
    try:
        if project == Path.home() or project == Path(project.anchor):
            raise ValueError("Choose a project directory, outside the global settings.")
        codex_home = Path(os.path.abspath(os.environ.get("CODEX_HOME") or Path.home() / ".codex"))
        if codex_home == project or codex_home in project.parents:
            raise ValueError("Choose a project directory outside CODEX_HOME.")
        if not checked(project, stat.S_ISDIR):
            raise FileNotFoundError(project)
        if not checked(lock.parent, stat.S_ISDIR):
            if args.action == "uninstall":
                return 0
            lock.parent.mkdir(exist_ok=True)
        if checked(lock, stat.S_ISREG):
            raise FileExistsError(lock)
        create_file(lock, b"")
        try:
            if args.action == "install":
                install(project, demo=args.demo)
            else:
                kept = uninstall(project)
                if kept:
                    for name in kept:
                        print(f"Kept: {name}", file=sys.stderr)
                    return 1
        finally:
            lock.unlink()
    except (OSError, ValueError) as error:
        print(f"Gaia Codex: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
