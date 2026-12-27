"""Routes of the page Settings > Proxer service (/api/own-config): the configuration of the service itself
(ownconfig.py), the web UI's certificate (webcert.py) and the restart (restart.py). Registered by main.py. For admins in
the web UI only: an API token that could change whom Proxer trusts would be worth more than its scope says."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from . import __version__, auditlog, config
from .jobs import DONE, JobRunner
from .ownconfig import ConfigError, OwnConfig
from .restart import CannotRestart, Restarter
from .updatecheck import UpdateCheck
from .webcert import CertError, WebCert, checked

log = logging.getLogger(__name__)


class ConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, str | None]


class CertificateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    certificate: str
    key: str


def _person(request: Request) -> None:
    if getattr(request.state, "token", None):
        raise HTTPException(403, "the configuration of Proxer itself is for a person in the web UI, not for an "
                                 "API token")


def _facts(own: OwnConfig, update: UpdateCheck) -> list[dict[str, Any]]:
    """What is only shown: ``name`` (the variable, if there is one), ``value``, ``source`` and ``how`` to change it."""
    env, (_, now) = own.environ, own._problem()
    st = update.status()
    kind = {"git": "from the repository", "local": "from a source archive"}.get(st["source"]["kind"],
                                                                                  "not by the installer")
    follows = {"latest": ", follows the latest release", "release": f", stays on {st['follows']['value']}",
               "branch": f", follows the branch {st['follows']['value']}"}.get(st["follows"]["kind"], "")
    ports = "The installer sets it, see “Change the ports” in the reference."
    paths = "Set by the installer. Do not move it."

    def fact(label: str, name: str | None, value: str, how: str = "", group: str = "paths") -> dict[str, Any]:
        return {"group": group, "label": label, "name": name, "value": value, "how": how,
                "source": own.source(name, now) if name else None}
    tls = bool(env.get("PROXER_TLS_CERT") and env.get("PROXER_TLS_KEY"))
    return [
        fact("Version", None, __version__, "Changed by an update of Proxer.", "service"),
        fact("Installed", None, kind + follows, "", "service"),
        fact("Login", "PROXER_AUTH", "off: a reverse proxy has to do it" if config.AUTH_DISABLED else "on",
             "Only in a terminal in the container, on purpose: without it everybody who reaches the port is the admin.",
             "service"),
        fact("HTTPS", "PROXER_TLS_CERT", "on" if tls else "off", "PROXER_TLS=yes or no with proxer-update.", "service"),
        fact("Port of the web UI", "PROXER_PORT", env.get("PROXER_PORT", "8080"), ports, "service"),
        *([fact("HTTP port, leads to HTTPS", "PROXER_HTTP_REDIRECT_PORT", env["PROXER_HTTP_REDIRECT_PORT"], ports,
                "service")] if tls and env.get("PROXER_HTTP_REDIRECT_PORT") else []),
        fact("Listens on", "PROXER_HOST", env.get("PROXER_HOST", "0.0.0.0"), "Set by the installer.", "service"),
        *([fact("Log file", "PROXER_LOG_FILE", env["PROXER_LOG_FILE"], "In proxer.env, by hand.", "service")]
          if env.get("PROXER_LOG_FILE") else []),
        fact("Workspace", "PROXER_WORKSPACE", str(config.WORKSPACE), paths),
        fact("Configuration", "PROXER_CONFIG_DIR", str(config.CONFIG_DIR), paths),
        fact("Backups of Proxer", "PROXER_BACKUP_DIR",
             env.get("PROXER_BACKUP_DIR") or str(config.WORKSPACE.parent / "backups"), paths),
        fact("Web UI", "PROXER_STATIC", str(config.STATIC_DIR), paths),
        fact("Proxmox API token", None, "set" if config.SECRETS_ENV.exists() and config.SECRETS_ENV.stat().st_size
             else "not set", f"In {config.SECRETS_ENV}, see Settings > Proxmox connection.", "secrets"),
        fact("Passphrase of the backups", None, "set" if config.BACKUP_PASSPHRASE_FILE.exists() else "not set",
             "proxer backup --set-passphrase in the container.", "secrets"),
        fact("Key of the secret store", None, "set" if config.VAULT_KEY_FILE.exists() else "not set",
             "Created by Proxer. Without it no secret can be read.", "secrets"),
    ]


def register(app: FastAPI, *, own: OwnConfig, cert: WebCert, restarter: Restarter, runner: JobRunner,
             update: UpdateCheck, actor: Callable[[Request], str], by_proxy: Callable[[Request], bool]) -> None:
    def report() -> dict:
        r = own.report()
        c = cert.report()
        pending = [*r["pending"], *(["certificate"] if c and c["pending"] else [])]
        return {**r, "pending": pending, "facts": _facts(own, update), "certificate": c,
                "restart": {"problem": restarter.problem(),
                            "runs": sum(1 for j in runner.all() if j.status not in DONE)}}

    @app.get("/api/own-config")
    def get_own_config(request: Request) -> dict:
        """The configuration of Proxer's own service (admins in the web UI only). ``entries``: what can be changed, each
        with the ``value`` in effect, the one that is ``saved``, its ``source`` (default, file, environment) and whether
        it is ``pending`` (waits for a restart). ``facts``: what is only shown. ``others``: names of further variables
        in the file, without values. ``certificate``: the web UI's, null without HTTPS. ``restart``: why it is not
        possible (``problem``) and how many ``runs`` are in the way."""
        _person(request)
        return report()

    @app.put("/api/own-config")
    def put_own_config(body: ConfigIn, request: Request) -> dict:
        """Change entries: ``{values: {NAME: value}}``, null = back to the default. What is not named stays."""
        _person(request)
        proxies = body.values.get("PROXER_FORWARDED_ALLOW_IPS", "-")
        if not (proxies or "").strip() and by_proxy(request):
            raise HTTPException(409, "PROXER_FORWARDED_ALLOW_IPS: you use Proxer through a reverse proxy right now, "
                                     "and without this entry nothing could be saved through it any more. Open Proxer "
                                     "by its own address first.")
        try:
            names = own.save(body.values)
        except ConfigError as e:
            raise HTTPException(422, str(e)) from None
        except OSError as e:
            raise HTTPException(500, f"{own.path} could not be written: {e.strerror}") from None
        auditlog.note(", ".join(names) or "nothing changed")
        if names:
            log.info("configuration of the service changed by %s: %s", actor(request), ", ".join(names))
        return report()

    @app.post("/api/own-config/certificate/check")
    def check_certificate(body: CertificateIn, request: Request) -> dict:
        """Look at a certificate (PEM, with its chain) and its private key for the web UI: ``info`` and ``warnings``, or
        422 with the reason why it cannot be used. Saves nothing."""
        _person(request)
        try:
            if why := cert.problem():
                raise CertError(why)
            _, _, said, warnings = checked(body.certificate, body.key,
                                           "" if by_proxy(request) else request.url.hostname or "")
        except CertError as e:
            raise HTTPException(422, str(e)) from None
        return {"info": said, "warnings": warnings}

    @app.post("/api/own-config/certificate")
    def put_certificate(body: CertificateIn, request: Request) -> dict:
        """Put this certificate and key in the place of the web UI's. Checked like above; the present pair is kept and
        comes back by itself when Proxer could not start with the new one. In use after a restart."""
        _person(request)
        try:
            cert.replace(body.certificate, body.key)
        except CertError as e:
            raise HTTPException(422, str(e)) from None
        except OSError as e:
            raise HTTPException(500, f"the certificate could not be written: {e.strerror}") from None
        log.info("certificate of the web UI replaced by %s", actor(request))
        return report()

    @app.post("/api/own-config/restart")
    def restart(request: Request) -> dict:
        """Restart Proxer. 409 with the reason while runs are going or waiting, during an update, and where nothing
        would start it again. GET /api/health has another ``instance`` when it is back."""
        _person(request)
        try:
            restarter.request(actor(request))
        except CannotRestart as e:
            raise HTTPException(409, str(e)) from None
        return {"restarting": True}

