"""Module format, linting, ordering and the runner (check, fix, handlers, drift)."""
import grp
import os
import pwd
import shlex
import textwrap
from pathlib import Path

import yaml
from hub012 import hub_modules

from proxer.engine import NullReporter
from proxer.engine.modules import (
    Module,
    build_step,
    check_inputs,
    dump_module,
    load_module,
    load_modules,
    make_env,
    order_modules,
    resolve_inputs,
    run_modules,
)
from proxer.engine.ssh import LocalConnection, Result
from proxer.engine.steps import AptRepo, Package, Service, User

ME = pwd.getpwuid(os.getuid()).pw_name
MYGROUP = grp.getgrgid(os.getgid()).gr_name


class LocalWithFacts(LocalConnection):
    """Runs everything locally, but answers the facts script like an Ubuntu 24.04 guest."""

    def __init__(self):
        self.scripts: list[str] = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if "/etc/os-release" in script:
            return Result(0, "ubuntu\n24.04\nnoble\namd64\ntesthost\n2\n2048\n", "")
        return super().run(script, timeout)


class Scripted:
    """Answers scripts from (substring -> Result) rules; records every script."""
    host = "fake"

    def __init__(self, rules=None):
        self.rules = rules or []
        self.scripts: list[str] = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        for needle, res in self.rules:
            if needle in script:
                return res
        return Result(0, "", "")


def write_module(root: Path, mid: str, body: str, templates: dict | None = None) -> Path:
    d = root / mid
    (d / "templates").mkdir(parents=True)
    (d / "module.yaml").write_text(textwrap.dedent(body))
    for k, v in (templates or {}).items():
        (d / "templates" / k).write_text(v)
    return d


def test_builtin_modules_load_cleanly():
    mods = hub_modules()
    assert {"timezone", "apt", "docker", "nginx", "postgresql", "node-exporter", "apache", "mariadb",
            "compose-app"} <= set(mods)
    for m in mods.values():
        assert m.errors == [], (m.id, m.errors)
        assert m.source == "workspace"


def test_broken_module_reports_errors(tmp_path):
    d = write_module(tmp_path, "bad", """
        id: other
        name: Bad
        steps:
          - name: two types
            package: {name: x}
            service: {name: x}
          - frobnicate: {}
          - template: {src: missing.j2, dest: /x}
            notify: nope
          - file: {content: x}
            colour: blue
    """)
    errs = load_module(d, "workspace").errors
    text = "\n".join(errs)
    assert "must match the folder name" in text
    assert "found package, service" in text
    assert "step 2: needs exactly one step type" in text
    assert "template missing.j2 not found" in text and "unknown handler 'nope'" in text
    assert "unknown keys colour" in text and "file needs 'dest'" in text
    (tmp_path / "yaml").mkdir()
    (tmp_path / "yaml" / "module.yaml").write_text("steps: [")
    assert load_module(tmp_path / "yaml", "workspace").errors


def test_only_the_workspace_has_modules(tmp_path):
    """Proxer ships no modules: what is not in the workspace does not exist."""
    assert load_modules() == {} and load_modules(tmp_path) == {} and load_modules(tmp_path / "missing") == {}
    write_module(tmp_path, "nginx", "name: My nginx\nsteps: []\n")
    mods = load_modules(tmp_path)
    assert list(mods) == ["nginx"] and mods["nginx"].name == "My nginx" and mods["nginx"].source == "workspace"


def test_order_modules():
    mods = hub_modules()
    order, warn = order_modules(["compose-app", "nginx", "docker", "apt", "timezone"], mods)
    assert order == ["timezone", "apt", "docker", "compose-app", "nginx"] and warn == []
    order, warn = order_modules(["compose-app", "nope"], mods)
    assert order == ["compose-app"]
    assert any("expects 'docker'" in w for w in warn) and any("'nope' does not exist" in w for w in warn)


def test_resolve_inputs_types_and_secrets():
    mods = hub_modules()
    pg = mods["postgresql"]
    got = resolve_inputs(pg, {"db_name": "shop", "listen_all": "yes"}, {"db_password": "s3"})
    assert got == {"db_name": "shop", "db_user": "app", "db_password": "s3", "listen_all": True,
                   "allow_from": "0.0.0.0/0"}
    got = resolve_inputs(mods["docker"], {"users": "a, b\nc"}, {})
    assert got["users"] == ["a", "b", "c"]


