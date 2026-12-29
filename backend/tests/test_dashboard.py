"""The dashboard of the services (dashboard.py, GET and PUT /api/dashboard)."""
from __future__ import annotations

import pytest
from test_access import group, team  # noqa: F401 - team is a pytest fixture
from test_api import env  # noqa: F401 - pytest fixture
from test_app_needs import c  # noqa: F401 - pytest fixture
from test_labmap import answered, endpoint, lab  # noqa: F401 - lab is a pytest fixture

from proxer import dashboard
from proxer.models import Dashboard


def get(c) -> dict:  # noqa: F811
    r = c.get("/api/dashboard")
    assert r.status_code == 200, r.text
    return r.json()


def tiles(got: dict) -> dict[str, dict]:
    return {t["id"]: t for t in got["tiles"]}


def put(c, body: dict, status: int = 200) -> dict:  # noqa: F811
    r = c.put("/api/dashboard", json=body)
    assert r.status_code == status, r.text
    return r.json()


def test_the_tiles_make_themselves(lab):  # noqa: F811
    answered(lab, "nas")
    got = get(lab)
    t = tiles(got)
    assert set(t) == {"proxmox", "service:dns", "service:npm", "service:nas", "service:pbs", "host:www.lab.example"}
    assert t["service:dns"]["url"] == "https://192.0.2.1/admin/"  # where the pages of Pi-hole are
    assert t["service:nas"]["state"]["state"] == "ok" and t["service:pbs"]["state"]["state"] == "none"
    www = t["host:www.lab.example"]
    assert (www["name"], www["url"], www["group"], www["state"]) == ("Www", "http://www.lab.example", "Web", None)
    assert got["groups"] == ["Web", "Infrastructure"] and got["error"] is None
    assert not (lab.main.store.root / "dashboard.yaml").exists()  # looking writes nothing


def test_what_has_no_page_is_hidden_until_somebody_shows_it(lab):  # noqa: F811
    endpoint(lab, "nas", "tcp://192.0.2.1:2049")
    assert (tiles(get(lab))["service:nas"]["url"], tiles(get(lab))["service:nas"]["hidden"]) == ("", True)
    assert tiles(get(lab))["service:nas"]["own_hidden"] and not tiles(get(lab))["service:dns"]["own_hidden"]
    got = put(lab, {"tiles": [{"id": "service:nas", "url": "https://nas.lab.example"}]})
    assert not tiles(got)["service:nas"]["hidden"]
    assert dashboard._page("cloudflare", "https://api.cloudflare.com/client/v4") == "https://dash.cloudflare.com/"


def test_the_page_of_a_service_behind_the_proxy_is_there_once(lab):  # noqa: F811
    endpoint(lab, "nas", "https://www.lab.example")
    assert "host:www.lab.example" not in tiles(get(lab))


def test_arranging_is_one_commit_and_keeps_what_proxer_says(lab):  # noqa: F811
    before = len(lab.get("/api/history").json())
    got = put(lab, {"title": "Home", "groups": ["Family", "Web"], "tiles": [
        {"id": "link:router", "name": "Router", "url": "https://192.0.2.254", "group": "Family", "color": "teal"},
        {"id": "service:nas", "name": "Files", "group": "Family"}, {"id": "service:pbs", "hidden": True},
        {"id": "app:gone", "name": "Was here"}]})
    assert len(lab.get("/api/history").json()) == before + 1
    assert got["title"] == "Home" and got["groups"] == ["Family", "Web", "Infrastructure"]
    assert [t["id"] for t in got["tiles"]][:3] == ["link:router", "service:nas", "service:pbs"]
    t = tiles(got)
    assert t["service:nas"]["name"] == "Files" and t["service:nas"]["own"]["name"] == "NAS"
    assert t["link:router"]["state"] is None and t["service:pbs"]["hidden"]
    assert "app:gone" not in t  # its app is not there, the entry stays in the file
    assert [e["id"] for e in got["config"]["tiles"]][-1] == "app:gone"
    text = (lab.main.store.root / "dashboard.yaml").read_text()
    assert "description" not in text and "hidden: false" not in text


@pytest.mark.parametrize("tile", [
    {"id": "link:x", "name": "X", "url": "javascript:alert(1)"}, {"id": "link:x", "name": "X"},
    {"id": "link:x", "name": "X", "url": "https://me:pw@192.0.2.1"}, {"id": "link:X Y", "name": "X", "url": "http://x"},
    {"id": "other:x"}, {"id": "proxmox:x"}, {"id": "app:"}, {"id": "app:x", "color": "#fff"}, {"id": "app:x", "a": 1}])
def test_what_is_refused(lab, tile):  # noqa: F811
    put(lab, {"tiles": [tile]}, 422)


def test_a_tile_or_a_group_twice_is_refused():
    for bad in ({"groups": ["A", "A "]}, {"groups": [""]}, {"tiles": [{"id": "proxmox"}, {"id": "proxmox"}]}):
        with pytest.raises(ValueError):
            Dashboard(**bad)


def test_a_file_that_does_not_load_leaves_the_tiles(lab):  # noqa: F811
    (lab.main.store.root / "dashboard.yaml").write_text("tiles: 5\n")
    got = get(lab)
    assert "dashboard.yaml" in got["error"] and got["config"] is None and "proxmox" in tiles(got)


def test_an_app_has_its_address(c):  # noqa: F811
    c.post("/api/survey", json={})
    r = c.post("/api/apps", json={"app": {"id": "one", "set": "notes", "machine": "web", "needs": {
        "database": {"use": "bundled"}}}})
    assert r.status_code == 201, r.text
    t = next(t for t in get(c)["tiles"] if t["kind"] == "app")
    assert t["state"]["text"] == "not installed yet" and t["hidden"] == (not t["url"])
    assert t["url"] == c.get("/api/apps").json()["apps"][0]["url"]


def test_a_limited_account_sees_its_apps_only(lab, team):  # noqa: F811
    _, olga = team
    put(lab, {"title": "Home", "groups": ["Secret group"], "tiles": [
        {"id": "link:router", "name": "Router", "url": "https://192.0.2.254", "group": "Secret group"}]})
    group(lab, ["test01"], "read")
    got = get(olga)
    assert got["tiles"] == [] and got["groups"] == [] and got["config"] is None
    assert olga.put("/api/dashboard", json={}).status_code == 403


def test_a_viewer_looks_and_changes_nothing(lab):  # noqa: F811
    from test_access import _login
    lab.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    with _login(lab, "vera", "vera-password") as vera:
        assert vera.get("/api/dashboard").status_code == 200
        assert vera.put("/api/dashboard", json={}).status_code == 403
