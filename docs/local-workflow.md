# Local workflow and optional publication

For a first Task, follow [Start here](tldr.md). This reference covers
[saving issues](#create-an-issue-for-later), local settings, context, recovery, and
optional publication in detail.
See the [documentation index](README.md) for other topics.

The local workflow takes a Task through Spec, human Approval, implementation,
verification, independent Review, and explicit local integration. GitHub or
GitLab can supply the initial issue and receive the completed change whenever
you choose to publish it.

This guide covers AgentMachinist 0.26.0, including interactive issue creation,
guided Approval, local inspection, and readiness in a fresh Workshop.
Use the [package installation](getting-started.md#install) and run local commands
in the repository you want to change. The existing
[GitHub issue workflow](getting-started.md#github-setup-and-automation)
remains available.

## Complete one Task

Try `machinist rehearse --guided` first. It uses a fake Harness in a disposable
project, pauses to let you read and approve the plan, then shows the change,
checks, and Review before you accept it. It makes no model or API calls;
`--harness` is the explicit option that invokes configured, potentially paid
Harnesses. Declining either decision retains the printed project path, where
`machinist status T1` and `machinist inspect T1` work. Commands that run Phases
there would use your configured Harness, because the fake one exists only
inside the rehearsal.

Start on a named branch in a clean Git repository with an initial commit,
an installed and authenticated Harness, and a verification command appropriate
to the project. This branch and commit become the Task's integration base.

```sh
machinist start "Reject unknown timezone names in parse_timezone with a ValueError" --test-cmd "uv run pytest"
```

**Guided start.** To stay in the terminal
through inspection, use `machinist start --guided "Handle invalid timezones"`
when creating the Task. This uses real model quota. Read the plan and its
commit SHA. At the Approval prompt, press Enter or answer `n` to save the plan
for later. Return with `machinist status T1`, using the ID that was printed.
Answering `y` authorizes only the displayed Spec commit. Execute, Verification,
and independent Review run in the foreground. The command then shows the
inspection, including the diff and any findings. Run `machinist integrate T1`
separately if you accept it.

Guided start requires a terminal for both input and output. Use a file path
with `--body-file` if you need more context. For piped input or output, use
plain `start` and the separate Approval command below. A one-time `--model`
override applies only to the initial Spec, even in guided mode.

First start reuses configured Harness profiles and required Verification Gates
when present. Otherwise it discovers an installed Harness that supports the
three Phases and detects a verification command from the project manifest. Use
`--harness codex` or another installed adapter to select it explicitly. Missing
Harness executables or a required Gate produce configuration guidance before
model work. Authenticate the Harness yourself. Setup does not probe provider
login or model access. Set a repository-local Git author to use your identity.
Without a local email, the controller uses its fallback identity. Supply
`--test-cmd` when detection cannot find a required verification command. Local
Review always runs, even if the GitHub configuration disabled optional Review.

Local settings are stored in `.machinist/runs/local/config.yaml`. The first
`setup --local` or `start` copies applicable settings from an existing
`machinist.yaml`, then sets local Spec dispatch, disables managed workflows
and telemetry export, and
enables Review. Subsequent local commands read the saved local configuration;
changes to the root file do not automatically propagate. Runtime files are
excluded through Git's local exclude file. Setup preserves the root config and
does not generate GitHub workflows, labels, or issue forms.

To prepare for a saved issue or configure settings before your first `start`,
choose one command below. Neither creates a Task or spends model quota.

```sh
machinist setup --local
# Or choose settings explicitly and print a JSON receipt
# machinist setup --local --harness codex --test-cmd "uv run pytest" --json
```

To inspect or change saved local settings, use the explicit `--local` selector:

```sh
machinist config show --local
machinist config set tests.command "uv run pytest" --local
machinist config validate --local
machinist config validate --local --json
```

`--path .machinist/runs/local/config.yaml` remains an alternative (`--local`
and `--path` are mutually exclusive). Without a root `machinist.yaml`, these
commands default to the saved local file.

The `tests.command` example applies when you use the single Gate. If you have
named `verification.gates`, edit those entries instead; the two forms cannot
be combined. When migrating with `config set --local`, setting
`verification.gates` to a non-empty list clears legacy `tests.command` before
validation, and setting `tests.command` to a non-empty command clears an empty
or sole `legacy-tests` Gate list; custom named Gates are never silently
cleared. Saved local settings for planning require at least one required Gate,
`review.enabled: true`, `github.spec_source: local`,
`github.manage_workflows: false`, `telemetry.otlp_endpoint: null`, and an
absolute Workshop root outside the repository. `config validate --local` checks
both the shared schema and these local constraints (returning the shared `ok`,
`path`, and `error` JSON shape under `--json`, including `not_found`, `yaml`,
`validation`, and `io` error kinds). Generic `config validate` without
`--local` checks only the shared schema.
Before the first Task, `--harness` and `--test-cmd` on `start` or `setup --local`
can replace saved settings. Once a Task exists, including a saved issue, those
flags must agree with any saved settings. Use `config set --local` to change
them. Changes to root `machinist.yaml`, including
this repository's workflow, format, lint, type, and coverage Gates, do not update
an already saved local configuration.

The verification command must work in an isolated checkout of committed files.
An existing `node_modules/`, `.venv/`, or other ignored dependency directory in
your working repository is not copied into the Workshop. Use a command that
prepares its environment, such as `npm ci && npm test` with a committed lockfile
or `uv run pytest` with a committed `uv.lock`. A command that leaves new files in
the Workshop stops the Spec Phase before any Harness work, and the error names
those files. A prepared absolute interpreter is another option, provided
its dependencies are installed and tests import the Workshop's code.

Before invoking the Spec Harness, the controller runs baseline verification in
that isolated Workshop. A failing baseline stops before model work, and
`machinist status T1` reports `baseline failed` with the Gate's error and log
directory. If the
failure is a missing dependency or unsuitable command, edit the required Gate
in `.machinist/runs/local/config.yaml` (`tests.command` or the corresponding
`verification.gates` entry), prepare any external dependencies, then retry the
saved Task:

```sh
machinist retry T1 --phase spec
```

Installing dependencies only in your original checkout does not repair the
Workshop environment. If you need to change the committed project baseline,
commit that change and start a new Task from the updated base.

The command saves a Task such as `T1`, verifies the baseline, generates its Spec
in the isolated Workshop, retains the exact Spec commit, and stops. Read the
Spec. The receipt adds one advisory line when the plan's Open questions section
says anything other than "None.", and one when an expected section is missing;
`status T1 --json` carries the same facts as `spec_check`. Approval stays
available, but an implementation tends to stop where its plan is silent.

The receipt also counts characters a terminal does not show. The Harness reads
every character of the Spec, and you approve what you can read. Four kinds
count: Unicode tag characters, bidirectional controls, zero-width characters,
and control characters such as an escape sequence. The line names each kind
with the first line it appears on, and `spec_check.hidden_characters` carries
the same count. Tag characters have no ordinary use in a plan. A zero-width
joiner inside an emoji is harmless, so the line is advisory and Approval stays
available. `start`, `revise`, and `amend` print a similar line when an
objective, Task body, imported issue, or feedback carries hidden characters,
before the Phase starts. The terminal
shows these characters as escapes such as `\u200b` in plans and revision
diffs. The committed Spec and the `spec` field in status JSON keep the
original characters.

If the initial plan needs correction, use `machinist revise T1 --feedback
"Keep the public API unchanged."` before implementation. Read its new Spec;
earlier Approval cannot authorize it. When satisfied, copy the full command
printed by the CLI:

```sh
machinist approve T1 --spec-sha <full-spec-commit-sha>
```

Approval records the repository, Task, exact Spec SHA, actor, and time. It
continues Execute, the configured Verification Gates, and independent Review
in the foreground. The controller retains a durable local candidate branch and
a report. Review findings are advisory; a completed Review does not mean that
every finding is resolved or that the change is safe to merge.

```sh
machinist inspect T1
machinist inspect T1 --json
```

Optional bounded repair is off by default.
Set `verification.repair.max_attempts: 1` in the saved local configuration to
permit one additional Harness invocation after an ordinary required Gate failure
inside the active Execute run. It defaults to `0`. The extra invocation and all
final Gates share `verification.repair.timeout_minutes` (default 10, range 1–240).
The Harness and individual Gate timeouts still apply. Detected control errors
and abnormal Gate outcomes disqualify repair; an ordinary nonzero exit cannot
establish whether its cause is code or infrastructure. See the
[repair contract](getting-started.md#bounded-verification-repair). Failed runs
still require explicit retry. Spec baseline verification and readiness checks
do not invoke repair.

`machinist status T1` shows the Spec text, exact commits, report path, and next action.
`status T1 --json` also includes saved publication and integration results, the
Task's `base_branch`, `base_sha`, `onto_base_sha`, `branch`, external `source`
provenance (or `null`), and a `progress` object while a Phase runs. Plain
text also prints a one-line `Visual evidence:` summary when captured artifacts
are present. `progress` names the Phase, the current stage, the latest Harness
heartbeat, and its time. It is `null` when nothing runs.

Without an ID, `machinist status` lists local Tasks once you have saved a
local issue or configured local work. Use `--include-abandoned` to show retired
Tasks. JSON always includes every Task. Use `status --all` for registered
repositories.

**Compact status.** Each local Task gets
one line. Follow `machinist status T1` to read a plan before Approval or
`machinist inspect T1` to examine a candidate before integration.
`machinist status -v` shows detailed receipts for the list.
`machinist status --watch` prints changed rows after the first list.
`machinist status T1 --watch --interval 2` prints just the progress line
when only the heartbeat changes. Add `--json` to stream a complete snapshot
on one line for each change. Press Ctrl-C to stop watching.

In an empty repository, `machinist status --json` and `machinist status --local --json`
print `{"configured": false, "tasks": []}`. Issues captured before setup appear
in `tasks` with `"configured": false`. The flag changes to `true` when you save
local settings. Local status does not query the forge.

The candidate is retained on `<branch_prefix>task-1` (`agent/task-1` by
default). `machinist inspect T1` brings together the plan, candidate diff,
Verification, Review, and recovery guidance without contacting a forge.
Integrated Tasks remain inspectable even after their Task branch is deleted or
moved (evaluating risk against the rebased range when integrated via
`--rebase`), and escalated `needs_human` Tasks remain inspectable while
preserving any failed rework Execute Verification report. After
`retry --onto-head`, risk, diffs, PR diffstats, and visual capture use the
replayed `onto_base_sha` while top-level `base_sha` keeps the original base.
`inspect T1 --json` preserves `schema_version: 1` and adds `onto_base_sha`,
`source`, `approval`, `rework`, `visual_evidence`, `integration`,
`publication`, and bounded `rounds`; malformed Review JSON renders as an
incomplete `review` object (`completed: false`, `criteria: []`,
`verdict: "NEEDS_HUMAN"`, `review_parse_status: "invalid"`) instead of `null`.
Its decision summary comes first: accumulated changed files from the effective
Task base to the candidate, Gate outcomes, high-severity Review findings,
concise `Rework`, `Visual evidence`, and `Integration` lines when present, and
the valid next actions. When the plan names files, the summary also lists
changed paths it never mentioned, as an advisory line; an extra test file is
often fine, but an unexpected path deserves a look. The summary repeats the
hidden-character count for the saved plan, taken from the exact Spec commit,
and `inspect T1 --json` carries it as `spec.hidden_characters`. The actions
repeat after the details. The summary stays
bounded, reports omitted paths/Gates/findings, and counts all validated results
before truncation. Findings remain advisory. Acceptance and amendment commands
appear only for an exact verified and reviewed candidate with consistent Evidence.
The detailed file list and diff are labeled as the latest Execute.

The summary also names control files the Task changed, each with its role. A
`gate` file is one a Verification Gate command names as a path. An
`instructions` file is listed in `instructions.paths`. `configuration` is
`machinist.yaml`, and a `workflow` file sits under `.github/workflows/` or is
`.gitlab-ci.yml`. Gates run in the Workshop, so a candidate that edits its gate
script was checked by the edited script. The line is advisory. `inspect T1
--json` carries the list as `task_changes.control_paths`, with the total in
`task_changes.control_path_count`. A gate that runs through a manifest, such as
`npm test`, is not traced to `package.json`.

### Acceptance criteria, structured Review, and risk tripwires

Specs may declare stable `AC-n` criteria under `## Acceptance Criteria` with an
explicit `(verify: unit|e2e|command|screenshot|inspection)` tag (targeting three
to six criteria; Specs without `AC-n` tags remain valid under a legacy fallback
recorded as `legacy_unstructured_spec` in `run.json`). Local independent Review
validates structured `review.json` verdicts (`PASS`, `FAIL`, `NEEDS_HUMAN`) and
enforces deterministic controller overrides: any criterion with `"met": false`
forces `FAIL`, missing Spec criteria trigger `NEEDS_HUMAN` with reason
`incomplete_criterion_coverage`, and unparsable Review output persists raw text
to `review.md` with `review_parse_status: "invalid"` and verdict `NEEDS_HUMAN`.

After Verification, the controller evaluates `risk_policy` (`max_diff_lines`,
`max_files_changed`, and `protected_paths`, always enforcing `machinist.yaml`
and `.machinist/**` as immutable built-in patterns) and writes `risk.json`,
`review.json`, `review.md`, and `run.json` under `.machinist/runs/local/T1/`.
`machinist status T1` and `machinist inspect T1` render the `Risk:` banner and
the compact criterion checklist (`[PASS] AC-1 (unit)`). When
`risk_policy.require_elevated_ack` is `true` and a candidate is `ELEVATED`,
`machinist integrate T1` requires `--ack-elevated` (or interactive confirmation
in a terminal) before fast-forwarding the local base branch.

When `evidence.screenshot_cmd` is configured and
at least one Spec criterion declares `(verify: screenshot)` — or when you pass
`--capture-evidence` to `machinist approve` or `machinist continue` — the
controller captures the effective base (`onto_base_sha` when set, otherwise
`base_sha`) and the candidate (`candidate_sha`) in separate disposable
Workshops. It stores the results in
`.machinist/runs/local/T1/evidence/{before,after}/` and checks their integrity
after Review.

When `rework.max_rounds` is set to `1`–`3` (mutually exclusive with
`verification.repair.max_attempts > 0`), eligible
Verification gate failures (`trigger_on_gate_fail`) or Review `FAIL` verdicts
(`trigger_on_review_fail`) preserve the failed round on
`<branch_prefix>T1-r<n>`, launch a brand-new Implementation Harness session
with zero conversational carry-over using only the unchanged approved Spec,
current `HEAD`/diff summary, and structured failure details, and rerun full
Verification plus a fresh Review. Identical consecutive failure fingerprints
halt immediately (`repeated_failure_signature`), `NEEDS_HUMAN` verdicts never
auto-rework, and exhausting `max_rounds` transitions cleanly to `needs_human`
until you run `machinist retry T1 --phase execute --fresh`.

To compare commits directly:

```sh
git diff <full-spec-commit-sha> <full-candidate-commit-sha>
```

Replace both placeholders with the displayed commits. This is the same diff
used by independent Review. For an amended Task, also compare the original base
branch with the candidate to inspect the accumulated change. To integrate the
accepted candidate locally:

```sh
machinist integrate T1
```

Integration is serialized under `.machinist/runs/local/integration.lock`
(`fcntl.flock`) so only one integration verifies and advances the local base
branch at a time. Default `machinist integrate T1` requires a clean checkout of
the expected base branch, the exact base and reviewed candidate commits, and
fast-forward ancestry. A changed base, changed candidate, or dirty checkout
stops integration. Intent is recorded before the update so a retry can
reconcile an interrupted integration without silently discarding edits. A
refusal that leaves the base untouched clears that intent, so `amend` stays
available. When the base branch moved since the Task started, run
`machinist integrate T1 --rebase` to replay commits onto current base `HEAD` in
an ephemeral clone Workshop, re-run all Verification gates, and re-evaluate
`risk_policy` before fast-forwarding. The original candidate keeps its Review.
The new commit gets Verification without a second model Review. Compare
`integration.candidate_sha` with `integration.integrated_sha` in
`machinist inspect T1 --json`.
If rebasing escalates risk to `elevated`
while `require_elevated_ack` is enabled, interactive terminals prompt for
confirmation (non-interactive and `--json` runs still require
`--ack-elevated`). Merge conflicts abort cleanly
(`needs_rebase`, base untouched, never calling a model) and post-rebase gate
failures mark `integration_gate_failed` (recoverable with
`machinist retry T1 --phase execute --onto-head`). `machinist integrate
--queue` drains `ready to integrate` Tasks FIFO by approval timestamp, skipping
elevated-risk Tasks unless `--ack-elevated` is passed, and stopping on the
first failure unless `--keep-going` is set. `machinist integrate T1 --json`
prints the updated `status T1 --json` payload; `--queue --json` prints
`schema_version: 1`, `integrated`, `skipped_elevated`, and `failed` (and exits
`1` after printing JSON when `failed` is non-empty). The command does not push
or merge a remote PR/MR.

### Run-ledger analytics and Kaizen log

To inspect factory performance across local `run.json` ledgers:

```sh
machinist stats --since 30d
machinist stats --harness codex --json
```

`machinist stats` reports first-pass yield, rework recovery rate, ranked top
failure causes, risk distribution and top `protected_paths`, median/p90 phase
latency, and matching open items from `.machinist/kaizen.md`. To append a dated
process-improvement entry without staging or committing it:

```sh
machinist kaizen add T1 --station review --symptom "Missed edge case" --fix "Add pattern to CLAUDE.md"
machinist kaizen add T1 --station review --symptom "Missed edge case" --fix "Add pattern to CLAUDE.md" --json
machinist kaizen list
machinist kaizen close --index 1
machinist kaizen close --task T1 --station review --json
```

`kaizen add` accepts the Task ID either positionally (`T1`) or with `--task T1`.
`kaizen list` prefixes each line with its stable 1-based `#<index>` (and
includes `"index"` in JSON across all entries regardless of `--status`).
`kaizen close` takes either `--index N` or `--task T1` (with optional
`--station` to disambiguate), updates only that entry from `open` to `closed`
in `.machinist/kaizen.md`, and never stages or commits the change. Both
`kaizen add --json` and `kaizen close --json` emit `schema_version: 1`, `path`,
and `entry`.

Local status and completion receipts name
the next human activity and supply commands with the saved Task ID and exact
Spec SHA where needed. The default path is `start`, read and approve the Spec, inspect the
candidate and Review report through `inspect T1`, then `integrate T1`.
After integration, the CLI reports that local work is complete and offers
optional publication commands with `--provider github` or `--provider gitlab`.
Choose one only when you want to share the candidate. Text guidance is kept
out of JSON output; the existing structured fields remain available.

## Optional local readiness

`machinist doctor --local` is an optional readiness check.
You can still begin with `start` directly; this check adds no required
onboarding step.

```sh
machinist doctor --local
machinist doctor --local --json
```

It uses the same configuration resolution as `start`: saved local settings
win, otherwise it previews applicable root settings and discovery without
saving them. It checks a committed named Git branch, Git identity, clean
checkout, Workshop location, Harness executables and Phase support,
required Verification Gates and their command entry points, and `screenshot_cmd`
availability whenever `evidence.screenshot_cmd` is configured (read-only PATH
lookup; never executed). Adapter-supported
version, compatibility, and authentication probes run without a model call;
plugins without authentication probes need manual verification. Authentication
readiness does not establish quotas or access to a particular model.
Under `--json`, every check includes a `fix_hint` (`null` unless the check
failed) and the top-level report includes a `detected` block with
`config_source` (`saved`, `root`, `discovered`, or `null`), `harness`,
`test_command`, `gates`, and `screenshot_cmd`. Run `machinist harnesses --json`
to inspect all built-in and installed plugin Harnesses without executing them.

Git ignores global identity settings in the controller. Without a repository
`user.email`, readiness warns that commits use the AgentMachinist identity.
With an email set, Git must resolve a valid author and committer. An
unsafe runtime-exclusion path fails readiness. If exclusion is not established,
the check warns that `start` must still apply and verify it against your ignore
rules; it does not modify those rules to test them.

By default, the controller creates no Task, Claim, Workshop, runtime/config
file, Git exclusion, or ref. It makes no forge or release-update request and
does not run Verification Gates. A configured command being available does
not mean its tests passed.

To explicitly execute the configured Gates:

```sh
machinist doctor --local --fresh-workshop
# Or run in your current checkout:
machinist doctor --local --run-gates
```

`--fresh-workshop` uses a disposable clone of committed `HEAD` and the shared
Verification engine. It leaves controller Git metadata unchanged and creates
no Task or model call. Project commands can write files or download dependencies.
It checks the committed baseline that a new Task would receive; ignored local
dependency directories are not copied.

`--run-gates` instead uses your **controller checkout**. It does not prove
the isolated Workshop baseline, which `start` still checks before Spec work.
Resolve reported readiness failures before running Gates. Plain `doctor` runs
these same checks when no root `machinist.yaml` exists and checks the existing
GitHub setup otherwise.

## Create an issue for later

Use `machinist issue new` from anywhere in the Git working tree to record an
idea without running a Harness, starting Verification, or applying a dispatch
label.

### Interactive prompts

Run `machinist issue new` in a terminal. Press Enter for the default
local destination or type `github` or `gitlab`. For example, on a GitHub project
you'll see the following prompts.

```text
Destination (local, github, gitlab) [local]: github
Title: Explain invalid timezones
Description (optional, Enter to skip): Show the rejected name.
Title: Explain invalid timezones
Create GitHub issue at github.com/team/demo? [y/N]: y
```

For a self-hosted forge, type the exact origin hostname when asked or pass
`--host`. Check the destination before submitting. Enter at the final remote
prompt cancels without contacting the forge or writing a draft. Local issues
save as soon as you finish the description.

Flags fill in answers. For example, `machinist issue new --provider local`
asks only for a title and description. Use `--body-file details.md` for
multiline Markdown. Supply a title and keep prompts for the remaining
fields with `-i` or `--interactive`.

```sh
machinist issue new --interactive --title "Explain invalid timezones"
```

Supplying `--title` alone skips prompts, including remote confirmation.
Scripts, redirected input or output, `--json`, and `--body-file -` require
`--title` and cannot use `-i`.

### Create an issue with flags

```sh
machinist issue new --title "Explain invalid timezones" --body "Include the rejected name."
machinist status
machinist inspect T1
```

The default `--provider local` saves a Task under
`.machinist/runs/local/tasks/` with an ID such as `T1` and state
`awaiting spec`. It needs a named branch with an initial commit. You can
capture the issue with unfinished edits and before installing a Harness.
The Task records the branch and committed HEAD at creation. Uncommitted
edits and later commits stay outside that base. If you skip the description,
the title also becomes the Task body. No Task branch is created yet.

When you're ready to plan, commit or stash any changes. Run
`machinist setup --local` if you haven't configured local work, then
`machinist continue T1` with the printed ID. Planning uses model quota
and stops for Approval of the exact Spec commit. To retire an idea without
planning it, use `machinist abandon T1`.

To open a remote issue, select the provider matching the repository's
Git `origin`. Each example below submits immediately. Choose one.

**GitHub with a Markdown file**

```sh
machinist issue new --provider github --title "Explain invalid timezones" --body-file details.md
```

**GitLab.com with a JSON receipt**

```sh
machinist issue new --provider gitlab --title "Explain invalid timezones" --json
```

**Self-managed GitLab**

```sh
machinist issue new --provider gitlab --host gitlab.example.com --title "Explain invalid timezones"
```

Authenticate `gh` for GitHub or `glab` for GitLab. Nested GitLab projects
are supported. For a self-hosted forge, confirm the exact origin host with
`--host`. The receipt gives the issue URL and a `machinist start --from-issue`
command to import it as a local Task later. Creating a remote issue does
not allocate a local Task ID. Use `task new` for the structured GitHub
template and optional dispatch.

Use a one-line title of up to 500 characters. Supply one optional Markdown
description with `--body`, `--body-file PATH`, or `--body-file -` for stdin.
Descriptions must be nonempty UTF-8 text without NUL bytes, up to 50,000
bytes by default. Local capture uses the configured `limits.max_issue_body_chars`
as its byte limit. Remote descriptions are saved under
`.machinist/runs/intake/` before submission. If submission fails, check the
project for a matching issue before retrying with the printed draft path.

Add `--json` for a receipt with `schema_version`, `provider`, `title`, and
`next_action`. Local receipts include `task_id`, `base_branch`, and `base_sha`.
Remote receipts include `host`, `repository`, `number`, and `url`.

## Provide existing context

A nonempty, size-bounded `AGENTS.md` committed at the repository root becomes
instructions for every Phase on first local setup (`setup --local` or `start`)
unless the root configuration already specifies `instructions`. Check the
saved paths with `machinist config show --local`. See
[instruction overlays](getting-started.md#phase-harnesses-and-instruction-overlays) to change it.

A Markdown file, inline text, or stdin can provide a richer Task body, and
`--model` overrides the model for the initial Spec run only (never saved to
`.machinist/runs/local/config.yaml`):

```sh
machinist start "Handle an invalid timezone without crashing" --body "Reject unknown names with ValueError."
# Or choose one of these alternatives
# machinist start "Handle an invalid timezone without crashing" --body-file ../task.md
# machinist start "Handle an invalid timezone without crashing" --model MODEL
# Or read stdin instead:
# cat ../task.md | machinist start "Handle an invalid timezone without crashing" --body-file -
```

`--body` and `--body-file` are mutually exclusive, and neither can be combined
with `--from-issue`. These examples keep `task.md` outside the repository. The clean-checkout
requirement still applies when reading stdin. If the file is inside the
repository, commit it first or keep it in an ignored location; a new untracked
Task file otherwise makes `start` refuse the checkout.

For issue intake, authenticate the appropriate forge CLI and use the exact
issue URL:

```sh
machinist start --from-issue https://github.com/team/project/issues/42
# Or GitLab:
# machinist start --from-issue https://gitlab.com/team/subgroup/project/-/issues/42
# Or self-managed GitLab:
# machinist start --from-issue https://gitlab.example.com/team/project/-/issues/42 --provider gitlab --host gitlab.example.com
```

GitHub uses `gh`; GitLab uses `glab`. Authenticate for the selected host before
importing, for example `gh auth login --hostname github.com` or
`glab auth login --hostname gitlab.example.com`. Import accepts HTTPS issue URLs
without credentials, query strings, or fragments. `--host`, when supplied,
must match the URL. `--from-issue` cannot be combined with an objective,
`--body`, or `--body-file`. Local
Task IDs remain independent of issue numbers: imported issue 42 can become
`T1`. The external source is saved as provenance. Importing an issue does not
install automation or turn remote labels/reviews into local Approval.

For the existing GitHub issue-template path, `machinist task new --title
"Handle an invalid timezone without crashing" --body-file task.md` accepts
file input; `--body-file -` reads stdin. Lint accepts `##` and GitHub's `###`
field headings. An Objective needs at least six words, and acceptance
checkboxes need observable, non-placeholder text. Drafts are preserved when
lint or publication fails so corrections do not require retyping the Task.

## Amend or recover

For an initial saved Spec before a candidate exists, keep its Task and revise
the plan:

```sh
machinist revise T1 --feedback "Keep the public API unchanged."
# Read the new Spec and approve its newly printed SHA.
```

Revision works only before Approval. Once you approve a Spec, `revise` refuses;
if the approved plan proves wrong, let the candidate finish and `amend` it, or
start a new Task. Revision generates a new Spec and stops for a fresh human
decision. Before the replacement plan, its receipt shows a bounded
textual difference between the exact previous and new Spec commits. Identical
text still receives a new commit and requires fresh Approval. Completed revision
recovery through Spec retry or continue uses those same saved commits.
If the comparison is too large or unavailable, the receipt gives an exact Git
comparison command; an unavailable comparison does not hide the saved plan.
Difference previews use the existing diagnostic sanitizer for recognized
credentials and terminal controls, rather than guaranteeing arbitrary text is
secret-free. Revision does not implement the change. Recover a failed Phase
with explicit retry first.

Amendment is for feedback on a completed, verified and reviewed candidate:

```sh
machinist amend T1 --feedback "Also show which timezone value was rejected."
# Or read bounded UTF-8 feedback from a file or stdin:
# machinist amend T1 --feedback-file ../notes.md
# cat ../notes.md | machinist amend T1 --feedback-file -
# Inspect the new Spec and approve its newly printed SHA.
# Or withdraw an unapproved amendment back to the previously reviewed candidate:
# machinist amend T1 --withdraw
# machinist amend T1 --withdraw --json
```

The earlier Approval cannot authorize the new Spec. While the amended Spec is
still unapproved and `inspect T1 --json` reports `amendment_withdrawable: true`,
`machinist amend T1 --withdraw` restores the previously reviewed candidate and
Spec projection without re-running Execute and clears any pending cancellation.
It refuses if the branch moved unexpectedly, a Claim is held, the Task is
abandoned, the amendment is already approved, a publication is in flight, or
prior reviewed Evidence or Spec history no longer matches. Prior candidate and Task
Run history remain available. A later successful Execute receives a fresh
Review; continuing the same successful candidate does not repeat that Review.
Once local integration has begun, start a new Task from the current base
instead of amending the integrated Task.

For interrupted or failed work, inspect status and retry explicitly (`T1` may be passed positionally or with `--task T1`, and `--phase` is inferred from the latest recorded Phase when omitted):

```sh
machinist retry T1
# Or name the Phase / start a fresh Workshop rather than reuse retained edits:
# machinist retry T1 --phase execute --fresh
# For a failed Review instead:
# machinist retry T1 --phase review
```

Local retry runs immediately in the foreground and requires the current failed
Phase. Review saves the Harness's raw output as `harness-report.txt` in its
attempt's log directory under `.machinist/runs/local/logs/`, and an invalid
report names that file in its error. Read it before retrying Review, because
the same Harness and prompt usually fail the same way.

Execute retry resumes retained edits by default: it skips a completed Harness
and reruns the Gates on the same bytes. `--fresh` selects a new Workshop and
reruns the Harness. After a Gate failure, or when resume is refused (edited
bytes, changed configuration, or a missing Workshop), the printed next action
is `machinist retry T1 --phase execute --fresh`. Every retry clears a
pending cancellation, and resume validates retained Workshop custody before
reuse. Recovery after the implementation commit uses the saved result instead
of repeating successful implementation or verification. `machinist continue T1` advances eligible work or reports the next
human action; it does not grant Approval or replace explicit retry. If a repair
was interrupted or ended in failure, timeout, or cancellation, use
`machinist retry T1 --phase execute --fresh`: resume cannot replay paid
repair work.
A completed repair with valid retained state can resume Verification only within
its saved deadline. Fresh Execute attempts receive a new repair budget; ordinary
resume does not replenish it.

If a Harness keeps failing for reasons outside the Task, such as a rate limit or
an outage, choose another installed Harness or model for one retry:

```sh
machinist retry T1 --phase execute --fresh --harness codex
machinist retry T1 --phase review --harness claude-code --model claude-opus-5-5
```

The choice applies to every Phase that retry runs, including the Review that
follows Execute, and it is never saved. Task Run Evidence records the Harness
and model each Phase used. Approval still covers the same Spec commit. Execute
requires `--fresh` with a new choice, because resuming would mix retained edits
from two Harnesses. To change the Harness for later Tasks, edit the saved
settings with `machinist config set`. The controller never switches Harnesses
on its own.
Changing configured Gates, limits, instruction overlays, or enabled repair
settings requires a fresh Execute attempt. If retained implementation work
already consumed its instructions, passing verification does not reread them.
A new repair invocation on resume must reconstruct those instructions and
match their saved digest; missing or changed files require `--fresh`.

```sh
machinist cancel T1 --reason "Requirements changed"
```

Cancellation is cooperative and leaves durable Evidence. Resolve the cause
before clearing it with `machinist cancel T1 --clear`, then use the
recovery action shown by status before continuing. A cancellation requested
while no Phase runs stays pending and stops the next Phase at its first
checkpoint. Status shows it as `Cancellation pending` (and as `cancellation` in
JSON). Until you clear it, status and `inspect` name the `--clear` command
instead of `approve` or `continue`. `retry` clears the request itself, so a
failed Phase keeps its retry action. `revise` and `amend` refuse while a
cancellation is pending, because each would replace the saved plan and then
stop at once.

To retire an unwanted or superseded local Task without deleting its Git branch
or history:

```sh
machinist abandon T1 --reason "Superseded by T2"
# Or, after setup, also remove the retained Workshops:
# machinist abandon T1 --clean --json
```

`abandon` marks the Task itself terminal (`abandoned`), hiding it from default
text `status` output while keeping it visible under
`machinist status --include-abandoned` and always present in
`machinist status --json`. It refuses for an already-abandoned or
already-integrated Task, while a Claim is held, while a publication is in
flight, or while an integration is in flight or already recorded (including
when the candidate is already on `base_branch`). With `--clean`, retained Workshops for that Task are removed after
the standard safety checks (or with `--force` for dirty/unretained Workshops);
if any safety check fails, `abandon` exits before marking the Task abandoned.

### Local Task states

Whole-Task terminal `abandoned` is distinct from per-phase `<phase> abandoned`,
which describes a single stopped Phase attempt recorded in the lifecycle journal:

| State | Meaning | Typical next action |
| --- | --- | --- |
| `awaiting spec` | Saved issue or Task waiting for its initial plan | Run `machinist setup --local` if needed, then `machinist continue T1` from a clean checkout. Use `machinist abandon T1` to retire it. |
| `baseline failed` | Baseline Verification failed before Spec Harness work | Fix Gate and `machinist retry T1 --phase spec`, or start a new Task |
| `awaiting approval` | Saved Spec waits for exact-SHA human Approval | `machinist approve T1 --spec-sha <sha>` or `machinist revise T1 --feedback ...` |
| `approved` | Spec approved; Execute has not produced a matching candidate | `machinist continue T1` |
| `awaiting review` | Verified candidate waits for independent Review | `machinist continue T1` |
| `needs_human` | Rework stopped at round cap, repeated failure, or Review escalation | `machinist retry T1 --phase execute --fresh` |
| `needs_rebase` | `integrate --rebase` hit a merge conflict; base untouched | `machinist retry T1 --phase execute --onto-head` |
| `integration_gate_failed` | Rebased candidate failed post-rebase Verification; base untouched | `machinist retry T1 --phase execute --onto-head` |
| `ready to integrate` | Verified and reviewed candidate matches the exact Spec and branch | `machinist integrate T1` or `machinist amend T1 --feedback ...` |
| `integrated` | Terminal: local base branch integrated this candidate | Optional `machinist publish T1` |
| `abandoned` | Terminal whole-Task retirement via `abandon`; branch and history retained | None (`machinist status --include-abandoned` shows it) |
| `<phase> retryable` | Phase (`spec`, `execute`, `review`) marked ready for continuation | `machinist continue T1` |
| `<phase> running` | Phase holds an active Claim | `machinist cancel T1` |
| `<phase> interrupted` | Persisted `running` Phase without a held Claim | `machinist retry T1 --phase <phase>` |
| `<phase> failed` | Phase attempt failed | `machinist retry T1 --phase <phase>` (or `--fresh` after Execute Gate failure) |
| `<phase> cancelled` | Phase attempt ended by cooperative cancellation | `machinist retry T1 --phase <phase>` |
| `<phase> abandoned` | Single Phase attempt marked abandoned in the journal (not the whole Task) | `machinist retry T1 --phase <phase>` |
| `evidence unavailable` | `inspect` detected corrupt or mismatched Evidence without a recovery action | Inspect `git log --oneline <branch>` |

## Publish when useful

The completed candidate can remain local, be integrated locally, or be shared
through a forge. Configure exactly one origin URL matching the intended
repository and authenticate `gh` or `glab` for that host:

```sh
machinist publish T1
# Or name the provider explicitly:
# machinist publish T1 --provider github
# machinist publish T1 --provider gitlab
# Or self-managed GitLab:
# machinist publish T1 --provider gitlab --host gitlab.example.com
```

The origin repository must have the Task's base branch. Use an HTTPS or SSH
Git URL; separate `remote.origin.pushurl` settings, Git URL rewrites, and
ambiguous origin URLs are rejected. For HTTPS GitLab publication the controller
uses host-bound `glab` credentials for its Git subprocesses. SSH transport needs
your configured SSH authentication as well as forge API authentication.
The CLI infers the provider on `github.com` and `gitlab.com`. On other hosts,
supply `--provider`. The optional `--host` checks the origin host. It cannot
redirect publication. Issue provenance does not select the publication target.

Each command is an explicit publication decision. The controller checks the
approved Spec, successful Execute and Review Evidence, exact candidate branch,
and forge/origin identity, refusing any Task in `needs_human`. It records the
intended SHA and remote lease before pushing, renders a deterministic
five-section PR/MR body (Risk & Traceability header, Gate & Round Summary
table, Acceptance Criteria Evidence table, Product Files Changed excluding
`.machinist/`, and optional Visual Evidence pairs), and verifies the resulting
PR/MR's repository, number, branch, base, head, and open state. An existing
unowned branch or closed/merged change cannot be silently reused.

If publishing fails, run the same publish command again. A push or PR/MR
creation whose response was lost can be reconciled without rerunning the
Harness or Verification Gates. An amended candidate may update the same change
only against the last published SHA owned by that Task. Resolve a pending
publication before replacing its candidate.

GitLab supports issue creation, import, and MR publication through `glab`, including
nested project paths and explicitly selected self-managed hosts. Native GitLab
CI Spec dispatch and remote GitLab Approval are not part of this workflow.
Existing GitHub Actions Approval and watcher commands continue separately.

## Command and storage boundaries

Local Tasks and legacy issue numbers have separate records and recovery paths:

| Operation | Local Task workflow | Existing GitHub issue workflow |
| --- | --- | --- |
| Save an issue | `issue new --title "…"` saves an unplanned Task | `issue new --provider github --title "…"` opens a plain issue. `task new` validates structured input and allows `--dispatch`. |
| Plan | `continue T1` for a saved issue, or `start` with text or an issue URL for a new Task | Local Spec source uses `spec` directly or the trigger label plus `watch`. Hosted Spec source uses the trigger label to start GitHub Actions. |
| Approve | `approve [--task] T1 --spec-sha <sha>` continues in foreground | `approve --issue 42` or `--pr 8` requests trusted workflow Evidence; wait for `explain 42` to report `approved` before the first Execute |
| Revise initial plan | `revise T1 --feedback "text"` generates a new Spec before a candidate exists | `spec 42 --revise` revises a draft Spec |
| Resume | `retry T1` infers the stopped Phase and resumes retained Execute edits. Add `--fresh` to start over. `continue T1` advances eligible work without granting Approval or retrying a failed run. | `retry 42 --phase execute --run --resume` explicitly reuses edits |
| Inspect | `inspect T1`, `inspect T1 --json` for plan/diff/checks/Review; `status T1` for state | `explain 42` for live state/next action; `inspect 42`, `runs --issue 42` for Evidence |
| Aggregate | `report --source local` | `report --source legacy`; the default `report` combines both namespaces |
| Configure | `setup --local`, `config validate --local`, `config show --local`, and `config set <key> <value> --local`; explicit `--path` remains available | `config validate` and `config show` read `machinist.yaml` when present |
| Discover Harnesses | `harnesses [--json]` lists built-in and plugin adapters without executing them | Same command |
| Schedule | Foreground commands | `watch`, `queue`, and macOS `service` |
| Deliver | Explicit `integrate T1 [--rebase] [--json]`, `integrate --queue [--json]`, and/or `publish T1` (`--provider` optional for github.com/gitlab.com) | Ready GitHub PR; human remote merge |
| Learn | `stats`, `kaizen add\|list\|close` | `report --source legacy` |
| Retire | `abandon T1 [--clean]`, `clean T1 [--prune-rounds]` | `spec <issue> --abandon`, `clean --issue <n>` |

Local records, Phase history, configuration, and reports live under
`.machinist/runs/local/`; Task records and reports are in its `tasks/` directory.
The Spec itself is committed at `.machinist/specs/task-1-spec.md`. Preserve
runtime records for recovery; do not commit them or edit Task JSON manually.

Plain `doctor` is the root GitHub setup preflight when `machinist.yaml` exists
and runs local readiness otherwise; `doctor --local`
checks local readiness explicitly as described above. `runs`, numeric `inspect 42`, and `explain` read the legacy
issue-run namespace under `.machinist/runs/`. Portfolio `status --all` reads
legacy runs and also attaches read-only local Task summaries (`local_configured`,
`local_tasks`, `local_error`). Aggregate `report` reads both
namespaces by default; use
`machinist report --source local --since 30d --json`
for foreground Tasks only, without root configuration or forge access.

Saved local Tasks or settings take precedence for both `status` and
`status --local`, including in mixed checkouts. Without them, `status --local`
reads legacy issue runs offline when `machinist.yaml` or legacy run records
exist. Use `runs` or `inspect 42` for legacy Evidence in a mixed checkout.
`inspect T1` always reads a local Task.

Report `success_rate` measures terminal Phase attempts. `first_pass_execute`
measures terminal first Execute attempts that succeeded without repair. Phase
attempts enter `--since` windows by their last saved update, not their start.
Local delivery counts are current stored snapshots of Tasks updated in the window, not delivery
events or acceptance rates. Missing token usage is unknown; inspect
`usage_coverage` before interpreting totals. Local/all reports remain local
unless `--otlp-endpoint` is explicitly supplied; those exports omit repository
identity. See the
[reporting reference](getting-started.md#local-evidence-and-repository-portfolio)
for repair metrics, window semantics, and export behavior.

Watcher queue windows, daily Task Run budgets, notifications, and the managed
service do not govern foreground local Tasks. `clean` lists both kinds of Workshop
and works without a root `machinist.yaml`; `clean T1` (or `clean --task T1`) removes one local
Task's retained Workshops. Add opt-in `--prune-rounds` to delete preserved
rework round branches (`<prefix>T<n>-r<m>`) for terminal (`integrated` or
`abandoned`) unclaimed local Tasks while leaving `<prefix>task-<n>` untouched:
`clean T1 --prune-rounds` targets one terminal Task (even with zero retained
Workshops) and refuses active Tasks, while `clean --all --prune-rounds` skips
active Tasks safely. Pass `--json` to `clean` (list or remove) for
structured output (`schema_version`, `action`, `configured`, `workspaces`,
`removed`, `prunable_round_branches` on list, and `pruned_branches` on remove);
read-only `clean --json` returns `configured: false` with empty lists in an
unconfigured repository. Local success cleanup follows
`workspace.cleanup`; retained failures should remain available for retry.

## Use it alone or with a small team

For a solo developer, start with a bounded bug fix or small enhancement and an
observable acceptance test. The useful handoff is a Spec to approve followed by
a diff, verification Evidence, and a Review report to inspect. Direct Harness
use can remain simpler for a tiny edit.

For a small team, use one persistent runner checkout per repository. Team
members can write issues and discuss PRs/MRs on their existing forge; the runner
operator imports Tasks, approves Specs, and publishes reviewed results. Local
Task records and Claims belong to that checkout. Multiple laptops are not
coordinated workers. Watcher daily budgets do not cap foreground local work
and are not shared team quotas.

Local orchestration means that no forge or server is required for the Task
lifecycle. A Harness may still send code to a cloud model. Offline inference
requires a local provider, downloaded models, cached dependencies, and separate
network-denied validation. AgentMachinist's custody checks reduce credentials
and detect violations; they do not isolate a hostile process running as your
OS user. See the [trust model](trust-model.md).
