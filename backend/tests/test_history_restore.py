"""An older version of a workspace file comes back as a save of today (history_api.py)."""
from __future__ import annotations

import subprocess

from fastapi.testclient import TestClient
from test_api import env  # noqa: F401  (fixture)

NET = {"mode": "static", "address": "10.0.0.5/24", "gateway": "10.0.0.1"}


def commits(c, path):
    return c.get("/api/history", params={"path": path}).json()


def restore(c, commit, path):
    return c.post(f"/api/history/{commit}/restore", json={"path": path})


def preview(c, commit, path):
    return c.get(f"/api/history/{commit}/restore", params={"path": path})


def test_a_machine_goes_back_to_an_older_version_as_a_new_commit(env):  # noqa: F811
    c = env
    vm = {"name": "web01", "cores": 2, "networks": [NET]}
    assert c.post("/api/vms", json=vm).status_code == 201
    assert c.put("/api/vms/web01", json={**vm, "cores": 8, "tags": ["big"]}).status_code == 200
    first = commits(c, "vms/web01.yaml")[-1]["hash"]
    heads = len(c.get("/api/history").json())

    p = preview(c, first, "vms/web01.yaml").json()
    assert (p["change"], p["kind"], p["id"], p["problems"], p["warnings"]) == ("modify", "machine", "web01", [], [])
    assert "-cores: 8" in p["diff"] and "+cores: 2" in p["diff"] and "\n-- big" in p["diff"]
    assert c.get("/api/vms/web01").json()["vm"]["cores"] == 8  # a preview changes nothing
    assert len(c.get("/api/history").json()) == heads

    r = restore(c, first, "vms/web01.yaml")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["changed"] and body["commit"] and body["from"] == first
    assert r.headers["X-Proxer-Commit"] == body["commit"]
    got = c.get("/api/vms/web01").json()["vm"]
    assert got["cores"] == 2 and got["tags"] == []
    log = commits(c, "vms/web01.yaml")
    assert [h["subject"] for h in log] == [f"proxer: restore vms/web01.yaml as of {first}",
                                           "proxer: update vm web01", "proxer: add vm web01"]
    assert log[0]["author"] == "user-admin"  # under the name of who asked, the history only grows
    # again: nothing differs, no commit
    again = restore(c, first, "vms/web01.yaml").json()
    assert again["ok"] and not again["changed"] and len(commits(c, "vms/web01.yaml")) == 3
    assert preview(c, first, "vms/web01.yaml").json()["change"] == "same"
    # and it is in the audit log, as what it was
    line = next(e for e in c.get("/api/audit").json()["entries"] if e["what"].startswith("Brought back"))
    assert line["area"] == "machine" and line["target"] == f"vms/web01.yaml as of {first}"


def test_a_removed_machine_comes_back_as_a_file_only_and_says_so(env):  # noqa: F811
    c = env
    assert c.post("/api/vms", json={"name": "web01", "networks": [NET]}).status_code == 201
    assert c.delete("/api/vms/web01").status_code == 200
    added, removed = commits(c, "vms/web01.yaml")[-1]["hash"], commits(c, "vms/web01.yaml")[0]["hash"]
    p = preview(c, added, "vms/web01.yaml").json()
    assert p["change"] == "create" and not p["problems"]
    assert "does not bring back the machine or its data" in p["warnings"][0]
    assert "Secret inputs" in p["warnings"][1]
    # the commit that removed it has no such file: nothing is ever removed from here
    assert preview(c, removed, "vms/web01.yaml").status_code == 409
    assert c.post("/api/vms", json={"name": "web02", "networks": [NET]}).status_code == 201
    gone = commits(c, "vms/web01.yaml")[0]["hash"]
    assert restore(c, gone, "vms/web01.yaml").status_code == 409 and c.get("/api/vms/web02").status_code == 200
    # its address is taken by now: the preview says it, and the save refuses as any save does
    p = preview(c, added, "vms/web01.yaml").json()
    assert p["problems"] and "10.0.0.5" in p["problems"][0]
    assert restore(c, added, "vms/web01.yaml").status_code == 422
    assert c.get("/api/vms/web01").status_code == 404
    assert c.delete("/api/vms/web02").status_code == 200
    r = restore(c, added, "vms/web01.yaml")
    assert r.status_code == 200 and r.json()["changed"] and len(r.json()["warnings"]) == 2
    assert c.get("/api/vms/web01").json()["vm"]["name"] == "web01"


