"""Several runs at the same time (``parallel_runs``, proxer/claims.py): only those that cannot meet, and nobody is
passed by a later run that is in the way."""
import threading
from dataclasses import fields
from datetime import datetime
from typing import get_args

import pytest
from test_api import env, run  # noqa: F401 - pytest fixture
from test_run_queue import job, no_schedules, post, start, until

from proxer import claims
from proxer.claims import ALONE, Claim, conflict, of_run
from proxer.engine import EngineError, containers, service, vms
from proxer.engine.modules import RunResult
from proxer.jobs import BACKGROUND_WAIT, DONE, Action, Job, JobBusy, JobRunner
from proxer.models import JobDef, ModuleSelection, PipelineStep
from proxer.pipelines import run_pipeline
from proxer.proxmox import ProxmoxClient, ProxmoxError

NAMES = ["web01", "web02", "db01", "ns01"]


def add(c, name, last, **spec):
    r = c.post("/api/vms", json={"name": name, "network": {
        "mode": "static", "address": f"192.168.1.{last}/24", "gateway": "192.168.1.1"}, **spec})
    assert r.status_code == 201, r.text


@pytest.fixture
def c(env):  # noqa: F811
    no_schedules(env, parallel_runs=3)
    for i, n in enumerate(NAMES):
        add(env, n, 50 + i, tags=["web"] if n.startswith("web") else [])
    return env


@pytest.fixture
def held(c, monkeypatch):
    """Every configure, check and power run stays in its machine until ``c.go[name]`` is set; ``c.order``: who began."""
    c.go, c.order, c.inside = {n: threading.Event() for n in [*NAMES, "all"]}, [], set()

    def work(name):
        c.order.append(name)
        c.inside.add(name)
        assert c.go[name].wait(20)
        c.inside.discard(name)

    monkeypatch.setattr(c.main.engine, "configure",
                        lambda r, names=None, **kw: work(names[0] if names else "all") or [])
    monkeypatch.setattr(c.main.engine, "power", lambda r, name, action: work(name))
    yield c
    for e in c.go.values():
        e.set()
    until(lambda: not c.main.runner.busy())


def claim(c, action, target=None, **options):
    return of_run(c.main.store, action, target, options)


def job_claim(c, *steps, **params):
    jd = JobDef(id="j", stages=[{"name": "s", "steps": [{"name": f"s{i}", **s} for i, s in enumerate(steps)]}])
    return of_run(c.main.store, "pipeline", "j", {}, jd, params)


# --- the rules ---------------------------------------------------------------------------------------
def test_every_action_has_its_rule(c):
    """A new action goes alone until somebody decides otherwise: then this list changes."""
    actions = {*get_args(Action), *get_args(PipelineStep.model_fields["action"].annotation)}
    assert claims.READS | claims.WRITES <= actions
    assert actions - claims.READS - claims.WRITES == {
        "destroy", "image-build", "dns-apply", "dns-record", "dns-machines", "proxy-apply", "proxy-host", "nas-apply",
        "nas-share", "pbs-apply", "vm-restore", "restore-test", "certificate", "vm-rename", "module-remove",
        "app-install", "app-remove", "backup", "http"}
    for a in actions - claims.READS - claims.WRITES:
        assert claim(c, a, "web01").alone, a


def test_reading_goes_with_reading(c):
    reads = [claim(c, a) for a in ("plan", "check", "service-check", "space-check", "dns-check", "proxy-check",
                                   "nas-check", "pbs-check")]
    assert all(conflict(a, b) is None for a in reads for b in reads)
    assert conflict(claim(c, "updates"), claim(c, "check")) is None
    assert conflict(claim(c, "updates", "web01"), claim(c, "updates", "web02")) is None
    assert "update check" in conflict(claim(c, "updates"), claim(c, "updates", "web02"))  # one apt list per machine
    assert "drift" in conflict(claim(c, "drift"), claim(c, "drift"))


