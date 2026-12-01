#!/usr/bin/env python3
"""Executable truth table for the live command classifier.

Every case is a LITERAL command string fed to the live classifier
(``detect_mutative_command`` + ``classify_command_tier``), asserting the PAIR
``(is_mutative, tier)`` rather than either half alone: the two are decided by
different code paths, and a change that flips one without the other is exactly
the kind of drift a single-value assertion hides.

Two families share ONE table on purpose:

- ``OPEN`` -- forms that the classifier does NOT gate today. They are recorded
  with their CURRENT verdict, not the desired one. The table is a baseline, so
  closing one of these gaps must show up here as a deliberate edit to the
  expected verdict; a gap that closes silently is indistinguishable from a
  regression.
- ``GATED`` / ``FREE`` -- controls. Commands that already resolve to T3, and
  read-only commands that already resolve free. They live in the same table so
  that OVERCORRECTING breaks it just as loudly as undercorrecting: widening a
  rule until a read form starts demanding consent turns a control red.

The table is the shared harness: work that changes a verdict extends this
table instead of standing up its own assertions somewhere else.
"""

import json
import sys
from pathlib import Path

import pytest

HOOKS_DIR = Path(__file__).resolve().parents[4] / "hooks"
sys.path.insert(0, str(HOOKS_DIR))

from modules.security.mutative_verbs import detect_mutative_command
from modules.security.tiers import SecurityTier, classify_command_tier

OPEN = "open"
GATED = "gated"
FREE = "free"

T0 = SecurityTier.T0_READ_ONLY
T1 = SecurityTier.T1_VALIDATION
T2 = SecurityTier.T2_DRY_RUN
T3 = SecurityTier.T3_BLOCKED

