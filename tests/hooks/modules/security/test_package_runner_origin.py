"""Package runners are signed by where the code comes from, not by the command name.

A script already in the project is signed only when its body changes something
live; a runner is signed when its package would come from a registry; adding a
dependency is signed; a frozen install from the lockfile is not, inside the
caller's own worktree or scratch entry.
"""
import json
import os
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[4] / "hooks"
if str(HOOKS_DIR) not in sys.path:
    sys.path.insert(0, str(HOOKS_DIR))

from modules.security.mutative_verbs import detect_mutative_command  # noqa: E402

SIGNED = True
UNSIGNED = False


@pytest.fixture
def project(tmp_path):
    """A project whose script names say the opposite of what their bodies do,
    a local bin (eslint), declared node and python dependencies, and a
    harmless prepare lifecycle script."""
    (tmp_path / "package.json").write_text(json.dumps({
        "scripts": {
            "deploy": "vite build",
            "live": "kubectl apply -f k8s/",
            "prepare": "tsc -p .",
            "start": "vite",
            "test": "kubectl apply -f k8s/",
            "build": "tsc -p .",
            "postbuild": "kubectl apply -f k8s/",
        },
        "dependencies": {"prettier": "^3.0.0", "prisma": "^5.0.0"},
    }))
    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "eslint").write_text("#!/usr/bin/env node\n")
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nversion = "0.1.0"\n'
        'dependencies = ["ruff>=0.5"]\n'
    )
    return tmp_path


