# Lessons

## Toolkit expansion

- When a producer also evaluates its own output, model the independent review as
  a separate durable lifecycle phase. The boundary is more important than the
  prompt wording.
- A plugin contract should version discovery, validate identity, reserve built-in
  names, and isolate load failures before it expands configuration from an enum
  to arbitrary identifiers.
- Telemetry privacy is easier to preserve with an allowlisted aggregate payload
  than by redacting an open-ended evidence object after serialization.
- A generated setup branch is not adoption proof until the same managed-file,
  doctor, and configured verification checks run before its first commit.
- Managed Task structure and managed workflow ownership are separate controls;
  repositories should retain the issue form even when they own Actions files.

## Dependency compatibility

- A PEP 695 type alias can work with current Pydantic while failing schema
  generation on the declared minimum. Exercise configuration model creation
  and JSON Schema generation under minimum dependencies before release.

## Deep module ownership

- Keep persisted Task Run Evidence open for compatibility, but give production
  callers a typed read Interface and validate known fields when checkpoints are
  written. This adds locality without making historical records an upgrade Gate.
- Journal paths are lifecycle implementation detail. Inventory should return
  attempts, orphans, and typed corrupt artifacts so admission and reporting do
  not learn filename grammar.
- Pipeline state strings become hidden policy when callers sort, dispatch, and
  derive recovery commands from them. A transition module should return all four
  decisions together.
- Construct every claimed Phase through one dispatcher Interface. Inject Phase
  functions at the CLI seam so focused command tests remain useful while Claim,
  Harness, Workshop, cancellation, and retry wiring stay in one implementation.
- Repository custody should normalize the controller origin once and reuse exact
  PR identity checks across Spec, Execute, and Review. Verification likewise has
  more leverage as one engine than as a primary path plus an internal fallback.
- Starter files and effective configuration displays should project from the
  validated model. Rendering may choose a sparse presentation, but it should not
  restate runtime defaults.

## Simplification pass (2026-09-03)

- Pin every operator-visible string change with a red `match=` before touching
  code. Two message fixes claimed by the changelog slipped through eleven
  green commits because no test named the new wording; the whole-branch
  review caught them, not the suite.
- When a review merges several findings into one card, keep a checklist of
  the individual findings: the card can be "done" while a small member of it
  is not.

## First-run friction (2026-09-26)

- A `finally` clause that asserts state replaces the exception already in
  flight. The baseline Gate's real failure vanished behind a read-only Workshop
  message for months because nothing tested a Gate that both fails and writes
  a file. Assert custody on the success path, and on the failure path keep the
  cause the user needs.
- Walk the product as a stranger before trusting the docs. A fresh repository,
  a stock macOS PATH, and a fake Harness found four first-ten-minute defects
  that 1,900 unit tests and three documentation reviews had not.
- A retry reuses the Task's original base commit by design, so a printed
  "retry" next action is wrong advice after a baseline fix. When a state has
  two recoveries, the receipt must name both.
- Check a Harness CLI's names against its source at the installed tag, not
  a neighboring subcommand. On Goose 1.52.0, `goose mcp developer` rejects the
  name because `developer` became an in-process platform extension, while
  `goose run --with-builtin developer` still resolves it.
- Help text and error strings live in `cli.py`, outside the documentation
  drift tests, so they drifted from the guides unnoticed. A literal newcomer
  walkthrough with only free commands (`doctor --local`, `rehearse`, and
  `--help`) found four such mismatches that reading the docs had not.
- A fixed poll after every subprocess is a per-call tax, and a Task makes
  hundreds of calls. The supervisor slept a full 50 ms after each Git command,
  and on a machine where that sleep stretched to 150 ms, one workflow test took
  75.7 seconds. `process.wait(timeout=poll_interval)` returns at exit and cut it
  to 6.5. Profile a slow test before blaming load: 9% CPU meant waiting.
- Persisting an intent before the precondition check turns a refusal into a
  trap. `integrate` saved its intent and then refused a moved base, and the
  saved intent blocked `amend` forever. Check what can be checked first, and
  clear the intent when the refusal left the base untouched.
- A new private method can shadow a constructor-injected attribute of the same
  name. `_progress` collided with the `self._progress` callback and failed only
  at runtime, with `'NoneType' object is not callable`.
- Search the whole repository, `scripts/` included, before changing text a
  user sees. The wheel smoke test pinned the rehearsal plan word for word, and
  a search limited to `src`, `tests`, and `docs` missed it until the final
  gate's package stage failed.

## Hidden text and control files (2026-12-06)

- A sanitized preview and the approved commit are two different texts. Count on
  the committed text, before any display cleanup. The preview removed a
  direction override, so a count taken from the preview would have reported a
  clean plan.
- Check a feature branch's PR state before adding commits to it:
  `gh pr list --head <branch> --state all`. PR #88 had merged hours earlier
  while `CLAUDE.md` and the ledger still said the branch was waiting for a push.
  The new commits needed their own branch and PR.

