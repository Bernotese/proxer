"""Vulnerability scan: inventory parsing, version and CVSS maths, OSV matching, fix status, API, jobs."""
import json

import httpx
import pytest
from test_api import run
from test_updates import CHECK_SCRIPT, Guest, _web, env  # noqa: F401 - pytest fixture

from proxer.engine.ssh import Result
from proxer.engine.vulns import (
    INVENTORY_SCRIPT,
    Osv,
    apk_cmp,
    cvss3_score,
    deb_cmp,
    ecosystem,
    fix_host,
    parse_inventory,
    parse_scan,
    severity_of,
)

UBUNTU_OS = ['os|ID=ubuntu', 'os|VERSION_ID="24.04"', 'os|VERSION="24.04.1 LTS (Noble Numbat)"',
             'os|PRETTY_NAME="Ubuntu 24.04.1 LTS"']
INVENTORY = "\n".join([
    "@@host", *UBUNTU_OS,
    "dpkg|ii \topenssl\t3.0.13-0ubuntu3.4\topenssl\t3.0.13-0ubuntu3.4",
    "dpkg|ii \tlibssl3t64:amd64\t3.0.13-0ubuntu3.4\topenssl\t3.0.13-0ubuntu3.4",
    "dpkg|ii \tbash\t5.2.21-2ubuntu4\t\t",
    "dpkg|rc \told\t1.0\told\t1.0",
    "@@image nginx:1.25 sha256:abc web-nginx-1 other",
    "os|ID=alpine", 'os|VERSION_ID=3.19.1', 'os|PRETTY_NAME="Alpine Linux v3.19"',
    "apk|libcrypto3-3.1.4-r1 x86_64 {openssl} (Apache-2.0) [installed]",
    "@@image gcr.io/distroless/static sha256:def tiny",
    "error|no shell or package database in the image",
]) + "\n"

VULNS = {
    "UBUNTU-CVE-2024-1": {"id": "UBUNTU-CVE-2024-1", "upstream": ["CVE-2024-1"], "summary": "TLS crash",
                          "severity": [{"type": "Ubuntu", "score": "high"}],
                          "affected": [{"package": {"name": "openssl", "ecosystem": "Ubuntu:24.04:LTS"},
                                        "ranges": [{"type": "ECOSYSTEM", "events": [
                                            {"introduced": "0"}, {"fixed": "3.0.13-0ubuntu3.5"}]}]}]},
    "UBUNTU-CVE-2024-2": {"id": "UBUNTU-CVE-2024-2", "aliases": ["CVE-2024-2"], "details": "no fix yet",
                          "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}],
                          "affected": [{"package": {"name": "bash", "ecosystem": "Ubuntu:24.04:LTS"},
                                        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}]}]}]},
    "ALPINE-CVE-2024-3": {"id": "ALPINE-CVE-2024-3", "upstream": ["CVE-2024-3"], "summary": "pkcs12",
                          "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:N/I:N/A:H"}],
                          "affected": [{"package": {"name": "openssl", "ecosystem": "Alpine:v3.19"},
                                        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "3.1.0"},
                                                                                     {"fixed": "3.1.4-r5"}]}]}]},
}


def osv_transport(calls=None):
    def handler(req: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(req.url.path)
        if req.url.path == "/v1/querybatch":
            out = []
            for q in json.loads(req.content)["queries"]:
                eco, name = q["package"]["ecosystem"], q["package"]["name"]
                ids = [k for k, v in VULNS.items() if v["affected"][0]["package"] == {"name": name, "ecosystem": eco}]
                out.append({"vulns": [{"id": i} for i in ids]} if ids else {})
            return httpx.Response(200, json={"results": out})
        vid = req.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=VULNS[vid]) if vid in VULNS else httpx.Response(404)
    return httpx.MockTransport(handler)


