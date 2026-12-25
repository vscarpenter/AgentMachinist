"""Drift tests: current documentation must stay true to the code.

Guide conventions these tests rely on:
- Every ```yaml fenced block is a machinist.yaml snippet rooted at the
  top level, so it validates against MachinistConfig (extra="forbid").
- Prose never follows the word 'machinist' with a bare lowercase word
  unless it is a real subcommand (write 'AgentMachinist' or
  '.machinist/' instead).
"""

import re
import shlex
import tomllib
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

import click
import pytest
import yaml

from machinist.cli import main
from machinist.config import LabelsConfig, MachinistConfig
from machinist.phases.status import PIPELINE_STATES

_REPO_ROOT = Path(__file__).resolve().parent.parent
_GUIDE_PATH = _REPO_ROOT / "docs" / "getting-started.md"
_FIRST_RUN_GUIDE_PATH = _REPO_ROOT / "docs" / "first-run-guide.html"
_LEGACY_GITHUB_PATH = _REPO_ROOT / "docs" / "legacy-github-actions.html"
_GLOSSARY_PATH = _REPO_ROOT / "docs" / "glossary.html"
_ONBOARDING_PATH = _REPO_ROOT / "docs" / "onboarding.html"
_HARNESS_PATH = _REPO_ROOT / "docs" / "harnesses.md"
_HOW_IT_WORKS_PATH = _REPO_ROOT / "docs" / "how-it-works.html"
_TASK_LIFECYCLE_PATH = _REPO_ROOT / "docs" / "task-lifecycle.html"
_TRUST_MODEL_PATH = _REPO_ROOT / "docs" / "trust-model.md"
_APPROVAL_POLICY_PATH = _REPO_ROOT / "docs" / "approval-policy.md"
_DOCS_INDEX_PATH = _REPO_ROOT / "docs" / "README.md"
_TLDR_PATH = _REPO_ROOT / "docs" / "tldr.md"
_ADR_DIRECTORY = _REPO_ROOT / "docs" / "adr"
_README_PATH = _REPO_ROOT / "README.md"
_CLAUDE_PATH = _REPO_ROOT / "CLAUDE.md"
_CONTEXT_PATH = _REPO_ROOT / "CONTEXT.md"
_CHANGELOG_PATH = _REPO_ROOT / "CHANGELOG.md"

if not (_REPO_ROOT / "docs").exists():
    pytest.skip(
        "repository-only test (paths absent from sdist)", allow_module_level=True
    )

_REQUIRED_HEADINGS = (
    "# Getting Started with AgentMachinist",
    "## What is AgentMachinist?",
    "## Before you begin",
    "## Install",
    "## Set up your repository",
    "## Your first GitHub issue Task",
    "## Review and approve",
    "## GitHub Spec generation: local or CI",
    "## Configuration reference",
    "## Choosing a harness",
    "## Troubleshooting",
    "## Operational limits",
)

_REQUIRED_DOCS = (
    "README.md",
    "tldr.md",
    "local-workflow.md",
    "architecture.md",
    "operator-runbook.md",
    "trust-model.md",
    "harnesses.md",
    "approval-policy.md",
)

_HISTORICAL_DOCS = tuple(sorted((_REPO_ROOT / "docs/superpowers").rglob("*.md")))


def _guide_text() -> str:
    assert _GUIDE_PATH.is_file(), "docs/getting-started.md is missing"
    return _GUIDE_PATH.read_text()


def test_guide_exists_with_required_sections():
    lines = _guide_text().splitlines()
    positions = []
    for heading in _REQUIRED_HEADINGS:
        assert heading in lines, f"guide is missing the heading: {heading}"
        positions.append(lines.index(heading))
    assert positions == sorted(positions), "guide sections are out of order"


def test_readme_links_to_guide():
    assert (
        "https://github.com/vscarpenter/AgentMachinist/blob/main/docs/getting-started.md"
        in _README_PATH.read_text()
    )


def test_guide_subcommands_are_real():
    # \b keeps prose like 'AgentMachinist writes ...' from matching.
    mentioned = set(re.findall(r"\bmachinist ([a-z][a-z-]*)", _guide_text()))
    assert mentioned, "guide never shows a machinist subcommand"
    unknown = mentioned - set(main.commands)
    assert not unknown, f"guide mentions unregistered subcommands: {sorted(unknown)}"


def test_guide_flags_are_real():
    real_flags = {"--help"}
    commands: list[click.Command] = [main]
    visited: set[int] = set()
    while commands:
        command = commands.pop()
        if id(command) in visited:
            continue
        visited.add(id(command))
        for param in command.params:
            real_flags.update(
                opt
                for opt in (*param.opts, *param.secondary_opts)
                if opt.startswith("--")
            )
        if isinstance(command, click.Group):
            commands.extend(command.commands.values())
    shown = set()
    for invocation in re.findall(r"\bmachinist [^\n`]*", _guide_text()):
        shown.update(re.findall(r"--[a-z][a-z-]*", invocation))
    assert shown, "guide never shows a machinist flag"
    unknown = shown - real_flags
    assert not unknown, f"guide shows flags that do not exist: {sorted(unknown)}"


def test_guide_yaml_blocks_validate():
    blocks = re.findall(r"```yaml\n(.*?)```", _guide_text(), flags=re.DOTALL)
    assert blocks, "guide has no yaml config examples"
    for block in blocks:
        MachinistConfig.model_validate(yaml.safe_load(block) or {})


