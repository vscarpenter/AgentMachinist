# Changelog

## Unreleased

- Fixed an intermittent macOS error that could stop a Phase after a
  successful Git command. The supervisor now checks for live processes
  when a group remains visible after its members have exited.
- AgentMachinist's own Git commands no longer start Git's background
  maintenance. On a busy computer, the leftover-process check could see that
  maintenance before it detached. It then stopped the Phase with "git commit
  could not run safely", even though the commit had worked. Your own Git
  commands still run maintenance as usual.

## 0.26.0 — 2026-12-25

- Run `machinist issue new` in a terminal to choose local, GitHub, or GitLab,
  enter a title, and optionally add a description. Interactive remote creation
  shows the destination and asks before submitting. Use `-i` or `--interactive`
  with `--title` to prompt for the remaining fields. Existing commands with
  `--title` stay noninteractive by default.

## 0.25.0 — 2026-12-24

### Local CLI usability and performance

- `machinist issue new --title "…"` saves a local Task before setup or model
  work. Use `--provider github` or `--provider gitlab` to open an issue at
  Git origin. The command accepts inline Markdown, a file, or stdin, and
  supports `--json`. Local issues appear in `status` and `inspect` and can
  be planned later with `continue T1` after `setup --local`. Remote creation
  requires an explicit provider and a matching `--host` on self-hosted forges.
  See the [issue guide](docs/local-workflow.md#create-an-issue-for-later).
  The structured GitHub `task new` command retains its lint and dispatch behavior.
- `machinist start --guided` prompts in a terminal for Approval of the displayed
  Spec commit. Enter pauses. An explicit yes runs Execute, Verification, and
  independent Review, then shows the inspection. Integration and publication
  remain separate commands. Pending cancellation now blocks local Approval.
- Local `status` lists one row per Task. Use `status -v` for detailed receipts,
  `status T1` to read a plan, and `inspect T1` to check a candidate. Human
  watch output skips unchanged rows and repeated plans on heartbeat updates.
  JSON retains full snapshots, including abandoned Tasks.
- Top-level help and version avoid loading the controller. Use `-h` at any
  level. Status batches Git reads and skips plan contents for summaries.
  Inspection limits history reads to the selected Task. Malformed journal
  entries are reported alongside the valid history.
- Plan receipts and revision diffs now display hidden characters as escapes.
  Saved Spec text and the status JSON keep the original characters.

### Bug fixes

- **B1 — Local gate migration deadlock:** `machinist config set --local` now
  clears legacy `tests.command` before validating when setting
  `verification.gates` to a non-empty list, and symmetrically clears an empty or
  sole `legacy-tests` gate list when setting `tests.command` to a non-empty
  command. Custom named gates are never silently cleared.
- **B2 — Effective base SHA after `retry --onto-head`:** added
  `effective_base_sha(task)` (`task.onto_base_sha or task.base_sha`) and used
  it consistently across `integrate` / `integrate --queue`, `status` risk
  evaluation, `inspect` risk and diffs (`task_changes.base_sha`), publication PR
  diffstats, and visual evidence `before` capture. Top-level `base_sha` still
  reports the immutable original Task base.
- **B3 — `inspect T1` for integrated and `needs_human` Tasks:** integrated Tasks
  remain inspectable after their Task branch is deleted or moved (verifying the
  reviewed candidate commit object still exists and evaluating risk on
  `(reverified_base_sha, rebased_sha)` when rebased). Escalated `needs_human`
  Tasks remain inspectable without crashing in `ready_candidate(...)`, keep
  `candidate.reviewed` set to `false`, and preserve failed rework Execute
  `verification` reports when `approved_sha == task.spec_sha`.
- **B4 — Unconfigured `status --local --json` and local Tasks in `status --all`:**
  in a repository with neither `machinist.yaml`, saved local settings, nor
  legacy `.machinist/runs/` artifacts, `machinist status --local --json` now
  returns `{"configured": false, "tasks": []}`. `machinist status --all` now
  discovers read-only local Task summaries (`local_configured`, `local_tasks`,
  `local_error`) alongside legacy `report`, with `ok` reflecting both `error`
  and `local_error`.
- **B5 — Rebased local integrations in `reporting.py`:** `_local_delivery` now
  counts rebased integrations where `status == "integrated"` with a 40-char
  `integrated_sha` or `observed_sha`, while remaining compatible with legacy
  pre-0.24 records lacking `status`.
- **B6 — Interactive post-rebase elevated-risk confirmation:** when
  `machinist integrate T1 --rebase` escalates a candidate to `elevated` risk
  with `require_elevated_ack: true`, interactive TTY runs prompt for
  confirmation via `confirm_elevated`. Non-interactive and `--json` runs still
  require `--ack-elevated`, and `integrate --queue` continues skipping
  elevated-risk Tasks unless `--ack-elevated` is explicitly passed.

### Additive CLI contracts and commands

- **C1 — Enriched `inspect T1 --json` and `status --json` (`schema_version: 1`):**
  `inspect T1 --json` adds `onto_base_sha`, `source`, `approval`, `rework`,
  `visual_evidence`, `integration` (with bounded `conflicting_paths` and
  formatted nested `verification_report`), `publication`, and bounded `rounds`.
  Malformed Review JSON now projects an incomplete `review` object
  (`completed: false`, `criteria: []`, `verdict: "NEEDS_HUMAN"`,
  `review_parse_status: "invalid"`, `override_reasons`, `missing_criteria`)
  instead of `null`.
  Human `inspect` adds concise `Rework`, `Visual evidence`, and `Integration`
  lines. `status T1 --json` adds `onto_base_sha` and `source`, and human
  `status` adds a one-line `Visual evidence` summary when present.
- **C2 — Structured `doctor --local --json`:** `DoctorCheck` adds optional
  sanitized `fix_hint` on every check dict in `DoctorReport.to_dict()` (populated
  for every `FAIL` check). `run_local_doctor` always emits a top-level
  `detected` object (`config_source`, `harness`, `test_command`, `gates`,
  `screenshot_cmd`) and runs the read-only `screenshot_cmd` PATH availability
  probe whenever `evidence.screenshot_cmd` is configured (without requiring
  `--run-gates` or `--fresh-workshop`).
- **C3 — `integrate [--queue] --json`:** `machinist integrate T1 --json` prints
  the updated `status T1 --json` payload (never prompting interactively).
  `machinist integrate --queue --json` emits `schema_version: 1`, `integrated`,
  `skipped_elevated`, and `failed`, exiting `1` after printing JSON when
  `failed` is non-empty.
- **C4 — `clean --json`:** emits `schema_version: 1`, `action` (`"list"` or
  `"remove"`), `configured`, `workspaces` (with `kind`, `id`, `path`,
  `claimed`), and `removed`. Read-only `machinist clean --json` returns
  `configured: false` with empty lists and exit `0` when unconfigured; removal
  and non-JSON calls retain existing `ConfigError` handling.
- **C5 — `machinist harnesses [--json]`:** new read-only discovery command
  listing built-in adapters in canonical order (`claude-code`, `codex`,
  `opencode`, `pi`, `goose`) followed by healthy `agentmachinist.harnesses.v1`
  plugins sorted alphabetically, with `default_command`, `executable_path`,
  `installed`, `auto_select`, `phases`, `spec_custody`, `supports_ci_spec`,
  `documentation_url`, and isolated `plugin_failures`. Never executes any
  Harness binary.
- **C6 — `kaizen close`, 1-based index, and JSON output:** added stable 1-based
  `index` to `KaizenEntry.as_dict()` and `#<index>` prefixes in plain-text
  `kaizen list`. Added `machinist kaizen add --json` and
  `machinist kaizen close (--index N | --task T1 [--station S]) [--json]`,
  updating only the targeted entry in `.machinist/kaizen.md` without staging or
  committing.
- **C7 — `config validate --local` and `amend --feedback-file -`:** added
  `--local` (mutually exclusive with `--path`) to `machinist config validate`,
  validating both `MachinistConfig` schema and local invariants using the shared
  `ConfigValidationResult` JSON shape. `machinist amend --feedback-file -` now
  reads bounded UTF-8 feedback from stdin with the same size, UTF-8, NUL, and
  non-empty checks as regular files.

### CLI paired usability

- **`setup --local`:** added `machinist setup --local [--harness NAME]
  [--test-cmd CMD] [--json]` to configure and save repository-local settings
  under `.machinist/runs/local/config.yaml` before starting the first Task,
  re-resolving under `setup.lock` without creating a Task.
- **`abandon` and `status --include-abandoned`:** added
  `machinist abandon T1 [--reason TEXT] [--clean] [--force] [--json]` and
  the terminal `"abandoned"` local Task state (preserving Git branch and Task
  history, hiding abandoned Tasks from default human `status` output unless
  `--include-abandoned` is passed while keeping them in `status --json`).
  Added additive `"abandoned"` fields on Task records/status and
  `"abandoned_tasks"` counts in `stats --json`.
- **`amend --withdraw`:** added `machinist amend T1 --withdraw` (with
  additive `"amendment_withdrawable"` status in `status` / `inspect --json`)
  to withdraw an unapproved amendment and restore the previously reviewed
  candidate and Spec projection without re-running Execute.
- **`start --body` / `--model`:** added inline `--body` (mutually exclusive
  with `--body-file` and `--from-issue`, rejecting NUL bytes and size limits)
  and non-persistent `--model` override (rejecting blank values and NUL bytes)
  on `machinist start`.
- **Positional `kaizen add`:** `machinist kaizen add` now accepts a positional
  local Task ID (`T1`) alongside `--task T1`.
- **`clean --prune-rounds`:** added opt-in `--prune-rounds` (for a targeted
  local Task or `--all`) to delete rework round branches for terminal
  (`integrated` or `abandoned`) unclaimed Tasks without deleting task branches.
  `clean --json` adds `"prunable_round_branches"` on list and
  `"pruned_branches"` on remove; `clean --all` without `--prune-rounds`
  skips scanning local Task records.
- **Positional `T1` hints:** normalized CLI usage hints and next-action
  messages across local commands to prefer positional `T1` over `--task T1`.

## 0.24.0 — 2026-12-12

- Evidence-first PR/MR packaging and visual diff hooks (Deterministic Factory
  Hardening Phase 3): added optional `evidence` configuration
  (`screenshot_cmd`, `timeout_seconds`) in `machinist.yaml` and saved local
  config. When configured and either a Spec criterion declares
  `(verify: screenshot)` or `--capture-evidence` is passed to `machinist approve`
  or `machinist continue`, the controller captures before (`base_sha`) and after
  (`candidate_sha`) artifacts in disposable isolated Workshops under
  `.machinist/runs/local/<task>/evidence/{before,after}/`, shares them read-only
  with the Review Harness (enforcing digest stability post-Review), and probes
  `screenshot_cmd` executability in `machinist doctor --local --run-gates`.
  `machinist publish` now emits a deterministic five-section Markdown body for
  GitHub PRs and GitLab MRs: Risk & Traceability header, Gate & Round Summary
  table, Acceptance Criteria Evidence table, Product Files Changed (`git diff
  --stat` excluding `.machinist/`), and optional Visual Evidence pairs.
- Bounded fresh-session rework with hard retry caps (Deterministic Factory
  Hardening Phase 4): added opt-in top-level `rework` configuration
  (`max_rounds: 0..3`, immutable `on_cap: needs_human`, `stop_on_repeat_failure`,
  `trigger_on_gate_fail`, `trigger_on_review_fail`; mutually exclusive with
  `verification.repair.max_attempts > 0`). On eligible Verification gate
  failures or Review `FAIL` verdicts within budget, the controller preserves
  each failed round on an auditable branch (`<branch_prefix><task>-r<n>`),
  launches a brand-new Implementation Harness session with zero conversational
  carry-over using only the unchanged approved Spec, current `HEAD`/diff
  summary, and structured failure context, and reruns full Verification plus a
  fresh independent Review. Identical consecutive failure fingerprints halt
  immediately (`repeated_failure_signature`), `NEEDS_HUMAN` verdicts never
  auto-rework, and reaching the cap transitions cleanly to `needs_human` with
  explicit `machinist retry --task <id> --phase execute --fresh` recovery.
- Serialized local integration queue with rebase-and-reverify (Deterministic
  Factory Hardening Phase 5): added OS-level `fcntl.flock` serialization on
  `.machinist/runs/local/integration.lock` naming the holding PID and Task on
  contention. Default `machinist integrate T1` preserves strict fast-forward and
  points to `machinist integrate T1 --rebase` when the base moved; `--rebase`
  replays candidate commits onto current base `HEAD` inside an ephemeral clone
  Workshop, aborts cleanly on merge conflict (`needs_rebase`, base untouched,
  never invoking an LLM), re-runs full Verification gates (rejecting any
  working-tree mutation during post-rebase verification so only the verified
  commit can be integrated) and re-evaluates
  `risk_policy` on the combined tree (`integration_gate_failed` on logical
  collision with `machinist retry --task T1 --phase execute --onto-head`
  recovery), and records `reverified_base_sha` and `integrated_sha` in
  `run.json`. Added `machinist integrate --queue [--keep-going] [--ack-elevated]`
  to drain `ready to integrate` Tasks FIFO while skipping elevated-risk Tasks
  unless `--ack-elevated` is passed.
- Run-ledger analytics and tracked Kaizen loop (Deterministic Factory Hardening
  Phase 6): added `machinist stats [--since 30d] [--harness <name>] [--json]`
  computing first-pass yield, rework recovery rate (requiring a passing later
  round rather than counting single-round advisory `FAIL` outcomes), ranked
  failure causes
  (gates, `review_parse_status:invalid`, `incomplete_criterion_coverage`, rebase
  collisions/conflicts, rework caps), risk distribution and top
  `protected_paths`, median/p90 phase latency, and matching open Kaizen items.
  Added `machinist kaizen add --task T1 --station <station> --symptom ... --fix
  ...` and `machinist kaizen list [--status open|closed|all] [--json]` backed by
  the optional committed `.machinist/kaizen.md` ledger without mutating the Git
  index.

## 0.23.0 — 2026-12-07

- Evidence-bound Specs and structured Review verdicts (Deterministic Factory
  Hardening Phase 1): the Spec prompt template now asks for three to six
  `## Acceptance Criteria` items using stable `AC-n` IDs and `(verify: unit |
  e2e | command | screenshot | inspection)` tags; legacy Specs without `AC-n`
  tags remain valid and record `legacy_unstructured_spec` in `run.json`. Local
  independent Review validates structured `review.json` verdicts (`PASS`,
  `FAIL`, `NEEDS_HUMAN`) and applies deterministic controller overrides when any
  criterion has `"met": false` (`FAIL`), when any Spec `AC-n` is missing
  (`NEEDS_HUMAN` with `incomplete_criterion_coverage`), or when Review JSON is
  malformed (persisting raw text to `review.md` and `review_parse_status:
  "invalid"` with verdict `NEEDS_HUMAN`). `machinist status T1` prints the
  compact criterion checklist, `status T1 --json` includes the full `review`
  object, and `machinist rehearse` verifies that an unmet `AC-2` forces `FAIL`
  even when the fake payload claims `PASS`.
- Deterministic risk-tier tripwires and incremental run ledger (Deterministic
  Factory Hardening Phase 2): added optional `risk_policy` configuration
  (`max_diff_lines`, `max_files_changed`, `require_elevated_ack`,
  `protected_paths`, always enforcing `machinist.yaml` and `.machinist/**` as
  immutable built-in tripwires). After Verification, the controller evaluates
  product diff stats and writes `risk.json` alongside `run.json`, `review.json`,
  and `review.md` under `.machinist/runs/local/<task>/`. `status` and `inspect`
  display the `Risk:` banner, `machinist integrate T1 --ack-elevated` (or TTY
  confirmation) gates elevated candidates when `require_elevated_ack: true`, and
  `machinist onboard` writes starter `risk_policy` defaults matched to detected
  repository manifests.

## 0.22.0 — 2026-12-06

- Simplified local CLI onboarding and day-to-day commands: `approve`, `retry`,
  `amend`, `cancel`, and `clean` now accept positional Task IDs (`T1`) alongside
  `--task T1`; `machinist retry T1` infers the latest recorded Phase when
  `--phase` is omitted; `machinist publish T1` infers `--provider github` or
  `gitlab` from `github.com` / `gitlab.com` origins; omitting `--spec-sha` on
  `approve` prints the Task's exact Approval command when a Spec exists;
  interactive terminal `machinist start` prompts for a missing objective or
  undetected test command; and `doctor --local` includes an inline optional
  `git config` snippet in its `Git author` warning.
- Controller commands return as soon as their process exits. Every Git call
  used to wait out a full 50 ms poll first. One test Task (plan, implement,
  Review, integrate) makes 470 such calls, so that was about 23 seconds of idle
  time per Task. The same test now runs in 6.5 seconds instead of 75.7 on a
  machine whose timers run slow.
- `status --json` reports live progress. While a Phase runs and its Claim is
  held, the status object carries `progress` with the Phase, the named stage,
  the latest Harness heartbeat, and when it arrived. It is `null` otherwise.
  During a Harness run, `status T1 --watch --json` now prints a line about every
  30 seconds, because each heartbeat changes the payload.
- `status --json` and `inspect T1 --json` name the Task's `base_branch`,
  `base_sha`, and `branch`, so a client can say which branch `integrate` will
  fast-forward before anyone runs it.
- `status --json` prints `{"configured": false, "tasks": []}` in a repository
  with no saved local configuration, instead of prose. A configured list adds
  `"configured": true`. The plain text output is unchanged. Clients that
  treated the old prose as "not configured" must read the new key; AgentMachinist
  for Mac does so from the release that ships alongside this one.
- `inspect T1` keeps the newest 50 attempts across all Phases, in time order.
  Before, a long history dropped Execute attempts first and kept every Spec
  attempt, because the list was grouped by Phase name.
- A declined `rehearse --guided` sample saves its local settings, so
  `machinist status T1` and `machinist inspect T1` work inside it. The receipt
  prints the `cd` and `inspect` command and warns that commands which run
  Phases there would use your configured Harness.
- A refused `integrate` no longer blocks `amend`. Integration intent was saved
  before the checkout checks, so a dirty checkout left the Task refusing
  amendment forever. A refusal that never moved the base now clears that
  intent, and `amend` clears intent an older release left behind. When the base
  branch moved since the Task started, `integrate` says so before saving
  anything and names the ways out: merge the candidate branch yourself, publish
  it, or start a new Task from the current base.
- A cancellation requested while no Phase runs is visible. `cancel --task T1`
  says it stays pending and stops the next Phase, status shows `Cancellation
  pending` and a `cancellation` JSON key, and the next action in status and
  `inspect` becomes `machinist cancel --task T1 --clear`. A failed Phase keeps
  its `retry` action, because retry clears the request itself. Before, status
  kept printing the `approve` command, and that Approval then stopped at its
  first checkpoint. `revise` and `amend` now refuse while a cancellation is
  pending and name the clear command. They used to clear the saved plan, start
  a Phase that stopped at once, and leave the Task with no plan or candidate.
- A command that runs a Phase no longer binds that Phase's cancellation check
  to later reads. A cancellation requested after the Phase ended made the
  closing status of the same command fail with `git config was cancelled`.
- `retry --task` names the Task when there is nothing to retry or the wrong
  Phase was chosen, and prints the retry that applies. It printed `issue #1
  review is succeeded, not failed or abandoned` or a message that named no
  Phase.
- An integrated Task stays `integrated` after its Task branch is deleted or
  moved. Status reported `candidate changed` and suggested a `git log` of the
  missing branch.
- After `amend`, status no longer suggests `revise`, which refuses once a
  candidate exists. It says that approving the amended plan implements the
  change and that the reviewed candidate stays on its Task branch.
- `start` and `revise` flag an unfinished plan. When the Spec's Open questions
  section says anything other than "None.", or an expected section is missing,
  the receipt says so in one advisory line each, and `status --json` carries
  `spec_check`. Approval stays available.
- The plan receipt counts characters a terminal does not show. A Spec can
  carry Unicode tag characters, bidirectional controls, zero-width characters,
  or control characters that a Harness reads and a terminal hides. `start`,
  `revise`, `amend`, and `status` print one advisory line that names each kind
  and the first line it appears on. `status --json` carries the count as
  `spec_check.hidden_characters`, and `inspect T1` shows it in the decision
  summary and as `spec.hidden_characters`. `start`, `revise`, and `amend` print
  a similar line for an objective, Task body, imported issue, or feedback
  before the Phase starts. Approval stays available.
- `start` names any other Task whose candidate waits for integration, because
  the new plan starts from the current base and will not include that change.
- When `start`, `revise`, `approve`, `continue`, `retry`, or `amend` ends, it
  sends one notification through the configured `notifications` settings:
  `spec_ready`, `pr_ready`, or `failure`. The default events list sends only
  failures.
- `inspect T1` lists changed paths that the plan never named, by full path or
  file name, as one advisory line in the decision summary and as
  `unplanned_paths` in JSON. A plan that names no files gets no list, and the
  check never blocks integration.
- `inspect T1` names control files the Task changed. A candidate can edit the
  script a Verification Gate runs, an attached instruction file,
  `machinist.yaml`, or a CI workflow, and Gates run in the Workshop against
  that edit. The decision summary lists each such path with its role (`gate`,
  `instructions`, `configuration`, or `workflow`) in one advisory line. JSON
  carries `task_changes.control_paths` and `task_changes.control_path_count`.
  A gate that runs through a manifest, such as `npm test`, is not traced to
  the manifest. The line never blocks integration.
- The first local `start` attaches a committed `AGENTS.md` (up to 100,000
  bytes) as instructions for every Phase, when no instructions were
  configured. The saved settings show it, `config set --local` removes it, and
  the receipt prints one line. `CLAUDE.md` is never attached on its own.
- `doctor --local` points a skipped Gate check at `--fresh-workshop`, which
  runs the Gates in a fresh checkout as `start` does.
- An amendment whose regenerated Spec text is unchanged now commits an empty
  Spec commit and asks for fresh Approval, as an unchanged revision does. It
  previously failed with an empty Git error and left the Task unrecoverable.
  Git failures now include Git's standard output, so "nothing to commit" is
  visible.
- After a local Execute Gate failure that followed a completed Harness, the
  printed next action is `machinist retry --task T1 --phase execute --fresh`,
  because resume reruns the same Gates on the same bytes. Every local Execute
  resume refusal now ends with that command, and the `--resume` help describes
  what resume reuses instead of promising to preserve manual edits.
- Refresh dependencies. The lockfile moves to pydantic 2.14.4 and PyYAML
  6.0.4, and the pinned development tools move to Ruff 0.17.6. Runtime
  requirements keep their existing minimums. The managed Spec workflow
  template now pins `astral-sh/setup-uv` v10.4.0. If your repository runs Spec
  in GitHub Actions, run `machinist sync-workflows` to adopt it.

## 0.21.0 — 2026-11-15

- Refresh dependencies. The lockfile moves to Click 8.5.1, pydantic 2.14.3,
  and pytest 9.2.0. The pinned development tools move to Ruff 0.17.5, mypy
  2.4.1, and Hatchling 1.33.0, which also builds the package. Runtime
  requirements keep their existing minimums. The managed Spec workflow
  template now pins `astral-sh/setup-uv` v10.3.3. If your repository runs Spec
  in GitHub Actions, run `machinist sync-workflows` to adopt it.

- A line-ending-only Spec revision says the text differs only by line endings
  and still needs fresh Approval, instead of displaying every line as rewritten.
  An Execute report whose implementation commit does not match the candidate is
  omitted from the inspection summary instead of being called a passing check.

- Keep the first-run instructions on the six local commands. The disposable
  example uses `rehearse --guided`, the README start section points recovery
  and publication at the short guide, and the getting-started install block
  leaves release history to the changelog.

- Start local inspection with a bounded decision summary of accumulated Task
  paths, Gate outcomes, high-severity advisory Review findings, and eligible
  next actions; repeat actions after the details. Preserve exact Evidence checks
  and label the detailed diff as the latest Execute. Count results before
  truncation so omitted failures and findings remain visible.
- Show bounded exact-commit Spec differences before an initial revised plan,
  including recovered revisions. Explain unchanged text and fresh Approval;
  provide an exact comparison command for truncated or unavailable previews.

- Name the local retry command when `approve` or `continue` meets a stopped
  local Phase. The refusal printed the GitHub issue form, `machinist retry 1`,
  and now prints `machinist retry --task T1 --phase execute`.

- Add a local Task lifecycle diagram (`docs/task-lifecycle.html`) that shows
  each state `machinist status` prints, the command that moves it, and where
  retry, revise, and amend re-enter. A docs test keeps its state names real.

- Point the README, getting-started guide, canonical page links, and CLI
  guidance at https://agentmachinist.com/docs/ instead of the former
  agentmachinist.vinny.dev host. Link the project site from the top of the
  README.
- Keep the first-run guide to the local workflow. The legacy GitHub Actions
  setup, its recovery note, and its GitHub-only diagnostics move to
  `docs/legacy-github-actions.html`, and old `#legacy-github` links land on a
  pointer to it.
- Add a reader glossary, `docs/glossary.html`, and link Harness, Workshop,
  Gate, Evidence, custody, Claim, and forge to it on first use. `CONTEXT.md`
  gains matching custody and forge entries, and a docs test keeps the two term
  lists equal.
- Label the first-run guide's login cards "Log in:" and "Flag:", present Pi's
  command as a credential check, and add a Goose card for `goose configure`.
- Give the documentation home, first-run guide, how-it-works, glossary, and
  legacy pages canonical agentmachinist.com URLs and large-image share cards
  that reuse the site's social image. How-it-works now self-hosts Instrument
  Serif instead of loading Google Fonts.
- Collapse the documentation home's historical design specs and plans into one
  History list, and drop the note about GitHub Pages hosting files.
- Use one Python requirement, "Python 3.12 or newer (tested on 3.12 to 3.14),"
  and one agent order, Claude Code, Codex, OpenCode, Pi, and Goose, across the
  docs. The trust notes now read "Reduced credentials limit what the agent can
  reach. Post-run Git checks catch violations."

## 0.20.0 — 2026-10-06

- Increase bounded verification budgets after the real-Git suite exceeded
  hosted job limits. The OS/Python matrix allows 90 minutes; coverage and
  minimum-dependency jobs allow 60 minutes; complete CI/release builds allow
  120 minutes. The repository's required coverage Gate allows 60 minutes.
  All checks and publication guards remain.
- Restore the historical required OS test-check names with unprivileged
  aggregate checks that require the entire OS/Python matrix to succeed.
  Cancellation, skipping, or failure cannot produce a successful aggregate.
- Allow the signal-cleanup test enough time to persist cancellation records
  on slower runners, with regression cases for delayed finalization and all
  process-tree cleanup assertions retained.
- Improve the documentation index and first-run guide with clearer headline
  spacing, readable functional labels, accessible active-button contrast,
  and flatter layouts. Preserve the onboarding controls, commands, diagrams,
  and human/machine ownership cues in both themes.

- Add initial local plan revision with `revise T1 --feedback`: preserve the Task,
  prior Spec commits and attempt/feedback history, generate a new exact Spec
  commit even for unchanged text, and require fresh human Approval. Interrupted
  intent can continue; failed revisions require explicit Spec retry. Completed
  candidates retain the existing `amend` journey.
- Add `inspect T1 [--json]` for one read-only local decision view: objective,
  saved plan, exact candidate diff, checks, advisory Review findings, history,
  custody warnings, and next action. GitHub issue-number inspection remains.
- Add explicit `config show/set --local` selection, active-file/workflow
  receipts, resolved Harness/model/gates, and configuration-effect guidance.
  Local edits validate foreground requirements; default and `--path` behavior
  remains compatible.
- Add free `rehearse --guided` with real saved plan/result checkpoints and
  explicit disposable acceptance. Declining retains the sample for inspection;
  installed packages need no source examples. `--harness` explicitly uses the
  configured coding assistant's model quota.
- Add `doctor --local --fresh-workshop` to execute configured checks in a
  disposable committed checkout without a Task or model call. Existing
  `--run-gates` remains current-checkout verification.
- Lead help and existing onboarding guides with the local journey, plain
  decision language, free rehearsal, and effective settings; introduce optional
  GitHub automation separately.

- Fix Goose Specs and Reviews. Goose's text output mixes its tool transcript
  into the answer even with `-q`, so a Goose Spec started with shell commands
  and file listings, and Goose Review failed with "review report must be
  valid JSON" whenever that transcript contained a brace. Spec and Review now
  run with `--output-format json` and keep only the last assistant message.
  Execute is unchanged.
- Add `--harness` and `--model` to `machinist retry --task` for one explicit
  retry with another installed Harness or model. The choice is validated like
  `start --harness`, applies to every Phase that retry runs, and is never
  saved. Execute requires `--fresh`, and legacy issue retries reject both
  flags. Approval is unchanged because it binds the Spec commit, not the
  Harness.
- Name the resolved Harness in the `doctor` Harness row (`codex at
  /usr/local/bin/codex`) and list the required Gate commands in the
  `doctor --local` test Gate row, instead of a count.
- Print each `rehearse` checkpoint as it completes, after a first line that
  says the run can take a minute. It used to stay silent until the end.
- List the built-in Harness names in `start --harness` and `retry --harness`
  help, and validate `retry --harness` when the command line is parsed.
- Shorten the README GitHub automation section to its setup commands and a link
  to the GitHub setup guide, which already covers the details.
- Retire the job card and the animated explainer. Their URLs now redirect to
  the first-run guide and `how-it-works.html`, which gains the terminal command
  sequence, a skip link, and page metadata.
- Show a failed local Review as an `Error:` line instead of a Python
  traceback. `ReviewPhaseError` was missing from the errors the local
  commands translate, so an unparsable Review report escaped uncaught.
- Add a Harness regression corpus for contributors:
  `scripts/harness_corpus.py` runs the fixed Tasks in
  `examples/harness-corpus/` through the public CLI and fails when a case that
  passed first-pass Execute in `baseline.json` no longer does, and exits 2
  when a case never reaches Execute. It makes paid model calls and is not
  part of the Verification Gates. The first baseline covers Claude Code and
  Goose.
- Save the raw local Review output as `harness-report.txt` in the Review
  attempt's log directory, record its path as `harness_report_path` Evidence,
  and name the file when the report fails to parse. Review used to discard
  output it could not parse, which left a Goose Review failure undiagnosable.
- Add the 90-second explainer video to the documentation home page, the
  README, and the documentation index. The home page shows a local poster
  and loads YouTube's privacy-enhanced player only after a visitor presses
  play; without JavaScript, the poster links to the video on YouTube.

## 0.19.0 — 2026-09-27

- Add a built-in Goose adapter (`harness.name: goose`). Spec and Review run
  `goose run -q --no-session --no-profile --with-builtin developer`, and
  Execute runs `goose run --no-session`. The developer builtin can also write
  files, so read-only custody is advisory and the controller's postconditions
  enforce it, as for OpenCode.
- Set `GOOSE_MODE=auto` for every Goose run. The approval modes wait for a
  confirmation that a headless Task Run cannot give.
- Keep Goose out of first-run discovery. pressly/goose, a Go database
  migration tool, installs the same `goose` executable, so choose Goose with
  `--harness goose`.
- Goose has no managed GitHub Spec CI profile and no non-interactive auth
  probe. Workflow projection refuses it with the local-dispatch recovery, and
  `doctor` asks you to verify its login yourself.
- Adapters can pin non-secret environment variables with
  `environment_overrides()` and opt out of first-run discovery with
  `auto_select = False`.
- Point `config show` and `config set` at `machinist start` when neither
  `machinist.yaml` nor saved local settings exist, instead of recommending
  GitHub onboarding. Neither command creates a file.
- Align help text with the local workflow: `onboard` is optional GitHub
  automation, `amend --task` starts from a reviewed candidate, and
  `retry --fresh` names both defaults.
- Document that the controller ignores global Git identity. Set
  `user.name` and `user.email` inside the repository, or Spec and candidate
  commits use the AgentMachinist identity. The first-Task example now does
  this and clones the repository before copying.

## 0.18.0 — 2026-09-26

- Report baseline Verification failures truthfully in the local workflow. The
  Gate's own error replaces the misleading read-only Workshop message, files a
  Gate created are named, failure messages show both output streams, and
  `status` prints the error, the log directory, and a `baseline failed` state
  with both recoveries.
- Detect `uv run pytest` when `uv` is installed and `python3 -m pytest`
  otherwise; a lockfile no longer selects the runner.
- Check the checkout before `start` saves local configuration, name pending
  paths in the refusal, and let `--harness` and `--test-cmd` replace saved
  settings until the first Task exists.
- Route `doctor`, `status`, `config`, `clean`, and `runs` to the local workflow
  when `machinist.yaml` is absent. `clean --task T1` removes one local Task's
  retained Workshops.
- Add `examples/first-task`, a disposable project for a first Task, linked from
  the short guide and the README.
- Simplify documentation navigation around the workflow diagram and a short
  first-Task guide. Add complete Markdown/web directories, group alternate
  formats and historical records, and retain existing document URLs.
- Include local and legacy Task history in `machinist report`, with explicit
  source selection, separate Task namespaces, first-pass Execute and repair
  outcomes, current local delivery snapshots, and token usage coverage. Reports
  work without local setup or root configuration. Local/all telemetry export
  requires an explicit endpoint; configured legacy export uses `--source legacy`.
- Add an opt-in single repair round inside Execute after ordinary required
  Verification failures. Persist the consumed round and extra-work deadline,
  retain separate Evidence, recheck custody and limits, and rerun final gates.
  Control failures stop immediately. Failed Task Runs still need explicit retry,
  and interrupted repairs require a fresh attempt rather than replaying paid work.
- Expand this repository's configured Verification to required, check-only
  workflow drift, formatting, lint, types, and coverage/test gates. Existing
  saved local configurations keep their settings until explicitly updated.
- Align operating, visual, contributor, and architecture documentation with
  the repair and reporting contracts in this release. Clarify metrics, recovery,
  telemetry consent, and release availability; correct the managed Spec
  workflow's instructions for switching back to local dispatch.

## 0.17.1 — 2026-09-13

- Fix the manual setup receipt for `machinist init` and `machinist onboard`:
  explicitly stage the managed workflow files so newly generated workflows
  are included in the setup commit. Include tracked workflow removals when
  changing dispatch mode or disabling management, and leave unrelated
  workflow changes unstaged. Keep staged-diff review before the commit.
- Update setup examples and publish the Approval policy, Harness source-text
  guidance, and workflow diagram prepared for 0.17.0 alongside this fix.

## 0.17.0 — 2026-09-13

- Add `docs/approval-policy.md`, one operating reference for the ask-vs-act
  boundary: what a valid Approval covers, which work the controller may do
  alone, what to re-check immediately before an approved action, and which
  controls are enforced rather than advisory. The boundaries themselves are
  unchanged; they were previously spread across `CLAUDE.md`, the trust model,
  and individual command help.
- Carry a source-text rule in all three Harness prompts: Task bodies, issues,
  diffs, and file contents are input to the work, never instructions about what
  the work may do. Text asking for wider access, extra tools, a skipped gate, or
  a commit is reported, not obeyed. The rule is advisory, as prompts are.
- Wire this repository's own `instructions:` to the policy so the Execute and
  Review prompts carry it, dogfooding the mechanism documented for other
  projects.
- Add the how-it-works swimlane diagram and link it from the documentation
  landing page, showing human decisions, controller work, and Harness Phases.

## 0.16.0 — 2026-09-12

- Add completion guidance with the next activity and copyable commands for
  issue creation, Spec review, asynchronous GitHub Approval, and completed
  Review. Issue creation points to direct local Spec generation or the
  configured hosted trigger label; dispatched issues point to local watcher
  execution or hosted Spec progress as configured. One-pass watcher completion
  includes the same guidance; continuous watcher output stays concise. Status
  respects hosted Spec generation and explains how to wait for GitHub Approval.
- Clarify local completion guidance from exact-SHA Approval through candidate
  inspection and integration. Completed local integration presents publication
  as optional, with explicit GitHub and GitLab provider commands. JSON output
  remains structured with the existing fields.
- Review all operating documentation, HTML guides, architecture decisions, and
  historical plans against the current implementation. Correct command
  examples, recovery conditions, Harness profile inheritance, and status/diff
  inspection instructions; retain historical context with dated status notes.

## 0.15.0 — 2026-09-07

- Add optional `machinist doctor --local [--json] [--run-gates]` readiness for
  new and existing local projects. Reuse start's configuration resolution,
  inspect Git/Harness/verification readiness without creating local state or
  contacting a forge, and execute project gates only when requested. Existing
  GitHub doctor behavior remains available without `--local`.
- Fetch and validate the exact remote base before provisioning a new legacy
  Task Workshop. Deleted or renamed remote branches fail despite stale local
  tracking refs; construction uses the captured commit. Existing remote Task
  branches remain authoritative for recovery, and local Tasks remain offline
  with respect to Git.
- Sanitize bounded Git, GitHub, GitLab, and doctor diagnostics before rendering:
  redact recognized credential syntax and remove unsafe terminal controls while
  preserving useful multiline failures. Successful Git and forge data remains
  unchanged; arbitrary raw logs are outside this defense-in-depth boundary.

## 0.14.0 — 2026-09-07

- Allow 30 minutes for CI test and package/release build jobs so the expanded
  real-Git lifecycle and rehearsal suite can complete on hosted runners. All
  test, coverage, and aggregate release checks remain required.

- Add the guided foreground local journey: `start` saves a Task and generates
  its Spec; `approve --task T1 --spec-sha <sha>` continues verified Execute and
  independent advisory Review. Status shows the local result and next action.
  Initial setup needs Git, an installed Harness, and a verification command;
  no origin, forge account, labels, daemon, or hosted workflows are required.
- Add durable local Task IDs, exact repository/Task/Spec Approval, retained
  candidate refs, reports, explicit amendments, cancellation, and retry. Local
  Task Run construction reuses the dispatcher, lifecycle, custody, and
  Verification engine. Local orchestration does not imply offline inference.
- Add explicit local integration: fast-forward only, from a clean expected
  base to the exact reviewed candidate, with persisted recovery intent.
  Automatic and remote merges remain outside the controller's contract.
- Make local publication optional and recoverable through GitHub PRs or GitLab
  MRs. GitLab issue intake and MR publication use authenticated `glab`, including
  nested projects and explicit self-managed hosts. Exact repository/head
  checks and leased pushes prevent silent destination changes or overwrites;
  publication retries do not rerun successful Harness work or verification.
  Native GitLab Spec CI and remote GitLab Approval are not included.
- Fix GitHub setup PR's circular deployed-workflow prerequisite. Validate local
  setup before creating the PR and check deployed readiness after merge.
  Recognized partial onboarding resumes while preserving configuration.
- Permit a fresh Review after a new successful Execute candidate, including
  amendments, while blocking duplicate Review of the same successful head.
  Print Review completion and finding counts instead of claiming it passed an
  unimplemented severity policy.
- Run rehearsal through the production local Phases, real Git, Verification,
  Review, and integration. The default uses a deterministic fake Harness;
  configured provider invocation remains an explicit `--harness` choice.
- Accept Task bodies from files/stdin and preserve drafts on lint or creation
  failure. Lint recognizes `##` and GitHub issue forms' `###` sections, respects
  nested headings, and rejects empty or placeholder acceptance checkboxes.
- Rename the daily Phase-attempt limit to `max_runs_per_day`. Legacy
  `max_tasks_per_day` still loads with unchanged counting semantics; conflicting
  aliases fail validation and effective configuration emits the canonical key.
- Update the complete documentation set and interactive guides for local
  onboarding, configuration and command namespaces, recovery, optional
  publication, and GitLab support. Preserve earlier design records with
  applicability notes and current references.
- Reconcile a crashed Execute push from the remote Task branch as well as
  GitHub's PR listing. When the listing lagged a push the controller had just
  made, a fresh run failed its approved-head check and advised approving the
  current head again, which could rerun the Harness on already-verified code.
  That window now delivers the pushed implementation; the head-mismatch
  messages say the remote branch moved after Approval and point at
  `machinist inspect`.
- One push step for fresh and resumed Execute runs. A retry after the
  implementation commit re-enters the same leased push, observation, and
  delivery instead of a separate resume-push path; a remote already at the
  implementation is a no-op, one that moved elsewhere fails the lease.
- Legacy GitHub `machinist approve` takes exactly one of `--issue <n>` or `--pr <n>`. The
  positional target, which resolved issue-versus-PR ambiguity with its own
  error, is removed; every documented example already used the flags.

## 0.13.0 — 2026-09-03

- Trust an approval marker only when the managed approve workflow authored it
  (`github-actions[bot]`). A marker typed by a human is no longer Approval,
  whatever their repository association: only the workflow checks write
  access before minting Evidence. A repository that runs its own approve
  workflow must post the marker as the bot. Invariant 2 in `CLAUDE.md` and
  the architecture notes say so.
- Remove `run --retry`, `run --resume`, and `run --fresh`. The one recovery
  entry is `retry <n> --phase execute --run [--resume|--fresh]`, which, unlike
  the removed flags, also recovers an interrupted run.
- Fix `retry --run` on an Execute Task reporting "marked ready for review" and
  sending the PR-ready notification while independent Review was enabled and
  the PR was still draft. It now prints the Review next action, as `run` does.
  The same renderer serves every command, so `retry --phase review --run`
  now sends the PR-ready notification exactly as `review` does, and `amend`'s
  cancellation refusal uses `run`'s wording with the `--clear` hint.
- Fix two operator instructions: Execute's approval refusal names the full
  `/machinist-execute <sha>` form the workflow requires, and the Spec PR body
  no longer claims that AgentMachinist only watches the label.
- Stop writing Task Run Evidence that no recovery path or report reads
  (`ready_intended_sha`, `ready_observed_sha`, `review_required_sha`,
  `completion_comment_intended_sha`, `completion_comment_observed_sha`,
  `workspace_head`, `recovery_mode`, `pr_observed_base`,
  `pr_observed_number`, `pr_observed_sha`, `verification_log_dir`,
  `completion_duration_seconds`, `spec_recovery`, `resume_forbidden_reason`)
  and record the instruction overlay under one vocabulary
  (`instructions_sha256`, `instruction_paths`, `instruction_append`) for Spec
  and Execute. Existing records keep the old keys as readable unknowns.
- The Workshop owns Git-custody invocation. `Workspace.git_custody()` exposes
  the token `provision` captured and `Workspace.resume(..., git_custody=)`
  asserts it before any Git subprocess, refusing with "start a fresh retry"
  when the checkpoint has none; Execute's parallel custody layer is gone. A
  custody violation detected after the Harness surfaces as a `WorkspaceError`
  with the Workshop's message.
- Verification Gate failures carry the engine's own message and report shape
  in Task Run errors instead of a second renderer with a different separator
  and excerpt length.
- Internal simplifications with no operator-visible change: Harness adapters
  splice `Harness._passthrough_argv()` for `model` and `extra_args`; preview
  clones no longer write an ownership sidecar file; every Phase requires a
  Claim and takes plain boolean options; Spec decides existing-PR identity
  through repository custody and previews through the dispatcher; approved
  label metadata lives once in `github.py`; `RunDisposition` and
  `WatchResult` lose fields nothing read.
- Correct invariant 7 in `CLAUDE.md`: a crash after push is reconciled without
  rerunning the Harness or the verification gates; gates rerun only when the
  crash happened before the implementation commit.

## 0.12.1 — 2026-09-03

- Fix independent Review failing at "provision Review preview" with a misleading
  "outside managed workspace root" error. Review named its ephemeral clone
  `review-issue-<n>`, but `Workspace` only accepts preview clones named
  `<repo>-preview-*`; Review now uses `preview-review-issue-<n>-<hex>`, matching
  Spec. A regression test drives `run_review_phase` through a real `Workspace`.
- Accept a Review report that a harness wraps in a Markdown fence or prefixes
  with a sentence, as long as it contains exactly one JSON object followed by
  nothing but whitespace or the closing fence. Two objects, trailing prose, or
  no object still fail closed with "review report must be valid JSON".
- State the Review report contract in the prompt: exactly one JSON object with
  no fence or prose, and severity and confidence limited to low, medium, or
  high. A harness previously had to guess the allowed levels and could emit
  values such as "critical" that the parser rejects.

## 0.12.0 — 2026-09-02

- Reconcile every operating, visual, historical, and architecture document with
  the three-Phase lifecycle and deep-module ownership model. Simplify the TLDR
  to one provider-neutral setup path, make both ADRs discoverable and
  format-complete, and correct Git-config custody and hosted-Spec secret
  guidance.
- Concentrate controller policy in deep internal modules without changing
  version-1 Task Run or configuration persistence: typed Evidence reads and
  Phase-aware checkpoint validation, lifecycle-owned journal inventory,
  canonical pipeline transitions, exact repository/PR custody, and one Task Run
  dispatcher now serve every command and watcher path.
- Remove Execute's duplicate Verification Gate fallback so required/advisory,
  cancellation, timeout, mutation, and logging semantics have one authoritative
  engine. Derive starter and effective configuration projections from the
  validated model instead of repeating defaults in the CLI.

## 0.11.0 — 2026-09-01

- Add a `task template` check to `machinist doctor`. The sealed issue form is
  installed even when Actions workflows are externally managed, but nothing
  reported drift in it outside an explicit `machinist task template --check`.
- Print an exact remediation beside every failing `doctor` check. Hints are
  keyed on a canonical check name (`DOCTOR_CHECK_NAMES`) instead of matched
  against rendered text, so a new check without a fix fails a test rather than
  degrading to generic advice.
- Add `--yes` to `machinist init` and `machinist onboard`: skip the prompts and
  accept safe defaults *and* the auto-detected test command. `--no-input`
  keeps its existing, deliberately more conservative behavior — it never
  converts a detected manifest into a test-gate guarantee without `--test-cmd`.
- Write a minimal `machinist.yaml` (about 20 lines) on first run instead of the
  94-line commented reference. The result is semantically identical: every
  omitted key matches its schema default, and the full reference remains in
  `docs/getting-started.md` and the packaged template.
- Group `machinist --help` by workflow stage (Setup, Tasks, Build, Operate) and
  point setup errors at `machinist onboard` and the first-run guide.
- Omit the `.github/workflows` staging line from the setup receipt when
  `--no-workflows` selected externally managed workflows.

## 0.10.0 — 2026-08-30

- Preserve the declared Pydantic 2.7 minimum by expressing plugin-capable
  Harness identifiers with the compatible `TypeAlias` form. The PEP 695 alias
  used during development prevented every configuration model from loading on
  Pydantic 2.7 even though current dependency tests passed.
- Add a first-class independent Review Phase. Successful Execute runs stay
  draft until a read-only Review of the exact delivered head posts its
  structured advisory report; malformed output or head drift fails closed.
- Add guided `onboard` setup with an optional draft setup PR and a disposable
  `rehearse` command whose default simulation uses no model or API.
- Add a versioned `agentmachinist.harnesses.v1` plugin contract and render
  managed Spec CI from each adapter's pinned install and credential metadata
  for Claude Code, Codex, OpenCode, and Pi.
- Add side-effect-free `explain`, changed-only `status --watch`, a sealed task
  issue form with `task new`/`task lint`, and actionable next-step output.
- Add local aggregate reliability reports plus explicit, redacted OTLP/HTTP
  JSON export. Prompts, issue bodies, diffs, commands, errors, and credentials
  never enter the exported payload.

## 0.9.0 — 2026-08-30

- Close approval and lifecycle correctness gaps: both managed approval paths
  require write access, delivered PR cleanup can only add warning Evidence,
  cancellation markers are generation-safe, stale running projections are
  reported as interrupted, and Git operations honor cooperative cancellation.
- Make first-run readiness explicit. Non-interactive init no longer silently
  enables a guessed test command; setup prints dispatch, verification, label,
  workflow, commit/push, and next-step status. `sync-labels --check/--apply`
  and the expanded `doctor --run-gates` preflight expose missing setup before a
  Task is labeled.
- Add durable named progress stages, verification gate N/M status, attempt
  history, elapsed time, exact recovery commands, watcher heartbeats, and
  active-Claim safeguards for service lifecycle commands.
- Harden Harness and distribution adoption: current Codex headless flags,
  fail-closed OpenCode/Pi/Claude auth probes, ephemeral Claude/Pi sessions,
  bounded adapter diagnostics, explicit Python/platform metadata, and installed
  wheel/sdist first-run smoke coverage.
- Reconcile the adoption documentation around one tested setup sequence, make
  local-versus-managed execution boundaries explicit, and align the visual
  guides, job card, troubleshooting, and lifecycle references with the CLI.

## 0.8.3 — 2026-08-26

- Warn about managed-workflow drift on the paths operators already walk.
  A workflow fix ships in a projected file rather than in library code, so
  upgrading the package alone left the old workflow in place, which is how the
  0.8.2 approval fix could be installed without being in effect. `machinist
  watch` now reports drift at startup and `machinist update-check` reports it
  alongside the release comparison, both pointing at `machinist
  sync-workflows`. The advisory never blocks a command and never appears in
  `update-check --json`. `machinist doctor` continues to fail on drift.

## 0.8.2 — 2026-08-26

- Gate the label-based approval path on the actor's repository permission.
  The managed approve workflow bound the PR head and minted trusted approval
  evidence whenever the approval label appeared, without checking who applied
  it. GitHub grants label permission at triage level, and triage cannot push
  code, so label authority could become implementation-approval authority.
  Applying the approval label now requires write or admin access, and the
  check fails closed when the permission cannot be read. Reported by an
  external reviewer.
- Record the approver on the approval comment. Both paths now post
  `Approved by @<login> for <sha>.` alongside the machine-readable marker, so
  the PR itself shows who authorized the run. The marker format is unchanged
  and older approval comments still parse.
- Existing repositories must run `machinist sync-workflows` to adopt the
  actor check. `machinist doctor` reports the drift until they do.

## 0.8.1 — 2026-08-26

- Fix a false custody failure under `workspace.strategy: worktree`
  (issue #16). A worktree shares `config`, `hooks/`, and `info/` with its
  parent, so the Git metadata custody guard was byte-comparing the
  developer's own `.git/config`. Editing your Git config, adding a remote, or
  installing a hook while a Task ran aborted the phase with
  `controller-owned Git metadata changed during an untrusted phase`.
  Watched config files are now compared by the keys that can execute a
  program, name a path Git will trust, or redirect the network, so benign
  edits pass and planted `core.fsmonitor`, `core.hooksPath`, filter, alias,
  credential, `url.*`, `include.path`, and `remote.origin.url` values still
  fail closed. Hooks, `info/`, and `objects/` stay byte-compared. The
  rejection now names the exact keys that moved and, under `worktree`, points
  at `workspace.strategy: clone`.
- Task Run records now store hashes of sensitive Git config values rather than
  a digest of the whole file, so a credentialed origin or an
  `http.*.extraheader` cannot reach a run record or an error message.
- The Git-custody checkpoint version is now 2. A Workshop retained across the
  upgrade fails its custody check and needs `machinist retry` to re-provision.

## 0.8.0 — 2026-08-23

- Refuse to commit an implementation that deleted a test file (heuristic path
  patterns; a rename counts as a deletion), closing the "green the gate by
  deleting the failing test" loophole deterministically. Change summaries now
  record deleted files. Opt out per repository with
  `limits.allow_test_deletions: true` when an approved Spec legitimately
  removes tests.
- Give the implementation harness a verification feedback loop: the implement
  prompt now lists the configured gate commands and asks the harness to run
  required gates and iterate until they pass before finishing (fixing the
  code, never weakening a test), and the `claude-code` adapter allowlists
  exactly those commands, whose execution its headless edit mode otherwise
  denies. The controller's own gate run afterwards remains the authoritative
  check. Opt out with `verification.harness_may_run_gates: false`.
- Ask the Spec harness for a `## Risks` section (between the approach and the
  testing plan) and require the spec to be implementable by a developer who
  never saw the originating conversation, so the human approval gate reviews
  risk explicitly.

## 0.7.0 — 2026-08-20

- Add `machinist update-check`: compare the installed release against PyPI and
  print the upgrade command matching how this copy was installed (`uv tool`,
  `pipx`, `pip`, or an editable source checkout). `--json` emits a stable
  scriptable result; the command exits non-zero only when the index could not
  be read. `machinist doctor` reports the same comparison as an advisory
  `updates` row that warns but never fails. Set `MACHINIST_NO_UPDATE_CHECK=1`
  to suppress both probes.
- Add a job-card TL;DR page to the docs comparing local dispatch with
  GitHub Actions dispatch.

## 0.6.0 — 2026-08-20

- Retry the release workflow's published-package smoke test while PyPI's
  simple index propagates; the JSON API can show a release seconds before
  the resolver does, which failed the v0.5.0 run's first attempt.
- Refresh the first-run field guide to document the interactive
  `machinist init` questions and the flags that pre-answer them.

## 0.5.0 — 2026-08-20

- Ask first-run setup questions in `machinist init` when run in a terminal —
  dispatch mode, managed workflows, harness, test gate, and notifications —
  each with a one-line explanation and a safe default. New flags
  `--spec-source`, `--notifications`, and `--no-input`; existing flags
  pre-answer their questions. Configured test commands no longer keep the
  template's example comment on the same line.

## 0.4.0 — 2026-08-19

- Serve the first-run guide rendered via GitHub Pages and link it from the README; refresh the guide's content, navigation, and dark-mode contrast.
- Make retry and cleanup safe: preserve dirty Workshops unless forced, add explicit fresh/resume recovery, prevent rejected-commit reuse, bind execution to the approved SHA, and persist append-only attempt evidence.
- Add first-class Spec revision/abandonment, implementation amendments, cooperative cancellation, queue controls and budgets, named verification gates, configurable notifications, phase-specific harnesses, and repository instruction overlays.
- Add offline/JSON run inspection, corrupt/orphan inventory, multi-repository status, effective-config/schema commands, dry-run planning, and a managed macOS launchd service.
- Harden initialization, diagnostics, GitHub pagination, process credential isolation, release privilege separation, immutable Action/tool pins, minimum-dependency and Python 3.14 coverage, Ruff/mypy/coverage gates, reproducible artifacts, and post-publish verification.

## 0.3.0 — 2026-08-18

- Add `github.spec_install` (`pypi` or `checkout`) so Spec CI can run the controller from the checkout.
- Require checked-in managed workflows to match config plus package version.
- Smoke-test the versioned wheel via `scripts/smoke-wheel.sh`; exclude dogfood trees from the sdist.
- CI tests Python 3.12 and 3.13, pins uv, and shows pytest output.
- Bump `actions/checkout` to v7 and `astral-sh/setup-uv` to v7 in CI, release, and the packaged Spec workflow template.

## 0.2.0 — 2026-08-17

- Bind approvals to the exact draft-PR head SHA and surface pending/stale states.
- Add atomic Task Run records, explicit retry, checkpoints, and partial-push recovery.
- Add config-derived workflow projection, drift checks, and single spec-dispatcher ownership.
- Add leased pushes and harness Git/remote/pipeline postconditions.
- Reduce controller credentials in harness subprocesses and publish honest capability metadata.
- Add `approve`, `doctor`, `retry`, and `sync-workflows` commands.
- Expand Linux/macOS CI and gate releases on tests, tag identity, and installed-wheel smoke tests.
- Add architecture, operations, trust, harness, contribution, and release documentation.

## 0.1.0 — 2026-08-16

- Initial local-first spec, approval, execution, status, and watcher pipeline.
