"""How a secret looks in 1Password: a title a person understands, the type of item it is, and what belongs to it (user
name, address, database).

Everything here comes from what the workspace says: the connection that logs in with the secret, the app, module or
channel it is an input of, the certificate it holds. What is not written down there stays empty, and an entry nothing is
known about keeps a neutral type. No value is read here except to see whether an SSH key is one 1Password takes.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from .engine import appsets
from .engine.modules import SECRET_REF_RE, VAULT_REF, Module
from .integrations import provider_types
from .models import Host
from .notifications import channel_secrets
from .store import BASELINE_SECRETS, INPUTS_PREFIX, JOB_SECRETS, Store
from .vault import owner_of

log = logging.getLogger(__name__)

# The types of item in use, as the SDK calls them (onepassword.types.ItemCategory)
LOGIN, PASSWORD, TOKEN, DATABASE, SSH_KEY, NOTE = \
    "Login", "Password", "ApiCredentials", "Database", "SshKey", "SecureNote"
# Their own fields: id -> the name people see. Of 1Password's templates only those Proxer may know something about.
STANDARD = {
    LOGIN: {"username": "username"},
    PASSWORD: {"username": "username"},
    TOKEN: {"username": "username", "hostname": "hostname"},
    DATABASE: {"hostname": "server", "port": "port", "database": "database", "username": "username"},
}
WEBSITES = (LOGIN, PASSWORD)
NEUTRAL = {"password": PASSWORD, "token": TOKEN}  # by kind, when nothing else is known; the rest is a note
MAX_TITLE = 120
WORDS = {w.lower(): w for w in (
    "AI API CI DB DNS GH HTTP HTTPS ID IP LDAP NAS NFS NPM OIDC PBS S3 SMB SMTP SSH SSL SSO TLS UI URL VM VPN "
    "GitHub GitLab MariaDB MySQL PostgreSQL TrueNAS OpenAI").split()}
# Modules whose `name` or `db_name` and `db_user` are a database and its login: (database, user, port)
DATABASES = {
    "postgresql": ("db_name", "db_user", "db_password", 5432), "mariadb": ("db_name", "db_user", "db_password", 3306),
    "mysql": ("db_name", "db_user", "db_password", 3306),
    "postgresql-database": ("name", "name", "password", 5432), "mysql-database": ("name", "name", "password", 3306),
}


class Look(NamedTuple):
    title: str
    category: str
    fields: dict[str, str] = {}  # standard fields of the category, by id
    website: str = ""


class Use(NamedTuple):
    """One place that says something about an entry. ``title`` empty: it is no reason to name it after this."""
    subject: str = ""
    what: str = ""
    extra: str = ""  # tells two with the same title apart
    category: str = ""
    username: str = ""
    url: str = ""
    host: str = ""
    port: str = ""
    database: str = ""


def words(text: str) -> str:
    """``root_password`` -> ``Root password``"""
    parts = [WORDS.get(w.lower(), w) for w in re.split(r"[-_.\s]+", text) if w]
    out = " ".join(parts)
    return out[:1].upper() + out[1:]


def is_token(key: str, label: str = "") -> bool:
    """Whether an input or a name says itself that it is a token or an API key."""
    return bool(re.search(r"(^|[^a-z])(token|api[^a-z]?key)\Z", key.lower()) or
                re.search(r"\b(token|api key)\b", label, re.IGNORECASE))


def _plain(v: Any) -> str:
    """A value that is written out: no template, no reference."""
    text = str(v).strip() if isinstance(v, str | int) and not isinstance(v, bool) else ""
    return "" if "{{" in text or "${" in text or text.startswith(VAULT_REF) or "\n" in text else text


def login_name(key: str, inputs: dict[str, Any], values: dict[str, Any]) -> str:
    """The account a password input belongs to, when its neighbours say so: ``admin_password`` and ``admin_user``.
    ``inputs``: the inputs of the module or the questions of the app; ``values``: what is filled in."""
    m = re.match(r"^(?:(.+)_)?(?:password|pass)\Z", key)
    if not m:
        return ""
    label = getattr(inputs.get(key), "label", "") or ""
    if named := re.search(r"\bof (\S+@\S+|root)\Z", label.strip()):
        return named.group(1)
    stem = f"{m.group(1)}_" if m.group(1) else ""
    for other in (f"{stem}user", f"{stem}username"):
        if other in inputs:
            return _plain(values.get(other, inputs[other].default))
    if stem == "root_":
        return "root"
    mail = inputs.get(f"{stem}email")
    if mail is not None and re.search(r"\blogin\b", mail.help, re.IGNORECASE):
        return _plain(values.get(f"{stem}email", mail.default))
    return ""


def _whole_refs(value: Any) -> str:
    """The entry an input takes its whole value from."""
    if not isinstance(value, str):
        return ""
    if value.startswith(VAULT_REF):
        return value[len(VAULT_REF):]
    m = SECRET_REF_RE.fullmatch(value.strip())
    return m.group(1) if m and not m.group(2) else ""


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or ""
    except ValueError:
        return ""


class Looks:
    """The looks of all entries, asked for together because two must not have the same title."""

    def __init__(self, store: Store):
        self.store = store

    def __call__(self, entries: dict[str, dict[str, Any]]) -> dict[str, Look]:
        uses: dict[str, list[Use]] = {}
        names: dict[str, str] = {}
        for part in (self._names, self._connections, self._channels, self._certificates, self._apps, self._modules):
            try:
                for name, use in part():
                    if isinstance(use, str):
                        names[name] = use
                    else:
                        uses.setdefault(name, []).append(use)
            except Exception as e:  # noqa: BLE001 - a broken file in the workspace: that part is not known then
                log.warning("1Password: titles and types without %s (%s)", part.__name__.strip("_"), type(e).__name__)
        extra = {n: next((u.extra for u in found if u.extra), "") for n, found in uses.items()}
        return distinct({n: (look_of(e, uses.get(n, []), names), extra.get(n, "")) for n, e in entries.items()})

    def _names(self) -> Iterator[tuple[str, str]]:
        """What the first part of a name stands for: the products Proxer knows, by their id."""
        yield from ((m.id, m.name) for m in self.store.modules().values())
        yield from ((t, c.label) for t, c in provider_types().items())
        yield from ((a.id, a.name) for a in self.store.list_apps() if a.name)

    def _connections(self) -> Iterator[tuple[str, Use]]:
        types = provider_types()
        for c in self.store.list_integrations():
            cls, name = types.get(c.type), c.credentials.secret
            if not cls or not name:
                continue
            user = c.credentials.username or ""
            token = cls.secret_is(user) == "token"
            own = c.name if c.name and c.name.lower() not in (c.id, c.type) else cls.label
            yield name, Use(own, f"Proxer {'API token' if token else 'access'}", c.id, TOKEN if token else LOGIN,
                            user, "" if token else c.endpoint, _host(c.endpoint))

    def _channels(self) -> Iterator[tuple[str, Use]]:
        for ch in self.store.load_settings().notifications:
            for name in channel_secrets(ch):
                use = Use(ch.name, "Notifications", ch.type)
                if ch.type == "smtp":
                    use = use._replace(category=LOGIN, username=ch.username or "", what="Mail login")
                elif ch.type == "telegram":
                    use = use._replace(category=TOKEN, what="Bot token")
                elif name == getattr(ch, "token_secret", None) or (ch.type == "ntfy" and name == ch.secret):
                    use = use._replace(category=TOKEN, what="Access token", host=_host(getattr(ch, "url", "")))
                yield name, use

    def _certificates(self) -> Iterator[tuple[str, Use]]:
        for c in self.store.list_certificates():
            yield c.secret_name, Use(c.domains[0], "Certificate", c.id)

    def _apps(self) -> Iterator[tuple[str, Use]]:
        for app in self.store.list_apps():
            found = self.store.get_set(app.set, app.version)
            spec = found.spec if found else None
            subject = app.name or (spec.name if spec else words(app.id))
            keys = spec.secret_keys if spec else []
            url, values = "", dict(app.values)
            if spec:
                try:
                    url = appsets.address_of(spec, app, self.store)["url"]
                except appsets.AppSetError as e:
                    log.debug("1Password: no address of the app %s (%s)", app.id, type(e).__name__)
            for key in keys:
                asked = spec.ask.get(key) if spec else None
                if asked is not None and asked.type != "secret":
                    continue
                ref = _whole_refs(app.values.get(key))
                user = login_name(key, spec.ask if spec else {}, values)
                token = is_token(key, asked.label if asked else "")
                use = Use(subject if not ref else "", _label(key, asked), app.id, TOKEN if token else "", user,
                          url if re.search(r"(^|_)password\Z", key) else "")
                if key == appsets.DB_PASSWORD and spec and spec.needs.database:
                    use = use._replace(**self._database(app, spec.needs.database))
                yield ref or appsets.secret_name(app.id, key), use

    def _database(self, app: Any, need: Any) -> dict[str, str]:
        """An app's own database: the same rules as appsets._database, without the host of one in a container."""
        choice = app.needs.database or need.choice()
        name = app.id.replace("-", "_")
        out = {"category": DATABASE, "username": name, "database": name}
        if choice and choice.use != "bundled":
            machine = choice.machine or app.machine
            port = choice.port or appsets.DB_PORTS[choice.engine or need.engine[0]]
            out |= {"host": self.store.address_of(machine) or machine, "port": str(port)}
        return out

    def _modules(self) -> Iterator[tuple[str, Use]]:
        modules = self.store.modules()
        for vm in self.store.list_machines():
            kind = "host" if isinstance(vm, Host) else "vm"
            for m in vm.modules:
                yield from self._module(modules, m, vm.name, vm.name, kind)
        for m in self.store.load_baseline().modules:
            yield from self._module(modules, m, BASELINE_SECRETS, "baseline", "")
        for app in self.store.list_apps():  # what its modules say about a secret the app passes on
            try:
                parts = self.store.app_modules(app).own
            except appsets.AppSetError:
                continue
            for p in parts:
                yield from self._module(modules, p.module, "", p.machine, "app")
        for job in self.store.list_jobdefs():
            for m in [m for stage in job.stages for step in stage.steps for m in step.modules or []]:
                yield from self._module(modules, m, f"{JOB_SECRETS}{job.id}", f"job {job.id}", "")

    def _module(self, modules: dict[str, Module], sel: Any, scope: str, place: str, kind: str
                ) -> Iterator[tuple[str, Use]]:
        m = modules.get(sel.id)
        if m is None:
            return
        for key, spec in m.inputs.items():
            if spec.type != "secret":
                continue
            ref = _whole_refs(sel.inputs.get(key))
            if not ref and not scope:
                continue
            subject = f"{m.name}{f' {sel.instance}' if sel.instance else ''} ({place})"
            use = Use("" if ref else subject, _label(key, spec), "", TOKEN if is_token(key, spec.label) else "",
                      login_name(key, m.inputs, sel.inputs))
            db = DATABASES.get(sel.id)
            if db and key == db[2]:
                filled = {k: _plain(sel.inputs.get(k, i.default)) for k, i in m.inputs.items()}
                name, user = filled.get(db[0], ""), filled.get(db[1], "")
                if sel.id.endswith("-database"):
                    name = user = name.replace("-", "_")
                if name and user:
                    use = use._replace(category=DATABASE, username=user, database=name,
                                       port=filled.get("port") or str(db[3]),
                                       host=(self.store.address_of(place) or place) if kind else "")
            yield ref or f"{INPUTS_PREFIX}{scope}/{sel.key.replace('@', '/', 1)}/{key}", use


