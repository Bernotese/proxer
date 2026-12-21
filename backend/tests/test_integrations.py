"""Integrations: the connection model, store and API, the provider contract (open_provider,
txt_provider), and DNS records for VMs: desired state, diff, ownership, check and apply runs."""
import json

import httpx
import pytest
import yaml
from fakedns import FakePihole, FakeTechnitium
from fastapi.testclient import TestClient
from test_api import env, git, run  # noqa: F401 - env is a pytest fixture

from proxer import integrations
from proxer.engine.dns import Wanted, desired_records, diff, vm_names
from proxer.integrations import IntegrationError, Record, capabilities_of, open_provider, txt_provider
from proxer.integrations.dns import DnsConfig
from proxer.models import VM, Integration, JobDef

ZONE = "lab.example"
TOKEN = "tok-secret-1"


def tech(cid="lab-dns", **config):
    return {"id": cid, "name": "Lab DNS", "type": "technitium", "endpoint": "http://dns.lab.example:5380",
            "credentials": {"secret": "dns/technitium"}, "config": {"zone": ZONE, **config}}


@pytest.fixture
def dns(env):  # noqa: F811
    """A logged-in client with a fake Technitium behind every connection and its token in the vault."""
    fake = FakeTechnitium(token=TOKEN)
    integrations.TEST_TRANSPORT = fake.transport()
    r = env.post("/api/secrets", json={"name": "dns/technitium", "kind": "token", "value": TOKEN})
    assert r.status_code == 200, r.text
    env.fake = fake
    yield env
    integrations.TEST_TRANSPORT = None


def records(fake, zone=ZONE):
    return sorted((r["name"], r["type"], next(iter(r["rData"].values()))) for r in fake.zones[zone])


def items(c, cid="lab-dns"):
    return {(i["name"], i["type"]): i for i in c.get(f"/api/integrations/{cid}").json()["dns"]["items"]}


# --- model, store, API --------------------------------------------------------------------------------
def test_crud_commit_and_types(dns):
    c = dns
    types = {t["type"]: t for t in c.get("/api/integrations/types").json()}
    assert set(types) >= {"pihole", "adguard", "technitium", "unifi", "cloudflare"}
    assert types["technitium"]["capabilities"] == ["dns", "txt"] and "9.0" in types["technitium"]["products"]
    assert types["cloudflare"]["config_schema"]["properties"]["zone_id"]
    assert c.get("/api/schema/integration").json()["properties"]["endpoint"]

    assert c.get("/api/integrations").json() == {"integrations": [], "broken": {}}
    r = c.put("/api/integrations/lab-dns?create=true", json=tech())
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["capabilities"] == ["dns", "txt"] and out["label"] == "Technitium DNS Server"
    assert out["config"]["machines"] == {"enabled": False, "hosts": {"all": True, "names": [], "tags": [],
                                                                    "exclude": []}, "pattern": "{name}.{zone}"}
    assert c.put("/api/integrations/lab-dns?create=true", json=tech()).status_code == 409
    text = (c.ws / "integrations" / "lab-dns.yaml").read_text()
    assert "dns/technitium" in text and TOKEN not in text
    assert "add connection lab-dns" in git(c.ws, "log", "--oneline", "-3")
    listed = c.get("/api/integrations").json()["integrations"]
    assert [(i["id"], i["type"], i["enabled"]) for i in listed] == [("lab-dns", "technitium", True)]
    # validation: by the model and by the provider
    assert c.put("/api/integrations/lab-dns", json={**tech(), "endpoint": "ftp://x"}).status_code == 422
    assert c.put("/api/integrations/lab-dns", json={**tech(), "type": "bind"}).status_code == 422
    assert c.put("/api/integrations/lab-dns", json=tech(zone="")).status_code == 422
    assert c.put("/api/integrations/other", json=tech()).status_code == 422
    r = c.put("/api/integrations/lab-dns", json={**tech(), "credentials": {"secret": "dns/none"}})
    assert r.status_code == 422 and "dns/none" in r.json()["detail"]
    # where the secret is used
    assert {"kind": "integration", "id": "lab-dns", "generate": False} in \
        c.get("/api/secrets/usage").json()["dns/technitium"]
    # a broken file is listed, not fatal
    (c.ws / "integrations" / "bad.yaml").write_text("type: [")
    assert list(c.get("/api/integrations").json()["broken"]) == ["integrations/bad.yaml"]
    (c.ws / "integrations" / "bad.yaml").unlink()
    assert c.delete("/api/integrations/lab-dns").json()["ok"] is True
    assert c.delete("/api/integrations/lab-dns").status_code == 404
    assert c.get("/api/integrations/lab-dns").status_code == 404


