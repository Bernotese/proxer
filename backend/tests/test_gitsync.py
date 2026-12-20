"""The workspace's git remote: address checks, key handling, pushes (through a stand-in for ssh that runs
the remote command locally against a bare repository), failures, and the API."""
import os
import stat
import subprocess
import time

import pytest
from pydantic import ValidationError
from test_api import env  # noqa: F401 - fixture

from proxer.gitsync import GitSync, GitSyncError, classify
from proxer.models import GitRemote, Settings, git_remote_host

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

# Called by git like ssh: options, then the host, then the remote command. Runs that command here.
FAKE_SSH = """#!/bin/sh
printf '%s\\n' "$@" > "$(dirname "$0")/ssh-args"
if [ -f "$(dirname "$0")/ssh-fail" ]; then cat "$(dirname "$0")/ssh-fail" >&2; exit 255; fi
for last; do :; done
exec sh -c "$last"
"""


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **GIT_ENV}, capture_output=True, text=True,
                          check=True).stdout.strip()


def commit(repo, name="a.txt", text="1"):
    (repo / name).write_text(text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"change {name}")
    return git(repo, "rev-parse", "HEAD")


class Rig:
    def __init__(self, tmp):
        self.tmp = tmp
        self.repo = tmp / "ws"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        self.bare = tmp / "remote.git"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.bare))
        self.bin = tmp / "bin"
        self.bin.mkdir()
        ssh = self.bin / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        self.remote = GitRemote(url=f"ssh://git@git.example:2222{self.bare}")
        self.sync = GitSync(self.repo, tmp / "etc" / "git-sync", tmp / "state" / "git-sync.json", lambda: self.remote)
        self.sync.ssh = str(ssh)
        self.sync.debounce = 0.05

    def remote_head(self, branch="main"):
        return git(self.bare, "rev-parse", "-q", "--verify", f"refs/heads/{branch}")

    def fail(self, text):
        (self.bin / "ssh-fail").write_text(text)

    def ssh_args(self):
        return (self.bin / "ssh-args").read_text().splitlines()


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    yield r
    r.sync.stop()


# --- the address ---------------------------------------------------------------
@pytest.mark.parametrize("url", [
    "git@github.com:owner/repo.git", "git@gitlab.example:group/sub/repo.git", "ssh://git@git.example/owner/repo.git",
    "ssh://git@git.example:2222/owner/repo.git", "ssh://git.example/srv/git/repo.git", "git@[fd00::1]:owner/repo.git",
    "forgejo@10.0.0.5:/srv/repos/proxer.git", "ssh://git@[fd00::1]:2222/owner/repo.git",
])
def test_ssh_addresses_are_accepted(url):
    assert GitRemote(url=f"  {url} ").url == url


@pytest.mark.parametrize("url", [
    "https://github.com/owner/repo.git", "http://git.example/repo.git", "git://git.example/repo.git",
    "file:///srv/repo.git", "/srv/repo.git", "../repo.git", "ext::sh -c 'touch /tmp/x'", "ext::ssh git@host repo",
    "-oProxyCommand=touch /tmp/x", "ssh://-oProxyCommand=x/repo", "ssh://git@-oProxyCommand=x/repo",
    "-git@host:repo.git", "git@-host:repo.git", "git@host:-repo.git", "ssh://git@host/-repo.git",
    "git@host:owner/repo.git --upload-pack=x", "git@host:owner/re po.git", "git@host:owner/repo.git\nx",
    "ssh://git@host:99999/repo.git", "ssh://git@host:0/repo.git", "ssh://git:secret@host/repo.git",
    "git@host:owner/../../etc", "ssh://git@host/a//b", "host:repo.git", "git@host:repo.git;id", "git@host:$(id)",
    "git@host:`id`", "ssh://git@host/repo.git?x=1", "ssh://git@host/repo.git#x", "ssh://git@host", "git@host:",
])
def test_everything_else_is_refused(url):
    with pytest.raises(ValidationError):
        GitRemote(url=url)


