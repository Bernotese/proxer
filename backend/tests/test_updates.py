"""Update status and upgrades: parsers, the check/upgrade flow over a fake guest, jobs and API."""
import json
import re
import shlex
import subprocess
import time

import yaml
from test_api import env, run  # noqa: F401 - pytest fixture

from proxer.engine import NullReporter
from proxer.engine.ssh import Result
from proxer.engine.updates import (
    CHECK_SCRIPT,
    Stack,
    UpgradeOptions,
    collect,
    normalize_ref,
    parse_apt_sim,
    parse_docker,
    registry_error,
    registry_script,
    sections,
    stack_script,
    upgrade,
)

D_OLD = "sha256:" + "a" * 64
D_NEW = "sha256:" + "b" * 64
D_APP = "sha256:" + "c" * 64

APT_SIM = """\
Reading package lists...
Building dependency tree...
Calculating upgrade...
The following NEW packages will be installed:
  linux-image-6.8.0-51-generic
The following packages have been kept back:
  foo-tools
The following upgrades have been deferred due to phasing:
  python3-distupgrade ubuntu-release-upgrader-core
The following packages will be upgraded:
  base-files openssl
2 upgraded, 1 newly installed, 0 to remove and 3 not upgraded.
Inst base-files [13ubuntu10] (13ubuntu10.1 Ubuntu:24.04/noble-updates [amd64])
Inst openssl [3.0.13-0ubuntu3.4] (3.0.13-0ubuntu3.5 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64])
Inst linux-image-6.8.0-51-generic (6.8.0-51.52 Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security [amd64])
Inst libc6 [2.36-9+deb12u7] (2.36-9+deb12u9 Debian:12.8/stable, Debian-Security:12/stable-security [amd64]) []
Conf base-files (13ubuntu10.1 Ubuntu:24.04/noble-updates [amd64])
"""


def container(name, ref, image_id, project=None, wd=None):
    labels = {}
    if project:
        labels = {"com.docker.compose.project": project, "com.docker.compose.service": name.split("-")[1],
                  "com.docker.compose.project.working_dir": wd}
    return {"Name": f"/{name}", "Image": image_id, "State": {"Status": "running"},
            "Config": {"Image": ref, "Labels": labels}}


CONTAINERS = [
    container("app-whoami-1", "traefik/whoami", "sha256:i1", "app", "/opt/stacks/app"),
    container("app-db-1", "postgres:16", "sha256:i2", "app", "/opt/stacks/app"),
    container("builder", "mytool:dev", "sha256:i3"),
    container("pinned", f"nginx@{D_APP}", "sha256:i4"),
    container("moved", "redis:7", "sha256:i5"),
]
IMAGES = [
    {"Id": "sha256:i1", "RepoTags": ["traefik/whoami:latest"], "RepoDigests": [f"traefik/whoami@{D_OLD}"]},
    {"Id": "sha256:i2", "RepoTags": ["postgres:16"], "RepoDigests": [f"postgres@{D_APP}"]},
    {"Id": "sha256:i3", "RepoTags": ["mytool:dev"], "RepoDigests": []},
    {"Id": "sha256:i4", "RepoTags": [], "RepoDigests": [f"nginx@{D_APP}"]},
    {"Id": "sha256:i5", "RepoTags": [], "RepoDigests": [f"redis@{D_OLD}"]},  # tag moved to a newer pull
]
COMPOSE = [{"Name": "app", "Status": "running(2)", "ConfigFiles": "/opt/stacks/app/compose.yaml"}]


def check_output(reboot=True, docker=True, apt_ok=True):
    out = ["@@os", "Ubuntu 24.04.1 LTS", "@@apt-update", "ok" if apt_ok else "failed"]
    if not apt_ok:
        out.append("E: Could not get lock /var/lib/apt/lists/lock")
    out += ["@@apt-sim", APT_SIM, "@@reboot"]
    out += ["yes", "linux-base", "linux-image-6.8.0-51-generic"] if reboot else ["no"]
    out.append("@@docker")
    if docker:
        out += ["yes", "@@containers", json.dumps(CONTAINERS), "@@images", json.dumps(IMAGES),
                "@@compose", json.dumps(COMPOSE)]
    else:
        out.append("no")
    return "\n".join(out) + "\n"


def registry_output(refs):
    out = []
    for i, ref in enumerate(refs):
        if ref == "traefik/whoami":
            out += [f"@@ref {i} 0", D_NEW]
        elif ref == "postgres:16":
            out += [f"@@ref {i} 0", D_APP]
        else:
            out += [f"@@ref {i} 1", "ERROR: toomanyrequests: You have reached your pull rate limit."]
    return "\n".join(out) + "\n"


