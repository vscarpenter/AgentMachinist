# Trust model

AgentMachinist is designed for repositories and harness installations you
already trust. It improves custody and failure visibility; it is not an OS
sandbox, container boundary, malware scanner, or policy engine.

This reference covers AgentMachinist 0.26.0. See the
[Approval policy](approval-policy.md) for the decisions each command authorizes.

## Trusted inputs and principals

- The repository's default branch, config, prompts, hooks, and test command.
- The installed harness executable and its provider/plugin ecosystem.
- The local operator who approves a local Spec and explicitly integrates it.
- Repository actors with write or admin access who can authorize legacy GitHub
  execution or review/merge published changes.
- The local user account that launches AgentMachinist.

Task bodies, imported issues, and PR/MR branches are untrusted input. `pull_request_target`
approval automation never checks out or executes PR-head code.

## Local Approval, integration, and publication

The local journey records an explicit human Approval tied to repository, Task,
exact Spec SHA, actor, and time. Copying a Task record to another repository or
changing its Spec does not carry valid Approval. Local records remain editable
by the same OS account; they are workflow Evidence, not an authentication
boundary against hostile local processes. Forge review buttons and GitLab
comments do not mint local Approval.
Printed next steps are guidance only. A Spec receipt asks the operator
to inspect the Spec before approving; an Approval request in the GitHub
workflow still needs the trusted workflow marker and label before Execute.

`machinist start --guided` presents
the saved Spec and its full SHA in a terminal. Approval requires an explicit
yes. Pressing Enter leaves the plan pending. The controller checks the SHA,
Spec Evidence, branch head, and pending cancellation under the Task Claim
before recording Approval. A changed plan needs a new decision. Guided start
can show the result inline but never integrates or publishes it.

Every local candidate requires at least one configured required Verification
Gate and completed independent Review
of its exact SHA. Findings are advisory and the human must inspect the change.
Plain `machinist integrate T1` fast-forwards the clean expected base branch to
the reviewed candidate. If the base moved, `--rebase` and `--queue` can replay
the change in a disposable clone. The controller checks the Spec text, runs
Verification again, and reevaluates risk before advancing the base. The new
commit can differ from the reviewed SHA. Integration records both commits
and does not run another model Review. Publication still targets the original
reviewed candidate. The controller never merges remotely.