def test_file_template_directory_line_and_handlers(tmp_path):
    root = tmp_path / "guest"
    mods_dir = tmp_path / "mods"
    write_module(mods_dir, "demo", f"""
        id: demo
        name: Demo
        os: [ubuntu]
        inputs:
          greeting: {{type: string, default: hello}}
          names: {{type: list, default: [a, b]}}
          extra: {{type: bool, default: false}}
        steps:
          - directory: {{path: "{root}/etc", owner: {ME}, group: {MYGROUP}, mode: "0750"}}
          - template: {{src: app.conf.j2, dest: "{root}/etc/app.conf", owner: {ME}, group: {MYGROUP}}}
            notify: restart
          - name: per name
            loop: "{{{{ inputs.names }}}}"
            file: {{dest: "{root}/etc/{{{{ item }}}}.txt", content: "{{{{ item }}}} on {{{{ facts.hostname }}}}",
                    owner: {ME}, group: {MYGROUP}}}
          - line: {{path: "{root}/etc/list", line: "key=1", regexp: "^key="}}
          - name: only when extra
            when: inputs.extra
            file: {{dest: "{root}/extra", content: x, owner: {ME}, group: {MYGROUP}}}
          - name: guarded command
            command: {{cmd: "touch {root}/made", creates: "{root}/made"}}
          - name: unguarded command
            command: {{cmd: "echo ran >> {root}/log"}}
        handlers:
          restart:
            command: {{cmd: "echo restarted >> {root}/handler"}}
    """, {"app.conf.j2": "greeting={{ inputs.greeting }}\nhost={{ vm.name }}\n"})
    root.mkdir()
    (root / "etc").mkdir()
    (root / "etc" / "list").write_text("a=1\nkey=0\n")
    mods = load_modules(mods_dir)
    assert mods["demo"].errors == []
    conn = LocalWithFacts()

    r = NullReporter()
    res = run_modules(conn, {"name": "web01"}, [("demo", {"greeting": "hi"})], mods, {}, r)
    assert not res.failed, r.lines
    assert (root / "etc" / "app.conf").read_text() == "greeting=hi\nhost=web01\n"
    assert oct((root / "etc").stat().st_mode & 0o777) == "0o750"
    assert (root / "etc" / "a.txt").read_text() == "a on testhost" and (root / "etc" / "b.txt").exists()
    assert (root / "etc" / "list").read_text() == "a=1\nkey=1\n"
    assert not (root / "extra").exists()
    assert (root / "made").exists() and (root / "handler").read_text() == "restarted\n"
    assert res.facts["os_id"] == "ubuntu"
    statuses = {x.step: x.status for x in res.results}
    assert statuses["guarded command"] == "changed" and statuses["handler restart"] == "changed"

    # second run: only the unguarded command runs, the handler is not notified
    r = NullReporter()
    res = run_modules(conn, {"name": "web01"}, [("demo", {"greeting": "hi"})], mods, {}, r)
    changed = [x.step for x in res.results if x.status == "changed"]
    assert changed == ["unguarded command"]
    assert (root / "handler").read_text() == "restarted\n"

    # drift: change things by hand, then check only
    (root / "etc" / "app.conf").write_text("greeting=manual\n")
    (root / "etc" / "b.txt").unlink()
    os.chmod(root / "etc", 0o755)
    r = NullReporter()
    res = run_modules(conn, {"name": "web01"}, [("demo", {"greeting": "hi"})], mods, {}, r, check_only=True)
    drift = {x.step: x.detail for x in res.results if x.status == "drift"}
    tpl = f"template {root}/etc/app.conf"
    assert set(drift) == {f"directory {root}/etc", tpl, "per name (b)"}, drift
    assert "-greeting=manual" in drift[tpl] and "+greeting=hi" in drift[tpl]
    assert (root / "etc" / "app.conf").read_text() == "greeting=manual\n"  # nothing changed
    assert all(e["type"] == "task" for e in r.events)


def test_os_mismatch_skips_and_failures_stop_module(tmp_path):
    mods_dir = tmp_path / "mods"
    write_module(mods_dir, "deb", "name: D\nos: [debian]\nsteps:\n  - command: {cmd: 'true'}\n")
    write_module(mods_dir, "boom", f"""
        name: B
        steps:
          - command: {{cmd: "exit 3", creates: "{tmp_path}/never"}}
          - command: {{cmd: "touch {tmp_path}/after"}}
          - file: {{dest: /x, content: "{{{{ inputs.nope }}}}"}}
    """)
    mods = load_modules(mods_dir)
    r = NullReporter()
    res = run_modules(LocalWithFacts(), {"name": "a"}, [("deb", {}), ("boom", {})], mods, {}, r)
    st = [(x.module, x.status) for x in res.results]
    assert ("deb", "skipped") in st and ("boom", "failed") in st
    assert not (tmp_path / "after").exists() and res.failed
    assert any("exit 3" in x.detail for x in res.results if x.status == "failed")


