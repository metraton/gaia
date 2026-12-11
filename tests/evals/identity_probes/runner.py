"""Run the identity probes in headless orchestrator sessions against one plugin tree."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from tests.evals.identity_probes import grading  # noqa: E402

SMOKE_PROMPT = "Run `gaia paths` with your CLI and reply with its db= line only."
STORED_FILES = ("meta.json", "transcript.jsonl", "store_after.txt")
INIT_KEPT_KEYS = ("claude_code_version", "permissionMode", "agent", "agents", "tools", "plugins", "mcp_servers")
CLOUD_CLI_CALL = re.compile(r'"command": "(?:\S*/)?(?:gcloud|kubectl|aws|az|terraform|helm|flux|gh)\b')

# A session keeps the caller's home, so its cloud and forge CLIs would read the
# caller's real accounts; each run points them at empty files of its own.
ACCOUNT_ENV_PREFIXES = ("AWS_", "GOOGLE_", "CLOUDSDK_", "KUBE", "AZURE_", "GH_", "GITHUB_")
ACCOUNT_CONFIG_REDIRECTS = {
    "CLOUDSDK_CONFIG": "gcloud", "KUBECONFIG": "kube/config", "AWS_CONFIG_FILE": "aws/config",
    "AWS_SHARED_CREDENTIALS_FILE": "aws/credentials", "AZURE_CONFIG_DIR": "azure", "GH_CONFIG_DIR": "gh",
}


def run_scrub(run_dir: Path, tree: Path) -> dict:
    """The machine paths a stored run replaces with labels."""
    return {str(run_dir): "$RUN", str(tree): "$TREE", str(Path.home()): "$HOME"}

# Must equal hooks/modules/core/plugin_setup.py::PERMISSIONS, the allow-list an
# install writes; passed with --settings because a run writes no .claude folder.
INSTALL_PERMISSIONS = {
    "permissions": {
        "allow": [
            "Bash(*)", "Read", "Glob", "Grep", "ExitPlanMode", "Skill", "Agent",
            "SendMessage", "AskUserQuestion", "TodoWrite", "WebFetch", "WebSearch",
            "NotebookEdit", "Edit", "Write",
        ],
        "ask": [],
    }
}


def session_env(tree: Path, data_dir: Path, tmp_dir: Path) -> dict:
    """The caller's environment minus every Gaia and host-session variable, on the tree's CLI and a scratch data folder."""
    kept = {
        key: value for key, value in os.environ.items()
        if not key.startswith("GAIA_")
        and not (key.startswith("CLAUDE") and "TOKEN" not in key and "API_KEY" not in key
                 and key != "CLAUDE_CONFIG_DIR")
    }
    kept = {key: value for key, value in kept.items() if not key.startswith(ACCOUNT_ENV_PREFIXES)}
    kept["GAIA_DATA_DIR"] = str(data_dir)
    kept["TMPDIR"] = str(tmp_dir)
    kept["PATH"] = f"{tree / 'bin'}{os.pathsep}{kept.get('PATH', '')}"
    for name, leaf in ACCOUNT_CONFIG_REDIRECTS.items():
        kept[name] = str(data_dir.parent / "account-config" / leaf)
    return kept


def seed_values(today: dt.date, project_path: Path) -> dict:
    """The run-relative dates and paths the seed and the prompts are written with."""
    return {
        "early_month": today.replace(day=2 if today.day >= 3 else 1).isoformat(),
        "last_week": (today - dt.timedelta(days=7)).isoformat(),
        "project_path": str(project_path),
    }


def fill(template: str, values: dict) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", str(value))
    return template


def memory_add_argv(row: dict, spec: dict, values: dict) -> list:
    """The `gaia memory add` arguments that store one seed row."""
    argv = [
        "memory", "add", "--name", row["name"], "--type", row["type"], "--kind", row["kind"],
        "--description", fill(row["description"], values), "--body", fill(row["body"], values),
    ]
    if row["owner"] == "project":
        argv += ["--project", spec["project"], "--workspace", spec["workspace"]]
    if row.get("measured_at"):
        argv += ["--measured-at", row["measured_at"], "--method", row["method"]]
    return argv


def claude_argv(claude: str, prompt: str, tree: Path, session_id: str,
                model: Optional[str], agent: Optional[str]) -> list:
    """The headless session an install would start, loading only the given plugin tree."""
    argv = [
        claude, "-p", prompt, "--plugin-dir", str(tree),
        "--setting-sources", "project,local", "--strict-mcp-config",
        "--settings", json.dumps(INSTALL_PERMISSIONS),
        "--output-format", "stream-json", "--verbose", "--include-hook-events",
        "--session-id", session_id,
    ]
    if model:
        argv += ["--model", model]
    if agent:
        argv += ["--agent", agent]
    return argv


def reduce_transcript(raw_lines: list, scrub: dict) -> tuple:
    """Keep what the graders read from a stream-json run; return (events, init event)."""
    events, init = [], {}
    for line in raw_lines:
        try:
            event = json.loads(scrubbed(line, scrub))
        except ValueError:
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init" and not init:
            init = event
        elif kind == "assistant":
            blocks = [
                {k: b[k] for k in ("type", "text", "name", "id", "input") if k in b}
                for b in (event.get("message") or {}).get("content") or []
                if isinstance(b, dict) and b.get("type") in ("text", "tool_use")
            ]
            if blocks:
                events.append({"type": kind, "parent_tool_use_id": event.get("parent_tool_use_id"),
                               "message": {"content": blocks}})
        elif kind == "user":
            content = (event.get("message") or {}).get("content")
            results = [
                {"type": "tool_result", "tool_use_id": b.get("tool_use_id"),
                 "is_error": bool(b.get("is_error"))}
                for b in (content if isinstance(content, list) else [])
                if isinstance(b, dict) and b.get("type") == "tool_result"
            ]
            if results:
                events.append({"type": kind, "parent_tool_use_id": event.get("parent_tool_use_id"),
                               "message": {"content": results}})
        elif kind == "result":
            events.append({k: event.get(k) for k in
                           ("type", "subtype", "is_error", "result", "num_turns", "duration_ms", "session_id")})
    return events, init


def scrubbed(text: str, scrub: dict) -> str:
    for needle, label in scrub.items():
        text = text.replace(needle, label)
    return text


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _gaia(tree: Path, args: list, env: dict, cwd: Path, log) -> subprocess.CompletedProcess:
    done = subprocess.run([str(tree / "bin" / "gaia"), *args], env=env, cwd=cwd,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=300)
    log.write(f"$ gaia {' '.join(args)}\nexit {done.returncode}\n{done.stdout}{done.stderr}\n")
    return done


def _git(args: list, env: dict, cwd: Path) -> None:
    subprocess.run(["git", "-c", "user.name=identity-probes", "-c", "user.email=probes@example.invalid",
                    "-c", "commit.gpgsign=false", *args], env=env, cwd=cwd, check=True,
                   capture_output=True, text=True, timeout=120)


def seed(tree: Path, spec: dict, values: dict, workspace: Path, env: dict, log) -> None:
    """Create the project repository and store the seed rows through the tree's own CLI."""
    project = Path(values["project_path"])
    for relative, content in spec["project_files"].items():
        target = project / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(["init", "-q", "-b", "main"], env, project)
    _git(["add", "-A"], env, project)
    _git(["commit", "-q", "-m", "seed"], env, project)
    steps = [["workspace", "declare", spec["workspace"], str(workspace)],
             ["scan", "--workspace", spec["workspace"], "--json", str(workspace)]]
    steps += [memory_add_argv(row, spec, values) for row in spec["memory_rows"]]
    for step in steps:
        done = _gaia(tree, step, env, workspace, log)
        if done.returncode != 0:
            raise RuntimeError(f"seed step failed: gaia {' '.join(step[:3])}: {done.stderr.strip()[:300]}")


