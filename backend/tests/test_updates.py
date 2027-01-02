"""Update status and upgrades: parsers, the check/upgrade flow over a fake guest, jobs and API."""
import json
import os
import re
import shlex
import subprocess
import time

import pytest
import yaml
from test_api import env, run  # noqa: F401 - pytest fixture

from proxer.engine import EngineError, NullReporter
from proxer.engine.ssh import Result
from proxer.engine.updates import (
    BOOT_ID,
    CHECK_SCRIPT,
    HEALTH_SCRIPT,
    NEWER_KERNEL,
    REBOOT_DUE,
    Health,
    Stack,
    UpgradeOptions,
    collect,
    health,
    health_problems,
    normalize_ref,
    parse_apt_sim,
    parse_docker,
    registry_error,
    registry_script,
    sections,
    stack_script,
    upgrade,
    wait_healthy,
)
from proxer.models import PipelineStep, check_options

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
        if script == REBOOT_DUE:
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
                            "images_unknown": 0, "images_newer": 0}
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


class Rebooting(Guest):
    """A guest with boot IDs. ``asks``: it needs a reboot until it had one; ``after``: what
    it answers once the reboot was started, one per question (the last repeats)."""

    def __init__(self, asks=False, after=(), start=None):
        super().__init__()
        self.asks, self.start = asks, start or Result(0, "", "")
        self.after = list(after) or [Result(255, "", "No route to host"), Result(0, "boot-2\n", "")]
        self.rebooted = 0

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if script == CHECK_SCRIPT:
            return Result(0, check_output(reboot=self.asks and not self.rebooted, docker=False), "")
        if script == HEALTH_SCRIPT:
            return Result(0, health_out(), "")
        if script == REBOOT_DUE:
            return Result(0, "yes\n" if self.asks and not self.rebooted else "no\n", "")
        if script == BOOT_ID:
            if not self.rebooted:
                return Result(0, "boot-1\n", "")
            return self.after.pop(0) if len(self.after) > 1 else self.after[0]
        if "systemctl reboot" in script:
            self.rebooted += self.start.ok
            return self.start
        return Result(0, "", "")


ONLY = {"apt": False, "docker": False}


def test_reboot_only_when_asked_for_unless_forced():
    def go(guest, **kw):
        r, slept = NullReporter(), []
        ok = upgrade(guest, "web01", r, UpgradeOptions(**ONLY, **kw), sleep=slept.append)
        return ok, guest.rebooted, "\n".join(r.lines)

    ok, n, log = go(Rebooting(), reboot=True)
    assert ok and n == 0 and "no reboot required" in log
    ok, n, log = go(Rebooting(asks=True), reboot=True)
    assert ok and n == 1 and "reboot required, rebooting" in log and "back after the reboot" in log
    ok, n, log = go(Rebooting(), force_reboot=True)
    assert ok and n == 1 and "does not ask for it" in log
    ok, n, log = go(Rebooting(asks=True), force_reboot=True)
    assert ok and n == 1 and "reboot required, rebooting" in log


def test_reboot_counts_only_with_another_boot_id():
    def go(**kw):
        r, slept = NullReporter(), []
        g = Rebooting(**kw)
        ok = upgrade(g, "web01", r, UpgradeOptions(**ONLY, force_reboot=True), sleep=slept.append)
        return ok, sum(slept), "\n".join(r.lines), [e["status"] for e in r.events if e.get("part") == "reboot"]

    old, new, gone = Result(0, "boot-1\n", ""), Result(0, "boot-2\n", ""), Result(255, "", "refused")
    # still shutting down, then away, then back
    assert go(after=[old, gone, new])[:2] == (True, 40)
    ok, slept, log, states = go(after=[old])
    assert not ok and slept == 300 and "did not restart within 5 minutes" in log and states == ["changed", "failed"]
    ok, _, log, _ = go(after=[gone])
    assert not ok and "did not come back within 5 minutes" in log
    ok, slept, log, states = go(start=Result(1, "", "no systemctl"))
    assert not ok and slept == 0 and "could not be started: no systemctl" in log and states == ["failed"]


