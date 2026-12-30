"""The documentation in a private git repository (notesgit.py): real git against a bare repository, through the
stand-in for ssh of test_gitsync.py. What the writer decides about a page is tested in test_notesfolder.py."""
from __future__ import annotations

from pathlib import Path

import pytest
from test_access import vm
from test_api import env  # noqa: F401
from test_gitsync import FAKE_SSH, git
from test_what_runs import save

from proxer.models import NotesFolder
from proxer.notesfolder import FolderError
from proxer.notesgit import same_repository

ONE = "Homelab/Machines/test01.md"
URL = "/api/documentation/folder"


class Vault:
    """A repository on a server, a clone of it as the user has it, and the writer without its thread."""

    def __init__(self, c, tmp: Path):
        self.c, self.tmp, self.w = c, tmp, c.main.notes_folder
        self.bare, self.mine = tmp / "vault.git", tmp / "mine"
        git(tmp, "init", "-q", "--bare", "-b", "main", str(self.bare))
        (tmp / "bin").mkdir()
        ssh = tmp / "bin" / "ssh"
        ssh.write_text(FAKE_SSH)
        ssh.chmod(0o755)
        self.w.repo.ssh = str(ssh)
        self.url = f"ssh://git@git.example{self.bare}"
        self.told: list[str] = []
        self.w.on_failure = lambda place, reason: self.told.append(place)

    def clone(self) -> Path:
        git(self.tmp, "clone", "-q", str(self.bare), str(self.mine))
        return self.mine

    def push(self, files: dict[str, str | None], message="mine") -> None:
        if not self.mine.exists():
            self.clone()
        elif self.heads():
            git(self.mine, "pull", "-q", "--rebase", "origin", "main")
        for name, text in files.items():
            p = self.mine / name
            p.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                p.unlink()
            else:
                p.write_text(text)
        git(self.mine, "add", "-A")
        git(self.mine, "commit", "-q", "-m", message)
        git(self.mine, "push", "-q", "origin", "HEAD:main")

    def heads(self) -> str:
        return git(self.bare, "for-each-ref", "--format=%(refname:short)", "refs/heads")

    def files(self, ref="main") -> set[str]:
        return set(git(self.bare, "ls-tree", "-r", "--name-only", ref).splitlines())

    def read(self, path: str) -> str:
        return git(self.bare, "show", f"main:{path}")

    def log(self) -> list[str]:
        return git(self.bare, "log", "--format=%an: %s", "main").splitlines()

    def on(self, **values) -> dict:
        r = self.c.put(URL, json={"enabled": True, "url": self.url, **values})
        assert r.status_code == 200, r.text
        return r.json()

    def fails(self) -> FolderError:
        with pytest.raises(FolderError) as e:
            self.w.write(True)
        return e.value

    def waiting(self) -> dict[str, str]:
        return {w["path"]: w["why"] for w in self.c.get(URL).json()["waiting"]}

    def describe(self, text: str) -> None:
        save(self.c, "vms/test01", vm("test01", 11, description=text))


@pytest.fixture
def v(env, tmp_path):  # noqa: F811
    w = env.main.notes_folder
    w.stop()
    w._thread.join(5)
    w._stop.clear()
    (tmp_path / "git").mkdir()
    out = Vault(env, tmp_path / "git")
    out.describe("the first")
    return out


def test_an_empty_repository_gets_the_pages(v):
    v.on()
    v.w.write(True)
    pages = {p["path"]: p["text"] for p in v.c.get("/api/documentation?text=true").json()["pages"]}
    assert v.files() == set(pages)
    assert v.read(ONE) == pages[ONE].strip()
    assert v.log() == ["Proxer: Homelab documentation"]
    s = v.c.get(URL).json()
    assert s["last"]["ok"] and s["last"]["written"] == len(pages) and not s["waiting"] and s["machine"] is None
    v.w.write(True)  # nothing changed: the repository is not asked
    v.w.write(False)  # and "Write now" makes no empty commit
    assert len(v.log()) == 1


def test_everything_else_in_the_vault_stays_and_a_change_is_one_commit(v):
    v.push({"Daily/today.md": "mine", ".obsidian/app.json": "{}", ".gitignore": "*.md\nHomelab\n", "a.bin": "\0\1",
            ".gitattributes": "*.md text eol=crlf\n*.bin filter=evil\n"})
    before = {f: v.read(f) for f in v.files()}
    v.on()
    v.w.write(True)
    v.describe("another text")
    v.w.write(True)
    assert "another text" in v.read(ONE)
    assert {f: v.read(f) for f in before} == before
    assert v.log() == ["Proxer: Homelab documentation"] * 2 + ["t: mine"]
    assert v.waiting() == {}
    assert set(git(v.bare, "diff", "--name-only", "main~1", "main").splitlines()) <= {ONE, "Homelab/Overview.md"}


def test_a_page_changed_by_hand_waits_and_can_be_replaced(v):
    v.on()
    v.w.write(True)
    v.push({ONE: "my own words"})
    v.describe("new")
    v.w.write(True)
    assert v.read(ONE) == "my own words" and v.waiting() == {ONE: "changed"}
    assert v.c.post(f"{URL}/choice", json={"paths": [ONE], "keep": False}).status_code == 200
    v.w.write(True)
    assert "new" in v.read(ONE) and v.read("Homelab/Archive/Machines/test01.md") == "my own words"


