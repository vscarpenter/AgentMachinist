# AgentMachinist Context

AgentMachinist coordinates a human-approved path from a Task to a reviewed local
implementation while keeping Harness execution isolated from the developer's
checkout. GitHub and GitLab issue creation, import, and publication are optional.

## Language

Readers see these definitions in plain language in the
[documentation glossary](docs/glossary.html). Keep both lists in step.

**Task**:
A bounded development objective owned by the controller. A local Task gets
an ID such as `T1` and may wait for planning after `issue new`. Importing a
GitHub or GitLab issue creates a local Task with its own ID and records the
issue as provenance. Legacy GitHub Tasks retain numeric selectors and their
Spec PR. A Task has at most one current Task Run per Phase and retains
previous attempts.
_Avoid_: Job, ticket, work item

**Phase**:
One of the ordered kinds of machine work: Spec, Execute, or Review. Approval is a
human Gate between Spec and Execute; human review and integration remain the
final Gate after the machine Review Phase. Publication is a separate controller
operation, not a Phase.
_Avoid_: Stage, step

**Spec**:
The Markdown implementation contract committed to the Task branch. A Spec is identified by the exact Git commit that contains it.
_Avoid_: Plan, proposal

**Approval**:
A human decision authorizing one exact Spec commit for Execute. Local Approval
binds repository, Task, Spec SHA, actor, and time. The legacy GitHub flow requires
its trusted workflow marker and label. A new Spec commit, from revision or
amendment, needs its own Approval; `revise` itself runs only before Approval.
_Avoid_: Review approval, permission

**Gate**:
A control transfer that requires durable Evidence before work can proceed.
Gate 1 is Approval; the final human Gate is review and explicit local integration
or a human merge on the forge. Verification Gates run the configured checks.
_Avoid_: Checkpoint

**Task Run**:
The durable local record of one Phase attempt for a Task, including claim, result, evidence, and failure state.
Optional bounded repair stays inside the active Execute Task Run. Optional
rework starts fresh attempts under the same approved Spec. Enable at most
one of these recovery modes.
_Avoid_: Session, execution

**Claim**:
Exclusive local ownership of a Task Phase while it is running. A Claim prevents
local workers using the same runtime from spending Harness time on the same
Task. It does not coordinate different runner checkouts or machines.
_Avoid_: Lock, reservation

**Workshop**:
The isolated worktree or clone where a harness reads or changes repository files for a Task.
_Avoid_: Workspace, checkout

**Harness**:
A coding-agent CLI selected by configuration. Claude Code, Codex, OpenCode, Pi, and Goose are Harness adapters.
_Avoid_: Agent provider, model

**Evidence**:
Durable facts produced by a Task Run: approved Spec commit, verification result,
implementation commit, independent Review report, and error details. Local
integration and optional PR/MR publication also retain recoverable intent and
observed results.
_Avoid_: Log, output

**Custody**:
The controller's ownership of Git during a Task. It makes every commit and owns
Task records; the Harness must not commit, push, or touch `.machinist/`.
Postconditions and Workshop metadata checks detect violations after the fact.
They reduce and detect risk; they are not a sandbox.
_Avoid_: Sandbox, isolation

**Forge**:
A code-hosting service such as GitHub or GitLab. Local Tasks need none.
Choose a provider at the `issue new` prompt or pass `--provider` to open an
issue at Git `origin` without creating a local Task. Importing its URL creates
a Task. Publication opens a PR or MR, and a human performs any remote merge.
_Avoid_: Remote

## Flagged ambiguities

- "Approve" in a forge review UI does not authorize local Execute. AgentMachinist
  Approval names an exact Spec through the local CLI or the legacy GitHub
  workflow. GitLab remote reviews are not local Approval.
- The existing code uses `Workspace` for the Workshop module. Keep the public code name for compatibility; documentation uses Workshop for the domain concept.

## Example dialogue

**Developer:** "Why did Execute stop after I fixed the Spec?"

**AgentMachinist:** "The Approval names the earlier Spec commit, so Gate 1 is stale. Approve the new Task branch head, then retry the Execute Phase. The failed Task Run and Workshop remain available as Evidence."
