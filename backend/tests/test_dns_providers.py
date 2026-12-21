"""Every DNS provider against a fake of its product: auth, list, create, update, delete, idempotence
and the error messages for wrong credentials, missing permissions and TLS problems."""
import ssl

import httpx
import pytest
from fakedns import FakeAdGuard, FakeCloudflare, FakePihole, FakeTechnitium, FakeUnifi

from proxer.integrations import (
    DnsProvider,
    IntegrationError,
    Record,
    TxtProvider,
    check_integration,
    describe_types,
    instantiate,
    provider_types,
)
from proxer.integrations.http import Http
from proxer.models import Integration

ZONE = "lab.example"


def conn(ptype, endpoint="https://dns.lab.example", zone=ZONE, **config):
    return Integration(id="c1", type=ptype, endpoint=endpoint, credentials={"secret": "dns/cred", "username": "admin"},
                       config={"zone": zone, **config})


def open_(ptype, fake, secret, **config):
    return instantiate(conn(ptype, **config), secret, transport=fake.transport())


def A(name, value, ttl=None):
    return Record(f"{name}.{ZONE}", "A", value, ttl)


def roundtrip(p: DnsProvider, zone=ZONE):
    """create, list, idempotent create, update, delete on any provider."""
    assert p.list_records(zone) == []
    p.create(Record(f"web01.{zone}", "A", "10.0.0.5"))
    p.create(Record(f"v6.{zone}", "AAAA", "fd00::5"))
    p.create(Record(f"www.{zone}", "CNAME", f"web01.{zone}"))
    got = {(r.name, r.type, r.value) for r in p.list_records(zone)}
    assert got == {(f"web01.{zone}", "A", "10.0.0.5"), (f"v6.{zone}", "AAAA", "fd00::5"),
                   (f"www.{zone}", "CNAME", f"web01.{zone}")}
    p.create(Record(f"web01.{zone}", "A", "10.0.0.5"))  # again: no duplicate, no error
    assert len(p.list_records(zone)) == 3
    old = next(r for r in p.list_records(zone) if r.type == "A")
    p.update(old, Record(f"web01.{zone}", "A", "10.0.0.6"))
    cn = next(r for r in p.list_records(zone) if r.type == "CNAME")
    p.update(cn, Record(f"www.{zone}", "CNAME", f"v6.{zone}"))
    got = {(r.name, r.type, r.value) for r in p.list_records(zone)}
    assert got == {(f"web01.{zone}", "A", "10.0.0.6"), (f"v6.{zone}", "AAAA", "fd00::5"),
                   (f"www.{zone}", "CNAME", f"v6.{zone}")}
    for r in p.list_records(zone):
        p.delete(r)
    p.delete(Record(f"web01.{zone}", "A", "10.0.0.6"))  # gone already: not an error
    assert p.list_records(zone) == []


# --- registry -----------------------------------------------------------------------------------
def test_registry_and_types():
    types = provider_types()
    assert {t for t, c in types.items() if "dns" in c.capabilities} == {"pihole", "adguard", "technitium", "unifi",
                                                                        "cloudflare"}
    assert {t for t, c in types.items() if "txt" in c.capabilities} == {"technitium", "cloudflare"}
    for d in describe_types():
        assert d["products"] and d["label"]
        if "dns" not in d["capabilities"]:
            continue
        assert "zone" in d["config_schema"]["properties"]
    assert issubclass(types["cloudflare"], TxtProvider)


def test_config_is_checked_by_the_provider():
    with pytest.raises(IntegrationError, match="zone"):
        check_integration(Integration(id="x", type="pihole", endpoint="http://pi.hole", config={}))
    with pytest.raises(IntegrationError, match="unknown type"):
        check_integration(Integration(id="x", type="bind", endpoint="http://pi.hole", config={"zone": ZONE}))
    with pytest.raises(IntegrationError, match="site"):
        check_integration(conn("unifi", site="a/b"))
    with pytest.raises(IntegrationError, match="user name"):
        check_integration(Integration(id="x", type="adguard", endpoint="http://a", credentials={"secret": "s"},
                                      config={"zone": ZONE}))
    out = check_integration(conn("unifi"))
    assert out.config["site"] == "default" and out.config["machines"]["pattern"] == "{name}.{zone}"
    with pytest.raises(IntegrationError, match="Extra inputs"):
        check_integration(conn("pihole", nonsense=1))


