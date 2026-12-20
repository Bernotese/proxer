"""The router modules (router, router-firewall, port-forward, dhcp-server, dns-forwarder), nfs, ssh, motd and
zsh, the NIC helpers and multi-line input patterns."""
import base64
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from testhub import hub_modules

from proxer.engine import NullReporter
from proxer.engine.modules import (
    NicResolver,
    build_step,
    check_inputs,
    make_env,
    parse_interfaces,
    plan_lines,
    resolve_inputs,
    run_modules,
    vm_context,
)
from proxer.engine.ssh import Result
from proxer.models import VM, Network

ROUTER = ["router", "router-firewall", "port-forward", "dhcp-server", "dns-forwarder"]
NEW = [*ROUTER, "nfs", "ssh", "motd", "zsh"]
IP_J = json.dumps([
    {"ifname": "lo", "address": "00:00:00:00:00:00",
     "addr_info": [{"family": "inet", "local": "127.0.0.1", "prefixlen": 8}]},
    {"ifname": "ens18", "address": "bc:24:11:00:00:01",
     "addr_info": [{"family": "inet", "local": "192.168.1.50", "prefixlen": 24},
                   {"family": "inet6", "local": "fe80::1", "prefixlen": 64}]},
    {"ifname": "ens19", "address": "bc:24:11:00:00:02",
     "addr_info": [{"family": "inet", "local": "10.10.0.1", "prefixlen": 24}]},
])
FACTS = {"os_id": "ubuntu", "os_version": "24.04", "codename": "noble", "arch": "amd64", "hostname": "router01",
         "cpus": 2, "memory_mb": 2048, "interfaces": parse_interfaces(IP_J)}


def router_vm() -> VM:
    return VM(name="router01", vmid=105, networks=[
        Network(mac="BC:24:11:00:00:01"),
        Network(bridge="vmbr1", mode="static", address="10.10.0.1/24"),
    ])


def ctx_for(mod, given, vm=None, facts=None, item=None, modules=None):
    vmd = vm_context(vm or router_vm(), "192.168.1.50",
                     {"net1": "virtio=BC:24:11:00:00:02,bridge=vmbr1"}, ["apt", mod.id, *(modules or [])])
    f = facts or FACTS
    return {"inputs": resolve_inputs(mod, given, {}), "vm": vmd, "facts": f, "registered": {}, "item": item,
            **NicResolver(vmd, f).helpers()}


def render(mid, tpl, given=None, **kw):  # kw: vm, facts, modules (further modules on the machine)
    mod = hub_modules()[mid]
    return make_env(Path(mod.path)).get_template(tpl).render(**ctx_for(mod, given or {}, **kw))


def step(mid, name, given=None, item=None):
    mod = hub_modules()[mid]
    raw = next(s for s in mod.steps if s.get("name") == name)
    return build_step(raw, make_env(Path(mod.path)), ctx_for(mod, given or {}, item=item), Path(mod.path))


@pytest.mark.parametrize("mid", NEW)
def test_new_modules_lint_and_preview(mid):
    mod = hub_modules()[mid]
    assert mod.errors == [] and mod.source == "workspace"
    assert mod.notes and mod.category and mod.icon
    for key, spec in mod.inputs.items():
        assert spec.label, f"{mid}.{key} has no label"
    lines = plan_lines(mod, resolve_inputs(mod, {}, {}), vm_context(router_vm(), None))
    assert lines and not any("!" in x for x in lines), lines


def test_vm_context_cards_and_macs():
    vm = vm_context(router_vm(), "192.168.1.50", {"net0": "virtio=BC:24:11:00:00:01,bridge=vmbr0",
                                                  "net1": "virtio=bc:24:11:00:00:02,bridge=vmbr1"}, ["apt"])
    assert [n["index"] for n in vm["networks"]] == [0, 1]
    assert vm["networks"][1]["mac"] == "BC:24:11:00:00:02" and vm["network"]["index"] == 0
    assert vm["address"] == "192.168.1.50" and vm["all_modules"] == ["apt"] and "ssh_port" in vm
    assert vm["machine_modules"] == ["apt"]


