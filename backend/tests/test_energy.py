"""Energy: the provider for Home Assistant, the sums, energy.yaml, its routes, and where it shows up."""
from __future__ import annotations

import inspect
import subprocess
import time

import httpx
import pytest
from fakehass import HOUR, FakeHass, hour
from pydantic import ValidationError
from test_access import group, team, vm  # noqa: F401 - pytest fixtures
from test_api import env  # noqa: F401 - pytest fixture
from test_kiosk import look, make

from proxer import integrations
from proxer.integrations import IntegrationError, homeassistant, instantiate
from proxer.models import EnergyConfig, Integration
from proxer.rename import rewrite

NOW = hour("2026-12-31T15+01:00") + 600  # 15:10 in Berlin: the last hour in the statistics is 14:00 to 15:00
MIDNIGHT = hour("2026-12-31T00+01:00")
YEAR = hour("2026-01-01T00+01:00")
SERVER = {"id": "server", "connection": "ha", "power": "sensor.server_power", "energy": "sensor.server_energy",
          "measures": {"kind": "node", "id": "pve"}}
SWITCH = {"id": "switch", "name": "Switch", "connection": "ha", "power": "sensor.switch_power",
          "measures": {"kind": "other"}}


def hours(start: int, end: int, value: float) -> dict[int, float]:
    return dict.fromkeys(range(start, end, HOUR), value)


@pytest.fixture
def hass():
    ha = FakeHass()
    last = hour("2026-12-31T15+01:00")
    ha.sensor("server_power", rows=hours(YEAR, last, 80))
    ha.sensor("server_energy", "energy", "512.5", "kWh", rows=hours(YEAR, last, 0.1))
    ha.sensor("switch_power", state="12", rows=hours(MIDNIGHT, last, 10))
    yield ha
    ha.close()


@pytest.fixture
def c(env, hass, monkeypatch):  # noqa: F811
    env.post("/api/secrets", json={"name": "ha/token", "value": hass.TOKEN, "kind": "token"})
    r = env.put("/api/integrations/ha", json={"id": "ha", "name": "Home", "type": "homeassistant", "endpoint": hass.url,
                                              "credentials": {"secret": "ha/token"}})
    assert r.status_code == 200, r.text
    env.now = NOW
    monkeypatch.setattr(env.main.energy, "clock", lambda: env.now)
    return env


def save(c, *meters: dict, price: float | None = 0.3, **more) -> None:
    r = c.put("/api/energy/config", json={"price": price, "meters": list(meters), **more})
    assert r.status_code == 200, r.text


def report(c, **params) -> dict:
    r = c.get("/api/energy", params=params)
    assert r.status_code == 200, r.text
    return r.json() | {"by": {m["id"]: m for m in r.json()["meters"]}}


def connect(url: str, token: str | None = FakeHass.TOKEN, **more):
    return instantiate(Integration(id="ha", type="homeassistant", endpoint=url, **more), token)


# --- the provider ------------------------------------------------------------------------------------------
def test_the_connection_test_says_what_is_wrong(hass):
    assert connect(hass.url).test() == "Home Assistant 2026.12.4 reachable"
    hass.components = ["api"]
    assert "Recorder is off" in connect(hass.url).test()
    for token, kind in (("wrong-token", "auth"), (None, "config")):
        with pytest.raises(IntegrationError) as e:
            connect(hass.url, token).test()
        assert e.value.kind == kind and "wrong-token" not in str(e.value)
    for status, kind, text in ((400, "http", "trusted_proxies"), (403, "auth", "ip_bans.yaml"), (502, "http", "502")):
        hass.status = status
        with pytest.raises(IntegrationError, match=text) as e:
            connect(hass.url).test()
        assert e.value.kind == kind


