"""Encrypted backups: format, passphrase file, restore, retention, doctor, CLI."""
from __future__ import annotations

import io
import tarfile

import pytest

from proxer import backup, cli, config
from proxer.doctor import backup_check


@pytest.fixture(autouse=True)
def cheap_scrypt(monkeypatch):
    monkeypatch.setattr(backup, "_LOG2_N", 12)  # the real cost (128 MiB) for every test would only be slow


@pytest.fixture
def site(tmp_path):
    ws, etc = tmp_path / "ws", tmp_path / "etc"
    (ws / "vms").mkdir(parents=True)
    etc.mkdir()
    (ws / "vms" / "web.yaml").write_text("name: web\n")
    (etc / "secrets.env").write_text("PROXMOX_VE_API_TOKEN=top-secret-token\n")
    (etc / "proxer.env").write_text("X=1\n")
    return ws, etc, tmp_path


def _encrypted(site, **kw):
    ws, etc, tmp = site
    pf = etc / "backup.pass"
    if not pf.exists():
        backup.set_passphrase(pf, "correct horse battery")
    return backup.create_backup(ws, etc, tmp / "b", passphrase_file=pf, **kw)


def test_round_trip(site):
    ws, etc, tmp = site
    out = _encrypted(site)
    assert out.name.endswith(".tar.gz.enc") and out.stat().st_mode & 0o777 == 0o600
    raw = out.read_bytes()
    assert raw.startswith(b"PROXERBK\x01\x01") and backup.is_encrypted(out)
    assert b"top-secret-token" not in raw and b"web.yaml" not in raw and b"\x1f\x8b" != raw[:2]
    ws2, etc2 = tmp / "ws2", tmp / "etc2"
    backup.restore_backup(out, ws2, etc2, passphrase="correct horse battery")
    assert (ws2 / "vms" / "web.yaml").read_text() == "name: web\n"
    assert (etc2 / "secrets.env").read_text() == "PROXMOX_VE_API_TOKEN=top-secret-token\n"
    # the passphrase never travels with the archive, and no decrypted copy is left behind
    assert not (etc2 / "backup.pass").exists() and not (etc2 / "proxer.env").exists()
    assert not list(tmp.glob(".restore-*"))


def test_passphrase_file_elsewhere_in_the_config_dir_is_left_out(site):
    ws, etc, tmp = site
    (etc / "keys").mkdir()
    pf = etc / "keys" / "bk"
    backup.set_passphrase(pf, "correct horse battery")
    out = backup.create_backup(ws, etc, tmp / "b", passphrase_file=pf)
    backup.restore_backup(out, tmp / "ws2", tmp / "etc2", passphrase="correct horse battery")
    assert (tmp / "etc2" / "secrets.env").exists() and not (tmp / "etc2" / "keys" / "bk").exists()


def test_many_frames_stream(site, monkeypatch):
    ws, etc, tmp = site
    monkeypatch.setattr(backup, "_CHUNK", 1024)
    import os
    blob = os.urandom(20_000)  # does not compress: about twenty frames
    (ws / "blob.bin").write_bytes(blob)
    out = _encrypted(site)
    backup.restore_backup(out, tmp / "ws2", tmp / "etc2", passphrase="correct horse battery")
    assert (tmp / "ws2" / "blob.bin").read_bytes() == blob


def test_empty_plaintext_and_exact_chunk():
    for size in (0, 1, backup._CHUNK, backup._CHUNK + 1):
        raw = io.BytesIO()
        w = backup._EncryptingWriter(raw, "pw-pw-pw-pw-pw")
        w.write(b"x" * size)
        w.close()
        dst = io.BytesIO()
        backup.decrypt_archive(io.BytesIO(raw.getvalue()), dst, "pw-pw-pw-pw-pw")
        assert dst.getvalue() == b"x" * size


