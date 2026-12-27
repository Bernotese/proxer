"""Let's Encrypt certificates: issue and renew with Certbot over DNS-01, keep the result in the secret store.

A certificate definition (``certificates/<id>.yaml``, models.Certificate) names the domains, one of
Proxer's DNS connections and the vault entry that receives the result. One run does this per certificate:

1. Decide whether it is due (``renew_days_before``, capped at half the lifetime; a changed key type,
   profile or CA environment; ``force``). When it is not due Certbot still runs with
   ``--keep-until-expiring``, so it can renew earlier when the CA asks for it (ACME Renewal Information).
2. Run ``certbot certonly --manual --preferred-challenges dns`` with its own directories below
   ``acme_root()`` (never /etc/letsencrypt). The auth and clean-up hooks are ``proxer acme-hook auth|cleanup``
   (``hook()`` below): they learn the certificate from ``PROXER_ACME_CERT``, read the DNS connection from
   the workspace and the vault, set or delete ``_acme-challenge.<domain>`` and wait until the record is
   on the zone's name servers. No secret is on a command line or in the environment.
3. After success write certificate, key and chain into the vault entry with ONE ``put`` (a reader never
   sees a new certificate with an old key). A failure leaves the entry as it is and is recorded in
   ``.proxer/certificates.json``.
4. When the entry changed and the definition names a ``deploy`` job, that job is started once the
   runner is free (``start_pending_deploys``).

Certbot's directories hold the ACME account key and Certbot's own copies of every certificate and key
(0700 folders, 0600 keys). They are NOT part of ``proxer backup`` (Certbot's ``live/`` folder consists
of symbolic links, which a backup refuses) and need not be: without them the next due renewal registers
a new account and issues a fresh certificate; the certificates in use are in the secret store.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .. import integrations
from ..models import Certificate, Settings
from ..store import Store
from ..vault import Principal, Vault, VaultError, access_level, allows, certificate_info
from . import EngineError, Reporter, cancelled, dnscheck

log = logging.getLogger(__name__)

CERTBOT_TIMEOUT = 20 * 60  # one Certbot run, all domains
PROPAGATION_TIMEOUT = 180  # how long a hook waits for the TXT record on the name servers
ENV_CERT, ENV_ACTOR, ENV_HOOK_LOG = "PROXER_ACME_CERT", "PROXER_ACME_ACTOR", "PROXER_ACME_HOOK_LOG"


# --- where things live --------------------------------------------------------------------------
def acme_root(store: Store) -> Path:
    """Certbot's data: next to the workspace (/var/lib/proxer/acme), or ``PROXER_ACME_DIR``."""
    return Path(os.environ.get("PROXER_ACME_DIR") or store.root.parent / "acme")


def ca_name(cert: Certificate) -> str:
    """The folder of the certificate's CA below the ACME root; also what the log calls it."""
    if cert.server:
        host = "".join(c if c.isalnum() or c in ".-" else "-" for c in (urlsplit(cert.server).hostname or "ca"))
        return f"server-{host[:60]}-{hashlib.sha256(cert.server.encode()).hexdigest()[:10]}"
    return "staging" if cert.staging else "production"


def acme_dirs(store: Store, cert: Certificate, create: bool = True) -> dict[str, Path]:
    """config/work/logs of one CA (production, staging, or one folder per own ``server``). Two CAs never
    share an account or a lineage. ``ca`` is where the PEM of ``server_ca`` is written for a run."""
    base = acme_root(store) / ca_name(cert)
    dirs = {k: base / k for k in ("config", "work", "logs")}
    if create:
        for d in (acme_root(store), base, *dirs.values()):
            d.mkdir(parents=True, exist_ok=True)
            os.chmod(d, 0o700)
    dirs["ca"] = base / "server-ca.pem"
    return dirs