def test_connection_test_endpoint(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech())
    r = c.post("/api/integrations/lab-dns/test").json()
    assert r["ok"] is True and r["message"] == "Technitium DNS Server 15.6 reachable, zone lab.example found"
    assert c.get("/api/integrations").json()["integrations"][0]["status"]["ok"] is True
    # a draft is tested without saving it
    c.post("/api/secrets", json={"name": "dns/wrong", "kind": "token", "value": "nope-nope"})
    r = c.post("/api/integrations/lab-dns/test", json={**tech(), "credentials": {"secret": "dns/wrong"}}).json()
    assert r["ok"] is False and r["kind"] == "auth" and "refused" in r["message"] and "nope-nope" not in r["message"]
    assert yaml.safe_load((c.ws / "integrations" / "lab-dns.yaml").read_text())["credentials"]["secret"] \
        == "dns/technitium"
    # TLS problems come back as a readable message, not as a 500
    c.fake.raise_error = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")
    r = c.post("/api/integrations/lab-dns/test").json()
    assert r["ok"] is False and r["kind"] == "tls" and "switch verification off" in r["message"]
    assert c.get("/api/integrations").json()["integrations"][0]["status"]["ok"] is False
    assert c.post("/api/integrations/nope/test").status_code == 404
    # the secret read is audited
    audit = c.get("/api/secrets/audit?name=dns/technitium").json()
    assert any(a["action"] == "read" for a in audit)


def _pem(seed: bytes) -> str:
    """Synthetic PEM text (not a real certificate; the rules only compare what the blocks hold)."""
    import base64
    import textwrap

    body = base64.b64encode(seed * 40).decode()
    return "-----BEGIN CERTIFICATE-----\n" + "\n".join(textwrap.wrap(body, 64)) + "\n-----END CERTIFICATE-----\n"


def test_tls_rules_compare_what_is_trusted():
    from proxer.integrations.http import same_target, tls_rules

    def conn(**over):
        return Integration(**{**tech(), "endpoint": "https://dns.lab.example", **over})

    a, b = _pem(b"ca-one"), _pem(b"ca-two")
    base = conn(tls={"ca": a})
    rewrapped = "# lab CA\r\n" + a.replace("\n", "\r\n").replace("\r\n", "\r\n  ", 3) + "\r\n"
    assert same_target(conn(tls={"ca": rewrapped}, name="Other name", enabled=False), base)
    assert same_target(conn(tls={"ca": a, "verify": False}), base)  # with a CA, `verify` decides nothing
    assert same_target(conn(tls={"ca": a + b}), conn(tls={"ca": b + a}))
    assert same_target(conn(tls={"ca": a}, endpoint="https://dns.lab.example/"), base)
    for other in (conn(tls={"ca": b}), conn(tls={"ca": a + b}), conn(), conn(tls={"verify": False}),
                  conn(tls={"ca": a}, endpoint="https://dns2.lab.example"), conn(tls={"ca": a}, type="pihole")):
        assert not same_target(other, base), other
    assert not same_target(conn(), conn(tls={"verify": False})) and not same_target(base, None)
    # without TLS the options decide nothing
    assert same_target(Integration(**tech(), tls={"verify": False}), Integration(**tech()))
    assert tls_rules(Integration(**tech(), tls={"ca": a})) == ("plain",)
    # text that is no readable PEM never counts as the same after an edit
    broken = "-----BEGIN CERTIFICATE-----\n!!\n-----END CERTIFICATE-----"
    assert not same_target(conn(tls={"ca": broken}), conn(tls={"ca": broken.replace("!!", "??")}))


