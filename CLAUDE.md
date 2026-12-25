# CLAUDE.md

Guidance for Claude Code when working in this repository.

## What this is

AgentMachinist is a local development workflow for solo developers and small
teams. It coordinates a coding Harness (Claude Code, Codex, OpenCode, Pi, or
Goose) around an exact human-approved Spec and a reviewed local candidate. GitHub and
GitLab issue creation, import, and PR/MR publication are optional.

```text
Task → Spec commit → human Approval → Execute → verification → Review
                                                  → human local integration
                                                  → optional PR/MR publication
```

Python 3.12 or newer (tested on 3.12 to 3.14), Click CLI (`machinist`),
pydantic config, packaged with hatchling, packaged for PyPI as `agentmachinist`
(current release: 0.26.0).
This guide describes the 0.26.0 package and workflow.
This repository dogfoods itself: the root `machinist.yaml` configures the
pipeline for this repo (`spec_source: github-actions`, ordered workflow,
format, lint, type, and coverage/test gates from `scripts/verify.sh`).

## Commands

```sh
uv sync                                  # install (creates .venv)
uv run pytest                            # full suite, including real Git lifecycle tests
uv run pytest tests/test_harness.py      # one module
uv build                                 # sdist + wheel
uv run machinist --help                  # run the CLI from source
uv run machinist sync-workflows --check  # verify managed workflows match config
```

Tests never touch the network. `gh`, `glab`, and Harness subprocesses are faked via
injected runners; git tests run against real repos in `tmp_path`.

## Architecture

The controller (this codebase) coordinates Git, a coding Harness, and the
repository's verification commands. GitHub and GitLab are optional external
systems. **The controller — never the Harness — owns commits, pushes, change
request transitions, and Task records.** Explicit local integration can
fast-forward a clean expected base to the reviewed candidate. With a moved
base, explicit rebase or queue integration can replay the change and rerun
Verification. The original candidate retains its independent Review. Automatic
and remote merges remain out of scope. ADR 0003 supersedes the earlier blanket
never-merges rule only for that human-directed local operation.

### Module map (`src/machinist/`)

- `local_tasks.py` — controller-owned `T1` identities, safe atomic records,
  revision-checked updates, operation Claims, reports, external provenance, and
  `effective_base_sha(task)` (`onto_base_sha or base_sha`) under
  `.machinist/runs/local/`. A saved issue can exist before setup and before
  its first Task Run. These IDs never alias legacy issue numbers.
- `criteria.py` — Spec `## Acceptance Criteria` (`AC-n` + `verify` tag) parser
  with legacy fallback, and deterministic structured Review verdict validator
  (`PASS`/`FAIL`/`NEEDS_HUMAN`) enforcing consistency (`met: false` -> `FAIL`),
  coverage (missing `AC-n` -> `NEEDS_HUMAN`), and fail-closed malformed output.
- `risk.py` — deterministic `risk_policy` POSIX `**` glob matcher, diff-size
  tripwire evaluator, immutable `machinist.yaml`/`.machinist/**` protection,
  one-line risk banner formatting, and manifest-aware starter defaults.
- `local_artifacts.py` — atomic projections for `.machinist/runs/local/<task>/`
  (`run.json`, `review.json`, `review.md`, `risk.json`) derived from
  authoritative `LocalTaskStore` and `TaskLifecycle` records, plus round-aligned
  attempt aggregation shared with `publication.py`.
- `visual_evidence.py` — controller-owned before/after screenshot capture in
  disposable isolated Workshops against `effective_base_sha(task)`
  (`onto_base_sha` when set, else `base_sha`) and `candidate_sha`,
  read-only Review exposure and SHA-256 tamper detection, and the read-only
  `doctor --local` probe whenever `evidence.screenshot_cmd` is configured.
- `rework.py` — opt-in bounded fresh-session rework prompts (Spec + `HEAD`/diff
  + failing gate tail or unmet `criteria[]`/`findings[]`), repeat-failure
  fingerprinting, and ordinary-gate-failure eligibility.
- `integration_queue.py` — OS-level `fcntl.flock` serialization
  (`.machinist/runs/local/integration.lock`), ephemeral clone
  rebase-and-reverify (`integrate --rebase`), clean conflict abort, logical
  collision capture, and FIFO queue drain (`integrate --queue`).
- `stats.py`, `kaizen.py` — `machinist stats` run-ledger analytics (first-pass
  yield, rework recovery, failure rankings, risk distribution, median/p90 phase
  latency, open Kaizen matching) and `machinist kaizen add/list/close` (1-based
  index, `--json`, targeted in-place close without staging) over the optional
  committed `.machinist/kaizen.md` log.
- `local_setup.py` — minimal foreground configuration in local runtime storage,
  shared read-only resolution for start/readiness, installed Harness and
  verification discovery, and local Git exclusion during setup and issue capture.
- `local_doctor.py` — optional `doctor --local` checks Git, resolved local
  configuration, Harness probes, verification availability, and always-on
  read-only `screenshot_cmd` availability without forge setup, update checks,
  or runtime writes; plain `doctor` runs the same checks when no root
  `machinist.yaml` exists. Attaches `fix_hint` to failing checks and emits
  structured `detected` metadata (`config_source`, `harness`, `test_command`,
  `gates`, `screenshot_cmd`). `--run-gates` explicitly executes Verification in
  the controller checkout. `--fresh-workshop` checks committed HEAD in a
  disposable clone without a Task/model or controller runtime writes.