def test_versions_and_scores():
    assert deb_cmp("3.0.13-0ubuntu3.5", "3.0.13-0ubuntu3.4") == 1
    assert deb_cmp("1:1.2.13.dfsg-1", "1.3") == 1  # epoch wins
    assert deb_cmp("1.0~rc1-1", "1.0-1") == -1  # tilde sorts first
    assert deb_cmp("2.36-9+deb12u9", "2.36-9+deb12u10") == -1
    assert deb_cmp("1.0-1", "1.0-1") == 0
    assert apk_cmp("3.1.4-r5", "3.1.4-r1") == 1 and apk_cmp("3.1.10-r0", "3.1.9-r3") == 1
    assert cvss3_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H") == 9.8
    assert cvss3_score("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H") == 10.0
    assert cvss3_score("CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:N/I:N/A:H") == 5.5
    assert cvss3_score("garbage") is None
    assert severity_of(VULNS["UBUNTU-CVE-2024-1"], None) == ("high", None)
    assert severity_of(VULNS["UBUNTU-CVE-2024-2"], None) == ("critical", 9.8)
    assert severity_of({}, {"ecosystem_specific": {"urgency": "unimportant"}}) == ("negligible", None)
    cvss = {"severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"}]}
    assert severity_of(cvss, {"ecosystem_specific": {"urgency": "unimportant"}}) == ("negligible", 9.8)
    assert severity_of(cvss, {"ecosystem_specific": {"urgency": "not yet assigned"}}) == ("critical", 9.8)


def test_inventory_parsing():
    assert ecosystem({"ID": "debian", "VERSION_ID": "12"}) == "Debian:12"
    assert ecosystem({"ID": "ubuntu", "VERSION_ID": "25.10", "VERSION": "25.10 (Questing)"}) == "Ubuntu:25.10"
    assert ecosystem({"ID": "fedora", "VERSION_ID": "41"}) is None
    inv = parse_scan(INVENTORY)
    host = inv["host"]
    assert host["ecosystem"] == "Ubuntu:24.04:LTS"
    assert [(p["name"], p["source"]) for p in host["packages"]] == [("openssl", "openssl"), ("libssl3t64", "openssl"),
                                                                    ("bash", "bash")]
    assert host["packages"][2]["source_version"] == "5.2.21-2ubuntu4"
    alp, dist = inv["images"]
    assert alp["image"] == "nginx:1.25" and alp["containers"] == ["web-nginx-1", "other"]
    assert alp["ecosystem"] == "Alpine:v3.19" and alp["packages"][0] == {
        "name": "libcrypto3", "version": "3.1.4-r1", "source": "openssl", "source_version": "3.1.4-r1"}
    assert dist["error"] and not dist["packages"]
    assert parse_inventory([])["error"] == "no package database found"


def test_advisories_are_kept_small():
    from proxer.engine.vulns import slim
    big = {**VULNS["UBUNTU-CVE-2024-1"], "details": "x" * 10000, "references": [{"url": "u"}] * 500}
    big["affected"] = [{**big["affected"][0], "versions": ["1"] * 5000,
                        "ecosystem_specific": {"binaries": [{"binary_name": "b"}] * 5000, "urgency": "low"}}]
    s = slim(big)
    assert "references" not in s and "versions" not in s["affected"][0]
    assert s["affected"][0]["ecosystem_specific"] == {"urgency": "low"}
    assert len(json.dumps(s)) < 2000 and s["summary"] == "TLS crash"


def test_fix_status():
    f = [{"binaries": ["openssl", "libssl3t64"], "fixed": "3.0.13-0ubuntu3.5"},
         {"binaries": ["bash"], "fixed": None}, {"binaries": ["curl"], "fixed": "8.5.0-2ubuntu10.6"}]
    fix_host(f, {"openssl": "3.0.13-0ubuntu3.5", "curl": "8.5.0-2ubuntu10.5"}, "Ubuntu:24.04:LTS")
    assert [x["fix"] for x in f] == ["fixable", "none", "pending"]
    assert f[0]["candidate"] == "3.0.13-0ubuntu3.5"


class VulnGuest(Guest):
    def run(self, script, timeout=900):
        if script == INVENTORY_SCRIPT:
            self.scripts.append(script)
            return Result(0, INVENTORY, "")
        return super().run(script, timeout)


