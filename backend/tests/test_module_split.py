"""One module per concern: the modules that replaced `base` and the all-in-one `router`, the migration of
workspaces that still name the old ones, and the monitoring, sudo, apt and log modules."""
import base64
import configparser
import re
import shutil
from pathlib import Path

import pytest
import testhub
import yaml
from testhub import hub_modules

from proxer.engine import NullReporter
from proxer.engine.modules import (
    build_step,
    check_inputs,
    make_env,
    order_modules,
    plan_lines,
    resolve_inputs,
    run_modules,
    vm_context,
)
from proxer.engine.ssh import Result
from proxer.models import LEGACY_BASELINE_MODULES, VM, Baseline, Host
from proxer.store import Store, split_selections

BASE = list(LEGACY_BASELINE_MODULES)  # the base setup: what `base` was split into, the hub's set `base`
ADDED = ["apt", "unattended-upgrades", "sudo", "journald", "logrotate", "timezone", "qemu-guest-agent",
         "ssh-hardening", "node-exporter", "prometheus", "grafana", "portainer"]
FACTS = {"os_id": "debian", "os_version": "13", "codename": "trixie", "arch": "amd64", "hostname": "web01",
         "cpus": 2, "memory_mb": 2048, "interfaces": []}


def ctx(mid, given=None, vm=None, secrets=None):
    mod = hub_modules()[mid]
    return mod, {"inputs": resolve_inputs(mod, given or {}, secrets or {}),
                 "vm": vm_context(vm or VM(name="web01"), "10.0.0.5", {}, [mid]), "facts": FACTS,
                 "registered": {}, "item": None}


def render(mid, tpl, given=None, **kw):
    mod, c = ctx(mid, given, **kw)
    return make_env(Path(mod.path)).get_template(tpl).render(**c)


def step(mid, name, given=None, **kw):
    mod, c = ctx(mid, given, **kw)
    raw = next(s for s in mod.steps if s.get("name") == name)
    return build_step(raw, make_env(Path(mod.path)), c, Path(mod.path))


class Guest:
    """Answers the facts script; everything else succeeds with no output. Keeps what was written."""
    host = "web01"

    def __init__(self):
        self.scripts: list[str] = []

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if "/etc/os-release" in script:
            return Result(0, "debian\n13\ntrixie\namd64\nweb01\n2\n2048\n[]\n", "")
        if "id -nG" in script:
            return Result(0, "proxer sudo\n/bin/bash\n", "")
        return Result(0, "", "")

    def files(self) -> str:
        blobs = re.findall(r"printf '%s' '?([A-Za-z0-9+/=]{20,})'? \| base64 -d", "\n".join(self.scripts))
        return "\n".join(base64.b64decode(b).decode() for b in blobs)


# --- the catalog ------------------------------------------------------------------------------------
@pytest.mark.parametrize("mid", ADDED)
def test_modules_lint_and_preview(mid):
    mod = hub_modules()[mid]
    assert mod.errors == [] and mod.source == "workspace"
    assert mod.notes and mod.category and mod.icon
    for key, spec in mod.inputs.items():
        assert spec.label, f"{mid}.{key} has no label"
    assert check_inputs(mod, {}) == []
    lines = plan_lines(mod, resolve_inputs(mod, {}, {}), vm_context(VM(name="web01"), None, {}, [mid]))
    assert lines and not any("!" in x for x in lines), lines


def test_base_and_the_all_in_one_router_are_gone():
    mods = hub_modules()
    assert "base" not in mods
    assert Baseline().modules == [] and testhub.set_modules("base") == BASE  # a new baseline is empty
    assert all(i in mods for i in BASE)
    # the base setup still runs first, before a firewall, Docker or an application
    order, warn = order_modules(["nginx", "docker", "firewall", *reversed(BASE)], mods)
    assert warn == [] and set(order[:len(BASE)]) == set(BASE) and order[len(BASE):] == ["firewall", "docker", "nginx"]
    assert mods["portainer"].requires == ["docker"]
    for mid in ("router-firewall", "port-forward"):
        assert mods[mid].requires == ["router"]


@pytest.mark.parametrize("mids", [BASE, ["sudo", "logrotate"], ["node-exporter", "prometheus", "grafana"],
                                  ["docker", "portainer"]])