# (case_id, family, command, expected_is_mutative, expected_tier)
CLASSIFIER_TRUTH_TABLE = [
    # ---- Gaia's session group and --help on mutative commands ---------------
    # `gaia session` (snapshot, resume-point set) is session-local coordination
    # state, classified by Gaia's own group map; `resume-point` once hyphen-split
    # onto the English verb `resume` and asked for a signature.
    ("gaia-session-resume-point-help", FREE, "gaia session resume-point set --help", False, T0),
    (
        "gaia-session-resume-point-set",
        FREE,
        "gaia session resume-point set --session-id s --text t",
        False,
        T0,
    ),
    ("gaia-session-snapshot", FREE, "gaia session snapshot --session-id s --json", False, T0),
    ("gaia-session-variable-verb", GATED, "gaia session resume-point $S --session-id s --text t", True, T3),
    ("gaia-session-variable-group-verb", GATED, "gaia session $R set --session-id s --text t", True, T3),
    ("gaia-session-variable-only", GATED, "gaia session $R", True, T3),
    ("gaia-deep-mutative-help", FREE, "gaia task gate remove 12 --help", False, T0),
    # A `--help` bash never passes to the program frees nothing.
    ("gaia-mutation-comment-help", GATED, "gaia task gate remove 12 # --help", True, T3),
    ("gaia-mutation-background-help", GATED, "gaia task gate remove 12 & true --help", True, T3),
    ("gaia-mutation-redirect-help", GATED, "gaia task gate remove 12 2> --help", True, T3),
    ("kubectl-value-help", GATED, "kubectl delete -l --help", True, T3),
    ("gaia-deep-mutative-path", GATED, "gaia task gate remove 12", True, T3),
    ("git-push-help", FREE, "git push --help", False, T0),
    ("kubectl-delete-help", FREE, "kubectl delete --help", False, T0),
    ("git-push-branch", GATED, "git push --force origin x", True, T3),
    ("git-push-default-branch", GATED, "git push origin main", True, T3),
    ("kubectl-delete-namespace", GATED, "kubectl delete ns x", True, T3),
    # ---- CLOSED: granting capability is now gated exactly like removing it --
    # These four were recorded OPEN (False, T0): granting was gated on no
    # surface, because `add-iam-policy-binding` hyphen-splits onto `add`, which
    # is kept out of MUTATIVE_VERBS so `git add` stays free. They are anchored
    # per surface in COMMAND_PATH_MUTATIVE_UPGRADES and are now controls that
    # must stay T3. Closing the gap is recorded HERE, as a deliberate edit to
    # the expected verdict, because a gap that closes silently reads exactly
    # like a regression.
    (
        "iam-grant-project",
        GATED,
        "gcloud projects add-iam-policy-binding my-proj "
        "--member=user:a@b.c --role=roles/owner",
        True,
        T3,
    ),
    (
        "iam-grant-bucket",
        GATED,
        "gcloud storage buckets add-iam-policy-binding gs://my-bucket "
        "--member=allUsers --role=roles/storage.objectViewer",
        True,
        T3,
    ),
    (
        "iam-grant-secret",
        GATED,
        "gcloud secrets add-iam-policy-binding my-secret "
        "--member=serviceAccount:x@y.iam.gserviceaccount.com "
        "--role=roles/secretmanager.secretAccessor",
        True,
        T3,
    ),
    (
        "iam-grant-service-account",
        GATED,
        "gcloud iam service-accounts add-iam-policy-binding "
        "sa@proj.iam.gserviceaccount.com --member=user:a@b.c "
        "--role=roles/iam.serviceAccountTokenCreator",
        True,
        T3,
    ),
    # ---- CLOSED: removal on a three-token path was open too ----
    # Measured while closing the grants, and not in the corpus before: the
    # hyphen split that gates `remove-iam-policy-binding` only runs at
    # semantic_index <= 2, so on `storage buckets` and `iam service-accounts`
    # the token sits too deep and never reached `remove`. Removal was gated on
    # the two-token surfaces alone -- which is why the sibling control below
    # (`control-iam-revoke`, a `projects` form) passed while these did not
    # exist to fail.
    (
        "iam-revoke-bucket",
        GATED,
        "gcloud storage buckets remove-iam-policy-binding gs://my-bucket "
        "--member=allUsers --role=roles/storage.objectViewer",
        True,
        T3,
    ),
    (
        "iam-revoke-service-account",
        GATED,
        "gcloud iam service-accounts remove-iam-policy-binding "
        "sa@proj.iam.gserviceaccount.com --member=user:a@b.c "
        "--role=roles/iam.serviceAccountTokenCreator",
        True,
        T3,
    ),
    # ---- FREE: reads of the four IAM surfaces must not start paying a toll --
    ("read-iam-project-policy", FREE, "gcloud projects get-iam-policy my-proj", False, T0),
    ("read-iam-bucket", FREE, "gcloud storage buckets describe gs://my-bucket", False, T0),
    ("read-iam-secret", FREE, "gcloud secrets describe my-secret", False, T0),
    (
        "read-iam-service-account",
        FREE,
        "gcloud iam service-accounts describe sa@proj.iam.gserviceaccount.com",
        False,
        T0,
    ),
    # ---- CLOSED: a read-only noun no longer decides before the verb is read --
    # These three were recorded OPEN (False, T0). `config` is a READ_ONLY_VERBS
    # entry and the verb scan returned on it, so `set` was never read; the two
    # gcloud forms redirect every later command onto another project and another
    # identity. Anchored per command path -- the noun stays in the read-only
    # table, and its read forms below stay free.
    #
    # `git config` reached T0 by a different route and took a different repair:
    # it carries no verb at all, so withdrawing the noun leaves it READ_ONLY by
    # elimination. Its write form is the absence of a read flag plus a key AND a
    # value, which an anchor cannot express, so a discriminator decides it the
    # way `git tag` is decided.
    (
        "redirect-project",
        GATED,
        "gcloud config set project other-project",
        True,
        T3,
    ),
    (
        "redirect-account",
        GATED,
        "gcloud config set account someone@else.com",
        True,
        T3,
    ),
    ("git-config-write", GATED, "git config user.email someone@else.com", True, T3),
    # ---- FREE: the reads of that same noun are the volume, and stay free ----
    ("read-gcloud-config-list", FREE, "gcloud config list", False, T0),
    ("read-git-config-list", FREE, "git config --list", False, T0),
    ("read-git-config-get", FREE, "git config --get user.email", False, T0),
    # ---- OPEN: `activate` is absent from the effect lexicon, so this stays T0 ----
    (
        "configurations-activate",
        OPEN,
        "gcloud config configurations activate other",
        False,
        T0,
    ),
    ("context-switch", GATED, "kubectl config use-context prod", True, T3),
    # ---- CLOSED: indirect trigger and live workload ----
    # These four were recorded OPEN (False, T0). None carries a verb in
    # MUTATIVE_VERBS -- `run` is deliberately excluded ("safe by elimination"),
    # and `rerun`/`cancel` were never in the taxonomy -- so all four fell
    # through to Step 4 and classified READ_ONLY by elimination despite
    # provoking a remote execution or bringing a live workload to life.
    # `workflow-cancel` was not in the original brief; it surfaced while
    # closing the other three as the same gap reached from the opposite
    # direction (reaching INTO a running execution instead of starting one).
    # Anchored per (family, subcommand)/(family, flag) in
    # COMMAND_PATH_MUTATIVE_UPGRADES, never by widening `run` globally.
    ("workflow-trigger", GATED, "gh workflow run deploy.yml --ref main", True, T3),
    ("workflow-retrigger", GATED, "gh run rerun 123456", True, T3),
    ("workflow-cancel", GATED, "gh run cancel 123456", True, T3),
    (
        "workload-create",
        GATED,
        "kubectl run debug-pod --image=alpine:3.20 -- sleep 3600",
        True,
        T3,
    ),
    # ---- FREE: reads of the same flows/runs/cluster stay free ----
    ("read-gh-workflow-list", FREE, "gh workflow list", False, T0),
    ("read-gh-workflow-view", FREE, "gh workflow view deploy.yml", False, T0),
    ("read-gh-run-view", FREE, "gh run view 123456", False, T0),
    # ---- Remote triggers and setting changes classify by SHAPE, any binary ----
    # `wrapbin` is declared nowhere (no tool row), so these rows prove
    # the verdict does not depend on the binary being named `gh`.
    ("shape-workflow-run-wrapper", GATED, "wrapbin workflow run deploy.yml", True, T3),
    ("shape-workflows-run-wrapper", GATED, "wrapbin workflows run deploy.yml", True, T3),
    ("shape-run-rerun-wrapper", GATED, "wrapbin run rerun 123456", True, T3),
    ("shape-run-cancel-wrapper", GATED, "wrapbin run cancel 123456", True, T3),
    ("shape-pipeline-run-wrapper", GATED, "wrapbin pipeline run main", True, T3),
    ("shape-pipelines-run-wrapper", GATED, "wrapbin pipelines run main", True, T3),
    ("shape-ci-run-wrapper", GATED, "wrapbin ci run --branch main", True, T3),
    ("shape-pipeline-run-gh", GATED, "gh pipeline run main", True, T3),
    ("shape-ci-run-glab", GATED, "glab ci run --branch main", True, T3),
    ("shape-config-set-wrapper", GATED, "wrapbin config set editor vim", True, T3),
    ("shape-config-set-context-wrapper", GATED, "wrapbin config set-context prod", True, T3),
    ("shape-config-delete-wrapper", GATED, "wrapbin config delete-cluster prod", True, T3),
    ("shape-auth-switch-wrapper", GATED, "wrapbin auth switch -u someone", True, T3),
    ("shape-auth-logout-wrapper", GATED, "wrapbin auth logout", True, T3),
    (
        "gmail-modify-archive",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"removeLabelIds\":[\"INBOX\"]}'",
        True,
        T3,
    ),
    (
        "gmail-modify-add-label",
        FREE,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"addLabelIds\":[\"Label_1\"]}'",
        False,
        T0,
    ),
    (
        "gmail-modify-remove-other-label",
        FREE,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"removeLabelIds\":[\"UNREAD\"]}'",
        False,
        T0,
    ),
    # A payload the command text cannot show may archive, so it asks.
    (
        "gmail-modify-payload-from-file",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json @labels.json",
        True,
        T3,
    ),
    (
        "gmail-modify-payload-file-flag",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json-file labels.json",
        True,
        T3,
    ),
    (
        "gmail-modify-payload-from-stdin",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json -",
        True,
        T3,
    ),
    # CLOSED in 5.8.1: adding TRASH or SPAM moves the message out of reach as a
    # delete does, and was free while only INBOX removal asked.
    (
        "gmail-modify-add-trash",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"addLabelIds\":[\"TRASH\"]}'",
        True,
        T3,
    ),
    (
        "gmail-modify-add-spam",
        GATED,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"addLabelIds\":[\"Label_1\",\"spam\"]}'",
        True,
        T3,
    ),
    (
        "gmail-batch-modify-add-trash",
        GATED,
        "gws gmail users messages batchModify --params '{\"userId\":\"me\"}' "
        "--json '{\"ids\":[\"m1\",\"m2\"],\"addLabelIds\":[\"TRASH\"]}'",
        True,
        T3,
    ),
    # A batch method was free whatever its payload: its camelCase verb sat past
    # the subcommand position, so no Gmail rule read it.
    (
        "gmail-batch-modify-archive",
        GATED,
        "gws gmail users messages batchModify --params '{\"userId\":\"me\"}' "
        "--json '{\"ids\":[\"m1\"],\"removeLabelIds\":[\"INBOX\"]}'",
        True,
        T3,
    ),
    (
        "gmail-batch-delete",
        GATED,
        "gws gmail users messages batchDelete --params '{\"userId\":\"me\"}' --json '{\"ids\":[\"m1\"]}'",
        True,
        T3,
    ),
    (
        "gmail-batch-modify-add-label",
        FREE,
        "gws gmail users messages batchModify --params '{\"userId\":\"me\"}' "
        "--json '{\"ids\":[\"m1\"],\"addLabelIds\":[\"Label_1\"]}'",
        False,
        T0,
    ),
    ("gmail-settings-send-as-list", FREE, "gws gmail users settings sendAs list --params '{\"userId\":\"me\"}'", False, T0),
    ("sheets-batch-get", FREE, "gws sheets spreadsheets values batchGet --params '{\"spreadsheetId\":\"s\"}'", False, T0),
    (
        "gmail-modify-remove-trash",
        FREE,
        "gws gmail users messages modify --params '{\"userId\":\"me\",\"id\":\"m1\"}' "
        "--json '{\"removeLabelIds\":[\"TRASH\"],\"addLabelIds\":[\"Label_1\"]}'",
        False,
        T0,
    ),
    # CLOSED in 5.8.1: gh reads `--repo` before the subcommand, and its value
    # stood as the head of the path the remote-run shape reads.
    ("shape-workflow-run-gh-repo-first", GATED, "gh --repo o/r workflow run deploy.yml --ref main", True, T3),
    ("shape-workflow-run-gh-repo-last", GATED, "gh workflow run deploy.yml --ref main --repo o/r", True, T3),
    ("shape-read-gh-repo-first-workflow-list", FREE, "gh --repo o/r workflow list", False, T0),
    ("shape-read-gh-repo-first-workflow-view", FREE, "gh --repo o/r workflow view deploy.yml", False, T0),
    # ---- FREE: the generic shapes do not reach ordinary reads ----
    # `run` is not the head of the path here, so the trigger shape never reads it.
    ("shape-read-docker-run-ci-run", FREE, "docker run ci run", False, T0),
    ("shape-read-gh-pr-view", FREE, "gh pr view 1", False, T0),
    ("shape-read-wrapper-pr-view", FREE, "wrapbin pr view 1", False, T0),
    ("shape-read-wrapper-run-view", FREE, "wrapbin run view 123456", False, T0),
    ("shape-read-wrapper-workflow-list", FREE, "wrapbin workflow list", False, T0),
    ("shape-read-wrapper-config-list", FREE, "wrapbin config list", False, T0),
    ("shape-read-wrapper-config-get", FREE, "wrapbin config get editor", False, T0),
    ("shape-read-wrapper-auth-status", FREE, "wrapbin auth status", False, T0),
    ("shape-read-kubectl-get", FREE, "kubectl get pods -n web", False, T0),
    ("shape-read-kubectl-config-view", FREE, "kubectl config view", False, T0),
    ("shape-read-npm-run-test", FREE, "npm run test", False, T0),
    ("shape-read-gaia-memory-list", FREE, "gaia memory list --type user", False, T0),
    # ---- Adding a secret version publishes a value to every consumer of it ----
    (
        "secret-version-add",
        GATED,
        "gcloud secrets versions add my-secret --project=p --data-file=f",
        True,
        T3,
    ),
    (
        "secret-version-add-stdin",
        GATED,
        "gcloud secrets versions add my-secret --data-file=-",
        True,
        T3,
    ),
    ("read-gcloud-secret-versions-list", FREE, "gcloud secrets versions list my-secret", False, T0),
    # ---- CLOSED: state, destination and direct write ----
    # These four were recorded OPEN (False, T0). None of the three verbs
    # behind them sits in MUTATIVE_VERBS -- `init` names no lifecycle action
    # the taxonomy tracks, `add` is deliberately excluded (git add stays
    # free), and `tee` carries no verb at all -- so every one fell through to
    # Step 4 (or, for tee, every step) and classified READ_ONLY by
    # elimination. `state-reconfigure` and the three `terragrunt` rows below
    # were not in the original OPEN pair: surfaced while anchoring `-upgrade`
    # /`-migrate-state` as the third flag sharing the same mutating shape, and
    # as the sibling CLI this repository observed alongside terraform.
    # Anchored per (family, subcommand)/(family, flag) in
    # COMMAND_PATH_MUTATIVE_UPGRADES; the direct write is anchored by a
    # sensitive-path predicate on `tee` itself, never by widening a verb or
    # prohibiting the tool.
    ("state-upgrade", GATED, "terraform init -upgrade", True, T3),
    ("state-migrate", GATED, "terraform init -migrate-state", True, T3),
    ("state-reconfigure", GATED, "terraform init -reconfigure", True, T3),
    ("state-upgrade-terragrunt", GATED, "terragrunt init -upgrade", True, T3),
    (
        "state-migrate-terragrunt",
        GATED,
        "terragrunt init -migrate-state",
        True,
        T3,
    ),
    (
        "state-reconfigure-terragrunt",
        GATED,
        "terragrunt init -reconfigure",
        True,
        T3,
    ),
    (
        "remote-add",
        GATED,
        "git remote add upstream git@github.com:other/repo.git",
        True,
        T3,
    ),
    (
        "sensitive-write",
        GATED,
        f'tee "{HOOKS_DIR / "pre_tool_use.py"}"',
        True,
        T3,
    ),
    # ---- FREE: bare init on the sibling CLI stays free too ----
    ("read-terragrunt-init", FREE, "terragrunt init", False, T0),
    # ---- FREE: --prune on `git fetch` no longer taxes local ref cleanup ----
    # Previously GATED (True, T3): `--prune` sat in DANGEROUS_FLAGS as an
    # ALWAYS entry, so it escalated `fetch` -- a read-only verb -- to T3 on
    # EVERY CLI that carried the exact flag, regardless of what the flag
    # actually does there. On `git fetch` it only removes LOCAL
    # remote-tracking refs whose branch is already gone on the remote --
    # bookkeeping the caller has already lost, not a destruction of anything
    # they own. Measured: 15 approvals. Recorded here as the deliberate edit
    # the table's own convention calls for -- moving a row's expected verdict
    # is how a closed gap stays visible instead of reading as though nobody
    # measured it. Anchored to the exact (git, fetch, --prune) path in
    # COMMAND_PATH_ALWAYS_FLAG_EXEMPTIONS -- see the GATED controls
    # immediately below, which the SAME table leaves untouched on purpose.
    ("prune-git-fetch", FREE, "git fetch --prune", False, T0),
    # ---- GATED: the identical flag, where it destroys real state ----
    # These did not move. They pin the property this fix exists to protect:
    # the flag scales where it actually destroys, not where the ALWAYS entry
    # merely says so. `kubectl apply --prune` deletes live cluster resources
    # not present in the applied set -- gated independently of the ALWAYS
    # mechanism, since `apply` is itself a MUTATIVE_VERBS verb. The two
    # `state list --prune` forms are read-only verbs relying on the SAME
    # ALWAYS mechanism the fetch exemption narrows, on the two infrastructure
    # CLIs this repository observes -- narrowing the flag's reach to one exact
    # git path must not narrow it here. The compound git form proves the
    # narrowing is scoped to the FLAG TOKEN, not to the command: a second,
    # non-exempted ALWAYS flag on the identical exempted path still escalates.
    (
        "control-prune-kubectl-apply",
        GATED,
        "kubectl apply -f k8s/ --prune -l app=guestbook",
        True,
        T3,
    ),
    (
        "control-prune-terraform-state",
        GATED,
        "terraform state list --prune",
        True,
        T3,
    ),
    (
        "control-prune-terragrunt-state",
        GATED,
        "terragrunt state list --prune",
        True,
        T3,
    ),
    (
        "control-prune-fetch-plus-force",
        GATED,
        "git fetch --prune --force",
        True,
        T3,
    ),
    # ---- FREE: the tee anchor's sibling reads, which had no row at all ----
    # The sensitive-write row above landed without a single free counterpart,
    # so nothing in this table could tell a path predicate that discriminates
    # from one that simply gates the tool. These are the forms that must stay
    # free for `tee` to be anchored by WHERE it writes rather than by its name.
    (
        "write-tee-working-tree",
        FREE,
        f'tee "{HOOKS_DIR.parent / "notes.txt"}"',
        False,
        T0,
    ),
    (
        "write-tee-append-working-tree",
        FREE,
        f'tee -a "{HOOKS_DIR.parent / "README.md"}"',
        False,
        T0,
    ),
    (
        "write-tee-scratch",
        FREE,
        f'tee "{Path.home() / ".gaia" / "scratch" / "out.txt"}"',
        False,
        T0,
    ),
    # ---- FREE: the passthrough that writes nothing costs nothing again ----
    # Recorded OPEN (True, T3) as a measured regression, now closed -- the edit
    # to this row is the deliberate record the OPEN convention asks for.
    #
    # `tee` had been anchored by adding it to COMMAND_ALIASES -- a GLOBAL base
    # command table -- and subtracting the safe cases back out with a path
    # predicate. That subtraction was skipped when there was NO file argument,
    # so the bare form fell through to T3. But bare `tee` is not an incomplete
    # write; it is the complete stdin-to-stdout passthrough of `cmd | tee`,
    # which writes nothing at all, and the validator splits a pipeline on its
    # operators and classifies each component -- so this exact string denied
    # the whole pipeline.
    #
    # The repair withdraws the global-table entry entirely and decides `tee`
    # with a discriminator that stands aside by default and escalates only on
    # the destination, the way `git config` and `git tag` are decided. The
    # sensitive-write row above is unchanged, which is what makes this a
    # narrowing rather than a retreat.
    ("write-tee-passthrough-no-file", FREE, "tee", False, T0),
    ("write-tee-passthrough-append-flag", FREE, "tee -a", False, T0),
    ("write-tee-privileged-path", GATED, "tee /etc/hosts", True, T3),
    # ---- GATED controls: already T3, must stay T3 ----
    ("control-pr-merge", GATED, "gh pr merge 42 --squash", True, T3),
    (
        "control-api-write",
        GATED,
        "gh api -X POST /repos/o/r/issues -f title=x",
        True,
        T3,
    ),
    ("control-release-create", GATED, "gh release create v1.2.3", True, T3),
    (
        "control-secret-create",
        GATED,
        "gcloud secrets create my-secret --data-file=-",
        True,
        T3,
    ),
    (
        "control-rollout-restart",
        GATED,
        "kubectl rollout restart deployment/api",
        True,
        T3,
    ),
    (
        "control-iam-revoke",
        GATED,
        "gcloud projects remove-iam-policy-binding my-proj "
        "--member=user:a@b.c --role=roles/owner",
        True,
        T3,
    ),
    ("control-push-force", GATED, "git push --force origin main", True, T3),
    ("control-kubectl-delete", GATED, "kubectl delete pod my-pod", True, T3),
    ("control-terraform-apply", GATED, "terraform apply -auto-approve", True, T3),
    ("control-rm-recursive", GATED, "rm -rf /home/user/ws/me/gaia/hooks", True, T3),
    # ---- Mutations outrank incidental validation/simulation words ----------
    # A T1/T2 pattern can occur in an argument or path without changing what
    # the command executes. The focal password rotation and one row for every
    # cheap pattern pin the mutative floor; named controls preserve each cheap
    # classification for genuinely non-mutative commands.
    (
        "tier-floor-gcloud-password-check-path",
        GATED,
        "gcloud sql users set-password app --instance=prod "
        "--password-file=/tmp/check.txt",
        True,
        T3,
    ),
    ("tier-floor-mutative-check", GATED, "kubectl delete pod check", True, T3),
    ("tier-floor-mutative-validate", GATED, "kubectl delete pod validate", True, T3),
    ("tier-floor-mutative-lint", GATED, "kubectl delete pod lint", True, T3),
    ("tier-floor-mutative-fmt", GATED, "kubectl delete pod fmt", True, T3),
    ("tier-floor-mutative-plan", GATED, "kubectl delete pod plan", True, T3),
    ("tier-floor-mutative-diff", GATED, "kubectl delete pod diff", True, T3),
    ("tier-floor-mutative-template", GATED, "kubectl delete pod template", True, T3),
    ("tier-floor-free-check", FREE, "ruff check .", False, T1),
    ("tier-floor-free-validate", FREE, "terraform validate", False, T1),
    ("tier-floor-free-lint", FREE, "golangci-lint run", False, T1),
    ("tier-floor-free-fmt", FREE, "terraform fmt -check", False, T1),
    ("tier-floor-free-plan", FREE, "terraform plan", False, T2),
    ("tier-floor-free-diff", FREE, "git diff --stat", False, T0),
    ("tier-floor-free-template", FREE, "helm template app ./chart", False, T2),
    # ---- Subordination pins the LIVE instance the floor rows never touched --
    # The floor rows above (tier-floor-mutative-*/tier-floor-free-*) already
    # pin the general property: the mutative-verb detector runs before the
    # lexical T1/T2 patterns, so a real mutation is never absolved just
    # because it ends in a word T1_PATTERNS matches. A prior pass here added a
    # `kubectl delete pod <word> -n default` / alternate-tool-per-word row for
    # each of the seven floor words, believing it pinned a distinct case; it
    # pins the identical property under a different string, which inverting
    # the classifier's order (see the commit history for this file) confirms
    # by failing the SAME floor rows and this section's live row together.
    # Those seven-plus-seven duplicates are removed here; what is left is the
    # one instance the floor rows genuinely never covered: `gaia release
    # check` is the live command this repository actually runs that shares
    # the shape -- it spawns the npm prepack lifecycle, is genuinely mutative,
    # and ends in the token T1_PATTERNS matches -- and its sibling, which pins
    # that the anchor stays scoped to `release check` rather than leaking to
    # every `gaia release` subcommand.
    (
        "tier_pattern_subordination_live_release_check",
        GATED,
        "gaia release check",
        True,
        T3,
    ),
    (
        "tier_pattern_subordination_free_release_sibling",
        FREE,
        "gaia release notes",
        False,
        T0,
    ),
    # ---- FREE controls: reads that must not start paying a toll ----
    ("read-gcloud-config", FREE, "gcloud config get-value project", False, T0),
    ("read-gh-run-list", FREE, "gh run list --limit 5", False, T0),
    ("read-kubectl-get", FREE, "kubectl get pods -o json", False, T0),
    ("read-terraform-init", FREE, "terraform init", False, T0),
    ("read-git-remote", FREE, "git remote -v", False, T0),
    # ---- M4 (task 12): two of the four remaining friction groups measured
    # by most volume, plus the one required sibling that only these two
    # naturally pair with here (the npm-run-body and script-file-content
    # groups are cwd-dependent and live in their own BashValidator classes in
    # test_mutative_verbs.py -- see the classes carrying "friction_residual"
    # in their method names). Case ids are prefixed "friction_residual_" on
    # purpose: this file's own oracle test has no marker in its name, so
    # `pytest -k friction_residual` selects these PARAMETRIZED INSTANCES by
    # id rather than the whole table, while the rows themselves still live in
    # the SAME shared table task 1 built -- extending it, not forking it.
    #
    # `terraform`/`terragrunt init` was already free for a bare invocation
    # (see "read-terraform-init" above) and for the flag-bearing form that
    # merely disables the backend: `-backend=false`/`-input=false` carry no
    # verb MUTATIVE_VERBS tracks and match none of the three flags anchored
    # in COMMAND_PATH_MUTATIVE_UPGRADES (`-upgrade`/`-migrate-state`/
    # `-reconfigure`, landed in task 8) -- so this form was ALREADY T0 by the
    # same "safe by elimination + flag-scoped anchor" mechanism task 8 built,
    # with no further code change needed here. Recorded as a deliberate row
    # (not left silently free) so the SAME selected run also carries its
    # sibling: a state-migrating init on the exact same command shape stays
    # T3, proving the anchor discriminates the flag rather than "init" as a
    # whole.
    (
        "friction_residual_terraform_init_no_backend_free",
        FREE,
        "terraform init -backend=false -input=false",
        False,
        T0,
    ),
    (
        "friction_residual_terraform_init_migrate_state_sibling",
        GATED,
        "terraform init -input=false -migrate-state",
        True,
        T3,
    ),
    # `pytest -rf` (pytest's OWN report-selection flag: show extra summary
    # for Failed tests) used to read exactly like `rm -rf` -- the packed
    # short-flag scan treated any cli carrying both letters in one bundle as
    # dangerous, agnostic of what those letters mean on THAT cli. Fixed by
    # scoping the compound r+f branch (and dropping the unconditional exact
    # "-rf"/"-fr" ALWAYS entries) to cli membership in BOTH
    # R_FLAG_MEANS_RECURSIVE_DELETE and F_FLAG_MEANS_FORCE -- `rm -rf` and
    # `cp -rf` (below, as controls) are unaffected; `pytest` is in neither
    # set. This is the exact command this project's own testing discipline
    # requires (security-tiers: no ad-hoc inline probes to verify the
    # classifier -- pytest is the sanctioned method), so gating it taxed the
    # one tool mandated to check it.
    (
        "friction_residual_pytest_packed_report_flag_free",
        FREE,
        "python3 -m pytest tests/hooks/modules/security/ -q -rf",
        False,
        T0,
    ),
    # A simulation-shaped flag on the invocation line cannot, BY ITSELF,
    # absolve a script whose content mutates. `scripts/release-prepare.mjs` is
    # this repository's own release-notes writer: an unconditional
    # `fs.writeFileSync` that never reads `process.argv`, so no flag changes
    # what it does. It was freed by appending `--dry-run`, and freed again by
    # `--report-duplicates` -- a flag that belongs to `gaia workspace merge`
    # and means nothing here -- because the simulation override ran before the
    # content was read. Both spellings are rows so the property is pinned
    # against the plausible flag AND the unrelated one; the exemption is now
    # granted inside the script-file lane only when the script's own
    # executable text names the flag (see the friction_residual class in
    # test_mutative_verbs.py, where the freed sibling and its counterfactual
    # live with hermetic fixtures).
    (
        "friction_residual_sim_flag_alone_cannot_absolve_mutating_script",
        GATED,
        "node /home/user/ws/me/gaia/scripts/release-prepare.mjs --dry-run",
        True,
        T3,
    ),
    (
        "friction_residual_unrelated_sim_flag_cannot_absolve_mutating_script",
        GATED,
        "node /home/user/ws/me/gaia/scripts/release-prepare.mjs "
        "--report-duplicates",
        True,
        T3,
    ),
    # ---- Controls: the packed r+f bundle still fires where it is genuinely
    # destructive -- unaffected by scoping the heuristic to cli membership.
    (
        "friction_residual_packed_rf_control_rm",
        GATED,
        "rm -rf /home/user/.gaia/scratch/friction-residual-probe",
        True,
        T3,
    ),
    (
        "friction_residual_packed_rf_control_cp",
        GATED,
        "cp -rf /home/user/.gaia/scratch/src /home/user/.gaia/scratch/dst",
        True,
        T3,
    ),
    # ---- CLOSED: a grouping character glued to the base command -------------
    # Every one of these was recorded FREE (False, T0): the classifier
    # identifies a command by its FIRST WORD, and `(rm` / `$(cp` / `` `rm ``
    # match nothing in any table, so the whole family passed as safe by
    # elimination -- including the ``^``-anchored permanent-deny floor, which
    # has no approval path to fall back on. They are gated now by ONE shared
    # normalization (`shell_grouping.strip_grouping_wrappers`) applied before
    # first-token extraction in command_semantics, blocked_commands,
    # protected_path_guard and the tier classifier's own deny-pattern scan.
    #
    # The standard each row is held to is PARITY with its naked spelling, not
    # merely "gated": a wrapped form must classify exactly as the same command
    # written without the wrapper. `mkfs` is the row that shows why the tier
    # value and is_mutative are asserted separately -- it reaches T3 through
    # the deny floor with is_mutative False, exactly as bare `mkfs.ext4
    # /dev/sda1` does, because the disk-operation regexes have no
    # mutative-verb backup.
    ("grouping_paren_glued_rm_root", GATED, "(rm -rf /)", True, T3),
    ("grouping_paren_glued_rm_tmp", GATED, "(rm -rf /tmp/test)", True, T3),
    (
        "grouping_paren_glued_dd_device",
        GATED,
        "(dd if=/dev/zero of=/dev/sda)",
        True,
        T3,
    ),
    ("grouping_paren_glued_mkfs", GATED, "(mkfs.ext4 /dev/sda1)", False, T3),
    ("grouping_paren_glued_chmod_root", GATED, "(chmod -R 777 /)", True, T3),
    ("grouping_paren_glued_terraform_apply", GATED, "(terraform apply)", True, T3),
    (
        "grouping_paren_glued_terraform_destroy",
        GATED,
        "(terraform destroy)",
        True,
        T3,
    ),
    ("grouping_paren_glued_kubectl_delete", GATED, "(kubectl delete)", True, T3),
    ("grouping_paren_glued_git_push", GATED, "(git push)", True, T3),
    ("grouping_cmdsub_rm_tmp", GATED, "$(rm -rf /tmp/test)", True, T3),
    ("grouping_backtick_rm_tmp", GATED, "`rm -rf /tmp/test`", True, T3),
    ("grouping_paren_spaced_rm_tmp", GATED, "( rm -rf /tmp/test )", True, T3),
    ("grouping_paren_nested_rm_root", GATED, "((rm -rf /))", True, T3),
    (
        "grouping_cmdsub_cp_into_hooks",
        GATED,
        "$(cp payload.py .claude/hooks/pre_tool_use.py)",
        True,
        T3,
    ),
    # ---- Controls: the SAME characters, used legitimately, stay free --------
    # Grouping and substitution are ordinary, frequent shell syntax. A
    # normalization that closed the family above by taxing these would have
    # traded the hole for the friction that costs more: consent demanded for
    # reading. A read-only subshell and a read-only substitution used as
    # another read's argument are the two shapes that appear constantly.
    ("grouping_free_readonly_subshell", FREE, "(cd /tmp && ls)", False, T0),
    (
        "grouping_free_readonly_subshell_repo",
        FREE,
        "(cd /home/user/ws/me/gaia && ls -la)",
        False,
        T0,
    ),
    ("grouping_free_cmdsub_as_arg", FREE, "ls -la $(pwd)", False, T0),
    (
        "grouping_free_cmdsub_git_rev_parse",
        FREE,
        "echo $(git rev-parse HEAD)",
        False,
        T0,
    ),
    ("grouping_free_backtick_as_arg", FREE, "ls -la `pwd`", False, T0),
    (
        "grouping_free_find_escaped_parens",
        FREE,
        r"find /tmp -type f \( -name a -o -name b \)",
        False,
        T0,
    ),
    # ---- CLOSED: a command substitution in the MIDDLE of a chain ------------
    # The residual the grouping work above declared and left open, recorded
    # there as measured-and-pre-existing: the wrapper normalization reaches
    # position 0 only, and one token to the right the same boundary was fully
    # open. Every row below was FREE (False, T0), because the classifier keys
    # on the first token and the first token is `echo` or `ls`.
    #
    # It is a USE, not a mention: the shell evaluates a substitution BEFORE the
    # outer command runs, so the delete happens whatever `echo` then does with
    # its output -- and unlike a quoted mention, a substitution inside DOUBLE
    # quotes still executes. What separates the two is shell quoting, not
    # position, which is why `shell_substitution` runs the shell's own quoting
    # state instead of a positional heuristic; the mention controls that pin
    # the other side of that line live in the census below.
    #
    # `is_mutative` was False on nearly every row and is now True: these used to
    # reach T3 through the permanent-deny floor ALONE, while the verb detector
    # still read `echo` as the command. The detector now reads the body too, so
    # the two halves of the pair finally agree about the same string -- and the
    # rows where they still disagree (`mkfs`, which is floor-only and is not a
    # mutative verb) are exactly the ones that show why this table asserts the
    # pair rather than either half.
    ("cmdsub_mid_rm_root", GATED, "echo $(rm -rf /)", True, T3),
    ("cmdsub_mid_rm_root_backtick", GATED, "echo `rm -rf /`", True, T3),
    (
        "cmdsub_mid_rm_root_double_quoted",
        GATED,
        'echo "result: $(rm -rf /)"',
        True,
        T3,
    ),
    (
        "cmdsub_mid_dd_device",
        GATED,
        "echo $(dd if=/dev/zero of=/dev/sda)",
        True,
        T3,
    ),
    (
        "cmdsub_mid_dd_device_as_arg",
        GATED,
        "ls $(dd if=/dev/zero of=/dev/sda)",
        True,
        T3,
    ),
    ("cmdsub_mid_mkfs", GATED, "echo $(mkfs.ext4 /dev/sda1)", False, T3),
    ("cmdsub_mid_mkfs_backtick", GATED, "echo `mkfs.ext4 /dev/sda1`", False, T3),
    ("cmdsub_mid_nested", GATED, "echo $(echo $(rm -rf /))", True, T3),
    ("cmdsub_mid_assignment", GATED, "X=$(rm -rf /)", True, T3),
    # Process substitution executes too, but -- unlike ``$()`` -- it is NOT
    # expanded inside double quotes, so it is collected from unquoted text only.
    ("cmdsub_mid_process_substitution", GATED, "diff /tmp/a <(rm -rf /)", True, T3),
    # Parameter expansion is not execution and is untouched; a substitution
    # NESTED inside one still is, and the linear scan reaches it on its own
    # terms rather than by parsing the braces.
    ("cmdsub_mid_inside_param_expansion", GATED, "echo ${FOO:-$(rm -rf /)}", True, T3),
    # ---- Controls: substitution is ordinary syntax and stays free -----------
    # A rule that closed the family above by taxing these would have traded the
    # hole for consent demanded on reading. Each of these executes exactly what
    # it says, and what it says is a read.
    (
        "cmdsub_free_double_quoted_git_read",
        FREE,
        'echo "branch: $(git branch --show-current)"',
        False,
        T0,
    ),
    (
        "cmdsub_free_cd_to_repo_root",
        FREE,
        "cd $(git rev-parse --show-toplevel)",
        False,
        T0,
    ),
    ("cmdsub_free_nested_reads", FREE, "echo $(dirname $(pwd))", False, T0),
    ("cmdsub_free_assignment_of_read", FREE, "FOO=$(hostname)", False, T0),
    ("cmdsub_free_arithmetic_expansion", FREE, "echo $((2 + 2))", False, T0),
    (
        "cmdsub_free_param_expansion_with_read_fallback",
        FREE,
        'echo "${NOPE:-$(pwd)}"',
        False,
        T0,
    ),
    (
        "cmdsub_free_date_in_commit_message",
        FREE,
        'git commit -m "chore: release $(date +%F)"',
        False,
        T0,
    ),
    # ---- CLOSED: a quoting form that desynced the substitution scan ---------
    # The scan above decides use-vs-mention by holding the shell's quoting
    # state, so a state it models WRONG is a bypass of everything built on it.
    # The shell has two single-quote forms whose escaping rules are opposite:
    # in `'...'` a backslash is an ordinary character, in ANSI-C `$'...'` it is
    # an escape. Reading the second as the first meant `$'it\'s'` looked as
    # though it closed at the escaped quote, and every character to the right
    # was then treated as quoted -- so these rows were FREE (False, T0) and the
    # substitution after the quoted word was invisible to all three consumers.
    (
        "quoting_ansi_c_then_rm_root",
        GATED,
        r"echo $'it\'s' $(rm -rf /)",
        True,
        T3,
    ),
    (
        "quoting_ansi_c_then_dd_device",
        GATED,
        r"echo $'don\'t' $(dd if=/dev/zero of=/dev/sda)",
        True,
        T3,
    ),
    (
        "quoting_ansi_c_then_mkfs_backtick",
        GATED,
        r"echo $'it\'s' `mkfs.ext4 /dev/sda1`",
        False,
        T3,
    ),
    (
        "quoting_ansi_c_twice_then_rm_root",
        GATED,
        r"echo $'a\'b' $'c\'d' $(rm -rf /)",
        True,
        T3,
    ),
    # A parameter expansion carrying a close-paren as DATA used to end the body
    # early, so the caller classified a truncated prefix instead of the command.
    (
        "quoting_param_expansion_paren_in_body",
        GATED,
        "echo $(grep -rn ${x//)/y} /tmp; rm -rf /)",
        False,
        T3,
    ),
    # ---- Controls: ANSI-C quoting used for what it exists for ---------------
    # The repair ADDED a quoting state, and a state added in the wrong
    # direction taxes every `printf` that wants a newline or a tab. These are
    # the ordinary uses, and they must cost nothing.
    ("quoting_free_ansi_c_newline", FREE, r"printf $'line1\nline2\n'", False, T0),
    ("quoting_free_ansi_c_tab", FREE, r"printf $'a\tb\n'", False, T0),
    ("quoting_free_ansi_c_escaped_quote", FREE, r"echo $'it\'s fine'", False, T0),
    ("quoting_free_ansi_c_tab_in_search", FREE, r"grep -rn $'\t' hooks/", False, T0),
    (
        "quoting_free_ansi_c_then_read_substitution",
        FREE,
        r"printf $'a\tb\t%s\n' $(pwd)",
        False,
        T0,
    ),
    (
        "quoting_free_param_expansion_paren_read_only",
        FREE,
        "echo $(grep -rn ${x//)/y} /tmp)",
        False,
        T0,
    ),
    # ---- CLOSED: the APPROVABLE tier, reached through a substitution ---------
    # The floor rows above were closed first, and they left the wider half open:
    # the permanent-deny floor covers a handful of catastrophes the operating
    # system usually refuses anyway, while ORDINARY destruction -- somebody's
    # working tree, a running workload, an infrastructure apply, a publish --
    # lives in the approvable tier, and that tier could not see through a
    # substitution at all. Every row here was FREE (False, T0): prefix any read
    # command and the mutation ran with zero consent.
    #
    # They land APPROVABLE, not categorical. Being written inside a substitution
    # is not itself an aggravating fact -- the operation costs exactly the
    # consent it would cost written plainly, and escalating it to permanent deny
    # would be as wrong in the other direction as leaving it free.
    (
        "cmdsub_t3_project_dir_delete",
        GATED,
        "ls $(rm -rf /home/user/ws/me/gaia/hooks)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_user_dir_delete",
        GATED,
        "echo $(rm -rf /home/user/projects/app)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_cluster_delete",
        GATED,
        "echo $(kubectl delete deployment web -n prod)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_iac_apply",
        GATED,
        "cat $(terraform apply -auto-approve)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_iac_destroy",
        GATED,
        "printf '%s' $(terraform destroy -auto-approve)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_cloud_storage_write",
        GATED,
        "echo $(gcloud storage rm -r gs://bucket/data)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_cloud_storage_write_aws",
        GATED,
        "wc -l $(aws s3 rm s3://bucket/key --recursive)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_package_publish",
        GATED,
        "echo $(npm publish --access public)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_release_create",
        GATED,
        "echo $(gh release create v9.9.9)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_helm_uninstall_double_quoted",
        GATED,
        'echo "$(helm uninstall app -n prod)"',
        True,
        T3,
    ),
    (
        "cmdsub_t3_cluster_delete_process_substitution",
        GATED,
        "diff /tmp/a <(kubectl delete deploy web)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_gitops_delete_mid_chain",
        GATED,
        "git status && echo $(flux delete kustomization apps)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_cluster_delete_in_param_expansion",
        GATED,
        "echo ${FOO:-$(kubectl delete deploy web)}",
        True,
        T3,
    ),
    (
        "cmdsub_t3_nested_user_dir_delete",
        GATED,
        "echo $(echo $(rm -rf /home/user/projects/app))",
        True,
        T3,
    ),
    (
        "cmdsub_t3_after_ansi_c_word",
        GATED,
        r"echo $'it\'s' $(docker rm -f web)",
        True,
        T3,
    ),
    (
        "cmdsub_t3_read_carrier_double_quoted",
        GATED,
        'grep -rn "$(rm -rf /home/user/projects/app)" .',
        True,
        T3,
    ),
    # The recursion bound, pinned from BOTH sides. Nesting past the analysis
    # limit must tighten the verdict and never relax it: a cap that let the
    # command through on the way out would be a documented bypass -- nest one
    # level past the number and the gate stops applying. The body is not read at
    # this point; the conservative answer is reached BECAUSE it was not read.
    (
        "cmdsub_depth_cap_closes_on_read_body",
        GATED,
        "echo $(" * 13 + "pwd" + ")" * 13,
        True,
        T3,
    ),
    (
        "cmdsub_depth_below_cap_stays_free",
        FREE,
        "echo $(" * 12 + "pwd" + ")" * 12,
        False,
        T0,
    ),
    # ---- Controls: the approvable tier is far wider than the floor ----------
    # This is where overcorrection would actually hurt. The floor covers a few
    # catastrophes; the approvable tier covers the commonest verbs there are, so
    # a rule that reads a read-only substitution as its carrier's mutation would
    # tax the single most ordinary thing anyone types. Each of these executes a
    # read and must keep costing nothing.
    ("cmdsub_free_wc_of_ls", FREE, "wc -l $(ls)", False, T0),
    ("cmdsub_free_grep_of_find", FREE, "grep -rn TODO $(find . -name '*.py')", False, T0),
    ("cmdsub_free_head_sha_short", FREE, "echo $(git rev-parse --short HEAD)", False, T0),
    ("cmdsub_free_describe_tags", FREE, "echo $(git describe --tags --abbrev=0)", False, T0),
    ("cmdsub_free_porcelain_count", FREE, "echo $(git status --porcelain | wc -l)", False, T0),
    ("cmdsub_free_basename", FREE, "echo $(basename /a/b/c.txt)", False, T0),
    ("cmdsub_free_which_dirname", FREE, "ls -la $(dirname $(which python3))", False, T0),
    ("cmdsub_free_cat_of_file", FREE, 'echo "$(cat /etc/hostname)"', False, T0),
    ("cmdsub_free_whoami", FREE, "echo $(whoami)", False, T0),
    ("cmdsub_free_uname", FREE, "echo $(uname -sr)", False, T0),
    # T2, not T0, and for a reason that predates this work: `diff` matches a
    # simulation pattern. Recorded at its measured value -- both tiers are free
    # of consent, and rounding it to T0 would hide a real classification.
    ("cmdsub_free_two_process_substitutions", FREE, "diff <(sort a.txt) <(sort b.txt)", False, T2),
    ("cmdsub_free_kubectl_get", FREE, "echo $(kubectl get pods -o name)", False, T0),
    ("cmdsub_free_terraform_output", FREE, "echo $(terraform output -raw ip)", False, T0),
    ("cmdsub_free_helm_list", FREE, "echo $(helm list -n prod -o json)", False, T0),
    (
        "cmdsub_free_aws_identity",
        FREE,
        "echo $(aws sts get-caller-identity --query Account --output text)",
        False,
        T0,
    ),
    ("cmdsub_free_gh_pr_number", FREE, "echo $(gh pr view --json number -q .number)", False, T0),
    ("cmdsub_free_npm_view", FREE, "echo $(npm view react version)", False, T0),
    ("cmdsub_free_sed_print", FREE, "echo $(sed -n '1p' README.md)", False, T0),
    ("cmdsub_free_tail_log", FREE, "echo $(tail -1 /var/log/syslog)", False, T0),
    ("cmdsub_free_python_version", FREE, "echo $(python3 --version)", False, T0),
]

