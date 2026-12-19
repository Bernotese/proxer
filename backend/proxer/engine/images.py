"""Image builder: an OS cloud image becomes a ready-to-clone Proxmox template, one per image.

1. Read the checksum for the image file from ``checksum_url`` (or the fixed ``checksum``).
2. Proxer downloads the file into ``<storage mount>/import/`` and verifies it. Only when that folder
   is not writable does Proxmox download it (download-url, which needs Sys.Modify on the node).
3. Proxer writes a cloud-init vendor snippet (packages, upgrade, clean-up, power off) into
   the shared storage, which is bind-mounted into the container.
4. A build VM imports the disk (``import-from``), boots once, runs the snippet, powers off.
5. The build VM becomes the template ``<image>`` (dots as dashes, e.g. ``ubuntu-24-04``) tagged
   ``proxer-image`` and ``img-<image>``. The template of the build before is renamed ``<image>-old``
   first and deleted once the new one is ready, so there is one template per image. Machines are full
   clones and do not depend on the template they came from.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shlex
import time
from pathlib import Path

import httpx
import yaml

from ..models import Image, Settings
from ..proxmox import ProxmoxClient, ProxmoxError
from . import EngineError, Reporter, cancelled
from .vms import IMAGE_TAG, MANAGED_TAG, image_tag, image_templates, tags_of, template_name

log = logging.getLogger(__name__)

BUILTIN_IMAGES: list[Image] = [
    Image(id="ubuntu-26.04", name="Ubuntu 26.04 LTS (Resolute)", os="ubuntu",
          url="https://cloud-images.ubuntu.com/resolute/current/resolute-server-cloudimg-amd64.img",
          checksum_url="https://cloud-images.ubuntu.com/resolute/current/SHA256SUMS"),
    Image(id="ubuntu-24.04", name="Ubuntu 24.04 LTS (Noble)", os="ubuntu",
          url="https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
          checksum_url="https://cloud-images.ubuntu.com/noble/current/SHA256SUMS"),
    Image(id="ubuntu-22.04", name="Ubuntu 22.04 LTS (Jammy)", os="ubuntu",
          url="https://cloud-images.ubuntu.com/jammy/current/jammy-server-cloudimg-amd64.img",
          checksum_url="https://cloud-images.ubuntu.com/jammy/current/SHA256SUMS"),
    Image(id="debian-13", name="Debian 13 (Trixie)", os="debian",
          url="https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2",
          checksum_url="https://cloud.debian.org/images/cloud/trixie/latest/SHA512SUMS"),
    Image(id="debian-12", name="Debian 12 (Bookworm)", os="debian",
          url="https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-genericcloud-amd64.qcow2",
          checksum_url="https://cloud.debian.org/images/cloud/bookworm/latest/SHA512SUMS"),
]


def fetch_checksum(img: Image, http: httpx.Client | None = None) -> tuple[str, str]:
    """(algorithm, hex digest) for the image file."""
    if img.checksum:
        algo, _, digest = img.checksum.partition(":")
        if not digest:
            algo, digest = "sha256", algo
        return algo.lower(), digest.lower()
    if not img.checksum_url:
        raise EngineError(f"image {img.id}: set checksum_url or checksum")
    own = http is None
    http = http or httpx.Client(timeout=30, follow_redirects=True)
    try:
        r = http.get(img.checksum_url)
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise EngineError(f"cannot read {img.checksum_url}: {e}") from e
    finally:
        if own:
            http.close()
    fname = img.url.rsplit("/", 1)[-1]
    for line in r.text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == fname:
            digest = parts[0].lower()
            algo = {64: "sha256", 128: "sha512", 40: "sha1"}.get(len(digest))
            if algo:
                return algo, digest
    raise EngineError(f"no checksum for {fname} in {img.checksum_url}")


BUILD_FAILED = "/run/proxer-build-failed"  # a custom command that fails leaves this behind: no power-off
DRACUT_NO_NETWORK_CONF = "/etc/dracut.conf.d/90-proxer-no-network.conf"
DRACUT_NO_NETWORK = (
    "if command -v dracut >/dev/null 2>&1; then "
    f"printf '# Managed by Proxer: no networking in the initramfs (static addresses from cloud-init)\\n"
    f"omit_dracutmodules+=\" dyn-netconf net-lib systemd-networkd \"\\n' > {DRACUT_NO_NETWORK_CONF} && "
    "dracut --regenerate-all --force; fi"
)


def vendor_data(img: Image) -> str:
    """cloud-init vendor data for the one boot of the build VM: timezone and locale, packages, files,
    the image's own commands, clean-up, power off (only when everything worked)."""
    extra = dict(img.cloud_config)
    cfg: dict = {}
    if img.timezone:
        cfg["timezone"] = img.timezone
    if img.locale:
        cfg["locale"] = img.locale
    cfg |= {"package_update": True, "package_upgrade": img.upgrade,
            "packages": [*img.packages, *[p for p in extra.pop("packages", None) or [] if p not in img.packages]]}
    files = [{"path": f.path, "content": f.content, "permissions": f.mode if f.mode.startswith("0") else "0" + f.mode,
              "owner": f.owner} for f in img.files] + list(extra.pop("write_files", None) or [])
    # cloud-init sets the locale again on the first boot of every clone (default C.UTF-8): keep the
    # image's choice in the template's cloud-init config so its machines inherit it.
    keep = {k: v for k, v in (("timezone", img.timezone), ("locale", img.locale)) if v}
    if keep:
        files.append({"path": "/etc/cloud/cloud.cfg.d/90-proxer-image.cfg", "permissions": "0644",
                      "content": "# Managed by Proxer: image " + img.id + "\n" + yaml.safe_dump(keep)})
    if files:
        cfg["write_files"] = files
    runcmd: list = [["systemctl", "enable", "--now", "qemu-guest-agent"] if "qemu-guest-agent" in img.packages
                    else ["true"]]
    runcmd += list(extra.pop("runcmd", None) or [])
    # Each command on its own; one that fails marks the build as failed (the VM then stays up).
    runcmd += [["sh", "-c", f"( {c} ) || {{ echo 'proxer: command failed: {c[:60].replace(chr(39), '')}' >&2; "
                            f"touch {BUILD_FAILED}; }}"] for c in img.commands]
    if img.remove_packages:
        runcmd += [["sh", "-c", "DEBIAN_FRONTEND=noninteractive apt-get purge -y "
                    + " ".join(shlex.quote(p) for p in img.remove_packages)
                    + " && apt-get autoremove -y || touch " + BUILD_FAILED]]
    # Ubuntu 26.04 builds its initramfs with dracut. Regenerated on the running build VM (hostonly,
    # systemd-networkd active), it brings the NIC up with DHCP before cloud-init runs: the clone keeps
    # that lease, cloud-init cannot rename the NIC and a static address never applies. Keep networking
    # out of the initramfs, now and for later kernel updates on the clones.
    runcmd += [["sh", "-c", DRACUT_NO_NETWORK + " || touch " + BUILD_FAILED]]
    runcmd += [
        ["apt-get", "clean"],
        # Every clone must get its own machine-id (DHCP leases, journald).
        ["sh", "-c", "truncate -s 0 /etc/machine-id; rm -f /var/lib/dbus/machine-id"],
    ]
    cfg["runcmd"] = runcmd
    for k, v in extra.items():
        cfg.setdefault(k, v)
    # Power off only when every package made it in and every command worked: a template without
    # qemu-guest-agent gives VMs no address. Otherwise the VM stays up and the build fails with
    # "did not power off".
    checks = []
    if img.packages and img.os in ("ubuntu", "debian"):
        checks.append("dpkg -s " + " ".join(shlex.quote(p) for p in img.packages) + " >/dev/null")
    if img.commands or img.remove_packages:
        checks.append(f"[ ! -e {BUILD_FAILED} ]")
    cfg["power_state"] = {"mode": "poweroff", "message": "Proxer image build done", "timeout": 30,
                          "condition": ["sh", "-c", " && ".join(checks)] if checks else True}
    return "#cloud-config\n# Managed by Proxer: image build for " + img.id + "\n" + \
        yaml.safe_dump(cfg, sort_keys=False)