def test_modules_run_end_to_end_on_a_fake_guest(mids):
    conn = Guest()
    res = run_modules(conn, vm_context(VM(name="web01"), "10.0.0.5"), [(m, {}) for m in mids], hub_modules(), {},
                      NullReporter())
    assert not res.failed, [r.to_dict() for r in res.results if r.status == "failed"]
    assert {r.module for r in res.results} == set(mids) - {"disks"}  # no data disks: nothing to do there


# --- the base setup, module by module -------------------------------------------------------------------
def test_base_setup_writes_what_the_base_module_wrote():
    """Same files, same settings as the single `base` module had with its defaults."""
    conn = Guest()
    res = run_modules(conn, vm_context(VM(name="web01"), "10.0.0.5"), [(m, {}) for m in BASE], hub_modules(), {},
                      NullReporter())
    assert not res.failed
    joined, files = "\n".join(conn.scripts), conn.files()
    for path in ("/etc/apt/apt.conf.d/20auto-upgrades", "/etc/apt/apt.conf.d/52proxer-unattended-upgrades",
                 "/etc/ssh/sshd_config.d/10-proxer.conf", "/etc/systemd/journald.conf.d/10-proxer.conf"):
        assert path in joined
    assert "qemu-guest-agent" in joined and "= Europe/Berlin ]" in joined
    assert re.search(r"install .*curl htop vim", joined) and "unattended-upgrades" in joined
    assert "apt-get -y -q -o DPkg::Lock::Timeout=600 -o Dpkg::Options::=--force-confold upgrade" not in joined
    for line in ('APT::Periodic::Unattended-Upgrade "1";', 'Unattended-Upgrade::Automatic-Reboot "false";',
                 'Unattended-Upgrade::Automatic-Reboot-Time "04:00";',
                 'Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";',
                 "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password",
                 "[Journal]\nSystemMaxUse=500M"):
        assert line in files, line
    assert "Origins-Pattern" not in files and "Remove-Unused-Dependencies" not in files


def test_switches_of_the_base_setup():
    assert step("unattended-upgrades", "Unattended upgrades", {"enabled": False}).p("state") == "absent"
    assert step("unattended-upgrades", "Daily update schedule", {"enabled": False}).p("state") == "absent"
    assert step("ssh-hardening", "SSH hardening", {"enabled": False}).p("state") == "absent"
    out = render("unattended-upgrades", "52proxer-unattended-upgrades.j2", {
        "auto_reboot": True, "reboot_time": "03:30", "all_updates": True, "blacklist": ["docker-ce", "linux-"],
        "mail": "ops@example.org", "remove_unused_dependencies": True})
    assert 'Automatic-Reboot "true";' in out and 'Automatic-Reboot-Time "03:30";' in out
    assert 'Origins-Pattern:: "origin=*";' in out and 'Package-Blacklist:: "linux-";' in out
    assert 'Mail "ops@example.org";' in out and 'MailReport "only-on-error";' in out
    assert 'Remove-Unused-Dependencies "true";' in out
    assert check_inputs(hub_modules()["unattended-upgrades"], {"reboot_time": "25:00"})
    assert check_inputs(hub_modules()["timezone"], {"timezone": "a b"})
    # a physical host keeps its initramfs and gets no guest agent
    mod, c = ctx("qemu-guest-agent", vm=Host(name="pi", address="10.0.0.9"))
    assert all("skipped: when" in x for x in plan_lines(mod, c["inputs"], c["vm"]))


def test_journald_only_writes_what_is_set():
    assert render("journald", "journald.conf.j2").strip().splitlines()[1:] == ["[Journal]", "SystemMaxUse=500M"]
    out = render("journald", "journald.conf.j2", {"max_use": "", "retention": "2week", "storage": "volatile",
                                                  "compress": False, "forward_to_syslog": True, "keep_free": "1G"})
    assert "SystemMaxUse" not in out
    for line in ("MaxRetentionSec=2week", "Storage=volatile", "Compress=no", "ForwardToSyslog=yes",
                 "SystemKeepFree=1G"):
        assert line in out
    # every field empty: the file goes (as with `journal_max: ""` of the base module)
    mod, c = ctx("journald", {"max_use": ""})
    lines = plan_lines(mod, c["inputs"], c["vm"])
    assert "skipped" in lines[0] and "skipped" not in lines[1]
    assert check_inputs(mod, {"max_use": "lots"})


