"""DNS records and proxy hosts as steps of jobs: what a step does and leaves alone, one place per name, moving what a
connection holds into a job, the apps' addresses next to them, and who may use a certificate in a step."""
import httpx
import pytest
from fakedns import FakeCloudflare
from fakenpm import FakeNPM
from fastapi.testclient import TestClient
from test_api import env, run  # noqa: F401 - env is a pytest fixture
from test_npm_proxy import _vm, host, make_cert, npm, put_cert
from test_truenas import run_def, text

from proxer import integrations

ZONE = "example.com"


@pytest.fixture
def both(env):  # noqa: F811
    """A logged-in client with a DNS server and a reverse proxy, both fakes: ``c.cf`` and ``c.npm``."""
    env.npm, env.cf = FakeNPM(), FakeCloudflare()
    ways = {True: env.cf.transport(), False: env.npm.transport()}
    integrations.TEST_TRANSPORT = httpx.MockTransport(
        lambda r: ways["cloudflare" in r.url.host].handle_request(r))
    for name, value in (("npm/password", env.npm.password), ("cf/token", env.cf.token)):
        assert env.post("/api/secrets", json={"name": name, "kind": "password", "value": value}).status_code == 200
    yield env
    integrations.TEST_TRANSPORT = None


def dns(**config):
    return {"id": "cf", "type": "cloudflare", "endpoint": "https://api.cloudflare.com/client/v4",
            "credentials": {"secret": "cf/token"}, "config": {"zone": ZONE, **config}}


def put(c, integ, status=200):
    r = c.put(f"/api/integrations/{integ['id']}", json=integ)
    assert r.status_code == status, r.text
    return r.json()


def job_with(c, *steps, job="names", status=200):
    r = c.put(f"/api/job-defs/{job}", json={"id": job, "stages": [{"name": "Names", "steps": [
        {"name": f"s{i}", "action": a, "target": t, "options": o, **more}
        for i, (a, t, o, more) in enumerate(steps)]}]})
    assert r.status_code == status, r.text
    return r.json()


def rec(name, value=None, target="cf", **more):
    return "dns-record", target, {"name": name, **({"value": value} if value else {}), **more}, {}


def machines(hosts=None, **opts):
    return "dns-machines", "cf", opts, {"hosts": hosts or {"all": True}}


def web(*domains, target="npm", **fields):
    return "proxy-host", target, host(*domains, **fields), {}


def records(c):
    return {(r["name"], r["type"], r["content"]) for r in c.cf.records}


def domains(c):
    return sorted(d for h in c.npm.hosts.values() for d in h["domain_names"])


def dns_items(c):
    return {i["name"]: i for i in c.get("/api/integrations/cf").json()["dns"]["items"]}


def proxy_items(c):
    return {i["key"]: i for i in c.get("/api/integrations/npm/proxy").json()["report"]["items"]}


# --- DNS ----------------------------------------------------------------------------------------------------
def test_a_step_makes_its_record_and_nothing_else(both):
    c = both
    _vm(c, "web01", "10.0.0.5")
    put(c, dns(records=[{"name": "old", "value": "10.0.0.1"}]))
    job_with(c, rec("nas", "10.0.0.9", ttl=300), rec("www", "nas.example.com"), rec("web", vm="web01"))
    # a check knows them before the job ran
    want = {d["name"]: (d["type"], d["value"], d["job"]) for d in c.get("/api/integrations/cf").json()["desired"]}
    assert want == {"nas.example.com": ("A", "10.0.0.9", "names"),
                    "www.example.com": ("CNAME", "nas.example.com", "names"),
                    "web.example.com": ("A", "10.0.0.5", "names"), "old.example.com": ("A", "10.0.0.1", None)}
    j = run_def(c, "names")
    assert j["status"] == "succeeded", text(j)
    made = {("nas.example.com", "A", "10.0.0.9"), ("www.example.com", "CNAME", "nas.example.com"),
            ("web.example.com", "A", "10.0.0.5")}
    assert records(c) == made
    # a change in the job moves the record; one that is gone goes with the next apply, not with the job
    job_with(c, rec("nas", "10.0.0.10"), rec("web", vm="web01"))
    assert run_def(c, "names")["status"] == "succeeded"
    assert ("nas.example.com", "A", "10.0.0.10") in records(c) and len(records(c)) == 3
    assert run(c, "dns-check", "cf")["status"] == "succeeded"
    assert dns_items(c)["www.example.com"]["status"] == "delete"
    assert dns_items(c)["nas.example.com"]["job"] == "names"
    run(c, "dns-apply", "cf")
    assert "www.example.com" not in {r[0] for r in records(c)}