class Guest:
    """A fake guest that answers the update scripts; records every script it got."""
    host = "10.0.0.5"

    def __init__(self, check=None, fail=()):
        self.check = check or check_output()
        self.fail = fail
        self.scripts: list[str] = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        for needle in self.fail:
            if needle in script:
                return Result(1, "", f"{needle} broke")
        if script == CHECK_SCRIPT:
            return Result(0, self.check, "")
        if "imagetools inspect" in script:
            refs = [shlex.split(m)[0] for m in re.findall(r"\}\}' (.+?) 2>&1\)", script)]
            return Result(0, registry_output(refs), "")
        if "upgrade --with-new-pkgs" in script:
            return Result(0, "Reading package lists...\n2 upgraded, 1 newly installed, 0 to remove and 3 not "
                             "upgraded.\n", "")
        if "reboot-required ]" in script:
            return Result(0, "yes\n", "")
        return Result(0, "", "")


# --- parsers ---------------------------------------------------------------------------------
def test_parse_apt_sim():
    pkgs, held, err = parse_apt_sim(APT_SIM.splitlines())
    by = {p.name: p for p in pkgs}
    assert list(by) == ["base-files", "openssl", "linux-image-6.8.0-51-generic", "libc6"]
    assert by["base-files"].current == "13ubuntu10" and by["base-files"].candidate == "13ubuntu10.1"
    assert not by["base-files"].security and by["openssl"].security and by["libc6"].security
    assert by["linux-image-6.8.0-51-generic"].current is None  # a new package
    assert by["openssl"].origin == "Ubuntu:24.04/noble-updates, Ubuntu:24.04/noble-security"
    assert held == ["foo-tools", "python3-distupgrade", "ubuntu-release-upgrader-core"]
    assert err is None
    assert parse_apt_sim(["E: dpkg was interrupted, you must manually run 'dpkg --configure -a'"])[2]


def test_normalize_ref():
    assert normalize_ref("nginx") == "nginx:latest"
    assert normalize_ref("docker.io/library/nginx:1.27") == "nginx:1.27"
    assert normalize_ref("localhost:5000/tool") == "localhost:5000/tool:latest"
    assert normalize_ref("ghcr.io/a/b:v1") == "ghcr.io/a/b:v1"
    assert normalize_ref(f"nginx@{D_APP}") == f"nginx@{D_APP}"


def test_parse_docker_groups_by_project():
    cts, stacks = parse_docker(CONTAINERS, IMAGES, COMPOSE)
    st = {c.name: c.status for c in cts}
    assert st == {"app-whoami-1": "unknown", "app-db-1": "unknown", "builder": "local", "pinned": "pinned",
                  "moved": "recreate"}
    assert [s.name for s in stacks] == ["app"]
    assert stacks[0].working_dir == "/opt/stacks/app"
    assert stacks[0].containers == ["app-whoami-1", "app-db-1"]
    assert stacks[0].config_files == ["/opt/stacks/app/compose.yaml"]
    # a project only known from labels (compose ls is old or empty)
    _, stacks = parse_docker(CONTAINERS, IMAGES, [])
    assert stacks[0].working_dir == "/opt/stacks/app" and stacks[0].config_files == []


def test_registry_error_messages():
    assert registry_error("toomanyrequests: rate") == "registry rate limit reached"
    assert "private" in registry_error("ERROR: unauthorized: authentication required")
    assert registry_error("manifest unknown") == "tag not found in the registry"
    assert registry_error("something\nodd happened") == "odd happened"


def test_scripts_quote_values():
    s = registry_script(["evil; rm -rf /", "nginx"])
    assert "'evil; rm -rf /'" in s and "@@ref 1" in s
    st = stack_script(Stack(name="my app", working_dir="/opt/stacks/my app", config_files=["/opt/x y/c.yaml"]))
    assert "cd '/opt/stacks/my app'" in st and "-p 'my app'" in st and "-f '/opt/x y/c.yaml'" in st
    assert st.startswith("set -euo pipefail") and "pull -q" in st and "up -d --remove-orphans" in st


