"""App sets from the hub (docs/hub.md, docs/app-sets.md): catalog, preview, versions side by side, changes made
here, archives that are refused, the snapshot, the routes, the CLI and the MCP tools."""
import hashlib
import tarfile

import pytest
from fakehub import SRC, URL, FakeHub, tar_gz
from fastapi.testclient import TestClient
from test_api import env  # noqa: F401 - the fixture is used by name
from test_hub import api, commits, lab  # noqa: F401
from test_mcp import call, token

from proxer.hub import HubError, build_snapshot, check_index, read_lock, snapshot_index, unpack_app_set


@pytest.fixture
def shop(lab):  # noqa: F811
    lab.fake.publish_app_set("notes")
    lab.refresh()
    return lab


def entry(hub) -> dict:
    return next(s for s in hub.catalog()["app_sets"] if s["id"] == "notes")


def test_install_change_and_a_newer_version_next_to_it(shop):
    row = entry(shop)
    assert row["latest"] == "1.0.0" and row["installed"] == [] and row["update"] is None and row["modules"] == ["hello"]
    before = commits(shop.store)
    assert shop.install_app_set("notes")["version"] == "1.0.0"
    assert commits(shop.store) == before + 1
    folder = shop.store.sets_dir / "notes" / "1.0.0"
    assert sorted(p.name for p in folder.iterdir()) == ["README.md", "compose.yaml", "set.yaml"]
    assert shop.store.get_set("notes").errors == []
    assert read_lock(shop.store.root)["app_sets"]["notes/1.0.0"]["source"] == URL
    assert entry(shop)["installed"] == [{"version": "1.0.0", "state": "hub"}]
    with pytest.raises(HubError, match="already"):
        shop.install_app_set("notes", replace=True)

    (folder / "README.md").write_text("mine\n")
    assert shop.app_set_state("notes", "1.0.0")["state"] == "modified"
    with pytest.raises(HubError, match="replace"):
        shop.install_app_set("notes")
    assert [f["path"] for f in shop.app_set_preview("notes")["files"] if f["status"] == "changed"] == ["README.md"]
    shop.install_app_set("notes", replace=True)
    assert shop.app_set_state("notes", "1.0.0")["state"] == "hub"

    shop.fake.publish_app_set("notes", "1.1.0", {"extra.txt": "x"})
    shop.fake.publish_app_set("notes", "9.0.0", min_proxer="99.0.0")
    shop.refresh()
    assert entry(shop)["update"] == "1.1.0" and entry(shop)["latest"] == "1.1.0"
    assert shop.updates()["app_sets"] == [{"id": "notes", "name": "Notes", "installed": "1.0.0", "latest": "1.1.0",
                                           "state": "hub"}]
    look = shop.app_set_preview("notes")
    assert look["compared_with"] == "1.0.0"
    assert {f["path"]: f["status"] for f in look["files"]} == {
        "README.md": "same", "compose.yaml": "same", "extra.txt": "added", "set.yaml": "changed"}
    shop.install_app_set("notes")
    assert [(s.id, s.version) for s in shop.store.list_sets()] == [("notes", "1.1.0"), ("notes", "1.0.0")]
    assert entry(shop)["update"] is None
    with pytest.raises(HubError, match="needs Proxer 99.0.0"):
        shop.install_app_set("notes", "9.0.0")
    with pytest.raises(HubError, match="has no version"):
        shop.install_app_set("notes", "3.0.0")


def test_a_set_written_here_has_no_update(shop):
    shop.store.save_set("notes", "0.9.0", (SRC / "app-sets/notes/set.yaml").read_text().replace("1.0.0", "0.9.0"),
                        {"compose.yaml": "services: {}"})
    row = entry(shop)
    assert row["installed"] == [{"version": "0.9.0", "state": "own"}] and row["update"] is None


def test_preview_shows_questions_modules_and_risks(shop):
    look = shop.app_set_preview("notes")
    assert look["set"]["ask"]["title"]["required"] and "README.md" in look["texts"] and look["installed"] is None
    assert look["modules"] == [{"id": "hello", "installed": False, "in_hub": True, "optional": False}]
    (service,) = look["services"]
    assert service["image"] == "example/notes:1.0" and service["ports"] == ["8000:80"]
    assert "docker.sock" in service["risks"][0]


def _tar(*entries) -> bytes:
    out = []
    for name, data, kind in entries:
        info = tarfile.TarInfo(name)
        info.type = kind
        info.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else ""
        out.append((info, data))
    return tar_gz(out)


GOOD = (SRC / "app-sets/notes/set.yaml").read_bytes()
COMPOSE = ("notes/compose.yaml", b"services: {}", tarfile.REGTYPE)


