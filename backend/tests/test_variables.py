"""GET /api/variables: effective inputs with their source, secrets only as set/unset."""
import json

from test_api import env  # noqa: F401  (fixture)


def _mod(machine: dict, mid: str) -> dict:
    return next(m for m in machine["modules"] if m["module"] == mid)


def _inp(mod: dict, key: str) -> dict:
    return next(i for i in mod["inputs"] if i["key"] == key)


def _setup(c) -> None:
    r = c.put("/api/baseline", json={"enabled": True, "modules": [
        {"id": "apt", "inputs": {"packages": ["curl"]}},
        {"id": "mariadb", "inputs": {"db_password": "base-pw-123"}},
    ], "exclude": ["lonely"]})
    assert r.status_code == 200, r.text
    r = c.put("/api/vms/web01", json={"name": "web01", "modules": [
        {"id": "nginx", "inputs": {"server_name": "example.org"}},
        {"id": "postgresql", "inputs": {"db_password": "vm-pw-4567", "db_name": "shop"}},
    ]})
    assert r.status_code == 200, r.text
    r = c.put("/api/vms/db01", json={"name": "db01", "modules": [{"id": "apt", "inputs": {"upgrade": True}}]})
    assert r.status_code == 200, r.text
    assert c.put("/api/vms/lonely", json={"name": "lonely"}).status_code == 200


def test_variables_sources(env):  # noqa: F811
    c = env
    _setup(c)
    r = c.get("/api/variables")
    assert r.status_code == 200, r.text
    data = r.json()

    settings = {s["key"]: s for s in data["settings"]}
    assert settings["default_bridge"]["value"] == "vmbr0" and settings["default_bridge"]["help"]

    base = {m["module"]: m for m in data["baseline"]["modules"]}
    assert _inp(base["apt"], "packages")["source"] == "baseline"
    assert _inp(base["apt"], "upgrade")["source"] == "default"
    pw = _inp(base["mariadb"], "db_password")
    assert pw["secret"] and pw["set"] and pw["value"] is None and pw["source"] == "baseline"

    machines = {m["name"]: m for m in data["machines"]}
    web = machines["web01"]
    assert web["baseline"] is True
    assert [m["module"] for m in web["modules"]][:2] == ["apt", "mariadb"]
    assert _mod(web, "apt")["origin"] == "baseline"
    assert _inp(_mod(web, "apt"), "packages")["value"] == ["curl"]
    assert _inp(_mod(web, "apt"), "packages")["source"] == "baseline"
    nginx = _mod(web, "nginx")
    assert nginx["origin"] == "vm"
    assert _inp(nginx, "server_name")["source"] == "machine" and _inp(nginx, "server_name")["value"] == "example.org"
    assert _inp(nginx, "server_name")["expr"] == "{{ inputs.server_name }}"
    assert _inp(nginx, "max_body_size")["source"] == "default"
    pg_pw = _inp(_mod(web, "postgresql"), "db_password")
    assert pg_pw["set"] and pg_pw["source"] == "machine" and "web01" in pg_pw["stored"] and pg_pw["value"] is None

    # A machine that lists a baseline module itself: its own values win, the baseline's are not used.
    db = machines["db01"]
    own = _mod(db, "apt")
    assert own["origin"] == "vm" and own["overrides_baseline"]
    assert _inp(own, "upgrade")["source"] == "machine"
    assert _inp(own, "packages")["source"] == "default" and _inp(own, "packages")["value"] == ["curl", "htop", "vim"]
    assert [m["module"] for m in db["modules"]].count("apt") == 1

    lonely = machines["lonely"]
    assert lonely["baseline"] is False and "excluded" in lonely["baseline_note"] and lonely["modules"] == []
    props = {p["key"]: p["value"] for p in lonely["vm"]}
    assert props["vm.name"] == "lonely" and "vm.cores" in props
    assert {f["key"] for f in data["facts"]} >= {"facts.os_id", "facts.codename"}


def test_variables_never_contain_secret_values(env):  # noqa: F811
    c = env
    _setup(c)
    text = c.get("/api/variables").text
    assert "base-pw-123" not in text and "vm-pw-4567" not in text
    # Every secret row carries no value at all.
    data = json.loads(text)
    for m in [*data["baseline"]["modules"], *(x for vm in data["machines"] for x in vm["modules"])]:
        for i in m["inputs"]:
            if i["secret"]:
                assert i["value"] is None and i["default"] is None


def test_variables_unset_required_secret_and_read_token(env):  # noqa: F811
    c = env
    assert c.put("/api/vms/app", json={"name": "app", "modules": [{"id": "mariadb"}]}).status_code == 200
    read = c.post("/api/tokens", json={"name": "viewer", "scope": "read"}).json()["token"]
    c.cookies.clear()
    r = c.get("/api/variables", headers={"Authorization": f"Bearer {read}"})
    assert r.status_code == 200, r.text
    app = next(m for m in r.json()["machines"] if m["name"] == "app")
    pw = _inp(_mod(app, "mariadb"), "db_password")
    assert pw["source"] == "unset" and not pw["set"] and pw["missing"]
    assert c.get("/api/variables").status_code == 401