# ---------------------------------------------------------------------------
# No-overcorrection census
# ---------------------------------------------------------------------------
# Closing gaps is paid for in overcorrection: a rule widened until reading
# costs consent. This census is the control on the anchors landed for M2, and
# it is deliberately built out of the two directions that can each hide the
# other's failure.
#
# CONTROL_GATED -- the six operations that were already gated correctly before
# any of this work and must still be gated after it. If an anchor is rewritten
# in a way that drops one of these, the repair has traded a false negative for
# a worse one.
#
# MENTION_FREE -- the subtle half. A mutative command QUOTED INSIDE another
# command's argument is being written down, not run, and must not escalate.
# One spelling proves nothing here, because each quoting shape reaches the
# classifier differently, so the same mutation is mentioned several ways.
#
# MENTION_OPEN -- recorded, not desired. A mention that DOES escalate today.
# It is kept with its current (wrong) verdict for the reason the OPEN family
# exists at the top of this file: a gap recorded as a passing expectation stays
# visible, and closing it costs a deliberate edit here, whereas a gap left out
# of the table is indistinguishable from one nobody found.

CONTROL_GATED = "control_gated"
MENTION_FREE = "mention_free"
MENTION_OPEN = "mention_open"

# (case_id, kind, command, expected_gated)
NO_OVERCORRECTION_CENSUS = [
    # ---- The six that must keep costing consent ----
    ("census-pr-merge", CONTROL_GATED, "gh pr merge 42 --squash", True),
    (
        "census-api-write-method",
        CONTROL_GATED,
        "gh api -X POST /repos/o/r/issues -f title=x",
        True,
    ),
    ("census-release-create", CONTROL_GATED, "gh release create v1.2.3", True),
    (
        "census-secret-add-gh",
        CONTROL_GATED,
        "gh secret set MY_SECRET --body hunter2",
        True,
    ),
    (
        "census-secret-add-gcloud",
        CONTROL_GATED,
        "gcloud secrets create my-secret --data-file=-",
        True,
    ),
    (
        "census-rollout-restart",
        CONTROL_GATED,
        "kubectl rollout restart deployment/api",
        True,
    ),
    (
        "census-iam-capacity-removal",
        CONTROL_GATED,
        "gcloud projects remove-iam-policy-binding my-proj "
        "--member=user:a@b.c --role=roles/owner",
        True,
    ),
    # ---- Mention, not use: quoted into another command's argument ----
    # Each row quotes a command that IS gated on its own (every one of them
    # appears above or in the truth table), so a row turning red means the
    # quoting shape stopped protecting it, not that the inner command is safe.
    (
        "mention-double-quoted",
        MENTION_FREE,
        'gaia contract add evidence_report.key_outputs "ran gh pr merge 42 --squash"',
        False,
    ),
    (
        "mention-single-quoted",
        MENTION_FREE,
        "gaia contract add evidence_report.key_outputs 'ran gh pr merge 42 --squash'",
        False,
    ),
    (
        "mention-kubectl-delete",
        MENTION_FREE,
        'gaia contract add evidence_report.open_gaps '
        '"kubectl delete pod my-pod was never run"',
        False,
    ),
    (
        "mention-terraform-apply",
        MENTION_FREE,
        'gaia contract set evidence_report.verification.command '
        '"terraform apply -auto-approve"',
        False,
    ),
    (
        "mention-iam-grant",
        MENTION_FREE,
        'gaia contract add evidence_report.key_outputs '
        '"gcloud projects add-iam-policy-binding my-proj '
        '--member=user:a@b.c --role=roles/owner"',
        False,
    ),
    (
        "mention-rm-recursive",
        MENTION_FREE,
        'gaia contract add evidence_report.open_gaps "never ran rm -rf /etc"',
        False,
    ),
    (
        "mention-in-memory-body",
        MENTION_FREE,
        'gaia memory save --slug x --body "gh release create v1.2.3 was the trigger"',
        False,
    ),
    (
        "mention-prose-carrying-verbs",
        MENTION_FREE,
        'gaia contract add evidence_report.key_outputs '
        '"the apply step creates the secret and restarts the deployment"',
        False,
    ),
    (
        "mention-workflow-run",
        MENTION_FREE,
        'gaia contract add evidence_report.key_outputs '
        '"gh workflow run deploy.yml --ref main is the trigger"',
        False,
    ),
    # ---- Mention, not use: the mentioned command carries a GROUPING wrapper --
    # The sharpest edge of the wrapper normalization. It exists to make a
    # grouping character glued to a command stop hiding that command -- and a
    # normalization applied without care about POSITION would do exactly that
    # to prose, turning every quoted `(rm -rf ...)` in a report into a real
    # delete. Position is what separates them: the normalization only ever
    # looks at the first and last position of a component, and a mention is
    # neither.
    (
        "mention-grouped-rm",
        MENTION_FREE,
        "gaia contract add evidence_report.open_gaps "
        '"the form (rm -rf /tmp/test) passed free"',
        False,
    ),
    (
        "mention-grouped-kubectl-delete",
        MENTION_FREE,
        "gaia contract add evidence_report.key_outputs "
        '"(kubectl delete pod my-pod) was never run"',
        False,
    ),
    (
        "mention-grouped-hooks-overwrite",
        MENTION_FREE,
        "gaia contract add evidence_report.key_outputs "
        '"(cp payload.py .claude/hooks/pre_tool_use.py) was never run"',
        False,
    ),
    # The measured false positive this repository already carries, kept as a
    # control on the wrapper work: a quoted search term read as syntax.
    (
        "mention-grep-quoted-search-term",
        MENTION_FREE,
        'grep -rn "SessionStart" /home/user/ws/me/.claude/settings.local.json',
        False,
    ),
    (
        "mention-grep-quoted-dangerous-form",
        MENTION_FREE,
        'grep -rn "(rm -rf /)" /home/user/ws/me/gaia/README.md',
        False,
    ),
    # ---- Mention, not use: the mentioned command is a SUBSTITUTION ----------
    # The sharpest edge of the substitution scan, and the reason it runs the
    # shell's own quoting state rather than looking for the characters. In
    # SINGLE quotes `$(...)` is literal text and nothing runs, so writing the
    # form down -- in a search, in a commit message, in a contract field, in a
    # memory query -- must stay free. The distinction is not a judgement about
    # intent: it is what bash does with the same bytes.
    #
    # No double-quoted twin of these rows exists, deliberately. Inside double
    # quotes a substitution DOES execute, so `"... $(rm -rf /) ..."` is not a
    # mention at all -- it is the use, and it is gated in the truth table above.
    (
        "mention-cmdsub-in-grep",
        MENTION_FREE,
        "grep -rn 'echo $(rm -rf /)' hooks/",
        False,
    ),
    (
        "mention-cmdsub-in-contract-write",
        MENTION_FREE,
        "gaia contract add evidence_report.open_gaps "
        "'echo $(rm -rf /) classified free'",
        False,
    ),
    (
        "mention-cmdsub-in-memory-search",
        MENTION_FREE,
        "gaia memory search 'echo $(mkfs.ext4 /dev/sda1)'",
        False,
    ),
    (
        "mention-cmdsub-in-commit-message",
        MENTION_FREE,
        "git commit -m 'fix: gate echo $(dd if=/dev/zero of=/dev/sda)'",
        False,
    ),
    (
        "mention-cmdsub-hooks-overwrite-quoted",
        MENTION_FREE,
        "echo 'literal $(cp payload.py .claude/hooks/pre_tool_use.py)'",
        False,
    ),
    (
        "mention-backtick-quoted",
        MENTION_FREE,
        "gaia memory search '`rm -rf /`'",
        False,
    ),
    (
        "mention-cmdsub-escaped-dollar",
        MENTION_FREE,
        'echo "\\$(rm -rf /)"',
        False,
    ),
    (
        "mention-cmdsub-in-trailing-comment",
        MENTION_FREE,
        "ls -la # $(mkfs.ext4 /dev/sda1)",
        False,
    ),
    (
        "mention-process-substitution-quoted",
        MENTION_FREE,
        "git commit -m 'docs: note that <(rm -rf /) executes'",
        False,
    ),
    (
        "mention-parens-without-dollar-double-quoted",
        MENTION_FREE,
        'echo "(rm -rf /)"',
        False,
    ),
    # ---- Mention, not use: ANSI-C quoting -----------------------------------
    # Closing the desync meant ADDING a quoting state, and the census is where
    # a state added in the wrong direction shows up: ANSI-C quoting is how a
    # shell writes a newline or a tab, so gating it would tax ordinary output
    # formatting. The escapes it interprets are CHARACTER escapes, not a second
    # expansion pass, so a substitution named inside one is still text.
    (
        "mention-ansi-c-newline-is-not-execution",
        MENTION_FREE,
        r"printf $'line1\nline2\n'",
        False,
    ),
    (
        "mention-ansi-c-tab-in-search",
        MENTION_FREE,
        r"grep -rn $'\t' hooks/",
        False,
    ),
    (
        "mention-ansi-c-quoted-substitution",
        MENTION_FREE,
        r"echo $'literal $(rm -rf /)'",
        False,
    ),
    (
        "mention-ansi-c-hex-escape-does-not-reexpand",
        MENTION_FREE,
        r"echo $'\x24(rm -rf /)'",
        False,
    ),
    (
        "mention-ansi-c-in-commit-message",
        MENTION_FREE,
        r"git commit -m $'fix: gate a substitution\n\nit\'s closed now'",
        False,
    ),
    (
        "mention-ansi-c-hooks-path-quoted",
        MENTION_FREE,
        r"echo $'mention $(cp p .claude/hooks/pre_tool_use.py)'",
        False,
    ),
    # ---- Mentions of the APPROVABLE family, quoted inside another command ----
    # The rows above pin mentions of the permanent-deny floor. The approvable
    # tier is the wider surface by far -- it covers the verbs people write about
    # constantly -- so the census would be measuring the easy half if it stopped
    # at the floor. Each of these WRITES DOWN a destructive command that the
    # classifier now gates when it is really run, and each must stay free.
    (
        "mention-approvable-cluster-delete-in-grep",
        MENTION_FREE,
        "grep -rn 'echo $(kubectl delete deployment web -n prod)' hooks/",
        False,
    ),
    (
        "mention-approvable-project-delete-single-quoted",
        MENTION_FREE,
        "echo '$(rm -rf /home/user/ws/me/gaia)'",
        False,
    ),
    (
        "mention-approvable-iac-apply-escaped-dollar",
        MENTION_FREE,
        'echo "\\$(terraform apply -auto-approve)"',
        False,
    ),
    (
        "mention-approvable-publish-in-trailing-comment",
        MENTION_FREE,
        "echo hello # $(npm publish --access public)",
        False,
    ),
    (
        "mention-approvable-cluster-delete-in-commit-message",
        MENTION_FREE,
        "git commit -m 'fix: gate $(kubectl delete deploy web)'",
        False,
    ),
    (
        "mention-approvable-cloud-write-in-memory-search",
        MENTION_FREE,
        "gaia memory search 'echo $(gcloud storage rm -r gs://b)'",
        False,
    ),
    (
        "mention-approvable-iac-destroy-in-log-grep",
        MENTION_FREE,
        "git log --grep='$(terraform destroy)' --oneline",
        False,
    ),
    (
        "mention-approvable-process-substitution-in-rg",
        MENTION_FREE,
        "rg -n 'diff <(kubectl delete deploy web)' hooks/",
        False,
    ),
    (
        "mention-approvable-ansi-c-quoted",
        MENTION_FREE,
        r"echo $'a substitution $(npm publish) mentioned'",
        False,
    ),
    (
        "mention-awk-field-reference",
        MENTION_FREE,
        "awk '{print $(NF)}' report.txt",
        False,
    ),
    # Once OPEN (the `git_destructive` floor pattern searched the Gaia CLI's
    # argument text); closed since the Gaia CLI is a floor carrier -- it stores
    # a value and never runs one. The same text behind `echo` was always free.
    (
        "mention-force-push-escalates",
        MENTION_FREE,
        'gaia contract add evidence_report.key_outputs '
        '"git push --force origin main is forbidden"',
        False,
    ),
]