def test_the_vm_id_of_today_stays(env):  # noqa: F811
    """What Proxmox gave the machine is no setting: an older version does not point the spec at another VM."""
    c = env
    vm = {"name": "web01", "cores": 2, "networks": [NET]}
    assert c.post("/api/vms", json=vm).status_code == 201
    first = commits(c, "vms/web01.yaml")[0]["hash"]
    c.main.store.set_vmid("web01", 100)
    c.main.store.commit("vm ids")
    assert c.put("/api/vms/web01", json={**vm, "cores": 4, "vmid": 100}).status_code == 200
    with_100 = commits(c, "vms/web01.yaml")[0]["hash"]
    assert preview(c, first, "vms/web01.yaml").json()["warnings"] == ["The VM ID stays 100."]
    r = restore(c, first, "vms/web01.yaml").json()
    assert r["changed"] and r["warnings"] == ["The VM ID stays 100."]
    got = c.get("/api/vms/web01").json()["vm"]
    assert (got["cores"], got["vmid"]) == (2, 100)
    c.main.store.set_vmid("web01", 107)  # built again under another ID since
    c.main.store.commit("vm ids")
    r = restore(c, with_100, "vms/web01.yaml").json()
    assert r["warnings"] == ["The VM ID stays 107: this version says 100, which is not put back."]
    got = c.get("/api/vms/web01").json()["vm"]
    assert (got["cores"], got["vmid"]) == (4, 107)
    # removed from the spec: its old ID may be another machine's by now, so it is not written back
    assert c.delete("/api/vms/web01").status_code == 200
    p = preview(c, with_100, "vms/web01.yaml").json()
    assert p["warnings"][0].startswith("This version says VM ID 100, which is not put back")
    assert restore(c, with_100, "vms/web01.yaml").json()["changed"]
    assert c.get("/api/vms/web01").json()["vm"].get("vmid") is None
    assert "vmid" not in (c.ws / "vms" / "web01.yaml").read_text()


def test_only_some_files_and_only_real_commits(env):  # noqa: F811
    c = env
    assert c.post("/api/vms", json={"name": "web01", "networks": [NET]}).status_code == 201
    head = c.get("/api/history").json()[0]["hash"]
    for path in ("proxer.yaml", "AGENTS.md", "modules/ssh/module.yaml"):  # there, but not offered
        assert preview(c, head, path).status_code == 422, path
        assert restore(c, head, path).status_code == 422, path
    assert preview(c, head, "modules/nope/module.yaml").status_code == 422  # not a kind that is offered either
    for path in (".proxer/audit.jsonl", "../outside", "/etc/passwd", "--all", ".git/config"):
        assert preview(c, head, path).status_code == 404 and restore(c, head, path).status_code == 404
    for commit in ("HEAD", "main", "zzzz", "0000000", "--all", "HEAD~1"):
        assert preview(c, commit, "vms/web01.yaml").status_code == 404
        assert restore(c, commit, "vms/web01.yaml").status_code == 404
    assert restore(c, head, "vms/web01.yaml").json()["changed"] is False
    assert c.post(f"/api/history/{head}/restore", json={"path": "vms/web01.yaml", "x": 1}).status_code == 422


def test_a_version_that_does_not_load_today_is_refused(env):  # noqa: F811
    """A file somebody edited by hand into something else: named in the preview, never written."""
    c = env
    assert c.post("/api/vms", json={"name": "web01", "networks": [NET]}).status_code == 201
    f = c.ws / "vms" / "web01.yaml"
    good = f.read_text()
    for bad in ("name: web01\ncores: many\n", "name: other\n", "- a list\n", "{not yaml"):
        f.write_text(bad)
        subprocess.run(["git", "commit", "-qam", "by hand"], cwd=c.ws, check=True)
    f.write_text(good)
    subprocess.run(["git", "commit", "-qam", "repaired"], cwd=c.ws, check=True)
    by_hand = [h["hash"] for h in commits(c, "vms/web01.yaml") if h["subject"] == "by hand"]
    assert len(by_hand) == 4
    said = []
    for h in by_hand:
        p = preview(c, h, "vms/web01.yaml").json()
        assert p["problems"] and p["warnings"] == []
        said.append(p["problems"][0])
        assert restore(c, h, "vms/web01.yaml").status_code == 422
    assert any("cores" in s for s in said) and any("inside it says other" in s for s in said)
    assert f.read_text() == good


