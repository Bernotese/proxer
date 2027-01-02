"""The engine as one object: what jobs, the scheduler, the API and the CLI call."""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .. import claims
from ..grants import freeze
from ..models import (
    SERVICE_USER,
    SPACE_LIMIT,
    VM,
    App,
    Baseline,
    Certificate,
    Host,
    Machine,
    ModuleSelection,
    PipelineStep,
)
from ..openchanges import OpenChanges
from ..proxmox import ProxmoxClient, ProxmoxError, StatusService
from ..restoretests import RestoreTests
from ..servicechecks import ServiceChecks
from ..store import BASELINE_SECRETS, JOB_SECRETS, Store, input_secret_name
from . import EngineError, Reporter, appupdate, cancelled, cut_short, imageversions, publish, sizing, space
from .appsets import APP_SECRETS, AppSetError, Derived, Placed, with_requires
from .backups import Scheduled
from .containers import CONTAINER_TAG, ensure_login
from .hosts import bootstrap_script
from .images import ImageBuilder
from .modules import RunResult, base_id, run_modules, vm_context, with_checks
from .parallel import each
from .publish import Publisher
from .servicechecks import ask_all, normalize
from .ssh import Connection, SSHConnection
from .steps import StepError
from .survey import survey
from .updates import (
    BACK_WITHIN,
    HOST_BACK_WITHIN,
    RUNNING_IMAGES,
    UpdateReport,
    UpgradeOptions,
    collect,
    health,
    images_moved,
    upgrade,
    wait_healthy,
)
from .vms import (
    MANAGED_TAG,
    ApplyOptions,
    Change,
    Plan,
    VMApplier,
    VMPlan,
    api_of,
    is_managed,
    is_ours,
    needed_tags,
    nic_mac,
    plan,
    row_managed,
    ssh_keys_for,
    unconfirmed_replaces,
)
from .vulns import Osv, finding_key, new_findings
from .vulns import scan as vuln_scan

log = logging.getLogger(__name__)
SERVICE_WAIT = 10  # seconds a service check is asked again before it counts as failed, outside of a rollout
SSH_KEY = re.compile(r"^(ssh-|ecdsa-|sk-)\S+ AAAA\S+")


def _within_limit(r: Reporter, app: App) -> None:
    """A limited account started this run: the app may not have moved to a machine its rights were not checked for."""
    limit = getattr(r, "limited_to", None)
    if limit is not None and not limit.issuperset(app.machines):
        raise EngineError(f"the machines of the app '{app.id}' changed while the run was started; start it again")


