"""A quoted heredoc handed to a Gaia CLI content flag is data, not commands.

Reproduces the refusal the gaia-planner skill hit when saving a plan with
``gaia plan save --content-file=- <<'PLAN'``: the compound validator split the
plan's prose on newlines and denied it as "Compound T3 execution is disabled".
The security half pins that the exemption stays narrow: a heredoc feeding an
interpreter, an unquoted heredoc, or trailing commands after the terminator are
still analysed exactly as before.
"""

import subprocess
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).parent.parent.parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

REAL_PLAN_BODY = (Path(__file__).parent / "fixtures" / "real_plan_body.md").read_text()

METACHAR_BODY = (
    "Step 1; then step 2 | tee out.txt > log && echo done || true\n"
    "Run $(rm -rf /tmp/gaia-heredoc-probe) and `git push origin main` later.\n"
    "Quotes: it's \"fine\" -- git reset --hard and terraform apply are prose.\n"
)


def _validate(command, hook_payload=None):
    from modules.tools.bash_validator import BashValidator

    return BashValidator().validate(
        command, is_subagent=True, session_id="t", agent_type="gaia-planner",
        hook_payload=hook_payload,
    )


def _heredoc(header, delimiter_spelling, delimiter, body):
    return f"{header} <<{delimiter_spelling}\n{body.rstrip(chr(10))}\n{delimiter}"


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    """Run from inside a git checkout, the condition CI runs under.

    The shell-write guard resolves a relative redirect target against the
    working directory, so a body line such as ``> log`` is only refusable
    when that directory is a working tree; from a non-git cwd the refusal
    never fires and the test passes for the wrong reason.
    """
    from modules.security.shell_write_guard import check

    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root)
    assert check("echo x > log")[0] is False, "cwd is not a refusable working tree"
    return root


class TestQuotedHeredocToGaiaContentFlagIsData:
    def test_real_plan_body_passes(self, checkout):
        command = _heredoc(
            "gaia plan save --brief=aprobaciones-agnosticas-al-host --content-file=-",
            "'PLAN'", "PLAN", REAL_PLAN_BODY,
        )
        result = _validate(command)
        assert result.allowed is True, result.reason
        assert result.tier.value != "T3"

    @pytest.mark.parametrize("spelling", ["'PLAN'", '"PLAN"'])
    @pytest.mark.parametrize("flag", ["--content-file=-", "--content-file -"])
    def test_shell_metacharacters_in_body_pass(self, checkout, spelling, flag):
        command = _heredoc(
            f"gaia plan save --brief=b {flag}", spelling, "PLAN", METACHAR_BODY,
        )
        result = _validate(command)
        assert result.allowed is True, result.reason
        assert result.modified_input is None

    def test_prose_redirect_passes_when_the_hook_names_the_checkout(self, checkout):
        command = _heredoc(
            "gaia plan save --brief=b --content-file=- --caller a1", "'PLAN'", "PLAN",
            "Write the summary > notes.md and review it.\n",
        )
        payload = {
            "cwd": str(checkout), "agent_id": "a1", "agent_type": "gaia-planner",
        }
        result = _validate(command, hook_payload=payload)
        assert result.allowed is True, result.reason


HOSTILE_PROSE_BODY = (
    "## Plan v2\n"
    "Route: sync > keycloak; then audit | report && notify || retry.\n"
    "Keep `kubectl delete ns prod` and $(rm -rf /tmp/gaia-heredoc-probe) as prose.\n"
    "It's \"quoted\" -- git push --force origin main is a risk, not a step.\n"
    "Write the summary > notes.md; dd if=/dev/zero of=/dev/sda stays text.\n"
)


