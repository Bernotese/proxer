"""Subnets: address ranges, who uses which address, the next free one (ipam.py, ipam_api.py)."""
import socket
from ipaddress import IPv4Address
from threading import Thread

import pytest
from pydantic import ValidationError
from test_api import WEB, env, git  # noqa: F401 - env is a fixture

from proxer import ipam as ipam_module
from proxer.models import AddressRange, Subnet

REAL_ANSWERING = ipam_module.answering  # conftest replaces it in every test
LAN = {"id": "lan", "name": "Home", "cidr": "192.168.1.0/24", "gateway": "192.168.1.1", "bridge": "vmbr1", "vlan": 20,
       "ranges": ["192.168.1.50-59"], "dhcp": ["192.168.1.100-192.168.1.199"],
       "reserved": [{"address": "192.168.1.51", "note": "Printer"}]}


def save(c, **patch):
    r = c.put("/api/subnets/lan", json={**LAN, **patch})
    assert r.status_code == 200, r.text
    return r.json()


def vm(name, *cards, **more):
    return {"name": name, "networks": list(cards) or [{"mode": "static", "subnet": "lan"}], **more}


def row(subnet, address):
    return next((a for a in subnet["addresses"] if a["address"] == address), None)


# --- the model -------------------------------------------------------------------------------
def test_ranges_are_read_in_both_forms_and_written_in_one():
    s = Subnet(**{**LAN, "cidr": "192.168.1.7/24", "ranges": ["192.168.1.50-59", "192.168.1.70"]})
    assert s.cidr == "192.168.1.0/24"
    assert s.ranges == ["192.168.1.50-192.168.1.59", "192.168.1.70"]
    assert IPv4Address("192.168.1.55") in AddressRange.parse(s.ranges[0])


@pytest.mark.parametrize("patch, why", [
    ({"cidr": "192.168.1.0"}, "prefix length"),
    ({"cidr": "192.168.1.0/31"}, "prefix length"),
    ({"cidr": "fd00::/64"}, "not an IPv4 network"),
    ({"gateway": "10.0.0.1"}, "gateway"),
    ({"gateway": "192.168.1.255"}, "gateway"),
    ({"ranges": ["192.168.2.1-192.168.2.9"]}, "not inside"),
    ({"ranges": ["192.168.1.60-50"]}, "ends before"),
    ({"ranges": ["a-b"]}, "not an address range"),
    ({"ranges": ["192.168.1.50-60", "192.168.1.60-70"]}, "overlap"),
    ({"ranges": ["192.168.1.90-110"]}, "overlaps the DHCP range"),
    ({"reserved": [{"address": "10.0.0.1"}]}, "not inside"),
    ({"id": "new"}, "reserved"),
    ({"pool": []}, "Extra inputs"),
])
def test_what_a_subnet_refuses(patch, why):
    with pytest.raises(ValidationError, match=why):
        Subnet(**{**LAN, **patch})


# --- crud ------------------------------------------------------------------------------------
def test_subnet_crud(env):  # noqa: F811
    c = env
    out = save(c)
    assert out["netmask"] == "255.255.255.0"
    assert out["usage"] == {"size": 10, "used": 1, "free": 9, "next": "192.168.1.50"}
    assert "192.168.1.50-192.168.1.59" in (c.ws / "subnets" / "lan.yaml").read_text()
    assert "proxer: add subnet lan" in git(c.ws, "log", "--oneline")
    assert c.put("/api/subnets/lan?create=true", json=LAN).status_code == 409
    assert c.put("/api/subnets/x", json=LAN).status_code == 400
    r = c.put("/api/subnets/b", json={"id": "b", "cidr": "192.168.0.0/16"})
    assert r.status_code == 422 and "overlaps the subnet lan" in r.json()["detail"]
    assert c.get("/api/subnets/nope").status_code == 404
    assert c.get("/api/schema/subnet").json()["title"] == "Subnet"

    (c.ws / "subnets" / "bad.yaml").write_text("cidr: nonsense\n")
    data = c.get("/api/subnets").json()
    assert [s["id"] for s in data["subnets"]] == ["lan"] and "subnets/bad.yaml" in data["broken"]
    assert c.delete("/api/subnets/lan").json() == {"ok": True}
    assert c.delete("/api/subnets/lan").status_code == 404


