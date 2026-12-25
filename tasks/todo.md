> Historical progress ledger: entries retain the status recorded when written.
> Older unchecked items and release snapshots are not current status. The latest
> work is appended at the bottom; see the
> [September 18 documentation review](#documentation-follow-up-2026-09-18) and
> [CHANGELOG.md](../CHANGELOG.md) for the current checkout.

# Version 0.15.0 publication (COMPLETE)

User asked to release 0.15.0 to PyPI. Findings before any change: PyPI latest is
0.14.0, no `v0.15.0` GitHub Release exists, and PR #43 merged with the Ubuntu
CI jobs failing. Two `tests/test_local_doctor.py` tests hard-code PASS for a
missing `user.name`; Git derives that name from the OS account's GECOS field,
which is set on developer macOS accounts and empty for GitHub's `runner`
account, so `git var GIT_AUTHOR_IDENT` fails there and the doctor correctly
reports FAIL. The implementation is right; the tests assumed the environment.
The guides also still describe 0.15.0 as a release candidate with publication
pending.

- [x] Make the Git-author doctor tests deterministic across platforms.
- [x] Convert release-candidate wording to published-release wording in the
      changelog, README, CLAUDE.md, and every current guide; adapt the docs test.
- [x] Run `bash scripts/verify.sh`; commit on `release/0.15.0-publication`.
- [x] Push, open the PR, wait for Linux and macOS CI to pass.
- [x] Human go-ahead, merge, `gh release create v0.15.0`, verify PyPI.

A second macOS-only failure appeared on the PR: Git 2.55 detaches
`git maintenance run --auto` after every commit, and its
`.git/objects/maintenance.lock` was still present when the doctor tests took
their pre-run repository snapshot on slow runners. The `repo` fixture now sets
`maintenance.auto=false`; a rotating set of snapshot failures across macOS jobs
is the signature of this race.

### Resuming From Here

Done: PR #44 merged to `main` as `2b701f9` with every check green on Linux and
macOS (Python 3.12 to 3.14, coverage, minimum dependencies, package, CodeQL).
`bash scripts/verify.sh` passed on `fb35c6a` and `270efbf`: 1,508 tests at
88% coverage, wheel and sdist smoke tests reporting 0.15.0. GitHub Release
`v0.15.0` targets `2b701f9`; release run 34179377505 passed build, publish,
release-assets, and verify-published. PyPI lists 0.15.0 as latest with the
wheel and sdist un-yanked, and an uncached `uv tool run --from
agentmachinist==0.15.0 machinist --version` prints 0.15.0.

Next: carry this ledger note into the next change's PR. Consider whether the
controller's `_SAFE_GIT_CONFIG` should also disable auto maintenance so
Workshop commits never leave a detached Git process behind, and whether the
doctor's `Git author` FAIL detail should include Git's stderr (it printed only
the generic "configured repository identity is incomplete or invalid" on the
Ubuntu runner).

Blockers: none.

# Version 0.15.0 bump and origin push (COMPLETE)

User requested the version bump and push to origin. Package metadata and the
lockfile now report 0.15.0. Current guides identify the source as a release
candidate with publication pending; published 0.14.0 remains clearly separate.
Historical release records are preserved. Managed workflows already matched
because this repository installs the controller from its checkout.

`bash scripts/verify.sh` passed on version commit `46a7d0c`: 1,508 tests in
730.75 seconds, 87.80% coverage, formatting/lint, 22 typed modules, lockfile and
workflow checks, and installed wheel/sdist smoke tests reporting 0.15.0.
The installed local-readiness smoke covered no-origin/read-only behavior and
explicit Gate execution. All 32 documentation tests and 15 HTML Copy payload
comparisons passed; independent review found no remaining preparation blocker.

Pushed `46a7d0c6d1c9226570b0aad51cbdf284d2bdaa36` to
`origin/codex/local-readiness-hardening` and confirmed its exact remote SHA.
This follow-up commit records verification and delivery only. No GitHub Release,
tag, main-branch merge, or PyPI publication was requested or performed.

# Local readiness and controller hardening (COMPLETE)

Approved scope: `tasks/spec.md`; plan: `tasks/local-readiness-plan.md`.
Branch: `codex/local-readiness-hardening`. No release or push is included.

- [x] Record approved scope, constraints, plan, and verification criteria.
- [x] Implement and verify shared read-only local readiness and CLI.
- [x] Verify remote bases before legacy Workshop creation.
- [x] Bound and sanitize controller diagnostics consistently.
- [x] Update guides/changelog/ADR and complete independent review.
- [x] Pass canonical verification and installed CLI smoke; commit the work.

### Resuming From Here

Implementation is complete in local commits `002e50f` and `4daf607`, following
the approved specification/plan in `ecf599b`. The package version remains 0.14.0;
documentation marks these additions as unreleased source-checkout capabilities.
The alternate checkout was not changed. Push and release remain separate work.

`bash scripts/verify.sh` passed against `4daf607`: 1,508 tests in 694.74 seconds,
87.80% coverage, formatting/lint, 22 typed modules, frozen dependency and managed
workflow checks, wheel/sdist builds, and isolated Python 3.13.15 installations.
The full suite ran on macOS/Python 3.12.13. Installed-wheel smoke completed the
fake-Harness local workflow and proved no-origin local readiness leaves the
repository unchanged; explicit `--run-gates` also passed. The first full run
exposed an outdated packaging assertion about the typed-module list; its two-line
test correction passed before the complete successful rerun.

Independent review reproduced and verified corrections for supported ancestor
Workshop roots, effective Git identity, and runtime-exclusion preflight. Default
readiness creates no local Task/runtime state or exclusion changes; a pending
exclusion is an explicit warning because start must apply and verify it. Gates
run only when requested, in the controller checkout, and do not prove a fresh
Workshop's dependencies. Diagnostic redaction covers recognized patterns, not
arbitrary secrets or stored raw logs.

# Documentation accuracy follow-up (COMPLETE)

Scope: fix `docs/tldr.md` and re-review all 23 documentation files against the
current 0.14.0 implementation. Include root guidance where the same claims
appear. No application behavior, package version, or release change is included.
Branch: `codex/docs-workflow-accuracy`.

- [x] Review every current guide, rendered page, ADR, and historical plan/spec.
- [x] Correct async Approval sequencing, setup ownership, Review conditions,
  mixed status scope, local Workshop semantics, and credential/adapter limits.
- [x] Separate executable alternatives and add a regression check for the
  approval-to-execution race, demonstrated failing before the TL;DR fix.
- [x] Complete independent final review, documentation checks, and browser checks.
- [x] Commit the validated changes and record the local delivery state.

Reviewed all 23 content documents (18 Markdown and five HTML), including the
historical plans/specs and ADRs. Corrected twelve docs files plus README,
CLAUDE, and CONTRIBUTING; preserved historical records whose applicability
notes already distinguish their original design from current behavior.

Validation: 31 documentation tests pass, including the new approval sequencing
regression; Ruff formatting/lint and `git diff --check` pass. All 116 local
link/anchor checks, 15 displayed-command/Copy-payload comparisons, and three
inline JavaScript syntax checks pass. Browser verification covered the three
changed HTML pages, the expanded legacy walkthrough, separate Approval and
Execute Copy feedback, and the index simulation. An independent final source
review checked the corrected claims and required no application changes.

Delivery: this documentation-only commit is local on
`codex/docs-workflow-accuracy`. No push, hosted deployment, or package release
is included in this follow-up.

# AgentMachinist 0.14.0 release candidate (COMPLETE)

User authorized committing everything, pushing to origin, and deploying a new
version. This minor release includes the approved local/GitLab workflow and
complete documentation update. Release branch: `codex/local-workflow-gitlab`.

- [x] Align package, lockfile, managed projections, changelog, and release docs.
- [x] Pass `bash scripts/verify.sh` on implementation candidate `860eab8`.
- [x] Record the source verification and publication handoff before pushing.

The canonical gate passed 1,413 tests in 696.81 seconds with 87.52% coverage,
Ruff formatting/lint, twenty typed modules, lockfile/projection checks, and
wheel/sdist build and isolated Python 3.13.15 installs. The installed wheel's
fake-Harness rehearsal completed the production local workflow with real Git.
The first follow-up recorded this evidence without changing the implementation.
Hosted run `34135848884` passed Linux matrix, quality, minimum dependencies,
and package verification, but cancelled macOS and coverage at the 15-minute
limit. GitHub annotations confirm the timeout; no assertion failure appeared
in the inspected cancelled logs. Minimum dependencies took 14m51s. CI test,
coverage, minimum-dependency, and package/release build jobs now allow 30
minutes. Required checks and the coverage floor remain unchanged; the new
exact-head hosted run must pass before publication.

### Resuming From Here

Source preparation is complete. At this snapshot, publication is the next
operation: push the branch, verify exact-head CI/CodeQL, merge, then publish
`v0.14.0` at the merged main SHA. The user has authorized these actions.
The canonical publication records are the
[GitHub Release](https://github.com/vscarpenter/AgentMachinist/releases/tag/v0.14.0),
[release workflow](https://github.com/vscarpenter/AgentMachinist/actions/workflows/release.yml),
and [PyPI version](https://pypi.org/project/agentmachinist/0.14.0/).
Confirm their live state, checksums, isolated install, and Pages content rather
than treating this pre-publication source snapshot as deployment proof.

Pages deploys `main:/docs` to the existing custom domain. Existing branch
protection names obsolete unversioned test jobs and requires another reviewer;
it permits configured administrator merges. Require actual current matrix,
aggregate CI, and CodeQL success at the exact PR head before using that existing
capability; do not weaken the protection. Secret metadata confirms the configured
Anthropic Actions secret is present. Live GitLab and offline-model validation
remain separate from the fake-transport/Harness release checks.

# Complete documentation reconciliation (COMPLETE)

Scope: update every current guide and rendered page in `docs/` for the approved
local workflow, adoption/amendment fixes, optional publication, and GitLab.
Preserve earlier design records with clear applicability notes and current links.
No product contract, release, or deployment change is included.

- [x] Inventory every document and compare current CLI and lifecycle behavior.
- [x] Reconcile Markdown references, all five HTML pages, index, and decision records.
- [x] Update documentation drift checks and validate links and rendered interactions.
- [x] Commit the complete documentation update and record verification evidence.

Updated all 23 content documents: eighteen Markdown files and five HTML pages.
Reviewed and preserved `CNAME` and `.nojekyll`. Earlier specs/plans retain their
historical bodies with current applicability notes; current pages distinguish
unreleased source capabilities from published 0.13.0.

Verification: 30 documentation tests pass; Ruff formatting/lint and diff checks
pass; three inline JavaScript programs pass Node syntax checks. Relative file,
Markdown section, HTML section, and accessible control targets resolve. Browser
checks at the default desktop viewport and 390px mobile width covered all five
HTML pages, route selection, checklist/reset, copy-button feedback, simulation
step/replay, explainer scene/keyboard-seek/replay, and onboarding redirect. Fixed
desktop explainer command clipping found during that check.

An independent source review corrected amendment eligibility, imported Task IDs,
local configuration/history namespaces, custody scope, and provider-auth limits.
No product source changed, so the earlier 1,411-test implementation gate remains
the implementation evidence; this documentation-only pass used focused checks.
No push, hosted deployment, package version bump, or release publication occurred.

# Guided local workflow and GitLab (COMPLETE)

Approved specification: `tasks/spec.md`. Plan:
`docs/superpowers/plans/2026-09-07-local-workflow-gitlab.md`.
Branch: `codex/local-workflow-gitlab`.

- [x] Record approved scope, implementation plan and ADR 0003.
- [x] Repair adoption, amendment Review, native issue intake and daily Run budgets.
- [x] Add repository-bound local Tasks and optional GitHub/GitLab publication.
- [x] Add isolated local Git candidates, custody, resume and guarded integration.
- [x] Connect foreground local Phases, exact Approval, amendment and recovery.
- [x] Complete guided CLI/setup and production-path rehearsal.
- [x] Reconcile current product, architecture and operator documentation.
- [x] Run independent adversarial review, canonical verification and installed smoke.
- [x] Commit the complete validated implementation and record final evidence.

### Resuming From Here

Done: all five roadmap stages are implemented. `bash scripts/verify.sh` passed
at implementation commit `1492f91`: 1,411 tests on Python 3.12.13, 87.52% coverage,
format/lint checks, 20 typed modules, unchanged managed-workflow projection, both
distributions built, and isolated wheel/sdist installs on Python 3.13.15. The
installed wheel's fake-Harness rehearsal completed the production local pipeline.
The final ledger update changes documentation only.

Independent review fixes cover ignored-file integration collisions, GitLab HTTPS
credentials and SSH-port binding, amendment intent recovery, preserved publication
ownership, exact commit recovery, and required verification at every local Phase.
The first full gate found an outdated packaging assertion pinning seven typed
modules; its expectation now covers all twenty, and the complete gate passed.

Next: normal user review. No remote push, hosted changes, version bump or release
publication occurred. GitLab APIs/authentication use recorded/stubbed contracts;
local Git, custody, leases and integration use real temporary repositories.
Offline inference and live hosted GitLab validation remain separate proof states.

Completed 2026-09-07. Blockers: none.

# Cards 7 and 14: resume-push fold and flags-only approve (IN PR)

Spec: `docs/superpowers/specs/2026-09-03-resume-push-and-approve-flags.md`. Plan:
`docs/superpowers/plans/2026-09-03-resume-push-and-approve-flags.md`.
Branch: `refactor/resume-push-and-approve-flags` (PR #40).

- [x] Card 7: `_reconciled_push` reads the remote branch lazily; the `push`
      resume stage re-enters the shared push step; `_retry_intended_push`
      deleted; head-mismatch messages point at `machinist inspect`.
- [x] Card 14: `approve` takes exactly one of `--issue`/`--pr`; docs updated.
- [x] Changelog Unreleased; `bash scripts/verify.sh` green (1041 tests,
      86.44% coverage).
- [ ] Merge PR #40 (operator).

### Resuming From Here

Done: both cards implemented red → green in three commits plus the
changelog; PR #40 open against `main`.

Next: after merge, the remaining review items are F-5 (`watch --dry-run`
fold), card 12 (runner sentinel, Workshop surface, double fetch), card 11's
lifecycle/watch internals, card 13 (needs an ADR decision), and the
speculative tail.

Blockers: none.

# AgentMachinist 0.13.0 release (COMPLETE)

- [x] Confirm 0.12.1 is the latest on PyPI, `main` CI is green at `b5aebad`,
      and no `v0.13.0` tag or release exists.
- [x] Minor bump: PR #38 removed public `run` flags and tightened Gate 1 trust.
- [x] Align package metadata, changelog, current-release documentation, and
      rendered guides (including the 0.13 field-guide strings) to 0.13.0.
- [x] Refresh the lockfile; managed workflows unchanged.
- [x] Run `bash scripts/verify.sh` from the release candidate.
- [x] Push `release/0.13.0`, open PR #39, merge, publish GitHub Release
      `v0.13.0`, and verify PyPI.

### Resuming From Here

Done: 0.13.0 is released. Candidate `d30ea2f` passed the release-grade gate
(1039 tests at 86.37% coverage, ruff format and lint, mypy, managed workflow
projection, and isolated wheel and sdist smoke installs). PR #39 merged as
`1c203c7`, GitHub Release `v0.13.0` targets that commit, release run
33829790337 (build, publish, verify-published, release-assets) succeeded, and
PyPI serves 0.13.0 as the latest version with the wheel and sdist attached to
the release.

Next: nothing for this release. The next change opens a fresh `## Unreleased`
section in `CHANGELOG.md`; carry this ledger update in that PR.

Blockers: none.

Assumptions: the removed `run` flags and the marker-trust change are
operator-visible, so this was a minor release rather than a patch.

Completed 2026-09-03.

# AgentMachinist 0.12.1 release (COMPLETE)

- [x] Confirm 0.12.0 is already published: PyPI lists 0.12.0, release run
      33628066217 (build, publish, verify-published, release-assets) is green,
      and tag `v0.12.0` sits at `78ad4c7`.
- [x] Confirm the only unreleased change is PR #36 (three `fix(review):`
      commits), so the next release is the patch 0.12.1.
- [x] Align package metadata, changelog, current-release documentation, and
      rendered guides to 0.12.1.
- [x] Refresh the lockfile; managed workflows do not embed the version and
      still match their projection.
- [x] Run `bash scripts/verify.sh` from the release candidate.
- [x] Push `release/0.12.1`, open PR #37, merge, publish GitHub Release
      `v0.12.1`, and verify PyPI.

### Resuming From Here

Done: 0.12.1 is released. Candidate `438863f` passed the release-grade gate
(1004 tests at 86.00% coverage, ruff format and lint, mypy, managed workflow
projection, and isolated wheel and sdist smoke installs). PR #37 merged as
`9d27cfe`, GitHub Release `v0.12.1` targets that commit, release run
33785402753 (build, publish, verify-published, release-assets) succeeded, and
PyPI serves 0.12.1 as the latest version with the wheel and sdist attached to
the release.

Next: nothing for this release. The simplification pass above (PR #38) is
the first unreleased change after it.

Blockers: none.

Assumptions: PR #36 contained only fixes to independent Review, so the change
was a patch bump rather than a minor one.

Completed 2026-09-03.

# AgentMachinist 0.12.0 release preparation (COMPLETE)

- [x] Confirm the release version and inspect origin, branch protection, required
      checks, release automation, and secret metadata.
- [x] Align package metadata, changelog, current-release documentation, and
      rendered guides to 0.12.0.
- [x] Refresh the lockfile and managed workflow projections.
- [x] Run the complete local release gate from the release candidate commit.
- [x] Record the verified release candidate for protected-branch validation.

### Resuming From Here

Done: the release target is 0.12.0. Origin was unchanged when preparation
started, all required release surfaces are aligned, the lockfile is refreshed,
and managed workflows match their projection. Candidate `41cd33b` passed the
release-grade gate: 993 tests at 86.00% coverage, both distributions built, and
isolated wheel and sdist smoke installs reported 0.12.0. Repository protection
and publication automation were inspected without reading any secret value.

Next: push the final candidate and verify protected PR checks, merge, tag,
GitHub Release, PyPI, and live documentation as separate external states.

Blockers: none.

Assumptions: the deep-module refactor preserves public behavior and merits the
next minor version because it changes the documented architecture contract.

Completed 2026-09-02. No external state was changed during preparation.

# Documentation and TLDR reconciliation (COMPLETE)

- [x] Verify every ADR is tracked and follows the repository ADR format.
- [x] Audit every current Markdown and HTML document against the shipped CLI,
      configuration, lifecycle, trust model, and deep module ownership changes.
- [x] Mark historical design records clearly without rewriting their historical
      decisions as current behavior.
- [x] Simplify `docs/tldr.md` into one short setup path and two concise Task flows.
- [x] Extend documentation drift checks for ADR completeness and TLDR contracts.
- [x] Run focused documentation, config projection, and custody tests.
- [x] Run `bash scripts/verify.sh`.
- [x] Commit the complete documentation pass and record the final handoff state.

### Resuming From Here

Done: every file under `docs/` has been audited. Both ADRs are tracked,
format-complete, and linked from the documentation index. Current guides and
rendered pages are reconciled; historical records remain explicitly archived.
The TLDR is reduced to one setup path and two explicit Task flows. Focused tests
and browser rendering checks pass. The documentation unit is committed as
`d762f3e`; the full release-grade gate passed 993 tests with 85.98% coverage,
built both distributions, and smoke-tested wheel and sdist installs on Python
3.13.

Next: user review and the outstanding architecture comprehension gate. Push, PR
creation, merge, publication, and deployment remain outside this pass unless
explicitly requested.

Blockers: none.

Assumptions: this pass changes documentation and documentation tests only; shipped
CLI, configuration, persistence, trust, and external behavior remain unchanged.

Completed 2026-09-02. No external state was changed.

# Architecture deepening (COMPLETE)

Spec: `tasks/spec.md`

- [x] Record the approved architecture contract and ADR.
- [x] Deepen Task Run Evidence and migrate production readers.
- [x] Concentrate Task Run journal inventory in lifecycle.
- [x] Concentrate pipeline transition vocabulary and decisions.
- [x] Concentrate repository and PR custody.
- [x] Remove the duplicate Verification Gate fallback.
- [x] Move Phase Task Run construction out of `cli.py`.
- [x] Make validated configuration the source of starter/effective behavior.
- [x] Reconcile domain/module documentation and changelog.
- [x] Run focused tests and `bash scripts/verify.sh`.
- [x] Produce the change report and comprehension quiz.

### Resuming From Here

Done: all seven approved architecture recommendations are implemented and
committed on `codex/deepen-architecture`. The release-grade gate passes; exact
final verification evidence is recorded in the handoff.

Next: user review and the comprehension gate. Push, PR creation, merge,
publication, and deployment remain outside this pass unless explicitly requested.

Blockers: none for implementation. The comprehension gate remains required before
merge.

Assumptions: observable CLI, configuration, persistence, and trust behavior remain
unchanged; this pass deepens internal ownership rather than adding features.

Completed 2026-09-02. No external state was changed.

# Documentation reconciliation for comprehensive review (COMPLETE)

- [x] Make initialization review, commit, and push explicit in canonical docs.
- [x] Capture the original `.machinist/runs/` ignore risk during the audit.
- [x] Archive the superseded visual handbook in favor of the first-run guide.
- [x] Correct harness authentication commands and advanced config coverage.
- [x] Document successful-Spec revision and abandonment with the final CLI.
- [x] Replace retained-workspace inspection-only guidance with explicit resume
      and fresh recovery modes.
- [x] Replace the manual runtime-ignore step after `machinist init` began
      managing it idempotently.
- [x] Document launchd service lifecycle, queue admission, cancellation,
      amendment, preview, and fresh/resume operator workflows.
- [x] Document config tooling, phase harnesses, instruction overlays, named
      gates, notifications, budgets, limits, JSON/offline evidence, and the
      repository portfolio.

# AgentMachinist — build system hardening (COMPLETE)

Plan: `docs/superpowers/plans/2026-08-17-build-system-hardening.md`

- [x] Task 1: contract test — checked-in workflows match config projection
- [x] Task 2: release/docs tests follow pyproject version (no frozen 0.2.0)
- [x] Task 3: shared `scripts/smoke-wheel.sh` used by CI and release
- [x] Task 4: sdist excludes dogfood and design trees
- [x] Task 5: `github.spec_install` (`pypi` | `checkout`) projection
- [x] Task 6: this repo's Spec workflow runs from the checkout
- [x] Task 7: CI matrix 3.12/3.13, uv pinned 0.12.5, unmuted pytest
- [x] Task 8: getting-started/architecture/runbook/CONTRIBUTING/changelog
- [x] Task 9: full gate — 175 tests, drift check clean, build + wheel
      smoke exit 0, sdist spot check shows only the package template
- [x] Task 11 (optional): monthly Dependabot for Actions and uv.lock
- [x] First-run guide surfaces `spec_install` (CI steps, config sheet,
      spec-owner annotation); doc tests green

Completed 2026-08-18 on `worktree-build-system-hardening` (Tasks 1–8+11
landed in a prior session; this session verified the gate and updated
the guide). Task 10 (TestPyPI rehearsal) intentionally skipped. Version
stays 0.2.0; changes ride the changelog's pending section until the
next release. Pushed as PR #9; human review + merge remain.

# AgentMachinist — reliability and usability hardening (COMPLETE)

Spec: `docs/superpowers/specs/2026-08-17-reliability-and-usability-hardening.md`

- [x] Bind Approval to the exact Spec commit and surface stale Approval.
- [x] Persist exclusive local Task Runs with explicit retry/recovery.
- [x] Make Spec dispatch ownership and generated workflows config-driven.
- [x] Add `approve`, `doctor`, `sync-workflows`, and `retry` commands.
- [x] Add Spec/Execute custody checks and typed quality-gate failures.
- [x] Strengthen CI, release identity, wheel smoke, and versioning.
- [x] Reconcile all onboarding, operations, trust, support, and maintainer docs.
- [x] Run full tests, package verification, and handbook checks.

Completed 2026-08-17 on `codex/reliability-and-docs-hardening`: 167 tests
passed; `agentmachinist-0.2.0` sdist and wheel built; isolated wheel install,
CLI version, packaged templates, doctor, and workflow drift check all passed.
Publishing and pushing remain explicitly out of scope.

# AgentMachinist — beta-readiness sweep (COMPLETE)

## Plan

- [x] A: heartbeat — harness base emits on_progress during long runs;
      CLI prints "still working (Xm elapsed)" every 30s
- [x] B: init ensures trigger + approved labels (warn-only on failure)
- [x] C: verify opencode/pi/codex headless flags against real docs; fix argv
- [x] D: run refuses a non-draft (already implemented) PR without --force
- [x] Push A-D, then dogfood E through the FULL watch loop: file issue
      "watch: macOS notification on dispatch failure" with agent-task label,
      run machinist watch (real daemon), Vinny approves via
      /machinist-execute comment (also first live test of approve workflow)

Sweep complete 2026-08-16. Lifecycle #2 (issue #4 -> PR #5, merged ee97673)
ran fully daemon-driven: watch specced, waited at the gate, implemented,
test-gated, flipped ready; human only approved and merged. Live findings
fixed same-day: comment trigger now whitespace-tolerant (contains, not
startsWith); spec PR body asks to leave the PR as draft (instinct fired
2-for-2). C note: spec phase is now provably read-only on all four
harnesses (plan agent / -xt edit,write / --sandbox read-only). Merged
main: 117 tests. Onboarding handbook updated for PyPI + new features.
Beta-ready: hand testers the handbook; known limits are macOS-tested-only
and claude-code as the proven harness.

# AgentMachinist — M3: watch daemon (COMPLETE)

## Plan (M3)

- [x] TDD status: labeled+non-draft PR classifies "in review" (dogfood nit);
      StatusRow gains issue_number (parsed from branch for PR rows)
- [x] TDD spec: PR body says explicitly GitHub's review-Approve button is
      not the approval mechanism (dogfood UX finding 2)
- [x] TDD phases/watch: WatchState + watch_once — dispatch awaiting-spec →
      run_spec, approved(draft) → run_execute; record failures, never
      re-dispatch a failed issue; errors become events, daemon survives
- [x] TDD cli: watch with --once (single pass) and poll loop; stub test dies
- [x] Docs: README + getting-started "what's next" reflect all commands live
- [x] Suite green (101); live smoke passed: machinist watch --once on empty pipeline

M3 complete 2026-08-16. All designed commands ship. Local branch
agent/issue-1 deleted post-merge. Historical backlog at that point included
exercising clone strategy in anger, the CI Spec provider secret, publishing,
and failure notifications. Notification delivery is now implemented with
desktop, argv-command, and webhook backends; this note is retained only as the
M3 snapshot.

# AgentMachinist — M2: execute phase (COMPLETE)

## Plan (M2)

- [x] TDD github: mark_ready(number) via gh pr ready
- [x] TDD workspace: provision from remote-only branch; ff local branch to
      origin when behind; has_changes(path)
- [x] TDD phases/execute: run_execute_phase — approval-label guard, spec file
      read, harness.implement (acceptEdits), no-changes guard, tests.command
      gate (fail = keep workspace, no push), commit/push, mark PR ready
- [x] implement-prompt.md template
- [x] TDD cli: wire `machinist run <n>`; stubs test shrinks to watch only
- [x] Suite green (86); pushed; live dogfood SUCCEEDED 2026-08-16:
      machinist run 1 implemented the guide per spec (257-line
      docs/getting-started.md + 91-line drift tests + README link),
      passed the pytest gate, pushed ba0b3cd, marked PR #3 ready.
      Branch suite independently verified (65 passed on fresh checkout).
      Full issue→spec→approve→execute loop has now run end-to-end.
      Remaining human step: review + merge PR #3 (closes #1).

Historical next step (subsequently completed): M3 added the `machinist watch`
polling dispatcher and local claim/de-duplication. See the completed M3 section
above for the shipped behavior.

# AgentMachinist — M1: spec phase end-to-end (complete)

Design: docs/superpowers/specs/2026-08-16-agentmachinist-design.md
Decisions confirmed 2026-08-16: approval stays label-based; GitHub layer
stays on the gh wrapper (auth portability beats a PyGithub dependency).

## Plan (M1) — COMPLETE

- [x] TDD github: default_branch() via gh repo view
- [x] TDD workspace: provision (worktree + clone), commit_all, push,
      cleanup policies — tested against real git repos in tmp_path
- [x] TDD phases/spec: render_spec_prompt + run_spec_phase orchestration;
      cleanup-on-failure; empty-spec guard
- [x] TDD cli: `machinist spec <n>` wired; error types render as one-liners
- [x] Spec prompt template (templates/spec-prompt.md, string.Template)
- [x] Full suite green (59 passed); offline smoke of the real command verified

## Issue #2 — machinist status: COMPLETE

- [x] TDD github: issues_with_label + open_machinist_prs (+ PullRequest type)
- [x] TDD phases/status: pipeline_status classification (awaiting spec /
      awaiting approval / approved / in review; no double-listing)
- [x] TDD cli: render status; drop status from stub test
- [x] Suite green (71); live-verified against real repo (shows PR #3)

## Dogfood log (issue #1)

- Phase 1 ran end-to-end 2026-08-16: draft PR #3, 62-line spec grounded in
  real files/error strings; worktree auto-cleaned on success.
- Observation: PR #3 was marked ready-for-review by hand instead of labeled
  machinist:approved — the draft→ready gesture is what users reach for.
  Consider (post-M2): treat ready-without-label as needing a nudge, or
  revisit approval signal UX with Vinny.
- UX finding 2: "approve" wording collides with GitHub's PR-review Approve
  button, which GitHub blocks on your own PRs ("Pull request authors can't
  approve their own pull requests") — vindicates the label design (solo devs
  are always the author) but the PR body / docs should say explicitly:
  "GitHub's review Approve button is NOT the mechanism; add the label or
  comment /machinist-execute." Phase 2 for issue #1 completed via label
  2026-08-16; machinist status shows 'approved'.

## Historical M1 handoff (superseded)

At the end of M1, Spec was wired but Execute and Watch were still the stated
next milestones. Both were subsequently delivered and live-dogfooded; the M2
and M3 completion sections above are authoritative. The original assumption
that the Spec PR carries `Closes #<n>` remains part of the shipped lifecycle.

## Lifecycle #1 complete (2026-08-16)

Issue #1 → spec (PR #3 draft) → approved via label → implemented by
machinist run → pytest gate → ready-for-review → human merge (ff526e1)
→ issue auto-closed, remote branch auto-deleted. Merged main: 92 tests
green including the agent's 6 drift tests. The system built its own
getting-started guide as its first shipped deliverable.

## Interactive init wizard (2026-08-20, complete)

Approved design: `machinist init` asks first-run questions in a TTY
(dispatch mode, managed workflows, harness, test gate, notifications),
each with a one-line explanation; flags pre-answer, `--no-input` and
non-TTY keep today's silent behavior. New flags `--spec-source`,
`--notifications`, `--no-input`. Also fixes the stale tests.command
comment tail.

- [x] RED: CLI tests for wizard flows, new flags, no-input, comment tail
- [x] GREEN: init_wizard.py + cli.py wiring + _render_init_config params
- [x] Docs: README, docs/getting-started.md, CHANGELOG.md
- [x] Full suite green, commit

## Release 0.5.0 (2026-08-20)

Interactive `machinist init` wizard shipped as 0.5.0. Version bumped in
pyproject/uv.lock, changelog dated, release-pinned references updated in
README, CLAUDE.md, first-run-guide.html, and explainer.html. Pushed to
main and published the v0.5.0 GitHub Release; the Trusted Publishing
workflow re-runs the suite, smoke-tests the wheel, and publishes to PyPI.

## Release 0.6.0 prep (2026-08-20)

Retry loop added around the release workflow's published-package smoke
test (10x15s; version mismatch still fails hard) with a contract test in
test_release_workflows.py. First-run guide updated to document the
interactive init questions, pre-answer flags, and --no-input; version
pins bumped to 0.6.0 everywhere test_docs.py checks.

## Release 0.7.0 (2026-08-20)

`machinist update-check` (plus the advisory `doctor` updates row) shipped
as 0.7.0, alongside the job-card TL;DR docs page. Version bumped in
pyproject/uv.lock, changelog dated, release-pinned references updated in
README, CLAUDE.md, first-run-guide.html, explainer.html, and
job-card.html. Pushed to main and published the v0.7.0 GitHub Release;
the Trusted Publishing workflow re-runs the suite, smoke-tests the wheel,
and publishes to PyPI.

## AI-native SDLC playbook adoptions (2026-08-23)

Design approved in-session: three changes pulled from the AI-native SDLC
playbook review. One conventional commit each, TDD, changelog entries
under a new Unreleased heading.

- [x] A `feat(spec)`: spec-prompt.md gains a `## Risks` section and the
      "implementable by a stranger" quality bar; test pins the section.
- [x] B `feat(harness)`: verification feedback loop — implement prompt
      lists resolved gates with run-and-iterate instructions;
      `harness.allowed_commands` attribute (base default `()`); claude-code
      implement argv appends `--allowedTools Bash(<cmd>)` / `Bash(<cmd>:*)`;
      config opt-out `verification.harness_may_run_gates` (default true);
      docs: harnesses.md, trust-model.md, config docs.
- [x] C `feat(execute)`: test-deletion custody check — `_ChangeSummary`
      gains deleted_files; `_enforce_change_limits` aborts when a deleted
      path matches test patterns unless `limits.allow_test_deletions`
      (default false).

All three shipped as commits on main (unreleased; changelog under
Unreleased, roll into the next release). Deferred by decision: the
agentic review phase (playbook Stage 5) — revisit after a few lifecycles
run with the feedback loop; the unique piece to build first is a
spec-compliance review pass, since the approved spec commit is already an
exact review contract.

## Release 0.8.0 (2026-08-23)

The three AI-native SDLC playbook adoptions shipped as 0.8.0: the harness
verification feedback loop (`verification.harness_may_run_gates`), the
test-deletion guard (`limits.allow_test_deletions`), and the spec
template's Risks section with the standalone-readable quality bar.
Version bumped in pyproject/uv.lock, changelog dated, release-pinned
references updated in README, CLAUDE.md, first-run-guide.html,
explainer.html, and job-card.html (including the "0.8 release" hero
kicker test_docs.py pins). Managed workflows needed no reprojection
(dogfood config uses spec_install: checkout). Pushed to main, CI green
on 7d71138, published the v0.8.0 GitHub Release; the Trusted Publishing
workflow's build, publish, verify-published, and release-assets jobs all
succeeded, PyPI serves 0.8.0, and the wheel, sdist, and SHA256SUMS are
attached to the release.

## Issue #16: worktree custody guard trips on the developer's shared .git/config

Reported by @anandvmp-pintlab. Root cause: `capture_git_custody` builds its
watch list from `common_dir`, which under `workspace.strategy: worktree`
resolves to the *parent repository's* `.git/`. The guard therefore byte-hashes
the developer's own `.git/config`, `.git/hooks/`, and `.git/info/`. Any benign
edit during the harness window aborts the phase. `clone` strategy is unaffected
because the workspace owns its `.git/`.

Approved scope: operator-facing fix plus semantic narrowing of the config
comparison. Hooks, `info/`, and `objects/` stay byte-strict.

- [x] Failing tests: benign config keys must not trip; execution/network keys must
- [x] Failing test: error names the changed keys and the strategy remediation
- [x] Git config parser (no subprocess; fail closed to byte comparison)
- [x] Narrow config comparison to changed-key analysis
- [x] Strategy-aware error message
- [x] Docs: trust-model section, operator-runbook entry, getting-started note
- [x] CHANGELOG
- [x] Full suite + ruff + mypy

Shipped as aa15c00 (guard) and b8a93db (docs) on
`fix/worktree-shared-config-custody`.

### Resuming From Here

Done: config files compare by sensitive key instead of bytes; hooks, `info/`,
and `objects/` stay byte-strict; Task Run records hold per-key value hashes
instead of a whole-file digest; custody version bumped to 2; trust-model,
runbook, getting-started, and changelog updated.

Next: push the branch and open the PR, then close issue #16 once merged.

Blockers: none. The suite is green (805 tests), ruff and mypy clean.

Assumptions worth revisiting:
- Classification is a denylist over sections and key leaf names. Git adds
  config keys every release, so a new execution-capable key would read as
  inert until the set is extended. An allowlist of provably inert keys would
  fail closed instead, at the cost of tripping on unfamiliar benign keys.
- `remote.origin.url` is pinned sensitive; other remotes' URLs are inert
  because the controller never fetches or pushes by remote name.
- The reporter's actual config writer was never identified. Nothing in the
  controller, the `claude-code` spec argv, or `gh` writes the shared config on
  git 2.55.0 and Claude Code 2.1.246, so it was likely their own tooling.
  Their answer on #16 may still be worth reading.

## Release 0.8.2 (2026-08-26)

Shipped the label-approval authorization fix (#20) and the test-determinism
work (#19). Both findings came from an external reviewer who traced the
approval flow end to end and ran the suite as root.

- #20: applying the approval label now requires write or admin access,
  resolved through the collaborator permission API and failing closed. Both
  approval paths record the approver's login on the approval comment. The
  marker format is unchanged; `test_github.py` pins that contract.
- #19: an autouse fixture pins a non-root UID in `test_service.py` (the UID
  check runs before every path check, so root saw the wrong error), and the
  cancellation-evidence test's cancel check now blocks until the child's
  marker appears so it cannot race its own fixture.
- PyPI serves 0.8.2; build, publish, verify-published, and release-assets all
  succeeded on 3e9889a.

### Open items

- Existing installs need `machinist sync-workflows` to adopt the actor check.
- The reviewer's third suggestion, an explicit approver allowlist, is
  deliberately deferred: it adds `machinist.yaml` surface and the write-access
  floor may be sufficient. Revisit if the floor proves too coarse.
- Custody key classification is still a denylist. See the assumptions logged
  under issue #16 above.
- Branch protection on `main` requires one approving review with
  `require_last_push_approval`, which a solo maintainer cannot satisfy: GitHub
  forbids self-approval. Three consecutive merges/pushes used the admin
  override. Either drop the required-review count to 0 and keep required
  status checks, or add a reviewer.

## Release 0.8.3 (2026-08-26)

Closed the delivery gap that let the 0.8.2 approval fix be installed without
taking effect, plus the documentation corrections that shipped alongside it.

- #22 / PR #27: `machinist watch` reports managed-workflow drift at startup and
  `machinist update-check` reports it alongside the release comparison. The
  advisory never blocks a command, degrades to silence on any probe failure,
  and stays out of `update-check --json`. `doctor` was already failing on
  drift; the problem was reach, not severity.
- #21 / PR #26: `architecture.md` said "Manual label events also stamp the
  head" with no permission caveat, describing the gap 0.8.2 closed. Both paths
  are now documented, and the architecture reference gained the Git metadata
  custody section it never had.
- #25 closed without action. The five required status checks stay; the
  approving-review requirement is unsatisfiable for a solo maintainer and is
  documented as a known bypass.
- PyPI serves 0.8.3. All four release jobs succeeded on cf73923.

### Resuming From Here

Done: issues #21, #22, #25 closed. Releases 0.8.1, 0.8.2, and 0.8.3 shipped.

Next: nothing scheduled. Two issues remain open and both are deliberately
parked.

Blockers: none. Suite green at 816 tests, ruff and mypy clean, no workflow
drift.

Open issues and why they are waiting:
- #23 explicit approver allowlist. Open design questions (config surface
  versus workflow-only, controller re-verification, team handles). The
  external reviewer who raised it may follow up, which is worth waiting for.
- #24 custody config classification is a denylist. Blocked on real-world data
  to estimate the false-positive rate of a section allowlist. Narrowing
  already applies only to shared config files after #18, so the blast radius
  is limited to worktree Workshops.

Note for future sessions: the PyPI JSON index at /pypi/<name>/json can lag a
release by several minutes. Trust the release workflow's verify-published job
and the /pypi/<name>/<version>/json endpoint over the cached index.
## Toolkit expansion: review, adoption, plugins, explain, intake, and reporting

Approved scope: roadmap items 1, 2, 4, 5, 7, and 8, implemented against
`coding-standards.md` in one continuous spec-to-plan-to-implementation pass.

- [x] Current architecture and product-boundary discovery
- [x] Full specification and architecture decision record
- [x] Review Phase: lifecycle, prompt/report, delivery, status, retry, watch
- [x] Guided onboarding and disposable local rehearsal
- [x] Versioned Harness plugin contract and provider-aware managed Spec CI
- [x] `machinist explain` and `status --watch`
- [x] Managed issue form, `task new`, and `task lint`
- [x] Local aggregate reports and optional redacted OTLP/HTTP export
- [x] User/operator/adapter documentation and changelog
- [x] Full verification suite, packaging smoke, and dogfood checks: 933 passed,
      84.88% coverage, clean workflow/format/lint/type gates, wheel + sdist smoke
- [x] Comprehension report delivered and user confirmed the safety boundaries

### Resuming From Here

Done: discovery, specification, Review Phase, guided onboarding, disposable
rehearsal, Harness plugins, provider-aware CI, explain/live status, managed
Task intake with readiness linting, reporting/telemetry, and the complete user,
operator, adapter, architecture, trust, and visual documentation pass.

Next: the branch is ready for the user's normal push, pull-request review, and
merge process. No push, pull request, or merge has been performed.

Blockers: none.

Assumptions worth revisiting:
- Review is opt-in for existing version-1 configurations and enabled by the new
  starter template.
- Review findings are advisory in the first schema version; malformed output or
  a changed PR head fails the Phase and leaves the PR draft.
- Third-party Harness entry points are trusted local code, while discovery
  collisions and import failures fail closed and remain diagnosable.
- OTLP export contains aggregate allowlisted attributes only and is disabled by
  default.

## Pydantic 2.7 compatibility and 0.10.0 release preparation

- [x] Reproduce the merged-main minimum-dependencies failure under Pydantic 2.7
- [x] Replace the PEP 695 Harness identifier alias with a Pydantic 2.7-compatible alias
- [x] Run the complete suite under minimum and current dependency sets
- [x] Align version, changelog, release copy, and visual documentation to 0.10.0
- [x] Run the canonical release gate and review the final diff
- [x] Commit the compatibility and release-preparation change

### Resuming From Here

Done: failure reproduced and fixed; all 933 tests pass under Pydantic 2.7; the
current dependency gate passes 933 tests at 84.86% coverage; workflow, format,
lint, type, wheel, and sdist checks are green; and every 0.10.0 release surface
is aligned.

Next: push this branch and open its pull request. After merge, publish the
GitHub Release tagged `v0.10.0`; Trusted Publishing will rerun the gate and
publish the prepared package to PyPI.

Blockers: none.

## First-run onboarding and 0.11.0 release preparation

- [x] Review the uncommitted onboarding change and report findings
- [x] Add the missing `task template` doctor check rather than weaken the docs
- [x] Key doctor fix hints on a canonical name and test that coverage is total
- [x] Restore Click's hidden-command filter and width in the grouped help
- [x] Add contract tests for `--yes`, the minimal config, and the grouped help
- [x] Fix the Ruff lint and format failures blocking CI
- [x] Ignore the 396 MB local `videos/` authoring tree
- [x] Install this repository's own sealed task issue form
- [x] Align version, changelog, release copy, and visual documentation to 0.11.0

### Resuming From Here

Done: PR #32 merged to main with all 15 CI checks green (Ubuntu + macOS across
Python 3.12/3.13/3.14, minimum-dependency resolution, quality, coverage,
package, CodeQL). 950 tests pass at 85.05% coverage. Every 0.11.0 release
surface is aligned and the canonical gate is green.

Next: push this branch and open its pull request. After merge, publish the
GitHub Release tagged `v0.11.0`; Trusted Publishing will rerun the gate and
publish the prepared package to PyPI.

Blockers: branch protection on `main` still requires two status contexts the CI
matrix no longer emits (`test (ubuntu-latest)`, `test (macos-latest)`), so every
merge needs `--admin` until the required-checks list is replaced with `CI gate`.

## CLI completion guidance (2026-09-12)

- [x] Inspect the current local and GitHub journeys and write `cli-guidance-plan.md`.
- [x] Add failing contracts before completion and status guidance changes.
- [x] Print configured next commands after issue creation, Spec, and Approval.
- [x] Guide human review, one-pass watcher completion, and optional publication.
- [x] Preserve dispatch eligibility, exact-SHA Approval, and structured output.
- [x] Update user documentation and resolve independent review findings.
- [x] Complete the final canonical verification gate.

### Resuming From Here

Done: completion guidance, documentation, and independent review are complete.
The canonical gate passed all 1,528 tests at 88.15% coverage, workflow projection,
formatting, lint, types, wheel and source builds, and clean package installation
checks. The live CLI rehearsal also passed with the deterministic fake Harness.
No new commands, configuration, or execution controls were introduced.

Next: review the local change for eventual publication; no implementation work
remains. The earlier interrupted verification run was superseded by the complete
passing gate.

Blockers: none. Publication and release remain separate operations.

## Documentation directory review (2026-09-12)

- [x] Review all 26 files under `docs/` against the current implementation.
- [x] Correct operating guides, HTML wording, and source-only release labels.
- [x] Preserve historical plans with current-status notes; verify all four ADRs.
- [x] Verify documentation tests, CLI/config examples, and rendered HTML guides.
- [x] Record the complete inventory in `docs-review-2026-09-12.md`.

Done: all documentation review slices are complete, with 32 documentation tests
passing and browser checks covering all five HTML pages. Production code was
unchanged. Publication and release remain separate operations.

## 0.16.0 release preparation (2026-09-12)

- [x] Align package metadata, lockfile, changelog, and current release guides.
- [x] Promote completion guidance from Unreleased to 0.16.0 documentation.
- [x] Verify generated workflows and review the complete release diff.
- [x] Pass the canonical release gate: 1,528 tests, 88.16% coverage, formatting,
  lint, types, wheel/sdist builds, and installed-package smoke checks.

The user authorized pushing all changes and publishing 0.16.0 to PyPI. The
release procedure verifies CI at the exact PR head, merges to main, and creates
`v0.16.0` at that merge commit. The GitHub release workflow supplies the
publication, artifact-checksum, and isolated public-install evidence.

## Verification, reporting, and bounded repair (2026-09-18)

- [x] Record the approved specification and implementation plan.
- [x] Configure ordered check-only dogfood gates using the existing script.
- [x] Include local and legacy histories in read-only aggregate reporting,
  preserving namespaces and explicit consent for local telemetry export.
- [x] Add opt-in single-round Execute repair with durable budgets/deadlines,
  separate Evidence, custody/limit checks, and authoritative final Verification.
- [x] Start behavior work with failing contracts; cover repaired local candidates,
  exhaustion, cancellation, malformed budgets, and recovery without paid replay.
- [x] Resolve independent review findings about resumed instruction provenance.
- [x] Update operating guides, policy, reference configuration, and changelog.
- [x] Complete the final canonical gate and record its results.

Implementation, focused checks, and independent review are complete. The final
canonical gate passed all 1,663 tests at 88.41% coverage, workflow projection,
formatting, lint, types, wheel and source builds, and clean installation smoke
checks for both distributions. Installed local readiness checks also passed.
This complete run supersedes the earlier run deliberately interrupted after
839 passing tests to address resumed instruction-provenance findings.

The changes are committed locally on `codex/verification-reporting-repair`.
No package version change, remote publication, or release is included. No live
model or forge/CI result is claimed; real Git workflows used fake Harnesses.

## Documentation follow-up (2026-09-18)

- [x] Inventory current guides, HTML pages, contributor references, templates,
  architecture decisions, and historical specifications.
- [x] Correct stale reporting, repair/recovery, verification, and release claims
  against the implemented source.
- [x] Validate documentation contracts and edited HTML pages; record the complete
  review inventory and commit the documentation update locally.

Resuming from here: review complete; see `docs-review-2026-09-18.md` for the full
inventory and corrections. All 189 focused documentation/configuration/workflow/
packaging checks and all 13 Markdown YAML examples passed. Browser checks covered
the four edited HTML pages, including the new recovery disclosure, with no console
errors. Managed workflows match, and their executable content is unchanged.
Product behavior and package version remain unchanged; publication is separate.

## Documentation navigation and consolidation (2026-09-18)

- [x] Review all 26 documents and distinguish entry points, references, alternate
  formats, decisions, and historical records; deployment metadata stays separate.
- [x] Select the one-page diagram and concise first-Task guide as primary resources.
- [x] Rewrite the Markdown directory to link every document and shorten the
  first-Task path; label the long Getting Started guide as a reference.
- [x] Add the complete web directory and return links without breaking URLs.
- [x] Verify directory completeness, documentation contracts, and browser layout.

Resuming from here: navigation consolidation is complete. The repository index
is 79 lines and the concise first-Task guide is 86 lines. Both Markdown and web
directories link all 26 documents, with native disclosure for web history.
Web first-Task actions open the rendered visual guide; the short Markdown guide
is an explicitly labeled alternate. Existing paths, anchors, and scripts remain.

All 38 documentation tests pass, including new directory-completeness and return-
navigation contracts. Ruff and `git diff --check` pass. Browser verification
covered desktop/mobile directory layout, historical disclosure, the first-Task
route, the explainer route, and return links, with no console errors observed.
The Approval policy remains unchanged because it is a runtime instruction input.
No controller behavior, package version, push, or publication is included.

## Origin push and documentation publication (2026-09-18)

- [x] Integrate main's documentation corrections, push the complete branch, and
  open PR #51 for the `main:/docs` GitHub Pages publication path.
- [x] Reproduce initial CI failures: same-second, same-size fixture edits reused
  Python bytecode; Click 8.1's test runner mixed stderr into captured JSON.
- [x] Keep temporary fixture gates free of bytecode caches and explicitly
  separate captured streams on older Click. Preserve behavioral assertions and
  assert the export notice remains on stderr.
- [x] Complete CI on the corrected PR head, merge (PR #51, `c9f99fb`,
  2026-09-18), and verify the live site. Verified 2026-09-26 against the
  0.18.0 Pages build of `6a59af4`: all 28 tracked `docs/` files are served
  byte-identical, the six HTML pages show 0.18.0 with no "unreleased" text
  and no console errors, and all 22 in-page anchors resolve. Finding: three
  Markdown links climb above `docs/` (the docs directory to `CHANGELOG.md`,
  the short guide to `examples/first-task`, and two historical plans to the
  changelog and this ledger). They resolve on GitHub and 404 on the site,
  because Pages publishes only `docs/` and the repository link test resolves
  against the tree rather than the published root.

Resuming from here: PR #51 contains the implementation and documentation work.
The package remains 0.17.1; this publication targets the documentation site.
The fixed-timestamp reproduction and all 35 local-phase tests pass after the
fixture change. All 48
reporting/docs tests pass with current dependencies, all 10 report CLI tests
pass with Click 8.1, and focused Ruff/format checks pass. GitHub's main-branch
rules still name old test checks and require a review; any admin merge override
requires explicit authorization and all current CI checks to pass first.

## First-run friction (2026-09-26)

Specification: `tasks/first-run-friction-spec.md`. Branch `fix/first-run-friction`
from `origin/main`.

- [x] Item 2: detection prefers an installed runner (`uv`, then `python3`).
- [x] Item 1: baseline failures keep their real error; gate-created files are
  named; status shows error and logs; `baseline failed` state and guidance.
- [x] Item 3: start checks preconditions before saving; flags replace unused
  saved settings; dirty-tree error lists paths.
- [x] Item 4: doctor, status, config, clean, and runs route locally without
  `machinist.yaml`.
- [x] Item 5: `examples/first-task/` and guide links.
- [x] Docs, changelog, and lessons.
- [x] Full suite green, item 4 and documentation commits, review page published.

Resuming from here: items 1 through 4 and the example project are implemented
with red/green tests. Items 1 to 3 are committed (`a01926f`); item 4, the
example, and the documentation edits await the full-suite result before their
two commits. Nothing is pushed and no PR is open. Assumptions: the branch is
based on `origin/main`, not the unmerged pilot branch; `--harness` and
`--test-cmd` replace saved local settings only while no Task exists; a Gate
that leaves untracked files fails the baseline with a named-file error rather
than being tolerated. The cheap wins from the review (progress lines, rehearse
in the short guide, help regrouping, README restructure, abbreviated Approval
SHAs, wording) remain open and are listed on the published review page.

## Release 0.18.0 (2026-09-26)

Branch `release/0.18.0` from `main` at `2fd143e`. PyPI and the GitHub Release
list both showed 0.17.1 when this started.

- [x] Bump `pyproject.toml` and `uv.lock` to 0.18.0.
- [x] Promote the changelog `Unreleased` section to the dated 0.18.0 heading.
- [x] Replace every unreleased or source-checkout marker for bounded repair,
  combined reporting, and the first-run fixes with 0.18.0 wording across the
  README, SECURITY.md, CLAUDE.md, the operating guides, the ADR applicability
  notes, and the documentation site pages.
- [x] `bash scripts/verify.sh` green from the release candidate: 1688 passed,
  88% coverage, wheel and sdist built as 0.18.0 and smoke-tested.
- [x] Push `release/0.18.0`, open PR #55, wait for green required checks, and
  merge (`6a59af4`, 2026-09-26 19:33 UTC). The merge commit's own CI run on
  `main` passed all eleven jobs before the release was created.
- [x] `gh release create v0.18.0` at `6a59af4` with the changelog bullets and
  the upgrade block as the body. Release run 36268072049 passed build,
  publish, verify-published, and release-assets. The PyPI version endpoint
  reports 0.18.0 with the wheel and sdist, neither yanked. The project JSON
  and simple index lag that endpoint by a few minutes.

Resuming from here: 0.18.0 is published. This note lives on
`docs/todo-ledger-0.18.0` until the next change's PR carries it, because
`main` is PR-protected. Assumptions from the prep entry stand: 0.18.0 is a
minor bump because `report --source` and `verification.repair` are new
user-facing surface. No open work remains from this release.

## Documentation site links (2026-09-26)

Branch `fix/docs-site-links` from `docs/todo-ledger-0.18.0`, so its PR carries
the two 0.18.0 ledger notes.

- [x] Contract test: no relative link in `docs/` may resolve above the
  published root. Red named the five escaping links across four files.
- [x] Point those five links (the docs directory and two historical plans to
  `CHANGELOG.md`, one plan to `tasks/todo.md`, the short guide to
  `examples/first-task/README.md`) at `blob/main` GitHub URLs.
- [x] Docs module, ruff format, and ruff lint green on the change.
- [x] Commit, push, and open the PR. The local full suite was still running
  at 46% when the commit was made; the PR's required checks rerun it.

- [x] All fourteen checks passed and PR #56 merged as `a8c1879` on 2026-09-27
  at 02:32 UTC. The local full suite finished green afterward (1,689 passed).
  The Pages rebuild for that commit serves all 28 `docs/` files byte-identical
  and the live link check reports no 404s.

Resuming from here: the fix is on `main` and the site is verified. This note
lives on `docs/todo-ledger-post-56` until the next PR carries it. Local
branches `docs/todo-ledger-0.18.0` and `fix/docs-site-links` are merged and
can be deleted. Assumption: `blob/main` URLs are the right target because the
site publishes only `docs/` and the linked files live at the repository root.

## Goose Harness adapter (2026-09-27)

Branch `feat/goose-harness` from `main`. Spec: `tasks/goose-harness-spec.md`
(design approved 2026-09-27). Pi and OpenCode already ship, so only Goose is
new.

- [x] Contract tests red: `environment_overrides()` reaches the Harness
  subprocess, and `auto_select` defaults to true.
- [x] Base hook and flag green in `harness/base.py`.
- [x] Contract tests red: `HarnessName.GOOSE`, Goose reserved `extra_args`,
  exact Spec/Review/Execute argv, `GOOSE_MODE=auto`, no `ci_spec`, no auth probe.
- [x] Goose adapter, registry entry, and config map green.
- [x] Contract tests red: local setup and the `init` wizard skip adapters with
  `auto_select` false; explicit `--harness goose` still saves.
- [x] Discovery changes green in `local_setup.py` and `init_wizard.py`.
- [x] Documentation: harness matrix, auth table, README, `CONTEXT.md`,
  getting-started, trust model, starter YAML comments, HTML pages with
  unreleased labels, `CLAUDE.md`, and `## Unreleased` changelog.
- [x] Verification: full suite in the background, ruff format and lint, mypy,
  and `--help` parse checks against the installed Goose 1.52.0.
  All six profile argvs (Spec, Execute, and Review, each with and without
  passthrough) parse; the Goose 1.52.0 source registers `developer` as a
  platform extension, so `--with-builtin developer` resolves.
- [x] `bash scripts/verify.sh` green: workflow drift, format, lint, and mypy
  clean, 1709 passed, 88.50% coverage, and the wheel and sdist smoke-tested.

Resuming from here: PR #57 merged the Goose adapter and its docs into `main`
as `ed5b278` on 2026-09-28 00:08 UTC. This note lives on
`docs/todo-ledger-goose` until the next change's PR carries it, because `main`
is PR-protected.
At the next release, add Goose to the adapter lists in `docs/index.html` and
`docs/explainer.html` and replace the unreleased labels with release wording.
Assumptions: no paid Goose run was made, so a live Task with Goose remains
unexercised; `GOOSE_MODE=auto` in Spec and Review is acceptable because the
controller's postconditions reject any change those runs make.

## Goose site notes and onboarding review (2026-09-27)

Branch `docs/goose-site-onboarding` from `docs/todo-ledger-goose`, so its PR
also carries the Goose merge note.

- [x] Label the unreleased Goose adapter on `docs/index.html` and
  `docs/explainer.html` (`f7ec0c5`).
- [x] Map every onboarding entry point, and walk `docs/tldr.md` literally in a
  scratch copy of `examples/first-task` using only free commands.
- [x] Rank verified findings in `tasks/onboarding-review-2026-09-27.md`.
- [x] Implement the recommendations Vinny approved: the seven contradiction
  fixes. `9192a8e` routes `config show` and `config set` to `machinist start`
  before any configuration and aligns `onboard`, `amend`, and `retry` help.
  `af52ee8` asks for a repository-local Git author everywhere, fixes the
  example's copy steps, and matches the short guide's objective to the
  example. A scratch copy showed `doctor --local` warn without a
  repository-local author and pass with one.
- [x] `bash scripts/verify.sh` green: drift, format, lint, and mypy clean,
  1711 passed, 88.54% coverage, and packaging smoke-tested.

Resuming from here: the branch is committed and awaits Vinny's go-ahead to push
and open its PR. Not picked from the review: the path simplifications, honoring
global Git identity in code, and format consolidation. Open question: the live
site serves `tldr.md` as raw `text/markdown`, so the site's "Complete your
first Task" links still target `first-run-guide.html` until Vinny chooses how
to point them at the short guide.

## Onboarding simplifications (2026-09-27)

Same branch. Vinny picked four "Simplify the path" items from
`tasks/onboarding-review-2026-09-27.md`.

- [x] Trim the README to lead with the path: release and dogfood notes out of
  the opening, maintenance into an Upgrade section, and a "New here?" pointer.
- [x] Cut version-history phrases from the README, local workflow guide,
  harness matrix, short guide, and docs index. Keep version identity lines.
- [x] Add a free preflight (`rehearse`, then `doctor --local`) and a paid-run
  note to the short guide.
- [x] Add a six-term glossary to the short guide that links `CONTEXT.md`.
- [x] Docs tests, the full verification script, and commits.
  `cd27140` trims the README and cuts the history phrases; `d033730` adds the
  glossary and preflight to the short guide, which stays at its 100-line cap.
  `bash scripts/verify.sh` passed: 1711 tests, 88.54% coverage.

Assumption: the README's GitHub automation section stays, because moving it
needs a deliberate change to `test_setup_docs_require_review_commit_and_push`.

Resuming from here: this branch carries the Goose site notes, the onboarding
review, the contradiction fixes, and these simplifications. Next: merge its PR
after the required checks pass. Open questions keep their defaults: the site's
first-Task links stay on `first-run-guide.html` because the site serves
`tldr.md` as raw Markdown, and the README keeps its GitHub automation section.

## Release 0.19.0 (2026-09-27)

Branch `release/0.19.0` from `main` at `d44e135`. PyPI had no 0.19.0 when
this started.

- [x] Bump `pyproject.toml` and `uv.lock` to 0.19.0.
- [x] Promote the changelog `Unreleased` section to the dated 0.19.0 heading.
- [x] Replace the unreleased Goose labels with 0.19.0 wording across the
  README, CLAUDE.md, SECURITY.md, the guides, and the HTML pages, and add Goose
  to the adapter lists. Drop a stale unreleased note in `CONTEXT.md` that the
  0.18.0 release missed.
- [x] `bash scripts/verify.sh` from the release candidate `5a673db`: 1711
  passed, 88.52% coverage, and the 0.19.0 wheel and sdist smoke-tested.
- [x] Push `release/0.19.0` and open PR #59. All 14 required checks passed on
  its head.
- [x] Vinny merged PR #59 as `141c5ef` (2026-09-28 02:23 UTC). CI, CodeQL, and
  Pages passed on the merge commit before the release was created.
- [x] `gh release create v0.19.0 --target 141c5ef` at Vinny's request. Release
  run 36372596297 passed build, publish, verify-published, and release-assets.
  The PyPI version endpoint lists the wheel and sdist, neither yanked, and an
  isolated `uv tool run --from agentmachinist==0.19.0` reports 0.19.0.

Resuming from here: 0.19.0 is published and marked Latest. This note lives on
`docs/todo-ledger-0.19.0` until the next change's PR carries it, because
`main` is PR-protected. Assumption from the prep entry stands: 0.19.0 is a
minor bump because `harness.name: goose` and the adapter hooks are new
user-facing surface. The auto-mode classifier refused an admin merge, so Vinny
merged the release PR himself.

## Next steps review follow-ups (2026-09-28)

Branch `feat/retry-harness-onboarding` from `main` at `276bb3e`. The plan is
`tasks/next-steps-review.md`, which rejects the enterprise pivot in the
untracked `next-steps-spec.md` and keeps three smaller ideas. Vinny approved
the `retry --harness` design and chose three of the four open onboarding
decisions.

- [x] Commit the review (`e62bec2`).
- [x] `retry --task T1 --phase ... --harness <name> [--model <id>]` for one
  local retry (`5b16d1c`). `retry_local_config` in `local_setup.py` reuses the
  `start --harness` validation and never writes the saved settings. Execute
  requires `--fresh`, and legacy issue retries reject both flags.
- [x] Visibility (`0f6f77e`): the `doctor` Harness row names the adapter, the
  `doctor --local` test Gate row lists required commands, `rehearse` streams
  checkpoints, and `--harness` help lists the built-in names.
- [x] README GitHub section trimmed to a link (`09eeac5`).
- [x] Job card and animated explainer retired to redirect stubs (`4a0ad5b`).
- [ ] Onboarding decision 1 (read global Git identity) was not chosen.
- [ ] Item 3 of the review, the cross-Harness regression corpus, is not
  started.
- [x] `bash scripts/verify.sh`: workflow drift, format, lint, types, and
  coverage passed (1728 tests, 88.56%). The package step then refused to
  build because `tasks/todo.md` changed during the run, so
  `bash scripts/verify.sh package` ran separately on the committed tree.

Resuming from here: all six commits are local on
`feat/retry-harness-onboarding` and unpushed; `main` is PR-protected, so
pushing and opening a PR wait for Vinny. `next-steps-spec.md` stays untracked
by request. Next candidates are the cross-Harness regression corpus (review
item 3) and onboarding decision 1. Assumption: local Approval binds only the
Spec SHA, repository, and Task, which `local_workflow.py` confirms, so a
Harness change on retry needs no new Approval.

## Cross-Harness regression corpus (2026-09-28)

Branch `feat/harness-regression-corpus` from `main`. Item 3 of
`tasks/next-steps-review.md`: answer "did this prompt, adapter, or model make
first-pass Execute worse?" from Evidence `report` already records.

- [x] Cases in `examples/harness-corpus/cases.json`, all on `examples/first-task`.
- [x] `scripts/harness_corpus.py`: one disposable repository per case, then
  `start`, exact-SHA `approve`, and `report --json --source local`.
- [x] Tested pure functions: load cases, summarize a report, find regressions
  against `examples/harness-corpus/baseline.json`.
- [x] README with cost warning. No controller code changes.
- [x] 12 offline tests, including end-to-end runs against a fake `machinist`
  on `PATH`.
- [x] First paid run (Vinny approved all four installed Harnesses). Claude
  Code and Goose passed first-pass Execute on all three cases; both are in
  `baseline.json`. Pi and OpenCode never reached Execute, so the script now
  reports that as unmeasured (exit 2) instead of a failed first pass.
- Findings from that run, not fixed here:
  - `ReviewPhaseError` is missing from `local_cli.local_errors()`, so a failed
    local Review prints a raw traceback instead of a CLI error.
  - Goose Review output failed JSON parsing on all three cases. Fixed: raw
    Review output is now saved (#68), which showed Goose's tool transcript in
    stdout even with `-q`. It also filled Goose Specs. Spec and Review now read
    `--output-format json` and keep only the last assistant message.
  - OpenCode Spec fails: "left background processes running after exit".
  - Pi Spec fails: "Connection error"; likely Pi provider login or model
    configuration on this machine.

## Local decision output (2026-10-10)

- [x] Scope approved: decision-first inspection and exact Spec revision diff.
- [x] Specification and plan recorded in `tasks/decision-output-spec.md` and
  `tasks/decision-output-plan.md`; branch `codex/local-decision-output`.
- [x] Spec revision differences: five initial RED contracts; six focused
  read/display contracts and fourteen CLI receipt/validation tests passed.
  Comparisons use saved commits, remain bounded/read-only, and preserve fresh
  Approval and successful saved-plan delivery when comparison is unavailable.
- [x] Inspection summary: three initial RED contracts now pass, plus bounded
  header formatting coverage; eight existing safety/output regressions passed.
- [x] Independent review checked candidate eligibility, accumulated paths,
  pre-truncation counts, sanitized bounds, and revision recovery. Its newline-only
  comparison finding is fixed: three revision and four reader contracts passed,
  with independent confirmation that the bounded reader retains custody checks.
- [x] Canonical verification passed: 1,892 tests, 88.95% coverage, workflow
  drift, format, lint, and types; wheel and source builds, installed dependency
  checks, guided rehearsals for both distributions, and local-readiness smoke.
  Full gate exited 0. The 148 warnings are existing Click test-fixture
  deprecations; no verification failures occurred.
- [x] Local implementation commits: `fa3be6f` (spec/plan), `6d11cee` (revision
  receipt), `437d720` (inspection summary), and `5a1adc8` (committed line endings).
  Final evidence: `/Users/vinnycarpenter/.codex/visualizations/2026/10/10/01a1264e-833e-7ec0-babc-4bdb003682ea/decision-output-verification.log`.

Resuming from here: implementation and local verification are complete on
`codex/local-decision-output`. `tasks/next.md` is the user's
pre-existing untracked proposal and stays untouched/uncommitted. No publication,
release, or other roadmap feature is included.

## Local Task lifecycle diagram (2026-10-17)

- [x] Mapped local Task states from `classify_local_task` (`transitions.py`):
  a local Task stores facts, not a status, and the CLI derives the state.
- [x] Added `docs/task-lifecycle.html`, a lifecycle phase map with five main
  states, one recovery state, and two outcomes in 10 transitions. Accent marks
  only the two human Gates.
- [x] Red-first docs test keeps every `data-state` string a real local state.
  Linked from `docs/README.md` and `docs/index.html#documentation`.
- [x] `scripts/verify.sh` exited 0: 1,893 tests, 88.95% coverage, drift,
  format, lint, types, builds, and installed rehearsals.
- [x] Fixed: a repeated `approve` or `continue` on a stopped local Phase printed
  `machinist retry 1`. The lifecycle now raises `RetryRequiredError`, and the
  dispatcher names `machinist retry --task T1 --phase <phase>` through
  `transitions.local_retry_command`. Legacy issue wording is unchanged.
- Reported, not fixed: `local-workflow.md` says revision invalidates Approval,
  but `revise` refuses once one exists, and it lists `continue T1` under Resume
  although only `retry` resumes retained edits; amend with identical Spec text
  fails.

Resuming from here: the diagram page and the retry-message fix are committed on
`codex/local-decision-output`. Nothing is pushed. The three findings above are
candidates for a follow-up fix.

## 0.21.0 dependency refresh and release (2026-11-15)

Vinny asked for every dependency updated and the latest version redeployed to
PyPI. PyPI served 0.20.0, and `main` carried seven unreleased commits, so the
refresh ships as a new version. PyPI versions cannot be replaced.

- [x] Surveyed the pins. All five GitHub Actions already matched their latest
  release. The lockfile had 11 stale packages, and two exact development pins
  had newer releases.
- [x] `chore(deps)` commit `1a30a6f`: `uv lock --upgrade`, Ruff 0.17.5, and
  types-pyyaml 6.0.12.20261113. CI's pinned uv 0.12.5 accepts the lock.
- [x] Release prep: version 0.21.0 in `pyproject.toml` and `uv.lock`, the dated
  changelog section, and the current-release statements the docs test checks.
  Statements that name the release a feature arrived in keep 0.20.0.
- [x] `bash scripts/verify.sh` from the release candidate `b20d041` exited 0:
  1,903 passed, 88.97% coverage, and the 0.21.0 wheel and sdist smoke-tested.
- [x] Pushed `release/0.21.0` and opened PR #84. All 16 checks passed on its
  head, including the five required ones.
- [x] Merged PR #84 as `2de64f8` (2026-11-15 23:58 UTC), pinned with
  `--match-head-commit`. The merge commit and `b20d041` share one tree hash.
- [x] `gh release create v0.21.0 --target 2de64f8` at 00:38 UTC on 2026-11-16,
  on Vinny's go-ahead. Release run 43781562991 passed build, publish,
  verify-published, and release-assets.
- [x] PyPI check. The version endpoint lists the wheel and sdist, neither
  yanked, and their SHA-256 digests match the Release assets. An isolated
  `uv tool run --from agentmachinist==0.21.0` reports 0.21.0.
- [x] CI on the merge commit passed all 13 jobs at 01:17 UTC. CodeQL passed too.

Left unchanged on purpose: the CI uv pin (0.12.5) and the Harness CLI versions
the managed Spec workflow installs. Contract tests pin both, and each adapter's
arguments were checked against that CLI version. Runtime minimums also stay,
because raising them would drop support the minimum-dependency job still proves.

Resuming from here: 0.21.0 is published and marked Latest. PR #85 carries
this note to `main`, which accepts changes only through a PR. The release
went out while the merge commit's macOS lanes were still running. Its tree
was the one PR #84 had verified, and its Ubuntu, package, and coverage jobs
had passed. Those macOS lanes passed 39 minutes later. Next:
agentmachinist.com/docs still names 0.20.0 until the site repository deploys.
Vinny had the local and remote `release/0.21.0` branches deleted after the
release, and `main` keeps every commit from them. Timing for the next
release: the local gate takes about 46 minutes, and hosted macOS lanes take
about 1 hour 18 minutes. Assumption: 0.21.0 is a minor bump, because the
`inspect` decision summary and the `revise` Spec difference are new
user-facing output.

## Product pass across the CLI and the Mac app (2026-12-05)

Vinny asked for a review of this repository and AgentMachinist for Mac, with
everything pre-approved and one large PR at the end. Tier: non-trivial; the
pre-approval stands in for the design gate. Two read-only reviews ran first,
one per repository.

- [x] Mac app proposals U1 to U4 and U6: `status --json` gains `progress`,
  `base_branch`, `base_sha`, and `branch`; an unconfigured repository prints
  `{"configured": false, "tasks": []}`; `inspect` history keeps the newest
  attempts in time order; a declined guided rehearsal saves readable settings.
- [x] Review fixes: a refused `integrate` clears its intent so `amend` works,
  a moved base is named with its exits, idle cancellation is visible in status,
  retry refusals name the Task and the right Phase, `revise` is offered only
  for an initial plan, docs no longer say revision invalidates Approval, and
  `doctor --local` points at `--fresh-workshop`.
- [x] From `tasks/next.md`: Phase-end notifications through the configured
  events, the open-questions and missing-sections receipt (`spec_check`), the
  waiting-candidate warning on `start`, `unplanned_paths` in `inspect`, and a
  committed `AGENTS.md` attached on first local setup.
- [x] Merge the helper branch for the unchanged-amendment brick and the Execute
  retry that cannot succeed (review findings 2 and 3).
- [x] Docs for `continue` versus `retry` in the command table (review finding 6).
- [x] `run_supervised` waits on the child instead of sleeping a full poll, which
  cut the full gate from about 44 minutes to 15.
- [x] From the Mac review: `revise` and `amend` refuse under a pending
  cancellation, Phases unbind their cancel check from the shared Workshop, and
  a pending marker no longer hides unreadable Evidence in `inspect`.
- [ ] Full `scripts/verify.sh` green on the final tree.

Not built: U5 (`--json` receipts for write commands; the status re-read
already works), a local abandon command (review finding 12), a withdraw for an
unwanted amendment Spec (review finding 4 beyond the hint), `next_action: null`
for integrated Tasks (review finding 8 would change a field clients read), and
`--verbose` activity trails, `inspect --bundle`, and baseline reuse from
`tasks/next.md`.

### Resuming From Here (2026-12-05)

Done: everything above is committed on `feat/product-pass` (from 5b615b5 to the
docs commit). AgentMachinist for Mac has the matching app work on its own
`feat/product-pass` branch.

Next: confirm the final `scripts/verify.sh` run, push both branches, and open
one PR per repository.

Blockers: the Mac app's `make test-app` cannot reach `testmanagerd` from an
unattended session, so its App tests have only compiled. Run `make test-app`
and `make test-ui` attended before merging the app PR.

Assumptions: local foreground notifications follow the configured events, so
the default (failure only) sends no plan-ready or change-ready notice. The
signal-cleanup test in `tests/test_process.py` is timing-sensitive under heavy
load; it passed alone on both the old and new supervisor.

## Hidden text and control files (2026-12-06)

Vinny asked for a review of Nova Spivack's EOS article, picked two of its
ideas, and approved design and implementation in one pass. Tier: standard. The
change adds read-model keys and advisory lines, and no command, flag, config
key, or gate. Design: `tasks/hidden-text-and-control-files-spec.md`.

- [x] `hidden_characters` in `diagnostics.py`: four kinds, a count and a first
  line for each.
- [x] `check_spec` carries `hidden_characters`, and the plan receipt prints one
  advisory line.
- [x] `inspect T1` counts hidden characters from the exact Spec commit and
  prints one summary line.
- [x] `start`, `revise`, and `amend` name hidden characters in the text they
  hand to the Harness.
- [x] `inspect T1` lists control files under `task_changes` and prints one
  summary line.
- [x] Docs: local workflow, trust model, changelog, and `CLAUDE.md`.
- [x] Full `scripts/verify.sh` green on the final tree: 2,007 tests passed in
  14 minutes 8 seconds with 89% coverage, plus workflow drift, format, lint,
  types, both package builds, and both installed-package smoke checks.
- [x] Review fix on PR #89: a gate file whose path is quoted or holds a space
  is now found. The gate command is matched as text between shell breaks,
  because shell words would lose a path inside `sh -c '...'`.

Not built: Harness project files such as `.claude/settings.json` as control
files, hidden characters in the candidate diff, a trace from a manifest gate
such as `npm test` to `package.json`, and a JSON field for hidden characters in
Task text. Two things seen and left alone: `start` prints the saved Spec to the
terminal as written, and `unplanned_paths` reads the 30-path display list, so it
can miss a path past the 30th.

### Resuming From Here (2026-12-06)

Done: the design, both advisory lines, their tests, and the docs are committed
on `feat/hidden-text-control-files`. That branch starts at `10c113e`, the head
that PR #88 merged, and `main` has the same tree as that commit. The gate above
ran on the commit before this ledger entry; the entry and a wording fix in
`CLAUDE.md` are docs only, and the docs tests passed again after them.

Next: review and merge the PR opened from this branch. AgentMachinist for Mac
can then read `spec_check.hidden_characters`, `spec.hidden_characters`, and
`task_changes.control_paths`; all three are new keys.

Blockers: none.

Assumptions: both lines are advisory, so nothing refuses Approval or
integration. `inspect` classifies control files with the saved local
configuration at the time it runs. One role per path, in the order gate,
instructions, configuration, workflow.

## 0.22.0 release (2026-12-06)

Vinny asked to build and deploy the latest version, and chose a full PyPI
release as 0.22.0. PyPI served 0.21.0, and `main` carried 26 unreleased
commits. Assumption: a minor bump, because positional Task targets, the
`status --json` keys, and the hidden-character and control-file lines are new
user-facing behavior.

- [x] Found `main` failing its own gate. Dependabot PR #86 bumped setup-uv in
  the template and in the projected `machinist-spec.yml`, and left the old
  managed-file digest on line 1. The drift gate and one workflow test failed;
  the other 2,030 tests passed.
- [x] `fix(ci)` commit `0d4b688`: the file was removed and regenerated with
  `machinist sync-workflows`, because sync refuses to overwrite a file whose
  seal does not match its body. Only the digest line changed.
- [x] Release prep: version 0.22.0 in `pyproject.toml` and `uv.lock`, the dated
  changelog section with a dependency note, and the current-release statements
  the docs test checks. The two `data-release="unreleased"` blocks in
  `docs/index.html` and `docs/first-run-guide.html` now read as released.

Next for Dependabot bumps that touch `src/machinist/templates/github/`: run
`machinist sync-workflows` on the PR branch before merging, or the seal goes
stale again.

## 0.23.0 release (2026-12-07)

Vinny merged PR #92 (Deterministic Factory Hardening Phases 1–2) and asked to
build and deploy `0.23.0`.

- [x] Bumped `pyproject.toml` and `uv.lock` to `0.23.0`, dated `CHANGELOG.md`,
  updated current-release statements across README/docs/HTML, and promoted the
  two `data-release="unreleased"` blocks in `docs/index.html` and
  `docs/first-run-guide.html` to `data-release="released"`.
- [x] Verified with `scripts/verify.sh` (workflows, format, lint, types,
  coverage, wheel + sdist build, and `smoke-wheel.sh`).
- [x] Merged release prep PR and published GitHub Release `v0.23.0` to trigger
  PyPI Trusted Publishing.

## 0.24.0 release (2026-12-12)

Vinny merged PR #94 (with PR #95 stacked inside: Deterministic Factory
Hardening Phases 3–6) and asked to resolve both PR #95 Codex review findings
with regression tests and prepare the `0.24.0` release PR.

- [x] Fixed post-rebase verification in `integration_queue.py` to reject
  working-tree mutations before integrating `rebased_sha` and updated
  `stats.py` to require a passing later round before counting rework recovery,
  with regression tests.
- [x] Bumped `pyproject.toml` and `uv.lock` to `0.24.0`, dated `CHANGELOG.md`,
  updated current-release statements across README/docs/HTML, and added 0.24.0
  Phases 3–6 coverage to `docs/index.html` and `docs/first-run-guide.html`.
- [x] Verified with `scripts/verify.sh` (workflows, format, lint, types,
  coverage, wheel + sdist build, and `smoke-wheel.sh`).
- [x] Published GitHub Release `v0.24.0` and verified that the package is on PyPI.

## Local CLI usability and performance review (2026-12-24, 0.25.0)

The review followed first use, plan Approval, status and watch, inspection,
and the handoff to local integration. Help loaded the controller on every
invocation. Task lists reread records and opened each plan even for a short
portfolio summary. Inspection parsed unrelated history and read journals
twice. Human watch output repeated unchanged plans during progress updates.

- [x] Defer controller imports for top-level help and version. Show complete
      command descriptions and accept `-h` on nested commands.
- [x] Scope history reads, batch Git queries, and keep summary reads separate
      from full receipts. Preserve current branch checks on writes.
- [x] Show decision-oriented Task rows and incremental human watch updates.
      Keep full JSON snapshots for clients.
- [x] Offer interactive `start --guided`. A successful local Task can go from
      four commands (`start`, `approve`, `inspect`, `integrate`) to two
      (`start --guided`, `integrate`). The human still reads and explicitly
      approves the exact Spec and decides whether to integrate.

### Measurements

Compared the installed editable CLI at `c96df76` with this checkout on Linux
x86-64, Python 3.12.16, Git 2.56.1. Each cell is median elapsed wall time
over seven fresh CLI processes after one warm-up, with output captured.
Both used the same disposable Git repository and one-entry portfolio.
Created 50 Tasks with the rehearsal Harness and a real unittest Gate. Every
fifth Task reached Review, five were abandoned, and 35 awaited Approval.
The speedup is the earlier elapsed time divided by the new elapsed time.

| Command | Before (ms) | After (ms) | Speedup |
| --- | ---: | ---: | ---: |
| `--help` | 381.65 | 56.06 | 6.81× |
| `--version` | 422.56 | 81.15 | 5.21× |
| `status` | 1995.51 | 465.81 | 4.28× |
| `status --json` | 2026.97 | 574.80 | 3.53× |
| `status --all` | 2011.51 | 462.54 | 4.35× |
| `status T3` | 396.55 | 375.65 | 1.06× |
| `inspect T5` | 830.66 | 496.11 | 1.67× |

Counting `Workspace._run` calls separately, `status` used 5 Git calls down
from 428, `status --json` used 17 down from 428, and `status --all` used 3
down from 426. The human list shrank from 396 lines to 46. Full status JSON,
single-Task status, and inspection matched the baseline byte for byte.
Older Git versions can fall back to per-file Spec checks. Single-Task
commands remained below 2×. These measurements cover local CLI work only.
They do not measure model latency, forge operations, or human reading time.

## 0.25.0 release preparation (2026-12-24)

- [x] Add `issue new` for local, GitHub, and GitLab issues. Keep model work
  and the existing GitHub dispatch flow separate from creation.
- [x] Exercise all three paths with disposable Git repositories and simulated
  forge and Harness commands. Verify the new tests on Python 3.12–3.14.
- [x] Update package metadata, the changelog, and current operating guides
  for the CLI features and workflow fixes since 0.24.0.

## 0.26.0 release preparation (2026-12-25)

- [x] Prompt for missing issue details and confirm interactive remote submissions.
  Preserve noninteractive commands for scripts and JSON receipts.
- [x] Exercise prompts, cancellation, and self-hosted confirmation with simulated
  forge commands. Check the issue tests on Python 3.12–3.14.
- [x] Update the package version, changelog, and operating guides.