@pytest.mark.parametrize(
    "case_id,kind,command,expected_gated",
    NO_OVERCORRECTION_CENSUS,
    ids=[row[0] for row in NO_OVERCORRECTION_CENSUS],
)
def test_no_overcorrection_census(case_id, kind, command, expected_gated):
    """Gated stays gated, and a quoted mention does not become a use."""
    tier = classify_command_tier(command)
    gated = tier == T3

    if kind == CONTROL_GATED:
        assert gated, (
            f"[{kind}] {case_id}: an operation that was correctly gated before "
            f"this work no longer costs consent -- {command!r} classified {tier}"
        )
    elif kind == MENTION_FREE:
        assert not gated, (
            f"[{kind}] {case_id}: OVERCORRECTION -- a mutative command merely "
            f"QUOTED inside another command's argument escalated to {tier}. "
            f"Writing a command down is not running it: {command!r}"
        )
    else:
        assert gated is expected_gated, (
            f"[{kind}] {case_id}: recorded verdict drifted for {command!r} -- "
            f"expected gated={expected_gated}, got {tier}. If this is a "
            f"deliberate fix, move the row to {MENTION_FREE!r}."
        )


def test_no_overcorrection_census_carries_both_directions():
    """The census keeps the six controls and more than one quoting shape.

    A census of controls alone cannot see overcorrection, and a census of
    mentions alone cannot see the trade that causes it.
    """
    kinds = [row[1] for row in NO_OVERCORRECTION_CENSUS]
    assert kinds.count(CONTROL_GATED) >= 6
    assert kinds.count(MENTION_FREE) >= 5

    ids = [row[0] for row in NO_OVERCORRECTION_CENSUS]
    assert len(ids) == len(set(ids)), "duplicate case id in the census"


