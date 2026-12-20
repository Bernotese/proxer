"""Routes of the certificate definitions (/api/certificates). Registered by main.py.

Issuing and renewing is the job action ``certificate`` (POST /api/jobs, target = the certificate id,
options.force), see engine/certs.py.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager

from fastapi import FastAPI, HTTPException, Request

from . import integrations
from .engine import certs
from .models import Certificate
from .store import Change, Store
from .vault import Principal, Vault, VaultError, access_level, allows

log = logging.getLogger(__name__)


def register(app: FastAPI, *, store: Store, vault: Vault,
             commit: Callable[[Request, str], AbstractContextManager[Change]],
             principal: Callable[[Request], Principal]) -> None:
    def _out(cert: Certificate, state: dict) -> dict:
        return {**cert.model_dump(mode="json"), "secret_name": cert.secret_name,
                "status": certs.status(cert, state.get(cert.id) or {})}

    def _check_target(request: Request, cert: Certificate, old: Certificate | None) -> None:
        """The run writes the entry with the job's rights, not the author's (like secret references in a
        spec, main._check_secret_rights): whoever points a certificate at an entry needs write access to
        its environment, and jobs must be allowed there."""
        try:
            meta = vault.meta(cert.secret_name)
            env_id = (meta or {}).get("env") or cert.secret_env
            env = vault.env(env_id)
        except VaultError as e:
            raise HTTPException(500, str(e)) from None
        who = principal(request)
        same = old is not None and old.secret_name == cert.secret_name and (meta or old.secret_env == cert.secret_env)
        if not who.admin and not same and not allows(access_level(env, who), "write"):
            log.warning("%s: refused the target secret of certificate %s", who.actor, cert.id)
            raise HTTPException(403, f"target secret: you may not write secrets in the environment '{env_id}'"
                                if meta is None else
                                f"target secret: '{cert.secret_name}' is not an entry you may write")
        if env is None:
            raise HTTPException(422, f"secret_env: no secret environment '{env_id}'")
        if meta and meta.get("kind") != "certificate":
            raise HTTPException(422, f"secret: '{cert.secret_name}' exists and is a {meta.get('kind')}, not a "
                                     "certificate")
        if not env.get("jobs"):
            raise HTTPException(422, f"secret_env: jobs may not use the environment '{env_id}', so a run could not "
                                     "store the certificate there")
        other = next((c.id for c in store.list_certificates()
                      if c.id != cert.id and c.secret_name == cert.secret_name), None)
        if other:
            raise HTTPException(422, f"secret: '{cert.secret_name}' is already the target of the certificate "
                                     f"'{other}'")

    @app.get("/api/certificates")
    def list_certificates() -> dict:
        """Every certificate definition with its ``status``: ``state`` (valid, expiring, expired, failed,
        never), expiry, last attempt and result, next renewal. ``broken``: files that do not load."""
        state = store.load_certificate_state()
        return {"certificates": [_out(c, state) for c in store.list_certificates()],
                "broken": store.broken_certificates()}

    @app.get("/api/certificates/{cert_id}")
    def get_certificate(cert_id: str) -> dict:
        cert = _get(cert_id)
        return _out(cert, store.load_certificate_state())

    def _get(cert_id: str) -> Certificate:
        try:
            cert = store.get_certificate(cert_id)
        except Exception as e:  # noqa: BLE001 - a hand-edited file
            raise HTTPException(422, f"certificates/{cert_id}.yaml does not load: "
                                     f"{str(e).splitlines()[0][:200]}") from None
        if cert is None:
            raise HTTPException(404, "certificate not found")
        return cert

    @app.put("/api/certificates/{cert_id}")
    def put_certificate(cert_id: str, cert: Certificate, request: Request, create: bool = False) -> dict:
        """Create or change a definition (one commit). Nothing is issued: start the job action
        ``certificate`` for that. ``?create=true`` answers 409 when the id exists."""
        if cert.id != cert_id:
            raise HTTPException(400, "id in path and body differ")
        try:
            old = store.get_certificate(cert_id)
        except Exception:  # noqa: BLE001 - a file that does not load is replaced by this save
            old = None
        if create and (old or (store.certificates_dir / f"{cert_id}.yaml").exists()):
            raise HTTPException(409, f"a certificate '{cert_id}' already exists")
        try:
            if "txt" not in integrations.capabilities_of(store, cert.dns):
                raise HTTPException(422, f"dns: the connection '{cert.dns}' cannot set TXT records (DNS-01 needs "
                                         "that)")
        except integrations.IntegrationError as e:
            raise HTTPException(422, f"dns: {e}") from None
        if cert.deploy and store.get_jobdef(cert.deploy) is None:
            raise HTTPException(422, f"deploy: no job '{cert.deploy}'")
        _check_target(request, cert, old)
        with commit(request, f"proxer: {'update' if old else 'add'} certificate {cert_id}"):
            store.save_certificate(cert)
        return get_certificate(cert_id)

    @app.delete("/api/certificates/{cert_id}")
    def delete_certificate(cert_id: str, request: Request) -> dict:
        """Remove the definition. The entry in the secret store stays (machines may still use it)."""
        try:
            cert = store.get_certificate(cert_id)
        except Exception:  # noqa: BLE001 - a broken file can still be removed
            cert = None
        with commit(request, f"proxer: remove certificate {cert_id}"):
            if not store.delete_certificate(cert_id):
                raise HTTPException(404, "certificate not found")
            state = store.load_certificate_state()
            if state.pop(cert_id, None) is not None:
                store.save_certificate_state(state)
        name = cert.secret_name if cert else f"certs/{cert_id}"
        return {"ok": True, "note": f"The secret '{name}' stays in the secret store and is no longer renewed."}