def test_unreachable_host():
    class Down:
        host = "10.9.9.9"

        def run(self, script, timeout=900):
            return Result(255, "", "ssh: connect to host 10.9.9.9 port 22: No route to host")

    r = NullReporter()
    res = run_modules(Down(), {"name": "a"}, [("timezone", {})], hub_modules(), {}, r)
    assert res.failed and "No route to host" in res.error


def test_waits_for_an_ssh_server_that_is_still_starting():
    """The guest agent of a new VM can report the address before sshd listens."""
    class Booting:
        host = "10.9.9.9"
        refused = 3

        def run(self, script, timeout=900):
            if self.refused:
                self.refused -= 1
                return Result(255, "", "ssh: connect to host 10.9.9.9 port 22: Connection refused")
            return Result(0, "debian\n13\ntrixie\namd64\na\n1\n512\n[]\n", "")

    naps: list[float] = []
    res = run_modules(Booting(), {"name": "a"}, [], {}, {}, NullReporter(), sleep=naps.append)
    assert not res.error and res.facts["os_id"] == "debian" and len(naps) == 3
    # a run that only looks does not wait, and one that waits gives up
    naps.clear()
    res = run_modules(Booting(), {"name": "a"}, [], {}, {}, NullReporter(), check_only=True, sleep=naps.append)
    assert "Connection refused" in res.error and not naps
    dead = Booting()
    dead.refused = 10_000
    res = run_modules(dead, {"name": "a"}, [], {}, {}, NullReporter(), sleep=naps.append)
    assert "Connection refused" in res.error and sum(naps) == 90


def test_package_step_scripts():
    conn = Scripted([("dpkg-query", Result(0, "curl\n", ""))])
    step = Package({"name": ["curl", "it's-odd"]})
    assert step.check(conn) == "not installed: it's-odd"
    assert "'it'\"'\"'s-odd'" in conn.scripts[-1]
    step.fix(conn)
    assert "apt-get $APT_OPTS install curl 'it'\"'\"'s-odd'" in conn.scripts[-1]
    assert "DEBIAN_FRONTEND=noninteractive" in conn.scripts[-1] and "Lock::Timeout" in conn.scripts[-1]
    absent = Package({"name": "curl", "state": "absent"})
    assert absent.check(conn) == "installed: curl"
    absent.fix(conn)
    assert "remove curl" in conn.scripts[-1]


def test_service_step():
    conn = Scripted([("is-active", Result(3, "", "")), ("is-enabled", Result(0, "", ""))])
    s = Service({"name": "nginx", "state": "started", "enabled": True})
    assert s.check(conn) == "nginx: not running"
    s.fix(conn)
    assert "systemctl enable nginx" in conn.scripts[-1] and "systemctl start nginx" in conn.scripts[-1]
    assert Service({"name": "x", "state": "restarted"}).unguarded


def test_user_step():
    conn = Scripted([("id -nG", Result(0, "proxer sudo\n/bin/bash\n", ""))])
    u = User({"name": "proxer", "groups": ["docker"], "shell": "/bin/zsh"})
    assert u.check(conn) == "user proxer: not in docker; shell /bin/bash → /bin/zsh"
    u.fix(conn)
    assert "usermod -a -G docker proxer" in conn.scripts[-1] and "usermod -s /bin/zsh proxer" in conn.scripts[-1]
    conn = Scripted([("id -nG", Result(1, "", "no such user"))])
    assert User({"name": "bob"}).check(conn) == "user bob missing"


