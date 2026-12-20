"""The rollout preview: spec → Proxmox → guests → verify, read-only."""
from test_api import WEB, env, run  # noqa: F401 - the fixture is used by name


def test_rollout_stages_before_and_after_deploy(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json=WEB).status_code == 200
    r = c.get("/api/rollout")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["actions"]["deploy"] == ["proxmox", "guests"] and d["actions"]["apply"] == ["proxmox"]
    assert d["spec"]["last_rollout"] is None and d["spec"]["since_last_rollout"]
    assert d["proxmox"]["error"] is None and d["proxmox"]["summary"].get("create") == 1
    (g,) = d["guests"]["vms"]
    assert g["vm"] == "web01" and g["new"] and g["runs"] and g["reason"] == "first run on a new VM"
    ids = [m["id"] for m in g["modules"]]
    assert "timezone" in ids and "postgresql" in ids and all(m["steps"] > 0 for m in g["modules"])
    assert d["verify"]["checked"] is None

    assert run(c, "deploy")["status"] == "succeeded"
    d = c.get("/api/rollout", params={"vm": "web01"}).json()
    assert d["spec"]["last_rollout"]["action"] == "deploy"
    assert d["proxmox"]["changes"] == []
    assert not d["guests"]["vms"][0]["new"]
    assert d["guests"]["last_configure"]["action"] == "deploy"


def test_rollout_unknown_vm(env):  # noqa: F811
    assert env.get("/api/rollout", params={"vm": "nope"}).status_code == 404