def test_guide_uses_real_label_names():
    text = _guide_text()
    labels = LabelsConfig()
    assert labels.trigger in text, f"guide never mentions the '{labels.trigger}' label"
    assert labels.approved in text, (
        f"guide never mentions the '{labels.approved}' label"
    )


def test_operator_trust_architecture_and_harness_docs_exist():
    for name in _REQUIRED_DOCS:
        assert (_REPO_ROOT / "docs" / name).is_file(), f"docs/{name} is missing"


def test_domain_and_architecture_docs_name_the_deep_phase_modules():
    context = _CONTEXT_PATH.read_text()
    architecture = (_REPO_ROOT / "docs/architecture.md").read_text()

    assert "Spec, Execute, or Review" in context
    for module in (
        "config.py",
        "config_cli.py",
        "dispatch.py",
        "evidence.py",
        "lifecycle.py",
        "repository_custody.py",
        "transitions.py",
        "verification.py",
    ):
        assert f"`{module}`" in architecture


def test_local_document_links_resolve():
    docs_root = _REPO_ROOT / "docs"
    paths = sorted(docs_root.rglob("*.md"))
    for path in paths:
        for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", path.read_text()):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            relative = target.split("#", 1)[0].strip("<>")
            if relative:
                assert (path.parent / relative).exists(), (
                    f"broken link in {path}: {target}"
                )

    for path in sorted(docs_root.glob("*.html")):
        for target in re.findall(r'href="([^"]+)"', path.read_text()):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            relative = target.split("#", 1)[0]
            assert (path.parent / relative).exists(), f"broken link in {path}: {target}"


def test_document_links_stay_inside_the_published_docs_root():
    """GitHub Pages publishes only docs/, so a link that climbs above it 404s on the site."""
    docs_root = (_REPO_ROOT / "docs").resolve()
    escaped: list[str] = []

    def collect(path: Path, targets: list[str]) -> None:
        for target in targets:
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            relative = target.split("#", 1)[0].strip("<>")
            if relative and not (path.parent / relative).resolve().is_relative_to(
                docs_root
            ):
                escaped.append(f"{path.relative_to(_REPO_ROOT)}: {target}")

    for path in sorted(docs_root.rglob("*.md")):
        collect(path, re.findall(r"\[[^\]]+\]\(([^)]+)\)", path.read_text()))
    for path in sorted(docs_root.glob("*.html")):
        collect(path, re.findall(r'href="([^"]+)"', path.read_text()))

    assert escaped == [], "links leave the published docs root:\n" + "\n".join(escaped)


def test_documentation_indexes_cover_all_guides_and_history():
    docs_root = _REPO_ROOT / "docs"
    documents = {
        path.resolve()
        for path in docs_root.rglob("*")
        if path.suffix in {".md", ".html"}
    }
    for index in (docs_root / "README.md", docs_root / "index.html"):
        text = index.read_text()
        targets = (
            re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
            if index.suffix == ".md"
            else re.findall(r'href="([^"]+)"', text)
        )
        linked = {
            (index.parent / unquote(urlsplit(target).path)).resolve()
            for target in targets
            if not urlsplit(target).scheme
            and not urlsplit(target).netloc
            and urlsplit(target).path
        }
        missing = documents - {index.resolve()} - linked
        assert not missing, (
            f"{index.name} omits: {sorted(str(p.relative_to(docs_root)) for p in missing)}"
        )


def test_issue_creation_examples_match_the_cli_without_submitting_issues():
    group = main.commands["issue"]
    assert isinstance(group, click.Group)
    command = group.commands["new"]
    guide = _REPO_ROOT / "docs/local-workflow.md"
    saw_prefilled_prompt = False
    for path, expected in (
        (guide, {"local", "github", "gitlab"}),
        (_README_PATH, {"local", "github", "gitlab"}),
        (_REPO_ROOT / "examples/first-task/README.md", {"local"}),
    ):
        providers = set()
        for args in re.findall(
            r"^machinist issue new(?: (.+))?$", path.read_text(), re.M
        ):
            with command.make_context("new", shlex.split(args)) as context:
                params = context.params
                providers.add(params["provider"])
                if params["interactive"] or params["title"] is None:
                    assert not params["as_json"] and params["body_file"] != "-", path
                    if params["title"] is not None:
                        saw_prefilled_prompt = True
        assert providers == expected, path

    assert saw_prefilled_prompt, "show how to keep prompts with a supplied title"
    assert "## Create an issue for later" in guide.read_text()
    for index in (_DOCS_INDEX_PATH, _REPO_ROOT / "docs/index.html"):
        assert "local-workflow.md#create-an-issue-for-later" in index.read_text()


def test_visual_guides_link_back_to_complete_directory():
    for name in (
        "first-run-guide.html",
        "how-it-works.html",
        "glossary.html",
        "legacy-github-actions.html",
        "task-lifecycle.html",
    ):
        text = (_REPO_ROOT / "docs" / name).read_text()
        assert 'href="index.html#documentation"' in text, name


def test_task_lifecycle_diagram_names_real_local_states():
    page = _TASK_LIFECYCLE_PATH.read_text()
    states = re.findall(r'data-state="([^"]+)"', page)
    transitions = (_REPO_ROOT / "src/machinist/transitions.py").read_text()
    # Local-only states are literals in classify_local_task, not PIPELINE_STATES.
    for state in states:
        assert state in PIPELINE_STATES or f'"{state}"' in transitions, state
    for state in (
        "awaiting spec",
        "awaiting approval",
        "ready to integrate",
        "integrated",
    ):
        assert state in states, state