CASES = [
    # 1. A script already in the project: signed only by what its body does.
    ("npm run deploy", UNSIGNED),
    ("bun run deploy", UNSIGNED),
    ("pnpm run deploy", UNSIGNED),
    ("yarn run deploy", UNSIGNED),
    ("yarn deploy", UNSIGNED),
    ("npm run live", SIGNED),
    ("bun run live", SIGNED),
    ("pnpm run live", SIGNED),
    ("yarn run live", SIGNED),
    ("yarn live", SIGNED),
    ("pnpm live", SIGNED),
    ("bun run missing-script", SIGNED),
    # `pnpm deploy` is a pnpm command, not the script of that name.
    ("pnpm deploy", SIGNED),
    ("npm test", SIGNED),
    ("npm t", SIGNED),
    ("npm start", UNSIGNED),
    ("bun live", SIGNED),
    ("bun deploy", UNSIGNED),
    # `build` is harmless, but npm runs `postbuild` right after it.
    ("npm run build", SIGNED),
    ("yarn build", SIGNED),
    # 2. Runners: unsigned only when the binary resolves from the project's
    #    installed node_modules; being declared is not running from the project.
    ("npx eslint .", UNSIGNED),
    ("npx cowsay hello", SIGNED),
    ("npx prettier --check .", SIGNED),
    ("bunx eslint .", UNSIGNED),
    ("bunx cowsay hello", SIGNED),
    ("bun x eslint .", UNSIGNED),
    ("bun x cowsay hello", SIGNED),
    ("npm x eslint .", UNSIGNED),
    ("npm x cowsay hello", SIGNED),
    ("npm exec eslint .", UNSIGNED),
    ("npm exec cowsay hello", SIGNED),
    ("pnpm exec eslint .", UNSIGNED),
    ("pnpm exec cowsay hello", SIGNED),
    ("bun exec eslint .", UNSIGNED),
    ("bun exec cowsay hello", SIGNED),
    # Runners that always fetch from a registry, declared or not.
    ("pnpm dlx prettier --check .", SIGNED),
    ("pnpm dlx cowsay hello", SIGNED),
    ("yarn dlx prettier --check .", SIGNED),
    ("yarn dlx cowsay hello", SIGNED),
    ("pipx run ruff check .", SIGNED),
    ("pipx run cowsay hello", SIGNED),
    ("uvx ruff check .", SIGNED),
    ("uvx pycowsay hello", SIGNED),
    ("npx eslint@9 .", SIGNED),
    # `user/repo` is a GitHub fetch, not a path.
    ("npx user/repo", SIGNED),
    ("pnpm dlx user/repo", SIGNED),
    ("npm exec user/repo", SIGNED),
    # An option's separate value is never the package.
    ("npx --cache /tmp/c cowsay", SIGNED),
    ("npx --prefix /tmp/p cowsay", SIGNED),
    ("npm exec --globalconfig /tmp/g cowsay", SIGNED),
    # An option the runner tables do not know may take the next token as its
    # value, so the package cannot be told apart: fail closed.
    ("pnpm --store-dir /x dlx cowsay", SIGNED),
    ("bunx --some-opt ./x cowsay", SIGNED),
    ("npx --some-opt /tmp/x cowsay", SIGNED),
    ("npx --some-flag eslint .", SIGNED),
    ("npx -y eslint .", UNSIGNED),
    # The runner looks for the binary under its own directory option, not the
    # cwd where eslint happens to be installed.
    ("npx --prefix /nonexistent/p eslint .", SIGNED),
    ("npm -C /nonexistent/p exec eslint .", SIGNED),
    ("bun --cwd /nonexistent/p x eslint .", SIGNED),
    ("npx --prefix . eslint .", UNSIGNED),
    # `uv run` runs in the project, but `--with` fetches from PyPI.
    ("uv run --with requests pytest", SIGNED),
    ("uv run --with ./vendor/lib pytest", UNSIGNED),
    ("uv run pytest", UNSIGNED),
    ("npm exec --yes eslint .", UNSIGNED),
    # `npm cit` is `npm ci` followed by the test script, whose body mutates here.
    ("npm cit", SIGNED),
    ("npm install-ci-test", SIGNED),
    ("npx --package cowsay eslint .", SIGNED),
    ("uvx --from cowsay ruff", SIGNED),
    # 3. Adding a dependency.
    ("npm i left-pad", SIGNED),
    ("npm install left-pad", SIGNED),
    ("npm add left-pad", SIGNED),
    ("bun add left-pad", SIGNED),
    ("pnpm add left-pad", SIGNED),
    ("yarn add left-pad", SIGNED),
    ("npm it left-pad", SIGNED),
    ("npm install-test left-pad", SIGNED),
    # 4. Frozen install from the lockfile versus an install that may rewrite it.
    ("pnpm install --frozen-lockfile=false", SIGNED),
    ("bun install --frozen-lockfile=false", SIGNED),
    ("yarn install --immutable=false", SIGNED),
    ("npm i", SIGNED),
    ("npm install", SIGNED),
    ("bun install", SIGNED),
    ("pnpm install", SIGNED),
    ("yarn install", SIGNED),
    ("yarn", SIGNED),
    # 5. A runner whose package is local still answers for what it runs.
    ("npx prisma migrate deploy", SIGNED),
    # 6. Unsigned only in the shape that provably runs the project's copy.
    #    A repeated directory option: the last value is the one the tool reads.
    ("npx --prefix . --prefix /nonexistent/p eslint .", SIGNED),
    ("npm -C . --prefix /nonexistent/p exec eslint .", SIGNED),
    ("npm --prefix=. --prefix=/nonexistent/p x eslint", SIGNED),
    ("bun --cwd . --cwd /nonexistent/p x eslint .", SIGNED),
    ("pnpm --dir . --dir /nonexistent/p exec eslint .", SIGNED),
    ("npx --prefix /nonexistent/p --prefix . eslint .", UNSIGNED),
    #    npm exec/x read their own options after the package too.
    ("npm exec eslint --prefix /nonexistent/p .", SIGNED),
    ("npm x eslint -C /nonexistent/p .", SIGNED),
    ("npm exec eslint --yes --prefix=/nonexistent/p .", SIGNED),
    ("npm exec eslint --pref /nonexistent/p .", SIGNED),
    ("npm exec -- eslint --fix .", UNSIGNED),
    #    Options outside the known-safe set, even ones that take no value.
    ("npx --ignore-existing eslint .", SIGNED),
    ("npx --userconfig /tmp/u eslint .", SIGNED),
    ("npx --package eslint eslint .", SIGNED),
    ("uv run -w requests pytest", SIGNED),
    ("uv run -wrequests pytest", SIGNED),
    ("uv run --with-requirements requirements.txt pytest", SIGNED),
    ("uv run --group dev --with requests pytest", SIGNED),
    ("uv run --env-file .env --with requests pytest", SIGNED),
    ("uv run --with ./vendor/lib,rich pytest", SIGNED),
    ("uv run --python 3.12 pytest", SIGNED),
    ("uv run --group dev --frozen pytest", UNSIGNED),
    ("uv run -w ./vendor/a,./vendor/b pytest", UNSIGNED),
    # 7. Other spellings of the same runners go through the same rule; an
    #    initializer (`create-<x>`) always comes from the registry.
    ("npm exe cowsay hello", SIGNED),
    ("npm exe eslint .", UNSIGNED),
    ("npm init react-app my-app", SIGNED),
    ("npm innit react-app my-app", SIGNED),
    ("npm create vite", SIGNED),
    ("yarn create vite", SIGNED),
    ("pnpm create vite", SIGNED),
    ("bun create vite", SIGNED),
    ("uv tool run ruff check .", SIGNED),
    ("pnpx eslint .", SIGNED),
    ("bunx --bun cowsay", SIGNED),
    ("bunx --bun eslint .", UNSIGNED),
    #    Package-manager configuration in the environment can redirect any of it.
    ("npm_config_package=cowsay npx eslint .", SIGNED),
    ("NPM_CONFIG_PREFIX=/nonexistent/p npx eslint .", SIGNED),
    ("env npm_config_prefix=/nonexistent/p npx eslint .", SIGNED),
    ("UV_INDEX_URL=https://example.invalid uv run pytest", SIGNED),
    ("PNPM_HOME=/x pnpm exec eslint .", SIGNED),
    ("BUN_CONFIG_REGISTRY=https://example.invalid bunx eslint .", SIGNED),
    ("YARN_ENABLE_SCRIPTS=1 yarn run deploy", SIGNED),
    ("PIP_INDEX_URL=https://example.invalid pip download x", SIGNED),
    ("FOO=1 npx eslint .", UNSIGNED),
    #    npm reads its variables in any case; uv only in upper case.
    ("Npm_Config_Prefix=/nonexistent/p npx eslint .", SIGNED),
    ("npm_CONFIG_package=cowsay npx eslint .", SIGNED),
    ("uv_index_url=https://example.invalid uv run pytest", UNSIGNED),
    #    A bundled `env` flag whose last letter takes a value consumes it.
    ("env -iu HOME npm_config_prefix=/nonexistent/p npx eslint .", SIGNED),
    ("env -iC . npm_config_prefix=/nonexistent/p npx eslint .", SIGNED),
    ("env -iuHOME npm_config_prefix=/nonexistent/p npx eslint .", SIGNED),
    #    `uv run -` reads its program from stdin, like `python3 -`.
    ("uv run -", SIGNED),
    ("uv run --frozen -", SIGNED),
    #    `~name` is a user's home or a package name, not a path.
    ("npx ~evil", SIGNED),
    ("uv run --with ~evil pytest", SIGNED),
    ("uv run --with ~/vendor/lib pytest", UNSIGNED),
]