def test_a_record_waits_for_the_address_of_its_machine(both):
    c = both
    _vm(c, "web01", "10.0.0.5")
    put(c, dns())
    job_with(c, rec("web", vm="web01"))
    assert run_def(c, "names")["status"] == "succeeded"
    r = c.put("/api/vms/web01", json={"name": "web01"})  # DHCP, and Proxer never saw it
    assert r.status_code == 200, r.text
    j = run_def(c, "names")
    assert j["status"] == "failed" and "no known address" in text(j)
    run(c, "dns-apply", "cf")
    assert records(c) == {("web.example.com", "A", "10.0.0.5")}  # it stays


def test_something_in_the_way_fails_the_step(both):
    c = both
    put(c, dns())
    put(c, npm())
    c.cf.records.append({"id": "x1", "name": "nas.example.com", "type": "A", "content": "10.9.9.9", "ttl": 1,
                         "proxied": False, "comment": None})
    c.npm.add_host(["git.example.com"], "10.9.9.9", 80)
    job_with(c, rec("nas", "10.0.0.9"))
    j = run_def(c, "names")
    assert j["status"] == "failed" and "conflict" in text(j)
    job_with(c, rec("tv", "10.0.0.8"), job="other")  # its log is not about the conflict of another job
    j = run_def(c, "other")
    assert j["status"] == "succeeded" and "nas.example.com" not in text(j) and "1 as wanted after" in text(j)
    job_with(c, web("git.example.com"))
    j = run_def(c, "names")
    assert j["status"] == "failed" and "does not manage" in text(j)
    assert records(c) == {("nas.example.com", "A", "10.9.9.9"), ("tv.example.com", "A", "10.0.0.8")}


def test_the_rule_for_machines(both):
    c = both
    _vm(c, "web01", "10.0.0.5")
    _vm(c, "db01", "10.0.0.6")
    put(c, dns())
    job_with(c, machines({"names": ["web01"]}, pattern="{name}.lan.{zone}"))
    j = run_def(c, "names")
    assert j["status"] == "succeeded", text(j)
    assert records(c) == {("web01.lan.example.com", "A", "10.0.0.5")}
    used = c.get("/api/usage/machine/web01").json()["used_by"]
    assert {"kind": "job", "id": "names", "how": ["DNS record"], "missing": False} in used
    # one rule per connection, whichever place has it
    both_ = job_with(c, machines(), job="more", status=422)
    assert "are in the job names already" in both_["detail"]
    assert "are in the job names already" in put(c, dns(machines={"enabled": True}), 422)["detail"]
    assert "pick the hosts" in job_with(c, machines({"all": False}), status=422)["detail"]


@pytest.mark.parametrize("step", [
    rec("nas"), rec("nas", "10.0.0.9", vm="web01"), rec("", "10.0.0.9"), rec("nas", "10.0.0.999"),
    rec("nas", vm="web01", type="A"), rec("nas", "10.0.0.9", type="AAAA"), rec("nas", "${ip}"),
    rec("nas", "10.0.0.9", target=None), machines(pattern="x.{zone}"), web("a.example.com", target=None),
    web("not a domain"), web("a.example.com", forward_host="${ip}"), rec("nas", "10.0.0.9", target="npm"),
    web("a.example.com", target="cf")])
def test_steps_that_are_refused(both, step):
    put(both, dns())
    put(both, npm())
    job_with(both, step, status=422)