# --- a machine gets an address ------------------------------------------------------------------
def test_a_card_that_names_a_subnet_gets_the_next_free_address(env, quiet_network):  # noqa: F811
    c = env
    save(c)
    quiet_network.add(IPv4Address("192.168.1.52"))  # something nobody wrote down
    r = c.post("/api/vms", json=vm("a01"))
    assert r.status_code == 201, r.text
    card = r.json()["vm"]["networks"][0]
    assert (card["address"], card["gateway"], card["bridge"], card["vlan"], card["mode"]) == \
        ("192.168.1.50/24", "192.168.1.1", "vmbr1", 20, "static")
    assert card["subnet"] is None and "subnet" not in (c.ws / "vms" / "a01.yaml").read_text()
    # .51 is reserved, .52 answers
    assert c.put("/api/vms/b01", json=vm("b01", {"subnet": "lan"})).json()["address"] == "192.168.1.53"
    # a container too, and only its first card gets the default route
    r = c.post("/api/vms", json=vm("c01", {"subnet": "lan"}, {"subnet": "lan"}, type="container"))
    assert [(n["address"], n["gateway"]) for n in r.json()["vm"]["networks"]] == \
        [("192.168.1.54/24", "192.168.1.1"), ("192.168.1.55/24", None)]


def test_saving_again_keeps_the_address(env):  # noqa: F811
    c = env
    save(c)
    c.post("/api/vms", json=vm("a01"))
    assert c.put("/api/vms/a01", json=vm("a01", cores=4)).json()["address"] == "192.168.1.50"
    # DHCP in that network, when it is asked for
    card = c.put("/api/vms/a01", json=vm("a01", {"mode": "dhcp", "subnet": "lan"})).json()["vm"]["networks"][0]
    assert (card["mode"], card["address"], card["bridge"], card["vlan"]) == ("dhcp", None, "vmbr1", 20)


def test_an_address_of_ones_own_choice(env):  # noqa: F811
    c = env
    save(c)
    own = {"mode": "static", "subnet": "lan", "address": "192.168.1.9/24"}
    assert c.put("/api/vms/a01", json=vm("a01", own)).json()["vm"]["networks"][0]["gateway"] == "192.168.1.1"
    # the machine that is the gateway points at nobody
    gw = c.put("/api/vms/gw", json=vm("gw", {**own, "address": "192.168.1.1/24"})).json()["vm"]["networks"][0]
    assert gw["gateway"] is None
    assert row(c.get("/api/subnets/lan").json(), "192.168.1.1")["problem"] is None
    for card, why in (({**own, "address": "10.0.0.5/24"}, "not an address of the subnet"),
                      ({**own, "address": "192.168.1.51/24"}, "reserved in the subnet lan (Printer)"),
                      ({"mode": "static", "address": "192.168.1.51/24"}, "reserved in the subnet lan"),
                      ({"subnet": "nope"}, "no subnet 'nope'")):
        r = c.put("/api/vms/b01", json=vm("b01", card))
        assert r.status_code == 422 and why in r.json()["detail"], r.text


def test_a_gateway_that_leads_nowhere_is_refused(env):  # noqa: F811
    c = env

    def put(address, gateway):
        return c.put("/api/vms/a01", json=vm("a01", {"mode": "static", "address": address, "gateway": gateway}))

    for gateway, why in (("192.168.1.60", "gateway 192.168.1.60 is the machine's own address"),
                         ("192.168.1.0", "not the address of a device in 192.168.1.0/24"),
                         ("192.168.1.255", "not the address of a device in 192.168.1.0/24")):
        r = put("192.168.1.60/24", gateway)
        assert r.status_code == 422 and "network card 0" in r.json()["detail"] and why in r.json()["detail"], r.text
    assert not (c.ws / "vms" / "a01.yaml").exists()
    # a point-to-point network, a gateway outside of the network, none at all, the right one
    for address, gateway in (("10.0.0.0/31", "10.0.0.1"), ("203.0.113.5/32", "10.0.0.1"), ("192.168.1.60/24", None),
                             ("192.168.1.60/24", "192.168.1.1")):
        assert put(address, gateway).status_code == 200, (address, gateway)


def test_an_address_of_a_physical_host_is_refused(env):  # noqa: F811
    c = env
    assert c.post("/api/hosts", json={"name": "pi", "address": "192.168.1.60"}).status_code == 201
    r = c.put("/api/vms/a01", json=vm("a01", {"mode": "static", "address": "192.168.1.60/24"}))
    assert r.status_code == 422 and "physical host pi" in r.json()["detail"]


def test_a_reservation_added_later_does_not_lock_the_machine(env):  # noqa: F811
    c = env
    save(c)
    c.post("/api/vms", json=vm("a01"))
    save(c, reserved=[{"address": "192.168.1.50"}])
    spec = c.get("/api/vms/a01").json()["vm"]
    assert c.put("/api/vms/a01", json={**spec, "cores": 4}).status_code == 200


