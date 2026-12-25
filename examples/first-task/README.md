# First Task example

A tiny Python project for trying AgentMachinist on something disposable. It
has one function, one passing test, a committed `uv.lock`, and nothing else.

## Try it

The package does not include this directory, so clone AgentMachinist first.
Copy the directory somewhere outside the clone and give it its own Git history.
Set the author inside the new repository, because AgentMachinist ignores your
global Git identity:

```sh
git clone https://github.com/vscarpenter/AgentMachinist.git
mkdir -p ~/tmp
cp -r AgentMachinist/examples/first-task ~/tmp/first-task
cd ~/tmp/first-task
git init -b main
git config user.name "Your Name"
git config user.email "you@example.com"
git add .
git commit -m "Baseline for the first AgentMachinist Task"
```

Choose one way to create your first Task. With an authenticated Harness, you
can plan immediately. The first start detects the verification command from
`pyproject.toml`. Add `--guided` to review and approve the plan in one terminal.

```sh
machinist start "Reject unknown timezone names in parse_timezone with a ValueError"
```

To save the same idea for later, skip `start`. Run `machinist issue new` in
the example repository, press Enter for local storage, and enter the objective.
Press Enter again to skip the description. This works before you install a
Harness. For the same result without prompts, use the following commands.

```sh
machinist issue new --title "Reject unknown timezone names in parse_timezone with a ValueError"
machinist inspect T1
```

The Task waits in `awaiting spec`. When you're ready, install and authenticate
your Harness, then plan from the saved commit in a clean checkout. Setup
detects the test command. Substitute your printed Task ID for `T1`.

```sh
machinist setup --local
machinist continue T1
```

Either way, read the Spec and copy the printed Approval command. Approval runs
implementation, verification, and independent Review. `machinist inspect T1`
shows the diff, checks, and Review. `machinist integrate T1`
fast-forwards `main` when you accept the change.

To see the whole loop without spending model tokens first, run
`machinist rehearse --guided` anywhere. It builds its own throwaway repository,
uses a fake Harness, and pauses so you can read the plan and the result.

## Why these files

- `uv.lock` is committed because verification runs `uv run pytest` in an
  isolated Workshop. Without a lockfile, `uv run` writes one there, and the
  controller stops because the baseline changed the Workshop.
- `pythonpath = ["."]` in `pyproject.toml` lets the test import `timezones`
  when pytest runs from the Workshop root.
- `.gitignore` keeps `.venv/` and `.machinist/runs/` out of the Task's diff.
