# AgentMachinist

Website and docs: [agentmachinist.com](https://agentmachinist.com/)

AgentMachinist helps your coding agent make a change you can check before
accepting it. You read its plan, authorize the work, then inspect the changes,
test results, and a separate review before adding them to your project.

It works with Claude Code, Codex, OpenCode, Pi, or Goose. You can save issues
locally, open or import GitHub and GitLab issues, and share reviewed changes
as pull requests or merge requests.

New here? Follow [Start here](docs/tldr.md): try the workflow free, check your
project, then make one small real change.

```text
Task → Spec commit → human Approval → implementation → verification → Review
                                                                    │
                                  human review → local integration ◄─┘
                                  optional GitHub PR / GitLab MR
```

The controller owns commits, Task records, and optional publication. Local
integration is an explicit fast-forward operation into your clean base checkout.
AgentMachinist never merges remotely or automatically.

This guide covers **AgentMachinist 0.26.0**.
Package reference:
[AgentMachinist 0.26.0 on PyPI](https://pypi.org/project/agentmachinist/0.26.0/).

## Install

Install the controller, then enter the repository you want to work on:

```sh
uv tool install agentmachinist
machinist --version
```

With Git and AgentMachinist, you can [save an issue](#save-an-issue-for-later)
before installing a coding agent. Planning a real Task requires a supported
Harness (`claude`, `codex`, `opencode`, `pi`, or `goose`).
GitHub operations require authenticated [`gh`](https://cli.github.com).
GitLab operations require authenticated [`glab`](https://docs.gitlab.com/cli/).
The core CLI runs on macOS and Linux with Python 3.12 or newer (tested on 3.12
to 3.14). Managed background service commands are macOS-only; on Linux,
schedule `machinist watch --once` with your existing service manager.

## Start

### Try the workflow free

After installation, learn the decisions with a disposable sample project:

```sh
machinist rehearse --guided
```

The rehearsal uses a fake coding agent and a disposable project. It makes no
model or API calls. Read the sample plan (Spec), approve it when prompted,
then inspect the change, checks, and independent Review before accepting it.
You can decline at either decision; the printed project path lets you return
to inspect it. No coding-agent login or GitHub setup is needed for this trial.

### Make a small real change

Start on a clean named branch with an initial commit and an installed,
authenticated Harness. Set your author inside the repository with
`git config user.name` and `git config user.email`, because the controller
ignores your global Git identity. Replace the example's Python test
command with verification appropriate to your project.

```sh
cd your-repository
machinist doctor --local --fresh-workshop
machinist start "Reject unknown timezone names in parse_timezone with a ValueError" --test-cmd "uv run pytest"
```

Alternatively, run `machinist start` with no arguments in a terminal. It asks
for your objective and a test command if it cannot find one. Read the saved plan
(Spec). If it needs a correction, keep the same Task and ask for a new plan
before approving:

```sh
machinist revise T1 --feedback "Keep the public API unchanged."
```

Revision shows the difference from the previous saved Spec before the new plan.
Each revision needs fresh Approval, including when its text is unchanged. When
satisfied, copy the exact Approval command printed by start or revise:

```sh
machinist approve --task T1 --spec-sha <full-spec-commit-sha>
```

Approval continues implementation, verification, and independent Review. Use
`inspect` to read a decision summary first, followed by the plan, change, checks,
and Review. The summary covers accumulated Task files, including amendments;
the detailed diff covers the latest Execute.

```sh
machinist inspect T1
```

After reading the diff and Review, accept the change with a separate command.

```sh
machinist integrate T1
```

`start`, `revise`, and `approve` use your Harness's model and provider quota.
The guided rehearsal remains free. If a command stops, `machinist status T1`
prints the error and the next command. Saved settings, baseline recovery, and
optional publication are in the [short guide](docs/tldr.md) and the
[local workflow guide](docs/local-workflow.md). To try the loop on something
disposable first, copy [examples/first-task](examples/first-task/README.md).

### Work through a Task in one terminal

With `machinist start --guided`, you can read the plan for a real Task,
approve its exact commit, and inspect the result in one command. This uses your
Harness and provider quota. Start on a clean branch with the prerequisites above.

```sh
machinist start --guided "Reject unknown timezone names in parse_timezone" --test-cmd "uv run pytest"
```

Press Enter to pause with the plan saved. Answer `y` to run Execute,
Verification, and independent Review. Read the diff and results, then run
`machinist integrate T1` separately if you accept the change. Use the Task ID
printed by the command.

To pick up earlier work, run `machinist status` for one line per Task,
`machinist status -v` for detailed receipts, or `machinist status T1` for
the saved plan. Use `-h` on any command for help.

## Save an issue for later

Run this command in a terminal to choose a destination, enter a title, and
add an optional description.

```sh
machinist issue new
```

Press Enter at the destination prompt to save locally. For GitHub or GitLab,
check the project shown and answer `y` to submit. Press Enter to cancel.
Supplying `--title` skips prompts, including remote confirmation. Add `-i` or
`--interactive` to answer only the remaining questions.

```sh
machinist issue new -i --title "Explain invalid timezones"
```

On a named Git branch with at least one commit, save an idea without model work.
You can do this before setup and while you have uncommitted edits.

```sh
machinist issue new --title "Explain invalid timezones"
machinist inspect T1
```

Use the ID printed by the first command. The Task records the current commit.
When you're ready to plan, run `machinist setup --local` if needed, then
`machinist continue T1` from a clean checkout. The Harness generates a Spec
from the saved commit and waits for your Approval.

To open a plain issue on the project at Git `origin`, choose **one** provider.
These commands submit immediately. For scripts, `--json`, or `--body-file -`,
supply `--title` and omit `-i`.

**GitHub**

```sh
machinist issue new --provider github --title "Explain invalid timezones" --body "Show the rejected name."
```

**GitLab**

```sh
machinist issue new --provider gitlab --title "Explain invalid timezones" --body-file details.md
```

Remote creation prints the issue URL and leaves dispatch and local Task creation
to you. Use `machinist start --from-issue <url>` to plan it later. See the
[issue guide](docs/local-workflow.md#create-an-issue-for-later) for self-hosted
forges, Markdown input, and JSON receipts.

## GitHub automation

GitHub issue intake, trusted workflow Approval, draft PRs, independent Review,
and the watcher remain available as an optional mode. Set it up once per
repository:

```sh
machinist onboard
# Review, stage, commit, and push the generated setup files, then:
machinist doctor --run-gates && machinist watch
```

The [GitHub setup guide](docs/getting-started.md#github-setup-and-automation)
covers which setup files to stage, local and CI Spec generation, SHA-bound
Approval, Review, and recovery. Managed workflows using the default PyPI
installation pin the controller version. Run `machinist sync-workflows` after
each upgrade.

## Commands

| Command | Purpose |
| --- | --- |
| `machinist issue new [-i\|--interactive]` | Prompt for missing fields in a terminal. Omit `--title` to start the prompts automatically. |
| `machinist issue new --title <title> [--provider local\|github\|gitlab] [--body <text>\|--body-file <path\|->] [--host <host>] [--json]` | Save a local Task or open a remote issue without generating a Spec. |
| `machinist setup --local [--harness <name>] [--test-cmd <command>] [--json]` | Save or validate local settings without starting a Task. |
| `machinist start [<objective>] [--body-file <path>] [--from-issue <url>]` | Save a local Task, generate its Spec, and stop for exact human Approval (prompts in a terminal if omitted). |
| `machinist start --guided [<objective>]` | Prompt for Approval and show the checked result in a terminal. Integration stays separate. |
| `machinist revise <Tn> --feedback <text>` | Correct an initial local Spec before implementation; read and approve its new exact SHA. |
| `machinist approve [--task] <Tn> --spec-sha <sha>` | Approve one local Spec and continue Execute, verification, and Review in the foreground. |
| `machinist continue <Tn>` | Plan a saved issue or continue eligible local work. Stops for required human decisions. |
| `machinist status <Tn> [--json]` | Inspect one local Task, its Risk banner, Review criteria checklist, and next action without forge access (`--json` includes `review`, `risk`, `onto_base_sha`, and `source`). |
| `machinist status [-v] [--include-abandoned]` | List local Tasks and next steps. Use `-v` for detailed receipts. |
| `machinist inspect <Tn> [--json]` | Read the local plan, candidate diff, Risk banner, Verification, Review verdict/criteria (including invalid-parse incomplete reviews), rework, visual evidence, integration, publication, rounds, and next action together. |
| `machinist integrate <Tn> [--rebase] [--ack-elevated] [--json]` | Fast-forward a clean base to the reviewed candidate. If the base moved, `--rebase` replays the change and reruns Gates before integrating the new commit. |
| `machinist integrate --queue [--keep-going] [--ack-elevated] [--json]` | Drain ready-to-integrate Tasks FIFO under `integration.lock`, skipping elevated-risk Tasks unless `--ack-elevated` is passed. |
| `machinist publish <Tn> [--provider github\|gitlab] [--host <host>]` | Publish the reviewed local candidate as a PR or MR (`github.com` and `gitlab.com` origins infer `--provider`). |
| `machinist retry [--task] <Tn> [--phase spec\|execute\|review] [--fresh]` | Explicitly retry a failed local Phase in the foreground (infers the latest recorded Phase when `--phase` is omitted). |
| `machinist retry [--task] <Tn> [--phase execute] --fresh --harness <name> [--model <id>]` | Retry once with another installed Harness or model; the choice is not saved. |
| `machinist retry <Tn> --phase execute --onto-head` | Replay the approved Spec against current HEAD and run Execute again after a rebase conflict or failed post-rebase checks. |
| `machinist cancel <Tn> [--reason <text>\|--clear]` | Request a cooperative stop or clear a pending request. Pending cancellation blocks Approval. |
| `machinist amend [--task] <Tn> --feedback <text>\|--feedback-file <path\|->` | Turn feedback on a reviewed candidate (inline, UTF-8 file, or `-` stdin) into a new Spec that needs fresh Approval. |
| `machinist amend <Tn> --withdraw` | Withdraw a pending amendment before Approval and restore the previous reviewed candidate. |
| `machinist abandon <Tn> [--reason <text>] [--clean] [--json]` | Retire a local Task and keep its history. Omit `--clean` before setup. |
| `machinist clean <Tn> --prune-rounds` | Remove eligible rework branches after integration or abandonment. |
| `machinist stats [--since <window>] [--harness <name>] [--json]` | Aggregate local `run.json` analytics: first-pass yield, rework recovery, failure causes, risk distribution, latency, and matching open Kaizen items. |
| `machinist kaizen add\|list\|close` | Append, list (with stable 1-based `#<index>`), or close entries in `.machinist/kaizen.md` without staging or committing (`--json` supported). |
| `machinist init [--yes]` | Create config, spec storage, labels, managed issue form, and workflows; asks setup questions in a terminal (`--yes` hands-free, `--no-input` skips without auto-enabling test command). |
| `machinist onboard [--setup-pr] [--yes]` | Run guided setup in place or deliver only managed setup files on a draft PR; `--yes` accepts defaults + detected test command. |
| `machinist rehearse [--guided] [--harness]` | Try the local workflow free with a fake Harness; guided mode pauses for your decisions. Paid Harness use is opt-in. |
| `machinist doctor [--run-gates]` | Check GitHub setup and workflow drift when `machinist.yaml` exists, or local readiness otherwise. Adding `--run-gates` executes project commands in your checkout. |
| `machinist doctor --local [--run-gates\|--fresh-workshop] [--json]` | Check local readiness (`--json` includes `fix_hint` and `detected`); explicitly run Gates in the current checkout or a disposable committed checkout. |
| `machinist harnesses [--json]` | List built-in and plugin Harnesses, PATH availability, phases, `spec_custody`, CI Spec support, and plugin load failures without executing any binary. |
| `machinist update-check [--json] [--timeout <seconds>]` | Compare the installed release against PyPI, print how to upgrade, and report managed-workflow drift. |
| `machinist sync-workflows [--check]` | Write or verify config-derived workflows. |
| `machinist sync-labels --check\|--apply` | Verify or create the two configured lifecycle labels. |
| `machinist config validate\|show\|schema\|set` | Validate, inspect, export, or atomically update configuration; `--local` selects saved local settings for `validate`, `show`, and `set`. |
| `machinist task template --write\|--check` | Project or verify the sealed GitHub issue form. |
| `machinist task new --title <title> [--body-file <path>] [--dispatch]` | Create a structured GitHub issue; preserve drafts on failure and dispatch only after lint passes. |
| `machinist task lint <issue> [--json]` | Check objective, acceptance criteria, constraints, and verification readiness. |
| `machinist spec <issue> [--dry-run]` | Preview a Spec, or generate it and open its draft PR. |
| `machinist spec <issue> --revise` | Regenerate a successful Spec on its existing branch and PR. |
| `machinist spec <issue> --abandon [--reason <text>]` | Record rejection and close the open draft PR. |
| `machinist approve [--issue <issue>\|--pr <pr>]` | Request asynchronous workflow Approval for the current PR head; wait for trusted Evidence before Execute. |
| `machinist run <issue>` | Implement an approved Spec and run the configured Verification Gates. |
| `machinist review <issue>` | When legacy Review is enabled, independently review the exact implemented draft and mark it ready. |
| `machinist amend <issue> --feedback <text>` | Rework a ready PR from explicit feedback after fresh approval. |
| `machinist cancel <issue> [--reason <text>\|--clear]` | Cooperatively stop or block an issue's dispatch. |
| `machinist watch [--once] [--dry-run] [--max-tasks <n>]` | Preview or dispatch eligible tasks continuously or once. |
| `machinist queue pause\|resume\|defer\|allow\|show` | Persist operator controls over new watcher dispatches. |
| `machinist service install\|start\|restart\|stop\|status\|logs\|uninstall` | Manage the repository's macOS launchd watcher; destructive lifecycle actions refuse active Claims unless forced. |
| `machinist explain <issue> [--json]` | Show effective policy, resolved profiles, attempts, and the exact next action without secrets. |
| `machinist status [--local\|--all] [--json]` | Saved Tasks or local settings select the local list, even before setup. In a GitHub-only checkout, default status shows the board and `--local` reads legacy Run Evidence. `--all` includes local Task summaries across registered repositories. |
| `machinist status --watch [--interval <seconds>] [--json]` | Emit changed-only live pipeline snapshots until Ctrl-C. |
| `machinist runs [--issue <issue>] [--json]` | Read current, historical, orphaned, and corrupt local run records. |
| `machinist report [--source all\|legacy\|local] [--since 30d] [--json] [--otlp-endpoint <url>]` | Aggregate both history namespaces by default; local/all export requires an explicit endpoint. |
| `machinist retry <issue> [--phase spec\|execute\|review]` | Re-enable one failed Task Run. |
| `machinist retry <issue> --phase execute --run [--resume\|--fresh]` | Reuse a retained workspace or start a fresh Execute attempt; fresh is the default. |
| `machinist inspect <issue> [--offline] [--json]` | Show GitHub, workspace, and complete Task Run diagnostics. |
| `machinist repo add\|remove\|list` | Maintain the optional local repository registry. |
| `machinist clean [--issue <issue>\|--task <Tn>\|--all]` | List or remove retained Workshops for GitHub issues and local Tasks (`--json` emits structured output). |

## Upgrade

Upgrade an existing tool installation with `uv tool upgrade agentmachinist`.

`machinist update-check` compares the installed release against PyPI and
prints the upgrade command for how this copy was installed (`uv tool`, `pipx`,
`pip`, or a source checkout). In repositories with a root `machinist.yaml`,
the GitHub setup check in `machinist doctor` also checks for updates.
Local readiness skips this probe. Set `MACHINIST_NO_UPDATE_CHECK=1` to suppress both probes on
offline or CI machines.

Upgrading the package is not always the whole upgrade. Managed workflows are
projected files: run `machinist sync-workflows`, review the generated changes,
and commit and merge them into the default branch for hosted workflows to use them.
`machinist watch` reports local drift at startup and
`machinist update-check` reports it alongside the release comparison, so you do
not have to run `doctor` to find out. The advisory never blocks a command and
never appears in `update-check --json`.

## Documentation

1. [Understand the workflow](docs/how-it-works.html): one diagram of your decisions
   and the controller's work. Prefer video? Watch
   [AgentMachinist in 90 seconds](https://www.youtube.com/watch?v=XfLDEiakdkw).
   The [Approval policy](docs/approval-policy.md) explains what each Approval
   authorizes.
2. [Complete your first Task](docs/tldr.md): the short installation-to-integration
   guide. Prefer illustrated instructions? Use the
   [visual first-run guide](https://agentmachinist.com/docs/first-run-guide.html).

The [complete documentation index](docs/README.md) links every guide, reference,
architecture decision, and historical plan. For detailed settings, use the
[configuration and GitHub reference](https://github.com/vscarpenter/AgentMachinist/blob/main/docs/getting-started.md).
Contributor and release information lives in [CONTRIBUTING.md](CONTRIBUTING.md)
and the [changelog](CHANGELOG.md).

The trust model is deliberately narrower than “the agent cannot use git.”
Harness flags, credential reduction, repository postconditions, and push leases
reduce risk, but local harnesses still execute with the operating-system access
of the user who launched them. Read the trust model before unattended use.

## Releasing

Releases use PyPI Trusted Publishing. Bump `pyproject.toml`, update the
changelog, and publish a GitHub Release tagged `v<version>`. The release job
first checks tag/version equality, runs tests and workflow checks, builds both
distributions, smoke-tests the installed wheel and sdist through a generated
first-run project, and records SHA-256 hashes. A minimal job
then publishes those verified artifacts. Only after publication do separate
jobs attach the distributions and checksum file to the GitHub Release and
verify that PyPI lists the exact version. Follow the
[release checklist](docs/operator-runbook.md#release-checklist) to compare
published hashes and test an isolated installation.

## License

MIT — see [LICENSE](https://github.com/vscarpenter/AgentMachinist/blob/main/LICENSE).
