"""Writes the fixture next to this file: a workspace as Proxer 0.12.0 leaves it, and what its machines get.

Run it with a checkout of Proxer 0.12.0 (the commit before the hub, 88dd10a), not with this tree:

    cd <checkout of 0.12.0>/backend && python <this file>

``workspace/`` is the workspace without its ``.git`` and ``.proxer`` folders, ``expected/<machine>.txt`` the
module steps each machine gets, as 0.12.0 renders them with the modules it carried. The test
(test_hub_migration.py) starts today's Proxer on a copy and compares.
"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, ".")

import proxer  # noqa: E402
from proxer.engine.modules import BUILTIN_DIR, order_modules, plan_lines, resolve_inputs, vm_context  # noqa: E402
from proxer.models import VM, Host, ModuleSelection  # noqa: E402
from proxer.store import Store  # noqa: E402
from proxer.vault import Vault  # noqa: E402

HERE = Path(__file__).parent


def steps_of(store: Store, vm) -> str:
    """The module steps of a machine, in run order (what the preview in the editor shows)."""
    mods = store.modules()
    sels = store.selections(vm)
    order, warnings = order_modules([i for i, _, _ in sels], mods)
    given = {i: inp for i, inp, _ in sels}
    lines = [f"! {w}" for w in warnings]
    for mid in order:
        lines.append(f"[{mid}] {mods[mid].name}")
        lines += plan_lines(mods[mid], resolve_inputs(mods[mid], given[mid], {}), vm_context(vm, None, {}, order))
    return "\n".join(lines) + "\n"


def main() -> None:
    assert proxer.__version__ == "0.12.0", proxer.__version__
    tmp = Path(tempfile.mkdtemp())
    ws = tmp / "ws"
    st = Store(ws, vault=Vault(ws / ".proxer" / "vault.enc", tmp / "vault.key"))
    st.init()

    # a module written here, and a changed copy of one Proxer carried ("Customize" in the UI of 0.12)
    own = ws / "modules" / "greeter"
    own.mkdir()
    (own / "module.yaml").write_text(
        "id: greeter\nname: Greeter\ndescription: Writes a greeting.\n"
        "inputs:\n  text: {type: string, default: hello}\n"
        "steps:\n  - name: Greeting\n    file: {dest: /etc/greeting, content: \"{{ inputs.text }}\\n\"}\n")
    shutil.copytree(BUILTIN_DIR / "motd", ws / "modules" / "motd")
    text = (ws / "modules" / "motd" / "module.yaml").read_text()
    (ws / "modules" / "motd" / "module.yaml").write_text(text.replace("name: ", "name: My ", 1))
    # and an unchanged copy
    shutil.copytree(BUILTIN_DIR / "logrotate", ws / "modules" / "logrotate")

    b = st.load_baseline()
    b.modules.append(ModuleSelection(id="node-exporter", inputs={"port": 9101}))
    st.save_baseline(b)

    st.save_vm(VM(name="web01", image="debian-13", modules=[
        ModuleSelection(id="docker"), ModuleSelection(id="nginx", inputs={"server_name": "web01.lab.example"}),
        ModuleSelection(id="greeter", inputs={"text": "hi"}), ModuleSelection(id="motd"),
        ModuleSelection(id="logrotate")]))
    st.save_vm(VM(name="db01", image="ubuntu-24.04", cores=4, baseline=False, modules=[
        ModuleSelection(id="timezone", inputs={"timezone": "UTC"}), ModuleSelection(id="firewall")]))
    (ws / "vms" / "plain.yaml").write_text("name: plain\n")  # by hand: default image, default layout, baseline
    st.save_host(Host(name="pi", address="10.0.0.9", modules=[ModuleSelection(id="users")]))
    (ws / "jobs" / "nightly.yaml").write_text(yaml.safe_dump({"id": "nightly", "name": "Nightly", "stages": [
        {"name": "all", "steps": [{"name": "packages", "action": "configure",
                                    "modules": [{"id": "apt", "inputs": {"upgrade": True}}, {"id": "sudo"}]}]}]},
        sort_keys=False))
    img = st.get_image("debian-13")
    img.vm_defaults.modules = ["docker", "zsh"]
    st.save_image(img)
    st.commit("a workspace of 0.12")

    out = HERE / "workspace"
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(ws, out, ignore=shutil.ignore_patterns(".git", ".proxer"))
    exp = HERE / "expected"
    if exp.exists():
        shutil.rmtree(exp)
    exp.mkdir()
    for m in st.list_machines():
        (exp / f"{m.name}.txt").write_text(steps_of(st, m))
    (HERE / "images-seeded").write_text((ws / ".proxer" / "images-seeded").read_text())
    print("written:", sorted(p.name for p in out.iterdir()), sorted(p.name for p in exp.iterdir()))


if __name__ == "__main__":
    main()