def test_tls_and_timeouts_are_named(tmp_path, monkeypatch):
    cert = tmp_path / "cert.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", cert, "-out",
                    tmp_path / "crt", "-days", "2", "-subj", "/CN=127.0.0.1", "-addext",
                    "subjectAltName=IP:127.0.0.1"], check=True, capture_output=True)
    ca = (tmp_path / "crt").read_text()
    cert.write_text(cert.read_text() + ca)
    ha = FakeHass(str(cert))
    try:
        ha.sensor("p", rows={MIDNIGHT: 50})
        for ask in (lambda p: p.test(), lambda p: p.hours(["sensor.p"], [], MIDNIGHT)):
            with pytest.raises(IntegrationError) as e:
                ask(connect(ha.url))
            assert e.value.kind == "tls"
        good = connect(ha.url, tls={"ca": ca})
        assert good.test() and good.hours(["sensor.p"], [], MIDNIGHT)["sensor.p"].values == {MIDNIGHT: 50}
        assert connect(ha.url, tls={"verify": False}).hours(["sensor.p"], [], MIDNIGHT)["sensor.p"].values
    finally:
        ha.close()
    with pytest.raises(IntegrationError) as e:
        connect(ha.url.replace("https", "http")).test()
    assert e.value.kind == "connect"

    def slow(request):
        raise httpx.ReadTimeout("slow", request=request)

    monkeypatch.setattr(integrations, "TEST_TRANSPORT", httpx.MockTransport(slow))
    with pytest.raises(IntegrationError, match="timeout") as e:
        connect("http://192.0.2.1:8123").test()
    assert e.value.kind == "timeout"


def test_the_sensors_to_choose_from(hass):
    hass.sensor("temperature", "temperature", "21")
    hass.sensor("apparent", unit="VA")
    hass.sensor("old_plug", state="unavailable", state_class="none")
    hass.sensor("big", "energy", "3", "MWh", state_class="total")
    rows = {s.entity: s for s in connect(hass.url).sensors()}
    assert set(rows) == {"sensor.server_power", "sensor.server_energy", "sensor.switch_power", "sensor.old_plug",
                         "sensor.big"}
    assert (rows["sensor.old_plug"].value, rows["sensor.old_plug"].history) == (None, False)
    assert rows["sensor.big"].history and rows["sensor.big"].kind == "energy"


def test_the_power_of_now(hass):
    hass.sensor("kilo", state="1.2", unit="kW")
    for name, state in (("away", "unavailable"), ("new", "unknown"), ("odd", "nan"), ("word", "on")):
        hass.sensor(name, state=state)
    hass.sensor("volt", unit="V")
    got = connect(hass.url).live([f"sensor.{n}" for n in ("kilo", "away", "new", "odd", "word", "volt", "gone")])
    assert got["sensor.kilo"].watts == 1200 and got["sensor.kilo"].at == 1798718400.123456
    assert {e: r.watts for e, r in got.items() if r.watts is not None} == {"sensor.kilo": 1200}
    assert "not reachable" in got["sensor.away"].problem and "no value yet" in got["sensor.new"].problem
    assert "no number" in got["sensor.odd"].problem and "does not exist" in got["sensor.gone"].problem
    assert "W or kW" in got["sensor.volt"].problem


def test_statistics_that_cannot_be_used_are_said(hass):
    hass.sensor("none")
    hass.sensor("odd_unit", rows={MIDNIGHT: 1}, statistics_unit_of_measurement="VA")
    hass.sensor("kw", unit="kW", rows={MIDNIGHT: 1}, unit_class=None)  # then the numbers come back in kW
    hass.sensor("no_sum", "energy", unit="kWh", rows={MIDNIGHT: 1}, has_sum=False)
    got = connect(hass.url).hours(["sensor.none", "sensor.odd_unit", "sensor.kw"], ["sensor.no_sum"], MIDNIGHT)
    assert all(h.problem and not h.values for h in got.values()) and "no statistics" in got["sensor.none"].problem
    hass.no_recorder = True
    with pytest.raises(IntegrationError, match="Recorder"):
        connect(hass.url).hours(["sensor.none"], [], MIDNIGHT)
    hass.no_socket = True
    with pytest.raises(IntegrationError, match="WebSockets"):
        connect(hass.url).hours(["sensor.none"], [], MIDNIGHT)
    with pytest.raises(IntegrationError):
        connect(hass.url, "wrong-token").hours(["sensor.none"], [], MIDNIGHT)


