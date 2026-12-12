"""Render a sample workspace with every catalog app, for CI checks of the generated IaC.

Usage: python scripts/render_sample.py <output-dir>
"""
from __future__ import annotations

import sys
from pathlib import Path

from proxer.catalog import load_catalog
from proxer.models import VM, AppSelection, Network
from proxer.render import render_workspace
from proxer.store import Store


def main(out: Path) -> None:
    store = Store(out)
    store.init()
    apps = [AppSelection(id=a) for a in load_catalog()]
    vms = [
        VM(name="web01", description="static IP, all apps", tags=["web", "ci"], apps=apps,
           network=Network(mode="static", address="192.0.2.10/24", gateway="192.0.2.1"),
           ssh_keys=["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyForCiOnly ci@proxer"]),
        VM(name="db01", cores=4, memory_mb=8192, vmid=4242, apps=[AppSelection(id="base")],
           network=Network(vlan=20)),
    ]
    for vm in vms:
        store.save_vm(vm)
    files = render_workspace(out, store.load_settings(), store.list_vms(),
                             {"db01": {"ipv4": "192.0.2.20"}}, store.load_secrets())
    store.commit("ci: sample workspace")
    print("\n".join(files))


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "sample-workspace").resolve())
