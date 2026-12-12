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
    args = ap.parse_args(argv)

    if args.cmd == "version":
        print(__version__)
        return 0
    if args.cmd == "passwd":
        return _passwd(args.stdin)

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


if __name__ == "__main__":
    raise SystemExit(main())