def test_nothing_in_the_provider_can_change_something():
    text = inspect.getsource(homeassistant)
    assert text.count("http.request(") == 1 and 'http.request("GET"' in text
    for word in ("/api/services", "call_service", '"POST"', "fire_event", "import_statistics"):
        assert word not in text


# --- the sums ----------------------------------------------------------------------------------------------
def test_watts_kwh_and_costs(c):
    save(c, SERVER, SWITCH)
    r = report(c)
    server, switch = r["by"]["server"], r["by"]["switch"]
    assert (server["name"], server["watts"], server["calculated"], server["problem"]) == ("pve", 74.5, False, None)
    assert server["today"] == {"kwh": 1.5, "cost": 0.45, "missing": 0, "since": None}  # 15 hours of 0.1 kWh
    assert server["month"]["kwh"] == pytest.approx(0.1 * (30 * 24 + 15))
    assert server["year"]["kwh"] == pytest.approx(0.1 * (364 * 24 + 15)) and server["year"]["missing"] == 0
    assert server["until"] == hour("2026-12-31T15+01:00")
    # no counter: 15 hours of 10 W, and a plug that came today says nothing about the time before
    assert switch["calculated"] and switch["today"] == {"kwh": 0.15, "cost": 0.045, "missing": 0, "since": None}
    assert switch["month"] == {"kwh": 0.15, "cost": 0.045, "missing": 0, "since": MIDNIGHT}
    total = r["total"]
    assert (total["watts"], total["measured"]) == (86.5, 2)
    assert total["today"] == {"kwh": 1.65, "cost": 0.495, "measured": 2, "missing": 0, "calculated": True}
    assert (r["price"], r["currency"], r["error"]) == (0.3, "EUR", None)
    assert r["connections"] == [{"id": "ha", "name": "Home", "error": None, "history_error": None}]


def test_gaps_stay_gaps(c, hass):
    rows = hass.stats["sensor.switch_power"]["rows"]
    for h in (2, 3, 4):
        del rows[MIDNIGHT + h * HOUR]
    save(c, SWITCH, price=None)
    r = report(c)["by"]["switch"]
    assert r["today"] == {"kwh": 0.12, "cost": None, "missing": 3, "since": None}
    for h in range(10, 15):  # the plug is away since 10:00: those hours are missing too
        del rows[MIDNIGHT + h * HOUR]
    c.now += 700
    r = report(c)["by"]["switch"]
    assert (r["today"]["kwh"], r["today"]["missing"], r["until"]) == (0.07, 8, MIDNIGHT + 10 * HOUR)
    bars = c.get("/api/energy/history", params={"period": "hour"}).json()["bars"]
    assert len(bars) == 48 and bars[-1]["key"] == "2026-12-31T14"
    by = {b["key"]: b["kwh"]["switch"] for b in bars}
    assert by["2026-12-31T01"] == 0.01 and by["2026-12-31T02"] is None and by["2026-12-31T12"] is None


def test_an_hour_in_which_the_counter_jumped_is_missing(c, hass):
    rows = hass.stats["sensor.server_energy"]["rows"]
    # another plug under the same name: the counter fell, later it was set to what it had been
    rows |= {MIDNIGHT + 2 * HOUR: -724.5, MIDNIGHT + 3 * HOUR: 724.5, MIDNIGHT + 4 * HOUR: -0.001}
    save(c, SERVER)
    today = report(c)["by"]["server"]["today"]
    assert (today["kwh"], today["missing"]) == (1.2, 2)
    bars = c.get("/api/energy/history", params={"period": "hour"}).json()["bars"]
    by = {b["key"][11:]: b["kwh"]["server"] for b in bars[-14:]}
    assert (by["02"], by["03"], by["04"], by["05"]) == (None, None, 0, 0.1)