def test_tls_changes_need_the_rights_to_the_secret(dns):
    c = dns
    a, b = _pem(b"ca-one"), _pem(b"ca-two")

    def conn(**over):
        return {**tech(), "endpoint": "https://dns.lab.example", **over}

    path = c.ws / "integrations" / "lab-dns.yaml"
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    with TestClient(c.main.app) as alice:
        assert alice.post("/api/auth/login", json={"username": "alice", "password": "alice-password"}
                          ).status_code == 200
        for stored in (conn(), conn(tls={"ca": a}), conn(tls={"verify": False})):
            assert c.put("/api/integrations/lab-dns", json=stored).status_code == 200
            before = path.read_text()
            changes = [{"tls": {"verify": not stored.get("tls", {}).get("verify", True)}}, {"tls": {"ca": b}},
                       {"tls": {"ca": a + b}}]
            for change in changes:
                if Integration(**conn(**change)).tls == Integration(**stored).tls:
                    continue
                # no read access to the secret: the TLS rules stay as they are, with or without a new name
                for extra in ({}, {"name": "renamed"}):
                    r = alice.put("/api/integrations/lab-dns", json=conn(**change, **extra))
                    assert r.status_code == 403 and "secret references" in r.json()["detail"], (stored, change)
                    assert path.read_text() == before
            # a new display name alone, or the same CA written differently, stays allowed
            assert alice.put("/api/integrations/lab-dns", json={**stored, "name": "renamed"}).status_code == 200
            assert yaml.safe_load(path.read_text())["name"] == "renamed"
            if "ca" in stored.get("tls", {}):
                same = {**stored, "tls": {"ca": a.replace("\n", "\r\n")}}
                assert alice.put("/api/integrations/lab-dns", json=same).status_code == 200
        # with read access she may change them
        c.put("/api/secret-envs/default", json={"name": "General", "access": [{"subject": "role:operator",
                                                                               "level": "read"}]})
        assert alice.put("/api/integrations/lab-dns", json=conn(tls={"ca": b})).status_code == 200
        assert yaml.safe_load(path.read_text())["tls"]["ca"] == b
    # an admin is never held up
    assert c.put("/api/integrations/lab-dns", json=conn(tls={"verify": False})).status_code == 200


def test_secret_rights_and_job_environment(dns):
    c = dns
    c.post("/api/users", json={"name": "alice", "password": "alice-password", "role": "operator"})
    alice = TestClient(c.main.app)
    with alice:
        login = {"username": "alice", "password": "alice-password"}
        assert alice.post("/api/auth/login", json=login).status_code == 200
        # no read access to the secret: the reference is refused
        r = alice.put("/api/integrations/lab-dns", json=tech())
        assert r.status_code == 403 and "secret references" in r.json()["detail"]
        assert alice.post("/api/integrations/lab-dns/test", json=tech()).status_code in (403, 404)
        c.put("/api/integrations/lab-dns", json=tech())
        # the stored reference stays while the target stays; another endpoint would send the secret elsewhere
        assert alice.put("/api/integrations/lab-dns", json={**tech(), "name": "renamed"}).status_code == 200
        r = alice.put("/api/integrations/lab-dns", json={**tech(), "endpoint": "http://evil.example"})
        assert r.status_code == 403
        c.put("/api/secret-envs/default", json={"name": "General", "access": [{"subject": "role:operator",
                                                                               "level": "read"}]})
        assert alice.put("/api/integrations/lab-dns", json={**tech(), "endpoint": "http://dns2.lab.example"}
                         ).status_code == 200
    # viewers and read tokens cannot write or test
    tok = c.main.tokens.create("ro", scope="read")
    h = {"Authorization": f"Bearer {tok}"}
    anon = TestClient(c.main.app)
    assert anon.get("/api/integrations", headers=h).status_code == 200
    assert anon.put("/api/integrations/x", json=tech("x"), headers=h).status_code == 403
    assert anon.post("/api/integrations/lab-dns/test", headers=h).status_code == 403
    # the secret's environment must allow jobs
    assert c.post("/api/secret-envs", json={"id": "people", "name": "People", "jobs": False}).status_code == 200
    c.post("/api/secrets", json={"name": "people/dns", "kind": "token", "value": TOKEN, "env": "people"})
    r = c.put("/api/integrations/lab-dns", json={**tech(), "credentials": {"secret": "people/dns"}})
    assert r.status_code == 422 and "jobs may not use" in r.json()["detail"]