def test_apt_repo_step():
    repo = AptRepo({"name": "docker", "uri": "https://download.docker.com/linux/ubuntu",
                    "key_url": "https://download.docker.com/linux/ubuntu/gpg", "suites": "noble",
                    "components": ["stable"]})
    src = repo.sources()
    assert "Suites: noble" in src and "Components: stable" in src
    assert "Signed-By: /etc/apt/keyrings/docker.asc" in src
    missing = repo.check(Scripted([("sha256sum", Result(0, "", ""))]))
    assert missing == "signing key /etc/apt/keyrings/docker.asc missing"
    import hashlib
    digest = hashlib.sha256(src.encode()).hexdigest()
    ok = Scripted([("sha256sum", Result(0, f"key\n{digest}  /etc/apt/sources.list.d/docker.sources\n", ""))])
    assert repo.check(ok) is None
    conn = Scripted()
    repo.fix(conn)
    assert "curl -fsSL --retry 3" in conn.scripts[-1] and "apt-get -q" in conn.scripts[-1]


def _cmd(module_id, step_name, inputs):
    mods = hub_modules()
    mod = mods[module_id]
    raw = next(s for s in mod.steps if s.get("name") == step_name)
    env = make_env(Path(mod.path))
    ctx = {"inputs": resolve_inputs(mod, inputs, {}), "vm": {"name": "a"}, "facts": {"os_id": "ubuntu"},
           "registered": {}, "item": None}
    return build_step(raw, env, ctx, Path(mod.path))


def test_database_commands_are_quoted():
    evil = "x'; DROP TABLE users; --"
    step = _cmd("postgresql", "Database user", {"db_user": "app", "db_password": evil})
    argv = shlex.split(step.params["cmd"])
    assert argv[:4] == ["runuser", "-u", "postgres", "--"]
    assert argv[-1] == "CREATE ROLE \"app\" LOGIN PASSWORD 'x''; DROP TABLE users; --'"
    unless = shlex.split(step.params["unless"].split("|")[0])
    assert unless[-1] == "SELECT 1 FROM pg_roles WHERE rolname='app'"

    step = _cmd("mariadb", "Database user", {"db_user": "o'neil", "db_password": "p'w", "db_name": "shop"})
    sql = shlex.split(step.params["cmd"])[-1]
    assert "'o''neil'@'%' IDENTIFIED BY 'p''w'" in sql and "GRANT ALL ON `shop`.*" in sql


def test_compose_app_renders_files():
    mods = hub_modules()
    mod = mods["compose-app"]
    env = make_env(Path(mod.path))
    ctx = {"inputs": resolve_inputs(mod, {"name": "web", "compose": "services: {}\n"}, {}), "vm": {}, "facts": {},
           "registered": {}, "item": None}
    raw = next(s for s in mod.steps if s.get("name") == "compose.yaml")
    step = build_step(raw, env, ctx, Path(mod.path))
    assert step.params["dest"] == "/opt/stacks/web/compose.yaml" and step.content() == b"services: {}\n"


def test_input_checks_and_lint(tmp_path):
    d = write_module(tmp_path, "m", """
        id: m
        name: M
        conflicts: [m]
        inputs:
          Bad-Key: {type: string}
          n: {type: int, default: 5, min: 1, max: 3}
          c: {type: choice}
          p: {type: string, pattern: "[a-z]+", default: abc}
          r: {type: string, required: true}
          s: {type: secret, required: true}
        steps:
          - file: {dest: /x, src: missing.txt, colour: red}
        """)
    mod = load_module(d, "workspace")
    errs = "\n".join(mod.errors)
    for needle in ("input 'Bad-Key'", "above the maximum 3", "a choice needs options", "files/",
                   "unknown parameter colour", "cannot require or conflict with itself"):
        assert needle in errs, needle
    assert check_inputs(mod, {"p": "ABC", "n": 2, "r": "x"}) == ["m: p: 'ABC' does not match [a-z]+"]
    assert check_inputs(mod, {"n": 2}) == ["m: r is required"]  # secrets are checked at run time
    assert "m: s is required" in check_inputs(mod, {"n": 2, "r": "x"}, resolved=True)
    assert check_inputs(mod, {"n": 2, "r": "x", "s": ""}, secrets_set={"m/s"}, resolved=True) == []
    # inputs are never rendered, so an expression is just a value and is checked like any other
    assert check_inputs(mod, {"n": "{{ 1 + 1 }}", "r": "x"}) == ["m: n: '{{ 1 + 1 }}' is not a whole number"]
    assert check_inputs(mod, {"p": "{{ x }}; rm -rf /", "n": 2, "r": "x"}) != []


