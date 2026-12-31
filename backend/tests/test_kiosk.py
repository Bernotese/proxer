"""The lasting link to the dashboard (kiosk.py): what it opens, and that it opens nothing else."""
from __future__ import annotations

import json

from fastapi.testclient import TestClient
from test_access import _login, team  # noqa: F401 - team is a pytest fixture
from test_api import env  # noqa: F401 - pytest fixture
from test_labmap import answered, lab  # noqa: F401 - lab is a pytest fixture

LINK = "/api/dashboard/link"


def make(c) -> str:
    r = c.post(LINK)
    assert r.status_code == 201, r.text
    return r.json()["key"]


def look(c, key: str | None):
    return c.get("/api/kiosk", headers={} if key is None else {"X-Proxer-Kiosk": key})


def test_the_link_shows_the_dashboard_without_a_login(lab):  # noqa: F811
    answered(lab, "nas")
    lab.put("/api/dashboard", json={"title": "Home", "groups": ["Private", "Web"], "tiles": [
        {"id": "service:pbs", "hidden": True, "group": "Private"},
        {"id": "link:router", "name": "Router", "url": "https://192.0.2.254"}]})
    assert lab.get(LINK).json() == {"active": False, "created": None, "by": None}
    key = make(lab)
    info = lab.get(LINK).json()
    assert info["active"] and info["by"] and "key" not in info
    with TestClient(lab.main.app) as wall:  # no cookie
        assert wall.get("/api/dashboard").status_code == 401
        r = look(wall, key)
        assert r.status_code == 200, r.text
        got = r.json()
        assert "set-cookie" not in r.headers
        # the key opens this one route, in whatever way it is sent
        for headers in ({"X-Proxer-Kiosk": key}, {"Authorization": f"Bearer {key}"}):
            for path in ("/api/dashboard", LINK, "/api/map", "/api/settings", "/api/vms"):
                assert wall.get(path, headers=headers).status_code == 401
    assert set(got) == {"title", "theme", "accent", "groups", "tiles", "layout", "widgets", "data", "checked",
                        "instance"} and got["title"] == "Home"
    assert "Private" not in got["groups"] and "service:pbs" not in r.text
    assert {"proxmox", "service:nas", "link:router"} <= {t["id"] for t in got["tiles"]}
    for t in got["tiles"]:
        assert not {"own", "own_hidden", "hidden", "config"} & set(t) and "detail" not in (t["state"] or {})


def test_only_the_newest_link_works_until_it_is_switched_off(lab):  # noqa: F811
    assert look(lab, None).status_code == look(lab, "").status_code == look(lab, "x").status_code == 401
    old, new = make(lab), make(lab)
    assert (look(lab, old).status_code, look(lab, new).status_code) == (401, 200)
    file = lab.main.store.root / ".proxer" / "kiosk.json"
    assert new not in file.read_text() and file.stat().st_mode & 0o777 == 0o600
    assert lab.delete(LINK).status_code == 200 and look(lab, new).status_code == 401
    assert lab.delete(LINK).status_code == 404


def test_a_damaged_file_opens_nothing(lab):  # noqa: F811
    file = lab.main.store.root / ".proxer" / "kiosk.json"
    for text in ("{", json.dumps({"sha256": None}), json.dumps({"sha256": ""}), "[]"):
        file.write_text(text)
        assert look(lab, "").status_code == 401 and not lab.get(LINK).json()["active"]


def test_only_admins_have_a_say_in_it(lab):  # noqa: F811
    lab.post("/api/users", json={"name": "otto", "password": "otto-password", "role": "operator"})
    key = make(lab)
    with _login(lab, "otto", "otto-password") as otto:
        assert [otto.request(m, LINK).status_code for m in ("GET", "POST", "DELETE")] == [403] * 3
    assert look(lab, key).status_code == 200