def test_wrong_passphrase_changes_nothing(site):
    ws, etc, tmp = site
    out = _encrypted(site)
    (ws / "vms" / "web.yaml").write_text("current\n")
    with pytest.raises(backup.WrongPassphrase, match="wrong passphrase"):
        backup.restore_backup(out, ws, etc, force=True, passphrase="not the passphrase")
    with pytest.raises(backup.PassphraseRequired, match="encrypted"):
        backup.restore_backup(out, ws, etc, force=True)
    assert (ws / "vms" / "web.yaml").read_text() == "current\n"
    assert not list(tmp.glob(".restore-*"))


def test_tampered_archive_changes_nothing(site, monkeypatch):
    ws, etc, tmp = site
    monkeypatch.setattr(backup, "_CHUNK", 64)
    out = _encrypted(site)
    good = out.read_bytes()
    (ws / "vms" / "web.yaml").write_text("current\n")
    hs = backup._HEADER.size
    frame = hs + 4 + 64 + 16  # one full frame
    cases = {
        "flipped byte in a later frame": good[:frame + 10] + bytes([good[frame + 10] ^ 1]) + good[frame + 11:],
        "flipped byte in the salt": good[:20] + bytes([good[20] ^ 1]) + good[21:],
        "flipped chunk size": good[:hs - 1] + bytes([good[hs - 1] ^ 1]) + good[hs:],
        "cut off": good[:-30],
        "cut at a frame border": good[:frame],
        "first frame dropped": good[:hs] + good[frame:],
        "frames swapped": good[:hs] + good[frame:2 * frame - hs] + good[hs:frame] + good[2 * frame - hs:],
        "data appended": good + b"x",
        "only a header": good[:hs],
    }
    for what, data in cases.items():
        out.write_bytes(data)
        with pytest.raises(ValueError, match="nothing was changed|damaged|cut off"):
            backup.restore_backup(out, ws, etc, force=True, passphrase="correct horse battery")
        assert (ws / "vms" / "web.yaml").read_text() == "current\n", what
        assert not list(tmp.glob(".restore-*")), what
    out.write_bytes(good)
    backup.restore_backup(out, ws, etc, force=True, passphrase="correct horse battery")
    assert (ws / "vms" / "web.yaml").read_text() == "name: web\n"


def test_header_cost_limits():
    raw = io.BytesIO()
    w = backup._EncryptingWriter(raw, "pw-pw-pw-pw-pw")
    w.close()
    data = bytearray(raw.getvalue())
    data[10] = 40  # log2(N): would need terabytes
    with pytest.raises(ValueError, match="damaged header"):
        backup.decrypt_archive(io.BytesIO(bytes(data)), io.BytesIO(), "pw-pw-pw-pw-pw")
    data[8] = 9
    with pytest.raises(ValueError, match="cannot read"):
        backup.decrypt_archive(io.BytesIO(bytes(data)), io.BytesIO(), "pw-pw-pw-pw-pw")


def test_plain_archive_without_passphrase_file_and_old_archives_restore(site):
    ws, etc, tmp = site
    pf = etc / "backup.pass"
    out = backup.create_backup(ws, etc, tmp / "b", passphrase_file=pf)  # no file: plain, as before
    assert out.name.endswith(".tar.gz") and not backup.is_encrypted(out)
    with tarfile.open(out) as tar:
        assert "workspace/vms/web.yaml" in tar.getnames()
    # a plain archive restores with or without a passphrase at hand
    backup.restore_backup(out, tmp / "ws2", tmp / "etc2")
    backup.restore_backup(out, tmp / "ws3", tmp / "etc3", passphrase="whatever it is")
    assert (tmp / "ws3" / "vms" / "web.yaml").read_text() == "name: web\n"


def test_an_empty_passphrase_file_fails_instead_of_writing_a_plain_archive(site):
    ws, etc, tmp = site
    (etc / "backup.pass").write_text("\n")
    with pytest.raises(ValueError, match="empty"):
        backup.create_backup(ws, etc, tmp / "b", passphrase_file=etc / "backup.pass")
    assert not list((tmp / "b").glob("*")) if (tmp / "b").exists() else True