With opt-in [rework](operator-runbook.md#fresh-session-rework-needs_human-recovery),
eligible failures can start fresh implementation sessions under the same
Approval. A Task escalated to `needs_human` cannot be integrated or published
until you recover it explicitly.

[`machinist issue new`](local-workflow.md#create-an-issue-for-later)
defaults to local storage and never invokes a Harness. A local issue records
the checked-out branch and committed HEAD even if edits are in progress.
Planning still requires local setup and a clean checkout.

GitHub and GitLab receive the title and description at the single validated
Git origin. For a self-hosted forge, confirm the exact origin host at the
prompt or with `--host`. Interactive remote submissions require an explicit
yes before the controller writes a draft or contacts the forge. Remote
commands with `--title` and no `--interactive` submit directly.
Remote creation keeps a local copy of any description in
`.machinist/runs/intake/`. The controller checks
the returned HTTPS URL against the expected project and issue number. If it
cannot confirm the response, check the project before resubmitting. Creation
applies no trigger label and grants no Approval. The forge can run its own
issue automation.

Optional publication binds the authenticated forge client to the Git origin's
host and repository, with exactly one origin URL and no separate push URL or
Git URL rewrites. It refuses unowned existing branches, persists its push
intent and expected remote SHA, leases the push, and verifies exact open PR/MR
identity afterward. Publication retries use the saved candidate and do not
repeat model work or successful verification. Local Tasks need no forge, but
the Harness can still contact a cloud provider; no offline-model guarantee is
implied. GitLab issue creation, import, and publication use `glab` bound to the selected
host, including nested project paths and self-managed instances. GitLab CI and
remote Approval are not part of this contract. An imported issue's source is
provenance; it cannot redirect the later publication target.

Local Task records are tied to the canonical controller repository and live in
`.machinist/runs/local/`, separate from legacy issue runs. Saving a local issue
or a remote description can add a runtime exclusion to Git's local exclude
file before setup. Setup also writes the local configuration. The Harness
has no authority over these files. Protect backups of drafts, Task bodies,
Approval, and detailed Evidence as you would the repository's source.

## Enforced controls

The following GitHub label/comment controls apply to the legacy issue pipeline;
local Approval uses the repository/Task/Spec record described above. Git custody,
verification, Task Run persistence, and read-only Review apply to both paths.

- Exact SHA-bound GitHub approval plus configured label.
- Exact `/machinist-execute <full-spec-commit-sha>` command and trusted author
  association; label approvals bind the SHA from the authorization event.
- Actor authorization on both approval paths. Both comment and label approval
  paths independently require write or admin access. The comment path also
  requires OWNER, MEMBER, or COLLABORATOR association. GitHub association and
  label permissions can be weaker than push authority, so neither is
  sufficient by itself. The check fails closed: an unreadable permission mints
  no approval evidence. The approver's login is recorded on the approval
  comment.
- Repository custody binds GitHub operations to the controller origin's host,
  owner, and repository, then checks the expected same-repository PR number,
  base, head, state, and draft status before a Phase changes it.
- Codex read-only sandbox, Pi read-tool allowlist, and Claude plan/read-tool
  arguments during Spec and Review.
- Rejection of working-tree changes after Spec or Review.
- Post-implementation checks for Harness-created commits and edits under
  `.machinist/`. Local Phases also compare controller/Workshop HEAD, branch,
  local refs, and custody. Live remote-head checks belong to legacy GitHub
  Phases and optional publication; foreground local Phases do not query a forge.
- Rejection of deleted test files (heuristic path patterns; renames count as a
  deletion) unless `limits.allow_test_deletions` is set. Modifying a test is
  not detectable this way — weakened tests still need human review.
- Git metadata custody: the Workshop's `.git` pointer, config, hooks, and
  alternates are fingerprinted before the harness runs and re-checked before
  every later Git call. See Git metadata custody below.
- Legacy push lease against the approved head SHA; optional local publication
  lease against the Task's persisted remote expectation.
- Required verification before local candidate delivery. The legacy GitHub
  workflow enforces configured `tests.command` or named `verification.gates`
  before push, but permits an explicitly ungated configuration.
- On macOS and Linux, a supervised command fails if a live process remains
  in its group after the leader exits or if the supervisor cannot verify
  that the group has stopped. Exited processes awaiting collection (zombies)
  cannot run code. This check covers only the supervised process group.
- Atomic local Task Run records and explicit retry.
- In the GitHub issue pipeline with `review.enabled: true`, a separate
  read-only Review Task Run must validate and comment on the exact delivered
  implementation head before AgentMachinist marks it ready. Local Review produces its report before
  explicit integration or optional publication becomes eligible.
- When `risk_policy.require_elevated_ack: true` is configured, local
  `machinist integrate T1` refuses an `ELEVATED` candidate until the operator
  passes `--ack-elevated` or confirms interactively in a terminal. The queue
  skips candidates already marked elevated unless you pass `--ack-elevated`.

“Enforced” here means AgentMachinist or the selected CLI checks it. It does not
mean a hostile process with the same OS identity cannot work around it.

## Advisory or detective controls

- The implementation prompt says not to run Git or edit `.machinist/`.
- OpenCode plan-agent write behavior is treated as advisory.
- Goose Spec and Review write behavior is advisory. Its developer builtin can
  write files and run shell commands, and every Goose run sets
  `GOOSE_MODE=auto` so no approval prompt waits.
- Git postconditions detect ordinary violations after the harness exits; they
  cannot undo an external side effect.
- The local plan receipt counts characters a terminal does not show in the
  saved Spec and in Task text: Unicode tag characters, bidirectional controls,
  zero-width characters, and control characters. It reports and never refuses.
  It does not cover the candidate diff, instruction files, or the legacy
  GitHub workflow.
- Local `inspect` names changed control files: a script a Verification Gate
  command names, a file in `instructions.paths`, `machinist.yaml`, and CI
  definitions under `.github/workflows/` or `.gitlab-ci.yml`. Gates run in the
  Workshop, so a candidate can edit the script that checks it. The list is
  advisory. It does not trace a gate through a manifest such as
  `package.json`, and it does not know a Harness's own project files, such as
  `.claude/settings.json`.
- Deterministic `risk_policy` evaluation flags candidates that touch
  `protected_paths` or exceed `max_diff_lines` / `max_files_changed` in
  `risk.json`, `status`, and `inspect`. `machinist.yaml` and `.machinist/**`
  are always appended as immutable built-in patterns (excluding `.machinist/runs/`
  and the Task's own unmodified Spec commit). Unless `require_elevated_ack: true`
  is explicitly enabled, risk banners remain advisory.
- Local independent Review validates structured `review.json` verdicts
  (`PASS`, `FAIL`, `NEEDS_HUMAN`) and stamps controller-owned Task and commit
  identities. The controller deterministically overrides `verdict` to `FAIL`
  when any criterion has `"met": false`, overrides to `NEEDS_HUMAN` with reason
  `incomplete_criterion_coverage` when a Spec `AC-n` criterion is omitted, and
  fails closed on malformed JSON (`review_parse_status: "invalid"`, verdict
  `NEEDS_HUMAN`, raw output saved to `review.md`). Completed Review findings
  remain advisory.
- Removing common forge tokens, including `GH_TOKEN`, `GITHUB_TOKEN`, and
  `GITLAB_TOKEN`, askpass variables, and the SSH agent from
  the harness environment reduces ambient controller authority. Explicitly
  allowlisted provider keys remain available; other common secret names and
  cloud credential variables are filtered. Other credentials—keychain helpers,
  SSH keys on disk, cloud credentials, or tokens loaded by plugins—may still
  be reachable.

Therefore, documentation must not claim that a harness “has no Git access.”

Independent Review reduces producer self-evaluation risk, but it is not a
security scanner or merge authorization. Findings are advisory, the reviewer
is still local software running as the same OS user, and a configured Review
profile may use the same provider as Execute. Human code review remains the
final gate.

Harness plugins are trusted installed Python code. Entry-point validation
prevents name collisions and isolates broken imports; it cannot constrain what
a successfully imported plugin does.

## Git metadata custody

Before an untrusted phase starts, the controller fingerprints the Workshop's
Git metadata: the `.git` pointer, `commondir`, config files, `info/`,
`objects/info/alternates`, `shallow`, `refs/replace`, and every hook. It
re-checks that fingerprint before each later Git call, and the check runs
before the first Git subprocess so a planted `core.fsmonitor`, clean filter,
or hook never gets a process to execute in.

Config files shared with the controller repository under
`workspace.strategy: worktree` are compared by security-sensitive key. A
change trips the guard when it touches a key that can execute a program, name a
path Git will trust, or redirect the network: `core.fsmonitor`,
`core.hooksPath`, `core.pager`, `core.sshCommand`, `core.worktree`,
`filter.*.clean`, `filter.*.smudge`, `diff.*.command`, `alias.*`,
`credential.*`, `url.*`, `include.path`, `remote.origin.url`, and the rest of
the same family. Editing `diff.tool`, `user.name`, or adding a second remote
does not trip a shared-config comparison. A clone Workshop owns its config, so
that file is compared byte for byte. An unreadable config fails custody rather
than being assumed safe.

Fingerprinted hooks, `info/` metadata, and object alternates stay compared byte
for byte. A hook body is
code, so there is no benign subset to carve out.

**`workspace.strategy: worktree` shares this metadata with your own
repository.** A Git worktree gets its own `HEAD`, index, and per-worktree refs,
and shares branch refs, `config`, `hooks/`, `info/`, and `objects/` with the parent. So the watched
config is your main repository's, and installing a hook or a `core.pager` in
your own checkout while a Task runs will stop that Task. Use
`workspace.strategy: clone` when you want each Workshop to own its Git
metadata outright.

Task Run records store hashes of sensitive config values rather than the
values, so a credentialed origin or an `http.*.extraheader` never lands in a
run record or an error message.

## Verification commands

**New in 0.15.0:** optional `machinist doctor --local` resolves
the settings `start` would use and checks local Git readiness, Harness
availability and supported version/help/authentication probes, and required
Gate command entry points. By default the controller writes no Task, Workshop,
runtime/config file, exclusion, or ref and invokes no model, forge, update
probe, or Gate. Installed adapters and their probe commands remain trusted
local code; a successful authentication check does not establish model access
or quota.

`machinist doctor --local --run-gates` explicitly executes configured project
commands through the shared Verification engine in the controller checkout.
Commands may write files or download dependencies. Passing there is not proof
of the isolated Workshop baseline; `start` still checks that baseline before
Spec generation. Plain `doctor` keeps its GitHub setup scope when
`machinist.yaml` exists and runs the local checks otherwise.

The legacy test command and every named verification gate are
repository-controlled shell text and run as the local user. A null
`tests.command` skips only the single legacy command. In the GitHub issue
workflow, verification is skipped when no named Gates are configured either.
Foreground local setup instead requires at least one required Gate and runs
baseline verification before Spec generation; disabling local Review or required
verification is rejected on configuration load. A passing command proves only
what that suite covers; it is not runtime, deployment, or security proof.

By default the implementation Harness is told the Gate commands and asked to
run them itself to iterate before it finishes
(`verification.harness_may_run_gates`). Claude Code receives explicit allow
rules for those commands and variants with additional arguments; the other
built-in Execute adapters already permit command execution. The setting does
not impose a command allowlist on those adapters. This grants no execution
capability the pipeline does not already exercise: the controller runs the same
repository-controlled commands on harness-authored code immediately
afterwards, and that controller run remains the authoritative gate. Set
`verification.harness_may_run_gates: false` to withhold both the commands and
(for `claude-code`) the corresponding `--allowedTools` grants.

### Bounded repair within Execute

Repair is off by default. `verification.repair.max_attempts: 1` authorizes one
additional Harness invocation inside an active approved Execute Task Run,
followed by all configured Gates. `verification.repair.timeout_minutes` defaults
to 10 (range 1–240); its deadline covers both extra model work and final
Verification. Consumed budget and deadline are persisted before paid work.
Custody, change limits, test-deletion checks, exact final Review, and publication
requirements still apply. Failed Task Runs require explicit retry. Interrupted
or failed repair cannot be replayed by resuming; a fresh explicit attempt is
required, including after repair timeout or cancellation.
If a resumed run needs a new repair invocation, the original instruction digest
must still match. Missing or changed instruction provenance, or unrecoverable
feedback on a legacy amendment, requires `--fresh`. Completed Harness work can
be reverified without rereading unused instructions or replacing its provenance.

Only ordinary required command failures are eligible. Cancellation, timeouts,
missing commands or exit 126/127, output limits, stragglers, custody violations,
forbidden mutations, and snapshot failures stop the run without repair. A
nonzero exit alone cannot establish that a defect is in the code. The repair
prompt carries bounded, sanitized failure Evidence as untrusted input alongside
the approved implementation prompt and a bounded change summary. Failure text
never authorizes broader scope, new permissions, Git operations, or weakening
tests or Gates. Sanitization reduces recognized secret and terminal-control
exposure; it does not make arbitrary logs trustworthy or secret-free.

## Diagnostic output

**New in 0.15.0:** a shared renderer bounds Git, `gh`, `glab`,
and doctor diagnostics, strips unsafe terminal controls, and redacts recognized
URL credentials, authorization values, and secret assignments. It preserves
useful multiline context and marks truncation. Unrecognized secret forms can
still appear; this is not a guarantee that arbitrary output is secret-free.
Stored raw logs and general command output are not sanitized by this contract.
Inspect logs and Evidence before sharing them.

## Telemetry

`machinist report` reads local and legacy Phase histories by default;
`--source all|legacy|local` selects the histories. It emits aggregates rather
than raw Evidence. Phase success, first-pass Execute success, repair outcomes,
usage coverage, and current local delivery snapshots have separate meanings;
none is a human acceptance rate. Missing usage is unknown. OTLP constructs its
payload from an allowlist: phase, status, Harness, model, counts, rates,
duration statistics, and repository identity only for legacy-only export.
Issue bodies, prompts, source/diffs, commands, error
messages, arbitrary Evidence, environment values, and credential values are
not export inputs. Authorization is read only from
`MACHINIST_OTLP_AUTHORIZATION`; oversized values and values containing line
breaks are rejected. Endpoint validation rejects malformed URLs, embedded
credentials, and fragments.

Foreground local configuration requires its telemetry endpoint unset. The
root `telemetry.otlp_endpoint` applies only to `report --source legacy`.
Reports with `--source all` (the default) or `--source local` export only when
`--otlp-endpoint` is explicitly supplied and omit repository identity. Merely
configuring legacy telemetry cannot start exporting local Task metrics.

An operator who selects an endpoint is trusting that collector with the
allowlisted usage aggregates and, for legacy-only exports, repository identity.
Use HTTPS and the same
network isolation expected for other observability traffic.

## Recommended deployment boundary

For higher-risk repositories, run AgentMachinist in a dedicated OS account or
ephemeral VM/container with scoped forge credentials, no unrelated cloud
credentials, and network controls appropriate to the harness provider. Keep
merge protection and required CI reviews on the repository.

## Residual risks

- A compromised harness can read files available to the launching user.
- A repository test or hook can execute arbitrary code.
- Cross-host duplicate execution is not prevented by the local claim.
- A harness-side remote effect can be detected without being reversible.
- Model output can be wrong while tests pass.
- Independent Review can miss a defect or produce a false-positive advisory.
- An explicitly selected telemetry collector learns aggregate operational
  behavior; legacy-only exports may also include repository identity.
- Under `workspace.strategy: worktree`, Git metadata custody covers a
  directory you also edit, so the guard reports your own changes as well as
  a harness's.

Human review remains necessary for local integration. Published changes also
need the forge's branch protection and remote review/merge policies.
