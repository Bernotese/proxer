"""The hub (docs/hub.md): index, cache and snapshot, installing with checksum and archive rules, hub.lock.yaml
and the states derived from it, update (replace / keep), remove, images, sets, upload, the routes, the CLI
and the MCP tools. Everything runs against tests/hub/ through fakehub.py: no network."""
import hashlib
import json
import subprocess
import tarfile

import pytest
import yaml
from fakehub import URL, FakeHub, archive_of, tar_gz
from fastapi.testclient import TestClient
from test_api import env  # noqa: F401 - the fixture is used by name
from test_mcp import call, token

from proxer import hub as hubmod
from proxer.hub import (
    Hub,
    HubError,
    check_index,
    copy_snapshot_module,
    definition_hash,
    module_users,
    read_lock,
    snapshot_image_entry,
    snapshot_index,
    snapshot_module_entry,
    tree_hash,
    unpack_module,
    write_lock,
)
from proxer.models import HUB_INDEX, Image, Settings
from proxer.store import Store


def commits(store) -> int:
    return int(subprocess.run(["git", "rev-list", "--count", "HEAD"], cwd=store.root, capture_output=True,
                              text=True, check=True).stdout)


@pytest.fixture
def lab(tmp_path):
    """A workspace whose only hub source is the test hub (hello 1.0.0, hello-web 1.0.0, from-the-future)."""
    store = Store(tmp_path / "ws")
    store.vault.key_file = tmp_path / "vault.key"
    store.init()
    st = store.load_settings()
    st.hub.sources = [URL]
    store.save_settings(st)
    fake = FakeHub(tmp_path / "site")
    for mid in ("hello", "hello-web", "from-the-future"):
        fake.publish(mid)
    hub = Hub(store, fetch=fake.fetch, version="0.13.0")
    hub.refresh()
    hub.fake, hub.tmp = fake, tmp_path
    return hub


# --- settings, index, cache, snapshot -----------------------------------------------------------------
def test_settings_have_the_official_hub_as_default():
    s = Settings()
    assert s.hub.sources == [HUB_INDEX] and s.hub.refresh_hours == 24
    assert Settings(hub={"sources": [" https://a.test/index.json ", "https://a.test/index.json"]}).hub.sources == [
        "https://a.test/index.json"]
    for bad in (["ftp://a.test/index.json"], ["file:///etc/passwd"], ["https://a.test/in dex.json"]):
        with pytest.raises(ValueError):
            Settings(hub={"sources": bad})