def test_a_job_and_the_baseline_come_back_and_a_viewer_only_looks(env):  # noqa: F811
    c = env
    job = {"id": "nightly", "name": "Nightly", "stages": [
        {"name": "check", "steps": [{"name": "all", "action": "drift"}]}]}
    assert c.put("/api/job-defs/nightly", json=job).status_code == 200
    assert c.put("/api/job-defs/nightly", json={**job, "name": "Every night"}).status_code == 200
    first = commits(c, "jobs/nightly.yaml")[-1]["hash"]
    assert preview(c, first, "jobs/nightly.yaml").json()["problems"] == []
    assert restore(c, first, "jobs/nightly.yaml").json()["changed"]
    assert c.get("/api/job-defs/nightly").json()["job"]["name"] == "Nightly"
    assert commits(c, "jobs/nightly.yaml")[0]["subject"] == f"proxer: restore jobs/nightly.yaml as of {first}"
    # a save after it has its own message again
    assert c.put("/api/job-defs/nightly", json={**job, "name": "Later"}).status_code == 200
    assert commits(c, "jobs/nightly.yaml")[0]["subject"] == "proxer: update job nightly"

    base = c.get("/api/baseline").json()["baseline"]
    assert c.put("/api/baseline", json={**base, "exclude": ["web09"]}).status_code == 200
    assert c.put("/api/baseline", json={**base, "exclude": []}).status_code == 200
    with_exclude = commits(c, "baseline.yaml")[1]["hash"]
    p = preview(c, with_exclude, "baseline.yaml").json()
    assert p["kind"] == "baseline" and p["change"] == "modify" and not p["problems"]
    assert restore(c, with_exclude, "baseline.yaml").json()["changed"]
    assert c.get("/api/baseline").json()["baseline"]["exclude"] == ["web09"]
    assert commits(c, "baseline.yaml")[0]["subject"] == f"proxer: restore baseline.yaml as of {with_exclude}"

    c.post("/api/users", json={"name": "bob", "password": "bob-password", "role": "viewer"})
    with TestClient(c.main.app) as bob:
        assert bob.post("/api/auth/login", json={"username": "bob", "password": "bob-password"}).status_code == 200
        assert preview(bob, first, "jobs/nightly.yaml").status_code == 200
        assert restore(bob, first, "jobs/nightly.yaml").status_code == 403
    read = c.post("/api/tokens", json={"name": "dash", "scope": "read"}).json()["token"]
    secrets = c.post("/api/tokens", json={"name": "ci", "scope": "secrets"}).json()["token"]
    with TestClient(c.main.app) as other:
        url, q, body = f"/api/history/{first}/restore", {"path": "jobs/nightly.yaml"}, {"path": "jobs/nightly.yaml"}
        h = {"Authorization": f"Bearer {read}"}
        assert other.get(url, params=q, headers=h).status_code == 200
        assert other.post(url, json=body, headers=h).status_code == 403
        h = {"Authorization": f"Bearer {secrets}"}
        assert other.get(url, params=q, headers=h).status_code == 403
        assert other.post(url, json=body, headers=h).status_code == 403
    assert c.get("/api/job-defs/nightly").json()["job"]["name"] == "Later"


def test_an_account_limited_to_some_machines_reaches_neither(env):  # noqa: F811
    c = env
    assert c.post("/api/vms", json={"name": "web01", "networks": [NET]}).status_code == 201
    assert c.put("/api/vms/web01", json={"name": "web01", "cores": 4, "networks": [NET]}).status_code == 200
    first = commits(c, "vms/web01.yaml")[-1]["hash"]
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    r = c.put("/api/machine-groups/test", json={"name": "Test", "machines": ["web01"], "access": [
        {"subject": "user:olga", "rights": ["read", "run", "delete"]}]})
    assert r.status_code == 200, r.text
    with TestClient(c.main.app) as olga:
        assert olga.post("/api/auth/login", json={"username": "olga", "password": "olga-password"}).status_code == 200
        assert olga.get("/api/vms/web01").status_code == 200
        assert preview(olga, first, "vms/web01.yaml").status_code == 403
        assert restore(olga, first, "vms/web01.yaml").status_code == 403
    assert c.get("/api/vms/web01").json()["vm"]["cores"] == 4