def _label(key: str, spec: Any) -> str:
    """The name of an input: its label when it says more than "Password", and is short."""
    label = (getattr(spec, "label", "") or "").strip()
    return label if label and len(label) <= 40 else words(key)


def look_of(e: dict[str, Any], uses: list[Use], names: dict[str, str] | None = None) -> Look:
    def agreed(field: str) -> str:
        """Several places that say different things say nothing."""
        said = {getattr(u, field) for u in uses} - {""}
        return said.pop() if len(said) == 1 else ""

    named = next((u for u in uses if u.subject), None)
    title = f"{named.subject} – {named.what}" if named else title_of(e["name"], names or {})
    own_user = str((e.get("fields") or {}).get("user") or "")
    user = own_user or agreed("username")
    kind, category = e["kind"], NEUTRAL.get(e["kind"], NOTE)
    if kind == "ssh-key":
        category = SSH_KEY if ssh_key(e["value"]) else NOTE
    elif kind in NEUTRAL:
        said = agreed("category")
        if said:
            category = said
        elif kind == "password" and is_token(e["name"].rsplit("/", 1)[-1]):
            category = TOKEN
        elif kind == "password" and user:
            category = LOGIN
    known = {"username": user, "hostname": agreed("host"), "port": agreed("port"), "database": agreed("database")}
    return Look(title[:MAX_TITLE], category, {k: known[k] for k in STANDARD.get(category, {}) if known[k]},
                agreed("url") if category == LOGIN else "")