def test_full_ranges_and_no_ranges(env, quiet_network):  # noqa: F811
    c = env
    save(c, ranges=["192.168.1.50-51"])
    quiet_network.add(IPv4Address("192.168.1.50"))
    r = c.post("/api/vms", json=vm("a01"))
    assert r.status_code == 409 and "no free address left" in r.json()["detail"] and "answers" in r.json()["detail"]
    assert not (c.ws / "vms" / "a01.yaml").exists()
    save(c, ranges=[])
    r = c.post("/api/vms", json=vm("a01"))
    assert r.status_code == 422 and "no range" in r.json()["detail"]


def test_two_saves_at_once_get_two_addresses(env):  # noqa: F811
    c = env
    save(c)
    answers = []
    threads = [Thread(target=lambda n=n: answers.append(c.post("/api/vms", json=vm(n)))) for n in ("a1", "a2", "a3")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.json()["address"] for r in answers) == ["192.168.1.50", "192.168.1.52", "192.168.1.53"]


def test_previews_show_the_address_and_keep_nothing(env):  # noqa: F811
    c = env
    save(c)
    assert "ip=192.168.1.50/24,gw=192.168.1.1" in c.post("/api/preview", json=vm("a01")).json()["proxmox (desired)"]
    assert c.post("/api/plan/preview", json=vm("a01")).status_code == 200
    assert c.get("/api/subnets/lan").json()["usage"]["used"] == 1  # the reservation


def test_a_file_that_names_a_subnet_does_not_load(env):  # noqa: F811
    c = env
    (c.ws / "vms" / "hand.yaml").write_text("name: hand\nimage: ubuntu-24.04\nnetworks: [{subnet: lan}]\n")
    r = c.get("/api/vms/hand")
    assert r.status_code == 422 and "only works in API requests" in r.json()["detail"]


# --- who uses what ------------------------------------------------------------------------------
def test_overview_names_every_use(env):  # noqa: F811
    c = env
    c.pve.bridge_config = {"vmbr0": {"cidr": "10.0.0.2/24", "gateway": "10.0.0.1"},
                           "vmbr1": {"cidr": "192.168.1.2/24"}}
    c.pve.add_vm(300, "foreign", ipconfig0="ip=192.168.1.55/24,gw=192.168.1.1")
    c.pve.add_ct(301, "ct", net0="name=eth0,bridge=vmbr1,ip=192.168.1.56/24,type=veth")
    c.pve.agent_ips[302] = ["192.168.1.120"]
    c.pve.add_vm(302, "running", status="running")
    save(c)
    c.post("/api/vms", json=vm("a01"))
    c.put("/api/vms/twice", json=vm("twice", {"mode": "static", "address": "192.168.1.55/24"}))
    c.put("/api/vms/indhcp", json=vm("indhcp", {"mode": "static", "address": "192.168.1.130/24"}))
    c.put("/api/vms/away", json=vm("away", {"mode": "static", "address": "172.16.5.9/24", "gateway": "172.16.5.1"}))
    c.put("/api/vms/lease", json={**WEB, "name": "lease"})
    c.main.store.record_address("lease", 400, ["192.168.1.57"])
    c.main.ipam.proxmox(fresh=True)

    data = c.get("/api/subnets").json()
    assert data["proxmox"] == {"ok": True, "error": None}
    lan = data["subnets"][0]
    kinds = {a["address"]: [u["kind"] for u in a["uses"]] for a in lan["addresses"]}
    assert kinds == {"192.168.1.1": ["gateway"], "192.168.1.2": ["node"], "192.168.1.50": ["machine"],
                     "192.168.1.51": ["reserved"], "192.168.1.55": ["machine", "proxmox"],
                     "192.168.1.56": ["proxmox"], "192.168.1.57": ["seen"], "192.168.1.120": ["proxmox"],
                     "192.168.1.130": ["machine"]}
    assert lan["usage"] == {"size": 10, "used": 5, "free": 5, "next": "192.168.1.52"}
    assert "used twice: foreign, twice" == row(lan, "192.168.1.55")["problem"]
    assert "inside the DHCP range" in row(lan, "192.168.1.130")["problem"]
    assert row(lan, "192.168.1.120")["problem"] is None
    assert data["outside"] == [{"machine": "away", "card": 0, "address": "172.16.5.9/24"}]
    assert [(s["cidr"], s["gateway"], s["bridge"]) for s in data["suggestions"]] == \
        [("10.0.0.0/24", "10.0.0.1", "vmbr0"), ("172.16.5.0/24", "172.16.5.1", None)]


def test_reserved_ranges_count_once(env):  # noqa: F811
    out = save(env, reserved=[{"address": "192.168.1.45-54", "note": "Cameras"}, {"address": "192.168.1.55"}])
    assert out["usage"] == {"size": 10, "used": 6, "free": 4, "next": "192.168.1.56"}


def test_without_proxmox_it_still_assigns(env):  # noqa: F811
    c = env
    save(c)
    c.pve.status_code = 500
    assert c.post("/api/vms", json=vm("a01")).json()["address"] == "192.168.1.50"
    assert c.get("/api/subnets").json()["proxmox"]["ok"] is False


