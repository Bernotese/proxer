"""The sizes of the machines: reading their memory, what counts as too large or too small, the API and the monitor."""
import time

import pytest
from test_api import env  # noqa: F401

from proxer.engine import sizing
from proxer.engine.sizing import DAY, GB, MB, Floor, Load, Sample, SizingState, advise, loads, parse_probe
from proxer.engine.ssh import Result
from proxer.sizing import SizingMonitor

NOW = 1_800_000_000.0
PROBE = """MemTotal:       {total} kB
MemAvailable:   {free} kB
SwapTotal:       1000000 kB
SwapFree:         900000 kB
oom_kill {oom}
uptime 86400
"""


def probe(total_mb=12000, used_mb=3000, oom=0):
    return PROBE.format(total=total_mb * 1024, free=(total_mb - used_mb) * 1024, oom=oom)


def steps(days=30, cores=6, cpu=0.01, peak=0.1, memory=3 * GB, total=12 * GB, now=NOW):
    return [Load(now - days * DAY + n * 1800, 1800, cores, cpu, peak, memory, total) for n in range(int(days * 48))]


def own(days=30, used=3 * GB, total=12 * GB, now=NOW, oom=None):
    points = [[now - (n + 1) * sizing.SLOT, used, used * 20, 20, total, 0] for n in range(int(days * 4))]
    return {"oom": {"count": 0, "last": oom}, "points": points[::-1]}


def advice(cores=6, memory_mb=12288, container=False, rows=None, mine=None, **kw):
    return advise(cores=cores, memory_mb=memory_mb, container=container, rows=steps() if rows is None else rows,
                  own=mine, now=NOW, **kw)


def test_the_probe():
    got = parse_probe(probe(oom=2))
    assert got == Sample(total=12000 * MB, used=3000 * MB, swap=100000 * 1024, oom=2, uptime=86400)
    assert parse_probe("") is None and parse_probe("MemTotal: 5 kB") is None


def test_the_history_of_proxmox():
    mean = [{"time": NOW - 3600}, {"time": NOW - 1800, "cpu": 0.1, "maxcpu": 4, "mem": 5.5, "maxmem": 100},
            {"time": NOW, "cpu": 0.2, "maxcpu": 4, "mem": 6, "maxmem": 100}]
    top = [{"time": NOW - 1800, "cpu": 0.9, "mem": 50.2}]
    got = loads(mean, top, NOW)  # the first step has no values: it was off
    assert [(r.at, r.span, r.cpu, r.peak, r.memory) for r in got] == \
        [(NOW - 1800, 1800, 0.1, 0.9, 50), (NOW, 1800, 0.2, 0.2, 6)]
    assert loads([], [], NOW) == []


@pytest.mark.parametrize("mb, size", [(300, 512), (1000, 1024), (1100, 1536), (4100, 5120), (9000, 10240),
                                      (17000, 20480), (33000, 40960)])
def test_sizes_people_use(mb, size):
    assert sizing.round_memory(mb) == size


def test_a_machine_with_far_too_much():
    a = advice(mine=own())
    assert (a.state, a.cores, a.memory_mb) == ("smaller", 2, 5120)
    assert a.reasons == ["Uses 0.6 of its 6 CPU at the most.", "Needed 3 GB of its 12 GB memory at the most."]


def test_the_file_cache_is_no_need():
    """Proxmox says 91 % used. Without the machine's own word nothing is said about the memory, up or down."""
    full = steps(memory=11 * GB, cores=2)
    a = advice(cores=2, rows=full)
    assert (a.state, a.memory_mb, a.memory["exact"], a.open) == ("fits", None, False, True)
    a = advice(cores=2, rows=full, mine=own(days=3))
    assert (a.state, a.memory_mb, a.open) == ("early", None, True)  # a week of its answers first
    a = advice(cores=2, rows=full, mine=own(days=8, used=2 * GB))
    assert (a.state, a.memory_mb, a.open) == ("smaller", 3072, False)
    # low even with the cache: that is certain without asking, an appliance for example
    assert advice(cores=2, rows=steps(cores=2)).memory_mb == 5120