def test_endpoint_rules():
    for bad in ("ftp://x", "https://user:pw@host", "https://host/?a=1", "host:80", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            Integration(id="x", type="pihole", endpoint=bad)
    assert Integration(id="x", type="pihole", endpoint="https://10.0.0.2:8443/").endpoint == "https://10.0.0.2:8443"


# --- the shared HTTP rules ------------------------------------------------------------------------
def _http(handler, **kw):
    return Http(conn("pihole"), httpx.MockTransport(handler), redact=["s3cr3t-token"], **kw)


def test_http_error_messages():
    def status(code, **kw):
        return _http(lambda r: httpx.Response(code, **kw))

    with pytest.raises(IntegrationError, match=r"the credentials were refused \(HTTP 401\)") as e:
        status(401).request("GET", "/x")
    assert e.value.kind == "auth"
    with pytest.raises(IntegrationError, match=r"the token lacks the permission for reading the zone \(HTTP 403\)"):
        status(403).request("GET", "/x", what="reading the zone")
    with pytest.raises(IntegrationError, match=r"HTTP 404") as e:
        status(404).request("GET", "/x")
    assert e.value.kind == "not_found"
    with pytest.raises(IntegrationError, match="HTTP 500"):
        status(500).request("GET", "/x")
    assert status(404).request("GET", "/x", allow=(404,)).status_code == 404


def test_http_never_follows_redirects_and_never_leaks():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://evil.example/steal?token=abc"})

    with pytest.raises(IntegrationError, match="redirects to https://evil.example") as e:
        _http(handler).request("GET", "/api", headers={"Authorization": "Bearer s3cr3t-token"})
    assert seen == ["https://dns.lab.example/api"] and "token=abc" not in str(e.value)
    # text from the other side is cut and cleaned of the credentials
    h = _http(lambda r: httpx.Response(500, text="boom s3cr3t-token " + "x" * 999), detail=lambda r: r.text)
    with pytest.raises(IntegrationError) as e:
        h.request("GET", "/x")
    assert "s3cr3t-token" not in str(e.value) and len(str(e.value)) < 400


def test_http_tls_timeout_and_refused():
    def raising(exc):
        def handler(request):
            raise exc
        return _http(handler)

    cert = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    cert.__cause__ = ssl.SSLCertVerificationError(1, "self-signed certificate")
    with pytest.raises(IntegrationError) as e:
        raising(cert).request("GET", "/x")
    assert str(e.value) == ("certificate of https://dns.lab.example is not trusted: add its CA to the connection or "
                            "switch verification off") and e.value.kind == "tls"
    name = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: Hostname mismatch, "
                              "certificate is not valid for 'dns.lab.example'.")
    with pytest.raises(IntegrationError, match="hostname mismatch"):
        raising(name).request("GET", "/x")
    with pytest.raises(IntegrationError, match="did not answer in time") as e:
        raising(httpx.ConnectTimeout("timed out")).request("GET", "/x")
    assert e.value.kind == "timeout"
    refused = httpx.ConnectError("[Errno 111] Connection refused")
    refused.__cause__ = ConnectionRefusedError(111, "Connection refused")
    with pytest.raises(IntegrationError, match="refused the connection"):
        raising(refused).request("GET", "/x")


def test_tls_options_reach_the_client():
    from proxer.integrations.http import tls_verify

    assert tls_verify(conn("pihole")) is True
    assert tls_verify(Integration(id="x", type="pihole", endpoint="https://h", tls={"verify": False})) is False
    with pytest.raises(IntegrationError, match="CA certificate"):
        tls_verify(Integration(id="x", type="pihole", endpoint="https://h",
                            tls={"ca": "-----BEGIN CERTIFICATE-----\nnope\n-----END CERTIFICATE-----"}))
    with pytest.raises(ValueError):
        Integration(id="x", type="pihole", endpoint="https://h", tls={"ca": "-----BEGIN PRIVATE KEY-----"})


# --- Pi-hole ----------------------------------------------------------------------------------------
def test_pihole_roundtrip_and_session():
    fake = FakePihole()
    p = open_("pihole", fake, "pw")
    assert p.test() == "Pi-hole v6.6 reachable (FTL v6.9)"
    roundtrip(p)
    assert fake.logins == 1  # one session for everything
    p.close()
    assert not fake.sessions  # logged out: Pi-hole has a limited number of API seats