def test_apt_proxy_sources_and_removed_packages():
    s = step("apt", "APT proxy", {"proxy": "http://apt-cache.lab:3142"})
    assert s.p("state") == "present" and 'Acquire::http::Proxy "http://apt-cache.lab:3142";' in s.p("content")
    assert step("apt", "APT proxy").p("state") == "absent"
    assert step("apt", "Recommended packages", {"install_recommends": False}).p("state") == "present"
    line = "deb [signed-by=/etc/apt/keyrings/x.asc] https://apt.example.org stable main"
    s = step("apt", "Extra package sources", {"sources": f"# mine\n{line}\n"})
    assert s.p("state") == "present" and s.p("content").splitlines()[1:] == [line]
    assert step("apt", "Extra package sources").p("state") == "absent"
    assert step("apt", "Removed packages", {"absent": ["nano"]}).p("state") == "absent"
    mod = hub_modules()["apt"]
    assert check_inputs(mod, {"sources": line}) == []
    for bad in ("deb https://x.org stable main; rm -rf /", "rpm https://x.org stable", "deb file:///tmp x"):
        assert check_inputs(mod, {"sources": bad}), bad
    assert check_inputs(mod, {"proxy": "http://cache.lab:3142\"; x"})
    assert check_inputs(mod, {"packages": ["curl; id"]})


def test_logrotate_rules():
    out = render("logrotate", "proxer.j2", {"paths": ["/var/log/myapp/*.log", "/srv/x.log"], "paths_max_size": "100M",
                                            "copytruncate": True, "paths_frequency": "daily", "paths_rotate": 14})
    assert out.splitlines()[1] == "/var/log/myapp/*.log /srv/x.log {" and out.rstrip().endswith("}")
    for line in ("\tdaily", "\trotate 14", "\tmaxsize 100M", "\tcompress", "\tcopytruncate", "\tmissingok"):
        assert line in out.splitlines()
    assert "compress" not in render("logrotate", "proxer.j2", {"paths": ["/x.log"], "compress": False})
    assert step("logrotate", "Compression", {"compress": False}).p("line") == "#compress"
    assert step("logrotate", "How often", {"frequency": "monthly"}).p("line") == "monthly"
    assert check_inputs(hub_modules()["logrotate"], {"paths": ["/var/log/x.log { }"]})


# --- sudo -----------------------------------------------------------------------------------------------
def test_sudo_rules_keep_proxer_in():
    out = render("sudo", "sudoers.j2", {
        "admins": ["alice", "%ops", "bob"], "nopasswd_admins": ["bob", "proxer"], "log_commands": True,
        "rules": "# restart only\ndeploy ALL=(root) NOPASSWD: /usr/bin/systemctl restart myapp\n",
        "timestamp_timeout": 0})
    lines = out.splitlines()
    assert "alice ALL=(ALL:ALL) ALL" in lines and "%ops ALL=(ALL:ALL) ALL" in lines
    assert "bob ALL=(ALL:ALL) NOPASSWD: ALL" in lines and "bob ALL=(ALL:ALL) ALL" not in lines
    assert "deploy ALL=(root) NOPASSWD: /usr/bin/systemctl restart myapp" in lines
    assert "Defaults timestamp_timeout=0" in lines and 'Defaults logfile="/var/log/sudo.log"' in lines
    assert lines[-1] == "proxer ALL=(ALL:ALL) NOPASSWD: ALL" and lines.count(lines[-1]) == 1  # always, and last
    root = render("sudo", "sudoers.j2", vm=VM(name="web01", user="root"))
    assert "NOPASSWD" not in root and "Defaults use_pty" in root
    assert "Defaults !use_pty" in render("sudo", "sudoers.j2", {"use_pty": False})
    assert check_inputs(hub_modules()["sudo"], {"admins": ["Alice Smith"]})
    # never written straight into /etc/sudoers.d: staged, checked by visudo, then moved
    mod = hub_modules()["sudo"]
    assert step("sudo", "New sudo rules").p("dest") == "/etc/proxer/60-proxer-sudo.new"
    cmd = step("sudo", "sudo rules checked and in place").p("cmd")
    assert cmd.index("visudo -cf") < cmd.index("/etc/sudoers.d/60-proxer-sudo") and "exit 1" in cmd
    assert not any("sudoers.d" in str(s.get("file", {}).get("dest", "")) for s in mod.steps)


