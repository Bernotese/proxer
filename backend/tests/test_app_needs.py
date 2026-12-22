"""What an app uses of the things that are there: the look at a machine, the offers, a database on a server, storage."""
import pytest
import yaml
from pydantic import ValidationError
from test_api import env  # noqa: F401
from test_apps import _job
from test_module_copies import _app
from test_modules import LocalWithFacts

from proxer.engine import offers, survey
from proxer.engine.appsets import AppSet, DatabaseNeed
from proxer.engine.ssh import Result
from proxer.models import VM, App, DatabaseChoice

SEEN = """\
@@system
cpus 4
MemTotal: 8388608
MemAvailable: 4194304
@@df
/dev/sda1 ext4 53687091200 0 32212254720 40% /
/dev/sdb1 xfs 107374182400 0 96636764160 10% /data
tmpfs tmpfs 1000 0 1000 0% /run
/dev/sda15 vfat 1000 0 1000 0% /boot/efi
@@nfs
nas:/mnt/tank/media /mnt/media
@@db postgresql host 5432
version 17.2 (Debian 17.2-1)
listen localhost
databases 3
extension pg_trgm
extension vector
@@docker
version 29.1
package installed
free 32212254720
@@containers
"/shared-pg" "postgres:16" "shared" {"5432/tcp":[{"HostIp":"0.0.0.0","HostPort":"5433"}]}
"/one-database-1" "postgres:17" "one" {"5432/tcp":[{"HostIp":"","HostPort":"5434"}]}
"/quiet" "mariadb:11" null {"3306/tcp":null}
"/inner" "mysql:8.4" null {"3306/tcp":[{"HostIp":"127.0.0.1","HostPort":"3307"}]}
not json
@@db postgresql shared-pg 5432
version 16.4
listen *
databases 1
@@db postgresql one-database-1 5432
version 17.0
@@db mysql quiet 3306
version 11.8.2-MariaDB-ubu2404
port 3306
@@db mysql inner 3306
version 8.4.3
@@db postgresql unknown;rm 5432
version 9
"""


class Fake:
    host = "web"

    def __init__(self, out=SEEN, rc=0, err=""):
        self.res = Result(rc, out, err)

    def run(self, script, timeout=900):
        return self.res


def test_survey():
    got = survey.survey(Fake())
    assert (got["error"], got["cpus"], got["memory_mb"], got["memory_free_mb"]) == (None, 4, 8192, 4096)
    assert got["docker"] == {"version": "29.1", "official": True, "free_gb": 30.0, "containers": 4}
    assert [(s["mount"], s["kind"], s["free_gb"]) for s in got["storage"]] == [
        ("/", "disk", 30.0), ("/data", "disk", 90.0), ("/mnt/media", "share", None)]
    assert [(d["engine"], d["version"], d["container"], d["port"], d["reach"]) for d in got["databases"]] == [
        ("postgresql", "17.2", None, 5432, "local"), ("postgresql", "16.4", "shared-pg", 5433, "network"),
        ("postgresql", "17.0", "one-database-1", 5434, "network"), ("mariadb", "11.8.2", "quiet", None, "closed"),
        ("mysql", "8.4.3", "inner", 3307, "local")]
    assert got["databases"][0]["extensions"] == ["pg_trgm", "vector"]
    assert "Permission denied" in survey.survey(Fake("", 255, "x\nPermission denied\n"))["error"]
    # variables of a container: only their names are printed, never a value
    assert "Config.Env}}{{println (index (split" in survey.SCRIPT and "json .Config.Env" not in survey.SCRIPT


def test_what_fits():
    n = DatabaseNeed(engine="postgresql", options=["existing"], min_version=14, max_version="17", extensions=["vector"])
    assert n.min_version == {"postgresql": "14"} and n.choice() is None
    assert n.misfit("postgresql", "17.9", ["vector"]) == "" and "up to 17" in n.misfit("postgresql", "18.0")
    assert "14 or newer" in n.misfit("postgresql", "13.9") and "extension vector" in n.misfit("postgresql", "16", [])
    assert "works with postgresql" in n.misfit("mysql", "8.4")
    for bad in ({"use": "existing"}, {"use": "bundled", "machine": "a"}, {"use": "new", "container": "x"},
                {"use": "existing", "machine": "a", "container": "$(id)"}):
        with pytest.raises(ValidationError):
            DatabaseChoice(**bad)
    with pytest.raises(ValidationError):
        DatabaseNeed(engine="postgresql", options=["existing"], default="new")
    with pytest.raises(ValidationError, match="several engines"):
        DatabaseNeed(engine=["postgresql", "mariadb"], options=["new"], min_version=14)