def title_of(name: str, names: dict[str, str]) -> str:
    """A name somebody chose, in words: ``shop/api-token`` -> ``Shop – API token``."""
    if owner := owner_of(name):  # an input of something that is not there any more
        parts = [owner.removeprefix(appsets.APP_SECRETS).removeprefix(JOB_SECRETS).lstrip("_"), *name.split("/")[2:]]
    else:
        parts = name.split("/")
    first = names.get(parts[0]) or words(parts[0])
    rest = ", ".join(words(p) for p in parts[1:])
    return (f"{first} – {rest}" if rest else first) or name


def distinct(looks: dict[str, tuple[Look, str]]) -> dict[str, Look]:
    """No two with the same title: what tells them apart goes behind it, in the end the name in Proxer."""
    out = {n: look for n, (look, _) in looks.items()}
    for how in (lambda n: looks[n][1], lambda n: n):
        groups: dict[str, list[str]] = {}
        for n, look in out.items():
            groups.setdefault(look.title.lower(), []).append(n)
        for group in groups.values():
            if len(group) > 1:
                for n in group:
                    if more := how(n):
                        out[n] = out[n]._replace(title=f"{looks[n][0].title} ({more})")
    return out


def plain(look: Look, kind: str) -> Look:
    """The same title on the neutral type, without what only another one has a field for."""
    category = NEUTRAL.get(kind, NOTE)
    return Look(look.title, category, {k: v for k, v in look.fields.items() if k in STANDARD.get(category, {})},
                look.website if category in WEBSITES else "")