def test_force_reboot_is_for_one_named_machine():
    assert check_options("upgrade", {**ONLY, "force_reboot": True})["force_reboot"] is True
    assert check_options("upgrade", {"machines": ["web01", "web01", "db02"]})["machines"] == ["web01", "db02"]
    for bad, word in (({"force_reboot": True, "all": True}, "only for one machine"),
                      ({"force_reboot": True, "pilot": "web01"}, "only for one machine"),
                      ({"force_reboot": True, "machines": ["web01"]}, "only for one machine"),
                      ({"force_reboot": True, "reboot": False}, "contradict"),
                      ({"force_reboot": "true"}, "force_reboot"),
                      ({"all": True, "machines": ["web01"]}, "give one of them")):
        with pytest.raises(ValueError, match=word):
            check_options("upgrade", bad)
    for options, word in (({"force_reboot": True}, "only when it asks for it"),
                          ({"force_reboot": "${now}"}, "only when it asks for it"),
                          ({"machines": ["web01"]}, "host scope")):
        with pytest.raises(ValueError, match=word):
            PipelineStep(name="u", action="upgrade", options=options)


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
    assert c.post("/api/jobs", json={"action": "updates", "target": "ghost"}).status_code == 422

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
    assert started == ["job:weekly-upgrade:0", "drift"]  # the drift check is due as well, and queues when it has to
    job = c.main.runner.jobs[c.main.store.load_schedule_state()["job:weekly-upgrade:0"]["job"]]
    assert job.action == "pipeline" and job.job_def == "weekly-upgrade" and job.source == "schedule"
    step = c.main.store.get_jobdef("weekly-upgrade").stages[0].steps[0]
    assert step.action == "upgrade" and step.hosts.all and step.options == {"reboot": True}


# --- staged updates: pilot, health check, the rest ------------------------------------------------
def health_out(state="running", failed=(), containers=("app-whoami-1|running|Up 2 minutes",)):
    return "\n".join(["@@state", state, "@@failed", *failed, "@@docker", *containers]) + "\n"


class Scripted:
    """A guest that answers only the health script, with the given answers in order (the last repeats)."""
    host = "10.0.0.5"

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    def run(self, script, timeout=900):
        assert script == HEALTH_SCRIPT
        out = self.answers[min(self.asked, len(self.answers) - 1)]
        self.asked += 1
        return out if isinstance(out, Result) else Result(0, out, "")


def test_health_reads_units_and_containers():
    h = health(Scripted(health_out("degraded", ["nginx.service", "app.service"], [
        "web|running|Up 3 hours (healthy)", "db|running|Up 5 seconds (unhealthy)",
        "cache|running|Up 2 seconds (health: starting)", "job|exited|Exited (1) 4 seconds ago"])))
    assert h.reachable and h.state == "degraded" and h.failed == {"nginx.service", "app.service"}
    assert h.containers == {"web": "running", "db": "unhealthy", "cache": "starting", "job": "exited"}
    down = health(Scripted(Result(255, "", "ssh: connect to host 10.0.0.5 port 22: Connection refused")))
    assert not down.reachable and "Connection refused" in down.error


def test_health_problems_count_only_what_got_worse():
    before = Health(state="degraded", failed={"old.service"}, containers={"web": "running", "job": "exited"})
    same = Health(state="degraded", failed={"old.service"}, containers={"web": "running", "job": "exited"})
    assert health_problems(before, same) == []
    worse = Health(state="degraded", failed={"old.service", "nginx.service"}, containers={"web": "restarting"})
    assert health_problems(before, worse) == ["unit nginx.service failed", "container web is restarting"]
    assert health_problems(before, Health(state="starting")) == ["the system is still starting"]
    assert health_problems(before, Health(reachable=False, error="timeout"))[0].startswith("not reachable")
    # without a reading from before (the guest did not answer then) every failed unit counts
    assert health_problems(None, same) == ["unit old.service failed"]


def test_wait_healthy_asks_until_clean_twice_or_time_is_up():
    sleeps: list[float] = []
    # still starting, then clean twice: healthy after two pauses
    g = Scripted(health_out("starting"), health_out(), health_out())
    r = NullReporter()
    assert wait_healthy(g, "web01", r, Health(), 60, sleep=sleeps.append) == []
    assert g.asked == 3 and sleeps == [5.0, 5.0] and any("not healthy yet" in x for x in r.lines)
    # one clean answer between two bad ones is not enough
    g = Scripted(health_out(), health_out(failed=["nginx.service"]))
    sleeps.clear()
    assert wait_healthy(g, "web01", NullReporter(), Health(), 20, sleep=sleeps.append) == ["unit nginx.service failed"]
    assert sum(sleeps) == 20  # the time limit holds
    # never reachable again (a reboot that does not come back)
    g = Scripted(Result(255, "", "No route to host"))
    assert "not reachable" in wait_healthy(g, "web01", NullReporter(), Health(), 10, sleep=lambda s: None)[0]


