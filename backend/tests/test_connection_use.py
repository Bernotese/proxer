"""What depends on a connection (connectionuse.py, GET /api/integrations?uses=true)."""
from __future__ import annotations

from test_access import group, team, vm  # noqa: F401
from test_api import env  # noqa: F401
from test_what_runs import connection, job, lab, save

from proxer import connectionuse, main, whatruns
from proxer.connectionuse import _own_backup
from proxer.integrations import IntegrationError, describe_types
from proxer.models import Settings


def uses(c) -> dict[str, dict]:
    r = c.get("/api/integrations?uses=true")
    assert r.status_code == 200, r.text
    return {i["id"]: i["uses"] for i in r.json()["integrations"]}


def test_records_hosts_folders_and_machines(team):  # noqa: F811
    c, _ = team
    lab(c)
    u, by_job = uses(c), [{"id": "names", "name": "Names"}]
    assert u["dns"] == {"dns": 5, "proxy": 0, "nas": 0, "machines": ["prod01", "test01", "test02"], "jobs": by_job,
                        "apps": [], "certificates": [], "meters": 0, "backups": False, "unread": None}
    assert (u["npm"]["proxy"], u["npm"]["machines"], u["npm"]["jobs"]) == (2, ["test01", "test02"], by_job)
    # the shared folder counts once, however many machines mount it and however it is shared
    assert (u["nas"]["nas"], u["nas"]["machines"]) == (2, ["test01", "test02"])
    assert "uses" not in c.get("/api/integrations").json()["integrations"][0]


def test_jobs_without_a_target_certificates_and_own_backups(team):  # noqa: F811
    c, _ = team
    lab(c)
    connection(c, "public", "cloudflare", {"zone": "example.org"})
    job(c, "all-dns", {"action": "dns-check"})
    save(c, "certificates/web", {"id": "web", "domains": ["example.org"], "dns": "public"})
    settings = main.store.load_settings()
    settings.own_backup.nfs = "192.0.2.1:/mnt/tank/proxer"
    main.store.save_settings(settings)
    u = uses(c)
    assert [j["id"] for j in u["dns"]["jobs"]] == ["all-dns", "names"]
    assert [j["id"] for j in u["nas"]["jobs"]] == ["names"]
    assert u["public"]["certificates"] == [{"id": "web", "name": "example.org"}]
    # only the NAS, not what else answers on its address
    assert [i for i in u if u[i]["backups"]] == ["nas"]


def test_own_backups_on_an_ipv6_address():
    s = Settings()
    s.own_backup.nfs = "[2001:db8::1]:/mnt/tank/proxer"
    assert _own_backup(s, "https://[2001:db8::1]") and not _own_backup(s, "https://[2001:db8::2]")


def test_what_cannot_be_worked_out_is_said(team, monkeypatch):  # noqa: F811
    c, _ = team
    lab(c)
    real = whatruns.parse_config

    def parse(cls, config):
        if config.get("zone"):
            raise IntegrationError("zone: not a name")
        return real(cls, config)

    monkeypatch.setattr(whatruns, "parse_config", parse)
    u = uses(c)
    assert (u["dns"]["dns"], u["dns"]["unread"], u["npm"]["unread"]) == (0, "zone: not a name", None)

    def broken(*a):
        raise KeyError("x")

    monkeypatch.setattr(connectionuse, "WhatRuns", broken)
    assert set(uses(c).values()) == {None}  # the list and the states are there all the same


def test_a_connection_that_comes_meanwhile(team, monkeypatch):  # noqa: F811
    c, _ = team
    lab(c)
    real, first = main.store.list_integrations, []

    def listed():
        rows = real()
        if not first:
            first.append(1)
            return [i for i in rows if i.id != "npm"]
        return rows

    monkeypatch.setattr(main.store, "list_integrations", listed)
    u = uses(c)
    assert u["npm"] is None and u["dns"]["dns"] == 5


def test_the_types_say_what_installs_them():
    types = {t["type"]: t for t in describe_types()}
    assert types["adguard"]["hub_modules"] == ["adguard-home"]
    assert types["npm"]["hub_app_sets"] == ["nginx-proxy-manager"]
    assert types["truenas"]["hub_modules"] == types["truenas"]["hub_app_sets"] == []