def test_storage_offers():
    shares = offers.nas_shares({"nas": {"nas": {"items": [
        {"kind": "nfs", "key": "/mnt/a", "path": "/mnt/a", "status": "ok", "clients": ["10.0.0.0/24"], "enabled": True},
        {"kind": "nfs", "key": "/mnt/b", "path": "/mnt/b", "status": "foreign", "clients": ["10.9.0.1"]},
        {"kind": "nfs", "key": "/mnt/c", "path": "/mnt/c", "status": "ok", "clients": [], "readonly": True},
        {"kind": "nfs", "key": "/mnt/d", "path": "/mnt/d", "status": "create", "clients": []},
        {"kind": "smb", "key": "x", "status": "ok"}]}}, "dns": {}})
    got = {o["value"]: o for o in offers.storage("web", "10.0.0.5", {"web": survey.survey(Fake())}, shares)}
    assert list(got) == ["", "/data", "/mnt/media", "nas:nas:/mnt/a", "nas:nas:/mnt/b", "nas:nas:/mnt/c"]
    assert [o["ok"] for o in got.values()] == [True, True, True, True, False, False]
    assert "not open to web" in got["nas:nas:/mnt/b"]["notes"][0] and "read-only" in got["nas:nas:/mnt/c"]["notes"][0]


# --- through the API -----------------------------------------------------------------------------------
SET = """\
id: notes
name: Notes
version: 1.0.0
machine: {cores: 2, memory_mb: 2048, root_gb: 10}
ask:
  files: {type: storage, label: Files}
needs:
  database: {engine: [postgresql, mariadb], options: [bundled, existing, new], default: bundled,
             min_version: {postgresql: 15}}
modules:
  - id: app
    inputs:
      text: "{{ needs.database.use }}:{{ needs.database.host }}:{{ needs.database.port }}:{{ values.files }}"
      password: "{{ needs.database.password }}"
"""


@pytest.fixture
def c(env, tmp_path):  # noqa: F811
    c, main = env, env.main
    c.dir = tmp_path / "machine"
    c.dir.mkdir()
    c.seen = {"web": SEEN, "db": SEEN.split("@@docker")[0]}

    class Guest(LocalWithFacts):
        def __init__(self, name):
            super().__init__()
            self.name = name

        def run(self, script, timeout=900):
            if script == survey.SCRIPT:
                return Result(0, c.seen[self.name], "")
            c.order.append(self.name)
            return super().run(script, timeout)

    c.order = []
    main.engine.connect = lambda vm, host: Guest(vm.name)
    main.engine.health_sleep = lambda s: None
    main.engine._client_or_none = lambda: None
    spec = _app(tmp_path)
    spec["inputs"]["text"]["pattern"] = "[^ ]*"
    # stands in for the module of the hub: same id and inputs
    db = {"id": "postgresql-database", "name": "DB", "instances": "name", "order": 45,
          "inputs": {"name": {}, "password": {"type": "secret"}, "client": {}, "container": {}, "port": {"type": "int"},
                     "extensions": {"type": "list"}, "min_version": {}},
          "steps": [{"command": {"cmd": f"echo {{{{ inputs.client }}}} {{{{ inputs.password }}}} > {c.dir}/db",
                                 "creates": f"{c.dir}/db"}}],
          "remove": [{"command": {"cmd": f"rm {c.dir}/db", "onlyif": f"test -e {c.dir}/db"}}]}
    server = {"id": "postgresql", "name": "PostgreSQL", "inputs": {"db_name": {"default": "app"}},
              "steps": [{"command": {"cmd": f"echo '{{{{ inputs.db_name }}}}' > {c.dir}/server",
                                     "creates": f"{c.dir}/server"}}]}
    nfs = {"id": "nfs", "name": "NFS", "instances": "name", "inputs": {"name": {}, "mounts": {"type": "text"}},
           "steps": [{"command": {"cmd": "true", "creates": "/"}}]}
    for m in (spec, db, server, nfs):
        assert c.put(f"/api/modules/{m['id']}", json={"spec": m}).status_code == 200
    for i, name in enumerate(("web", "db")):
        vm = {"name": name, "vmid": 120 + i, "baseline": False, "networks": [
            {"bridge": "vmbr0", "mode": "static", "address": f"10.0.0.{5 + i}/24", "gateway": "10.0.0.1"}]}
        assert c.post("/api/vms", json=vm).status_code == 201
    r = c.put("/api/app-sets/notes", json={"yaml": SET})
    assert r.status_code == 200, r.text
    return c