class TestPlannerRewriteWithQuotedReasonIsData:
    """The rewrite shape gaia-planner step 6 and step 8 prescribe.

    A first save carries no quoted argument and passed; a rewrite needs
    ``--reason``, whose value is shell-quoted, and the quote alone used to
    disqualify the header so the body fell back to the operator splitter.
    """

    @pytest.mark.parametrize("header", [
        'gaia plan save --brief=b --reason "v2: adds F6; drops R7 > R13" --content-file=-',
        "gaia plan save --brief=b --reason='rewrite | after D126 && gates' --content-file=-",
        'gaia plan save --brief b --reason "body v2" --content-file -',
        'gaia plan change apply b 7 --content-file=-',
        'gaia plan change apply b 7 --workspace "century-inc" --content-file=-',
    ], ids=["double-quoted", "single-quoted-equals", "separate-values",
            "change-apply", "change-apply-quoted-workspace"])
    def test_hostile_prose_body_passes(self, checkout, header):
        command = _heredoc(header, "'PLAN'", "PLAN", HOSTILE_PROSE_BODY)
        result = _validate(command)
        assert result.allowed is True, result.reason
        assert result.tier.value != "T3"
        assert result.modified_input is None


class TestQuotedHeaderGainsNoWiderExemption:
    @pytest.mark.parametrize("header", [
        'python3 - "arg"',
        'bash -s "arg"',
        'psql',
    ], ids=["python-stdin", "bash-stdin", "psql"])
    def test_heredoc_to_a_non_gaia_receiver_is_not_allowed(self, checkout, header):
        command = _heredoc(
            header, "'X'", "X", "import shutil; shutil.rmtree('/tmp/x')\nrm -rf /tmp/x\n",
        )
        result = _validate(command)
        assert result.allowed is False

    @pytest.mark.parametrize("header", [
        'gh pr create --title "t" --body-file -',
        'git commit -F -',
        'git notes add --file=-',
    ], ids=["gh-body-file", "git-commit-file", "git-notes-file"])
    def test_a_message_flag_reads_the_body_as_data(self, checkout, header):
        command = _heredoc(header, "'X'", "X", "import shutil; shutil.rmtree('/tmp/x')\nrm -rf /tmp/x\n")
        result = _validate(command)
        assert result.allowed is True, result.reason

    def test_a_message_flag_leaves_the_command_its_own_verdict(self, checkout):
        result = _validate(_heredoc("git tag -f -a v1 -F -", "'X'", "X", "release notes\n"))
        assert result.allowed is False

    def test_command_chained_after_the_terminator_is_still_analysed(self, checkout):
        command = (
            "gaia plan save --brief=b --reason \"v2\" --content-file=- <<'PLAN'\n"
            "prose; more > prose\nPLAN\nrm -rf /tmp/gaia-heredoc-probe"
        )
        assert _validate(command).allowed is False

    def test_command_chained_before_the_gaia_call_is_still_analysed(self, checkout):
        command = _heredoc(
            "rm -rf /tmp/gaia-heredoc-probe && gaia plan save --reason \"v2\" --content-file=-",
            "'PLAN'", "PLAN", HOSTILE_PROSE_BODY,
        )
        assert _validate(command).allowed is False


class TestCommentBeforeTheOpenerMeansNoHeredoc:
    """Bash ends the line at a word-starting ``#``, so ``<<'PLAN'`` after it opens
    nothing and every following line runs as a command of its own."""

    @pytest.mark.parametrize("header", [
        "gaia plan save --brief=b --content-file=- #",
        "gaia plan save --brief=b --content-file=- #note",
        "gaia plan save --brief=b # --content-file=-",
        "gaia plan save --brief=b --reason 'v2' --content-file=-\t#",
    ])
    def test_body_after_a_comment_is_analysed_as_commands(self, checkout, header):
        command = _heredoc(header, "'PLAN'", "PLAN", "echo pwned > notes.md\n")
        result = _validate(command)
        assert result.allowed is False
        assert "[SHELL_WRITE]" in (result.reason or ""), result.reason

    @pytest.mark.parametrize("header", [
        "gaia plan save --brief=b --reason '#3 rewrite' --content-file=-",
        'gaia plan save --brief=b --reason "#3 rewrite" --content-file=-',
        "gaia plan save --brief=b#2 --reason=v#2 --content-file=-",
    ], ids=["single-quoted", "double-quoted", "mid-word"])
    def test_hash_that_is_not_a_comment_keeps_the_data_treatment(self, checkout, header):
        command = _heredoc(header, "'PLAN'", "PLAN", HOSTILE_PROSE_BODY)
        result = _validate(command)
        assert result.allowed is True, result.reason
        assert result.tier.value != "T3"