@pytest.mark.parametrize("action", sorted(claims.WRITES - {"vm-backup", "command"}))
def test_a_change_goes_with_other_machines_only(c, action):
    web = claim(c, action, "web01")
    assert web.writes == {"web01"} and not web.alone
    assert conflict(web, claim(c, "configure", "web02")) is None
    assert conflict(web, claim(c, "check", "web02")) is None
    assert "web01" in conflict(web, claim(c, "configure", "web01"))
    for reader in (claim(c, "check", "web01"), claim(c, "check"), claim(c, "plan"), claim(c, "dns-check", "x")):
        assert conflict(web, reader) and conflict(reader, web)
    assert claim(c, action).alone and claim(c, action, "nobody").alone


def test_what_may_destroy_goes_alone(c):
    assert claim(c, "deploy", "web01", allow_replace=True).alone
    assert claim(c, "apply", "web01", allow_destroy=True).alone
    assert conflict(ALONE, Claim())


def test_a_backup_goes_with_reading_only(c):
    b = claim(c, "vm-backup", "web01")
    assert conflict(b, claim(c, "check", "web02")) is None and conflict(b, claim(c, "check", "web01"))
    assert conflict(b, claim(c, "configure", "web02")) and conflict(b, claim(c, "vm-backup", "web02"))


def test_machines_others_rely_on_go_alone(c, monkeypatch):
    store = c.main.store
    from proxer.models import Integration
    pihole = Integration(id="dns", type="pihole", endpoint="http://192.168.1.53")
    monkeypatch.setattr(store, "list_integrations", lambda: [pihole])
    assert claim(c, "configure", "ns01").alone and not claim(c, "configure", "web01").alone
    assert not claim(c, "check", "ns01").alone
    monkeypatch.setattr(store, "list_integrations", lambda: [
        Integration(id="pbs", type="pbs", endpoint="https://10.9.9.9:8007", config={"machine": "db01"})])
    assert claim(c, "power", "db01").alone
    monkeypatch.setattr(store, "broken_integrations", lambda: {"integrations/x.yaml": "?"})
    assert claim(c, "configure", "web01").alone
    assert c.put("/api/hosts/pi", json={"name": "pi", "address": "192.168.1.99"}).status_code == 200
    monkeypatch.undo()
    assert claim(c, "configure", "pi").alone


def test_a_machine_named_in_the_inputs_is_read(c, monkeypatch):
    store = c.main.store
    said = {"web01": {"url": "postgres://192.168.1.52/shop"}, "web02": {"peers": ["db01"]}}
    monkeypatch.setattr(store, "selections", lambda m, b=None: [("app", said.get(m.name, {}), "")])
    one, two = claim(c, "configure", "web01"), claim(c, "configure", "web02")
    assert one.reads == two.reads == {"db01"} and conflict(one, two) is None
    assert "relies on" in conflict(one, claim(c, "power", "db01"))
    assert conflict(claim(c, "upgrade", "db01"), two)


def peer_module(c):
    folder = c.main.store.modules_dir / "peer"
    folder.mkdir(parents=True)
    (folder / "module.yaml").write_text(
        "id: peer\nname: Peer\nversion: 1.0.0\ndescription: x\ninputs:\n  peer: {type: string, default: db01}\n"
        "  key: {type: secret, default: ns01}\nsteps:\n  - command: {cmd: 'true', creates: /}\n")


def test_the_default_of_a_module_counts_like_a_value(c):
    peer_module(c)
    own = {"name": "c", "action": "configure", "hosts": {"names": ["web02"]}, "modules": [{"id": "peer"}]}
    assert job_claim(c, own).reads == {"db01"}
    own["modules"] = [{"id": "peer", "inputs": {"peer": "web01"}}]
    assert job_claim(c, own).reads == {"web01"}
    vm = c.main.store.get_vm("web01")
    vm.modules = [ModuleSelection(id="peer")]
    c.main.store.save_vm(vm)
    assert claim(c, "configure", "web01").reads == {"db01"}
    # a check asks the other machine too
    assert claim(c, "service-check", "web01").reads == {"web01", "db01"}
    assert conflict(claim(c, "service-check", "web01"), claim(c, "power", "db01"))