def test_a_counter_without_statistics_falls_back_to_the_power_and_says_so(c, hass):
    del hass.stats["sensor.server_energy"]
    save(c, SERVER)
    r = report(c)["by"]["server"]
    assert r["calculated"] and r["today"]["kwh"] == 1.2 and "no statistics" in r["history_problem"]
    del hass.stats["sensor.server_power"]
    c.now += 700
    r = report(c)["by"]["server"]
    assert r["today"]["kwh"] is None and r["watts"] == 74.5 and not r["calculated"]


def test_history_by_day_and_month(c):
    save(c, SERVER)
    days = c.get("/api/energy/history").json()
    assert (len(days["bars"]), days["bars"][0]["key"], days["bars"][-1]) == (
        31, "2026-12-01", {"key": "2026-12-31", "kwh": {"server": 1.5}, "running": True})
    assert days["bars"][-2] == {"key": "2026-12-30", "kwh": {"server": 2.4}, "running": False}
    months = c.get("/api/energy/history", params={"period": "month"}).json()["bars"]
    assert [months[0]["key"], months[-1]["key"], len(months)] == ["2026-01", "2026-12", 12]
    assert months[9]["kwh"]["server"] == pytest.approx(74.5)  # October has the hour that comes twice
    assert months[2]["kwh"]["server"] == pytest.approx(74.3)  # and March one hour less
    assert c.get("/api/energy/history", params={"period": "week"}).status_code == 422


def test_a_new_day_begins_in_the_time_zone_of_the_source(c, hass):
    save(c, SERVER)
    c.now = hour("2027-01-01T00+01:00") + 120
    r = report(c)["by"]["server"]
    assert [r[p]["kwh"] for p in ("today", "month", "year")] == [None] * 3 and r["watts"] == 74.5
    hass.stats["sensor.server_energy"]["rows"][hour("2027-01-01T00+01:00")] = 0.2
    c.now = hour("2027-01-01T01+01:00") + 400
    r = report(c)["by"]["server"]
    assert [r[p]["kwh"] for p in ("today", "month", "year")] == [0.2] * 3


def test_the_source_is_not_asked_for_everything_every_time(c, hass):
    save(c, SERVER, SWITCH)
    first = report(c)
    asked = len(hass.requests)
    assert report(c) == first and len(hass.requests) == asked
    c.now += 10  # the readings of now are asked again, the past is not
    hass.states["sensor.server_power"]["state"] = "90"
    assert report(c)["by"]["server"]["watts"] == 90
    assert [r for r in hass.requests[asked:] if "states" not in r] == []
    c.now += HOUR  # an hour later there is one more in the statistics; only the last days are read again
    rows = hass.stats["sensor.server_energy"]["rows"]
    rows[hour("2026-12-31T15+01:00")] = 0.4
    rows[YEAR] = 99  # not looked at again today
    r = report(c)["by"]["server"]
    assert r["today"]["kwh"] == 1.9 and r["year"]["kwh"] == pytest.approx(0.1 * (364 * 24 + 15) + 0.4)


def test_a_source_that_is_away_keeps_the_sums_but_no_watts(c, hass):
    save(c, SERVER)
    report(c)
    hass.status, c.now = 502, c.now + 700
    r = report(c)
    assert r["by"]["server"]["watts"] is None and r["total"]["watts"] is None
    assert r["by"]["server"]["today"]["kwh"] == 1.5 and r["by"]["server"]["until"] == hour("2026-12-31T15+01:00")
    assert "502" in r["connections"][0]["error"] and "502" in r["connections"][0]["history_error"]
    asked = len(hass.requests)
    c.now += 30
    report(c)
    assert len(hass.requests) == asked  # one try a minute is enough
    hass.status = None
    assert report(c, fresh="true")["by"]["server"]["watts"] == 74.5


