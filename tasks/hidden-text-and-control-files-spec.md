# Hidden text and control files in local decisions

Status: approved on December 6, 2026. Vinny approved both items from the review
of Nova Spivack's EOS article and asked for the design and the implementation in
one pass. Continue through plan, implementation, and verification without
another gate.

## Goal

Give the human two more facts at the two local decisions, without a new gate.

Before Approval, say whether the plan or the Task text holds characters a
terminal does not show. Before integration, say whether the candidate changes a
file that defines the checks or instructs later Phases.

Both facts are advisory. This pass adds no command, flag, configuration key,
model call, or durable state.

## Why

Approval binds one exact Spec commit, and the Execute prompt tells the Harness
that the Spec governs. That holds only when the human read every character of
it. A test on December 6, 2026 showed the gap. A Spec carrying 21 Unicode tag
characters and four zero-width characters kept all 25 through
`sanitize_diagnostic`, and `check_spec` reported a clean plan. Tag characters
render as nothing in most terminals, and language models read them as text.
`start` also prints the saved Spec to the terminal as written, so a terminal
control sequence can hide text there too.

The second gap is on the other side of Execute. Verification Gates run in the
Workshop, so a candidate that edits `scripts/verify.sh` is checked by its own
edited script. `limits.denied_paths` denies `.machinist` only, and the
test-deletion guard catches deleted test files only. A changed gate script, CI
workflow, `machinist.yaml`, or attached `AGENTS.md` appears in `inspect` as an
ordinary path.

## Requirements

### Hidden characters

1. `machinist.diagnostics.hidden_characters(text)` returns `None` for text with
   no hidden characters. Otherwise it returns the total `count` and a `kinds`
   mapping. Each kind carries its own `count` and `first_line`, a 1-based line
   number that counts line feeds only.
2. The kinds are fixed:
   - `tag`: U+E0000 to U+E007F.
   - `bidirectional`: U+061C, U+200E, U+200F, U+202A to U+202E, and U+2066 to
     U+2069.
   - `control`: C0 controls other than tab and line feed, DEL, and C1 controls.
     A carriage return counts only when no line feed follows it.
   - `zero_width`: U+200B to U+200D, U+2060, and U+FEFF.
3. `check_spec` adds `hidden_characters` with that result, so `status --json`
   carries it inside `spec_check`. The check reads the exact saved Spec, before
   any display sanitizing.
4. The plan receipt prints one advisory line when the saved Spec holds hidden
   characters. `start`, `revise`, `amend`, a Spec retry, and `status T1` print
   that receipt while the Task awaits Approval.
5. `inspect T1 --json` carries the same result as `spec.hidden_characters`, and
   the decision summary prints one advisory line. The count comes from the
   exact Spec commit, not from the sanitized preview.
6. `start`, `revise`, and `amend` check the text they hand to the Harness: the
   objective, the Task body file, an imported issue title and body, and
   feedback. Each input with hidden characters gets one line on the terminal
   before the Phase starts. The command then continues.

### Control files

7. `inspect T1 --json` adds `control_paths` and `control_path_count` inside
   `task_changes`. The list holds the first 30 entries, each with a `path` and
   a `role`. The range is the original Task base to the candidate, which is
   what `integrate` lands.
8. A changed path gets the first role that applies:
   - `gate`: a configured Verification Gate command names the path.
   - `instructions`: any Phase's `instructions.paths` lists the path. This
     covers an attached `AGENTS.md`.
   - `configuration`: the path is `machinist.yaml`.
   - `workflow`: the path sits under `.github/workflows/` or is
     `.gitlab-ci.yml`.
9. The decision summary prints one advisory line that names each control file
   with its role, up to eight, and counts the rest.
10. Neither fact changes Approval, integration eligibility, the next actions,
    or an exit code.

## Decisions

Hidden characters are reported, never refused. A zero-width joiner is ordinary
inside an emoji, and a zero-width non-joiner is ordinary in Persian text. A
refusal would block honest plans, so the receipt names the kind and the line
and leaves the call to the reader.

Each kind carries its own first line. One line for the whole plan would let an
emoji on line 3 stand in for tag characters on line 40.

The display sanitizer stays as it is. Removing zero-width characters from every
diagnostic would break emoji and Persian text in output that has nothing to do
with a plan. The receipt reports what the display does not show.

Control files are listed even when the plan asked for the change. A Task may
exist to add a lint gate. The line tells the reader that the checks which
passed are checks the candidate edited.

A gate file is one the gate command names as a path, such as
`bash scripts/verify.sh coverage`. A gate that runs through a manifest, such as
`npm test` or `make test`, is not traced to `package.json` or `Makefile`.
Flagging every manifest edit would make the line noise.

`inspect` reads the saved local configuration at the time it runs. It does not
recover the configuration a past Execute used.

## Out of scope

- The legacy GitHub Spec Phase and its PR flow.
- Hidden characters in the candidate diff. A useful version attributes each one
  to a file and line, which this pass does not build.
- Harness-specific project files such as `.claude/settings.json`. Each adapter
  should declare its own, checked against that Harness's documentation.
- A JSON field for hidden characters in the Task text.
- Sanitizing the Spec that `start` prints.
- Changes to AgentMachinist for Mac. Both JSON additions are new keys.

## Verification

Start with failing contracts for the character kinds, line numbers, the
carriage-return rule, the `check_spec` key, the plan receipt wording, the
intake lines for each input, the `inspect` Spec count taken from the exact
commit, each control role and their order, the summary overflow count, and the
unchanged next action. Use fake Harnesses only. Then run `bash scripts/verify.sh`
for workflow drift, format, lint, types, the coverage suite, and the package
smoke checks. Commit each coherent change locally. No push or release.