@pytest.mark.parametrize("command,signed", CASES, ids=[c for c, _ in CASES])
def test_signature_follows_code_origin(project, command, signed):
    assert detect_mutative_command(command, cwd=str(project)).is_mutative is signed


def test_npm_i_and_npm_install_classify_identically(project):
    for args in ("left-pad", "", "--dry-run left-pad"):
        alias = detect_mutative_command(f"npm i {args}", cwd=str(project))
        full = detect_mutative_command(f"npm install {args}", cwd=str(project))
        assert (alias.is_mutative, alias.verb) == (full.is_mutative, full.verb)


@pytest.mark.parametrize("command", [
    "npm run live --prefix harmless --prefix .",
    "npm run live -- --prefix harmless",
])
def test_npm_run_reads_the_package_json_npm_reads(project, command):
    harmless = project / "harmless"
    harmless.mkdir()
    (harmless / "package.json").write_text(json.dumps({"scripts": {"live": "vite"}}))
    assert detect_mutative_command(command, cwd=str(project)).is_mutative is True


@pytest.mark.parametrize("body,signed", [
    ('# /// script\n# dependencies = ["requests"]\n# ///\nprint(1)\n', SIGNED),
    ('# /// script\n# requires-python = ">=3.11"\n# ///\nprint(1)\n', UNSIGNED),
    ("print(1)\n", UNSIGNED),
    ('# /// script\n# "dependencies" = ["requests"]\n# ///\n', SIGNED),
    ("# /// script\n# 'dependencies' = ['requests']\n# ///\n", SIGNED),
    ("# /// script\n" + "# x\n" * 100_000 + '# dependencies = ["requests"]\n# ///\n', SIGNED),
], ids=[
    "inline-dependencies", "inline-metadata-only", "plain", "double-quoted-key",
    "single-quoted-key", "block-past-read-cap",
])
def test_uv_run_script_with_inline_dependencies_is_signed(project, body, signed):
    (project / "tool.py").write_text(body)
    assert detect_mutative_command("uv run tool.py", cwd=str(project)).is_mutative is signed