def test_pihole_formats_and_shared_lines():
    fake = FakePihole()
    fake.hosts = ["10.0.0.1\tnas.lab.example nas2.lab.example # comment", "10.0.0.9 other.example",
                  "fd00::1 nas.lab.example"]
    fake.cnames = ["a.lab.example,b.lab.example,target.lab.example,300", "x.other.example,y.other.example"]
    p = open_("pihole", fake, "pw")
    recs = {(r.name, r.type, r.value, r.ttl) for r in p.list_records(ZONE)}
    assert recs == {("nas.lab.example", "A", "10.0.0.1", None), ("nas2.lab.example", "A", "10.0.0.1", None),
                    ("nas.lab.example", "AAAA", "fd00::1", None), ("a.lab.example", "CNAME", "target.lab.example", 300),
                    ("b.lab.example", "CNAME", "target.lab.example", 300)}
    p.delete(Record("nas.lab.example", "A", "10.0.0.1"))  # the other name on the line stays
    assert "10.0.0.1 nas2.lab.example" in fake.hosts and len(fake.hosts) == 3
    p.delete(Record("a.lab.example", "CNAME", "target.lab.example"))
    assert fake.cnames == ["x.other.example,y.other.example", "b.lab.example,target.lab.example,300"]
    p.create(Record("ttl.lab.example", "CNAME", "nas.lab.example", 120))
    assert "ttl.lab.example,nas.lab.example,120" in fake.cnames


def test_pihole_errors():
    with pytest.raises(IntegrationError, match=r"credentials were refused \(HTTP 401\)") as e:
        open_("pihole", FakePihole(), "wrong").test()
    assert "wrong" not in str(e.value)
    with pytest.raises(IntegrationError, match="asks for a password"):
        open_("pihole", FakePihole(), None).test()
    assert open_("pihole", FakePihole(password=None), None).test().startswith("Pi-hole")
    p = open_("pihole", FakePihole(app_sudo=False), "pw")
    with pytest.raises(IntegrationError, match=r"lacks the permission.*HTTP 403.*app_sudo") as e:
        p.create(A("web01", "10.0.0.5"))
    assert e.value.kind == "permission"
    fake = FakePihole()
    fake.raise_error = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")
    with pytest.raises(IntegrationError, match="is not trusted"):
        open_("pihole", fake, "pw").test()


# --- AdGuard Home -----------------------------------------------------------------------------------
def test_adguard_roundtrip():
    fake = FakeAdGuard()
    p = open_("adguard", fake, "pw")
    assert p.test() == "AdGuard Home v1.0.2 reachable"
    roundtrip(p)
    assert all(r.ttl is None for r in p.list_records(ZONE)) and not p.ttl_types


def test_adguard_special_answers_duplicates_and_old_versions():
    fake = FakeAdGuard(has_update=False)
    fake.rewrites = [{"domain": "*.lab.example", "answer": "A"}, {"domain": "nas.lab.example", "answer": "10.0.0.1"},
                     {"domain": "x.other.example", "answer": "10.0.0.2"}]
    p = open_("adguard", fake, "pw")
    assert [(r.name, r.value) for r in p.list_records(ZONE)] == [("nas.lab.example", "10.0.0.1")]
    p.update(A("nas", "10.0.0.1"), A("nas", "10.0.0.3"))  # no /rewrite/update before v0.107.30: remove + add
    assert {"domain": "nas.lab.example", "answer": "10.0.0.3", "enabled": True} in fake.rewrites
    assert len(fake.rewrites) == 3
    p.create(A("nas", "10.0.0.3"))
    assert len(fake.rewrites) == 3


def test_adguard_errors():
    with pytest.raises(IntegrationError, match=r"credentials were refused \(HTTP 401\).*blocks") as e:
        open_("adguard", FakeAdGuard(), "bad").test()
    assert e.value.kind == "auth"
    fake = FakeAdGuard()
    fake.raise_error = httpx.ReadTimeout("timed out")
    with pytest.raises(IntegrationError, match="did not answer in time"):
        open_("adguard", fake, "pw").list_records(ZONE)


