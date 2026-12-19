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
