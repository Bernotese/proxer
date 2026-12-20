"""Routes of the workspace's git remote (/api/git-remote). Registered by main.py. The address and the
branch are settings (proxer.yaml ``git_remote``, saved through PUT /api/settings); here are the status
and the actions. Everything but the GET is for admins (see main._admin_only)."""
from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import FastAPI, HTTPException, Request

from .gitsync import GitSync, GitSyncError

log = logging.getLogger(__name__)


def register(app: FastAPI, *, sync: GitSync, actor: Callable[[Request], str]) -> None:
    @app.get("/api/git-remote")
    def git_remote_status() -> dict:
        """Address, Proxer's public key, stored host keys, last push, commits not pushed yet, last error."""
        return sync.status()

    @app.post("/api/git-remote/test")
    def git_remote_test() -> dict:
        """Can the remote be reached, does it take Proxer's key, could it take the history? Sends nothing."""
        return {**sync.test(), "status": sync.status()}

    @app.post("/api/git-remote/sync")
    def git_remote_sync() -> dict:
        """Push now and wait for the result. 502 with the reason when the push fails."""
        try:
            return sync.sync()
        except GitSyncError as e:
            raise HTTPException(422 if not sync.status()["configured"] else 502, e.message) from e

    @app.post("/api/git-remote/key")
    def git_remote_new_key(request: Request) -> dict:
        """A new key pair. The old public key can be removed at the remote; the new one has to be added."""
        sync.new_key()
        log.info("git remote: key pair replaced by %s", actor(request))
        return sync.status()

    @app.delete("/api/git-remote/host-keys")
    def git_remote_forget_host_keys(request: Request) -> dict:
        """Forget the stored host keys: the next contact stores the remote's host key again."""
        sync.forget_host_keys()
        log.info("git remote: host keys forgotten by %s", actor(request))
        return sync.status()
