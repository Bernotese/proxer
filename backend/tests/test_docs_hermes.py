"""docs/hermes.md: its tools exist, its rules cover every tool that changes something, its job is valid."""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from proxer import main, mcp
from proxer.models import JobDef

DOC = (Path(__file__).parents[2] / "docs" / "hermes.md").read_text()
BLOCKS = [yaml.safe_load(b) for b in re.findall(r"```yaml\n(.*?)```", DOC, re.S)]
RULES: dict[str, str] = next(b for b in BLOCKS if "approvals" in b)["approvals"]["tools"]
# They change neither a machine nor the workspace: the page says that they run without a question.
HARMLESS = {"check_host", "make_survey", "list_running_apps", "draft_app_set", "scan_subnet", "validate_module",
            "add_restore_note", "finish_restore_test"}
# Names in code style that look like a tool and are something else.
OTHER = {"allow_destroy", "allow_replace", "mcp_servers", "ssl_verify", "disabled_toolsets", "continue_on_error"}


def verdict(tool: str) -> str:
    """As Hermes decides for a call without arguments: the strictest rule that matches."""
    found = {v for k, v in RULES.items() if "(" not in k and fnmatchcase(f"mcp__proxer__{tool}", k)}
    return next((v for v in ("deny", "ask") if v in found), "allow")


def test_every_tool_that_changes_something_has_a_rule():
    for t in mcp.TOOLS:
        reachable = main._scope_allows("write", t.method, t.sample)  # the page never uses an admin token
        if not t.read_only and reachable and t.name not in HARMLESS:
            assert verdict(t.name) != "allow", f"docs/hermes.md has no rule for {t.name}"
    assert {verdict(n) for n in HARMLESS | {"get_job", "plan", "hub_updates", "import_preview"}} == {"allow"}
    assert verdict("reveal_secret") == verdict("rerun_job") == "deny"


def test_every_rule_and_name_of_the_page_exists():
    for rule in RULES:
        glob, _, arg = rule.removeprefix("mcp__proxer__").partition("(")
        assert any(fnmatchcase(t.name, glob) for t in mcp.TOOLS), rule
        if arg.startswith("action="):
            assert arg[len("action="):-1] in mcp.ACTIONS, rule
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", DOC)) - OTHER
    assert "get_job" in named and not (gone := named - set(mcp.BY_NAME)), f"not a tool: {gone}"
    for action in re.findall(r"`start_job` \(([^)]*)\)", DOC):
        assert set(re.findall(r"`([a-z-]+)`", action)) <= set(mcp.ACTIONS), action


def test_the_diagnose_job_is_valid():
    job = JobDef.model_validate(next(b for b in BLOCKS if b.get("id") == "diagnose"))
    assert set(job.params) == {"machine", "unit", "container", "lines"}
    assert "${" not in job.stages[0].steps[0].options["run"]  # params arrive as environment variables only