# --- monitoring -----------------------------------------------------------------------------------------
def test_node_exporter_arguments():
    assert 'ARGS="--web.listen-address=:9100"' in step("node-exporter", "Settings").p("content")
    args = step("node-exporter", "Settings", {"port": 9200, "listen_address": "10.0.0.5", "collectors": ["systemd"],
                                              "disabled_collectors": ["wifi"]}).p("content")
    assert 'ARGS="--web.listen-address=10.0.0.5:9200 --collector.systemd --no-collector.wifi"' in args
    mod = hub_modules()["node-exporter"]
    assert check_inputs(mod, {"collectors": ["x --web.config.file=/etc/shadow"]})
    assert check_inputs(mod, {"extra_args": 'a" ; id "'})  # read by systemd (EnvironmentFile), never by a shell
    assert check_inputs(mod, {"extra_args": "--collector.filesystem.mount-points-exclude=^/(dev|proc)($|/)"}) == []


def test_prometheus_config_is_valid_yaml():
    cfg = yaml.safe_load(render("prometheus", "prometheus.yml.j2", {
        "node_targets": ["web01.lab", "10.0.0.6:9101"], "scrape_interval": "30s", "alertmanagers": ["127.0.0.1:9093"],
        "jobs": "docker=10.0.0.5:9323,10.0.0.6:9323\n# comment\nkuma=/metrics/x=10.0.0.7:3001",
        "rule_files": ["/etc/prometheus/rules/*.yml"],
        "extra_scrape_configs": "- job_name: extra\n  static_configs:\n    - targets: ['10.0.0.9:9000']"}))
    assert cfg["global"] == {"scrape_interval": "30s", "evaluation_interval": "30s"}
    jobs = {j["job_name"]: j for j in cfg["scrape_configs"]}
    assert list(jobs) == ["prometheus", "node", "docker", "kuma", "extra"]
    assert jobs["node"]["static_configs"][0]["targets"] == ["web01.lab:9100", "10.0.0.6:9101"]  # 9100 when left out
    assert jobs["docker"]["static_configs"][0]["targets"] == ["10.0.0.5:9323", "10.0.0.6:9323"]
    assert jobs["kuma"]["metrics_path"] == "/metrics/x" and jobs["extra"]["static_configs"][0]["targets"]
    assert cfg["alerting"]["alertmanagers"][0]["static_configs"][0]["targets"] == ["127.0.0.1:9093"]
    assert cfg["rule_files"] == ["/etc/prometheus/rules/*.yml"]
    assert yaml.safe_load(render("prometheus", "prometheus.yml.j2", {"scrape_self": False}))["scrape_configs"] == []
    args = step("prometheus", "Start options", {"retention": "30d", "retention_size": "10GB", "port": 9091,
                                                "external_url": "https://prom.lab"}).p("content")
    assert "--web.listen-address=:9091 --storage.tsdb.retention.time=30d --storage.tsdb.retention.size=10GB" in args
    assert "--web.external-url=https://prom.lab" in args
    mod = hub_modules()["prometheus"]
    assert check_inputs(mod, {"jobs": "bad job=10.0.0.1:1"}) and check_inputs(mod, {"node_targets": ["a b"]})
    assert check_inputs(mod, {"retention": "forever"}) and check_inputs(mod, {"external_url": 'x" --y'})
    # promtool checks the new file before it replaces the running one
    cmd = step("prometheus", "Configuration checked and in place").p("cmd")
    assert cmd.index("promtool check config") < cmd.index("install -m 0644")