def _put(c, app_id="one", **over):
    return c.post("/api/apps", json={"app": {"id": app_id, "set": "notes", "machine": "web", **over}})


def test_a_machine_of_the_size_the_set_names_fits():
    aset = AppSet(id="docs", name="Docs", version="1.0.0", modules=[{"id": "docker"}],
                  machine={"cores": 2, "memory_mb": 4096, "root_gb": 32})

    def place(free_gb, memory):
        seen = {"asked": 1, "docker": {"version": "29", "official": True, "free_gb": free_gb},
                "storage": [], "memory_free_mb": memory}
        return offers.places(aset, [VM(name="web", image="x")], {"web": seen})[0]

    assert place(27.4, 3500)["fits"]  # what a new VM of 32 GB and 4 GB of memory has left
    assert not place(20, 3500)["fits"] and not place(27.4, 1000)["fits"]


def test_survey_and_offers(c):
    assert c.get("/api/survey").json() == {"machines": {}}
    nothing = c.post("/api/apps/offers", json={"set": "notes"}).json()
    assert nothing["machine"] == "" and "has not looked" in nothing["machines"][0]["notes"][0]
    assert set(c.post("/api/survey", json={}).json()["machines"]) == {"web", "db"}
    assert c.post("/api/survey", json={"machines": ["nope"]}).status_code == 404
    got = c.post("/api/apps/offers", json={"set": "notes", "machine": "web"}).json()
    assert got["new_machine"]["root_gb"] == 10 and [m["machine"] for m in got["machines"]] == ["db", "web"]
    rows = [(o["choice"]["use"], o["choice"].get("machine"), o["choice"].get("container"), o["ok"])
            for o in got["needs"]["database"]]
    assert rows[0] == ("bundled", None, None, True)
    assert ("existing", "web", None, True) in rows and ("existing", "web", "shared-pg", True) in rows
    assert ("existing", "db", None, True) in rows and ("existing", "web", "quiet", False) in rows
    assert ("new", "db", None, True) in rows  # MariaDB: PostgreSQL is there already
    assert [o["value"] for o in got["storage"]["files"]] == ["", "/data", "/mnt/media"]
    # a machine that cannot be asked keeps what was known
    c.main.engine.connect = lambda vm, host: Fake("", 255, "no route")
    assert c.post("/api/survey", json={"machines": ["db"]}).json()["machines"]["db"]["error"] == "no route"
    assert c.get("/api/survey").json()["machines"]["db"]["databases"]


def test_database_on_another_machine(c):
    db = {"use": "existing", "machine": "db"}
    r = _put(c, needs={"database": db})
    assert r.status_code == 422 and "found no such server on db" in r.text
    c.post("/api/survey", json={})
    p = c.post("/api/apps/preview", json={"id": "one", "set": "notes", "machine": "web", "needs": {
        "database": db}}).json()
    assert p["ok"] and p["app"]["needs"]["database"] == db | {"engine": "postgresql", "port": 5432}
    assert [(m["module"], m["machine"]) for m in p["modules"]] == [
        ("postgresql-database@one", "db"), ("app@one", "web")]
    assert any("listen on the network" in w for w in p["warnings"])
    assert p["secrets"] == [{"name": "inputs/_app.one/database_password", "generate": True, "exists": False}]
    assert _put(c, needs={"database": db}).status_code == 201
    j = _job(c, "app-install", "one")
    assert j["status"] == "succeeded" and j["machines"] == ["web", "db"], j["log"]
    assert list(dict.fromkeys(c.order)) == ["db", "web"]  # the database first
    client, password = (c.dir / "db").read_text().split()
    assert client == "10.0.0.5" and len(password) == 32
    assert (c.dir / "one").read_text() == "existing:10.0.0.6:5432:/opt/stacks/one/files\n"
    assert [i["module"] for i in c.get("/api/apps").json()["apps"][0]["checks"]] == ["app@one"]
    # the module shows up on the machine of the server and belongs to the app there
    assert {"id": "postgresql-database@one", "source": "app:one"} in c.get("/api/vms/db").json()["modules_effective"]
    assert {"kind": "app", "id": "one", "how": ["its database"], "missing": False} in \
        c.get("/api/usage/machine/db").json()["used_by"]
    # its place is fixed; left out it stays
    app = {"id": "one", "set": "notes", "machine": "web"}
    r = c.put("/api/apps/one", json={"app": app | {"needs": {"database": {"use": "bundled"}}}})
    assert r.status_code == 422 and "does not move it" in r.text
    assert c.put("/api/apps/one", json={"app": app}).json()["app"]["needs"]["database"]["machine"] == "db"
    c.order.clear()
    assert _job(c, "app-remove", "one")["status"] == "succeeded" and not (c.dir / "db").exists()
    assert list(dict.fromkeys(c.order)) == ["web", "db"]