def test_provider_contract(dns):
    c = dns
    store, vault = c.main.store, c.main.vault
    with pytest.raises(IntegrationError, match="no connection 'lab-dns'"):
        open_provider(store, vault, "lab-dns", "job:test")
    c.put("/api/integrations/lab-dns", json=tech())
    assert capabilities_of(store, "lab-dns") == frozenset({"dns", "txt"})
    with pytest.raises(IntegrationError):
        capabilities_of(store, "nope")
    p = open_provider(store, vault, "lab-dns", "job:test")
    assert p.test().startswith("Technitium") and p.secret == TOKEN
    p.close()
    assert vault.audit_log(name="dns/technitium")[0]["actor"] == "job:test"
    t = txt_provider(store, vault, "lab-dns", "job:acme")
    t.set_txt("_acme-challenge.web.lab.example", "abc")
    t.delete_txt("_acme-challenge.web.lab.example", "abc")
    t.close()
    # disabled connections are refused; so is a provider without TXT; so is a missing secret
    c.put("/api/integrations/lab-dns", json={**tech(), "enabled": False})
    with pytest.raises(IntegrationError, match="disabled"):
        open_provider(store, vault, "lab-dns", "job:test")
    c.post("/api/secrets", json={"name": "dns/pihole", "kind": "password", "value": "pi-password"})
    c.put("/api/integrations/pi", json={"id": "pi", "type": "pihole", "endpoint": "https://pi.hole",
                                        "credentials": {"secret": "dns/pihole"}, "config": {"zone": ZONE}})
    with pytest.raises(IntegrationError, match="cannot set TXT records"):
        txt_provider(store, vault, "pi", "job:acme")
    c.put("/api/integrations/lab-dns", json=tech())
    c.delete("/api/secrets/dns/technitium")
    with pytest.raises(IntegrationError, match="no secret named 'dns/technitium'"):
        open_provider(store, vault, "lab-dns", "job:test")


# --- desired state and diff (pure) --------------------------------------------------------------------
def test_desired_records_from_vms_and_explicit():
    cfg = DnsConfig(zone=ZONE, records=[{"name": "nas", "value": "10.0.0.2"}, {"name": "@", "value": "10.0.0.1"},
                                        {"name": "www.lab.example", "type": "CNAME", "value": "web01.lab.example"},
                                        {"name": "db01", "value": "10.9.9.9", "ttl": 300}],
                    machines={"enabled": True, "hosts": {"tags": ["dns"], "names": ["db01"]}, "ttl": 120})
    vms = [VM(name="web01", tags=["dns"], networks=[{"mode": "static", "address": "10.0.0.5/24"}],
              dns_names=["git", "shop.lab.example", "mail.other.example"]),
           VM(name="db01"), VM(name="dhcp01", tags=["dns"]), VM(name="skip01")]
    seen = {"db01": "10.0.0.7"}

    def address(vm):
        if vm.network.mode == "static":
            return vm.network.address.split("/")[0]
        return seen.get(vm.name)

    wanted, notes = desired_records(cfg, vms, address)
    got = {(w.record.name, w.record.type, w.record.value, w.record.ttl, w.source) for w in wanted}
    assert got == {("nas.lab.example", "A", "10.0.0.2", None, "record"),
                   ("lab.example", "A", "10.0.0.1", None, "record"),
                   ("www.lab.example", "CNAME", "web01.lab.example", None, "record"),
                   ("db01.lab.example", "A", "10.9.9.9", 300, "record"),  # the explicit record wins
                   ("web01.lab.example", "A", "10.0.0.5", 120, "vm:web01"),
                   ("git.lab.example", "A", "10.0.0.5", 120, "vm:web01"),
                   ("shop.lab.example", "A", "10.0.0.5", 120, "vm:web01")}
    by = {n.get("vm") or n.get("name"): n["note"] for n in notes}
    assert "no known address" in by["dhcp01"]  # reported, never guessed
    assert "already uses this name" in by["db01.lab.example"]
    assert vm_names(vms[0], DnsConfig(zone="other.example")) == ["web01.other.example", "git.other.example",
                                                                 "mail.other.example"]
    with pytest.raises(ValueError):
        VM(name="x", dns_names=["bad name"])
    with pytest.raises(ValueError):
        DnsConfig(zone=ZONE, machines={"pattern": "static.{zone}"})
    with pytest.raises(ValueError):
        DnsConfig(zone=ZONE, records=[{"name": "a", "type": "A", "value": "not-an-ip"}])