def test_staged_options_are_strict():
    assert check_options("upgrade", {"pilot": "web01", "health_timeout": 60}) == {"pilot": "web01",
                                                                                 "health_timeout": 60}
    for bad, word in (({"health_timeout": 60}, "only with pilot"), ({"pilot": "Web 01"}, "not a machine name"),
                      ({"pilot": "web01", "health_timeout": 5}, "health_timeout"),
                      ({"pilot": "web01", "health_timeout": "60"}, "health_timeout")):
        with pytest.raises(ValueError, match=word):
            check_options("upgrade", bad)
    o = UpgradeOptions.from_dict({"pilot": "web01"})
    assert o.pilot == "web01" and o.health_timeout == 120


class StagedGuest(Guest):
    """Guest that also answers the health script: healthy before the update, ``after`` once apt ran."""

    def __init__(self, after=None, **kw):
        super().__init__(**kw)
        self.after = after or health_out()

    def run(self, script, timeout=900):
        if script == HEALTH_SCRIPT:
            self.scripts.append(script)
            return Result(0, self.after if self.updates else health_out(), "")
        return super().run(script, timeout)

    @property
    def updates(self):
        return sum("upgrade --with-new-pkgs" in s and "APT_OPTS" in s for s in self.scripts)


def _three(c, **guests):
    """app01, db02 and web01 (in spec order), deployed, each with a fake guest. ``guests``: name -> guest."""
    made = {n: guests.get(n) or StagedGuest() for n in ("app01", "db02", "web01")}
    order: list[str] = []

    def connect(vm, host):
        if not order or order[-1] != vm.name:
            order.append(vm.name)
        return made[vm.name]

    c.main.engine.connect = connect
    c.main.engine.health_sleep = lambda s: None
    for i, n in enumerate(made):
        r = c.put(f"/api/vms/{n}", json={"name": n, "modules": [{"id": "timezone"}],
                                         "network": {"mode": "static", "address": f"10.0.0.{5 + i}/24"}})
        assert r.status_code == 200, r.text
    assert run(c, "deploy")["status"] == "succeeded"
    order.clear()
    for g in made.values():
        g.scripts.clear()
    return made, order


def _hosts(j):
    return {e["vm"]: e["status"] for e in j["events"] if e["type"] == "rollout_host"}


def test_staged_update_pilot_first_then_the_rest_once(env):  # noqa: F811
    c = env
    made, order = _three(c)
    j = run(c, "upgrade", all=True, pilot="web01", health_timeout=30, docker=False)
    assert j["status"] == "succeeded", j["log"]
    assert order == ["web01", "app01", "db02"]  # the pilot first although it is last in the spec
    assert [g.updates for g in made.values()] == [1, 1, 1]  # the following group starts exactly once
    assert _hosts(j) == {"web01": "healthy", "app01": "healthy", "db02": "healthy"}
    roll = [e for e in j["events"] if e["type"] == "rollout"]
    assert roll[0]["status"] == "running" and roll[0]["group"] == ["app01", "db02"]
    assert roll[-1]["status"] == "succeeded" and roll[-1]["untouched"] == []
    pilot = next(e for e in j["events"] if e["type"] == "rollout_host" and e["status"] == "healthy")
    assert pilot["role"] == "pilot" and pilot["reboot_due"] is True  # the fake guest still asks for a reboot
    assert any("pilot web01 is healthy: continuing with app01, db02" in x for x in j["log"])
    assert any("a reboot is still due" in x for x in j["log"])


def test_staged_update_stops_when_the_pilot_is_not_healthy(env):  # noqa: F811
    c = env
    sick = StagedGuest(after=health_out("degraded", ["nginx.service"], ["app-whoami-1|exited|Exited (1)"]))
    made, order = _three(c, web01=sick)
    slept: list[float] = []
    c.main.engine.health_sleep = slept.append
    j = run(c, "upgrade", all=True, pilot="web01", health_timeout=30, docker=False)
    assert j["status"] == "failed"
    assert sum(slept) == 30  # the check gave up after its time limit
    assert order == ["web01"] and made["app01"].scripts == [] and made["db02"].scripts == []  # untouched
    assert _hosts(j) == {"web01": "failed", "app01": "untouched", "db02": "untouched"}
    paused = [e for e in j["events"] if e["type"] == "rollout"][-1]
    assert paused["status"] == "paused" and paused["failed"] == "web01" and paused["untouched"] == ["app01", "db02"]
    assert paused["problems"] == ["unit nginx.service failed", "container app-whoami-1 is exited"]
    line = next(x for x in j["log"] if "staged update paused" in x)
    assert "pilot web01 failed" in line and "Not updated: app01, db02." in line