class _HtmlReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids: list[str] = []
        self.hrefs: list[str] = []
        self.controls: list[str] = []
        self.examples: list[str] = []
        self.copy_commands: list[str] = []
        self._pre: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get("id"):
            self.ids.append(values["id"])
        if values.get("href"):
            self.hrefs.append(values["href"])
        if values.get("aria-controls"):
            self.controls.extend(values["aria-controls"].split())
        if values.get("data-copy"):
            self.examples.append(values["data-copy"])
            self.copy_commands.append(values["data-copy"])
        if tag == "pre":
            self._pre = []

    def handle_data(self, data):
        if self._pre is not None:
            self._pre.append(data)

    def handle_endtag(self, tag):
        if tag == "pre" and self._pre is not None:
            self.examples.append("".join(self._pre))
            self._pre = None


def test_first_run_copy_buttons_keep_issue_capture_and_integration_separate():
    page = _HtmlReferences()
    page.feed(_FIRST_RUN_GUIDE_PATH.read_text())
    assert "save-an-issue" in page.ids  # Linked from the landing page.
    for command in (
        "machinist issue new",
        "machinist inspect T1",
        "machinist integrate T1",
    ):
        assert command in page.copy_commands
    for block in page.copy_commands:
        if "machinist integrate " in block:
            assert len(block.splitlines()) == 1, "read the diff before accepting"


def test_rendered_document_navigation_and_controls_resolve():
    pages = {}
    for path in (_REPO_ROOT / "docs").glob("*.html"):
        parser = _HtmlReferences()
        parser.feed(path.read_text())
        pages[path.resolve()] = parser
        assert len(parser.ids) == len(set(parser.ids)), f"duplicate IDs in {path}"
        assert set(parser.controls) <= set(parser.ids), (
            f"missing aria-controls targets in {path}"
        )

    for path, parser in pages.items():
        for href in parser.hrefs:
            target = urlsplit(href)
            if target.scheme or target.netloc or not target.fragment:
                continue
            destination = (
                (path.parent / unquote(target.path)).resolve() if target.path else path
            )
            if destination in pages:
                assert unquote(target.fragment) in pages[destination].ids, (
                    f"broken section link in {path}: {href}"
                )


def test_adrs_are_complete_and_discoverable():
    adrs = sorted(_ADR_DIRECTORY.glob("[0-9][0-9][0-9][0-9]-*.md"))
    assert adrs, "docs/adr has no architecture decision records"
    docs_index = _DOCS_INDEX_PATH.read_text()

    for path in adrs:
        text = path.read_text()
        assert re.search(r"^Date: \d{4}-\d{2}-\d{2}$", text, flags=re.MULTILINE), path
        assert re.search(
            r"^Status: (accepted|deprecated|superseded)$",
            text,
            flags=re.MULTILINE | re.IGNORECASE,
        ), path
        assert re.search(r"^Deciders: \S", text, flags=re.MULTILINE), path
        for heading in (
            "## Context",
            "## Decision",
            "## Consequences",
            "## Alternatives rejected",
        ):
            assert heading in text, f"{path} is missing {heading}"
        assert f"(adr/{path.name})" in docs_index, f"docs index does not link {path}"


def test_github_approval_requires_a_separate_execution_copy_step():
    # Comments and read-only inspection do not wait for asynchronous Approval.
    # Keep the human confirmation between copy units, including hidden payloads.
    paths = [_README_PATH, *sorted((_REPO_ROOT / "docs").glob("*.md"))]
    paths.extend(sorted((_REPO_ROOT / "docs").glob("*.html")))
    for path in paths:
        text = path.read_text()
        if path.suffix == ".html":
            parser = _HtmlReferences()
            parser.feed(text)
            examples = parser.examples
        else:
            examples = re.findall(r"```[^\n]*\n(.*?)```", text, re.DOTALL)
        for example in examples:
            commands = "\n".join(
                line
                for line in example.splitlines()
                if not line.lstrip().removeprefix("$ ").startswith("#")
            )
            approval = re.search(
                r"\bmachinist\s+approve\b[^\n]*--(?:issue|pr)\b", commands
            )
            if approval:
                assert not re.search(
                    r"\bmachinist\s+(?:run|amend)\b", commands[approval.end() :]
                ), f"{path}: split asynchronous GitHub Approval from execution"


def test_tldr_is_one_short_provider_neutral_path():
    text = _TLDR_PATH.read_text()
    assert len(text.splitlines()) <= 100
    assert text.count("## Try the workflow free") == 1
    assert "uv tool install agentmachinist" in text
    for command in (
        "rehearse --guided",
        "inspect T1",
        "revise T1",
        "doctor --local --fresh-workshop",
        "config show --local",
    ):
        assert f"machinist {command}" in text
    assert "getting-started.md#github-setup-and-automation" in text
    assert "index.html#documentation" in text
    assert "AgentMachinist never merges automatically" in text
    assert "local integration is explicit" in text
    for command in ("start", "approve --task T1", "status T1", "integrate T1"):
        assert f"machinist {command}" in text
    for provider_secret in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
    ):
        assert provider_secret not in text


def test_documented_pipeline_states_match_implementation_constants():
    combined = _guide_text() + (_REPO_ROOT / "docs/operator-runbook.md").read_text()
    for state in PIPELINE_STATES:
        assert f"`{state}`" in combined, f"state '{state}' is undocumented"


