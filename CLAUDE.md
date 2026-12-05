# CLAUDE.md

AgentMachinist (`machinist`) is a Python CLI that coordinates Git, a coding
Harness, and the repository's verification commands around a human-approved
Spec.

- `uv sync` installs. `uv run pytest` runs the suite (no network).
  `bash scripts/verify.sh` is the full gate: workflow drift, format, lint,
  types, coverage, and packaging.
- Each module's docstring says what it owns. The suite enforces module
  ownership (`tests/test_architecture.py`) and documentation drift
  (`tests/test_docs.py`). When one fails, fix the cause, not the test.
