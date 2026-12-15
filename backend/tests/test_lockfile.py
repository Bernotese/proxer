"""backend/requirements.lock covers what pyproject.toml asks for (CI's backend:lock compares it
with a fresh `make lock`; this catches a forgotten update without the network)."""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

BACKEND = Path(__file__).parent.parent


def _locked() -> dict[str, tuple[str, int]]:
    """name -> (version, number of hashes)."""
    out: dict[str, tuple[str, int]] = {}
    name = None
    for line in (BACKEND / "requirements.lock").read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9._-]+)==([^ ;\\]+)", line)
        if m:
            name = canonicalize_name(m.group(1))
            out[name] = (m.group(2), 0)
        elif name and line.strip().startswith("--hash=sha256:"):
            out[name] = (out[name][0], out[name][1] + 1)
    return out


def test_lockfile_pins_every_dependency_with_hashes():
    locked = _locked()
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text())
    wanted = [Requirement(r) for r in project["project"]["dependencies"]]
    wanted += [Requirement(r) for r in project["build-system"]["requires"]]
    wanted += [Requirement(line) for line in (BACKEND / "requirements-build.in").read_text().splitlines()
               if line.strip() and not line.startswith("#")]
    for req in wanted:
        name = canonicalize_name(req.name)
        assert name in locked, f"{req} is not in requirements.lock: run `make lock`"
        assert req.specifier.contains(locked[name][0], prereleases=True), \
            f"requirements.lock has {name} {locked[name][0]}, pyproject.toml wants {req}: run `make lock`"
    assert all(n for _, n in locked.values()), "an entry without hashes"
    assert "proxer" not in locked  # the package itself is installed from the source with --no-deps


def test_installer_installs_from_the_lockfile():
    script = (BACKEND.parent / "install" / "proxer-install.sh").read_text()
    assert "--require-hashes" in script and "requirements.lock" in script and "--no-deps" in script
    assert "npm ci" in script


def test_installer_links_the_commands_where_pct_enter_finds_them():
    """`pct enter` gives a shell whose PATH has no /usr/local/bin: `proxer` must be in /usr/bin too."""
    text = (BACKEND.parent / "install" / "proxer-install.sh").read_text()
    assert "for cmd in proxer proxer-update; do" in text
    assert 'ln -sfn "/usr/local/bin/$cmd" "/usr/bin/$cmd"' in text
