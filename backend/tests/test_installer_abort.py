"""An update of Proxer that ends before its rollback point exists changes nothing, and a rollback and an update
never run at the same time. The real main() of the installer, with its paths moved into a folder of the test."""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import signal
import subprocess
import tarfile
import time
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[2] / "install"
UI = "opt/proxer/src/backend/proxer/static/index.html"
ENV = {k: v for k, v in os.environ.items() if not k.startswith("PROXER_")} | {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}


def moved(name: str, root: Path) -> str:
    """The script with everything it writes below ``root``."""
    text = (INSTALL / name).read_text()
    return re.sub(
        r"(?<![\w$}.~/])/(opt|etc|run|var/lib|usr/local|usr/bin/proxer|mnt|root)(?=/|-|\b)", rf"{root}/\1", text)


def git(folder: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", folder, *args], env=ENV, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class Installed:
    """An installed Proxer with the web UI "old", and a newer version of the source to fetch, whose UI is "new"."""

    def __init__(self, root: Path):
        self.root = root
        for d in ("etc/proxer", "etc/systemd/system", "var/lib/proxer/workspace", "run", "usr/local/bin", "usr/bin",
                  "opt/proxer/venv/bin", "bin", "tmp"):
            (root / d).mkdir(parents=True)
        (root / "etc/proxer/proxer.env").write_text("A=1\n")
        self.script("opt/proxer/venv/bin/python", "echo 0.1.0")
        origin = root / "origin"
        (origin / "install").mkdir(parents=True)
        (origin / "frontend").mkdir()
        (origin / "frontend/package.json").write_text("{}")
        (origin / ".gitignore").write_text("static/\n")
        for f in ("proxer-install.sh", "proxer-rollback.sh"):
            (origin / "install" / f).write_text(moved(f, root))
        git(root, "init", "-q", "-b", "main", origin)
        git(origin, "add", "-A")
        git(origin, "commit", "-qm", "old")
        git(root, "clone", "-q", origin, root / "opt/proxer/src")
        self.old = git(origin, "rev-parse", "HEAD")
        git(origin, "commit", "-qm", "new", "--allow-empty")
        self.new = git(origin, "rev-parse", "HEAD")
        (root / UI).parent.mkdir(parents=True)
        (root / UI).write_text("old")
        # Node.js as build_ui downloads it; vite empties the folder first and then writes it
        node = root / "node/n/bin"
        node.mkdir(parents=True)
        npm = node / "npm"
        npm.write_text("""#!/usr/bin/env bash
[[ "$1" == run ]] || exit 0
out=../backend/proxer/static
while [[ $# -gt 0 ]]; do [[ "$1" != --outDir ]] || out="$2"; shift; done
rm -rf "$out"; mkdir -p "$out"
echo half >"$out/half.js"
[[ "${CUT:-}" != build ]] || exit 1
[[ -z "${CUT_SIGNAL:-}" ]] || { kill "-$CUT_SIGNAL" "$INSTALLER"; sleep 1; }
echo new >"$out/index.html"
""")
        npm.chmod(0o755)
        for a in ("x64", "arm64"):
            with tarfile.open(root / f"node/node-linux-{a}.tar.xz", "w:xz") as tar:
                tar.add(root / "node/n", arcname="n")
        (root / "node/SHASUMS256.txt").write_text("".join(
            f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted((root / "node").glob("*.xz"))))
        self.script("bin/curl", f'cp "{root}/node/${{4##*/}}" "$3"')
        self.script("bin/id", "echo 0")
        self.script("bin/systemctl", f'echo "$*" >>"{root}/calls"')
        self.script("bin/tar", '[[ "${CUT:-}" != point || "$*" != *files.tar.gz* ]] || '
                               '{ echo part >"$2"; echo "No space left on device" >&2; exit 2; }\n'
                               '[[ "${CUT:-}" != kill || "$*" != *files.tar.gz* ]] || '
                               '{ echo part >"$2"; kill -KILL "$INSTALLER"; exit 1; }\n'
                               'exec /usr/bin/tar "$@"')

    def script(self, name: str, body: str) -> None:
        (self.root / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (self.root / name).chmod(0o755)

    def update(self, last: str = ":", **env: str) -> subprocess.CompletedProcess[str]:
        run = self.start(last, subprocess.PIPE, **env)
        out, err = run.communicate(timeout=60)
        return subprocess.CompletedProcess(run.args, run.returncode, out, err)

    def start(self, last: str, out: int, **env: str) -> subprocess.Popen[str]:
        """The installer from the start to its rollback point and the step after it, then ``last``."""
        lib = self.root / "i.sh"
        lib.write_text(moved("proxer-install.sh", self.root))
        steps = ("install_packages create_user configure set_admin_password install_service wait_healthy "
                 "setup_backup_passphrase install_backup_timer install_self_update prepare_ai install_ai "
                 "protect_restore_net check_storage_mount motd show_backup_passphrase")
        script = "\n".join([
            f"PROXER_INSTALL_LIB=1 source '{lib}'", "export INSTALLER=$$",
            *(f"{s}() {{ :; }}" for s in steps.split()),
            f"install_app() {{ {last}; }}", "main"])
        return subprocess.Popen(
            ["bash", "-c", script], stdout=out, stderr=out, text=True,
            env=ENV | env | {"PATH": f"{self.root}/bin:{ENV['PATH']}", "TMPDIR": str(self.root / "tmp"),
                             "PROXER_REPO": f"file://{self.root}/origin", "PROXER_REF": "main"})

    @property
    def ui(self) -> dict[str, str]:
        return {p.name: p.read_text().strip() for p in (self.root / UI).parent.iterdir()}

    @property
    def note(self) -> str:
        """The installed commit, while an update is under way."""
        return git(self.root / "opt/proxer/src", "for-each-ref", "refs/proxer")

    @property
    def point(self) -> str:
        """What the web UI reads after an update that was cut off."""
        f = self.root / "var/lib/proxer-update/point"
        return f.read_text().strip() if f.exists() else ""

    @property
    def points(self) -> list[Path]:
        return sorted(p for p in (self.root / "var/lib/proxer-rollback").glob("*") if p.name[0] != ".")

    def saved_ui(self) -> str:
        with tarfile.open(self.points[-1] / "files.tar.gz") as tar:
            f = tar.extractfile(f"{str(self.root)[1:]}/{UI}")
            assert f
            return f.read().decode().strip()


@pytest.fixture
def box(tmp_path: Path) -> Installed:
    return Installed(tmp_path)


def test_an_update_replaces_the_ui_and_saves_the_old_one(box: Installed):
    done = box.update()
    assert done.returncode == 0, done
    assert box.ui == {"index.html": "new", "half.js": "half"}
    assert box.saved_ui() == "old"
    assert git(box.root / "opt/proxer/src", "rev-parse", "HEAD") == box.new
    assert f"commit={box.old}" in (box.points[-1] / "meta").read_text()


@pytest.mark.parametrize("cut", [{"CUT": "build"}, {"CUT": "point"}, {"CUT_SIGNAL": "TERM"}, {"CUT_SIGNAL": "HUP"}])
def test_an_update_that_ends_before_the_rollback_point_changes_nothing(box: Installed, cut: dict[str, str]):
    done = box.update(**cut)
    assert done.returncode != 0, done
    assert box.ui == {"index.html": "old"}, done
    assert git(box.root / "opt/proxer/src", "rev-parse", "HEAD") == box.old
    assert box.points == [] and box.note == "" and box.point == ""
    assert [p.name for p in (box.root / "tmp").iterdir() if p.is_dir()] == []  # Node.js is large
    # and the next one saves the version that ran
    assert box.update().returncode == 0
    assert box.saved_ui() == "old"
    assert f"commit={box.old}" in (box.points[-1] / "meta").read_text()


@pytest.mark.parametrize("cut", [{"CUT_SIGNAL": "KILL"}, {"CUT": "kill"}])
def test_a_power_loss_before_the_rollback_point(box: Installed, cut: dict[str, str]):
    """Nothing runs any more that could tidy up: the web UI that is served is the old one all the same, and a rollback
    point that is not complete is none."""
    assert box.update(**cut).returncode == -9
    assert box.ui == {"index.html": "old"}
    assert box.points == [] and box.point == ""
    assert box.update().returncode == 0
    assert box.saved_ui() == "old"
    assert [p.name for p in (box.root / "var/lib/proxer-rollback").iterdir()] == [box.points[-1].name]
    # the source had moved already: the commit of the point is the installed one all the same
    assert f"commit={box.old}" in (box.points[-1] / "meta").read_text()
    assert box.note == ""


def test_the_rollback_of_a_failed_update_puts_the_ui_back(box: Installed):
    """The installer calls proxer-rollback while it holds the lock of both."""
    box.script("bin/sleep", ":")
    done = box.update(last="false")
    assert done.returncode != 0 and "Proxer runs as before the update" in done.stdout, done
    assert box.ui == {"index.html": "old"} and box.note == ""
    assert box.point == f"- {box.points[-1].name} undone"
    assert git(box.root / "opt/proxer/src", "rev-parse", "HEAD") == box.old


def test_a_terminal_that_is_gone_does_not_keep_an_update_from_going_back(box: Installed):
    """The connection breaks after the rollback point: every line the installer writes from then on is an error."""
    box.script("bin/sleep", "/usr/bin/sleep 0.05")
    master, slave = os.openpty()
    run = box.start(f"touch '{box.root}/ready'; while :; do sleep 1; done", slave)
    os.close(slave)
    for _ in range(600):
        if (box.root / "ready").exists():
            break
        time.sleep(0.05)
    os.close(master)
    run.send_signal(signal.SIGHUP)
    assert run.wait(timeout=60) == 129
    assert box.ui == {"index.html": "old"}
    assert (box.root / "calls").read_text().splitlines()[-1].startswith("is-active")


@pytest.mark.parametrize("way", ["tarball", "to git"])
def test_an_update_that_replaces_the_whole_source_folder(box: Installed, way: str):
    src = box.root / "opt/proxer/src"
    env = {}
    if way == "tarball":
        tarball = box.root / "s.tgz"
        subprocess.run(["tar", "-czf", tarball, "-C", box.root / "origin", "--exclude=.git", "."], check=True)
        env["PROXER_SOURCE_TARBALL"] = str(tarball)
    else:  # installed from a checkout, now from the repository
        subprocess.run(["rm", "-rf", src / ".git"], check=True)
    (src / "installed").write_text("")
    for cut, last in (({"CUT": "build"}, ":"), ({"CUT_SIGNAL": "KILL"}, ":"), ({}, "false")):
        box.script("bin/sleep", ":")
        assert box.update(last=last, **env, **cut).returncode != 0
        assert box.ui == {"index.html": "old"}
        if cut != {"CUT_SIGNAL": "KILL"}:  # after a power loss the next run puts it back
            assert (src / "installed").exists() and (src / ".git").exists() == (way == "tarball")
    done = box.update(**env)
    assert done.returncode == 0, done
    assert box.ui["index.html"] == "new" and box.saved_ui() == "old"
    assert not (src / "installed").exists() and (src / ".git").exists() == (way == "to git")
    assert sorted(p.name for p in src.parent.iterdir()) == ["rollback-points", "src", "venv"]


def test_an_update_after_one_that_was_cut_off_after_its_rollback_point(box: Installed):
    """The half installed Proxer is what the next point saves, as it is. The good one stays, however few are kept."""
    assert box.update(last='kill -KILL "$INSTALLER"', PROXER_UPDATE_RUN="7").returncode == -9
    good = box.points[-1]
    assert box.point == f"7 {good.name}"
    assert box.ui["index.html"] == "new" and box.note == ""
    time.sleep(1)  # the names of the points are seconds
    assert box.update(last='kill -KILL "$INSTALLER"', PROXER_ROLLBACK_KEEP="1").returncode == -9
    assert f"commit={box.new}" in (box.points[-1] / "meta").read_text() and box.saved_ui() == "new"
    assert good in box.points and len(box.points) == 2
    assert box.point == f"- {box.points[-1].name}"
    box.script("bin/sleep", ":")
    assert rollback(box, good.name).returncode == 0
    assert box.ui == {"index.html": "old"}
    assert git(box.root / "opt/proxer/src", "rev-parse", "HEAD") == box.old
    # an update that gets to its end makes room again
    time.sleep(1)
    assert box.update(PROXER_ROLLBACK_KEEP="1").returncode == 0
    assert box.points == [p for p in box.points if p != good] and len(box.points) == 1


@pytest.mark.parametrize("runs", [False, True])
def test_going_back_after_an_update_that_was_repeated(box: Installed, runs: bool):
    """The point of a half installed Proxer is kept for its data, but proxer-rollback takes the one before it. When the
    new version was installed and runs, although its update was cut off, the next point is as good as any other."""
    assert box.update(last='kill -KILL "$INSTALLER"', PROXER_UPDATE_RUN="7").returncode == -9
    good = box.points[-1]
    box.script("bin/sleep", ":")
    if runs:
        meta = good / "meta"
        meta.write_text(re.sub("target=.*", "target=v0.1.0", meta.read_text()))
        curl = (box.root / "bin/curl").read_text().split("\n", 1)[1]
        box.script("bin/curl", f'[[ "$*" != *127.0.0.1* ]] || {{ echo 200; exit 0; }}\n{curl}')
    box.script("bin/systemctl", f'[[ "$1" != is-active || ! -e "{box.root}/dead" ]]')
    if not runs:
        (box.root / "dead").touch()
    time.sleep(1)  # the names of the points are seconds
    failed = box.update(last="false")
    assert failed.returncode != 0 and (f"proxer-rollback {good.name}" in failed.stdout) != runs, failed
    (box.root / "dead").unlink(missing_ok=True)
    time.sleep(1)
    assert box.update().returncode == 0
    last = box.points[-1]
    assert box.point == f"- {last.name} done"
    listed = (box.root / "opt/proxer/rollback-points").read_text()
    assert good.name in listed and (last.name in listed) == runs
    shown = rollback(box, "--list").stdout.splitlines()
    assert ("half installed" in shown[-1]) != runs and "half installed" not in shown[0]
    assert rollback(box).returncode == 0
    assert box.ui["index.html"] == ("new" if runs else "old") and box.point == f"- {last.name} undone"


def test_a_rollback_says_where_it_goes(box: Installed):
    """And that the point is from an earlier update, when the last one was cut off before it had its own."""
    assert box.update().returncode == 0
    saved = re.search(r"created=(.*)", (box.points[-1] / "meta").read_text())[1]

    def ask() -> str:
        done = subprocess.run(["bash", box.root / "opt/proxer/src/install/proxer-rollback.sh"], input="n\n", text=True,
                              capture_output=True, timeout=60, env=ENV | {"PATH": f"{box.root}/bin:{ENV['PATH']}"})
        assert done.returncode != 0 and "nothing was changed" in done.stderr, done
        assert "to Proxer 0.1.0" in done.stdout and saved in done.stdout
        return done.stdout

    assert "earlier update" not in ask()
    assert box.update(CUT_SIGNAL="KILL").returncode == -9
    assert "This rollback point is from an earlier update" in ask()


def test_a_second_installer_that_took_over_leaves_the_source_of_the_first(box: Installed):
    """An installer from before the lock hands over while another update builds."""
    src = box.root / "opt/proxer/src"
    git(src, "fetch", "-q")
    git(src, "reset", "-q", "--hard", box.new)
    with open(box.root / "run/proxer-install.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert box.update(PROXER_INSTALLER_REEXEC="1", PROXER_PREV_COMMIT=box.old).returncode != 0
    assert git(src, "rev-parse", "HEAD") == box.new


def rollback(box: Installed, *name: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", box.root / "opt/proxer/src/install/proxer-rollback.sh", "--yes", "--no-backup",
                           *name],
                          capture_output=True, text=True, timeout=60,
                          env=ENV | {"PATH": f"{box.root}/bin:{ENV['PATH']}"})


def test_an_update_and_a_rollback_do_not_run_at_the_same_time(box: Installed):
    box.script("bin/sleep", ":")
    assert box.update().returncode == 0
    (box.root / "calls").unlink()
    with open(box.root / "run/proxer-install.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        done = rollback(box)
        assert done.returncode != 0 and "is running already" in done.stderr, done
        again = box.update()
        assert again.returncode != 0 and "is running already" in again.stderr, again
        assert not (box.root / "calls").exists() and box.ui["index.html"] == "new"
    done = rollback(box)
    assert done.returncode == 0, done
    assert box.ui == {"index.html": "old"}