def test_inputs_that_change_during_a_run_do_not_reach_a_machine_it_was_not_compared_with(c, monkeypatch):
    peer_module(c)
    vm = c.main.store.get_vm("web01")
    vm.modules = [ModuleSelection(id="peer", inputs={"peer": "none"})]
    c.main.store.save_vm(vm)
    monkeypatch.setattr(service, "run_modules", lambda conn, ctx, sels, *a, **kw: RunResult(vm=ctx["name"]))
    j = Job(id="r", action="configure", target="web01", claim=claim(c, "configure", "web01"))
    assert not c.main.engine.configure(j, ["web01"])[0].error
    vm.modules[0].inputs = {"peer": "db01"}
    c.main.store.save_vm(vm)
    assert "changed while this run was going" in c.main.engine.configure(j, ["web01"])[0].error
    j.claim = ALONE
    assert not c.main.engine.configure(j, ["web01"])[0].error


def test_a_failed_lookup_gives_the_template_lock_back(monkeypatch):
    def broken(*_):
        raise ProxmoxError("no answer")

    monkeypatch.setattr(containers, "system_templates", broken)
    t = containers.SystemTemplate(**{f.name: "" for f in fields(containers.SystemTemplate)})
    containers._LOADING.acquire()
    threading.Timer(0.05, containers._LOADING.release).start()
    with pytest.raises(ProxmoxError):
        containers.fetch_template(None, None, "pve", t, Job(id="r", action="apply"))
    assert not containers._LOADING.locked()