def test_grafana_settings_and_data_source():
    ini = configparser.ConfigParser()
    ini.read_string(render("grafana", "grafana.ini.j2", {
        "port": 3001, "domain": "grafana.lab", "root_url": "https://grafana.lab/", "anonymous": True,
        "listen_address": "127.0.0.1"}, secrets={"admin_password": "s3cret-pw"}))
    assert ini["server"]["http_port"] == "3001" and ini["server"]["http_addr"] == "127.0.0.1"
    assert ini["server"]["domain"] == "grafana.lab" and ini["server"]["root_url"] == "https://grafana.lab/"
    assert ini["security"]["admin_user"] == "admin" and "s3cret-pw" in ini["security"]["admin_password"]
    assert ini["auth.anonymous"]["enabled"] == "true" and ini["users"]["allow_sign_up"] == "false"
    assert "admin_password" not in render("grafana", "grafana.ini.j2")  # empty: Grafana's own first login
    mod = hub_modules()["grafana"]
    assert mod.inputs["admin_password"].type == "secret"
    settings = next(s for s in mod.steps if s.get("name") == "Settings")["template"]
    assert settings["sensitive"] is True and settings["mode"] == "0640"  # the password never shows in a diff
    ds = yaml.safe_load(step("grafana", "Prometheus data source", {"prometheus_url": "http://127.0.0.1:9090"})
                        .p("content"))["datasources"][0]
    assert ds["type"] == "prometheus" and ds["url"] == "http://127.0.0.1:9090" and ds["isDefault"]
    assert step("grafana", "Grafana", {"edition": "enterprise"}).p("name") == "grafana-enterprise"
    assert check_inputs(mod, {"plugins": ["x; id"]}) and check_inputs(mod, {"prometheus_url": "ftp://x"})


def test_portainer_server_and_agent():
    server = yaml.safe_load(render("portainer", "compose.yaml.j2", {"http_port": 9000, "listen_address": "10.0.0.5"}))
    svc = server["services"]["portainer"]
    assert svc["image"] == "portainer/portainer-ce:lts" and svc["restart"] == "unless-stopped"
    assert svc["ports"] == ["10.0.0.5:9443:9443", "10.0.0.5:9000:9000"]
    assert "/var/run/docker.sock:/var/run/docker.sock" in svc["volumes"] and "./data:/data" in svc["volumes"]
    plain = yaml.safe_load(render("portainer", "compose.yaml.j2"))["services"]["portainer"]
    assert plain["ports"] == ["9443:9443"]  # HTTP and the edge tunnel are off unless asked for
    agent = yaml.safe_load(render("portainer", "compose.yaml.j2", {"mode": "agent", "version": "2.33.1"}))
    assert list(agent["services"]) == ["agent"] and agent["services"]["agent"]["image"] == "portainer/agent:2.33.1"
    assert agent["services"]["agent"]["ports"] == ["9001:9001"]
    ee = yaml.safe_load(render("portainer", "compose.yaml.j2", {"edition": "ee"}))
    assert ee["services"]["portainer"]["image"] == "portainer/portainer-ee:lts"
    assert check_inputs(hub_modules()["portainer"], {"version": "lts; id"})
    _, warn = order_modules(["portainer"], hub_modules())
    assert warn == ["'portainer' expects 'docker' on the same VM"]


# --- migration of older workspaces ---------------------------------------------------------------------
def test_split_selections_base():
    old = [{"id": "base", "inputs": {"timezone": "UTC", "extra_packages": ["git"], "upgrade": True,
                                     "unattended_upgrades": False, "auto_reboot": True, "reboot_time": "03:00",
                                     "ssh_hardening": False, "journal_max": ""}},
           {"id": "nginx", "inputs": {"server_name": "x"}}]
    assert split_selections(old) == [
        {"id": "disks"},
        {"id": "qemu-guest-agent"},
        {"id": "timezone", "inputs": {"timezone": "UTC"}},
        {"id": "apt", "inputs": {"packages": ["git"], "upgrade": True}},
        {"id": "unattended-upgrades", "inputs": {"enabled": False, "auto_reboot": True, "reboot_time": "03:00"}},
        {"id": "ssh-hardening", "inputs": {"enabled": False}},
        {"id": "journald", "inputs": {"max_use": ""}},
        {"id": "nginx", "inputs": {"server_name": "x"}}]
    # an entry without values overrides the baseline with every default, as `base` did: all six stay listed
    assert [s["id"] for s in split_selections([{"id": "base"}])] == BASE
    assert split_selections(split_selections(old)) == split_selections(old)  # running it again changes nothing
    # a module the list already sets itself keeps its own entry
    mixed = split_selections([{"id": "base"}, {"id": "timezone", "inputs": {"timezone": "UTC"}}])
    assert [s["id"] for s in mixed].count("timezone") == 1
    assert {"id": "timezone", "inputs": {"timezone": "UTC"}} in mixed
    # every input the base module had is carried over, and only to inputs that exist
    mods = hub_modules()
    for sel in split_selections(old):
        assert set(sel.get("inputs", {})) <= set(mods[sel["id"]].inputs), sel