class Engine:
    def __init__(self, store: Store, status: StatusService, ssh_key: Path, proxer_key: callable):  # type: ignore[valid-type]
        self.store, self.status, self.ssh_key = store, status, ssh_key
        self.proxer_key = proxer_key  # () -> public key or None
        self.connect = self._ssh  # tests replace this: (vm, host) -> Connection
        self.osv_transport = None  # tests put an httpx.MockTransport here (OSV.dev)
        # called after an update check with {vm: [finding, ...]}: what the last scan did not have
        self.on_new_findings: Callable[[dict[str, list[dict]]], str | None] | None = None
        # called after a drift check: (reporter, the report before, the new one, guests checked, cut short)
        self.on_drift: Callable[[Reporter, dict, dict, bool, bool], None] | None = None
        # Called after an update check with the report of every checked machine; returns a log line.
        self.on_updates: Callable[[list[dict]], str | None] | None = None
        self.registry = imageversions.Registry()  # tests give it an httpx.MockTransport
        self.template_http = None  # tests put an httpx.Client here (download of a container template)
        # The service checks of every machine and what they said last (proxer/servicechecks.py)
        self.service_state = ServiceChecks(store.state_dir / "service-checks")
        self.space_state = space.SpaceState(store.state_dir / "space.json")
        self.sizing_state = sizing.SizingState(store.state_dir / "sizing.json")
        # The reports of the restore tests, and the copies they made (engine/restoretest.py)
        self.restores = RestoreTests(store.state_dir / "restore-tests")
        self.restores.remove = self._remove_copy
        # What of the spec is rolled out, for the changes that are not (proxer/openchanges.py)
        self.open = OpenChanges(store, proxer_key)
        # Called with the service checks whose answer changed in a run: a service that is down or back.
        self.on_services: Callable[[list[dict]], None] | None = None
        self.certbot = None  # tests put a fake runner here (engine/certs.py: Runner)
        self.health_sleep: Callable[[float], None] = time.sleep  # the pauses of a health check and of a reboot
        # The callbacks above read and write state of their own, and machines and runs can go side by side
        self._telling = threading.Lock()
        self._building = threading.Lock()  # one missing image at a time (_build_missing)

    # --- plumbing -------------------------------------------------------------
    def at_once(self) -> int:
        """On how many machines a run that only reads works at the same time (engine/parallel.py)."""
        return self.store.load_settings().parallel_machines

    def client(self, timeout: float = 60) -> ProxmoxClient:
        return self.status.client(self.store.load_settings(), timeout=timeout)

    def _ssh(self, vm: Machine, host: str) -> Connection:
        st = self.store.state_dir / "ssh"
        return SSHConnection(host, vm.user, self.ssh_key,
                             known_hosts=st / "known_hosts" / f"{vm.name}-{vm.vmid or 0}",
                             control_dir=Path("/tmp") / f"proxer-ssh-{self.store.root.stat().st_ino}",
                             port=vm.ssh_port, alias=f"{vm.name}-{vm.vmid or 0}",
                             rekey=self._rekey(vm.name, vm.vmid))

    def guest(self, vm: Machine, host: str, r: Reporter, wait: float = 0, change: bool = True) -> Connection:
        """The connection to a machine for a run. A container gets its login here when it has none yet
        (``change``: not in a run that only looks)."""
        conn = self.connect(vm, host)
        if isinstance(conn, SSHConnection):
            conn.stop = lambda: cut_short(r)
        if change and not isinstance(vm, Host) and vm.is_container:
            key = self.proxer_key()
            ensure_login(conn, lambda: self.connect(vm.model_copy(update={"user": "root"}), host), vm, host, key,
                         ssh_keys_for(vm, self.store.load_settings(), key), r, wait)
        return conn

    def _rekey(self, name: str, vmid: int | None) -> Path:
        return self.store.state_dir / "ssh" / "rekey" / f"{name}-{vmid or 0}"

    def expect_new_host_key(self, name: str, vmid: int | None) -> None:
        """Other cloud-init data (user, SSH keys, address) make cloud-init treat the next boot as a first
        boot: it creates new SSH host keys. Proxer caused that change, so it accepts one new key."""
        f = self._rekey(name, vmid)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.touch()

    def forget_host_key(self, name: str, vmid: int | None) -> None:
        """A new, rebuilt or destroyed VM gets a new host key: drop the old one (known_hosts file of the
        alias ``<name>-<vmid>``) so the next login does not fail, and close a connection that is still
        shared with the old guest."""
        (self.store.state_dir / "ssh" / "known_hosts" / f"{name}-{vmid or 0}").unlink(missing_ok=True)
        self._rekey(name, vmid).unlink(missing_ok=True)
        vm = self.store.try_machine(name)
        host = vm.address if isinstance(vm, Host) else \
            (self.store.load_outputs().get(name) or {}).get("ipv4") or \
            (vm.network.address.split("/")[0] if vm and vm.network.address else None)
        if not vm or not host:
            return
        conn = self._ssh(vm if isinstance(vm, Host) else vm.model_copy(update={"vmid": vmid}), str(host))
        conn.unshare("exit")

    def known_vmids(self) -> dict[str, int]:
        return {k: int(v["vm_id"]) for k, v in self.store.load_outputs().items()
                if isinstance(v, dict) and v.get("vm_id")}

    def address(self, vm: Machine, client: ProxmoxClient | None = None) -> str | None:
        """Where Proxer reaches the VM: net0's static address, else what the guest agent reports for
        net0 (its MAC), else the last address recorded for this very VM ID."""
        if isinstance(vm, Host):
            return vm.address
        if vm.network.mode == "static" and vm.network.address:
            return vm.network.address.split("/")[0]
        if client and vm.vmid:
            s = self.store.load_settings()
            mac = vm.network.mac or nic_mac(self._pve_config(client, vm).get("net0", ""))
            try:
                ips = client.guest_ipv4(vm.node or s.default_node, vm.vmid, mac, api=api_of(vm))
            except ProxmoxError as e:
                log.debug("%s: guest agent of VM %s gave no address: %s", vm.name, vm.vmid, e)
                ips = []
            if ips:
                self.store.record_address(vm.name, vm.vmid, ips)
                return ips[0]
        return self.store.vm_address(vm)

    # --- VMs ------------------------------------------------------------------
    def plan(self, client: ProxmoxClient | None = None) -> Plan:
        own = client is None
        c = client or self.client()
        try:
            specs = self.store.vm_files()
            s = self.store.load_settings()
            p = plan(c, s, [vm for _, vm in specs], self.proxer_key(),
                     self.known_vmids(), broken=self.store.broken_vms(), files=[f for f, _ in specs],
                     half_made=self.open.half_made(), images={i.id for i in self.store.list_images()},
                     noted=self.open.vmids())
            self.open.planned(p, s)
            return p
        finally:
            if own:
                c.close()

    def apply(self, r: Reporter, opts: ApplyOptions, failed: list[str] | None = None) -> bool:
        """``failed``: filled with what did not work, the names of machines and the applier's own marks
        (``replace``, ``cancelled``, ``destroy``), for a deploy that goes on with the other machines."""
        c = self.client()
        try:
            self.tag_half_made(c, r)
            p = self.plan(c)
            self._report_plan(r, p, opts.only)
            if self._build_missing(r, p, opts):
                p = self.plan(c)
            created: list[str] = []

            def on_vmid(name: str, vmid: int) -> None:
                # Also after a replace: the rebuilt guest has a new host key and maybe a new address.
                self.forget_host_key(name, vmid)
                self.service_state.forget(name)  # nothing of what was checked is installed there yet
                self.space_state.forget(name)
                self.sizing_state.forget(name)
                self.open.created(name, vmid, getattr(r, "id", None))
                self.store.record_address(name, vmid, [])
                self.store.set_vmid(name, vmid)
                created.append(name)
                try:
                    self.store.commit(f"proxer: {name} is VM {vmid}", paths=[f"vms/{name}.yaml"])
                except (subprocess.CalledProcessError, OSError) as e:
                    # The VM ID is in the file; the commit at the end of the job picks it up. A git
                    # problem (a parallel commit, a lock file) must not abort the apply after a clone.
                    log.warning("apply: VM ID %s of %s is saved but not committed yet: %s", vmid, name,
                                type(e).__name__)
                    r.log(f"! {name}: VM ID {vmid} is saved; the git commit failed and is retried at the end")

            def on_address(name: str, vmid: int, ips: list[str]) -> None:
                self.store.record_address(name, vmid, ips)
                vm = self.store.try_vm(name) if name in created else None
                img = self.store.get_image(vm.image) if vm and not vm.imported else None
                if vm and (web := vm.web or (img.web if img else None)):
                    r.log(f"✔ {name}: web interface {web.replace('{address}', ips[0])} (the first start may take "
                          f"some minutes)")

            def on_login(vm: VM, host: str) -> None:
                # The container exists whatever comes of this; the next run on it tries again.
                self.guest(self.store.get_vm(vm.name) or vm, host, r, wait=90)

            s = self.store.load_settings()
            applier = VMApplier(c, s, self.proxer_key(), r, on_vmid, on_address, opts, on_login, self.template_http,
                                self.open.making, self.open.tagged)
            ok = applier.run(p)
            if failed is not None:
                failed.extend(applier.failed)
            self.open.applied(applier.done, s)
            for vp in p.vms:
                if vp.exists and vp.new_cloudinit and vp.vm.name not in applier.failed:
                    self.expect_new_host_key(vp.vm.name, vp.vmid)
            for vp in applier.done:
                if vp.exists and vp.status == "running" and \
                        (due := [ch.field for ch in vp.changes if ch.field and "after a reboot" in ch.note]):
                    self.open.reboot_due(vp.vm.name, due)
            if applier.destroyed:  # VMs removed from the spec: forget their address and host key too
                with self.store.lock:
                    out = self.store.load_outputs()
                    for name, vmid in applier.destroyed:
                        self.forget_host_key(name, vmid)
                        self.service_state.forget(name)
                        self.space_state.forget(name)
                        self.sizing_state.forget(name)
                        self.open.orphan_gone(name, vmid)
                        if (out.get(name) or {}).get("vm_id") in (vmid, str(vmid)):
                            out.pop(name, None)
                    self.store.save_outputs(out)
            self.status.clear()
            for name, entry in list(self.store.load_outputs().items()):
                if opts.only is not None and name not in opts.only:
                    continue  # another run may be creating it right now
                vm = self.store.try_vm(name)  # a broken file is reported by the plan, not fatal here
                if vm and vm.vmid and isinstance(entry, dict) and entry.get("vm_id") != vm.vmid:
                    self.store.record_address(name, vm.vmid, [])
            return ok
        finally:
            c.close()

    def _build_missing(self, r: Reporter, p: Plan, opts: ApplyOptions) -> bool:
        """Build the images the machines of this run are made from and that have no template yet. True: something
        was built, so the plan has to be made again. A build that fails costs only the machines that need it."""
        if unconfirmed_replaces(p, opts):
            return False  # the run changes nothing, and says so
        built = False
        due = [vp for vp in p.vms if vp.build and (opts.only is None or vp.vm.name in opts.only)
               and (not vp.exists or opts.allow_replace) and not any(ch.kind == "error" for ch in vp.changes)]
        for image in dict.fromkeys(vp.build for vp in due):
            # Another rollout may be building the same one right now: wait for it, then use what it made.
            while not self._building.acquire(timeout=1):
                if cancelled(r):
                    return built
            try:
                if cancelled(r):
                    return built
                if not self.image_versions().get(image):
                    r.log(f"… {image}: not built yet, building it first. This takes some minutes")
                    self.build_image(r, image)
                built = True
            except (EngineError, ProxmoxError) as e:
                r.log(f"✘ {image}: {e}")
            finally:
                self._building.release()
        return built

    def tag_half_made(self, c: ProxmoxClient, r: Reporter) -> None:
        """Machines an interrupted run made and that no spec stands for any more get Proxer's tag: from then on they
        are listed as no longer in the spec, instead of being lost on Proxmox. One that has its spec is finished
        by the next rollout (vms.plan)."""
        for name, note in self.open.half_made().items():
            vm = self.store.try_vm(name)
            if vm is not None and vm.vmid in (None, note["vmid"]) or f"vms/{name}.yaml" in self.store.broken_vms():
                continue
            row = next((x for x in (c.get("/cluster/resources", type="vm") or []) if x.get("vmid") == note["vmid"]
                        and not x.get("template")), None)
            if row is None:
                self.open.tagged(name)
                continue
            base = f"/nodes/{row.get('node')}/{row.get('type')}/{row['vmid']}/config"
            config = c.get(base) or {}
            if config.get("lock"):
                continue
            if is_ours(config, note["mark"]):
                tags = [MANAGED_TAG, *([CONTAINER_TAG] if row.get("type") == "lxc" else [])]
                if row.get("type") == "lxc":
                    c.put(base, tags=";".join(tags))
                else:
                    c.wait_task(str(row.get("node")), c.post(base, tags=";".join(tags)))
                r.log(f"! {name} (VM {row['vmid']}): made by a run that was interrupted, and no longer in the spec")
            self.open.tagged(name)

    def tidy_half_made(self) -> None:
        """The same after Proxer has started. Without an answer from Proxmox the next rollout does it."""
        try:
            c = self.client()
            try:
                self.tag_half_made(c, _Quiet())
            finally:
                c.close()
        except (ProxmoxError, EngineError) as e:
            log.warning("a machine an interrupted run has made is not looked at yet: %s", e)

    def _report_plan(self, r: Reporter, p: Plan, only: set[str] | None = None) -> None:
        plan = p.to_dict(only)
        r.event("plan", **plan)
        changes = [c for c in p.changes if only is None or c.vm in only]
        if not changes:
            r.log("Plan: nothing to change")
            return
        counts = ", ".join(f"{n} {k}" for k, n in sorted(plan["summary"].items()))
        r.log(f"Plan: {counts}")
        for ch in changes:
            what = f" {ch.field}: {_short(ch.current)} → {_short(ch.desired)}" if ch.field else ""
            r.log(f"  {ch.kind:<8} {ch.vm}{what}" + (f"  ({ch.note})" if ch.note else ""))

    def destroy(self, r: Reporter, names: list[str] | None) -> bool:
        c = self.client()
        try:
            p = self.plan(c)
            targets = [vp for vp in p.vms if vp.exists and (names is None or vp.vm.name in names)]
            if names is None and p.broken:
                for ch in p.broken:
                    r.log(f"✘ {ch.vm}: {ch.note}")
                r.log("✘ refusing to destroy every VM while spec files do not load")
                return False
            if names is None and p.conflicts:
                for ch in p.conflicts:
                    r.log(f"✘ {ch.vm}: {ch.note}")
                r.log("✘ refusing to destroy every VM while spec files claim the same VM")
                return False
            ok = True
            def has_error(vp: VMPlan) -> bool:
                return any(ch.kind == "error" for ch in vp.changes)

            for vp in [t for t in targets if has_error(t)]:
                for ch in vp.changes:
                    if ch.kind == "error":
                        r.log(f"✘ {vp.vm.name}: not destroyed: {ch.note}")
                ok = False
            targets = [t for t in targets if not has_error(t)]
            if not targets:
                r.log("Nothing to destroy")
                return ok
            applier = VMApplier(c, self.store.load_settings(), self.proxer_key(), r,
                                lambda *_: None, lambda *_: None, ApplyOptions())
            for vp in targets:
                # Before every target, not only the first: a cancel stops the run in front of the next
                # destroy. The one that already started is finished, with its address data cleaned up.
                if cancelled(r):
                    r.log("! cancelled: the remaining machines are not destroyed")
                    ok = False
                    break
                try:
                    applier.destroy(vp.vmid or 0, vp.node, vp.vm.name, container=vp.vm.is_container)
                    self.forget_host_key(vp.vm.name, vp.vmid)
                    self.service_state.forget(vp.vm.name)
                    self.space_state.forget(vp.vm.name)
                    self.sizing_state.forget(vp.vm.name)
                    self.open.destroyed(vp.vm.name)
                    with self.store.lock:
                        out = self.store.load_outputs()
                        out.pop(vp.vm.name, None)
                        self.store.save_outputs(out)
                except ProxmoxError as e:
                    r.log(f"✘ {vp.vm.name}: {e}")
                    ok = False
            self.status.clear()
            return ok
        finally:
            c.close()

    def renamed(self, r: Reporter, name: str, old: str) -> bool:
        """Bring the new name of a machine to Proxmox and to the DNS servers (rename.py changed the workspace
        before). Nothing else that is open gets rolled out. Can be repeated; an apply and a dns-apply do the same."""
        vm = self.store.get_machine(name)
        if vm is None:
            raise EngineError(f"no machine named {name} in the spec")
        ok = isinstance(vm, Host) or self._name_on_proxmox(r, name)
        return self._names_in_dns(r, vm, old) and ok

    def _name_on_proxmox(self, r: Reporter, name: str) -> bool:
        c = self.client()
        try:
            s, p = self.store.load_settings(), self.plan(c)
            vp = next((x for x in p.vms if x.vm.name == name), None)
            if vp is None or not vp.exists and not any(ch.kind == "error" for ch in vp.changes):
                r.log(f"– {name}: not on Proxmox yet, nothing to rename there")
                return True
            # Only what stands in the way of the name; whatever else is open stays open.
            vp.changes = [ch for ch in vp.changes if ch.kind in ("unmanaged", "error") and ch.field is None]
            # A run before this one may have changed the name and failed at the cloud-init drive: do it once more.
            if not vp.changes and ((now := vp.actual.get("name")) != name or self.open.drive_due(name)):
                vp.changes = [Change(name, "update", "name", now, name, vmid=vp.vmid,
                                     note="the guest takes its new host name after a reboot")]
            if not vp.changes:
                r.log(f"✔ {name}: has its name on Proxmox")
                return True
            applier = VMApplier(c, s, self.proxer_key(), r, lambda *_: None, lambda *_: None,
                                ApplyOptions(wait_for_ip=False))
            ok = applier.run(Plan(vms=[vp]))
            if applier.done and vp.new_cloudinit:
                self.expect_new_host_key(name, vp.vmid)
            if applier.done:
                self.open.name_applied(name, s)
            elif vp.new_cloudinit:
                self.open.drive_failed(name)
            return ok
        finally:
            self.status.clear()
            c.close()

    def _names_in_dns(self, r: Reporter, vm: Machine, old: str) -> bool:
        from ..integrations import IntegrationError
        from .dns import DnsRunner, names_after_rename

        ok = True
        dns = DnsRunner(self.store, self.address, _actor(r))
        for integ in dns.targets(None):
            try:
                names = names_after_rename(self.store, integ, vm, old)
            except IntegrationError as e:
                r.log(f"✘ {integ.id}: {e}")
                ok = False
                continue
            if names:
                report = dns.one(r, integ, apply=True, only=names, whole=True)
                ok = ok and not report["error"] and not report["failed"]
        return ok

    def service_user(self, r: Reporter, names: list[str]) -> bool:
        """Moves Proxer's login on machines that were set up with another user name to SERVICE_USER: in with the old
        one, make the account, test login and sudo, and only then switch. The old account stays as it is."""
        if not names:
            raise EngineError("service-user needs a target machine, or options.machines")
        key = self.proxer_key()
        if not key:
            raise EngineError("Proxer has no SSH key")
        ok, c = True, self._client_or_none()
        for name in names:
            if cancelled(r):
                r.log("! cancelled: the remaining machines are left as they are")
                break
            vm = self.store.get_machine(name)
            if vm is None:
                raise EngineError(f"unknown machine '{name}'")
            if vm.user == SERVICE_USER:
                r.log(f"✔ {name}: Proxer already logs in as '{SERVICE_USER}'")
                r.event("host", vm=name, status="done")
                continue
            why = self.hands_off(vm, c) or self._move_login(r, vm, key, c)
            r.event("host", vm=name, status="failed" if why else "done", **({"error": why} if why else {}))
            if why:
                r.log(f"✘ {name}: {why}")
                ok = False
        return ok

    def _move_login(self, r: Reporter, vm: Machine, key: str, c: ProxmoxClient | None) -> str:
        """One machine for service_user. Returns why it was left as it is, '' when Proxer works as SERVICE_USER now."""
        host = self.address(vm, c)
        if not host:
            return "no address yet (static IP, or a running guest agent, is needed)"

        def login(user: str) -> Connection:
            conn = self.connect(vm.model_copy(update={"user": user}), host)
            if isinstance(conn, SSHConnection):
                conn.unshare()  # a login from before says nothing about now
            return conn

        new = login(SERVICE_USER)
        if not new.run("true", timeout=60).ok:
            # the name in the spec, or the one the machine was made with when somebody changed the spec since
            tried = list(dict.fromkeys(u for u in (vm.user, self.open.login_fixed(vm)[1]) if u and u != SERVICE_USER))
            for user in tried:
                old = login(user)
                if (res := old.run("true", timeout=60)).ok:
                    break
            else:
                return f"no login as {' or '.join(tried)}: {_last_line(res.err)}"
            r.log(f"… {vm.name}: logged in as '{user}', setting up '{SERVICE_USER}'")
            who = Host(name=vm.name, address=host, user=SERVICE_USER, ssh_port=vm.ssh_port)
            res = old.run("set -- --force\n" + bootstrap_script(who, key), timeout=900)
            if not res.ok:
                return f"the account '{SERVICE_USER}' could not be set up: {_last_line(res.err or res.out)}"
            new = login(SERVICE_USER)
        # every command goes through sudo (ssh.py), so this tests both
        res = new.run("id -u", timeout=60)
        if not res.ok or res.out.strip() != "0":
            return (f"'{SERVICE_USER}' is set up but cannot log in and use sudo ({_last_line(res.err)}). Proxer stays "
                    f"with '{vm.user}'. Often the SSH server limits who may log in (AllowUsers, AllowGroups)")
        with self.store.lock:
            now = self.store.get_machine(vm.name)
            if now is None:
                return "it is no longer in the spec"
            moved = now.model_copy(update={"user": SERVICE_USER})
            if isinstance(moved, Host):
                state = self.store.load_host_states().get(vm.name)
                self.store.save_host(moved, _actor(r))
                if state:
                    self.store.save_host_state(vm.name, {**state, "endpoint": moved.endpoint})
            else:
                self.store.save_vm(moved, _actor(r))
            folder = "hosts" if isinstance(moved, Host) else "vms"
            self.store.commit(f"proxer: {vm.name} logs in as {SERVICE_USER}", paths=[f"{folder}/{vm.name}.yaml"])
        self.open.login(vm.name, SERVICE_USER)
        self.open.access(vm.name, True)
        r.log(f"✔ {vm.name}: Proxer logs in as '{SERVICE_USER}' now. The account '{vm.user}' stays as it is")
        return ""

    def power_all(self, r: Reporter, names: list[str], action: str) -> bool:
        """One after the other; a machine that does not do it is no reason to leave out the others."""
        if len(names) == 1:
            self.power(r, names[0], action)
            return True
        failed = []
        for name in names:
            if cancelled(r):
                r.log("! cancelled: the remaining machines are left as they are")
                break
            try:
                self.power(r, name, action)
            except (EngineError, ProxmoxError) as e:
                r.log(f"✘ {e}" if name in str(e) else f"✘ {name}: {e}")
                failed.append(name)
        return not failed

    def power(self, r: Reporter, name: str, action: str) -> None:
        if self.store.try_host(name):
            raise EngineError(f"{name} is a physical host: Proxer has no power control over it")
        vm = self.store.get_vm(name)
        if not vm or not vm.vmid:
            raise EngineError(f"{name} has no VM on Proxmox yet")
        node = vm.node or self.store.load_settings().default_node
        verbs = {"start": "start", "stop": "stop", "shutdown": "shutdown", "reboot": "reboot", "reset": "reset"}
        if action not in verbs:
            raise EngineError(f"unknown action {action}")
        if vm.is_container and action == "reset":
            raise EngineError(f"{name} is a container, which has no reset: use reboot, or stop and start")
        c = self.client()
        try:
            # Same ownership rule as apply: only a VM or container (no template) with Proxer's tags is touched.
            # The VM ID in the spec alone is not enough, it could point at any VM on the cluster.
            row = next((x for x in (c.get("/cluster/resources", type="vm") or [])
                        if str(x.get("vmid")) == str(vm.vmid)), None)
            if row is None:
                raise EngineError(f"{name}: VM {vm.vmid} does not exist on Proxmox")
            if row.get("type") != api_of(vm) or row.get("template") or not row_managed(row):
                raise EngineError(f"{name}: VM {vm.vmid} '{row.get('name')}' is not a "
                                  f"{'container' if vm.is_container else 'VM'} managed by Proxer "
                                  f"(no '{needed_tags(vm)}' tag); refusing to {action} it")
            node = str(row.get("node") or node)
            r.log(f"… {name}: {action}")
            c.wait_task(node, c.post(f"/nodes/{node}/{api_of(vm)}/{vm.vmid}/status/{verbs[action]}"), timeout=300)
            r.log(f"✔ {name}: {action} done")
        finally:
            self.status.clear()
            c.close()

    # --- guests -----------------------------------------------------------------
    def configure(self, r: Reporter, names: list[str] | None = None, check_only: bool = False,
                  modules: list[ModuleSelection] | None = None, secrets: dict | None = None,
                  place: str | None = None, remove: bool = False, only: set[str] | None = None,
                  stop: bool = False, addresses: bool = True, skip: set[str] | None = None,
                  part: dict[str, Any] | None = None) -> list[RunResult]:
        """Run modules on guests. ``modules=None``: each VM's own modules (baseline first). A list: exactly
        these modules with these inputs on every VM in ``names`` (a job's own module list); ``secrets``
        then holds the stored secret inputs of that list and wins over the VM's own;
        ``place`` says whose list it is (``_job.<id>``). A module reads only secrets that are approved for it
        there (grants.py), whoever or whatever started the run. ``only``: of the machines' modules just these
        (keys); ``remove``: run their `remove` steps instead (see remove_module);
        ``stop``: after a module that failed, the others of that machine do not run; ``addresses``: ask the addresses
        of the machine's apps too (app-install does it itself, after it has set them up); ``skip``: machines that are
        left out whatever ``names`` says (a deploy whose Proxmox part failed for them); ``part``: which of each
        machine's modules, as models.PartOpts says it (``part``, ``only`` or ``app``)."""
        baseline = self.store.load_baseline()
        vms = [v for v in self.store.list_machines() if (names is None or v.name in names)
               and v.name not in (skip or ()) and (modules is not None or self.store.selections(v, baseline))]
        if names is None:
            vms = [v for v in vms if v.started]
        if part and modules is None:
            if missing := self._no_such_part(part):
                raise EngineError(missing)
            vms = [v for v in vms if self.part_of(v, part, baseline)]
        if not vms or modules == []:
            r.log(f"{', '.join(names)}: no modules to configure" if names else "No machine with modules to configure")
            return []
        ids = only if only is not None else {m.key for m in modules} if modules is not None else \
            {i for v in vms for i, _, _ in self.store.selections(v, baseline)}
        # the files the approvals are checked against are the ones that run
        copies = tempfile.TemporaryDirectory(prefix="proxer-run-")
        mods = freeze(self.store.modules(), ids, Path(copies.name))
        c = self._client_or_none()
        picked = only
        claim = None if check_only else getattr(getattr(r, "job", r), "claim", None)

        def one(r: Reporter, vm: Machine) -> RunResult | None:
            if note := self.hands_off(vm, c):
                r.log(f"– {vm.name}: skipped, {note}")
                r.event("host", vm=vm.name, status="skipped", note=note)
                return None
            host = self.address(vm, c)
            if not host:
                r.log(f"✘ {vm.name}: no address yet (static IP, or a running guest agent, is needed)")
                self.open.access(vm.name, False, "no address yet")
                return RunResult(vm=vm.name, error="no address")
            conn = self.guest(vm, host, r, change=not check_only)
            only = picked if picked is not None else self.part_of(vm, part, baseline) if part else None
            waiting: set[str] = set()  # modules of apps whose update is for app-install
            ran_apps: list[tuple[App, Derived, bool]] = []
            if modules is None:
                chosen = self.store.selections(vm, baseline)
                for problem in self.store.app_problems(vm.name):
                    r.log(f"! {vm.name}: {problem}")
                if picked is None and not check_only:
                    waiting, ran_apps = self._app_updates(r, vm, only)
                sels = [(i, inp) for i, inp, _ in chosen if (only is None or i in only) and i not in waiting]
                if not sels:
                    r.log(f"– {vm.name}: nothing to do in this part")
                    return None
                places = {i: BASELINE_SECRETS if origin == "baseline" else
                          APP_SECRETS + origin[4:] if origin.startswith("app:") else vm.name
                          for i, _, origin in chosen}
                run_secrets = {i: s for i, s in self.store.run_secrets(vm, baseline).items()
                               if only is None or i in only}
            else:  # a job's own list: only the job's stored secrets, per module
                sels = [(m.key, dict(m.inputs)) for m in modules]
                run_secrets = {m.key: dict((secrets or {}).get(m.key) or {}) for m in modules}
                places = {m.key: place or "" for m in modules}
            if why := claims.outside(claim, self.store, vm.name, sels):
                r.log(f"✘ {vm.name}: {why}")
                r.event("host", vm=vm.name, status="failed", error=why)
                return RunResult(vm=vm.name, error=why)
            keys = [i for i, _ in sels if i in mods]
            note = modules is None and not check_only and not remove
            run_id = getattr(r, "id", None)
            if note:
                self.open.begins(vm.name, run_id, keys)
            stored = {i: [input_secret_name(places[i], i, k) for k in keys
                          if i in mods and k in mods[i].inputs] for i, keys in run_secrets.items()}
            try:
                assigned = [i for i, _, _ in self.store.selections(vm, baseline)]
                ctx = vm_context(vm, host, self._pve_config(c, vm), assigned=assigned)
                was = self.open.guest_of(vm, mods, baseline) if modules is None and not remove else {}
                was = {k: m for k, m in was.items() if (only is None or k in only) and k not in waiting}
                asked = with_checks(mods, self._app_checks(vm, addresses)) if modules is None else mods
                res = run_modules(conn, ctx, sels, asked,
                                  run_secrets, r, check_only=check_only, vault=self.store.vault,
                                  actor=_actor(r), check=self.store.grants.checker(places, mods),
                                  stored=stored, sleep=self.health_sleep, remove=remove,
                                  stop=stop, owed=self.open.owed(vm.name) if modules is None else None)
            except Exception as e:  # noqa: BLE001 - one machine must not end the run for the others
                # run_modules raises a masked StepError for anything unexpected; other types stay unnamed
                msg = str(e) if isinstance(e, StepError) else f"unexpected {type(e).__name__}"
                log.warning("configure %s: %s", vm.name, msg)
                r.log(f"✘ {vm.name}: {msg}")
                r.event("host", vm=vm.name, status="failed", error=msg)
                res = RunResult(vm=vm.name, error=msg)
                if note:
                    self.open.ended(vm.name, run_id, res)
                return res
            self.open.access(vm.name, res.reached, res.error)
            if note:
                self.open.ended(vm.name, run_id, res)
            if not check_only and not remove and not res.error:
                source = "" if modules is None else "job:" + (place or "").removeprefix(JOB_SECRETS)
                self._services_applied(vm, source, res, [i for i in assigned if i not in only or i in waiting] if only
                                       else sorted(waiting))
                if not res.failed and not res.cancelled:
                    for app, found, new in ran_apps:
                        left = self.store.app_leftovers(app, found)
                        self.store.save_app_running(app.id, appupdate.record(app, found, left) if new else {
                            **(self.store.app_running(app.id) or {}), "parts": appupdate.parts_of(app, found, left)})
            if not check_only and res.counts().get("changed"):
                self._images_now(vm, conn)
            if was:
                self.open.configured(vm.name, was, self.open.guest_of(vm, mods, baseline), res, check_only)
            counts = ", ".join(f"{n} {k}" for k, n in sorted(res.counts().items())) or "nothing to do"
            if not res.error:
                r.log(f"{'✘' if res.failed else '■' if res.cancelled else '✔'} {vm.name}: {counts}")
            return res

        try:
            # Only a run that looks and changes nothing takes several machines at once.
            done = each(r, vms, self.at_once() if check_only else 1, one, name=lambda vm: vm.name)
            done.check()
            return [res for res in done.results if res is not None]
        finally:
            copies.cleanup()
            if c:
                c.close()

    def remove_module(self, r: Reporter, name: str, key: str, actor: str | None = None) -> bool:
        """Take a module off a machine: run its `remove` steps there, then drop it from the spec with its stored
        secrets. Anything that goes wrong on the machine leaves the spec as it is, so the run can be repeated."""
        vm = self.store.get_machine(name)
        if vm is None:
            raise EngineError(f"no machine '{name}' in the spec")
        sels, mods = self.store.selections(vm), self.store.modules()
        origin = next((o for i, _, o in sels if i == key), None)
        if origin is None:
            raise EngineError(f"'{key}' is not a module of {name}")
        if origin.startswith("app:"):
            raise EngineError(f"'{key}' belongs to the app '{origin[4:]}': remove the app instead")
        if origin == "baseline":
            raise EngineError(f"'{key}' comes from the baseline: every machine gets it. Take it out of the "
                              f"baseline, or switch the baseline off for {name}; what it set up stays")
        mod = mods.get(key)
        if mod is None or mod.errors:
            raise EngineError(f"module '{key}': {'; '.join(mod.errors) if mod else 'it does not exist'}")
        if not mod.remove:
            raise EngineError(f"module '{key}' does not say how it is removed (no `remove` steps): take it out of the "
                              f"module list of {name}; what it set up stays on the machine")
        rest = [i for i, _, _ in sels if i != key]
        base = base_id(key)
        if any(i == key for i, _, o in self.store.selections(vm.model_copy(update={
                "modules": [m for m in vm.modules if m.key != key]}))):
            raise EngineError(f"'{key}' is in the baseline too: {name} would get it back with the next run")
        if base not in map(base_id, rest) and (users := [i for i in rest if i in mods and base in mods[i].requires]):
            raise EngineError(f"{', '.join(users)} on {name} needs '{base}': remove that first")
        res = self.configure(r, [name], remove=True, only={key})
        if not res or any(x.failed for x in res) or cancelled(r):
            r.log(f"! {name}: '{key}' stays in the spec, because its removal did not finish")
            return False
        who = actor or "proxer"
        with self.store.change(f"proxer: remove module {key} from {name}", who.replace(":", "-")), \
                self.store.grants.saving(lambda *_: False, who, [name]):
            self.store.drop_module(name, key, who)
        self._forget_modules(name, {key})
        r.log(f"✔ {name}: '{key}' is off the machine and out of the spec")
        for jd in self.store.list_jobdefs():
            if any(m.key == key for st in jd.stages for step in st.steps for m in step.modules or []):
                r.log(f"! the job '{jd.id}' has '{key}' in its own module list: where it runs, it comes back")
        return True

    def _forget_modules(self, name: str, keys: set[str]) -> None:
        """These modules are off the machine: so are their service checks and drift entries."""
        for key in keys:
            self.service_state.drop(name, key)
        self.open.forget_modules(name, keys)
        drift = self.store.load_drift()
        if items := drift.get("items"):
            self.store.save_drift({**drift, "items": [
                i for i in items if not (i.get("vm") == name and i.get("module") in keys)]})

    # --- apps -------------------------------------------------------------------------
    def _app(self, app_id: str) -> tuple[App, Derived]:
        """An app that works out, with its modules."""
        try:
            app = self.store.get_app(app_id)
        except (yaml.YAMLError, ValidationError, TypeError, ValueError, OSError) as e:
            raise EngineError(f"apps/{app_id}.yaml does not load: {str(e).splitlines()[0][:200]}") from None
        if app is None:
            raise EngineError(f"no app '{app_id}' in the workspace")
        for name in app.machines:
            if self.store.try_machine(name) is None:
                raise EngineError(f"the machine '{name}' of the app '{app_id}' is not in the spec")
        try:
            found = self.store.app_modules(app)
        except AppSetError as e:
            raise EngineError(f"app '{app_id}': {e}") from None
        problems = [p for name in app.machines for p in self.store.app_problems(name)
                    if p.startswith(f"app '{app_id}':")]
        if problems:
            raise EngineError("; ".join(problems))
        return app, found

    def install_app(self, r: Reporter, app_id: str, backup: bool = True, delete: bool = True) -> bool:
        """Set an app up, or bring it to its spec again: run its modules, and before them the modules of the machine
        they need, then its address. The other modules of the machine do not run. A database on another machine comes
        first. What its answers have switched off is taken off before all of it. An update (another version of the set
        or of an image) starts with a backup of its machines."""
        app, found = self._app(app_id)
        _within_limit(r, app)
        made = self._make_machines(r, app)
        if made is None:
            r.log(f"✘ app '{app_id}' is not set up: its machine is not there")
            return False
        app, found = self._app(app_id)  # an address its machine has only now can be in the inputs
        running = self.store.app_running(app_id)
        update = appupdate.compare(running, app, found)
        if update and update.jumps and not (running or {}).get("removed"):
            raise EngineError(f"app '{app_id}': {appupdate.jump_error(update)}")
        mods = self.store.modules()
        runs = {}
        for name in reversed(app.machines):
            vm = self.store.get_machine(name)
            assert vm is not None  # _app checked it
            have = [i for i, _, _ in self.store.selections(vm)]
            shared = [p.module.id for p in found.shared if p.machine == name]
            if missing := [i for i in shared if i not in map(base_id, have)]:
                raise EngineError(f"the app '{app_id}' needs {', '.join(missing)} on {name}: add it to the machine "
                                  "(saving the app again does)")
            runs[name] = with_requires([*(m.key for m in found.on(name)), *(i for i in have if base_id(i) in shared)],
                                       have, mods)
        left = self.store.app_leftovers(app, found)
        stay = [i for i, _, _ in self.store.selections(self.store.get_machine(app.machine))] if left else []
        if delete and (why := appupdate.needed_by(left, stay, mods)):
            raise EngineError(f"app '{app_id}': {'; '.join(why)}")
        if update and not self._before_update(r, app, update, dict(running or {}), backup):
            return False
        self._app_starts(app, found, left)
        off = self._switch_off(r, app, left) if delete else left
        if left and not delete:
            r.log(f"! {app.machine}: {', '.join(p.module.key for p in left)} is switched off and stays: this run "
                  "removes nothing")
        ok = off is not None and all(self._app_run(r, name, only) for name, only in runs.items())
        if ok:
            self.store.save_app_running(app_id, appupdate.record(app, found, off))
        elif update:
            r.log(f"! the update{_moves(app, update)} did not work. To go back: restore {' and '.join(app.machines)} "
                  f"from the backup (page Backups), and save the app "
                  + (f"with version {update.before}" if update.before != app.version else "as it was") + " again"
                  + ("; versions of its own are under `images` in its file, take the new ones out there"
                     if app.images else ""))
        ok = ok and Publisher(self, r, _actor(r)).up(app) and self._ask_address(r, app, found.last)
        if ok and not made:
            r.log(f"! {app.machine}: not everything of its own software is set up, see above")
            ok = False
        r.log(f"✔ app '{app_id}' runs on {app.machine}" if ok else
              f"! app '{app_id}' is not completely set up on {app.machine}; the run can be repeated")
        return ok

    def _make_machines(self, r: Reporter, app: App) -> bool | None:
        """Make the machines of an app that are in the spec and not on Proxmox yet, with their baseline and their own
        modules. None: one is not there. False: they are, but some of their own software did not work out."""
        outputs = self.store.load_outputs()
        maybe = {n for n in app.machines if n not in outputs and isinstance(vm := self.store.get_machine(n), VM)
                 and not vm.imported}
        if not maybe:
            return True
        c = self._client_or_none()
        if c is None:
            return True  # no Proxmox: the run says itself what it cannot reach
        try:
            missing = {vp.vm.name for vp in self.plan(c).vms if vp.vm.name in maybe and not vp.exists}
        finally:
            c.close()
        if not missing:
            return True
        r.log(f"… {', '.join(sorted(missing))}: not on Proxmox yet, made first")
        if not self.apply(r, ApplyOptions(only=missing)) or cancelled(r):
            return None
        ok = True
        for name in sorted(missing):
            vm = self.store.get_machine(name)
            assert vm is not None
            mine = {i for i, _, origin in self.store.selections(vm) if origin != f"app:{app.id}"}
            ok = self._app_run(r, name, mine) and ok
        return ok

    def _app_run(self, r: Reporter, name: str, only: set[str], remove: bool = False) -> bool:
        if not only:
            return True
        res = self.configure(r, [name], only=only, remove=remove, stop=True, addresses=False)
        return bool(res) and not any(x.failed for x in res) and not cancelled(r)

    def _switch_off(self, r: Reporter, app: App, left: list[Placed]) -> list[Placed] | None:
        """Take the parts off the machine that the app's answers have switched off: the last one first, before the app's
        modules run, so those put back what they share with them. Returns the parts that are still there and
        known; None when it did not work: then all of them stay recorded, and the next run does it again."""
        mods, gone, kept = self.store.modules(), [], []
        for p in left:
            mod = mods.get(p.module.key)
            if mod is None or mod.errors:
                r.log(f"! {app.machine}: '{p.module.key}' is switched off and stays: "
                      + ("; ".join(mod.errors) if mod else "its module is not in the workspace any more"))
                kept.append(p)
            elif mod.remove:
                gone.append(p)
            else:
                r.log(f"! {app.machine}: '{p.module.key}' is switched off, but it does not say how it is removed (no "
                      "`remove` steps): what it set up stays on the machine")
        if gone:
            r.log(f"… {app.machine}: takes off what is switched off: {', '.join(p.module.key for p in gone)}")
            res = self.configure(r, [app.machine], modules=[p.module for p in gone], place=APP_SECRETS + app.id,
                                 remove=True, stop=True)
            if not res or any(x.failed for x in res) or cancelled(r):
                r.log(f"✘ {app.machine}: not everything that is switched off is gone. The next app-install tries again")
                return None
        self._forget_modules(app.machine, {p.module.key for p in left if p not in kept})
        if left and (running := self.store.app_running(app.id)):  # now, whatever happens to the rest of the run
            keys = {p.module.key for p in left if p not in kept}
            self.store.save_app_running(app.id, running | {
                "parts": {k: v for k, v in (running.get("parts") or {}).items() if k not in keys}})
        return kept

    def _before_update(self, r: Reporter, app: App, update: appupdate.Update, running: dict, backup: bool) -> bool:
        """The backup an update starts with. Repeating an update that failed keeps the one from before it."""
        r.log(f"… update of '{app.id}'{_moves(app, update)}"
              + (f" ({update.text})" if update.text else ""))
        if appupdate.has_backup(running, app, update):
            r.log("… the backup from before this update is there already")
            return True
        if not backup:
            r.log("! without a backup, as asked")
            return True
        try:
            ok = self.vm_backup(r, app.machines, {"for_app": True})
        except EngineError as e:
            r.log(f"✘ {e}")
            ok = False
        if not ok or cancelled(r):
            r.log(f"✘ no update without a backup: '{app.id}' stays as it is. The option backup=false goes without one")
            return False
        self.store.save_app_running(app.id, appupdate.backed_up(running, app, update))
        return True

    def part_of(self, vm: Machine, part: dict[str, Any], baseline: Baseline | None = None) -> set[str]:
        """The modules of a machine a run with this ``part`` is about (keys). What the picked ones need goes with
        them, except for the baseline: that never reaches into the machine's own list."""
        rows = [(i, origin) for i, _, origin in self.store.selections(vm, baseline)]
        if which := part.get("part"):
            return {i for i, origin in rows if (origin == "baseline") == (which == "baseline")}
        if app := part.get("app"):
            out = {i for i, origin in rows if origin == f"app:{app}"}
        else:
            wanted = set(part.get("only") or ())  # an id means every copy of the module, a key that copy
            out = {i for i, _ in rows if i in wanted or base_id(i) in wanted}
        mods, size = self.store.modules(), -1
        while size != len(out):
            size = len(out)
            needs = {n for i in out if i in mods for n in mods[i].requires}
            out |= {i for i, _ in rows if base_id(i) in needs}
        return out

    def _no_such_part(self, part: dict[str, Any]) -> str | None:
        if (app := part.get("app")) and not any(a.id == app for a in self.store.list_apps()):
            return f"no app '{app}'"
        mods = self.store.modules()
        gone = [m for m in part.get("only") or () if m not in mods]
        return f"no module {', '.join(gone)} in the workspace" if gone else None

    def _app_updates(self, r: Reporter, vm: Machine, only: set[str] | None = None) \
            -> tuple[set[str], list[tuple[App, Derived, bool]]]:
        """For a run of all modules of a machine: the modules of apps whose update waits for app-install, because only
        that makes a backup first, and the other apps on the machine (True: not set up yet)."""
        waiting: set[str] = set()
        others = []
        for app in self.store.list_apps():
            if vm.name not in app.machines:
                continue
            try:
                found = self.store.app_modules(app)
            except AppSetError:
                continue  # it has no modules either
            mine = {m.key for m in found.on(vm.name)}
            if only is not None and not mine & only:
                continue  # this run is not about the app
            running = self.store.app_running(app.id)
            if update := appupdate.compare(running, app, found):
                waiting |= mine
                r.log(f"! {vm.name}: the app '{app.id}' stays as it is. Its update{_moves(app, update)} "
                      "needs a backup first: run app-install")
            elif app.machine == vm.name and (only is None or mine <= only):
                left = self.store.app_leftovers(app, found)
                if left:
                    r.log(f"! {vm.name}: the app '{app.id}' has {', '.join(p.module.key for p in left)} switched off, "
                          "and app-install has not taken it off yet")
                self._app_starts(app, found, left)
                others.append((app, found, not running or running.get("set") != app.set
                               or not running.get("installed") or bool(running.get("removed"))))
        return waiting, others

    def _app_starts(self, app: App, found: Derived, left: list[Placed]) -> None:
        """Remember what is about to be set up: a run that fails halfway may leave a database, or a part of the app."""
        running = self.store.app_running(app.id)
        self.store.save_app_running(
            app.id, appupdate.record(app, found, left, done=False) if not running or running.get("set") != app.set
            else {**running, "parts": appupdate.parts_of(app, found, left)})

    def _app_checks(self, vm: Machine, addresses: bool) -> dict[str, list[dict]]:
        """The checks the sets of this machine's apps bring, by the module they are added to."""
        out: dict[str, list[dict]] = {}
        for app in self.store.list_apps(vm.name):
            try:
                found = self.store.app_modules(app)
            except AppSetError:
                continue  # it has no modules either
            if app.machine != vm.name:
                continue
            out[found.last] = list(found.checks)
            # only once it has been set up; before that nothing answers there
            if addresses and any(p["kind"] == "proxy" and p["name"] == app.address.name
                                 for p in self.store.app_places(app.id)) \
                    and (check := publish.check_of(self.store, app, self.address)):
                out[found.last].append(check)
        return out

    def _ask_address(self, r: Reporter, app: App, module: str) -> bool:
        """Does the app answer under its name? The last thing app-install wants to know."""
        raw = publish.check_of(self.store, app, self.address)
        if raw is None:
            return True
        check, vm = normalize(raw), self.store.get_machine(app.machine)
        assert vm is not None  # _app checked it
        host = self.address(vm)
        if not host:
            return True
        got = ask_all(self.connect(vm, host), [check], sleep=self.health_sleep, stop=lambda: cancelled(r))[0]
        ok = got["status"] == "ok"
        r.log(f"{'✔' if ok else '✘'} {check['target']}: {'answers' if ok else got['reason']}"
              + ("" if ok else ". The application itself answers on its machine, so look at the proxy"))
        r.event("task", vm=vm.name, module=module, step=f"check: {check['name']}", detail=got["reason"] or "",
                status="ok" if ok else "failed")
        self._services_changed(self.service_state.add(vm.name, module, {**check, **got}))
        return ok

    def remove_app(self, r: Reporter, app_id: str, actor: str | None = None) -> bool:
        """Take an app off its machine: the `remove` steps of its own modules, then its file, the secrets that were
        typed in and what Proxer remembers about it. What was switched off and is still there goes too. Shared modules,
        its data and the generated secrets stay."""
        app, found = self._app(app_id)
        _within_limit(r, app)
        mods = self.store.modules()
        for name, own in found.own:
            mod = mods.get(own.key)
            if mod is None or mod.errors:
                raise EngineError(f"module '{own.key}': {'; '.join(mod.errors) if mod else 'it does not exist'}")
            if not mod.remove:
                raise EngineError(f"module '{own.key}' does not say how it is removed (no `remove` steps). Delete the "
                                  f"app from the workspace only; what it set up stays on {name}")
        # the address first: nobody is led to an application that is about to go
        if not Publisher(self, r, _actor(r)).down(app) \
                or self._switch_off(r, app, self.store.app_leftovers(app, found)) is None \
                or not all(self._app_run(r, name, {m.key for m in found.on(name)}, remove=True)
                           for name in app.machines):
            r.log(f"! the app '{app_id}' stays in the workspace, because its removal did not finish")
            return False
        who = actor or "proxer"
        with self.store.change(f"proxer: remove app {app_id}", who.replace(":", "-")), \
                self.store.grants.saving(lambda *_: False, who, [APP_SECRETS + app_id]):
            self.store.delete_app(app_id, who)
        if running := self.store.app_running(app_id):
            self.store.save_app_running(app_id, {**running, "removed": True, "parts": {}})
        for name in app.machines:
            self._forget_modules(name, {m.key for m in found.on(name)})
        shared = sorted({p.module.id for p in found.shared})
        r.log(f"✔ app '{app_id}' is off {app.machine}. Its data and generated secrets are still there"
              + (f", and so is {', '.join(shared)}" if shared else ""))
        return True

    # --- what is there already -------------------------------------------------------------
    def survey(self, names: list[str]) -> dict[str, dict]:
        """Look at these machines (survey.py) and remember what was found. One that cannot be asked says why."""
        c = self._client_or_none()

        def one(vm: Machine) -> dict:
            try:
                if note := self.hands_off(vm, c):
                    return {"error": note}
                host = self.address(vm, c)
                return survey(self.connect(vm, host)) if host else {"error": "no address yet"}
            except Exception as e:  # noqa: BLE001 - one machine must not end it for the others
                log.warning("survey %s: %s", vm.name, type(e).__name__)
                return {"error": str(e)[:200] if isinstance(e, EngineError) else f"unexpected {type(e).__name__}"}

        vms = [m for m in self.store.list_machines() if m.name in names]
        try:
            with ThreadPoolExecutor(max_workers=8) as pool:
                found = {vm.name: {"asked": time.time(), **res}
                         for vm, res in zip(vms, pool.map(one, vms), strict=True)}
        finally:
            if c:
                c.close()
        before = self.store.load_survey()  # an error does not wipe what was known
        found = {k: {**before.get(k, {}), "error": v["error"], "failed": v["asked"]} if v["error"] else v
                 for k, v in found.items()}
        self.store.save_survey(found)
        return found

    def on_machine(self, vm: Machine, ask: Callable[[Connection], Any]) -> Any:
        """Ask one machine something over SSH, outside a run. Raises EngineError when it cannot be asked."""
        c = self._client_or_none()
        try:
            if note := self.hands_off(vm, c):
                raise EngineError(note)
            host = self.address(vm, c)
            if not host:
                raise EngineError(f"{vm.name} has no address yet")
            return ask(self.connect(vm, host))
        finally:
            if c:
                c.close()

    # --- service checks -------------------------------------------------------------
    def _services_applied(self, vm: Machine, source: str, res: RunResult, others: list[str]) -> None:
        """Remember the service checks of the modules a run has applied, and their first answers. ``others``: the
        machine's modules the run left out."""
        try:
            changes = self.service_state.applied(
                vm.name, source, res.service_checks,
                keep=[*(r.module for r in res.results if r.module not in res.service_checks), *others],
                jobs={j.id: {m.key for st in j.stages for step in st.steps for m in step.modules or []}
                      for j in self.store.list_jobdefs()})
            self._services_changed(changes)
        except (OSError, ValueError) as e:
            log.warning("%s: service checks not saved: %s", vm.name, type(e).__name__)

    def _services_changed(self, changes: list[dict]) -> None:
        if changes and self.on_services:
            try:
                with self._telling:
                    self.on_services(changes)
            except Exception as e:  # noqa: BLE001 - a notification never fails a check
                log.warning("notification about services failed: %s", type(e).__name__)

    def ask_services(self, r: Reporter, name: str, wait: int | None = SERVICE_WAIT,
                     keep: Callable[[], bool] = lambda: True) -> list[dict] | None:
        """Ask a machine's service checks and save the answers; returns what changed (None: the machine is
        left alone, or has none). ``wait``: seconds to ask again, None = as long as each check says.
        ``keep``: asked at the end, False throws the answers away."""
        checks = self.service_state.checks(name)
        vm = self.store.try_machine(name)
        if not vm or not checks:
            r.log(f"– {name}: no service checks yet (they are set up when a run applies its modules)")
            return None
        c = self._client_or_none()
        try:
            left_alone, down = self._not_now(vm, c)
            host = None if left_alone or down else self.address(vm, c)
        finally:
            if c:
                c.close()
        if left_alone:
            r.log(f"– {name}: skipped, {left_alone}")
            r.event("host", vm=name, status="skipped", note=left_alone)
            return None
        if not host:
            down = down or "no address yet (static IP, or a running guest agent, is needed)"
        results: dict[str, dict] = {}
        if not down:
            found = ask_all(self.connect(vm, str(host)), [ch for _, _, ch in checks], wait=wait,
                            sleep=self.health_sleep, stop=lambda: cancelled(r))
            results = {k: res for (k, _, _), res in zip(checks, found, strict=True)}
            lost = all(x["status"] == "unknown" for x in found)
            if lost:
                down = found[0]["reason"]
            self.open.access(name, not lost, str(down or ""))
        if not keep():
            return None
        for key, module, ch in checks:
            res = results.get(key) or {"status": "unknown", "reason": down, "ms": None}
            mark = {"ok": "✔", "failed": "✘", "unknown": "!"}[res["status"]]
            took = f" ({res['ms']} ms)" if res["status"] == "ok" and res["ms"] is not None else ""
            r.log(f"{mark} {name} · {module} · {ch['name']}: {res['reason'] or 'answers'}{took}")
            r.event("task", vm=name, module=module, step=f"check: {ch['name']}", detail=res["reason"] or "",
                    status="ok" if res["status"] == "ok" else "failed")
        return self.service_state.record(name, results, down)

    def services(self, r: Reporter, names: list[str] | None = None) -> bool:
        """The run ``service-check``: ask the service checks now. False when one of them did not succeed."""
        targets = names if names is not None else \
            [m.name for m in self.store.list_machines() if self.service_state.load(m.name)["modules"]]
        if not targets:
            r.log("No machine has service checks yet: they are set up when a run applies modules that have some")

        def one(r: Reporter, name: str) -> bool:
            changes = self.ask_services(r, name)
            if changes is None:
                return True
            self._services_changed(changes)
            view = self.service_state.view(name)
            return not view["error"] and all(x["status"] == "ok" for x in view["checks"])

        done = each(r, targets, self.at_once(), one)
        done.check()
        return all(done.results)

    # --- space ------------------------------------------------------------------------
    def space(self, r: Reporter, names: list[str] | None = None, opts: dict[str, Any] | None = None) -> bool:
        """The run ``space-check``: how full are the disks of these machines (None: of every one, and the storages
        of Proxmox)? False when one is over the limit or could not be asked."""
        opts = opts or {}
        machines = {m.name: m for m in self.store.list_machines()}
        if names is not None and (unknown := sorted(set(names) - machines.keys())):
            raise EngineError(f"no machine named {', '.join(unknown)} in the spec")
        c = self._client_or_none()

        def one(r: Reporter, name: str) -> bool:
            vm = machines[name]
            left_alone, down = self._not_now(vm, c)
            if left_alone:
                r.log(f"– {name}: skipped, {left_alone}")
                r.event("host", vm=name, status="skipped", note=left_alone)
                return True
            disks: list[dict] = []
            host = None if down else self.address(vm, c)
            if not host:
                down = down or "no address yet (static IP, or a running guest agent, is needed)"
            else:
                disks, down = space.ask(self.connect(vm, str(host)))
                self.open.access(name, bool(disks) or "not reachable" not in str(down), str(down or ""))
            return self._space_found(r, name, disks, down, opts)

        try:
            done = each(r, names if names is not None else list(machines), self.at_once(), one)
        finally:
            if c:
                c.close()
        done.check()
        if done.left:
            return False
        ok = all(done.results)
        if names is None and opts.get("storages") is not False:
            ok = self.space_storages(r, opts) and ok
        return ok

    def space_storages(self, r: Reporter, opts: dict[str, Any] | None = None) -> bool:
        """How full the storages of Proxmox are, on every node."""
        disks: list[dict] = []
        silent: list[str] = []
        error = None
        try:
            c = self.client()
            try:
                disks, silent = space.storages(c.get("/cluster/resources") or [])
            finally:
                c.close()
        except ProxmoxError as e:
            error = str(e)
        for name in silent:
            r.log(f"! storage {name}: Proxmox does not say how full it is (not reachable?)")
        return self._space_found(r, None, disks, error, opts or {})

    def _space_found(self, r: Reporter, name: str | None, disks: list[dict], error: str | None, opts: dict) -> bool:
        limit = int(opts.get("max_used", SPACE_LIMIT))
        found = self.space_state.record(name, disks, error, limit)
        what = name or "Proxmox storages"
        if error:
            r.log(f"✘ {what}: {error}")
            r.event("space", vm=name, disk=None, status="error", new=found["new_error"], error=error[:300])
            return False
        for d in found["disks"]:
            r.log(f"{'✘' if d['full'] else '✔'} {what} · {d['name']}: {d['percent']}% used, "
                  f"{d['free'] / 2**30:.1f} of {d['size'] / 2**30:.1f} GiB free"
                  + (f" (limit {limit}%)" if d["full"] else ""))
            r.event("space", vm=name, disk=d["name"], percent=d["percent"], status="full" if d["full"] else "ok",
                    new=d["new"])
        return not any(d["full"] for d in found["disks"])

    def _not_now(self, vm: Machine, c: ProxmoxClient | None) -> tuple[str | None, str | None]:
        """(why a machine is left alone on purpose, why it cannot be reached although it should run)."""
        if isinstance(vm, Host):
            return ("disabled in the spec" if not vm.enabled else self.hands_off(vm, c)), None
        if not vm.vmid:
            return "not created on Proxmox yet", None
        if off := self.hands_off(vm, c):
            return off, None
        if not vm.started:
            return "not started in the spec", None
        if c is not None:
            node = vm.node or self.store.load_settings().default_node
            try:
                st = c.get(f"/nodes/{node}/{api_of(vm)}/{vm.vmid}/status/current") or {}
                if st.get("status") != "running":
                    return None, f"not running on Proxmox ({st.get('status') or 'unknown'})"
            except ProxmoxError as e:  # cannot tell; try SSH anyway
                log.debug("%s: status of VM %s not readable: %s", vm.name, vm.vmid, e)
        return None, None

    def reach(self, vm: Machine) -> tuple[Connection | None, str | None, str | None]:
        """(connection, why the machine is left alone on purpose, why it cannot be reached) for what is no run: one of
        the three is set. Proxmox is asked, the machine is not."""
        c = self._client_or_none()
        try:
            left_alone, down = self._not_now(vm, c)
            host = None if left_alone or down else self.address(vm, c)
        finally:
            if c:
                c.close()
        if left_alone or down:
            return None, left_alone, down
        if not host:
            return None, None, "no address yet (static IP, or a running guest agent, is needed)"
        return self.connect(vm, host), None, None

    def hands_off(self, vm: Machine, c: ProxmoxClient | None) -> str | None:
        """Why runs leave this machine alone, or None. An imported VM: guest included, until it carries the
        ``proxer`` tag on Proxmox (also when Proxmox cannot be asked). A physical host: until its first
        successful connection check, the moment somebody handed it over on purpose. An appliance: always, there is
        no login to it."""
        if isinstance(vm, Host):
            return None if self.store.host_connected(vm) else NOT_CONNECTED
        if vm.imported and not is_managed(self._pve_config(c, vm).get("tags"), vm.is_container):
            return HANDS_OFF
        return APPLIANCE if vm.appliance else None

    def _pve_config(self, c: ProxmoxClient | None, vm: Machine) -> dict:
        """The VM's Proxmox config (for the MAC addresses of its cards); empty when unknown."""
        if c is None or not vm.vmid:
            return {}
        node = vm.node or self.store.load_settings().default_node
        try:
            return c.get(f"/nodes/{node}/{api_of(vm)}/{vm.vmid}/config") or {}
        except ProxmoxError as e:
            log.debug("%s: config of VM %s not readable: %s", vm.name, vm.vmid, e)
            return {}

    # --- updates -------------------------------------------------------------------
    def _update_targets(self, r: Reporter, names: list[str] | None,
                        c: ProxmoxClient | None) -> list[tuple[Machine, str]]:
        """Machines from the spec that are started and have an address; the rest is logged and recorded."""
        vms = self.store.list_machines()
        if names is not None:
            unknown = sorted(set(names) - {v.name for v in vms})
            if unknown:
                raise EngineError(f"no machine named {', '.join(unknown)} in the spec")
            vms = [v for v in vms if v.name in names]
        out = []
        for vm in vms:
            left_alone, down = self._not_now(vm, c)
            note = left_alone or down
            host = None if note else self.address(vm, c)
            if not note and not host:
                note = "no address yet (static IP, or a running guest agent, is needed)"
            if note:
                r.log(f"– {vm.name}: skipped, {note}")
                r.event("updates", vm=vm.name, status="skipped", note=note)
                old = self.store.load_updates().get(vm.name) or {}
                self.store.save_update(vm.name, {**old, "vm": vm.name, "skipped": note, "skipped_at": time.time()})
                continue
            out.append((vm, host))  # type: ignore[arg-type]
        return out

    def _client_or_none(self) -> ProxmoxClient | None:
        try:
            return self.client()
        except ProxmoxError as e:
            log.warning("no Proxmox client (%s): going on with the recorded addresses", e)
            return None

    def _images_now(self, vm: Machine, conn: Connection) -> None:
        """After a run that changed something: a version that was taken over is no news any more."""
        if not any(c.get("newer") for c in (self.store.load_updates().get(vm.name) or {}).get("containers") or []):
            return
        try:
            res = conn.run(RUNNING_IMAGES, timeout=60)
        except Exception as e:  # noqa: BLE001 - only the list of the last check stays as it was
            log.warning("%s: running images not read: %s", vm.name, type(e).__name__)
            return
        with self.store.lock:
            report = self.store.load_updates().get(vm.name)
            if res.rc == 0 and report and images_moved(report, res.out):
                self.store.save_update(vm.name, report)

    def _record(self, r: Reporter, rep: UpdateReport) -> dict:
        data = rep.to_dict()
        self.store.save_update(rep.vm, data)
        r.event("updates", status="failed" if rep.error else "checked", **data)
        if rep.error:
            r.log(f"✘ {rep.vm}: {rep.error}")
            return data
        sm = data["summary"]
        parts = [f"{sm['packages']} package(s)" + (f" ({sm['security']} security)" if sm["security"] else "")]
        if rep.apt_error:
            parts.append(f"apt: {rep.apt_error}")
        if rep.docker:
            parts.append(f"{sm['images_outdated']} of {len(rep.containers)} container image(s) outdated"
                         + (f", {sm['images_newer']} with a newer version" if sm["images_newer"] else "")
                         + (f", {sm['images_unknown']} unknown" if sm["images_unknown"] else ""))
        if rep.reboot_required:
            parts.append("reboot required")
        r.log(f"✔ {rep.vm}: " + ", ".join(parts))
        for p in rep.packages:
            r.log(f"    {p.name} {p.current or '(new)'} → {p.candidate}" + ("  [security]" if p.security else ""))
        for ct in rep.containers:
            if ct.status != "current":
                r.log(f"    container {ct.name} ({ct.image}): {ct.status}" + (f", {ct.note}" if ct.note else ""))
            if ct.newer:
                r.log(f"    container {ct.name} ({ct.image}): newer version {' or '.join(n['tag'] for n in ct.newer)}")
        return data

    def _pkg_modules(self, vm: Machine) -> dict[str, list[str]]:
        """{apt package: [module ids]} for the packages the VM's modules install (literal names only)."""
        mods = self.store.modules()
        out: dict[str, list[str]] = {}
        for mid, _, _ in self.store.selections(vm):
            for raw in getattr(mods.get(mid), "steps", None) or []:
                pkg = raw.get("package") if isinstance(raw, dict) else None
                names = pkg.get("name") if isinstance(pkg, dict) else None
                for n in names if isinstance(names, list) else [names]:
                    if isinstance(n, str) and n and "{" not in n:
                        out.setdefault(n, []).append(mid)
        return out

    def _vulns(self, r: Reporter, conn: Connection, vm: Machine, update: dict) -> dict:
        """Scan one guest for known vulnerabilities; saved to .proxer/vulns.json."""
        r.log(f"… {vm.name}: scanning for known vulnerabilities (OSV.dev)")
        osv = Osv(self.store.state_dir / "osv", transport=self.osv_transport)
        try:
            rep = vuln_scan(conn, vm.name, osv, update, self._pkg_modules(vm))
        finally:
            osv.close()
        if rep.pop("incomplete", False):
            # A failed scan says nothing about the guest: keep the last findings, store only the error
            # (and never report "0 known vulnerabilities" for it).
            old = self.store.load_vulns().get(vm.name)
            kept = isinstance(old, dict) and "findings" in old
            if kept:
                rep = {**old, "error": rep["error"], "error_at": time.time()}
            self.store.save_vulns(vm.name, rep)
            r.event("vulns", vm=vm.name, status="failed", summary=rep.get("summary") or {}, error=rep["error"])
            r.log(f"! {vm.name}: vulnerability scan failed: {rep['error']}"
                  + ("; the findings of the last scan are kept" if kept else ""))
            return rep
        old = self.store.load_vulns().get(vm.name)
        rep["new"] = new_findings(old if isinstance(old, dict) else None, rep)
        self.store.save_vulns(vm.name, rep)
        s = rep.get("summary") or {}
        r.event("vulns", vm=vm.name, status="failed" if rep.get("error") and not s.get("total") else "checked",
                summary=s, error=rep.get("error"))
        if rep.get("error"):
            r.log(f"! {vm.name}: vulnerability scan: {rep['error']}")
        if s:
            sev = ", ".join(f"{s[k]} {k}" for k in ("critical", "high", "medium", "low") if s.get(k))
            kern = f", {s['kernel']} of them in the running kernel" if s.get("kernel") else ""
            r.log(f"✔ {vm.name}: {s['total']} known vulnerabilities" + (f" ({sev})" if sev else "")
                  + f"{kern}, {s['fixable']} fixable by an update")
        return rep

    def _collect(self, r: Reporter, conn: Connection, name: str) -> UpdateReport:
        rep = collect(conn, name)
        imageversions.look(rep.containers, self.registry, lambda: cancelled(r))
        return rep

    def updates_check(self, r: Reporter, names: list[str] | None = None, vulns: bool = True) -> list[dict]:
        """Collect pending apt and docker updates per VM; saved to .proxer/updates.json. With ``vulns``
        also the known vulnerabilities (.proxer/vulns.json)."""
        c = self._client_or_none()
        try:
            targets = self._update_targets(r, names, c)
        finally:
            if c:
                c.close()
        if not targets:
            r.log("No running machine to check")

        def one(r: Reporter, target: tuple[Machine, str]) -> tuple[dict, list[dict]]:
            """(the report, the vulnerabilities the last scan did not have)"""
            vm, host = target
            new: list[dict] = []
            r.log(f"… {vm.name}: checking updates on {host}")
            conn = self.connect(vm, host)
            data = self._record(r, self._collect(r, conn, vm.name))
            if vulns and not data.get("error"):
                rep = self._vulns(r, conn, vm, data)
                ids = set(rep.get("new") or []) if not rep.get("error_at") else set()
                new = [f for f in rep.get("findings") or [] if finding_key(f) in ids]
            return data, new

        done = each(r, targets, self.at_once(), one, name=lambda t: t[0].name)
        out = [data for data, _ in done.results]
        fresh = {data["vm"]: new for data, new in done.results if new}
        if fresh and self.on_new_findings:
            try:
                with self._telling:
                    note = self.on_new_findings(fresh)
                if note:
                    r.log(note)
            except Exception as e:  # noqa: BLE001 - a notification never fails the check
                log.warning("alert on new findings failed: %s: %s", type(e).__name__, e)
                r.log(f"! alert on new findings failed: {type(e).__name__}")
        if self.on_updates:
            try:
                with self._telling:
                    note = self.on_updates(out)
                if note:
                    r.log(note)
            except Exception as e:  # noqa: BLE001 - a notification never fails the check
                log.warning("notification about updates failed: %s", type(e).__name__)
        done.check()  # not earlier: what the others found is saved, so the next check does not call it new any more
        return out

    def update(self, r: Reporter, names: list[str] | None, options: dict,
               on_host: Callable[[str, str, str], None] | None = None) -> bool:
        """Apply updates (apt, compose stacks, optional reboot), then check again.

        With ``pilot`` in the options the update is staged: the pilot machine first, then its health
        check (``health_timeout`` seconds at most), and only then the other machines, one by one, each
        with the same check. The first machine whose update or health check fails stops the run: the
        machines after it are not touched and are named in the log and in the ``rollout`` event.
        A physical host never reboots together with other machines (``all``, ``machines``, staged): it may be a Proxmox
        host, and all its guests would go down with it in the middle of their updates. Alone it does.
        ``on_host(name, status, note)`` is told about every machine (running, succeeded, failed,
        skipped, cancelled), so a job step can draw one box per machine."""
        opts = UpgradeOptions.from_dict(options)
        alone = names is not None and len(names) == 1
        if opts.force_reboot and not alone:
            raise EngineError("force_reboot: name the one machine to reboot")
        c = self._client_or_none()
        try:
            targets = self._update_targets(r, names, c)
        finally:
            if c:
                c.close()
        if opts.pilot:
            return self._staged_update(r, names, targets, opts, on_host or (lambda *_: None), alone)
        if not targets:
            r.log("No running machine to update")
            return names is None
        ok = True
        for vm, host in targets:
            if cancelled(r):
                r.log("! cancelled: the remaining machines are skipped")
                return False
            ok = self._update_one(r, vm, host, opts, alone=alone)[0] and ok
        return ok

    def _update_one(self, r: Reporter, vm: Machine, host: str, opts: UpgradeOptions,
                    staged: bool = False, alone: bool = True) -> tuple[bool, list[str], bool]:
        """Update one machine and check it again. Staged: also wait for its services. ``alone``: the run is about this
        machine only.
        Returns (ok, what is wrong, a reboot is still due)."""
        conn = self.guest(vm, host, r)
        physical = isinstance(vm, Host)
        kept_up = physical and not alone and opts.reboot
        if kept_up:
            opts = replace(opts, reboot=False)
        before = health(conn) if staged else None
        # The service checks that succeed before the update have to succeed after it.
        checks = [ch for _, _, ch in self.service_state.checks(vm.name)] if staged else []
        if checks:
            checks = [ch for ch, res in zip(checks, ask_all(conn, checks, wait=0), strict=True)
                      if res["status"] == "ok"]
        what = ", ".join(k for k, v in (("apt", opts.apt), ("docker", opts.docker),
                                        ("reboot", opts.reboot or opts.force_reboot)) if v)
        r.log(f"… {vm.name}: updating ({what or 'nothing selected'}) on {host}")
        kernel = (self.store.load_vulns().get(vm.name) or {}).get("kernel") or {}
        # Debian writes no reboot-required for a new kernel: a run that only reboots goes by the last scan as well
        old_kernel = kernel.get("running") if kernel.get("reboot") and not opts.apt and not opts.docker else None
        ok = upgrade(conn, vm.name, r, opts, sleep=self.health_sleep, old_kernel=old_kernel,
                     back_within=HOST_BACK_WITHIN if physical else BACK_WITHIN)
        r.log(f"… {vm.name}: checking again")
        data = self._record(r, self._collect(r, conn, vm.name))
        problems = [] if ok else ["the update failed"]
        if data.get("error"):
            ok = False
            problems.append(f"the check after the update failed: {data['error']}")
        elif vm.name in self.store.load_vulns():
            self._vulns(r, conn, vm, data)
        reboot_due = bool(data.get("reboot_required"))
        if kept_up and reboot_due:
            r.log(f"! {vm.name}: a reboot is still due. A physical host is not rebooted together with other machines: "
                  "start its reboot on its own")
        if staged and ok:
            r.log(f"… {vm.name}: health check (at most {opts.health_timeout} s)")
            problems = wait_healthy(conn, vm.name, r, before, opts.health_timeout, sleep=self.health_sleep,
                                    checks=checks)
            ok = not problems
            if ok:
                r.log(f"✔ {vm.name}: healthy" + ("; a reboot is still due, so the check ran on what was "
                                                  "running before the update" if reboot_due else ""))
            else:
                r.log(f"✘ {vm.name}: not healthy: {'; '.join(problems)}")
        return ok, problems, reboot_due

    def _staged_update(self, r: Reporter, names: list[str] | None, targets: list[tuple[Machine, str]],
                       opts: UpgradeOptions, on_host: Callable[[str, str, str], None], alone: bool) -> bool:
        pilot = opts.pilot
        ready = [vm.name for vm, _ in targets]
        # Machines the step names that cannot be updated now (stopped, no address): as without staging
        # they fail the run, but they do not stop the others.
        left_out = [n for n in names or [] if n not in ready]
        order = sorted(targets, key=lambda t: t[0].name != pilot)  # the pilot first, the rest in spec order
        group = [vm.name for vm, _ in order[1:]]

        def host_event(name: str, status: str, **data: Any) -> None:
            r.event("rollout_host", vm=name, role="pilot" if name == pilot else "group", status=status, **data)

        if pilot not in ready:
            known = any(v.name == pilot for v in self.store.list_machines())
            why = (f"the pilot {pilot} cannot be updated now (see above)" if known and (names is None or pilot in names)
                   else f"the pilot {pilot} is not among the machines of this run")
            r.log(f"✘ staged update not started: {why}. No machine was updated.")
            r.event("rollout", status="failed", pilot=pilot, group=ready, reason=why, untouched=ready)
            for n in ready:
                host_event(n, "untouched")
                on_host(n, "skipped", "not updated: the pilot was not available")
            for n in left_out:
                on_host(n, "failed", "cannot be updated now")
            return False
        r.log(f"▶ staged update: pilot {pilot}, then {len(group)} more machine(s)"
              + (f" ({', '.join(group)})" if group else "") + f"; health check at most {opts.health_timeout} s each")
        r.event("rollout", status="running", pilot=pilot, group=group, health_timeout=opts.health_timeout)
        for n in left_out:
            on_host(n, "failed", "cannot be updated now")
        for i, (vm, host) in enumerate(order):
            rest = [v.name for v, _ in order[i:]]
            if cancelled(r):
                r.log(f"! cancelled: not updated: {', '.join(rest)}")
                r.event("rollout", status="cancelled", pilot=pilot, group=group, untouched=rest)
                for n in rest:
                    host_event(n, "untouched")
                    on_host(n, "cancelled", "")
                return False
            on_host(vm.name, "running", "")
            host_event(vm.name, "running")
            try:
                ok, problems, reboot_due = self._update_one(r, vm, host, opts, staged=True, alone=alone)
            except (EngineError, ProxmoxError) as e:
                r.log(f"✘ {vm.name}: {e}")
                ok, problems, reboot_due = False, [str(e)], False
            host_event(vm.name, "healthy" if ok else "failed", problems=problems, reboot_due=reboot_due)
            on_host(vm.name, "succeeded" if ok else "failed", "; ".join(problems))
            if ok:
                if i == 0 and group:
                    r.log(f"✔ pilot {pilot} is healthy: continuing with {', '.join(group)}")
                continue
            rest = rest[1:]
            who = f"pilot {pilot}" if i == 0 else vm.name
            r.log(f"■ staged update paused: {who} failed ({'; '.join(problems)}). "
                  + (f"Not updated: {', '.join(rest)}." if rest else "No machine was left to update."))
            r.event("rollout", status="paused", pilot=pilot, group=group, failed=vm.name, problems=problems,
                    untouched=rest)
            for n in rest:
                host_event(n, "untouched")
                on_host(n, "skipped", f"not updated: {vm.name} failed")
            return False
        r.event("rollout", status="succeeded", pilot=pilot, group=group, untouched=[])
        return not left_out

    # --- drift ---------------------------------------------------------------------
    def drift(self, r: Reporter, guests: bool = True) -> dict:
        items: list[dict] = []
        error = None
        plan_errors = 0
        try:
            p = self.plan()
            # A VM that is not created yet is not drift (neither is one that cannot be created yet: the
            # plan says so). Errors of existing VMs and broken spec files are: nothing was compared.
            pending = {vp.vm.name for vp in p.vms if not vp.exists}
            for ch in p.changes:
                if ch.kind in ("create", "unmanaged") or (ch.kind == "error" and ch.vm in pending):
                    continue  # 'unmanaged': imported and not handed over, nothing is compared on purpose
                if ch.kind == "update" and ch.field == "image":
                    continue  # the image record of a VM from before 0.8 is missing: nothing drifted
                if ch.kind == "error":  # not managed, a disk that would shrink, a broken spec file, ...
                    plan_errors += 1
                items.append({"level": "infra", **ch.to_dict()})
            missing = [c.vm for c in p.changes if c.kind == "create"
                       and getattr(self.store.try_vm(c.vm), "vmid", None)]
            for name in missing:
                items.append({"level": "infra", "vm": name, "kind": "missing",
                              "note": "the VM is in the spec with a VM ID but does not exist on Proxmox"})
        except ProxmoxError as e:
            error = str(e)
        if guests:
            baseline = self.store.load_baseline()
            names = [v.name for v in self.store.list_machines()
                     if v.guest_drift and v.started and self.store.selections(v, baseline)]
            if names:
                for res in self.configure(r, names, check_only=True):
                    if res.error:
                        items.append({"level": "guest", "vm": res.vm, "kind": "unreachable", "note": res.error})
                    for sr in res.results:
                        if sr.status in ("drift", "failed"):
                            items.append({"level": "guest", "vm": res.vm, "kind": sr.status, "module": sr.module,
                                          "step": sr.step, "note": sr.detail})
        if plan_errors and error is None:
            error = f"{plan_errors} VM(s) or spec file(s) could not be compared (see the items)"
        report = {"checked": time.time(), "ok": error is None, "error": error, "items": items}
        before = self.store.load_drift()
        self.store.save_drift(report)
        r.event("drift", **report)
        r.log(f"Drift: {len(items)} item(s)" + (f" (Proxmox: {error})" if error else ""))
        for it in items:
            what = it.get("spec_field") or it.get("step") or ""
            r.log(f"  ≠ {it['vm']} {what}: {it.get('note') or ''}".rstrip(": "))
        if self.on_drift:
            try:
                with self._telling:
                    self.on_drift(r, before, report, guests, cancelled(r))
            except Exception as e:  # noqa: BLE001 - a notification never fails the check
                log.warning("notification about drift failed: %s", type(e).__name__)
        return report

    # --- DNS records on connections (integrations) ------------------------------------
    def dns(self, r: Reporter, ids: list[str] | None = None, apply: bool = False, delete: bool = True) -> bool:
        """Check (``apply`` false) or apply the DNS records of the named connections, or of every enabled
        DNS connection. False when a connection had an error; differences and conflicts are not errors."""
        from .dns import DnsRunner

        return DnsRunner(self.store, self.address, _actor(r)).run(r, ids, apply, delete)

    def dns_step(self, r: Reporter, step: PipelineStep) -> bool:
        """The job steps ``dns-record`` and ``dns-machines``."""
        from .dns import DnsRunner

        return DnsRunner(self.store, self.address, _actor(r)).step(r, step)

    # --- proxy hosts on connections (integrations) ------------------------------------
    def proxy(self, r: Reporter, ids: list[str] | None = None, apply: bool = False, delete: bool = True) -> bool:
        """Check (``apply`` false) or apply the proxy hosts and certificates of the named connections, or of
        every enabled proxy connection. False when a connection or one of its hosts had an error;
        differences and conflicts are not errors."""
        from .proxy import ProxyRunner

        return ProxyRunner(self.store, self.address, _actor(r)).run(r, ids, apply, delete)

    def proxy_host(self, r: Reporter, step: PipelineStep) -> bool:
        """The job step ``proxy-host``: one proxy host and its certificate."""
        from .proxy import ProxyRunner

        return ProxyRunner(self.store, self.address, _actor(r)).step(r, step)

    # --- datasets and shares on connections (integrations) ----------------------------
    def nas(self, r: Reporter, ids: list[str] | None = None, apply: bool = False, delete: bool = True) -> bool:
        """Check (``apply`` false) or apply the datasets, volumes and shares of the named connections, or of
        every enabled NAS connection. False when a connection or one of its items had an error; differences
        and conflicts are not errors."""
        from .nas import NasRunner

        return NasRunner(self.store, self.address, _actor(r)).run(r, ids, apply, delete)

    def nas_share(self, r: Reporter, connection: str, options: dict[str, Any]) -> bool:
        """The job step ``nas-share``: one folder on the NAS and its shares."""
        from .nas import NasRunner

        return NasRunner(self.store, self.address, _actor(r)).share(r, connection, options)

    # --- backups of the machines -------------------------------------------------------
    def pbs(self, r: Reporter, ids: list[str] | None = None, apply: bool = False) -> bool:
        """Check (``apply`` false) or apply the settings of the datastores of the named backup connections, or of
        every enabled one. False when one had an error; differences are not errors."""
        from .backups import PbsRunner

        return PbsRunner(self, _actor(r)).run(r, ids, apply)

    def vm_backup(self, r: Reporter, names: list[str] | None = None, opts: dict[str, Any] | None = None,
                  picked: list[str] | None = None, scheduled: Scheduled | None = None,
                  on_host: Callable[[str, str, str], None] | None = None) -> bool:
        """Back up machines with Proxmox (vzdump), those of a node in one task; ``names`` None: every one on Proxmox.
        ``picked``: which of them were named one by one (None: all); any other that is not on Proxmox yet is left out.
        ``scheduled``: Proxmox starts this backup itself (engine/backupjobs.py), follow it."""
        from .backups import VmBackup

        b = VmBackup(self)
        if on_host:
            b.on_host = on_host
        return b.run(r, names, opts or {}, picked, scheduled)

    def vm_restore(self, r: Reporter, name: str, opts: dict[str, Any]) -> bool:
        """Put a machine back to the state of one of its backups. What it was until then is overwritten."""
        from .restore import Restore

        vm = self.store.try_machine(name)
        if vm is None or isinstance(vm, Host):
            raise EngineError(f"{name} is a physical host: Proxmox has no backup of it" if vm else
                              f"no machine named {name} in the spec")
        return Restore(self, r, vm, opts).run()

    def restore_test(self, r: Reporter, name: str, opts: dict[str, Any] | None = None) -> bool:
        """Restore the machine's newest backup as a copy without a network, check it and delete it again."""
        from .restoretest import RestoreTest

        vm = self.store.try_machine(name)
        if vm is None or isinstance(vm, Host):
            raise EngineError(f"{name} is a physical host: Proxmox has no backup of it" if vm else
                              f"no machine named {name} in the spec")
        return RestoreTest(self, r, vm, opts or {}).run()["result"] in ("passed", "partial")

    def restore_tests(self, r: Reporter, names: list[str] | None = None, opts: dict[str, Any] | None = None) -> bool:
        """The run ``restore-test``: one machine, or ``count`` of them, one after the other."""
        from .restoretest import pick

        ok = True
        for name in names or pick(self, [m.name for m in self.store.list_machines()], (opts or {}).get("count")):
            if cancelled(r):
                r.log("! cancelled: the remaining machines are not tested")
                return False
            ok = self.restore_test(r, name, opts) and ok
        return ok

    def _remove_copy(self, rep: dict) -> None:
        from .restoretest import remove_copy

        remove_copy(self, rep)

    # --- certificates ------------------------------------------------------------------
    def certificates(self, r: Reporter, target: str | None = None, force: bool = False,
                     on_each: Callable[[str, str], None] | None = None) -> bool:
        """Issue or renew one certificate, or every enabled one that is due (engine/certs.py)."""
        from . import certs

        return certs.run(self, r, target, force, on_each)

    def certificate_changed(self, r: Reporter, cert: Certificate) -> bool:
        """Bring a new certificate to the proxies of the apps that use it."""
        return all([Publisher(self, r, _actor(r)).renew(a) for a in self.store.list_apps()
                    if a.address.proxy and a.address.certificate == cert.secret_name])

    # --- images ----------------------------------------------------------------------
    def build_image(self, r: Reporter, image_id: str) -> int:
        img = self.store.get_image(image_id)
        if not img:
            raise EngineError(f"no image '{image_id}' in images/")
        c = self.client(timeout=120)
        try:
            vmid = ImageBuilder(c, self.store.load_settings(), r).build(img)
        finally:
            self.status.clear()
            c.close()
        return vmid

    def image_versions(self) -> dict[str, list[dict]]:
        c = self.client()
        try:
            b = ImageBuilder(c, self.store.load_settings(), _Quiet())
            rows = b.own_rows()
            return {img.id: b.versions(img.id, rows) for img in self.store.list_images()}
        finally:
            c.close()


