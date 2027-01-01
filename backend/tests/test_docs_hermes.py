"""docs/hermes.md: its tools exist, its rules ask before every deletion, its job is valid."""
from __future__ import annotations

import json
import re
import textwrap
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from proxer import main, mcp
from proxer.models import JobDef

DOC = (Path(__file__).parents[2] / "docs" / "hermes.md").read_text()
BLOCKS = [yaml.safe_load(textwrap.dedent(b)) for b in re.findall(r"```yaml\n(.*?)```", DOC, re.S)]
RULES: dict[str, str] = next(b for b in BLOCKS if "approvals" in b)["approvals"]["tools"]
# What creates or changes, and so runs without a question. A new writing tool goes in here on purpose, or gets a rule.
FREE = set("""
    save_vm save_host save_app save_app_set save_subnet save_certificate save_integration save_baseline save_image
    save_module save_job_def save_image_update change_job_step put_secret create_backup_setup reserve_address
    hub_install hub_install_set hub_install_app_set hub_update hub_update_image hub_add_image
    rename_machine tag_machines set_sizes import_vms link_appliance import_proxy_hosts import_host_apps adopt_drift
    adopt_dns_record adopt_proxy_host adopt_nas_item
    add_dns_record add_dns_machines add_proxy_host add_nas_folder share_nas_folder
    move_dns_to_job move_proxy_to_job move_nas_to_job
    start_job run_job_def cancel_job run_own_backup check_host analyze_host make_survey list_running_apps draft_app_set
    scan_subnet validate_module test_integration test_discord_webhook add_restore_note finish_restore_test
    restore_file save_dashboard save_energy_config send_message
""".split())
FREE_ACTIONS = {"plan", "apply", "configure", "check", "deploy", "drift", "image-build", "power", "updates", "upgrade",
                "dns-check", "proxy-check", "nas-check", "pbs-check", "service-check", "space-check", "vm-backup",
                "restore-test", "app-install", "certificate", "vm-rename", "service-user"}
# Names in code style that look like a tool and are something else.
OTHER = {"allow_destroy", "allow_replace", "mcp_servers", "ssl_verify", "disabled_toolsets", "continue_on_error"}


def verdict(tool: str, **args: object) -> str:
    """As Hermes decides: the strictest rule that matches. A missing argument reads as an empty text."""
    found = set()
    for rule, verb in RULES.items():
        name, _, arg = rule.partition("(")
        key, _, glob = arg.removesuffix(")").partition("=")
        value = args.get(key)
        text = "" if value is None else value if isinstance(value, str) else json.dumps(value, sort_keys=True)
        if fnmatchcase(f"mcp__proxer__{tool}", name) and (not key or fnmatchcase(text.lower(), glob)):
            found.add(verb)
    return next((v for v in ("deny", "ask") if v in found), "allow")


def test_what_deletes_asks_and_the_rest_is_free_on_purpose():
    for t in mcp.TOOLS:
        if t.read_only or not main._scope_allows("write", t.method, t.sample):  # the page never uses an admin token
            continue
        got = verdict(t.name, options={"x": 1})
        assert (got == "allow") == (t.name in FREE), f"{t.name}: a rule in docs/hermes.md, or an entry in FREE"
        assert t.method != "DELETE" or got == "ask", t.name
    for action in mcp.ACTIONS:
        assert (verdict("start_job", action=action) == "allow") == (action in FREE_ACTIONS), action


def test_the_options_that_delete_ask():
    assert verdict("start_job", action="apply", options={"allow_destroy": True, "destroy_vmids": [101]}) == "ask"
    assert verdict("start_job", action="deploy", options={"allow_replace": True}) == "ask"
    assert verdict("start_job", action="deploy", target="web01") == "allow"
    assert verdict("hub_update", id="nginx", mode="replace") == verdict("hub_update_image", mode="replace") == "ask"
    assert verdict("hub_install_app_set", id="x", replace=True) == "ask"
    assert verdict("change_job_step", id="x", step={}) == "ask"
    assert verdict("reveal_secret") == verdict("approve_secret_use") == "deny"
    assert verdict("hub_updates") == verdict("get_job") == "allow"


def test_every_rule_and_name_of_the_page_exists():
    for rule in RULES:
        glob, _, arg = rule.removeprefix("mcp__proxer__").partition("(")
        assert any(fnmatchcase(t.name, glob) for t in mcp.TOOLS), rule
        if arg.startswith("action="):
            assert any(fnmatchcase(a, arg[len("action="):-1]) for a in mcp.ACTIONS), rule
    named = set(re.findall(r"`([a-z]+(?:_[a-z]+)+)`", DOC)) - OTHER
    assert "get_job" in named and not (gone := named - set(mcp.BY_NAME)), f"not a tool: {gone}"
    for action in re.findall(r"`start_job` \(([^)]*)\)", DOC):
        assert set(re.findall(r"`([a-z-]+)`", action)) <= set(mcp.ACTIONS), action


def test_the_diagnose_job_is_valid():
    job = JobDef.model_validate(next(b for b in BLOCKS if b.get("id") == "diagnose"))
    assert set(job.params) == {"machine", "unit", "container", "lines"}
    assert "${" not in job.stages[0].steps[0].options["run"]  # params arrive as environment variables only
