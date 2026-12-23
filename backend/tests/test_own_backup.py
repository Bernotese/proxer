"""Backups of Proxer itself on the NAS: the NFS client against a fake server, the copy with its check and thinning
out, restoring from the share, and the routes that set it up."""
import io
import os

import pytest
from fakenfs import FakeNfs
from test_api import env, run  # noqa: F401 - env is a pytest fixture
from test_truenas import c, items, nas, save, tls  # noqa: F401 - pytest fixtures

from proxer import config, nasbackup, nfs3
from proxer.models import OwnBackup
from proxer.nfs3 import NfsError, Share

SHARE = "127.0.0.1:/mnt/tank/proxer"
NAME = "proxer-20260101-0300{:02}.tar.gz.enc"


@pytest.fixture
def nfs(monkeypatch):
    fake = FakeNfs()
    monkeypatch.setattr(nfs3, "PORTMAP_PORT", fake.port)
    yield fake
    fake.close()


@pytest.fixture
def archive(tmp_path):
    p = tmp_path / NAME.format(50)
    p.write_bytes(os.urandom(200_000))
    return p


# --- the client ---------------------------------------------------------------------------------------
def test_files_go_there_and_come_back(nfs):
    data = os.urandom(3 * nfs3.CHUNK + 5)
    nfs.short = 40_000  # a server may take less than it was given
    with Share("127.0.0.1", "/mnt/tank/proxer") as s:
        assert s.write("a", io.BytesIO(data)) == len(data)
        assert s.write("empty", io.BytesIO(b"")) == 0
        assert b"".join(s.read("a")) == data and b"".join(s.read("empty")) == b""
        s.rename("a", "b")
        for plain in (False, True):
            nfs.plain_list = plain
            assert [(e.name, e.size) for e in s.list()] == [("b", len(data)), ("empty", 0)]
        s.remove("b")
        with pytest.raises(NfsError, match="removing b: no such file"):
            s.remove("b")
    assert nfs.modes["a"] == 0o600


def test_a_busy_server_is_asked_again_and_a_restart_is_no_success(nfs, monkeypatch):
    monkeypatch.setattr(nfs3.time, "sleep", lambda s: None)
    nfs.fail[8] = [nfs3.JUKEBOX, nfs3.JUKEBOX]
    with Share("127.0.0.1", "/mnt/tank/proxer") as s:
        s.write("a", io.BytesIO(b"x"))
        nfs.restart = True
        with pytest.raises(NfsError, match="restarted"):
            s.write("a", io.BytesIO(b"x"))
        nfs.fail[7] = [28]
        with pytest.raises(NfsError, match="no space left"):
            s.write("a", io.BytesIO(b"x"))


def test_a_closed_share_names_the_address_to_let_in(nfs):
    nfs.exports["/mnt/tank/proxer"] = "closed"
    with pytest.raises(NfsError, match=r"not open to this address \(127\.0\.0\.1\)"):
        Share("127.0.0.1", "/mnt/tank/proxer")


def test_what_is_a_share():
    assert nfs3.split("nas.lab:/mnt/tank/a/") == ("nas.lab", "/mnt/tank/a")
    assert nfs3.split("[2001:db8::1]:/mnt/a") == ("2001:db8::1", "/mnt/a")
    for bad in ("/mnt/a", "nas:mnt", "nas lab:/mnt/a", ":/mnt"):
        with pytest.raises(ValueError):
            nfs3.split(bad)
    assert OwnBackup(nfs="nas.lab:/mnt/tank/a/").nfs == "nas.lab:/mnt/tank/a"
    with pytest.raises(ValueError):
        OwnBackup(nfs="/mnt/tank/a")


# --- the copy -----------------------------------------------------------------------------------------
def test_copy_checks_it_and_thins_out_only_its_own_files(nfs, archive):
    old = [NAME.format(i) for i in range(4)]
    others = ["notes.txt", NAME.format(5) + "\n", "proxer-old.tar.gz.enc", "proxer-20260101-030000.tar.gz"]
    left, fresh = f".{NAME.format(1)}.part", ".proxer-29990101-000000.tar.gz.enc.part"
    nfs.files = dict.fromkeys([*old, *others, left, fresh], b"x")
    out = nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=3), "me")
    assert out == {"file": archive.name, "size": 200_000, "copies": 3, "error": None}
    assert nfs.files[archive.name] == archive.read_bytes()
    assert set(nfs.files) == {archive.name, *old[2:], *others, fresh, nasbackup.OWNER}
    nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=0), "me")
    assert set(old[2:]) < set(nfs.files)


