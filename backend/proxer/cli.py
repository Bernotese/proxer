"""`proxer` command: serve the app, set the admin password, show the version."""
from __future__ import annotations

import argparse
import getpass
import os
import sys

from . import __version__


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="proxer", description="Proxer: click together VMs, get Terraform + Ansible.")
    sub = ap.add_subparsers(dest="cmd")
    serve = sub.add_parser("serve", help="run the web UI and API (default)")
    serve.add_argument("--host", default=os.environ.get("PROXER_HOST", "0.0.0.0"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("PROXER_PORT", "8080")))
    pw = sub.add_parser("passwd", help="set the admin password (logs out all sessions)")
    pw.add_argument("--stdin", action="store_true", help="read the password from stdin")
    sub.add_parser("version", help="print the version")
    sub.add_parser("doctor", help="check that Proxmox, the token, templates and tools are ready")
    bk = sub.add_parser("backup", help="archive the workspace (incl. Terraform state) and /etc/proxer")
    bk.add_argument("--dest", help="directory for the archive (default: $PROXER_BACKUP_DIR or /var/lib/proxer/backups)")
    bk.add_argument("--keep", type=int, default=14, help="keep this many archives (default 14, 0 = all)")
    rs = sub.add_parser("restore", help="restore a `proxer backup` archive (stop the service first)")
    rs.add_argument("archive")
    rs.add_argument("--force", action="store_true", help="overwrite a non-empty workspace")
    args = ap.parse_args(argv)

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