@pytest.mark.parametrize("command,signed", [
    ("uv --directory {p} run pytest", UNSIGNED),
    ("uv --project {p} run pytest", UNSIGNED),
    ("uv --directory={p} run pytest", UNSIGNED),
    ("uv --directory {p} run tool.py", UNSIGNED),
    ("uv --directory {p} run deploy.py", SIGNED),
    ("uv --directory {p} run kubectl delete pod x", SIGNED),
    ("uv --directory {p} run --with requests pytest", SIGNED),
    ("uv --project {p} run tool.py", SIGNED),
    ("uv --directory $D run pytest", SIGNED),
])
def test_uv_directory_is_where_the_payload_runs(project, tmp_path_factory, command, signed):
    (project / "tool.py").write_text("print(1)\n")
    (project / "deploy.py").write_text("import shutil\nshutil.rmtree('/srv/data')\n")
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    result = detect_mutative_command(command.format(p=project), cwd=str(elsewhere))
    assert result.is_mutative is signed


def test_runner_outside_any_project_is_signed(tmp_path):
    assert detect_mutative_command("npx eslint .", cwd=str(tmp_path)).is_mutative is True


def test_frozen_install_runs_the_project_lifecycle_scripts(project):
    manifest = json.loads((project / "package.json").read_text())
    manifest["scripts"]["postinstall"] = "kubectl apply -f k8s/"
    (project / "package.json").write_text(json.dumps(manifest))
    for command in ("npm ci", "pnpm install --frozen-lockfile"):
        assert detect_mutative_command(command, cwd=str(project)).is_mutative is True


def test_frozen_install_without_a_manifest_is_signed(tmp_path):
    for command in ("npm ci", "npm cit"):
        assert detect_mutative_command(command, cwd=str(tmp_path)).is_mutative is True


@pytest.fixture
def own_entry(tmp_path, monkeypatch):
    """A scratch entry owned by the caller ``aowner01``, and that caller."""
    from gaia.paths import scratch_dir
    from modules.security.mutative_verbs import LocalWorkCaller

    monkeypatch.setenv("GAIA_DATA_DIR", str(tmp_path / "data"))
    entry = Path(os.path.realpath(scratch_dir())) / "aowner01.tok"
    entry.mkdir(parents=True)
    return entry, LocalWorkCaller("aowner01", str(entry))


@pytest.mark.parametrize("command", [
    "npm ci", "bun install --frozen-lockfile", "pnpm install --frozen-lockfile",
    "yarn install --immutable", "pnpm install --frozen-lockfile=true",
])
def test_a_frozen_install_is_free_only_in_the_callers_own_work(own_entry, tmp_path, command):
    entry, caller = own_entry
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    for folder in (entry, elsewhere):
        (folder / "package.json").write_text(json.dumps({"scripts": {"prepare": "tsc -p ."}}))

    assert detect_mutative_command(command, cwd=str(entry), caller=caller).is_mutative is UNSIGNED
    assert detect_mutative_command(command, cwd=str(elsewhere), caller=caller).is_mutative is SIGNED


@pytest.mark.parametrize("scripts,signed", [
    ({"test": "vitest run", "postinstall": "kubectl apply -f k8s/"}, SIGNED),
    ({"test": "vitest run"}, UNSIGNED),
], ids=["mutating-postinstall", "harmless"])
def test_install_ci_test_is_a_frozen_install(own_entry, scripts, signed):
    entry, caller = own_entry
    (entry / "package.json").write_text(json.dumps({"scripts": scripts}))
    assert detect_mutative_command("npm cit", cwd=str(entry), caller=caller).is_mutative is signed