def test_effective_modules_respect_baseline_exclusion(env):  # noqa: F811
    c = env
    assert c.put("/api/baseline", json={"enabled": True, "modules": [{"id": "timezone"}, {"id": "docker"}],
                                        "exclude": ["web01"]}).status_code == 200
    stack = {"id": "compose-app", "inputs": {"name": "app", "compose": "services: {}\n"}}
    assert c.put("/api/vms/web01", json={"name": "web01", "modules": [stack]}).status_code == 200
    assert c.put("/api/vms/app01", json={"name": "app01", "modules": [stack]}).status_code == 200
    vms = {v["vm"]["name"]: v for v in c.get("/api/vms").json()}
    # app01 gets docker from the baseline, so compose-app's dependency is met; web01 is excluded.
    assert [(m["id"], m["source"]) for m in vms["app01"]["modules_effective"]] == \
        [("timezone", "baseline"), ("docker", "baseline"), ("compose-app", "vm")]
    assert vms["app01"]["module_warnings"] == []
    assert [m["id"] for m in vms["web01"]["modules_effective"]] == ["compose-app"]
    assert any("docker" in w for w in vms["web01"]["module_warnings"])
    # A machine without own modules still has the baseline (Configure/Check apply to it).
    assert c.put("/api/vms/bare", json={"name": "bare"}).status_code == 200
    assert [m["id"] for m in c.get("/api/vms/bare").json()["modules_effective"]] == ["timezone", "docker"]
    machines = {m["name"]: m for m in c.get("/api/variables").json()["machines"]}
    assert any("docker" in w for w in machines["web01"]["warnings"]) and machines["app01"]["warnings"] == []


def test_variables_vault_reference(env):  # noqa: F811
    c = env
    c.main.vault.put("db/main", "ref-secret-999", "password")
    r = c.put("/api/vms/db01", json={"name": "db01", "modules": [
        {"id": "mariadb", "inputs": {"db_password": "vault:db/main"}}]})
    assert r.status_code == 200, r.text
    r = c.get("/api/variables")
    assert "ref-secret-999" not in r.text
    pw = _inp(_mod(next(m for m in r.json()["machines"] if m["name"] == "db01"), "mariadb"), "db_password")
    assert pw["set"] and pw["source"] == "machine" and pw["vault_entry"] == "db/main" and pw["value"] is None


def test_variables_secret_scope_follows_the_module_origin(env):  # noqa: F811
    c = env
    _setup(c)  # baseline: mariadb with a stored password
    assert c.put("/api/vms/own", json={"name": "own", "modules": [{"id": "mariadb", "inputs": {"db_name": "x"}}]}
                 ).status_code == 200
    machines = {m["name"]: m for m in c.get("/api/variables").json()["machines"]}
    from_base = _inp(_mod(machines["web01"], "mariadb"), "db_password")
    assert from_base["set"] and from_base["vault_entry"] == "inputs/_baseline/mariadb/db_password"
    # The machine lists mariadb itself: the baseline's stored password is not used for it.
    mine = _inp(_mod(machines["own"], "mariadb"), "db_password")
    assert not mine["set"] and mine["source"] == "unset" and mine["missing"]


def test_a_reference_in_a_secret_input_is_no_value_in_the_file(env):  # noqa: F811
    c = env
    assert c.post("/api/secrets", json={"name": "db/main", "kind": "password", "value": "pw-12345"}).status_code < 300

    def password(value: str) -> dict:
        r = c.put("/api/vms/db02", json={"name": "db02", "modules": [
            {"id": "postgresql", "inputs": {"db_name": "shop", "db_password": value}}]})
        assert r.status_code == 200, r.text
        machine = next(m for m in c.get("/api/variables").json()["machines"] if m["name"] == "db02")
        return _inp(_mod(machine, "postgresql"), "db_password")

    pw = password("${secret:db/main}")
    assert (pw["set"], pw["source"], pw["stored"], pw["vault_entry"]) == (True, "machine", "vault: db/main", "db/main")
    pw = password("${secret:db/new|generate}")
    assert pw["set"] and pw["vault_entry"] == ""
    assert pw["stored"] == "vault: db/new (the first run generates it)"


def test_the_kind_of_a_container_is_the_one_a_run_sees(env):  # noqa: F811
    c = env
    r = c.put("/api/vms/ct01", json={"name": "ct01", "type": "container"})
    assert r.status_code == 200, r.text
    machine = next(m for m in c.get("/api/variables").json()["machines"] if m["name"] == "ct01")
    assert {p["key"]: p["value"] for p in machine["vm"]}["vm.kind"] == "container"
