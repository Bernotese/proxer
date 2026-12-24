"""What runs where (whatruns.py, GET /api/what-runs)."""
from __future__ import annotations

from test_access import group, team, vm  # noqa: F401
from test_api import env  # noqa: F401

from proxer.whatruns import WhatRuns


def save(c, path: str, body: dict) -> None:
    r = c.put(f"/api/{path}", json=body)
    assert r.status_code == 200, r.text


def connection(c, ident: str, kind: str, config: dict) -> None:
    c.post("/api/secrets", json={"name": f"conn/{ident}", "value": "example-value", "kind": "password"})
    save(c, f"integrations/{ident}", {"id": ident, "name": ident.upper(), "type": kind, "config": config,
                                      "endpoint": "https://192.0.2.1",
                                      "credentials": {"secret": f"conn/{ident}", "username": "proxer"}})


def job(c, ident: str, *steps: dict, **more) -> None:
    named = [{"name": f"step {i}", **s} for i, s in enumerate(steps)]
    save(c, f"job-defs/{ident}", {"id": ident, "name": ident.title(), "stages": [{"name": "main", "steps": named}],
                                  **more})


def runs(c) -> tuple[dict, dict]:
    r = c.get("/api/what-runs")
    assert r.status_code == 200, r.text
    return {m["name"]: m for m in r.json()["machines"]}, r.json()


def lab(c) -> None:
    connection(c, "dns", "pihole", {"zone": "lab.example", "records": [
        {"name": "old", "type": "A", "value": "10.0.0.12"}, {"name": "printer", "type": "A", "value": "10.0.0.99"}]})
    connection(c, "npm", "npm", {"proxy_hosts": [
        {"domains": ["old.lab.example"], "forward_host": "10.0.0.12", "forward_port": 80}]})
    connection(c, "nas", "truenas", {"datasets": [{"name": "tank/plain"}], "smb": [
        {"name": "Media", "path": "/mnt/tank/media"}]})
    job(c, "names", {"action": "dns-record", "target": "dns", "options": {"name": "www", "vm": "test01"}},
        {"action": "dns-record", "target": "dns", "options": {"name": "alias", "value": "www.lab.example"}},
        {"action": "dns-machines", "target": "dns", "hosts": {"names": ["prod01"]}, "options": {}},
        {"action": "proxy-host", "target": "npm",
         "options": {"domains": ["www.lab.example"], "vm": "test01", "forward_port": 8080}},
        {"action": "nas-share", "target": "nas", "options": {
            "path": "/mnt/tank/media", "nfs": {"machines": ["test01"], "clients": ["10.0.0.12", "10.0.0.77"]}}})


def test_every_entry_stands_at_its_machine_with_where_it_comes_from(team):  # noqa: F811
    c, _ = team
    lab(c)
    m, whole = runs(c)
    by_job = {"kind": "job", "id": "names", "name": "Names"}
    assert {(d["name"], d["by"]["kind"]) for d in m["test01"]["dns"]} == {
        ("www.lab.example", "job"), ("alias.lab.example", "job")}
    assert m["test01"]["dns"][0]["by"] == by_job
    assert [d["name"] for d in m["prod01"]["dns"]] == ["prod01.lab.example"]
    # an entry of the connection is found by the address of the machine
    assert m["test02"]["dns"][0]["by"] == {"kind": "connection", "id": "dns", "name": "DNS"}
    assert m["test02"]["proxy"][0]["domains"] == ["old.lab.example"]
    assert m["test01"]["proxy"] == [{"domains": ["www.lab.example"], "target": "10.0.0.11:8080",
                                     "connection": "npm", "by": by_job}]
    assert m["test01"]["nas"][0]["path"] == m["test02"]["nas"][0]["path"] == "/mnt/tank/media"
    assert m["prod01"]["nas"] == []
    assert [d["name"] for d in whole["elsewhere"]["dns"]] == ["printer.lab.example"]
    assert {(e["path"], e["kind"], tuple(e["open_to"])) for e in whole["elsewhere"]["nas"]} == {
        ("/mnt/tank/media", "nfs", ("10.0.0.77",)), ("/mnt/tank/media", "smb", ()), ("/mnt/tank/plain", "folder", ())}