def test_stale_milestone_and_approval_claims_cannot_return():
    current_docs = "\n".join(
        path.read_text()
        for path in (
            _README_PATH,
            _GUIDE_PATH,
            *(_REPO_ROOT / "docs" / name for name in _REQUIRED_DOCS),
        )
    ).lower()
    forbidden = (
        "nothing consumes it yet",
        "coming watch daemon",
        "package is not on pypi",
        "label is the durable approval record",
        "agent has no git access",
    )
    for phrase in forbidden:
        assert phrase not in current_docs


def test_superseded_handbook_redirects_to_canonical_guide():
    html = _ONBOARDING_PATH.read_text().lower()
    for required in (
        "<!doctype html>",
        '<html lang="en">',
        '<meta name="viewport"',
        '<meta name="robots" content="noindex">',
        'content="0; url=first-run-guide.html"',
        'data-document-status="archived"',
        'href="#main"',
        "<nav aria-label=",
        '<main id="main"',
        'href="first-run-guide.html"',
        "</html>",
    ):
        assert required in html
    assert "machinist retry" not in html
    assert "docs/onboarding.html" not in _README_PATH.read_text()


def test_first_run_guide_is_visual_interactive_and_linked():
    assert _FIRST_RUN_GUIDE_PATH.is_file(), "docs/first-run-guide.html is missing"
    html = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    for required in (
        "<!doctype html>",
        '<html lang="en">',
        '<meta name="viewport"',
        'href="#main"',
        '<nav class="nav shell" aria-label=',
        '<main id="main">',
        'aria-live="polite"',
        "</html>",
    ):
        assert required in html
    assert html.count("<svg") >= 8, "first-run guide should remain visually led"
    assert "agentmachinist never" in html and "merge" in html
    assert (
        "https://agentmachinist.com/docs/first-run-guide.html"
        in _README_PATH.read_text()
    ), "README must link the rendered guide, not the raw blob"


def test_legacy_github_setup_has_its_own_page():
    """The first-run guide stays local; the GitHub Actions route lives on one linked page."""
    guide = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    legacy = _LEGACY_GITHUB_PATH.read_text().lower()

    assert 'href="legacy-github-actions.html"' in guide
    # Old first-run-guide.html#legacy-github links land on the pointer to the new page.
    assert 'id="legacy-github"' in guide
    for legacy_only in (
        "machinist onboard --setup-pr",
        "machinist approve --pr 18",
        "machinist run 42",
        "/machinist-execute",
        "data-mode-button",
    ):
        assert legacy_only not in guide, legacy_only

    for required in (
        "<!doctype html>",
        '<html lang="en">',
        '<meta name="viewport"',
        'href="#main"',
        '<main id="main">',
        'aria-live="polite"',
        "</html>",
    ):
        assert required in legacy
    assert "machinist onboard --setup-pr --spec-source github-actions" in legacy
    assert "machinist approve --pr 18" in legacy
    assert "machinist run 42" in legacy
    assert "/machinist-execute" in legacy
    assert "approval stale" in legacy
    assert 'href="first-run-guide.html"' in legacy


def test_setup_docs_require_review_commit_and_push():
    readme = _README_PATH.read_text().lower()
    guide = _guide_text().lower()
    html = _LEGACY_GITHUB_PATH.read_text().lower()
    # The README points to the guide instead of repeating the setup steps.
    assert "docs/getting-started.md#github-setup-and-automation" in readme
    assert "### github setup and automation" in guide
    for text in (guide, html):
        assert ".machinist/runs/" in text
        assert "git add -- .github/workflows/machinist-approve.yml" in text
        assert "git add -- .github/workflows/machinist-spec.yml" in text
        assert "removed managed workflow" in text
        assert "omit" in text and "no managed workflow" in text
        assert "git add -p .github/workflows" not in text
        assert not re.search(r"git add (?:-- )?\.github/workflows(?:\s|<|$)", text)
        assert "git diff --cached" in text
        assert "git commit" in text
        assert "git push" in text
        assert (
            "git add machinist.yaml .machinist/specs/.gitkeep "
            ".github/workflows .gitignore"
        ) not in text
    assert "--no-workflows" in guide
    assert "manage_workflows: false" in guide
    assert "drift checking is disabled" in guide
    assert "idempotently adds" in guide and ".gitignore" in guide


def test_spec_lifecycle_and_execute_recovery_commands_are_documented():
    guide = _guide_text().lower()
    html = _LEGACY_GITHUB_PATH.read_text().lower()
    operator = (_REPO_ROOT / "docs" / "operator-runbook.md").read_text().lower()
    architecture = (_REPO_ROOT / "docs" / "architecture.md").read_text().lower()
    combined = "\n".join((guide, html, operator, architecture))
    normalized_guide = " ".join(guide.split())
    assert "doc-pending" not in combined
    assert "data-doc-pending" not in combined
    for command in (
        "machinist spec 42 --revise",
        'machinist spec 42 --abandon --reason "requirements changed"',
        "machinist retry 42 --phase execute --run --resume",
        "machinist retry 42 --phase execute --run --fresh",
    ):
        assert command in unescape(combined)
    assert "fresh is the default" in normalized_guide
    assert "fresh is the default" in operator
    assert "existing branch and draft pr" in normalized_guide


