"""SSH host keys: one new key is accepted after Proxer changed the cloud-init data, never otherwise."""
from test_api import WEB, env, run  # noqa: F401 - pytest fixture

from proxer.engine import ssh
from proxer.engine.service import _short

CHANGED = "@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed.\n"


def connection(tmp_path, monkeypatch, answers):
    known, rekey = tmp_path / "known", tmp_path / "rekey"
    known.write_text("old")
    monkeypatch.setattr(ssh, "_run_capped", lambda argv, script, timeout, **kw: answers.pop(0))
    return ssh.SSHConnection("10.0.0.5", "proxer", tmp_path / "k", known, tmp_path / "c", alias="web-100",
                             rekey=rekey), known, rekey


def test_a_changed_key_is_refused_unless_expected(tmp_path, monkeypatch):
    conn, known, rekey = connection(tmp_path, monkeypatch, [(255, "", CHANGED), (255, "", CHANGED), (0, "hi", "")])
    assert conn.run("x").rc == 255 and known.exists()
    rekey.touch()
    assert conn.run("x").ok and not known.exists() and not rekey.exists()


def test_only_one_new_key_is_accepted(tmp_path, monkeypatch):
    conn, _, rekey = connection(tmp_path, monkeypatch, [(255, "", CHANGED), (255, "", CHANGED)])
    rekey.touch()
    assert conn.run("x").rc == 255


def test_apply_expects_a_new_key_after_a_cloud_init_change(env):  # noqa: F811
    c = env
    marks = c.ws / ".proxer/ssh/rekey"
    vm = {**WEB, "modules": []}
    c.post("/api/vms", json=vm)
    assert run(c, "apply")["status"] == "succeeded" and not marks.exists()
    vmid = c.get("/api/vms/web01").json()["vm"]["vmid"]
    c.put("/api/vms/web01", json={**vm, "vmid": vmid, "cores": 3})
    assert run(c, "apply")["status"] == "succeeded" and not marks.exists()
    c.put("/api/vms/web01", json={**vm, "vmid": vmid, "cores": 3, "ssh_keys": ["ssh-ed25519 AAAANEW me"]})
    assert run(c, "apply")["status"] == "succeeded"
    assert [f.name for f in marks.iterdir()] == [f"web01-{vmid}"]
    c.main.engine.forget_host_key("web01", vmid)
    assert not list(marks.iterdir())


def test_ssh_keys_are_told_apart_in_the_plan():
    assert _short(["ssh-ed25519 AAAAC3Nza me@laptop", "ssh-ed25519 AAAAC3NzaXYZ12345"]) == \
        "me@laptop, key …XYZ12345"
    assert _short(["web", "db"]) == "web, db" and _short(None) == "—"