def test_empty_address_means_off():
    assert GitRemote(url="  ").url is None
    assert Settings().git_remote.url is None
    assert Settings().git_remote.branch == "main"


@pytest.mark.parametrize("branch", ["-x", "a..b", "a b", "a/", "x.lock", "a//b", "a/.b", "a~1", "a:b", "x."])
def test_bad_branches_are_refused(branch):
    with pytest.raises(ValidationError):
        GitRemote(url="git@host:r.git", branch=branch)


def test_branch_defaults_and_host():
    assert GitRemote(url="git@host:r.git", branch="").branch == "main"
    assert GitRemote(url="git@host:r.git", branch="backup/proxer").branch == "backup/proxer"
    assert git_remote_host("git@GitHub.com:o/r.git") == "github.com"
    assert git_remote_host("ssh://git@git.example:2222/o/r.git") == "[git.example]:2222"
    assert git_remote_host("ssh://git@git.example:22/o/r.git") == "git.example"
    assert git_remote_host("https://x/y") is None


# --- the key -------------------------------------------------------------------
def test_key_pair_is_created_private_and_replaceable(rig):
    pub = rig.sync.public_key()
    assert pub.startswith("ssh-ed25519 ") and pub.endswith(" proxer-git-sync")
    assert rig.sync.public_key() == pub  # stable
    key = rig.sync.key
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert "PRIVATE KEY" in key.read_text()
    assert rig.repo not in key.parents  # never inside the workspace
    new = rig.sync.new_key()
    assert new != pub and rig.sync.public_key() == new
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


# --- pushing -------------------------------------------------------------------
def test_push_sends_the_history_and_records_it(rig):
    commit(rig.repo)
    head = commit(rig.repo, "b.txt")
    st = rig.sync.status()
    assert st["configured"] and st["pending"] == 2 and st["last_sync"] is None and st["host"] == "[git.example]:2222"
    st = rig.sync.sync()
    assert rig.remote_head() == head
    assert st["pending"] == 0 and st["last_error"] is None
    assert st["last_sync"]["commit"] == head and st["last_sync"]["at"] <= time.time()
    head2 = commit(rig.repo, "c.txt")
    assert rig.sync.status()["pending"] == 1
    assert rig.sync.sync()["last_sync"]["commit"] == head2 and rig.remote_head() == head2


def test_ssh_is_called_locked_down(rig):
    commit(rig.repo)
    rig.sync.sync()
    args = rig.ssh_args()
    for opt in ("IdentitiesOnly=yes", "BatchMode=yes", "StrictHostKeyChecking=accept-new", "IdentityAgent=none",
                f"UserKnownHostsFile={rig.sync.known_hosts}", "GlobalKnownHostsFile=/dev/null"):
        assert opt in args, opt
    assert args[args.index("-F") + 1] == "/dev/null"
    assert args[args.index("-i") + 1] == str(rig.sync.key)
    assert args[args.index("-p") + 1] == "2222"
    assert "git@git.example" in args
    assert not any("StrictHostKeyChecking=no" in a for a in args)


def test_other_branch(rig):
    rig.remote = GitRemote(url=rig.remote.url, branch="backup/proxer")
    head = commit(rig.repo)
    rig.sync.sync()
    assert rig.remote_head("backup/proxer") == head


def test_non_fast_forward_is_an_error_and_overwrites_nothing(rig):
    commit(rig.repo)
    rig.sync.sync()
    other = rig.tmp / "other"
    git(rig.tmp, "clone", "-q", str(rig.bare), str(other))
    theirs = commit(other, "theirs.txt")
    git(other, "push", "-q", "origin", "main")
    commit(rig.repo, "ours.txt")
    with pytest.raises(GitSyncError) as e:
        rig.sync.sync()
    assert e.value.kind == "rejected"
    assert rig.remote_head() == theirs  # untouched
    st = rig.sync.status()
    assert st["last_error"]["kind"] == "rejected" and "never overwrites" in st["last_error"]["message"]
    assert st["pending"] == 1
    test = rig.sync.test()
    assert not test["ok"] and test["kind"] == "rejected"
    assert rig.remote_head() == theirs


