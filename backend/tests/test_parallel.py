"""Several machines at once (engine/parallel.py, Settings.parallel_machines): only for what reads, with a log that
stays readable and the same results as one after the other."""
import threading
import time

import httpx
import pytest
from test_api import FakeGuest, env, run  # noqa: F401 - pytest fixture
from test_pipelines import jobdef, start, wait
from test_space import df
from test_updates import CHECK_SCRIPT, check_output

from proxer.engine import NullReporter, cancelled
from proxer.engine.imageversions import Registry, parse_ref
from proxer.engine.parallel import LEFT, Buffer, each
from proxer.engine.servicechecks import normalize
from proxer.engine.ssh import Result
from proxer.engine.vulns import Osv

NAMES = ["web01", "web02", "web03", "web04"]
READS = ["updates", "check", "drift", "space-check", "service-check"]


class Run(NullReporter):
    stop = stopped = False

    def cancelled(self):
        return self.stop

    def mark_stopped(self):
        self.stopped = True


# --- the helper ----------------------------------------------------------------------------------------
def test_blocks_and_order():
    r, both = Run(), threading.Barrier(2)
    second_done = threading.Event()

    def work(r, item):
        r.log(f"{item} starts")
        both.wait(10)  # nobody gets past this alone
        r.event("seen", item=item)
        if item == "a":
            assert second_done.wait(10)
        r.log(f"{item} ends")
        return item.upper()

    def end(item, _):
        if item == "b":
            second_done.set()

    got = each(r, ["a", "b"], 2, work, end=end)
    assert got == (["A", "B"], [])  # the order of the items, whoever was first
    assert r.lines[1:] == ["b starts", "b ends", "a starts", "a ends"]  # the log: who was first, in one piece
    assert [e["item"] for e in r.events] == ["b", "a"]


def test_one_after_the_other():
    r, busy = Run(), []

    def work(r, item):
        assert not busy
        busy.append(item)
        r.log(item)
        assert r.lines[-1] == item  # live
        time.sleep(0.01)
        busy.remove(item)
        return item

    assert each(r, [1, 2, 3], 1, work) == ([1, 2, 3], [])
    assert r.lines == [1, 2, 3]


@pytest.mark.parametrize("limit", [1, 2])
def test_cancel_starts_nothing_more(limit):
    r, gate, seen = Run(), threading.Barrier(limit), []

    def work(r_, item):
        seen.append(item)
        gate.wait(10)
        r.stop = True
        return item

    done, left = each(r, list("abcdef"), limit, work)
    assert sorted(done) == sorted(seen) == list("abcdef")[:limit]  # those in work finished
    assert left == list("abcdef")[limit:] and r.stopped and r.lines[-1] == LEFT


def test_cancel_when_all_have_started_leaves_nothing_out():
    r = Run()

    def work(_, item):
        r.stop = True
        return item

    both = threading.Barrier(2)
    done, left = each(r, ["a", "b"], 2, lambda x, i: (both.wait(10), work(x, i))[1])
    assert (done, left, r.stopped) == (["a", "b"], [], False)


def test_an_error_does_not_stop_the_others():
    r, seen = Run(), []

    def work(r, item):
        r.log(f"{item} was here")
        if item in "bd":
            raise RuntimeError(item)
        seen.append(item)

    with pytest.raises(RuntimeError, match="b"):  # the first one in their order
        each(r, list("abcd"), 3, work)
    assert sorted(seen) == ["a", "c"]
    assert r.lines[r.lines.index("b was here") + 1] == "✘ b: ended by an error (RuntimeError)"


def test_the_buffer_answers_for_the_run():
    r = Run()
    r.id = "4711"
    b = Buffer(r)
    b.event("x", a=1)
    assert b.id == "4711" and getattr(b, "limited_to", None) is None and not cancelled(b) and not r.events
    r.stop = True
    assert cancelled(b) and r.stopped
    b.replay()
    assert r.events[0]["a"] == 1 and r.events[0]["t"] <= time.time()