- `local_workflow.py` — guided local Spec, exact-SHA Approval, Execute, Review,
  initial plan revision, amendment/recovery, and explicit integration. Revision
  retains prior plans and requires a new Approval SHA even for unchanged text.
  `status()` is the JSON read model clients such as AgentMachinist for Mac
  consume: it adds live `progress`, the Task's `base_branch`/`base_sha`/
  `branch`, a pending `cancellation`, and the advisory `spec_check`
  (`check_spec` reads the Open questions section and expected headings, and
  counts hidden characters in the exact Spec).
  A refused integration that left the base untouched clears its intent.
  Task Run construction still
  belongs to `dispatch.py`; verification belongs to `verification.py`.
- `local_inspection.py` — bounded read-only `inspect T1 [--json]` decision view:
  saved plan, exact diff (using `effective_base_sha`), checks, advisory
  findings, `onto_base_sha`, `source`, `approval`, `rework`, `visual_evidence`,
  `integration`, `publication`, bounded `rounds`, and history. Supports
  integrated Tasks after branch deletion/move, escalated `needs_human` Tasks
  (preserving failed rework Execute Verification reports), and incomplete
  invalid-parse Review projections. Mismatched Evidence prevents delivery
  guidance. Two advisory summary lines: hidden characters counted in the
  committed Spec, and changed control files (a script a Gate command names,
  `instructions.paths`, `machinist.yaml`, CI workflows) under
  `task_changes.control_paths`.
- `local_config_cli.py` — explicit `config validate/show/set --local`,
  `validate_local_config` reusing `ConfigValidationResult`, active-source
  metadata, safe `tests.command` ↔ `verification.gates` migration without
  wiping custom named gates, and edits validated against foreground local
  requirements. A running command retains its already-loaded configuration.
- `local_workspace.py` — Workshops provisioned from local commits without
  requiring a forge (worktrees share repository remotes; clones remove origin),
  durable candidate refs, Git custody, explicit clean fast-forward integration,
  leased publication Git, and the listing and removal of local Task Workshops
  behind `clean`.
- `publication.py` — verifies local Approval and exact successful Phase
  Evidence, binds origin/forge identity, persists push intent, and reconciles
  optional publication independently from Harness and Verification work.
- `forge.py`, `gitlab.py` — explicit GitHub/`gh` and GitLab/`glab` issue creation, intake,
  and exact PR/MR publication. GitLab supports nested projects and explicit
  hosts; it does not provide hosted Spec CI or remote Approval.
- `entrypoint.py` — lightweight Click root and grouped command help. Actual
  dispatch and shell completion load `cli.py` to register the commands.
- `local_cli.py` — local command handlers and terminal output. `issue new` saves
  an unplanned local Task or explicitly opens a GitHub or GitLab issue at
  origin. In a terminal, omitting `--title` or passing `-i` prompts for
  missing fields and confirms remote writes.
  `task_drafts.py` preserves supplied remote descriptions under
  `.machinist/runs/intake/`. `start --guided` prompts for exact-SHA Approval and prints
  inspection inline. Plain `start` still stops at the plan. Local `status`
  shows compact rows, `-v` restores detailed receipts, and JSON stays complete.
- `cli.py` — Click entrypoints: `init [--harness --test-cmd]`, `doctor`,
  `harnesses [--json]`, `sync-workflows [--check]`, `spec`, `approve`,
  `run [--force]`, `review`, `amend` (`--feedback-file -` reads bounded stdin),
  `revise T1 --feedback`, `watch [--once -v --interval]`,
  `retry [--phase --run]`, `status [-v]`, `update-check [--json --timeout]`,
  `clean [--issue --task --all --force --json]`, `inspect`. Ergonomics worth knowing:
  `init` auto-detects the test gate from the project manifest
  (`_detect_test_command`: pyproject with pytest → `uv run pytest` when `uv`
  is on PATH, else `python3 -m pytest`; package.json
  → `npm test`, Cargo.toml → `cargo test`, go.mod → `go test ./...`);
  `approve` takes exactly one of `--issue <n>` (resolved through the
  `<branch_prefix>issue-<n>` branch) or `--pr <n>` for legacy GitHub. Local
  Approval accepts `T1 --spec-sha <sha>` or `--task T1 --spec-sha <sha>`
  and continues the foreground machine Phases. Guided start confirms the
  same exact commit in a terminal.
  `retry <n> --phase execute --run
  [--resume|--fresh]` is the one recovery entry (`run` carries no retry
  flags); `inspect T1` presents the local plan/result and `inspect <issue>` prints issue, PR,
  approval SHA, workspace path, and all Task Run records in one pass. Click
  owns validation, rendering, notifications, and the daemon loop; it delegates
  claimed Phase construction to `dispatch.py`.
- `config.py` — strict pydantic schema for `machinist.yaml`
  (`extra="forbid"`: unknown keys fail loudly). Validates label shapes,
  branch prefix safety, and timeout bounds. The validated model also owns the
  sparse starter projection and compatibility-resolved effective projection.
  `config_cli.py` renders or persists those values without restating defaults.
  `harness.model` (str | None) and
  `harness.extra_args` (list[str]) are optional pass-throughs into adapter
  argv. Configuration rejects reserved flags for built-in adapters; plugins
  must validate their own controls.
