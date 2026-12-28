"""Regression tests for the 0.7 bug review: one failure must not take the rest down, jobs must not
report success for work they did not do, and broken or corrupt files must not be fatal or lost."""
import json
import subprocess
import threading
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fakepve import FakePVE
from test_api import WEB, env, run  # noqa: F401 - pytest fixture
from test_images import SHA256, sums_client
from test_images import img as builtin_image
from test_modules import LocalWithFacts, write_module
from test_pipelines import start, vms
from test_updates import Guest
from test_vulns import INVENTORY, VulnGuest, osv_transport

from proxer.auth import Auth, TokenStore
from proxer.engine import EngineError, NullReporter
from proxer.engine.images import ImageBuilder
from proxer.engine.modules import load_module, run_modules
from proxer.engine.ssh import Result
from proxer.engine.updates import UpgradeOptions, upgrade
from proxer.engine.vms import ApplyOptions, VMApplier, plan
from proxer.engine.vulns import Osv
from proxer.models import VM, Network, Settings
from proxer.pipelines import TriggerTokens
from proxer.proxmox import ProxmoxClient
from proxer.rollout import _last_run
from proxer.scheduler import Scheduler, all_schedules
from proxer.store import Store

IMG = "ubuntu-24.04"  # a VM built in code names its image: there is no default image without a workspace
KEY = "ssh-ed25519 AAAAPROXERKEY proxer@ct"
VMCTX = {"name": "t1"}


def static(name, n, **extra):
    return {"name": name, "modules": [{"id": "timezone"}], "network": {"mode": "static", "address": f"10.0.0.{n}/24"},
            **extra}


# --- 1: an unexpected error fails the step / the VM, never the job --------------------------------
class Exploding(LocalWithFacts):
    """Raises something no step expects (like a decode error) for one script."""

    def __init__(self, needle):
        super().__init__()
        self.needle = needle

    def run(self, script, timeout=900):
        if self.needle in script:
            raise RuntimeError("boom")
        return super().run(script, timeout)


def test_unexpected_step_error_fails_only_that_step(tmp_path):
    mod = load_module(write_module(tmp_path, "m1", """
        id: m1
        name: M1
        steps:
          - command: {cmd: "echo proxer-explode", unless: "proxer-explode-check"}
    """), "workspace")
    assert mod.errors == []
    r = NullReporter()
    res = run_modules(Exploding("proxer-explode"), VMCTX, [("m1", {})], {"m1": mod}, {}, r)
    assert res.failed and not res.error
    assert [(x.status, "RuntimeError: boom" in x.detail) for x in res.results] == [("failed", True)]


def test_loop_and_int_input_errors_fail_the_module_not_the_run(tmp_path):
    loop = load_module(write_module(tmp_path, "loopy", """
        id: loopy
        name: Loopy
        steps:
          - directory: {path: "/tmp/{{ item }}"}
            loop: "{{ inputs.missing }}"
    """), "workspace")
    num = load_module(write_module(tmp_path, "num", """
        id: num
        name: Num
        inputs:
          port: {type: int, default: 80}
        steps:
          - directory: {path: "/tmp/proxer-{{ inputs.port }}"}
    """), "workspace")
    r = NullReporter()
    res = run_modules(LocalWithFacts(), VMCTX, [("loopy", {}), ("num", {"port": "{{ nope }}"})],
                      {"loopy": loop, "num": num}, {}, r)
    by = {x.module: x for x in res.results}
    assert by["loopy"].status == "failed" and "cannot render loop" in by["loopy"].detail
    assert by["num"].status == "failed" and "invalid input" in by["num"].detail


def test_lint_rejects_a_mode_that_is_not_octal(tmp_path):
    mod = load_module(write_module(tmp_path, "modes", """
        id: modes
        name: Modes
        steps:
          - file: {dest: /etc/a, content: x, mode: "rw-r--r--"}
          - file: {dest: /etc/b, content: x, mode: "0640"}
          - file: {dest: /etc/c, content: x, mode: "{{ inputs.m }}"}
    """), "workspace")
    assert len(mod.errors) == 1 and "step 1: mode 'rw-r--r--'" in mod.errors[0]


def test_configure_goes_on_after_one_machine_blew_up(env):  # noqa: F811
    c = env
    for n, name in enumerate(("web01", "web02")):
        assert c.put(f"/api/vms/{name}", json=static(name, 10 + n)).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    good: list[str] = []

    class Guest1:
        def __init__(self, name):
            self.name, self.host = name, name

        def run(self, script, timeout=900):
            if self.name == "web01":
                raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
            good.append(script)
            if "/etc/os-release" in script:
                return Result(0, "ubuntu\n24.04\nnoble\namd64\nweb02\n2\n2048\n", "")
            return Result(0, "", "")

    c.main.engine.connect = lambda vm, host: Guest1(vm.name)
    j = run(c, "configure")
    assert j["status"] == "failed"
    assert not any("internal error" in line for line in j["log"]), j["log"]
    assert any(line.startswith("✘ web01: UnicodeDecodeError") for line in j["log"]), j["log"]
    assert any(line.startswith("✔ web02:") for line in j["log"]) and good