@pytest.mark.parametrize("entries, error", [
    ([("notes/set.yaml", GOOD, tarfile.REGTYPE)], "has no file 'compose.yaml'"),
    ([COMPOSE], "set.yaml does not read"),
    ([("notes/set.yaml", GOOD, tarfile.REGTYPE), COMPOSE, ("notes/sub/x", b"", tarfile.REGTYPE)], "plain files"),
    ([("notes/set.yaml", GOOD, tarfile.REGTYPE), COMPOSE, ("notes/link", b"", tarfile.SYMTYPE)], "no links"),
    ([("notes/set.yaml", GOOD, tarfile.REGTYPE), COMPOSE, ("notes/../x", b"", tarfile.REGTYPE)], "leaves"),
    ([("notes/set.yaml", GOOD, tarfile.REGTYPE), ("notes/compose.yaml", b"x" * 300_000, tarfile.REGTYPE)], "256 KiB"),
    ([("notes/set.yaml", GOOD.replace(b"id: notes", b"id: other"), tarfile.REGTYPE), COMPOSE], "has the id"),
    ([("notes/set.yaml", GOOD.replace(b"1.0.0", b"../../x"), tarfile.REGTYPE), COMPOSE], "not a usable id or version"),
])
def test_archives_that_are_refused(entries, error, tmp_path):
    with pytest.raises(HubError, match=error):
        unpack_app_set(_tar(*entries), tmp_path, "notes")
    assert not list(tmp_path.rglob("*.yaml"))


def test_a_wrong_archive_changes_nothing(shop):
    shop.fake.publish_app_set("notes", "2.0.0", archive=_tar(("notes/set.yaml", GOOD, tarfile.REGTYPE), COMPOSE))
    shop.refresh()
    before = commits(shop.store)
    with pytest.raises(HubError, match="holds version 1.0.0"):
        shop.install_app_set("notes", "2.0.0")
    assert commits(shop.store) == before and not (shop.store.sets_dir / "notes").exists()


def test_index_without_app_sets_and_with_broken_ones():
    assert check_index({"format": 1})["app_sets"] == {}
    good = {"version": "1.0.0", "archive": "a", "sha256": "0" * 64}
    index = check_index({"format": 1, "app_sets": {"ok": {"versions": [good]}, "Bad": {"versions": [good]},
                                                   "none": {"versions": []},
                                                   "list": {"versions": [{**good, "modules": "x"}]}}})
    assert list(index["app_sets"]) == ["ok"]


def test_snapshot_carries_the_newest_version(tmp_path):
    fake = FakeHub(tmp_path / "site")
    fake.publish_app_set("notes")
    fake.publish_app_set("notes", "1.2.0")
    build_snapshot(tmp_path / "snap", URL, fake.fetch)
    rec = snapshot_index(tmp_path / "snap")["app_sets"]["notes"]
    assert [v["version"] for v in rec["versions"]] == ["1.2.0"]
    data = (tmp_path / "snap" / rec["versions"][0]["archive"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == rec["versions"][0]["sha256"]


def test_routes_cli_and_mcp(api, monkeypatch, capsys):  # noqa: F811
    from proxer import cli

    c = api
    c.fake.publish_app_set("notes")
    assert c.post("/api/hub/refresh").json()["app_sets"][0]["id"] == "notes"
    assert c.get("/api/hub/app-sets/notes").json()["version"] == "1.0.0"
    assert c.get("/api/hub/app-sets/nope").status_code == 404
    assert c.post("/api/hub/app-sets/notes/install").json()["version"] == "1.0.0"
    assert c.get("/api/history").json()[0]["subject"] == "proxer: get the app notes 1.0.0 from the hub"
    assert c.post("/api/hub/app-sets/notes/install", json={}).status_code == 409
    assert [(s["version"], s["state"]) for s in c.get("/api/app-sets").json()["sets"]] == [("1.0.0", "hub")]
    # removing the version drops its lock entry
    assert c.delete("/api/app-sets/notes?version=1.0.0").status_code == 200
    assert read_lock(c.main.store.root)["app_sets"] == {}

    writer, reader = token(c, "agent", "write"), token(c, "reader", "read")
    assert call(c, reader, "hub_app_set_preview", id="notes")["structuredContent"]["services"]
    assert call(c, reader, "hub_install_app_set", id="notes")["isError"]
    assert call(c, writer, "hub_install_app_set", id="notes")["structuredContent"]["version"] == "1.0.0"

    c.fake.publish_app_set("notes", "1.1.0")
    c.post("/api/hub/refresh")
    monkeypatch.setenv("PROXER_TOKEN", writer["Authorization"].removeprefix("Bearer "))
    monkeypatch.setattr(cli, "_http_client", lambda url, tok: TestClient(
        c.main.app, headers={"Authorization": f"Bearer {tok}"}))
    assert cli.main(["hub", "list"]) == 0
    assert "app notes" in (out := capsys.readouterr().out) and "new version 1.1.0" in out
    assert cli.main(["hub", "install", "--app-set", "notes@1.1.0"]) == 0
    assert "the app notes 1.1.0 is in the workspace" in capsys.readouterr().out