def test_bundled_snapshot_is_complete_and_stands_in_for_the_official_hub(tmp_path):
    index = snapshot_index()
    assert index and index["format"] == 1 and {"docker", "disks", "ssl", "compose-app"} <= set(index["modules"])
    assert "base" in index["sets"] and "router" in index["app_sets"] and "ubuntu-24.04" in index["images"]
    for mid, rec in index["modules"].items():  # the latest version only, relative paths, the right checksum
        assert len(rec["versions"]) == 1 and rec["latest"] == rec["versions"][0]["version"]
        entry = rec["versions"][0]
        assert entry["archive"] == f"modules/{mid}/{mid}-{entry['version']}.tar.gz"
        data = (hubmod.SNAPSHOT_DIR / entry["archive"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"] and len(data) == entry["size"]
    for mid in index["sets"]["base"]["modules"]:
        assert mid in index["modules"]

    store = Store(tmp_path / "ws")
    store.vault.key_file = tmp_path / "vault.key"
    store.init()
    calls = []

    def no_network(url, limit):
        calls.append(url)
        raise HubError(f"{url}: not reachable", 502)

    hub = Hub(store, fetch=no_network, version="0.13.0")
    cat = hub.catalog()  # reading never fetches
    assert calls == [] and cat["sources"] == [{"url": HUB_INDEX, "name": "Proxer Hub", "ok": True, "error": "",
                                               "fetched_at": None, "bundled": True}]
    docker = next(m for m in cat["modules"] if m["id"] == "docker")
    assert docker["source"] == "bundled" and docker["compatible"] and docker["latest"] == docker["versions"][0]
    hub.refresh()  # the hub is down: the snapshot keeps standing in, and the source says why
    src = hub.catalog()["sources"][0]
    assert calls == [HUB_INDEX] and src["bundled"] and not src["ok"] and "not reachable" in src["error"]
    # the whole base set installs from the snapshot, without network
    res = hub.install_set("base")
    assert {i["id"] for i in res["installed"]} >= set(index["sets"]["base"]["modules"]) - set(store.modules())
    assert calls == [HUB_INDEX]
    for item in res["installed"]:
        assert read_lock(store.root)["modules"][item["id"]]["source"] == "bundled"
        assert hub.module_state(item["id"])["state"] == "hub"


def test_index_is_cached_and_kept_when_the_hub_is_down(lab):
    assert [s.public() for s in lab.sources()] == [{"url": URL, "name": "Test Hub", "ok": True, "error": "",
                                                    "fetched_at": lab.sources()[0].fetched_at, "bundled": False}]
    assert isinstance(lab.sources()[0].fetched_at, int)
    assert not list(lab.store.root.glob("hub*.json")) and (lab.store.state_dir / "hub").is_dir()  # outside git
    lab.fake.publish("hello", "1.1.0")
    assert lab.catalog()["modules"][1]["latest"] == "1.0.0"  # the cache, until the next refresh
    lab.fake.down = True
    lab.refresh()
    src = lab.catalog()["sources"][0]
    assert not src["ok"] and "not reachable" in src["error"] and src["fetched_at"] and not src["bundled"]
    assert next(m for m in lab.catalog()["modules"] if m["id"] == "hello")["latest"] == "1.0.0"
    lab.fake.down = False
    lab.refresh()
    assert next(m for m in lab.catalog()["modules"] if m["id"] == "hello")["versions"] == ["1.1.0", "1.0.0"]


def test_index_format_and_broken_entries():
    with pytest.raises(HubError, match="format 2"):
        check_index({"format": 2, "modules": {}})
    with pytest.raises(HubError):
        check_index(["not", "an", "index"])
    ok = {"version": "1.0.0", "archive": "a.tar.gz", "sha256": "a" * 64}
    index = check_index({"format": 1, "modules": {
        "good": {"versions": [ok, {**ok, "version": "1.10.0"}, {**ok, "version": "1.2.0"}]},
        "Bad Id": {"versions": [ok]}, "no-checksum": {"versions": [{"version": "1.0.0", "archive": "a"}]},
        "empty": {"versions": []}},
        "images": {"x": {"version": "1.0.0", "image": {"id": "other", "name": "X", "url": "https://x"}},
                   "sched": {"version": "1.0.0", "image": {"id": "sched", "name": "S", "url": "https://x",
                                                           "schedule": "0 4 * * 0"}}}})
    assert list(index["modules"]) == ["good"] and index["modules"]["good"]["latest"] == "1.10.0"
    assert [v["version"] for v in index["modules"]["good"]["versions"]] == ["1.10.0", "1.2.0", "1.0.0"]
    assert index["images"] == {}


def test_first_source_that_has_an_id_wins(lab):
    second = FakeHub(lab.tmp / "site2", url="https://other.test/index.json")
    second.publish("hello", "9.0.0")
    second.publish("hello-web", "1.0.0")
    del lab.fake.index["modules"]["hello-web"]
    lab.fake.write()
    st = lab.store.load_settings()
    st.hub.sources = [URL, second.url]
    lab.store.save_settings(st)
    lab.fetch = lambda url, limit: (second if url.startswith("https://other.test/") else lab.fake).fetch(url, limit)
    lab.refresh()
    mods = {m["id"]: m for m in lab.catalog()["modules"]}
    assert mods["hello"]["latest"] == "1.0.0" and mods["hello"]["source"] == URL
    assert mods["hello-web"]["source"] == second.url
    lab.install("hello-web")
    lock = read_lock(lab.store.root)["modules"]
    assert lock["hello"]["source"] == URL and lock["hello-web"]["source"] == second.url


def test_refresh_when_due(lab):
    lab.fake.fetched.clear()
    now = lab.checked_at()
    assert not lab.refresh_if_due(now + 3600, wait=True) and lab.fake.fetched == []
    assert lab.refresh_if_due(now + 24 * 3600 + 1, wait=True) and lab.fake.fetched == [URL]
    st = lab.store.load_settings()
    st.hub.refresh_hours = 0
    lab.store.save_settings(st)
    assert not lab.refresh_if_due(now + 10**9, wait=True)


# --- install -----------------------------------------------------------------------------------------
def test_install_writes_module_lock_and_one_commit(lab):
    before = commits(lab.store)
    res = lab.install("hello", author="user-admin")
    assert res["installed"] == [{"id": "hello", "version": "1.0.0"}] and res["commit"]
    assert commits(lab.store) == before + 1
    folder = lab.store.modules_dir / "hello"
    assert (folder / "templates" / "hello.txt.j2").read_text() == "Says {{ greeting }}.\n"
    assert lab.store.modules()["hello"].errors == [] and lab.store.modules()["hello"].source == "workspace"
    lock = yaml.safe_load((lab.store.root / "hub.lock.yaml").read_text())
    assert lock == {"modules": {"hello": {"source": URL, "version": "1.0.0", "sha256": tree_hash(folder)}},
                    "images": {}}
    assert subprocess.run(["git", "status", "--porcelain"], cwd=lab.store.root, capture_output=True,
                          text=True).stdout == ""
    assert "user-admin" in subprocess.run(["git", "log", "-1", "--format=%an %s"], cwd=lab.store.root,
                                          capture_output=True, text=True).stdout
    assert lab.module_state("hello") == {"version": "1.0.0", "state": "hub"}
    with pytest.raises(HubError, match="already") as e:
        lab.install("hello")
    assert e.value.status == 409
    with pytest.raises(HubError) as e:
        lab.install("nope")
    assert e.value.status == 404


def test_install_resolves_requires(lab):
    with pytest.raises(HubError, match="requires hello") as e:
        lab.install("hello-web", with_requires=False)
    assert e.value.status == 409 and e.value.extra == {"requires_missing": ["hello"]}
    assert not (lab.store.modules_dir / "hello-web").exists()
    before = commits(lab.store)
    res = lab.install("hello-web")
    assert res["installed"] == [{"id": "hello", "version": "1.0.0"}, {"id": "hello-web", "version": "1.0.0"}]
    assert commits(lab.store) == before + 1 and set(read_lock(lab.store.root)["modules"]) == {"hello", "hello-web"}
    # a requirement that nobody has
    lab.fake.publish("hello-web", "2.0.0", requires=["hello", "ghost"])
    lab.refresh()
    with pytest.raises(HubError, match="ghost"):
        lab.update("hello-web")


def test_install_a_named_version(lab):
    lab.fake.publish("hello", "1.1.0")
    lab.refresh()
    assert lab.install("hello", version="1.0.0")["installed"] == [{"id": "hello", "version": "1.0.0"}]
    assert next(m for m in lab.catalog()["modules"] if m["id"] == "hello")["update"] == "1.1.0"
    with pytest.raises(HubError, match="no version 3.0.0") as e:
        lab.update("hello", version="3.0.0")
    assert e.value.status == 404


def test_wrong_checksum_installs_nothing(lab):
    lab.fake.publish("hello", "1.0.0", sha256="0" * 64)
    lab.refresh()
    before = commits(lab.store)
    with pytest.raises(HubError, match="checksum") as e:
        lab.install("hello-web")  # the requirement is the broken one
    assert e.value.status == 422
    assert not (lab.store.modules_dir / "hello").exists() and not (lab.store.modules_dir / "hello-web").exists()
    assert not (lab.store.root / "hub.lock.yaml").exists() and commits(lab.store) == before
    with pytest.raises(HubError, match="checksum"):
        lab.preview("hello")


def test_min_proxer_too_high(lab):
    cat = {m["id"]: m for m in lab.catalog()["modules"]}
    assert cat["from-the-future"]["compatible"] is False and cat["from-the-future"]["min_proxer"] == "99.0.0"
    with pytest.raises(HubError, match="needs Proxer 99.0.0") as e:
        lab.install("from-the-future")
    assert e.value.status == 409 and not (lab.store.modules_dir / "from-the-future").exists()
    # a newer version that needs a newer Proxer is no update; the older one stays the latest for this Proxer
    lab.install("hello")
    lab.fake.publish("hello", "2.0.0", min_proxer="0.14.0")
    lab.refresh()
    hello = next(m for m in lab.catalog()["modules"] if m["id"] == "hello")
    assert hello["latest"] == "1.0.0" and hello["versions"] == ["2.0.0", "1.0.0"] and hello["update"] is None
    assert lab.updates()["modules"] == []
    with pytest.raises(HubError, match="needs Proxer 0.14.0"):
        lab.update("hello", version="2.0.0")
    newer = Hub(lab.store, fetch=lab.fake.fetch, version="0.14.0")
    assert next(m for m in newer.catalog()["modules"] if m["id"] == "hello")["update"] == "2.0.0"


# --- archive rules ------------------------------------------------------------------------------------
def _info(name, kind=tarfile.REGTYPE, link=""):
    info = tarfile.TarInfo(name)
    info.type, info.linkname = kind, link
    return info


MODULE_YAML = b"id: evil\nname: Evil\nsteps: []\n"
BAD_ARCHIVES = {
    "parent path": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/../../escape.txt"), b"x")],
    "absolute path": [(_info("/etc/cron.d/evil"), b"x")],
    "symlink out": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/key", tarfile.SYMTYPE,
                                                                     "/etc/proxer/vault.key"), b"")],
    "symlink inside": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/a", tarfile.SYMTYPE,
                                                                        "../module.yaml"), b"")],
    "hardlink out": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/pw", tarfile.LNKTYPE,
                                                                      "../../../etc/passwd"), b"")],
    "device": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/null", tarfile.CHRTYPE), b"")],
    "fifo": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/pipe", tarfile.FIFOTYPE), b"")],
    "two top folders": [(_info("evil/module.yaml"), MODULE_YAML), (_info("other/module.yaml"), MODULE_YAML)],
    "file at the top": [(_info("module.yaml"), MODULE_YAML)],
    "other entry": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/hooks/run.sh"), b"x")],
    "hidden file": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/.env"), b"x")],
    "nested module.yaml": [(_info("evil/module.yaml/x"), b"x")],
    "file too large": [(_info("evil/module.yaml"), MODULE_YAML), (_info("evil/files/big"), b"0" * (2**20 + 1))],
    "too large in all": [(_info("evil/module.yaml"), MODULE_YAML),
                         *[(_info(f"evil/files/f{n}"), b"0" * 2**20) for n in range(6)]],
    "wrong id": [(_info("evil/module.yaml"), b"id: good\nname: Good\nsteps: []\n")],
    "no module.yaml": [(_info("evil/README.md"), b"x")],
    "does not load": [(_info("evil/module.yaml"), b"id: evil\nname: Evil\nsteps:\n  - nonsense: {a: 1}\n")],
}