def test_split_selections_router():
    full = {"wan": "0", "lan": "2", "nat": False, "dhcp": True, "dhcp_start": "10.10.0.50", "dhcp_end": "10.10.0.60",
            "dhcp_lease": "1d", "dhcp_gateway": "", "dhcp_dns": [], "static_leases": ["bc:24:11:aa:bb:cc=10.10.0.20"],
            "dns_forwarder": True, "upstream_dns": ["1.1.1.1"], "local_domain": "lab.internal", "firewall": True,
            "trust_lan": False, "input_allow": ["80/tcp"], "allow_from_wan": ["192.168.1.20/32"],
            "port_forwards": ["8080/tcp=10.10.0.10:80"]}
    out = {s["id"]: s.get("inputs", {}) for s in split_selections([{"id": "router", "inputs": full}])}
    assert list(out) == ["router", "dns-forwarder", "dhcp-server", "router-firewall", "port-forward"]
    assert out["router"] == {"wan": "0", "lan": "2", "nat": False}
    assert out["dns-forwarder"] == {"interface": "2", "upstream": ["1.1.1.1"], "local_domain": "lab.internal"}
    assert out["dhcp-server"] == {"interface": "2", "start": "10.10.0.50", "end": "10.10.0.60", "lease": "1d",
                                  "gateway": "", "dns": [], "static_leases": ["bc:24:11:aa:bb:cc=10.10.0.20"]}
    assert out["router-firewall"] == {"wan": "0", "lan": "2", "trust_lan": False, "input_allow": ["80/tcp"],
                                      "allow_from_wan": ["192.168.1.20/32"]}
    assert out["port-forward"] == {"wan": "0", "lan": "2", "forwards": ["8080/tcp=10.10.0.10:80"]}
    mods = hub_modules()
    for mid, inputs in out.items():
        assert set(inputs) <= set(mods[mid].inputs) and check_inputs(mods[mid], inputs) == [], mid

    # only what was switched on becomes a module; the switches themselves are gone
    nat_only = split_selections([{"id": "router", "inputs": {"dhcp": False, "dns_forwarder": False, "firewall": False,
                                                             "port_forwards": [], "nat": True}}])
    assert nat_only == [{"id": "router", "inputs": {"nat": True}}]
    # DHCP without the forwarder handed out the upstream servers: now written down
    dhcp = split_selections([{"id": "router", "inputs": {"dhcp": True, "upstream_dns": ["1.1.1.1#53", "9.9.9.9"]}}])
    assert dhcp[1] == {"id": "dhcp-server", "inputs": {"dns": ["1.1.1.1", "9.9.9.9"]}}
    # the new, smaller router module is left alone (also on every later start)
    new = [{"id": "router", "inputs": {"wan": "0", "lan": "1"}}, {"id": "dhcp-server"}]
    assert split_selections(new) == new and split_selections([{"id": "router"}]) == [{"id": "router"}]


def _old_workspace(root: Path) -> Store:
    st = Store(root)
    st.init()
    for d in (root / "modules").iterdir():  # up to 0.12 the modules were part of Proxer, not of the workspace
        if d.is_dir():
            shutil.rmtree(d)
    w = lambda rel, data: (root / rel).write_text(yaml.safe_dump(data, sort_keys=False))  # noqa: E731
    w("baseline.yaml", {"enabled": True, "modules": [{"id": "base", "inputs": {"timezone": "UTC"}},
                                                    {"id": "node-exporter"}], "exclude": []})
    w("vms/web01.yaml", {"name": "web01", "image": "debian-13", "modules": [
        {"id": "base", "inputs": {"journal_max": "1G", "extra_packages": ["git"]}}, {"id": "nginx"}]})
    w("vms/router01.yaml", {"name": "router01", "image": "debian-13", "networks": [{}, {
        "bridge": "vmbr1", "mode": "static", "address": "10.10.0.1/24"}], "modules": [
        {"id": "router", "inputs": {"dhcp": True, "firewall": True, "port_forwards": ["8080=10.10.0.10:80"]}}]})
    w("vms/plain.yaml", {"name": "plain", "image": "debian-13", "modules": [{"id": "docker"}]})
    (root / "hosts").mkdir(exist_ok=True)
    w("hosts/pi.yaml", {"name": "pi", "address": "10.0.0.9", "modules": [{"id": "base"}]})
    w("jobs/nightly.yaml", {"id": "nightly", "stages": [{"name": "s", "steps": [
        {"name": "base", "action": "configure", "modules": [{"id": "base", "inputs": {"upgrade": True}}]},
        {"name": "all", "action": "configure"}]}]})
    w("images/debian-13.yaml", {**yaml.safe_load((root / "images/debian-13.yaml").read_text()),
                                "vm_defaults": {"modules": ["base", "docker"]}})
    (root / "vms/broken.yaml").write_text("modules: [1, {id: base\n")
    st.commit("a workspace from 0.11")
    return st