def test_too_small():
    a = advice(cores=2, memory_mb=4096, rows=steps(cores=2, cpu=0.9, peak=1.0, total=4 * GB),
               mine=own(used=int(3.8 * GB), total=4 * GB), most_cores=8)
    assert (a.state, a.cores, a.memory_mb) == ("larger", 3, 6144)
    # no more cores than the node has
    a = advice(cores=2, rows=steps(cores=2, cpu=0.9), mine=own(used=8 * GB), most_cores=2)
    assert a.cores is None and "the node has no more" in a.reasons[0]
    # busy with two cores, and meanwhile it has four: that says nothing about four
    assert advice(cores=4, rows=steps(cores=2, cpu=0.9), mine=own(used=8 * GB)).cores is None
    # one full moment is none of these
    once = own(used=2 * GB, total=4 * GB)
    once["points"][5][1] = int(3.9 * GB)
    assert advice(cores=2, memory_mb=4096, rows=steps(cores=2), mine=once).memory_mb is None


def test_a_container_is_measured_by_proxmox():
    a = advice(cores=1, memory_mb=2048, container=True, rows=steps(cores=1, memory=100 * MB, total=2 * GB))
    assert (a.state, a.memory_mb) == ("smaller", 512)
    a = advice(cores=1, memory_mb=512, container=True, rows=steps(cores=1, memory=500 * MB, total=512 * MB))
    assert (a.state, a.memory_mb) == ("larger", 1024)


def test_programs_ended_for_want_of_memory():
    a = advice(mine=own(oom=NOW - DAY))  # with plenty free it was the limit of a container
    assert a.memory_mb is None and "maybe by the limit of a container" in " ".join(a.reasons)
    a = advice(cores=2, memory_mb=4096, rows=steps(cores=2), mine=own(used=int(3.4 * GB), total=4 * GB, oom=NOW - DAY))
    assert a.memory_mb == 5120
    assert advice(mine=own(oom=NOW - 40 * DAY)).memory_mb == 5120  # long ago


def test_what_the_software_asks_for():
    floor = Floor()
    floor.raise_to("Immich", 4, 8192)
    floor.raise_to("nginx", 1, 1024)
    a = advice(mine=own(), floor=floor)
    assert (a.cores, a.memory_mb) == (4, 8192)
    assert "Immich asks for at least 8 GB of memory." in a.reasons
    a = advice(cores=4, memory_mb=8192, rows=steps(cores=4), mine=own(), floor=floor)
    assert (a.state, a.cores, a.memory_mb) == ("fits", None, None)


def test_too_early_and_never_seen():
    assert advice(rows=steps(days=3)).state == "early" and advice(rows=steps(days=3)).cores is None
    assert advice(rows=[]).state == "unknown"


def test_the_record(tmp_path):
    s = SizingState(tmp_path / "sizing.json")
    start = NOW // sizing.SLOT * sizing.SLOT
    for n, used in enumerate((5, 9, 7)):
        s.record("web", Sample(100, used, 0, 0, 1000), now=start + n * 60)
    s.record("web", None, "gone", now=start + 300)
    row = s.load()["web"]
    assert row["points"] == [[start, 9, 21, 3, 100, 0]] and row["error"] == "gone"
    assert row["oom"]["last"] is None
    s.record("web", Sample(100, 5, 0, 2, 2000), now=start + 600)
    assert s.load()["web"]["oom"] == {"count": 2, "last": start + 600}
    s.record("web", Sample(100, 5, 0, 2, 3000), now=start + 1200)
    assert s.load()["web"]["oom"]["last"] == start + 600  # the same two
    s.record("web", Sample(100, 5, 0, 1, 60), now=start + 9000)  # it started again since
    assert s.load()["web"]["oom"] == {"count": 1, "last": start + 9000}
    s.record("web", Sample(100, 5, 0, 1, 60), now=start + 40 * DAY)
    assert len(s.load()["web"]["points"]) == 1  # a month is kept
    s.rename("web", "www")
    assert list(s.load()) == ["www"]
    s.forget("www")
    assert s.load() == {}
    s.record("old", Sample(100, 5, 0, 3, int(90 * DAY)), now=NOW)
    assert s.load()["old"]["oom"]["last"] is None  # nobody knows when that was