def test_parse_interfaces_and_nic_resolver():
    ifs = parse_interfaces(IP_J)
    assert ifs[1] == {"name": "ens18", "mac": "bc:24:11:00:00:01", "addresses": ["192.168.1.50/24", "fe80::1/64"]}
    assert parse_interfaces("not json") == [] and parse_interfaces("") == []
    vm = vm_context(router_vm(), None, {"net1": "virtio=BC:24:11:00:00:02,bridge=vmbr1"})
    r = NicResolver(vm, {"interfaces": ifs})
    assert r.name(0) == "ens18" and r.name("1") == "ens19" and r.name("eth7") == "eth7"
    assert r.address(1) == "10.10.0.1/24"  # from the spec (static)
    assert r.address(0) == "192.168.1.50/24"  # from the guest
    with pytest.raises(ValueError, match="no network card 2"):
        r.name(2)
    with pytest.raises(ValueError, match="not an interface name"):
        r.name("eth0; rm -rf /")
    # No MAC known: cards in kernel order.
    plain = vm_context(VM(name="a", networks=[Network(), Network()]), None)
    assert NicResolver(plain, {"interfaces": ifs}).name(1) == "ens19"
    # A MAC that the guest does not have is an error, not a guess.
    other = vm_context(VM(name="a", networks=[Network(mac="BC:24:11:FF:FF:FF")]), None)
    with pytest.raises(ValueError, match="cannot find"):
        NicResolver(other, {"interfaces": ifs}).name(0)
    assert NicResolver(vm, {}, preview=True).name(1) == "<nic1>"


def test_facts_include_interfaces():
    from proxer.engine.modules import gather_facts

    class Conn:
        host = "x"

        def run(self, script, timeout=900):
            assert "ip -j addr" in script
            return Result(0, "ubuntu\n24.04\nnoble\namd64\nr\n2\n2048\n" + IP_J + "\n", "")

    f = gather_facts(Conn())
    assert [i["name"] for i in f["interfaces"]] == ["lo", "ens18", "ens19"] and f["cpus"] == 2


def test_text_inputs_check_every_line():
    mod = hub_modules()["nfs"]
    ok = "# media\nnas.lab:/volume1/media /mnt/media\n\n10.0.0.5:/srv/b /mnt/b rw,vers=4.2\n"
    assert check_inputs(mod, {"mounts": ok}) == []
    errs = check_inputs(mod, {"mounts": "nas:/x /mnt/x\nnas:/y relative/path"})
    assert len(errs) == 1 and "line 2" in errs[0]
    assert check_inputs(hub_modules()["ssh"], {"extra_config": "Match User x\n  PasswordAuthentication yes"})


# --- router -------------------------------------------------------------------------------------
def test_router_rules_are_nat_only():
    out = render("router", "router.nft.j2")
    assert "table inet proxer_router\ndelete table inet proxer_router\n" in out
    assert 'oifname "ens18" masquerade' in out
    assert "chain input" not in out and "chain forward" not in out and "prerouting" not in out
    assert "flush ruleset" not in out  # never touches ufw's or anyone else's tables
    assert "masquerade" not in render("router", "router.nft.j2", {"nat": False})
    assert set(hub_modules()["router"].inputs) == {"wan", "lan", "nat"}


def test_router_firewall_rules():
    out = render("router-firewall", "router-firewall.nft.j2", {
        "trust_lan": False, "input_allow": ["80/tcp", "51820/udp"], "allow_from_wan": ["192.168.1.20/32"]})
    assert "table inet proxer_router_fw\ndelete table inet proxer_router_fw\n" in out  # its own table
    assert "policy drop" in out and "tcp dport 22 accept" in out  # SSH is always open
    assert 'iifname "ens19" oifname "ens18" accept' in out
    assert 'iifname "ens18" oifname "ens19" ip saddr 192.168.1.20/32 accept' in out
    assert 'iifname "ens19" udp dport 67 accept' in out and "th dport 53 accept" in out
    assert "tcp dport 80 accept" in out and "udp dport 51820 accept" in out
    assert "ct status dnat accept" in out  # what the port-forward module forwards
    assert "masquerade" not in out and "dnat ip to" not in out and "\n\n\n" not in out
    trusted = render("router-firewall", "router-firewall.nft.j2")
    assert 'iifname "ens19" accept comment "everything from the LAN"' in trusted and "dport 67" not in trusted


def test_router_firewall_follows_the_ssh_port():
    vm = VM(**{**router_vm().model_dump(), "ssh_port": 2222})
    assert "tcp dport 2222 accept" in render("router-firewall", "router-firewall.nft.j2", vm=vm)


