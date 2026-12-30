"""Paths and environment. Everything Proxer keeps outside the workspace repo lives in CONFIG_DIR."""
from __future__ import annotations

import os
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("PROXER_CONFIG_DIR", "/etc/proxer"))
WORKSPACE = Path(os.environ.get("PROXER_WORKSPACE", "./workspace")).resolve()
SECRETS_ENV = Path(os.environ.get("PROXER_SECRETS", CONFIG_DIR / "secrets.env"))
PASSWORD_FILE = Path(os.environ.get("PROXER_PASSWORD_FILE", CONFIG_DIR / "admin.hash"))
SESSION_KEY_FILE = Path(os.environ.get("PROXER_SESSION_KEY_FILE", CONFIG_DIR / "session.key"))
TOKENS_FILE = Path(os.environ.get("PROXER_TOKENS_FILE", CONFIG_DIR / "api-tokens.json"))
MACHINE_GROUPS_FILE = CONFIG_DIR / "machine-groups.json"
OIDC_FILE = CONFIG_DIR / "oidc.json"
# Key of the secret store (<workspace>/.proxer/vault.enc). Without it the vault cannot be read.
VAULT_KEY_FILE = Path(os.environ.get("PROXER_VAULT_KEY_FILE", CONFIG_DIR / "vault.key"))
# When this file exists, `proxer backup` encrypts its archives with the passphrase in it. The file
# is never part of a backup: the passphrase has to be kept somewhere else as well.
BACKUP_PASSPHRASE_FILE = Path(os.environ.get("PROXER_BACKUP_PASSPHRASE_FILE", CONFIG_DIR / "backup.pass"))
# Proxer logs in to the VMs with this key; its public half is added to every VM.
SSH_KEY = Path(os.environ.get("PROXER_SSH_KEY", CONFIG_DIR / "ssh" / "id_ed25519"))
# The workspace's git remote: Proxer's key pair for it (id_ed25519, id_ed25519.pub) and its known_hosts.
GIT_SYNC_DIR = Path(os.environ.get("PROXER_GIT_SYNC_DIR", CONFIG_DIR / "git-sync"))
# The same for the git repository the documentation is written to, and Proxer's copy of that repository.
NOTES_GIT_DIR = CONFIG_DIR / "documentation-git"
NOTES_GIT_COPY = WORKSPACE.parent / "documentation-git"
# The documentation the UI links to. The same address is in frontend/src/docTargets.json (a test compares them).
DOCS_SITE = "https://bernotese.github.io/proxer-docs/"
STATIC_DIR = Path(os.environ.get("PROXER_STATIC", Path(__file__).parent / "static"))
# Only for setups where a reverse proxy (Authelia, Authentik, ...) already does the login.
AUTH_DISABLED = os.environ.get("PROXER_AUTH", "on").lower() in {"off", "0", "false", "disabled"}


def proxer_public_key() -> str | None:
    """The public half of Proxer's own SSH key, if the installer created one."""
    pub = SSH_KEY.with_name(SSH_KEY.name + ".pub")
    try:
        key = pub.read_text().strip()
    except OSError:
        return None
    return key or None
