"""Application analysis of a physical host and the import of what it found."""
import base64
import json
import shutil

import pytest
import testhub
from test_api import env, git, run  # noqa: F401 - pytest fixture
from test_hosts import FACTS, add

from proxer.engine.analyze import _ports, compose_conflicts, module_id
from proxer.engine.ssh import Result

COMPOSE = """services:
  app:
    image: traefik/whoami
    environment:
      DB_PASSWORD: ${DB_PASSWORD}
    volumes: ["/srv/app:/data", "named:/x"]
volumes: {named: {}}
"""


class Pi:
    host = "pi"

    def __init__(self):
        self.files = {"/srv/shop/compose.yaml": COMPOSE, "/srv/shop/.env": "DB_PASSWORD=hunter2hunter2\n",
                      "/srv/bad/compose.yaml": "services: {web: {build: ., volumes: ['./html:/x']}}\n"}
        self.scripts = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if "one uid" in script:
            return Result(0, FACTS, "")
        if "@@packages" in script:
            def line(name, project, svc):
                lab = {"com.docker.compose.project": project, "com.docker.compose.service": svc,
                       "com.docker.compose.project.working_dir": f"/srv/{project}",
                       "com.docker.compose.project.config_files": f"/srv/{project}/compose.yaml"} if project else {}
                return " ".join(json.dumps(x) for x in (f"/{name}", "img:1", "running", lab))
            return Result(0, "\n".join([
                "@@packages", "docker.io", "nginx", "@@services", "nginx.service", "ssh.service", "backup.service",
                "@@ports", 'tcp LISTEN 0 511 0.0.0.0:80 0.0.0.0:* users:(("nginx",pid=1,fd=6))',
                "tcp LISTEN 0 1 127.0.0.1:631 0.0.0.0:*", "@@docker", "yes", "@@containers",
                line("shop-app-1", "shop", "app"), line("bad-web-1", "bad", "web"), line("lone", "", ""),
                "garbage"]), "")
        for p, text in self.files.items():
            if f"-f {p} ]" in script:
                return Result(0, base64.b64encode(text.encode()).decode(), "")
        return Result(1, "", "")


@pytest.fixture
def c(env, monkeypatch):  # noqa: F811
    env.guest = Pi()
    monkeypatch.setattr(env.main.engine, "connect", lambda vm, host: env.guest)
    add(env)
    return env


def analyse(c):
    c.post("/api/hosts/pi/check")
    r = c.post("/api/hosts/pi/analyze")
    assert r.status_code == 200, r.text
    return r.json()


def test_only_a_person_starts_it(c):
    assert c.post("/api/hosts/pi/analyze").status_code == 409  # not connected
    c.post("/api/hosts/pi/check")
    run(c, "configure")
    run(c, "updates")
    c.get("/api/hosts/pi")
    assert c.get("/api/hosts/pi/analysis").json() == {"analyzed": None}
    assert not any("@@packages" in s for s in c.guest.scripts)
    assert c.post("/api/jobs", json={"action": "analyze", "target": "pi"}).status_code == 422


def test_report(c):
    rep = analyse(c)
    assert [(m["id"], m["packages"], m["in_spec"]) for m in rep["modules"]] == [
        ("docker", ["docker.io"], False), ("nginx", ["nginx"], False)]
    shop, bad = (next(s for s in rep["stacks"] if s["name"] == n) for n in ("shop", "bad"))
    assert shop["importable"] and shop["env_file"] and shop["module"] == "pi-shop"
    assert not bad["importable"] and "build" in bad["conflicts"][0] and "./html" in bad["conflicts"][1]
    assert rep["containers"] == [{"name": "lone", "image": "img:1", "state": "running"}]
    assert rep["ports"] == [{"port": 80, "proto": "tcp", "address": "*", "process": "nginx"}]
    assert rep["services"] == ["nginx", "backup"]
    assert "hunter2" not in json.dumps(rep) and "hunter2" not in (c.ws / ".proxer/analysis.json").read_text()