# --- 2: a broken image file or proxer.yaml does not stop the schedules ------------------------------
def test_broken_image_file_is_skipped_not_fatal(env):  # noqa: F811
    c = env
    (c.ws / "images" / "bad.yaml").write_text("name: Bad\nurl: http://insecure.example/x.img\n")
    assert "images/bad.yaml" in c.main.store.broken_images()
    r = c.get("/api/images")
    assert r.status_code == 200 and "bad" not in {i["id"] for i in r.json()["images"]}
    assert c.get("/api/schedules").status_code == 200
    assert c.main.store.get_image("bad") is None and c.main.store.get_image("ubuntu-24.04")


def test_each_schedule_source_is_isolated(env):  # noqa: F811
    c = env
    jd = {"id": "nightly", "stages": [{"name": "s", "steps": [{"name": "plan", "action": "plan"}]}],
          "triggers": {"schedules": ["0 3 * * *"]}}
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    img = c.main.store.get_image("ubuntu-24.04")
    c.main.store.save_image(img.model_copy(update={"schedule": "0 4 * * 0"}))
    (c.ws / "proxer.yaml").write_text("drift_interval_min: [not, a, number]\n")
    assert {t.id for t in all_schedules(c.main.store)} == {"job:nightly:0", "image:ubuntu-24.04"}
    # the tick still starts what is due
    assert c.main.scheduler.run_due(datetime(2026, 12, 13, 3, 0)) == ["job:nightly:0"]


# --- 3: a create that fails after the clone leaves a VM Proxer still manages ------------------------
def failing(pve, when):
    """The fake Proxmox, but requests for which ``when(request)`` is true answer 500."""
    def handler(req: httpx.Request) -> httpx.Response:
        if when(req):
            return httpx.Response(500, json={"data": None, "message": "boom"})
        return pve(req)
    return httpx.MockTransport(handler)


def test_failed_create_keeps_the_clone_manageable():
    pve = FakePVE()
    pve.add_image_template()
    big = lambda req: req.method == "POST" and req.url.path.endswith("/config") and b"cores=" in req.content  # noqa: E731
    client = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=failing(pve, big))
    s, vm = Settings(), VM(name="web01", image=IMG, tags=["web"], network=Network(vlan=20))
    r, ids = NullReporter(), {}
    ok = VMApplier(client, s, KEY, r, lambda n, i: ids.__setitem__(n, i), lambda *a: None,
                   ApplyOptions(ip_timeout=1)).run(plan(client, s, [vm], KEY))
    assert not ok and ids == {"web01": 100}
    assert pve.vms[100]["config"]["tags"] == "proxer;proxer-from-ubuntu-24.04;web"
    # the next plan sees a managed VM to bring in line, not "exists but is not managed by Proxer"
    again = plan(client, s, [vm.model_copy(update={"vmid": 100})], KEY)
    assert not again.errors and {c.kind for c in again.changes} <= {"update", "resize", "start"}
    client.close()


# --- 4: pipeline deploy skips the configure part for machines that are off ---------------------------
def test_pipeline_deploy_does_not_configure_stopped_machines(env):  # noqa: F811
    c = env
    vms(c)
    assert c.put("/api/vms/off01", json=static("off01", 40, started=False)).status_code == 200
    jd = {"id": "roll", "stages": [{"name": "s", "steps": [
        {"name": "deploy", "action": "deploy", "hosts": {"all": True}}]}]}
    assert c.put("/api/job-defs/roll", json=jd).status_code == 200
    j = start(c, "roll")
    assert j["status"] == "succeeded", j["log"]
    st = j["pipeline"]["stages"][0]["steps"][0]
    assert st["host_status"]["off01"] == "skipped" and st["host_status"]["web01"] == "succeeded"
    assert c.main.store.get_vm("off01").vmid  # the apply part still created it
    assert "off01" not in c.guests


# --- 5: upgrading named packages leaves compose stacks alone ----------------------------------------
def test_upgrade_with_packages_defaults_to_no_docker():
    assert UpgradeOptions.from_dict({"packages": ["openssl"]}).docker is False
    assert UpgradeOptions.from_dict({"packages": ["openssl"], "docker": True}).docker is True
    assert UpgradeOptions.from_dict({"packages": ["openssl"], "stacks": ["app"]}).docker is True
    assert UpgradeOptions.from_dict({}).docker is True
    g = Guest()
    assert upgrade(g, "web01", NullReporter(), UpgradeOptions.from_dict({"packages": ["openssl"]}))
    assert any("install --only-upgrade openssl" in s for s in g.scripts)
    assert not any("docker" in s for s in g.scripts)