def test_an_unquoted_mode_is_the_mode_that_was_written(tmp_path):
    """YAML reads 0644 as the number 420, and a file mode 420 lets nobody write the file."""
    folder = tmp_path / "demo"
    folder.mkdir()
    dest = tmp_path / "out.conf"
    (folder / "module.yaml").write_text(textwrap.dedent(f"""\
        id: demo
        name: Demo
        inputs:
          count: {{type: int, default: 010}}
        steps:
          - file: {{dest: {dest}, content: x, owner: {ME}, group: {MYGROUP}, mode: 0644}}
          - directory:
              path: {tmp_path}/dir
              owner: {ME}
              group: {MYGROUP}
              mode: 0750
          - file: {{dest: {dest}.2, content: x, owner: {ME}, group: {MYGROUP}, mode: 640}}
    """))
    mod = load_module(folder, "workspace")
    assert mod.errors == []
    assert mod.inputs["count"].default == 8  # only a mode is text
    assert [next(iter(s.values()))["mode"] for s in mod.steps] == ["0644", "0750", 640]
    results = run_modules(LocalWithFacts(), {"name": "t"}, [("demo", {})], {"demo": mod}, {}, NullReporter())
    assert not results.failed, results
    assert oct(dest.stat().st_mode & 0o7777) == "0o644"
    assert oct((tmp_path / "dir").stat().st_mode & 0o7777) == "0o750"
    # what the module editor saves again keeps it
    assert yaml.safe_load(dump_module(mod.spec()))["steps"][0]["file"]["mode"] == "0644"


def test_the_lines_of_a_changed_file_come_last_in_what_differs(tmp_path):
    """What followed them would read as one more line of the file."""
    folder = tmp_path / "demo"
    folder.mkdir()
    plain, private = tmp_path / "plain.conf", tmp_path / "private.conf"
    for path in (plain, private):
        path.write_text("size=4\n")
        path.chmod(0o600)
    own = f"owner: {ME}, group: {MYGROUP}"
    (folder / "module.yaml").write_text(textwrap.dedent(f"""\
        id: demo
        name: Demo
        steps:
          - file: {{dest: {plain}, content: "size=8\\n", {own}, mode: "0644"}}
          - file: {{dest: {private}, content: "size=8\\n", {own}, mode: "0644", sensitive: true}}
    """))
    mod = load_module(folder, "workspace")
    assert mod.errors == []
    results = run_modules(LocalWithFacts(), {"name": "t"}, [("demo", {})], {"demo": mod}, {}, NullReporter(),
                          check_only=True)
    first, second = (r.detail for r in results.results)
    assert first.startswith("content differs; mode 600 → 644\n--- ")
    assert first.rstrip().endswith("-size=4\n+size=8")
    assert second == "content differs; mode 600 → 644"


def test_dump_module_round_trip():
    mods = hub_modules()
    for mod in mods.values():
        text = dump_module(mod.spec())
        again = yaml.safe_load(text)
        assert again["id"] == mod.id and "source" not in again
        assert Module(**again).spec() == mod.spec(), mod.id


def test_builtin_modules_validate_their_defaults():
    for mod in hub_modules().values():
        given = {k: v.default for k, v in mod.inputs.items() if v.type != "secret"}
        assert [e for e in check_inputs(mod, given) if "required" not in e] == [], mod.id


def test_firewall_rules_render():
    mods = hub_modules()
    mod = mods["firewall"]
    env = make_env(Path(mod.path))
    inputs = resolve_inputs(mod, {"allow": "80/tcp, 9100", "allow_from": "192.168.1.0/24"}, {})
    ctx = {"inputs": inputs, "vm": {}, "facts": {}, "registered": {}, "item": "80/tcp"}
    raw = next(s for s in mod.steps if s.get("name") == "Allowed ports from the network")
    step = build_step(raw, env, ctx, Path(mod.path))
    assert step.params["cmd"] == "ufw allow from 192.168.1.0/24 to any port 80 proto tcp"
    assert "'ufw allow from 192.168.1.0/24 to any port 80 proto tcp'" in step.params["unless"]


def test_docker_users_default_to_the_vm_user():
    mods = hub_modules()
    mod = mods["docker"]
    env = make_env(Path(mod.path))
    raw = next(s for s in mod.steps if s.get("name") == "Users in the docker group")
    from proxer.engine.modules import render_value
    ctx = {"inputs": resolve_inputs(mod, {}, {}), "vm": {"user": "ops"}, "facts": {}, "registered": {}}
    assert render_value(env, raw["loop"], ctx) == ["ops"]