# --- Technitium -------------------------------------------------------------------------------------
def test_technitium_roundtrip_marker_and_token_placement():
    fake = FakeTechnitium()
    p = open_("technitium", fake, "tok")
    assert p.test() == "Technitium DNS Server 15.6 reachable, zone lab.example found"
    roundtrip(p)
    p.create(A("web01", "10.0.0.5", 300))
    fake.zones[ZONE].append({"name": "foreign.lab.example", "type": "A", "ttl": 60, "comments": "",
                             "rData": {"ipAddress": "10.0.0.9"}})
    recs = {r.name: r for r in p.list_records(ZONE)}
    assert recs["web01.lab.example"].owned and recs["web01.lab.example"].ttl == 300
    assert not recs["foreign.lab.example"].owned
    # the token is in the form body (and the Bearer header), never in a URL
    assert all("tok" not in u and "?" not in u for u in fake.urls)
    assert all(f.get("token") == "tok" for f in fake.forms)
    # an update always sends TTL and comment (Technitium resets what is left out)
    p.update(recs["web01.lab.example"], A("web01", "10.0.0.6"))
    assert fake.forms[-1]["ttl"] == "300" and fake.forms[-1]["comments"] == "managed by Proxer"


def test_technitium_txt_two_values():
    fake = FakeTechnitium()
    p = open_("technitium", fake, "tok")
    name = "_acme-challenge.web.lab.example"
    p.set_txt(name, "token-one")
    p.set_txt(name, "token-two")
    p.set_txt(name, "token-one")  # idempotent
    txt = [r["rData"]["text"] for r in fake.zones[ZONE] if r["type"] == "TXT"]
    assert txt == ["token-one", "token-two"]
    assert p.list_records(ZONE) == []  # TXT records are not part of the managed A/AAAA/CNAME set
    p.delete_txt(name, "token-one")
    p.delete_txt(name, "token-one")  # idempotent
    assert [r["rData"]["text"] for r in fake.zones[ZONE]] == ["token-two"]
    with pytest.raises(IntegrationError, match="not in the zone"):
        p.set_txt("_acme-challenge.other.example", "x")


def test_technitium_errors():
    with pytest.raises(IntegrationError, match="credentials were refused") as e:
        open_("technitium", FakeTechnitium(), "bad").test()
    assert e.value.kind == "auth" and "bad" not in str(e.value)
    fake = FakeTechnitium()
    fake.denied = True
    with pytest.raises(IntegrationError, match="lacks the permission.*View, Modify and Delete") as e:
        open_("technitium", fake, "tok").list_records(ZONE)
    assert e.value.kind == "permission"
    with pytest.raises(IntegrationError, match="No such zone"):
        open_("technitium", FakeTechnitium(zones=("other.example",)), "tok").test()
    with pytest.raises(IntegrationError, match="no API token"):
        open_("technitium", FakeTechnitium(), None).test()


# --- UniFi ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("version,label", [("10.1.84", "DNS policy API"), ("9.3.45", "static-dns API")])
def test_unifi_roundtrip_both_apis(version, label):
    fake = FakeUnifi(version=version)
    p = open_("unifi", fake, "key")
    assert p.test() == f"UniFi Network {version} reachable ({label})"
    roundtrip(p)
    p.create(A("ttl", "10.0.0.7", 300))
    p.create(A("auto", "10.0.0.8"))
    rows = fake.policies if label.startswith("DNS") else fake.static
    assert {r.get("ttlSeconds", r.get("ttl")) for r in rows} == {300, 0}
    assert {r.name: r.ttl for r in p.list_records(ZONE)} == {"ttl.lab.example": 300, "auto.lab.example": None}
    assert bool(fake.policies) != bool(fake.static)  # only the API that fits the version was used


def test_unifi_official_body_and_forced_api():
    fake = FakeUnifi(version="10.2.105")
    p = open_("unifi", fake, "key")
    p.create(Record("v6.lab.example", "AAAA", "fd00::5"))
    p.create(Record("www.lab.example", "CNAME", "v6.lab.example"))
    assert [{k: v for k, v in r.items() if k != "id"} for r in fake.policies] == [
        {"type": "AAAA_RECORD", "enabled": True, "domain": "v6.lab.example", "ipv6Address": "fd00::5",
         "ttlSeconds": 0},
        {"type": "CNAME_RECORD", "enabled": True, "domain": "www.lab.example", "targetDomain": "v6.lab.example",
         "ttlSeconds": 0}]
    legacy = open_("unifi", fake, "key", api="legacy")
    legacy.create(A("old", "10.0.0.1"))
    assert fake.static[0]["key"] == "old.lab.example" and fake.static[0]["record_type"] == "A"