def build_vm_name(image_id: str) -> str:
    return f"build-{image_id.replace('.', '-')}"


def _download_name(image_id: str, partial: bool = False) -> re.Pattern[str]:
    """File name of a verified download of this image (``partial``: of an unfinished one)."""
    return re.compile((r"\." if partial else "") + rf"proxer-{re.escape(image_id)}-[0-9a-f]{{12}}\.qcow2"
                      + (r"\.part" if partial else ""))


class ImageBuilder:
    def __init__(self, client: ProxmoxClient, s: Settings, report: Reporter, http: httpx.Client | None = None,
                 poll: float = 10.0, build_timeout: float = 2400):
        self.c, self.s, self.r, self.http = client, s, report, http
        self.poll, self.build_timeout = poll, build_timeout

    # --- helpers ----------------------------------------------------------------
    def rows(self) -> list[dict]:
        return [r for r in (self.c.get("/cluster/resources", type="vm") or []) if r.get("type") in ("qemu", "lxc")]

    def wait_listed(self, vmid: int, tag: str, timeout: float = 60) -> None:
        """Proxmox lists a new template in /cluster/resources only once its status daemon has caught up
        (some seconds). Wait for it, so a plan right after the build (the next step of a pipeline) finds it."""
        deadline = time.monotonic() + timeout
        while True:
            row = next((r for r in self.rows() if int(r.get("vmid") or 0) == vmid), None)
            if row and row.get("template") and tag in tags_of(row.get("tags")):
                return
            if time.monotonic() > deadline:
                self.r.log(f"! template {vmid} is not listed by Proxmox yet; a plan started right now may not see it")
                return
            time.sleep(min(self.poll, 2) or 0.01)

    def free_vmid(self, rows: list[dict]) -> int:
        """The first ID in the template range that is free. With a pool-scoped token Proxer cannot see
        every VM, so Proxmox confirms each candidate (/cluster/nextid?vmid=N fails for a used ID)."""
        used = {int(r["vmid"]) for r in rows}
        for vmid in range(self.s.template_vmid_min, self.s.template_vmid_max + 1):
            if vmid in used:
                continue
            try:
                self.c.get("/cluster/nextid", vmid=vmid)
            except ProxmoxError as e:
                log.debug("VM ID %s is not free for a template: %s", vmid, e)
                continue
            return vmid
        raise EngineError(f"no free VM ID between {self.s.template_vmid_min} and {self.s.template_vmid_max}")

    def versions(self, image_id: str, rows: list[dict] | None = None) -> list[dict]:
        rows = rows if rows is not None else self.rows()
        return [{"vmid": r["vmid"], "name": r.get("name"), "node": r.get("node")}
                for r in image_templates(rows, image_id)]

    def snippet_path(self, img: Image) -> tuple[Path, str]:
        name = f"proxer-build-{img.id}.yaml"
        return Path(self.s.storage_mount) / "snippets" / name, f"{self.s.proxer_storage}:snippets/{name}"

    # --- build ------------------------------------------------------------------------
    def build(self, img: Image) -> int:
        s, node = self.s, img.node or self.s.default_node
        storage = img.storage or s.default_storage
        algo, digest = fetch_checksum(img, self.http)
        self.r.log(f"… {img.id}: source checksum {algo}:{digest[:16]}…")
        filename = f"proxer-{img.id}-{digest[:12]}.qcow2"
        volid = f"{s.proxer_storage}:import/{filename}"

        local, snippet = self.snippet_path(img)
        try:
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(vendor_data(img))
        except OSError as e:
            raise EngineError(f"cannot write the cloud-init snippet to {local} ({e}). Is the '{s.proxer_storage}' "
                              f"storage mounted into the container? See docs/first-deploy.md.") from e

        content = self.c.get(f"/nodes/{node}/storage/{s.proxer_storage}/content", content="import") or []
        import_dir = Path(s.storage_mount) / "import"
        own = import_dir.is_dir() and os.access(import_dir, os.W_OK)
        if own:
            self.clean_partial(img, import_dir)
        if any(x.get("volid") == volid for x in content) or (own and (import_dir / filename).is_file()):
            self.r.log(f"✔ {img.id}: {filename} already downloaded")
        elif own:
            self.download(img, import_dir / filename, algo, digest)
            self.r.event("image", image=img.id, step="download", status="done")
        else:
            self.r.log(f"… {img.id}: Proxmox is downloading {img.url}")
            upid = self.c.post(f"/nodes/{node}/storage/{s.proxer_storage}/download-url", content="import",
                               filename=filename, url=img.url, checksum=digest, **{"checksum-algorithm": algo})
            self.c.wait_task(node, upid, timeout=3600, poll=3)
            self.r.log(f"✔ {img.id}: downloaded and verified")
            self.r.event("image", image=img.id, step="download", status="done")

        self.clean_build_vms(img)
        rows = self.rows()
        vmid = self.free_vmid(rows)
        stamp = time.strftime("%Y%m%d-%H%M", time.gmtime())
        self.r.log(f"… {img.id}: creating build VM {vmid}")
        firmware = {"bios": "ovmf", "efidisk0": f"{storage}:1,efitype=4m,pre-enrolled-keys=0"} \
            if img.bios == "ovmf" else {}
        upid = self.c.post(
            f"/nodes/{node}/qemu", vmid=vmid, name=build_vm_name(img.id), **firmware,
            ostype="l26", machine=img.machine, cpu=img.cpu, cores=img.cores, memory=img.memory_mb,
            scsihw="virtio-scsi-single",
            scsi0=f"{storage}:0,import-from={volid},discard=on,ssd=1", scsi1=f"{storage}:cloudinit",
            boot="order=scsi0", serial0="socket", vga="serial0", agent="enabled=1",
            net0=f"virtio,bridge={s.default_bridge}", ipconfig0="ip=dhcp", ciuser=s.ssh_user,
            cicustom=f"vendor={snippet}", pool=s.proxmox_pool or None,
            description=f"Proxer image build {img.id} from {img.url} ({algo}:{digest})",
        )
        self.c.wait_task(node, upid, timeout=1800, poll=2)
        base = f"/nodes/{node}/qemu/{vmid}"
        # Tags only after the create: Proxmox checks them against /vms/<id> before the VM is in the pool,
        # where a pool-scoped token has no rights yet.
        self.c.wait_task(node, self.c.post(f"{base}/config",
                                           tags=";".join([IMAGE_TAG, image_tag(img.id), *img.tags])))
        try:
            self.grow_disk(node, vmid, img.build_disk_gb)
            self.c.wait_task(node, self.c.post(f"{base}/status/start"), timeout=300)
            self.r.log(f"… {img.id}: first boot (installing {', '.join(img.packages) or 'nothing'}"
                       f"{', upgrading' if img.upgrade else ''}); the VM powers off when done")
            deadline = time.monotonic() + self.build_timeout
            while (self.c.get(f"{base}/status/current") or {}).get("status") != "stopped":
                if cancelled(self.r):
                    raise EngineError(f"build of {img.id} cancelled while build VM {vmid} was installing")
                if time.monotonic() > deadline:
                    raise EngineError(f"build VM {vmid} did not power off within {int(self.build_timeout)}s: "
                                      f"a package was not installed (mirrors unreachable, disk full), one of "
                                      f"the image's commands failed ({BUILD_FAILED} exists), or the "
                                      f"boot hangs. Open its console in Proxmox to see why (it is kept for "
                                      f"debugging, /var/log/cloud-init.log)")
                time.sleep(self.poll)
            self.c.wait_task(node, self.c.post(f"{base}/config", delete="cicustom"))
            self.c.wait_task(node, self.c.post(f"{base}/template"), timeout=600)
            # Only now the name: a build that fails before this point leaves a VM that still looks like a
            # build VM (name, description), which the next build removes.
            self.retire(img, vmid)
            self.c.wait_task(node, self.c.post(f"{base}/config", name=template_name(img.id),
                                               description=f"Proxer template {img.id}, built {stamp} UTC from "
                                                           f"{img.url} ({algo}:{digest})"
                                                           + (f"\n\n{img.description}" if img.description else "")))
            if self.s.proxmox_pool:
                self.r.log(f"✔ {img.id}: template {vmid} is in pool {self.s.proxmox_pool}")
        except (ProxmoxError, EngineError):
            self.r.log(f"! {img.id}: build VM {vmid} is kept so you can look at it; the next build of "
                       f"{img.id} removes it")
            raise
        self.wait_listed(vmid, image_tag(img.id))
        self.r.log(f"✔ {img.id}: template {vmid} ready")
        self.r.event("image", image=img.id, step="template", status="done", vmid=vmid)
        self.prune(img, vmid)
        if own:
            for old in import_dir.glob(f"proxer-{img.id}-*.qcow2"):
                # The exact pattern, not just the prefix: image "ubuntu" must not match "ubuntu-24.04".
                if old.name != filename and _download_name(img.id).fullmatch(old.name):
                    old.unlink(missing_ok=True)
                    self.r.log(f"… {img.id}: removed the older download {old.name}")
        return vmid

    def clean_partial(self, img: Image, import_dir: Path) -> None:
        """Remove half-written downloads of this image (``.proxer-<id>-<digest>.qcow2.part``) that an
        interrupted build left behind. Jobs run one at a time, so none is in use when a build starts."""
        pattern = _download_name(img.id, partial=True)
        for old in import_dir.glob(".proxer-*.qcow2.part"):
            if not pattern.fullmatch(old.name) or not old.is_file() or old.is_symlink():
                continue
            try:
                old.unlink()
                self.r.log(f"… {img.id}: removed the unfinished download {old.name}")
            except OSError as e:
                log.warning("cannot remove the unfinished download %s: %s", old, e)

    def clean_build_vms(self, img: Image) -> None:
        """Destroy build VMs that earlier, failed builds of this image left behind (they keep running
        and fill the template ID range). Only a VM that is all of: a qemu VM, not a template, named
        exactly like this image's build VM, tagged ``proxer-image`` and ``img-<id>`` and not ``proxer``,
        with Proxer's build note as its description. Anything else is left alone. Never fatal."""
        name, tag = build_vm_name(img.id), image_tag(img.id)
        for row in self.rows():
            tags = tags_of(row.get("tags"))
            if row.get("type") != "qemu" or row.get("template") or row.get("name") != name \
                    or IMAGE_TAG not in tags or tag not in tags or MANAGED_TAG in tags:
                continue
            vmid, node = int(row["vmid"]), str(row.get("node"))
            base = f"/nodes/{node}/qemu/{vmid}"
            try:
                # The live config decides, not the cluster overview (which can lag behind).
                cfg = self.c.get(f"{base}/config") or {}
                ctags = tags_of(cfg.get("tags"))
                if cfg.get("template") or cfg.get("name") != name or IMAGE_TAG not in ctags or tag not in ctags \
                        or MANAGED_TAG in ctags \
                        or not str(cfg.get("description") or "").startswith(f"Proxer image build {img.id} "):
                    continue
                self.r.log(f"… {img.id}: removing build VM {vmid} left over from a failed build")
                if (self.c.get(f"{base}/status/current") or {}).get("status") != "stopped":
                    self.c.wait_task(node, self.c.post(f"{base}/status/stop"), timeout=300)
                self.c.wait_task(node, self.c.delete(base, purge=1, **{"destroy-unreferenced-disks": 1}),
                                 timeout=600)
            except ProxmoxError as e:
                log.warning("image %s: leftover build VM %s not removed: %s", img.id, vmid, e)
                self.r.log(f"! {img.id}: could not remove the old build VM {vmid}: {e}")

    def download(self, img: Image, dest: Path, algo: str, digest: str) -> None:
        """Stream the image into the shared storage and check it before Proxmox ever sees it."""
        self.r.log(f"… {img.id}: downloading {img.url}")
        part = dest.with_name(f".{dest.name}.part")  # hidden, and not *.qcow2: Proxmox ignores it
        h = hashlib.new(algo)
        own = self.http is None
        http = self.http or httpx.Client(timeout=httpx.Timeout(60, connect=20), follow_redirects=True)
        size, next_note = 0, 256 * 2**20
        try:
            with http.stream("GET", img.url) as r:
                r.raise_for_status()
                if not str(r.url).startswith("https://"):
                    raise EngineError(f"{img.url} redirected to a non-https URL ({r.url})")
                with part.open("wb") as f:
                    for chunk in r.iter_bytes(2**20):
                        f.write(chunk)
                        h.update(chunk)
                        size += len(chunk)
                        if size >= next_note:
                            self.r.log(f"… {img.id}: {size // 2**20} MiB")
                            next_note += 256 * 2**20
        except (httpx.HTTPError, OSError) as e:
            part.unlink(missing_ok=True)
            raise EngineError(f"cannot download {img.url}: {e}") from e
        finally:
            if own:
                http.close()
        if h.hexdigest() != digest:
            part.unlink(missing_ok=True)
            raise EngineError(f"{img.id}: checksum mismatch for {img.url} ({algo} {h.hexdigest()[:16]}… instead of "
                              f"{digest[:16]}…); the download was deleted")
        part.chmod(0o644)
        part.replace(dest)
        self.r.log(f"✔ {img.id}: downloaded and verified ({size // 2**20} MiB, {algo})")

    def grow_disk(self, node: str, vmid: int, size_gb: int) -> None:
        """Give the first boot room for the upgrade; never shrinks a larger image."""
        disk = (self.c.get(f"/nodes/{node}/qemu/{vmid}/config") or {}).get("scsi0", "")
        m = re.search(r"size=(\d+(?:\.\d+)?)([KMGT])", disk)
        current = float(m.group(1)) * {"K": 2**-20, "M": 2**-10, "G": 1, "T": 1024}[m.group(2)] if m else 0
        if current >= size_gb:
            return
        self.r.log(f"… build VM {vmid}: growing scsi0 to {size_gb} GB for the first upgrade")
        self.c.wait_task(node, self.c.put(f"/nodes/{node}/qemu/{vmid}/resize", disk="scsi0", size=f"{size_gb}G"))

    def retire(self, img: Image, new_vmid: int) -> None:
        """Rename the template that carries the image's name to ``<name>-old``, so the new one can take the
        name and stays the one machines are cloned from even when the old one cannot be deleted. Never fatal."""
        name = template_name(img.id)
        for r in image_templates(self.rows(), img.id):
            if int(r["vmid"]) == new_vmid or r.get("type") != "qemu" or r.get("name") != name \
                    or MANAGED_TAG in tags_of(r.get("tags")):
                continue
            try:
                self.c.wait_task(str(r["node"]), self.c.post(f"/nodes/{r['node']}/qemu/{r['vmid']}/config",
                                                             name=f"{name}-old"))
            except ProxmoxError as e:
                log.warning("image %s: old template %s not renamed: %s", img.id, r["vmid"], e)
                self.r.log(f"! {img.id}: could not rename the old template {r['vmid']}: {e}")

    def prune(self, img: Image, keep_vmid: int) -> None:
        """Delete every other template of this image: the one of the build before, and what older
        versions of Proxer left (they kept several). Machines are full clones, so none depends on them;
        a template Proxmox refuses to delete (linked clones made by hand, a lock) stays and is tried
        again by the next build."""
        for r in image_templates(self.rows(), img.id):
            tags = tags_of(r.get("tags"))
            if int(r["vmid"]) == keep_vmid or r.get("type") != "qemu" or IMAGE_TAG not in tags \
                    or MANAGED_TAG in tags:
                continue
            self.r.log(f"… {img.id}: removing the old template {r['vmid']} ({r.get('name')})")
            try:
                self.c.wait_task(str(r["node"]), self.c.delete(f"/nodes/{r['node']}/qemu/{r['vmid']}", purge=1),
                                 timeout=600)
            except ProxmoxError as e:
                log.warning("image %s: old template %s not removed: %s", img.id, r["vmid"], e)
                self.r.log(f"! {img.id}: could not remove the old template {r['vmid']} ({r.get('name')}): {e}. "
                           f"New machines use {keep_vmid}; the next build tries again")
