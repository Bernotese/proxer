"""What uses what (usage.py, GET /api/usage/{kind}/{id})."""
from __future__ import annotations

from test_access import group, team, vm  # noqa: F401
from test_api import env  # noqa: F401
from test_security import _login


def job(ident: str, *steps: dict) -> dict:
    named = [{"name": f"step {i}", **s} for i, s in enumerate(steps)]
    return {"id": ident, "stages": [{"name": "main", "steps": named}]}


def usage(c, kind: str, ident: str) -> tuple[dict, dict]:
    r = c.get(f"/api/usage/{kind}/{ident}")
    assert r.status_code == 200, r.text
    return tuple({(x["kind"], x["id"]): x for x in r.json()[side]} for side in ("used_by", "uses"))


def save(c, path: str, body: dict) -> None:
    r = c.put(f"/api/{path}", json=body)
    assert r.status_code == 200, r.text


def test_a_shared_module_shows_every_consumer(team):  # noqa: F811
    c, _ = team
    save(c, "baseline", {"enabled": True, "modules": [{"id": "timezone"}], "exclude": ["test02"]})
    save(c, "vms/prod01", vm("prod01", 21, baseline=True, modules=[]))
    save(c, "job-defs/nightly", job("nightly", {"action": "configure", "hosts": {"tags": ["web"]},
                                                "modules": [{"id": "timezone"}]}))
    by, _ = usage(c, "module", "timezone")
    assert set(by) == {("vm", "test01"), ("vm", "test02"), ("vm", "prod01"), ("baseline", "baseline"),
                       ("job", "nightly")}
    assert by["vm", "prod01"]["how"] == ["from the baseline"] and by["vm", "test01"]["how"] == []
    _, uses = usage(c, "module", "compose-app")
    assert uses["module", "docker"] == {"kind": "module", "id": "docker", "how": ["requires it"], "missing": False}


def test_a_machine_lists_the_jobs_that_reach_it_and_follows_changes(team):  # noqa: F811
    c, _ = team
    save(c, "job-defs/nightly", job("nightly", {"action": "configure", "hosts": {"tags": ["web"]}},
                                    {"action": "check", "hosts": {"names": ["test02"]}}))
    save(c, "job-defs/all", job("all", {"action": "updates", "hosts": {"all": True, "exclude": ["test02"]}}))
    save(c, "job-defs/other", job("other", {"action": "backup"}))  # its host scope means nothing
    by, uses = usage(c, "machine", "test01")
    assert {k: v["how"] for k, v in by.items()} == {("job", "all"): ["every machine"], ("job", "nightly"): ["tag web"]}
    assert ("module", "timezone") in uses and not any(u["missing"] for u in uses.values())
    by, _ = usage(c, "machine", "test02")
    assert {k: v["how"] for k, v in by.items()} == {("job", "all"): ["left out"], ("job", "nightly"): []}
    # without the tag the job no longer reaches it; without the machine the job names one that is gone
    save(c, "vms/test01", vm("test01", 11))
    assert ("job", "nightly") not in usage(c, "machine", "test01")[0]
    assert c.delete("/api/vms/test02").status_code == 200
    assert c.get("/api/usage/machine/test02").status_code == 404
    _, uses = usage(c, "job", "nightly")
    assert uses["vm", "test02"]["missing"] and not uses["vm", "prod01"]["missing"]
    c.delete("/api/job-defs/all")
    assert usage(c, "machine", "test01")[0] == {}