def test_scan_job_api_and_targeted_fix(env):  # noqa: F811
    c = env
    guests = {}

    def connect(vm, host):
        guests[vm.name] = guests.get(vm.name) or VulnGuest()
        return guests[vm.name]

    calls: list[str] = []
    c.main.engine.connect = connect
    c.main.engine.osv_transport = osv_transport(calls)
    _web(c)
    assert run(c, "deploy")["status"] == "succeeded"
    j = run(c, "updates")
    assert j["status"] == "succeeded", j["log"]
    assert any("3 known vulnerabilities" in line for line in j["log"]), j["log"]
    rep = c.get("/api/vulns").json()["vms"]["web01"]
    assert rep["ecosystem"] == "Ubuntu:24.04:LTS" and rep["packages_scanned"] == 3
    by = {f["id"]: f for f in rep["findings"]}
    ssl = by["UBUNTU-CVE-2024-1"]
    # openssl is in the update check's apt list with 3.0.13-0ubuntu3.5: fixable now
    assert ssl["fix"] == "fixable" and ssl["binaries"] == ["libssl3t64", "openssl"] and ssl["cve"] == "CVE-2024-1"
    assert by["UBUNTU-CVE-2024-2"]["fix"] == "none" and by["UBUNTU-CVE-2024-2"]["severity"] == "critical"
    img = by["ALPINE-CVE-2024-3"]
    assert img["target"] == "image" and img["image"] == "nginx:1.25" and img["fix"] in ("rebuild", "image-update")
    assert [i["image"] for i in rep["images"]] == ["nginx:1.25", "gcr.io/distroless/static"]
    assert rep["images"][1]["error"]
    assert rep["summary"]["total"] == 3 and rep["summary"]["critical"] == 1
    assert [f["id"] for f in c.get("/api/vulns", params={"severity": "high"}).json()["vms"]["web01"]["findings"]] \
        == ["UBUNTU-CVE-2024-2", "UBUNTU-CVE-2024-1"]
    assert [f["id"] for f in c.get("/api/vulns", params={"fixable": True}).json()["vms"]["web01"]["findings"]] \
        == ["UBUNTU-CVE-2024-1"]
    details = [p for p in calls if p.startswith("/v1/vulns/")]
    assert len(details) == 3

    # a second scan uses the advisory cache
    calls.clear()
    assert run(c, "updates", "web01")["status"] == "succeeded"
    assert not [p for p in calls if p.startswith("/v1/vulns/")]
    # without the scan
    guests["web01"].scripts.clear()
    assert run(c, "updates", "web01", vulns=False)["status"] == "succeeded"
    assert INVENTORY_SCRIPT not in guests["web01"].scripts

    # fix: only the affected packages, then check and scan again
    guests["web01"].scripts.clear()
    j = run(c, "upgrade", "web01", apt=True, docker=False, packages=["openssl", "libssl3t64"])
    assert j["status"] == "succeeded", j["log"]
    s = guests["web01"].scripts
    assert any("install --only-upgrade openssl libssl3t64" in x for x in s)
    assert not any("$APT_OPTS upgrade --with-new-pkgs" in x for x in s)
    assert s[-1] == INVENTORY_SCRIPT and CHECK_SCRIPT in s
    r = c.post("/api/jobs", json={"action": "upgrade", "target": "web01", "options": {"packages": ["x; rm -rf /"]}})
    assert r.status_code == 422

    # OSV down: the update check still works, the scan says why it has no result
    c.main.engine.osv_transport = httpx.MockTransport(lambda req: httpx.Response(503))
    import shutil
    shutil.rmtree(c.main.store.state_dir / "osv", ignore_errors=True)
    assert run(c, "updates", "web01")["status"] == "succeeded"
    assert "OSV.dev not reachable" in c.get("/api/vulns").json()["vms"]["web01"]["error"]

    c.delete("/api/vms/web01")
    assert c.get("/api/vulns").json() == {"vms": {}}


