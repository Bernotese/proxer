"""`proxer` command: serve the app, manage the login and API tokens, and drive the engine.

`plan`, `apply`, `deploy`, `configure`, `drift` and `image build` talk to the running
service's API on this machine (http://127.0.0.1:$PROXER_PORT), so they share its job queue
and log. They authenticate with $PROXER_TOKEN, or with a token kept in CONFIG_DIR/cli.token
that is created on first use.
"""
from __future__ import annotations

import argparse
import getpass
import os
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
    sub.add_parser("version", help="print the version")
    sub.add_parser("doctor", help="check that Proxmox, the token, templates and tools are ready")
    bk = sub.add_parser("backup", help="archive the workspace (spec, secrets, job logs) and /etc/proxer")
    bk.add_argument("--dest", help="directory for the archive (default: $PROXER_BACKUP_DIR or /var/lib/proxer/backups)")
    bk.add_argument("--keep", type=int, default=14, help="keep this many archives (default 14, 0 = all)")
    rs = sub.add_parser("restore", help="restore a `proxer backup` archive (stop the service first)")
    rs.add_argument("archive")
    rs.add_argument("--force", action="store_true", help="overwrite a non-empty workspace")
    tk = sub.add_parser("token", help="API tokens for scripts and AI agents")
    tks = tk.add_subparsers(dest="token_cmd", required=True)
    tks.add_parser("create", help="create a token and print it once").add_argument("name")
    tks.add_parser("list", help="list tokens")
    tks.add_parser("revoke", help="revoke a token").add_argument("name")
    sub.add_parser("plan", help="show what an apply would change")
    for name, text in (("apply", "create and change VMs to match the spec"),
                       ("deploy", "apply, then configure the guests")):
        p = sub.add_parser(name, help=text)
        p.add_argument("vm", nargs="?", help="only this VM")
        p.add_argument("--allow-destroy", action="store_true", help="destroy VMs removed from the spec")
        p.add_argument("--allow-replace", action="store_true", help="recreate VMs that must move")
    cf = sub.add_parser("configure", help="run the modules on the guests")
    cf.add_argument("vm", nargs="?")
    cf.add_argument("--check", action="store_true", help="only check, change nothing")
    sub.add_parser("drift", help="compare Proxmox and the guests with the spec")
    im = sub.add_parser("image", help="OS images and templates")
    ims = im.add_subparsers(dest="image_cmd", required=True)
    ims.add_parser("build", help="build a template from an image").add_argument("id")
    args = ap.parse_args(argv)

    if args.cmd == "token":
        return _token(args.token_cmd, getattr(args, "name", None))
    if args.cmd in ("plan", "apply", "deploy", "configure", "drift", "image"):
        return _job(args)

    if args.cmd == "version":
        print(__version__)
        return 0
    if args.cmd == "passwd":
        return _passwd(args.stdin)
    if args.cmd == "doctor":
        return _doctor()
    if args.cmd == "backup":
        return _backup(args.dest, args.keep)
    if args.cmd == "restore":
        return _restore(args.archive, args.force)

    import uvicorn

    host = getattr(args, "host", os.environ.get("PROXER_HOST", "0.0.0.0"))
    port = getattr(args, "port", int(os.environ.get("PROXER_PORT", "8080")))
    uvicorn.run("proxer.main:app", host=host, port=port, proxy_headers=True)
    return 0


def _token(cmd: str, name: str | None) -> int:
    from .auth import TokenStore
    from .config import TOKENS_FILE

    store = TokenStore(TOKENS_FILE)
    if cmd == "create":
        try:
            token = store.create(name or "")
        except (ValueError, OSError) as e:
            print(e, file=sys.stderr)
            return 1
        print(token)
        print(f"Use it as 'Authorization: Bearer {token[:8]}…'. It is not shown again.", file=sys.stderr)
        return 0
    if cmd == "list":
        import time

        for t in store.list():
            used = time.strftime("%Y-%m-%d %H:%M", time.localtime(t["last_used"])) if t["last_used"] else "never"
            print(f"{t['name']:<24} last used {used}")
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


