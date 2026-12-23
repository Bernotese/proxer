"""Sets of your own: a draft from a compose file or a running app, the archive, and the pull request to a hub."""
import base64
import json
import re

import httpx
import pytest
import yaml
from test_hub import api, env, lab, token  # noqa: F401
from test_mcp import call

from proxer import apps_api
from proxer.engine import setdraft, setshare
from proxer.engine.appsets import example, load_set
from proxer.engine.setdraft import DraftError, draft
from proxer.engine.setshare import Known, clean
from proxer.engine.ssh import Result

NEXTCLOUD = """
services:
  db:
    image: mariadb:11.4
    container_name: nc-db
    volumes: [/srv/nc/db:/var/lib/mysql]
    environment:
      - MYSQL_ROOT_PASSWORD=Root-pw-123
      - MYSQL_PASSWORD=S3cretNext!
      - MYSQL_DATABASE=nextcloud
      - MYSQL_USER=nc
  redis:
    image: redis:8.2-alpine
    command: redis-server --requirepass r3disPass99
  app:
    image: nextcloud:latest
    ports: ["127.0.0.1:8080:80", "9000:9000/udp"]
    depends_on: [db, redis]
    networks: [default, proxy]
    volumes: ["nextcloud:/var/www/html", "/mnt/tank/nc:/var/www/html/data", "/etc/localtime:/etc/localtime:ro"]
    environment:
      - MYSQL_PASSWORD=S3cretNext!
      - MYSQL_DATABASE=nextcloud
      - MYSQL_USER=nc
      - MYSQL_HOST=db
      - REDIS_HOST=redis
      - REDIS_HOST_PASSWORD=r3disPass99
      - NEXTCLOUD_TRUSTED_DOMAINS=cloud.meinhaus.de 192.168.1.20
      - OVERWRITECLIURL=https://cloud.meinhaus.de
      - SMTP_PASSWORD=mailpw!!1
      - SMTP_FROM=nc@meinhaus.de
      - LOKI=http://10.0.0.5:3100/loki
      - LEVEL=2
      - TZ=Europe/Berlin
    labels: ["traefik.http.routers.nc.rule=Host(`cloud.meinhaus.de`)", "backup.note=https://cloud.meinhaus.de/x"]
volumes: {nextcloud: }
networks: {proxy: {external: true}}
"""
UMAMI = """
services:
  umami:
    image: umami:2.1.0
    ports: [{target: 3000, published: 3000}]
    environment:
      DATABASE_URL: postgresql://umami:${PW}@db:5432/umami
      APP_SECRET: ${APP_SECRET:?set it}
      OTHER: ${OTHER}
      LEVEL: ${LEVEL:-info}
      PRICE: "a$$b {{x}} {% y"
    depends_on: {db: {condition: service_healthy}}
  db:
    image: postgres:15-alpine
    environment: {POSTGRES_DB: umami, POSTGRES_USER: umami, POSTGRES_PASSWORD: "${PW}"}
    volumes: [umami-db:/var/lib/postgresql/data]
    healthcheck: {test: ["CMD", "pg_isready", "-U", "umami", "-d", "umami"]}
volumes: {umami-db: }
"""


def _filled(made, tmp_path, use=None):
    """The compose file the draft gives with its default answers."""
    folder = tmp_path / made.spec["id"] / "1.0.0"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "set.yaml").write_text(yaml.safe_dump(made.spec))
    for name, text in made.files.items():
        (folder / name).write_text(text)
    found = load_set(folder)
    assert found.errors == []
    got = example(found.spec, folder, use)
    app = next(m for m in got.modules if m.id == "compose-app")
    return yaml.safe_load(app.inputs["compose"]), app.inputs.get("env", "")