def test_failures_are_classified_and_cleaned(rig):
    commit(rig.repo)
    rig.sync.public_key()
    private = rig.sync.key.read_text()
    rig.fail(f"git@git.example: Permission denied (publickey).\x1b[31m\nidentity {rig.sync.key}\n")
    with pytest.raises(GitSyncError) as e:
        rig.sync.sync()
    assert e.value.kind == "auth"
    msg = rig.sync.status()["last_error"]["message"]
    assert "deploy key" in msg and "Permission denied" in msg
    assert "\x1b" not in msg and str(rig.sync.home) not in msg and private not in msg
    rig.fail("ssh: Could not resolve hostname git.example: Name or service not known\n")
    with pytest.raises(GitSyncError) as e:
        rig.sync.sync()
    assert e.value.kind == "network" and rig.sync._retry
    (rig.bin / "ssh-fail").unlink()
    st = rig.sync.sync()
    assert st["last_error"] is None and st["pending"] == 0 and not rig.sync._retry


def test_classify():
    assert classify("@ WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED! @\nHost key verification failed.") == "host_key"
    assert classify("ERROR: The key you are authenticating with has been marked as read only.") == "read_only"
    assert classify("!\tHEAD:refs/heads/main\t[rejected] (fetch first)") == "rejected"
    assert classify("!\tHEAD:refs/heads/main\t[remote rejected] (protected branch hook declined)") == "remote_rejected"
    assert classify("ERROR: Repository not found.") == "auth"
    assert classify("ssh: connect to host x port 22: Connection refused") == "network"
    assert classify("something else") == "error"


def test_timeout(rig, monkeypatch):
    commit(rig.repo)

    def slow(*a, **kw):
        raise subprocess.TimeoutExpired("git", kw.get("timeout"))

    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: slow(**kw) if "push" in args else real(args, **kw))
    with pytest.raises(GitSyncError) as e:
        rig.sync.sync()
    assert e.value.kind == "timeout" and rig.sync._retry


def test_connection_test_sends_nothing(rig):
    commit(rig.repo)
    r = rig.sync.test()
    assert r["ok"], r
    with pytest.raises(subprocess.CalledProcessError):
        rig.remote_head()
    assert rig.sync.status()["pending"] == 1
    rig.remote = GitRemote()
    assert not rig.sync.test()["ok"]
    with pytest.raises(GitSyncError):
        rig.sync.sync()


def test_background_push_after_a_commit(rig):
    rig.sync.start()
    for i in range(3):  # several commits, pushed together
        head = commit(rig.repo, f"f{i}.txt")
        rig.sync.notify()
    for _ in range(200):
        if (rig.sync.status()["last_sync"] or {}).get("commit") == head:
            break
        time.sleep(0.05)
    assert rig.remote_head() == head
    assert rig.sync.status()["pending"] == 0


def test_background_does_nothing_without_a_remote(rig):
    rig.remote = GitRemote()
    commit(rig.repo)
    rig.sync.start()
    rig.sync.notify()
    time.sleep(0.4)
    assert not (rig.bin / "ssh-args").exists()
    assert rig.sync.status()["pending"] is None


def test_host_keys_are_listed_and_forgotten(rig):
    key = rig.sync.public_key().split()[1]
    rig.sync.known_hosts.write_text(f"[git.example]:2222 ssh-ed25519 {key}\n")
    rows = rig.sync.host_keys()
    assert rows == [{"host": "[git.example]:2222", "type": "ED25519", "fingerprint": rows[0]["fingerprint"]}]
    assert rows[0]["fingerprint"].startswith("SHA256:")
    rig.sync.forget_host_keys()
    assert rig.sync.host_keys() == []


