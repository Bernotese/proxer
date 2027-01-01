"""The check before an update of Proxer itself (proxer/updatecheck.py, GET /api/update): it only reads."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import httpx
import pytest
from test_api import env  # noqa: F401 - pytest fixture
from test_installer import _install_function

from proxer.config import DOCS_SITE
from proxer.updatecheck import ASKED_SECONDS, Paths, UpdateCheck, github_repo, read_rollback, repo_label

REPO = "https://github.com/Bernotese/proxer.git"
WRAPPER = """#!/usr/bin/env bash
# Update Proxer (workspace, settings and secrets are kept). This install follows: {follows}.
set -euo pipefail
touch "{marker}"
if [[ -z "${{PROXER_VERSION:-}}" && -z "${{PROXER_REF:-}}" ]]; then export {follow}; fi
exec bash /run/proxer-update.sh
"""
NOTES = ("## What's Changed\n"
         "* Disk layout: data disks by @someone in https://github.com/Bernotese/proxer/pull/11\n"
         "* License: Apache License 2.0 by @someone in https://github.com/Bernotese/proxer/pull/9\n\n"
         "**Full Changelog**: https://github.com/Bernotese/proxer/compare/v0.11.2...v0.12.0\n")


class Install:
    """An install as the installer leaves it, in a temporary directory."""

    def __init__(self, tmp: Path, *, follow: str = "PROXER_VERSION=latest", git: bool = True, repo: str = REPO,
                 tags: tuple[str, ...] = ("v0.11.2", "v0.12.0", "v0.12.1", "v0.13.0", "nightly"),
                 offline: bool = False, releases: bool = True, installed: str = "0.12.0"):
        self.marker = tmp / "update-was-started"
        self.paths = Paths(src=tmp / "opt" / "src", wrapper=tmp / "bin" / "proxer-update",
                           rollback_list=tmp / "opt" / "rollback-points", rollback_dir=tmp / "rollback",
                           data=tmp / "data")
        (self.paths.src / "install").mkdir(parents=True)
        (self.paths.src / "install" / "proxer-install.sh").write_text("#!/bin/bash\n")
        self.paths.data.mkdir()
        if git:
            (self.paths.src / ".git").mkdir()
            (self.paths.src / ".git" / "config").write_text(
                f'[core]\n\tbare = false\n[remote "origin"]\n\turl = {repo}\n\tfetch = +refs/heads/*\n')
            (self.paths.src / ".git" / "HEAD").write_text("9020b8d" + "0" * 33 + "\n")
            self.paths.wrapper.parent.mkdir()
            self.paths.wrapper.write_text(WRAPPER.format(follows="x", follow=follow, marker=self.marker))
            self.paths.wrapper.chmod(0o755)
        self.tags, self.offline, self.releases = tags, offline, releases
        self.git_calls: list[list[str]] = []
        self.http_calls: list[str] = []
        self.clock = 0.0
        self.check = UpdateCheck(paths=self.paths, installed=installed, run_git=self.run_git,
                                 transport=httpx.MockTransport(self.http), now=lambda: self.clock)

    def run_git(self, args: list[str], cwd: Path) -> str:
        self.git_calls.append(args)
        assert cwd == self.paths.src
        if self.offline:
            raise RuntimeError("git ls-remote failed")
        return "".join(f"{i:040x}\trefs/tags/{t}\n" for i, t in enumerate(self.tags))

    def http(self, request: httpx.Request) -> httpx.Response:
        self.http_calls.append(str(request.url))
        if not self.releases:
            raise httpx.ConnectError("no route", request=request)
        return httpx.Response(200, json=[
            {"tag_name": t, "name": f"Proxer {t[1:]}", "published_at": "2026-12-20T10:54:45Z",
             "html_url": f"https://github.com/Bernotese/proxer/releases/tag/{t}", "body": NOTES}
            for t in self.tags if t.startswith("v")] + [{"tag_name": "v9.9.9", "draft": True}])


def test_update_available(tmp_path: Path):
    i = Install(tmp_path)
    before = i.check.status()
    assert i.git_calls == [] and i.http_calls == []           # nothing leaves the container unasked
    assert before["installed"] == {"version": "0.12.0", "commit": "9020b8d00000"}
    assert before["source"] == {"kind": "git", "repo": REPO}
    assert before["follows"] == {"kind": "latest", "value": None}
    assert before["target"]["state"] == "unknown" and "Check for updates" in before["target"]["detail"]
    assert before["remote"] == {"checked": False, "ok": False, "at": None, "error": None, "latest": None,
                                "possible": True}

    s = i.check.status(lookup=True)
    assert i.git_calls == [["-c", f"safe.directory={i.paths.src}", "ls-remote", "--tags", "--refs", "origin", "v*"]]
    assert s["remote"]["ok"] and s["remote"]["latest"] == "0.13.0"
    assert s["target"]["version"] == "0.13.0" and s["target"]["state"] == "update"
    changes = s["changes"]
    assert changes["available"] and [r["version"] for r in changes["releases"]] == ["0.13.0", "0.12.1"]
    assert changes["releases"][0]["sections"] == [{"title": "What's Changed", "items": [
        {"text": "Disk layout: data disks", "item": True}, {"text": "License: Apache License 2.0", "item": True}]}]
    assert changes["breaking"]["state"] == "none" and changes["breaking"]["items"] == []
    assert changes["releases"][0]["url"] == "https://github.com/Bernotese/proxer/releases/tag/v0.13.0"
    assert changes["compare_url"] == "https://github.com/Bernotese/proxer/compare/v0.12.0...v0.13.0"
    assert [p["command"] for p in s["procedure"]["steps"]][1:] == ["proxer-update", "proxer-rollback"]
    assert "install/proxer.sh" in s["procedure"]["steps"][0]["command"]
    assert s["procedure"]["docs"] == DOCS_SITE + "operate/update/"


def test_the_answer_of_the_repository_is_kept_for_a_while(tmp_path: Path):
    i = Install(tmp_path)
    i.check.status(lookup=True)
    i.clock = 300
    i.check.status(lookup=True)
    assert len(i.git_calls) == 1 and len(i.http_calls) == 1
    assert i.check.status()["target"]["version"] == "0.13.0"   # and shown without asking again
    i.clock = 700
    i.check.status(lookup=True)
    assert len(i.git_calls) == 2


def test_who_asks_gets_a_new_answer(tmp_path: Path):
    i = Install(tmp_path)
    i.check.status(lookup=True, max_age=ASKED_SECONDS)
    i.tags = (*i.tags, "v0.14.0")
    i.clock = 5                                                # a double click
    assert i.check.status(lookup=True, max_age=ASKED_SECONDS)["target"]["version"] == "0.13.0"
    i.clock = 30
    assert i.check.status(lookup=True, max_age=ASKED_SECONDS)["target"]["version"] == "0.14.0"
    i.clock = 60                                               # the start of an update right after takes this answer
    assert i.check.status(lookup=True)["target"]["version"] == "0.14.0" and len(i.git_calls) == 2


def test_the_last_answer_survives_a_restart(tmp_path: Path):
    i = Install(tmp_path)
    i.check.state = tmp_path / "ws" / "releases.json"
    i.check.status(lookup=True)
    again = UpdateCheck(paths=i.paths, installed="0.12.0", run_git=i.run_git, transport=httpx.MockTransport(i.http),
                        state=i.check.state)
    assert again.status()["target"]["version"] == "0.13.0" and len(i.git_calls) == 1
    again.status(lookup=True)                              # but it is not taken as fresh
    assert len(i.git_calls) == 2
    # of another repository, or damaged: not used
    (i.paths.src / ".git" / "config").write_text('[remote "origin"]\n\turl = https://github.com/x/y.git\n')
    assert UpdateCheck(paths=i.paths, installed="0.12.0", state=i.check.state).status()["remote"]["checked"] is False
    i.check.state.write_text("{")
    assert UpdateCheck(paths=i.paths, installed="0.12.0", state=i.check.state).status()["remote"]["checked"] is False


def test_already_current(tmp_path: Path):
    i = Install(tmp_path, installed="0.13.0")
    s = i.check.status(lookup=True)
    assert s["target"] == {"version": "0.13.0", "state": "current",
                           "detail": "Proxer 0.13.0 is installed; an update installs the same version again."}
    assert s["changes"]["available"] and s["changes"]["releases"] == [] and s["changes"]["compare_url"] is None


def test_offline(tmp_path: Path):
    i = Install(tmp_path, offline=True)
    s = i.check.status(lookup=True)
    assert s["remote"]["checked"] and not s["remote"]["ok"]
    assert "could not be read" in s["remote"]["error"] and REPO in s["remote"]["error"]
    assert s["target"]["state"] == "unknown" and s["target"]["version"] is None
    assert not s["changes"]["available"] and s["changes"]["reason"] == s["remote"]["error"]
    assert i.http_calls == []
    # everything local is still there
    assert s["installed"]["version"] == "0.12.0" and s["disk"]["available"] and s["procedure"]["steps"]
    # and a failure is not kept: the next request that asks tries again
    i.offline = False
    assert i.check.status(lookup=True)["target"]["state"] == "update"


def test_release_notes_missing(tmp_path: Path):
    i = Install(tmp_path, releases=False)
    s = i.check.status(lookup=True)
    assert s["target"]["state"] == "update"
    assert [r["version"] for r in s["changes"]["releases"]] == ["0.13.0", "0.12.1"]
    assert all(r["sections"] == [] and not r["notes_available"] for r in s["changes"]["releases"])
    assert "api.github.com" in s["changes"]["reason"]
    # notes that could not be read are never "no breaking changes"
    assert s["changes"]["breaking"]["state"] == "unknown"
    assert s["changes"]["breaking"]["unread"] == ["0.13.0", "0.12.1"]

    other = Install(tmp_path / "other", repo="https://oauth2:s3cret@git.example.org/team/proxer.git")
    s = other.check.status(lookup=True)
    assert s["source"]["repo"] == "https://git.example.org/team/proxer.git"
    assert "s3cret" not in str(s) and "s3cret" not in str(other.git_calls)
    assert other.http_calls == [] and "not on github.com" in s["changes"]["reason"]
    assert s["changes"]["compare_url"] is None and len(s["changes"]["releases"]) == 2


def test_pinned_release_and_branch(tmp_path: Path):
    i = Install(tmp_path / "a", follow="PROXER_VERSION=0.12.0")
    s = i.check.status(lookup=True)
    assert s["follows"] == {"kind": "release", "value": "0.12.0"}
    assert s["target"]["version"] == "0.12.0" and s["target"]["state"] == "current"
    assert "pinned to release 0.12.0" in s["target"]["detail"] and "newest release is 0.13.0" in s["target"]["detail"]
    assert s["changes"]["releases"] == []
    # a pinned install knows its target without asking anybody
    assert Install(tmp_path / "b", follow="PROXER_VERSION=0.12.1").check.status()["target"]["state"] == "update"

    b = Install(tmp_path / "c", follow="PROXER_REF=main")
    s = b.check.status(lookup=True)
    assert s["follows"] == {"kind": "branch", "value": "main"}
    assert s["target"]["state"] == "branch" and s["target"]["version"] is None
    assert not s["changes"]["available"]


def test_local_source_checkout(tmp_path: Path):
    i = Install(tmp_path, git=False)
    s = i.check.status(lookup=True)
    assert i.git_calls == [] and i.http_calls == []        # there is nothing to ask
    assert s["source"] == {"kind": "local", "repo": None}
    assert s["remote"]["possible"] is False and s["remote"]["checked"] is False
    assert s["target"]["state"] == "local" and "--source" in s["target"]["detail"]
    assert not s["changes"]["available"]
    assert [p["command"] for p in s["procedure"]["steps"]] == [
        "bash proxer.sh --source <checkout of the new version>", "proxer-rollback"]


def test_not_an_installer_made_install(tmp_path: Path):
    check = UpdateCheck(paths=Paths(src=tmp_path / "none", wrapper=tmp_path / "none2",
                                    rollback_list=tmp_path / "none3", rollback_dir=tmp_path / "none4",
                                    data=tmp_path), installed="0.12.0")
    s = check.status(lookup=True)
    assert s["source"]["kind"] == "unknown" and s["target"]["state"] == "unknown"
    assert s["disk"]["available"]          # of the nearest directory that exists


def test_checking_never_starts_an_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The wrapper is read, not run, and the only program started is git ls-remote."""
    i = Install(tmp_path)
    started: list[list[str]] = []
    real = subprocess.run

    def run(cmd, *a, **kw):
        started.append(list(cmd))
        return real(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)
    i.check.run_git = UpdateCheck().run_git      # the real one, against a repository that is not there
    tree = sorted(p for p in tmp_path.rglob("*"))
    stamp = {p: p.stat().st_mtime_ns for p in tree}
    s = i.check.status(lookup=True)
    assert not i.marker.exists()
    assert all(cmd[0] == "git" and "ls-remote" in cmd for cmd in started) and len(started) == 1
    assert s["remote"]["ok"] is False                      # no repository: reported, not raised
    assert sorted(p for p in tmp_path.rglob("*")) == tree
    assert {p: p.stat().st_mtime_ns for p in tree} == stamp