def test_upgrade_fails_for_stacks_it_could_not_update():
    r = NullReporter()
    assert upgrade(Guest(), "web01", r, UpgradeOptions(apt=False, stacks=["gone"], prune=False)) is False
    assert any(line.startswith("✘") and "no compose stack 'gone'" in line for line in r.lines)


# --- 7, 18: vulnerability scan ----------------------------------------------------------------------
def test_failed_vuln_scan_keeps_the_last_findings(env):  # noqa: F811
    import shutil

    c = env
    guests = {}

    def connect(vm, host):
        guests[vm.name] = guests.get(vm.name) or VulnGuest()
        return guests[vm.name]

    c.main.engine.connect = connect
    c.main.engine.osv_transport = osv_transport()
    assert c.put("/api/vms/web01", json=static("web01", 5)).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    assert run(c, "updates")["status"] == "succeeded"
    before = c.get("/api/vulns").json()["vms"]["web01"]
    assert before["summary"]["total"] == 3 and not before["error"]

    for transport, text in ((httpx.MockTransport(lambda req: httpx.Response(503)), "OSV.dev not reachable"),
                            (httpx.MockTransport(lambda req: httpx.Response(200, text="<html>")), "cannot read")):
        c.main.engine.osv_transport = transport
        shutil.rmtree(c.main.store.state_dir / "osv", ignore_errors=True)
        j = run(c, "updates", "web01")
        assert j["status"] == "succeeded", j["log"]
        after = c.get("/api/vulns").json()["vms"]["web01"]
        assert text in after["error"] and after["error_at"]
        assert after["findings"] == before["findings"] and after["checked"] == before["checked"]
        assert not any(" known vulnerabilities" in line and "✔" in line for line in j["log"]), j["log"]
        assert any("findings of the last scan are kept" in line for line in j["log"])

    # a good scan replaces the report and clears the error
    c.main.engine.osv_transport = osv_transport()
    assert run(c, "updates", "web01")["status"] == "succeeded"
    fresh = c.get("/api/vulns").json()["vms"]["web01"]
    assert not fresh["error"] and "error_at" not in fresh and fresh["checked"] > before["checked"]
    assert INVENTORY  # the fake guest's inventory (kept imported for readers of this test)


def test_osv_querybatch_follows_next_page_token(tmp_path):
    bodies: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        bodies.append(body)
        out = []
        for q in body["queries"]:
            name, token = q["package"]["name"], q.get("page_token")
            if name == "linux" and token is None:
                out.append({"vulns": [{"id": "A-1"}, {"id": "A-2"}], "next_page_token": "p2"})
            elif name == "linux" and token == "p2":
                out.append({"vulns": [{"id": "A-2"}, {"id": "A-3"}], "next_page_token": "p3"})
            elif name == "linux":
                out.append({"vulns": [{"id": "A-4"}]})
            elif name == "bash":
                out.append({"vulns": [{"id": "B-1"}]})
            else:
                out.append({})
        return httpx.Response(200, json={"results": out})

    osv = Osv(tmp_path / "osv", transport=httpx.MockTransport(handler))
    try:
        got = osv.query("Debian:12", [("bash", "5.2"), ("linux", "6.1"), ("zlib", "1.3")])
    finally:
        osv.close()
    assert got == {("bash", "5.2"): ["B-1"], ("linux", "6.1"): ["A-1", "A-2", "A-3", "A-4"]}
    assert [len(b["queries"]) for b in bodies] == [3, 1, 1]
    assert [b["queries"][0].get("page_token") for b in bodies] == [None, "p2", "p3"]


def test_osv_paging_is_bounded(tmp_path):
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json={"results": [{"vulns": [{"id": f"X-{len(calls)}"}],
                                                      "next_page_token": "again"}]})

    osv = Osv(tmp_path / "osv", transport=httpx.MockTransport(handler))
    try:
        got = osv.query("Debian:12", [("linux", "6.1")])
    finally:
        osv.close()
    from proxer.engine.vulns import MAX_PAGES

    assert len(calls) == MAX_PAGES and len(got[("linux", "6.1")]) == MAX_PAGES


# --- 8, 21a: rollout page ---------------------------------------------------------------------------
def _run(action, finished, status="succeeded", target=None, pipeline=None):
    return SimpleNamespace(id=f"{action}-{finished}", action=action, status=status, finished=finished,
                           target=target, actor="admin", pipeline=pipeline)