def test_staged_update_stops_when_the_pilot_update_fails(env):  # noqa: F811
    c = env
    made, order = _three(c, web01=StagedGuest(fail=("upgrade --with-new-pkgs",)))
    j = run(c, "upgrade", all=True, pilot="web01", docker=False)
    assert j["status"] == "failed" and order == ["web01"]
    assert HEALTH_SCRIPT not in made["web01"].scripts[1:]  # asked once before the update, no check after a failure
    assert [e for e in j["events"] if e["type"] == "rollout"][-1]["problems"][0] == "the update failed"


def test_staged_update_stops_in_the_following_group(env):  # noqa: F811
    c = env
    made, order = _three(c, app01=StagedGuest(after=health_out("starting")))
    j = run(c, "upgrade", all=True, pilot="web01", health_timeout=10, docker=False)
    assert j["status"] == "failed" and order == ["web01", "app01"]
    assert made["db02"].scripts == []
    assert _hosts(j) == {"web01": "healthy", "app01": "failed", "db02": "untouched"}
    line = next(x for x in j["log"] if "staged update paused" in x)
    assert "app01 failed (the system is still starting). Not updated: db02." in line


def test_staged_update_needs_its_pilot(env):  # noqa: F811
    c = env
    made, order = _three(c)
    for pilot, word in (("ghost", "is not among the machines of this run"), ("off01", "cannot be updated now")):
        assert c.put("/api/vms/off01", json={"name": "off01", "started": False}).status_code == 200
        j = run(c, "upgrade", all=True, pilot=pilot)
        assert j["status"] == "failed" and order == [], j["log"]
        line = next(x for x in j["log"] if "staged update not started" in x)
        assert word in line and "No machine was updated." in line
        assert set(_hosts(j).values()) == {"untouched"}


def test_staged_update_cancel_leaves_the_rest_alone(env):  # noqa: F811
    c = env
    made, order = _three(c)

    class Rep(NullReporter):
        stopped = False

        def cancelled(self):
            return bool(made["web01"].updates)  # cancel arrives while the pilot is updated

        def mark_stopped(self):
            self.stopped = True

    r = Rep()
    assert c.main.engine.update(r, None, {"pilot": "web01", "docker": False}) is False
    # the pilot's health check stops asking; the others are never touched
    assert r.stopped and order == ["web01"] and made["app01"].scripts == []
    last = [e for e in r.events if e["type"] == "rollout"][-1]
    assert last["status"] == "paused" and last["problems"] == ["cancelled during the health check"]
    assert last["untouched"] == ["app01", "db02"]


@pytest.fixture
def rebooting(env, monkeypatch):  # noqa: F811
    """app01, db02, web01 and the physical host pi, connected: (client, {name: guest}, the order they were reached)."""
    c = env
    _three(c)
    assert c.post("/api/hosts", json={"name": "pi", "address": "10.0.0.60"}).status_code == 201
    monkeypatch.setattr(c.main.store, "host_connected", lambda h: True)
    made = {n: Rebooting(asks=True) for n in ("app01", "db02", "web01", "pi")}
    order: list[str] = []

    def connect(vm, host):
        order.append(vm.name)
        return made[vm.name]

    c.main.engine.connect = connect
    return c, made, order


def test_a_run_reboots_one_machine_and_checks_it_again(rebooting):
    c, made, _ = rebooting
    made["web01"].asks = False
    assert run(c, "updates", "web01")["status"] == "succeeded"
    j = run(c, "upgrade", "web01", apt=False, docker=False, force_reboot=True)
    assert j["status"] == "succeeded", j["log"]
    assert {n: g.rebooted for n, g in made.items()} == {"app01": 0, "db02": 0, "web01": 1, "pi": 0}
    assert not any("apt-get $APT_OPTS" in s for s in made["web01"].scripts)
    # with nobody named nothing happens, also past the options
    assert run(c, "upgrade", apt=False, docker=False, force_reboot=True)["status"] == "failed"
    with pytest.raises(EngineError, match="name the one machine"):
        c.main.engine.update(NullReporter(), ["web01", "db02"], {**ONLY, "force_reboot": True})
    assert sum(g.rebooted for g in made.values()) == 1


