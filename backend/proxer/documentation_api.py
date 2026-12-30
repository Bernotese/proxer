"""Routes of the documentation of the homelab (/api/documentation): the pages with their text, all of them as a ZIP, and
the vault they are written to, a folder on a machine or a git repository (notesfolder.py, notesgit.py; everything but
its GET is for admins, see main._admin_only). Registered by main.py. ``/api/docs`` is something else: the reference of
this API."""
from __future__ import annotations

import io
import logging
import zipfile
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any

import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import auditlog
from .documentation import OWN, TOP, Built, Documentation
from .models import SERVICE_USER, NotesFolder
from .notesfolder import Busy, FolderError, NotesFolderWriter
from .notesgit import same_repository
from .openchanges import OpenChanges
from .pagesecrets import SecretCheck
from .store import Change, Store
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


class Pages:
    """The pages as they are now, checked against the secret store."""

    def __init__(self, store: Store, changes: OpenChanges, token: Callable[[], str | None]):
        self.store, self.changes, self.token = store, changes, token

    def build(self, shows: Callable[[str], bool] = lambda name: False) -> Built:
        """Raises VaultError when they cannot be compared. ``shows``: which entries of the store may be named."""
        store = self.store
        entries = store.vault.entries()
        if proxmox := self.token():
            entries.append({"name": "Proxmox token", "kind": "token", "value": proxmox.rpartition("=")[2]})
        accounts = {SERVICE_USER, *(m.user for m in store.list_machines()),
                    *(i.credentials.username or "" for i in store.list_integrations())}
        try:
            waiting: dict[str, Any] | None = self.changes.report()
        except (yaml.YAMLError, TypeError, ValueError, OSError):  # baseline.yaml, which the overview then names
            log.warning("documentation: without what is not rolled out, a file of the workspace does not load")
            waiting = None
        return Documentation(store, SecretCheck(entries, accounts), waiting).build(
            lambda name: name == "Proxmox token" or shows(name))


class PlaceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    machine: str | None = None
    path: str = ""
    url: str | None = None
    branch: str = "main"


class WriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    again: bool = False


class ChoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paths: list[str] = Field(min_length=1, max_length=5000)
    keep: bool