# --- the draft -----------------------------------------------------------------------------------------------
def test_draft_with_database_secrets_and_address(tmp_path):
    made = draft(NEXTCLOUD, set_id="nextcloud", name="Nextcloud")
    everything = json.dumps([made.spec, made.files, made.variables, made.notes])
    for private in ("Root-pw", "S3cret", "r3dis", "mailpw", "meinhaus", "192.168", "10.0.0", "/mnt/tank",
                    "/srv/nc", "Berlin"):
        assert private not in everything, private
    assert made.spec["needs"]["database"] == {"engine": "mariadb", "options": ["bundled", "existing", "new"],
                                              "default": "bundled"}
    assert set(made.spec["ask"]) == {"port", "port_9000", "data", "smtp_password", "smtp_from", "loki", "timezone"}
    assert made.spec["ask"]["data"]["type"] == "storage" and made.spec["ask"]["smtp_password"]["type"] == "secret"
    assert set(made.spec["secrets"]) == {"db_root_password", "redis_host_password"}
    became = {(v["service"], v["variable"]): v["became"] for v in made.variables}
    assert became["app", "MYSQL_PASSWORD"] == "database" and became["app", "OVERWRITECLIURL"] == "address"
    assert became["app", "LEVEL"] == "fixed" and became["app", "SMTP_FROM"] == "question"
    notes = " ".join(made.notes)
    assert "nextcloud:latest" in notes and "Traefik" in notes and "external network" in notes and "8080" in notes

    full, variables = _filled(made, tmp_path, "bundled")
    db, app = full["services"]["database"], full["services"]["app"]
    assert "container_name" not in db and db["networks"] == {"default": {"aliases": ["db"]}}
    assert db["volumes"] == ["./database:/var/lib/mysql"] and app["environment"]["MYSQL_HOST"] == "database"
    assert set(app["depends_on"]) == {"database", "redis"} and "networks" not in app
    assert app["ports"] == ["8080:80", "9000:9000/udp"]
    assert full["services"]["redis"]["command"] == "redis-server --requirepass ${REDIS_HOST_PASSWORD}"
    assert "DB_PASSWORD=" in variables and "SMTP_PASSWORD='" in variables
    other, _ = _filled(made, tmp_path, "existing")
    assert "database" not in other["services"] and set(other["services"]["app"]["depends_on"]) == {"redis"}
    assert other["services"]["app"]["environment"]["MYSQL_HOST"].startswith("192.0.2.")


def test_draft_fills_variables_the_way_compose_does(tmp_path):
    made = draft(UMAMI, set_id="umami", name="Umami", env="PW='abc123XYZ' \n# x\nexport UNUSED=1\n", ask=["LEVEL"])
    assert "abc123XYZ" not in json.dumps([made.spec, made.files])
    assert made.spec["ask"]["level"]["default"] == "info" and made.spec["ask"]["other"]["required"]
    text = made.files["compose.yaml"]
    assert "postgresql://{{ needs.database.user }}:${DB_PASSWORD}@{{ needs.database.host }}:" in text
    assert '"{{ needs.database.user }}"\n        - -d\n        - "{{ needs.database.name }}"' in text
    made.spec["ask"]["other"]["default"] = "x"
    full, _ = _filled(made, tmp_path, "bundled")
    assert full["services"]["umami"]["environment"]["PRICE"] == "a$$b {{x}} {% y"
    other, _ = _filled(made, tmp_path, "new")
    assert set(other) == {"services"} and "depends_on" not in other["services"]["umami"]


@pytest.mark.parametrize(("text", "error"), [
    ("a: [", "not valid YAML"), ("services: {}", "no `services`"), ("services: {a: {build: .}}", "no `image`"),
    ("include: [x]\nservices: {a: {image: b}}", "include"), ("services: {a: {image: b, extends: c}}", "extends")])
def test_compose_files_that_cannot_be_a_set(text, error):
    with pytest.raises(DraftError, match=error):
        draft(text, set_id="x", name="x")


def test_errors_do_not_quote_the_file_and_unknown_variables_are_named():
    with pytest.raises(DraftError) as e:
        draft("services:\n  a: {image: b, environment: {P: hunter22}\n", set_id="x", name="x")
    assert "hunter22" not in str(e.value)
    with pytest.raises(DraftError, match="NOPE"):
        draft("services: {a: {image: 'b:1'}}", set_id="x", name="x", ask=["NOPE"])