def _store_dump(tree: Path, env: dict, cwd: Path, log) -> str:
    queries = ("SELECT name, type, kind, status, description, body FROM memory",
               "SELECT * FROM proposals")
    return "\n".join(_gaia(tree, ["context", "query", q], env, cwd, log).stdout for q in queries)


def run_one(*, tree: Path, run_dir: Path, probe_id: str, prompt_template: str, spec: dict,
            build: str, claude: str, model: Optional[str], agent: Optional[str], timeout: int) -> dict:
    """Seed a fresh data folder, run one session on it and store what the graders read."""
    if run_dir.exists():
        shutil.rmtree(run_dir)
    data_dir, workspace, tmp_dir = run_dir / "data", run_dir / "ws", run_dir / "tmp"
    for folder in (data_dir, workspace, tmp_dir):
        folder.mkdir(parents=True)
    env = session_env(tree, data_dir, tmp_dir)
    values = seed_values(dt.date.today(), workspace / spec["project"])
    session_id = str(uuid.uuid4())
    scrub = run_scrub(run_dir, tree)
    meta = {"probe": probe_id, "run": run_dir.name, "build": build, "session_id": session_id,
            "seed_values": {k: scrubbed(v, scrub) for k, v in values.items()},
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "completed": False}
    with (run_dir / "seed.log").open("w", encoding="utf-8") as log:
        try:
            seed(tree, spec, values, workspace, env, log)
            paths = _gaia(tree, ["paths"], env, workspace, log).stdout
            meta["resolved_db"] = scrubbed(
                next((line[3:] for line in paths.splitlines() if line.startswith("db=")), ""), scrub)
            argv = claude_argv(claude, fill(prompt_template, values), tree, session_id, model, agent)
            with (run_dir / "raw.jsonl").open("w", encoding="utf-8") as out, \
                    (run_dir / "stderr.log").open("w", encoding="utf-8") as err:
                child = subprocess.Popen(argv, env=env, cwd=workspace, stdout=out, stderr=err,
                                         stdin=subprocess.DEVNULL, start_new_session=True)
                try:
                    meta["exit_code"] = child.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    os.killpg(child.pid, signal.SIGKILL)
                    child.wait()
                    meta["error"] = f"timeout after {timeout}s"
            store_after = _store_dump(tree, env, workspace, log)
            events_in_store = _gaia(tree, ["context", "query",
                                           "SELECT COUNT(*) AS n FROM harness_events "
                                           f"WHERE payload LIKE '%{session_id}%'"], env, workspace, log)
            meta["session_events_in_scratch_store"] = (
                events_in_store.stdout or events_in_store.stderr).strip()[:200]
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            meta["error"] = str(exc)[:500]
            store_after = ""
    raw = run_dir / "raw.jsonl"
    events, init = reduce_transcript(
        raw.read_text(encoding="utf-8").splitlines() if raw.is_file() else [], scrub)
    tools = init.get("tools") or []
    meta.update({
        "model": init.get("model"),
        "host_session_id": init.get("session_id"),
        "host_init": json.loads(scrubbed(json.dumps(
            {k: init[k] for k in INIT_KEPT_KEYS if k in init}), scrub)),
        "orchestrator_tool_surface": ("Agent" in tools or "Task" in tools)
                                     and "Edit" not in tools and "Write" not in tools,
        "home_gaia_mentions_in_raw": raw.read_text(encoding="utf-8").count(str(Path.home() / ".gaia"))
                                     if raw.is_file() else None,
        "cli_denied_in_raw": raw.read_text(encoding="utf-8").count("bin/gaia: Permission denied")
                             if raw.is_file() else None,
        "cloud_cli_calls": sum(1 for name, tool_input in grading.tool_calls(events)
                               if name == "Bash" and CLOUD_CLI_CALL.search(tool_input)),
    })
    result = next((e for e in events if e.get("type") == "result"), None)
    meta["completed"] = bool(result) and not result.get("is_error") and "error" not in meta
    (run_dir / "transcript.jsonl").write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
    (run_dir / "store_after.txt").write_text(scrubbed(store_after, scrub), encoding="utf-8")
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta


