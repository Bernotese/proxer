"""Paths and environment. Everything Proxer keeps outside the workspace repo lives in CONFIG_DIR."""
from __future__ import annotations

import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("PROXER_CONFIG_DIR", "/etc/proxer"))
WORKSPACE = Path(os.environ.get("PROXER_WORKSPACE", "./workspace")).resolve()
SECRETS_ENV = Path(os.environ.get("PROXER_SECRETS", CONFIG_DIR / "secrets.env"))
PASSWORD_FILE = Path(os.environ.get("PROXER_PASSWORD_FILE", CONFIG_DIR / "admin.hash"))
SESSION_KEY_FILE = Path(os.environ.get("PROXER_SESSION_KEY_FILE", CONFIG_DIR / "session.key"))
STATIC_DIR = Path(os.environ.get("PROXER_STATIC", Path(__file__).parent / "static"))
# Only for setups where a reverse proxy (Authelia, Authentik, ...) already does the login.
AUTH_DISABLED = os.environ.get("PROXER_AUTH", "on").lower() in {"off", "0", "false", "disabled"}
