"""The host installer (install/proxer.sh): where it downloads the in-container installer from."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "install" / "proxer.sh"
DEFAULT = "https://github.com/Bernotese/proxer.git"


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{.*?^\}}$", SCRIPT.read_text(), re.M | re.S)
    assert match, name
    return match.group(0)


def _raw(repo: str = DEFAULT, version: str = "", ref: str = "", given: str = "") -> str:
    """PROXER_RAW as set_raw works it out for these settings."""
    script = "\n".join([
        "set -Eeuo pipefail", _function("raw_base"), _function("set_raw"),
        'DEFAULT_REPO="$1" REPO_URL="$2" PROXER_VERSION="$3" PROXER_REF="$4" RAW_GIVEN="$5" RAW_REF=main',
        "set_raw", 'echo "$PROXER_RAW"',
    ])
    done = subprocess.run(["bash", "-c", script, "bash", DEFAULT, repo, version, ref, given],
                          capture_output=True, text=True, check=True)
    return done.stdout.strip()


@pytest.mark.parametrize(("settings", "raw"), [
    ({}, "https://raw.githubusercontent.com/Bernotese/proxer/main"),
    ({"version": "0.10.0"}, "https://raw.githubusercontent.com/Bernotese/proxer/v0.10.0"),
    ({"version": "v0.11.0"}, "https://raw.githubusercontent.com/Bernotese/proxer/v0.11.0"),
    ({"version": "latest", "ref": "feature/x"}, "https://raw.githubusercontent.com/Bernotese/proxer/feature/x"),
    ({"repo": "https://github.com/someone/fork"}, "https://raw.githubusercontent.com/someone/fork/main"),
    ({"repo": "https://github.com/someone/fork.git/"}, "https://raw.githubusercontent.com/someone/fork/main"),
    ({"repo": "https://git.example.org/team/proxer.git"}, "https://git.example.org/team/proxer/raw/main"),
    ({"repo": "/srv/git/proxer"}, "https://raw.githubusercontent.com/Bernotese/proxer/main"),
    ({"given": "https://mirror.example.org/proxer"}, "https://mirror.example.org/proxer"),
])
def test_raw_address(settings: dict[str, str], raw: str):
    assert _raw(**settings) == raw


def test_default_repository_and_one_liner_are_on_github():
    text = SCRIPT.read_text()
    assert f'DEFAULT_REPO="{DEFAULT}"' in text
    assert "https://raw.githubusercontent.com/Bernotese/proxer/main/install/proxer.sh" in text


def test_no_other_forge_is_built_in():
    text = SCRIPT.read_text()
    for leftover in ("/-/raw", "api/v4", "PRIVATE-TOKEN", "oauth2:"):
        assert leftover not in text


# --- the in-container installer (install/proxer-install.sh) -----------------------------------

INSTALL = SCRIPT.with_name("proxer-install.sh")


def _install_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{.*?(^\}}| \}})$", INSTALL.read_text(), re.M | re.S)
    assert match, name
    return match.group(0)


def _capabilities(tls: str, https: str, http: str) -> list[str]:
    """What service_capabilities writes into proxer.service for these ports."""
    script = "\n".join([
        "set -Eeuo pipefail", _install_function("serve_port"), _install_function("low_port"),
        _install_function("service_capabilities"),
        'PROXER_TLS="$1" PROXER_HTTPS_PORT="$2" PROXER_PORT="$3"', "service_capabilities",
    ])
    done = subprocess.run(["bash", "-c", script, "bash", tls, https, http], capture_output=True, text=True, check=True)
    return done.stdout.splitlines()


NO_CAPABILITY = ["CapabilityBoundingSet="]
BIND_LOW_PORTS = ["CapabilityBoundingSet=CAP_NET_BIND_SERVICE", "AmbientCapabilities=CAP_NET_BIND_SERVICE"]


@pytest.mark.parametrize(("tls", "https", "http", "lines"), [
    ("yes", "8443", "8080", NO_CAPABILITY),
    ("yes", "443", "80", BIND_LOW_PORTS),       # the service user cannot bind these without it
    ("yes", "443", "8080", BIND_LOW_PORTS),
    ("yes", "8443", "80", BIND_LOW_PORTS),      # the redirect to HTTPS
    ("yes", "1023", "8080", BIND_LOW_PORTS),
    ("yes", "1024", "8080", NO_CAPABILITY),
    ("no", "443", "8080", NO_CAPABILITY),       # without TLS the HTTPS port is not used
    ("no", "8443", "80", BIND_LOW_PORTS),
])
def test_service_may_bind_a_port_below_1024_only_when_it_listens_on_one(tls, https, http, lines):
    assert _capabilities(tls, https, http) == lines


def test_service_unit_takes_its_capabilities_from_the_ports():
    unit = _install_function("install_service")
    assert "$(service_capabilities)" in unit
    assert "CapabilityBoundingSet=" not in unit.replace("$(service_capabilities)", "")
    assert "User=$SVC_USER" in unit  # not root: that is why the capability is needed


def test_a_service_that_does_not_come_up_shows_its_state_and_log(tmp_path: Path):
    """The installer prints the unit state and the journal itself; nobody has to ask for them."""
    stubs = "\n".join([
        "curl() { printf 000; return 7; }", "sleep() { :; }",
        'systemctl() { echo "STATUS $*"; return 3; }',
        'journalctl() { echo "JOURNAL $*"; echo "error while attempting to bind on address (\'0.0.0.0\', 443)"; }',
        'msg_ok() { echo "OK $1"; }', 'msg_error() { echo "ERROR $1" >&2; }',
    ])
    script = "\n".join([
        "set -Eeuo pipefail", stubs, _install_function("serve_port"), _install_function("wait_healthy"),
        "PROXER_TLS=yes PROXER_HTTPS_PORT=443 PROXER_PORT=80", "wait_healthy", "echo not reached",
    ])
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, cwd=tmp_path)
    assert done.returncode == 1
    assert "not reached" not in done.stdout
    assert "ERROR Proxer did not come up on https port 443" in done.stderr
    assert "STATUS status proxer.service" in done.stderr
    assert "JOURNAL -u proxer.service -n 50" in done.stderr
    assert "error while attempting to bind on address" in done.stderr