def test_disk_space(tmp_path: Path):
    i = Install(tmp_path)
    disk = i.check.status()["disk"]
    assert disk["available"] and len(disk["volumes"]) == 1    # one file system here: named once
    vol = disk["volumes"][0]
    assert vol["uses"] == ["Program and build", "Data and workspace", "Rollback points"]
    assert vol["free"] > 0 and vol["total"] >= vol["free"] and isinstance(vol["low"], bool)
    assert disk["needed"] == 1024 ** 3 and "not known yet" in disk["basis"]
    i.paths.rollback_list.write_text("20261220-122006-v0.11.2\t0.11.2\t2026-12-20T12:20:06+01:00\t5000\n")
    disk = i.check.status()["disk"]
    assert disk["needed"] == 1024 ** 3 + 5000 and "last rollback point" in disk["basis"]


def test_rollback_points_are_marked_when_they_cannot_be_read(tmp_path: Path):
    i = Install(tmp_path)
    rb = i.check.status()["rollback"]
    assert rb["available"] is False and rb["points"] == []
    assert "only root" in rb["reason"] and "proxer-rollback --list" in rb["reason"]
    host = i.check.status()["host"]
    assert host["available"] is False and "Proxmox host" in host["reason"]


def test_rollback_points_as_the_installer_lists_them(tmp_path: Path):
    """publish_rollback_points of the installer writes what read_rollback reads."""
    rollback, app = tmp_path / "rollback", tmp_path / "opt"
    app.mkdir()
    for name, version in (("20261217-101500-v0.10.1", "0.10.1"), ("20261220-122006-v0.11.2", "0.11.2")):
        (rollback / name).mkdir(parents=True)
        (rollback / name / "meta").write_text(f"version={version}\ncommit=abc\ncreated=2026-12-20T12:20:06+01:00\n")
        (rollback / name / "files.tar.gz").write_bytes(b"x" * 4096)
    (rollback / ".staging").mkdir()
    (rollback / "half").mkdir()          # no meta: not a rollback point
    script = "\n".join(["set -Eeuo pipefail", _install_function("publish_rollback_points"),
                        'ROLLBACK_DIR="$1" APP_DIR="$2"', "umask 077", "publish_rollback_points"])
    subprocess.run(["bash", "-c", script, "bash", str(rollback), str(app)], check=True)
    listed = app / "rollback-points"
    assert listed.stat().st_mode & 0o777 == 0o644           # the service user reads it
    assert not (app / "rollback-points.tmp").exists()
    assert "abc" not in listed.read_text()                   # names, versions, dates, sizes only
    rb = read_rollback(Paths(rollback_list=listed, rollback_dir=rollback))
    assert rb["available"] and [p["name"] for p in rb["points"]] == [
        "20261220-122006-v0.11.2", "20261217-101500-v0.10.1"]
    assert rb["points"][0]["version"] == "0.11.2" and rb["points"][0]["created"] == "2026-12-20T12:20:06+01:00"
    assert rb["points"][0]["size"] >= 4096

    # no points: an empty list is an answer, not "not available"
    for d in list(rollback.iterdir()):
        subprocess.run(["rm", "-rf", str(d)], check=True)
    subprocess.run(["bash", "-c", script, "bash", str(rollback), str(app)], check=True)
    assert read_rollback(Paths(rollback_list=listed)) == {"available": True, "points": [], "reason": ""}


