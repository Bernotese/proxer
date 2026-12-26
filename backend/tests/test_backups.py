"""Backups of the machines: the backup server's provider and settings, backup runs (vzdump), the overview and the
guided setup."""
from __future__ import annotations

import ssl
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fakepbs import FakePBS
from test_access import group
from test_access import vm as machine
from test_api import env, git, run, run_any  # noqa: F401 - env is a pytest fixture
from test_security import _login

from proxer import cli, integrations
from proxer.engine import backups as engine_backups
from proxer.engine.backups import fingerprint, host_command, overview, settings_diff
from proxer.engine.ssh import Result
from proxer.integrations import IntegrationError, instantiate
from proxer.integrations.http import tls_verify
from proxer.integrations.pbs import Keep, PbsConfig, Settings
from proxer.models import Integration, JobDef

DAY = 86400


def certificate(ca: bool = False) -> tuple[str, str]:
    """(certificate, key) like Proxmox Backup Server makes it: self-signed, for the name localhost."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


@pytest.fixture
def pbs():
    fake = FakePBS()
    integrations.TEST_TRANSPORT = fake.transport()
    yield fake
    integrations.TEST_TRANSPORT = None


@pytest.fixture
def c(env, pbs, monkeypatch):  # noqa: F811
    env.pbs = pbs
    r = env.post("/api/secrets", json={"name": "pbs/proxer", "kind": "password", "value": pbs.PASSWORD})
    assert r.status_code == 200, r.text
    return env


def conn(**config) -> dict:
    return {"id": "pbs", "type": "pbs", "endpoint": "https://10.0.0.50:8007",
            "credentials": {"secret": "pbs/proxer", "username": FakePBS.USER}, "config": config}


def save(c, status=200, **config):
    r = c.put("/api/integrations/pbs", json=conn(**config))
    assert r.status_code == status, r.text
    return r.json()


def add_vm(c, name, ip, vmid=None, **kw):
    """A machine in the workspace that is on Proxmox as well."""
    r = c.put(f"/api/vms/{name}", json=machine(name, ip, **({"vmid": vmid} if vmid else {}), **kw))
    assert r.status_code == 200, r.text
    if vmid:
        c.pve.add_vm(vmid, name, tags="proxer", status="running")
    return r.json()


def text(j):
    return "\n".join(j["log"]) if isinstance(j["log"], list) else j["log"]


def states(c):
    return {m["name"]: m["state"] for m in c.get("/api/backups?fresh=1").json()["machines"]}


# --- provider -------------------------------------------------------------------------------------------
def test_connection_test(pbs):
    p = instantiate(Integration(**conn()), pbs.PASSWORD)
    assert p.test() == "Proxmox Backup Server 4.2.16 reachable, datastore backup with 80 GiB free"
    assert p.capabilities == {"backup"}
    assert [x for x in pbs.calls if x[1] == "/access/ticket"][0][2]["username"] == "proxer@pbs"
    assert p.runs()["gc"]["next"] == 1798000000 and p.runs()["prune"] is None


def test_an_api_token_needs_no_login(pbs):
    p = instantiate(Integration(**conn()), pbs.PASSWORD, "proxer@pbs!proxer")
    p.test()
    assert not [x for x in pbs.calls if x[1] == "/access/ticket"]


def test_readable_problems(pbs):
    with pytest.raises(IntegrationError, match="credentials were refused") as e:
        instantiate(Integration(**conn()), "wrong").test()
    assert e.value.kind == "auth"
    with pytest.raises(IntegrationError, match="https://"):
        instantiate(Integration(**{**conn(), "endpoint": "http://10.0.0.50:8007"}), pbs.PASSWORD)
    pbs.perms = {"/system": {"Sys.Audit": 1}}
    with pytest.raises(IntegrationError, match="may not manage the datastore backup") as e:
        instantiate(Integration(**conn()), pbs.PASSWORD).test()
    assert e.value.kind == "permission"
    pbs.refuse["/config/prune"] = (400, f"parameter verification failed: {pbs.PASSWORD}")
    with pytest.raises(IntegrationError) as e:
        instantiate(Integration(**conn()), pbs.PASSWORD).settings()
    assert "parameter verification failed" in str(e.value) and pbs.PASSWORD not in str(e.value)


@pytest.mark.parametrize("data", [
    {"datastore": "ab"}, {"datastore": "a b c"}, {"storage": "1x"}, {"storage": "a;b"}, {"storage_user": "pve"},
    {"storage_user": "pve@pbs --x"}, {"gc_schedule": "daily; rm"}, {"keep": {"daily": 0, "weekly": 0, "monthly": 0}},
    {"machine": "Not A Name"}, {"unknown": 1}, {"storage_secret": "Not/a name"}])
def test_settings_that_are_refused(data):
    with pytest.raises(ValueError):
        PbsConfig.model_validate(data)


def test_the_servers_own_certificate_is_pinned():
    """It says localhost and is no CA: only the server that has the key may answer, whatever its address is."""
    def talk(pinned: str, cert: str, key: str, tmp) -> bool:
        (tmp / "s.pem").write_text(key + cert)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(tmp / "s.pem")
        ctx = tls_verify(Integration(**{**conn(), "tls": {"ca": pinned}}))
        a, b, x, y = ssl.MemoryBIO(), ssl.MemoryBIO(), None, None
        x = ctx.wrap_bio(a, b, server_hostname="10.0.0.50")
        y = server.wrap_bio(b, a, server_side=True)
        for _ in range(6):
            for side in (x, y):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLCertVerificationError:
                    return False
        return x.getpeercert(True) is not None

    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        mine, other, ca = certificate(), certificate(), certificate(ca=True)
        assert talk(mine[0], *mine, Path(d))
        assert not talk(mine[0], *other, Path(d))
        assert not talk(ca[0], *ca, Path(d))  # a CA still has to vouch for the right name


def test_fingerprint():
    pem, _ = certificate()
    fp = fingerprint(pem)
    assert fp and len(fp.split(":")) == 32 and fp == fp.lower()
    assert fingerprint(None) is None and fingerprint("-----BEGIN CERTIFICATE-----!-----END CERTIFICATE-----") is None


# --- settings of the datastore ------------------------------------------------------------------------------
def test_check_changes_nothing_and_apply_is_idempotent(c):
    save(c, keep={"daily": 5})
    j = run(c, "pbs-check", "pbs")
    assert j["status"] == "succeeded" and "retention job proxer-backup: missing" in text(j)
    assert c.pbs.writes() == []
    assert run(c, "pbs-apply", "pbs")["status"] == "succeeded"
    prune, verify = c.pbs.jobs["prune"][0], c.pbs.jobs["verify"][0]
    assert prune == {"id": "proxer-backup", "store": "backup", "schedule": "04:30", "keep-daily": 5, "keep-weekly": 4,
                     "keep-monthly": 3}
    assert verify["ignore-verified"] is True and verify["outdated-after"] == 30
    assert c.pbs.config["gc-schedule"] == "sat 05:30" and c.pbs.config["verify-new"] is True
    n = len(c.pbs.writes())
    j = run(c, "pbs-apply")
    assert "3 as wanted" in text(j) and len(c.pbs.writes()) == n
    row = next(i for i in c.get("/api/integrations").json()["integrations"] if i["id"] == "pbs")
    assert row["pbs_counts"]["ok"] == 3 and row["capabilities"] == ["backup"]


def test_apply_puts_a_changed_job_back(c):
    save(c)
    run(c, "pbs-apply")
    c.pbs.jobs["prune"][0].update({"keep-daily": 1, "keep-yearly": 9, "disable": True})
    assert "differs (keep-daily, keep-yearly, disable)" in text(run(c, "pbs-check"))
    run(c, "pbs-apply")
    assert c.pbs.jobs["prune"][0]["keep-daily"] == 7
    assert not {"keep-yearly", "disable"} & set(c.pbs.jobs["prune"][0])


def test_a_foreign_retention_job_is_reported_and_left_alone(c):
    save(c)
    c.pbs.jobs["prune"].append({"id": "mine", "store": "backup", "schedule": "daily", "keep-last": 1})
    c.pbs.jobs["verify"].append({"id": "other", "store": "elsewhere", "schedule": "daily"})
    j = run(c, "pbs-apply")
    assert "retention job mine: this retention job is not Proxer's" in text(j)
    assert c.pbs.jobs["prune"][0] == {"id": "mine", "store": "backup", "schedule": "daily", "keep-last": 1}
    assert not [p for _, p in c.pbs.writes() if p.endswith("/mine")]


def test_diff_knows_the_servers_defaults():
    cfg = PbsConfig()
    have = Settings(gc_schedule="sat 05:30", verify_new=True, prune=[
        {"id": "p", "schedule": "04:30", "keep-daily": 7, "keep-weekly": 4, "keep-monthly": 3}], verify=[
        {"id": "p", "schedule": "sun 06:30", "outdated-after": 30}])
    assert [i["status"] for i in settings_diff(cfg, have, "p")] == ["ok"] * 3


def test_one_broken_connection_does_not_stop_the_others(c):
    save(c)
    c.post("/api/secrets", json={"name": "pbs/old", "kind": "password", "value": "not it any more"})
    c.put("/api/integrations/two", json={**conn(), "id": "two",
                                         "credentials": {"secret": "pbs/old", "username": "x@pbs"}})
    j = run(c, "pbs-apply")
    assert j["status"] == "failed" and "the credentials were refused" in text(j)
    assert c.pbs.jobs["prune"]


def test_apply_pins_the_certificate_of_its_machine(c):
    pem, _ = certificate()
    add_vm(c, "pbs", 50, 150)
    save(c, machine="pbs")

    class Guest:
        def run(self, script, timeout=900):
            assert script == "cat /etc/proxmox-backup/proxy.pem"
            return Result(0, "noise\n" + pem, "")

    c.main.engine.connect = lambda vm, host: Guest()
    j = run(c, "pbs-apply", "pbs")
    assert j["status"] == "succeeded" and fingerprint(pem) in text(j)
    saved = c.main.store.get_integration("pbs")
    assert fingerprint(saved.tls.ca) == fingerprint(pem)
    commits = git(c.ws, "rev-list", "--count", "HEAD")
    run(c, "pbs-apply", "pbs")
    assert git(c.ws, "rev-list", "--count", "HEAD") == commits
    cmd = c.get("/api/backups/servers/pbs").json()["command"]
    assert fingerprint(pem) in cmd


def test_no_certificate_on_the_machine(c):
    add_vm(c, "pbs", 50, 150)
    save(c, machine="pbs")
    j = run(c, "pbs-apply", "pbs")
    assert j["status"] == "failed" and "was the module proxmox-backup-server applied there?" in text(j)


def test_a_plain_storage_needs_no_backup_server(env):  # noqa: F811
    """Without a connection the setup says for every storage of Proxmox that may hold backups what Proxer needs."""
    env.pve.storages.append({"storage": "nas-dir", "content": "backup,iso", "type": "nfs", "shared": 1, "active": 1})
    cmds = env.get("/api/backups/setup").json()["storage_commands"]
    assert list(cmds) == ["nas-dir"]
    lines = cmds["nas-dir"].splitlines()
    assert "VM.Backup" in lines[0] and "pvesm" not in cmds["nas-dir"]
    assert any(x.startswith("pveum acl modify /storage/nas-dir --tokens") for x in lines)
    # Proxmox hides a storage from Proxer that it may not use: its command is there for the asking
    more = env.get("/api/backups/setup?storage=hidden").json()["storage_commands"]
    assert "/storage/hidden " in more["hidden"] and "nas-dir" in more
    assert env.get("/api/backups/setup", params={"storage": "x; reboot"}).status_code == 422
    assert env.get("/api/backups?fresh=true").json()["storages"][0]["nodes"] == ["pve"]


def test_host_command():
    integ = Integration(**conn())
    cmd = host_command(integ, PbsConfig(), "proxer@pve!proxer=TOP-SECRET", "proxer")
    assert "TOP-SECRET" not in cmd
    assert cmd.splitlines()[1] == "pveum acl modify /pool/proxer --users proxer@pve --roles ProxerBackup"
    assert "--tokens 'proxer@pve!proxer'" in cmd
    assert cmd.splitlines()[-1] == ("pvesm add pbs pbs --server 10.0.0.50 --datastore backup --username pve@pbs "
                                    "--content backup --password")
    assert "/vms " in host_command(integ, PbsConfig(), None, None)
    # with a pinned certificate: a storage that is there already gets the new one and asks for no password
    pem, _ = certificate()
    last = host_command(Integration(**conn(), tls={"ca": pem}), PbsConfig(), None, None).splitlines()[-1]
    fp = fingerprint(pem)
    assert last.startswith(f"if grep -qxF 'pbs: pbs' /etc/pve/storage.cfg; then pvesm set pbs --fingerprint {fp}; ")
    assert last.endswith(f"--fingerprint {fp} --content backup --password; fi")


# --- backup runs ------------------------------------------------------------------------------------------------
@pytest.fixture
def fleet(c, monkeypatch):
    monkeypatch.setattr(engine_backups.time, "sleep", lambda s: threading.Event().wait(0.01))
    add_vm(c, "pbs", 50, 150)
    add_vm(c, "web01", 11, 101)
    add_vm(c, "new01", 12)
    save(c, machine="pbs")
    c.pve.storages.append({"storage": "pbs", "content": "backup", "type": "pbs", "shared": 1, "active": 1})
    return c


def test_backup_of_every_machine(fleet):
    c = fleet
    j = run(c, "vm-backup")
    assert j["status"] == "succeeded", text(j)
    assert "– pbs: skipped, the backup server cannot store a backup of itself" in text(j)
    assert "– new01: skipped, not on Proxmox yet" in text(j)
    assert "backup was done incrementally, reused 3.40 GiB (97%)" in text(j) and "✔ web01: backed up" in text(j)
    sent, = c.pve.data_for("POST", "/vzdump")
    assert sent == {"vmid": "101", "storage": "pbs", "mode": "snapshot", "remove": "0",
                    "notes-template": "{{guestname}}"}
    assert states(c) == {"pbs": "none", "web01": "ok", "new01": "none"}


def test_a_backup_on_a_plain_storage_is_packed(fleet):
    c = fleet
    c.pve.storages.append({"storage": "nas-dir", "content": "backup", "type": "nfs", "shared": 1, "active": 1})
    assert run(c, "vm-backup", "web01", storage="nas-dir")["status"] == "succeeded"
    assert c.pve.data_for("POST", "/vzdump")[-1]["compress"] == "zstd"


def test_a_storage_without_the_right_names_the_command(fleet, monkeypatch):
    """Proxmox refuses this before there is a task, unlike the missing right on the machine."""
    c = fleet
    monkeypatch.setattr(c.pve, "_vzdump", lambda _: httpx.Response(403, json={
        "data": None, "message": "Permission check failed (/storage/secret, Datastore.AllocateSpace)\n"}))
    j = run(c, "vm-backup", "web01", storage="secret")
    assert j["status"] == "failed"
    assert "no right to write to secret" in text(j) and "command of the setup" in text(j)


def test_a_failed_backup_does_not_stop_the_others(fleet):
    c = fleet
    add_vm(c, "web02", 13, 102)
    c.pve.backup_errors[101] = ("job errors", ["INFO: starting", "ERROR: Backup of VM 101 failed - no space left",
                                               *["INFO: x"] * 20])
    j = run(c, "vm-backup")
    assert j["status"] == "failed" and "✘ web01: the backup failed: Backup of VM 101 failed - no space left" in text(j)
    assert "✔ web02" in text(j)
    from proxer.notifications import run_events
    assert run_events(next(x for x in c.main.runner.all() if x.id == j["id"]), "failed")["backup_failed"] == ["web01"]


def test_missing_rights_say_what_to_do(fleet):
    fleet.pve.backup_errors[101] = ("Permission check failed (/vms/101, VM.Backup)", [])
    assert "run the command of the setup on the Proxmox host" in text(run(fleet, "vm-backup", "web01"))


@pytest.mark.parametrize("status,log,words", [
    ("job errors", ["ERROR: Backup of VM 101 failed - VM is locked (backup)"], "qm unlock"),
    ("unexpected status", ["INFO: adding notes to backup"], "ended without a result")])
def test_a_backup_that_was_cut_off(fleet, status, log, words):
    fleet.pve.backup_errors[101] = (status, log)
    assert words in text(run(fleet, "vm-backup", "web01"))


def test_only_proxers_own_machines_are_backed_up(fleet):
    c = fleet
    c.pve.vms[101]["config"]["tags"] = "other"
    assert "not managed by Proxer" in text(run(c, "vm-backup", "web01"))
    del c.pve.vms[101]
    assert "does not exist on Proxmox" in text(run(c, "vm-backup", "web01"))
    assert "not on Proxmox yet" in text(run(c, "vm-backup", "new01"))
    assert c.pve.data_for("POST", "/vzdump") == []


def test_containers_are_backed_up_like_vms(fleet):
    c = fleet
    r = c.put("/api/vms/ct01", json=machine("ct01", 14, vmid=201, type="container"))
    assert r.status_code == 200, r.text
    c.pve.add_ct(201, "ct01", tags="proxer;proxer-ct", status="running")
    j = run(c, "vm-backup", "ct01")
    assert j["status"] == "succeeded" and "✔ ct01: backed up" in text(j), text(j)
    assert states(c)["ct01"] == "ok"
    # the tag of Proxer's own container alone does not make it a machine
    c.pve.vms[201]["config"]["tags"] = "proxer"
    assert "container 201 'ct01' is not managed by Proxer" in text(run(c, "vm-backup", "ct01"))
    del c.pve.vms[201]
    c.pve.add_vm(201, "other", tags="proxer")
    assert "container 201 does not exist on Proxmox" in text(run(c, "vm-backup", "ct01"))
    assert len(c.pve.data_for("POST", "/vzdump")) == 1


def test_cancel_stops_the_backup(fleet):
    c = fleet
    c.pve.hold_backups = True

    def stop():
        for _ in range(400):
            if any(t["type"] == "vzdump" for t in c.pve.tasks.values()):
                break
            time.sleep(0.01)
        for j in c.main.runner.all():
            if j.status == "running":
                c.main.runner.cancel(j.id)

    t = threading.Thread(target=stop)
    t.start()
    j = run_any(c, "vm-backup")
    t.join()
    assert j["status"] == "cancelled", text(j)
    assert [t["status"] for t in c.pve.tasks.values() if t["type"] == "vzdump"] == ["stopped"]


def test_which_storage(c):
    add_vm(c, "web01", 11, 101)
    assert "set up backups first" in text(run(c, "vm-backup"))
    save(c)
    c.put("/api/integrations/two", json={**conn(storage="pbs2"), "id": "two"})
    assert "several backup storages (pbs, pbs2)" in text(run(c, "vm-backup"))
    c.pve.storages.append({"storage": "pbs2", "content": "backup", "type": "pbs"})
    assert run(c, "vm-backup", None, storage="pbs2")["status"] == "succeeded"
    assert c.post("/api/jobs", json={"action": "vm-backup", "options": {"storage": "a b"}}).status_code == 422


def test_as_a_job_step(fleet):
    c = fleet
    c.pve.vms[101]["status"] = "stopped"
    jd = {"id": "n", "name": "n", "stages": [{"name": "s", "steps": [
        {"name": "b", "action": "vm-backup", "hosts": {"all": True}}, {"name": "p", "action": "pbs-check"}]}]}
    assert JobDef.model_validate(jd) and c.put("/api/job-defs/n", json=jd).status_code == 200
    r = c.post("/api/job-defs/n/run", json={})
    for _ in range(400):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            break
        time.sleep(0.05)
    assert j["status"] == "succeeded", text(j)
    assert j["pipeline"]["stages"][0]["steps"][0]["host_status"]["web01"] == "succeeded"


# --- overview ------------------------------------------------------------------------------------------------------
def test_states(fleet):
    c, now = fleet, time.time()
    for i, name in enumerate(("fresh", "old", "bad", "none"), 2):
        add_vm(c, name, 20 + i, 200 + i)
    c.pve.add_backup(202, now - DAY, "pbs")
    c.pve.add_backup(203, now - 5 * DAY, "pbs")
    c.pve.add_backup(204, now - 2 * DAY, "pbs", verification={"state": "ok"})
    c.pve.add_backup(204, now - DAY, "pbs", verification={"state": "failed"})
    c.pve.add_backup(999, now, "pbs")
    assert states(c) == {"pbs": "none", "web01": "missing", "new01": "none", "fresh": "ok", "old": "overdue",
                         "bad": "failed", "none": "missing"}
    d = c.get("/api/backups").json()
    bad = next(m for m in d["machines"] if m["name"] == "bad")
    assert bad["count"] == 2 and bad["last"]["verified"] == "failed"
    c.pve.forbidden_storages.add("pbs")
    assert states(c)["web01"] == "unknown"
    c.pve.status_code = 500
    d = c.get("/api/backups?fresh=1").json()
    assert d["error"] and {m["state"] for m in d["machines"]} == {"none", "unknown"}


def test_covering_jobs(fleet):
    c = fleet
    step = {"name": "b", "action": "vm-backup", "hosts": {"names": ["web01"]}}
    for jid, extra in (("on", {}), ("off", {"enabled": False})):
        r = c.put(f"/api/job-defs/{jid}", json={"id": jid, "name": jid, "triggers": {"schedules": ["0 2 * * *"]},
                                                "stages": [{"name": "s", "steps": [step]}], **extra})
        assert r.status_code == 200, r.text
    d = {m["name"]: [j["id"] for j in m["jobs"]] for m in c.get("/api/backups").json()["machines"]}
    assert d == {"pbs": [], "web01": ["on"], "new01": []}


def test_a_shared_storage_counts_once(fleet):
    c = fleet
    seen = overview(c.main.engine, lambda _: True)
    assert [s["storage"] for s in seen["storages"]] == ["pbs"]


def test_limited_accounts_see_their_machines_only(fleet):
    c = fleet
    add_vm(c, "web02", 13, 102)
    c.post("/api/users", json={"name": "olga", "password": "olga-password", "role": "operator"})
    group(c, ["web01"], "read", "run")
    with _login(c, "olga", "olga-password") as olga:
        d = olga.get("/api/backups").json()
        assert [m["name"] for m in d["machines"]] == ["web01"] and d["connections"] == d["storages"] == []
        assert olga.get("/api/backups/setup").status_code == 403
        assert olga.get("/api/backups/servers/pbs").status_code == 403
        assert olga.post("/api/jobs", json={"action": "vm-backup"}).status_code == 403
        assert olga.post("/api/jobs", json={"action": "vm-backup", "target": "web02"}).status_code == 403
        assert olga.post("/api/jobs", json={"action": "pbs-apply"}).status_code == 403
        assert olga.post("/api/jobs", json={"action": "vm-backup", "target": "web01"}).status_code == 200


def test_state_of_the_server(fleet):
    c = fleet
    d = c.get("/api/backups/servers/pbs").json()
    assert d["version"] == "4.2.16" and d["datastore"]["dedup"] == 5.0 and d["report"] is None
    assert c.get("/api/backups/servers/none").status_code == 404
    c.pbs.down = True
    save(c, machine="pbs", warn_hours=30)
    assert c.get("/api/backups/servers/pbs").status_code == 502


# --- the guided setup ------------------------------------------------------------------------------------------------
SETUP = {"machine": {"name": "pbs", "address": "10.0.0.50/24", "gateway": "10.0.0.1"},
         "nfs": "nas.lab:/mnt/tank/pbs", "keep": {"daily": 14}}


@pytest.fixture
def ready(env, pbs, monkeypatch):  # noqa: F811
    """The workspace has the module; its steps do nothing here."""
    monkeypatch.setattr(engine_backups.time, "sleep", lambda s: threading.Event().wait(0.01))
    d = env.ws / "modules" / "proxmox-backup-server"
    d.mkdir(parents=True)
    (d / "module.yaml").write_text(
        "id: proxmox-backup-server\nname: PBS\ninputs:\n  datastore: {type: string, default: ''}\n"
        "  nfs: {type: string, default: ''}\n  password: {type: secret, default: '', required: true}\n"
        "  storage_password: {type: secret, default: '', required: true}\n"
        "steps:\n  - name: nothing\n    command: {cmd: 'true', unless: 'true'}\n")
    git(env.ws, "add", "-A")
    git(env.ws, "commit", "-qm", "module")
    env.pbs = pbs
    env.pve.add_image_template(9001, "debian-13", "debian-13")
    return env


def steps(c):
    s, = c.get("/api/backups/setup").json()["setups"]
    return {x["id"]: x["state"] for x in s["steps"]}, s


def test_setup_from_the_form_to_the_first_backup(ready):
    c = ready
    assert c.get("/api/backups/setup").json() == {"setups": [], "nas": [], "storage_commands": {}, "place": {
        "node": "pve", "storage": "local-lvm", "bridge": "vmbr0", "image": "debian-13", "image_ready": True}}
    r = c.post("/api/backups/setup", json=SETUP)
    assert r.status_code == 201, r.text
    assert r.json() == {"id": "pbs", "machine": "pbs", "job": "backup-setup", "schedule_job": "backup-machines"}
    vm = c.main.store.try_machine("pbs")
    assert vm.modules[0].inputs["nfs"] == "nas.lab:/mnt/tank/pbs" and vm.image == "debian-13"
    assert c.pve.vms.keys() == {9000, 9001}  # nothing happened on Proxmox yet
    c.pbs.down = True
    got, s = steps(c)
    assert got == {"machine": "todo", "server": "todo", "proxmox": "waiting", "job": "done", "backup": "waiting"}
    assert s["job"] == "backup-setup" and not s["done"]

    # the backup server that comes up has the generated password
    c.pbs.down = False
    type(c.pbs).PASSWORD, old = c.main.vault.get("pbs/proxer", actor="test"), type(c.pbs).PASSWORD
    try:
        pem, _ = certificate()
        plain = c.main.engine.connect

        def connect(vm, host):
            g = plain(vm, host)
            real = g.run
            g.run = lambda script, timeout=900: Result(0, pem, "") if "proxy.pem" in script else real(script, timeout)
            return g

        c.main.engine.connect = connect
        j = wait(c, c.post("/api/job-defs/backup-setup/run", json={}))
        assert j["status"] == "succeeded", text(j)
        assert c.pbs.jobs["prune"][0]["keep-daily"] == 14
        got, s = steps(c)
        assert got["machine"] == got["server"] == "done" and got["proxmox"] == "todo"
        # the machine alone is not enough: the first login failed, and the module never ran
        opened, vmid = c.main.engine.open, c.main.store.try_machine("pbs").vmid
        note = opened._load()
        opened.created("pbs", vmid)
        half, h = steps(c)
        assert half["machine"] == "todo"
        assert next(x for x in h["steps"] if x["id"] == "machine")["action"]["action"] == "deploy"
        opened._save(note)
        act = next(x for x in s["steps"] if x["id"] == "proxmox")["action"]
        assert act["secret"] == "pbs/proxmox" and "--fingerprint" in act["command"]
        password = c.main.vault.get("pbs/proxmox", actor="test")
        assert password not in str(s) + git(c.ws, "log", "-p") + text(j)

        # the command was run, but its first lines failed; then they went through as well
        c.pve.storages.append({"storage": "pbs", "content": "backup", "type": "pbs", "shared": 1, "active": 1})
        c.pve.permissions = {"/storage/pbs": {"Datastore.Audit": 1}}
        assert steps(c)[0]["proxmox"] == "error"
        c.pve.permissions = {"/pool/proxer": {"VM.Backup": 1}, "/vms": {"VM.Backup": 1}}
        got, _ = steps(c)
        assert got["proxmox"] == "done" and got["backup"] == "todo"
        add_vm(c, "web01", 11, 101)
        assert wait(c, c.post("/api/job-defs/backup-machines/run", json={}))["status"] == "succeeded"
        got, s = steps(c)
        assert set(got.values()) == {"done"} and s["done"]
    finally:
        type(c.pbs).PASSWORD = old


def wait(c, r):
    assert r.status_code == 200, r.text
    for _ in range(600):
        j = c.get(f"/api/jobs/{r.json()['id']}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_setup_with_a_nas(ready):
    c = ready
    nas = {"id": "nas", "type": "truenas", "endpoint": "https://10.0.0.9",
           "credentials": {"secret": "nas/key", "username": "proxer"},
           "config": {"datasets": [{"name": "tank/media"}]}}
    c.post("/api/secrets", json={"name": "nas/key", "kind": "token", "value": "1-abcdefghijkl"})
    r = c.put("/api/integrations/nas", json=nas)
    assert r.status_code == 200, r.text
    assert [n["id"] for n in c.get("/api/backups/setup").json()["nas"]] == ["nas"]
    body = {"machine": SETUP["machine"], "nas": "nas", "dataset": "tank/pbs", "quota_gib": 500}
    r = c.post("/api/backups/setup", json=body)
    assert r.status_code == 201, r.text
    cfg = c.main.store.get_integration("nas").config  # the job says what is built, not the connection
    assert [d["name"] for d in cfg["datasets"]] == ["tank/media"] and not cfg["nfs"]
    job = c.main.store.get_jobdef("backup-setup")
    assert [s.name for s in job.stages] == ["NAS", "Machine", "Backup server"]
    share, _, rules = [s for st in job.stages for s in st.steps]
    assert (share.action, share.target, share.options) == ("nas-share", "nas", {
        "path": "/mnt/tank/pbs", "comment": "Proxmox Backup Server", "quota_gib": 500,
        "nfs": {"machines": ["pbs"], "access": "root"}})
    assert rules.options == {"keep": {"last": 0, "daily": 7, "weekly": 4, "monthly": 3, "yearly": 0}}
    assert c.main.store.try_machine("pbs").modules[0].inputs["nfs"] == "10.0.0.9:/mnt/tank/pbs"
    states, s = steps(c)
    assert states["nas"] == "todo" and s["steps"][0]["action"] == {"kind": "job", "job": "backup-setup"}
    assert {"kind": "job", "id": "backup-setup"}.items() <= next(
        x for x in c.get("/api/usage/machine/pbs").json()["used_by"] if x["id"] == "backup-setup").items()
    # a second one would overwrite the first
    r = c.post("/api/backups/setup", json=body)
    assert r.status_code == 409 and "a connection 'pbs'" in r.json()["detail"]


@pytest.mark.parametrize("change", [
    {"nfs": None}, {"nas": "nas"}, {"nfs": "no-path"}, {"nfs": "a b:/x"}, {"nfs": "nas:/x y"}, {"schedule": "daily"},
    {"id": "9x"}, {"machine": {"name": "pbs", "address": "10.0.0.50"}}, {"machine": {"name": "P B S",
                                                                                     "address": "10.0.0.50/24"}},
    {"nfs": None, "nas": "gone", "dataset": "tank/pbs"}, {"nfs": None, "nas": "gone", "dataset": "tank"},
    {"machine": {"name": "pbs", "address": "nonsense"}}])
def test_a_refused_setup_writes_nothing(ready, change):
    c = ready
    head = git(c.ws, "rev-parse", "HEAD")
    r = c.post("/api/backups/setup", json={**SETUP, **change})
    assert r.status_code == 422, r.text
    assert git(c.ws, "rev-parse", "HEAD") == head and not c.main.vault.exists("pbs/proxer")


def test_setup_needs_the_right_to_write(ready):
    c = ready
    c.post("/api/users", json={"name": "vic", "password": "vic-password", "role": "viewer"})
    with _login(c, "vic", "vic-password") as vic:
        assert vic.post("/api/backups/setup", json=SETUP).status_code == 403


def test_retention_in_a_job_wins_and_survives_the_job(ready):
    c = ready
    assert c.post("/api/backups/setup", json=SETUP).status_code == 201
    store = c.main.store
    want = {"last": 0, "daily": 14, "weekly": 4, "monthly": 3, "yearly": 0}
    assert engine_backups.connections(store)[0][1].keep.model_dump() == want
    # a second place for the same rules is refused
    step = {"name": "rules", "action": "pbs-apply", "target": "pbs", "options": {"keep": {"daily": 1}}}
    r = c.put("/api/job-defs/other", json={"id": "other", "stages": [{"name": "s", "steps": [step]}]})
    assert r.status_code == 422 and "the job backup-setup" in r.json()["detail"]
    for bad in ({"keep": {"daily": -1}}, {"prune_schedule": "no; rm"}, {"keep": "${n}"}, {"storage": "x"},
                {"verify_new": None}):
        step["options"] = bad
        assert c.put("/api/job-defs/other", json={"id": "other", "stages": [
            {"name": "s", "steps": [step]}]}).status_code == 422, bad
    r = c.post("/api/jobs", json={"action": "pbs-apply", "target": "pbs", "options": {"keep": {"daily": 1}}})
    assert r.status_code == 422 and "not for one run" in r.text
    # who tidies up a finished setup job must not get another retention
    assert c.delete("/api/job-defs/backup-setup").status_code == 200
    assert store.get_integration("pbs").config["keep"] == want
    assert engine_backups.connections(store)[0][1].keep.model_dump() == want


def test_the_machine_is_in_use(fleet):
    d = fleet.get("/api/usage/machine/pbs")
    if d.status_code == 404:
        d = fleet.get("/api/usage/vm/pbs")
    assert "pbs" in d.text and "backup server" in d.text


def test_cli(monkeypatch):
    sent = []

    def answer(req):
        sent.append(req)
        return httpx.Response(200, json={})

    monkeypatch.setattr(cli, "_job", lambda args: sent.append(vars(args)) or 0)
    assert cli.main(["vm-backup", "web01", "--storage", "pbs"]) == 0 and cli.main(["pbs", "apply"]) == 0
    assert sent[0]["vm"] == "web01" and sent[1]["pbs_cmd"] == "apply"


def test_keep_needs_a_number():
    assert Keep(last=1, daily=0, weekly=0, monthly=0).last == 1