# --- what machines share ----------------------------------------------------------------------------------
def test_one_asks_a_registry_for_all():
    asked = []

    def answer(req):
        asked.append(req.url.path)
        time.sleep(0.05)
        return httpx.Response(200, json={"tags": ["1.2.3", "1.2.4"]})

    reg = Registry(httpx.MockTransport(answer))
    ref = parse_ref("ghcr.io/a/b:1.2.3")
    got = each(Run(), [1, 2, 3], 3, lambda r, i: reg.tags(ref))[0]
    assert got == [["1.2.3", "1.2.4"]] * 3 and len(asked) == 1


def test_osv_is_asked_by_a_few_at_once(tmp_path):
    lock, now, most, asked = threading.Lock(), [0], [0], []

    def answer(req):
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
            asked.append(req.url.path)
        time.sleep(0.01)
        with lock:
            now[0] -= 1
        return httpx.Response(200, json={"id": req.url.path.rsplit("/", 1)[-1], "affected": []})

    def scan(r, n):
        osv = Osv(tmp_path / "osv", transport=httpx.MockTransport(answer))
        try:
            return sorted(osv.details({f"CVE-{n}-{i}" for i in range(10)}))
        finally:
            osv.close()

    got = each(Run(), [1, 2, 3, 4], 4, scan)[0]
    assert [len(g) for g in got] == [10] * 4 and len(asked) == 40 and most[0] <= 6


# --- runs ----------------------------------------------------------------------------------------------------
class Watched(FakeGuest):
    """A guest that counts how many machines are asked at the same time. ``c.meet``: the first command of a machine
    waits there for another machine, so a run that takes one after the other cannot get past it."""

    def __init__(self, c, name, host):
        super().__init__(host)
        self.c, self.name, self.first = c, name, True

    def run(self, script, timeout=900):
        c = self.c
        with c.lock:
            c.busy.append(self.name)
            c.most = max(c.most, len(set(c.busy)))
        try:
            if self.first and c.meet:
                self.first = False
                c.meet.wait(20)
            time.sleep(0.01)
            if self.name in c.broken:
                return Result(255, "", "no route to host")
            if script == CHECK_SCRIPT:
                return Result(0, check_output(), "")
            if "df -PkT" in script:
                return Result(0, df(), "")
            return super().run(script, timeout)
        finally:
            with c.lock:
                c.busy.remove(self.name)


@pytest.fixture
def four(env):  # noqa: F811
    """Four machines that exist, and the way to see who is asked when."""
    c = env
    settings(c, drift_interval_min=0)
    for i, n in enumerate(NAMES):
        r = c.post("/api/vms", json={"name": n, "tags": ["web"], "modules": [{"id": "timezone"}], "guest_drift": True,
                                     "network": {"mode": "static", "address": f"192.168.1.{50 + i}/24",
                                                 "gateway": "192.168.1.1"}})
        assert r.status_code == 201, r.text
    c.lock, c.busy, c.most, c.meet, c.broken = threading.Lock(), [], 0, None, set()
    c.main.engine.connect = lambda vm, host: Watched(c, vm.name, host)
    c.main.engine.health_sleep = lambda s: None
    j = run(c, "deploy")
    assert j["status"] == "succeeded", j["log"][-15:]
    assert c.most == 1  # it changes something
    for n in NAMES:
        c.main.engine.service_state.applied(n, "", {"timezone": [
            {**normalize({"name": "SSH", "service": "ssh"}), "status": "ok", "reason": "", "ms": 1, "checked": 1.0}]})
    return c


def settings(c, **values):
    s = c.get("/api/settings").json()
    r = c.put("/api/settings", json={**s, **values})
    assert r.status_code == 200, r.text


def of_machine(line):
    return next((n for n in NAMES if n in line), None)


def in_one_piece(lines):
    """Whether no machine's lines are torn apart by another's."""
    names = [n for n in map(of_machine, lines) if n]
    changes = [n for i, n in enumerate(names) if i == 0 or names[i - 1] != n]
    return len(changes) == len(set(changes))


def test_the_setting(env):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    assert s["parallel_machines"] == 4
    for bad in (0, 17):
        assert c.put("/api/settings", json={**s, "parallel_machines": bad}).status_code == 422
    settings(c, parallel_machines=16)
    assert c.main.engine.at_once() == 16


