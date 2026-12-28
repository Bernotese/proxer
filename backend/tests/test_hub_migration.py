"""An existing workspace meets a Proxer without modules of its own (docs/hub.md, section 7).

The workspace in tests/workspace012/ was written by Proxer 0.12.0. Started with today's Proxer, the modules it
uses are copied into it from the hub snapshot, once, in one commit, and what its machines get stays the same."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from hub012 import MODULES as MODULES_012

from proxer import hub as hubmod
from proxer.engine.modules import order_modules, plan_lines, resolve_inputs, vm_context
from proxer.grants import version_of
from proxer.hub import BUNDLED, Hub, read_lock, snapshot_index, tree_hash, write_lock
from proxer.models import LEGACY_BASELINE_MODULES, Baseline, Settings
from proxer.store import HUB_MIGRATED, Store
from proxer.vault import Vault

pytestmark = pytest.mark.empty_workspace  # no fixtures in the workspace: only what the migration puts there
FIXTURE = Path(__file__).parent / "workspace012"
USED = ["apt", "disks", "docker", "firewall", "journald", "nginx", "node-exporter", "qemu-guest-agent",
        "ssh-hardening", "sudo", "timezone", "unattended-upgrades", "users", "zsh"]
# Steps the hub added since: (module, step). This one acts only where the Docker of the distribution is installed.
ADDED = [("docker", "No packages of the distribution in the way")]


def git(ws: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True, text=True).stdout


def old_workspace(tmp_path: Path) -> Store:
    """A copy of the 0.12 workspace, committed, with the state folder 0.12 left. Not started yet."""
    ws = tmp_path / "ws"
    shutil.copytree(FIXTURE / "workspace", ws)
    (ws / ".proxer").mkdir()
    shutil.copy(FIXTURE / "images-seeded", ws / ".proxer" / "images-seeded")
    git(ws, "init", "-q", "-b", "main")
    git(ws, "add", "-A")
    git(ws, "-c", "user.name=Proxer", "-c", "user.email=proxer@localhost", "commit", "-q", "-m", "a workspace of 0.12")
    return Store(ws, vault=Vault(ws / ".proxer" / "vault.enc", tmp_path / "vault.key"))


def steps_of(store: Store, vm) -> str:
    """The module steps of a machine, in run order: the same function as in workspace012/make.py."""
    mods = store.modules()
    sels = store.selections(vm)
    order, warnings = order_modules([i for i, _, _ in sels], mods)
    given = {i: inp for i, inp, _ in sels}
    lines = [f"! {w}" for w in warnings]
    for mid in order:
        lines.append(f"[{mid}] {mods[mid].name}")
        lines += plan_lines(mods[mid], resolve_inputs(mods[mid], given[mid], {}), vm_context(vm, None, {}, order))
    return "\n".join(lines) + "\n"


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def test_a_workspace_of_0_12_keeps_working(tmp_path):
    st = old_workspace(tmp_path)
    ws = st.root
    before = {rel: data for rel, data in tree(ws).items() if not rel.startswith((".git/", ".proxer/"))}
    commits = len(git(ws, "log", "--oneline").splitlines())
    st.init()

    # one commit: the modules the workspace names, copied from the snapshot, and the lock file
    log = git(ws, "log", "--format=%s").splitlines()
    assert len(log) == commits + 1 and log[0].startswith("proxer: modules and images come from the hub (copied")
    assert git(ws, "status", "--porcelain") == ""
    changed = sorted(set(git(ws, "show", "--name-only", "--format=", "HEAD").split()))
    assert "hub.lock.yaml" in changed and "AGENTS.md" in changed  # AGENTS.md is rewritten on every start
    assert {c.split("/")[1] for c in changed if c.startswith("modules/")} == set(USED)
    assert all(c.startswith("modules/") for c in changed if c not in ("hub.lock.yaml", "AGENTS.md"))

    # nothing the workspace had was changed: machines, hosts, jobs, images, baseline, settings, its own modules
    after = tree(ws)
    for rel, data in before.items():
        if rel != "AGENTS.md":
            assert after[rel] == data, rel
    assert Settings(**yaml.safe_load((ws / "proxer.yaml").read_text())).default_image == "ubuntu-24.04"
    assert [m.id for m in st.load_baseline().modules] == [*LEGACY_BASELINE_MODULES, "node-exporter"]
    assert st.get_vm("plain").image == "ubuntu-24.04"  # a file without `image`: the default image, as before

    # the copies are the modules 0.12 carried, plus what the hub adds: version, min_proxer and service checks
    mods = st.modules()
    assert sorted(mods) == sorted([*USED, "greeter", "logrotate", "motd"])
    assert not [m.id for m in mods.values() if m.errors]
    for mid in USED:
        new, old = tree(ws / "modules" / mid), tree(MODULES_012 / mid)
        new.pop("README.md", None)  # the hub describes each module
        assert sorted(new) == sorted(old), mid
        for rel in old:
            if rel != "module.yaml":
                assert new[rel] == old[rel], (mid, rel)
        spec = yaml.safe_load(new["module.yaml"])
        old_spec = yaml.safe_load(old["module.yaml"])
        for key in ("version", "min_proxer", "checks", "description", "notes"):  # the last two: text for people
            spec.pop(key, None)
            old_spec.pop(key, None)
        spec["steps"] = [s for s in spec["steps"] if (mid, s.get("name")) not in ADDED]
        assert spec == old_spec, mid

    # and every machine gets the steps it got from 0.12
    machines = st.list_machines()
    assert sorted(m.name for m in machines) == ["db01", "pi", "plain", "web01"]
    for m in machines:
        got = [line for line in steps_of(st, m).splitlines() if not any(name in line for _, name in ADDED)]
        assert got == (FIXTURE / "expected" / f"{m.name}.txt").read_text().splitlines(), m.name

    # what the hub says about them
    lock = read_lock(ws)
    assert sorted(lock["modules"]) == sorted([*USED, "logrotate", "motd"])  # greeter was written here
    assert sorted(lock["images"]) == ["debian-12", "debian-13", "ubuntu-22.04", "ubuntu-24.04", "ubuntu-26.04"]
    assert all(e["source"] == BUNDLED for kind in lock.values() for e in kind.values())
    versions = {mid: yaml.safe_load((ws / "modules" / mid / "module.yaml").read_text())["version"] for mid in USED}
    assert {mid: lock["modules"][mid]["version"] for mid in USED} == versions
    assert lock["modules"]["docker"]["sha256"] == tree_hash(ws / "modules" / "docker")
    hub = Hub(st)
    for mid in USED:
        assert hub.module_state(mid) == {"version": versions[mid], "state": "hub"}, mid
    assert hub.module_state("motd")["state"] == "modified"  # the copy changed with "Customize" in 0.12
    assert hub.module_state("logrotate")["state"] == "modified"  # an unchanged copy lacks the hub's two lines
    assert hub.module_state("greeter")["state"] == "own"
    assert "grafana" not in mods  # nobody uses it: it stays in the hub


def test_it_runs_once(tmp_path):
    st = old_workspace(tmp_path)
    st.init()
    assert (st.state_dir / HUB_MIGRATED).exists() and st.migrate_hub() is None
    head = git(st.root, "rev-parse", "HEAD")
    # later the person removes a module and uses one they never had: nothing comes back by itself
    shutil.rmtree(st.root / "modules" / "zsh")
    vm = st.get_vm("db01")
    (st.root / "vms" / "db01.yaml").write_text(yaml.safe_dump({**yaml.safe_load(
        (st.root / "vms" / "db01.yaml").read_text()), "modules": [{"id": "grafana"}]}))
    st.commit("by hand")
    head = git(st.root, "rev-parse", "HEAD")
    Store(st.root, vault=st.vault).init()
    assert git(st.root, "rev-parse", "HEAD") == head and vm.name == "db01"
    assert not (st.root / "modules" / "zsh").exists() and not (st.root / "modules" / "grafana").exists()


def test_a_lock_file_from_before_does_not_stop_it(tmp_path):
    """A Proxer that had the hub and still carried the modules may have written hub.lock.yaml already. The
    marker in .proxer/ decides, and the entries that are there stay."""
    st = old_workspace(tmp_path)
    theirs = {"source": "https://hub.test/site/index.json", "version": "2.3.0", "sha256": "ab" * 32}
    (st.root / "modules" / "docker").mkdir()
    (st.root / "modules" / "docker" / "module.yaml").write_text("id: docker\nname: Docker\nversion: 2.3.0\nsteps: []\n")
    write_lock(st.root, {"modules": {"docker": theirs}, "images": {"debian-13": theirs}})
    st.commit("installed from a hub before the migration")
    st.init()
    assert (st.state_dir / HUB_MIGRATED).exists()
    lock = read_lock(st.root)
    assert lock["modules"]["docker"] == theirs and lock["images"]["debian-13"] == theirs
    assert lock["modules"]["nginx"]["source"] == BUNDLED and lock["images"]["debian-12"]["source"] == BUNDLED
    assert "version: 2.3.0" in (st.root / "modules" / "docker" / "module.yaml").read_text()  # not replaced
    assert (st.root / "modules" / "nginx" / "module.yaml").exists()


def test_a_new_workspace_gets_nothing(tmp_path):
    st = Store(tmp_path / "ws", vault=Vault(tmp_path / "ws/.proxer/vault.enc", tmp_path / "vault.key"))
    st.init()
    assert (st.state_dir / HUB_MIGRATED).read_text() == "new workspace\n"
    assert st.modules() == {} and st.list_images() == [] and st.load_baseline() == Baseline(modules=[])
    assert st.load_settings().default_image == "" and not (st.root / "hub.lock.yaml").exists()
    assert len(git(st.root, "log", "--oneline").splitlines()) == 1
    st.init()
    assert len(git(st.root, "log", "--oneline").splitlines()) == 1


def test_a_baseline_without_a_list_keeps_the_seven_modules(tmp_path):
    """Up to 0.12 a missing baseline.yaml, and one without ``modules``, meant the base setup."""
    for case in ("missing", "no list"):
        st = old_workspace(tmp_path / case)
        if case == "missing":
            (st.root / "baseline.yaml").unlink()
        else:
            (st.root / "baseline.yaml").write_text("enabled: true\n")
        st.commit(case)
        st.init()
        assert [m.id for m in st.load_baseline().modules] == list(LEGACY_BASELINE_MODULES), case
        assert all((st.root / "modules" / m / "module.yaml").exists() for m in LEGACY_BASELINE_MODULES), case
        assert "modules:" in git(st.root, "show", "HEAD:baseline.yaml")


def test_a_workspace_of_0_11_is_split_first_then_filled(tmp_path):
    """The older migrations decide which modules the workspace names: ``base`` becomes seven modules, and
    those are the ones copied."""
    st = old_workspace(tmp_path)
    (st.root / "baseline.yaml").write_text(yaml.safe_dump({"enabled": True, "modules": [
        {"id": "base", "inputs": {"timezone": "UTC"}}]}))
    (st.root / "vms" / "r1.yaml").write_text(yaml.safe_dump({"name": "r1", "image": "debian-13", "modules": [
        {"id": "router", "inputs": {"dhcp": True}}]}))
    st.commit("a workspace of 0.11")
    st.init()
    assert [m.id for m in st.load_baseline().modules] == list(LEGACY_BASELINE_MODULES)
    mods = st.modules()
    assert "base" not in mods and {"router", "dhcp-server", *LEGACY_BASELINE_MODULES} <= set(mods)
    assert [m.id for m in st.get_vm("r1").modules] == ["router", "dhcp-server"]


def test_a_module_that_cannot_be_copied_is_tried_again(tmp_path, monkeypatch):
    st = old_workspace(tmp_path)
    real = hubmod.copy_snapshot_module

    def broken(workspace, module_id, **kw):
        if module_id == "nginx":
            raise hubmod.HubError("module nginx: checksum mismatch", 422)
        return real(workspace, module_id, **kw)

    monkeypatch.setattr(hubmod, "copy_snapshot_module", broken)
    st.init()
    assert not (st.state_dir / HUB_MIGRATED).exists() and not (st.root / "modules" / "nginx").exists()
    assert (st.root / "modules" / "docker" / "module.yaml").exists()  # the rest is there
    monkeypatch.setattr(hubmod, "copy_snapshot_module", real)
    done = st.migrate_hub()
    assert done and done["copied"] == ["nginx"] and (st.state_dir / HUB_MIGRATED).exists()
    assert read_lock(st.root)["modules"]["nginx"]["source"] == BUNDLED


def test_the_snapshot_has_every_module_0_12_carried():
    index = snapshot_index()
    assert index and {d.name for d in MODULES_012.iterdir()} <= {*index["modules"], *index["retired"]}


def test_approvals_for_the_modules_of_the_package_go_on(tmp_path):
    """A Proxer with approvals that still carried the modules gave them the version ``builtin``."""
    st = old_workspace(tmp_path)
    st.vault.init()

    def entry(**kw):
        return {"version": "builtin", "by": "user:admin", "at": 1.0, **kw}

    with st.vault.edit_grants() as table:
        table.pop("", None)
        table["web01"] = {
            "docker": {"a": entry(), "b": entry(version="", revoked=True), "c": entry(version="ab" * 32)},
            "nginx": {"a": entry()},
            "logrotate": {"a": entry()}}  # there is a folder of this id, with other files than the snapshot's
    st.init()
    mine, mods = st.vault.grants()["web01"], st.modules()
    assert mine["docker"]["a"] == entry(version=version_of(mods["docker"]))
    assert mine["nginx"]["a"]["version"] == version_of(mods["nginx"])
    assert mine["docker"]["b"]["revoked"] and mine["docker"]["c"]["version"] == "ab" * 32
    assert mine["logrotate"]["a"]["version"] == "builtin"  # not what was approved
    ask = st.grants.checker({"docker": "web01", "logrotate": "web01"}, mods)
    assert ask("docker", "a") is None
    assert "withdrawn" in ask("docker", "b") and "changed" in ask("docker", "c") and "changed" in ask("logrotate", "a")


def test_a_workspace_without_approvals_gets_them_for_the_copies(tmp_path):
    st = old_workspace(tmp_path)
    st.vault.init()
    vm = yaml.safe_load((st.root / "vms" / "web01.yaml").read_text())
    vm["modules"][1]["inputs"]["server_name"] = "${secret:web/name}"
    (st.root / "vms" / "web01.yaml").write_text(yaml.safe_dump(vm))
    st.vault.put("web/name", "web01.lab.example", "password")
    st.init()
    mods = st.modules()
    assert st.vault.grants()["web01"]["nginx"]["web/name"]["version"] == version_of(mods["nginx"])
    assert st.grants.checker({"nginx": "web01"}, mods)("nginx", "web/name") is None