def test_a_name_is_described_once(both):
    c = both
    put(c, dns(records=[{"name": "old", "value": "10.0.0.1"}]))
    put(c, npm(hosts=[host("old.example.com")]))
    job_with(c, rec("nas", "10.0.0.9"), rec("nas", "fd00::9"), web("git.example.com", "code.example.com"))
    for step, where in ((rec("old.example.com", "10.0.0.2"), "the connection cf"),
                        (rec("nas", "10.0.0.2"), "the job names"),
                        (rec("nas", "x.example.com"), "the job names"), (web("old.example.com"), "the connection npm"),
                        (web("a.example.com", "code.example.com"), "the job names")):
        assert where in job_with(c, step, job="more", status=422)["detail"]
    assert "the step s0" in job_with(c, rec("x", "10.0.0.2"), rec("x", "10.0.0.3"), job="more", status=422)["detail"]
    assert "the job names" in put(c, dns(records=[{"name": "nas", "value": "10.0.0.1"}]), 422)["detail"]
    assert "the job names" in put(c, npm(hosts=[host("git.example.com")]), 422)["detail"]
    assert c.delete("/api/integrations/cf").status_code == 409


# --- the proxy ----------------------------------------------------------------------------------------------
def test_a_step_makes_its_proxy_host_and_nothing_else(both):
    c = both
    _vm(c, "web01", "10.0.0.5")
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    put(c, npm(hosts=[host("old.example.com"), host("broken.example.com", vm="gone")]))
    nginx = "set $x ${host};"  # not a param
    job_with(c, web("web.example.com", vm="web01", certificate="certs/web", ssl_forced=True, advanced_config=nginx))
    j = run_def(c, "names")
    assert j["status"] == "succeeded", text(j)  # the broken host of the connection is not this job's
    assert "broken.example.com" not in text(j) and "old.example.com" not in text(j)
    assert domains(c) == ["web.example.com"]
    made = next(iter(c.npm.hosts.values()))
    assert (made["forward_host"], made["advanced_config"]) == ("10.0.0.5", nginx) and made["certificate_id"]
    assert proxy_items(c)["web.example.com"]["job"] == "names"
    assert proxy_items(c)["old.example.com"]["status"] == "create"
    assert {"kind": "job", "id": "names", "generate": False} in c.get("/api/secrets/usage").json()["certs/web"]
    # the job goes: the check says what an apply removes
    assert c.delete("/api/job-defs/names").status_code == 200
    run(c, "proxy-check", "npm")
    assert proxy_items(c)["web.example.com"]["status"] == "delete"
    run(c, "proxy-apply", "npm")
    assert domains(c) == ["old.example.com"]


def test_nothing_is_removed_while_a_job_does_not_load(both):
    c = both
    put(c, dns())
    put(c, npm())
    job_with(c, rec("nas", "10.0.0.9"), web("git.example.com"))
    assert run_def(c, "names")["status"] == "succeeded"
    (c.ws / "jobs" / "names.yaml").write_text("stages: [")
    for act, conn in (("dns-apply", "cf"), ("proxy-apply", "npm")):
        assert "does not load" in text(run(c, act, conn))
    assert records(c) and domains(c) == ["git.example.com"]


def test_who_may_use_a_certificate_in_a_step(both):
    c = both
    pem, key = make_cert()
    put_cert(c, "certs/web", pem, key)
    put(c, npm())
    assert "no certificate named" in job_with(c, web("a.example.com", certificate="certs/no"), status=422)["detail"]
    assert "not a certificate" in job_with(c, web("a.example.com", certificate="npm/password"), status=422)["detail"]
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    with TestClient(c.main.app) as alice:
        login = {"username": "alice", "password": "alice-password"}
        assert alice.post("/api/auth/login", json=login).status_code == 200
        job_with(alice, web("a.example.com", certificate="certs/web"), status=403)
        body = host("a.example.com", certificate="certs/web")
        assert alice.post("/api/integrations/npm/proxy/hosts", json=body).status_code == 403
        # one the job uses already stays, but not on another connection, and the proxy may not become another one
        job_with(c, web("a.example.com", certificate="certs/web"))
        job_with(alice, web("a.example.com", certificate="certs/web", forward_port=81))
        put(c, npm("other"))
        job_with(alice, web("a.example.com", certificate="certs/web", target="other"), status=403)
        moved = npm(endpoint="http://evil.example:81")
        r = alice.put("/api/integrations/npm", json=moved)
        assert r.status_code == 403, r.text