def test_a_push_in_between_is_not_overwritten(v, monkeypatch):
    v.on()
    v.w.write(True)
    v.describe("new")
    real, pushed = v.w.repo._push, []

    def push(conf, commit, dry_run=False):
        if len(pushed) < times:
            pushed.append(1)
            v.push({f"note{len(pushed)}.md": "x"})
        real(conf, commit, dry_run)

    monkeypatch.setattr(v.w.repo, "_push", push)
    times = 1
    v.w.write(True)
    assert "new" in v.read(ONE) and v.read("note1.md") == "x" and v.waiting() == {}
    v.describe("newer")
    times = 9
    assert v.fails().kind == "rejected"
    assert "newer" not in v.read(ONE)
    times = 0
    v.w.write(True)  # what was not pushed was not written
    assert "newer" in v.read(ONE) and v.waiting() == {}


def test_a_folder_in_the_repository(v):
    v.push({"notes/vault/a.md": "a", "README.md": "r"})
    v.on(path="notes/vault/")
    v.w.write(True)
    assert f"notes/vault/{ONE}" in v.files() and ONE not in v.files()
    v.on(path="notes/other")
    assert v.fails().message == "There is no such folder in the repository."


def test_a_wrong_branch_is_not_created(v):
    v.push({"a.md": "a"})
    v.on(branch="master")
    e = v.fails()
    assert e.kind == "no_branch" and "main" in e.message and v.heads() == "main"
    assert v.told == [v.url]


def test_pages_that_were_all_removed_are_not_written_again_by_themselves(v):
    v.push({"a.md": "a"})
    v.on()
    v.w.write(True)
    v.push({f: None for f in v.files() if f.startswith("Homelab/")})
    v.describe("new")
    assert v.fails().kind == "gone" and v.files() == {"a.md"}
    assert v.c.post(f"{URL}/write", json={"again": True}).status_code == 200
    assert ONE in v.files()


def test_a_link_in_the_repository_leads_nowhere(v, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    v.clone()
    (v.mine / "Homelab").symlink_to(outside)
    v.push({"a.md": "a"})
    v.on()
    assert "a link is in its place" in v.fails().message
    assert list(outside.iterdir()) == [] and len(v.log()) == 1


def test_the_test_says_what_is_there_and_writes_nothing(v):
    ask = lambda **b: v.c.post(f"{URL}/test", json={"url": v.url, **b}).json()  # noqa: E731
    assert ask() == {"ok": True, "message": "", "owner": None, "obsidian": False, "empty": True, "homelab": False}
    assert v.heads() == ""
    v.push({".obsidian/app.json": "{}", "Homelab/x.md": "x"})
    assert ask() == {"ok": True, "message": "", "owner": None, "obsidian": True, "empty": False, "homelab": True}
    assert len(v.log()) == 1
    (v.tmp / "bin" / "ssh-fail").write_text("git@git.example: Permission denied (publickey).\n")
    r = ask()
    assert not r["ok"] and "deploy key" in r["message"]


def test_a_broken_copy_is_made_again(v):
    v.on()
    v.w.write(True)
    (v.w.repo.repo / "HEAD").write_text("nonsense")
    v.describe("new")
    assert v.fails().kind == "error"
    v.w.write(True)
    assert "new" in v.read(ONE)


def test_the_key_is_for_admins_and_its_own(v):
    s = v.c.get(URL).json()
    assert s["public_key"].endswith(" proxer-documentation")
    assert s["public_key"] != v.c.get("/api/git-remote").json()["public_key"]
    new = v.c.post(f"{URL}/key").json()["public_key"]
    assert new != s["public_key"]
    assert v.c.delete(f"{URL}/host-keys").json()["host_keys"] == []


def test_the_mirror_of_the_workspace_is_refused(v):
    r = v.c.get("/api/settings").json()
    r["git_remote"] = {"url": "git@Git.example:me/lab.git", "branch": "main"}
    assert v.c.put("/api/settings", json=r).status_code == 200
    r = v.c.put(URL, json={"enabled": True, "url": "ssh://git@git.example/me/lab"})
    assert r.status_code == 422 and "mirror" in r.text
    assert same_repository("git@a:x/y.git", "ssh://git@a:22/x/y") and not same_repository("git@a:x", "git@b:x")
    assert not same_repository(None, None)


@pytest.mark.parametrize("bad", [
    {"url": "https://git.example/x.git"}, {"url": "git@h:x.git", "machine": "test01"},
    {"url": "git@h:x.git", "path": "/a"},
    {"url": "git@h:x.git", "path": "a/../b"}, {"url": "git@h:x.git", "path": "a/.git"},
    {"url": "git@h:x.git", "branch": "-x"},
    {"machine": "test01", "path": "relative"}, {},
])
def test_what_is_refused(v, bad):
    r = v.c.put(URL, json={"enabled": True, **bad})
    assert r.status_code == 422, r.text
    assert NotesFolder().place == ("", "")
