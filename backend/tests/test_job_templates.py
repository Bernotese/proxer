"""The templates and the action list of the job editor (frontend/src/*.json) against the real validation."""
import copy
import json
from pathlib import Path
from typing import get_args

import pytest
from test_api import env  # noqa: F401 - pytest fixture

from proxer.models import JobDefAction, NotifyEvent

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"
TEMPLATES = json.loads((SRC / "jobTemplates.json").read_text())
GROUPS = json.loads((SRC / "jobActions.json").read_text())


def test_every_action_is_in_exactly_one_group():
    assert [g["group"] for g in GROUPS] == ["Machines", "Software", "Updates", "Network", "Storage and backups",
                                            "Own steps"]
    listed = [a["id"] for g in GROUPS for a in g["actions"]]
    assert sorted(listed) == sorted(get_args(JobDefAction))
    assert all(a["label"] and a["line"] for g in GROUPS for a in g["actions"])


def test_the_templates():
    assert [t["main"] for t in TEMPLATES] == ["updates", "upgrade", "vm-backup", "certificate", "space-check",
                                              "configure"]
    assert len({t["job"]["id"] for t in TEMPLATES}) == len(TEMPLATES)
    for t in TEMPLATES:
        assert t["main"] in [s["action"] for stage in t["job"]["stages"] for s in stage["steps"]]
        assert set(t["told_by"]) <= set(get_args(NotifyEvent))


@pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t["job"]["id"])
def test_a_template_can_be_saved(env, template):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json={"name": "web01"}).status_code == 200
    job = copy.deepcopy(template["job"])
    url = f"/api/job-defs/{job['id']}?create=true"
    for step in (s for stage in job["stages"] for s in stage["steps"]):
        # what the user has to fill in is refused until then
        if step.get("options", {}).get("pilot") == "":
            assert c.put(url, json=job).status_code == 422
            step["options"]["pilot"] = "web01"
        if step.get("hosts") == {"all": False}:
            r = c.put(url, json=job)
            assert r.status_code == 422 and "pick the hosts" in r.text
            step["hosts"]["names"] = ["web01"]
    r = c.put(url, json=job)
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved["job"]["triggers"]["schedules"] == job["triggers"]["schedules"]
    assert all(s["error"] is None and s["next"] for s in saved["schedules"])
    for stage, was in zip(saved["job"]["stages"], job["stages"], strict=True):
        assert [(s["name"], s["action"], s["options"]) for s in stage["steps"]] == \
            [(s["name"], s["action"], s.get("options", {})) for s in was["steps"]]