def test_the_machines_of_an_app_belong_together(c, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(c.main.store, "list_apps", lambda *_: [SimpleNamespace(machines=["web01", "db01"])])
    monkeypatch.setattr(c.main.store, "selections", lambda *_: [])
    assert claim(c, "configure", "web01").reads == {"db01"}
    assert conflict(claim(c, "configure", "web01"), claim(c, "configure", "db01"))


def test_the_claim_of_a_job(c):
    web = {"hosts": {"tags": ["web"]}}
    got = job_claim(c, {"action": "configure", **web}, {"action": "check", "hosts": {"names": ["db01"]}})
    assert got == Claim(writes=frozenset({"web01", "web02"}), reads=frozenset({"db01"}), shares=frozenset({"change"}))
    assert job_claim(c, {"action": "apply", "hosts": {"all": True}}).alone  # with machines nobody knows yet
    assert not job_claim(c, {"action": "apply", "hosts": {"all": True, "exclude": ["ns01"]}}).alone
    assert job_claim(c, {"action": "configure", **web}, {"action": "http", "options": {"url": "http://x"}}).alone
    assert job_claim(c, {"action": "configure", **web}, {"action": "dns-apply"}).alone
    assert job_claim(c, {"action": "configure", "hosts": {"tags": ["none"]}}) == Claim()
    talks = job_claim(c, {"action": "command", **web, "options": {"run": "curl http://db01/"}})
    assert talks.reads == {"db01"}
    assert of_run(c.main.store, "pipeline", "j", {}).alone


def test_what_cannot_be_worked_out_goes_alone(c, monkeypatch):
    def broken():
        raise ValueError("hand-edited")

    monkeypatch.setattr(c.main.store, "list_machines", broken)
    assert claim(c, "check", "web01") == ALONE


# --- runs --------------------------------------------------------------------------------------------
def test_two_rollouts_really_overlap(c, monkeypatch):
    """Both are in the middle of their work at the same moment, and each gets a VM of its own."""
    both, seen = threading.Barrier(2), []
    real = ProxmoxClient.post

    def clone(self, path, **data):
        if path.endswith("/clone"):
            seen.append(vms._NEW_VMID.locked())
        return real(self, path, **data)

    monkeypatch.setattr(ProxmoxClient, "post", clone)
    monkeypatch.setattr(c.main.engine, "configure", lambda r, names=None, **kw: (both.wait(20), [])[1])
    a, b = start(c, "deploy", "web01", queue=False), start(c, "deploy", "web02", queue=False)
    until(lambda: job(c, a["id"])["status"] in DONE and job(c, b["id"])["status"] in DONE)
    assert not both.broken and seen == [True, True]
    for j, mine, other in ((a, "web01", "web02"), (b, "web02", "web01")):
        done = job(c, j["id"])
        assert done["status"] == "succeeded", done["log"]
        lines = [x for x in done["log"] if x.startswith(("…", "✔"))]
        assert any(mine in x for x in lines) and not any(other in x for x in lines)
    ids = {n: c.get(f"/api/vms/{n}").json()["vm"]["vmid"] for n in ("web01", "web02")}
    assert ids["web01"] != ids["web02"]
    assert {c.pve.vms[ids[n]]["config"]["name"] for n in ids} == {"web01", "web02"}
    assert {n: c.main.store.load_outputs()[n]["vm_id"] for n in ids} == ids
    opened = {m["name"]: m["kind"] for m in c.get("/api/open-changes").json()["machines"]}
    assert opened.get("web01") != "new" and opened.get("web02") != "new"
    assert not c.main.store._dirty()


def test_a_run_waits_for_the_one_it_meets(held):
    c = held
    a = start(c, "configure", "web01")
    b = start(c, "check", "web01")
    d = start(c, "configure", "db01")
    assert not a["waiting"] and not d["waiting"] and b["waiting"] and b["position"] == 1
    assert b["waits_for"] == {"id": a["id"], "action": "configure", "target": "web01"}
    assert "looks at" in b["waits_why"]
    until(lambda: c.inside == {"web01", "db01"})
    r = post(c, "check", "db01", queue=False)
    assert r.status_code == 409 and r.json()["job"]["id"] == d["id"]  # the one in the way, not just any
    c.go["db01"].set()
    until(lambda: job(c, d["id"])["status"] in DONE)
    assert job(c, b["id"])["waiting"]  # another run ended, not the one it waits for
    c.go["web01"].set()
    until(lambda: job(c, b["id"])["status"] in DONE)
    assert c.order.count("web01") == 2 and job(c, b["id"])["started"] >= job(c, a["id"])["finished"]


def test_nobody_passes_an_earlier_run_that_is_in_the_way(held):
    c = held
    a = start(c, "configure", "web01")
    everyone = start(c, "check")  # looks at all machines, so it waits
    late = start(c, "configure", "web02")  # would go with the first, but not with the one that waits
    other = start(c, "check", "db01")  # meets neither
    assert everyone["waiting"] and late["waiting"] and not other["waiting"]
    assert late["waits_for"]["id"] == everyone["id"] and late["position"] == 2
    with pytest.raises(JobBusy) as e:
        c.main.runner.submit("configure", "web02")
    assert e.value.job.id == late["id"]  # the nearest one it meets
    for n in ("db01", "web01"):
        c.go[n].set()
    until(lambda: "all" in c.inside)
    assert job(c, a["id"])["status"] in DONE and job(c, late["id"])["waiting"]
    c.go["all"].set()
    c.go["web02"].set()
    until(lambda: job(c, late["id"])["status"] in DONE)
    assert set(c.order[:2]) == {"web01", "db01"}  # they go at the same time: either may be the first to begin
    assert c.order[2:] == ["all", "web02"]


def test_no_more_than_the_limit(held):
    c = held
    no_schedules(c, parallel_runs=2)
    start(c, "configure", "web01")
    start(c, "configure", "web02")
    d, e = start(c, "configure", "db01"), start(c, "configure", "ns01")
    assert d["waiting"] and "at most 2 runs" in d["waits_why"] and d["waits_for"] is None  # any run that ends will do
    until(lambda: c.inside == {"web01", "web02"})
    c.go["web02"].set()
    until(lambda: "db01" in c.inside)
    assert job(c, e["id"])["waiting"] and len(c.main.runner._going()) == 2
    no_schedules(c, parallel_runs=3)
    c.main.runner.look_again()  # what every tick of the scheduler does
    until(lambda: "ns01" in c.inside)
    assert c.inside == {"web01", "db01", "ns01"}


def test_with_one_at_a_time_nothing_goes_together(held):
    c = held
    no_schedules(c, parallel_runs=1)
    a, b = start(c, "check", "web01"), start(c, "check", "web02")
    assert b["waiting"] and b["waits_for"]["id"] == a["id"] and b["waits_why"] is None
    assert c.main.runner.jobs[a["id"]].claim.alone
    no_schedules(c, parallel_runs=3)
    c.main.runner.look_again()
    assert job(c, b["id"])["waiting"]  # the first was started as the only one


def test_a_cancel_is_about_one_run(held):
    c = held
    a, b = start(c, "power", "web01", action="start"), start(c, "power", "web02", action="start")
    until(lambda: c.inside == {"web01", "web02"})
    alone = start(c, "image-build", "nope")
    late = start(c, "check", "db01")
    assert alone["waiting"] and late["waiting"] and late["waits_for"]["id"] == alone["id"]
    assert c.post(f"/api/jobs/{alone['id']}/cancel").json() == {"ok": True}
    until(lambda: "db01" in c.inside)  # it waited only for the one that is gone
    assert c.post(f"/api/jobs/{a['id']}/cancel").status_code == 200
    assert job(c, a["id"])["cancel_requested"] and not job(c, b["id"])["cancel_requested"]
    c.go["web01"].set()
    until(lambda: job(c, a["id"])["status"] in DONE)
    assert job(c, b["id"])["status"] == "running" and "web02" in c.inside
    assert not any("cancel" in line for line in job(c, b["id"])["log"])


def test_a_machine_that_joins_after_the_comparison_stays_out(c):
    jd = JobDef(id="web", stages=[{"name": "s", "steps": [
        {"name": "c", "action": "configure", "hosts": {"tags": ["web"]}}]}])
    j = Job(id="late", action="pipeline", target="web", claim=of_run(c.main.store, "pipeline", "web", {}, jd))
    add(c, "web03", 60, tags=["web"])
    with pytest.raises(EngineError, match="changed while it was started"):
        run_pipeline(j, c.main.engine, jd, {})


def test_quiet_means_no_run_at_all(held):
    c = held
    a = start(c, "check", "web01")
    until(lambda: c.inside == {"web01"})
    assert c.post("/api/machines/db01/rename", json={"name": "db02"}).status_code == 409
    c.go["web01"].set()
    until(lambda: job(c, a["id"])["status"] in DONE)


# --- the checks a schedule starts: in the background --------------------------------------------------------
@pytest.fixture
def quietly(held, monkeypatch):
    """``c.scheduled(action)`` starts a check like its schedule does; it takes until ``c.go[action]`` is set."""
    c = held
    c.go |= {"drift": threading.Event(), "updates": threading.Event()}

    def check(name, result):
        def work(*a, **kw):
            c.order.append(name)
            c.inside.add(name)
            assert c.go[name].wait(20)
            c.inside.discard(name)
            return result
        return work

    monkeypatch.setattr(c.main.engine, "drift", check("drift", {"ok": True}))
    monkeypatch.setattr(c.main.engine, "updates_check", check("updates", []))
    monkeypatch.setattr(c.main.runner, "still_due", lambda job: None)  # their intervals are 0 in these tests
    no_schedules(c, parallel_runs=2)
    c.scheduled = lambda action, **options: c.main.runner.submit(action, None, options, source="schedule",
                                                                 actor="scheduler", queue=True)
    return c


def test_a_scheduled_check_that_waits_does_not_hold_up_other_machines(quietly):
    c = quietly
    a = start(c, "configure", "web01")
    drift, updates = c.scheduled("drift"), c.scheduled("updates")
    assert drift.waiting and updates.waiting
    b = start(c, "configure", "web02")  # goes with the first, whatever waits in between
    assert not b["waiting"]
    late = start(c, "configure", "db01")  # waits for room, not for the checks
    assert late["waiting"] and late["waits_for"] is None and "at most 2 runs" in late["waits_why"]
    same = start(c, "configure", "web01")
    assert same["waiting"] and same["waits_for"]["id"] == a["id"]
    c.go["web02"].set()
    until(lambda: "db01" in c.inside)
    assert drift.waiting and updates.waiting  # never beside a change
    assert not {"drift", "updates"} & set(c.order)


def test_scheduled_checks_take_no_room(quietly):
    c = quietly
    drift, updates = c.scheduled("drift"), c.scheduled("updates")
    until(lambda: c.inside == {"drift", "updates"})
    a, b, third = start(c, "check", "web01"), start(c, "check", "web02"), start(c, "check", "db01")
    assert not a["waiting"] and not b["waiting"] and third["waiting"]
    change = start(c, "configure", "ns01")
    assert change["waiting"] and "looks at all of them" in change["waits_why"]  # a check that goes is in the way
    assert drift.status == updates.status == "running"


def test_a_scheduled_check_does_not_wait_for_ever(quietly):
    c = quietly
    start(c, "configure", "web01")
    drift = c.scheduled("drift")
    drift.created -= BACKGROUND_WAIT - 60
    assert not start(c, "configure", "web02")["waiting"]
    drift.created -= 61
    c.go["web02"].set()
    until(lambda: "web02" not in c.inside and len(c.main.runner._going()) == 1)
    late = start(c, "configure", "db01")  # there is room, but now it is the turn of the check
    assert late["waiting"] and late["waits_for"]["id"] == drift.id
    c.go["web01"].set()
    until(lambda: "drift" in c.inside)
    assert job(c, late["id"])["waiting"]
    c.go["drift"].set()
    until(lambda: "db01" in c.inside)


def test_a_check_somebody_asked_for_keeps_its_place(quietly):
    c = quietly
    start(c, "configure", "web01")
    mine = start(c, "updates")
    late = start(c, "configure", "web02")
    assert mine["waiting"] and late["waiting"] and late["waits_for"]["id"] == mine["id"]


def test_a_scheduled_check_somebody_asks_for_as_well_is_theirs(quietly):
    c = quietly
    start(c, "configure", "web01")
    waiting = c.scheduled("updates")
    assert not start(c, "configure", "web02")["waiting"]
    c.scheduled("updates")  # due again: still in the background
    assert waiting.background
    assert start(c, "updates")["id"] == waiting.id and not waiting.background
    c.go["web02"].set()
    until(lambda: len(c.main.runner._going()) == 1)
    late = start(c, "configure", "db01")
    assert late["waiting"] and late["waits_for"]["id"] == waiting.id


def test_a_job_with_a_check_is_not_in_the_background(quietly):
    c = quietly
    start(c, "configure", "web01")
    nightly(c, action="updates")
    c.main.scheduler.run_due(datetime.now())
    waiting, = c.main.runner.waiting()
    assert not waiting.background and start(c, "configure", "web02")["waits_for"]["id"] == waiting.id


def test_with_one_at_a_time_a_scheduled_check_is_a_run_like_any_other(quietly):
    c = quietly
    no_schedules(c, parallel_runs=1)
    first = start(c, "check", "web01")
    drift = c.scheduled("drift")
    late = start(c, "check", "web02")
    assert drift.waiting and late["waits_for"]["id"] == drift.id
    c.go["web01"].set()
    until(lambda: "drift" in c.inside)
    assert job(c, first["id"])["status"] in DONE and job(c, late["id"])["waiting"]
    c.go["drift"].set()
    until(lambda: "web02" in c.inside)


# --- schedules and certificates ---------------------------------------------------------------------------
def nightly(c, **step):
    jd = {"id": "nightly", "stages": [{"name": "s", "steps": [{"name": "c", "action": "check", **step}]}],
          "triggers": {"schedules": ["0 3 1 1 *"]}}
    assert c.put("/api/job-defs/nightly?create=true", json=jd).status_code == 200
    c.main.scheduler.pending["job:nightly:0"] = datetime.now().timestamp() - 60


def test_a_schedule_queues_so_that_it_gets_its_turn(held):
    c = held
    start(c, "configure", "web01")
    nightly(c, hosts={"names": ["web01"]})
    assert c.main.scheduler.run_due(datetime.now()) == ["job:nightly:0"]
    waiting, = c.main.runner.waiting()
    assert waiting.job_def == "nightly" and waiting.source == "schedule"
    late = start(c, "configure", "web01")
    assert late["waits_for"]["id"] == waiting.id
    c.main.scheduler.pending["job:nightly:0"] = datetime.now().timestamp()
    c.main.scheduler.run_due(datetime.now())
    assert len(c.main.runner.waiting()) == 2  # due again meanwhile: still one run


def test_a_schedule_that_is_switched_off_takes_its_waiting_run_along(held):
    c = held
    start(c, "configure", "web01")
    nightly(c, hosts={"names": ["web01"]})
    c.main.scheduler.run_due(datetime.now())
    waiting, = c.main.runner.waiting()
    assert c.main.scheduler.still_due(waiting) is None
    jd = c.main.store.get_jobdef("nightly")
    jd.triggers.schedules = []
    c.main.store.save_jobdef(jd)
    c.main.store.save_certificate_state({"x": {"deploy_job": waiting.id}})
    assert c.main.scheduler.still_due(waiting) is None  # a certificate waits for it as well
    c.main.store.save_certificate_state({})
    c.go["web01"].set()
    until(lambda: waiting.status in DONE)
    assert waiting.status == "failed" and "removed or disabled" in waiting.lines[-1]


def test_what_follows_from_a_run_does_not_pass_one_that_waits(held):
    """The deploy job of a certificate, started when a run ends, is in the way of an earlier run that needs all."""
    c = held
    c.main.runner.idle = lambda: got or got.append(c.main.runner.submit("configure", "web02", queue=True))
    got = []
    start(c, "configure", "web01")
    start(c, "configure", "db01")
    everyone = start(c, "configure")
    c.go["web01"].set()
    until(lambda: got)
    assert got[0].waiting
    c.go["db01"].set()
    until(lambda: "all" in c.inside)
    assert got[0].waiting and job(c, everyone["id"])["status"] == "running"
    c.go["all"].set()
    c.go["web02"].set()
    until(lambda: got[0].status in DONE)


def test_a_restart_brings_back_what_a_schedule_and_a_certificate_had_waiting(held):
    from proxer.engine.certs import deploy_again
    from proxer.scheduler import Scheduler

    c = held
    start(c, "configure", "web01")
    nightly(c, hosts={"names": ["web01"]})
    c.main.scheduler.run_due(datetime.now())
    store = c.main.store
    fresh = JobRunner(c.main.runner.root, c.main.engine)
    fresh.load()
    fresh = JobRunner(c.main.runner.root, c.main.engine)
    fresh.load()  # interrupted once more before anybody took it back
    waited = next(j for j in fresh.jobs.values() if j.job_def == "nightly")
    assert waited.interrupted_in_queue and waited not in fresh.interrupted
    started = []
    fresh.submit_pipeline = lambda jd, **kw: started.append(jd.id) or Job(id="new", action="pipeline")
    assert Scheduler(store, fresh).run_due(datetime.now()) == ["job:nightly:0"] and started == ["nightly"]
    assert store.load_schedule_state()["job:nightly:0"]["job"] == "new"

    store.save_certificate_state({"web": {"deploy_job": waited.id, "deploy_pending": None}, "x": {"deploy_job": "o"}})
    deploy_again(store, waited)
    state = store.load_certificate_state()
    assert state["web"]["deploy_pending"] == "nightly" and not state["x"].get("deploy_pending")


def test_a_plan_that_looked_too_early_does_not_lose_the_new_machine(c):
    """Two rollouts: the plan of one reads web01 as missing, and notes that after the other has created it."""
    from types import SimpleNamespace as Obj

    note, s, web01 = c.main.engine.open, c.main.store.load_settings(), c.main.store.get_vm("web01")
    early = Obj(vms=[Obj(vm=web01, exists=False, changes=[Obj(kind="create")])], broken=True, orphans=[])
    note.created("web01", 104)
    note.planned(early, s)
    note.applied(early.vms, s)
    entry = note._load()["web01"]
    assert entry["vmid"] == 104 and "exists" not in entry