- `dispatch.py` — the only constructor for claimed Spec, Execute, and Review
  Task Runs, and for the unclaimed read-only Spec preview (`preview_spec`). It
  wires Claims, Harnesses, Workshops (including their `cancel_check`),
  cancellation, verification, and Phase functions; commands and watcher
  callbacks consume this interface. Phases require a `claim` and take plain
  boolean options (`revise`, `force`, `resume`).
- `evidence.py` — typed reads and Phase-aware validation for known Task Run
  Evidence. Persistence remains an open JSON mapping so historical and future
  unknown keys remain readable.
- `github.py` — `GitHubClient`, a thin wrapper over the `gh` CLI (auth stays
  in `gh`; no tokens in this codebase). Also parses/writes the approval
  marker comment.
- `repository_custody.py` — binds the GitHub client to the controller origin
  host/repository and verifies exact same-repository PR number, branch, base,
  head, state, and draft expectations.
- `workspace.py` — isolated per-task checkouts (git worktree by default, or
  clone) under `workspace.root` (`~/.machinist/workspaces`); commit, leased
  push (`--force-with-lease`), cleanup policies. Directories are named
  `<repo-root-name>-issue-<n>`; `workspace_for_task`, `list_workspaces`, and
  `remove_workspace` encode that convention and back `machinist clean`.
  `remove_workspace` prefers `git worktree remove [--force]` + `prune` and
  only falls back to `rmtree` when that fails or the strategy is `clone`.
  The Workshop owns Git-custody invocation: `provision` captures the token,
  `git_custody(path)` exposes it for the Task Run checkpoint, every Git method
  re-asserts it, and `resume(..., git_custody=)` rebinds a persisted token and
  runs the raw metadata comparison before the first Git subprocess.
- `lifecycle.py` — durable Task Run records at
  `.machinist/runs/issue-<n>-<phase>.json` (atomic tmp+fsync+rename writes),
  `flock`-based local claims, explicit retry, checkpoints for crash recovery,
  and the only parser for projection/journal discovery and corrupt/orphan
  artifact meaning.
- `transitions.py` — canonical pipeline state vocabulary, priority, dispatch
  eligibility, Task Run disposition, and next-action decisions. Status,
  watcher planning, explain, and observability consume its typed decisions.
- `verification.py` — the sole Verification Gate engine after Harness work,
  including required/advisory outcomes, mutation checks, cancellation,
  timeouts, logs, and Evidence projection.
- `repair.py` — optional single repair round within active Execute, with
  conservative failure eligibility, a persisted consumed budget and deadline,
  bounded failure context, and no replay of interrupted paid repair work.
  Phases retain custody and limit checks around every process. Verification
  remains authoritative; failed Task Runs still require explicit retry.
- `portfolio.py` — optional repository registry and read-only `status --all`
  collector combining legacy `RunReport` records with read-only local Task
  summaries (`local_configured`, `local_tasks`, `local_error`; `ok` reflects
  both `error` and `local_error`).
- `reporting.py` — read-only aggregation of local and legacy attempt histories,
  with separate Task namespaces, first-pass Execute and repair outcomes, usage
  completeness, and current local delivery snapshots (counting both standard and
  rebased integrations). Missing usage is unknown.
- `telemetry.py` — allowlisted aggregate OTLP export. Reports including local
  Tasks require an explicit endpoint; configured root export applies only to
  `report --source legacy`.
- `harness/` — `base.py` owns subprocess mechanics, timeouts, 30s heartbeat
  callbacks, and credential scrubbing (removes `GH_TOKEN`, `GITHUB_TOKEN`,
  askpass/SSH-agent vars; sets `GIT_TERMINAL_PROMPT=0`). Adapters
  (`claude_code`, `codex`, `opencode`, `pi`, `goose`) build a read-only argv
  profile (shared by Spec and Review) and an Execute edit profile, and stay one
  screen long. Registry in `__init__.py`. Every adapter splices
  `Harness._passthrough_argv()` (`--model <value>` plus `harness.extra_args`)
  into both `spec_argv` and `implement_argv` at its own prompt-relative
  position: `claude-code` after `-p <prompt>`, `codex`, `opencode`, and `pi`
  before the final positional prompt, `goose` before `--text <prompt>`.
  `environment_overrides()` pins non-secret variables after credential
  scrubbing (Goose sets `GOOSE_MODE=auto`), and `auto_select = False` keeps an
  adapter out of first-run PATH discovery (Goose, whose executable name
  pressly/goose shares). `list_harness_inventory()` backs `machinist harnesses
  [--json]` without executing any adapter binary.
- `phases/spec.py` — Phase 1: issue → harness in read-only mode → spec file →
  branch → push → draft PR ("Closes #n"). Rejects empty specs and any
  working-tree change made by the harness.
- `phases/execute.py` — Phase 3: approval guards (label + SHA marker match +
  draft-ness), harness with edit permissions, head/remote postconditions (the
  Workshop asserts metadata custody itself on every Git call),
  test-deletion guard (`limits.allow_test_deletions` opts out), Verification Gates,
  commit, leased push, and mark PR ready only when legacy Review is disabled.
  With Review enabled, its Phase owns the ready transition. The implement
  prompt lists the gate commands and asks the harness to iterate until they pass
  (`verification.harness_may_run_gates` opts out); the claude-code adapter
  allows those commands and added-argument variants via
  `Harness.allowed_commands`. Optional repair uses the same Execute profile and
  shared coordinator before final Verification. Contains
  partial-push recovery via checkpoint evidence.