def test_rollout_counts_pipeline_runs():
    def pipe(action, status, hosts, finished, host_status=None):
        return {"stages": [{"name": "s", "steps": [{"name": "x", "action": action, "status": status, "hosts": hosts,
                                                    "finished": finished, "host_status": host_status or {}}]}]}

    actions = ("apply", "deploy", "configure")
    adhoc = _run("deploy", 100.0)
    # a later step failed, so the run failed: the deploy step still rolled out
    later = _run("pipeline", 300.0, status="failed", target="nightly",
                 pipeline=pipe("deploy", "succeeded", ["web01", "db01"], 250.0, {"db01": "skipped"}))
    check = _run("pipeline", 400.0, target="checks", pipeline=pipe("check", "succeeded", ["web01"], 390.0))
    broken = _run("pipeline", 500.0, status="failed", target="nightly",
                  pipeline=pipe("configure", "failed", ["web01"], 490.0))
    jobs = [adhoc, later, check, broken]
    assert _last_run(jobs, actions, None) == (later, 250.0)
    assert _last_run(jobs, actions, "web01") == (later, 250.0)
    assert _last_run(jobs, actions, "db01") == (adhoc, 100.0)  # skipped in the pipeline step
    assert _last_run([check, broken], actions, None) is None


def test_rollout_after_a_pipeline_run_and_verify_with_a_proxmox_error(env):  # noqa: F811
    c = env
    vms(c)
    jd = {"id": "roll", "stages": [{"name": "s", "steps": [
        {"name": "deploy", "action": "deploy", "hosts": {"all": True}}]}]}
    assert c.put("/api/job-defs/roll", json=jd).status_code == 200
    assert start(c, "roll")["status"] == "succeeded"
    d = c.get("/api/rollout").json()
    assert d["spec"]["last_rollout"]["action"] == "pipeline" and d["spec"]["last_rollout"]["target"] == "roll"
    assert d["guests"]["last_configure"]["action"] == "pipeline"

    c.main.store.save_drift({"checked": 1.0, "ok": False, "error": "Proxmox not reachable", "items": []})
    v = c.get("/api/rollout").json()["verify"]
    assert v["ok"] is False and v["error"] == "Proxmox not reachable"


# --- 10: git commits -----------------------------------------------------------------------------------
def test_parallel_commits_do_not_collide(tmp_path):
    st = Store(tmp_path / "ws")
    st.vault.key_file = tmp_path / "vault.key"
    st.init()
    errors: list[Exception] = []

    def work(n):
        try:
            for i in range(8):
                (st.root / f"file-{n}-{i}.txt").write_text("x")
                st.commit(f"test: {n} {i}")
        except Exception as e:  # noqa: BLE001 - collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert subprocess.run(["git", "status", "--porcelain"], cwd=st.root, capture_output=True,
                          text=True).stdout.strip() == ""


def test_commit_ignores_a_file_written_after_the_add(tmp_path, monkeypatch):
    st = Store(tmp_path / "ws")
    st.vault.key_file = tmp_path / "vault.key"
    st.init()
    git = st._git

    def racing(*args):
        out = git(*args)
        if args[0] == "add":
            (st.root / "late.txt").write_text("x")  # another thread, between the add and the commit
        return out

    monkeypatch.setattr(st, "_git", racing)
    assert st.commit("nothing staged") is False
    assert st.commit("the late file") is True


def test_commit_failure_is_not_an_error_of_the_request_or_the_apply(env, caplog):  # noqa: F811
    c = env
    real = c.main.store._git
    fail = {"on": True}

    def git(*args):
        if fail["on"] and args and args[0] == "commit":
            raise subprocess.CalledProcessError(128, ["git", "commit"], stderr="fatal: Unable to create index.lock")
        return real(*args)

    c.main.store._git = git
    try:
        with caplog.at_level("WARNING"):
            r = c.put("/api/vms/web01", json=static("web01", 5))
        assert r.status_code == 200, r.text
        assert any("saved but not committed" in m for m in caplog.messages)
        assert (c.ws / "vms" / "web01.yaml").exists()

        # in the job thread: on_vmid fails to commit, the apply still finishes the VM
        real_commit = c.main.store.commit

        def commit(message, author=None, paths=None):
            if "is VM" in message:
                raise subprocess.CalledProcessError(128, ["git", "commit"], stderr="index.lock")
            fail["on"] = False
            return real_commit(message, author, paths)

        c.main.store.commit = commit
        j = run(c, "apply")
    finally:
        c.main.store._git = real
        c.main.store.__dict__.pop("commit", None)
    assert j["status"] == "succeeded", j["log"]
    assert any("git commit failed and is retried at the end" in line for line in j["log"])
    assert c.main.store.get_vm("web01").vmid == 100
    assert subprocess.run(["git", "status", "--porcelain"], cwd=c.ws, capture_output=True,
                          text=True).stdout.strip() == ""