# --- the API -------------------------------------------------------------------
def _point_at(c, tmp_path):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    ssh = tmp_path / "ssh"
    ssh.write_text(FAKE_SSH)
    ssh.chmod(0o755)
    c.main.gitsync.ssh = str(ssh)
    c.main.gitsync.debounce = 0.05
    s = c.get("/api/settings").json()
    s["git_remote"] = {"url": f"ssh://git@git.example{bare}", "branch": "main"}
    assert c.put("/api/settings", json=s).status_code == 200
    return bare


def test_api_status_never_holds_the_private_key(env):  # noqa: F811
    c = env
    st = c.get("/api/git-remote").json()
    assert not st["configured"] and st["pending"] is None
    assert st["public_key"].startswith("ssh-ed25519 ")
    key = c.tmp / "etc" / "git-sync" / "id_ed25519"
    private = key.read_text()
    body = private.splitlines()[1]
    for r in (c.get("/api/git-remote"), c.post("/api/git-remote/key"), c.get("/api/settings"), c.get("/api/info"),
              c.post("/api/git-remote/test")):
        assert r.status_code == 200
        assert "PRIVATE KEY" not in r.text and body not in r.text
    assert c.get("/api/git-remote").json()["public_key"] != st["public_key"]
    assert not list(c.ws.rglob("id_ed25519*"))  # nothing of it in the workspace
    assert "id_ed25519" not in git(c.ws, "ls-files")


def test_api_saving_the_remote_pushes_and_later_commits_follow(env, tmp_path):  # noqa: F811
    c = env
    bare = _point_at(c, tmp_path)

    def pushed():
        for _ in range(200):
            head = git(c.ws, "rev-parse", "HEAD")
            try:
                if git(bare, "rev-parse", "-q", "--verify", "refs/heads/main") == head:
                    return True
            except subprocess.CalledProcessError:
                pass
            time.sleep(0.05)
        return False

    assert pushed()
    r = c.post("/api/vms", json={"name": "web01", "image": "ubuntu-24.04"})
    assert r.status_code in (200, 201), r.text
    assert pushed()
    st = c.post("/api/git-remote/sync")
    assert st.status_code == 200 and st.json()["pending"] == 0 and st.json()["last_error"] is None
    assert c.post("/api/git-remote/test").json()["ok"]


def test_api_refuses_bad_addresses_and_reports_failures(env, tmp_path):  # noqa: F811
    c = env
    s = c.get("/api/settings").json()
    for bad in ("https://github.com/o/r.git", "ext::sh -c id", "/srv/repo.git", "-oProxyCommand=id"):
        r = c.put("/api/settings", json={**s, "git_remote": {"url": bad}})
        assert r.status_code == 422, bad
    assert c.post("/api/git-remote/sync").status_code == 422  # nothing configured
    _point_at(c, tmp_path)
    (tmp_path / "ssh-fail").write_text("git@git.example: Permission denied (publickey).\n")
    r = c.post("/api/git-remote/sync")
    assert r.status_code == 502 and "deploy key" in r.json()["detail"]
    assert c.get("/api/git-remote").json()["last_error"]["kind"] == "auth"
    assert c.delete("/api/git-remote/host-keys").status_code == 200


def test_api_actions_are_for_admins(env):  # noqa: F811
    c = env
    token = c.post("/api/tokens", json={"name": "w", "scope": "write"}).json()["token"]
    c.cookies.clear()
    h = {"Authorization": f"Bearer {token}"}
    assert c.get("/api/git-remote", headers=h).status_code == 200
    for method, path in (("post", "/api/git-remote/key"), ("post", "/api/git-remote/sync"),
                         ("post", "/api/git-remote/test"), ("delete", "/api/git-remote/host-keys")):
        assert getattr(c, method)(path, headers=h).status_code == 403, path