NOT_CONNECTED = "not connected yet (run its bootstrap package, then the connection check)"
APPLIANCE = "an appliance: Proxer creates and runs it, but does not log in to it or configure it"
HANDS_OFF = "imported and not managed yet (no 'proxer' tag on Proxmox)"


class _Quiet:
    def log(self, line: str) -> None:
        pass

    def event(self, etype: str, **data: object) -> None:
        pass


def _last_line(text: str) -> str:
    return (text.strip().splitlines() or ["no answer"])[-1][:200]


def _actor(r: Reporter) -> str:
    """Who reads or creates vault entries during a run: job:<id> (the reporter is the job)."""
    jid = getattr(r, "id", None)
    return f"job:{jid}" if isinstance(jid, str) and jid else "job"


def _moves(app: App, update: appupdate.Update) -> str:
    """Said of an update: from which version of the set to which. Nothing when only an image is another one."""
    return f" from {update.before} to {app.version}" if update.before != app.version else ""


def _short(v: object) -> str:
    if isinstance(v, list):  # an SSH key by its comment (else its end): the beginning is the same for all
        v = [k.split(None, 2)[2] if len(k.split(None, 2)) > 2 else f"key …{k[-8:]}"
             if SSH_KEY.match(k) else k for k in map(str, v)]
    s = ", ".join(map(str, v)) if isinstance(v, list) else ("—" if v in (None, "") else str(v))
    return s if len(s) <= 60 else s[:57] + "…"
