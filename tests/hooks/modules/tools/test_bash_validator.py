#!/usr/bin/env python3
"""
Tests for Bash Validator.

Tests the bash command validation system:
1. Safe commands (T0, T1, T2) are allowed
2. Dangerous (T3) commands are blocked with structured block_response
3. Deny list commands are blocked (allowed=False)
4. Compound commands are validated correctly
"""

import sys
import pytest
from pathlib import Path

# Add hooks to path
HOOKS_DIR = Path(__file__).parent.parent.parent.parent.parent / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.tools.bash_validator import BashValidator, validate_bash_command, BashValidationResult
from modules.security.tiers import SecurityTier


@pytest.fixture
def validator():
    """Create BashValidator instance."""
    return BashValidator()


def _from_main_session(validator, command):
    """Validate *command* as Claude Code's main session does: a session and the primary identity, so a T3 seals."""
    return validator.validate(command, session_id="ses-bash-validator", agent_type="claude-code-primary")


def _decision(result):
    return result.block_response["hookSpecificOutput"]["permissionDecision"]


class TestBashValidator:
    """Test BashValidator class."""

    # Safe commands (T0, T1, T2)
    @pytest.mark.parametrize("command", [
        "ls -la",
        "pwd",
        "cat file.txt",
        "kubectl get pods",
        "terraform plan",
        "git status",
    ])
    def test_allows_safe_commands(self, validator, command):
        """Test allows safe read-only commands."""
        result = validator.validate(command)
        assert result.allowed is True
        assert result.tier in [SecurityTier.T0_READ_ONLY, SecurityTier.T1_VALIDATION, SecurityTier.T2_DRY_RUN]

    # T3 commands (blocked by dangerous verb detector with structured response)
    @pytest.mark.parametrize("command", [
        "terraform apply",
        "git push origin main",
    ])
    def test_t3_commands_blocked_by_dangerous_verb_detector(self, validator, command):
        """A T3 command is denied with the approval it can be signed through."""
        result = _from_main_session(validator, command)
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "dangerous" in result.reason.lower() or "t3" in result.reason.lower()
        assert result.block_response is not None
        assert _decision(result) == "deny" and result.approval_id

    def test_mutative_command_is_denied_with_an_approval_id_and_no_nonce(self, validator):
        result = _from_main_session(validator, "terraform apply")
        assert result.allowed is False
        assert result.block_response is not None
        reason = result.block_response["hookSpecificOutput"]["permissionDecisionReason"]
        assert "NONCE:" not in reason
        assert _decision(result) == "deny" and result.approval_id

    def test_a_t3_without_a_requester_is_refused_unsigned(self, validator):
        result = validator.validate("terraform apply")
        assert result.allowed is False and result.approval_id is None
        assert result.rule == "floor.no-requester"

    # Commands blocked by dangerous verb detector (before reaching GitOps validator)
    @pytest.mark.parametrize("command", [
        "kubectl apply -f manifest.yaml",
        "helm install my-release chart/",
    ])
    def test_blocks_mutative_gitops_commands(self, validator, command):
        """Test mutative GitOps commands are blocked by dangerous verb detector."""
        result = _from_main_session(validator, command)
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.reason.startswith("T3 mutative command")
        assert result.block_response is not None and result.approval_id

    def test_blocks_invalid_commit_message(self, validator):
        """Test blocks git commit with invalid format."""
        result = validator.validate("git commit -m 'bad message format'")
        assert result.allowed is False
        assert "commit message" in result.reason.lower() or "conventional" in result.reason.lower()

    # Permanently blocked commands (deny list)
    @pytest.mark.parametrize("command", [
        "aws eks delete-cluster my-cluster",
        "gcloud container clusters delete my-cluster",
        "kubectl delete namespace production",
    ])
    def test_blocks_deny_list_commands(self, validator, command):
        """Test permanently blocked commands from deny list."""
        result = validator.validate(command)
        assert result.allowed is False
        assert "blocked" in result.reason.lower() or "denied" in result.reason.lower()

    def test_blocks_empty_command(self, validator):
        """Test blocks empty command."""
        result = validator.validate("")
        assert result.allowed is False

    def test_blocks_whitespace_command(self, validator):
        """Test blocks whitespace-only command."""
        result = validator.validate("   ")
        assert result.allowed is False