def test_a_refused_token_is_not_tried_again_and_again(c, hass):
    save(c, SERVER)
    c.put("/api/secrets/ha/token", json={"value": "another-token"})
    assert "refuses" in report(c)["connections"][0]["error"]
    asked = len(hass.requests)
    c.now += 600
    report(c)
    assert len(hass.requests) == asked
    report(c, fresh="true")
    asked = len(hass.requests)
    c.now += 30
    report(c, fresh="true")  # somebody who asks on purpose, every few seconds
    assert len(hass.requests) == asked
    c.put("/api/secrets/ha/token", json={"value": hass.TOKEN})  # a new value is tried at once
    assert report(c)["by"]["server"]["watts"] == 74.5


# --- energy.yaml ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("meter, text", [
    ({"power": None, "energy": None}, "a sensor"), ({"energy": SERVER["power"]}, "two different"),
    ({"power": "switch.server"}, "sensor"), ({"power": "sensor.x/../../services"}, "sensor"),
    ({"measures": {"kind": "other"}}, "name"), ({"measures": {"kind": "other", "id": "x"}, "name": "X"}, "id"),
    ({"measures": {"kind": "machine", "id": ""}}, "id"), ({"extra": 1}, "extra")])
def test_a_plug_that_makes_no_sense(meter, text):
    with pytest.raises(ValidationError, match=text):
        EnergyConfig(meters=[{**SERVER, **meter}])


def test_one_plug_one_device_and_a_sane_price():
    with pytest.raises(ValidationError, match="two devices"):
        EnergyConfig(meters=[SERVER, {**SWITCH, "power": SERVER["power"]}])
    with pytest.raises(ValidationError, match="twice"):
        EnergyConfig(meters=[SERVER, {**SWITCH, "id": "server"}])
    for bad in ({"price": -1}, {"price": float("nan")}, {"currency": "euro"}):
        with pytest.raises(ValidationError):
            EnergyConfig(**bad)


def test_saving_checks_what_it_names(c):
    before = c.get("/api/energy/config").json()
    assert before == {"config": {"price": None, "currency": "EUR", "meters": []}, "error": None}
    c.put("/api/integrations/page", json={"id": "page", "type": "web", "endpoint": "https://192.0.2.9"})
    for patch, text in (({"connection": "nope"}, "nope"), ({"connection": "page"}, "no power or energy sensors"),
                        ({"measures": {"kind": "machine", "id": "gone"}}, "no machine"),
                        ({"measures": {"kind": "connection", "id": "gone"}}, "no connection")):
        r = c.put("/api/energy/config", json={"meters": [{**SERVER, **patch}]})
        assert r.status_code == 422 and text in r.text
    save(c, {**SERVER, "measures": {"kind": "connection", "id": "page"}})
    for ident in ("ha", "page"):
        assert c.delete(f"/api/integrations/{ident}").status_code == 409
    text = (c.main.store.root / "energy.yaml").read_text()
    assert "price: 0.3" in text and "currency" not in text
    assert "update energy" in c.get("/api/history").text
    save(c)
    assert c.delete("/api/integrations/ha").status_code == 200


def test_a_file_that_does_not_load_is_said(c):
    (c.main.store.root / "energy.yaml").write_text("meters: 5\n")
    r = report(c)
    assert "energy.yaml" in r["error"] and r["meters"] == [] and r["total"]["watts"] is None
    assert "energy.yaml" in c.get("/api/energy/config").json()["error"]
    assert c.get("/api/integrations?uses=true").status_code == c.get("/api/needs").status_code == 200


def test_the_name_of_a_machine_follows_a_rename():
    data = {"meters": [{"measures": {"kind": "machine", "id": "web01"}}, {"measures": {"kind": "node", "id": "web01"}}]}
    out = rewrite("energy.yaml", data, "web01", "web02")
    assert [m["measures"]["id"] for m in out["meters"]] == ["web02", "web01"]