def test_old_workspace_is_migrated_on_start(tmp_path):
    st = _old_workspace(tmp_path / "ws")
    before = (tmp_path / "ws/vms/plain.yaml").read_text()
    assert st.migrate_split_modules() == ["baseline.yaml", "vms/router01.yaml", "vms/web01.yaml", "hosts/pi.yaml",
                                          "jobs/nightly.yaml", "images/debian-13.yaml"]
    assert "one module per concern" in st.history(1)[0]["subject"]
    assert st.migrate_split_modules() == [] and st.init() is None  # nothing left to do on later starts

    b = st.load_baseline()
    assert [m.id for m in b.modules] == [*BASE, "node-exporter"]
    assert b.modules[2].inputs == {"timezone": "UTC"} and b.enabled
    web = st.get_vm("web01")
    assert [m.id for m in web.modules] == [*BASE, "nginx"]
    assert web.modules[3].inputs == {"packages": ["git"]} and web.modules[6].inputs == {"max_use": "1G"}
    router = st.get_vm("router01")
    assert [m.id for m in router.modules] == ["router", "dhcp-server", "router-firewall", "port-forward"]
    assert router.modules[3].inputs == {"forwards": ["8080=10.10.0.10:80"]}
    assert [m.id for m in st.get_host("pi").modules] == BASE
    steps = st.get_jobdef("nightly").stages[0].steps
    assert [m.id for m in steps[0].modules] == BASE and steps[0].modules[3].inputs == {"upgrade": True}
    assert steps[1].modules is None
    assert st.get_image("debian-13").vm_defaults.modules == [*BASE, "docker"]
    assert (tmp_path / "ws/vms/plain.yaml").read_text() == before  # nothing to change: not rewritten
    assert "id: base" in (tmp_path / "ws/vms/broken.yaml").read_text()  # a file that does not load stays

    # what runs on the machines: every module exists, and a machine with its own entries still overrides
    testhub.install_modules(tmp_path / "ws")
    mods = st.modules()
    for vm in st.list_machines():
        ids = [i for i, _, _ in st.selections(vm)]
        assert all(i in mods for i in ids) and len(ids) == len(set(ids)), (vm.name, ids)
    # node-exporter comes from the baseline, the rest is the machine's own
    assert [src for _, _, src in st.selections(web)] == ["baseline", *["vm"] * (len(BASE) + 1)]
    assert dict((i, inp) for i, inp, _ in st.selections(st.get_vm("plain")))["timezone"] == {"timezone": "UTC"}
    for mid, inputs, _ in st.selections(router):
        assert check_inputs(mods[mid], inputs) == [], mid


def test_a_workspace_with_its_own_base_module_keeps_it(tmp_path):
    st = _old_workspace(tmp_path / "ws")
    own = tmp_path / "ws/modules/base"
    own.mkdir(parents=True)
    (own / "module.yaml").write_text("id: base\nname: My base\nsteps:\n  - package: {name: htop}\n")
    assert st.migrate_split_modules() == ["vms/router01.yaml"]  # the router has no copy in the workspace
    assert [m.id for m in st.load_baseline().modules] == ["base", "node-exporter"]
    assert st.modules()["base"].source == "workspace"


def test_the_set_base_is_the_split_baseline(tmp_path):
    st = Store(tmp_path / "ws")
    st.init()
    data = yaml.safe_load((tmp_path / "ws/baseline.yaml").read_text())
    assert [m["id"] for m in data["modules"]] == BASE
    assert [i for i, _, _ in st.selections(VM(name="web01", image="debian-13"))] == BASE
    assert st.selections(Host(name="pi", address="10.0.0.9")) == []  # a host: baseline off by default
