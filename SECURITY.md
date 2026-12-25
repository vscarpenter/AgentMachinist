# Security Policy

## Reporting a Vulnerability

Please do not open a public issue for a suspected vulnerability. Use
[GitHub private vulnerability reporting](https://github.com/vscarpenter/AgentMachinist/security/advisories/new)
so the report and any reproduction details remain private.

Include the affected version, impact, prerequisites, reproduction steps, and any
suggested mitigation. The maintainer will aim to acknowledge a report within
five business days and coordinate remediation and disclosure with the reporter.
AgentMachinist does not currently operate a paid bug-bounty program.

## Supported Versions

The latest PyPI release and the current `main` branch receive security fixes.
Older releases are not guaranteed to receive backports.

## System and Scope

AgentMachinist is a local Python controller for Tasks, coding Harnesses,
isolated Git Workshops, Verification, and independent Review. It supports
explicit local integration, GitHub and GitLab issue creation and import,
optional PR/MR publication, and the legacy GitHub workflow. Reports may cover the
published Python package, controller source, bundled prompts and workflows,
and release automation maintained in this repository.

Task bodies, imported issues, PR/MR branches, and Verification failure output
are untrusted input. The repository owner, default branch, local configuration
and Verification commands, installed Harness, and the local user account
launching AgentMachinist are trusted inputs. This policy describes
AgentMachinist 0.26.0. The Goose adapter, added in 0.19.0, has advisory
read-only control.

## Security Invariants

Security-sensitive behavior should preserve these properties:

- Local Execute requires Approval bound to the repository, Task, and exact
  Spec commit. Revising the Spec invalidates that Approval.
- Legacy GitHub Execute requires both the configured approval label and a
  trusted workflow-authored marker matching the current spec PR SHA. A forge
  review approval does not authorize Execute in either workflow.
- `pull_request_target` automation must not check out or execute untrusted PR
  head code.
- Harness subprocesses must not receive controller GitHub or SSH-agent
  credentials that AgentMachinist claims to remove.
- Concurrent remote changes must not be overwritten; pushes remain lease-bound.
- `machinist issue new` defaults to local storage. Remote creation requires
  an explicit provider, a single validated Git origin, and exact host confirmation
  for self-hosted forges. Interactive creation requires confirmation before
  writing a remote draft or contacting the forge. The returned URL must
  identify the expected project and issue. Issue creation never grants Approval.
- Optional publication must bind the origin to the intended forge host and
  repository and verify the exact PR/MR identity and reviewed candidate SHA.
- Untrusted issue and repository data must not escape configured workspace,
  command-construction, or size boundaries.
- Logs and errors must not disclose credentials or other avoidable secrets.
- Bounded diagnostics and repair prompt excerpts redact recognized credentials
  and terminal controls. Raw logs and arbitrary output are not covered by that
  sanitization contract and must be inspected before sharing.
- Aggregate telemetry exports use an allowlist. Including local Task metrics
  requires an explicit report endpoint and omits repository identity; legacy
  endpoint configuration alone cannot export local metrics.
- Repair stays within one active Execute attempt and its persisted budget and
  deadline. Optional rework can start bounded fresh sessions under the same
  approved Spec. The two modes are mutually exclusive. A `needs_human` Task
  blocks delivery until explicit recovery.
- Local integration requires an explicit human command, a clean expected base,
  and a fast-forward. The default target is the verified, independently reviewed
  candidate. On a moved base, explicit rebase or queue integration checks the
  Spec text, reruns Gates, and reevaluates risk on the rebased commit. Review
  stays bound to the original candidate. AgentMachinist never merges a remote PR or MR.

## Reportable Findings

Please report realistic ways to bypass approval, cross trust boundaries, expose
credentials, execute attacker-controlled input unexpectedly, overwrite remote
work, escape workspace boundaries, or compromise the release pipeline. Include
the reachable impact and assumptions needed to reproduce the issue.

## Known Limitations

Issue descriptions may contain sensitive project details. Remote creation saves
a draft under `.machinist/runs/intake/` before submission, even when the request
succeeds. Keep drafts and local Task records out of commits and public reports.

AgentMachinist is not an operating-system sandbox. Harnesses, repository tests,
hooks, and provider plugins execute with access available to the launching user.
Local Approval records are workflow Evidence, not an authentication boundary
against hostile processes running as the same OS user. Local Task Claims are
not distributed locks, and model output can be incorrect even when tests pass.
See [the trust model](docs/trust-model.md) for the complete operational boundary
and recommended isolation.
Repair instructions limiting scope and forbidding weaker tests are advisory;
the controller cannot prove semantic compliance or that all secrets have been
removed from arbitrary output.

## Out of Scope

General support requests, model-quality complaints without security impact,
denial-of-service reports that only exhaust the reporter's own local resources,
and vulnerabilities solely in third-party services should use the appropriate
public issue or upstream reporting channel instead.