def test_the_report_no_longer_asks_after_the_reboot(rebooting):
    c, made, _ = rebooting
    assert run(c, "updates")["status"] == "succeeded"
    assert c.get("/api/updates").json()["vms"]["db02"]["reboot_required"] is True
    assert run(c, "upgrade", "db02", apt=False, docker=False, force_reboot=True)["status"] == "succeeded"
    got = c.get("/api/updates").json()["vms"]
    assert got["db02"]["reboot_required"] is False and got["app01"]["reboot_required"] is True


def test_staged_reboot_of_named_machines_takes_only_those_that_need_it(rebooting):
    c, made, order = rebooting
    made["app01"].asks = False
    order.clear()
    j = run(c, "upgrade", machines=["app01", "db02", "web01"], pilot="web01", reboot=True, **ONLY)
    assert j["status"] == "succeeded", j["log"]
    assert {n: g.rebooted for n, g in made.items()} == {"app01": 0, "db02": 1, "web01": 1, "pi": 0}
    assert order[0] == "web01" and "pi" not in order
    assert _hosts(j) == {"web01": "healthy", "app01": "healthy", "db02": "healthy"}


@pytest.mark.parametrize("options", [{"all": True, "pilot": "web01"}, {"all": True}, {"machines": ["pi", "web01"]}])
def test_a_physical_host_is_not_rebooted_together_with_others(rebooting, options):
    c, made, _ = rebooting
    j = run(c, "upgrade", reboot=True, **ONLY, **options)
    assert j["status"] == "succeeded", j["log"]
    assert made["pi"].rebooted == 0 and made["web01"].rebooted == 1
    assert any(x.startswith("! pi: a reboot is still due") for x in j["log"])


@pytest.mark.parametrize("options", [{"force_reboot": True}, {"reboot": True}])
def test_a_physical_host_reboots_on_its_own_and_has_more_time(rebooting, options):
    c, made, _ = rebooting
    made["pi"].after = [Result(255, "", "refused")] * 60 + [Result(0, "boot-2\n", "")]  # ten minutes
    j = run(c, "upgrade", "pi", **ONLY, **options)
    assert j["status"] == "succeeded", j["log"]
    assert made["pi"].rebooted == 1 and sum(g.rebooted for g in made.values()) == 1


def test_staged_upgrade_step_in_a_job(env):  # noqa: F811
    c = env
    made, order = _three(c)

    def job(**options):
        step = {"name": "upgrade", "action": "upgrade", "hosts": {"all": True},
                "options": {"docker": False, **options}}
        body = {"id": "staged", "name": "Staged", "stages": [{"name": "update", "steps": [step]}]}
        return c.put("/api/job-defs/staged", json=body)

    assert job(health_timeout=30).status_code == 422  # a health check without a pilot
    assert job(pilot="web01", health_timeout=30).status_code == 200
    jid = c.post("/api/job-defs/staged/run", json={}).json()["id"]
    j = _wait(c, jid)
    assert j["status"] == "succeeded", j["log"]
    assert order == ["web01", "app01", "db02"]
    assert j["pipeline"]["stages"][0]["steps"][0]["host_status"] == {
        "app01": "succeeded", "db02": "succeeded", "web01": "succeeded"}

    made["web01"].after = health_out(failed=["nginx.service"])
    order.clear()
    for g in made.values():
        g.scripts.clear()
    j = _wait(c, c.post("/api/job-defs/staged/run", json={}).json()["id"])
    assert j["status"] == "failed" and order == ["web01"]
    step = j["pipeline"]["stages"][0]["steps"][0]
    assert step["status"] == "failed"
    assert step["host_status"] == {"app01": "skipped", "db02": "skipped", "web01": "failed"}
    notes = {e["host"]: e.get("note") for e in j["events"] if e["type"] == "step_host" and e["status"] != "running"}
    assert notes == {"web01": "unit nginx.service failed", "app01": "not updated: web01 failed",
                     "db02": "not updated: web01 failed"}
    # the pilot may come from a param of the job
    assert job(pilot="${pilot}", health_timeout=30).status_code == 200