- `phases/local.py` — foreground local Spec, Execute, and Review, including
  baseline Verification, exact Approval, local candidate Evidence, and shared
  bounded Execute repair. Local independent Review always runs.
- `phases/review.py` — independent read-only review of the exact delivered
  Execute head; posts a bounded structured report and marks the PR ready only
  after rechecking custody.
- `phases/status.py` — projects GitHub and Task Run facts through
  `transitions.py`; its compatibility `PIPELINE_STATES` tuple derives from the
  canonical enum (docs tests assert against it).
- `phases/watch.py` — one dispatch pass; the daemon loop lives in `cli.py`.
  Failed issues are never re-dispatched within a daemon lifetime.
- `workflows.py` — deterministic projection of config + installed version
  into managed `.github/workflows/` files (`machinist-spec.yml`,
  `machinist-approve.yml`); drift detection for `--check`/doctor.
- `doctor.py` — read-only diagnostics (git/gh/harness on PATH, gh auth, test
  gate configured, workflow drift, failed/abandoned Task Runs), shared report
  rendering and Harness/Verification probes for local readiness.
- `diagnostics.py` — bounded controller diagnostic text: recognized credential
  redaction and terminal-control removal before truncation. Workspace errors,
  forge invocation failures, and doctor details use this boundary; successful
  Git/forge payloads remain exact. This does not sanitize arbitrary raw logs.
  `hidden_characters` counts tag, bidirectional, control, and zero-width
  characters for the plan receipt and the intake lines. It reports and never
  strips, so the Harness still receives the text as written.
- `updates.py` — advisory release-update checks: reads the latest published
  version from PyPI's JSON API (bounded read, https-only, injectable opener),
  compares it with a PEP 440 subset parser (`parse_version`/`is_newer`; never
  claims an update from unparsable input, a yanked release, or a pre-release
  reached by a stable install), and derives the upgrade command from how the
  copy was installed (uv tool, pipx, editable checkout, pip fallback). Every
  failure degrades to `UpdateStatus.UNKNOWN`; `MACHINIST_NO_UPDATE_CHECK`
  disables the probe, and `tests/conftest.py` sets it so the suite stays
  offline.
- `notify.py` — best-effort desktop notifications: macOS `osascript` first,
  then Linux `notify-send`, each gated on `shutil.which`. All failures
  deliberately swallowed; stdout remains the record of what happened.
- `templates/` — `spec-prompt.md` and `implement-prompt.md`
  (`string.Template`), the `machinist.yaml` starter, and the GitHub workflow
  templates. Packaged into the wheel; release workflows smoke-test their
  presence.

## Domain language (see CONTEXT.md for the full glossary)

`docs/glossary.html` presents the same terms to readers, and
`tests/test_docs.py` keeps its entries equal to the CONTEXT.md list.

Use these terms exactly in docs and messages: **Task** (controller-owned local
objective or legacy GitHub issue), **Phase** (Spec, Execute, or Review — Approve is a human Gate, not a
Phase), **Spec** (identified by its exact commit), **Approval** (authorizes
one exact Spec commit; stale when the branch head changes), **Task Run**
(durable record of one Phase attempt), **Claim** (exclusive local ownership),
**Workshop** (the isolated checkout — code keeps the public name `Workspace`
for compatibility; docs say Workshop), **Harness**, **Evidence**.

## Core invariants — preserve these

1. **Git custody**: the harness must not commit, push, or touch
   `.machinist/`. Prompts say so (advisory); postconditions in
   the Phase and Workshop modules enforce it. Both paths check HEAD and
   protected metadata; local Phases additionally check local refs, while legacy
   GitHub Phases check the remote head. Spec rejects any dirty tree.
2. **SHA-bound Approval**: local Execute requires repository/Task-bound Approval
   of the exact saved Spec commit. Local Approval is an explicit human CLI
   action and does not protect against hostile code running as the same OS
   user. Legacy GitHub execution requires the approval label AND a
   trusted comment marker `<!-- agentmachinist:approval sha=<head-sha> -->`
   matching the current PR head. The controller trusts a marker only when
   the managed workflow authored it (`github-actions[bot]`); a marker typed
   by a human is not Approval, whatever their association. GitHub's review
   Approve button is *not* the mechanism. The managed approve workflow gates both
   paths on the actor before minting evidence: a `/machinist-execute` comment
   and a label action both need write or admin access, because GitHub grants
   label permission at triage level. The
   approver's login is recorded on the approval comment.
3. **Legacy GitHub draft-ness outranks the label**: a non-draft PR is "in review" and never
   re-executable without `run --force` (which demands fresh approval).
4. **Leased pushes**: legacy implementation pushes use `--force-with-lease`
   against the approved SHA. Optional local publication leases against its
   persisted remote expectation and refuses unowned branches. Concurrent
   remote changes fail loudly.
5. **Single Task Run dispatcher**: every claimed Spec, Execute, and Review run
   is constructed by `TaskDispatcher`; Click and watcher code do not recreate
   Phase dependency wiring.
6. **Single legacy GitHub Spec source**: `github.spec_source` (`local` | `github-actions`)
   decides who owns Phase 1; managed workflows are projected from config,
   never hand-edited (the next sync intentionally replaces drift).
7. **Recovery**: after configured repair or rework stops, a failed Task Run blocks re-runs until
   `machinist retry`; a crash after push is reconciled from checkpoints
   (neither the harness nor the verification gates rerun; only a crash
   before the implementation commit reruns the gates). Configured bounded repair
   runs inside active Execute before it fails; it never redispatches failed runs.
