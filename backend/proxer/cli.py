"""`proxer` command: serve the app, manage the login and API tokens, and drive the engine.

`plan`, `apply`, `deploy`, `configure`, `drift`, `dns check|apply`, `proxy check|apply`,
`nas check|apply`, `pbs check|apply`, `vm-backup`, `image build` and `cert issue|renew` talk to the running
service's API on this machine (https://127.0.0.1:$PROXER_PORT, or http without TLS), so they share its job queue
and log. They authenticate with $PROXER_TOKEN, or with a token kept in CONFIG_DIR/cli.token that is created on first
use.
"""
from __future__ import annotations

import argparse
import getpass
import os
import shlex
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="proxer", description="Proxer: VMs, images and modules for Proxmox, "
                                                            "from one web UI, API and git repository.")
    sub = ap.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the web UI and API (default)")
    serve.add_argument("--host", default=os.environ.get("PROXER_HOST", "0.0.0.0"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("PROXER_PORT", "8080")))
    pw = sub.add_parser("passwd", help="set the admin password (logs out all sessions)")
    pw.add_argument("--stdin", action="store_true", help="read the password from stdin")
    pw.add_argument("--user", default="admin", help="set this user's password instead (logs them out)")
    us = sub.add_parser("user", help="further logins with a role (admin, operator, viewer)")
    uss = us.add_subparsers(dest="user_cmd", required=True)
    ua = uss.add_parser("add", help="create a user; the password is read like for passwd")
    ua.add_argument("name")
    ua.add_argument("--role", choices=["admin", "operator", "viewer"], default="viewer")
    ua.add_argument("--stdin", action="store_true", help="read the password from stdin")
    uss.add_parser("list", help="list users and their roles")
    uss.add_parser("remove", help="delete a user").add_argument("name")
    sub.add_parser("version", help="print the version")
    sub.add_parser("doctor", help="check that Proxmox, the token, templates and tools are ready")
    bk = sub.add_parser("backup", help="archive the workspace (spec, secrets, job logs) and /etc/proxer")
    bk.add_argument("--dest", help="directory for the archive (default: $PROXER_BACKUP_DIR or /var/lib/proxer/backups)")
    bk.add_argument("--keep", type=int, default=14, help="keep this many archives (default 14, 0 = all)")
    bk.add_argument("--set-passphrase", action="store_true",
                    help="create the passphrase file that makes backups encrypted (a random passphrase, printed "
                         "once) instead of making a backup")
    bk.add_argument("--stdin", action="store_true", help="with --set-passphrase: read your own passphrase from stdin")
    bk.add_argument("--force", action="store_true", help="with --set-passphrase: replace an existing passphrase file")
    rs = sub.add_parser("restore", help="restore a `proxer backup` archive (stop the service first)")
    rs.add_argument("archive", help="a file, or a copy on the NAS: server:/share (the newest) or server:/share/FILE")
    rs.add_argument("--force", action="store_true", help="overwrite a non-empty workspace")
    rs.add_argument("--passphrase-file", help="file with the passphrase of an encrypted archive (default: "
                    "$PROXER_BACKUP_PASSPHRASE_FILE or /etc/proxer/backup.pass if it exists, else you are asked)")
    rs.add_argument("--backup-token", action="store_true",
                    help="take the Proxmox API token (and CA) from the archive although this machine has its own")
    tk = sub.add_parser("token", help="API tokens for scripts and AI agents")
    tks = tk.add_subparsers(dest="token_cmd", required=True)
    tc = tks.add_parser("create", help="create a token and print it once")
    tc.add_argument("name")
    tc.add_argument("--scope", choices=["read", "write", "admin", "secrets"], default="write",
                    help="read: only GET; write: everything but tokens and settings (default); admin: all; "
                         "secrets: only the secret store, in the environments that grant the token access")
    tc.add_argument("--expires-days", type=float, help="the token stops working after this many days")
    tc.add_argument("--deletes", choices=["ask", "alone"],
                    help="ask: what it deletes waits for a person's approval in the web UI (default, except for read); "
                         "alone: it deletes at once, for scripts that nobody watches")
    te = tks.add_parser("set", help="change whether the deletions of a token need a person's approval")
    te.add_argument("name")
    te.add_argument("--deletes", choices=["ask", "alone"], required=True)
    tks.add_parser("list", help="list tokens")
    tks.add_parser("revoke", help="revoke a token").add_argument("name")
    tr = sub.add_parser("trust", help="bind the Proxmox API token to an endpoint and pin its certificate")
    tr.add_argument("--endpoint", help="Proxmox API URL, e.g. https://192.168.1.5:8006/ (default: the current one)")
    tr.add_argument("--ca", help="PEM file to trust (e.g. a copy of /etc/pve/pve-root-ca.pem from the host)")
    tr.add_argument("-y", "--yes", action="store_true", help="do not ask to confirm the fingerprint")
    st = sub.add_parser("set", help="change one setting in proxer.yaml from the shell (validated and committed)")
    st.add_argument("key")
    st.add_argument("value", help="the new value (YAML: true, 15, a string)")
    sub.add_parser("plan", help="show what an apply would change")
    for name, text in (("apply", "create and change VMs and containers to match the spec"),
                       ("deploy", "apply, then configure the guests")):
        p = sub.add_parser(name, help=text)
        p.add_argument("vm", nargs="?", help="only this VM")
        p.add_argument("--allow-destroy", action="store_true", help="destroy VMs and containers removed from the spec")
        p.add_argument("--allow-replace", action="store_true",
                       help="recreate VMs whose image, storage or node changed (their disks are lost); "
                            "name the VM, or pass --replace-vmid for each one")
        p.add_argument("--replace-vmid", type=int, action="append", metavar="ID",
                       help="with --allow-replace: a VM ID from the plan that may be replaced (repeatable)")
    cf = sub.add_parser("configure", help="run the modules on the guests")
    cf.add_argument("vm", nargs="?")
    cf.add_argument("--check", action="store_true", help="only check, change nothing")
    sub.add_parser("drift", help="compare Proxmox and the guests with the spec")
    sc = sub.add_parser("services", help="ask the service checks of the modules now")
    sc.add_argument("vm", nargs="?", help="only this machine")
    apx = sub.add_parser("app", help="apps: app sets on machines")
    aps = apx.add_subparsers(dest="app_cmd", required=True)
    aps.add_parser("list", help="every app, its machine and whether it answers")
    aps.add_parser("install", help="set an app of the workspace up on its machine").add_argument("id")
    aps.add_parser("remove", help="take an app off its machine and out of the workspace; its data stays"
                   ).add_argument("id")
    im = sub.add_parser("image", help="OS images and templates")
    ims = im.add_subparsers(dest="image_cmd", required=True)
    ims.add_parser("build", help="build a template from an image").add_argument("id")
    dn = sub.add_parser("dns", help="DNS records on the DNS connections (Connections)")
    dns = dn.add_subparsers(dest="dns_cmd", required=True)
    dc = dns.add_parser("check", help="show missing, different and conflicting records; changes nothing")
    dc.add_argument("connection", nargs="?", help="only this connection (default: every enabled DNS connection)")
    da = dns.add_parser("apply", help="create and update the records; remove Proxer's own that are no longer wanted")
    da.add_argument("connection", nargs="?", help="only this connection (default: every enabled DNS connection)")
    da.add_argument("--keep", action="store_true", help="do not remove records that are no longer wanted")
    px = sub.add_parser("proxy", help="proxy hosts on the proxy connections (Connections: Nginx Proxy Manager)")
    pxs = px.add_subparsers(dest="proxy_cmd", required=True)
    pc = pxs.add_parser("check", help="show missing, different and conflicting proxy hosts; changes nothing")
    pc.add_argument("connection", nargs="?", help="only this connection (default: every enabled proxy connection)")
    pa = pxs.add_parser("apply", help="create and update proxy hosts, upload renewed certificates, remove "
                                      "Proxer's own hosts that are no longer wanted")
    pa.add_argument("connection", nargs="?", help="only this connection (default: every enabled proxy connection)")
    pa.add_argument("--keep", action="store_true", help="do not remove hosts and certificates that are no longer "
                                                        "wanted")
    na = sub.add_parser("nas", help="datasets, volumes and shares on the NAS connections (Connections: TrueNAS)")
    nas = na.add_subparsers(dest="nas_cmd", required=True)
    nc = nas.add_parser("check", help="show missing, different and conflicting datasets and shares; changes nothing")
    nc.add_argument("connection", nargs="?", help="only this connection (default: every enabled NAS connection)")
    np = nas.add_parser("apply", help="create and update datasets, volumes and shares, remove Proxer's own shares "
                                      "that are no longer wanted (their files stay)")
    np.add_argument("connection", nargs="?", help="only this connection (default: every enabled NAS connection)")
    np.add_argument("--keep", action="store_true", help="do not remove shares that are no longer wanted")
    vb = sub.add_parser("vm-backup", help="back up machines with Proxmox (page Backups)")
    vb.add_argument("vm", nargs="?", help="only this machine (default: every one)")
    vb.add_argument("--storage", help="storage in Proxmox (default: the one of the backup connection)")
    pb = sub.add_parser("pbs", help="retention and checks on the backup server (Connections: Proxmox Backup Server)")
    pbs = pb.add_subparsers(dest="pbs_cmd", required=True)
    for verb, what in (("check", "show what differs; changes nothing"), ("apply", "set what the connection wants")):
        pbs.add_parser(verb, help=what).add_argument("connection", nargs="?",
                                                     help="only this connection (default: every enabled one)")
    ce = sub.add_parser("cert", help="Let's Encrypt certificates (certificates/<id>.yaml)")
    ces = ce.add_subparsers(dest="cert_cmd", required=True)
    ci = ces.add_parser("issue", help="issue or renew one certificate now")
    ci.add_argument("id")
    ci.add_argument("--force", action="store_true", help="also when it is not due yet")
    cr = ces.add_parser("renew", help="renew every enabled certificate that is due (what the daily schedule does)")
    cr.add_argument("--force", action="store_true", help="renew all of them now (mind the CA's rate limits)")
    ces.add_parser("list", help="certificates with state and expiry")
    hb = sub.add_parser("hub", help="modules, images and app sets from the hub: list, install, update, remove")
    hbs = hb.add_subparsers(dest="hub_cmd", required=True)
    hl = hbs.add_parser("list", help="what the hub offers and what is installed")
    hl.add_argument("--installed", action="store_true", help="only what is in the workspace")
    hl.add_argument("--updates", action="store_true", help="only what has a newer version in the hub")
    hi = hbs.add_parser("install", help="install modules (with the modules they require), or a set")
    hi.add_argument("ids", nargs="*", metavar="id[@version]")
    hi.add_argument("--set", dest="set_id", metavar="ID", help="install the modules of a set that are missing")
    hi.add_argument("--app-set", dest="app_set", metavar="ID[@VERSION]", help="put an app set into the workspace")
    hi.add_argument("--images", action="store_true", help="with --set: also add the set's images")
    hu = hbs.add_parser("update", help="update installed modules and images (all with an update when none is named)")
    hu.add_argument("ids", nargs="*", metavar="id")
    hm = hu.add_mutually_exclusive_group()
    hm.add_argument("--keep", action="store_const", dest="mode", const="keep",
                    help="changed here: leave the files alone, only record the new version")
    hm.add_argument("--replace", action="store_const", dest="mode", const="replace",
                    help="changed here: take the new version and drop the local changes")
    hbs.add_parser("remove", help="remove a module from the workspace (refused while it is used)").add_argument("id")
    hbs.add_parser("refresh", help="fetch the hub indexes now")
    ah = sub.add_parser("acme-hook", help="called by Certbot during a certificate run; not for use by hand")
    ah.add_argument("action", choices=["auth", "cleanup"])
    args = ap.parse_args(argv)

    if args.cmd == "acme-hook":
        from .engine.certs import hook

        return hook(args.action, os.environ)
    if args.cmd == "cert" and args.cert_cmd == "list":
        return _cert_list()

    if args.cmd == "app" and args.app_cmd == "list":
        return _app_list()

    if args.cmd == "hub":
        return _hub(args)
    if args.cmd == "token":
        rc = _token(args.token_cmd, getattr(args, "name", None), getattr(args, "scope", "write"),
                    getattr(args, "expires_days", None), getattr(args, "deletes", None))
        if args.token_cmd == "set":
            return _recorded(rc, "account", "Changed API token", args.name, "its deletions need approval"
                             if args.deletes == "ask" else "it deletes without approval")
        if args.token_cmd == "create":
            return _recorded(rc, "account", "Created API token", args.name, f"scope {args.scope}")
        return _recorded(rc, "account", "Revoked API token", args.name) if args.token_cmd == "revoke" else rc
    if args.cmd == "set":
        return _recorded(_set(args.key, args.value), "settings", "Changed the setting", args.key)
    if args.cmd == "trust":
        return _recorded(_trust(args.endpoint, args.ca, args.yes), "settings", "Bound the Proxmox token to",
                         args.endpoint or "its endpoint")
    if args.cmd in ("plan", "apply", "deploy", "configure", "drift", "services", "image", "dns", "proxy", "nas", "pbs",
                    "vm-backup", "cert", "app"):
        return _job(args)

    if args.cmd == "version":
        print(__version__)
        return 0
    if args.cmd == "passwd":
        return _recorded(_passwd(args.stdin, args.user), "account", "Set the password of user", args.user)
    if args.cmd == "user":
        rc = _user(args)
        if args.user_cmd == "add":
            return _recorded(rc, "account", "Created user", args.name, f"role {args.role}")
        return _recorded(rc, "account", "Deleted user", args.name) if args.user_cmd == "remove" else rc
    if args.cmd == "doctor":
        return _doctor()
    if args.cmd == "backup":
        if args.set_passphrase:
            return _recorded(_set_backup_passphrase(args.stdin, args.force), "backup",
                             "Set the passphrase of Proxer's backups")
        return _backup(args.dest, args.keep)
    if args.cmd == "restore":
        return _recorded(_restore(args.archive, args.force, args.passphrase_file, args.backup_token), "backup",
                         "Restored Proxer from the backup", os.path.basename(args.archive))

    import uvicorn

    from . import logs, restart, webcert

    logs.setup()
    host = getattr(args, "host", os.environ.get("PROXER_HOST", "0.0.0.0"))
    port = getattr(args, "port", int(os.environ.get("PROXER_PORT", "8080")))
    cert, key = os.environ.get("PROXER_TLS_CERT"), os.environ.get("PROXER_TLS_KEY")
    if cert and key:
        webcert.settle(cert, key)  # first: it can bring back a file that is gone
    tls = bool(cert and key and os.path.exists(cert) and os.path.exists(key))
    redirect = os.environ.get("PROXER_HTTP_REDIRECT_PORT")
    if tls and redirect and redirect.isdigit() and int(redirect) != port:
        _http_redirect(host, int(redirect), port)
    return restart.serve(uvicorn.Config(
        "proxer.main:app", host=host, port=port, proxy_headers=True,
        forwarded_allow_ips=os.environ.get("PROXER_FORWARDED_ALLOW_IPS", "127.0.0.1"),
        ssl_certfile=cert if tls else None, ssl_keyfile=key if tls else None,
        log_config=None, access_log=False))  # logs.setup() owns logging; main.py logs the requests