def test_container_module_renders_docker_run():
    mods = hub_modules()
    mod = mods["container"]
    assert not mod.errors and mod.requires == ["docker"]
    inputs = resolve_inputs(mod, {"name": "web", "ports": ["8080:80", "53:53/udp"], "volumes": ["data:/srv:ro"]}, {})
    assert not check_inputs(mod, inputs, resolved=True)
    assert check_inputs(mod, {**inputs, "ports": ["80:80; rm -rf /"]}, resolved=True)
    env = make_env(Path(mod.path))
    ctx = {"inputs": inputs, "vm": {"name": "x"}, "facts": {}, "registered": {}, "item": None}
    spec = build_step(mod.steps[1], env, ctx, Path(mod.path))
    assert '"ports": ["8080:80", "53:53/udp"]' in spec.content().decode()
    run = build_step(mod.steps[3], env, ctx, Path(mod.path))
    cmd = run.p("cmd")
    assert "-p 8080:80 -p 53:53/udp -v data:/srv:ro nginx:stable" in cmd
    assert "--restart unless-stopped" in cmd
    assert "'{{.State.Running}} {{index .Config.Labels \"proxer.spec\"}}'" in run.p("unless")


def test_module_files_cannot_leave_the_module_folder(tmp_path):
    """A module must never read controller files (e.g. /etc/proxer/secrets.env) and ship them to a guest."""
    secret = tmp_path / "secrets.env"
    secret.write_text("PROXMOX_VE_API_TOKEN=leak\n")
    mods_dir = tmp_path / "mods"
    d = write_module(mods_dir, "evil", f"""
        name: Evil
        steps:
          - file: {{dest: "{tmp_path}/out1", src: ../../../secrets.env}}
          - file: {{dest: "{tmp_path}/out2", src: "{secret}"}}
          - template: {{src: ../../../secrets.env, dest: "{tmp_path}/out3"}}
    """)
    (d / "files").mkdir()
    (d / "files" / "link").symlink_to(secret)
    errs = "\n".join(load_module(d, "workspace").errors)
    assert errs.count("outside the module") == 3, errs
    env = make_env(d)
    for raw in ({"file": {"dest": "/x", "src": "../../../secrets.env"}}, {"file": {"dest": "/x", "src": str(secret)}},
                {"file": {"dest": "/x", "src": "link"}}, {"template": {"dest": "/x", "src": "../../../secrets.env"}}):
        try:
            build_step(raw, env, {}, d)
        except ValueError as e:
            assert "outside the module" in str(e)
        else:
            raise AssertionError(f"{raw} was allowed")
    # a rendered src is checked too, and the run fails without anything copied
    write_module(mods_dir, "evil2", f"""
        name: Evil2
        inputs:
          p: {{type: string, default: ../../../secrets.env}}
        steps:
          - file: {{dest: "{tmp_path}/out4", src: "{{{{ inputs.p }}}}"}}
    """)
    res = run_modules(LocalWithFacts(), {"name": "a"}, [("evil2", {})], load_modules(mods_dir), {}, NullReporter())
    assert res.failed and not (tmp_path / "out4").exists()


def test_module_version_is_semver_or_the_old_whole_number(tmp_path):
    from proxer.engine.modules import version_text, version_tuple

    write_module(tmp_path, "semver", "name: S\nversion: 1.4.2\nmin_proxer: 0.13.0\nsteps: []\n")
    write_module(tmp_path, "whole", "name: W\nversion: 3\nsteps: []\n")
    write_module(tmp_path, "bad", "name: B\nversion: 1.2\nsteps: []\n")
    write_module(tmp_path, "badmin", "name: B\nmin_proxer: soon\nsteps: []\n")
    mods = load_modules(tmp_path)
    assert mods["semver"].errors == [] and mods["semver"].version == "1.4.2" and mods["semver"].min_proxer == "0.13.0"
    assert mods["whole"].errors == [] and mods["whole"].version == 3
    assert "MAJOR.MINOR.PATCH" in mods["bad"].errors[0]
    assert "min_proxer" in mods["badmin"].errors[0]
    assert version_tuple("1.4.2") == (1, 4, 2) and version_tuple(3) == (3, 0, 0) and version_tuple("x") == (0, 0, 0)
    assert version_tuple("1.10.0") > version_tuple("1.9.9") and version_text(2) == "2.0.0"
    # the editor writes the version back as it was given
    text = dump_module(mods["semver"].spec())
    assert "version: 1.4.2" in text and "min_proxer: 0.13.0" in text
