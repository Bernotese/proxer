"""An in-memory Proxmox VE 9 API, served through httpx.MockTransport.

Covers what Proxer uses: cluster resources, nextid, clone, create (import-from), config
(form-encoded, URL-encoded sshkeys, ``delete=``), resize, cloudinit, power, template, destroy,
storage content and download-url, guest agent addresses, nodes, networks, tasks. LXC containers: create,
config (at once, by PUT), resize, power, interfaces, destroy, and the index of system templates (aplinfo).
Restore of a backup as another machine, with the configuration the machine had when it was backed up.
"""
from __future__ import annotations

import itertools
import re
import time
from urllib.parse import parse_qs

import httpx

UBUNTU_TEMPLATE = 9000


class FakePVE:
    def __init__(self, node: str = "pve"):
        self.node = node
        self.vms: dict[int, dict] = {}
        self.storage_content: dict[str, list[dict]] = {"proxer": [], "local-lvm": []}
        self.forbidden_storages: set[str] = set()  # reading their content answers 403
        self.storages = [
            {"storage": "local-lvm", "content": "images,rootdir", "type": "lvmthin"},
            {"storage": "proxer", "content": "snippets,import", "type": "dir"},
        ]
        self.vztmpl_dir = None  # Path of template/cache on the Proxer storage, when a test uses it
        self.bridges = ["vmbr0", "vmbr1"]
        self.bridge_config: dict[str, dict] = {}  # more fields of a bridge: cidr, gateway
        self.calls: list[tuple[str, str, dict]] = []
        self.agent_ips: dict[int, list[str]] = {}
        self.agent_ifaces: dict[int, list[dict]] = {}  # full network-get-interfaces answer per VM
        self.auto_ip = True  # running VMs report 10.0.0.<vmid % 250>
        self.nodes_extra: list[str] = []  # more cluster nodes in GET /nodes
        self.auto_poweroff = True  # a started VM with cicustom powers itself off (image builds)
        self.fail_tasks: set[str] = set()  # task types that end with an error
        self.status_code: int | None = None  # force every answer to this status
        self.undeletable: set[int] = set()  # templates with linked clones: Proxmox refuses the destroy
        self.rrd: dict[tuple[int, str], list[dict]] = {}  # (VM ID, AVERAGE or MAX) -> the steps of rrddata
        self.resource_lag = 0  # /cluster/resources shows a new template only after this many more reads
        self._lagging: dict[int, int] = {}
        self._mac = itertools.count(0x10)
        self._task = itertools.count(1)
        self.tasks: dict[str, dict] = {}
        self.aplinfo = [_template("debian-13-standard_13.1-2_amd64.tar.zst"),
                        _template("ubuntu-24.04-standard_24.04-2_amd64.tar.zst"),
                        _template("debian-13-standard_13.1-2_arm64.tar.zst"),
                        _template("alpine-3.22-default_20250617_amd64.tar.xz"),
                        _template("debian-12-turnkey-core_18.1-1_amd64.tar.gz", section="turnkeylinux")]
        self.permissions: dict[str, dict] = {"/": {"VM.Backup": 1}}  # GET /access/permissions
        self.archives: dict[str, dict] = {}  # volume ID of a backup -> {type, config}
        self.forbid_restore = False
        self.hold_restores = False  # a restore task runs until it is stopped
        self.on_restore = lambda cfg: None  # a test changes what comes out of a backup here
        self.backup_jobs: dict[str, dict] = {}  # /cluster/backup
        self.time = {"timezone": "Etc/UTC", "time": 1000, "localtime": 1000}
        self.hold_backups = False  # a vzdump task runs until it is stopped
        self.backup_errors: dict[int, tuple[str, list[str]]] = {}  # VM ID -> (exit status, log lines)

    # --- setup helpers -------------------------------------------------------
    def add_vm(self, vmid: int, name: str, template: bool = False, tags: str = "", status: str = "stopped",
               node: str | None = None, **config) -> dict:
        cfg = {
            "name": name, "cores": 2, "sockets": 1, "memory": "2048", "boot": "order=scsi0",
            "scsi0": f"local-lvm:vm-{vmid}-disk-0,size=3584M", "ide2": f"local-lvm:vm-{vmid}-cloudinit,media=cdrom",
            "net0": f"virtio=BC:24:11:00:00:{next(self._mac):02X},bridge=vmbr0", "ipconfig0": "ip=dhcp",
            "agent": "enabled=1", "onboot": 0,
        }
        if tags:
            cfg["tags"] = tags
        if template:
            cfg["template"] = 1
        cfg.update(config)
        vm = {"vmid": vmid, "node": node or self.node, "status": status, "config": cfg, "polls": 0}
        self.vms[vmid] = vm
        return vm

    def add_ct(self, vmid: int, name: str, tags: str = "", status: str = "stopped", **config) -> dict:
        cfg = {"hostname": name, "cores": 1, "memory": 512, "swap": 512, "ostype": "debian", "arch": "amd64",
               "rootfs": f"local-lvm:vm-{vmid}-disk-0,size=8G", "unprivileged": 1, "features": "nesting=1",
               "net0": f"name=eth0,bridge=vmbr0,hwaddr=BC:24:11:CC:00:{next(self._mac):02X},ip=dhcp,type=veth"}
        cfg.update({"tags": tags} if tags else {}, **config)
        vm = {"vmid": vmid, "node": self.node, "status": status, "config": cfg, "polls": 0, "type": "lxc"}
        self.vms[vmid] = vm
        return vm

    def add_image_template(self, vmid: int = UBUNTU_TEMPLATE, image: str = "ubuntu-24.04",
                           name: str = "ubuntu-24.04-20261201-0400") -> dict:
        return self.add_vm(vmid, name, template=True, tags=f"proxer-image;img-{image}")

    def add_backup(self, vmid: int, ctime: float, storage: str = "backups", **extra) -> dict:
        """A finished vzdump backup of a VM on a backup storage (created on first use)."""
        if not any(s["storage"] == storage for s in self.storages):
            self.storages.append({"storage": storage, "content": "backup", "type": "pbs"})
        kind = "ct" if self.vms.get(vmid, {}).get("type") == "lxc" else "vm"
        item = {"volid": f"{storage}:backup/{kind}/{vmid}/{int(ctime)}", "content": "backup", "vmid": vmid,
                "ctime": int(ctime), "format": "pbs-vm", "size": 1 << 30, **extra}
        self.storage_content.setdefault(storage, []).append(item)
        if vmid in self.vms:
            vm = self.vms[vmid]
            self.archives[item["volid"]] = {"type": vm.get("type", "qemu"), "config": dict(vm["config"])}
        return item

    def add_restore_net(self) -> None:
        """The bridge of the restore tests, as the setup makes it."""
        self.bridges.append("vmbrtest")
        self.bridge_config["vmbrtest"] = {"bridge_ports": "", "method": "manual"}

    def _restore(self, data: dict, kind: str) -> str:
        vmid = int(data.pop("vmid"))
        if self.forbid_restore:
            return httpx.Response(403, json={"data": None, "message": "Permission check failed (/storage/local)"})
        before = self.vms.get(vmid)
        force, storage = data.pop("force", None), data.pop("storage", None)
        if before and (force != "1" or before["status"] == "running"):
            raise ValueError(f"{vmid} already exists")
        old = self.archives[data.pop("ostemplate" if kind == "lxc" else "archive")]
        assert old["type"] == kind and (storage or kind == "qemu" or "rootfs" in data)
        cfg = {k: re.sub(r"\bvm-\d+-", f"vm-{vmid}-", str(v)) for k, v in old["config"].items()
               if "backup=0" not in str(v)}
        cfg.update({k: v for k, v in data.items() if k not in ("pool", "restore")})
        if before and kind == "qemu":  # a disk the backup has no other for is detached, not deleted
            disks = [v.split(",")[0] for k, v in before["config"].items() if re.match(r"(scsi|unused)\d", k)
                     and k not in cfg]
            cfg.update({f"unused{i}": v for i, v in enumerate(disks)})
        if kind == "qemu" and (gone := [f"{k}: {v}\n" for k, v in old["config"].items() if "backup=0" in str(v)]):
            cfg["description"] = cfg.get("description", "") + "".join(gone)
        if kind == "lxc":  # new volumes, from <storage>:<GiB>
            cfg.update({k: re.sub(r":([\d.]+)(.*)", rf":vm-{vmid}-{k}\2,size=\1G", v) for k, v in data.items()
                        if re.match(r"(rootfs|mp\d+)$", k)})
        self.on_restore(cfg)
        upid = self._upid("vzrestore" if kind == "lxc" else "qmrestore", vmid)
        if self.hold_restores:
            self.tasks[upid]["status"] = "running"
        if self.tasks[upid]["exitstatus"] != "OK" and before:  # what is left of a machine then
            if kind == "lxc":
                del self.vms[vmid]
            else:
                before["config"] = {"memory": "128"}
        if self.tasks[upid]["exitstatus"] == "OK":
            self.vms[vmid] = {"vmid": vmid, "node": self.node, "status": "stopped", "config": cfg, "polls": 0,
                              **({"type": "lxc"} if kind == "lxc" else {})}
        return upid

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)

    def paths(self, method: str | None = None) -> list[str]:
        return [p for m, p, _ in self.calls if method is None or m == method]

    def data_for(self, method: str, pattern: str) -> list[dict]:
        rx = re.compile(pattern)
        return [d for m, p, d in self.calls if m == method and rx.search(p)]

    # --- request handling ----------------------------------------------------------------
    def _upid(self, kind: str, vmid: int | str = "") -> str:
        n = next(self._task)
        upid = f"UPID:{self.node}:0000{n:04X}:00000000:00000000:{kind}:{vmid}:proxer@pve!proxer:"
        self.tasks[upid] = {"type": kind, "id": str(vmid), "starttime": time.time(),
                            "exitstatus": "ERROR: failed" if kind in self.fail_tasks else "OK"}
        return upid

    def _vzdump(self, data: dict, user: str = "proxer@pve") -> str:
        """A backup like Proxmox makes it, one task for all VM IDs: a refusal shows only in the task."""
        vmids, storage = sorted(int(x) for x in data["vmid"].split(",")), data["storage"]
        if not any(s["storage"] == storage for s in self.storages):
            raise ValueError(f"storage '{storage}' does not exist")
        upid = self._upid("vzdump", vmids[0] if len(vmids) == 1 else "")
        t = self.tasks[upid]
        t["user"] = user
        ids = " ".join(map(str, vmids))
        head = [f"INFO: starting new backup job: vzdump {ids} --storage {storage} --mode snapshot"]
        barred = next((self.backup_errors[v] for v in vmids if "Permission check" in self.backup_errors.get(v, ("",))[0]
                       or self.backup_errors.get(v, ("",))[0] == "unexpected status"), None)
        if barred:  # ends before the first backup
            t["exitstatus"], t["log"] = barred
            return upid
        if self.hold_backups:
            t["status"] = "running"
            t["log"] = [*head, f"INFO: Starting Backup of VM {vmids[0]} (qemu)",
                        "INFO:   3% (1.0 GiB of 32.0 GiB) in 3s, read: 341.3 MiB/s"]
            return upid
        for v in vmids:
            head.append(f"INFO: Starting Backup of VM {v} (qemu)")
            if v in self.backup_errors:
                t["exitstatus"] = self.backup_errors[v][0]
                head += self.backup_errors[v][1]
                continue
            head += ["INFO: 100% (3.5 GiB of 3.5 GiB) in 9s, read: 1 MiB/s",
                     "INFO: backup was done incrementally, reused 3.40 GiB (97%)",
                     f"INFO: Finished Backup of VM {v} (00:00:09)"]
            self.add_backup(v, time.time(), storage, verification={"state": "ok"})
        t["log"] = head
        return upid

    def _backup_job(self, method: str, job_id: str | None, data: dict):
        """/cluster/backup, with the rights Proxmox asks for."""
        def may(path: str, priv: str) -> bool:
            return priv in self.permissions.get(path, {})

        storage = data.get("storage") or self.backup_jobs.get(job_id or "", {}).get("storage")
        if not may("/", "Sys.Audit" if method == "GET" else "Sys.Modify") or (
                method in ("POST", "PUT") and not may(f"/storage/{storage}", "Datastore.Allocate")):
            return httpx.Response(403, json={"data": None, "message": "Permission check failed (/, Sys.Modify)"})
        if method == "GET":
            return [{"id": i, **j} for i, j in self.backup_jobs.items()]
        if method == "POST":
            data = dict(data)
            if (job_id := data.pop("id")) in self.backup_jobs:
                raise ValueError(f"Job '{job_id}' already exists")
            self.backup_jobs[job_id] = data
        elif method == "PUT":
            self.backup_jobs[str(job_id)].update(data)
        else:
            del self.backup_jobs[str(job_id)]
        return None

    def run_backup_job(self, job_id: str) -> str:
        """What Proxmox's own scheduler does when a job is due."""
        return self._vzdump(self.backup_jobs[job_id], user="root@pam")

    def _row(self, vm: dict) -> dict:
        c = vm["config"]
        template = int(c.get("template", 0))
        if template and self._lagging.get(vm["vmid"], 0) > 0:  # like pvestatd, a few seconds behind
            self._lagging[vm["vmid"]] -= 1
            template = 0
        kind = vm.get("type", "qemu")  # "lxc" for a container
        pool = {"pool": vm["pool"]} if vm.get("pool") else {}
        return {**pool, "id": f"{kind}/{vm['vmid']}", "type": kind, "vmid": vm["vmid"],
                "name": c.get("name", c.get("hostname")), "node": vm["node"], "status": vm["status"],
                "template": template,
                "tags": c.get("tags", ""), "maxcpu": c.get("cores", 1), "maxmem": int(c.get("memory", 512)) << 20,
                "cpu": 0.1 if vm["status"] == "running" else 0, "mem": 0, "uptime": 60 if vm["status"] == "running"
                else 0}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path.removeprefix("/api2/json")
        data: dict = {}
        if req.content:
            data = {k: v[0] for k, v in parse_qs(req.content.decode(), keep_blank_values=True).items()}
        params = dict(req.url.params)
        self.calls.append((req.method, path, dict(data or params)))
        if self.status_code:
            return httpx.Response(self.status_code, json={"data": None})
        try:
            out = self.route(req.method, path, data, params)
        except KeyError as e:
            return httpx.Response(500, json={"data": None, "message": f"not found: {e}"})
        except ValueError as e:
            return httpx.Response(400, json={"data": None, "errors": {"param": str(e)}})
        if isinstance(out, httpx.Response):
            return out
        return httpx.Response(200, json={"data": out})

    def route(self, method: str, path: str, data: dict, params: dict):
        n = self.node
        if method == "GET" and path == "/version":
            return {"version": "9.1.2", "release": "9.1", "repoid": "abcdef"}
        if method == "GET" and path == "/nodes":
            return [{"node": x, "status": "online"} for x in [n, *self.nodes_extra]]
        if method == "GET" and path == f"/nodes/{n}/storage":
            return self.storages
        if method == "GET" and path == f"/nodes/{n}/network":
            return [{"iface": b, "type": "bridge", **self.bridge_config.get(b, {})} for b in self.bridges]
        if method == "GET" and path == "/cluster/resources":
            rows = [self._row(v) for v in self.vms.values()]
            if params.get("type") != "vm":
                rows += [{"type": "node", "node": n, "status": "online", "cpu": 0.1, "maxcpu": 8,
                          "maxmem": 32 << 30, "mem": 14 << 30}]
                rows += [{"type": "storage", "storage": s["storage"], "node": n, "status": "available", "shared": 0,
                          "plugintype": s["type"], "content": s["content"], "disk": 40 << 30, "maxdisk": 100 << 30,
                          **s.get("resource", {})} for s in self.storages]
            return rows
        if method == "GET" and path == "/cluster/nextid":
            if params.get("vmid"):
                if int(params["vmid"]) in self.vms:
                    return httpx.Response(400, json={"data": None, "errors": {"vmid": "VM 9000 already exists"}})
                return str(params["vmid"])
            return str(max([99, *[v for v in self.vms if v < 9000]]) + 1)
        if method == "GET" and path == "/access/permissions":
            return self.permissions
        if method == "POST" and path == f"/nodes/{n}/vzdump":
            return self._vzdump(data)
        if m := re.fullmatch(r"/cluster/backup(?:/(.+))?", path):
            return self._backup_job(method, m[1], data)
        if method == "GET" and path == f"/nodes/{n}/time":
            return self.time
        if method == "GET" and path == f"/nodes/{n}/tasks":
            return [{"upid": u, "starttime": t["starttime"], "user": t.get("user", "proxer@pve"),
                     **({} if t.get("status") == "running" else {"endtime": t["starttime"]})}
                    for u, t in self.tasks.items()
                    if t["type"] == params["typefilter"] and params.get("vmid") in (None, t["id"])
                    and t["starttime"] >= int(params["since"])]
        m = re.fullmatch(rf"/nodes/{n}/tasks/(UPID:[^/]+)", path)
        if m and method == "DELETE":
            self.tasks[m.group(1)].update(status="stopped", exitstatus="interrupted by signal")
            return None
        m = re.fullmatch(rf"/nodes/{n}/tasks/(UPID:[^/]+)/(status|log)", path)
        if m:
            t = self.tasks[m.group(1)]
            if m.group(2) == "log" and "log" in t:
                start = int(params.get("start", 0))
                return [{"n": i, "t": x} for i, x in enumerate(t["log"], 1)][start:start + int(params["limit"])]
            if m.group(2) == "status" and t.get("status") == "running":
                return {"status": "running", "type": t["type"]}
            if m.group(2) == "log":
                return [{"n": 1, "t": f"task {t['type']}"}, {"n": 2, "t": t["exitstatus"]}]
            return {"status": "stopped", "exitstatus": t["exitstatus"], "type": t["type"]}
        if method == "GET" and path == f"/nodes/{n}/vzdump/extractconfig":
            return "".join(f"{k}: {v}\n" for k, v in self.archives[params["volume"]]["config"].items())
        m = re.fullmatch(rf"/nodes/{n}/storage/([^/]+)/status", path)
        if m:
            return next(s for s in self.storages if s["storage"] == m.group(1))
        m = re.fullmatch(rf"/nodes/{n}/storage/([^/]+)/(content|download-url)", path)
        if m:
            st = m.group(1)
            if m.group(2) == "content":
                if st in self.forbidden_storages:
                    return httpx.Response(403, json={"data": None, "message": "Permission check failed"})
                return [x for x in self.storage_content.get(st, [])
                        if not params.get("content") or x["content"] == params["content"]]
            for k in ("url", "filename", "content", "checksum", "checksum-algorithm"):
                if k not in data:
                    raise ValueError(f"missing {k}")
            self.storage_content.setdefault(st, []).append(
                {"volid": f"{st}:{data['content']}/{data['filename']}", "content": data["content"]})
            return self._upid("download", "")
        if method == "POST" and path == f"/nodes/{n}/qemu" and "archive" in data:
            return self._restore(data, "qemu")
        if method == "POST" and path == f"/nodes/{n}/lxc" and data.get("restore") == "1":
            return self._restore(data, "lxc")
        if method == "POST" and path == f"/nodes/{n}/qemu":
            vmid = int(data.pop("vmid"))
            if vmid in self.vms:
                raise ValueError(f"VM {vmid} already exists")
            cfg = dict(data)
            if "scsi0" in cfg:
                size = "3584M"
                cfg["scsi0"] = f"local-lvm:vm-{vmid}-disk-0,size={size}"
            _allocate(cfg, vmid)
            vm = {"vmid": vmid, "node": n, "status": "stopped", "config": cfg, "polls": 0}
            self.vms[vmid] = vm
            return self._upid("qmcreate", vmid)
        if path == f"/nodes/{n}/aplinfo":
            if method == "GET":
                return self.aplinfo
            self.storage_content.setdefault(data["storage"], []).append(
                {"volid": f"{data['storage']}:vztmpl/{data['template']}", "content": "vztmpl"})
            return self._upid("download", "")
        if method == "POST" and path == f"/nodes/{n}/lxc":
            return self._create_ct(data)
        m = re.fullmatch(rf"/nodes/{n}/(?:qemu|lxc)/(\d+)/rrddata", path)
        if m and method == "GET":
            return self.rrd.get((int(m[1]), params["cf"]), []) if params["timeframe"] == "month" else []
        m = re.fullmatch(rf"/nodes/{n}/lxc/(\d+)(/.*)?", path)
        if m:
            if self.vms[int(m.group(1))].get("type") != "lxc":
                raise KeyError(f"Configuration file 'nodes/{n}/lxc/{m.group(1)}.conf' does not exist")
            return self._ct(method, int(m.group(1)), m.group(2) or "", data)
        m = re.fullmatch(rf"/nodes/{n}/qemu/(\d+)(/.*)?", path)
        if m and self.vms.get(int(m.group(1)), {}).get("type") == "lxc":
            raise KeyError(f"Configuration file 'nodes/{n}/qemu-server/{m.group(1)}.conf' does not exist")
        if m:
            vmid, rest = int(m.group(1)), m.group(2) or ""
            vm = self.vms[vmid]
            cfg = vm["config"]
            if method == "GET" and rest == "/config":
                return dict(cfg)
            if method == "GET" and rest == "/status/current":
                if vm["status"] == "running" and self.auto_poweroff and "cicustom" in cfg:
                    vm["polls"] += 1
                    if vm["polls"] >= 2:
                        vm["status"] = "stopped"
                return {"status": vm["status"], "vmid": vmid}
            if method == "GET" and rest == "/agent/network-get-interfaces":
                if vm["status"] != "running":
                    return httpx.Response(500, json={"data": None, "message": "QEMU guest agent is not running"})
                if vmid in self.agent_ifaces:
                    return {"result": self.agent_ifaces[vmid]}
                ips = self.agent_ips.get(vmid) or ([f"10.0.0.{vmid % 250}"] if self.auto_ip else [])
                return {"result": [
                    {"name": "lo", "ip-addresses": [{"ip-address": "127.0.0.1", "ip-address-type": "ipv4"}]},
                    {"name": "eth0", "ip-addresses": [{"ip-address": ip, "ip-address-type": "ipv4"} for ip in ips]
                     + [{"ip-address": "fe80::1", "ip-address-type": "ipv6"}]}]}
            if method == "POST" and rest == "/clone":
                newid = int(data["newid"])
                if newid in self.vms:
                    raise ValueError(f"VM {newid} already exists")
                if not cfg.get("template"):
                    raise ValueError("source is not a template")
                new = {k: v for k, v in cfg.items() if k not in ("template", "tags")}
                new["name"] = data.get("name", f"Copy-of-VM-{vmid}")
                if data.get("description"):
                    new["description"] = data["description"]
                new["net0"] = re.sub(r"=([0-9A-F:]{17})", f"=BC:24:11:AA:00:{next(self._mac):02X}",
                                     cfg.get("net0", "virtio=BC:24:11:AA:00:01,bridge=vmbr0"), count=1)
                new["scsi0"] = re.sub(r"vm-\d+", f"vm-{newid}", cfg.get("scsi0", ""))
                self.vms[newid] = {"vmid": newid, "node": data.get("target", n), "status": "stopped",
                                   "config": new, "polls": 0}
                return self._upid("qmclone", vmid)
            if method in ("POST", "PUT") and rest == "/config":
                for k in [x for x in data.pop("delete", "").split(",") if x]:
                    cfg.pop(k, None)
                for k, v in list(data.items()):
                    if re.fullmatch(r"net\d+", k):
                        model, _, rest = v.partition(",")
                        if "=" not in model:  # Proxmox generates a MAC for a new card
                            data[k] = f"{model}=BC:24:11:BB:00:{next(self._mac):02X}" + (f",{rest}" if rest else "")
                        elif not re.fullmatch(r"\w+=([0-9A-F]{2}:){5}[0-9A-F]{2}", model):
                            raise ValueError(f"invalid format - {k}: {v}")
                cfg.update(data)
                _allocate(cfg, vmid)
                return self._upid("qmconfig", vmid) if method == "POST" else None
            if method == "PUT" and rest == "/resize":
                disk, size = data["disk"], data["size"]
                cur = re.search(r"size=(\d+)([MG])", cfg[disk])
                cur_gb = int(cur.group(1)) / (1024 if cur.group(2) == "M" else 1)
                want = int(size.rstrip("G").lstrip("+"))
                if want < cur_gb:
                    raise ValueError("shrinking disks is not supported")
                cfg[disk] = re.sub(r"size=\d+[MG]", f"size={want}G", cfg[disk])
                return self._upid("resize", vmid)
            if method == "PUT" and rest == "/cloudinit":
                return None
            if method == "POST" and rest.startswith("/status/"):
                verb = rest.rsplit("/", 1)[-1]
                if cfg.get("template"):
                    raise ValueError("cannot start a template")
                vm["status"] = "running" if verb in ("start", "reboot", "reset") else "stopped"
                vm["polls"] = 0
                return self._upid(f"qm{verb}", vmid)
            if method == "POST" and rest == "/template":
                if vm["status"] != "stopped":
                    raise ValueError("VM is running")
                cfg["template"] = 1
                self._lagging[vmid] = self.resource_lag
                return self._upid("qmtemplate", vmid)
            if method == "DELETE" and rest == "":
                if vm["status"] == "running":
                    raise ValueError("VM is running - destroy failed")
                if vmid in self.undeletable:
                    raise ValueError("base volume is still in use by linked cloned")
                del self.vms[vmid]
                return self._upid("qmdestroy", vmid)
        return httpx.Response(501, json={"data": None, "message": f"fake has no {method} {path}"})

    # --- containers ----------------------------------------------------------------------
    def _create_ct(self, data: dict):
        vmid = int(data.pop("vmid"))
        if vmid in self.vms:
            raise ValueError(f"CT {vmid} already exists on node '{self.node}'")
        volid = data.pop("ostemplate")
        st = volid.split(":")[0]
        on_disk = self.vztmpl_dir and (self.vztmpl_dir / volid.rsplit("/", 1)[-1]).is_file()
        if not on_disk and not any(x["volid"] == volid for x in self.storage_content.get(st, [])):
            raise ValueError(f"volume '{volid}' does not exist")
        if data.pop("unprivileged", "0") != "1":
            return httpx.Response(403, json={"data": None, "message": "Permission check failed (/, Sys.Modify)"})
        if set(re.findall(r"(\w+)=", data.get("features", ""))) - {"nesting"}:
            return httpx.Response(403, json={"data": None, "message": "only allowed for root@pam"})
        if "tags" in data:  # checked on /vms/<id>, not on the pool the container is about to join
            return httpx.Response(403, json={"data": None, "message": f"Permission check failed (/vms/{vmid}, "
                                                                      f"VM.Config.Options)"})
        keep = {k: v for k, v in data.items() if k not in ("pool", "ssh-public-keys")}
        self.vms[vmid] = {"vmid": vmid, "node": self.node, "status": "stopped", "polls": 0, "type": "lxc",
                          "config": {"arch": "amd64", "ostype": "debian", "unprivileged": 1}}
        self._ct_config(vmid, keep)
        return self._upid("vzcreate", vmid)

    def _ct_config(self, vmid: int, data: dict) -> None:
        cfg = self.vms[vmid]["config"]
        for k in [x for x in data.pop("delete", "").split(",") if x]:
            cfg.pop(k, None)
        for k, v in list(data.items()):
            if re.fullmatch(r"net\d+", k):
                if not v.startswith("name="):
                    raise ValueError(f"invalid format - {k}: {v}")
                if "hwaddr=" not in v:
                    data[k] = v + f",hwaddr=BC:24:11:DD:00:{next(self._mac):02X}"
            elif m := re.fullmatch(r"([\w-]+):(\d+)((?:,.*)?)", v) if re.fullmatch(r"rootfs|mp\d+", k) else None:
                n = 0 if k == "rootfs" else int(k[2:]) + 1
                data[k] = f"{m.group(1)}:vm-{vmid}-disk-{n}{m.group(3)},size={m.group(2)}G"
            elif k not in ("hostname", "cores", "memory", "swap", "features", "onboot", "tags", "description"):
                raise ValueError(f"{k}: property is not defined in schema")
        cfg.update(data)

    def _ct(self, method: str, vmid: int, rest: str, data: dict):
        vm = self.vms[vmid]
        cfg = vm["config"]
        if method == "GET" and rest == "/config":
            return dict(cfg)
        if method == "GET" and rest == "/status/current":
            return {"status": vm["status"], "vmid": vmid}
        if method == "GET" and rest == "/interfaces":
            if vm["status"] != "running":
                return None
            return [{"name": "lo", "hwaddr": "00:00:00:00:00:00", "inet": "127.0.0.1/8", "inet6": "::1/128"},
                    {"name": "eth0", "hwaddr": re.search(r"hwaddr=([^,]+)", cfg["net0"])[1].lower(),
                     **({"inet": f"10.0.0.{vmid % 250}/24"} if self.auto_ip else {})}]
        if method == "PUT" and rest == "/config":
            self._ct_config(vmid, data)
            return None
        if method == "PUT" and rest == "/resize":
            cfg[data["disk"]] = re.sub(r"size=\d+G", f"size={data['size']}", cfg[data["disk"]])
            return self._upid("resize", vmid)
        if method == "POST" and rest.startswith("/status/"):
            verb = rest.rsplit("/", 1)[-1]
            if verb not in ("start", "stop", "shutdown", "reboot"):
                return httpx.Response(501, json={"data": None})
            vm["status"] = "running" if verb in ("start", "reboot") else "stopped"
            return self._upid(f"vz{verb}", vmid)
        if method == "DELETE" and rest == "":
            if vm["status"] == "running":
                raise ValueError(f"unable to destroy CT {vmid} - container is running")
            del self.vms[vmid]
            return self._upid("vzdestroy", vmid)
        return httpx.Response(501, json={"data": None, "message": f"fake has no {method} lxc {rest}"})


def _template(file: str, section: str = "system") -> dict:
    return {"template": file, "section": section, "type": "lxc", "sha512sum": "0" * 128,
            "location": f"http://download.proxmox.com/images/{section}/{file}"}


def _allocate(cfg: dict, vmid: int) -> None:
    """``scsi10=local-lvm:50,discard=on`` asks for a new 50 GB volume; Proxmox stores the volume it made."""
    for key, value in list(cfg.items()):
        m = re.fullmatch(r"([\w-]+):(\d+)((?:,.*)?)", str(value)) if re.fullmatch(r"scsi\d+", key) else None
        if m:
            cfg[key] = f"{m.group(1)}:vm-{vmid}-disk-{key[4:]}{m.group(3)},size={m.group(2)}G"