def _wait(c, jid):
    for _ in range(400):
        j = c.get(f"/api/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _shell(tmp_path, script, **programs):
    """Runs a script of the check with stand-ins for what it asks."""
    for name, body in programs.items():
        p = tmp_path / name.replace("_", "-")
        p.write_text("#!/bin/bash\n" + body)
        p.chmod(0o755)
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60,
                       env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert r.returncode == 0, r.stderr
    return r.stdout


NEWER = """[ "$1" = --compare-versions ] && [ "$2" != "$4" ] &&
[ "$(printf '%s\\n' "$2" "$4" | sort -V | tail -n1)" = "$2" ]
"""


def _dpkg(*rows):
    """dpkg-query for kernel packages (status, name, version): all of them, or the version of the one named."""
    lines = "\n".join(" ".join(r) for r in rows)
    return f"""case "${{@: -1}}" in
  *'*') cat <<'X'
{lines}
X
  ;;
  *) awk -v p="${{@: -1}}" '$2 == p {{ print $1 " " $3; f = 1 }} END {{ exit !f }}' <<'X'
{lines}
X
  ;;
esac
"""


def test_a_kernel_newer_than_the_running_one_asks_for_a_reboot(tmp_path):
    """Debian writes /var/run/reboot-required only with extra packages."""
    old, new = "linux-image-6.12.123+deb13-cloud-amd64", "linux-image-6.12.124+deb13-cloud-amd64"
    rows = [("ii", old, "6.12.123-1"), ("ii", new, "6.12.124-1"), ("ii", "linux-image-cloud-amd64", "6.12.124-1"),
            ("rc", "linux-image-6.12.200+deb13-cloud-amd64", "6.12.200-1"),
            ("ii", "linux-image-6.12.300+deb13-cloud-amd64-dbg", "6.12.300-1")]

    def newer(running, rows):
        return _shell(tmp_path, NEWER_KERNEL + "newer_kernel", uname=f"echo {running}\n", dpkg=NEWER,
                      dpkg_query=_dpkg(*rows)).strip()

    assert newer("6.12.123+deb13-cloud-amd64", rows) == new
    assert newer("6.12.124+deb13-cloud-amd64", rows) == ""
    assert newer("6.17.2-1-pve", rows) == ""  # a container: the kernel of its host
    assert NEWER_KERNEL in CHECK_SCRIPT and NEWER_KERNEL in REBOOT_DUE


def test_a_mirror_that_does_not_answer_is_no_good_news(tmp_path):
    """apt-get update exits with 0 then and keeps the old lists."""
    def check(update):
        out = _shell(tmp_path, CHECK_SCRIPT, docker="exit 1\n", uname="echo none\n",
                     apt_get=f'case "$1" in update) cat <<X\n{update}\nX\n;; esac\n')
        return sections(out)["apt-update"]

    assert check("Hit:1 http://deb.debian.org/debian trixie InRelease\nReading package lists...") == ["ok"]
    got = check("Err:1 http://deb.debian.org/debian trixie InRelease\nReading package lists...\n"
                "W: Failed to fetch http://deb.debian.org/debian/dists/trixie/InRelease  Could not resolve\n"
                "W: Some index files failed to download. They have been ignored, or old ones used instead.")
    assert got[0] == "failed" and len(got) == 3 and "Failed to fetch" in got[1]


def test_simulated_upgrade_of_debian_13():
    pkgs, held, err = parse_apt_sim("""\
Inst util-linux [2.41-5] (2.41.5-0+deb13u1 Debian:13.8/stable, Debian-Security:13/stable-security [amd64])
Inst linux-base [4.12] (4.12.1 Debian:13.8/stable [all])
Inst linux-image-6.12.124+deb13-cloud-amd64 (6.12.124-1 Debian-Security:13/stable-security [amd64])
Inst linux-image-cloud-amd64 [6.12.38-1] (6.12.124-1 Debian-Security:13/stable-security [amd64])
""".splitlines())
    assert [(p.name, p.current, p.security) for p in pkgs] == [
        ("util-linux", "2.41-5", True), ("linux-base", "4.12", False),
        ("linux-image-6.12.124+deb13-cloud-amd64", None, True), ("linux-image-cloud-amd64", "6.12.38-1", True)]
    assert not held and not err