# --- pages and old connections ------------------------------------------------------------------------------
def options(c, job):
    return [(s["action"], s["options"]) for st in c.get(f"/api/job-defs/{job}").json()["job"]["stages"]
            for s in st["steps"]]


def test_the_pages_write_into_jobs(both):
    c = both
    put(c, dns())
    put(c, npm())
    r = c.post("/api/integrations/cf/dns/records", json={"name": "nas", "value": "10.0.0.9"})
    assert r.status_code == 200 and r.json()["desired"][0]["job"] == "dns-records", r.text
    assert c.post("/api/integrations/cf/dns/records", json={"name": "nas", "value": "10.0.0.9"}).status_code == 422
    assert c.post("/api/integrations/npm/dns/records", json={"name": "nas", "value": "10.0.0.9"}).status_code == 422
    assert c.post("/api/integrations/cf/dns/machines", json={"hosts": {"tags": ["web"]}, "ttl": 60}).status_code == 200
    r = c.post("/api/integrations/npm/proxy/hosts", json=host("git.example.com"))
    assert r.status_code == 200 and r.json()["desired"][0]["job"] == "proxy-hosts", r.text
    assert options(c, "dns-records") == [("dns-record", {"name": "nas", "value": "10.0.0.9"}),
                                         ("dns-machines", {"ttl": 60})]
    assert options(c, "proxy-hosts")[0][1] == host("git.example.com")
    # a job that does not load is not written over
    (c.ws / "jobs" / "dns-records.yaml").write_text("stages: [")
    assert c.post("/api/integrations/cf/dns/records", json={"name": "b", "value": "10.0.0.9"}).status_code == 409


def test_a_connection_moves_into_a_job(both):
    c = both
    _vm(c, "web01", "10.0.0.5")
    put(c, dns(records=[{"name": "nas", "value": "10.0.0.9", "ttl": 300}, {"name": "www", "type": "CNAME",
                                                                          "value": "nas.example.com"}],
               machines={"enabled": True, "hosts": {"names": ["web01"]}, "pattern": "{name}.lan"}))
    put(c, npm(hosts=[host("git.example.com", websockets=True), host("old.example.com", enabled=False)]))
    for act, conn in (("dns-apply", "cf"), ("proxy-apply", "npm")):
        assert run(c, act, conn)["status"] == "succeeded"
    before = records(c), domains(c)
    r = c.post("/api/integrations/cf/dns/to-job")
    assert r.status_code == 200 and r.json()["moved"] == 3 and r.json()["job"] == "dns-records", r.text
    r = c.post("/api/integrations/npm/proxy/to-job")
    assert r.status_code == 200 and r.json()["moved"] == 2, r.text
    cfg = c.get("/api/integrations/cf").json()["config"]
    assert not cfg.get("records") and not (cfg.get("machines") or {}).get("enabled")
    assert options(c, "dns-records") == [("dns-machines", {"pattern": "{name}.lan"}),
                                         ("dns-record", {"name": "nas", "value": "10.0.0.9", "ttl": 300}),
                                         ("dns-record", {"name": "www", "value": "nas.example.com"})]
    n = len(c.npm.bodies)
    for act, conn in (("dns-apply", "cf"), ("proxy-apply", "npm")):
        assert run(c, act, conn)["status"] == "succeeded"
    assert (records(c), domains(c)) == before and all(b[0] == "GET" or "tokens" in b[1] for b in c.npm.bodies[n:])
    assert {i["status"] for i in dns_items(c).values()} == {"ok"}
    for job in ("dns-records", "proxy-hosts"):
        assert run_def(c, job)["status"] == "succeeded"
    assert c.post("/api/integrations/cf/dns/to-job").status_code == 409
    assert c.post("/api/integrations/npm/proxy/to-job").status_code == 409


