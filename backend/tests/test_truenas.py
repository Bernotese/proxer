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


def folders(c, job="nas-shares"):
    """The options of the nas-share steps of a job."""
    return [s["options"] for st in c.get(f"/api/job-defs/{job}").json()["job"]["stages"] for s in st["steps"]
            if s["action"] == "nas-share"]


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


@pytest.mark.parametrize(("answer", "words"), [
    ("AUTH_ERR", ["refused the API key for the user proxer", "belong to this user", "not be revoked"]),
    # the way out in the order that works: a new key made first is revoked like the old one
    ("EXPIRED", ["has expired or TrueNAS revoked it", "reverse proxy that forwards over http",
                 "First use the https address", "then create a new key"]),
    ("DENIED", ["may not use the API"]),
    ("OTP_REQUIRED", ["refused the API key for the user proxer"])])
def test_login_problems(provider, nas, answer, words):
    nas.login_answer = answer
    with pytest.raises(IntegrationError) as e:
        provider.test()
    text = str(e.value)
    found = [text.find(w) for w in words]
    assert -1 not in found and found == sorted(found), text
    assert e.value.kind == "auth" and nas.KEY not in text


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
    assert cfg["datasets"][0]["size_gib"] == 3 and cfg["datasets"][0]["compression"] == "lz4"  # volumes stay here
    assert "nfs" not in cfg or cfg["nfs"] == []
    assert folders(c) == [{"path": "/mnt/tank/v2", "dataset": False, "comment": "by hand",
                           "nfs": {"clients": ["10.0.0.9"], "access": "root"}}]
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


# --- folders in jobs ----------------------------------------------------------------------------------------
def job_with(c, *options, job="shares", status=200):
    """Save a job with one nas-share step per folder."""
    r = c.put(f"/api/job-defs/{job}", json={"id": job, "stages": [{"name": "NAS", "steps": [
        {"name": o.get("path", "x"), "action": "nas-share", "target": "nas", "options": o} for o in options]}]})
    assert r.status_code == status, r.text
    return r.json()


def run_def(c, job="shares"):
    r = c.post(f"/api/job-defs/{job}/run", json={})
    assert r.status_code == 200, r.text
    for _ in range(400):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_a_job_makes_its_folder_and_nothing_else(c):
    machine(c)
    save(c, datasets=[{"name": "tank/other"}])
    job_with(c, {"path": "/mnt/tank/a/b", "comment": "Files", "quota_gib": 5, "nfs": {"machines": ["web01"]},
                 "smb": {"name": "Files"}})
    assert c.fake.datasets.keys() == {"tank"}
    j = run_def(c)
    assert j["status"] == "succeeded", text(j)
    assert {"tank/a", "tank/a/b"} <= c.fake.datasets.keys() and "tank/other" not in c.fake.datasets
    assert [s["hosts"] for s in c.fake.nfs.values()] == [["10.0.0.20"]] and len(c.fake.smb) == 1
    got = items(c)
    assert got["nfs", "/mnt/tank/a/b"]["job"] == got["dataset", "tank/a/b"]["job"] == "shares"
    assert got["dataset", "tank/other"]["status"] == "create" and got["dataset", "tank/other"]["job"] is None
    assert "nothing to do" not in text(run_def(c)) and set(states(c).values()) <= {"ok", "create", "foreign"}
    # the whole connection knows them too: a change in the job shows as a difference, an apply makes it
    job_with(c, {"path": "/mnt/tank/a/b", "comment": "Files", "quota_gib": 9, "nfs": {"machines": ["web01"],
                                                                                     "readonly": True}})
    run(c, "nas-check", "nas")
    got = states(c)
    assert got["nfs", "/mnt/tank/a/b"] == got["dataset", "tank/a/b"] == "update"
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert next(iter(c.fake.nfs.values()))["ro"] is True and "tank/other" in c.fake.datasets


def test_a_share_outlives_its_job(c):
    machine(c)
    save(c)
    job_with(c, {"path": "/mnt/tank/a", "nfs": {"machines": ["web01"]}})
    assert run_def(c)["status"] == "succeeded"
    assert c.delete("/api/job-defs/shares").status_code == 200
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert len(c.fake.nfs) == 1
    it = items(c)["nfs", "/mnt/tank/a"]
    assert it["status"] == "foreign" and "made by a job" in it["note"]
    # one the connection wanted is still removed, as before
    save(c, nfs=[{"path": "/mnt/tank/a", "machines": ["web01"]}])
    run(c, "nas-apply", "nas")
    save(c)
    run(c, "nas-apply", "nas")
    assert c.fake.nfs == {}