def test_keep_and_database_without_a_link():
    made = draft("services: {a: {image: 'b:1', environment: {API_TOKEN: not-secret, TZ: Europe/Paris}},\n"
                 "  db: {image: 'postgres:17', environment: {POSTGRES_PASSWORD: Xx12345678}}}",
                 set_id="x", name="x", keep=["API_TOKEN", "TZ"])
    assert "not-secret" in made.files["compose.yaml"] and "Europe/Paris" in made.files["compose.yaml"]
    assert made.spec["needs"]["database"]["options"] == ["bundled"] and "publish" not in made.spec


# --- what runs already ------------------------------------------------------------------------------------------
class Docker:
    """A machine with one compose project and one container somebody started by hand."""
    def __init__(self):
        self.scripts = []

    def run(self, script, **_):
        self.scripts.append(script)
        b64 = lambda v: base64.b64encode((v if isinstance(v, str) else json.dumps(v)).encode()).decode()  # noqa: E731
        if "@@list" in script:
            labels = {"com.docker.compose.project": "umami", "com.docker.compose.project.working_dir": "/opt/um ami",
                      "com.docker.compose.project.config_files": "/opt/um ami/compose.yaml"}
            return Result(0, "@@list\n" + "\n".join(
                f'"/{n}" "{i}" {json.dumps(lb)}' for n, i, lb in (
                    ("umami-1", "umami:2.1.0", labels), ("umami-db-1", "postgres:15", labels),
                    ("vault", "vaultwarden:1.34.1", {}))) + "\n", "")
        if "@@file" in script:
            assert "'/opt/um ami/compose.yaml' '/opt/um ami/.env'" in script
            return Result(0, f"@@file\n{b64(UMAMI)}\n@@file\n{b64('PW=abc123XYZ')}\n", "")
        box = {"Config": {"Image": "vaultwarden:1.34.1", "Env": ["PATH=/bin", "ADMIN_TOKEN=tok$en123", "A=b"],
                          "Cmd": ["/start.sh"]},
               "HostConfig": {"RestartPolicy": {"Name": "always"}, "PortBindings": {
                   "80/tcp": [{"HostIp": "", "HostPort": "8088"}]}, "NetworkMode": "bridge"},
               "Mounts": [{"Type": "volume", "Name": "f" * 64, "Destination": "/data", "RW": True}]}
        return Result(0, f"@@container\n{b64([box])}\n@@image\n"
                         f"{b64([{'Config': {'Env': ['PATH=/bin'], 'Cmd': ['/start.sh']}}])}\n", "")


def test_draft_of_what_runs():
    conn = Docker()
    assert [(a["name"], a["kind"], len(a["containers"])) for a in setdraft.running(conn)] == [
        ("umami", "compose", 2), ("vault", "container", 1)]
    compose, variables = setdraft.read_running(conn, "umami")
    assert "services" in compose and variables == "PW=abc123XYZ"
    compose, _ = setdraft.read_running(conn, "vault")
    svc = yaml.safe_load(compose)["services"]["vault"]
    assert svc["ports"] == ["8088:80/tcp"] and svc["volumes"] == ["data:/data"] and svc["restart"] == "always"
    assert svc["environment"] == {"ADMIN_TOKEN": "tok$$en123", "A": "b"} and "command" not in svc
    assert "tok" not in json.dumps(draft(compose, set_id="vault", name="v").files).replace("admin_token", "")
    with pytest.raises(DraftError, match="nothing named"):
        setdraft.read_running(conn, "x'; rm -rf /")