def test_a_move_that_cannot_be_written_loses_nothing(both, monkeypatch):
    c = both
    put(c, dns(records=[{"name": "nas", "value": "10.0.0.9"}]))
    put(c, npm(hosts=[host("git.example.com")]))

    def full(*a, **k):
        raise OSError("no space left")

    for broken in ("save_jobdef", "save_integration"):
        with monkeypatch.context() as m:
            m.setattr(c.main.store, broken, full)
            assert c.post("/api/integrations/cf/dns/to-job").status_code == 500
            assert c.post("/api/integrations/npm/proxy/to-job").status_code == 500
        assert len(c.get("/api/integrations/cf").json()["config"]["records"]) == 1
        assert len(c.get("/api/integrations/npm").json()["config"]["proxy_hosts"]) == 1
        assert c.get("/api/job-defs/dns-records").status_code == c.get("/api/job-defs/proxy-hosts").status_code == 404


def test_an_import_changes_an_entry_where_it_stands(both):
    c = both
    put(c, npm(hosts=[host("a.example.com")]))
    job_with(c, web("b.example.com"))
    ids = [c.npm.add_host([d], "10.0.0.77", 80)["id"] for d in ("a.example.com", "b.example.com", "c.example.com")]
    got = {h["key"]: (h["action"], h["job"]) for h in c.get("/api/integrations/npm/proxy/import").json()["hosts"]}
    assert got == {"a.example.com": ("update", None), "b.example.com": ("update", "names"),
                   "c.example.com": ("add", "proxy-hosts")}
    r = c.post("/api/integrations/npm/proxy/import", json={"host_ids": ids, "confirm": True})
    assert r.status_code == 200, r.text
    assert c.get("/api/integrations/npm").json()["config"]["proxy_hosts"][0]["forward_host"] == "10.0.0.77"
    assert options(c, "names")[0][1]["forward_host"] == options(c, "proxy-hosts")[0][1]["forward_host"] == "10.0.0.77"
    assert run(c, "proxy-check", "npm")["status"] == "succeeded"
    assert {(i["status"], i["owned"]) for i in proxy_items(c).values()} == {("ok", True)}


# --- a step takes nothing from another one ------------------------------------------------------------------
def hosts(c):
    return sorted(",".join(sorted(h["domain_names"])) for h in c.npm.hosts.values())


def test_a_step_leaves_another_type_of_its_name_alone(both):
    c = both
    put(c, dns())
    c.cf.records.append({"id": "x1", "name": "nas.example.com", "type": "AAAA", "content": "fd00::1", "ttl": 1,
                         "proxied": False, "comment": None})
    job_with(c, rec("nas", "fd00::9"), job="six")
    job_with(c, rec("nas", "10.0.0.9"))
    j = run_def(c, "names")  # the conflict is about the other step's record
    assert j["status"] == "succeeded", text(j)
    assert run_def(c, "six")["status"] == "failed"
    assert records(c) == {("nas.example.com", "A", "10.0.0.9"), ("nas.example.com", "AAAA", "fd00::1")}


def test_a_step_removes_only_what_a_cname_cannot_stand_next_to(both):
    c = both
    put(c, dns())
    job_with(c, rec("nas", "10.0.0.9"))
    run_def(c, "names")
    job_with(c, rec("nas", "fd00::9"))
    assert run_def(c, "names")["status"] == "succeeded"
    assert {r[1] for r in records(c)} == {"A", "AAAA"}  # the old one waits for an apply
    job_with(c, rec("nas", "files.example.com"))
    assert run_def(c, "names")["status"] == "succeeded"
    assert records(c) == {("nas.example.com", "CNAME", "files.example.com")}