def test_something_in_the_way_fails_the_step(c):
    machine(c)
    save(c)
    c.fake.add("tank/a", comments="mine")
    c.fake.do_sharing_nfs_create({"path": "/mnt/tank/a", "comment": "", "hosts": [], "networks": [], "ro": False,
                                  "enabled": True})
    job_with(c, {"path": "/mnt/tank/a", "comment": "x", "quota_gib": 3, "nfs": {"machines": ["web01"]}})
    j = run_def(c)
    assert j["status"] == "failed" and "take it over" in text(j)
    assert next(iter(c.fake.nfs.values()))["hosts"] == []
    # a dataset that was there keeps its settings: the step wants a place, not other settings
    c.fake.nfs.clear()
    j = run_def(c)
    assert j["status"] == "succeeded", text(j)
    assert states(c)["dataset", "tank/a"] == "foreign"
    # a machine without an address, a pool that is not there
    c.post("/api/vms", json={"name": "dhcp01"})
    for o in ({"path": "/mnt/tank/b", "nfs": {"machines": ["dhcp01"]}}, {"path": "/mnt/gone/b"}):
        job_with(c, o)
        assert run_def(c)["status"] == "failed", o


@pytest.mark.parametrize("options", [
    {}, {"path": "/etc"}, {"path": "/mnt/tank"}, {"path": "/mnt/tank/a b"}, {"path": "/mnt/tank/a", "nfs": {}},
    {"path": "/mnt/tank/a", "dataset": False}, {"path": "/mnt/tank/a", "nfs": {"machines": ["w"], "path": "/mnt/x/y"}},
    {"path": "/mnt/tank/a", "dataset": False, "quota_gib": 1, "nfs": {"everyone": True}},
    {"path": "/mnt/tank/" + "a" * 196},
    {"path": "/mnt/tank/a", "comment": "${x}"}, {"path": "/mnt/tank/a", "smb": {"name": "a/b"}}, {"nope": 1}])
def test_folders_that_are_refused(c, options):
    save(c)
    job_with(c, options, status=422)


def test_a_share_is_described_once(c):
    machine(c)
    save(c, nfs=[{"path": "/mnt/tank/a", "machines": ["web01"]}])
    a, b = ({"path": f"/mnt/tank/{n}", "nfs": {"machines": ["web01"]}} for n in "ab")
    assert "in the connection nas already" in job_with(c, a, status=422)["detail"]
    job_with(c, b)
    job_with(c, b)  # saving it again is fine
    assert "in the job shares already" in job_with(c, b, job="second", status=422)["detail"]
    assert "in the step" in job_with(c, b, b, status=422)["detail"]
    r = c.put("/api/job-defs/x", json={"id": "x", "stages": [{"name": "s", "steps": [
        {"name": "s", "action": "nas-share", "options": b}]}]})
    assert r.status_code == 422 and "needs the connection" in r.text


def test_a_dataset_has_one_quota(c):
    machine(c)
    save(c, datasets=[{"name": "tank/c", "quota_gib": 1}])
    job_with(c, {"path": "/mnt/tank/a", "nfs": {"machines": ["web01"]}}, job="plain")  # says nothing about the dataset
    job_with(c, {"path": "/mnt/tank/a", "quota_gib": 2})
    assert "another quota" in job_with(c, {"path": "/mnt/tank/a", "quota_gib": 3}, job="z", status=422)["detail"]
    assert "the connection nas" in job_with(c, {"path": "/mnt/tank/c", "quota_gib": 3}, job="z", status=422)["detail"]
    assert run_def(c, "plain")["status"] == "succeeded"
    assert items(c)["dataset", "tank/a"]["quota"] == 2 << 30
    # and the other way round: the connection cannot say what a job says already
    for cfg in ({"nfs": [{"path": "/mnt/tank/a", "machines": ["web01"]}]}, {"datasets": [{"name": "tank/a"}]}):
        r = c.put("/api/integrations/nas", json=conn(c.fake, config=cfg))
        assert r.status_code == 422 and "in the job" in r.json()["detail"], r.text


def test_a_step_leaves_the_datasets_above_alone(c):
    save(c, datasets=[{"name": "tank/a", "comment": "old"}])
    run(c, "nas-apply", "nas")
    save(c, datasets=[{"name": "tank/a", "comment": "new"}])
    job_with(c, {"path": "/mnt/tank/a/b"})
    j = run_def(c)
    assert j["status"] == "succeeded", text(j)
    got = states(c)
    assert got["dataset", "tank/a"] == "update" and got["dataset", "tank/a/b"] == "ok"