# --- flow ----------------------------------------------------------------------------------------
def test_registry_digest_with_an_old_buildx(tmp_path):
    """buildx 0.13 ignores --format and prints the index with all its platforms: the index digest counts."""
    index, arm = "sha256:" + "a" * 64, "sha256:" + "b" * 64
    fake = tmp_path / "docker"
    fake.write_text(f"""#!/bin/sh
[ "$2" = version ] && exit 0
for a; do ref=$a; done
[ "$ref" = gone ] && {{ echo "ERROR: gone: not found"; exit 1; }}
printf 'Name: docker.io/library/web:latest\\nDigest:    {index}\\nManifests:\\n'
printf '  Name: docker.io/library/web:latest@{arm}\\n  Platform: linux/arm/v7\\n\\n\\n'
""")
    fake.chmod(0o755)
    out = subprocess.run(["bash", "-c", registry_script(["web", "gone"])], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"}).stdout
    sec = sections(out)
    assert sec["ref 0 0"] == [index]
    assert sec["ref 1 1"] == ["ERROR: gone: not found"]


def test_collect_full_report():
    g = Guest()
    rep = collect(g, "web01")
    d = rep.to_dict()
    assert d["ok"] and d["os"] == "Ubuntu 24.04.1 LTS" and d["apt_supported"] and not d["apt_error"]
    assert d["summary"] == {"packages": 4, "security": 3, "reboot": True, "images_outdated": 2,
                            "images_unknown": 0}
    assert d["reboot_packages"] == ["linux-base", "linux-image-6.8.0-51-generic"]
    st = {c["name"]: (c["status"], c["note"]) for c in d["containers"]}
    assert st["app-whoami-1"][0] == "outdated"
    assert st["app-db-1"] == ("current", "")
    assert st["moved"][0] == "recreate"
    assert d["stacks"][0]["outdated"] == 1
    # only image tags that are not decided locally go to the registry, and nothing is pulled
    reg = next(s for s in g.scripts if "imagetools" in s)
    assert "traefik/whoami" in reg and "postgres:16" in reg and "mytool" not in reg and "redis" not in reg
    assert not any("pull" in s for s in g.scripts)


def test_collect_rate_limit_is_unknown_not_an_error():
    cts = [container("cache", "valkey/valkey:8", "sha256:v1")]
    imgs = [{"Id": "sha256:v1", "RepoTags": ["valkey/valkey:8"], "RepoDigests": [f"valkey/valkey@{D_OLD}"]}]
    out = check_output(reboot=False).replace(json.dumps(CONTAINERS), json.dumps(cts)) \
        .replace(json.dumps(IMAGES), json.dumps(imgs)).replace(json.dumps(COMPOSE), "[]")
    rep = collect(Guest(check=out), "web01")
    assert rep.ok and rep.containers[0].status == "unknown"
    assert rep.containers[0].note == "registry rate limit reached"
    assert rep.summary()["images_unknown"] == 1 and not rep.reboot_required


def test_collect_without_docker_and_failed_apt_update():
    rep = collect(Guest(check=check_output(docker=False, apt_ok=False)), "web01")
    assert rep.ok and not rep.docker and rep.containers == []
    assert "Could not get lock" in (rep.apt_error or "")
    assert len(rep.packages) == 4  # still lists what the cached lists know


def test_collect_unreachable():
    class Down:
        host = "10.9.9.9"

        def run(self, script, timeout=900):
            return Result(255, "", "ssh: connect to host 10.9.9.9 port 22: No route to host")

    rep = collect(Down(), "web01")
    assert not rep.ok and rep.error.startswith("unreachable") and "No route" in rep.error


def test_upgrade_apt_stacks_reboot():
    g = Guest()
    r = NullReporter()
    sleeps = []
    assert upgrade(g, "web01", r, UpgradeOptions(reboot=True), sleep=sleeps.append)
    joined = "\n".join(g.scripts)
    apt = next(s for s in g.scripts if "upgrade --with-new-pkgs" in s and "apt-get $APT_OPTS" in s)
    assert "DEBIAN_FRONTEND=noninteractive" in apt and "NEEDRESTART_MODE=a" in apt and "force-confold" in apt
    assert "DPkg::Lock::Timeout" in apt and "dist-upgrade" not in joined
    assert "cd /opt/stacks/app\ndocker compose -p app -f /opt/stacks/app/compose.yaml pull -q" in joined
    assert "docker image prune -f" in joined and "systemctl reboot" in joined
    assert sleeps and sleeps[0] == 20
    parts = [(e["part"], e["status"]) for e in r.events]
    assert parts == [("apt", "changed"), ("stack", "ok"), ("reboot", "changed")]


def test_upgrade_selected_stacks_only_and_failures():
    g = Guest(fail=("pull -q",))
    r = NullReporter()
    ok = upgrade(g, "web01", r, UpgradeOptions(apt=False, stacks=["app", "gone"], prune=False))
    assert not ok
    assert not any("upgrade --with-new-pkgs" in s and "APT_OPTS" in s for s in g.scripts)
    assert any("no compose stack 'gone'" in line for line in r.lines)
    # the stack that failed to pull, and the one asked for by name that is not on the guest
    assert [(e["stack"], e["status"]) for e in r.events] == [("gone", "failed"), ("app", "failed")]
    assert not any("prune" in s for s in g.scripts)

    g = Guest()
    r = NullReporter()
    assert upgrade(g, "web01", r, UpgradeOptions(docker=False, stacks=[]))
    assert not any("docker compose" in s for s in g.scripts)


# --- jobs, API, schedules ------------------------------------------------------------------------
def _web(c, **extra):
    r = c.put("/api/vms/web01", json={"name": "web01", "modules": [{"id": "timezone"}],
                                      "network": {"mode": "static", "address": "10.0.0.5/24"}, **extra})
    assert r.status_code == 200, r.text


def test_updates_and_upgrade_jobs(env):  # noqa: F811
    c = env
    guests = {}

    def connect(vm, host):
        guests[vm.name] = guests.get(vm.name) or Guest()
        return guests[vm.name]

    c.main.engine.connect = connect
    _web(c)
    assert c.put("/api/vms/db01", json={"name": "db01", "started": False}).status_code == 200
    assert c.get("/api/updates").json() == {"vms": {}}
    assert c.get("/api/vms/web01/updates").json() == {"vm": "web01", "checked": None}
    assert run(c, "deploy")["status"] == "succeeded"

    j = run(c, "updates")
    assert j["status"] == "succeeded", j["log"]
    assert any("db01: skipped" in line for line in j["log"])
    ev = [e for e in j["events"] if e["type"] == "updates" and e["status"] == "checked"]
    assert ev[0]["vm"] == "web01" and ev[0]["summary"]["packages"] == 4
    data = c.get("/api/updates").json()["vms"]
    assert data["web01"]["summary"]["security"] == 3 and data["web01"]["checked"]
    assert data["db01"]["skipped"] == "not started in the spec"
    assert c.get("/api/vms/web01/updates").json()["reboot_required"] is True
    assert c.get("/api/vms/nope/updates").status_code == 404

    # upgrade needs a target, or all
    j = run(c, "upgrade")
    assert j["status"] == "failed" and "needs a target" in j["log"][-1]
    guests["web01"].scripts.clear()
    j = run(c, "upgrade", "web01", apt=True, docker=True, stacks=["app"], reboot=False)
    assert j["status"] == "succeeded", j["log"]
    assert any("stack app is up to date" in line for line in j["log"])
    assert not any("systemctl reboot" in s for s in guests["web01"].scripts)
    assert CHECK_SCRIPT in guests["web01"].scripts[-3:]  # checked again after the upgrade (then the vuln scan)

    j = run(c, "upgrade", "db01")
    assert j["status"] == "failed"
    assert run(c, "updates", "ghost")["status"] == "failed"

    # deleting the VM forgets its update status
    time.sleep(0.5)  # let the after-job commit of the last job finish
    assert c.delete("/api/vms/db01").json()["ok"]
    assert "db01" not in c.get("/api/updates").json()["vms"]


def test_upgrade_schedule_runs_for_all(env):  # noqa: F811
    from datetime import datetime

    c = env
    body = {"schedules": [{"id": "weekly-upgrade", "cron": "0 4 * * 0", "action": "upgrade",
                           "options": {"reboot": True}},
                          {"id": "nightly-check", "cron": "0 3 * * *", "action": "updates"}]}
    (c.ws / "schedules.yaml").write_text(yaml.safe_dump(body))  # a 0.3 workspace
    assert c.main.store.migrate_schedules() == ["weekly-upgrade", "nightly-check"]
    assert c.put("/api/schedules", json=body).status_code == 405  # the old write API is gone
    r = c.get("/api/schedules")
    assert r.status_code == 200, r.text
    row = next(x for x in r.json() if x["id"] == "job:weekly-upgrade:0")
    assert row["action"] == "pipeline" and row["job_def"] == "weekly-upgrade"
    started = c.main.scheduler.run_due(datetime(2026, 12, 13, 4, 0))  # a Sunday
    assert started == ["job:weekly-upgrade:0"]
    job = c.main.runner.jobs[c.main.store.load_schedule_state()["job:weekly-upgrade:0"]["job"]]
    assert job.action == "pipeline" and job.job_def == "weekly-upgrade" and job.source == "schedule"
    step = c.main.store.get_jobdef("weekly-upgrade").stages[0].steps[0]
    assert step.action == "upgrade" and step.hosts.all and step.options == {"reboot": True}