@pytest.mark.parametrize("action", READS)
def test_a_run_that_reads(four, action):
    c = four
    c.meet = threading.Barrier(2)
    options = {"vulns": False} if action == "updates" else {}
    j = run(c, action, **options)
    assert c.most >= 2 and not c.meet.broken
    # up to the summary of a drift check, which names the machines once more
    lines = [x for x in j["log"] if not x.startswith(("  ≠", "Plan"))]
    assert {of_machine(x) for x in lines} >= set(NAMES) and in_one_piece(lines), j["log"]
    settings(c, parallel_machines=1)
    c.meet, c.most = None, 0
    one = run(c, action, **options)
    assert c.most == 1 and one["status"] == j["status"]
    assert sorted(x for x in one["log"] if of_machine(x)) == sorted(x for x in j["log"] if of_machine(x))


def test_a_run_that_changes_takes_one_after_the_other(four):
    c = four
    assert run(c, "configure")["status"] == "succeeded"
    assert c.most == 1


def test_results_keep_the_order_and_one_failure_is_one_failure(four):
    c = four
    c.meet, c.broken = threading.Barrier(2), {"web02"}
    r = NullReporter()
    reports = c.main.engine.updates_check(r, vulns=False)
    assert [x["vm"] for x in reports] == NAMES
    assert [bool(x["error"]) for x in reports] == [False, True, False, False]
    assert set(c.main.store.load_updates()) == set(NAMES)  # none wrote over another
    c.meet = threading.Barrier(2)
    res = c.main.engine.configure(r, check_only=True)
    assert [x.vm for x in res] == NAMES and [bool(x.error) for x in res] == [False, True, False, False]
    c.meet = None
    assert run(c, "space-check")["status"] == "failed"
    assert set(c.main.engine.space_state.load()["machines"]) == set(NAMES)


def test_told_once(four):
    c = four
    told = []
    c.main.engine.on_updates = lambda reports: told.append([x["vm"] for x in reports])
    c.main.engine.updates_check(NullReporter(), vulns=False)
    assert told == [NAMES]


def scoped(action, **step):
    return jobdef(stages=[{"name": "look", "steps": [
        {"name": "all", "action": action, "hosts": {"tags": ["web"]}, **step}]}])


@pytest.mark.parametrize("action", ["check", "updates", "space-check", "service-check"])
def test_a_job_step(four, action):
    c = four
    c.meet = threading.Barrier(2)
    jd = scoped(action, **({"options": {"vulns": False}} if action == "updates" else {}))
    assert c.put("/api/job-defs/nightly", json=jd).status_code == 200
    j = start(c)
    assert c.most >= 2
    status = {n: [e["status"] for e in j["events"] if e["type"] == "step_host" and e["host"] == n] for n in NAMES}
    want = "failed" if action in ("space-check", "service-check") else "succeeded"
    assert status == {n: ["running", want] for n in NAMES}
    # The log belongs to the machine whose section it is in, and so does every event.
    sections = [e for e in j["events"] if e["type"] == "section"]
    for i, s in enumerate(sections):
        if s["host"]:
            mine = j["log"][s["line"]:sections[i + 1]["line"]]
            assert mine and {of_machine(x) for x in mine} <= {s["host"], None}, mine
    assert {s["host"] for s in sections} >= set(NAMES)
    assert all(e["ctx"]["host"] == e["vm"] for e in j["events"] if e.get("vm") and e.get("ctx"))


def test_cancel_a_job_step(four):
    c = four
    settings(c, parallel_machines=2)
    c.meet = threading.Barrier(3)  # two machines and this test
    assert c.put("/api/job-defs/nightly", json=scoped("check")).status_code == 200
    jid = c.post("/api/job-defs/nightly/run", json={"params": {}}).json()["id"]
    for _ in range(400):
        if c.meet.n_waiting == 2:
            break
        time.sleep(0.02)
    assert c.post(f"/api/jobs/{jid}/cancel").status_code == 200
    c.meet.wait(20)
    j = wait(c, jid)
    assert j["status"] == "cancelled" and LEFT in j["log"]
    hosts = j["pipeline"]["stages"][0]["steps"][0]["host_status"]
    assert hosts == {"web01": "succeeded", "web02": "succeeded", "web03": "cancelled", "web04": "cancelled"}