def test_advisories_are_narrowed_to_the_guests_ecosystem_and_packages(tmp_path):
    """A kernel advisory lists every flavour of every release; only the guest's own entries are kept."""
    import httpx

    from proxer.engine.vulns import Osv, slim

    big = {"id": "UBUNTU-CVE-1", "summary": "x", "affected": [
        {"package": {"name": f"linux-{flavour}", "ecosystem": eco}, "versions": ["1"] * 500,
         "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "6.8.0-50.51"}]}]}
        for eco in ("Ubuntu:22.04:LTS", "Ubuntu:24.04:LTS") for flavour in ("aws", "azure", "gcp")]
        + [{"package": {"name": "linux", "ecosystem": "Ubuntu:24.04:LTS"},
            "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": "6.8.0-50.51"}]}]}]}
    assert len(slim(big)["affected"]) == 7 and len(slim(big, "Ubuntu:24.04:LTS")["affected"]) == 4
    calls = []

    def handler(req):
        calls.append(req.url.path)
        return httpx.Response(200, json=big)

    osv = Osv(tmp_path / "osv", transport=httpx.MockTransport(handler))
    (tmp_path / "osv").mkdir(exist_ok=True)
    (tmp_path / "osv" / "OLD.v2.json").write_text("{}")
    got = osv.details({"UBUNTU-CVE-1"}, "Ubuntu:24.04:LTS", {"linux"})
    assert [a["package"]["name"] for a in got["UBUNTU-CVE-1"]["affected"]] == ["linux"]
    assert osv.details({"UBUNTU-CVE-1"}, "Ubuntu:24.04:LTS", {"linux"}) == got and len(calls) == 1  # cached
    Osv(tmp_path / "osv")  # a new client drops caches of older formats
    assert not (tmp_path / "osv" / "OLD.v2.json").exists()
    assert list((tmp_path / "osv").glob("*.v3.json"))


def test_kernel_findings_follow_the_running_kernel_and_the_meta_package():
    from proxer.engine.vulns import judge_kernel, kernel_meta, parse_inventory, summarize

    def pkg(name, ver, src):
        return f"dpkg|ii \t{name}\t{ver}\t{src}\t{ver}"

    inv = parse_inventory([
        "os|ID=ubuntu", "os|VERSION_ID=\"24.04\"", "os|VERSION=\"24.04 LTS\"", "kernel|6.8.0-45-generic",
        pkg("linux-image-6.8.0-31-generic", "6.8.0-31.31", "linux-signed"),
        pkg("linux-image-6.8.0-45-generic", "6.8.0-45.45", "linux-signed"),
        pkg("linux-modules-6.8.0-45-generic", "6.8.0-45.45", "linux"),
        pkg("linux-image-virtual", "6.8.0.45.45", "linux-meta"), pkg("linux-base", "4.5", "linux-base"),
        pkg("openssl", "3.0.1", "openssl")])
    assert inv["kernel"] == "6.8.0-45-generic" and kernel_meta(inv["packages"]) == ["linux-image-virtual"]

    def f(vid, bins, ver, fixed):
        return {"id": vid, "binaries": bins, "version": ver, "fixed": fixed, "severity": "high", "fix": "pending",
                "candidate": None, "package": "linux"}

    def findings():
        return [f("CVE-1", ["linux-image-6.8.0-31-generic"], "6.8.0-31.31", "6.8.0-40.40"),   # old kernel
                f("CVE-2", ["linux-image-6.8.0-45-generic"], "6.8.0-45.45", "6.8.0-50.51"),
                f("CVE-2", ["linux-modules-6.8.0-45-generic"], "6.8.0-45.45", "6.8.0-50.51"),  # same advisory
                f("CVE-3", ["linux-modules-6.8.0-45-generic"], "6.8.0-45.45", "6.8.0-60.60"),
                f("CVE-4", ["linux-modules-6.8.0-45-generic"], "6.8.0-45.45", None),
                {**f("CVE-9", ["openssl"], "3.0.1", "3.0.2"), "package": "openssl", "fix": "fixable"}]

    up = {"linux-image-virtual": "6.8.0.50.50", "linux-image-6.8.0-50-generic": "6.8.0-50.51"}
    got, info = judge_kernel(findings(), inv, up, "Ubuntu:24.04:LTS")
    by = {x["id"]: x for x in got}
    assert sorted(by) == ["CVE-2", "CVE-3", "CVE-4", "CVE-9"] and len(got) == 4
    assert by["CVE-2"]["fix"] == "fixable" and by["CVE-2"]["upgrade"] == ["linux-image-virtual"]
    assert by["CVE-2"]["candidate"] == "6.8.0-50.51"
    assert by["CVE-3"]["fix"] == "pending" and by["CVE-4"]["fix"] == "none" and by["CVE-9"]["fix"] == "fixable"
    assert info == {"running": "6.8.0-45-generic", "version": "6.8.0-45.45",
                    "installed": ["6.8.0-31.31", "6.8.0-45.45"],
                    "newest": "6.8.0-45.45", "candidate": "6.8.0-50.51", "meta": ["linux-image-virtual"],
                    "reboot": False, "assessed": True}
    assert summarize(got)["kernel"] == 3

    # without a meta package a new kernel never arrives by itself
    bare = {**inv, "packages": [p for p in inv["packages"] if p["source"] != "linux-meta"]}
    got, info = judge_kernel(findings(), bare,
                             {"linux-image-6.8.0-50-generic": "6.8.0-50.51"}, "Ubuntu:24.04:LTS")
    assert {x["id"]: x["fix"] for x in got}["CVE-2"] == "pending" and info["meta"] == []

    # the fixed kernel is installed but the old one still runs: reboot
    inv2 = {**inv, "kernel": "6.8.0-31-generic"}
    got, info = judge_kernel(findings(), inv2, {}, "Ubuntu:24.04:LTS")
    assert [(x["id"], x["fix"]) for x in got if x.get("kernel")] == [("CVE-1", "reboot")] and info["reboot"]

    # no kernel package (a container image): nothing changes
    got, info = judge_kernel([findings()[-1]], {"packages": [], "kernel": ""}, {}, "Debian:12")
    assert info is None and len(got) == 1


