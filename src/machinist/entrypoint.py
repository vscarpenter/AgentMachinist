"""Lightweight Click root. Load command implementations only for dispatch or completion."""

from __future__ import annotations

from importlib import import_module

import click

# The command index doubles as short help. Tests compare it with the registered
# commands, whose detailed --help remains with each implementation.
_COMMAND_GROUPS = [
    (
        "Local Tasks — plan, check, and accept",
        {
            "start": "Save a plan for a new Task and wait for Approval.",
            "issue": "Create a local, GitHub, or GitLab issue without planning.",
            "status": "List Tasks or show one Task's progress and next step.",
            "revise": "Correct an initial plan before Approval.",
            "approve": "Approve an exact Spec commit and run the work.",
            "continue": "Resume the next eligible Phase of a local Task.",
            "inspect": "Read the plan, diff, checks, and independent Review.",
            "integrate": "Accept a reviewed change into the local base branch.",
            "publish": "Open a GitHub PR or GitLab MR for a reviewed Task.",
            "amend": "Request changes to a reviewed candidate or PR.",
            "retry": "Retry a stopped Phase after fixing its cause.",
            "cancel": "Stop a running Phase or clear a cancellation.",
            "abandon": "Retire a local Task and keep its history.",
        },
    ),
    (
        "Readiness and settings",
        {
            "rehearse": "Try a free Task in a disposable project.",
            "doctor": "Check readiness and show fixes for setup problems.",
            "setup": "Save settings before your first Task with --local.",
            "harnesses": "Find installed coding agents and their capabilities.",
            "config": "Show, validate, or change workflow settings.",
            "update-check": "Check for a newer release and show how to upgrade.",
        },
    ),
    (
        "GitHub automation — optional",
        {
            "onboard": "Set up GitHub automation for this repository.",
            "init": "Create GitHub settings, labels, and workflows.",
            "task": "Create or check an issue and its template.",
            "spec": "Preview, generate, revise, or abandon a draft PR.",
            "run": "Implement an approved GitHub Spec.",
            "review": "Review the implementation on a draft PR.",
            "watch": "Dispatch eligible issues and PRs once or continuously.",
            "sync-labels": "Check or create workflow labels.",
            "sync-workflows": "Check or update managed GitHub workflows.",
            "queue": "Pause, resume, or defer watcher dispatch.",
            "service": "Manage the macOS background watcher.",
            "explain": "Explain an issue's state, policy, and next step.",
        },
    ),
    (
        "History and maintenance",
        {
            "report": "Summarize outcomes across Task Run histories.",
            "stats": "Show local success rates, failure causes, and timing.",
            "kaizen": "Record, list, or close process improvements.",
            "runs": "Inspect locally recorded GitHub Task Runs.",
            "clean": "List or remove retained Workshops.",
            "repo": "Manage repositories shown by status --all.",
        },
    ),
]


class MachinistGroup(click.Group):
    """Use the command index for help and Click's real commands for everything else."""

    def get_command(self, ctx: click.Context, cmd_name: str) -> click.Command | None:
        # Importing cli registers its decorators on this group.
        import_module("machinist.cli")
        return super().get_command(ctx, cmd_name)

    def list_commands(self, ctx: click.Context) -> list[str]:
        import_module("machinist.cli")
        return super().list_commands(ctx)

    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        for label, commands in _COMMAND_GROUPS:
            with formatter.section(label):
                formatter.write_dl(list(commands.items()))


@click.group(
    cls=MachinistGroup, context_settings={"help_option_names": ["-h", "--help"]}
)
@click.version_option(package_name="agentmachinist")
def main() -> None:
    """AgentMachinist helps you plan, verify, and integrate local coding Tasks.

    Try 'machinist rehearse --guided' free in a disposable project.

    Use 'machinist start OBJECTIVE' to save a plan.
    'machinist start --guided' also prompts for Approval and shows the result.

    Return to a Task with 'machinist status T1'.

    Run 'machinist onboard' for optional GitHub workflows.
    """
