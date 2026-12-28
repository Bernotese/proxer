"""Routes of the documentation of the homelab (/api/documentation): the pages with their text, and all of them as a ZIP.
Registered by main.py. They read only, and nothing of a page is kept. ``/api/docs`` is something else: the reference of
this API."""
from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request, Response

from .documentation import OWN, TOP, Built, Documentation
from .openchanges import OpenChanges
from .pagesecrets import SecretCheck
from .store import Store
from .vault import VaultError

log = logging.getLogger(__name__)
ZIP_NAME = "homelab-documentation.zip"
FIRST_DATE = (1980, 1, 1, 0, 0, 0)  # the same pages are the same archive


def archive(files: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in files.items():
            info = zipfile.ZipInfo(path, FIRST_DATE)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, 0o644 << 16
            z.writestr(info, text)
    return out.getvalue()


def register(app: FastAPI, *, store: Store, changes: OpenChanges, token: Callable[[], str | None],
             shows_secret: Callable[[Request], Callable[[str], bool]]) -> None:
    def build(request: Request) -> Built:
        try:
            entries = store.vault.entries()
        except VaultError as e:  # what cannot be compared is not given out
            raise HTTPException(500, f"the pages cannot be checked for secrets: {e}") from None
        if proxmox := token():
            entries.append({"name": "Proxmox token", "kind": "token", "value": proxmox.rpartition("=")[2]})
        settings = store.load_settings()
        accounts = {settings.ssh_user, *(m.user for m in store.list_machines()),
                    *(i.credentials.username or "" for i in store.list_integrations())}
        shows = shows_secret(request)
        try:
            waiting: dict[str, Any] | None = changes.report()
        except (yaml.YAMLError, TypeError, ValueError, OSError):  # baseline.yaml, which the overview then names
            log.warning("documentation: without what is not rolled out, a file of the workspace does not load")
            waiting = None
        return Documentation(store, SecretCheck(entries, accounts), waiting).build(
            lambda name: name == "Proxmox token" or shows(name))

    @app.get("/api/documentation")
    def get_documentation(request: Request, page: str | None = None, text: bool = False) -> dict[str, Any]:
        """The homelab as notes for Obsidian, made from the workspace: one page per machine, app, external service,
        network and job, and an overview. ``pages``: path, kind, id and title; with ``text`` also their Markdown, or
        with ``page`` (a path) the one page with it. ``held``: pages that are not given out: with ``leak`` a text on
        them holds a value of the secret store (``secrets``: which entries, as far as you may list them), without it
        they could not be made. ``unread``: files of the workspace that do not load."""
        built = build(request)
        held = [{"path": h.path, "kind": h.kind, "id": h.id, "leak": h.leak, "secrets": h.secrets} for h in built.held]
        out = {"folder": TOP, "own_folder": OWN, "held": held, "unread": built.unread}
        if page is not None:
            if not (hit := [p for p in built.pages if p["path"] == page]):
                raise HTTPException(404, "page not found")
            return {**out, "pages": [{**hit[0], "text": built.files[page]}]}
        return {**out, "pages": [{**p, "text": built.files[p["path"]]} if text else p for p in built.pages]}

    @app.get("/api/documentation/zip")
    def get_documentation_zip(request: Request) -> Response:
        """All pages as a ZIP with one folder, to unpack into a vault. Pages that are held back are not in it."""
        return Response(archive(build(request).files), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{ZIP_NAME}"',
                                 "Cache-Control": "no-store"})