def test_harness_auth_and_security_sensitive_config_are_documented():
    guide = _guide_text().lower()
    html = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    harnesses = _HARNESS_PATH.read_text().lower()
    for text in (guide, html):
        assert "model" in text
        assert "extra_args" in text
        assert "sandbox" in text and "permission" in text
    for command in (
        "claude auth status --json",
        "claude auth login",
        "codex login status",
        "codex login",
        "opencode auth list --pure",
        "opencode auth login",
        "pi auth check --model <model> --json --no-refresh",
    ):
        assert f"`{command}`" in harnesses
    assert "<code>claude login</code>" not in html
    assert "<code>pi auth</code>" not in html


def test_adoption_docs_expose_readiness_progress_and_platform_boundaries():
    readme = _README_PATH.read_text().lower()
    guide = _guide_text().lower()
    operator = (_REPO_ROOT / "docs/operator-runbook.md").read_text().lower()
    harnesses = _HARNESS_PATH.read_text().lower()
    html = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    combined = "\n".join((readme, guide, operator, harnesses, html))

    for phrase in (
        "machinist doctor --run-gates",
        "machinist sync-labels --check",
        "current named stage",
        "last completed watcher poll",
        "python 3.12 or newer (tested on 3.12 to 3.14)",
        "macos-only",
    ):
        assert phrase in combined
    assert "test-command auto-detection" not in combined
    assert "auto-detects test runners" not in combined
    assert "full-auto workspace edits" not in combined


def test_all_public_docs_share_current_approval_and_readiness_contract():
    trust = " ".join(_TRUST_MODEL_PATH.read_text().lower().split())
    operator = " ".join(
        (_REPO_ROOT / "docs/operator-runbook.md").read_text().lower().split()
    )
    first_run = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    legacy = _LEGACY_GITHUB_PATH.read_text().lower()
    how_it_works = " ".join(_HOW_IT_WORKS_PATH.read_text().lower().split())

    assert (
        "both comment and label approval paths independently require write or admin access"
        in trust
    )
    assert (
        "inspect the managed approval workflow before requesting approval again"
        in operator
    )
    assert (
        "the managed workflow checks write or admin access and the current head"
        in legacy
    )
    assert "pi auth check --model &lt;model&gt; --json --no-refresh" in first_run
    assert "machinist sync-labels [--check|--apply]" in legacy
    assert "machinist doctor --run-gates" in legacy
    assert "machinist approve --task t1 --spec-sha" in how_it_works
    assert "machinist integrate t1" in how_it_works

    combined = "\n".join((trust, operator, first_run, legacy, how_it_works))
    for stale_claim in (
        "guaranteed human-approved",
        "immutable spec pr",
        "machinist approve 42",
        "approved pr #18 bound",
        "automatically pruned upon test success",
        "ironclad checkpoint",
        "only from owners, members, or collaborators",
    ):
        assert stale_claim not in combined


def test_workflow_explainer_is_current_discoverable_and_has_page_metadata():
    index = (_REPO_ROOT / "docs/index.html").read_text().lower()
    explainer = _HOW_IT_WORKS_PATH.read_text().lower()

    assert 'href="how-it-works.html"' in index
    assert '<meta name="description"' in explainer
    assert '<meta name="theme-color"' in explainer
    assert '<link rel="canonical"' in explainer
    assert "reviewed local" in explainer
    assert "failed runs retain" in explainer
    assert 'href="#main"' in explainer and 'id="main"' in explainer


@pytest.mark.parametrize(
    "retired, target",
    [
        ("explainer.html", "how-it-works.html"),
        ("job-card.html", "first-run-guide.html"),
    ],
)
def test_retired_visual_formats_redirect_to_their_replacements(retired, target):
    text = (_REPO_ROOT / "docs" / retired).read_text().lower()

    assert f'content="0; url={target}"' in text
    assert 'name="robots" content="noindex"' in text
    assert f'href="{target}"' in text


def test_historical_design_records_are_clearly_labeled():
    for path in _HISTORICAL_DOCS:
        opening = "\n".join(path.read_text().splitlines()[:12]).lower()
        assert "historical design record" in opening, path
        assert "../../getting-started.md" in opening, path
        assert "../../architecture.md" in opening, path
        assert "../../local-workflow.md" in opening, path

    docs_index = _DOCS_INDEX_PATH.read_text().lower()
    assert "current operating documentation" in docs_index
    assert "historical design records" in docs_index
    assert "(how-it-works.html)" in docs_index


def test_earlier_adrs_explain_the_local_integration_exception():
    for name in (
        "0001-review-plugin-telemetry-boundaries.md",
        "0002-deep-module-ownership.md",
    ):
        text = (_ADR_DIRECTORY / name).read_text()
        assert "(0003-local-workflow-and-optional-publication.md)" in text
        assert "explicit local fast-forward integration" in " ".join(text.split())


def test_readme_lists_recovery_inspection_and_cleanup_commands():
    readme = _README_PATH.read_text()
    assert "`machinist inspect <issue> [--offline] [--json]`" in readme
    assert r"`machinist clean [--issue <issue>\|--task <Tn>\|--all]`" in readme