class Guest:
    def __init__(self, text):
        self.text = text

    def run(self, script, timeout=0):
        assert "MemAvailable" in script
        return Result(0, self.text, "")


@pytest.fixture
def app(env):  # noqa: F811
    c, main = env, env.main
    now = time.time()
    for name, last, more in (("big", 5, {"cores": 6, "memory_mb": 12288}), ("fresh", 6, {"cores": 2})):
        vm = {"name": name, "vmid": 120 + last, "baseline": False, **more, "networks": [
            {"bridge": "vmbr0", "mode": "static", "address": f"10.0.0.{last}/24", "gateway": "10.0.0.1"}]}
        assert c.post("/api/vms", json=vm).status_code == 201
    row = {"maxcpu": 6, "maxmem": 12 * GB}
    times = [now - (n + 1) * 1800 for n in range(20 * 48)][::-1]
    c.pve.vms[125] = {"vmid": 125, "node": "pve", "status": "running", "polls": 0,
                      "config": {"name": "big", "cores": 6, "memory": 12288, "tags": "proxer"}}
    c.pve.rrd[125, "AVERAGE"] = [{"time": t, "cpu": 0.02, "mem": 3 * GB, **row} for t in times]
    c.pve.rrd[125, "MAX"] = [{"time": t, "cpu": 0.1, "mem": 4 * GB, **row} for t in times]
    main.engine.reach = lambda vm: (Guest(probe()), None, None)
    return c


def test_the_api(app):
    got = app.get("/api/sizing").json()
    assert got["error"] is None and got["free"] == {"memory_mb": 12288 - 6144, "cores": 4}
    big, new = (next(m for m in got["machines"] if m["name"] == n) for n in ("big", "fresh"))
    assert big["state"] == "smaller" and big["suggested"] == {"cores": 2, "memory_mb": 6144}
    assert len(big["history"]) == 60 and big["history"][-1][1:] == [0.12, 0.6, None]
    assert new["state"] == "unknown" and new["reasons"] == ["Not on Proxmox yet."]

    r = app.post("/api/sizing", json={"machines": {"big": big["suggested"], "fresh": {"cores": 2}}})
    assert r.json() == {"changed": ["big"]}
    vm = app.get("/api/vms/big").json()["vm"]
    assert (vm["cores"], vm["memory_mb"]) == (2, 6144)
    assert app.get("/api/sizing").json()["free"] == {"memory_mb": 0, "cores": 0}  # nothing twice
    assert app.get("/api/history").json()[0]["subject"] == "proxer: size of big"

    for bad, status in (({"gone": {"cores": 2}, "big": {"cores": 3}}, 404), ({"big": {"cores": 0}}, 422), ({}, 422)):
        assert app.post("/api/sizing", json={"machines": bad}).status_code == status
    assert app.get("/api/vms/big").json()["vm"]["cores"] == 2


def test_proxmox_does_not_answer(app):
    app.pve.status_code = 500
    app.main.status.clear()
    got = app.get("/api/sizing").json()
    assert got["error"] and {m["state"] for m in got["machines"]} == {"unknown"}


def test_the_monitor(app):
    main, busy = app.main, {"fresh"}
    m = SizingMonitor(main.store, main.engine, lambda name: name in busy)
    assert m.run_due() == ["big"]
    assert m.run_due() == []
    busy.clear()
    assert m.run_due() == ["fresh"]
    row = main.engine.sizing_state.load()["big"]
    assert row["error"] is None and row["points"][0][1] == 3000 * MB
    main.engine.reach = lambda vm: (None, None, "not running on Proxmox (stopped)")
    assert m.run_due(time.time() + 3600) == ["big", "fresh"]
    assert main.engine.sizing_state.load()["big"]["error"] == "not running on Proxmox (stopped)"
    row = next(c for c in app.get("/api/checks").json()["checks"] if c["id"] == "sizing")
    assert row["on"] and row["result"]["state"] == "warn" and row["next"]
    settings = app.get("/api/settings").json()
    assert app.put("/api/settings", json={**settings, "sizing_interval_min": 0}).status_code == 200
    assert m.run_due(time.time() + 9000) == []
    # what leaves the workspace leaves its numbers behind
    assert app.delete("/api/vms/big").status_code == 200
    assert "big" not in main.engine.sizing_state.load()