def test_diff_statuses_and_ownership():
    def w(name, value, rtype="A", ttl=None):
        return Wanted(Record(f"{name}.{ZONE}", rtype, value, ttl), "record")

    def r(name, value, rtype="A", ttl=None, owned=False):
        return Record(f"{name}.{ZONE}", rtype, value, ttl, owned=owned)

    wanted = [w("new", "10.0.0.1"), w("same", "10.0.0.2"), w("mine", "10.0.0.3"), w("theirs", "10.0.0.4"),
              w("foreign-ok", "10.0.0.5"), w("ttl", "10.0.0.6", ttl=300), w("alias", "10.0.0.7"),
              w("marked", "10.0.0.8")]
    actual = [r("same", "10.0.0.2"), r("mine", "10.0.0.33"), r("theirs", "10.0.0.44"), r("foreign-ok", "10.0.0.5"),
              r("ttl", "10.0.0.6", ttl=60), r("alias", "x.lab.example", "CNAME"), r("gone", "10.0.0.9"),
              r("other", "10.0.0.10"), r("marked", "10.0.0.88", owned=True)]
    owned = {("same.lab.example", "A", "10.0.0.2"), ("mine.lab.example", "A", "10.0.0.33"),
             ("ttl.lab.example", "A", "10.0.0.6"), ("gone.lab.example", "A", "10.0.0.9")}
    items_, steps = diff(wanted, actual, owned)
    st = {i["name"].split(".")[0]: i for i in items_}
    assert {k: v["status"] for k, v in st.items()} == {
        "new": "create", "same": "ok", "mine": "update", "theirs": "conflict", "foreign-ok": "ok", "ttl": "update",
        "alias": "conflict", "gone": "delete", "other": "foreign", "marked": "update"}
    assert st["same"]["owned"] and not st["foreign-ok"]["owned"]
    assert (st["theirs"]["have"], st["theirs"]["want"]) == ("10.0.0.44", "10.0.0.4")  # both values are shown
    assert st["alias"]["have_type"] == "CNAME"
    kinds = [(s.kind, (s.new or s.old).name.split(".")[0]) for s in steps]
    assert kinds == [("delete", "gone"), ("update", "mine"), ("update", "ttl"), ("update", "marked"),
                     ("create", "new")]  # never a step for a foreign record
    # a provider without TTLs: a wanted TTL is no difference
    assert [i["status"] for i in diff([w("ttl", "10.0.0.6", ttl=300)], [r("ttl", "10.0.0.6")], owned,
                                      frozenset())[0]] == ["ok"]
    # an owned CNAME in the way of a wanted address is replaced
    _, steps = diff([w("alias", "10.0.0.7")], [r("alias", "x.lab.example", "CNAME")],
                    {("alias.lab.example", "CNAME", "x.lab.example")})
    assert [s.kind for s in steps] == ["delete", "create"]


# --- check and apply runs -------------------------------------------------------------------------------
MACHINES = {"machines": {"enabled": True}, "records": [{"name": "nas", "value": "10.0.0.2"}]}


def _vm(c, name, ip, **extra):
    r = c.put(f"/api/vms/{name}", json={"name": name, "networks": [{"mode": "static", "address": f"{ip}/24",
                                                                 "gateway": "10.0.0.1"}], **extra})
    assert r.status_code == 200, r.text