class TestCompoundCommandValidation:
    """Test validation of compound commands."""

    def test_allows_all_safe_compound(self, validator):
        """Test allows compound with all safe parts."""
        result = validator.validate("ls -la && pwd && cat file.txt")
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY

    def test_t3_in_compound_blocked(self, validator):
        """Test compound with T3 part is blocked by dangerous verb detector."""
        result = validator.validate("ls -la && terraform apply")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED

    def test_t3_in_compound_propagates_block_response(self, validator):
        """A cloud CLI chained behind another command is caught by
        cloud_pipe_validator's chaining rule before it ever reaches the
        per-component tier classifier, so the response is a "deny"
        correction (run each command separately), not an "ask" approval.

        terraform is a stage invocation here even though it is not the
        first token of the whole string -- cloud-CLI governance is decided
        per decomposed stage (see cloud_pipe_validator._command_has_cloud_cli_stage),
        which is what closes the `cd x && <cli> ...` gap this test used to miss.
        """
        result = validator.validate("ls -la && terraform apply")
        assert result.allowed is False
        assert result.block_response is not None
        assert result.block_response["hookSpecificOutput"]["permissionDecision"] == "deny"
        assert "chaining" in result.reason.lower()

    def test_a_compound_t3_is_sent_to_a_plan_first_request(self, validator):
        result = _from_main_session(validator, "git commit -m 'feat: test' && git push origin main")
        assert result.allowed is False
        assert _decision(result) == "deny" and "request-set" in result.reason
        assert not result.rule.startswith("floor.")

    def test_blocks_deny_in_compound(self, validator):
        """Test blocks compound with denied command."""
        result = validator.validate("ls -la && kubectl delete namespace production")
        assert result.allowed is False

    def test_blocks_piped_unsafe(self, validator):
        """Test blocks piped command with unsafe part."""
        result = validator.validate("cat file.txt | kubectl delete namespace production")
        assert result.allowed is False

    def test_returns_highest_tier(self, validator):
        """A chained cloud CLI is denied by cloud_pipe_validator regardless
        of whether the specific subcommand is a dry-run -- the "no chaining
        for cloud CLIs" policy is unconditional, not gated on mutation. This
        already held for `terraform plan | grep x` before this fix; the only
        change is that `cd`/`;`/`&&` no longer let it evade detection by
        moving the CLI off the first token of the whole string.
        """
        result = validator.validate("ls -la && terraform plan")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "chaining" in result.reason.lower()