def test_a_new_share_keeps_the_settings_of_its_dataset(c):
    machine(c)
    save(c)
    job_with(c, {"path": "/mnt/tank/a", "quota_gib": 5})
    run_def(c)
    c.delete("/api/job-defs/shares")
    r = c.post("/api/integrations/nas/nas/share", json={"path": "/mnt/tank/a", "machines": ["web01"]})
    assert r.status_code == 200, r.text
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert items(c)["dataset", "tank/a"]["quota"] == 5 << 30 and len(c.fake.nfs) == 1


def test_a_share_is_a_jobs_from_the_moment_it_is_made(c, monkeypatch):
    from proxer.engine.nas import NasRunner
    from proxer.integrations import IntegrationError

    machine(c)
    save(c)
    job_with(c, {"path": "/mnt/tank/a", "nfs": {"machines": ["web01"]}})
    read, seen = NasRunner.read, []

    def once(p):
        seen.append(1)
        if len(seen) > 1:
            raise IntegrationError("gone", kind="connect")
        return read(p)

    monkeypatch.setattr(NasRunner, "read", staticmethod(once))
    assert run_def(c)["status"] == "failed" and len(c.fake.nfs) == 1
    assert [s["job"] for s in c.main.store.integration_state("nas")["nas_owned"]["nfs"]] == [True]


def test_a_move_that_cannot_be_written_loses_nothing(c, monkeypatch):
    machine(c)
    save(c, nfs=[{"path": "/mnt/tank/a", "machines": ["web01"]}])

    def full(*a, **k):
        raise OSError("no space left")

    for broken in ("save_jobdef", "save_integration"):
        with monkeypatch.context() as m:
            m.setattr(c.main.store, broken, full)
            assert c.post("/api/integrations/nas/nas/to-job").status_code == 500
        assert len(c.get("/api/integrations/nas").json()["config"]["nfs"]) == 1
        assert c.get("/api/job-defs/nas-shares").status_code == 404
    assert c.post("/api/integrations/nas/nas/to-job").status_code == 200


def test_the_shares_of_a_connection_move_into_a_job(c):
    machine(c)
    save(c, datasets=[{"name": "tank/a", "comment": "A", "quota_gib": 4, "compression": "zstd"}, {"name": "tank/b"},
                      {"name": "tank/v", "kind": "volume", "size_gib": 1}],
         nfs=[{"path": "/mnt/tank/a", "comment": "A", "machines": ["web01"], "access": "root"},
              {"path": "/mnt/tank/b", "comment": "other", "everyone": True}],
         smb=[{"name": "A", "path": "/mnt/tank/a", "comment": "A"}, {"name": "A2", "path": "/mnt/tank/a"}])
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    before = states(c)
    calls = len(c.fake.nfs), len(c.fake.smb), len(c.fake.datasets)
    r = c.post("/api/integrations/nas/nas/to-job")
    assert r.status_code == 200, r.text
    assert (r.json()["job"], r.json()["moved"]) == ("nas-shares", 6)
    cfg = c.get("/api/integrations/nas").json()["config"]
    assert [d["name"] for d in cfg["datasets"]] == ["tank/v"] and not cfg.get("nfs") and not cfg.get("smb")
    assert folders(c)[0] == {"path": "/mnt/tank/a", "comment": "A", "quota_gib": 4, "compression": "zstd",
                             "preset": "generic", "nfs": {"machines": ["web01"], "access": "root"},
                             "smb": {"name": "A", "purpose": "default"}}
    run(c, "nas-check", "nas")
    assert states(c) == before  # what is wanted is the same
    # and it stays when the job is deleted right away
    assert c.post("/api/integrations/nas/nas/to-job").status_code == 409
    c.delete("/api/job-defs/nas-shares")
    run(c, "nas-apply", "nas")
    assert (len(c.fake.nfs), len(c.fake.smb), len(c.fake.datasets)) == calls


def test_a_folder_from_the_storage_page(c):
    machine(c)
    save(c)
    url = "/api/integrations/nas/nas/folder"
    for n in "ab":
        r = c.post(url, json={"path": f"/mnt/tank/{n}", "nfs": {"machines": ["web01"]}})
        assert r.status_code == 200, r.text
    assert [s["job"] for s in r.json()["steps"]] == ["nas-shares"] * 2
    assert c.post(url, json={"path": "/mnt/tank/a", "nfs": {"everyone": True}}).status_code == 422
    assert run_def(c, "nas-shares")["status"] == "succeeded" and len(c.fake.nfs) == 2
    # a file somebody broke is not written over
    (c.ws / "jobs" / "nas-shares.yaml").write_text("stages: []\n")
    assert c.post(url, json={"path": "/mnt/tank/c"}).status_code == 409