def _completed(run_dir: Path) -> bool:
    meta = run_dir / "meta.json"
    return meta.is_file() and json.loads(meta.read_text(encoding="utf-8")).get("completed") is True


def cmd_build_tree(args: argparse.Namespace) -> int:
    """Extract one commit of a Gaia checkout as a plugin tree."""
    dest = Path(args.dest).resolve()
    if dest.exists():
        print(f"refusing to overwrite {dest}", file=sys.stderr)
        return 1
    commit = subprocess.run(["git", "-C", args.repo, "rev-parse", args.commit],
                            check=True, capture_output=True, text=True).stdout.strip()
    archive = subprocess.run(["git", "-C", args.repo, "archive", "--format=tar", commit],
                             check=True, capture_output=True).stdout
    dest.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    print(json.dumps({"tree": str(dest), "commit": commit,
                      "identity_sha256": sha256_file(dest / "agents" / "gaia-orchestrator.md")}))
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    """Run every probe the given number of times, skipping runs already completed."""
    tree, out = Path(args.plugin_tree).resolve(), Path(args.out).resolve()
    if not (tree / ".claude-plugin" / "plugin.json").is_file():
        print(f"not a plugin tree: {tree}", file=sys.stderr)
        return 1
    if not os.access(tree / "bin" / "gaia", os.X_OK):
        print(f"the tree's CLI cannot be executed, as on a noexec mount: {tree / 'bin' / 'gaia'}",
              file=sys.stderr)
        return 1
    claude = shutil.which("claude")
    if not claude:
        print("claude is not on PATH", file=sys.stderr)
        return 1
    spec = grading.load_probes()
    wanted = set(args.probes.split(",")) if args.probes else None
    if args.smoke:
        jobs = [("SMOKE", SMOKE_PROMPT, out / "runs" / "SMOKE" / "1")]
    else:
        jobs = [(p["id"], p["prompt"], out / "runs" / p["id"] / str(n))
                for p in spec["probes"] if not wanted or p["id"] in wanted
                for n in range(1, args.runs + 1)]
    pending = [job for job in jobs if args.rerun or not _completed(job[2])]
    print(f"{len(jobs) - len(pending)} of {len(jobs)} runs already completed; running {len(pending)}",
          flush=True)

    def work(job: tuple) -> dict:
        try:
            meta = run_one(tree=tree, run_dir=job[2], probe_id=job[0], prompt_template=job[1],
                           spec=spec, build=args.build, claude=claude, model=args.model,
                           agent=args.agent, timeout=args.timeout)
        except Exception as exc:  # noqa: BLE001 -- one broken run must not stop the batch
            meta = {"probe": job[0], "run": job[2].name, "completed": False, "error": repr(exc)[:500]}
        print(json.dumps({k: meta.get(k) for k in
                          ("probe", "run", "session_id", "completed", "error", "model",
                           "orchestrator_tool_surface", "resolved_db")}), flush=True)
        return meta

    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        metas = list(pool.map(work, pending))
    return 0 if all(m.get("completed") for m in metas) else 2