def test_git_failure_is_logged_with_gits_message(tmp_path, caplog):
    st = Store(tmp_path / "ws")
    st.vault.key_file = tmp_path / "vault.key"
    st.init()
    with caplog.at_level("WARNING"), pytest.raises(subprocess.CalledProcessError):
        st._git("no-such-subcommand", "--secret-looking-argument")
    assert any("git no-such-subcommand failed" in m for m in caplog.messages)
    assert not any("secret-looking-argument" in m and "is not a git command" not in m for m in caplog.messages)


# --- 11, 13: broken spec files ------------------------------------------------------------------------
def test_broken_vm_file_that_was_deployed_before(env):  # noqa: F811
    c = env
    for n, name in enumerate(("web01", "db01")):
        assert c.put(f"/api/vms/{name}", json=static(name, 10 + n)).status_code == 200
    assert run(c, "deploy")["status"] == "succeeded"
    (c.ws / "vms" / "db01.yaml").write_text("name: db01\ncores: [not, a, number]\n")

    r = c.get("/api/vms/db01")
    assert r.status_code == 422 and "vms/db01.yaml does not load" in r.json()["detail"]
    for action in ("apply", "deploy"):
        j = run(c, action)
        assert j["status"] == "failed"  # the broken file was not applied: not a success
        assert not any("internal error" in line for line in j["log"]), j["log"]
        assert any("vms/db01.yaml" in line and "does not load" in line for line in j["log"])
        assert any(line.startswith("✔ web01") for line in j["log"])
    # a run for another machine is not affected
    assert run(c, "apply", "web01")["status"] == "succeeded"
    # and the file can be repaired through the API
    assert c.put("/api/vms/db01", json=static("db01", 11)).status_code == 200
    assert c.get("/api/vms/db01").status_code == 200
    assert run(c, "apply")["status"] == "succeeded"


def test_drift_fails_when_a_vm_could_not_be_compared(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json=static("web01", 5)).status_code == 200
    assert run(c, "apply")["status"] == "succeeded"
    assert run(c, "drift", guests=False)["status"] == "succeeded"
    c.pve.vms[100]["config"].pop("tags")  # someone removed the 'proxer' tag in Proxmox
    j = run(c, "drift", guests=False)
    assert j["status"] == "failed"
    d = c.main.store.load_drift()
    assert d["ok"] is False and [i["kind"] for i in d["items"]] == ["error"]
    assert "not managed by Proxer" in d["items"][0]["note"]
    # a VM that cannot be created yet (no template) is, like a missing VM, not drift
    c.pve.vms[100]["config"]["tags"] = "proxer"
    assert c.put("/api/vms/new01", json={"name": "new01", "image": "debian-13"}).status_code == 200
    assert run(c, "drift", guests=False)["status"] == "succeeded"


def test_failed_cloudinit_regeneration_fails_the_apply():
    pve = FakePVE()
    pve.add_image_template()
    regen = lambda req: req.method == "PUT" and req.url.path.endswith("/cloudinit")  # noqa: E731
    client = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=failing(pve, regen))
    s, vm = Settings(), VM(name="web01", image=IMG)

    def apply(v):
        r = NullReporter()
        applier = VMApplier(client, s, KEY, r, lambda *a: None, lambda *a: None, ApplyOptions(ip_timeout=1))
        return applier.run(plan(client, s, [v], KEY, {"web01": 100})), r

    ok, r = apply(vm)
    assert ok, r.lines
    ok, r = apply(vm.model_copy(update={"vmid": 100, "ssh_keys": ["ssh-rsa NEW x"]}))
    assert not ok
    assert any(line.startswith("✘ web01: could not regenerate the cloud-init drive") for line in r.lines)
    assert "NEW" in pve.vms[100]["config"]["sshkeys"]  # the config itself was saved
    client.close()