def _http_client(url: str, token: str):  # tests replace this
    import httpx

    return httpx.Client(base_url=url, headers={"Authorization": f"Bearer {token}"}, timeout=30)


def _job(args: argparse.Namespace) -> int:
    import time

    import httpx

    url = os.environ.get("PROXER_URL", f"http://127.0.0.1:{os.environ.get('PROXER_PORT', '8080')}")
    token = _cli_token()
    if not token:
        print("No API token: set PROXER_TOKEN or run as the proxer user.", file=sys.stderr)
        return 1
    cmd = args.cmd
    body: dict = {"action": cmd, "target": getattr(args, "vm", None), "options": {}}
    if cmd in ("apply", "deploy"):
        body["options"] = {"allow_destroy": args.allow_destroy, "allow_replace": args.allow_replace}
    elif cmd == "configure" and args.check:
        body["action"] = "check"
    elif cmd == "image":
        body.update(action="image-build", target=args.id)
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
                if j["status"] in ("succeeded", "failed"):
                    return 0 if j["status"] == "succeeded" else 1
                time.sleep(0.5)
    except httpx.HTTPError as e:
        print(f"cannot reach Proxer at {url}: {e} (is the service running?)", file=sys.stderr)
        return 1


def _passwd(from_stdin: bool) -> int:
    from .auth import Auth
    from .config import PASSWORD_FILE, SESSION_KEY_FILE

    if from_stdin:
        password = sys.stdin.readline().rstrip("\n")
    else:
        password = getpass.getpass("New admin password: ")
        if getpass.getpass("Repeat: ") != password:
            print("Passwords do not match.", file=sys.stderr)
            return 1
    try:
        Auth(PASSWORD_FILE, SESSION_KEY_FILE).set_password(password)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Admin password saved to {PASSWORD_FILE}.")
    return 0


def _doctor() -> int:
    from .auth import Auth
    from .config import AUTH_DISABLED, PASSWORD_FILE, SECRETS_ENV, SESSION_KEY_FILE, SSH_KEY, WORKSPACE
    from .doctor import run_checks
    from .models import Settings
    from .proxmox import StatusService
    from .store import Store

    settings = Store(WORKSPACE).load_settings() if (WORKSPACE / "proxer.yaml").exists() else Settings()
    password_set = AUTH_DISABLED or Auth(PASSWORD_FILE, SESSION_KEY_FILE).configured
    checks = run_checks(settings, StatusService(SECRETS_ENV), SSH_KEY, password_set, WORKSPACE)
    failed = 0
    for c in checks:
        mark = "✔" if c.ok else ("!" if c.warn_only else "✘")
        print(f" {mark} {c.label}" + (f": {c.detail}" if c.detail else ""))
        if not c.ok and c.hint:
            print(f"     {c.hint}")
        failed += 0 if c.ok or c.warn_only else 1
    print("\nReady to deploy." if not failed else f"\n{failed} check(s) failed.")
    return 1 if failed else 0


def _backup(dest: str | None, keep: int) -> int:
    from pathlib import Path

    from .backup import create_backup, default_dest
    from .config import CONFIG_DIR, WORKSPACE

    out = create_backup(WORKSPACE, CONFIG_DIR, Path(dest) if dest else default_dest(WORKSPACE), keep)
    print(out)
    return 0


def _restore(archive: str, force: bool) -> int:
    from pathlib import Path

    from .backup import restore_backup
    from .config import CONFIG_DIR, WORKSPACE

    try:
        restore_backup(Path(archive), WORKSPACE, CONFIG_DIR, force)
    except (FileExistsError, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    print(f"Restored {archive} into {WORKSPACE} and {CONFIG_DIR}. Start Proxer again: systemctl start proxer")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