def test_modules_and_jobs(team):  # noqa: F811
    c, _ = team
    save(c, "baseline", {"enabled": True, "modules": [{"id": "qemu-guest-agent"}]})
    save(c, "vms/test02", vm("test02", 12, baseline=True))
    job(c, "nightly", {"action": "configure", "hosts": {"tags": ["web"]}, "modules": [{"id": "docker"}]},
        {"action": "vm-backup", "hosts": {"names": ["test01"]}}, triggers={"schedules": ["0 3 * * *"]})
    job(c, "look", {"action": "check", "hosts": {"names": ["test02"]}, "modules": [{"id": "docker"}]})
    m, _ = runs(c)
    assert {(x["id"], x["by"]["kind"]) for x in m["test02"]["modules"]} == {
        ("timezone", "machine"), ("qemu-guest-agent", "baseline")}  # a check brings nothing
    assert {(x["id"], x["by"]["id"]) for x in m["test01"]["modules"]} == {("timezone", ""), ("docker", "nightly")}
    assert m["test01"]["jobs"] == [{"id": "nightly", "name": "Nightly", "actions": ["configure", "vm-backup"],
                                    "enabled": True, "schedules": ["0 3 * * *"]}]
    assert m["prod01"]["jobs"][0]["actions"] == ["configure"]


def test_a_connection_that_does_not_load_is_named(team):  # noqa: F811
    c, _ = team
    lab(c)
    path = c.main.store.root / "integrations" / "dns.yaml"
    path.write_text(path.read_text().replace("zone: lab.example", "zone: 'not a zone'"))
    m, whole = runs(c)
    assert [u["id"] for u in whole["unread"]] == ["dns"] and m["test01"]["proxy"]
    path.write_text("id: dns\nname: DNS\n")  # the file itself is broken
    assert [u["id"] for u in runs(c)[1]["unread"]] == ["dns"]


def test_one_name_with_two_addresses(team):  # noqa: F811
    c, _ = team
    connection(c, "dns", "pihole", {"zone": "lab.example", "records": [
        {"name": "web", "type": "A", "value": "10.0.0.11"}, {"name": "web", "type": "AAAA", "value": "2001:db8::99"},
        {"name": "alias", "type": "CNAME", "value": "web.lab.example"}]})
    m, whole = runs(c)
    assert [(d["name"], d["type"]) for d in m["test01"]["dns"]] == [
        ("web.lab.example", "A"), ("alias.lab.example", "CNAME")]
    assert [d["type"] for d in whole["elsewhere"]["dns"]] == ["AAAA"]


def test_one_machine(team):  # noqa: F811
    c, olga = team
    lab(c)
    group(c, ["test01"], "read")
    r = c.get("/api/what-runs?machine=test02").json()
    assert [x["name"] for x in r["machines"]] == ["test02"] and r["elsewhere"] == {"dns": [], "proxy": [], "nas": []}
    assert c.get("/api/what-runs?machine=nope").status_code == 404
    assert olga.get("/api/what-runs?machine=test02").status_code == 404


def test_names_and_addresses_of_others_are_cut(team):  # noqa: F811
    c, _ = team
    what = WhatRuns(c.main.store)
    row = what.rows["test01"]
    by = {"kind": "app", "id": "secret-app", "name": "Secret"}
    row["modules"] = [{"id": "postgresql-database@secret-app", "name": "Database", "by": by}]
    row["dns"] = [{"name": "a.lab.example", "type": "A", "value": v, "by": by} for v in ("10.0.0.11", "10.0.0.12")]
    got = what.report(lambda n: n == "test01", lambda j: False, True)["machines"][0]
    assert got["modules"][0]["id"] == "postgresql-database" and "secret" not in str(got).lower()
    assert [d["value"] for d in got["dns"]] == ["10.0.0.11", ""]


def test_a_limited_account_sees_its_machines_and_nothing_about_others(team):  # noqa: F811
    c, olga = team
    lab(c)
    job(c, "mine", {"action": "configure", "hosts": {"names": ["test01"]}})
    job(c, "all", {"action": "configure", "hosts": {"all": True}})
    group(c, ["test01"], "read")
    m, whole = runs(olga)
    assert list(m) == ["test01"] and whole["elsewhere"] == {"dns": [], "proxy": [], "nas": []}
    assert [j["id"] for j in m["test01"]["jobs"]] == ["mine"]
    assert m["test01"]["dns"][0]["by"] == {"kind": "job", "id": "", "name": ""}
    text = olga.get("/api/what-runs").text
    assert "10.0.0.77" not in text and "names" not in text.lower().replace('"name', "") and "npm" not in text
