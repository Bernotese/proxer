"""The rollout preview: what a deploy would do, stage by stage, without touching anything.

A rollout has four stages, in this order:

1. ``spec``    the desired state in the workspace (git): which commits are new since the last rollout.
2. ``proxmox`` the infrastructure: VMs to create, change, resize, start, stop, replace or destroy
               (what ``apply`` does; read live from Proxmox, like ``plan``).
3. ``guests``  the software: per VM the modules that would run, in order (what ``configure`` does).
4. ``verify``  the last drift check: does Proxmox and every guest still match the spec?

The actions map onto the stages: apply = 2, configure = 3, check = 3 read-only, deploy = 2 + 3,
drift = 4. The UI draws this as one diagram so it is clear which button does what.
"""
from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime
from typing import Any

from .engine.modules import order_modules, plan_lines, resolve_inputs, vm_context
from .engine.service import APPLIANCE, NOT_CONNECTED
from .models import Host
from .proxmox import ProxmoxError

# Which stages an action runs. The UI and the MCP server show the same mapping.
ACTION_STAGES: dict[str, list[str]] = {
    "plan": [],
    "apply": ["proxmox"],
    "deploy": ["proxmox", "guests"],
    "configure": ["guests"],
    "check": ["guests"],
    "drift": ["verify"],
}
ROLLOUT_ACTIONS = ("apply", "deploy", "configure")


def _rolled_out(j: Any, actions: tuple[str, ...], target: str | None) -> float | None:
    """When run ``j`` last rolled out (one of ``actions`` succeeded, for ``target`` if given), else None.
    An ad-hoc run counts as a whole; a run of a job definition (action ``pipeline``) counts through
    its succeeded apply/deploy/configure steps, whatever happened in later steps."""
    if not j.finished:
        return None
    if j.action in actions:
        return j.finished if j.status == "succeeded" and (j.target is None or j.target == target) else None
    if j.action != "pipeline":
        return None
    times = []
    for stage in (getattr(j, "pipeline", None) or {}).get("stages") or []:
        for st in stage.get("steps") or []:
            if st.get("action") not in actions or st.get("status") != "succeeded":
                continue
            if target is not None and (target not in (st.get("hosts") or []) or (st.get("host_status") or {}).get(
                    target) in ("failed", "skipped", "cancelled")):
                continue
            times.append(float(st.get("finished") or j.finished))
    return max(times, default=None)


def _last_run(jobs: list[Any], actions: tuple[str, ...], target: str | None) -> tuple[Any, float] | None:
    done = [(j, t) for j in jobs if (t := _rolled_out(j, actions, target)) is not None]
    return max(done, key=lambda x: x[1], default=None)


def _run_ref(run: tuple[Any, float] | None) -> dict | None:
    if run is None:
        return None
    j, t = run
    return {"id": j.id, "action": j.action, "target": j.target, "finished": t, "actor": j.actor}