def certbot_argv() -> list[str]:
    """Certbot from Proxer's own environment (it is a locked dependency), else from PATH."""
    if os.environ.get("PROXER_CERTBOT"):
        return [os.environ["PROXER_CERTBOT"]]
    own = Path(sys.executable).with_name("certbot")
    if own.exists():
        return [str(own)]
    return [shutil.which("certbot") or "certbot"]


def hook_command(action: str) -> str:
    return shlex.join([sys.executable, "-m", "proxer.cli", "acme-hook", action])


def build_command(cert: Certificate, settings: Settings, dirs: Mapping[str, Path], renew_now: bool) -> list[str]:
    """The whole Certbot command line. Nothing secret is in it (it is written to the run's log)."""
    cmd = [*certbot_argv(), "certonly", "--non-interactive", "--agree-tos", "--manual",
           "--preferred-challenges", "dns",
           "--manual-auth-hook", hook_command("auth"), "--manual-cleanup-hook", hook_command("cleanup"),
           "--config-dir", str(dirs["config"]), "--work-dir", str(dirs["work"]), "--logs-dir", str(dirs["logs"]),
           "--max-log-backups", "30", "--cert-name", cert.id, "--renew-with-new-domains",
           "--force-renewal" if renew_now else "--keep-until-expiring"]
    # Certbot's defaults move (P-384 since 5.11): name what the definition means
    cmd += ["--key-type", "ecdsa", "--elliptic-curve", "secp256r1"] if cert.key_type == "ecdsa" else \
        ["--key-type", "rsa", "--rsa-key-size", "2048"]
    email = cert.email or settings.acme_email
    if email:
        cmd += ["--email", email, "--no-eff-email"]
    if cert.server:
        cmd += ["--server", cert.server]
    elif cert.staging:
        cmd.append("--staging")
    if cert.profile:
        cmd += ["--preferred-profile", cert.profile]
    for d in cert.domains:
        cmd += ["-d", d]
    return cmd


def run_certbot(argv: list[str], env: dict[str, str], on_line: Callable[[str], None],
                timeout: float = CERTBOT_TIMEOUT) -> int:
    """Run Certbot, hand every output line to ``on_line``. 124 when it had to be killed after ``timeout``."""
    try:
        proc = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                stdin=subprocess.DEVNULL, umask=0o077, errors="replace")
    except OSError as e:
        on_line(f"cannot start Certbot ({argv[0]}): {e.strerror or e}")
        return 127
    killed = threading.Event()

    def kill() -> None:
        killed.set()
        proc.kill()

    timer = threading.Timer(timeout, kill)
    timer.start()
    try:
        for line in proc.stdout or []:
            on_line(line.rstrip("\n"))
        rc = proc.wait()
    finally:
        timer.cancel()
    return 124 if killed.is_set() else rc


# --- when is a certificate due ------------------------------------------------------------------
def window_seconds(cert: Certificate, not_before: float | None, not_after: float | None) -> float:
    """How long before the expiry the renewal starts: ``renew_days_before``, at most half the lifetime
    (so a 6-day certificate is not renewed on every check)."""
    w = cert.renew_days_before * 86400.0
    if not_before and not_after and not_after > not_before:
        w = min(w, (not_after - not_before) / 2)
    return w


def renew_reason(cert: Certificate, info: Mapping[str, Any], st: Mapping[str, Any], now: float) -> str | None:
    """Why Proxer itself wants a new certificate now (None: it does not; Certbot and the CA may still)."""
    not_after = info.get("not_after")
    if not not_after:
        return "no certificate in the secret store yet"
    if set(info.get("dns_names") or []) != set(cert.domains):
        return "the domains changed"
    for key, label in (("staging", "the CA environment (staging/production)"), ("server", "the ACME server"),
                       ("key_type", "the key type"), ("profile", "the ACME profile")):
        if key in st and st[key] != getattr(cert, key):
            return f"{label} changed"
    left = float(not_after) - now
    if left <= 0:
        return "the certificate has expired"
    if left <= window_seconds(cert, info.get("not_before"), not_after):
        return f"it expires in {left / 86400:.0f} day(s)"
    return None