def test_new_server_and_same_machine(c):
    r = _put(c, needs={"database": {"use": "new"}})
    assert r.status_code == 201 and r.json()["added"] == ["postgresql"], r.text
    assert c.get("/api/vms/web").json()["vm"]["modules"] == [
        {"id": "postgresql", "instance": None, "inputs": {"db_name": ""}}]
    assert _job(c, "app-install", "one")["status"] == "succeeded"
    assert (c.dir / "server").read_text() == "\n" and (c.dir / "db").read_text().startswith("local ")
    # bundled: nothing but the app's own module
    assert _put(c, "two").status_code == 201
    two = c.get("/api/apps/two").json()
    assert two["modules"] == ["app@two"] and two["app"]["needs"]["database"]["use"] == "bundled"


def test_servers_that_do_not_work(c):
    c.post("/api/survey", json={})
    assert _put(c, "one").status_code == 201

    def why(**db):
        r = _put(c, "two", needs={"database": {"use": "existing", "machine": "web", **db}})
        assert r.status_code == 422
        return r.text

    assert "belongs to the app 'one'" in why(container="one-database-1")
    assert "publishes no port" in why(container="quiet") and "mariadb or" not in why(container="quiet")
    assert "works with postgresql or mariadb" in why(container="inner")
    assert "found no such server" in why(container="ghost")
    text = SET.replace("notes", "plain", 1).replace("options: [bundled, existing, new], default: bundled",
                                                    "options: [existing]")
    assert c.put("/api/app-sets/plain", json={"yaml": text}).status_code == 200
    r = c.post("/api/apps", json={"app": {"id": "x", "set": "plain", "machine": "web"}})
    assert r.status_code == 422 and "say which database" in r.text
    r = c.post("/api/apps", json={"app": {"id": "x", "set": "plain", "machine": "web", "needs": {
        "database": {"use": "bundled"}}}})
    assert r.status_code == 422 and "offers existing" in r.text


def test_storage_answers(c):
    c.main.store.nas_address = lambda conn: "10.0.0.9" if conn == "nas" else None
    r = _put(c, values={"files": "nas:nas:/mnt/tank/notes"})
    assert r.status_code == 201 and r.json()["modules"] == ["nfs@one", "app@one"], r.text
    own = c.main.store.app_modules(c.main.store.get_app("one")).modules
    assert own[0].inputs["mounts"] == "10.0.0.9:/mnt/tank/notes /mnt/one/files"
    assert "/mnt/one/files" in own[1].inputs["text"]
    assert "no NAS connection 'other'" in _put(c, "two", values={"files": "nas:other:/x"}).text
    assert _put(c, "two", values={"files": "relative"}).status_code == 422
    assert _put(c, "two", values={"files": "/data/two/"}).status_code == 201
    assert ":/data/two" in c.main.store.app_modules(c.main.store.get_app("two")).modules[0].inputs["text"]


def test_an_app_knows_its_machines():
    app = App(id="a", set="s", machine="web", needs={"database": {"use": "existing", "machine": "db"}})
    assert app.machines == ["web", "db"] and App(id="a", set="s", machine="web").machines == ["web"]
    aset = AppSet(**yaml.safe_load(SET))
    assert aset.secret_keys == ["files", "database_password"] and aset.questions.inputs["files"].type == "string"