# --- SSH keys ---------------------------------------------------------------------------------------------
def ssh_key(text: str) -> Any | None:
    """The private key in ``text`` when 1Password takes it as an SSH key: not encrypted, Ed25519 or RSA."""
    if "PRIVATE KEY-----" not in text:
        return None
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric import ed25519, rsa

    load = ser.load_ssh_private_key if "BEGIN OPENSSH" in text else ser.load_pem_private_key
    try:
        key = load(text.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        return None
    good = isinstance(key, ed25519.Ed25519PrivateKey) or (isinstance(key, rsa.RSAPrivateKey) and key.key_size >= 2048)
    return key if good else None


def _bytes(key: Any) -> bytes:
    from cryptography.hazmat.primitives import serialization as ser

    return key.private_bytes(ser.Encoding.DER, ser.PrivateFormat.PKCS8, ser.NoEncryption())


def same_key(a: str, b: str) -> bool:
    """1Password writes an SSH key in a form of its own: the same key all the same?"""
    one, two = ssh_key(a), ssh_key(b)
    return one is not None and two is not None and _bytes(one) == _bytes(two)


def openssh(text: str) -> str:
    """A key from 1Password in the form every ssh reads."""
    from cryptography.hazmat.primitives import serialization as ser

    key = ssh_key(text) if "BEGIN PRIVATE KEY" in text else None
    return text if key is None else key.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.OpenSSH,
                                                      ser.NoEncryption()).decode()


def by_name(entries: dict[str, dict[str, Any]]) -> dict[str, Look]:
    """Without a workspace to ask: from the names and kinds alone."""
    return distinct({n: (look_of(e, []), "") for n, e in entries.items()})