def test_a_host_comes_back(env):  # noqa: F811
    c = env
    host = {"name": "pi", "address": "192.168.1.60"}
    assert c.post("/api/hosts", json=host).status_code == 201
    assert c.put("/api/hosts/pi", json={**host, "tags": ["rack"]}).status_code == 200
    first = commits(c, "hosts/pi.yaml")[-1]["hash"]
    p = preview(c, first, "hosts/pi.yaml").json()
    assert (p["kind"], p["id"], p["change"], p["problems"], p["warnings"]) == ("host", "pi", "modify", [], [])
    r = restore(c, first, "hosts/pi.yaml")
    assert r.status_code == 200 and r.json()["changed"], r.text
    assert c.get("/api/hosts/pi").json()["host"]["tags"] == []
    assert commits(c, "hosts/pi.yaml")[0]["subject"] == f"proxer: restore hosts/pi.yaml as of {first}"


def test_a_job_with_a_field_that_is_gone_is_refused_as_its_save_is(env):  # noqa: F811
    c = env
    job = {"id": "nightly", "name": "Nightly", "stages": [
        {"name": "check", "steps": [{"name": "all", "action": "drift"}]}]}
    assert c.put("/api/job-defs/nightly", json=job).status_code == 200
    f = c.ws / "jobs" / "nightly.yaml"
    good = f.read_text()
    f.write_text(good + "notify:\n  discord: discord/ops\n")  # as a file from before the channels
    subprocess.run(["git", "commit", "-qam", "old form"], cwd=c.ws, check=True)
    f.write_text(good)
    subprocess.run(["git", "commit", "-qam", "new form"], cwd=c.ws, check=True)
    old = commits(c, "jobs/nightly.yaml")[1]["hash"]
    assert "notify.discord is no longer used" in preview(c, old, "jobs/nightly.yaml").json()["problems"][0]
    r = restore(c, old, "jobs/nightly.yaml")
    assert r.status_code == 422 and "notify.discord is no longer used" in r.text and f.read_text() == good


def test_a_stored_secret_input_is_never_deleted_by_a_restore(env):  # noqa: F811
    """The older version names another secret for an input that has a value of its own today. Saving that deletes
    the value, and the history does not have it: the restore stops."""
    c = env
    c.post("/api/secrets", json={"name": "shared/db", "kind": "password", "value": "shared-db-password"})
    vm = {"name": "db01", "networks": [NET],
          "modules": [{"id": "postgresql", "inputs": {"db_password": "vault:shared/db"}}]}
    assert c.post("/api/vms", json=vm).status_code == 201
    with_ref = commits(c, "vms/db01.yaml")[0]["hash"]
    typed = {**vm, "modules": [{"id": "postgresql", "inputs": {"db_password": "typed-in-password"}}]}
    assert c.put("/api/vms/db01", json=typed).status_code == 200
    assert c.main.vault.get("inputs/db01/postgresql/db_password") == "typed-in-password"
    p = preview(c, with_ref, "vms/db01.yaml").json()
    assert len(p["problems"]) == 1 and "would delete that value" in p["problems"][0]
    assert "typed-in-password" not in str(p)
    r = restore(c, with_ref, "vms/db01.yaml")
    assert r.status_code == 409 and "would delete that value" in r.text
    assert c.main.vault.get("inputs/db01/postgresql/db_password") == "typed-in-password"
    # the other way round nothing is lost: the stored value stays, the version without a reference comes back
    assert c.put("/api/vms/db01", json={**typed, "cores": 4}).status_code == 200
    without = commits(c, "vms/db01.yaml")[1]["hash"]
    assert restore(c, without, "vms/db01.yaml").json()["changed"]
    assert c.main.vault.get("inputs/db01/postgresql/db_password") == "typed-in-password"