def test_import_writes_the_spec_and_nothing_else(c):
    analyse(c)
    before = len(c.guest.scripts)
    assert c.post("/api/hosts/pi/import", json={"stacks": ["shop"]}).status_code == 400
    r = c.post("/api/hosts/pi/import", json={"stacks": ["shop", "bad"], "confirm": True})
    assert r.status_code == 409 and "nothing was imported" in r.text
    assert "pi-shop" not in c.main.store.modules() and not c.main.vault.exists("hosts/pi/shop-env")

    r = c.post("/api/hosts/pi/import", json={"modules": ["nginx"], "stacks": ["shop"], "confirm": True})
    assert r.status_code == 200, r.text
    assert r.json()["imported"] == {"modules": ["nginx"], "stacks": ["shop"], "secrets": ["hosts/pi/shop-env"]}
    assert [m["id"] for m in r.json()["host"]["modules"]] == ["nginx", "pi-shop"]
    mod = c.main.store.modules()["pi-shop"]
    assert mod.errors == [] and mod.inputs["compose"].default == COMPOSE and not mod.requires
    assert c.main.vault.get("hosts/pi/shop-env") == "DB_PASSWORD=hunter2hunter2\n"
    log = git(c.ws, "log", "-p")
    assert "hunter2" not in log and "proxer: import nginx, shop from host pi" in log
    assert all("base64" in s for s in c.guest.scripts[before:])  # it only read files
    again = c.post("/api/hosts/pi/import", json={"modules": ["nginx"], "stacks": ["shop"], "confirm": True})
    assert again.status_code == 409 and "all in the spec" in again.text
    assert c.post("/api/hosts/pi/import", json={"modules": ["mariadb"], "confirm": True}).status_code == 409

    # the stored analysis follows the spec, and removing the host says what stays behind
    host = c.get("/api/hosts/pi").json()["host"]
    assert c.put("/api/hosts/pi", json={**host, "modules": [{"id": "nginx"}]}).status_code == 200
    rep = c.get("/api/hosts/pi/analysis").json()
    assert {m["id"]: m["in_spec"] for m in rep["modules"]} == {"docker": False, "nginx": True}
    assert next(s for s in rep["stacks"] if s["name"] == "shop")["in_spec"] is False
    gone = c.delete("/api/hosts/pi").json()
    assert gone["kept"] == ["pi-shop", "hosts/pi/shop-env"] and "pi-shop" in gone["note"]
    assert c.main.vault.exists("hosts/pi/shop-env") and "pi-shop" in c.main.store.modules()


def test_what_needs_a_module_from_the_hub_says_so(c):
    """Proxer ships no modules. Software whose module is not installed is still found, and the import of a
    stack names the module it needs (compose-app) instead of assuming it."""
    for mid in ("nginx", "compose-app"):
        shutil.rmtree(c.ws / "modules" / mid)
    rep = analyse(c)
    assert [(m["id"], m["name"], m["installed"]) for m in rep["modules"]] == [
        ("docker", "Docker", True), ("nginx", "nginx", False)]
    shop = next(s for s in rep["stacks"] if s["name"] == "shop")
    assert not shop["importable"]
    assert shop["conflicts"] == ["the import of a Docker Compose stack needs the module 'compose-app', which is "
                                 "not installed: install it from the hub first"]
    r = c.post("/api/hosts/pi/import", json={"stacks": ["shop"], "confirm": True})
    assert r.status_code == 409 and "needs the module 'compose-app'" in r.text and "from the hub" in r.text
    r = c.post("/api/hosts/pi/import", json={"modules": ["nginx"], "confirm": True})
    assert r.status_code == 409 and "nginx: the module is not installed: install it from the hub first" in r.text
    assert c.get("/api/hosts/pi").json()["host"]["modules"] == [] and "pi-shop" not in c.main.store.modules()

    testhub.install_modules(c.ws, "nginx", "compose-app")  # what an install from the hub does
    rep = analyse(c)
    assert all(m["installed"] for m in rep["modules"])
    assert next(s for s in rep["stacks"] if s["name"] == "shop")["importable"]
    r = c.post("/api/hosts/pi/import", json={"modules": ["nginx"], "stacks": ["shop"], "confirm": True})
    assert r.status_code == 200, r.text


def test_secret_literals_in_compose_do_not_reach_git():
    text = "services: {db: {image: x, environment: [MYSQL_PASSWORD=abc, MYSQL_PASSWORD_FILE=/run/x, A=$TOKEN]}}"
    assert len(compose_conflicts(text, "db")) == 1 and "MYSQL_PASSWORD" in compose_conflicts(text, "db")[0]
    rel = "services: {web: {image: x, volumes: ['./a:/a']}}"
    assert compose_conflicts(rel, "web") and not compose_conflicts(rel, "web", in_place=True)
    assert compose_conflicts("[", "x") and compose_conflicts("a: 1", "x")


def test_small_parsers():
    assert module_id("raspberry", "my_stack-" + "x" * 60).startswith("raspberry-my-stack") and len(
        module_id("r", "x" * 80)) <= 42
    assert _ports(["udp UNCONN 0 0 [::]:53 [::]:*", "bad"]) == [{"port": 53, "proto": "udp", "address": "*",
                                                                "process": ""}]