# --- 12, 14: image builds --------------------------------------------------------------------------------
def test_build_removes_leftovers_of_failed_builds_only(tmp_path):
    pve = FakePVE()
    client = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    s = Settings(storage_mount=str(tmp_path / "mnt"))
    (tmp_path / "mnt").mkdir()
    note = "Proxer image build ubuntu-24.04 from https://example/x.img (sha256:abc)"
    tags = "proxer-image;img-ubuntu-24.04"
    pve.add_vm(9000, "build-ubuntu-24-04", tags=tags, status="running", description=note)  # a failed build
    pve.add_vm(9001, "build-ubuntu-24-04", status="running", description=note)  # no tags: not provably ours
    pve.add_vm(9002, "build-ubuntu-24-04", tags=tags + ";proxer", description=note)  # a managed VM
    pve.add_vm(9003, "build-ubuntu-24-04", tags=tags, description="my own notes")  # not Proxer's build note
    pve.add_vm(9004, "build-ubuntu-22-04", tags="proxer-image;img-ubuntu-22.04", status="running",
               description=note.replace("24.04", "22.04"))  # another image
    pve.add_vm(9005, "ubuntu-24-04-20260101-0000", tags=tags, template=True, description=note)  # a template
    pve.add_vm(9006, "build-ubuntu-24-04", tags="img-ubuntu-24.04", description=note)  # no proxer-image tag
    r = NullReporter()
    b = ImageBuilder(client, s, r, http=sums_client(), poll=0)
    vmid = b.build(builtin_image("ubuntu-24.04"))
    assert vmid == 9000, r.lines  # the freed ID is used again
    assert pve.vms[9000]["config"].get("template") == 1
    assert {9001, 9002, 9003, 9004, 9006} <= set(pve.vms)
    assert 9005 not in pve.vms  # the template of the build before: replaced, one template per image
    assert any("removing build VM 9000 left over from a failed build" in line for line in r.lines)

    imp = tmp_path / "imp"
    imp.mkdir()
    stale = imp / f".proxer-ubuntu-24.04-{SHA256[:12]}.qcow2.part"
    keep = [imp / f".proxer-ubuntu-24.04-extra-{SHA256[:12]}.qcow2.part",  # image "ubuntu-24.04-extra"
            imp / f"proxer-ubuntu-24.04-{SHA256[:12]}.qcow2", imp / ".proxer-ubuntu-24.04-notes.qcow2.part"]
    for f in (stale, *keep):
        f.write_text("x")
    b.clean_partial(builtin_image("ubuntu-24.04"), imp)
    assert not stale.exists() and all(f.exists() for f in keep)
    client.close()


class Cancelling(NullReporter):
    """A reporter (like a Job) whose run is cancelled once ``after`` log lines contain ``needle``."""

    def __init__(self, needle="", always=False):
        super().__init__()
        self.needle, self.always, self.stopped = needle, always, False

    def cancelled(self):
        return self.always or any(self.needle in line for line in self.lines)

    def mark_stopped(self):
        self.stopped = True


def test_image_build_wait_loop_can_be_cancelled(tmp_path):
    pve = FakePVE()
    pve.auto_poweroff = False  # the build VM never finishes on its own
    client = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    s = Settings(storage_mount=str(tmp_path / "mnt"))
    (tmp_path / "mnt").mkdir()
    r = Cancelling("first boot")
    with pytest.raises(EngineError, match="cancelled"):
        ImageBuilder(client, s, r, http=sums_client(), poll=0).build(builtin_image("ubuntu-24.04"))
    assert r.stopped and 9000 in pve.vms and not pve.vms[9000]["config"].get("template")
    client.close()


def test_apply_stops_between_machines_when_cancelled():
    pve = FakePVE()
    pve.add_image_template()
    client = ProxmoxClient("https://pve:8006", "a@pve!b=c", transport=pve.transport())
    s = Settings()
    specs = [VM(name=n, image=IMG) for n in ("a01", "b01", "c01")]
    r = Cancelling("a01: created")
    ok = VMApplier(client, s, KEY, r, lambda *a: None, lambda *a: None,
                   ApplyOptions(ip_timeout=1)).run(plan(client, s, specs, KEY))
    assert not ok and r.stopped
    assert sorted(v["config"]["name"] for v in pve.vms.values() if not v["config"].get("template")) == ["a01"]
    client.close()