def test_the_installer_lists_the_points_with_every_rollback_point():
    text = (Path(__file__).resolve().parents[2] / "install" / "proxer-install.sh").read_text()
    body = text[text.index("create_rollback_point() {"):text.index("publish_rollback_points() {")]
    assert "publish_rollback_points ||" in body


def test_helpers():
    assert repo_label("https://user:tok@host/x.git") == "https://host/x.git"
    assert github_repo("https://github.com/Bernotese/proxer.git") == "Bernotese/proxer"
    assert github_repo("https://tok@github.com/Bernotese/proxer/") == "Bernotese/proxer"
    assert github_repo("https://git.example.org/a/b.git") is None
    assert github_repo("https://github.com/a/b/../../c") is None
    assert github_repo("/srv/git/proxer") is None


def test_api(env):  # noqa: F811
    c = env
    i = Install(c.tmp / "install")
    c.main.update_check = i.check
    r = c.get("/api/update")
    assert r.status_code == 200 and r.json()["installed"]["version"] == "0.12.0"
    assert i.git_calls == []
    assert c.get("/api/update", params={"lookup": "true"}).json()["target"]["state"] == "update"
    assert len(i.git_calls) == 1
    # read-only: there is nothing to post, and a viewer may look
    for method in (c.post, c.put, c.delete):
        assert method("/api/update").status_code == 405
    c.post("/api/users", json={"name": "vera", "password": "vera-password", "role": "viewer"})
    with type(c)(c.main.app) as viewer:
        assert viewer.post("/api/auth/login", json={"username": "vera", "password": "vera-password"}).status_code == 200
        assert viewer.get("/api/update").status_code == 200
    with type(c)(c.main.app) as anonymous:
        assert anonymous.get("/api/update").status_code == 401
    assert not i.marker.exists()


def test_the_real_paths_are_the_installers():
    text = (Path(__file__).resolve().parents[2] / "install" / "proxer-install.sh").read_text()
    p = Paths()
    assert f"APP_DIR={p.src.parent}" in text and 'SRC_DIR="$APP_DIR/src"' in text
    assert f"ROLLBACK_DIR={p.rollback_dir}" in text and f"DATA_DIR={p.data}" in text
    assert f">{p.wrapper} <<EOF" in text and 'list="$APP_DIR/rollback-points"' in text
    assert os.fspath(p.rollback_list) == "/opt/proxer/rollback-points"
