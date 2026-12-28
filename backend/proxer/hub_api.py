"""Routes of the hub (/api/hub): the catalog of modules, images, sets and app sets, and installing from it.
Registered by main.py; the work is done by hub.py. The contract is docs/hub.md."""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager
from email.parser import BytesParser
from email.policy import HTTP
from typing import Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from . import auditlog
from .hub import MAX_ARCHIVE, Hub, HubError

log = logging.getLogger(__name__)


class InstallIn(BaseModel):
    version: str | None = None
    with_requires: bool = True


class UpdateIn(BaseModel):
    version: str | None = None
    mode: Literal["replace", "keep"] | None = None


class ImageUpdateIn(BaseModel):
    mode: Literal["replace", "keep"] | None = None


class SetIn(BaseModel):
    images: bool = False
    baseline: bool = False  # also put the set's modules into baseline.yaml


class AppSetIn(BaseModel):
    version: str | None = None
    replace: bool = False  # this version is there and was changed here: put the hub's back


class ImageAddIn(BaseModel):
    default: bool = False  # make it the default image when the settings name none


def _upload_file(content_type: str, body: bytes) -> bytes:
    """The part named ``file`` of a multipart/form-data body (parsed with the standard library); a body
    that is not multipart is taken as the archive itself."""
    if not content_type.lower().startswith("multipart/form-data"):
        return body
    msg = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode("latin-1", "replace")
                                              + b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    for part in msg.iter_parts() if msg.is_multipart() else []:
        if part.get_param("name", header="content-disposition") == "file":
            data = part.get_payload(decode=True)
            return data if isinstance(data, bytes) else b""
    raise HubError("the upload needs a form field named file with the module archive", 422)


def register(app: FastAPI, *, hub: Hub, author: Callable[[Request], str | None],
             approvals: Callable[..., AbstractContextManager[None]]) -> None:
    """``approvals(request, trusted=)``: carries the approved uses of secrets over to the new version of a
    module (grants.py). A hub is a source an admin chose; an uploaded archive is somebody's own module."""
    @app.exception_handler(HubError)
    async def _hub_error(_: Request, e: HubError) -> JSONResponse:
        return JSONResponse({"detail": str(e), **e.extra}, status_code=e.status)

    @app.get("/api/hub")
    def hub_catalog() -> dict:
        """Everything the hub sources offer (modules, images, sets of modules, app sets), with what is installed
        here, its state (hub, modified, own) and the available updates. Reads the cached indexes: no network."""
        return hub.catalog()

    @app.get("/api/hub/search")
    def hub_search(q: str = Query("", max_length=200),
                   kind: Literal["modules", "images", "sets", "app_sets"] | None = None,
                   category: str | None = Query(None, max_length=200), installed: bool | None = None,
                   limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
        """The catalog narrowed down and in a short form, for a caller that cannot take all of it at once. ``q``: words
        that must all be in the id, name, description or category. ``categories`` counts what matches per category,
        so the hub can be browsed without loading it. Reads the cached indexes: no network."""
        return hub.search(q, kind, category, installed, limit, offset)

    @app.post("/api/hub/refresh")
    def hub_refresh() -> dict:
        """Fetch the index of every source now, then the catalog."""
        hub.refresh()
        return hub.catalog()

    @app.get("/api/hub/updates")
    def hub_updates() -> dict:
        """Installed modules, images and app sets the hub has a newer version of."""
        return hub.updates()

    @app.get("/api/hub/modules/{module_id}")
    def hub_module_preview(module_id: str, version: str | None = None) -> dict:
        """A version of a module before it is installed: inputs, steps, every shell line, and the diff of
        each file against the module in the workspace. Downloads the archive."""
        return hub.preview(module_id, version)

    @app.post("/api/hub/modules/{module_id}/install")
    def hub_install(module_id: str, request: Request, body: InstallIn | None = None) -> dict:
        body = body or InstallIn()
        with approvals(request, trusted=True):
            return hub.install(module_id, body.version, body.with_requires, author=author(request))

    @app.post("/api/hub/modules/{module_id}/update")
    def hub_update(module_id: str, request: Request, body: UpdateIn | None = None) -> dict:
        body = body or UpdateIn()
        with approvals(request, trusted=True):
            return hub.update(module_id, body.version, body.mode, author=author(request))

    @app.delete("/api/hub/modules/{module_id}")
    def hub_remove(module_id: str, request: Request) -> dict:
        """Remove a module that came from a hub (state hub or modified). Refused (409 with ``used_by``) while
        a machine, a physical host, the baseline, a job definition or an image's vm_defaults names it. A module
        written here is deleted with DELETE /api/modules/{id}. ``warnings``: the modules that need it."""
        return hub.remove(module_id, author=author(request))

    @app.post("/api/hub/sets/{set_id}/install")
    def hub_install_set(set_id: str, request: Request, body: SetIn | None = None) -> dict:
        body = body or SetIn()
        with approvals(request, trusted=True):
            return hub.install_set(set_id, body.images, author=author(request), baseline=body.baseline)

    @app.get("/api/hub/app-sets/{set_id}")
    def hub_app_set_preview(set_id: str, version: str | None = None) -> dict:
        """A version of an app set before it is installed: questions, modules, files, the containers it starts with
        their risks (with the default answers), and the diff against the workspace. Downloads the archive."""
        return hub.app_set_preview(set_id, version)

    @app.post("/api/hub/app-sets/{set_id}/install")
    def hub_install_app_set(set_id: str, request: Request, body: AppSetIn | None = None) -> dict:
        """Write a version of an app set into the workspace, next to the versions that are there. An app moves to
        it when it is saved with that version. DELETE /api/app-sets/{id} removes one."""
        body = body or AppSetIn()
        with approvals(request, trusted=True):
            return hub.install_app_set(set_id, body.version, body.replace, author=author(request))

    @app.get("/api/hub/images/{image_id}")
    def hub_image_preview(image_id: str) -> dict:
        return hub.image_preview(image_id)

    @app.post("/api/hub/images/{image_id}/add")
    def hub_add_image(image_id: str, request: Request, body: ImageAddIn | None = None) -> dict:
        return hub.add_image(image_id, author=author(request), default=(body or ImageAddIn()).default)

    @app.post("/api/hub/images/{image_id}/update")
    def hub_update_image(image_id: str, request: Request, body: ImageUpdateIn | None = None) -> dict:
        return hub.update_image(image_id, (body or ImageUpdateIn()).mode, author=author(request))

    @app.post("/api/hub/upload")
    async def hub_upload(request: Request, replace: bool = False) -> dict:
        """Install a module or an app set (``kind: app-set``) from an archive (multipart field ``file``): a .tar.gz
        with one folder <id>/, checked like an archive from a hub. ``?replace=true`` overwrites what is there."""
        raw = await request.body()
        if len(raw) > MAX_ARCHIVE + 64 * 1024:
            raise HubError("the upload is too large", 413)
        data = _upload_file(request.headers.get("content-type", ""), raw)

        def upload() -> dict:
            with approvals(request):
                out = hub.upload(data, replace, author(request))
            auditlog.note(", ".join(f"{i['id']} {i.get('version', '')}".strip() for i in out.get("installed", [])),
                          area="app" if out.get("kind") == "app-set" else None)
            return out

        return await run_in_threadpool(upload)