def test_a_damaged_copy_removes_nothing_and_never_gets_its_name(nfs, archive):
    nfs.files, nfs.damage = {NAME.format(1): b"x"}, True
    with pytest.raises(NfsError, match="differs"):
        nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=1), "me")
    assert NAME.format(1) in nfs.files and archive.name not in nfs.files


def test_a_folder_belongs_to_one_proxer(nfs, archive):
    nasbackup.copy(archive, OwnBackup(nfs=SHARE), "me")
    nfs.files[NAME.format(1)] = b"x"
    before = dict(nfs.files)
    with pytest.raises(NfsError, match="another Proxer"):
        nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=1), "you")
    assert nfs.files == before
    nfs.files[nasbackup.OWNER] = b""  # writing it was interrupted
    assert nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=1), "you")["copies"] == 1


def test_old_copies_that_stay_are_no_failed_copy(nfs, archive):
    nfs.files, nfs.fail[12] = {NAME.format(1): b"x"}, [13]
    out = nasbackup.copy(archive, OwnBackup(nfs=SHARE, keep=1), "me")
    assert archive.name in nfs.files and "old ones were not removed" in out["error"]


def test_a_plain_archive_stays_here(nfs, tmp_path):
    p = tmp_path / "proxer-20260101-030000.tar.gz"
    p.write_bytes(b"x")
    with pytest.raises(ValueError, match="not encrypted"):
        nasbackup.copy(p, OwnBackup(nfs=SHARE), "me")
    assert nfs.calls == [] and nfs.files == {}


def test_fetch_takes_the_newest_or_the_named_one(nfs, tmp_path):
    nfs.files = {NAME.format(1): b"one", NAME.format(2): b"two", "zzz": b""}
    assert nasbackup.fetch(SHARE, tmp_path).read_bytes() == b"two"
    assert nasbackup.fetch(f"{SHARE}/{NAME.format(1)}", tmp_path).read_bytes() == b"one"
    nfs.files = {}
    with pytest.raises(ValueError, match="holds no backup"):
        nasbackup.fetch(SHARE, tmp_path)
    assert nasbackup.is_source(SHARE) and not nasbackup.is_source("/var/lib/x.tar.gz.enc")