@pytest.mark.parametrize("case", sorted(BAD_ARCHIVES))
def test_unsafe_archives_are_refused(case, tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(HubError) as e:
        unpack_module(tar_gz(BAD_ARCHIVES[case]), dest)
    assert e.value.status == 422
    assert not any(p.is_file() or p.is_symlink() for p in tmp_path.rglob("*")), list(tmp_path.rglob("*"))


def test_archive_details(tmp_path):
    with pytest.raises(HubError, match="readable"):
        unpack_module(b"not a tar file", tmp_path)
    with pytest.raises(HubError, match="expected 'hello'"):  # the hub said hello, the archive says evil
        unpack_module(tar_gz([(_info("evil/module.yaml"), MODULE_YAML)]), tmp_path, "hello")
    exe = _info("ok/files/run.sh")
    exe.mode = 0o755
    mod = unpack_module(tar_gz([(_info("./ok", tarfile.DIRTYPE), b""), (_info("./ok/module.yaml"),
                                                                       b"name: Ok\nsteps: []\n"),
                                (_info("ok/files", tarfile.DIRTYPE), b""), (exe, b"#!/bin/sh\n")]), tmp_path)
    assert mod.id == "ok" and (tmp_path / "ok" / "files" / "run.sh").stat().st_mode & 0o111
    assert not (tmp_path / "ok" / "module.yaml").stat().st_mode & 0o111


def test_path_escape_in_a_hub_archive_installs_nothing(lab):
    bad = tar_gz([(_info("hello/module.yaml"), b"id: hello\nname: Hello\nsteps: []\n"),
                  (_info("hello/../../../escaped.txt"), b"x")])
    lab.fake.publish("hello", "1.0.0", archive=bad)
    lab.refresh()
    before = commits(lab.store)
    with pytest.raises(HubError, match="leaves the module folder"):
        lab.install("hello")
    assert not (lab.store.modules_dir / "hello").exists() and commits(lab.store) == before
    assert not list(lab.tmp.rglob("escaped.txt"))
    # the index names another module's archive: the folder inside does not match
    lab.fake.publish("hello", "1.0.0", archive=archive_of(lab.fake.work / "1.0.0" / "hello-web"))
    lab.refresh()
    with pytest.raises(HubError, match="one top folder"):
        lab.install("hello")
    # only relative paths and https:// are followed
    lab.fake.index["modules"]["hello"]["versions"][0]["archive"] = "file:///etc/passwd"
    lab.fake.write()
    lab.refresh()
    with pytest.raises(HubError, match="relative to the index or an https"):
        lab.install("hello")


# --- states: hub, modified, own -----------------------------------------------------------------------
def test_states_and_tree_hash(lab):
    lab.install("hello")
    folder = lab.store.modules_dir / "hello"
    sha = tree_hash(folder)
    # what does not count: hidden files, __pycache__, modes, times
    (folder / ".DS_Store").write_text("x")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.pyc").write_text("x")
    (folder / "module.yaml").chmod(0o600)
    assert tree_hash(folder) == sha and lab.module_state("hello")["state"] == "hub"
    # the hash as section 4 defines it
    h = hashlib.sha256()
    for rel in ("README.md", "module.yaml", "templates/hello.txt.j2"):
        h.update(f"{rel}\0".encode() + hashlib.sha256((folder / rel).read_bytes()).digest())
    assert h.hexdigest() == sha
    (folder / "templates" / "hello.txt.j2").write_text("Changed here.\n")
    assert lab.module_state("hello") == {"version": "1.0.0", "state": "modified"}
    (folder / "templates" / "hello.txt.j2").write_text("Says {{ greeting }}.\n")
    assert lab.module_state("hello")["state"] == "hub"
    (folder / "files").mkdir()
    (folder / "files" / "extra").write_text("x")
    assert lab.module_state("hello")["state"] == "modified"
    # written here: no lock entry
    lab.store.save_module("mine", "id: mine\nname: Mine\nversion: 3\nsteps: []\n", None, None)
    assert lab.module_state("mine") == {"version": "3.0.0", "state": "own"}
    assert lab.module_state("nope") is None
    info = lab.modules_info()
    assert info["mine"] == {"state": "own", "version": None, "source": None, "update": None}
    assert info["hello"] == {"state": "modified", "version": "1.0.0", "source": URL, "update": None}
    # the same id as a hub module but no lock entry: own, and never an update
    lab.store.save_module("hello-web", "id: hello-web\nname: Mine\nsteps: []\n", None, None)
    web = next(m for m in lab.catalog()["modules"] if m["id"] == "hello-web")
    assert web["installed"] == {"version": "1.0.0", "state": "own"} and web["update"] is None
    with pytest.raises(HubError, match="written here") as e:
        lab.update("hello-web")
    assert e.value.status == 409


def test_lock_entries_of_removed_things_are_dropped(lab):
    lab.install("hello")
    lab.add_image("tiny")
    import shutil

    shutil.rmtree(lab.store.modules_dir / "hello")
    lab.store.delete_image("tiny")
    assert set(read_lock(lab.store.root)["modules"]) == {"hello"}
    lab.install("hello-web")  # the next hub action
    lock = read_lock(lab.store.root)
    assert set(lock["modules"]) == {"hello", "hello-web"} and lock["images"] == {}  # hello came back as a requirement
    shutil.rmtree(lab.store.modules_dir / "hello")
    assert lab.drop_lock_entries() and set(read_lock(lab.store.root)["modules"]) == {"hello-web"}


def test_lock_file_round_trip(tmp_path):
    assert read_lock(tmp_path) == {"modules": {}, "images": {}, "app_sets": {}}
    lock = {"modules": {"b": {"source": "bundled", "version": "1.0.0", "sha256": "x"},
                        "a": {"source": URL, "version": 2, "sha256": "y"}}, "images": {}}
    write_lock(tmp_path, lock)
    text = (tmp_path / "hub.lock.yaml").read_text()
    assert text.index("  a:") < text.index("  b:") and "version: 2.0.0" in text
    assert read_lock(tmp_path)["modules"]["a"] == {"source": URL, "version": "2.0.0", "sha256": "y"}
    (tmp_path / "hub.lock.yaml").write_text("modules: [not, a, map]\nimages: {x: nonsense}\n")
    assert read_lock(tmp_path) == {"modules": {}, "images": {}, "app_sets": {}}
    (tmp_path / "hub.lock.yaml").write_text(": : broken")
    assert read_lock(tmp_path) == {"modules": {}, "images": {}, "app_sets": {}}


# --- update ------------------------------------------------------------------------------------------
def _new_version(lab, version="1.1.0"):
    lab.fake.publish("hello", version, files={"templates/hello.txt.j2": "Says {{ greeting }}, again.\n",
                                              "files/new.txt": "new\n"})
    lab.refresh()


def test_update_of_an_unchanged_module_replaces_it(lab):
    lab.install("hello")
    with pytest.raises(HubError, match="nothing newer"):
        lab.update("hello")
    _new_version(lab)
    assert lab.updates()["modules"] == [{"id": "hello", "name": "Hello", "installed": "1.0.0", "latest": "1.1.0",
                                         "state": "hub"}]
    assert lab.catalog()["updates"] == 1 and lab.modules_info()["hello"]["update"] == "1.1.0"
    before = commits(lab.store)
    res = lab.update("hello")
    assert (res["id"], res["version"], res["state"]) == ("hello", "1.1.0", "hub") and res["commit"]
    assert commits(lab.store) == before + 1
    folder = lab.store.modules_dir / "hello"
    assert "again" in (folder / "templates" / "hello.txt.j2").read_text() and (folder / "files" / "new.txt").exists()
    assert read_lock(lab.store.root)["modules"]["hello"] == {"source": URL, "version": "1.1.0",
                                                             "sha256": tree_hash(folder)}
    assert lab.updates()["modules"] == [] and lab.catalog()["updates"] == 0


def test_update_of_a_modified_module_needs_a_mode(lab):
    lab.install("hello")
    mine = lab.store.modules_dir / "hello" / "templates" / "hello.txt.j2"
    mine.write_text("My own greeting.\n")
    _new_version(lab)
    assert lab.updates()["modules"][0]["state"] == "modified"
    before = commits(lab.store)
    with pytest.raises(HubError, match="mode") as e:
        lab.update("hello")
    assert e.value.status == 409 and mine.read_text() == "My own greeting.\n" and commits(lab.store) == before
    with pytest.raises(HubError) as e:
        lab.update("hello", mode="merge")
    assert e.value.status == 422

    # keep: the files stay, the lock moves, the hint goes away
    res = lab.update("hello", mode="keep")
    assert (res["version"], res["state"]) == ("1.1.0", "modified") and mine.read_text() == "My own greeting.\n"
    assert not (lab.store.modules_dir / "hello" / "files").exists()
    entry = read_lock(lab.store.root)["modules"]["hello"]
    assert entry["version"] == "1.1.0" and entry["sha256"] != tree_hash(lab.store.modules_dir / "hello")
    assert lab.updates()["modules"] == [] and lab.module_state("hello") == {"version": "1.1.0", "state": "modified"}
    assert commits(lab.store) == before + 1
    with pytest.raises(HubError, match="nothing newer"):
        lab.update("hello", mode="replace")

    # replace: the new version, the local changes are gone
    _new_version(lab, "1.2.0")
    res = lab.update("hello", mode="replace")
    assert (res["version"], res["state"]) == ("1.2.0", "hub") and "again" in mine.read_text()
    assert lab.module_state("hello") == {"version": "1.2.0", "state": "hub"}
    # replace with the version that is recorded puts a changed module back
    mine.write_text("Changed again.\n")
    res = lab.update("hello", version="1.2.0", mode="replace")
    assert res["state"] == "hub" and "again." in mine.read_text() and "Changed" not in mine.read_text()


def test_update_brings_new_requirements(lab):
    lab.fake.publish("hello-web", "1.0.0", requires=[])
    lab.refresh()
    lab.install("hello-web")
    assert not (lab.store.modules_dir / "hello").exists()
    lab.fake.publish("hello-web", "1.1.0", requires=["hello"])
    lab.refresh()
    res = lab.update("hello-web")
    assert res["installed"] == [{"id": "hello", "version": "1.0.0"}] and res["state"] == "hub"
    assert lab.module_state("hello")["state"] == "hub"


# --- preview -----------------------------------------------------------------------------------------
def test_preview(lab):
    pv = lab.preview("hello-web")
    assert (pv["id"], pv["version"], pv["source"], pv["installed"]) == ("hello-web", "1.0.0", URL, None)
    assert pv["requires_missing"] == ["hello"]
    assert pv["commands"] == ["cp /etc/hello.txt /var/www/hello.txt", "test -f /var/www/hello.txt"]
    assert [(f["path"], f["status"]) for f in pv["files"]] == [("module.yaml", "added")]
    assert "+id: hello-web" in pv["files"][0]["diff"] and pv["module"]["inputs"] == {} and pv["module"]["steps"]
    assert pv["module"]["step_info"] and "path" not in pv["module"] or pv["module"]["path"] == ""

    lab.install("hello")
    (lab.store.modules_dir / "hello" / "README.md").unlink()
    (lab.store.modules_dir / "hello" / "files").mkdir()
    (lab.store.modules_dir / "hello" / "files" / "mine.bin").write_bytes(b"\xff\xfe\x00")
    _new_version(lab)
    pv = lab.preview("hello")
    assert pv["version"] == "1.1.0" and pv["installed"] == {"version": "1.0.0", "state": "modified"}
    files = {f["path"]: f for f in pv["files"]}
    assert {k: v["status"] for k, v in files.items()} == {
        "README.md": "added", "files/mine.bin": "removed", "files/new.txt": "added", "module.yaml": "changed",
        "templates/hello.txt.j2": "changed"}
    assert "-Says {{ greeting }}.\n+Says {{ greeting }}, again.\n" in files["templates/hello.txt.j2"]["diff"]
    assert files["files/mine.bin"]["diff"] == "(binary file)\n"
    assert lab.preview("hello", "1.0.0")["version"] == "1.0.0"
    assert {f["path"]: f["status"] for f in lab.preview("hello", "1.0.0")["files"]}["module.yaml"] == "same"
    assert pv["commands"] == ["touch /var/lib/hello-done"] and pv["requires_missing"] == []
    with pytest.raises(HubError) as e:
        lab.preview("hello", "7.7.7")
    assert e.value.status == 404
    assert not list((lab.store.state_dir / "hub").glob("tmp-*"))  # nothing is left behind


# --- remove ------------------------------------------------------------------------------------------
def test_remove_is_refused_while_the_module_is_used(lab):
    from proxer.models import VM, Baseline, Host, JobDef, ModuleSelection

    lab.install("hello")
    store = lab.store
    store.save_vm(VM(name="web01", modules=[ModuleSelection(id="hello")]))
    store.save_host(Host(name="nas", address="192.168.1.9", modules=[ModuleSelection(id="hello")]))
    store.save_baseline(Baseline(modules=[ModuleSelection(id="hello")]))
    store.save_jobdef(JobDef(id="nightly", stages=[{"name": "s", "steps": [
        {"name": "greet", "action": "configure", "modules": [{"id": "hello"}]}]}]))
    store.save_image(Image(id="img", name="Img", url="https://x.test/i.img", vm_defaults={"modules": ["hello"]}))
    store.commit("users")
    users = ["vm:web01", "host:nas", "baseline", "job:nightly", "image:img"]
    assert module_users(store, "hello") == users
    before = commits(store)
    with pytest.raises(HubError, match="still used by") as e:
        lab.remove("hello")
    assert e.value.status == 409 and e.value.extra == {"used_by": users}
    assert (store.modules_dir / "hello").exists() and commits(store) == before

    store.delete_vm("web01")
    store.delete_host("nas")
    store.save_baseline(Baseline(modules=[]))
    store.delete_jobdef("nightly")
    assert lab.remove.__self__ is lab and module_users(store, "hello") == ["image:img"]
    store.delete_image("img")
    store.commit("no users")
    before = commits(store)
    res = lab.remove("hello")
    assert res["removed"] == "hello" and res["commit"] and commits(store) == before + 1
    assert not (store.modules_dir / "hello").exists() and read_lock(store.root)["modules"] == {}
    with pytest.raises(HubError) as e:
        lab.remove("hello")
    assert e.value.status == 404
    with pytest.raises(HubError) as e:
        lab.remove("../vms")
    assert e.value.status == 404
    # a module written here is not the hub's to remove
    store.save_module("mine", "id: mine\nname: Mine\nsteps: []\n", None, None)
    with pytest.raises(HubError, match="written here") as e:
        lab.remove("mine")
    assert e.value.status == 409 and (store.modules_dir / "mine").exists()


# --- images, sets, upload -----------------------------------------------------------------------------
def test_images_add_state_and_update(lab):
    cat = lab.catalog()["images"]
    assert [(i["id"], i["version"], i["installed"], i["compatible"], i["source"]) for i in cat] == [
        ("tiny", "1.0.0", None, True, URL)]
    assert lab.image_preview("tiny")["diff"] == "" and lab.image_preview("tiny")["installed"] is None
    before = commits(lab.store)
    res = lab.add_image("tiny")
    assert (res["id"], res["version"]) == ("tiny", "1.0.0") and res["commit"] and commits(lab.store) == before + 1
    img = lab.store.get_image("tiny")
    assert img.url == "https://images.test/tiny.qcow2" and img.os == "debian"
    entry = read_lock(lab.store.root)["images"]["tiny"]
    assert entry == {"source": URL, "version": "1.0.0", "sha256": definition_hash(cat[0]["image"])}
    # without the fields that came later and are not set (docs/hub.md, section 4)
    data = Image(**cat[0]["image"]).model_dump(mode="json", exclude={"appliance", "web"})
    assert entry["sha256"] == hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert lab.image_state("tiny") == {"version": "1.0.0", "state": "hub"}
    assert lab.image_catalog()[0]["added"] is True and lab.image_catalog()[0]["build_disk_gb"] == 6
    with pytest.raises(HubError, match="already") as e:
        lab.add_image("tiny")
    assert e.value.status == 409
    with pytest.raises(HubError, match="nothing newer"):
        lab.update_image("tiny")

    # what belongs to the installation does not make it modified, and survives an update
    lab.store.save_image(img.model_copy(update={"schedule": "0 4 * * 0", "storage": "tank"}))
    assert lab.image_state("tiny")["state"] == "hub"
    lab.fake.image("tiny", "1.1.0", url="https://images.test/tiny-2.qcow2")
    lab.refresh()
    pv = lab.image_preview("tiny")
    assert pv["update"] == "1.1.0" and "+url: https://images.test/tiny-2.qcow2" in pv["diff"]
    assert "schedule" not in pv["diff"]
    assert lab.updates()["images"] == [{"id": "tiny", "name": "Tiny Linux", "installed": "1.0.0", "latest": "1.1.0",
                                        "state": "hub"}]
    res = lab.update_image("tiny")
    img = lab.store.get_image("tiny")
    assert res["state"] == "hub" and img.url.endswith("tiny-2.qcow2") and (img.schedule, img.storage) == (
        "0 4 * * 0", "tank")

    # changed here: the mode decides
    lab.store.save_image(img.model_copy(update={"packages": ["qemu-guest-agent", "htop"]}))
    assert lab.image_state("tiny")["state"] == "modified"
    lab.fake.image("tiny", "1.2.0", url="https://images.test/tiny-3.qcow2")
    lab.refresh()
    with pytest.raises(HubError, match="mode"):
        lab.update_image("tiny")
    res = lab.update_image("tiny", mode="keep")
    assert res["state"] == "modified" and lab.store.get_image("tiny").url.endswith("tiny-2.qcow2")
    assert lab.updates()["images"] == []
    lab.fake.image("tiny", "1.3.0", url="https://images.test/tiny-4.qcow2")
    lab.refresh()
    res = lab.update_image("tiny", mode="replace")
    img = lab.store.get_image("tiny")
    assert res["state"] == "hub" and img.url.endswith("tiny-4.qcow2") and img.packages == ["qemu-guest-agent"]
    # an image written here
    lab.store.save_image(Image(id="mine", name="Mine", url="https://x.test/i.img"))
    assert lab.image_state("mine") == {"version": None, "state": "own"}
    with pytest.raises(HubError, match="written here"):
        lab.update_image("mine")
    lab.fake.image("tiny", "2.0.0", min_proxer="99.0.0")
    lab.refresh()
    assert lab.catalog()["images"][0]["update"] is None and lab.catalog()["images"][0]["compatible"] is False


def test_install_a_set(lab):
    sets = lab.catalog()["sets"]
    assert sets == [{"id": "starter", "name": "Starter", "description": "The two greeting modules and the tiny image.",
                     "modules": ["hello-web", "hello"], "images": ["tiny"],
                     "missing": ["hello-web", "hello", "tiny"]}]
    lab.install("hello")
    before = commits(lab.store)
    res = lab.install_set("starter")  # what is there is skipped; images only when asked for
    assert res["installed"] == [{"id": "hello-web", "version": "1.0.0"}] and res["images"] == []
    assert commits(lab.store) == before + 1 and lab.catalog()["sets"][0]["missing"] == ["tiny"]
    res = lab.install_set("starter", images=True)
    assert res["installed"] == [] and res["images"] == ["tiny"] and lab.catalog()["sets"][0]["missing"] == []
    assert lab.install_set("starter", images=True) == {"installed": [], "images": [], "baseline": [], "commit": ""}
    with pytest.raises(HubError) as e:
        lab.install_set("nope")
    assert e.value.status == 404


def test_set_into_the_baseline_and_default_image(lab):
    from proxer.models import Baseline, ModuleSelection

    store = lab.store
    store.save_baseline(Baseline(enabled=True, modules=[ModuleSelection(id="hello", inputs={"greeting": "moin"})]))
    store.commit("baseline")
    before = commits(store)
    res = lab.install_set("starter", baseline=True)
    assert res["baseline"] == ["hello-web"] and commits(store) == before + 1
    base = store.load_baseline()
    assert [(m.id, m.inputs) for m in base.modules] == [("hello", {"greeting": "moin"}), ("hello-web", {})]
    assert lab.install_set("starter", baseline=True)["baseline"] == [] and len(store.load_baseline().modules) == 2
    # no baseline.yaml: it is written, switched on
    (store.root / "baseline.yaml").unlink()
    assert lab.install_set("starter", baseline=True)["baseline"] == ["hello-web", "hello"]
    assert store.load_baseline().enabled and [m.id for m in store.load_baseline().modules] == ["hello-web", "hello"]

    # the default image: only when the settings name none (or one that is not there)
    st = store.load_settings()
    assert st.default_image == "ubuntu-24.04" and store.get_image("ubuntu-24.04")
    before = commits(store)
    res = lab.add_image("tiny", default=True)
    assert res["default"] is False and store.load_settings().default_image == "ubuntu-24.04"
    store.delete_image("tiny")
    st.default_image = ""
    store.save_settings(st)
    assert lab.add_image("tiny")["default"] is False and store.load_settings().default_image == ""
    store.delete_image("tiny")
    store.commit("gone")
    before = commits(store)
    res = lab.add_image("tiny", default=True)
    assert res["default"] is True and store.load_settings().default_image == "tiny" and commits(store) == before + 1
    info = lab.images_info()
    assert info["tiny"] == {"state": "hub", "version": "1.0.0", "source": URL, "update": None}
    assert info["ubuntu-24.04"] == {"state": "own", "version": None, "source": None, "update": None}
    # gone from the index: still a hub image, by the lock
    del lab.fake.index["images"]["tiny"]
    lab.fake.write()
    lab.refresh()
    assert lab.catalog()["images"] == [] and lab.images_info()["tiny"]["state"] == "hub"


def test_upload(lab):
    data = archive_of(lab.fake.work / "1.0.0" / "hello")
    before = commits(lab.store)
    res = lab.upload(data)
    assert res["installed"] == [{"id": "hello", "version": "1.0.0"}] and commits(lab.store) == before + 1
    entry = read_lock(lab.store.root)["modules"]["hello"]
    assert entry["source"] == "upload" and entry["sha256"] == tree_hash(lab.store.modules_dir / "hello")
    assert lab.module_state("hello")["state"] == "hub"
    with pytest.raises(HubError, match="already") as e:
        lab.upload(data)
    assert e.value.status == 409
    (lab.store.modules_dir / "hello" / "README.md").write_text("mine\n")
    assert lab.upload(data, replace=True)["installed"] and lab.module_state("hello")["state"] == "hub"
    with pytest.raises(HubError) as e:
        lab.upload(tar_gz(BAD_ARCHIVES["symlink out"]))
    assert e.value.status == 422
    # an uploaded module gets the hub's updates like any other
    lab.fake.publish("hello", "1.1.0")
    lab.refresh()
    assert lab.updates()["modules"][0]["latest"] == "1.1.0"
    assert read_lock(lab.store.root)["modules"]["hello"]["source"] == "upload"
    lab.update("hello")
    assert read_lock(lab.store.root)["modules"]["hello"]["source"] == URL


# --- the functions the migration uses ------------------------------------------------------------------
def test_snapshot_functions_for_the_migration(tmp_path):
    ws = tmp_path / "ws"
    entry = copy_snapshot_module(ws, "docker")
    assert entry["source"] == "bundled" and entry["sha256"] == tree_hash(ws / "modules" / "docker")
    assert entry == snapshot_module_entry("docker")
    assert entry["version"] == snapshot_index()["modules"]["docker"]["latest"]
    assert not (ws / "hub.lock.yaml").exists() and not list((ws / "modules").glob(".hub-*"))
    with pytest.raises(HubError, match="exists"):
        copy_snapshot_module(ws, "docker")
    (ws / "modules" / "docker" / "module.yaml").write_text("changed")
    assert copy_snapshot_module(ws, "docker", overwrite=True) == entry
    with pytest.raises(HubError) as e:
        copy_snapshot_module(ws, "no-such-module")
    assert e.value.status == 404 and snapshot_module_entry("no-such-module") is None
    img = snapshot_image_entry("ubuntu-24.04")
    assert img["source"] == "bundled" and img["sha256"] == definition_hash(
        snapshot_index()["images"]["ubuntu-24.04"]["image"])
    assert snapshot_image_entry("nope") is None
    write_lock(ws, {"modules": {"docker": entry}, "images": {"ubuntu-24.04": img}})
    assert read_lock(ws) == {"modules": {"docker": entry}, "images": {"ubuntu-24.04": img}, "app_sets": {}}


def test_every_snapshot_module_unpacks_and_loads(tmp_path):
    for mid in snapshot_index()["modules"]:
        copy_snapshot_module(tmp_path, mid)
    from proxer.engine.modules import load_module

    for d in sorted((tmp_path / "modules").iterdir()):
        assert load_module(d, "workspace").errors == [], d.name


# --- the API -----------------------------------------------------------------------------------------
@pytest.fixture
def api(env, tmp_path):  # noqa: F811
    c = env
    fake = FakeHub(tmp_path / "site")
    for mid in ("hello", "hello-web", "from-the-future"):
        fake.publish(mid)
    c.main.hub.fetch = fake.fetch
    s = c.get("/api/settings").json()
    assert s["hub"] == {"sources": [HUB_INDEX], "refresh_hours": 24}
    assert c.put("/api/settings", json={**s, "hub": {"sources": [URL], "refresh_hours": 12}}).status_code == 200
    cat = c.post("/api/hub/refresh").json()
    assert cat["sources"][0]["ok"] and len(cat["modules"]) == 3
    c.fake = fake
    return c


def test_api_catalog_install_update_remove(api):
    c = api
    cat = c.get("/api/hub").json()
    assert set(cat) == {"sources", "modules", "images", "sets", "app_sets", "updates"} and cat["updates"] == 0
    hello = next(m for m in cat["modules"] if m["id"] == "hello")
    assert set(hello) == {"id", "name", "description", "category", "icon", "homepage", "os", "requires", "conflicts",
                          "latest", "versions", "min_proxer", "compatible", "source", "installed", "update",
                          "helper_for", "helper"}
    assert set(cat["images"][0]) == {"id", "name", "description", "os", "version", "min_proxer", "compatible",
                                     "source", "image", "installed", "update"}
    pv = c.get("/api/hub/modules/hello-web").json()
    assert set(pv) == {"id", "version", "source", "module", "commands", "files", "requires_missing", "installed"}
    assert c.get("/api/hub/modules/nope").status_code == 404

    r = c.post("/api/hub/modules/hello-web/install", json={"with_requires": False})
    assert r.status_code == 409 and r.json()["requires_missing"] == ["hello"]
    r = c.post("/api/hub/modules/hello-web/install")
    assert r.status_code == 200 and [i["id"] for i in r.json()["installed"]] == ["hello", "hello-web"]
    assert r.json()["commit"] and c.get("/api/history").json()[0]["hash"] == r.json()["commit"]
    assert c.get("/api/history").json()[0]["author"] == "user-admin"
    assert c.post("/api/hub/modules/hello/install", json={}).status_code == 409
    assert c.post("/api/hub/modules/from-the-future/install").status_code == 409

    # GET /api/modules gains the hub field; modules inside Proxer are not from a hub
    mods = {m["id"]: m for m in c.get("/api/modules").json()}
    assert mods["hello"]["helper_for"] == [] and mods["mariadb"]["helper"] == "mysql-database"
    assert mods["hello"]["hub"] == {"state": "hub", "version": "1.0.0", "source": URL, "update": None}
    assert mods["docker"]["hub"] == {"state": "own", "version": None, "source": None, "update": None}
    assert c.get("/api/modules/hello").json()["hub"]["state"] == "hub"

    # the editor changes the module: modified; the hub has a newer version: the badge number
    cur = c.get("/api/modules/hello").json()
    r = c.put("/api/modules/hello", json={"yaml": cur["yaml"], "templates": {"hello.txt.j2": "Mine.\n"}})
    assert r.status_code == 200, r.text
    c.fake.publish("hello", "1.1.0")
    c.post("/api/hub/refresh")
    ups = c.get("/api/hub/updates").json()
    assert ups["checked_at"] and ups["modules"] == [{"id": "hello", "name": "Hello", "installed": "1.0.0",
                                                     "latest": "1.1.0", "state": "modified"}]
    assert len([m for m in c.get("/api/modules").json() if m["hub"]["update"]]) == len(ups["modules"]) == 1
    r = c.post("/api/hub/modules/hello/update", json={})
    assert r.status_code == 409 and "mode" in r.json()["detail"]
    assert c.post("/api/hub/modules/hello/update", json={"mode": "nonsense"}).status_code == 422
    r = c.post("/api/hub/modules/hello/update", json={"mode": "replace"})
    assert r.status_code == 200 and (r.json()["version"], r.json()["state"]) == ("1.1.0", "hub")
    assert c.post("/api/hub/modules/no-such/update").status_code == 404  # not in the workspace
    assert c.post("/api/hub/modules/docker/update").status_code == 409  # written here, not from a hub

    # remove: refused while used, then one commit; DELETE /api/modules drops the lock entry too
    assert c.put("/api/vms/web01", json={"name": "web01", "modules": [{"id": "hello"}]}).status_code == 200
    r = c.delete("/api/hub/modules/hello")
    assert r.status_code == 409 and r.json()["used_by"] == ["vm:web01"] and "web01" in r.json()["detail"]
    assert c.delete("/api/vms/web01").status_code == 200
    r = c.delete("/api/hub/modules/hello")
    assert r.status_code == 200 and r.json()["removed"] == "hello" and r.json()["commit"]
    assert c.delete("/api/modules/hello-web").status_code == 200
    assert yaml.safe_load((c.ws / "hub.lock.yaml").read_text()) == {"modules": {}, "images": {}}
    assert subprocess.run(["git", "status", "--porcelain"], cwd=c.ws, capture_output=True, text=True).stdout == ""


def test_api_images_sets_and_upload(api):
    c = api
    cat = c.get("/api/images/catalog").json()
    assert [(i["id"], i["version"], i["source"], i["added"]) for i in cat] == [("tiny", "1.0.0", URL, False)]
    assert cat[0]["url"] == "https://images.test/tiny.qcow2" and cat[0]["packages"] == ["qemu-guest-agent"]
    assert c.get("/api/hub/images/tiny").json() == {
        "id": "tiny", "version": "1.0.0", "image": c.get("/api/hub").json()["images"][0]["image"],
        "installed": None, "update": None, "diff": ""}
    r = c.post("/api/hub/images/tiny/add")
    assert r.status_code == 200 and set(r.json()) == {"id", "version", "default", "commit"}
    assert c.post("/api/hub/images/tiny/add", json={"default": True}).status_code == 409
    imgs = {i["id"]: i["hub"] for i in c.get("/api/images").json()["images"]}
    assert imgs["tiny"] == {"state": "hub", "version": "1.0.0", "source": URL, "update": None}
    assert imgs["ubuntu-24.04"]["state"] == "own"
    assert c.get("/api/images/catalog").json()[0]["added"] is True
    assert "tiny" in {i["id"] for i in c.get("/api/images").json()["images"]}
    c.fake.image("tiny", "1.1.0", url="https://images.test/tiny-2.qcow2")
    c.post("/api/hub/refresh")
    assert c.get("/api/hub").json()["updates"] == 1
    r = c.post("/api/hub/images/tiny/update")
    assert r.status_code == 200 and r.json()["state"] == "hub" and r.json()["version"] == "1.1.0"
    assert c.delete("/api/images/tiny").status_code == 200
    assert "tiny" not in yaml.safe_load((c.ws / "hub.lock.yaml").read_text())["images"]

    r = c.post("/api/hub/sets/starter/install", json={"images": True, "baseline": True})
    assert r.status_code == 200 and [i["id"] for i in r.json()["installed"]] == ["hello", "hello-web"]
    assert r.json()["baseline"] == ["hello-web", "hello"]
    assert {"hello", "hello-web"} <= {m["id"] for m in c.get("/api/baseline").json()["baseline"]["modules"]}
    assert c.get("/api/history").json()[0]["hash"] == r.json()["commit"]
    assert subprocess.run(["git", "status", "--porcelain"], cwd=c.ws, capture_output=True, text=True).stdout == ""
    assert r.json()["images"] == ["tiny"] and c.post("/api/hub/sets/nope/install").status_code == 404

    data = archive_of(c.fake.work / "1.0.0" / "hello")
    r = c.post("/api/hub/upload", files={"file": ("hello-1.0.0.tar.gz", data, "application/gzip")})
    assert r.status_code == 409
    r = c.post("/api/hub/upload?replace=true", files={"file": ("hello-1.0.0.tar.gz", data, "application/gzip")})
    assert r.status_code == 200 and r.json()["installed"] == [{"id": "hello", "version": "1.0.0"}]
    assert yaml.safe_load((c.ws / "hub.lock.yaml").read_text())["modules"]["hello"]["source"] == "upload"
    r = c.post("/api/hub/upload", files={"other": ("x", data, "application/gzip")})
    assert r.status_code == 422
    bad = tar_gz(BAD_ARCHIVES["parent path"])
    assert c.post("/api/hub/upload", files={"file": ("evil.tar.gz", bad, "application/gzip")}).status_code == 422
    assert c.post("/api/hub/upload", content=b"x" * (7 * 2**20)).status_code == 413


def test_api_rights(api):
    c = api
    ro = token(c, "reader", "read")
    rw = token(c, "writer", "write")
    with TestClient(c.main.app) as anon:
        assert anon.get("/api/hub").status_code == 401
        assert anon.get("/api/hub", headers=ro).status_code == 200
        assert anon.get("/api/hub/updates", headers=ro).status_code == 200
        assert anon.get("/api/hub/modules/hello", headers=ro).status_code == 200
        assert anon.post("/api/hub/refresh", headers=ro).status_code == 200  # changes nothing in the workspace
        for method, path in (("POST", "/api/hub/modules/hello/install"), ("POST", "/api/hub/modules/hello/update"),
                             ("DELETE", "/api/hub/modules/hello"), ("POST", "/api/hub/sets/starter/install"),
                             ("POST", "/api/hub/images/tiny/add"), ("POST", "/api/hub/images/tiny/update"),
                             ("POST", "/api/hub/upload")):
            assert anon.request(method, path, headers=ro).status_code == 403, path
        assert anon.post("/api/hub/modules/hello/install", headers=rw).status_code == 200
        # the sources are a setting: admins only
        s = c.get("/api/settings").json()
        assert anon.put("/api/settings", headers=rw, json=s).status_code == 403
    # a settings form from before the hub does not reset the sources
    s.pop("hub")
    assert c.put("/api/settings", json=s).status_code == 200
    assert c.get("/api/settings").json()["hub"] == {"sources": [URL], "refresh_hours": 12}
    assert c.put("/api/settings", json={**s, "hub": {"sources": ["ftp://x"]}}).status_code == 422


# --- search ---------------------------------------------------------------------------------------------
@pytest.fixture
def full(lab):
    """The test hub with all four kinds, and a second category."""
    lab.fake.publish_app_set("notes")
    lab.fake.publish("from-the-future", description="Needs a Proxer that does not exist yet. Made for Tiny Linux.")
    lab.fake.publish("hello-web", "1.1.0", category="Web", description="A page that greets. Needs the module hello.")
    lab.refresh()
    return lab


def ids(found: dict) -> list[str]:
    return [f"{h['kind']}/{h['id']}" for h in found["hits"]]


def test_search_without_anything_lists_the_hub_in_short(full):
    found = full.search()
    assert ids(found) == ["modules/from-the-future", "modules/hello", "modules/hello-web", "images/tiny",
                          "sets/starter", "app_sets/notes"]
    assert (found["total"], found["offset"]) == (6, 0)
    assert found["kinds"] == {"modules": 3, "images": 1, "sets": 1, "app_sets": 1}
    assert found["categories"] == [{"category": "Documents", "count": 1}, {"category": "Test", "count": 2},
                                   {"category": "Web", "count": 1}]
    keys = {"id", "kind", "name", "description", "category", "latest", "installed", "update", "compatible", "requires"}
    assert all(set(h) - {"images", "missing", "helper_for"} == keys for h in found["hits"])
    by = {h["id"]: h for h in found["hits"]}
    assert by["hello-web"] == {
        "id": "hello-web", "kind": "modules", "name": "Hello web", "category": "Web", "latest": "1.1.0",
        "description": "A page that greets. Needs the module hello.", "installed": None, "update": None,
        "compatible": True, "requires": ["hello"]}
    assert by["from-the-future"]["compatible"] is False
    assert (by["tiny"]["latest"], by["tiny"]["category"], by["tiny"]["requires"]) == ("1.0.0", "", [])
    assert by["starter"]["requires"] == ["hello-web", "hello"] and by["starter"]["images"] == ["tiny"]
    assert by["starter"]["missing"] == ["hello-web", "hello", "tiny"] and by["starter"]["installed"] is None
    assert by["starter"]["compatible"] is True
    assert (by["notes"]["category"], by["notes"]["latest"], by["notes"]["installed"]) == ("Documents", "1.0.0", None)


def test_search_of_the_real_hub_is_a_fraction_of_the_catalog(tmp_path):
    """With the bundled snapshot: a question costs an agent a twentieth of the catalog, a page of it a third."""
    store = Store(tmp_path / "ws")
    store.vault.key_file = tmp_path / "vault.key"
    store.init()

    def down(url, limit):
        raise OSError("no network in a test")

    hub = Hub(store, fetch=down)
    whole = len(json.dumps(hub.catalog()))
    found = hub.search("postgres")
    assert [h["id"] for h in found["hits"]][:3] == ["postgres-exporter", "postgresql", "postgresql-database"]
    assert len(json.dumps(found)) < whole / 15
    page = hub.search()
    assert len(page["hits"]) == 25 and page["total"] > 50 and len(json.dumps(page)) < whole / 3
    assert {"Databases", "Monitoring", "System"} <= {c["category"] for c in page["categories"]}
    assert ids(hub.search(category="media")) == ["app_sets/immich"]


def test_search_words_all_have_to_match_whatever_their_case(full):
    assert ids(full.search("hello")) == ["modules/hello", "modules/hello-web"]  # the id itself comes first
    assert ids(full.search("HELLO  Web")) == ["modules/hello-web"]
    assert ids(full.search("greets module")) == ["modules/hello-web"]  # words of the description, in any order
    assert ids(full.search("greeting")) == ["modules/hello", "sets/starter"]  # only in the descriptions: by kind
    # what has the words in its name comes before what only mentions them
    assert ids(full.search("tiny linux")) == ["images/tiny", "modules/from-the-future"]
    assert ids(full.search("documents")) == ["app_sets/notes"]  # the category counts too
    assert ids(full.search("web")) == ["modules/hello-web"]
    nothing = full.search("hello nothing-like-this")
    assert nothing == {"total": 0, "offset": 0, "hits": [], "kinds": {}, "categories": []}


def test_search_filters(full):
    assert ids(full.search(kind="images")) == ["images/tiny"]
    assert ids(full.search("hello", kind="sets")) == []
    assert ids(full.search(category="test")) == ["modules/from-the-future", "modules/hello"]
    assert ids(full.search(category=" Test ")) == ["modules/from-the-future", "modules/hello"]
    assert full.search(category=" ")["total"] == 6  # nothing to filter by
    # the other categories stay in view, so the caller can go on from here
    assert [c["category"] for c in full.search(category="Web")["categories"]] == ["Documents", "Test", "Web"]
    assert full.search(category="Web")["kinds"] == {"modules": 1}
    assert full.search(installed=True)["hits"] == []
    full.install("hello-web")  # brings hello
    full.add_image("tiny")
    full.install_app_set("notes")
    assert ids(full.search(installed=True)) == ["modules/hello", "modules/hello-web", "images/tiny", "sets/starter",
                                                "app_sets/notes"]
    assert ids(full.search(installed=False)) == ["modules/from-the-future"]
    by = {h["id"]: h for h in full.search(installed=True)["hits"]}
    assert by["hello"]["installed"] == {"version": "1.0.0", "state": "hub"} and by["starter"]["missing"] == []
    assert by["notes"]["installed"] == {"version": "1.0.0", "state": "hub"}
    full.fake.publish("hello", "1.1.0")
    full.refresh()
    assert [(h["id"], h["update"]) for h in full.search("hello", installed=True)["hits"]] == [
        ("hello", "1.1.0"), ("hello-web", None)]


def test_search_takes_what_an_index_of_ones_own_may_hold(full):
    """A number as a name, blanks around a category, a set with a module this Proxer cannot run."""
    full.fake.publish("hello", "1.0.0", name=123, description=None, category=" Web ")
    full.fake.index["sets"]["later"] = {"name": "Later", "description": "For a newer Proxer.",
                                        "modules": ["hello", "from-the-future"], "images": []}
    full.fake.index["sets"]["gone"] = {"name": "Gone", "description": "Names a module nobody has.",
                                       "modules": ["nowhere"], "images": []}
    full.fake.write()
    full.refresh()
    found = full.search()
    by = {h["id"]: h for h in found["hits"]}
    assert (by["hello"]["name"], by["hello"]["description"], by["hello"]["category"]) == ("123", "", "Web")
    assert ids(full.search("123")) == ["modules/hello"]
    # a category the answer names can be asked for as it stands
    assert {"category": "Web", "count": 2} in found["categories"]
    assert ids(full.search(category="Web")) == ["modules/hello", "modules/hello-web"]
    assert (by["later"]["compatible"], by["gone"]["compatible"], by["starter"]["compatible"]) == (False, False, True)


def test_search_limit_and_offset(full):
    first, rest = full.search(limit=2), full.search(limit=2, offset=4)
    assert ids(first) == ["modules/from-the-future", "modules/hello"] and first["total"] == 6
    assert ids(rest) == ["sets/starter", "app_sets/notes"] and (rest["total"], rest["offset"]) == (6, 4)
    assert first["kinds"] == rest["kinds"] == full.search()["kinds"]  # they count every match
    assert full.search(offset=10)["hits"] == []


def test_api_search(api):
    c = api
    c.fake.publish_app_set("notes")
    c.post("/api/hub/refresh")
    found = c.get("/api/hub/search").json()
    assert set(found) == {"total", "offset", "hits", "kinds", "categories"} and found["total"] == 6
    r = c.get("/api/hub/search", params={"q": "Hello WEB", "kind": "modules", "installed": "false", "limit": 5})
    assert r.status_code == 200 and [h["id"] for h in r.json()["hits"]] == ["hello-web"]
    assert c.get("/api/hub/search", params={"category": "documents"}).json()["hits"][0]["id"] == "notes"
    assert c.get("/api/hub/search", params={"category": "x" * 200}).json()["total"] == 0
    assert c.post("/api/hub/modules/hello/install").status_code == 200
    assert [h["id"] for h in c.get("/api/hub/search", params={"installed": "true"}).json()["hits"]] == ["hello"]
    for bad in ({"kind": "module"}, {"limit": 0}, {"limit": 101}, {"offset": -1}, {"installed": "maybe"},
                {"q": "x" * 201}, {"category": "x" * 201}):
        assert c.get("/api/hub/search", params=bad).status_code == 422, bad
    # reading: a read token is enough, no login is not; the search fetches nothing
    ro = token(c, "reader", "read")
    before = len(c.fake.fetched)
    with TestClient(c.main.app) as anon:
        assert anon.get("/api/hub/search").status_code == 401
        assert anon.get("/api/hub/search?q=hello", headers=ro).json()["total"] == 2
    assert len(c.fake.fetched) == before


def test_mcp_search(api):
    c = api
    ro = token(c, "reader", "read")
    found = call(c, ro, "hub_search", q="hello", kind="modules", installed=False, limit=1)
    assert not found["isError"]
    found = found["structuredContent"]
    assert [h["id"] for h in found["hits"]] == ["hello"] and found["total"] == 2
    assert call(c, ro, "hub_search")["structuredContent"]["categories"] == [{"category": "Test", "count": 3}]
    assert call(c, ro, "hub_search", offset=2)["structuredContent"]["hits"][0]["id"] == "hello-web"
    from test_mcp import rpc

    refused = rpc(c, ro, "tools/call", {"name": "hub_search", "arguments": {"kind": "nothing"}})
    assert "error" in refused or refused["result"]["isError"]
    tool = next(t for t in rpc(c, ro, "tools/list")["result"]["tools"] if t["name"] == "hub_search")
    assert tool["annotations"]["readOnlyHint"] and "hub_search" in next(
        t for t in rpc(c, ro, "tools/list")["result"]["tools"] if t["name"] == "hub_list")["description"]


def test_scheduler_refreshes_the_index(api):
    c = api
    assert any("refresh_if_due" in getattr(h, "__code__", None).co_names for h in c.main.scheduler.idle_hooks
               if getattr(h, "__code__", None))
    c.fake.fetched.clear()
    c.fake.publish("hello", "1.1.0")
    last = c.main.hub.checked_at()
    assert not c.main.hub.refresh_if_due(last + 60, wait=True)
    assert c.main.hub.refresh_if_due(last + 12 * 3600, wait=True) and c.fake.fetched == [URL]
    assert next(m for m in c.get("/api/hub").json()["modules"] if m["id"] == "hello")["latest"] == "1.1.0"


def test_cli(api, monkeypatch, capsys):
    from proxer import cli

    c = api
    monkeypatch.setenv("PROXER_TOKEN", c.post("/api/tokens", json={
        "name": "cli", "scope": "write", "approve_deletes": False}).json()["token"])
    monkeypatch.setattr(cli, "_http_client", lambda url, token: TestClient(
        c.main.app, headers={"Authorization": f"Bearer {token}"}))
    assert cli.main(["hub", "list"]) == 0
    out = capsys.readouterr().out
    assert f"# {URL} (cached)" in out and "module  hello " in out and "needs Proxer 99.0.0" in out
    assert "image   tiny" in out
    assert cli.main(["hub", "install"]) == 1
    assert cli.main(["hub", "install", "hello@1.0.0", "nope"]) == 1  # the first one is installed all the same
    out = capsys.readouterr()
    assert "installed: hello 1.0.0" in out.out and "404" in out.err
    assert cli.main(["hub", "install", "--set", "starter", "--images"]) == 0
    assert "installed: hello-web 1.0.0; images: tiny" in capsys.readouterr().out
    assert cli.main(["hub", "list", "--installed"]) == 0
    out = capsys.readouterr().out
    assert "hub 1.0.0" in out and "from-the-future" not in out
    assert cli.main(["hub", "update"]) == 0 and "up to date" in capsys.readouterr().out

    c.fake.publish("hello", "1.1.0")
    c.fake.image("tiny", "1.1.0")
    (c.ws / "modules" / "hello" / "README.md").write_text("mine\n")
    assert cli.main(["hub", "refresh"]) == 0 and "2 updates" in capsys.readouterr().out
    assert cli.main(["hub", "list", "--updates"]) == 0
    out = capsys.readouterr().out
    assert "update 1.1.0" in out and "modified 1.0.0" in out and "hello-web" not in out
    assert cli.main(["hub", "update"]) == 1  # hello was changed here: say what to do
    out = capsys.readouterr()
    assert "tiny: now at 1.1.0 (hub)" in out.out and "hello: 409" in out.err and "mode" in out.err
    assert cli.main(["hub", "update", "hello", "--keep"]) == 0
    assert "hello: now at 1.1.0 (modified)" in capsys.readouterr().out
    assert (c.ws / "modules" / "hello" / "README.md").read_text() == "mine\n"
    c.fake.publish("hello", "1.2.0")
    c.fake.image("tiny", "1.2.0")
    cli.main(["hub", "refresh"])
    assert cli.main(["hub", "update", "hello", "tiny", "--replace"]) == 0
    out = capsys.readouterr().out
    assert "hello: now at 1.2.0 (hub)" in out and "tiny: now at 1.2.0 (hub)" in out
    assert cli.main(["hub", "remove", "hello"]) == 0
    out = capsys.readouterr()  # hello-web needs it: said, not refused
    assert "removed: hello" in out.out and "warning: the module 'hello-web' needs 'hello'" in out.err
    assert cli.main(["hub", "remove", "hello"]) == 1


def test_mcp_tools(api):
    c = api
    h = token(c, "agent", "write")
    listed = call(c, h, "hub_list")["structuredContent"]
    assert {m["id"] for m in listed["modules"]} == {"hello", "hello-web", "from-the-future"}
    pv = call(c, h, "hub_preview", id="hello", version="1.0.0")["structuredContent"]
    assert pv["version"] == "1.0.0" and pv["commands"]
    res = call(c, h, "hub_install", id="hello-web")
    assert not res["isError"] and [i["id"] for i in res["structuredContent"]["installed"]] == ["hello", "hello-web"]
    assert call(c, h, "hub_install", id="hello")["isError"]
    c.fake.publish("hello", "1.1.0")
    c.post("/api/hub/refresh")
    res = call(c, h, "hub_update", id="hello")["structuredContent"]
    assert (res["version"], res["state"]) == ("1.1.0", "hub")
    assert call(c, h, "hub_remove", id="hello")["structuredContent"]["removed"] == "hello"
    ro = token(c, "reader", "read")
    from test_mcp import rpc

    names = {t["name"] for t in rpc(c, ro, "tools/list")["result"]["tools"]}
    assert {"hub_list", "hub_preview"} <= names and not {"hub_install", "hub_update", "hub_remove"} & names
    assert call(c, ro, "hub_install", id="hello-web")["isError"]


def test_a_module_the_hub_dropped_stays_in_the_snapshot_for_the_migration_only(tmp_path):
    fake, dest = FakeHub(tmp_path / "site"), tmp_path / "snapshot"
    fake.publish("hello")
    fake.publish("hello-web")
    assert sorted(hubmod.build_snapshot(dest, URL, fake.fetch)["modules"]) == ["hello", "hello-web"]
    entry = snapshot_module_entry("hello", snapshot=dest)
    rec = fake.index["modules"].pop("hello")
    fake.write()
    for _ in range(2):  # it stays with every further refresh
        hubmod.build_snapshot(dest, URL, fake.fetch)
        index = snapshot_index(dest)
        assert list(index["modules"]) == ["hello-web"] and list(index["retired"]) == ["hello"]
        assert snapshot_module_entry("hello", snapshot=dest) == entry
    assert copy_snapshot_module(tmp_path / "ws", "hello", snapshot=dest) == entry
    fake.index["modules"]["hello"] = rec  # back in the hub
    fake.write()
    hubmod.build_snapshot(dest, URL, fake.fetch)
    assert sorted(snapshot_index(dest)["modules"]) == ["hello", "hello-web"] and not snapshot_index(dest)["retired"]


def test_a_retired_module_is_not_in_the_catalog(tmp_path, lab):
    lab.fake.index["retired"] = {"hello": lab.fake.index["modules"].pop("hello")}
    lab.fake.write()
    lab.refresh()
    assert "hello" not in [m["id"] for m in lab.catalog()["modules"]]
    with pytest.raises(HubError) as e:
        lab.install("hello")
    assert e.value.status == 404
