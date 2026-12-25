# AgentMachinist documentation

AgentMachinist helps your coding agent make a change you can check before
accepting it. Start with a free rehearsal, then try one small change in your
own project. The other pages answer specific questions when you need them.

| I want to… | Read this |
| --- | --- |
| Understand the workflow | [How it works](how-it-works.html): one diagram showing what you decide and what the controller does. |
| Try it, then complete my first Task | [Start here](tldr.md): free guided rehearsal, project readiness, plan Approval, inspection, and local integration. |

Prefer illustrated instructions? The [visual first-run guide](first-run-guide.html)
walks through the same journey with examples and recovery help.

The current operating documentation covers **AgentMachinist 0.26.0**.
See the [changelog](https://github.com/vscarpenter/AgentMachinist/blob/main/CHANGELOG.md)
for version details.

## Find a specific answer

| Question | Reference |
| --- | --- |
| How do I create a local, GitHub, or GitLab issue without a model call? | [Try the interactive prompts](first-run-guide.html#save-an-issue) or [use flags and JSON](local-workflow.md#create-an-issue-with-flags) |
| How do I plan a saved issue or import a remote one? | [Continue a saved Task](local-workflow.md#create-an-issue-for-later) or [import the issue URL](local-workflow.md#provide-existing-context) |
| Can I approve a plan and inspect the result in one terminal? | [Guided start](local-workflow.md#complete-one-task) |
| Which state is my Task in, and which command moves it? | [Task lifecycle](task-lifecycle.html) |
| How do local settings, context, amendments, and publication work? | [Local workflow](local-workflow.md) |
| How do I configure Gates, repair, profiles, notifications, or GitHub automation? | [Configuration and GitHub reference](getting-started.md) |
| How do I set up and run the legacy GitHub Actions workflow? | [Legacy GitHub Actions setup](legacy-github-actions.html) |
| How do I diagnose, retry, cancel, monitor, or release? | [Operator runbook](operator-runbook.md) |
| Which Harness can I use, and how do I authenticate or extend it? | [Harness support](harnesses.md) |
| What does my Approval authorize? | [Approval policy](approval-policy.md) |
| What is enforced, and what risks remain? | [Trust model](trust-model.md) |
| How is the controller implemented? | [Architecture and lifecycle](architecture.md) |
| What do Task, Spec, Harness, Workshop, and the other terms mean? | [Glossary](glossary.html) |

The long `getting-started.md` file remains at its existing URL because generated
configuration and external links use it. Treat it as a reference; begin with
[Start here](tldr.md) for a first Task.

## Other ways to learn

These cover the same workflow in different formats; none is a prerequisite.

| Format | Resource |
| --- | --- |
| Interactive tour and web directory | [Documentation home](index.html) |
| 90-second video | [AgentMachinist in 90 seconds](https://www.youtube.com/watch?v=XfLDEiakdkw) on YouTube |

## Architecture decisions

These explain why the implementation has its current boundaries. Use the
references above for commands and current behavior.

- [ADR 0001: Review, plugins, and telemetry](adr/0001-review-plugin-telemetry-boundaries.md)
- [ADR 0002: Controller module ownership](adr/0002-deep-module-ownership.md)
- [ADR 0003: Local workflow and optional publication](adr/0003-local-workflow-and-optional-publication.md)
- [ADR 0004: Local readiness and diagnostics](adr/0004-local-readiness-and-diagnostic-boundaries.md)

## Historical design records

Retained for provenance, not as setup instructions. Old checklists, version
numbers, and worker instructions describe the work at the time.

| Date | Record |
| --- | --- |
| 2026-08-16 | [Original design specification](superpowers/specs/2026-08-16-agentmachinist-design.md) |
| 2026-08-17 | [Reliability and usability specification](superpowers/specs/2026-08-17-reliability-and-usability-hardening.md) |
| 2026-08-17 | [Build-system hardening plan](superpowers/plans/2026-08-17-build-system-hardening.md) |
| 2026-09-03 | [Resume/push and Approval specification](superpowers/specs/2026-09-03-resume-push-and-approve-flags.md) |
| 2026-09-03 | [Resume/push and Approval plan](superpowers/plans/2026-09-03-resume-push-and-approve-flags.md) |
| 2026-09-03 | [Spec-to-Execute simplification plan](superpowers/plans/2026-09-03-spec-to-execute-simplification.md) |
| 2026-09-07 | [Local workflow and GitLab plan](superpowers/plans/2026-09-07-local-workflow-gitlab.md) |
| 2026-12-20 | [CLI parity contracts specification](superpowers/specs/2026-12-20-cli-parity-contracts-design.md) |
| 2026-12-20 | [CLI parity contracts plan](superpowers/plans/2026-12-20-cli-parity-contracts.md) |
| 2026-12-22 | [Paired usability specification](superpowers/specs/2026-12-22-paired-usability-design.md) |
| 2026-12-22 | [CLI paired usability plan](superpowers/plans/2026-12-22-cli-paired-usability.md) |

The [old onboarding URL](onboarding.html) redirects to the visual first-run guide.
The retired [job card](job-card.html) and [animated explainer](explainer.html)
URLs redirect to the first-run guide and [How it works](how-it-works.html).
Editing these sources does not publish the website or a package release.

## Keeping the documentation small

The diagram owns the short explanation; Start here owns the first-Task path.
Detailed settings belong in the configuration reference, operational recovery in
the runbook, and implementation decisions in architecture/ADRs. Add detail there
and link to it instead of creating another introduction. Both this index and the
[web directory](index.html#documentation) list every guide and historical record.