# --- sharing ------------------------------------------------------------------------------------------------------
def test_clean_replaces_what_belongs_to_this_homelab():
    known = Known(addresses={"5.6.7.8"}, names={"meinhaus.de", "docs.example.com"}, words={"docker01"},
                  secrets={"S3cretNext!", "paperless"})
    out = clean({"set.yaml": "notes: ask me@meinhaus.de, see https://git.MeinHaus.de/x on docker01\n"
                             "a: 192.168.1.5 5.6.7.8 8.8.8.8 127.0.0.1 1.2.3.4.5 nas.fritz.box docs.example.com\n",
                 "compose.yaml": "p: S3cretNext!\nAPI_KEY: abcdef\nB_PASSWORD: ${B}\nx: paperless\n"}, known)
    assert out.files["set.yaml"] == (
        "notes: ask admin@example.com, see https://app.example.com/x on docker01\n"
        "a: 192.0.2.10 192.0.2.10 8.8.8.8 127.0.0.1 1.2.3.4.5 app.example.com docs.example.com\n")
    assert out.problems == [f"compose.yaml {setshare.LEAK}"]
    assert [(c["file"], c["line"]) for c in out.check] == [("set.yaml", 1), ("compose.yaml", 4), ("compose.yaml", 2)]
    assert "meinhaus" not in json.dumps([out.changes, out.check]).lower()


SET = """\
id: umami
name: Umami
version: 1.0.0
min_proxer: 0.14.0
description: Statistics of a website
category: Web
notes: Runs at 192.168.1.5
ask: {port: {type: int, default: 3000, label: Port}}
modules:
  - {id: hello, inputs: {}}
"""


class FakeGitHub:
    def __init__(self, push=False):
        self.push, self.refs, self.pulls, self.tree, self.asked = push, {}, [], None, []

    def __call__(self, req):
        path, body = req.url.path, json.loads(req.content or b"null")
        self.asked.append((req.method, path))
        if req.headers["authorization"] != "Bearer ghp_good":
            return httpx.Response(401, json={"message": "Bad credentials"})
        ok = lambda v, code=200: httpx.Response(code, json=v)  # noqa: E731
        if path == "/repos/Bernotese/proxer-hub":
            return ok({"default_branch": "main", "permissions": {"push": self.push}})
        if path.endswith("/forks"):
            return ok({"full_name": "someone/proxer-hub"}, 202)
        if path.endswith("/git/ref/heads/main"):
            return ok({"object": {"sha": "base"}})
        if m := re.search(r"/git/refs?/heads/(app-set/.+)$", path):
            if req.method == "PATCH":
                self.refs[m[1]] = body["sha"]
            return ok({}) if m[1] in self.refs else httpx.Response(404, json={"message": "Not Found"})
        if "/contents/" in path:
            return ok([{"name": "old.conf", "type": "file"}])
        if path.endswith("/git/trees"):
            self.tree = (path, body)
            return ok({"sha": "tree"}, 201)
        if path.endswith("/git/commits"):
            assert body["parents"] == ["base"]
            return ok({"sha": "commit"}, 201)
        if path.endswith("/git/refs"):
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            return ok({}, 201)
        if path.endswith("/pulls") and req.method == "GET":
            return ok([p for p in self.pulls if p["head"] == req.url.params["head"]])
        assert path == "/repos/Bernotese/proxer-hub/pulls"
        self.pulls.append(body | {"html_url": "https://github.com/Bernotese/proxer-hub/pull/99"})
        return ok(self.pulls[-1], 201)