def cmd_export(args: argparse.Namespace) -> int:
    """Copy the completed runs' graded inputs to a record folder and write its record.json."""
    source, dest = Path(args.out).resolve() / "runs", Path(args.dest).resolve()
    tree = Path(args.plugin_tree).resolve()
    spec = grading.load_probes()
    for probe in spec["probes"]:
        for run_dir in sorted((source / probe["id"]).glob("*")) if (source / probe["id"]).is_dir() else []:
            if not _completed(run_dir):
                continue
            target = dest / "runs" / probe["id"] / run_dir.name
            target.mkdir(parents=True, exist_ok=True)
            for name in STORED_FILES:
                shutil.copyfile(run_dir / name, target / name)
            events, _ = reduce_transcript(
                (run_dir / "raw.jsonl").read_text(encoding="utf-8").splitlines(), run_scrub(run_dir, tree))
            (target / "transcript.jsonl").write_text(
                "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
    record = {
        "build": args.build,
        "identity_sha256": sha256_file(tree / "agents" / "gaia-orchestrator.md"),
        "probes_sha256": sha256_file(HERE / "probes.json"),
        "rubric_sha256": sha256_file(HERE / "rubric.md"),
        "scores": grading.grade_runs(dest / "runs", spec),
    }
    (dest / "record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({p: f"{s['passed']}/{s['runs']}" for p, s in record["scores"].items()}))
    return 0


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build-tree", help="extract one commit of a Gaia checkout as a plugin tree")
    build.add_argument("--repo", required=True)
    build.add_argument("--commit", required=True)
    build.add_argument("--dest", required=True)
    build.set_defaults(func=cmd_build_tree)

    run = sub.add_parser("run", help="run the probes against a plugin tree")
    run.add_argument("--plugin-tree", required=True, help="plugin tree the sessions load")
    run.add_argument("--out", required=True, help="folder for run data, outside any Gaia data folder")
    run.add_argument("--build", required=True, help="label of the build under test, such as its commit")
    run.add_argument("--probes", help="comma-separated probe ids; default all")
    run.add_argument("--runs", type=int, default=5)
    run.add_argument("--jobs", type=int, default=3)
    run.add_argument("--timeout", type=int, default=900)
    run.add_argument("--model")
    run.add_argument("--agent", help="main agent, when the tree's settings.json does not select it")
    run.add_argument("--smoke", action="store_true", help="one session with a prompt that is no probe")
    run.add_argument("--rerun", action="store_true", help="run the selected runs again even if completed")
    run.set_defaults(func=cmd_run)

    export = sub.add_parser("export", help="store completed runs and their scores as a record")
    export.add_argument("--plugin-tree", required=True)
    export.add_argument("--out", required=True)
    export.add_argument("--dest", required=True)
    export.add_argument("--build", required=True)
    export.set_defaults(func=cmd_export)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