def test_hosts_that_are_split_or_merged_need_an_apply(both):
    c = both
    put(c, npm())
    job_with(c, web("a.example.com", "b.example.com"))
    assert run_def(c, "names")["status"] == "succeeded"
    job_with(c, web("b.example.com"), job="more", status=422)
    job_with(c, web("a.example.com"))
    job_with(c, web("b.example.com"), job="more")
    for job in ("names", "more"):
        j = run_def(c, job)
        assert j["status"] == "failed" and "run Apply" in text(j)
        assert hosts(c) == ["a.example.com,b.example.com"]
    assert run(c, "proxy-apply", "npm")["status"] == "succeeded"
    assert hosts(c) == ["a.example.com", "b.example.com"]
    assert run_def(c, "names")["status"] == run_def(c, "more")["status"] == "succeeded"
    c.delete("/api/job-defs/more")
    job_with(c, web("a.example.com", "b.example.com"))
    j = run_def(c, "names")
    assert j["status"] == "failed" and "b.example.com is still on another host" in text(j)
    assert hosts(c) == ["a.example.com", "b.example.com"]
    # a domain nobody else wants just goes
    run(c, "proxy-apply", "npm")
    job_with(c, web("a.example.com"))
    assert run_def(c, "names")["status"] == "succeeded" and hosts(c) == ["a.example.com"]


def test_a_host_keeps_its_domains_while_a_job_does_not_load(both):
    c = both
    put(c, npm())
    job_with(c, web("a.example.com", "b.example.com"), job="broken")
    assert run_def(c, "broken")["status"] == "succeeded"
    (c.ws / "jobs" / "broken.yaml").write_text("id: [")
    job_with(c, web("a.example.com"))
    assert run_def(c, "names")["status"] == "failed"
    run(c, "proxy-apply", "npm")
    assert hosts(c) == ["a.example.com,b.example.com"]


def test_a_step_that_lost_its_name_fails(both):
    """Files can be written by hand: the first job wins, and the other one must not claim that it did its part."""
    c = both
    put(c, dns())
    put(c, npm())
    job_with(c, rec("nas", "10.0.0.1"), web("a.example.com"), job="aaa")
    text_ = (c.ws / "jobs" / "aaa.yaml").read_text()
    for name, old, new in (("bbb", "10.0.0.1", "10.0.0.2"), ("ccc", "forward_port: ", "forward_port: 1")):
        (c.ws / "jobs" / f"{name}.yaml").write_text(text_.replace("id: aaa", f"id: {name}").replace(old, new))
    assert "already" in text(j := run_def(c, "bbb")) and j["status"] == "failed"
    assert "another job" in text(j := run_def(c, "ccc")) and j["status"] == "failed"


def test_one_step_is_changed_and_the_rest_stays(both):
    c = both
    put(c, dns())
    job_with(c, rec("nas", "10.0.0.9"), rec("tv", "10.0.0.8"))
    first, second = c.get("/api/job-defs/names").json()["job"]["stages"][0]["steps"]

    def change(step, opts, status=200):
        r = c.post("/api/job-defs/names/step", json={"step": step, "options": opts})
        assert r.status_code == status, r.text
        return r.json()

    change(first, {"name": "nas", "value": "10.0.0.10"})
    change(first, {"name": "nas", "value": "10.0.0.11"}, 409)  # another tab was faster
    change(second, {"name": "nas", "value": "10.0.0.8"}, 422)
    now = options(c, "names")
    assert [o for _, o in now] == [{"name": "nas", "value": "10.0.0.10"}, {"name": "tv", "value": "10.0.0.8"}]
    change({**second, "action": "configure", "options": {}, "target": None}, None, 422)
    change(second, None)
    left = c.get("/api/job-defs/names").json()["job"]["stages"][0]["steps"][0]
    assert change(left, None) == {"job": None}
    assert c.get("/api/job-defs/names").status_code == 404


def test_a_failed_write_puts_back_what_it_can(both, monkeypatch):
    from proxer.engine.declared import save_all
    from proxer.models import JobDef

    store = both.main.store
    job_with(both, ("plan", None, {}, {}), job="old")
    real, calls = store.save_jobdef, []

    def full(jd, **k):
        calls.append(jd.id)
        if calls.count("old") > 1:
            raise OSError("disk full")
        return real(jd, **k)

    monkeypatch.setattr(store, "save_jobdef", full)
    monkeypatch.setattr(store, "save_integration", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    new = JobDef(id="fresh", name="x", stages=[{"name": "s", "steps": [{"name": "p", "action": "plan"}]}])
    with pytest.raises(OSError):
        save_all(store, [store.get_jobdef("old"), new], object(), "t")
    assert store.get_jobdef("fresh") is None