def test_retention_counts_plain_and_encrypted_together(site, monkeypatch):
    ws, etc, tmp = site
    dest = tmp / "b"
    dest.mkdir()
    for n in ("proxer-20260101-000000.tar.gz", "proxer-20260102-000000.tar.gz.enc",
              "proxer-20260103-000000.tar.gz", "proxer-20260104-000000.tar.gz.enc", "notes.txt"):
        (dest / n).write_text("x")
    out = _encrypted(site, keep=3)
    assert sorted(p.name for p in dest.iterdir()) == sorted(
        ["proxer-20260103-000000.tar.gz", "proxer-20260104-000000.tar.gz.enc", out.name, "notes.txt"])
    (etc / "backup.pass").unlink()
    plain = backup.create_backup(ws, etc, dest, keep=1, passphrase_file=etc / "backup.pass")
    assert [p.name for p in backup.archives(dest)] == [plain.name]  # also within the same second
    backup.create_backup(ws, etc, dest, keep=0)
    assert len(backup.archives(dest)) >= 1 and (dest / "notes.txt").exists()


def test_set_passphrase(tmp_path):
    pf = tmp_path / "etc" / "backup.pass"
    made = backup.set_passphrase(pf)
    assert len(made) == 35 and made.count("-") == 5 and backup.read_passphrase(pf) == made
    assert pf.stat().st_mode & 0o777 == 0o600
    assert backup.generate_passphrase() != made
    with pytest.raises(FileExistsError, match="--force"):
        backup.set_passphrase(pf, "another passphrase")
    assert backup.read_passphrase(pf) == made
    assert backup.set_passphrase(pf, "another passphrase", force=True) == "another passphrase"
    assert pf.stat().st_mode & 0o777 == 0o600 and [p.name for p in pf.parent.iterdir()] == ["backup.pass"]
    with pytest.raises(ValueError, match="at least 12"):
        backup.set_passphrase(pf, "short", force=True)
    with pytest.raises(ValueError):
        backup.set_passphrase(pf, "two lines of\npassphrase", force=True)


def test_doctor_warns_about_unencrypted_backups(tmp_path):
    pf = tmp_path / "backup.pass"
    c = backup_check(pf)
    assert not c.ok and c.warn_only and "unencrypted" in c.detail and "--set-passphrase" in c.hint
    backup.set_passphrase(pf)
    assert backup_check(pf).ok
    pf.chmod(0o644)
    c = backup_check(pf)
    assert not c.ok and "644" in c.detail
    pf.chmod(0o600)
    pf.write_text("")
    assert "empty" in backup_check(pf).detail


def test_doctor_lists_the_backup_check(tmp_path):
    from proxer.doctor import run_checks
    from proxer.models import Settings
    from proxer.proxmox import StatusService

    checks = run_checks(Settings(), StatusService(tmp_path / "secrets.env"), tmp_path / "id", True, tmp_path,
                        backup_passphrase=tmp_path / "backup.pass")
    c = next(c for c in checks if c.id == "backup")
    assert not c.ok and c.warn_only


@pytest.fixture
def cli_site(site, monkeypatch):
    ws, etc, tmp = site
    monkeypatch.setattr(config, "WORKSPACE", ws)
    monkeypatch.setattr(config, "CONFIG_DIR", etc)
    monkeypatch.setattr(config, "VAULT_KEY_FILE", etc / "vault.key")
    monkeypatch.setattr(config, "BACKUP_PASSPHRASE_FILE", etc / "backup.pass")
    monkeypatch.setenv("PROXER_BACKUP_DIR", str(tmp / "b"))
    return ws, etc, tmp