def _recorded(rc: int, area: str, what: str, target: str = "", detail: str = "") -> int:
    """A line in the audit log for a command that worked on the files itself; the others go through the API."""
    from .auditlog import FILE_NAME, AuditLog
    from .config import WORKSPACE

    path = WORKSPACE / ".proxer" / FILE_NAME
    try:
        there = path.parent.is_dir()  # not yet while Proxer is being installed
    except OSError:  # no access: the command itself went through
        there = False
    if rc == 0 and there:
        AuditLog(path).write(what, area, target, actor="cli", via="cli", detail=detail)
    return rc


def _http_redirect(host: str, port: int, https_port: int) -> None:
    """Plain HTTP on the old port only answers with a redirect to HTTPS (so old bookmarks keep working)."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Redirect(BaseHTTPRequestHandler):
        def _go(self) -> None:
            name = (self.headers.get("Host") or "localhost").rsplit(":", 1)[0].strip("[]")
            if not all(c.isalnum() or c in ".-:" for c in name):
                name = "localhost"
            self.send_response(308)
            path = self.path if self.path.startswith("/") else "/"
            self.send_header("Location", f"https://{name}:{https_port}{path}")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _go

        def log_message(self, *a: object) -> None:
            pass

    try:
        srv = ThreadingHTTPServer((host, port), Redirect)
    except OSError as e:
        print(f"HTTP redirect on port {port} not started: {e}", file=sys.stderr)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()


def _trust(endpoint: str | None, ca_path: str | None, yes: bool) -> int:
    """Bind the token to an endpoint and store the certificate to verify it with.

    Without --ca: read the certificate the endpoint presents (no token is sent), show its SHA-256
    fingerprint to compare with the Proxmox UI (Node > System > Certificates), pin it, then fetch the
    cluster CA over the now verified connection so a renewed node certificate keeps working.
    """
    import hashlib
    import ssl
    from pathlib import Path
    from urllib.parse import urlparse

    from .config import SECRETS_ENV, WORKSPACE
    from .proxmox import ProxmoxClient, ProxmoxError, StatusService, tls_context
    from .store import Store

    store = Store(WORKSPACE)
    settings = store.load_settings()
    url = (endpoint or settings.proxmox_endpoint).strip()
    if not url.endswith("/"):
        url += "/"
    u = urlparse(url)
    if u.scheme != "https" or not u.hostname:
        print("The endpoint must be an https:// URL.", file=sys.stderr)
        return 1
    status = StatusService(SECRETS_ENV)
    if ca_path:
        pem = Path(ca_path).read_text()
    else:
        try:
            pem = ssl.get_server_certificate((u.hostname, u.port or 8006), timeout=10)
        except OSError as e:
            print(f"Cannot reach {u.hostname}:{u.port or 8006}: {e}", file=sys.stderr)
            return 1
        fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()
        pretty = ":".join(fp[i:i + 2] for i in range(0, 64, 2))
        print(f"Certificate of {u.hostname}:{u.port or 8006}\n  SHA-256 {pretty}")
        print("Compare it with Proxmox: Datacenter > <node> > System > Certificates (pve-ssl.pem).")
        if not yes and input("Trust this certificate? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Nothing changed.")
            return 1
    import tempfile

    with tempfile.NamedTemporaryFile("w", suffix=".pem") as f:
        f.write(pem)
        f.flush()
        try:
            ctx = tls_context(f.name)
        except ssl.SSLError as e:
            print(f"Not a usable certificate: {e}", file=sys.stderr)
            return 1
        token = status.token()
        if token and not ca_path:
            c = ProxmoxClient(url, token, verify=ctx, timeout=10)
            try:
                c.version()
                node = settings.default_node
                for cert in c.get(f"/nodes/{node}/certificates/info") or []:
                    if cert.get("filename") == "pve-root-ca.pem" and cert.get("pem"):
                        pem = str(cert["pem"])
                        print("Pinned the cluster CA (pve-root-ca.pem): renewed node certificates stay trusted.")
            except ProxmoxError as e:
                print(f"! Verified connection failed ({e}); pinning only the node certificate.", file=sys.stderr)
            finally:
                c.close()
    status.pin(endpoint=url, ca_pem=pem)
    _chown_like(SECRETS_ENV.with_name("pve-ca.pem"), SECRETS_ENV)
    _chown_like(SECRETS_ENV, SECRETS_ENV.parent)
    if settings.proxmox_endpoint != url or settings.proxmox_insecure:
        settings.proxmox_endpoint, settings.proxmox_insecure = url, False
        store.save_settings(settings)
    print(f"The API token is bound to {url} and its certificate is verified. Restart: systemctl restart proxer")
    return 0


def _set(key: str, value: str) -> int:
    """Settings that the API keeps read-only (storage_mount) or that the host installer sets."""
    import yaml
    from pydantic import ValidationError

    from .config import WORKSPACE
    from .models import GONE_SETTINGS, Settings, gone_fields
    from .store import Store

    store = Store(WORKSPACE)
    data = store.load_settings().model_dump()
    if key not in data:
        print(f"Unknown setting {key}. Known: {', '.join(sorted(data))}", file=sys.stderr)
        return 1
    data[key] = yaml.safe_load(value) if value != "" else None
    if found := gone_fields(data, GONE_SETTINGS):
        print("; ".join(found), file=sys.stderr)
        return 1
    try:
        s = Settings(**data)
    except ValidationError as e:
        print(e, file=sys.stderr)
        return 1
    if s.default_image and s.default_image not in s.templates and not store.get_image(s.default_image):
        print(f"default_image: unknown image '{s.default_image}' (an image id from images/ or a static template)",
              file=sys.stderr)
        return 1
    store.save_settings(s)
    print(f"{key}: {getattr(s, key)!r}")
    return 0


def _chown_like(path, ref) -> None:
    """Running as root: keep the files readable for the service user."""
    try:
        if os.geteuid() == 0 and path.exists():
            st = ref.stat()
            os.chown(path, st.st_uid, st.st_gid)
    except OSError:
        pass


def _token(cmd: str, name: str | None, scope: str = "write", expires_days: float | None = None,
           deletes: str | None = None) -> int:
    from .auth import TokenStore
    from .config import TOKENS_FILE

    store = TokenStore(TOKENS_FILE)
    if cmd == "create":
        try:
            asks = deletes == "ask" or (deletes is None and scope != "read")
            token = store.create(name or "", scope, expires_days, asks)
        except (ValueError, OSError) as e:
            print(e, file=sys.stderr)
            return 1
        print(token)
        print(f"Use it as 'Authorization: Bearer {token[:8]}…'. It is not shown again.", file=sys.stderr)
        if asks:
            print("What it deletes waits for a person's approval in the web UI. A script that nobody watches: "
                  f"proxer token set {name} --deletes alone", file=sys.stderr)
        return 0
    if cmd == "set":
        if not store.set_approve_deletes(name or "", deletes == "ask"):
            print(f"No token named {name}.", file=sys.stderr)
            return 1
        print(f"{name}: " + ("deletions wait for a person's approval." if deletes == "ask" else "deletes at once."))
        return 0
    if cmd == "list":
        import time

        for t in store.list():
            used = time.strftime("%Y-%m-%d %H:%M", time.localtime(t["last_used"])) if t["last_used"] else "never"
            exp = time.strftime("%Y-%m-%d", time.localtime(t["expires"])) if t.get("expires") else "never"
            asks = "  deletions need approval" if t["approve_deletes"] else ""
            print(f"{t['name']:<24} {t['scope']:<6} expires {exp:<10} last used {used}{asks}")
        return 0
    if store.revoke(name or ""):
        print(f"Revoked {name}.")
        return 0
    print(f"No token named {name}.", file=sys.stderr)
    return 1


def _cli_token() -> str | None:
    if os.environ.get("PROXER_TOKEN"):
        return os.environ["PROXER_TOKEN"]
    from .auth import TokenStore
    from .config import CONFIG_DIR, TOKENS_FILE

    f = CONFIG_DIR / "cli.token"
    try:
        if f.exists():
            return f.read_text().strip()
        store = TokenStore(TOKENS_FILE)
        store.revoke("cli")
        token = store.create("cli")
        from .auth import _write_private

        _write_private(f, token + "\n")
        return token
    except OSError:
        return None


def _local_url() -> str:
    port = os.environ.get("PROXER_PORT", "8080")
    return f"https://127.0.0.1:{port}" if _tls_cert() else f"http://127.0.0.1:{port}"


def _tls_cert() -> str | None:
    cert = os.environ.get("PROXER_TLS_CERT")
    return cert if cert and os.path.exists(cert) and os.environ.get("PROXER_TLS_KEY") else None


def _http_client(url: str, token: str):  # tests replace this
    import httpx

    # The local service's own certificate, whatever names it has.
    verify: object = True
    if url.startswith("https://127.0.0.1") and _tls_cert():
        from .webcert import local_trust

        verify = local_trust(_tls_cert())  # type: ignore[arg-type]
    return httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=30,
                        verify=verify)  # type: ignore[arg-type]


def _app_list() -> int:
    import httpx

    url, token = os.environ.get("PROXER_URL", _local_url()), _cli_token()
    if not token:
        print("No API token: set PROXER_TOKEN or run as the proxer user.", file=sys.stderr)
        return 1
    try:
        with _http_client(url, token) as c:
            r = c.get("/api/apps")
    except httpx.HTTPError as e:
        print(f"Cannot reach Proxer at {url}: {e}", file=sys.stderr)
        return 1
    if r.status_code != 200:
        print(f"{r.status_code}: {r.json().get('detail', r.text)}", file=sys.stderr)
        return 1
    data = r.json()
    for a in data["apps"]:
        spec = a["app"]
        note = a["problem"] or (f"update to {a['update']}" if a["update"] else "")
        print(f"{spec['id']:<20} {spec['set'] + ' ' + spec['version']:<28} {spec['machine']:<20} "
              f"{a['status']:<8} {note}".rstrip())
    for file, why in data["broken"].items():
        print(f"! {file}: {why}")
    if not data["apps"]:
        print("No apps yet.")
    return 0


def _job(args: argparse.Namespace) -> int:
    import time

    import httpx

    url = os.environ.get("PROXER_URL", _local_url())
    token = _cli_token()
    if not token:
        print("No API token: set PROXER_TOKEN or run as the proxer user.", file=sys.stderr)
        return 1
    cmd = args.cmd
    body: dict = {"action": cmd, "target": getattr(args, "vm", None), "options": {}}
    if cmd in ("apply", "deploy"):
        body["options"] = {"allow_destroy": args.allow_destroy, "allow_replace": args.allow_replace}
        if args.replace_vmid:  # bound to the VM IDs; the web UI also binds the plan's values
            body["options"]["replace_vms"] = [{"vmid": i} for i in args.replace_vmid]
    elif cmd == "configure" and args.check:
        body["action"] = "check"
    elif cmd == "services":
        body["action"] = "service-check"
    elif cmd == "image":
        body.update(action="image-build", target=args.id)
    elif cmd == "dns":
        body.update(action=f"dns-{args.dns_cmd}", target=args.connection)
        if args.dns_cmd == "apply" and args.keep:
            body["options"] = {"delete": False}
    elif cmd == "proxy":
        body.update(action=f"proxy-{args.proxy_cmd}", target=args.connection)
        if args.proxy_cmd == "apply" and args.keep:
            body["options"] = {"delete": False}
    elif cmd == "nas":
        body.update(action=f"nas-{args.nas_cmd}", target=args.connection)
        if args.nas_cmd == "apply" and args.keep:
            body["options"] = {"delete": False}
    elif cmd == "pbs":
        body.update(action=f"pbs-{args.pbs_cmd}", target=args.connection)
    elif cmd == "vm-backup":
        body.update(target=args.vm, options={"storage": args.storage} if args.storage else {})
    elif cmd == "app":
        body.update(action=f"app-{args.app_cmd}", target=args.id)
    elif cmd == "cert":
        body.update(action="certificate", target=getattr(args, "id", None), options={"force": args.force})
    try:
        with _http_client(url, token) as c:
            r = c.post("/api/jobs", json=body)
            if r.status_code != 200:
                print(f"{r.status_code}: {r.json().get('detail', r.text)}", file=sys.stderr)
                return 1
            job_id, shown = r.json()["id"], 0
            while True:
                j = c.get(f"/api/jobs/{job_id}").json()
                for line in j["log"][shown:]:
                    print(line)
                shown = len(j["log"])
                if j["status"] in ("succeeded", "failed", "cancelled"):
                    return 0 if j["status"] == "succeeded" else 1
                time.sleep(0.5)
    except httpx.HTTPError as e:
        print(f"cannot reach Proxer at {url}: {e} (is the service running?)", file=sys.stderr)
        return 1


def _hub(args: argparse.Namespace) -> int:
    """``proxer hub ...``: each action is the REST call of the running service (so it is one commit by
    the CLI's token, exactly as from the UI)."""
    import httpx

    url = os.environ.get("PROXER_URL", _local_url())
    token = _cli_token()
    if not token:
        print("No API token: set PROXER_TOKEN or run as the proxer user.", file=sys.stderr)
        return 1
    failed = False

    def call(c, method: str, path: str, body: dict | None = None) -> dict | None:
        nonlocal failed
        r = c.request(method, path, json=body) if body is not None else c.request(method, path)
        if r.status_code == 200:
            return r.json()
        failed = True
        try:
            data = r.json()
        except ValueError:
            data = {}
        print(f"{r.status_code}: {data.get('detail', r.text[:300])}", file=sys.stderr)
        return None

    try:
        with _http_client(url, token) as c:
            cmd = args.hub_cmd
            if cmd in ("list", "refresh"):
                cat = call(c, "POST", "/api/hub/refresh") if cmd == "refresh" else call(c, "GET", "/api/hub")
                if cat is None:
                    return 1
                for src in cat["sources"]:
                    note = "bundled snapshot" if src["bundled"] else "cached" if src["fetched_at"] else "no index"
                    print(f"# {src['url']} ({note}{'' if src['ok'] else ', last fetch failed: ' + src['error']})")
                if cmd == "refresh":
                    print(f"{len(cat['modules'])} modules, {len(cat['images'])} images, {len(cat['sets'])} sets, "
                          f"{cat['updates']} updates")
                    return 0
                for kind in ("modules", "images"):
                    for it in cat[kind]:
                        inst = it["installed"]
                        if (args.installed and not inst) or (args.updates and not it["update"]):
                            continue
                        latest = it["latest"] if kind == "modules" else it["version"]
                        state = f"{inst['state']} {inst['version'] or ''}".strip() if inst else "-"
                        hint = f"update {it['update']}" if it["update"] else "" if it["compatible"] \
                            else f"needs Proxer {it['min_proxer']}"
                        print(f"{kind[:-1]:<7} {it['id']:<24} {latest:<8} {state:<16} {hint}".rstrip())
                for it in cat["app_sets"]:
                    if (args.installed and not it["installed"]) or (args.updates and not it["update"]):
                        continue
                    state = ", ".join(f"{i['state']} {i['version']}" for i in it["installed"]) or "-"
                    hint = f"new version {it['update']}" if it["update"] else "" if it["compatible"] \
                        else f"needs Proxer {it['min_proxer']}"
                    print(f"app set {it['id']:<24} {it['latest']:<8} {state:<16} {hint}".rstrip())
                return 0
            if cmd == "install":
                if not args.ids and not args.set_id and not args.app_set:
                    print("Name a module (id or id@version), a set (--set ID) or an app set (--app-set ID).",
                          file=sys.stderr)
                    return 1
                if args.app_set:
                    sid, _, version = args.app_set.partition("@")
                    res = call(c, "POST", f"/api/hub/app-sets/{sid}/install", {"version": version or None})
                    if res:
                        print(f"app set {sid} {res['version']} is in the workspace")
                if args.set_id:
                    res = call(c, "POST", f"/api/hub/sets/{args.set_id}/install", {"images": args.images})
                    if res:
                        print("installed: " + (", ".join(f"{i['id']} {i['version']}" for i in res["installed"])
                                               or "nothing (all there already)")
                              + (f"; images: {', '.join(res['images'])}" if res["images"] else ""))
                for spec in args.ids:
                    mid, _, version = spec.partition("@")
                    res = call(c, "POST", f"/api/hub/modules/{mid}/install", {"version": version or None})
                    if res:
                        print("installed: " + ", ".join(f"{i['id']} {i['version']}" for i in res["installed"]))
            elif cmd == "update":
                todo = [("modules", i) for i in args.ids]
                if not args.ids:
                    ups = call(c, "GET", "/api/hub/updates")
                    if ups is None:
                        return 1
                    todo = [(k, it["id"]) for k in ("modules", "images") for it in ups[k]]
                    if not todo:
                        print("Everything is up to date.")
                for kind, item in todo:
                    body = {"mode": args.mode} if args.mode else {}
                    r = c.post(f"/api/hub/{kind}/{item}/update", json=body)
                    if r.status_code == 404 and args.ids:  # not a module: an image of that id
                        r = c.post(f"/api/hub/images/{item}/update", json=body)
                    if r.status_code == 200:
                        res = r.json()
                        print(f"{item}: now at {res['version']} ({res['state']})")
                    else:
                        failed = True
                        print(f"{item}: {r.status_code}: {r.json().get('detail', r.text[:300])}", file=sys.stderr)
            elif cmd == "remove":
                res = call(c, "DELETE", f"/api/hub/modules/{args.id}")
                if res:
                    print(f"removed: {res['removed']}")
                    for w in res["warnings"]:
                        print(f"warning: {w}", file=sys.stderr)
    except httpx.HTTPError as e:
        print(f"cannot reach Proxer at {url}: {e} (is the service running?)", file=sys.stderr)
        return 1
    return 1 if failed else 0


def _read_password(from_stdin: bool, prompt: str) -> str | None:
    if from_stdin:
        return sys.stdin.readline().rstrip("\n")
    password = getpass.getpass(prompt)
    if getpass.getpass("Repeat: ") != password:
        print("Passwords do not match.", file=sys.stderr)
        return None
    return password


def _passwd(from_stdin: bool, user: str = "admin") -> int:
    from .auth import Auth
    from .config import PASSWORD_FILE, SESSION_KEY_FILE

    password = _read_password(from_stdin, f"New password for {user}: ")
    if password is None:
        return 1
    try:
        Auth(PASSWORD_FILE, SESSION_KEY_FILE).set_password(password, user)
    except KeyError:
        print(f"No user named {user}.", file=sys.stderr)
        return 1
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Admin password saved to {PASSWORD_FILE}." if user == "admin" else f"Password of {user} changed.")
    return 0


def _user(args: argparse.Namespace) -> int:
    from .auth import Auth
    from .config import PASSWORD_FILE, SESSION_KEY_FILE

    auth = Auth(PASSWORD_FILE, SESSION_KEY_FILE)
    try:
        if args.user_cmd == "list":
            for u in auth.users():
                print(f"{u['name']:<20} {u['role']:<9} {'disabled' if u['disabled'] else ''}")
            return 0
        if args.user_cmd == "remove":
            if not auth.delete_user(args.name):
                print(f"No user named {args.name}.", file=sys.stderr)
                return 1
            print(f"Removed {args.name}.")
            return 0
        password = _read_password(args.stdin, f"Password for {args.name}: ")
        if password is None:
            return 1
        auth.create_user(args.name, password, args.role)
        print(f"Created {args.name} ({args.role}).")
        return 0
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1


def _cert_list() -> int:
    import time

    from .config import WORKSPACE
    from .engine.certs import status
    from .store import Store

    store = Store(WORKSPACE)
    state = store.load_certificate_state()
    for cert in store.list_certificates():
        s = status(cert, state.get(cert.id) or {})
        until = time.strftime("%Y-%m-%d", time.gmtime(s["not_after"])) if s["not_after"] else "-"
        print(f"{cert.id:<24} {s['state']:<9} until {until:<10} {', '.join(cert.domains)}"
              + (f"\n{'':<24} last error: {s['error'][:200]}" if s["state"] == "failed" else ""))
    for name, why in store.broken_certificates().items():
        print(f"{name}: does not load: {why}", file=sys.stderr)
    return 0


def _doctor() -> int:
    from .auth import Auth
    from .config import (
        AUTH_DISABLED,
        BACKUP_PASSPHRASE_FILE,
        PASSWORD_FILE,
        SECRETS_ENV,
        SESSION_KEY_FILE,
        SSH_KEY,
        VAULT_KEY_FILE,
        WORKSPACE,
    )
    from .doctor import run_checks
    from .models import Settings
    from .proxmox import StatusService
    from .store import Store
    from .vault import Vault

    store = Store(WORKSPACE)
    settings = store.load_settings() if (WORKSPACE / "proxer.yaml").exists() else Settings()
    password_set = AUTH_DISABLED or Auth(PASSWORD_FILE, SESSION_KEY_FILE).configured
    checks = run_checks(settings, StatusService(SECRETS_ENV), SSH_KEY, password_set, WORKSPACE,
                        vault=Vault(WORKSPACE / ".proxer" / "vault.enc", VAULT_KEY_FILE),
                        backup_passphrase=BACKUP_PASSPHRASE_FILE,
                        store=store if (WORKSPACE / "certificates").is_dir() else None)
    failed = 0
    for c in checks:
        mark = "✔" if c.ok else ("!" if c.warn_only else "✘")
        print(f" {mark} {c.label}" + (f": {c.detail}" if c.detail else ""))
        if not c.ok and c.hint:
            print(f"     {c.hint}")
        failed += 0 if c.ok or c.warn_only else 1
    print("\nReady to roll out." if not failed else f"\n{failed} check(s) failed.")
    return 1 if failed else 0


def _backup(dest: str | None, keep: int) -> int:
    from pathlib import Path

    from .backup import ENC_SUFFIX, create_backup
    from .config import BACKUP_PASSPHRASE_FILE, CONFIG_DIR, VAULT_KEY_FILE, WORKSPACE
    from .nasbackup import CopyError, back_up

    copy = None
    try:
        if dest:  # an extra backup in a place of its own: no copy
            out = create_backup(WORKSPACE, CONFIG_DIR, Path(dest), keep, vault_key=VAULT_KEY_FILE,
                                passphrase_file=BACKUP_PASSPHRASE_FILE)
        else:
            out, copy = back_up(WORKSPACE, CONFIG_DIR, keep, vault_key=VAULT_KEY_FILE,
                                passphrase_file=BACKUP_PASSPHRASE_FILE)
    except CopyError as e:
        print(e.archive)
        print(e, file=sys.stderr)
        if not sys.stderr.isatty():
            _tell_backup_failed(e)
        return 1
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        if not sys.stderr.isatty():  # the nightly timer: nobody is there to read it
            _tell_backup_failed(e)
        return 1
    print(out)
    if copy:
        print(f"Copied to {copy['target']}" + (f": {copy['error']}" if copy["error"] else f" ({copy['copies']} there)"),
              file=sys.stderr)
    if out.name.endswith(ENC_SUFFIX):
        print(f"Encrypted with the passphrase in {BACKUP_PASSPHRASE_FILE}. That file is not in the archive: "
              "without the passphrase the archive cannot be restored.", file=sys.stderr)
    else:
        print("The archive is NOT encrypted and holds the secret store and its key: keep it as private as a "
              "password file, or run `proxer backup --set-passphrase` to encrypt backups.", file=sys.stderr)
    return 0


def _tell_backup_failed(e: Exception) -> None:
    """The channels that subscribed to ``backup_failed``. The service is not asked: it may be down too."""
    from .config import VAULT_KEY_FILE, WORKSPACE
    from .nasbackup import CopyError
    from .notifications import Message, Notifier
    from .store import Store
    from .vault import Vault

    try:
        notifier = Notifier(Store(WORKSPACE), Vault(WORKSPACE / ".proxer" / "vault.enc", VAULT_KEY_FILE))
        reason = str(e) if isinstance(e, CopyError) else \
            (e.strerror if isinstance(e, OSError) else None) or type(e).__name__
        msg = Message("Backup failed: Proxer itself", [f"Reason: {reason}", "Details: journalctl -u proxer-backup"],
                      "settings", data={"backup": "proxer", "reason": reason})
        if told := notifier.emit("backup_failed", msg):
            notifier.flush(60)
            for name in told:
                if error := (notifier.last.get(name) or {}).get("error"):
                    print(f"notification to {name} failed: {error}", file=sys.stderr)
    except Exception as err:  # noqa: BLE001 - the failed backup is what counts
        print(f"no notification sent: {type(err).__name__}", file=sys.stderr)


def _set_backup_passphrase(from_stdin: bool, force: bool) -> int:
    """Create the passphrase file. A generated passphrase goes to stdout, alone and exactly once;
    everything else goes to stderr. It is never logged."""
    from .backup import set_passphrase
    from .config import BACKUP_PASSPHRASE_FILE

    given = None
    if from_stdin:
        given = sys.stdin.readline().rstrip("\r\n")
    try:
        passphrase = set_passphrase(BACKUP_PASSPHRASE_FILE, given, force)
    except (FileExistsError, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    if given is None:
        print("Backup passphrase (shown only this once):", file=sys.stderr)
        print(passphrase)
    print(f"Backups are encrypted from now on ({BACKUP_PASSPHRASE_FILE}, mode 600). Store the passphrase "
          "somewhere else, e.g. in a password manager: the file is not part of a backup, and without the "
          "passphrase an encrypted backup cannot be restored." + (
              " Archives made with the previous passphrase still need the previous one." if force else ""),
          file=sys.stderr)
    return 0


def _restore_passphrase(archive: str, passphrase_file: str | None) -> tuple[str | None, str]:
    """(passphrase, where it came from) for an encrypted archive: --passphrase-file, the configured
    passphrase file, or typed in."""
    from pathlib import Path

    from .backup import read_passphrase
    from .config import BACKUP_PASSPHRASE_FILE

    if passphrase_file:
        return read_passphrase(Path(passphrase_file)), passphrase_file
    if BACKUP_PASSPHRASE_FILE.exists():
        return read_passphrase(BACKUP_PASSPHRASE_FILE), str(BACKUP_PASSPHRASE_FILE)
    if sys.stdin.isatty():
        return getpass.getpass(f"Passphrase of {archive}: "), "prompt"
    return None, ""


def _unreadable(e: PermissionError, given: list[str | None]) -> str:
    """The message for a file the restore may not read: the `proxer` command runs as the service user,
    which cannot see a file that root copied to /root."""
    if e.filename is None or str(e.filename) not in [g for g in given if g]:
        return str(e)
    import pwd

    from .config import WORKSPACE

    try:
        user = pwd.getpwuid(os.geteuid()).pw_name
    except KeyError:
        user = str(os.geteuid())
    return (f"{e.filename} cannot be read by the user '{user}', which this command runs as. Copy it to a place "
            f"that user can read, e.g.: install -o {user} -g {user} -m 600 {shlex.quote(str(e.filename))} "
            f"{WORKSPACE.parent}/")


def _restore(archive: str, force: bool, passphrase_file: str | None = None, backup_token: bool = False) -> int:
    from .backup import is_encrypted
    from .config import WORKSPACE
    from .nasbackup import fetch, is_source

    if not is_source(archive):
        return _restore_file(archive, force, passphrase_file, backup_token)
    try:
        WORKSPACE.parent.mkdir(parents=True, exist_ok=True)
        fetched = fetch(archive, WORKSPACE.parent)
    except (OSError, ValueError) as e:
        print(e, file=sys.stderr)
        return 1
    try:
        if not is_encrypted(fetched):  # only the passphrase proves that it is from Proxer
            print(f"{archive} is not an encrypted backup. From a share only encrypted ones are restored; copy the file "
                  "here yourself if you know where it is from.", file=sys.stderr)
            return 1
        print(f"Fetched {fetched.name.split('-', 2)[-1]} from {archive}", file=sys.stderr)
        return _restore_file(str(fetched), force, passphrase_file, backup_token)
    finally:
        fetched.unlink(missing_ok=True)


def _restore_file(archive: str, force: bool, passphrase_file: str | None, backup_token: bool) -> int:
    from pathlib import Path

    from .backup import PassphraseRequired, WrongPassphrase, is_encrypted, restore_backup
    from .config import BACKUP_PASSPHRASE_FILE, CONFIG_DIR, VAULT_KEY_FILE, WORKSPACE

    try:
        encrypted = is_encrypted(Path(archive))
        passphrase, source = _restore_passphrase(archive, passphrase_file) if encrypted else (None, "")
        try:
            kept_token = restore_backup(Path(archive), WORKSPACE, CONFIG_DIR, force, passphrase, backup_token)
        except WrongPassphrase as e:
            # the passphrase file of this machine may be newer than the archive: ask once
            if source != str(BACKUP_PASSPHRASE_FILE) or passphrase_file:
                raise
            if not sys.stdin.isatty():
                raise WrongPassphrase(f"{e}. Tried the one of this machine ({source}); pass the archive's with "
                                      "--passphrase-file FILE, or run this in a terminal to type it") from None
            print(f"The passphrase in {BACKUP_PASSPHRASE_FILE} does not open this archive.", file=sys.stderr)
            passphrase = getpass.getpass(f"Passphrase of {archive}: ")
            kept_token = restore_backup(Path(archive), WORKSPACE, CONFIG_DIR, force, passphrase, backup_token)
    except PassphraseRequired as e:
        print(f"{e}. Pass --passphrase-file FILE, or run this in a terminal to type it.", file=sys.stderr)
        return 1
    except PermissionError as e:
        print(_unreadable(e, [archive, passphrase_file]), file=sys.stderr)
        return 1
    except (FileExistsError, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    from .vault import Vault

    problem = Vault(WORKSPACE / ".proxer" / "vault.enc", CONFIG_DIR / "vault.key").check()
    if problem:
        print(f"Warning: the secret store does not open: {problem}", file=sys.stderr)
    elif Vault(WORKSPACE / ".proxer" / "vault.enc", VAULT_KEY_FILE).check():
        print(f"Warning: this machine reads the key of the secret store from {VAULT_KEY_FILE} (PROXER_VAULT_KEY_FILE), "
              f"and that one does not open the restored store. The right key is {CONFIG_DIR / 'vault.key'}: copy it "
              "there before you start Proxer.", file=sys.stderr)
    print(f"Restored {archive} into {WORKSPACE} and {CONFIG_DIR}. Start Proxer again: systemctl start proxer")
    if kept_token:
        print(f"Kept this machine's Proxmox API token in {CONFIG_DIR / 'secrets.env'}: the one in the archive differs, "
              "and the installer removes the old token when it makes a new one (--backup-token takes the archive's).",
              file=sys.stderr)
    if encrypted and not BACKUP_PASSPHRASE_FILE.exists():
        print(f"This machine has no {BACKUP_PASSPHRASE_FILE} (it is never part of a backup): new backups are "
              "unencrypted until you run `proxer backup --set-passphrase --stdin` with your passphrase.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