def test_check_then_apply_is_idempotent(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(**MACHINES))
    _vm(c, "web01", "10.0.0.5", dns_names=["git"])
    assert {d["name"] for d in c.get("/api/integrations/lab-dns").json()["desired"]} == {
        "nas.lab.example", "web01.lab.example", "git.lab.example"}
    # the check shows what is missing, changes nothing, and succeeds
    j = run(c, "dns-check")
    assert j["status"] == "succeeded" and records(c.fake) == []
    assert any("web01.lab.example A 10.0.0.5: missing" in line for line in j["log"])
    ev = next(e for e in j["events"] if e["type"] == "dns")
    assert ev["integration"] == "lab-dns" and ev["counts"]["create"] == 3 and ev["ok"]
    assert {i["status"] for i in items(c).values()} == {"create"}
    assert not [f for f in c.fake.forms if f.get("comments")]
    # the apply creates them and remembers that they are Proxer's
    j = run(c, "dns-apply", "lab-dns")
    assert j["status"] == "succeeded", j["log"]
    assert records(c.fake) == [("git.lab.example", "A", "10.0.0.5"), ("nas.lab.example", "A", "10.0.0.2"),
                               ("web01.lab.example", "A", "10.0.0.5")]
    got = c.get("/api/integrations/lab-dns").json()
    assert got["dns"]["counts"]["ok"] == 3 and got["dns"]["changed"] == 3 and len(got["owned"]) == 3
    assert got["dns_counts"]["ok"] == 3 and got["status"]["ok"]
    # again with the same desired state: nothing is written, nothing is duplicated
    before = len([f for f in c.fake.requests if "/add" in f[1] or "/update" in f[1] or "/delete" in f[1]])
    j = run(c, "dns-apply")
    after = len([f for f in c.fake.requests if "/add" in f[1] or "/update" in f[1] or "/delete" in f[1]])
    assert j["status"] == "succeeded" and after == before and len(records(c.fake)) == 3
    # the state file is runtime data, not in git
    assert (c.ws / ".proxer" / "integrations.json").exists()
    assert "integrations.json" not in git(c.ws, "ls-files")


def test_update_delete_and_foreign_records_stay(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(**MACHINES))
    _vm(c, "web01", "10.0.0.5")
    c.fake.zones[ZONE].append({"name": "printer.lab.example", "type": "A", "ttl": 3600, "comments": "",
                               "rData": {"ipAddress": "10.0.0.99"}})
    assert run(c, "dns-apply")["status"] == "succeeded"
    # the VM moves, the explicit record goes away
    _vm(c, "web01", "10.0.0.6")
    c.put("/api/integrations/lab-dns", json=tech(machines={"enabled": True}))
    j = run(c, "dns-check")
    it = items(c)
    assert it[("web01.lab.example", "A")]["status"] == "update" and it[("web01.lab.example", "A")]["have"] == "10.0.0.5"
    assert it[("nas.lab.example", "A")]["status"] == "delete"
    assert it[("printer.lab.example", "A")]["status"] == "foreign"
    assert j["status"] == "succeeded"  # differences are not errors
    # --keep / delete: false leaves what is no longer wanted
    assert run(c, "dns-apply", delete=False)["status"] == "succeeded"
    assert ("nas.lab.example", "A", "10.0.0.2") in records(c.fake)
    assert ("web01.lab.example", "A", "10.0.0.6") in records(c.fake)
    assert run(c, "dns-apply")["status"] == "succeeded"
    assert records(c.fake) == [("printer.lab.example", "A", "10.0.0.99"), ("web01.lab.example", "A", "10.0.0.6")]
    assert c.get("/api/integrations/lab-dns").json()["owned"] == [
        {"name": "web01.lab.example", "type": "A", "value": "10.0.0.6"}]
    # the VM leaves the spec: its record is removed, the foreign one never
    c.delete("/api/vms/web01")
    assert run(c, "dns-apply")["status"] == "succeeded"
    assert records(c.fake) == [("printer.lab.example", "A", "10.0.0.99")]