@pytest.mark.parametrize("name,meta", [
    ("linux-image-amd64", True), ("linux-image-cloud-amd64", True), ("linux-image-rt-amd64", True),
    ("linux-image-arm64", True), ("linux-image-cloud-arm64", True), ("linux-image-686-pae", True),
    ("linux-image-generic", True), ("linux-image-virtual", True), ("linux-image-kvm", True),
    ("linux-image-lowlatency", True), ("linux-image-generic-hwe-24.04", True),
    ("linux-image-generic-hwe-24.04-edge", True),
    ("linux-image-amd64-dbg", False), ("linux-image-6.12.124+deb13-cloud-amd64", False),
    ("linux-image-6.8.0-45-generic", False), ("linux-libc-dev", False), ("linux-base", False)])
def test_kernel_meta_packages_of_every_flavour(name, meta):
    from proxer.engine.vulns import kernel_meta
    assert kernel_meta([{"name": name, "source": "linux-signed-amd64"}]) == ([name] if meta else [])


def debian(running, *packages):
    def row(name, ver, src, sver):
        return f"dpkg|ii \t{name}\t{ver}\t{src}\t{sver}"
    return parse_inventory(["os|ID=debian", "os|VERSION_ID=13", f"kernel|{running}", *(row(*p) for p in packages)])