def test_a_machine_that_is_gone_keeps_its_numbers(c):
    c.put("/api/vms/web01", json=vm("web01", 21, vmid=101))
    save(c, {**SERVER, "measures": {"kind": "machine", "id": "web01"}})
    assert c.get("/api/usage/machine/web01").json()["used_by"][0]["kind"] == "energy"
    r = c.post("/api/machines/web01/rename", json={"name": "web02"})
    assert r.status_code in (200, 201, 202), r.text
    assert c.get("/api/energy/config").json()["config"]["meters"][0]["measures"]["id"] == "web02"
    assert not report(c)["by"]["server"]["measures"]["gone"]
    c.delete("/api/vms/web02")
    r = report(c)["by"]["server"]
    assert r["measures"]["gone"] and r["name"] == "web02" and r["watts"] == 74.5


# --- where it shows up -------------------------------------------------------------------------------------
def test_sensors_uses_and_needs(c, hass):
    got = c.get("/api/integrations/ha/energy/sensors").json()["sensors"]
    assert {"entity": "sensor.switch_power", "name": "Switch power", "kind": "power", "unit": "W", "value": 12.0,
            "history": True} in got
    assert c.get("/api/integrations/nope/energy/sensors").status_code == 404
    c.put("/api/integrations/page", json={"id": "page", "type": "web", "endpoint": "https://192.0.2.9"})
    assert c.get("/api/integrations/page/energy/sensors").status_code == 422

    def need() -> dict:
        return next(f for f in c.get("/api/needs?fresh=true").json()["features"] if f["id"] == "energy")

    assert need()["state"] == "unused"
    save(c, SERVER, SWITCH, price=None)
    assert need()["state"] == "partly"
    save(c, SERVER, SWITCH)
    assert need()["state"] == "ready"
    uses = {i["id"]: i["uses"] for i in c.get("/api/integrations?uses=true").json()["integrations"]}
    assert (uses["ha"]["meters"], uses["page"]["meters"]) == (2, 0)
    hass.status = 502
    assert c.get("/api/integrations/ha/energy/sensors").status_code == 502


def test_the_widget_and_what_the_lasting_link_shows_of_it(c, hass):
    c.put("/api/dashboard", json={"widgets": [{"id": "widget:energy", "kind": "energy"}]})

    def widget() -> dict:
        return c.get("/api/dashboard").json()["data"]["energy"]

    assert widget()["label"] == "No plug is assigned yet"
    save(c, SERVER, {**SWITCH, "name": "Secret cabinet"})
    assert widget()["state"] == "none"  # it does not wait for the source
    for _ in range(100):
        if widget()["state"] != "none":
            break
        time.sleep(0.05)
    d = widget()
    cost = c.get("/api/energy").json()["total"]["month"]["cost"]
    assert cost == pytest.approx((0.1 * (30 * 24 + 15) + 0.15) * 0.3)
    assert (d["value"], d["unit"], d["label"], d["state"]) == (86, "W", f"now, {cost:.2f} EUR this month", "ok")
    assert [i["text"] for i in d["items"]] == ["pve", "Secret cabinet"]
    r = look(c, make(c))
    assert r.json()["data"]["energy"]["value"] == 86 and "Secret cabinet" not in r.text and "pve" not in r.text
    c.now += 1000  # nobody looked for a while: old watts are not shown as those of now
    assert widget()["state"] == "none"


def test_limited_accounts_see_nothing_of_it(team):  # noqa: F811
    c, olga = team
    paths = ("/api/energy", "/api/energy/history", "/api/energy/config")
    assert [olga.get(p).status_code for p in paths] == [200] * 3
    group(c, ["test01"], "read")
    assert [olga.get(p).status_code for p in paths] == [403] * 3