def test_cli_backup_and_restore(cli_site, capsys, monkeypatch, caplog):
    ws, etc, tmp = cli_site
    caplog.set_level("DEBUG")
    assert cli.main(["backup"]) == 0
    cap = capsys.readouterr()
    assert cap.out.strip().endswith(".tar.gz") and "NOT encrypted" in cap.err

    assert cli.main(["backup", "--set-passphrase"]) == 0
    cap = capsys.readouterr()
    passphrase = cap.out.strip()
    assert passphrase == backup.read_passphrase(etc / "backup.pass") and "\n" not in passphrase
    assert passphrase not in cap.err and "somewhere else" in cap.err and passphrase not in caplog.text
    assert cli.main(["backup", "--set-passphrase"]) == 1  # never replaced by accident
    assert "--force" in capsys.readouterr().err and backup.read_passphrase(etc / "backup.pass") == passphrase

    assert cli.main(["backup"]) == 0
    cap = capsys.readouterr()
    archive = cap.out.strip()
    assert archive.endswith(".tar.gz.enc") and passphrase not in cap.out + cap.err
    assert len(backup.archives(tmp / "b")) == 2

    # same machine: the passphrase file is used
    (ws / "vms" / "web.yaml").write_text("current\n")
    assert cli.main(["restore", archive, "--force"]) == 0
    assert (ws / "vms" / "web.yaml").read_text() == "name: web\n"
    capsys.readouterr()

    # another machine: no passphrase file, not a terminal
    (etc / "backup.pass").rename(tmp / "kept.pass")
    (ws / "vms" / "web.yaml").write_text("current\n")
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["restore", archive, "--force"]) == 1
    assert "--passphrase-file" in capsys.readouterr().err
    (tmp / "wrong.pass").write_text("this is not the one\n")
    assert cli.main(["restore", archive, "--force", "--passphrase-file", str(tmp / "wrong.pass")]) == 1
    assert "wrong passphrase" in capsys.readouterr().err
    assert (ws / "vms" / "web.yaml").read_text() == "current\n"
    assert cli.main(["restore", archive, "--force", "--passphrase-file", str(tmp / "kept.pass")]) == 0
    cap = capsys.readouterr()
    assert (ws / "vms" / "web.yaml").read_text() == "name: web\n"
    assert "unencrypted until" in cap.err and not (etc / "backup.pass").exists()


def test_cli_restore_asks_for_the_passphrase(cli_site, capsys, monkeypatch):
    ws, etc, tmp = cli_site
    monkeypatch.setattr("sys.stdin", io.StringIO("my own long passphrase\n"))
    assert cli.main(["backup", "--set-passphrase", "--stdin"]) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and "my own long passphrase" not in cap.err
    assert cli.main(["backup"]) == 0
    archive = capsys.readouterr().out.strip()
    # the file on this machine was replaced since: the CLI says so and asks
    backup.set_passphrase(etc / "backup.pass", force=True)

    class Tty(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    asked = []
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: asked.append(prompt) or "my own long passphrase")
    (ws / "vms" / "web.yaml").write_text("current\n")
    assert cli.main(["restore", archive, "--force"]) == 0
    assert len(asked) == 1 and (ws / "vms" / "web.yaml").read_text() == "name: web\n"
    (etc / "backup.pass").unlink()
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "wrong wrong wrong")
    assert cli.main(["restore", archive, "--force"]) == 1
    assert "wrong passphrase" in capsys.readouterr().err


def test_job_backup_step_encrypts(cli_site):
    from proxer.pipelines import run_backup

    ws, etc, tmp = cli_site
    backup.set_passphrase(etc / "backup.pass")
    res = run_backup(ws)
    assert res["status"] == "succeeded" and res["file"].endswith(".tar.gz.enc")
    (etc / "backup.pass").write_text("")
    assert run_backup(ws)["status"] == "failed"