def test_port_forward_rules_and_ufw():
    out = render("port-forward", "port-forward.nft.j2", {"forwards": ["8080/tcp=10.10.0.10:80", "53/udp=10.10.0.2"]})
    assert "table inet proxer_portfwd\ndelete table inet proxer_portfwd\n" in out
    assert 'iifname "ens18" tcp dport 8080 dnat ip to 10.10.0.10:80' in out
    assert 'iifname "ens18" udp dport 53 dnat ip to 10.10.0.2:53' in out
    assert "chain" not in render("port-forward", "port-forward.nft.j2")  # no forwards: an empty table
    s = step("port-forward", "ufw allows the port forwards (only when ufw is installed)", item="8080/tcp=10.10.0.10:80")
    assert s.params["cmd"] == "ufw route allow in on ens18 out on ens19 to 10.10.0.10 port 80 proto tcp"
    assert "'ufw route allow in on ens18 out on ens19 to 10.10.0.10 port 80 proto tcp'" in s.params["unless"]
    s = step("router", "ufw allows routing from the LAN to the WAN (only when ufw is installed)")
    assert s.params["cmd"] == "ufw route allow in on ens19 out on ens18"


def test_dhcp_server_config():
    dhcp = render("dhcp-server", "dhcp.conf.j2")
    assert "interface=ens19\nbind-dynamic" in dhcp and "port=0" in dhcp  # no DNS without the forwarder module
    assert "dhcp-range=10.10.0.100,10.10.0.200,255.255.255.0,12h" in dhcp
    assert "dhcp-option=option:router,10.10.0.1" in dhcp
    assert "dhcp-option=option:dns-server,9.9.9.9,1.1.1.1" in dhcp
    assert "no-hosts" not in dhcp and "server=" not in dhcp  # nothing of the DNS forwarder in this file
    both = render("dhcp-server", "dhcp.conf.j2", {
        "static_leases": ["BC:24:11:AA:BB:CC=10.10.0.20=db01", "bc:24:11:aa:bb:cd=10.10.0.21"],
        "start": "10.10.0.50", "end": "10.10.0.60", "lease": "1d"}, modules=["dns-forwarder"])
    # with the DNS forwarder module on the machine: DNS stays on and the machine itself is handed out
    assert "port=0" not in both and "dns-server" not in both
    assert "dhcp-range=10.10.0.50,10.10.0.60,255.255.255.0,1d" in both
    assert "dhcp-host=bc:24:11:aa:bb:cc,10.10.0.20,db01\ndhcp-host=bc:24:11:aa:bb:cd,10.10.0.21\n" in both
    own = render("dhcp-server", "dhcp.conf.j2", {"dns": ["10.10.0.2"], "gateway": "10.10.0.254"})
    assert "dhcp-option=option:dns-server,10.10.0.2" in own and "dhcp-option=option:router,10.10.0.254" in own
    small = VM(name="r", networks=[Network(), Network(bridge="vmbr1", mode="static", address="10.10.0.1/28")])
    assert "dhcp-range=10.10.0.8,10.10.0.14,255.255.255.240" in render("dhcp-server", "dhcp.conf.j2", vm=small)


def test_dns_forwarder_config():
    dns = render("dns-forwarder", "dns.conf.j2")
    assert "interface=ens19\nbind-dynamic" in dns and "port=0" not in dns
    assert "dhcp-range" not in dns and "no-resolv" not in dns  # upstream = the machine's own resolver
    # the machine's own name is its LAN address, not the 127.0.1.1 of its /etc/hosts
    assert "no-hosts\nhost-record=router01,10.10.0.1" in dns
    full = render("dns-forwarder", "dns.conf.j2", {"upstream": ["1.1.1.1"], "local_domain": "lab.internal",
                                                   "cache_size": 5000})
    assert "no-resolv\nserver=1.1.1.1" in full and "cache-size=5000" in full
    assert "local=/lab.internal/\ndomain=lab.internal" in full
    assert "host-record=router01,router01.lab.internal,10.10.0.1\n" in full