class TestPipeDestinationFallsThroughToAsk:
    """A cloud CLI as pipe DESTINATION is not the same risk as ORIGIN (see
    cloud_pipe_validator._command_has_cloud_pipe_origin): the content
    flowing in cannot be inspected, but there is no native output flag to
    substitute for a CLI that isn't producing the piped output. Security
    must not relax -- the command still requires consent -- only the VEHICLE
    changes: the normal per-component T3/mutative-verb "ask" instead of
    cloud_pipe_validator's categorical, non-approvable "deny". Three fronts,
    each required: destination resolves to ask (not deny); origin is
    unchanged (still deny); and no case among these resolves to allow --
    the third is what would catch a fix that went too far and let a real
    mutation through silently.
    """

    def test_destination_apply_resolves_to_a_signature_not_the_cloud_floor(self, validator):
        """The exact case that motivated the redesign."""
        result = _from_main_session(validator, "kustomize build overlay | kubectl apply -f -")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.block_response is not None
        assert "request-set" in result.reason and not result.rule.startswith("floor.")

    def test_destination_apply_via_echo_manifest_resolves_to_a_signature(self, validator):
        """Security must not relax: arbitrary piped-in content reaching a
        mutative destination CLI still requires consent."""
        result = _from_main_session(validator, 'echo "<manifest>" | kubectl apply -f -')
        assert result.allowed is False
        assert result.block_response is not None
        assert "request-set" in result.reason and not result.rule.startswith("floor.")

    def test_origin_case_unchanged_still_deny(self, validator):
        """The origin direction (kubectl get | grep) is NOT touched by this
        redesign -- the native-flag correction genuinely applies there, so
        it must remain the categorical, non-approvable deny."""
        result = validator.validate("kubectl get pods | grep Error")
        assert result.allowed is False
        assert result.block_response is not None
        assert result.block_response["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_no_destination_case_resolves_to_allow(self, validator):
        """The third, protective front: none of the mutative-destination
        shapes above may end up allowed. Verified together so a regression
        that widens the fall-through too far cannot silently slip past a
        single-case assertion."""
        for cmd in (
            "kustomize build overlay | kubectl apply -f -",
            'echo "<manifest>" | kubectl apply -f -',
            "cat manifest.yaml | kubectl apply -f -",
        ):
            result = validator.validate(cmd)
            assert result.allowed is False, f"{cmd!r} must not be allowed"

    def test_benign_readonly_destination_is_allowed(self, validator):
        """Contrast case: a NON-mutative destination verb (kubectl get, T0)
        genuinely carries no risk from this policy's perspective and may be
        allowed -- confirming the fall-through defers to real classification
        rather than blanket-allowing every destination shape."""
        result = validator.validate("cat file.json | kubectl get pods -o json")
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY


class TestClaudeFooterStripping:
    """Test auto-stripping of Claude-generated commit footers via updatedInput.

    Note: git commit is a mutative command and will be blocked by the dangerous
    verb detector. Footer stripping still happens before the command reaches
    _validate_single_command, so we test the stripping logic directly and verify
    that the block response contains the cleaned command (without footers).
    """

    def test_footer_stripping_occurs_before_validation(self, validator):
        """Test that footer stripping happens before validation.

        git commit is no longer mutative (v5), so the command is allowed.
        Footer stripping still occurs; verify via the internal method and
        that modified_input reflects the stripped command.
        """
        cmd = 'git commit -m "feat(test): add feature\n\nGenerated with Claude Code"'
        result = validator.validate(cmd)
        # git commit is no longer blocked
        assert result.allowed is True
        # Footer stripping still produces modified_input
        if result.modified_input:
            assert "Generated with Claude Code" not in result.modified_input.get("command", "")

    def test_strips_co_authored_by_before_validation(self, validator):
        """Test that Co-Authored-By footer is stripped before validation.

        git commit is no longer mutative (v5), so the command is allowed.
        """
        result = validator.validate('git commit -m "feat(test): add feature\n\nCo-Authored-By: Claude Opus 4.6"')
        assert result.allowed is True

    def test_clean_commit_allowed_in_v5(self, validator):
        """git commit was removed from MUTATIVE_VERBS in v5 -- now allowed."""
        result = validator.validate('git commit -m "feat(api): add endpoint"')
        assert result.allowed is True

    def test_internal_strip_method(self, validator):
        """Test the internal _strip_claude_footers method directly."""
        command = 'git commit -m "feat(test): add feature\n\nGenerated with Claude Code"'
        stripped = validator._strip_claude_footers(command)
        assert "Generated with Claude Code" not in stripped
        assert "feat(test): add feature" in stripped

    def test_internal_strip_co_authored(self, validator):
        """Test the internal _strip_claude_footers strips Co-Authored-By."""
        command = 'git commit -m "feat(test): add feature\n\nCo-Authored-By: Claude Opus 4.6"'
        stripped = validator._strip_claude_footers(command)
        assert "Co-Authored-By" not in stripped
        assert "feat(test): add feature" in stripped

    def test_no_modified_input_for_non_commit_commands(self, validator):
        """Test that non-commit commands don't have modified_input."""
        result = validator.validate("ls -la")
        assert result.allowed is True
        assert result.modified_input is None


class TestClaudeFooterHardening:
    """Detector/stripper alignment + new attribution shapes (Item 4).

    Pins: (a) the detector recognizes everything the stripper removes,
    (b) the robot emoji, the Anthropic model family (Opus/Sonnet/Haiku),
    and Approved-by trailers are covered, and (c) footers carried in a
    repeated ``-m "..."`` argument (no preceding newline) are stripped.
    """

    # ---- Detector / stripper alignment ----

    def test_detector_recognizes_bare_emoji_generated(self, validator):
        """A '🤖 Generated with ...' footer with NO 'Claude Code' text must
        be DETECTED (previously the stripper covered it but the detector
        did not, so the strip never fired)."""
        cmd = 'git commit -m "fix bug\n\n🤖 Generated with the robot"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Generated with" not in stripped
        assert "fix bug" in stripped

    # ---- Robot emoji ----

    def test_bare_robot_emoji_line_stripped(self, validator):
        cmd = 'git commit -m "fix bug\n\n🤖 Claude was here"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "🤖" not in stripped
        assert "fix bug" in stripped

    # ---- Anthropic model family (Opus) ----

    def test_co_authored_by_opus_stripped(self, validator):
        cmd = 'git commit -m "fix\n\nCo-Authored-By: Claude Opus 4.8 <noreply@anthropic.com>"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Opus" not in stripped
        assert "fix" in stripped

    def test_co_authored_with_opus_stripped(self, validator):
        cmd = 'git commit -m "fix\n\nCo-authored-with: Claude Opus"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Opus" not in stripped

    # ---- Approved-by ----

    def test_approved_by_stripped(self, validator):
        cmd = 'git commit -m "fix\n\nApproved-by: Claude"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Approved-by" not in stripped
        assert "fix" in stripped

    # ---- Claude-Session trailer ----

    def test_claude_session_trailer_stripped(self, validator):
        """The 'Claude-Session: https://claude.ai/code/session_...' trailer must
        be DETECTED and STRIPPED, including at the very end of the body (the
        closing-quote look-ahead must be honored)."""
        cmd = (
            'git commit -m "fix bug\n\n'
            "Claude-Session: https://claude.ai/code/session_01EQ9Y5iWs84xD49mVVqTTp3\""
        )
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Claude-Session" not in stripped
        assert "claude.ai/code/session" not in stripped
        assert "fix bug" in stripped
        # The closing quote that terminates the -m value survives.
        assert stripped.rstrip().endswith('"')

    def test_claude_session_url_detected(self, validator):
        """The bare session URL is itself a detection signal even without the
        'Claude-Session:' key prefix."""
        cmd = 'git commit -m "fix\n\nsee https://claude.ai/code/session_abc123"'
        assert validator._detect_claude_footers(cmd) is True

    # ---- Repeated -m argument (no preceding newline) ----

    def test_repeated_m_opus_footer_stripped(self, validator):
        cmd = 'git commit -m "real message" -m "Co-Authored-By: Claude Opus 4.8 <x@y>"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Opus" not in stripped
        assert "Co-Authored-By" not in stripped
        assert "real message" in stripped

    def test_repeated_m_approved_by_stripped(self, validator):
        cmd = "git commit -m 'real' -m 'Approved-by: Claude'"
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Approved-by" not in stripped
        assert "real" in stripped

    def test_repeated_m_emoji_footer_stripped(self, validator):
        cmd = 'git commit -m "real" -m "🤖 Generated with Claude Code"'
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "🤖" not in stripped
        assert "Generated with" not in stripped
        assert "real" in stripped

    def test_repeated_m_claude_session_stripped(self, validator):
        cmd = (
            'git commit -m "real message" '
            '-m "Claude-Session: https://claude.ai/code/session_xyz"'
        )
        assert validator._detect_claude_footers(cmd) is True
        stripped = validator._strip_claude_footers(cmd)
        assert "Claude-Session" not in stripped
        assert "claude.ai/code/session" not in stripped
        assert "real message" in stripped

    # ---- Negative: a genuine "Opus" word is not a footer ----

    def test_real_opus_word_not_flagged(self, validator):
        """'Opus' as a real message word (not in an attribution trailer) must
        NOT trip the detector -- avoids false-stripping real commit text."""
        cmd = 'git commit -m "implement Opus-style retry logic in handler"'
        assert validator._detect_claude_footers(cmd) is False

    # ---- -F file limitation is documented, not implemented ----

    def test_dash_F_file_footer_not_coverable(self, validator):
        """`git commit -F file` carries the message (and any footer) in a file.
        The stripper never rewrites files and leaves the command untouched; a
        footer in the file is refused by publish_attribution_guard instead
        (see test_publish_attribution.py)."""
        cmd = "git commit -F /tmp/commit_msg.txt"
        # No footer text is present in the command string itself.
        stripped = validator._strip_claude_footers(cmd)
        assert stripped == cmd


class TestBashValidationResult:
    """Test BashValidationResult structure."""

    def test_result_has_expected_fields(self, validator):
        """Test result has all expected fields."""
        result = validator.validate("ls -la")
        assert hasattr(result, "allowed")
        assert hasattr(result, "tier")
        assert hasattr(result, "reason")
        assert hasattr(result, "suggestions")

    def test_suggestions_for_blocked(self, validator):
        """Test blocked commands return a structured result with no block_response (exit 2 path)."""
        result = validator.validate("kubectl delete namespace production")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        # Permanently blocked commands use exit 2 (no block_response)
        assert result.block_response is None


class TestConvenienceFunction:
    """Test validate_bash_command convenience function."""

    def test_convenience_function_allows_safe(self):
        """Test convenience function works for safe commands."""
        result = validate_bash_command("ls -la")
        assert result.allowed is True

    def test_convenience_function_blocks_t3_commands(self):
        """Test convenience function blocks dangerous T3 commands."""
        result = validate_bash_command("terraform apply")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.block_response is not None

    def test_convenience_function_blocks_dangerous(self):
        """Test convenience function blocks dangerous commands."""
        result = validate_bash_command("kubectl delete namespace production")
        assert result.allowed is False


class TestMutativeWithActiveGrant:
    """Scenario #3: Mutative command WITH active grant -> allow (passthrough).

    When a valid approval grant exists for a mutative command, the validator
    allows it through. Confirmed grants are already consumed (single-use).
    Unconfirmed grants pass through immediately (GAIA approved); PostToolUse
    confirms and consumes the grant after execution.
    """

    def test_mutative_command_allowed_with_confirmed_grant(self, validator, tmp_path, monkeypatch):
        """A mutative command with a confirmed active grant should be allowed."""
        import time
        from modules.security.approval_grants import ApprovalGrant

        # Create a fake grant that matches the command (already confirmed)
        fake_grant = ApprovalGrant(
            session_id="test-session",
            approved_verbs=["apply"],
            approved_scope="terraform apply",
            granted_at=time.time(),
            ttl_minutes=10,
            used=False,
            confirmed=True,
        )

        # Monkeypatch check_approval_grant to return our fake grant
        monkeypatch.setattr(
            "modules.tools.bash_validator.check_approval_grant",
            lambda cmd, **kwargs: fake_grant,
        )

        fake_grant._db_approval_id = "P-fake"
        monkeypatch.setattr("gaia.store.writer.consume_db_semantic_grant", lambda approval_id: True)

        result = validator.validate("terraform apply")
        assert result.allowed is True
        assert result.tier == SecurityTier.T3_BLOCKED  # tier stays T3 even when granted
        assert "grant confirmed" in result.reason.lower()

    def test_mutative_command_passthrough_with_unconfirmed_grant(self, validator, tmp_path, monkeypatch):
        """A mutative command with an unconfirmed grant should pass through (GAIA approved)."""
        import time
        from modules.security.approval_grants import ApprovalGrant

        # Create a fake grant that matches but is not yet confirmed
        fake_grant = ApprovalGrant(
            session_id="test-session",
            approved_verbs=["apply"],
            approved_scope="terraform apply",
            granted_at=time.time(),
            ttl_minutes=10,
            used=False,
            confirmed=False,
        )

        # Monkeypatch check_approval_grant
        monkeypatch.setattr(
            "modules.tools.bash_validator.check_approval_grant",
            lambda cmd, **kwargs: fake_grant,
        )

        fake_grant._db_approval_id = "P-fake"
        monkeypatch.setattr("gaia.store.writer.consume_db_semantic_grant", lambda approval_id: True)

        result = validator.validate("terraform apply")
        assert result.allowed is True
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "grant active" in result.reason.lower()

    def test_a_grant_whose_consume_did_not_land_runs_nothing(self, validator, monkeypatch):
        """Only the call whose compare-and-set consume landed runs; a lost race asks again."""
        import time
        from modules.security.approval_grants import ApprovalGrant

        fake_grant = ApprovalGrant(
            session_id="test-session", approved_verbs=["apply"], approved_scope="terraform apply",
            granted_at=time.time(), ttl_minutes=10, used=False, confirmed=True,
        )
        fake_grant._db_approval_id = "P-fake"
        monkeypatch.setattr("modules.tools.bash_validator.check_approval_grant", lambda cmd, **kwargs: fake_grant)
        monkeypatch.setattr("gaia.store.writer.consume_db_semantic_grant", lambda approval_id: False)

        assert validator.validate("terraform apply").allowed is False


class TestNonMutativeManagedCLI:
    """Scenario #4: Non-mutative command on managed CLI -> SAFE.

    Commands on managed CLIs (kubectl, terraform, etc.) that are not
    blocked and not mutative should be safe by elimination.
    """

    @pytest.mark.parametrize("command,expected_tier", [
        ("kubectl get pods", SecurityTier.T0_READ_ONLY),
        ("terraform show", SecurityTier.T0_READ_ONLY),
        ("helm list", SecurityTier.T0_READ_ONLY),
        ("aws s3 ls", SecurityTier.T0_READ_ONLY),
        ("gcloud compute instances list", SecurityTier.T0_READ_ONLY),
    ])
    def test_read_only_managed_cli_commands_are_safe(self, validator, command, expected_tier):
        """Read-only commands on managed CLIs should be allowed as T0."""
        result = validator.validate(command)
        assert result.allowed is True
        assert result.tier == expected_tier
        assert result.block_response is None


class TestBlockedCommandsPriority:
    """Test that blocked commands are caught BEFORE cloud_pipe_validator.

    This is the critical bug fix: when a command is permanently blocked
    (e.g., kubectl delete namespace), it must be caught with exit 2
    (no block_response) regardless of whether cloud_pipe_validator would
    also flag it. Exit 2 is reliably honored by Claude Code; exit 0 with
    permissionDecision: "deny" is NOT reliable.
    """

    def test_kubectl_delete_namespace_blocked_without_block_response(self, validator):
        """kubectl delete namespace must be caught by deny list, not cloud_pipe_validator."""
        result = validator.validate("kubectl delete namespace production")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        # CRITICAL: block_response must be None (exit 2 path), not a dict (exit 0 path)
        assert result.block_response is None

    def test_kubectl_delete_namespace_with_or_blocked_reliably(self, validator):
        """The exact bug scenario: kubectl delete namespace with || and 2>&1.

        Previously, cloud_pipe_validator caught `||` as a false-positive pipe
        and returned exit 0 block (unreliable). Now, blocked_commands runs
        first and returns exit 2 (reliable).
        """
        result = validator.validate("kubectl delete namespace test 2>&1 || echo 'blocked'")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_blocked_command_in_compound_caught_early(self, validator):
        """Blocked command as part of compound is caught before cloud_pipe_validator."""
        result = validator.validate("ls -la && kubectl delete namespace production")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_gcloud_cluster_delete_blocked_without_block_response(self, validator):
        """gcloud container clusters delete must use exit 2 path."""
        result = validator.validate("gcloud container clusters delete my-cluster --region us-central1")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_aws_eks_delete_cluster_blocked_without_block_response(self, validator):
        """aws eks delete-cluster must use exit 2 path."""
        result = validator.validate("aws eks delete-cluster --name my-cluster")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_aws_delete_vpc_with_global_flags_still_uses_exit_2(self, validator):
        """Leading AWS flags must not downgrade deny-list enforcement."""
        result = validator.validate(
            "aws --profile prod --region us-east-1 ec2 delete-vpc --vpc-id vpc-123"
        )
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_gcloud_delete_cluster_with_project_flag_still_uses_exit_2(self, validator):
        """Leading gcloud flags must not downgrade deny-list enforcement."""
        result = validator.validate(
            "gcloud --project dev container clusters delete cluster-a --region us-central1"
        )
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_kubectl_delete_namespace_with_context_flag_still_uses_exit_2(self, validator):
        """Leading kubectl flags must not downgrade deny-list enforcement."""
        result = validator.validate(
            "kubectl --context prod --namespace default delete namespace payments"
        )
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert "security policy" in result.reason.lower()
        assert result.block_response is None

    def test_git_force_push_with_git_c_flag_signs_instead_of_exit_2(self, validator):
        """A force push toward the default branch asks for a signature naming what it destroys."""
        result = _from_main_session(validator, "git -C repo push origin main --force")
        assert result.allowed is False
        assert "security policy" not in result.reason.lower()
        assert "Rule: sign.destroys." in result.reason


class TestCloudPipeValidation:
    """Scenario #5: Pipe/chain validation for cloud commands.

    Cloud commands piped to other tools should be caught by
    cloud_pipe_validator when they violate security policy.
    """

    def test_cloud_command_piped_to_tool_blocked(self, validator):
        """Piping cloud output to mutation tools should be blocked."""
        result = validator.validate("kubectl get pods -o json | kubectl apply -f -")
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED

    def test_cloud_command_piped_to_safe_tool_may_be_blocked(self, validator):
        """Cloud commands with pipes trigger cloud_pipe_validator."""
        # Simple cloud pipe -- depends on cloud_pipe_validator rules
        result = validator.validate("gcloud compute instances list | grep prod")
        # This may or may not be blocked depending on cloud_pipe_validator config
        assert isinstance(result, BashValidationResult)


class TestGlobalFlagSafeVariants:
    """Read-only commands with leading flags should stay allowed."""

    def test_git_log_with_worktree_flag_allowed(self, validator):
        result = validator.validate("git -C repo log --oneline")
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY

    def test_kubectl_get_with_context_flag_allowed(self, validator):
        result = validator.validate("kubectl --context prod get pods")
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY

    def test_aws_describe_with_profile_flag_allowed(self, validator):
        result = validator.validate("aws --profile prod ec2 describe-instances")
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY


class TestSafeByElimination:
    """Commands that are not blocked and not mutative are safe by elimination.

    In the simplified pipeline, there is no fail-closed behavior for managed CLIs.
    Unknown commands on kubectl, aws, gcloud, etc. are safe if they don't
    contain a mutative verb.
    """

    @pytest.mark.parametrize("command", [
        "aws foo bar",
        "kubectl foo bar",
        "gcloud foo bar",
        "terraform foo bar",
        "docker ps",
        "git add .",
        "git stash",
    ])
    def test_unknown_and_safe_commands_are_allowed(self, validator, command):
        """Non-blocked, non-mutative commands are safe by elimination."""
        result = validator.validate(command)
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY

    @pytest.mark.parametrize("command", [
        "kubectl apply -f manifest.yaml",
        "glab api -X POST /projects/123/notes",
        "terraform apply",
        "git push origin main",
    ])
    def test_mutative_commands_are_blocked(self, validator, command):
        """Mutative commands still require nonce approval.

        Note: git commit was removed from MUTATIVE_VERBS in v5.
        git push is used instead as a representative git mutative command.
        """
        result = validator.validate(command)
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED


class TestEdgeCases:
    """Test edge cases."""

    def test_handles_long_command(self, validator):
        """Test handles very long commands without crashing and produces a valid result."""
        long_cmd = "ls " + " ".join([f"file{i}" for i in range(1000)])
        result = validator.validate(long_cmd)
        assert isinstance(result, BashValidationResult)
        # ls is read-only regardless of argument count
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY

    def test_handles_special_characters(self, validator):
        """Test handles special characters in commands -- quoted && is not a compound operator."""
        result = validator.validate('echo "hello && world"')
        assert isinstance(result, BashValidationResult)
        # echo with quoted string is safe, && inside quotes is not an operator
        assert result.allowed is True
        assert result.tier == SecurityTier.T0_READ_ONLY


class TestIndirectExecInnerVerb:
    """How a wrapper's payload is gated, split by what the payload DOES.

    A wrapper whose payload only reads still reaches the generic
    indirect-execution confirmation. A wrapper whose payload MUTATES no longer
    stops there: the detector now classifies the payload itself, so the command
    is routed to the approval flow like any other mutation rather than to a
    confirm dialog that happens to name the verb.

    That split is the point. Both outcomes deny and both offer a consent path,
    so the change is not about whether the operator is asked -- it is about
    WHICH layer asks. A real mutation belongs to the approval flow, and reaching
    it only through the wrapper phase meant the same payload went ungated the
    moment it arrived by any route that phase does not see, which is exactly how
    it stayed free inside a command substitution.
    """

    def test_bash_c_mv_routes_to_the_approval_flow(self, validator):
        result = _from_main_session(validator, 'bash -c "mv foo bar"')
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.block_response is not None
        # The payload is shown verbatim, so the operator still sees what runs.
        assert "mv foo bar" in result.reason

    def test_bash_c_rm_routes_to_the_approval_flow(self, validator):
        result = _from_main_session(validator, 'bash -c "rm -rf /tmp/x"')
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.block_response is not None
        assert "rm -rf /tmp/x" in result.reason

    def test_bash_c_non_mutative_uses_generic_reason(self, validator):
        """bash -c 'ls ...' with non-mutative inner keeps the generic message."""
        result = validator.validate('bash -c "ls /tmp"')
        assert result.allowed is False
        assert result.tier == SecurityTier.T2_DRY_RUN
        # Generic fallback -- no specific verb named, no "inner mutative verb" phrase
        assert "inner mutative verb" not in result.reason
        # Generic fallback preserves the word "wrapper" for backward compatibility
        assert "wrapper" in result.reason.lower()

    def test_bash_c_for_loop_with_mv_routes_to_the_approval_flow(self, validator):
        """A mutation inside a compound payload is still the payload's verdict."""
        result = validator.validate('bash -c "for d in *; do mv a b; done"')
        assert result.allowed is False
        assert result.tier == SecurityTier.T3_BLOCKED
        assert result.block_response is not None