@pytest.mark.parametrize("folder", ["keys", "etc"])
@pytest.mark.parametrize("old_key", [False, True])
def test_job_backup_step_with_the_vault_key_elsewhere(cli_site, monkeypatch, old_key: bool, folder: str):
    """PROXER_VAULT_KEY_FILE: the archive holds the key that opens the secret store, not one that lies in the
    configuration folder from before."""
    from proxer.pipelines import run_backup

    ws, etc, tmp = cli_site
    (tmp / "keys").mkdir()
    key = (etc if folder == "etc" else tmp / "keys") / "proxer.key"
    key.write_text("the right key")
    (ws / ".proxer").mkdir(exist_ok=True)
    (ws / ".proxer" / "vault.enc").write_text("sealed")
    (etc / "vault.key").unlink(missing_ok=True)
    if old_key:
        (etc / "vault.key").write_text("an old key")
    monkeypatch.setattr("proxer.config.VAULT_KEY_FILE", key)
    res = run_backup(ws)
    assert res["status"] == "succeeded", res
    with tarfile.open(res["file"]) as tar:
        assert tar.getnames().count("config/vault.key") == 1
        tar.extractall(tmp / "out", filter="data")
    assert (tmp / "out" / "config" / "vault.key").read_text() == "the right key"


def test_restore_says_when_the_service_reads_another_key(cli_site, monkeypatch, capsys):
    """The archive's key goes to the configuration folder, whatever PROXER_VAULT_KEY_FILE names on this machine."""
    from proxer.pipelines import run_backup
    from proxer.vault import Vault

    ws, etc, tmp = cli_site
    key = tmp / "elsewhere.key"
    (etc / "vault.key").unlink(missing_ok=True)
    (ws / ".proxer" / "vault.enc").unlink(missing_ok=True)
    Vault(ws / ".proxer" / "vault.enc", key).put("a", "value")
    monkeypatch.setattr("proxer.config.VAULT_KEY_FILE", key)
    archive = run_backup(ws)["file"]
    assert cli.main(["restore", archive, "--force"]) == 0
    assert "PROXER_VAULT_KEY_FILE" not in capsys.readouterr().err
    key.write_bytes(b"\xff\xfe")  # not even text
    assert cli.main(["restore", archive, "--force"]) == 0
    assert "PROXER_VAULT_KEY_FILE" in capsys.readouterr().err
    key.unlink()
    assert cli.main(["restore", archive, "--force"]) == 0
    assert f"The right key is {etc / 'vault.key'}" in capsys.readouterr().err


# --- restore into a fresh install (found by restoring into a new container) --------------------
OLD = "PROXMOX_VE_API_TOKEN=proxer@pve!proxer=old\n"
NEW = "PROXMOX_VE_API_TOKEN=proxer@pve!proxer=new\n"


def test_restore_keeps_the_new_machines_proxmox_token(site):
    """install/proxer.sh replaces the token on Proxmox, so the one in the archive is dead by then."""
    ws, etc, tmp = site
    (etc / "secrets.env").write_text(OLD)
    (etc / "pve-ca.pem").write_text("old ca")
    (etc / "vault.key").write_text("old key")
    out = _encrypted(site)

    def fresh(name, secrets_env, ca="new ca"):
        cfg = tmp / name
        cfg.mkdir()
        (cfg / "secrets.env").write_text(secrets_env)
        (cfg / "vault.key").write_text("new key")
        if ca:
            (cfg / "pve-ca.pem").write_text(ca)
        return cfg

    def restore(cfg, **kw):
        kept = backup.restore_backup(out, tmp / "ws2", cfg, force=True, passphrase="correct horse battery", **kw)
        assert (cfg / "vault.key").read_text() == "old key"  # everything else is the backup's
        return kept, (cfg / "secrets.env").read_text(), (cfg / "pve-ca.pem").read_text()

    assert restore(fresh("e1", NEW)) == (True, NEW, "new ca")
    assert restore(fresh("e2", NEW), backup_token=True) == (False, OLD, "old ca")
    assert restore(fresh("e3", "# the installer's template, no token yet\n")) == (False, OLD, "old ca")
    assert restore(fresh("e4", OLD)) == (False, OLD, "new ca")
    assert restore(fresh("e5", NEW, ca=None)) == (True, NEW, "old ca")