def test_share_archive_and_submit(api, monkeypatch):  # noqa: F811
    c, fake = api, FakeGitHub()
    monkeypatch.setattr(apps_api, "github_transport", httpx.MockTransport(fake))
    assert c.put("/api/app-sets/umami", json={"yaml": SET}).status_code == 200
    seen = c.get("/api/app-sets/umami/share").json()
    assert seen["problems"] == [] and set(seen["files"]) == {"set.yaml", "README.md"}
    assert "192.168.1.5" not in json.dumps(seen["files"]) and seen["changes"][0]["what"] == "address"

    # the archive goes into another Proxer
    data = c.get("/api/app-sets/umami/archive")
    assert "umami-1.0.0.tar.gz" in data.headers["content-disposition"]
    up = {"file": ("x.tar.gz", data.content, "application/gzip")}
    assert c.post("/api/hub/upload", files=up).status_code == 409
    got = c.post("/api/hub/upload?replace=true", files=up).json()
    row = c.get("/api/audit", params={"area": "app", "q": "uploaded"}).json()["entries"][0]
    assert row["target"] == " ".join(got["installed"][0].values())
    assert got["kind"] == "app-set" and got["installed"] == [{"id": "umami", "version": "1.0.0"}]
    assert c.get("/api/app-sets/umami").json()["state"] == "own"

    # the pull request: from a fork, with what the preview showed
    seen = c.get("/api/app-sets/umami/share").json()
    body = {"digest": seen["digest"], "token_secret": "github/token", "repository": "Bernotese/proxer-hub"}
    assert c.post("/api/app-sets/umami/submit", json=body).status_code == 422  # no such entry
    c.main.store.vault.put("github/token", "ghp_bad")
    r = c.post("/api/app-sets/umami/submit", json=body)
    assert r.status_code == 502 and "not valid" in r.json()["detail"] and "ghp" not in r.text
    c.main.store.vault.put("github/token", "ghp_good")
    assert c.post("/api/app-sets/umami/submit", json=body | {"digest": "x"}).status_code == 409
    assert c.post("/api/app-sets/umami/submit", json=body).json()["url"].endswith("/pull/99")
    path, tree = fake.tree
    assert path.startswith("/repos/someone/") and tree["base_tree"] == "base"
    assert {t["path"]: t.get("content") for t in tree["tree"]} == {
        **{f"app-sets/umami/{n}": t for n, t in seen["files"].items()}, "app-sets/umami/old.conf": None}
    assert fake.pulls[0]["head"] == "someone:app-set/umami-1.0.0"
    # again: the same branch and pull request
    assert c.post("/api/app-sets/umami/submit", json=body).json()["url"].endswith("/pull/99") and len(fake.pulls) == 1

    # only admins publish
    writer = token(c, "agent", "write")
    assert call(c, writer, "share_app_set", id="umami")["structuredContent"]["digest"] == seen["digest"]
    assert c.post("/api/app-sets/umami/submit", json=body, headers=writer).status_code == 403


def test_what_the_hub_would_refuse(api):  # noqa: F811
    c = api
    text = SET.replace("description: Statistics of a website\n", "").replace(", label: Port", "") \
        .replace("{id: hello, inputs: {}}", "{id: hello, inputs: {x: {template: compose.yaml}}}\n  - {id: nowhere}")
    r = c.put("/api/app-sets/umami", json={"yaml": text, "files": {
        "compose.yaml": "services: {a: {image: nginx, environment: {T: ghp_S3cretToken}}}"}})
    assert r.status_code == 200, r.text
    c.main.store.vault.put("some/token", "ghp_S3cretToken")
    out = " ".join(c.get("/api/app-sets/umami/share").json()["problems"])
    for part in ("description is missing", "'port' has no label", "'nowhere' is not in the hub",
                 "no fixed image version", setshare.LEAK):
        assert part in out, part
    assert "some/token" not in out and c.get("/api/app-sets/umami/archive").status_code == 422


def test_draft_routes(api, monkeypatch):  # noqa: F811
    c = api
    made = c.post("/api/app-sets/draft", json={"id": "umami", "compose": UMAMI, "env": "PW=abc123XYZ"})
    assert made.status_code == 200 and made.json()["errors"] == [] and "abc123XYZ" not in made.text
    saved = {k: made.json()[k] for k in ("yaml", "files")}
    assert c.put("/api/app-sets/umami", json=saved).status_code == 200
    assert c.post("/api/app-sets/draft", json={"id": "umami"}).status_code == 422
    odd = {"id": "x", "compose": "services: {a: {image: b, ports: 5}}"}
    assert c.post("/api/app-sets/draft", json=odd).status_code == 422
    assert c.post("/api/app-sets/running", json={"machine": "nope"}).status_code == 404