def test_unifi_errors():
    with pytest.raises(IntegrationError, match=r"credentials were refused \(HTTP 401\): Invalid credentials"):
        open_("unifi", FakeUnifi(), "bad").test()
    fake = FakeUnifi()
    fake.forbidden = True
    with pytest.raises(IntegrationError, match=r"lacks the permission for reading the sites \(HTTP 403\)"):
        open_("unifi", fake, "key").list_records(ZONE)
    with pytest.raises(IntegrationError, match="no site 'lab'"):
        open_("unifi", FakeUnifi(), "key", site="lab").list_records(ZONE)
    fake = FakeUnifi()
    fake.raise_error = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")
    with pytest.raises(IntegrationError, match="not trusted: add its CA to the connection or switch verification off"):
        open_("unifi", fake, "key").test()


# --- Cloudflare -------------------------------------------------------------------------------------
CF = {"endpoint": "https://api.cloudflare.com/client/v4", "zone": "example.com"}


def test_cloudflare_roundtrip_marker_and_pages():
    fake = FakeCloudflare()
    p = open_("cloudflare", fake, "cf-token", **CF)
    assert p.test() == "Cloudflare reachable, zone example.com found"
    roundtrip(p, "example.com")
    fake.page_size = 2
    for i in range(5):
        p.create(Record(f"h{i}.example.com", "A", f"10.0.0.{i}", 300 if i else None))
    fake.records.append({"id": "f" * 32, "type": "A", "name": "foreign.example.com", "content": "1.2.3.4", "ttl": 1,
                         "comment": None})
    recs = {r.name: r for r in p.list_records("example.com")}
    assert len(recs) == 6 and recs["h1.example.com"].owned and recs["h1.example.com"].ttl == 300
    assert recs["h0.example.com"].ttl is None and not recs["foreign.example.com"].owned
    assert next(r for r in fake.records if r["name"] == "h0.example.com")["ttl"] == 1  # 1 = automatic
    assert next(r for r in fake.records if r["name"] == "h0.example.com")["comment"] == "managed by Proxer"


def test_cloudflare_zone_id_skips_the_lookup():
    fake = FakeCloudflare()
    fake.can_read_zones = False
    with pytest.raises(IntegrationError, match=r"lacks the permission for looking up the zone .* \(HTTP 403\)"):
        open_("cloudflare", fake, "cf-token", **CF).test()
    p = open_("cloudflare", fake, "cf-token", **CF, zone_id=FakeCloudflare.ZONE_ID)
    assert p.test().startswith("Cloudflare reachable")
    assert fake.requests.count(("GET", "/client/v4/zones")) == 1  # only the failed lookup above


def test_cloudflare_txt_two_values():
    fake = FakeCloudflare()
    p = open_("cloudflare", fake, "cf-token", **CF)
    name = "_acme-challenge.www.example.com"
    p.set_txt(name, "token-one")
    p.set_txt(name, "token-two")
    p.set_txt(name, "token-one")
    assert [r["content"] for r in fake.records] == ['"token-one"', '"token-two"']
    p.delete_txt(name, "token-one")
    p.delete_txt(name, "token-one")
    assert [r["content"] for r in fake.records] == ['"token-two"']
    with pytest.raises(IntegrationError, match="not in the zone"):
        p.set_txt("_acme-challenge.other.org", "x")


def test_cloudflare_errors():
    with pytest.raises(IntegrationError, match=r"credentials were refused \(HTTP 401\): Invalid API Token") as e:
        open_("cloudflare", FakeCloudflare(), "bad", **CF).test()
    assert "bad" not in str(e.value).replace("bad request", "")
    fake = FakeCloudflare()
    fake.can_edit = False
    p = open_("cloudflare", fake, "cf-token", **CF)
    with pytest.raises(IntegrationError, match=r"lacks the permission for adding w.example.com A .* \(HTTP 403\)"):
        p.create(Record("w.example.com", "A", "10.0.0.1"))
    with pytest.raises(IntegrationError, match="sees no zone other.org"):
        open_("cloudflare", FakeCloudflare(), "cf-token", endpoint=CF["endpoint"], zone="other.org").test()
    fake = FakeCloudflare()
    p = open_("cloudflare", fake, "cf-token", **CF)
    p.create(Record("w.example.com", "A", "10.0.0.1"))
    with pytest.raises(IntegrationError, match="already exists"):
        p.create(Record("w.example.com", "CNAME", "x.example.com"))