def test_machine_modules_do_not_depend_on_what_a_run_executes():
    """A job that runs only dhcp-server on a machine that also has dns-forwarder must not switch DNS off."""
    mods = hub_modules()
    vm = vm_context(router_vm(), "192.168.1.50", {"net1": "virtio=BC:24:11:00:00:02,bridge=vmbr1"},
                    assigned=["router", "dns-forwarder", "dhcp-server"])
    assert vm["machine_modules"] == ["router", "dns-forwarder", "dhcp-server"]

    def written(v):
        conn = Guest()
        res = run_modules(conn, v, [("dhcp-server", {})], mods, {}, NullReporter())
        assert not res.failed
        blobs = re.findall(r"printf '%s' '?([A-Za-z0-9+/=]{40,})'? \| base64 -d", "\n".join(conn.scripts))
        return "\n".join(base64.b64decode(b).decode() for b in blobs)

    assert "dhcp-range=" in written(vm) and "port=0" not in written(vm)
    alone = vm_context(router_vm(), "192.168.1.50", {"net1": "virtio=BC:24:11:00:00:02,bridge=vmbr1"})
    assert "port=0" in written(alone)  # no list from the spec: the run's own modules count


class Guest:
    """Answers the facts script like the router guest; everything else succeeds with no output."""
    host = "router01"

    def __init__(self, rules=None):
        self.scripts: list[str] = []
        self.rules = [*(rules or []), ("id -nG", Result(0, "proxer sudo\n/bin/bash\n", ""))]

    def run(self, script, timeout=900):
        self.scripts.append(script)
        if "/etc/os-release" in script:
            return Result(0, "ubuntu\n24.04\nnoble\namd64\nrouter01\n2\n2048\n" + IP_J + "\n", "")
        for needle, res in self.rules:
            if needle in script:
                return res
        return Result(0, "", "")


@pytest.mark.parametrize("extra", [[], ["dns-forwarder", "dhcp-server", "router-firewall", "port-forward"]])
def test_router_modules_run_end_to_end(extra):
    mods = hub_modules()
    vm = vm_context(router_vm(), "192.168.1.50", {"net1": "virtio=BC:24:11:00:00:02,bridge=vmbr1"})
    conn = Guest()
    sels = [("router", {}), *[(m, {"forwards": ["8080=10.10.0.10:80"]} if m == "port-forward" else {}) for m in extra]]
    res = run_modules(conn, vm, sels, mods, {}, NullReporter())
    assert not res.failed, [r.to_dict() for r in res.results if r.status == "failed"]
    assert {r.module for r in res.results} == {"router", *extra}
    joined = "\n".join(conn.scripts)
    assert "/etc/proxer/router.nft" in joined and "proxer-router" in joined
    if extra:
        assert "apt-get $APT_OPTS install dnsmasq" in joined
        for path in ("/etc/dnsmasq.d/proxer-dns.conf", "/etc/dnsmasq.d/proxer-dhcp.conf",
                     "/etc/proxer/router-firewall.nft", "/etc/proxer/port-forward.nft"):
            assert path in joined
        assert "/etc/dnsmasq.d/proxer-router.conf" in joined  # the old module's file is taken away
    else:
        assert "dnsmasq" not in joined and "router-firewall" not in joined


def test_router_refuses_one_card():
    mods = hub_modules()
    vm = vm_context(VM(name="r", networks=[Network(mac="BC:24:11:00:00:01")]), "192.168.1.50")
    res = run_modules(Guest(), vm, [("router", {})], mods, {}, NullReporter())
    assert res.failed and "no network card 1" in res.results[-1].detail


# --- nfs ------------------------------------------------------------------------------------
def test_nfs_fstab_lines():
    s = step("nfs", "fstab entry", {"mounts": "nas:/media /mnt/media"}, item=["nas:/media", "/mnt/media"])
    assert s.params["line"] == "nas:/media /mnt/media nfs defaults,_netdev 0 0"
    s = step("nfs", "fstab entry", {"version": "4.2", "automount": True}, item=["nas:/m", "/mnt/m.x"])
    assert s.params["line"] == ("nas:/m /mnt/m.x nfs defaults,_netdev,vers=4.2,noauto,x-systemd.automount,"
                                "x-systemd.idle-timeout=600 0 0")
    rx = re.compile(s.params["regexp"])
    assert rx.search("nas:/old /mnt/m.x nfs defaults 0 0") and not rx.search("nas:/old /mnt/mXx nfs d 0 0")
    assert not rx.search("# nas:/old /mnt/m.x nfs defaults 0 0") and not rx.search("x /mnt/m.x/sub nfs d 0 0")
    s = step("nfs", "fstab entry", {}, item=["nas:/m", "/mnt/m", "ro,soft"])
    assert s.params["line"] == "nas:/m /mnt/m nfs ro,soft 0 0"
    mod = hub_modules()["nfs"]
    loop = next(x for x in mod.steps if x.get("name") == "Mount point")["loop"]
    from proxer.engine.modules import render_value
    items = render_value(make_env(Path(mod.path)), loop, ctx_for(mod, {"mounts": "# c\n a:/x  /mnt/x \n\nb:/y /y o\n"}))
    assert items == [["a:/x", "/mnt/x"], ["b:/y", "/y", "o"]]


