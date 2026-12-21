"""Proxmox Backup Server: one datastore with its retention, garbage collection and verification (capability
"backup").

API: the REST API under ``/api2/json`` on port 8007, checked against 4.2:

    POST /access/ticket  {username, password}   -> {ticket, CSRFPreventionToken}; or no login at all with an
                                                   API token: Authorization: PBSAPIToken=user@realm!name:secret
    GET  /version, /nodes/localhost/status, /access/permissions
    GET  /admin/datastore/<store>/status?verbose=true -> {total, used, avail, "gc-status": {...}}
    GET  /admin/datastore/<store>/snapshots     -> [{"backup-type", "backup-id", "backup-time", size, verification}]
    GET  /admin/gc, /admin/prune, /admin/verify -> [{store, id, "last-run-state", "last-run-endtime", "next-run"}]
    GET, PUT /config/datastore/<store>          {"gc-schedule", "verify-new", delete: [...]}
    GET, POST, PUT /config/prune, /config/verify   [{id, store, schedule, "keep-daily", ...}]

Errors come as plain text with the HTTP status. There is no method here that removes a backup or a datastore:
what is thinned out is decided by the prune job, which the server runs itself.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ..models import NAME_RE, STORAGE_RE, VAULT_NAME_RE, Integration
from . import IntegrationError, Provider, register
from .http import Http

log = logging.getLogger(__name__)

STORE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{2,31}$")
USERID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,60}@[A-Za-z][A-Za-z0-9.-]{1,31}(![A-Za-z0-9_][A-Za-z0-9._-]*)?$")
# The calendar events of Proxmox: "daily", "04:30", "sat 05:00", "mon..fri 02:00", "*-*-01 03:00", "*/6:00"
SCHEDULE_RE = re.compile(r"^[A-Za-z0-9*/:.,\- ]{1,64}$")
KEEP = ("last", "daily", "weekly", "monthly", "yearly")


class Keep(BaseModel):
    """How many backups of each machine stay when the server thins them out."""
    model_config = ConfigDict(extra="forbid")
    last: int = Field(0, ge=0, le=1000)
    daily: int = Field(7, ge=0, le=1000)
    weekly: int = Field(4, ge=0, le=1000)
    monthly: int = Field(3, ge=0, le=1000)
    yearly: int = Field(0, ge=0, le=1000)

    @model_validator(mode="after")
    def _some(self) -> Keep:
        if not any(getattr(self, k) for k in KEEP):
            raise ValueError("at least one number above 0: with none the retention would be undefined")
        return self


class PbsConfig(BaseModel):
    """What Proxer wants on the backup server, and how Proxmox VE reaches it."""
    model_config = ConfigDict(extra="forbid")
    datastore: str = Field("backup", description="the datastore on the backup server")
    storage: str = Field("pbs", description="the name of the backup server as a storage in Proxmox VE")
    storage_user: str = Field("pve@pbs", description="the account Proxmox VE logs in with; it can write and read "
                                                     "backups, but not remove them")
    storage_secret: str | None = Field(None, description="the secret with its password, to show it for the host "
                                                         "command; Proxer itself does not use it")
    machine: str | None = Field(None, description="the machine of this workspace the backup server runs on; its "
                                                  "certificate is read from there")
    keep: Keep = Field(default_factory=Keep)
    prune_schedule: str = "04:30"
    gc_schedule: str = Field("sat 05:30", description="garbage collection: frees the space of removed backups")
    verify_schedule: str = "sun 06:30"
    verify_days: int = Field(30, ge=1, le=3650, description="a backup is checked again after this many days")
    verify_new: bool = Field(True, description="check every backup right after it was made")
    warn_hours: int = Field(48, ge=1, le=24 * 366, description="a machine whose last backup is older counts as "
                                                               "overdue")

    @field_validator("datastore")
    @classmethod
    def _store(cls, v: str) -> str:
        if not STORE_RE.match(v):
            raise ValueError("3 to 32 letters, digits and . _ -")
        return v

    @field_validator("storage")
    @classmethod
    def _storage(cls, v: str) -> str:
        if not STORAGE_RE.match(v):
            raise ValueError("a storage name like pbs: starts with a letter, then letters, digits and . _ -")
        return v

    @field_validator("storage_user")
    @classmethod
    def _user(cls, v: str) -> str:
        if not USERID_RE.match(v):
            raise ValueError("an account of the backup server with its realm, like pve@pbs")
        return v

    @field_validator("storage_secret")
    @classmethod
    def _secret(cls, v: str | None) -> str | None:
        if v and not VAULT_NAME_RE.match(v):
            raise ValueError("the name of a secret-store entry")
        return v or None

    @field_validator("machine")
    @classmethod
    def _machine(cls, v: str | None) -> str | None:
        if v and not NAME_RE.match(v):
            raise ValueError("the name of a machine")
        return v or None

    @field_validator("prune_schedule", "gc_schedule", "verify_schedule")
    @classmethod
    def _schedule(cls, v: str) -> str:
        v = " ".join(v.split())
        if not SCHEDULE_RE.match(v):
            raise ValueError("a calendar event like 'daily', '04:30' or 'sat 05:30'")
        return v


@dataclass
class Settings:
    """The settings of a datastore as they are on the server."""
    gc_schedule: str | None = None
    verify_new: bool = False
    path: str = ""
    maintenance: str | None = None
    prune: list[dict] = field(default_factory=list)  # raw prune jobs of this datastore
    verify: list[dict] = field(default_factory=list)


JobKind = Literal["prune", "verify"]


@register
class ProxmoxBackupServer(Provider):
    type = "pbs"
    label = "Proxmox Backup Server"
    capabilities: ClassVar[frozenset[str]] = frozenset({"backup"})
    products = "Proxmox Backup Server 4 (checked against 4.2)."
    credentials_help = ("An account with its realm as the user name, like proxer@pbs, and its password as the secret. "
                        "Or an API token: user name proxer@pbs!proxer, secret = the token's value.")
    permissions = ("The role DatastoreAdmin on /datastore/<name>, and Audit on /system for the state of the server. "
                   "An API token needs both as well.")
    needs_username = True
    default_endpoint = "https://192.168.1.50:8007"
    https_only = True
    Config = PbsConfig
    config: PbsConfig

    def __init__(self, integration: Integration, secret: str | None, username: str | None,
                 transport: httpx.BaseTransport | None = None):
        super().__init__(integration, secret, username, transport)
        headers = {}
        if secret and username and "!" in username:
            headers["Authorization"] = f"PBSAPIToken={username}:{secret}"
        self.http = Http(integration, transport, headers=headers, redact=[secret], detail=lambda r: r.text)
        self.store = self.config.datastore
        self._ready = bool(headers)

    def close(self) -> None:
        self.http.close()

    # --- requests ----------------------------------------------------------------------------------
    def _login(self) -> None:
        if not self.secret or not self.username:
            raise IntegrationError("no credentials: give an account like proxer@pbs as the user name and pick the "
                                   "secret that holds its password", kind="config")
        r = self.http.request("POST", "/api2/json/access/ticket", what="logging in", allow=(401,),
                              data={"username": self.username, "password": self.secret})
        if r.status_code == 401:
            raise IntegrationError("the credentials were refused: the user name (with its realm, like proxer@pbs) or "
                                   "the password is wrong", kind="auth", status=401)
        d = self._data(r, "logging in")
        if not isinstance(d, dict) or not d.get("ticket"):
            raise IntegrationError("the login needs a second factor: use an API token", kind="auth")
        self.http.client.headers.update({"Cookie": f"PBSAuthCookie={d['ticket']}",
                                         "CSRFPreventionToken": str(d.get("CSRFPreventionToken") or "")})
        self._ready = True

    def _data(self, r: httpx.Response, what: str) -> Any:
        body = self.http.json(r, what)
        if not isinstance(body, dict) or "data" not in body:
            raise IntegrationError(f"{self.http.origin} is no Proxmox Backup Server", kind="api")
        return body["data"]

    def _req(self, method: str, path: str, what: str, data: dict | None = None, params: dict | None = None) -> Any:
        if not self._ready:
            self._login()
        return self._data(self.http.request(method, "/api2/json" + path, what=what, data=data, params=params), what)

    # --- reading -------------------------------------------------------------------------------------
    def version(self) -> str:
        v = self._req("GET", "/version", "reading the version") or {}
        return ".".join(str(x) for x in (v.get("version"), v.get("release")) if x)

    def test(self) -> str:
        version = self.version()
        perms = (self._req("GET", "/access/permissions", "reading the permissions") or {})
        have = {**(perms.get("/datastore") or {}), **(perms.get(f"/datastore/{self.store}") or {}),
                **{k: v for k, v in (perms.get("/") or {}).items() if v}}
        missing = [p for p in ("Datastore.Audit", "Datastore.Modify") if p not in have]
        if missing:
            raise IntegrationError(f"{self.username} may not manage the datastore {self.store} (missing: "
                                   f"{', '.join(missing)}): does it exist, and does the account have the role "
                                   "DatastoreAdmin on it?", kind="permission")
        st = self.status()
        return (f"Proxmox Backup Server {version} reachable, datastore {self.store} with "
                f"{(st.get('avail') or 0) / 1024 ** 3:.0f} GiB free")

    def status(self) -> dict:
        return self._req("GET", f"/admin/datastore/{self.store}/status", f"reading the datastore {self.store}",
                         params={"verbose": "true"}) or {}

    def node(self) -> dict:
        return self._req("GET", "/nodes/localhost/status", "reading the state of the server") or {}

    def snapshots(self) -> list[dict]:
        rows = self._req("GET", f"/admin/datastore/{self.store}/snapshots", "listing the backups")
        return [r for r in rows or [] if isinstance(r, dict)]

    def runs(self) -> dict[str, dict | None]:
        """The last and next run of garbage collection, prune and verify jobs of the datastore."""
        out: dict[str, dict | None] = {}
        for kind in ("gc", "prune", "verify"):
            rows = [r for r in self._req("GET", f"/admin/{kind}", f"reading the {kind} jobs") or []
                    if r.get("store") == self.store]
            own = next((r for r in rows if r.get("id") == self.job_id), rows[0] if rows else None)
            out[kind] = {"state": own.get("last-run-state"), "ended": own.get("last-run-endtime"),
                         "next": own.get("next-run"), "schedule": own.get("schedule")} if own else None
        return out

    @property
    def job_id(self) -> str:
        """The id of the prune and the verify job that are Proxer's on this datastore."""
        return f"proxer-{self.store}"[:32]

    def settings(self) -> Settings:
        c = self._req("GET", f"/config/datastore/{self.store}", f"reading the settings of {self.store}") or {}
        jobs = {k: [j for j in self._req("GET", f"/config/{k}", f"reading the {k} jobs") or []
                    if j.get("store") == self.store] for k in ("prune", "verify")}
        return Settings(gc_schedule=c.get("gc-schedule"), verify_new=bool(c.get("verify-new")),
                        path=str(c.get("path") or ""), maintenance=c.get("maintenance-mode"), **jobs)

    # --- writing -------------------------------------------------------------------------------------
    def set_datastore(self, **values: Any) -> None:
        self._req("PUT", f"/config/datastore/{self.store}", f"changing the datastore {self.store}",
                  data={k: _form(v) for k, v in values.items()})

    def save_job(self, kind: JobKind, values: dict[str, Any], exists: bool) -> None:
        """Create or change Proxer's job; a value of None is taken away."""
        data = {k: _form(v) for k, v in values.items() if v is not None}
        if exists:
            gone = [k for k, v in values.items() if v is None]
            self._req("PUT", f"/config/{kind}/{self.job_id}", f"changing the {kind} job",
                      data={**data, **({"delete": gone} if gone else {})})
        else:
            self._req("POST", f"/config/{kind}", f"creating the {kind} job",
                      data={"id": self.job_id, "store": self.store, **data})


def _form(v: Any) -> Any:
    return ("true" if v else "false") if isinstance(v, bool) else v