8. **Security wording**: never claim a harness "has no Git access" — the
   trust model (docs/trust-model.md, SECURITY.md) is credential *reduction*
   and detection, not OS-level isolation. `pull_request_target` automation
   must never check out or execute PR-head code.
9. **Local delivery and human integration**: every local candidate requires
   verification and exact completed independent Review. Findings remain
   advisory. Preserve the candidate before Workshop cleanup. Integration is
   explicit, clean, exact-base/exact-candidate, and fast-forward only; persist
   intent before updating the base. Publication is optional, recoverable work
   that never re-executes successful local Phases.

## Conventions

- TDD is the house style: lifecycle/behavior changes start with a failing
  contract test. Keep `gh` construction behind `GitHubClient`, git behind
  `Workspace`, Evidence interpretation in `evidence.py`, Task Run construction
  in `dispatch.py`, and transition decisions in `transitions.py`.
- Conventional-commit prefixes: `feat:`, `fix:`, `docs:`, `chore:`, with
  optional scope (`feat(cli):`, `docs(spec):`).
- `tests/test_docs.py` enforces documentation drift: documented subcommands
  and flags must exist in the CLI, YAML blocks must validate against the
  config schema, pipeline states must match `PIPELINE_STATES`, and stale
  milestone/release claims are blocked. If you change the CLI, config, or
  states, update README/docs in the same change or the suite fails.
- Tests that exercise Git identity must configure it explicitly or disable
  auto-detection with `user.useConfigOnly`. Git derives a missing `user.name`
  from the OS account's GECOS field, which developer macOS accounts set and
  GitHub's Ubuntu runner account leaves empty, so a test that expects
  derivation passes locally and fails in CI.
- Test fixtures that snapshot `.git` after a commit must set
  `maintenance.auto=false`: Git 2.55 detaches `git maintenance run --auto`
  after every commit and its `.git/objects/maintenance.lock` races the
  snapshot on slow macOS runners (a rotating set of failures is the sign).
- Harness adapters have exact-argv tests (`tests/test_harness.py`). Changing
  an adapter means updating its argv test, `docs/harnesses.md`, and the
  changelog together. New pass-through options go in
  `Harness._passthrough_argv()` on the base class; every adapter already
  splices it into both profiles.
- When config affects GitHub Actions: edit the template under
  `src/machinist/templates/github/`, update projection tests, then run
  `uv run machinist sync-workflows` and commit the reviewed projection.
- Update `CHANGELOG.md` and user docs for any command, config, state, trust,
  or compatibility change.
- Never commit secrets, generated Task Run files (`.machinist/runs/`), or
  retained workspaces.

## Repository layout notes

- `.machinist/specs/` — committed specs produced by the pipeline for this
  repo's own issues (dogfooding evidence, kept).
- `tasks/todo.md` — milestone log (M1 spec phase, M2 execute, M3 watch
  daemon, beta-readiness sweep, 0.2 reliability hardening — all complete).
  Append progress there when doing milestone-style work.
- `docs/superpowers/` — historical specifications and implementation plans,
  each linked to current operating references.
- `docs/` — getting-started, architecture, operator-runbook, trust-model,
  approval-policy (the ask-vs-act boundary, wired into the Harness prompts
  through `instructions:`), harnesses matrix, local workflow, and six HTML pages
  covering the index, first-run guide, legacy GitHub Actions setup, glossary,
  Task lifecycle, and how-it-works swimlane diagram. `docs/fonts/` self-hosts the how-it-works
  heading font, and each page carries its agentmachinist.com canonical URL and
  share card. Link internal terms to the glossary on first use. The index hero
  holds the 90-second explainer video: a click-to-load YouTube player whose
  poster lives in `docs/assets/`. `onboarding.html`,
  `job-card.html`, and `explainer.html` are redirect stubs kept so old links
  resolve; do not add content to them. Documentation tests validate commands,
  configuration, version identity, links, and control targets.
- Documentation entry points: `docs/how-it-works.html` is the short explainer,
  `docs/tldr.md` is the first-Task guide, and `docs/README.md` plus
  `docs/index.html#documentation` index every guide and historical record.
  Keep detailed configuration in `getting-started.md` and recovery in the
  runbook; link to those references rather than adding another introduction.
- `AgentMachinist-Prompt.md` — the original kickoff prompt, historical.

## Releasing

PyPI Trusted Publishing (OIDC, no stored tokens). Bump `pyproject.toml`,
update `CHANGELOG.md`, run `uv lock` + tests + `uv build`, push, then publish
a GitHub Release tagged `v<version>`. The release workflow enforces
tag/version equality, reruns the suite, smoke-tests the installed wheel
(including packaged templates), and publishes last.

## Current checkout (2026-12-25)

- **0.26.0 adds interactive issue creation.** `machinist issue new` prompts
  for a destination, title, and optional description. A remote issue requires
  confirmation of the project before the controller saves a draft or contacts
  the forge. Supplying `--title` skips prompts unless you add `--interactive`.
  Scripts, `--json`, and stdin descriptions require noninteractive input.