def test_conflict_is_shown_left_alone_and_can_be_taken_over(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(records=[{"name": "nas", "value": "10.0.0.2"},
                                                           {"name": "router", "value": "10.0.0.1"}]))
    c.fake.zones[ZONE] += [
        {"name": "nas.lab.example", "type": "A", "ttl": 3600, "comments": "by hand",
         "rData": {"ipAddress": "10.0.0.77"}},
        {"name": "router.lab.example", "type": "A", "ttl": 3600, "comments": "", "rData": {"ipAddress": "10.0.0.1"}}]
    j = run(c, "dns-apply")
    assert j["status"] == "succeeded"  # a conflict needs a decision; it is not an error of the run
    assert any("nas.lab.example A: conflict: 10.0.0.77 exists and is not Proxer's" in line for line in j["log"])
    assert records(c.fake) == [("nas.lab.example", "A", "10.0.0.77"), ("router.lab.example", "A", "10.0.0.1")]
    it = items(c)
    assert it[("nas.lab.example", "A")]["status"] == "conflict"
    assert (it[("nas.lab.example", "A")]["have"], it[("nas.lab.example", "A")]["want"]) == ("10.0.0.77", "10.0.0.2")
    # same value already there: ok, and it stays foreign
    assert it[("router.lab.example", "A")]["status"] == "ok" and not it[("router.lab.example", "A")]["owned"]
    assert c.get("/api/integrations/lab-dns").json()["owned"] == []
    # take over: only with the value that is there now, only names Proxer wants
    url = "/api/integrations/lab-dns/dns/adopt"
    assert c.post(url, json={"name": "nas.lab.example", "type": "A", "expected": "10.0.0.1"}).status_code == 409
    assert c.post(url, json={"name": "printer.lab.example", "type": "A", "expected": "1.1.1.1"}).status_code == 422
    r = c.post(url, json={"name": "nas.lab.example", "type": "A", "expected": "10.0.0.77"})
    assert r.status_code == 200, r.text
    assert next(i for i in r.json()["dns"]["items"] if i["name"] == "nas.lab.example")["status"] == "update"
    assert records(c.fake)[0] == ("nas.lab.example", "A", "10.0.0.77")  # adopting changes nothing yet
    assert run(c, "dns-apply")["status"] == "succeeded"
    assert records(c.fake)[0] == ("nas.lab.example", "A", "10.0.0.2")
    assert next(r for r in c.fake.zones[ZONE] if r["name"] == "nas.lab.example")["comments"] == "managed by Proxer"


def test_marker_restores_ownership_when_the_state_is_lost(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(records=[{"name": "nas", "value": "10.0.0.2"}]))
    run(c, "dns-apply")
    (c.ws / ".proxer" / "integrations.json").unlink()
    c.put("/api/integrations/lab-dns", json=tech(records=[{"name": "nas", "value": "10.0.0.3"}]))
    assert run(c, "dns-apply")["status"] == "succeeded"
    assert records(c.fake) == [("nas.lab.example", "A", "10.0.0.3")]


def test_errors_stay_per_connection(dns):
    c = dns
    pi = FakePihole(password="pi-password")
    tech_t, pi_t = c.fake.transport(), pi.transport()
    integrations.TEST_TRANSPORT = httpx.MockTransport(
        lambda req: (pi_t if req.url.host == "pi.hole" else tech_t).handle_request(req))
    c.post("/api/secrets", json={"name": "dns/pihole", "kind": "password", "value": "wrong-password"})
    c.put("/api/integrations/a-pihole", json={"id": "a-pihole", "type": "pihole", "endpoint": "https://pi.hole",
                                              "credentials": {"secret": "dns/pihole"},
                                              "config": {"zone": ZONE,
                                                         "records": [{"name": "nas", "value": "10.0.0.2"}]}})
    c.put("/api/integrations/lab-dns", json=tech(records=[{"name": "nas", "value": "10.0.0.2"}]))
    c.put("/api/integrations/off", json={**tech("off"), "enabled": False})
    j = run(c, "dns-apply")
    assert j["status"] == "failed"  # an error fails the run ...
    assert any("a-pihole: the credentials were refused" in line for line in j["log"])
    assert records(c.fake) == [("nas.lab.example", "A", "10.0.0.2")]  # ... but the other connection was done
    by = {i["id"]: i for i in c.get("/api/integrations").json()["integrations"]}
    assert by["a-pihole"]["status"]["ok"] is False and "refused" in by["a-pihole"]["status"]["message"]
    assert by["lab-dns"]["status"]["ok"] is True and by["off"]["status"] is None
    assert "wrong-password" not in json.dumps(j)
    # a check fails on errors too, and names the connection; a named disabled connection is an error
    assert run(c, "dns-check", "a-pihole")["status"] == "failed"
    j = run(c, "dns-check", "off")
    assert j["status"] == "failed" and any("disabled" in line for line in j["log"])
    assert run(c, "dns-check", "nope")["status"] == "failed"
    assert c.put("/api/secrets/dns/pihole", json={"kind": "password", "value": "pi-password"}).status_code == 200
    assert run(c, "dns-apply", "a-pihole")["status"] == "succeeded" and pi.hosts == ["10.0.0.2 nas.lab.example"]
    assert c.post("/api/jobs", json={"action": "dns-apply", "options": {"allow_destroy": True}}).status_code == 422


