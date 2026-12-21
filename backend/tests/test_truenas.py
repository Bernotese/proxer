"""TrueNAS: the provider over a real WebSocket (login, TLS, redirects, error mapping, overview), datasets and
shares as desired state (diff, ownership, conflicts, take-over, idempotent apply, what is never deleted)."""
import ipaddress
import time
from datetime import UTC, datetime, timedelta

import pytest
from faketruenas import GIB, FakeTrueNAS, RpcError
from test_api import env, git, run  # noqa: F401 - env is a pytest fixture

from proxer.integrations import IntegrationError, check_integration, instantiate
from proxer.integrations.nas import DatasetSpec, NasConfig, NfsShareSpec, SmbShareSpec
from proxer.models import Integration, JobDef


@pytest.fixture(scope="session")
def tls(tmp_path_factory):
    """(file with key and certificate, the certificate) of a self-signed server certificate for 127.0.0.1."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "nas")])
    now = datetime.now(UTC)
    usage = x509.KeyUsage(True, False, False, False, False, True, False, False, False)
    ski = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .add_extension(usage, critical=True).add_extension(ski, critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    path = tmp_path_factory.mktemp("tls") / "server.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()) + pem)
    return str(path), pem.decode()


@pytest.fixture
def nas(tls):
    fake = FakeTrueNAS(tls[0])
    fake.ca = tls[1]
    yield fake
    fake.close()


def conn(fake, **over):
    return {"id": "nas", "type": "truenas", "endpoint": f"https://127.0.0.1:{fake.port}",
            "credentials": {"secret": "truenas/key", "username": "proxer"}, "tls": {"ca": fake.ca}, **over}


@pytest.fixture
def provider(nas):
    p = instantiate(Integration(**conn(nas)), nas.KEY)
    yield p
    p.close()


@pytest.fixture
def c(env, nas):  # noqa: F811
    r = env.post("/api/secrets", json={"name": "truenas/key", "kind": "token", "value": nas.KEY})
    assert r.status_code == 200, r.text
    env.fake = nas
    return env


def save(c, status=200, **config):
    r = c.put("/api/integrations/nas", json=conn(c.fake, config=config))
    assert r.status_code == status, r.text
    return r.json()


def items(c):
    return {(i["kind"], i["key"]): i for i in c.get("/api/integrations/nas/nas").json()["report"]["items"]}


def states(c):
    return {k: i["status"] for k, i in items(c).items()}


def text(j):
    return "\n".join(j["log"]) if isinstance(j["log"], list) else j["log"]


# --- provider -------------------------------------------------------------------------------------------
def test_connection_test_and_capabilities(provider, nas):
    assert provider.test() == "TrueNAS 25.10.9 reachable, pool tank"
    assert provider.capabilities == {"nas"}
    assert nas.paths == ["/api/current"]


def test_connecting_never_hangs(nas):
    """The threaded client of websockets hung in about one of twenty TLS 1.3 connections."""
    start = time.monotonic()
    for _ in range(100):
        p = instantiate(Integration(**conn(nas)), nas.KEY)
        assert p.list_pools() == ["tank"]
        p.close()
    assert time.monotonic() - start < 10


def test_the_key_is_only_sent_over_https(nas):
    plain = Integration(**conn(nas, endpoint=f"http://127.0.0.1:{nas.port}", tls={}))
    for f in (check_integration, lambda i: instantiate(i, nas.KEY)):
        with pytest.raises(IntegrationError, match="https://"):
            f(plain)
    assert nas.paths == []


def test_an_untrusted_certificate_is_refused(nas):
    p = instantiate(Integration(**conn(nas, tls={})), nas.KEY)
    with pytest.raises(IntegrationError, match="not trusted") as e:
        p.test()
    assert e.value.kind == "tls" and nas.paths == []
    p = instantiate(Integration(**conn(nas, tls={"verify": False})), nas.KEY)
    assert "reachable" in p.test()
    p.close()


def test_a_redirect_is_not_followed(provider, nas, tls):
    other = FakeTrueNAS(tls[0])
    try:
        nas.redirect = f"wss://127.0.0.1:{other.port}/api/current"
        with pytest.raises(IntegrationError, match="redirect"):
            provider.test()
        nas.redirect = "/api/current"  # the same host: not followed either
        with pytest.raises(IntegrationError, match="redirect"):
            provider.test()
        assert other.paths == [] and nas.paths == ["/api/current"] * 2
    finally:
        other.close()


@pytest.mark.parametrize(("answer", "words"), [("AUTH_ERR", "refused the API key"), ("EXPIRED", "expired"),
                                               ("DENIED", "may not use the API")])
def test_login_problems(provider, nas, answer, words):
    nas.login_answer = answer
    with pytest.raises(IntegrationError, match=words) as e:
        provider.test()
    assert e.value.kind == "auth" and nas.KEY not in str(e.value)


def test_errors_are_readable_and_carry_no_trace(provider, nas):
    nas.fail["pool.query"] = RpcError(f"[EINVAL] pool_create.name: bad {nas.KEY} thing")
    with pytest.raises(IntegrationError) as e:
        provider.list_pools()
    assert str(e.value) == "reading the pools: bad *** thing"
    nas.fail["pool.query"] = RpcError("[EACCES] Not authorized", "EACCES")
    with pytest.raises(IntegrationError, match="lacks the permission for reading the pools") as e:
        provider.list_pools()
    assert e.value.kind == "permission"
    nas.fail["auth.login_ex"] = RpcError("[EBUSY] Rate Limit Exceeded", "EBUSY")
    with pytest.raises(IntegrationError, match="limits logins") as e:
        instantiate(Integration(**conn(nas)), nas.KEY).test()
    assert e.value.kind == "rate"


def test_an_old_version_and_no_truenas(nas, provider):
    nas.version = "25.04.2"
    with pytest.raises(IntegrationError, match="too old"):
        provider.test()
    with pytest.raises(IntegrationError, match="refused the connection"):
        instantiate(Integration(**conn(nas, endpoint="https://127.0.0.1:1")), nas.KEY).test()


def test_overview(provider, nas):
    o = provider.overview()
    assert o["notes"] == [] and o["system"]["hostname"] == "nas"
    pool = o["pools"][0]
    assert (pool["used"], pool["available"], pool["healthy"]) == (1000, 8 * GIB, True)
    assert pool["scan"] == {"kind": "scrub", "state": "finished", "percentage": 100.0, "errors": 0,
                            "ended": 1_799_000_000.0}
    disks = [(d["name"], d["model"], d["temperature"]) for d in o["disks"]]
    assert disks == [("sdb", "WDC RED", 34), ("sda", "", None)]
    assert [(a["level"], a["text"]) for a in o["alerts"]] == [("warning", "Pool tank is > 80% full.")]
    assert o["load"]["cpu"] == 12.5 and o["load"]["disks"] == {"sdb": {"read": 2048, "write": 1024}}
    assert o["update"] == {"available": "25.10.10", "url": "https://example.com/n", "error": None}


def test_overview_survives_parts_that_fail(provider, nas):
    nas.fail["alert.list"] = RpcError("[EACCES] Not authorized", "EACCES")
    nas.answers["system.info"] = {"other": "shape"}
    nas.answers["update.status"] = {"code": "ERROR", "error": {"reason": "no network"}}
    o = provider.overview()
    assert o["alerts"] is None and o["system"] is None and o["pools"] and len(o["notes"]) == 2
    assert o["update"] == {"available": None, "url": None, "error": "no network"}


# --- config ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("model", "data"), [
    (DatasetSpec, {"name": "tank"}), (DatasetSpec, {"name": "tank/a b"}), (DatasetSpec, {"name": "tank/../x"}),
    (DatasetSpec, {"name": "tank/v", "kind": "volume"}), (DatasetSpec, {"name": "tank/v", "size_gib": 3}),
    (NfsShareSpec, {"path": "/mnt/tank/a"}),  # nobody named: never a silent "everyone"
    (NfsShareSpec, {"path": "/mnt/tank/a", "everyone": True, "clients": ["10.0.0.1"]}),
    (NfsShareSpec, {"path": "/etc", "everyone": True}), (NfsShareSpec, {"path": "/mnt/t/../x", "everyone": True}),
    (NfsShareSpec, {"path": "/mnt/t/a", "clients": ["*.lab"]}),
    (NfsShareSpec, {"path": "/mnt/t/a", "networks": ["0.0.0.0/0"]}),
    (NfsShareSpec, {"path": "/mnt/t/a", "everyone": True, "access": "all"}),
    (SmbShareSpec, {"name": "a/b", "path": "/mnt/tank/a"}), (SmbShareSpec, {"name": "Homes", "path": "/mnt/tank/a"}),
    (NasConfig, {"smb": [{"name": "A", "path": "/mnt/t/a"}, {"name": "a", "path": "/mnt/t/b"}]}),
])
def test_specs_that_are_refused(model, data):
    with pytest.raises(ValueError):
        model.model_validate(data)


# --- desired state ----------------------------------------------------------------------------------------
MEDIA = {"name": "tank/apps/media", "quota_gib": 5, "compression": "zstd", "preset": "nfs"}
FULL = {"datasets": [MEDIA, {"name": "tank/apps", "comment": "apps"},
                     {"name": "tank/vol", "kind": "volume", "size_gib": 2}],
        "nfs": [{"path": "/mnt/tank/apps/media", "machines": ["web01"], "networks": ["10.1.0.5/24"]}],
        "smb": [{"name": "Media", "path": "/mnt/tank/apps/media", "purpose": "multiprotocol"}]}


def machine(c, name="web01", ip="10.0.0.20"):
    r = c.put(f"/api/vms/{name}", json={"name": name, "networks": [{"mode": "static", "address": f"{ip}/24",
                                                                  "gateway": "10.0.0.1"}]})
    assert r.status_code == 200, r.text


def test_check_changes_nothing_and_apply_is_idempotent(c):
    machine(c)
    save(c, **FULL)
    j = run(c, "nas-check", "nas")
    assert j["status"] == "succeeded" and c.fake.changed() == []
    assert set(states(c).values()) == {"create", "update"}  # update: the two services
    j = run(c, "nas-apply", "nas")
    assert j["status"] == "succeeded", text(j)
    assert set(states(c).values()) == {"ok"} and c.fake.running == c.fake.boot == {"nfs": True, "cifs": True}
    media = c.fake.datasets["tank/apps/media"]
    assert (media["quota"], media["compression"], media["comments"]) == (5 * GIB, "ZSTD", "")
    share = next(iter(c.fake.nfs.values()))
    assert (share["hosts"], share["networks"], share["maproot_user"]) == (["10.0.0.20"], ["10.1.0.0/24"], None)
    done = len(c.fake.changed())
    assert run(c, "nas-apply", "nas")["status"] == "succeeded" and len(c.fake.changed()) == done
    listed = c.get("/api/integrations").json()["integrations"][0]
    assert listed["nas_counts"]["ok"] == len(items(c)) and listed["nas_checked"]


def test_updates_send_only_what_differs(c):
    machine(c)
    save(c, **FULL)
    run(c, "nas-apply", "nas")
    c.fake.calls.clear()
    machine(c, ip="10.0.0.21")  # the machine moved: its share follows
    save(c, datasets=[{**MEDIA, "quota_gib": None}, *FULL["datasets"][1:]], nfs=FULL["nfs"], smb=FULL["smb"])
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert [p for m, p in c.fake.calls if m == "pool.dataset.update"] == [["tank/apps/media", {"quota": 0}]]
    assert next(iter(c.fake.nfs.values()))["hosts"] == ["10.0.0.21"]


def test_data_is_never_deleted_and_shares_only_when_owned(c):
    machine(c)
    c.fake.add("tank/theirs")
    c.fake.nfs[90] = {"id": 90, "path": "/mnt/tank/theirs", "hosts": [], "networks": [], "enabled": True}
    save(c, **FULL)
    run(c, "nas-apply", "nas")
    save(c)
    assert run(c, "nas-apply", "nas", delete=False)["status"] == "succeeded"
    assert len(c.fake.nfs) == 2 and states(c)["nfs", "/mnt/tank/apps/media"] == "delete"
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert list(c.fake.nfs) == [90] and c.fake.smb == {}
    assert {"tank/apps", "tank/apps/media", "tank/vol", "tank/theirs"} < set(c.fake.datasets)
    left = items(c)["dataset", "tank/vol"]
    assert left["status"] == "foreign" and "never deletes" in left["note"]
    assert not any(m == "pool.dataset.delete" for m, _ in c.fake.calls)


def test_what_cannot_be_done_is_an_error_of_that_item_alone(c):
    c.fake.add("tank/big", "VOLUME", size=10 * GIB)
    c.fake.add("tank/files")
    save(c, datasets=[{"name": "nope/x"}, {"name": "tank/a/b"}, {"name": "tank/big", "kind": "volume", "size_gib": 5},
                      {"name": "tank/files", "kind": "volume", "size_gib": 5}, {"name": "tank/good"},
                      {"name": "tank/big/sub"}],
         nfs=[{"path": "/mnt/tank/good", "machines": ["ghost"]}, {"path": "/mnt/tank/big", "everyone": True}])
    j = run(c, "nas-apply", "nas")
    assert j["status"] == "failed"
    got = items(c)
    notes = {k[1]: i["note"] for k, i in got.items() if i["status"] == "error"}
    assert "no pool 'nope'" in notes["nope/x"] and "parent tank/a does not exist" in notes["tank/a/b"]
    assert "only grows" in notes["tank/big"] and "is a filesystem" in notes["tank/files"]
    assert "is a volume" in notes["tank/big/sub"] and "is a volume" in notes["/mnt/tank/big"]
    assert "no machine 'ghost'" in notes["/mnt/tank/good"]
    assert got["dataset", "tank/good"]["status"] == "ok" and c.fake.datasets["tank/big"]["volsize"] == 10 * GIB


def test_a_failed_change_keeps_shares_and_what_was_created(c):
    save(c, datasets=[{"name": "tank/a"}], smb=[{"name": "Old", "path": "/mnt/tank/a"}])
    run(c, "nas-apply", "nas")
    save(c, datasets=[{"name": "tank/a"}, {"name": "tank/b"}],
         smb=[{"name": "New", "path": "/mnt/tank/a/missing"}])
    j = run(c, "nas-apply", "nas")
    assert j["status"] == "failed" and "not found" in text(j) and "SECRET-TRACE" not in text(j)
    assert [s["name"] for s in c.fake.smb.values()] == ["Old"]  # its replacement failed: it stays
    assert items(c)["dataset", "tank/b"]["owned"] is True


def test_conflict_and_take_over(c):
    c.fake.add("tank/media", comments="mine", quota=GIB)
    save(c, datasets=[{"name": "tank/media", "comment": "films", "quota_gib": 2}])
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    it = items(c)["dataset", "tank/media"]
    assert it["status"] == "conflict" and c.fake.changed() == []
    assert {"field": "quota_gib", "have": 1, "want": 2} in it["changes"]
    r = c.post("/api/integrations/nas/nas/adopt", json={"kind": "dataset", "key": "tank/media"})
    assert r.status_code == 200 and items(c)["dataset", "tank/media"]["status"] == "update"
    assert c.fake.changed() == []
    j = run(c, "nas-apply", "nas")
    assert j["status"] == "succeeded", text(j)
    assert c.fake.datasets["tank/media"]["comments"] == "films"


def test_taking_over_writes_what_is_there_into_the_workspace(c):
    c.fake.add("tank/v", "VOLUME", size=3 * GIB, compression="LZ4")
    c.fake.add("tank/odd", compression="GZIP-9")
    c.fake.nfs[5] = {"id": 5, "path": "/mnt/tank/v2", "hosts": ["10.0.0.9"], "networks": [], "maproot_user": "root",
                     "comment": "by hand", "enabled": True, "security": ["KRB5"]}
    c.fake.add("tank/v2")
    save(c)
    run(c, "nas-check", "nas")
    assert items(c)["nfs", "/mnt/tank/v2"]["unmapped"] == ["security KRB5"]
    for body in ({"kind": "dataset", "key": "tank/v"}, {"kind": "nfs", "key": "/mnt/tank/v2", "id": 5}):
        assert c.post("/api/integrations/nas/nas/adopt", json=body).status_code == 200
    assert "manage nfs /mnt/tank/v2" in git(c.ws, "log", "-1", "--format=%s")
    cfg = c.get("/api/integrations/nas").json()["config"]
    assert cfg["datasets"][0]["size_gib"] == 3 and cfg["datasets"][0]["compression"] == "lz4"
    assert cfg["nfs"][0]["clients"] == ["10.0.0.9"] and cfg["nfs"][0]["access"] == "root"
    got = states(c)
    assert got["dataset", "tank/v"] == got["nfs", "/mnt/tank/v2"] == "ok"  # taking over plans no change
    r = c.post("/api/integrations/nas/nas/adopt", json={"kind": "dataset", "key": "tank/odd"})
    assert r.status_code == 422 and "compression" in r.json()["detail"]
    r = c.post("/api/integrations/nas/nas/adopt", json={"kind": "nfs", "key": "/mnt/tank/v2", "id": 6})
    assert r.status_code == 409


def test_nothing_is_owned_on_another_nas(c):
    save(c, datasets=[{"name": "tank/a"}], smb=[{"name": "A", "path": "/mnt/tank/a"}])
    run(c, "nas-apply", "nas")
    c.fake.host_id = "0" * 64
    save(c)
    j = run(c, "nas-apply", "nas")
    assert "another NAS" in text(j) and len(c.fake.smb) == 1 and states(c)["smb", "A"] == "foreign"


def test_services_are_left_to_the_user_when_not_managed(c):
    c.fake.add("tank/a")
    save(c, smb=[{"name": "A", "path": "/mnt/tank/a"}], manage_services=False)
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    it = items(c)["service", "smb"]
    assert "start it on the NAS" in it["note"] and c.fake.running["cifs"] is False


def test_overview_route_is_cached_and_maps_errors(c):
    save(c)
    assert c.get("/api/integrations/nas/nas/overview").json()["pools"][0]["name"] == "tank"
    n = len(c.fake.paths)
    assert c.get("/api/integrations/nas/nas/overview").status_code == 200 and len(c.fake.paths) == n
    c.fake.login_answer = "EXPIRED"
    c.put("/api/integrations/nas", json=conn(c.fake, name="renamed"))  # a changed connection is read anew
    r = c.get("/api/integrations/nas/nas/overview")
    assert r.status_code == 502 and "expired" in r.json()["detail"]
    r = c.put("/api/integrations/dns", json={"id": "dns", "type": "pihole", "endpoint": "https://d",
                                             "config": {"zone": "lab.example"}})
    assert r.status_code == 200 and c.get("/api/integrations/dns/nas").status_code == 422


def test_as_a_job_step_and_for_every_connection(c):
    save(c, datasets=[{"name": "tank/a"}])
    jd = {"id": "nas", "name": "NAS", "stages": [{"name": "s", "steps": [
        {"name": "a", "action": "nas-apply", "options": {"delete": False}}]}]}
    assert JobDef.model_validate(jd) and c.put("/api/job-defs/nas", json=jd).status_code == 200
    r = c.post("/api/job-defs/nas/run", json={})
    assert r.status_code == 200, r.text
    for _ in range(200):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "succeeded", text(j)
    assert run(c, "nas-check")["status"] == "succeeded"
    assert "tank/a" in c.fake.datasets
    with pytest.raises(ValueError):
        JobDef.model_validate({**jd, "stages": [{"name": "s", "steps": [
            {"name": "a", "action": "nas-apply", "options": {"destroy": True}}]}]})


def test_the_key_appears_nowhere(c, caplog):
    save(c, datasets=[{"name": "tank/a"}])
    j = run(c, "nas-apply", "nas")
    state = (c.ws / ".proxer" / "integrations.json").read_text()
    assert c.fake.KEY not in text(j) + state + caplog.text + git(c.ws, "log", "-p")