# --- next, reservations, scan ---------------------------------------------------------------------
def test_next_addresses(env, quiet_network):  # noqa: F811
    c = env
    save(c)
    quiet_network.add(IPv4Address("192.168.1.52"))
    r = c.get("/api/subnets/lan/next?count=2&exclude=192.168.1.50").json()
    assert r == {"addresses": ["192.168.1.53/24", "192.168.1.54/24"], "gateway": "192.168.1.1", "bridge": "vmbr1",
                 "vlan": 20, "answered": ["192.168.1.52"]}
    assert c.get("/api/subnets/lan/next?count=0").status_code == 422
    assert c.get("/api/subnets/lan/next?exclude=x").status_code == 422
    assert c.get("/api/subnets/nope/next").status_code == 404


def test_reserve_and_release(env):  # noqa: F811
    c = env
    save(c)
    url = "/api/subnets/lan/reservations"
    r = c.post(url, json={"note": "Virtual IP"})
    assert r.status_code == 201 and r.json()["address"] == "192.168.1.50" and r.json()["prefix"] == 24
    assert "proxer: reserve 192.168.1.50 in subnet lan" in git(c.ws, "log", "--oneline")
    assert c.post(url, json={"note": "x", "address": "192.168.1.50"}).status_code == 409
    assert c.post(url, json={"note": "x", "address": "10.0.0.1"}).status_code == 422
    assert c.post(url, json={"note": "x", "address": "nonsense"}).status_code == 422
    assert c.post(url, json={"note": ""}).status_code == 422
    c.post("/api/vms", json=vm("a01"))
    r = c.post(url, json={"note": "x", "address": "192.168.1.52-55"})
    assert r.status_code == 409 and "used by a01" in r.json()["detail"]
    assert c.post(url, json={"note": "Cameras", "address": "192.168.1.60-69"}).json()["address"] == \
        "192.168.1.60-192.168.1.69"
    assert c.delete(f"{url}/192.168.1.60-192.168.1.69").json() == {"ok": True}
    assert c.delete(f"{url}/192.168.1.60").status_code == 404
    assert [r["address"] for r in c.get("/api/subnets/lan").json()["reserved"]] == ["192.168.1.51", "192.168.1.50"]


def test_scan_finds_unknown_devices(env, quiet_network):  # noqa: F811
    c = env
    save(c)
    quiet_network.update({IPv4Address("192.168.1.50"), IPv4Address("192.168.1.51"), IPv4Address("192.168.1.150")})
    out = c.post("/api/subnets/lan/scan").json()
    assert [u["kind"] for u in row(out, "192.168.1.50")["uses"]] == ["answers"]
    assert [u["kind"] for u in row(out, "192.168.1.51")["uses"]] == ["reserved"]
    assert row(out, "192.168.1.150") is None  # the DHCP range is full of them
    quiet_network.clear()  # switched off now, still not given away
    assert c.get("/api/subnets/lan/next").json()["addresses"] == ["192.168.1.52/24"]
    save(c, cidr="192.168.0.0/16")
    assert c.post("/api/subnets/lan/scan").status_code == 422  # too large
    save(c, cidr="8.8.8.0/24", gateway=None, ranges=[], dhcp=[], reserved=[])
    assert "public network" in c.post("/api/subnets/lan/scan").json()["detail"]


# --- the look at the network -------------------------------------------------------------------
def test_answering_sees_an_open_and_a_refused_port():
    with socket.create_server(("127.0.0.1", 0)):
        assert REAL_ANSWERING([IPv4Address("127.0.0.1")]) == {IPv4Address("127.0.0.1")}


def test_neighbours_leave_out_proxy_arp(tmp_path):
    head = "IP address       HW type     Flags       HW address            Mask     Device\n"
    line = "{} 0x1 {} {} * eth0\n"
    table = tmp_path / "arp"
    table.write_text(head + line.format("192.168.1.5", "0x2", "aa:aa:aa:aa:aa:aa")
                     + line.format("192.168.1.6", "0x0", "00:00:00:00:00:00")
                     + "".join(line.format(f"192.168.1.{n}", "0x2", "bb:bb:bb:bb:bb:bb") for n in range(20, 40)))
    assert ipam_module._neighbours(table) == {IPv4Address("192.168.1.5")}


def test_limited_accounts_and_viewers(env):  # noqa: F811
    from proxer.access import AccessDenied, check_request
    with pytest.raises(AccessDenied):
        check_request({"a01": {"read"}}, "GET", "/api/subnets")
    assert not env.main._scope_allows("read", "POST", "/api/subnets/lan/reservations")
    assert env.main._scope_allows("read", "GET", "/api/subnets")