def status(cert: Certificate, st: Mapping[str, Any], now: float | None = None) -> dict[str, Any]:
    """What the page and the doctor show: state (valid, expiring, expired, failed, never), dates, last result."""
    now = time.time() if now is None else now
    not_after, not_before = st.get("not_after"), st.get("not_before")
    window = window_seconds(cert, not_before, not_after)
    failed = st.get("result") == "failed"
    if not not_after:
        state = "failed" if failed else "never"
    elif not_after <= now:
        state = "expired"
    elif failed:
        state = "failed"
    elif not_after - now <= window:
        state = "expiring"
    else:
        state = "valid"
    return {"state": state, "not_before": not_before, "not_after": not_after,
            "days_left": int((not_after - now) // 86400) if not_after else None,
            "next_renewal": (not_after - window) if not_after else None,
            "last_attempt": st.get("last_attempt"), "last_success": st.get("last_success"),
            "result": st.get("result"), "error": st.get("error") or "", "job": st.get("job"),
            "issuer": st.get("issuer"), "dns_names": st.get("dns_names") or [], "serial": st.get("serial"),
            "staging": st.get("staging"), "deploy_pending": st.get("deploy_pending"),
            "deploy_job": st.get("deploy_job"), "deploy_error": st.get("deploy_error") or ""}


# --- one run ------------------------------------------------------------------------------------
def _update_state(store: Store, cert_id: str, **values: Any) -> dict:
    with store.lock:
        data = store.load_certificate_state()
        st = {**(data.get(cert_id) or {}), **values}
        data[cert_id] = st
        store.save_certificate_state(data)
    return st


def _check_target(vault: Vault, cert: Certificate, meta: dict | None) -> str:
    """The environment the entry is (or will be) in. EngineError when a job may not write there, or the
    name is taken by something that is not a certificate."""
    if meta and meta.get("kind") != "certificate":
        raise EngineError(f"the secret '{cert.secret_name}' exists and is a {meta.get('kind')}, not a certificate: "
                          "pick another target secret")
    env_id = (meta or {}).get("env") or cert.secret_env
    env = vault.env(env_id)
    if env is None:
        raise EngineError(f"no secret environment '{env_id}' for the target secret '{cert.secret_name}'")
    if not allows(access_level(env, Principal("job", cert.id)), "write"):
        raise EngineError(f"jobs may not use the secret environment '{env_id}' (allow it on the Secrets page, or "
                          "pick another environment for the target secret)")
    return env_id


def _read_issued(live: Path, cert: Certificate) -> tuple[str, str, str, dict]:
    """Certificate, key and chain as Certbot left them, checked: the three belong together and the
    certificate is for these domains. EngineError otherwise (nothing is stored then)."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    try:
        pem, key, chain = ((live / n).read_text() for n in ("cert.pem", "privkey.pem", "chain.pem"))
    except OSError as e:
        raise EngineError(f"Certbot reported success but {live.name}/{Path(e.filename or '?').name} cannot be "
                          f"read: {e.strerror or e}") from None
    info = certificate_info(pem)
    if not info:
        raise EngineError("Certbot's cert.pem is not a certificate")
    try:
        pub = serialization.load_pem_private_key(key.encode(), None).public_key()
        same = pub.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == \
            x509.load_pem_x509_certificate(pem.encode()).public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    except (ValueError, TypeError) as e:
        raise EngineError(f"Certbot's privkey.pem is not a usable private key ({type(e).__name__})") from None
    if not same:
        raise EngineError("Certbot's private key does not belong to its certificate; nothing was stored")
    if set(info.get("dns_names") or []) != set(cert.domains):
        raise EngineError(f"the certificate is for {', '.join(info.get('dns_names') or []) or 'no names'}, "
                          f"not for {', '.join(cert.domains)}; nothing was stored")
    return pem, key, chain, info


def _failure_text(lines: list[str], rc: int) -> str:
    skip = ("ask for help", "see the logfile", "saving debug log", "some challenges have failed")
    useful = [ln.strip() for ln in lines if ln.strip() and not ln.strip().lower().startswith(skip)]
    text = " ".join(useful[-4:])[:600]
    if rc == 124:
        return f"Certbot did not finish within {CERTBOT_TIMEOUT // 60} minutes and was stopped. {text}".strip()
    return text or f"Certbot ended with exit code {rc}"


def issue(engine: Any, r: Reporter, cert: Certificate, force: bool = False) -> dict:
    """Issue or renew one certificate. Returns its new state entry (``result``: issued, renewed,
    unchanged or failed); never raises for a failed issue."""
    store: Store = engine.store
    vault: Vault = store.vault
    actor = _job_actor(r)
    now = time.time()
    st = store.load_certificate_state().get(cert.id) or {}
    base = {"last_attempt": now, "job": getattr(r, "id", None) or getattr(getattr(r, "job", None), "id", None)}
    r.event("certificate", id=cert.id, status="running")
    try:
        meta = vault.meta(cert.secret_name)
        env_id = _check_target(vault, cert, meta)
        info = (meta or {}).get("info") or {}
        reason = "forced" if force else renew_reason(cert, info, st, now)
        dirs = acme_dirs(store, cert)
        live = dirs["config"] / "live" / cert.id
        if reason is None and not (live / "cert.pem").exists():
            # e.g. after a restore: the entry is fine, Certbot knows nothing. Do not burn a certificate.
            r.log(f"= {cert.id}: valid until {_day(info.get('not_after'))}, not due")
            out = _update_state(store, cert.id, **base, **_facts(cert, info), result="unchanged", error="")
            r.event("certificate", id=cert.id, status="unchanged", not_after=info.get("not_after"))
            return out
        ca = cert.server or ("staging" if cert.staging else "production")
        r.log(f"▶ {cert.id}: {', '.join(cert.domains)} ({ca}; "
              + (f"renewing: {reason}" if reason else "not due, Certbot checks the CA's renewal information") + ")")
        # Before the CA is contacted: a missing or unusable DNS connection must not cost a failed validation.
        try:
            integrations.txt_provider(store, vault, cert.dns, actor).close()
        except integrations.IntegrationError as e:
            raise EngineError(f"DNS connection '{cert.dns}': {e}") from None
        # Certbot has a certificate the entry lacks (the entry was deleted): storing it again is enough
        renew_now = reason is not None and (force or bool(info) or not (live / "cert.pem").exists())
        cmd = build_command(cert, store.load_settings(), dirs, renew_now=renew_now)
        hook_log = dirs["work"] / f"hook-{cert.id}.log"
        hook_log.unlink(missing_ok=True)
        env = {**os.environ, "PYTHONWARNINGS": "ignore", ENV_CERT: cert.id, ENV_ACTOR: actor,
               ENV_HOOK_LOG: str(hook_log), "PROXER_WORKSPACE": str(store.root),
               "PROXER_VAULT_KEY_FILE": str(vault.key_file)}
        if cert.server_ca:
            # Certbot talks to the CA with `requests`, which takes its trust anchors from this variable.
            # A certificate is public: the file holds nothing secret.
            dirs["ca"].write_text(cert.server_ca)
            os.chmod(dirs["ca"], 0o600)
            env["REQUESTS_CA_BUNDLE"] = str(dirs["ca"])
        else:
            env.pop("REQUESTS_CA_BUNDLE", None)
        r.log("$ " + shlex.join(cmd))
        lines: list[str] = []

        def on_line(line: str) -> None:
            lines.append(line)
            if line.strip():
                r.log(f"  {line}")

        rc = (engine.certbot or run_certbot)(cmd, env, on_line)
        try:
            for ln in hook_log.read_text().splitlines():
                r.log(f"  dns: {ln}")
        except OSError:
            pass  # no hook ran (not due)
        if rc != 0:
            raise EngineError(_failure_text(lines, rc))
        pem, key, chain, new = _read_issued(live, cert)
        changed = new.get("serial") != info.get("serial")
        if changed:
            what = ", ".join(cert.domains)
            vault.put(cert.secret_name, pem, kind="certificate", source=actor, env=None if meta else env_id,
                      fields={**_other_fields(vault, cert, meta), "private_key": key, "chain": chain},
                      description=(meta or {}).get("description")
                      or f"Let's Encrypt certificate for {what} (kept current by Proxer, certificates/{cert.id}.yaml)")
        result = "unchanged" if not changed else "renewed" if info.get("not_after") else "issued"
        extra: dict[str, Any] = {}
        if changed:
            extra["last_success"] = now
            if cert.deploy:
                extra.update(deploy_pending=cert.deploy, deploy_error="")
        out = _update_state(store, cert.id, **base, **_facts(cert, new), result=result, error="", **extra)
        r.log(f"✔ {cert.id}: " + {"issued": "issued", "renewed": "renewed",
                                  "unchanged": "unchanged"}[result]
              + f", valid until {_day(new.get('not_after'))}"
              + (f"; stored in the secret '{cert.secret_name}'" if changed else "")
              + (f"; the job '{cert.deploy}' starts after this run" if changed and cert.deploy else ""))
        r.event("certificate", id=cert.id, status=result, not_after=new.get("not_after"))
        return out
    except (EngineError, VaultError, ValueError, OSError) as e:
        msg = str(e) if not isinstance(e, OSError) else f"{type(e).__name__}: {e.strerror or e}"
        r.log(f"✘ {cert.id}: {msg}")
        if st.get("not_after", 0) > now:
            r.log(f"  the certificate in the secret store stays in use (valid until {_day(st.get('not_after'))})")
        log.warning("certificate %s: issue failed: %s", cert.id, msg[:300])
        r.event("certificate", id=cert.id, status="failed", error=msg[:300])
        return _update_state(store, cert.id, **base, result="failed", error=msg[:1000])


def _other_fields(vault: Vault, cert: Certificate, meta: dict | None) -> dict[str, str]:
    """Fields somebody added to the entry by hand stay (private_key and chain are replaced)."""
    if not meta or set(meta.get("fields") or []) <= {"private_key", "chain"}:
        return {}
    entry = vault.get_entry(cert.secret_name) or {}
    return dict(entry.get("fields") or {})


def _facts(cert: Certificate, info: Mapping[str, Any]) -> dict[str, Any]:
    return {"not_before": info.get("not_before"), "not_after": info.get("not_after"), "serial": info.get("serial"),
            "issuer": info.get("issuer"), "dns_names": info.get("dns_names") or [], "secret": cert.secret_name,
            "staging": cert.staging, "server": cert.server, "key_type": cert.key_type, "profile": cert.profile}


def _day(ts: Any) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(float(ts))) if ts else "?"


def _job_actor(r: Reporter) -> str:
    jid = getattr(r, "id", None)
    return f"job:{jid}" if isinstance(jid, str) and jid else "job"


def run(engine: Any, r: Reporter, target: str | None = None, force: bool = False,
        on_each: Callable[[str, str], None] | None = None) -> bool:
    """The action ``certificate``: one certificate (``target``), or every enabled one. One that fails
    does not stop the others. False when any failed."""
    store: Store = engine.store
    if target:
        cert = store.get_certificate(target)
        if cert is None:
            raise EngineError(f"no certificate '{target}' in certificates/")
        certs = [cert]
    else:
        certs = [c for c in store.list_certificates() if c.enabled]
        for name, why in store.broken_certificates().items():
            r.log(f"! {name} does not load and is skipped: {why}")
        if not certs:
            r.log("No enabled certificate in certificates/")
    ok = True
    for cert in certs:
        if cancelled(r):
            r.log("! cancelled: the remaining certificates are skipped")
            return False
        if on_each:
            on_each(cert.id, "running")
        result = issue(engine, r, cert, force).get("result")
        failed = result == "failed" or result in ("issued", "renewed") and not engine.certificate_changed(r, cert)
        if on_each:
            on_each(cert.id, "failed" if failed else "succeeded")
        ok = ok and not failed
    return ok


# --- the rollout hook ---------------------------------------------------------------------------
_STARTING = threading.Lock()  # the end of a run and a tick of the scheduler must not both start one


def start_pending_deploys(store: Store, runner: Any) -> str | None:
    """Start the ``deploy`` job of certificates that changed, one job at a time, when no run is in
    progress. Called when a run ends and on every scheduler tick, so nothing is lost when the runner
    is busy or Proxer restarts. Returns the id of the run it started."""
    with _STARTING:
        return _start_pending_deploys(store, runner)


def _start_pending_deploys(store: Store, runner: Any) -> str | None:
    queue = getattr(runner, "several", False)  # as in the scheduler: there may never be a moment without a run
    if not queue and runner.busy():
        return None
    pending = {cid: st["deploy_pending"] for cid, st in store.load_certificate_state().items()
               if isinstance(st, dict) and st.get("deploy_pending")}
    if not pending:
        return None
    job_id = sorted(pending.values())[0]
    ids = sorted(c for c, j in pending.items() if j == job_id)
    values: dict[str, Any] = {"deploy_pending": None}
    started = None
    try:
        jd = store.get_jobdef(job_id)
        if jd is None:
            raise ValueError(f"the job '{job_id}' does not exist")
        from ..pipelines import resolve_params

        job = runner.submit_pipeline(jd, source="certificate", actor="certificate:" + ",".join(ids),
                                     params=resolve_params(jd, {}), queue=queue)
        started = job.id
        values.update(deploy_job=job.id, deploy_error="")
        log.info("certificate(s) %s changed: started job %s (run %s)", ", ".join(ids), job_id, job.id)
    except RuntimeError:
        return None  # busy after all: the next tick tries again
    except Exception as e:  # noqa: BLE001 - a hand-edited job file can raise anything
        values["deploy_error"] = f"the job '{job_id}' was not started: {str(e).splitlines()[0][:200]}"
        log.warning("certificate(s) %s changed but %s", ", ".join(ids), values["deploy_error"])
    for cid in ids:
        _update_state(store, cid, **values)
    return started


def deploy_again(store: Store, job: Any) -> None:
    """The deploy job of a certificate waited for its turn when Proxer stopped: it is due again."""
    for cid, st in list(store.load_certificate_state().items()):
        if isinstance(st, dict) and st.get("deploy_job") == job.id and not st.get("deploy_pending"):
            _update_state(store, cid, deploy_pending=job.job_def)


# --- the Certbot hooks (proxer acme-hook auth|cleanup) -----------------------------------------
def hook(action: str, environ: Mapping[str, str], store: Store | None = None,
         wait: Callable[..., tuple[bool | None, str]] = dnscheck.wait_for_txt) -> int:
    """Set (auth) or delete (cleanup) the DNS-01 record for the domain Certbot names in its environment.
    Prints nothing: Certbot logs a hook's output. What happened goes to the file in PROXER_ACME_HOOK_LOG,
    which the run copies into its log. The exit code is 0 only when the record is set (or gone)."""
    out = environ.get(ENV_HOOK_LOG)

    def say(line: str) -> None:
        if out:
            try:
                fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                with os.fdopen(fd, "a") as f:
                    f.write(line + "\n")
            except OSError as e:
                log.debug("hook log not written: %s", e)

    cert_id = environ.get(ENV_CERT, "")
    domain = (environ.get("CERTBOT_IDENTIFIER") or environ.get("CERTBOT_DOMAIN") or "").lower().rstrip(".")
    value = environ.get("CERTBOT_VALIDATION", "")
    if action not in ("auth", "cleanup") or not cert_id or not domain or not value:
        say(f"✘ {action}: not called by Certbot from a Proxer run (certificate, domain or validation missing)")
        return 2
    provider = None
    try:
        if store is None:
            root = Path(environ.get("PROXER_WORKSPACE") or "./workspace").resolve()
            from .. import config

            key = Path(environ.get("PROXER_VAULT_KEY_FILE") or config.VAULT_KEY_FILE)
            store = Store(root, vault=Vault(root / ".proxer" / "vault.enc", key))
        cert = store.get_certificate(cert_id)
        if cert is None:
            raise EngineError(f"no certificate '{cert_id}' in certificates/")
        # only names of this certificate: the hook is not a way to write other records
        if domain not in {d.removeprefix("*.") for d in cert.domains}:
            raise EngineError(f"{domain} is not a domain of the certificate '{cert_id}'")
        fqdn = f"_acme-challenge.{domain}"
        provider = integrations.txt_provider(store, store.vault, cert.dns, environ.get(ENV_ACTOR) or "job")
        if action == "cleanup":
            provider.delete_txt(fqdn, value)
            say(f"✔ {fqdn}: TXT record removed")
            return 0
        provider.set_txt(fqdn, value)
        if not cert.propagation_check:
            time.sleep(cert.propagation_seconds)
            say(f"✔ {fqdn}: TXT record set through '{cert.dns}'; waited {cert.propagation_seconds} s "
                "(the name servers are not asked: propagation_check is off)")
            return 0
        seen, detail = wait(fqdn, value, min_wait=cert.propagation_seconds, timeout=PROPAGATION_TIMEOUT)
        if seen is False:
            # Certbot goes on whatever a hook returns: say it, the CA's check will most likely fail
            say(f"✘ {fqdn}: TXT record set through '{cert.dns}' but {detail}")
            return 1
        say(f"✔ {fqdn}: TXT record set through '{cert.dns}'; "
            + (detail if seen else f"waited {cert.propagation_seconds} s ({detail})"))
        return 0
    except (integrations.IntegrationError, EngineError, VaultError, ValueError, OSError) as e:
        say(f"✘ {action} for {domain}: {type(e).__name__}: {str(e).splitlines()[0][:300] if str(e) else ''}")
        return 1
    finally:
        if provider is not None:
            try:
                provider.close()
            except Exception as e:  # noqa: BLE001 - closing never decides the result
                log.debug("DNS provider not closed cleanly: %s", type(e).__name__)


# --- doctor -------------------------------------------------------------------------------------
def certbot_version() -> str | None:
    try:
        res = subprocess.run([*certbot_argv(), "--version"], capture_output=True, text=True, timeout=30,
                             env={**os.environ, "PYTHONWARNINGS": "ignore"})
    except (OSError, subprocess.SubprocessError):
        return None
    lines = [ln for ln in (res.stdout + res.stderr).splitlines() if ln.startswith("certbot ")]
    return lines[-1] if res.returncode == 0 and lines else None


def problems(store: Store, now: float | None = None) -> list[str]:
    """One line per certificate that needs attention (failed, expired, or due and not renewed)."""
    state = store.load_certificate_state()
    out = []
    for cert in store.list_certificates():
        s = status(cert, state.get(cert.id) or {}, now)
        if s["state"] == "failed":
            out.append(f"{cert.id}: last attempt failed ({s['error'][:120]})"
                       + (f", {s['days_left']} day(s) left" if s["days_left"] is not None else ""))
        elif s["state"] == "expired":
            out.append(f"{cert.id}: expired")
        elif s["state"] == "expiring" and cert.enabled is False:
            out.append(f"{cert.id}: expires in {s['days_left']} day(s) and renewal is switched off")
        elif s["state"] == "never" and cert.enabled:
            out.append(f"{cert.id}: not issued yet")
    return out + [f"{name} does not load: {why}" for name, why in store.broken_certificates().items()]