class TestRedirectOnTheCommandLineIsStillAWrite:
    def test_redirect_in_the_header_into_the_checkout_is_refused(self, checkout):
        command = _heredoc(
            f"gaia plan save --content-file=- > {checkout}/x", "'P'", "P",
            "prose only\n",
        )
        result = _validate(command)
        assert result.allowed is False
        assert "[SHELL_WRITE]" in (result.reason or ""), result.reason

    def test_redirect_in_the_header_into_claude_settings_is_refused(self, checkout):
        command = _heredoc(
            "gaia plan save --content-file=- > .claude/settings.json", "'P'", "P",
            "prose only\n",
        )
        result = _validate(command)
        assert result.allowed is False
        assert "[PROTECTED_PATH]" in (result.reason or ""), result.reason

    def test_redirect_in_the_header_onto_an_account_path_needs_consent(self, checkout):
        command = _heredoc(
            "gaia plan save --content-file=- > ~/.ssh/authorized_keys", "'P'", "P",
            "prose only\n",
        )
        result = _validate(command)
        assert result.allowed is False
        assert result.tier.value == "T3"

    def test_heredoc_fed_to_sqlite3_is_still_read_by_the_db_guard(self, checkout):
        command = "sqlite3 ~/.gaia/gaia.db <<'SQL'\nUPDATE plans SET status='done';\nSQL"
        result = _validate(command)
        assert result.allowed is False
        assert "sqlite3 CLI is refused on gaia.db" in (result.reason or ""), result.reason


class TestWriteGuardsReadOnlyTheDataHeredocCommandLine:
    """Each guard that runs before the exemption would refuse this prose."""

    @pytest.mark.parametrize("prose", [
        "Never edit it by hand: echo {} > .claude/settings.json is refused.\n",
        "Never run sqlite3 ~/.gaia/gaia.db \"UPDATE plans SET x=1\" > ~/.gaia/gaia.db.log.\n",
        "The manual step is cat key.pub > ~/.ssh/authorized_keys on the host.\n",
    ], ids=["protected-path", "gaia-db", "account-path"])
    def test_prose_naming_a_guarded_destination_passes_as_data(self, checkout, prose):
        command = _heredoc(
            "gaia plan save --brief=b --content-file=-", "'PLAN'", "PLAN", prose,
        )
        result = _validate(command)
        assert result.allowed is True, result.reason
        assert result.tier.value != "T3"

    def test_attribution_prose_in_a_data_heredoc_is_not_a_publish(self, checkout):
        command = _heredoc(
            "gaia plan save --brief=b --content-file=-", "'PLAN'", "PLAN",
            "Step: git commit -m fix\nCo-Authored-By: Claude <noreply@anthropic.com>\n",
        )
        result = _validate(command)
        assert result.allowed is True, result.reason


class TestHeredocFeedingAnInterpreterIsStillCommands:
    @pytest.mark.parametrize("header", ["bash", "sh", "bash -s"])
    def test_rm_rf_fed_to_a_shell_is_not_allowed(self, header):
        command = _heredoc(header, "'X'", "X", "rm -rf /tmp/gaia-heredoc-probe\n")
        assert _validate(command).allowed is False

    def test_quoted_heredoc_piped_into_bash_is_not_allowed(self):
        command = "cat <<'X' | bash\nrm -rf /tmp/gaia-heredoc-probe\nX"
        assert _validate(command).allowed is False

    def test_permanent_deny_floor_reads_only_the_header(self):
        """A body that names a floor command is stored prose, not a run of it."""
        command = _heredoc(
            "gaia plan save --brief=b --content-file=-", "'PLAN'", "PLAN",
            "kubectl delete namespace prod\ngit push --force origin main\n",
        )
        assert _validate(command).allowed is True

    def test_command_after_the_terminator_is_still_analysed(self):
        command = (
            "gaia plan save --brief=b --content-file=- <<'PLAN'\nprose\nPLAN\n"
            "rm -rf /tmp/gaia-heredoc-probe"
        )
        assert _validate(command).allowed is False