def test_restore_drops_a_cli_token_the_backup_does_not_know(site):
    ws, etc, tmp = site
    (etc / "api-tokens.json").write_text("[]")
    out = _encrypted(site)
    etc2 = tmp / "etc2"
    etc2.mkdir()
    (etc2 / "cli.token").write_text("pxr_of_the_fresh_install\n")
    backup.restore_backup(out, tmp / "ws2", etc2, passphrase="correct horse battery")
    assert not (etc2 / "cli.token").exists()


def test_restore_keeps_the_modes_of_folders(site):
    import os

    ws, etc, tmp = site
    (etc / "ssh").mkdir()
    (etc / "ssh" / "id").write_text("k")
    for d in (etc / "ssh", ws / "vms"):
        d.chmod(0o750)
    (etc / "ssh" / "id").chmod(0o600)
    out = _encrypted(site)
    old = os.umask(0o022)
    try:
        backup.restore_backup(out, tmp / "ws2", tmp / "etc2", passphrase="correct horse battery")
    finally:
        os.umask(old)
    assert (tmp / "etc2" / "ssh").stat().st_mode & 0o777 == 0o750
    assert (tmp / "ws2" / "vms").stat().st_mode & 0o777 == 0o750
    assert (tmp / "etc2" / "ssh" / "id").stat().st_mode & 0o777 == 0o600


def test_broken_plain_archives_give_a_message_and_change_nothing(cli_site, capsys):
    import gzip

    ws, etc, tmp = cli_site
    good = backup.create_backup(ws, etc, tmp / "b").read_bytes()
    (ws / "vms" / "web.yaml").write_text("current\n")
    bad = tmp / "x.tar.gz"
    cases = {"cut off": good[:len(good) // 2], "checksum": good[:-8] + bytes([good[-8] ^ 1]) + good[-7:],
             "trailer missing": good[:-4], "text": b"hello", "empty": b"", "no tar": gzip.compress(b"hello" * 200)}
    for what, data in cases.items():
        bad.write_bytes(data)
        assert cli.main(["restore", str(bad), "--force"]) == 1, what
        assert "nothing was changed" in capsys.readouterr().err, what
        assert (ws / "vms" / "web.yaml").read_text() == "current\n", what
        assert not list(tmp.glob(".restore-*")), what


def test_restore_is_refused_while_the_service_runs(cli_site, capsys):
    import os

    ws, etc, tmp = cli_site
    out = backup.create_backup(ws, etc, tmp / "b")
    (ws / "vms" / "web.yaml").write_text("current\n")
    service, second = backup.lock_workspace(ws), backup.lock_workspace(ws)  # shared
    os.close(second)
    assert cli.main(["restore", str(out), "--force"]) == 1
    assert "systemctl stop proxer" in capsys.readouterr().err
    assert (ws / "vms" / "web.yaml").read_text() == "current\n"
    os.close(service)
    assert cli.main(["restore", str(out), "--force"]) == 0
    assert (ws / "vms" / "web.yaml").read_text() == "name: web\n"
    # and the service does not start in the middle of a restore
    restore = backup.lock_workspace(ws, exclusive=True)
    with pytest.raises(backup.WorkspaceInUse, match="restore"):
        backup.lock_workspace(ws)
    os.close(restore)


def test_cli_restore_explains_an_unreadable_archive(cli_site, capsys, monkeypatch):
    def denied(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(backup, "is_encrypted", denied)
    assert cli.main(["restore", "/root/proxer.tar.gz.enc", "--force"]) == 1
    err = capsys.readouterr().err
    assert "cannot be read by the user" in err and "install -o" in err and "/root/proxer.tar.gz.enc" in err


def test_cli_names_the_passphrase_file_it_tried(cli_site, capsys, monkeypatch):
    ws, etc, tmp = cli_site
    backup.set_passphrase(etc / "backup.pass")
    out = backup.create_backup(ws, etc, tmp / "b", passphrase_file=etc / "backup.pass")
    backup.set_passphrase(etc / "backup.pass", force=True)
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    assert cli.main(["restore", str(out), "--force"]) == 1
    err = capsys.readouterr().err
    assert str(etc / "backup.pass") in err and "--passphrase-file" in err