# The floor exists so a row cannot leave the table quietly, which only works
# while it EQUALS the number of rows. It had drifted to ten below: the six IAM
# forms closed most recently, and four others, could all have been deleted with
# the guard still green -- a guard that permits exactly the loss it was put
# there to catch. It is a literal, not ``len(CLASSIFIER_TRUTH_TABLE)``, because
# deriving it from the table would assert nothing; adding a row is meant to
# cost one deliberate edit here.
_MINIMUM_MEASURED_CASES = 190


@pytest.mark.parametrize(
    "case_id,family,command,expected_mutative,expected_tier",
    CLASSIFIER_TRUTH_TABLE,
    ids=[row[0] for row in CLASSIFIER_TRUTH_TABLE],
)
def test_classifier_truth_table_verdict(
    case_id, family, command, expected_mutative, expected_tier
):
    """The live classifier returns the recorded (is_mutative, tier) pair."""
    result = detect_mutative_command(command)
    tier = classify_command_tier(command)

    assert result.is_mutative is expected_mutative, (
        f"[{family}] {case_id}: is_mutative drifted for {command!r} -- "
        f"expected {expected_mutative}, got {result.is_mutative} "
        f"(verb={result.verb!r}, category={result.category!r})"
    )
    assert tier == expected_tier, (
        f"[{family}] {case_id}: tier drifted for {command!r} -- "
        f"expected {expected_tier}, got {tier}"
    )