def test_unresolved_references_are_marked(team):  # noqa: F811
    c, _ = team
    ws = c.main.store.root
    (ws / "vms/hand.yaml").write_text("name: hand\nimage: gone\nmodules: [{id: nope}, {id: timezone, inputs: "
                                      "{timezone: '${secret:no/such}'}}]\n")
    (ws / "vms/broken.yaml").write_text("name: [broken\n")
    (ws / "jobs/byhand.yaml").write_text(
        "id: byhand\nstages:\n- name: a\n  steps:\n"
        "  - {name: x, action: check, hosts: {names: [broken, ghost]}}\n"
        "  - {name: y, action: image-build, target: gone}\n  - {name: z, action: certificate, target: gone}\n"
        "  - {name: p, action: upgrade, hosts: {all: true}, options: {pilot: ghost}}\n")
    _, uses = usage(c, "machine", "hand")
    assert {k for k, v in uses.items() if v["missing"]} == {("image", "gone"), ("module", "nope"),
                                                            ("secret", "no/such")}
    _, uses = usage(c, "job", "byhand")
    assert {k for k, v in uses.items() if v["missing"]} == {("vm", "ghost"), ("image", "gone"), ("certificate", "gone")}
    assert uses["vm", "ghost"]["how"] == ["pilot"]
    assert not uses["vm", "broken"]["missing"]  # its file does not load, but it is there


def test_secrets_by_name_only(team):  # noqa: F811
    c, olga = team
    c.post("/api/secrets", json={"name": "apps/key", "value": "secret-example-value"})
    save(c, "vms/test01", vm("test01", 11, modules=[{"id": "timezone", "inputs": {"timezone": "${secret:apps/key}"}}]))
    assert usage(c, "machine", "test01")[1]["secret", "apps/key"]["missing"] is False
    # olga has no grant: whether the entry exists stays hidden, the reference in the spec does not
    assert usage(olga, "machine", "test01")[1]["secret", "apps/key"]["missing"] is True
    for who in (c, olga):
        assert "secret-example-value" not in who.get("/api/usage/machine/test01").text


def test_connections_and_certificates(team):  # noqa: F811
    c, _ = team
    from proxer.models import Certificate, Integration

    st = c.main.store
    save(c, "job-defs/reload", job("reload", {"action": "check", "hosts": {"names": ["test01"]}}))
    st.save_certificate(Certificate(id="web", domains=["a.example.com"], dns="dns", deploy="reload"))
    st.save_integration(Integration(id="proxy", type="npm", endpoint="https://npm.example", config={
        "proxy_hosts": [{"domains": ["a.example.com"], "vm": "test01", "forward_port": 80}, {"vm": "ghost"},
                        "broken"]}))
    st.save_integration(Integration(id="dns", type="pihole", endpoint="https://dns.example", config={
        "zone": "example.com", "machines": {"enabled": True, "hosts": {"tags": ["web"]}}}))
    assert ("certificate", "web") in usage(c, "job", "reload")[0]
    by, _ = usage(c, "machine", "test01")
    assert by["integration", "proxy"]["how"] == ["proxy host"] and by["integration", "dns"]["how"] == ["DNS record"]
    assert ("integration", "dns") not in usage(c, "machine", "test02")[0]


def test_what_somebody_may_not_see_is_left_out(team):  # noqa: F811
    c, olga = team
    save(c, "job-defs/web", job("web", {"action": "check", "hosts": {"tags": ["web"]}}))
    save(c, "job-defs/mine", job("mine", {"action": "check", "hosts": {"names": ["test01"]}}))
    group(c, ["test01"], "read")
    by, _ = usage(olga, "machine", "test01")
    assert set(by) == {("job", "mine")}  # "web" also works on prod01
    assert set(usage(olga, "module", "timezone")[0]) == {("vm", "test01"), ("baseline", "baseline")}
    assert set(usage(olga, "job", "mine")[1]) == {("vm", "test01")}
    for path in ("machine/prod01", "machine/nothing", "job/web", "job/nothing", "secret/x"):
        assert olga.get(f"/api/usage/{path}").status_code in (403, 404), path
    assert olga.get("/api/usage/machine/prod01").json() == olga.get("/api/usage/machine/nothing").json()
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    with _login(c, "vera", "vera-password") as vera:
        assert {("job", "web"), ("job", "mine")} == set(usage(vera, "machine", "test01")[0])