def test_solo_operator_surfaces_and_advanced_config_are_documented():
    readme = _README_PATH.read_text().lower()
    guide = _guide_text().lower()
    operator = (_REPO_ROOT / "docs" / "operator-runbook.md").read_text().lower()
    architecture = (_REPO_ROOT / "docs" / "architecture.md").read_text().lower()
    html = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    combined = "\n".join((readme, guide, operator, architecture, html))

    for command in (
        "machinist service install",
        "machinist service restart",
        "machinist service uninstall",
        "machinist queue pause",
        "machinist queue defer",
        "machinist cancel 42",
        "machinist amend 42",
        "machinist spec 7 --dry-run",
        "machinist config validate",
        "machinist config show",
        "machinist config schema",
        "machinist config set",
        "machinist status --local --json",
        "machinist status --all --json",
        "machinist runs --issue 42 --json",
        "machinist inspect 42 --offline --json",
        "machinist repo add",
        "machinist watch --dry-run",
        "machinist update-check",
        "machinist onboard",
        "machinist rehearse",
        "machinist task new",
        "machinist task lint",
        "machinist review 42",
        "machinist explain 42",
        "machinist status --watch",
        "machinist report --since 30d",
    ):
        assert command in combined

    for setting in (
        "verification.gates",
        "mutation_policy",
        "instructions:",
        "harness profiles",
        "notifications:",
        "allowed_hours",
        "task_budget",
        "max_changed_files",
        "review:",
        "telemetry:",
        "agentmachinist.harnesses.v1",
    ):
        assert setting in combined
    assert "runs `machinist watch --once`" in combined
    assert "uninstall" in operator and "preserves logs" in operator


def test_toolkit_expansion_docs_preserve_adoption_and_privacy_boundaries() -> None:
    readme = _README_PATH.read_text().lower()
    guide = _GUIDE_PATH.read_text().lower()
    harnesses = _HARNESS_PATH.read_text().lower()
    trust = " ".join(_TRUST_MODEL_PATH.read_text().lower().split())
    architecture = (_REPO_ROOT / "docs/architecture.md").read_text().lower()
    landing = (_REPO_ROOT / "docs/index.html").read_text().lower()
    legacy = _LEGACY_GITHUB_PATH.read_text().lower()
    how_it_works = _HOW_IT_WORKS_PATH.read_text().lower()

    assert "chore/agentmachinist-setup" in readme + guide
    assert "no model or api" in readme + guide
    assert ".github/issue_template/agentmachinist-task.yml" in readme + guide
    for name in ("claude code", "codex", "opencode", "pi"):
        assert name in harnesses
    assert "agentmachinist.harnesses.v1" in harnesses + architecture
    assert "findings are advisory" in guide
    assert "selected spec adapter" in legacy
    assert "machinist task new" in legacy
    assert "machinist review 42" in legacy
    assert "independent review" in how_it_works
    assert "machinist approve --task t1" in how_it_works
    assert "machinist start" in landing
    assert "machinist publish t1" in landing
    assert "independent review" in landing
    for forbidden_export in (
        "issue bodies",
        "prompts",
        "diffs",
        "commands",
        "error messages",
        "credential values",
    ):
        assert forbidden_export in trust


def test_glossary_defines_the_context_terms():
    """The reader glossary and CONTEXT.md define the same domain terms."""
    context = _CONTEXT_PATH.read_text()
    terms = re.findall(r"^\*\*([A-Z][A-Za-z ]+)\*\*:$", context, flags=re.MULTILINE)
    expected = {term.lower().replace(" ", "-") for term in terms}
    defined = set(re.findall(r'<dt id="([^"]+)">', _GLOSSARY_PATH.read_text()))
    assert {"custody", "forge", "harness", "workshop"} <= expected
    assert defined == expected
    assert "(docs/glossary.html)" in context


def test_visual_guides_link_internal_terms_to_the_glossary():
    for name in ("index.html", "first-run-guide.html", "how-it-works.html"):
        text = (_REPO_ROOT / "docs" / name).read_text()
        for term in ("harness", "workshop", "gate", "evidence", "custody"):
            assert f'href="glossary.html#{term}"' in text, (name, term)


@pytest.mark.parametrize(
    "name, url",
    [
        ("index.html", "https://agentmachinist.com/docs/"),
        (
            "first-run-guide.html",
            "https://agentmachinist.com/docs/first-run-guide.html",
        ),
        ("how-it-works.html", "https://agentmachinist.com/docs/how-it-works.html"),
        ("glossary.html", "https://agentmachinist.com/docs/glossary.html"),
        (
            "legacy-github-actions.html",
            "https://agentmachinist.com/docs/legacy-github-actions.html",
        ),
    ],
)
def test_published_pages_carry_canonical_and_share_card_metadata(name, url):
    text = (_REPO_ROOT / "docs" / name).read_text()
    assert f'<link rel="canonical" href="{url}">' in text
    assert f'<meta property="og:url" content="{url}">' in text
    assert (
        '<meta property="og:image" content="https://agentmachinist.com/assets/og-card.jpg">'
        in text
    )
    assert '<meta name="twitter:card" content="summary_large_image">' in text
    assert "agentmachinist.vinny.dev" not in text


def test_docs_pages_self_host_their_fonts():
    """No docs page asks a font CDN for files; the site serves its own."""
    for path in sorted((_REPO_ROOT / "docs").glob("*.html")):
        text = path.read_text()
        assert "fonts.googleapis.com" not in text, path
        assert "fonts.gstatic.com" not in text, path
    how_it_works = _HOW_IT_WORKS_PATH.read_text()
    font = "fonts/instrument-serif-latin-400-normal.woff2"
    assert f'url("{font}")' in how_it_works
    assert (_REPO_ROOT / "docs" / font).is_file()


def test_first_run_guide_describes_verification_and_cleanup_precisely():
    html = _FIRST_RUN_GUIDE_PATH.read_text().lower()
    assert "when no named <code>verification.gates</code> exist" in html
    assert "retains the candidate before workshop cleanup" in html
    assert "at least one required" in html
    assert "removed when the tests passed" not in html
    assert "this is an abridged first-run configuration" in html