def test_debian_kernels_are_looked_up_as_linux(tmp_path):
    """Debian's signed kernels come from the source linux-signed-amd64, which no advisory names: without its real source
    an outdated kernel looked as if it had no vulnerability at all."""
    from proxer.engine.vulns import judge_kernel, match

    asked = []

    def osv(request):
        if request.method == "POST":
            out = []
            for q in json.loads(request.content)["queries"]:
                asked.append((q["package"]["name"], q["version"]))
                hit = [f"DEBIAN-CVE-{i}" for i in {"6.12.123-1": (1, 2), "6.12.124-1": (2,)}.get(q["version"], ())]
                out.append({"vulns": [{"id": i} for i in hit]} if q["package"]["name"] == "linux" else {})
            return httpx.Response(200, json={"results": out})
        vid = request.url.path.rsplit("/", 1)[1]
        fixed = [{"fixed": "6.12.124-1"}] if vid.endswith("1") else []
        return httpx.Response(200, json={"id": vid, "upstream": [vid[7:]], "affected": [{
            "package": {"name": "linux", "ecosystem": "Debian:13"},
            "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, *fixed]}]}]})

    def signed(name, n):
        return (name, f"6.12.{n}-1", "linux-signed-amd64", f"6.12.{n}+1")

    # two flavours of the same version: the one that runs counts, whichever is listed first
    inv = debian("6.12.123+deb13-cloud-amd64", signed("linux-image-6.12.123+deb13-amd64", 123),
                 signed("linux-image-6.12.123+deb13-cloud-amd64", 123),
                 signed("linux-image-6.12.124+deb13-cloud-amd64", 124), signed("linux-image-cloud-amd64", 124),
                 ("linux-libc-dev", "6.12.120-1", "linux", "6.12.120-1"))
    got, info = judge_kernel(match(inv, Osv(tmp_path, httpx.MockTransport(osv))), inv, {}, "Debian:13")
    assert {n for n, _ in asked} == {"linux"} and ("linux", "6.12.123-1") in asked
    assert {f["id"]: f["fix"] for f in got} == {"DEBIAN-CVE-1": "reboot", "DEBIAN-CVE-2": "none"}
    assert info["meta"] == ["linux-image-cloud-amd64"] and info["reboot"] and info["assessed"]
    assert all(f["kernel"] == "6.12.123+deb13-cloud-amd64" for f in got)

    # the new kernel is only offered so far: the meta package brings it
    inv = debian("6.12.123+deb13-cloud-amd64", signed("linux-image-6.12.123+deb13-cloud-amd64", 123),
                 signed("linux-image-cloud-amd64", 123))
    up = {"linux-image-cloud-amd64": "6.12.124-1", "linux-image-6.12.124+deb13-cloud-amd64": "6.12.124-1"}
    got, _ = judge_kernel(match(inv, Osv(tmp_path, httpx.MockTransport(osv))), inv, up, "Debian:13")
    one = next(f for f in got if f["id"] == "DEBIAN-CVE-1")
    assert one["fix"] == "fixable" and one["upgrade"] == ["linux-image-cloud-amd64"]


def test_a_kernel_of_another_origin_is_not_assessed():
    from proxer.engine.vulns import judge_kernel

    pve = debian("6.17.2-1-pve",
                 ("proxmox-kernel-6.17.2-1-pve-signed", "6.17.2-1", "proxmox-kernel-signed-6.17", "6.17.2+1"))
    _, info = judge_kernel([], pve, {}, "Debian:13")
    assert info["assessed"] is False and info["running"] == "6.17.2-1-pve" and not info["reboot"]
    both = debian("6.17.2-1-pve",
                  ("linux-image-6.12.124+deb13-amd64", "6.12.124-1", "linux-signed-amd64", "6.12.124+1"))
    _, info = judge_kernel([], both, {}, "Debian:13")
    assert info["assessed"] is False and not info["reboot"]
    # a container has the kernel of its host and no package of one
    assert judge_kernel([], debian("6.17.2-1-pve", ("bash", "5", "bash", "5")), {}, "Debian:13")[1] is None


def test_interval_and_alert_on_new_findings(env):  # noqa: F811
    import json

    from proxer.scheduler import all_schedules
    c = env
    guests = {}

    def connect(vm, host):
        guests[vm.name] = guests.get(vm.name) or VulnGuest()
        return guests[vm.name]

    sent: list[dict] = []

    def discord(req):
        sent.append(json.loads(req.content))
        return httpx.Response(204)

    c.main.engine.connect = connect
    c.main.engine.osv_transport = osv_transport([])
    c.main.DISCORD_TRANSPORT = httpx.MockTransport(discord)
    _web(c)
    assert run(c, "deploy")["status"] == "succeeded"

    s = c.get("/api/settings").json()
    assert s["updates_interval_hours"] == 0 and s["alerts"]["min_severity"] == "high"
    assert "updates" not in {t.id for t in all_schedules(c.main.store)}
    c.post("/api/secrets", json={"name": "db/pw", "value": "some-password-1"})
    ops = {"type": "discord", "name": "ops", "events": ["vulns"], "mention": "@here"}
    r = c.put("/api/settings", json={**s, "notifications": [{**ops, "secret": "db/pw"}]})
    assert r.status_code == 422, r.text
    assert c.put("/api/settings", json={**s, "notifications": [{**ops, "secret": "nope/x"}]}).status_code == 404
    c.post("/api/discord/webhooks", json={"name": "discord/ops", "url": "https://discord.com/api/webhooks/1/abc"})
    r = c.put("/api/settings", json={**s, "updates_interval_hours": 6, "public_url": "https://proxer.lab",
                                     "notifications": [{**ops, "secret": "discord/ops"}]})
    assert r.status_code == 200, r.text
    trig = {t.id: t for t in all_schedules(c.main.store)}["updates"]
    assert trig.cron == "17 */6 * * *" and trig.action == "updates" and trig.builtin
    assert any(row["id"] == "updates" for row in c.get("/api/schedules").json())

    j = run(c, "updates")
    assert j["status"] == "succeeded" and any("new findings, notifying" in x for x in j["log"]), j["log"]
    assert c.main.notifier.flush() and len(sent) == 1
    e = sent[0]["embeds"][0]
    # high and worse: the critical and the high one, not the medium one in the image
    assert e["title"] == "2 new known vulnerabilities on 1 machine" and e["url"] == "https://proxer.lab/#/updates"
    assert "web01: 1 critical, 1 high" in e["description"]
    assert "CVE-2024-1 (openssl)" in e["description"] and sent[0]["content"] == "@here"
    assert "abc" not in json.dumps(sent[0]) and "abc" not in "\n".join(j["log"])
    assert len(c.get("/api/vulns").json()["vms"]["web01"]["new"]) == 3

    # the same findings again: nothing new, no message
    assert run(c, "updates")["status"] == "succeeded"
    assert c.main.notifier.flush() and len(sent) == 1 and c.get("/api/vulns").json()["vms"]["web01"]["new"] == []

    # Discord down: the check still succeeds and says so
    import shutil
    (c.main.store.state_dir / "vulns.json").unlink()
    shutil.rmtree(c.main.store.state_dir / "osv", ignore_errors=True)
    c.main.DISCORD_TRANSPORT = httpx.MockTransport(lambda req: httpx.Response(500))
    j = run(c, "updates")
    assert j["status"] == "succeeded" and c.main.notifier.flush()
    assert not c.main.notifier.last["ops"]["ok"]


def test_update_interval_as_cron():
    from types import SimpleNamespace

    from proxer.scheduler import _updates_triggers, parse

    def cron(h):
        store = SimpleNamespace(load_settings=lambda: SimpleNamespace(updates_interval_hours=h))
        return [t.cron for t in _updates_triggers(store)]

    assert cron(0) == [] and cron(1) == ["17 */1 * * *"] and cron(12) == ["17 */12 * * *"]
    assert cron(24) == ["17 4 * * *"] and cron(5) == ["@every 300m"] and cron(48) == ["@every 2880m"]
    for h in (1, 5, 6, 24, 48):
        parse(cron(h)[0])


def test_alert_leaves_out_kernel_advisories_without_a_fix():
    from proxer.notify import findings_summary

    def f(vid, fix, kernel=True):
        return {"id": vid, "cve": vid, "severity": "critical", "score": 9.0, "package": "linux", "fix": fix,
                **({"kernel": "6.8.0-45-generic"} if kernel else {})}

    assert findings_summary({"web01": [f("CVE-1", "none")]}, "high") is None
    title, fields, _ = findings_summary(
        {"web01": [f("CVE-1", "none"), f("CVE-2", "fixable"), f("CVE-3", "none", False)]}, "high")
    assert title.startswith("2 new") and "CVE-1" not in fields[0]["value"]