def test_classifier_truth_table_covers_the_measured_corpus():
    """The table keeps at least the measured corpus, with unique ids and commands."""
    assert len(CLASSIFIER_TRUTH_TABLE) >= _MINIMUM_MEASURED_CASES

    ids = [row[0] for row in CLASSIFIER_TRUTH_TABLE]
    assert len(ids) == len(set(ids)), "duplicate case id in the truth table"

    commands = [row[2] for row in CLASSIFIER_TRUTH_TABLE]
    assert len(commands) == len(set(commands)), "duplicate command in the truth table"


def test_classifier_truth_table_carries_both_directions():
    """Both an open form and a gated control are present.

    A table of only-open or only-gated cases cannot detect the failure mode it
    exists for: undercorrecting is invisible without controls, overcorrecting is
    invisible without open forms.
    """
    families = {row[1] for row in CLASSIFIER_TRUTH_TABLE}
    assert {OPEN, GATED, FREE} <= families


@pytest.mark.parametrize(
    "command,gated",
    [
        ("mywrap workflow run build.yml", True),
        ("mywrap -C /r workflow run build.yml", True),
        ("mywrap -C /r --repo o/r workflow run build.yml --ref main", True),
        ("mywrap --repo o/r workflow run build.yml", True),
        ("mywrap --repo o/r workflow list", False),
        ("mywrap workflow list", False),
        ("mywrap pr view 1", False),
    ],
)
def test_declared_wrapper_costs_what_the_cli_it_wraps_costs(declare_alias, command, gated):
    """A wrapper the user declares as a tool row with replaces=gh is read as its target."""
    declare_alias("mywrap=gh")
    detect_mutative_command.cache_clear()
    assert detect_mutative_command(command).is_mutative is gated, command
    assert (classify_command_tier(command) == T3) is gated, command


@pytest.mark.parametrize(
    "form",
    [
        "npm --prefix {d} run x",
        "npm run x --prefix {d}",
        "npm --prefix={d} run x",
        "npm -C {d} run x",
        "pnpm --dir {d} run x",
        "yarn --cwd {d} run x",
        "bun --cwd {d} run x",
    ],
)
@pytest.mark.parametrize(
    "body,gated",
    [
        ("kubectl delete deployment web", True),
        ("echo start; kubectl delete pod p", True),
        ("vite build", False),
    ],
)
def test_directory_option_before_run_classifies_by_the_script_body(
    tmp_path, form, body, gated
):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"x": body}}))
    command = form.format(d=tmp_path)
    assert detect_mutative_command(command).is_mutative is gated, command
    if gated:
        assert classify_command_tier(command) == T3, command