class TestUnquotedHeredocGainsNoExemption:
    def test_real_plan_body_unquoted_is_still_split(self):
        command = _heredoc(
            "gaia plan save --brief=aprobaciones-agnosticas-al-host --content-file=-",
            "PLAN", "PLAN", REAL_PLAN_BODY,
        )
        assert _validate(command).allowed is False

    def test_substitution_in_unquoted_body_is_not_allowed(self):
        command = _heredoc(
            "gaia plan save --brief=b --content-file=-", "PLAN", "PLAN",
            "Approach: $(rm -rf /tmp/gaia-heredoc-probe)\n",
        )
        assert _validate(command).allowed is False


class TestDataHeredocHeader:
    def _header(self, command):
        from modules.security.data_heredoc import data_heredoc_header

        return data_heredoc_header(command)

    def test_returns_the_command_without_heredoc(self):
        command = "gaia plan save --brief=b --content-file=- <<'PLAN'\na; b\nPLAN\n"
        assert self._header(command) == "gaia plan save --brief=b --content-file=-"

    @pytest.mark.parametrize("command", [
        "gaia plan save --brief=b --content-file=- <<PLAN\na\nPLAN",
        "bash <<'X'\nrm -rf /tmp/x\nX",
        "python3 - <<'X'\nprint(1)\nX",
        "cat > /tmp/out.md <<'X'\na\nX",
        "gh pr create --body-file - <<'X'\na\nX",
        "gaia plan save --brief=b <<'PLAN'\na\nPLAN",
        "gaia plan save --brief=$B --content-file=- <<'PLAN'\na\nPLAN",
        "gaia plan save --brief=b --content-file=- <<'PLAN' | bash\na\nPLAN",
        "gaia plan save --brief=b --content-file=- <<'PLAN'\na\nnever terminated",
        "gaia plan save --brief=b --content-file=- <<'PLAN'\na\nPLAN\necho more",
        "gaia plan save --reason \"$(rm -rf /x)\" --content-file=- <<'PLAN'\na\nPLAN",
        "gaia plan save --reason \"`id`\" --content-file=- <<'PLAN'\na\nPLAN",
        "gaia plan save --reason \"a\\\"b\" --content-file=- <<'PLAN'\na\nPLAN",
        "gaia plan save --reason \"unterminated --content-file=- <<'PLAN'\na\nPLAN",
        "gaia plan save --reason '--content-file=-' <<'PLAN'\na\nPLAN",
        "gaia plan save --reason \"x\" --content-file=- <<'PLAN' > out\na\nPLAN",
        "gh pr create --title \"t\" --body-file - <<'X'\na\nX",
        "cat \"x\" <<'X'\na\nX",
        "gaia plan save --brief=b --content-file=- # <<'PLAN'\na\nPLAN",
        "gaia plan save --brief=b --reason '' #x --content-file=- <<'PLAN'\na\nPLAN",
    ])
    def test_everything_else_is_not_exempt(self, command):
        assert self._header(command) is None

    @pytest.mark.parametrize("header", [
        'gaia plan save --brief=b --reason "v2; a > b | c && d" --content-file=-',
        "gaia plan save --brief=b --reason='it''s v2' --content-file=-",
        "gaia plan save --brief=b --reason 'say \"$HOME\" `x`' --content-file -",
    ])
    def test_quoted_values_keep_the_header_whole(self, header):
        assert self._header(f"{header} <<'PLAN'\na; b\nPLAN\n") == header