- **0.25.0 adds issue creation, guided Approval, and local CLI improvements.**
  Local issues use the existing Task store and pin the current commit even
  before setup. Only `continue T1` starts planning a saved issue. It requires
  local settings and a clean checkout. Remote creation preserves descriptions
  as drafts and never applies a dispatch label. The release also adds
  `setup --local`, `abandon`, `amend --withdraw`, and `clean --prune-rounds`,
  along with faster status and inspection.
- **0.25.0 also updates the CLI and JSON contracts.**
  It fixes six `v0.24.0` local workflow bugs (`B1`–`B6`: local
  `tests.command` ↔ `verification.gates` migration deadlock in
  `local_config_cli.py`, `effective_base_sha` across all 6 `onto_base_sha`
  sites, `inspect T1` on deleted/moved integrated branches and `needs_human`
  Tasks with failed rework Verification preservation, unconfigured
  `status --local --json` and local Tasks in `status --all`, rebased
  integrations in `reporting.py`, and interactive TTY post-rebase elevated-risk
  confirmation via `confirm_elevated`). Adds strictly additive `v1` JSON
  contracts and local verbs (`C1`–`C7`): enriched `inspect T1 --json` /
  `status T1 --json` plus incomplete invalid-parse `review` projections,
  `doctor --local --json` `fix_hint` / `detected` / always-on read-only
  `screenshot_cmd` probe, `integrate [--queue] --json`, `clean --json`,
  `machinist harnesses [--json]`, `kaizen` 1-based `#<index>` + `add --json` +
  `close (--index | --task [--station]) [--json]`, `config validate --local`,
  and `amend --feedback-file -`. See the 0.25.0 entry in `CHANGELOG.md`.
- **0.24.0, merged in PR #94 / #95: Deterministic Factory Hardening Phases 3–6.**
  Phase 3 adds optional `evidence` config (`screenshot_cmd`, `timeout_seconds`),
  disposable before/after visual capture (`visual_evidence.py`) triggered by
  `(verify: screenshot)` criteria or `--capture-evidence` on local `approve` /
  `continue`, read-only Review prompt wiring + tamper verification,
  `doctor --local --run-gates` probe, and deterministic five-section PR/MR
  evidence packaging in `publication.py` (excluding `.machinist/` from product
  diffstats). Phase 4 adds opt-in `rework` config (`max_rounds: 0..3`, immutable
  `on_cap: needs_human`, mutually exclusive with `verification.repair`),
  auditable per-round branch preservation (`<branch_prefix><task>-r<n>`),
  fresh-session zero-carryover rework rounds (`rework.py`), repeat-failure
  loop breaking (`repeated_failure_signature`), `NEEDS_HUMAN` short-circuiting,
  and explicit `machinist retry` recovery from `needs_human`. Phase 5 adds
  `integration_queue.py` (`integration.lock` `fcntl.flock`, `integrate --rebase`
  with ephemeral clone rebase + full gate re-run + rebased risk evaluation,
  `needs_rebase` / `integration_gate_failed` states, `retry --onto-head`, and
  FIFO `integrate --queue [--keep-going] [--ack-elevated]`). Phase 6 adds
  `machinist stats [--since] [--harness] [--json]` (`stats.py`) and
  `machinist kaizen add/list` (`kaizen.py`) over `.machinist/kaizen.md`.
- **0.23.0, merged in PR #92: Deterministic Factory Hardening Phases 1–2.** Spec prompt and
  parser (`criteria.py`) add evidence-bound `## Acceptance Criteria` (`AC-n`
  with `(verify: unit|e2e|command|screenshot|inspection)` and legacy fallback).
  Local independent Review validates structured `review.json` verdicts with
  deterministic controller overrides (`met: false` -> `FAIL`, missing Spec
  criteria -> `NEEDS_HUMAN` with `incomplete_criterion_coverage`, malformed
  output -> raw `review.md` + `review_parse_status: "invalid"` + `NEEDS_HUMAN`).
  Optional `risk_policy` (`risk.py`) evaluates `max_diff_lines`,
  `max_files_changed`, and `protected_paths` (always appending immutable
  `machinist.yaml` and `.machinist/**`), projects `run.json`/`review.json`/
  `review.md`/`risk.json` under `.machinist/runs/local/<task>/`, renders Risk
  banners and criteria checklists in `status`/`inspect`, enforces
  `integrate --ack-elevated` (or interactive TTY confirmation) when
  `require_elevated_ack: true`, writes manifest-matched starter `risk_policy` on
  `onboard`, and verifies contradictory `PASS` override in `rehearse`.

- **0.22.0: simpler local CLI ergonomics.** `approve`, `retry`, `amend`,
  `cancel`, and `clean` accept positional `T1` via `resolve_cli_target` (as
  well as `--task T1`), `retry T1` infers the latest recorded Phase via
  `TaskLifecycle.latest` when `--phase` is omitted (while preserving the
  `--fresh` guard when switching Harness/model on `execute`), `publish T1`
  infers `--provider` for `github.com`/`gitlab.com` origins, missing
  `--spec-sha` prints the stored exact SHA hint, interactive TTY `start`
  prompts for a missing objective or undetected `--test-cmd`, and `doctor --local`
  prints inline `git config` guidance in the `Git author` WARN check.