def test_nfs_line_step_edits_fstab(tmp_path):
    from proxer.engine.ssh import LocalConnection
    from proxer.engine.steps import Line
    fstab = tmp_path / "fstab"
    fstab.write_text("UUID=1 / ext4 defaults 0 1\nnas:/old /mnt/media nfs defaults 0 0\n")
    s = step("nfs", "fstab entry", {}, item=["nas:/media", "/mnt/media"])
    line = Line({**s.params, "path": str(fstab)})
    assert line.check(LocalConnection())
    line.fix(LocalConnection())
    assert fstab.read_text() == "UUID=1 / ext4 defaults 0 1\nnas:/media /mnt/media nfs defaults,_netdev 0 0\n"
    assert line.check(LocalConnection()) is None
    gone = step("nfs", "fstab entry removed", {}, item="/mnt/media")
    rm = Line({**gone.params, "path": str(fstab)})
    assert rm.check(LocalConnection())
    rm.fix(LocalConnection())
    assert fstab.read_text() == "UUID=1 / ext4 defaults 0 1\n" and rm.check(LocalConnection()) is None


# --- ssh ------------------------------------------------------------------------------------
def test_ssh_config_keeps_proxer_in():
    out = render("ssh", "sshd.conf.j2", {"port": 2222, "confirm_port": True, "allow_users": ["alice"],
                                         "allow_groups": ["admins"], "permit_root_login": "no"})
    assert "Port 2222\n" in out and "Port 22\n" in out  # Proxer's port stays until the VM's ssh_port moves
    assert "AllowUsers alice proxer" in out and "AllowGroups admins proxer" in out
    assert "PubkeyAuthentication yes" in out and "PermitRootLogin no" in out
    assert "AuthenticationMethods publickey" in out and "PasswordAuthentication no" in out
    moved = VM(**{**router_vm().model_dump(), "ssh_port": 2222})
    out = render("ssh", "sshd.conf.j2", {"port": 2222, "confirm_port": True}, vm=moved)
    assert out.count("Port ") == 1 and "AllowUsers" not in out
    root = VM(**{**router_vm().model_dump(), "user": "root"})
    assert "PermitRootLogin prohibit-password" in render("ssh", "sshd.conf.j2", {"permit_root_login": "no"}, vm=root)
    pw = render("ssh", "sshd.conf.j2", {"password_auth": True, "pubkey_only": False})
    assert "PasswordAuthentication yes" in pw and "AuthenticationMethods" not in pw


def test_ssh_modern_crypto_by_release():
    old = render("ssh", "sshd.conf.j2")
    assert "KexAlgorithms sntrup761x25519-sha512@openssh.com,curve25519-sha256" in old and "mlkem" not in old
    new = render("ssh", "sshd.conf.j2", facts={**FACTS, "os_id": "debian", "os_version": "13"})
    assert "KexAlgorithms mlkem768x25519-sha256," in new
    assert "Ciphers" not in render("ssh", "sshd.conf.j2", {"modern_crypto": False})


def test_ssh_port_change_needs_confirmation():
    mods = hub_modules()
    vm = vm_context(router_vm(), "192.168.1.50")
    on_purpose = ("on purpose", Result(1, "", "Port 2222: tick ..."))
    res = run_modules(Guest([on_purpose]), vm, [("ssh", {"port": 2222})], mods, {}, NullReporter())
    assert res.failed and res.results[-1].step == "Port change confirmed"
    conn = Guest([on_purpose, ("grep -qxF 'ssh-ed25519", Result(1, "", "")), ("cmp -s", Result(1, "", "")),
                  ("! command -v ufw", Result(1, "", ""))])
    res = run_modules(conn, vm, [("ssh", {"port": 2222, "confirm_port": True,
                                          "authorized_keys": "alice ssh-ed25519 AAAAC3Nza laptop"})],
                      mods, {}, NullReporter())
    assert not res.failed, [r.to_dict() for r in res.results if r.status == "failed"]
    joined = "\n".join(conn.scripts)
    assert "sshd -t" in joined and "ufw allow 2222/tcp" in joined
    assert "printf '%s\\n' 'ssh-ed25519 AAAAC3Nza laptop'" in joined


