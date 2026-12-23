"""Routes of the backups of Proxer itself (/api/own-backup): what there is, one now, and a share on the NAS as the
second place. Registered by main.py. The nightly backup is a systemd timer and needs none of this."""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import auditlog, config, nasbackup
from .engine.nas import NasRunner, ShareError, with_share
from .engine.service import Engine
from .integrations import IntegrationError
from .integrations.nas import DATASET_RE
from .models import OwnBackup
from .nfs3 import own_address, split
from .store import Change, Store

log = logging.getLogger(__name__)


class TargetIn(BaseModel):
    """Either a dataset on a NAS connection, which Proxer creates and shares, or an NFS share that is there already."""
    model_config = ConfigDict(extra="forbid")
    nas: str | None = None
    dataset: str | None = Field(None, description="pool/name, for example tank/proxer")
    nfs: str | None = Field(None, description="server:/path")
    keep: int = Field(30, ge=0, le=10000)

    @model_validator(mode="after")
    def _one(self) -> TargetIn:
        if bool(self.nas) == bool(self.nfs):
            raise ValueError("either nas with dataset, or nfs")
        if self.nas and not DATASET_RE.match(self.dataset or ""):
            raise ValueError("dataset: pool/name, for example tank/proxer")
        return self


def register(app: FastAPI, *, store: Store, engine: Engine,
             commit: Callable[[Request, str], AbstractContextManager[Change]], actor: Callable[[Request], str],
             error: Callable[[IntegrationError], HTTPException], put_integration: Callable[..., Any]) -> None:
    running = threading.Lock()

    @app.get("/api/own-backup")
    def get_own_backup() -> dict:
        """The backups of Proxer itself: ``local`` (folder, count, newest), ``encrypted`` (a passphrase is set),
        ``target`` (the share copies go to and how many stay) and ``last`` (how the last copy went)."""
        conf = store.load_settings().own_backup
        last = nasbackup.last(store.root)
        return {"local": nasbackup.local(store.root), "encrypted": config.BACKUP_PASSPHRASE_FILE.exists(),
                "target": conf.model_dump(), "last": last if last and last.get("target") == conf.nfs else None}

    @app.post("/api/own-backup/run")
    def run_own_backup(request: Request) -> dict:
        """Back up Proxer now, and copy the archive to the share when one is set. Answers when it is done, like
        ``GET /api/own-backup``. 502 when only the copy failed (the archive on this machine is there)."""
        if not running.acquire(blocking=False):
            raise HTTPException(409, "a backup of Proxer is running already")
        try:
            nasbackup.back_up(store.root, config.CONFIG_DIR, vault_key=config.VAULT_KEY_FILE,
                              passphrase_file=config.BACKUP_PASSPHRASE_FILE)
        except nasbackup.CopyError as e:
            raise HTTPException(502, str(e)) from None
        except (OSError, ValueError) as e:
            raise HTTPException(500, f"the backup failed: {e}") from None
        finally:
            running.release()
        log.info("backup of Proxer by %s", actor(request))
        return get_own_backup()

    @app.post("/api/own-backup/target")
    def set_target(body: TargetIn, request: Request) -> dict:
        """Set where copies go. With ``nas`` and ``dataset`` the connection gets the dataset and an NFS share only
        this Proxer may mount; a nas-apply run of that connection (``apply``: its id) then creates them, and
        POST /api/own-backup/run makes the first copy. With ``nfs`` only the setting changes. 422 while backups
        are not encrypted: the share is plain text. To stop copying, set ``own_backup.nfs`` to "" in the settings."""
        if not config.BACKUP_PASSPHRASE_FILE.exists():
            raise HTTPException(422, "backups are not encrypted, and an archive holds every secret: run `proxer backup "
                                     "--set-passphrase` in the container first and keep the passphrase somewhere else")
        source = body.nfs
        if body.nas:
            try:
                runner = NasRunner(store, engine.address, actor(request))
                nas = runner.targets([body.nas])[0]
                host = urlsplit(nas.endpoint).hostname or ""
                wanted = with_share(runner.look(nas), f"/mnt/{body.dataset}", clients=[own_address(host)],
                                    comment="Backups of Proxer")
            except IntegrationError as e:
                raise error(e) from None
            except ShareError as e:
                raise HTTPException(409, str(e)) from None
            except OSError as e:
                raise HTTPException(422, f"the address of the NAS cannot be looked up: {e.strerror}") from None
            source = f"[{host}]:/mnt/{body.dataset}" if ":" in host else f"{host}:/mnt/{body.dataset}"
        try:
            target = OwnBackup(nfs=source or "", keep=body.keep)
            split(target.nfs)
            auditlog.note(target.nfs)
        except ValueError:
            raise HTTPException(422, "nfs: a share like nas.lab:/mnt/tank/proxer") from None
        if body.nas:
            put_integration(nas.id, nas.model_copy(update={"config": wanted}), request)
        settings = store.load_settings()
        settings.own_backup = target
        with commit(request, "proxer: backups of Proxer go to the NAS as well"):
            store.save_settings(settings, commit=False)
        return {**get_own_backup(), "apply": body.nas}