# --- routes, job step, restore ----------------------------------------------------------------------------
@pytest.fixture
def own(c, nfs, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("PROXER_BACKUP_DIR", str(tmp_path / "backups"))
    config.BACKUP_PASSPHRASE_FILE.write_text("correct horse battery\n")
    c.nfs = nfs
    return c


def test_set_up_on_the_nas_then_copy(own):
    assert own.get("/api/own-backup").json()["target"] == {"nfs": "", "keep": 30}
    save(own)
    r = own.post("/api/own-backup/target", json={"nas": "nas", "dataset": "tank/proxer", "keep": 2})
    assert r.status_code == 200, r.text
    assert r.json()["apply"] == "nas" and r.json()["target"] == {"nfs": SHARE, "keep": 2}
    share = own.get("/api/integrations/nas").json()["config"]["nfs"][0]
    assert (share["path"], share["clients"], share["access"]) == ("/mnt/tank/proxer", ["127.0.0.1"], "root")
    assert own.fake.nfs == {}  # nothing on the NAS before the run
    assert run(own, "nas-apply", "nas")["status"] == "succeeded"
    share = next(iter(own.fake.nfs.values()))
    assert (share["path"], share["hosts"], share["maproot_user"]) == ("/mnt/tank/proxer", ["127.0.0.1"], "root")
    r = own.post("/api/own-backup/run")
    assert r.status_code == 200, r.text
    assert r.json()["last"]["ok"] and r.json()["last"]["copies"] == 1 and r.json()["local"]["count"] == 1
    assert shares(own) == {}  # not offered to machines
    assert r.json()["managed"] == {"nas": "nas", "dataset": "tank/proxer"}
    assert [n for n in own.nfs.files if n != nasbackup.OWNER] == [r.json()["local"]["newest"]["file"]]
    # a settings form from before this setting must not switch it off
    s = own.get("/api/settings").json()
    del s["own_backup"]
    assert own.put("/api/settings", json=s).json()["own_backup"]["nfs"] == SHARE


def test_the_share_of_the_backups_is_for_proxer_only(own, monkeypatch):
    from proxer import own_backup_api

    own.post("/api/vms", json={"name": "web01", "networks": [{"mode": "static", "address": "192.168.1.5/24"}]})
    save(own)
    target = {"nas": "nas", "dataset": "tank/proxer"}
    assert own.post("/api/own-backup/target", json=target).status_code == 200
    r = own.post("/api/integrations/nas/nas/share", json={"path": "/mnt/tank/proxer", "machines": ["web01"]})
    assert r.status_code == 409 and "for Proxer only" in r.json()["detail"]
    # a new address takes the place of the old one
    monkeypatch.setattr(own_backup_api, "own_address", lambda host: "10.0.0.9")
    assert own.post("/api/own-backup/target", json=target).status_code == 200
    assert own.get("/api/integrations/nas").json()["config"]["nfs"][0]["clients"] == ["10.0.0.9"]
    # a share that others may mount is not taken, and stays as it is
    r = own.post("/api/integrations/nas/nas/share", json={"path": "/mnt/tank/apps", "machines": ["web01"]})
    assert r.status_code == 200
    r = own.post("/api/own-backup/target", json={"nas": "nas", "dataset": "tank/apps"})
    assert r.status_code == 409 and "open to others" in r.json()["detail"]
    assert own.get("/api/own-backup").json()["target"]["nfs"] == SHARE


def test_a_failed_copy_is_told_and_the_archive_stays(own, monkeypatch):
    from proxer.main import notifier

    told = []
    monkeypatch.setattr(notifier, "emit", lambda event, msg: told.append((event, msg.title)))
    assert own.post("/api/own-backup/target", json={"nfs": SHARE}).status_code == 200
    own.nfs.exports.clear()
    r = own.post("/api/own-backup/run")
    assert told == [("backup_failed", "Backup failed: Proxer itself")]
    assert r.status_code == 502 and "on this machine only" in r.json()["detail"]
    state = own.get("/api/own-backup").json()
    assert state["local"]["count"] == 1 and not state["last"]["ok"] and "not open" in state["last"]["error"]


def test_no_share_without_encryption_or_with_a_bad_target(own):
    for body in ({}, {"nas": "nas"}, {"nas": "nas", "dataset": "tank/a", "nfs": SHARE}, {"nfs": "/mnt/x"}):
        assert own.post("/api/own-backup/target", json=body).status_code == 422
    save(own)
    r = own.post("/api/own-backup/target", json={"nas": "nas", "dataset": "gone/a"})
    assert r.status_code == 409 and "no pool 'gone'" in r.json()["detail"]
    config.BACKUP_PASSPHRASE_FILE.unlink()
    r = own.post("/api/own-backup/target", json={"nfs": SHARE})
    assert r.status_code == 422 and "not encrypted" in r.json()["detail"]


def test_the_backup_step_of_a_job_copies_too(own):
    from proxer.main import store
    from proxer.pipelines import run_backup

    own.post("/api/own-backup/target", json={"nfs": SHARE})
    res = run_backup(store.root)
    assert res["status"] == "succeeded" and res["copy"]["copies"] == 1


def test_restore_from_the_share(own, monkeypatch, tmp_path, capsys):
    from proxer import cli

    own.post("/api/own-backup/target", json={"nfs": SHARE})
    own.post("/api/own-backup/run")
    fresh = tmp_path / "new" / "workspace"
    monkeypatch.setattr(config, "WORKSPACE", fresh)
    assert cli._restore(SHARE, force=True) == 0
    assert (fresh / "proxer.yaml").exists()
    assert not list(fresh.parent.glob(".restore-*"))
    own.nfs.files[NAME.format(1).replace("2026", "2999")] = b"\x1f\x8b plain"
    capsys.readouterr()
    assert cli._restore(SHARE, force=True) == 1
    assert "not an encrypted backup" in capsys.readouterr().err
    own.nfs.exports.clear()
    assert cli._restore(SHARE, force=True) == 1
    assert "not open" in capsys.readouterr().err


def test_a_share_is_recognised_in_a_folder_the_user_may_not_read(monkeypatch):
    """`proxer restore nas:/share` typed in /root: the command runs as the user proxer, who cannot look there."""
    def refused(self, **k):
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(nasbackup.Path, "exists", refused)
    assert nasbackup.is_source(SHARE) and not nasbackup.is_source("/root/x.tar.gz.enc")


# --- NFS shares and updates of the NAS --------------------------------------------------------------------
def shares(c, machine=None):  # noqa: F811
    r = c.get("/api/nas-shares", params={"machine": machine} if machine else {})
    assert r.status_code == 200, r.text
    return {s["path"]: s for s in r.json()["shares"]}


def test_shares_for_a_machine(c):  # noqa: F811
    c.post("/api/vms", json={"name": "web01", "networks": [{"mode": "static", "address": "192.168.1.5/24"}]})
    c.post("/api/vms", json={"name": "dhcp01"})
    c.fake.add("tank/media")
    c.fake.add("tank/foreign")
    base = {"comment": "", "ro": False, "enabled": True}
    c.fake.do_sharing_nfs_create({**base, "path": "/mnt/tank/foreign", "hosts": ["192.168.1.9"], "networks": []})
    c.fake.do_sharing_nfs_create({**base, "path": "/mnt/tank/media", "hosts": [], "networks": ["192.168.1.0/24"]})
    save(c, datasets=[{"name": "tank/new"}], nfs=[{"path": "/mnt/tank/new", "machines": ["web01"]}])
    got = shares(c, "web01")
    assert {p: (s["state"], s["open"], s["managed"]) for p, s in got.items()} == {
        "/mnt/tank/foreign": ("shared", "no", False), "/mnt/tank/media": ("shared", "yes", False),
        "/mnt/tank/new": ("planned", "pending", True)}
    assert got["/mnt/tank/media"]["source"] == "127.0.0.1:/mnt/tank/media"
    assert {s["open"] for s in shares(c, "dhcp01").values()} == {"unknown"}
    assert {s["open"] for s in shares(c).values()} == {None}
    # an unprivileged container cannot mount any of them, and that is said before it is tried
    ct = {"type": "container", "networks": [{"mode": "static", "address": "192.168.1.7/24"}],
          "modules": [{"id": "nfs", "inputs": {"mounts": "nas:/a /mnt/a"}}]}
    assert c.post("/api/vms", json={"name": "ct01", **ct}).status_code == 201
    assert "cannot mount NFS" in c.get("/api/nas-shares?machine=ct01").json()["problem"]
    assert c.get("/api/nas-shares?machine=web01").json()["problem"] is None
    told = c.get("/api/vms/ct01").json()["module_warnings"]
    assert any("cannot mount NFS" in w for w in told)


def test_a_share_for_a_machine_with_its_dataset(c):  # noqa: F811
    c.post("/api/vms", json={"name": "web01", "networks": [{"mode": "static", "address": "192.168.1.5/24"}]})
    c.post("/api/vms", json={"name": "web02", "networks": [{"mode": "static", "address": "192.168.1.6/24"}]})
    c.post("/api/vms", json={"name": "dhcp01"})
    save(c)

    def share(path, *machines):
        return c.post("/api/integrations/nas/nas/share", json={"path": path, "machines": machines})

    assert share("/mnt/tank/apps/data", "web01").status_code == 200
    assert run(c, "nas-apply", "nas")["status"] == "succeeded"
    assert {"tank/apps", "tank/apps/data"} <= set(c.fake.datasets)
    assert shares(c, "web01")["/mnt/tank/apps/data"]["open"] == "yes"
    # a second machine is added to the same share, and only that
    before = c.get("/api/integrations/nas").json()["config"]
    assert share("/mnt/tank/apps/data", "web02", "web01").status_code == 200
    after = c.get("/api/integrations/nas").json()["config"]
    assert after["nfs"][0]["machines"] == ["web01", "web02"] and after["datasets"] == before["datasets"]
    assert share("/mnt/tank/x", "nobody").status_code == 404
    assert share("/mnt/tank/x", "dhcp01").status_code == 409
    assert share("/mnt/gone/x", "web01").status_code == 409
    assert share("/mnt/tank/a b", "web01").status_code == 422
    # one that is on the NAS and not Proxer's is not touched
    c.fake.add("tank/foreign")
    c.fake.do_sharing_nfs_create({"path": "/mnt/tank/foreign", "comment": "", "hosts": [], "networks": [],
                                  "ro": False, "enabled": True})
    r = share("/mnt/tank/foreign", "web01")
    assert r.status_code == 409 and "take it over" in r.json()["detail"]


def test_a_share_that_is_not_ours_or_off_or_not_applied(c):  # noqa: F811
    c.post("/api/vms", json={"name": "web01", "networks": [{"mode": "static", "address": "192.168.1.5/24"}]})
    c.fake.add("tank/media")
    c.fake.do_sharing_nfs_create({"path": "/mnt/tank/media", "comment": "", "hosts": ["192.168.1.9"], "networks": [],
                                  "ro": False, "enabled": True})
    save(c, datasets=[{"name": "tank/off"}], nfs=[
        {"path": "/mnt/tank/media", "machines": ["web01"]},
        {"path": "/mnt/tank/off", "machines": ["web01"], "enabled": False}])
    for path, why in (("/mnt/tank/media", "take it over"), ("/mnt/tank/off", "switched off")):
        r = c.post("/api/integrations/nas/nas/share", json={"path": path, "machines": ["web01"]})
        assert r.status_code == 409 and why in r.json()["detail"]
    off = shares(c, "web01")["/mnt/tank/off"]
    assert (off["state"], off["open"]) == ("disabled", "no")
    # the last check knows how the share is, not only how it is wanted
    run(c, "nas-check", "nas")
    c.fake.login_answer = "EXPIRED"
    assert shares(c, "web01")["/mnt/tank/media"]["open"] == "pending"


def test_a_nas_that_is_away_shows_the_shares_of_the_last_check(c):  # noqa: F811
    c.fake.add("tank/media")
    c.fake.do_sharing_nfs_create({"path": "/mnt/tank/media", "comment": "", "hosts": [], "networks": [],
                                  "ro": False, "enabled": True})
    save(c)
    run(c, "nas-check", "nas")
    c.fake.login_answer = "EXPIRED"
    r = c.get("/api/nas-shares").json()
    assert "expired" in r["nas"][0]["error"] and [s["path"] for s in r["shares"]] == ["/mnt/tank/media"]


def test_updates_of_the_nas_are_asked_for_every_few_hours_only(c):  # noqa: F811
    save(c)
    asked = lambda: [m for m, _ in c.fake.calls].count("update.status")  # noqa: E731
    row = c.get("/api/nas-updates").json()["nas"][0]
    assert (row["version"], row["available"], row["url"]) == ("TrueNAS-25.10.9", "25.10.10", "https://example.com/n")
    c.get("/api/nas-updates")
    assert asked() == 1
    c.fake.answers["update.status"] = {"code": "NORMAL", "error": None, "status": {"new_version": None}}
    assert c.get("/api/nas-updates?fresh=true").json()["nas"][0]["available"] is None and asked() == 2
    c.fake.answers["update.status"] = {"code": "ERROR", "error": {"reason": "no route"}, "status": None}
    row = c.get("/api/nas-updates?fresh=true").json()["nas"][0]
    assert row["error"] and row["version"] == "TrueNAS-25.10.9"
    c.fake.login_answer = "EXPIRED"
    row = c.get("/api/nas-updates?fresh=true").json()["nas"][0]
    assert "expired" in row["error"] and row["version"] == "TrueNAS-25.10.9"
    assert not [m for m in c.fake.calls if m[0].startswith("update.") and m[0] != "update.status"]