@pytest.mark.skipif(not shutil.which("sshd") and not Path("/usr/sbin/sshd").exists(), reason="no sshd")
def test_ssh_config_passes_sshd_t(tmp_path):
    sshd = shutil.which("sshd") or "/usr/sbin/sshd"
    key = tmp_path / "hostkey"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    conf = tmp_path / "sshd_config"
    conf.write_text(f"HostKey {key}\n" + render("ssh", "sshd.conf.j2", {"banner": "x", "extra_config": "MaxSessions 5"})
                    .replace("/etc/ssh/proxer-banner", str(key)))
    r = subprocess.run([sshd, "-t", "-f", str(conf)], capture_output=True, text=True)
    assert r.returncode == 0 or "privilege separation" in r.stderr, r.stderr


# --- motd ------------------------------------------------------------------------------------
@pytest.fixture
def motd_script(tmp_path):
    def make(given=None):
        p = tmp_path / "00-proxer"
        p.write_text(render("motd", "motd.sh.j2", given or {}))
        p.chmod(0o755)
        return p
    return make


@pytest.mark.skipif(not shutil.which("bash"), reason="no bash")
@pytest.mark.parametrize("given", [{}, {"colors": "truecolor", "accent": "purple", "message": "Hi\nthere"},
                                   {"colors": "none", "banner": "none"}, {"compact": True},
                                   {"banner": "figlet", "banner_text": "Lab 1"}])
def test_motd_script_runs_fast(motd_script, given):
    p = motd_script(given)
    t = time.monotonic()
    r = subprocess.run(["bash", str(p)], capture_output=True, text=True, timeout=20)
    took = time.monotonic() - t
    assert r.returncode == 0 and r.stderr == "", r.stderr
    assert "router01" in r.stdout and took < 5
    if not given.get("compact"):
        assert "system" in r.stdout and "apt, motd" in r.stdout and "managed by" in r.stdout
    if given.get("colors") == "none":
        assert "\x1b" not in r.stdout
    plain = subprocess.run(["bash", str(p)], capture_output=True, text=True,
                           env={"NO_COLOR": "1", "PATH": "/usr/bin:/bin"})
    assert plain.returncode == 0 and "\x1b" not in plain.stdout


def test_motd_banner_font():
    out = render("motd", "motd.sh.j2", {"banner_text": "ab-1"})
    assert "printf '  %s\\n' '╔═╗╔╗    ╗'" in out
    assert "PROXER_MODULES='apt, motd'" in out and "PROXER_VMID=105" in out


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="no shellcheck")
def test_motd_script_shellcheck(motd_script):
    for given in ({}, {"colors": "truecolor"}):
        r = subprocess.run(["shellcheck", "-s", "bash", str(motd_script(given))], capture_output=True, text=True)
        assert r.returncode == 0, r.stdout
    files = Path(hub_modules()["motd"].path) / "files" / "update-count"
    assert subprocess.run(["shellcheck", str(files)], capture_output=True).returncode == 0


# --- zsh ------------------------------------------------------------------------------------
@pytest.mark.parametrize("prompt", ["proxer", "minimal", "classic"])
def test_zshrc_renders(prompt, tmp_path):
    out = render("zsh", "zshrc.proxer.j2", {"prompt": prompt, "extra_aliases": "k=kubectl get pods\n# x",
                                            "starship": True, "extra": "export EDITOR=vim"})
    assert "alias k='kubectl get pods'" in out and "starship init zsh" in out and "export EDITOR=vim" in out
    assert out.rstrip().endswith("zsh-syntax-highlighting.zsh")
    if shutil.which("zsh"):
        f = tmp_path / "zshrc"
        f.write_text(out)
        assert subprocess.run(["zsh", "-n", str(f)], capture_output=True).returncode == 0


def test_zsh_shell_defaults_to_the_vm_user():
    mods = hub_modules()
    conn = Guest()
    res = run_modules(conn, vm_context(router_vm(), "h"), [("zsh", {})], mods, {}, NullReporter())
    assert not res.failed
    assert any("usermod -s /usr/bin/zsh proxer" in s for s in conn.scripts)


def test_loop_item_labels_are_readable():
    from proxer.engine.modules import _item_label

    assert _item_label(["nas:/srv", "/mnt/x"]) == "nas:/srv /mnt/x"
    assert _item_label({"name": "web"}) == "web"
    assert _item_label("80/tcp") == "80/tcp"
    assert len(_item_label("x" * 200)) == 80