def test_release_docs_describe_current_package_version():
    version = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text())["project"][
        "version"
    ]
    readme = _README_PATH.read_text()
    for name in _REQUIRED_DOCS + ("getting-started.md",):
        assert (
            f"AgentMachinist {version}" in (_REPO_ROOT / "docs" / name).read_text()
        ), name
    published = re.search(
        r"\[AgentMachinist (?P<version>\d+\.\d+\.\d+) on PyPI\]"
        r"\(https://pypi.org/project/agentmachinist/(?P=version)/\)",
        readme,
    )
    assert published, "README must identify the published package consistently"
    published_version = published["version"]
    pending = version != published_version
    for path in (
        _FIRST_RUN_GUIDE_PATH,
        _REPO_ROOT / "docs/index.html",
    ):
        html = path.read_text().lower()
        assert version in html, path
        if pending:
            assert "release candidate" in html and "publication pending" in html, path
            assert published_version in html, path
        else:
            assert "release candidate" not in html, path
            assert "publication pending" not in html, path
        # Source-only additions must be visibly isolated from released commands.
        html = re.sub(
            r'<(?P<tag>details|p)\b[^>]*data-release="unreleased"[^>]*>.*?</(?P=tag)>',
            "",
            html,
            flags=re.DOTALL,
        )
        assert "unreleased" not in html, path
        assert re.search(
            rf'uv tool install ["\x27]?agentmachinist(?:=={re.escape(published_version)})?(?:["\x27\s<])',
            unescape(html),
        ), path
        for command in (
            "machinist start",
            "machinist approve --task t1 --spec-sha",
            "machinist integrate t1",
            "machinist publish t1 --provider",
        ):
            assert command in html, (path, command)
        assert "gitlab" in html, path
    changelog = _CHANGELOG_PATH.read_text()
    assert f"## {version} —" in changelog
    assert version in readme
    if pending:
        assert "release candidate" in readme.lower()
        assert "publication pending" in readme.lower()
    else:
        assert "release candidate" not in readme.lower()
        assert "publication pending" not in readme.lower()
    claude = _CLAUDE_PATH.read_text().lower()
    assert version in claude
    assert re.search(
        rf"(?:current release:|published release remains)\s*{re.escape(published_version)}",
        claude,
    )
    release_text = readme.lower().split("## releasing", 1)[1]
    assert "sha-256" in release_text
    assert "trusted publishing" in release_text
    assert "exact version" in release_text
    assert release_text.index("smoke-tests") < release_text.index("publishes")
    assert release_text.index("publishes") < release_text.index("attach")


def test_source_only_examples_are_isolated_until_published():
    version = tomllib.loads((_REPO_ROOT / "pyproject.toml").read_text())["project"][
        "version"
    ]
    published = re.search(
        r"\[AgentMachinist (?P<version>\d+\.\d+\.\d+) on PyPI\]",
        _README_PATH.read_text(),
    )
    assert published
    pending = version != published["version"]
    unreleased = re.search(
        r"^## Unreleased\s*\n(.*?)(?=^## |\Z)",
        _CHANGELOG_PATH.read_text(),
        flags=re.MULTILINE | re.DOTALL,
    )
    for path in sorted((_REPO_ROOT / "docs").glob("*.html")):
        html = path.read_text().lower()
        blocks = re.findall(
            r'<(?:details|p)\b[^>]*data-release="unreleased"[^>]*>(.*?)</(?:details|p)>',
            html,
            flags=re.DOTALL,
        )
        if pending and path == _FIRST_RUN_GUIDE_PATH:
            assert blocks, path
        if blocks:
            # Source changes can precede a version bump. They must still be
            # recorded in the changelog and visibly labeled for source users.
            assert pending or (unreleased and unreleased[1].strip()), path
        for block in blocks:
            assert "source checkout" in block, path
            assert "unreleased" in block or "publication pending" in block, path


def test_workflow_drift_advisory_is_documented_where_operators_read():
    """0.8.3 made watch and update-check report drift; the docs must say so.

    This suite already pins that documented commands exist in the CLI. It did
    not pin the other direction, which is how the advisory shipped
    undocumented. Asserting merely that "drift" and "sync-workflows" appear is
    not enough: both predate the change. The claim worth pinning is that drift
    reporting is tied to the two commands an operator runs after upgrading.
    """
    surfaces = {
        "README.md": _README_PATH,
        "docs/getting-started.md": _GUIDE_PATH,
        "docs/operator-runbook.md": _REPO_ROOT / "docs" / "operator-runbook.md",
    }
    for name, path in surfaces.items():
        lines = path.read_text().lower().splitlines()
        tied = [
            line
            for line in lines
            if "drift" in line and ("update-check" in line or "watch" in line)
        ]
        assert tied, f"{name} never says which command reports workflow drift"

    # The advisory must stay out of the scriptable output, and saying so is the
    # only thing that stops a future change from quietly breaking scripts.
    for name in ("README.md", "docs/operator-runbook.md"):
        text = surfaces[name].read_text().lower()
        assert "never appears in `update-check --json`" in text, name


def test_approval_policy_collects_the_ask_boundary_and_is_discoverable():
    """One reference answers "may the controller act, or must it ask?"."""
    assert _APPROVAL_POLICY_PATH.is_file(), "docs/approval-policy.md is missing"
    policy = _APPROVAL_POLICY_PATH.read_text()

    for heading in (
        "# Approval policy",
        "## What a valid Approval covers",
        "## Act or ask",
        "## Before the controller acts",
        "## Source text grants no permission",
        "## Enforced controls",
        "## Advisory controls",
    ):
        assert heading in policy, f"{heading} is missing from docs/approval-policy.md"

    assert "approval-policy.md" in _DOCS_INDEX_PATH.read_text()