def rollout_preview(engine: Any, store: Any, jobs: list[Any], target: str | None = None,
                    only: Collection[str] | None = None, fits: Callable[..., list[dict]] | None = None) -> dict:
    """Everything the rollout page shows. ``target`` limits it to one VM; ``only``: the machines the caller
    may see (access.py). Then the commits are left out: they say what happened to every machine. ``fits``: what
    of the plan does not fit on Proxmox (capacity.py), asked with the plan and ``shown``."""
    def shown(name: str | None) -> bool:
        return (target is None or name == target) and (only is None or name in only)

    vms = [v for v in store.list_machines() if shown(v.name)]

    # 1. spec: commits since the last successful apply/deploy/configure
    last = _last_run(jobs, ROLLOUT_ACTIONS, target)
    history = store.history(50) if only is None else []
    if last is not None:
        since = [c for c in history if datetime.fromisoformat(c["date"]).timestamp() > last[1]]
    else:
        since = history[:10]
    spec = {"head": history[0] if history else None, "since_last_rollout": since, "last_rollout": _run_ref(last),
            "vms": len(vms),
            "broken": {**store.broken_vms(), **store.broken_hosts()} if target is None and only is None else {}}

    # 2. proxmox: the live plan
    proxmox: dict[str, Any] = {"checked": None, "summary": {}, "changes": [], "warnings": [], "error": None}
    vm_plans: dict[str, Any] = {}
    try:
        p = engine.plan()
        changes = [c for c in p.changes if shown(c.vm)]
        summary: dict[str, int] = {}
        for c in changes:
            summary[c.kind] = summary.get(c.kind, 0) + 1
        proxmox = {"checked": p.checked, "summary": summary, "changes": [c.to_dict() for c in changes],
                   "warnings": fits(p, shown) if fits else [], "error": None}
        vm_plans = {vp.vm.name: vp for vp in p.vms}
    except ProxmoxError as e:
        proxmox["error"] = str(e)

    # 3. guests: the modules each VM would run, in order
    baseline = store.load_baseline()
    mods = store.modules()
    drift = store.load_drift() or {}
    guest_drift: dict[str, int] = {}
    for it in drift.get("items", []):
        if it.get("level") == "guest":
            guest_drift[it.get("vm", "")] = guest_drift.get(it.get("vm", ""), 0) + 1
    last_cfg = _last_run(jobs, ("deploy", "configure"), target)
    guests = []
    for vm in vms:
        sels = store.selections(vm, baseline)
        order, warnings = order_modules([i for i, _, _ in sels], mods)
        given = {i: (inp, src) for i, inp, src in sels}
        secrets = store.run_secrets(vm, baseline)
        modules = []
        for mid in order:
            mod = mods[mid]
            inputs, src = given[mid]
            try:
                steps = len(plan_lines(mod, resolve_inputs(mod, inputs, secrets.get(mid) or {}),
                                       vm_context(vm, None, {}, order)))
                err = None
            except (ValueError, TypeError) as e:
                steps, err = 0, str(e)
            modules.append({"id": mid, "name": mod.name, "source": src, "steps": steps, "error": err})
        vp = vm_plans.get(vm.name)
        exists = bool(vp and vp.exists)
        created = any(c.kind == "create" for c in (vp.changes if vp else []))
        physical = isinstance(vm, Host)
        if physical and not store.host_connected(vm):
            runs, reason = False, NOT_CONNECTED
        elif any(c.kind == "unmanaged" for c in (vp.changes if vp else [])):
            runs, reason = False, "imported and not managed yet (no 'proxer' tag on Proxmox)"
        elif vm.appliance:
            runs, reason = False, APPLIANCE
        elif not modules:
            runs, reason = False, "no modules"
        elif not vm.started:
            runs, reason = False, "not started in the spec"
        else:
            new = not physical and (created or not exists)
            runs, reason = True, (f"first run on a new {'container' if vm.is_container else 'VM'}" if new else "")
        guests.append({"vm": vm.name, "vmid": vm.vmid, "kind": "host" if physical else vm.type,
                       "exists": exists or physical, "new": not physical and (created or not exists),
                       "started": vm.started, "runs": runs, "reason": reason, "modules": modules,
                       "warnings": warnings, "drift": guest_drift.get(vm.name, 0)})

    # 4. verify: the last drift check
    items = [i for i in drift.get("items", []) if shown(i.get("vm"))]
    # A check that could not reach Proxmox found no items, but it did not find a match either.
    verify = {"checked": drift.get("checked"),
              "ok": (not items and not drift.get("error")) if drift.get("checked") else None,
              "infra": sum(1 for i in items if i.get("level") == "infra"),
              "guest": sum(1 for i in items if i.get("level") == "guest"),
              "error": drift.get("error")}

    return {"target": target, "actions": ACTION_STAGES, "spec": spec, "proxmox": proxmox,
            "guests": {"vms": guests, "last_configure": _run_ref(last_cfg)}, "verify": verify}
