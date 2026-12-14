"""Vulnerability scan: inventory parsing, version and CVSS maths, OSV matching, fix status, API, jobs."""
import json

import httpx
from test_api import run
from test_updates import CHECK_SCRIPT, Guest, _web, env  # noqa: F401 - pytest fixture

from proxer.engine.ssh import Result
from proxer.engine.vulns import (
    INVENTORY_SCRIPT,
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