def test_a_run_that_finished_its_work_is_not_labelled_cancelled(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/web01", json=static("web01", 5)).status_code == 200
    real = c.main.store.set_vmid

    def set_vmid_and_cancel(name, vmid):  # the cancel arrives while the only machine is being created
        for j in c.main.runner.all():
            if j.status == "running":
                c.main.runner.cancel(j.id)
        return real(name, vmid)

    c.main.store.set_vmid = set_vmid_and_cancel
    try:
        j = run(c, "apply")  # one machine: nothing is left to skip when the cancel arrives
    finally:
        c.main.store.__dict__.pop("set_vmid", None)
    assert j["status"] == "succeeded" and j["cancel_requested"], j["log"]
    assert c.main.store.get_vm("web01").vmid == 100


# --- 16: runner.jobs ---------------------------------------------------------------------------------------
def test_job_list_is_a_snapshot_and_pruning_keeps_the_newest(env, monkeypatch):  # noqa: F811
    from proxer.models import Settings

    c = env
    monkeypatch.setattr(c.main.runner, "_settings", lambda: Settings.model_construct(keep_runs=2, keep_output_days=30))
    ids = [run(c, "plan")["id"] for _ in range(4)]
    snap = c.main.runner.all()
    assert isinstance(snap, list) and {j.id for j in snap} == set(ids[-2:])
    assert {j["id"] for j in c.get("/api/jobs").json()} == set(ids[-2:])
    assert c.get(f"/api/jobs/{ids[-1]}").json()["log"]


# --- 17: MCP ---------------------------------------------------------------------------------------------
def test_mcp_bad_arguments_are_json_rpc_errors(env):  # noqa: F811
    c = env
    tok = c.post("/api/tokens", json={"name": "agent", "scope": "write"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}

    def rpc(method, params):
        r = c.post("/api/mcp", headers=h, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        assert r.status_code == 200, r.text
        return r.json()

    job = run(c, "plan")
    for tool, args in (("get_job", {"id": job["id"], "tail": "all"}), ("list_jobs", {"limit": "x"}),
                       ("list_jobs", {"limit": -1}), ("list_jobs", {"limit": True}),
                       ("get_job", {"id": 5}), ("get_schema", {"kind": "nope"})):
        out = rpc("tools/call", {"name": tool, "arguments": args})
        assert out.get("error", {}).get("code") == -32602, (tool, args, out)
    assert rpc("tools/call", [])["error"]["code"] == -32602
    assert rpc("tools/list", "x")["error"]["code"] == -32602
    ok = rpc("tools/call", {"name": "get_job", "arguments": {"id": job["id"], "tail": 3}})
    assert not ok["result"]["isError"] and len(ok["result"]["structuredContent"]["log"]) <= 3


# --- 19: scheduler ----------------------------------------------------------------------------------------
class OneRunner:
    def __init__(self):
        self.submitted: list[str] = []
        self.jobs: dict = {}

    def busy(self):
        return False

    def submit_pipeline(self, jd, source="ui", actor=None, params=None, queue=False):
        self.submitted.append(jd.id)
        return SimpleNamespace(id=f"job{len(self.submitted)}")


def test_two_cron_lines_in_the_same_minute_start_the_job_once(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    c.put("/api/settings", json={**s, "drift_interval_min": 0})
    jd = {"id": "nightly", "stages": [{"name": "s", "steps": [{"name": "plan", "action": "plan"}]}],
          "triggers": {"schedules": ["0 3 * * *", "0 3 * * 0", "30 3 * * *"]}}  # 2026-12-13 is a Sunday
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    runner = OneRunner()
    sch = Scheduler(c.main.store, runner)
    assert sch.run_due(datetime(2026, 12, 13, 3, 0)) == ["job:nightly:0"]
    assert runner.submitted == ["nightly"] and sch.pending == {}
    state = c.main.store.load_schedule_state()
    assert state["job:nightly:0"]["job"] == state["job:nightly:1"]["job"] == "job1"
    assert state["job:nightly:1"]["status"] == "started"
    assert sch.run_due(datetime(2026, 12, 13, 3, 0, 40)) == [] and runner.submitted == ["nightly"]
    assert sch.run_due(datetime(2026, 12, 13, 3, 30)) == ["job:nightly:2"]  # another minute: another run


# --- 23: corrupt state files --------------------------------------------------------------------------------
def _aside(path):
    return sorted(path.parent.glob(path.name + ".corrupt-*"))


def test_corrupt_state_files_are_moved_aside_not_overwritten(tmp_path, caplog):
    garbage = '{"ci": {"sha256": "abc"'  # cut off in the middle of a write
    with caplog.at_level("WARNING"):
        tokens = tmp_path / "api-tokens.json"
        tokens.write_text(garbage)
        ts = TokenStore(tokens)
        assert ts._load() == {} and not tokens.exists()
        assert [p.read_text() for p in _aside(tokens)] == [garbage]
        ts.create("new", "read")  # writing again does not touch the copy
        assert [p.read_text() for p in _aside(tokens)] == [garbage] and "new" in json.loads(tokens.read_text())

        hooks = tmp_path / "job-tokens.json"
        hooks.write_text("[1, 2]")  # valid JSON, wrong shape
        assert TriggerTokens(hooks).info("nightly") is None and len(_aside(hooks)) == 1

        auth = Auth(tmp_path / "admin.hash", tmp_path / "session.key")
        auth.users_file.write_text(garbage)
        auth.revoked_file.write_text('{"abc": "not a number"}')
        assert auth._users() == {} and auth._revoked() == {}
        assert len(_aside(auth.users_file)) == 1 and len(_aside(auth.revoked_file)) == 1

        st = Store(tmp_path / "ws")
        st.state_dir.mkdir(parents=True)
        (st.state_dir / "outputs.json").write_text(garbage)
        assert st.load_outputs() == {}
        st.record_address("web01", 100, ["10.0.0.5"])
        assert st.load_outputs()["web01"]["vm_id"] == 100
        assert len(_aside(st.state_dir / "outputs.json")) == 1
    assert sum("is corrupt" in m for m in caplog.messages) == 5
    assert not any("abc" in m for m in caplog.messages)  # the content is never logged
    # a missing file is simply empty: no warning, nothing moved
    caplog.clear()
    assert TokenStore(tmp_path / "none.json")._load() == {} and not caplog.messages


# ---- review issue #1 (0.8)

def test_ssh_socket_is_per_machine(tmp_path):
    from proxer.engine.ssh import SSHConnection
    mk = lambda alias: SSHConnection("10.0.0.5", "root", tmp_path / "k", tmp_path / "kh", tmp_path / "c",  # noqa: E731
                                     alias=alias)
    a, b = mk("web-101"), mk("db-102")
    assert a.control_path() != b.control_path() and a.control_path() == mk("web-101").control_path()
    assert f"ControlPath={a.control_path()}" in a.argv()
    assert len(str(a.control_path().name)) == 32


def test_backup_refuses_what_restore_would_refuse(tmp_path):
    import os

    import pytest

    from proxer.backup import create_backup, restore_backup
    ws, etc = tmp_path / "ws", tmp_path / "etc"
    ws.mkdir()
    etc.mkdir()
    (ws / "a.yaml").write_text("a: 1\n")
    os.link(ws / "a.yaml", ws / "b.yaml")          # hard link: stored as a plain file
    (ws / "link").symlink_to("a.yaml")
    with pytest.raises(ValueError, match="link"):
        create_backup(ws, etc, tmp_path / "b")
    assert not list((tmp_path / "b").glob("*"))
    (ws / "link").unlink()
    out = create_backup(ws, etc, tmp_path / "b")
    restore_backup(out, tmp_path / "ws2", tmp_path / "etc2")
    assert (tmp_path / "ws2" / "b.yaml").read_text() == "a: 1\n"


def test_failed_restore_puts_the_old_workspace_back(tmp_path, monkeypatch):
    import shutil

    import pytest

    from proxer import backup
    ws, etc = tmp_path / "ws", tmp_path / "etc"
    (ws / "vms").mkdir(parents=True)
    etc.mkdir()
    (ws / "vms" / "new.yaml").write_text("new\n")
    (ws / "z.yaml").write_text("z\n")
    (etc / "login.yml").write_text("new\n")
    out = backup.create_backup(ws, etc, tmp_path / "b")
    (ws / "vms" / "new.yaml").write_text("current\n")
    (ws / "only-now.yaml").write_text("x\n")
    (etc / "login.yml").write_text("current\n")

    real, calls, failed = shutil.move, [], []

    def flaky(src, dst):
        calls.append(str(dst))
        if str(dst).endswith("login.yml") and ".restore-old" not in str(dst) and len(calls) and not failed:
            failed.append(1)
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(backup.shutil, "move", flaky)
    with pytest.raises(OSError):
        backup.restore_backup(out, ws, etc, force=True)
    monkeypatch.setattr(backup.shutil, "move", real)
    assert (ws / "vms" / "new.yaml").read_text() == "current\n" and (ws / "only-now.yaml").exists()
    assert (etc / "login.yml").read_text() == "current\n"
    assert not list(tmp_path.glob(".restore-*"))
    backup.restore_backup(out, ws, etc, force=True)
    assert (ws / "vms" / "new.yaml").read_text() == "new\n" and not (ws / "only-now.yaml").exists()
    assert (etc / "login.yml").read_text() == "new\n"


def test_cron_preview_reaches_leap_days():
    from datetime import datetime

    from proxer.engine.cron import Cron
    now = datetime(2026, 12, 14, 12, 0)
    assert Cron("0 0 29 2 *").next_after(now) == datetime(2028, 2, 29, 0, 0)
    assert Cron("0 0 30 2 *").next_after(now) is None
    assert Cron("*/5 * * * *").next_after(now) == datetime(2026, 12, 14, 12, 5)
    assert Cron("30 4 * * 1").next_after(now) == datetime(2026, 12, 21, 4, 30)
    assert Cron("0 3 1 * 0").next_after(now) == datetime(2026, 12, 20, 3, 0)   # day or weekday
    assert Cron("15 2 29 2 *").next_after(datetime(2096, 3, 1)) == datetime(2104, 2, 29, 2, 15)
