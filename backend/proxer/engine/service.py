"""The engine as one object: what jobs, the scheduler, the API and the CLI call."""
from __future__ import annotations

import time
from pathlib import Path

from ..models import VM
from ..proxmox import ProxmoxClient, ProxmoxError, StatusService
from ..store import Store
from . import EngineError, Reporter
from .images import ImageBuilder
from .modules import RunResult, run_modules
from .ssh import Connection, SSHConnection
from .vms import ApplyOptions, Plan, VMApplier, plan


class Engine:
    def __init__(self, store: Store, status: StatusService, ssh_key: Path, proxer_key: callable):  # type: ignore[valid-type]
        self.store, self.status, self.ssh_key = store, status, ssh_key
        self.proxer_key = proxer_key  # () -> public key or None
        self.connect = self._ssh  # tests replace this: (vm, host) -> Connection

    # --- plumbing -------------------------------------------------------------
    def client(self, timeout: float = 60) -> ProxmoxClient:
        return self.status.client(self.store.load_settings(), timeout=timeout)

    def _ssh(self, vm: VM, host: str) -> Connection:
        st = self.store.state_dir / "ssh"
        return SSHConnection(host, vm.user or self.store.load_settings().ssh_user, self.ssh_key,
                             known_hosts=st / "known_hosts" / f"{vm.name}-{vm.vmid or 0}",
                             control_dir=Path("/tmp") / f"proxer-ssh-{self.store.root.stat().st_ino}")

    def known_vmids(self) -> dict[str, int]:
        return {k: int(v["vm_id"]) for k, v in self.store.load_outputs().items()
                if isinstance(v, dict) and v.get("vm_id")}

    def address(self, vm: VM, client: ProxmoxClient | None = None) -> str | None:
        if vm.network.mode == "static" and vm.network.address:
            return vm.network.address.split("/")[0]
        if client and vm.vmid:
            s = self.store.load_settings()
            try:
                ips = client.guest_ipv4(vm.node or s.default_node, vm.vmid)
            except ProxmoxError:
                ips = []
            if ips:
                self.store.record_address(vm.name, vm.vmid, ips)
                return ips[0]
        return (self.store.load_outputs().get(vm.name) or {}).get("ipv4")

    # --- VMs ------------------------------------------------------------------
    def plan(self, client: ProxmoxClient | None = None) -> Plan:
        own = client is None
        c = client or self.client()
        try:
            return plan(c, self.store.load_settings(), self.store.list_vms(), self.proxer_key(),
                        self.known_vmids())
        finally:
            if own:
                c.close()

    def apply(self, r: Reporter, opts: ApplyOptions) -> bool:
        c = self.client()
        try:
            p = self.plan(c)
            self._report_plan(r, p)
            created: list[str] = []

            def on_vmid(name: str, vmid: int) -> None:
                self.store.set_vmid(name, vmid)
                created.append(name)
                self.store.commit(f"proxer: {name} is VM {vmid}")

            def on_address(name: str, vmid: int, ips: list[str]) -> None:
                self.store.record_address(name, vmid, ips)

            ok = VMApplier(c, self.store.load_settings(), self.proxer_key(), r, on_vmid, on_address, opts).run(p)
            self.status.clear()
            for name, entry in list(self.store.load_outputs().items()):
                vm = self.store.get_vm(name)
                if vm and vm.vmid and entry.get("vm_id") != vm.vmid:
                    self.store.record_address(name, vm.vmid, [])
            return ok
        finally:
            c.close()

    def _report_plan(self, r: Reporter, p: Plan) -> None:
        r.event("plan", **p.to_dict())
        if not p.changes:
            r.log("Plan: nothing to change")
            return
        counts = ", ".join(f"{n} {k}" for k, n in sorted(p.summary().items()))
        r.log(f"Plan: {counts}")
        for ch in p.changes:
            what = f" {ch.field}: {_short(ch.current)} → {_short(ch.desired)}" if ch.field else ""
            r.log(f"  {ch.kind:<8} {ch.vm}{what}" + (f"  ({ch.note})" if ch.note else ""))

    def destroy(self, r: Reporter, names: list[str] | None) -> bool:
        c = self.client()
        try:
            p = self.plan(c)
            targets = [vp for vp in p.vms if vp.exists and (names is None or vp.vm.name in names)]
            if not targets:
                r.log("Nothing to destroy")
                return True
            applier = VMApplier(c, self.store.load_settings(), self.proxer_key(), r,
                                lambda *_: None, lambda *_: None, ApplyOptions())
            ok = True
            for vp in targets:
                try:
                    applier.destroy(vp.vmid or 0, vp.node, vp.vm.name)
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

    def power(self, r: Reporter, name: str, action: str) -> None:
        vm = self.store.get_vm(name)
        if not vm or not vm.vmid:
            raise EngineError(f"{name} has no VM on Proxmox yet")
        node = vm.node or self.store.load_settings().default_node
        verbs = {"start": "start", "stop": "stop", "shutdown": "shutdown", "reboot": "reboot", "reset": "reset"}
        if action not in verbs:
            raise EngineError(f"unknown action {action}")
        c = self.client()
        try:
            r.log(f"… {name}: {action}")
            c.wait_task(node, c.post(f"/nodes/{node}/qemu/{vm.vmid}/status/{verbs[action]}"), timeout=300)
            r.log(f"✔ {name}: {action} done")
        finally:
            self.status.clear()
            c.close()

    # --- guests -----------------------------------------------------------------
    def configure(self, r: Reporter, names: list[str] | None = None, check_only: bool = False) -> list[RunResult]:
        vms = [v for v in self.store.list_vms() if (names is None or v.name in names) and v.modules]
        if names is None:
            vms = [v for v in vms if v.started]
        if not vms:
            r.log("No VM with modules to configure")
            return []
        mods = self.store.modules()
        secrets = self.store.load_secrets()
        results = []
        try:
            c: ProxmoxClient | None = self.client()
        except ProxmoxError:
            c = None
        try:
            for vm in vms:
                host = self.address(vm, c)
                if not host:
                    r.log(f"✘ {vm.name}: no address yet (static IP, or a running guest agent, is needed)")
                    results.append(RunResult(vm=vm.name, error="no address"))
                    continue
                conn = self.connect(vm, host)
                res = run_modules(conn, {**vm.model_dump(mode="json"), "address": host},
                                  [(m.id, m.inputs) for m in vm.modules], mods, secrets.get(vm.name, {}), r,
                                  check_only=check_only)
                counts = ", ".join(f"{n} {k}" for k, n in sorted(res.counts().items())) or "nothing to do"
                if not res.error:
                    r.log(f"{'✘' if res.failed else '✔'} {vm.name}: {counts}")
                results.append(res)
        finally:
            if c:
                c.close()
        return results

    # --- drift ---------------------------------------------------------------------
    def drift(self, r: Reporter, guests: bool = True) -> dict:
        items: list[dict] = []
        error = None
        try:
            p = self.plan()
            for ch in p.changes:
                if ch.kind in ("create", "error"):
                    continue
                items.append({"level": "infra", **ch.to_dict()})
            missing = [c.vm for c in p.changes if c.kind == "create" and self.store.get_vm(c.vm)
                       and self.store.get_vm(c.vm).vmid]  # type: ignore[union-attr]
            for name in missing:
                items.append({"level": "infra", "vm": name, "kind": "missing",
                              "note": "the VM is in the spec with a VM ID but does not exist on Proxmox"})
        except ProxmoxError as e:
            error = str(e)
        if guests:
            names = [v.name for v in self.store.list_vms() if v.guest_drift and v.modules and v.started]
            if names:
                for res in self.configure(r, names, check_only=True):
                    if res.error:
                        items.append({"level": "guest", "vm": res.vm, "kind": "unreachable", "note": res.error})
                    for sr in res.results:
                        if sr.status in ("drift", "failed"):
                            items.append({"level": "guest", "vm": res.vm, "kind": sr.status, "module": sr.module,
                                          "step": sr.step, "note": sr.detail})
        report = {"checked": time.time(), "ok": error is None, "error": error, "items": items}
        self.store.save_drift(report)
        r.event("drift", **report)
        r.log(f"Drift: {len(items)} item(s)" + (f" (Proxmox: {error})" if error else ""))
        for it in items:
            what = it.get("spec_field") or it.get("step") or ""
            r.log(f"  ≠ {it['vm']} {what}: {it.get('note') or ''}".rstrip(": "))
        return report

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
            rows = b.rows()
            return {img.id: b.versions(img.id, rows) for img in self.store.list_images()}
        finally:
            c.close()


class _Quiet:
    def log(self, line: str) -> None:
        pass

    def event(self, etype: str, **data: object) -> None:
        pass


def _short(v: object) -> str:
    s = ", ".join(map(str, v)) if isinstance(v, list) else ("—" if v in (None, "") else str(v))
    return s if len(s) <= 60 else s[:57] + "…"