def test_unknown_address_is_reported_not_guessed(dns):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(machines={"enabled": True, "hosts": {"names": ["dhcp01"]}}))
    c.put("/api/vms/dhcp01", json={"name": "dhcp01"})
    j = run(c, "dns-apply")
    assert j["status"] == "succeeded" and records(c.fake) == []
    assert any("dhcp01: no known address" in line for line in j["log"])
    assert c.get("/api/integrations/lab-dns").json()["notes"][0]["vm"] == "dhcp01"
    c.main.store.record_address("dhcp01", 0, ["10.0.0.42"])  # what an apply or the guest agent recorded
    assert run(c, "dns-apply")["status"] == "succeeded"
    assert records(c.fake) == [("dhcp01.lab.example", "A", "10.0.0.42")]


def test_job_definition_cli_and_mcp(dns, monkeypatch, capsys):
    c = dns
    c.put("/api/integrations/lab-dns", json=tech(records=[{"name": "nas", "value": "10.0.0.2"}]))
    jd = {"id": "dns", "stages": [{"name": "dns", "steps": [
        {"name": "check", "action": "dns-check"}, {"name": "apply", "action": "dns-apply", "target": "lab-dns"}]}]}
    assert c.put("/api/job-defs/dns", json=jd).status_code == 200
    bad = json.loads(json.dumps(jd))
    bad["stages"][0]["steps"][1]["target"] = "nope"
    assert c.put("/api/job-defs/dns", json=bad).status_code == 422
    with pytest.raises(ValueError):
        JobDef(id="x", stages=[{"name": "s", "steps": [{"name": "a", "action": "dns-apply",
                                                        "options": {"allow_destroy": True}}]}])
    jid = c.post("/api/job-defs/dns/run").json()["id"]
    import time
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "succeeded", j["log"]
    assert records(c.fake) == [("nas.lab.example", "A", "10.0.0.2")]
    assert j["pipeline"]["stages"][0]["steps"][1]["hosts"] == ["lab-dns"]
    # a connection a job uses cannot be removed
    assert c.delete("/api/integrations/lab-dns").status_code == 409
    # CLI
    from proxer import cli
    monkeypatch.setattr(cli, "_cli_token", lambda: "t")
    monkeypatch.setattr(cli, "_http_client", lambda url, token: c)
    assert cli.main(["dns", "check", "lab-dns"]) == 0
    assert "1 as wanted" in capsys.readouterr().out
    assert cli.main(["dns", "apply", "--keep"]) == 0
    # MCP
    tok = c.main.tokens.create("mcp", scope="write")
    h = {"Authorization": f"Bearer {tok}"}

    def call(name, **args):
        r = TestClient(c.main.app).post("/api/mcp", headers=h, json={
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})
        return r.json()["result"]

    assert "lab-dns" in call("list_integrations")["content"][0]["text"]
    assert "Technitium" in call("list_integration_types")["content"][0]["text"]
    assert "reachable" in call("test_integration", id="lab-dns")["content"][0]["text"]
    assert '"owned"' in call("get_integration", id="lab-dns")["content"][0]["text"]


def test_model_details():
    i = Integration(id="x", type="pihole", endpoint=" https://pi.hole/ ", credentials={"secret": " dns/pw "})
    assert i.endpoint == "https://pi.hole" and i.credentials.secret == "dns/pw" and i.tls.verify is True
    for bad in ("new", "types", "Bad"):
        with pytest.raises(ValueError):
            Integration(id=bad, type="pihole", endpoint="https://pi.hole")
    with pytest.raises(ValueError):
        Integration(id="x", type="pihole", endpoint="https://pi.hole", credentials={"secret": "Not A Name"})