- **0.22.0: hidden text and control files.** Two
  advisory facts from a review of Nova Spivack's EOS article. The plan receipt
  (`start`, `revise`, `amend`, `status`) and `inspect` count characters a
  terminal does not show in the exact Spec, as `spec_check.hidden_characters`
  and `spec.hidden_characters`; `start`, `revise`, and `amend` print a similar
  line for Task text before the Phase starts. `inspect` also names changed
  control files with a role (`gate`, `instructions`, `configuration`,
  `workflow`). Neither blocks Approval or integration. Not covered: the legacy
  GitHub Spec Phase, hidden characters in the candidate diff, a gate that runs
  through a manifest, and a Harness's own project files such as
  `.claude/settings.json`. See `tasks/hidden-text-and-control-files-spec.md`.

- **0.22.0, merged in PR #88: client JSON and local dead ends.** The
  Mac app's upstream proposals U1 to U4 and U6 ship: `status --json` carries
  `progress`, Task branches, `cancellation`, and `spec_check`; an unconfigured
  repository prints `{"configured": false, "tasks": []}`; `inspect` history is
  trimmed by time and lists `unplanned_paths`; a declined guided rehearsal saves
  readable settings. Fixes from the 2026-12-05 review: a refused `integrate` no
  longer blocks `amend`, a moved base names its exits, idle cancellation is
  visible, retry refusals name the Task, and `revise` is offered only where it
  works. From `tasks/next.md`: Phase-end notifications through the configured
  events, the open-questions receipt, the waiting-candidate warning, and a
  committed `AGENTS.md` attached on first local setup. `run_supervised` now
  waits on the child with the poll interval as a timeout instead of sleeping a
  full poll after every command, which cut one workflow test from 75.7 to 6.5
  seconds. U5 (`--json` receipts for write commands) was not built.

- **0.21.0 makes local decisions easier to read and refreshes dependencies.**
  `inspect T1` opens with a bounded decision summary: changed paths, Gate
  outcomes, high-severity advisory Review findings, and eligible next actions.
  `revise` shows a bounded exact-commit Spec difference before the revised
  plan. A stopped local Phase names `machinist retry --task T1 --phase
  <phase>` instead of the GitHub issue form. The docs add a reader glossary, a
  local Task lifecycle diagram, and a separate legacy GitHub Actions page, all
  linked under agentmachinist.com. The lockfile and pinned development tools
  were refreshed on 2026-11-15, and runtime minimums are unchanged. See
  `tasks/decision-output-spec.md`.

- **0.20.0 improves the local onboarding and decision flow.**
  `rehearse --guided` uses a fake Harness and pauses for human Approval and
  integration. `revise T1 --feedback` replaces an initial Spec while retaining
  its history and requiring fresh Approval; `inspect T1` collects the plan,
  exact diff, Verification, Review, and next action. `config show/set --local`
  selects saved local settings explicitly, and `doctor --local --fresh-workshop`
  runs Gates in a disposable committed checkout without a Task or model call.
  Help and onboarding lead with this local journey; GitHub automation remains
  optional. See the first-Task guide and local workflow reference.

- **0.19.0 added a built-in Goose adapter and first-run guidance fixes.** Spec
  and Review read through Goose's `developer` builtin, so read-only custody is
  advisory, as for OpenCode. Goose has no managed Spec CI profile or auth
  probe, and first-run discovery never selects it. Before any configuration,
  `config show` and `config set` point newcomers at `machinist start`. The
  guides ask for a repository-local Git author, because the controller ignores
  global Git identity. See `tasks/goose-harness-spec.md`,
  `tasks/onboarding-review-2026-09-27.md`, and `docs/harnesses.md`.

- **0.18.0 adds combined local/legacy `report --source all|legacy|local`,
  bounded opt-in Execute repair, and first-run fixes.** Repair defaults off
  and is limited to one additional Harness invocation plus final Verification
  under a persisted deadline. Saved local configuration is unchanged until
  explicitly edited. Baseline Verification failures keep their real error,
  `doctor`, `status`, `config`, and `clean` route to the local workflow without
  `machinist.yaml`, test detection prefers an installed runner, and
  `examples/first-task` is a disposable first-Task project. This repository's
  own Verification runs check-only workflow drift, format, lint, type, and
  coverage Gates. See `tasks/verification-reporting-repair-spec.md`,
  `tasks/first-run-friction-spec.md`, and the operating guides.

- **0.17.1 fixes manual setup staging for new managed workflows.** The setup
  receipt lists exact generated and removed workflow paths, preserving staged
  diff review before the commit. That release also includes an Approval policy
  that distinguishes enforced controls from advisory guidance, source-text
  guidance in all three Harness prompts, and a workflow diagram showing who
  owns each step. The documentation has been reviewed against the
  implementation. A version bump and push do
  not authorize a GitHub Release or PyPI publication; releasing is a separate
  explicit human operation.

- The guided local workflow and GitLab intake/publication introduced in 0.14.0
  continue in this release.
  `start` stops at a saved
  Spec; `approve --task T1 --spec-sha <sha>` continues the foreground Phases;
  `integrate T1` and `publish T1 --provider github|gitlab` are separate explicit
  human operations. See `docs/local-workflow.md`, `tasks/spec.md`, and ADR 0003.
- Local setup requires an installed full-pipeline Harness and executable
  verification. Local Review always runs, including when legacy root settings
  disabled optional Review. Do not claim a live GitLab or offline-model run from
  injected transport/Harness tests.

## Published history (through 2026-09-12)

- v0.16.0 adds command completion guidance for local and legacy GitHub
  workflows while preserving exact-SHA Approval, dispatch eligibility, and
  structured output. Operating guides and historical applicability notes now
  reflect the current implementation.