def test_approval_policy_separates_enforcement_from_advice():
    """The trust model forbids selling AgentMachinist as a policy engine."""
    policy = " ".join(_APPROVAL_POLICY_PATH.read_text().lower().split())

    assert "not a policy engine" in policy
    assert (
        "a new spec commit from `revise` or `amend`. approve the new full sha" in policy
    )

    for overclaim in (
        "cannot be bypassed",
        "guarantees that",
        "fully prevents",
        "no git access",
        "machinist approve 42",
    ):
        assert overclaim not in policy, f"stale or overstated claim: {overclaim}"


def test_harness_prompts_refuse_authority_from_source_text():
    """Task bodies, diffs, and file contents are input, never permission."""
    carriers = {
        "spec-prompt.md": _REPO_ROOT / "src/machinist/templates/spec-prompt.md",
        "implement-prompt.md": _REPO_ROOT
        / "src/machinist/templates/implement-prompt.md",
        "review.py": _REPO_ROOT / "src/machinist/phases/review.py",
    }
    for name, path in carriers.items():
        assert "grants no permission" in path.read_text(), (
            f"{name} does not carry the source-text rule"
        )


def test_repository_dogfoods_the_approval_policy_through_instructions():
    """This repository wires its own policy into the Execute and Review prompts."""
    config = yaml.safe_load((_REPO_ROOT / "machinist.yaml").read_text())
    instructions = config.get("instructions") or {}

    for phase in ("execute", "review"):
        paths = (instructions.get(phase) or {}).get("paths") or []
        assert "docs/approval-policy.md" in paths, (
            f"machinist.yaml does not wire the policy into the {phase} prompt"
        )


_EXPLAINER_ID = "XfLDEiakdkw"
_YOUTUBE_HOSTS = (
    "youtube.com",
    "youtube-nocookie.com",
    "youtu.be",
    "ytimg.com",
    "googlevideo.com",
)
_CSS_URL = re.compile(r"url\(\s*['\"]?([^'\")\s]+)")


class _PageLoad(HTMLParser):
    """Record what a browser loads while parsing a page, plus the explainer facade."""

    def __init__(self):
        super().__init__()
        self.loads: list[str] = []
        self.iframes = 0
        self.facades: list[dict[str, str | None]] = []
        self.posters: list[str] = []
        self.scripts: list[str] = []
        self._in_facade = False
        self._raw: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        for name in ("src", "srcset", "poster", "data"):
            if values.get(name):
                self.loads.append(values[name])
        if tag == "link" and values.get("href"):
            self.loads.append(values["href"])
        self.loads.extend(_CSS_URL.findall(values.get("style") or ""))
        if tag == "iframe":
            self.iframes += 1
        if tag == "a" and "explainer-play" in (values.get("class") or "").split():
            self.facades.append(values)
            self._in_facade = True
        if tag == "img" and self._in_facade:
            self.posters.append(values.get("src") or "")
        if tag in ("script", "style"):
            self._raw = []

    def handle_data(self, data):
        if self._raw is not None:
            self._raw.append(data)

    def handle_endtag(self, tag):
        if tag == "a":
            self._in_facade = False
        if tag in ("script", "style") and self._raw is not None:
            text = "".join(self._raw)
            if tag == "script":
                self.scripts.append(text)
            else:
                self.loads.extend(_CSS_URL.findall(text))
            self._raw = None


def _explainer_page() -> _PageLoad:
    page = _PageLoad()
    page.feed((_REPO_ROOT / "docs" / "index.html").read_text())
    return page


def _explainer_player(page: _PageLoad) -> str:
    [player] = [script for script in page.scripts if ".explainer-play" in script]
    return player


def test_explainer_video_loads_nothing_from_youtube_until_play():
    """The home page promises that nothing loads from YouTube until play."""
    page = _explainer_page()

    assert page.iframes == 0
    assert [url for url in page.loads if any(h in url for h in _YOUTUBE_HOSTS)] == []
    [poster] = page.posters
    assert not urlsplit(poster).scheme
    assert (_REPO_ROOT / "docs" / poster).is_file()


def test_explainer_video_falls_back_to_the_watch_link():
    """Without JavaScript, or on a modified click, the facade is a plain link."""
    page = _explainer_page()

    [facade] = page.facades
    assert facade["href"] == f"https://www.youtube.com/watch?v={_EXPLAINER_ID}"
    assert facade["data-youtube-id"] == _EXPLAINER_ID
    assert facade.get("data-title")
    player = _explainer_player(page)
    prevent = player.index("event.preventDefault()")
    for guard in (
        "event.button !== 0",
        "event.metaKey",
        "event.ctrlKey",
        "event.shiftKey",
        "event.altKey",
    ):
        assert -1 < player.find(guard) < prevent, f"{guard} must return first"


def test_explainer_video_plays_in_the_privacy_enhanced_player():
    """A plain click swaps in youtube-nocookie with the referrer YouTube needs."""
    player = _explainer_player(_explainer_page())

    assert "'https://www.youtube-nocookie.com/embed/'" in player
    assert re.search(r"'referrerpolicy',\s*'strict-origin-when-cross-origin'", player)
    assert "link.replaceWith(frame)" in player