def register(app: FastAPI, *, store: Store, pages: Pages, folder: NotesFolderWriter,
             shows_secret: Callable[[Request], Callable[[str], bool]],
             commit: Callable[[Request, str], AbstractContextManager[Change]],
             is_admin: Callable[[Request], bool]) -> None:
    def build(request: Request) -> Built:
        try:
            return pages.build(shows_secret(request))
        except VaultError as e:  # what cannot be compared is not given out
            raise HTTPException(500, f"the pages cannot be checked for secrets: {e}") from None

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

    # --- the vault ----------------------------------------------------------------------------------------
    @app.get("/api/documentation/folder")
    def get_folder(request: Request) -> dict[str, Any]:
        """The vault the pages are written to: ``enabled``, and ``machine`` and ``path``, or ``url`` and ``branch`` of a
        private git repository, where ``path`` is a folder in it or empty; ``last``: how the
        last attempt went (``ok``, ``message``, ``written``, ``archived``), ``next``: when Proxer tries again by itself;
        ``writing`` and ``pending``: it is at it, or will be in a moment. ``waiting``: pages that are left alone until
        somebody decides, ``why``: changed (by hand), there (a file Proxer did not write), deleted (by hand), gone (not
        part of the documentation any more, but changed by hand). ``mine``: pages the user keeps. ``left``: older
        versions of pages that are held back now: they may hold the value of a secret. ``machines`` (admins only):
        those that can be chosen. ``public_key`` (admins only): Proxer's key for the repository, to add there as a
        deploy key with write access; ``host_keys``: the stored host key of the git server."""
        more = {"machines": folder.choices(), "public_key": folder.repo.public_key(),
                "host_keys": folder.repo.host_keys()} if is_admin(request) else \
            {"machines": [], "public_key": None, "host_keys": []}
        return {**folder.status(), **more}

    def allowed(conf: NotesFolder) -> None:
        if why := folder.refused(conf):
            raise HTTPException(422, f"machine: {why}")
        mirror = store.load_settings().git_remote
        if same_repository(conf.url, mirror.url) and conf.branch == mirror.branch:
            raise HTTPException(422, "url: this branch is the mirror of the workspace, which nothing else may write "
                                     "to. Use a repository of its own for the notes")

    def checked(body: PlaceIn) -> NotesFolder:
        try:
            conf = NotesFolder(enabled=True, **body.model_dump())
        except ValidationError as e:
            err = e.errors()[0]
            raise HTTPException(422, f"{'.'.join(map(str, err['loc'])) or 'folder'}: "
                                     f"{err['msg'].removeprefix('Value error, ')}") from None
        allowed(conf)
        return conf

    @app.put("/api/documentation/folder")
    def put_folder(body: NotesFolder, request: Request) -> dict[str, Any]:
        """Set where the pages are written, and switch it on or off: ``machine`` and ``path``, or ``url`` (an SSH
        address), ``branch`` and maybe ``path``. The folder has to exist: it is the vault, and Proxer writes only in
        ``Homelab`` in it. Another place starts afresh there; the files in the old one stay. Try
        it first with POST /api/documentation/folder/test."""
        if body.enabled:
            allowed(body)
        else:  # switched off, what is left out stays
            body = store.load_settings().documentation.model_copy(update=body.model_dump(exclude_unset=True)
                                                                  | {"enabled": False})
        auditlog.note(":".join(x for x in body.place if x) if body.enabled else "off")
        with commit(request, "proxer: folder of the documentation"):
            settings = store.load_settings()
            settings.documentation = body
            store.save_settings(settings, commit=False)
        folder.notify()
        return get_folder(request)

    @app.post("/api/documentation/folder/test")
    def test_folder(body: PlaceIn) -> dict[str, Any]:
        """Look at a folder on a machine, or fetch a git repository and try whether Proxer may push to it; nothing is
        written. ``ok`` with ``owner`` (the account the pages are written as, not for a repository), ``obsidian`` (it is
        a vault Obsidian has opened), ``empty`` and ``homelab`` (there is a folder ``Homelab`` already); or ``ok`` false
        with a ``message``."""
        try:
            return {"ok": True, "message": "", **folder.test(checked(body))}
        except FolderError as e:
            return {"ok": False, "message": e.message}

    @app.post("/api/documentation/folder/write")
    def write_folder(request: Request, body: WriteIn | None = None) -> dict[str, Any]:
        """Compare every page and write what differs, now. 502 with the reason when it fails. ``again``: none of the
        pages is there any more and that is right, so write them all again (also those that were deleted by hand)."""
        if not folder.conf().enabled:
            raise HTTPException(409, "the documentation is not written to a folder yet")
        try:
            if body and body.again:
                folder.again()
            folder.write()
        except Busy as e:
            raise HTTPException(409, str(e)) from None
        except FolderError as e:
            raise HTTPException(502, e.message) from None
        return get_folder(request)

    @app.post("/api/documentation/folder/choice")
    def choose_page(body: ChoiceIn, request: Request) -> dict[str, Any]:
        """For pages that are ``waiting`` or ``mine``. ``keep`` true: the version in the folder is the user's, Proxer
        leaves it alone until this is called with false. ``keep`` false: Proxer's version is written, and the one that
        is there goes to ``Homelab/Archive``."""
        try:
            folder.choose(body.paths, body.keep)
        except KeyError:
            raise HTTPException(404, "one of the pages is not waiting for a decision") from None
        return get_folder(request)

    @app.post("/api/documentation/folder/key")
    def new_key(request: Request) -> dict[str, Any]:
        """A new key pair for the git repository of the notes. The new public key has to be added there."""
        folder.repo.new_key()
        return get_folder(request)

    @app.delete("/api/documentation/folder/host-keys")
    def forget_host_keys(request: Request) -> dict[str, Any]:
        """Forget the stored host key of the git server of the notes: the next contact stores the one it finds."""
        folder.repo.forget_host_keys()
        return get_folder(request)