- v0.15.0 adds optional `doctor --local` readiness, exact remote-base validation
  for new legacy Workshops, and bounded credential-redacting diagnostics (ADR
  0004).
- v0.14.0 adds foreground local Tasks, required verification and advisory Review,
  exact-SHA Approval, explicit local integration, optional GitHub/GitLab
  publication, resumable adoption, and amendment Review fixes. It also includes
  the legacy resume-push fold and flags-only Approval selectors deferred from
  the earlier review.
- v0.13.0 delivered the Spec → Execute simplification pass
  (`tasks/spec.md`, `docs/superpowers/plans/2026-09-03-spec-to-execute-simplification.md`)
  from the adversarial review of that path. Gate 1 trusts only
  workflow-authored markers; `run` lost its retry flags in favour of
  `retry --run`; the Workshop owns custody invocation on provision and
  resume; Phases require a Claim and plain option types; Evidence no longer
  carries keys nothing reads; Spec identity checks and previews go through
  repository custody and the dispatcher. Deferred from that review: the
  resume-push restructure (card 7), the `watch --dry-run` fold (F-5), the
  exception-wrapper deletion (card 13, contradicts the 0.12.0 spec item 2),
  and the Worth-exploring cards.
- v0.12.1 fixed three independent Review defects
  found while dogfooding: Review named its ephemeral preview clone in a shape
  `Workspace` rejects (it now uses `preview-review-issue-<n>-<hex>`, matching
  Spec); the report parser accepts exactly one JSON object even when the
  harness wraps it in a Markdown fence or prefixes a sentence, and still fails
  closed on two objects or trailing prose; and the Review prompt now states
  the report contract (one bare JSON object, severity and confidence limited
  to low, medium, or high). v0.12.0 concentrated Task Run Evidence, journal
  inventory, Phase transitions, repository custody, Verification Gate
  execution, Phase dispatch, and configuration projection in deep internal
  modules while preserving the version-1 persistence and CLI contracts. The
  operating, architecture, trust, visual, historical, and TLDR documentation
  now describes that ownership model consistently. v0.11.0 made `doctor` the
  single first-run health check: a new read-only `task template` check closes
  the one managed file
  nothing verified, and every FAIL now prints an exact remediation keyed on a
  canonical name (`DOCTOR_CHECK_NAMES` in `doctor.py`) rather than matched
  against rendered text — a new check without a fix fails a test. `init` and
  `onboard` gained `--yes` (safe defaults *plus* the auto-detected test
  command); `--no-input` deliberately keeps its stricter contract and still
  will not convert a detected manifest into a test-gate guarantee. First run
  now writes a ~20-line `machinist.yaml` that is semantically identical to the
  packaged 94-line reference, and `--help` is grouped by workflow stage.
  v0.10.0 added independent Review, guided
  onboarding and rehearsal, Harness plugins with provider-aware CI,
  explain/live status, structured Task intake, and local aggregate reports with
  opt-in OTLP export. Its plugin-capable Harness identifier remains compatible
  with the declared Pydantic 2.7 minimum. v0.9.0 made first-run readiness
  explicit and added
  durable progress and attempt history, gives recovery paths exact commands,
  safeguards active Claims during service lifecycle operations, and hardens
  harness authentication and session isolation. `machinist doctor --run-gates`
  now provides the authoritative preflight, while `sync-labels --check/--apply`
  makes label setup inspectable. Managed-workflow drift remains visible in
  `watch`, `update-check`, and `doctor`; upgrading the package does not update
  checked-in workflows, so repositories must run `machinist sync-workflows`.
  Both managed approval paths require write or admin access and record the
  approver's login on the approval comment. Existing repositories must run
  `machinist sync-workflows` to adopt it. 0.8.1 fixed a false Git-custody failure under
  `workspace.strategy: worktree` (issue #16). A worktree shares `config`,
  `hooks/`, and `info/` with its parent, so the custody guard was
  byte-comparing the developer's own `.git/config`. Config files a Workshop
  *shares* now compare by sensitive key (`gitconfig.py`, a subprocess-free
  parser); everything a Workshop owns, plus hooks and `info/`, stays
  byte-strict. Custody checkpoint version is now 2, so a Workshop retained
  across the upgrade needs `machinist retry`. 0.8.0 added three AI-native SDLC
  playbook adoptions: the harness verification feedback loop
  (`verification.harness_may_run_gates` opts out), the test-deletion guard
  (`limits.allow_test_deletions` opts out), and the spec template's
  `## Risks` section with the standalone-readable quality bar. 0.7.0 added
  `machinist update-check` (with a matching advisory `doctor` row) that
  compares the installed release against PyPI. CI runs on
  Ubuntu and macOS across Python
  3.12, 3.13, and 3.14, plus minimum-dependency, Ruff, mypy, coverage,
  package, and aggregate `CI gate` jobs.
- Safe recovery, Spec revision/abandonment, amendments, cancellation, queue
  controls, named verification gates, notifications, run inspection,
  repository portfolios, and the managed macOS watcher service all ship.
- All designed commands ship; two full issue→merge lifecycles have run
  end-to-end (issue #1 and issue #4), the second fully daemon-driven.
- Known limits: macOS is the proven OS for the daemon; Linux notifications
  exist via `notify-send` but are unexercised in practice. claude-code is the
  proven harness (other adapters' flags verified against docs, less
  exercised). The CI spec workflow now installs the selected Spec adapter from
  its descriptor and requires that adapter's declared repository secret.
