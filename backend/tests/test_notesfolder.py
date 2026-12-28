"""The documentation in a folder on a machine (notesfolder.py). The program runs for real, in a temporary folder, with
the account of the tests; what it does as root is tested with stand-ins at the end."""
from __future__ import annotations

import errno
import json
import os
import stat
import subprocess
import threading
import time
from pathlib import Path

import pytest
from test_access import group, team, vm  # noqa: F401
from test_accounts import _login
from test_api import env  # noqa: F401
from test_what_runs import save

from proxer import notesfolder, notesfolder_remote
from proxer.engine.ssh import LocalConnection, Result
from proxer.models import NotesFolder

ONE = "Homelab/Machines/test01.md"
TWO = "Homelab/Machines/test02.md"
URL = "/api/documentation/folder"


class Counting(LocalConnection):
    """The machine: this one. ``rc``: ssh fails with it."""

    def __init__(self):
        self.scripts: list[str] = []
        self.rc = 0

    def run(self, script, timeout=900):
        self.scripts.append(script)
        return Result(self.rc, "", "ssh: no route") if self.rc else super().run(script, timeout)


class Place:
    """A vault on the machine test01, and the writer without its thread."""

    def __init__(self, c, vault: Path):
        self.c, self.vault, self.conn = c, vault, Counting()
        self.w = c.main.notes_folder
        self.told: list[tuple[str, str]] = []
        self.w.on_failure = lambda machine, reason: self.told.append((machine, reason))

    def write(self, background=True) -> int:
        """Returns how often the machine was asked."""
        before = len(self.conn.scripts)
        self.w.write(background)
        return len(self.conn.scripts) - before

    def fails(self, background=True) -> str:
        with pytest.raises(notesfolder.FolderError) as e:
            self.w.write(background)
        return e.value.kind

    def read(self, path: str) -> str:
        return (self.vault / path).read_text()

    def files(self) -> set[str]:
        return {p.relative_to(self.vault).as_posix() for p in self.vault.rglob("*") if not p.is_dir()}

    def status(self) -> dict:
        r = self.c.get(URL)
        assert r.status_code == 200, r.text
        return r.json()

    def waiting(self) -> dict[str, str]:
        return {w["path"]: w["why"] for w in self.status()["waiting"]}

    def choose(self, keep: bool, *paths: str) -> None:
        r = self.c.post(f"{URL}/choice", json={"paths": list(paths), "keep": keep})
        assert r.status_code == 200, r.text

    def describe(self, name: str, text: str, number: int = 11) -> None:
        save(self.c, f"vms/{name}", vm(name, number, description=text))


@pytest.fixture
def quiet(env, monkeypatch, tmp_path):  # noqa: F811
    """Without the background thread: the tests call ``write``."""
    w = env.main.notes_folder
    w.stop()
    w._thread.join(5)
    w._stop.clear()
    vault = tmp_path / "my vault's $(touch x) `y` \"z\""
    vault.mkdir(mode=0o750)
    p = Place(env, vault)
    monkeypatch.setattr(env.main.engine, "reach", lambda machine: (p.conn, None, None))
    monkeypatch.setattr(env.main.engine, "hands_off", lambda machine, c: None)
    p.describe("test01", "the first")
    p.describe("test02", "the second", 12)
    return p


@pytest.fixture
def place(quiet):
    r = quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(quiet.vault)})
    assert r.status_code == 200, r.text
    assert quiet.write() == 1
    return quiet


# --- writing ----------------------------------------------------------------------------------------------
def test_every_page_is_written_as_in_the_preview(place):
    pages = {p["path"]: p["text"] for p in place.c.get("/api/documentation?text=true").json()["pages"]}
    assert place.files() == set(pages) and ONE in pages
    assert all(place.read(p) == text for p, text in pages.items())
    s = place.status()
    assert s["last"]["ok"] and s["last"]["written"] == len(pages) and not s["waiting"] and not s["pending"]
    # the rights of the vault folder, and nothing of the shell in its name was run
    assert stat.S_IMODE((place.vault / "Homelab").stat().st_mode) == 0o750
    assert stat.S_IMODE((place.vault / ONE).stat().st_mode) == 0o640
    assert not Path("x").exists()


def test_only_what_differs_is_written_and_nothing_means_no_call(place):
    before = {p: (place.vault / p).stat().st_ino for p in place.files()}
    assert place.write() == 0
    place.describe("test01", "another text")
    assert place.write() == 1
    after = {p: (place.vault / p).stat().st_ino for p in place.files()}
    assert {p for p in after if after[p] != before[p]} <= {ONE, "Homelab/Overview.md"}
    assert "another text" in place.read(ONE) and "the second" not in place.conn.scripts[-1]
    assert place.write(background=False) == 1  # "Write now" looks at every page
    assert place.status()["last"]["written"] == 0


def test_a_page_changed_by_hand_is_left_alone(place):
    (place.vault / ONE).write_text("my own words")
    place.describe("test01", "new")
    place.describe("test02", "new as well", 12)
    place.write()
    assert place.read(ONE) == "my own words" and "new as well" in place.read(TWO)
    assert place.waiting() == {ONE: "changed"} and place.status()["last"]["ok"]
    assert place.write() == 0  # it is not asked again for the same page


def test_keep_mine_lasts_until_it_is_taken_back(place):
    (place.vault / ONE).write_text("my own words")
    place.write(background=False)
    place.choose(True, ONE)
    assert place.status()["mine"] == [ONE] and not place.waiting()
    place.describe("test01", "new")
    place.write(background=False)
    assert place.read(ONE) == "my own words" and not place.waiting()
    place.choose(False, ONE)
    assert place.status()["pending"]
    place.write()
    assert "new" in place.read(ONE) and place.status()["mine"] == [] and not place.status()["pending"]
    assert place.read("Homelab/Archive/Machines/test01.md") == "my own words"  # theirs is not lost


def test_nobodys_file_is_overwritten(quiet):
    """A file Proxer does not know: only one with the same content is taken over."""
    text = next(p["text"] for p in quiet.c.get("/api/documentation?text=true").json()["pages"] if p["path"] == TWO)
    folder = quiet.vault / "Homelab/Machines"
    folder.mkdir(parents=True)
    (folder / "test01.md").write_text("I was here first")
    (folder / "test02.md").write_text(text)
    (quiet.vault / "Homelab notes").mkdir()
    (quiet.vault / "Homelab notes/mine.md").write_text("private")
    quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(quiet.vault)})
    quiet.write()
    assert quiet.read(ONE) == "I was here first" and quiet.waiting() == {ONE: "there"}
    quiet.describe("test02", "taken over", 12)
    quiet.write()
    assert "taken over" in quiet.read(TWO)
    assert quiet.read("Homelab notes/mine.md") == "private"
    outside = {p for p in quiet.files() if not p.startswith("Homelab/")}
    assert outside == {"Homelab notes/mine.md"}


def test_a_page_deleted_by_hand_stays_away_until_somebody_wants_it(place):
    (place.vault / ONE).unlink()
    place.describe("test01", "new")
    place.write()
    assert ONE not in place.files() and place.waiting() == {ONE: "deleted"}
    place.choose(False, ONE)
    place.write()
    assert "new" in place.read(ONE) and not place.waiting()


# --- pages that are gone ----------------------------------------------------------------------------------
def test_the_page_of_a_deleted_machine_goes_to_the_archive(place):
    old = place.read(TWO)
    (place.vault / "Homelab/Archive/Machines").mkdir(parents=True)
    (place.vault / "Homelab/Archive/Machines/test02.md").write_text("from before")
    assert place.c.delete("/api/vms/test02").status_code == 200
    place.write()
    assert TWO not in place.files() and place.status()["last"]["archived"] == 1
    assert place.read("Homelab/Archive/Machines/test02.md") == "from before"
    assert place.read("Homelab/Archive/Machines/test02 (2).md") == old
    assert place.write() == 0


def test_a_changed_page_of_a_deleted_machine_stays(place):
    (place.vault / TWO).write_text("my notes about it")
    place.c.delete("/api/vms/test02")
    place.write()
    assert place.read(TWO) == "my notes about it" and place.waiting() == {TWO: "gone"}
    assert place.write() == 0
    place.choose(False, TWO)
    place.write()
    assert place.read("Homelab/Archive/Machines/test02.md") == "my notes about it" and not place.waiting()


def test_a_file_that_does_not_load_archives_nothing(place):
    spec = place.c.main.store.root / "vms/test02.yaml"
    spec.write_text(spec.read_text() + "\nnonsense: [")
    place.write(background=False)
    assert TWO in place.files() and place.status()["last"]["archived"] == 0


def test_a_rename_archives_the_old_page(place):
    r = place.c.post("/api/machines/test01/rename", json={"name": "test09", "run": False})
    assert r.status_code == 200, r.text
    assert place.status()["machine"] == "test09" and place.status()["last"]["ok"]
    assert place.write() == 1
    assert "Homelab/Machines/test09.md" in place.files() and ONE not in place.files()
    assert "Homelab/Archive/Machines/test01.md" in place.files() and not place.waiting()


# --- a folder that is not as it was -----------------------------------------------------------------------
@pytest.mark.parametrize("left", ["nothing", "vault", "other"])
def test_a_folder_that_is_missing_or_empty_stops_everything(place, left):
    place.vault.rename(place.vault.with_name("unmounted"))
    if left != "nothing":
        place.vault.mkdir()
    if left == "other":
        (place.vault / "note.md").write_text("x")
    place.describe("test01", "new")
    assert place.fails() == ("missing" if left == "nothing" else "gone")
    assert place.fails() and len(place.told) == 1  # one message, not one per attempt
    assert not place.vault.exists() or place.files() == ({"note.md"} if left == "other" else set())
    assert place.status()["next"] and "mounted" in place.status()["last"]["message"]
    if left == "nothing":
        assert place.c.post(f"{URL}/write", json={}).status_code == 502
        place.vault.with_name("unmounted").rename(place.vault)
        place.write()
        assert "new" in place.read(ONE) and place.status()["last"]["ok"]
    else:  # it was on purpose
        assert place.c.post(f"{URL}/write", json={"again": True}).status_code == 200
        assert "new" in place.read(ONE) and TWO in place.files()


def test_proxer_does_not_create_the_vault(quiet):
    quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": f"{quiet.vault}/not/there"})
    assert quiet.fails() == "missing" and not list(quiet.vault.iterdir())


def test_another_folder_starts_afresh_and_the_old_one_stays(place, tmp_path):
    old, files = place.vault, place.files()
    place.vault = tmp_path / "second"
    place.vault.mkdir()
    place.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(place.vault)})
    place.write()
    assert place.files() == files
    place.describe("test01", "new")
    place.write()
    assert "new" in place.read(ONE) and "new" not in (old / ONE).read_text()


# --- links, swaps and other accounts ----------------------------------------------------------------------
def test_no_link_is_followed(place, tmp_path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "secret.txt").write_text("not yours")
    (place.vault / ONE).unlink()
    (place.vault / ONE).symlink_to(out / "secret.txt")
    place.describe("test01", "new")
    place.write()
    assert (out / "secret.txt").read_text() == "not yours" and place.waiting() == {ONE: "changed"}
    place.choose(False, ONE)
    place.write()  # the link itself goes to the archive
    assert (out / "secret.txt").read_text() == "not yours" and "new" in place.read(ONE)
    assert (place.vault / "Homelab/Archive/Machines/test01.md").is_symlink()

    machines = place.vault / "Homelab/Machines"
    machines.rename(place.vault / "moved")
    machines.symlink_to(out)
    place.describe("test02", "newer", 12)
    assert place.fails() == "pages" and {p.name for p in out.iterdir()} == {"secret.txt"}
    assert "a link is in its place" in place.status()["last"]["message"]
    assert "newer" not in (place.vault / "moved/test02.md").read_text()


def test_the_path_itself_and_homelab_may_not_be_links(quiet, tmp_path):
    (tmp_path / "way").symlink_to(quiet.vault)
    quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(tmp_path / "way")})
    assert quiet.fails() == "link"
    (tmp_path / "out").mkdir()
    (quiet.vault / "Homelab").symlink_to(tmp_path / "out")
    quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(quiet.vault)})
    assert quiet.fails() in ("link", "pages") and not list((tmp_path / "out").iterdir())


def folder(tmp_path) -> notesfolder_remote.Folder:
    return notesfolder_remote.Folder(notesfolder_remote.open_vault(str(tmp_path))[0])


@pytest.mark.parametrize("in_one_step", [True, False])
def test_a_page_that_changes_at_the_last_moment_is_not_overwritten(tmp_path, monkeypatch, in_one_step):
    if not in_one_step:  # a file system without RENAME_NOREPLACE, like some network shares
        def no(*_):
            raise OSError(errno.EINVAL, "")
        monkeypatch.setattr(notesfolder_remote, "rename_new", no)
    f = folder(tmp_path)
    fd = f.dir(("Homelab",), create=True)
    page = tmp_path / "Homelab/a.md"
    assert f.put(fd, "a.md", b"one", None) and page.read_bytes() == b"one"
    seen = f.look(fd, "a.md")
    page.write_text("somebody typed")
    assert f.put(fd, "a.md", b"two", seen) is False and f.put(fd, "a.md", b"two", None) is False
    assert page.read_text() == "somebody typed"
    page.unlink()
    assert f.put(fd, "a.md", b"two", seen) is False
    page.write_text("x")
    f.archive(fd, ("Homelab",), "a.md")
    page.write_text("y")
    f.archive(fd, ("Homelab",), "a.md")
    assert sorted(p.read_text() for p in (tmp_path / "Homelab/Archive").iterdir()) == ["x", "y"]
    assert [p.name for p in (tmp_path / "Homelab").iterdir()] == ["Archive"]  # no temporary file stays


def test_temporary_files_are_hidden_and_tidied_up(place, monkeypatch):
    assert notesfolder_remote.TEMP.startswith(".syncthing.")
    leftover = place.vault / "Homelab/Machines" / f"{notesfolder_remote.TEMP}0011.tmp"
    leftover.write_text("cut off")
    other = place.vault / "Homelab/Machines/.syncthing.test01.md.tmp"
    other.write_text("of Syncthing")
    place.write(background=False)
    assert not leftover.exists() and other.exists()


def test_names_that_lead_elsewhere_are_refused(tmp_path):
    for path in ("Homelab notes/a.md", "Homelab/../a.md", "/etc/a", "Homelab//a", "Homelab"):
        with pytest.raises(notesfolder_remote.Blocked):
            notesfolder_remote.split(path)


class Root:
    """What the program sees of the system when it runs as root."""

    def __init__(self, monkeypatch, uid: int, gid: int = 50, mode: int = 0o755):
        self.did: list[tuple] = []
        self.ids = (0, 0, 0)
        st = os.stat_result((stat.S_IFDIR | mode, 1, 1, 1, uid, gid, 0, 0, 0, 0))
        r = notesfolder_remote.os
        monkeypatch.setattr(r, "geteuid", lambda: 0)
        monkeypatch.setattr(r, "fstat", lambda fd: st)
        for name in ("setgroups", "initgroups", "setresgid", "setresuid"):
            monkeypatch.setattr(r, name, lambda *a, name=name: self.did.append((name, *a)))
        monkeypatch.setattr(r, "getresuid", lambda: next(a[1:] for a in reversed(self.did) if a[0] == "setresuid"))
        monkeypatch.setattr(r, "getresgid", lambda: next(a[1:] for a in reversed(self.did) if a[0] == "setresgid"))


def test_root_becomes_the_owner_of_the_folder(monkeypatch):
    root = Root(monkeypatch, uid=4711)  # no such account: a number of an NFS share
    notesfolder_remote.become_owner(3, safe=True)
    assert root.did == [("setgroups", []), ("setresgid", 50, 50, 50), ("setresuid", 4711, 4711, 4711)]


def test_root_writes_as_root_only_where_nobody_else_can_change_anything(monkeypatch):
    root = Root(monkeypatch, uid=0)
    notesfolder_remote.become_owner(3, safe=True)
    assert root.did == []
    with pytest.raises(notesfolder_remote.Stop) as e:
        notesfolder_remote.become_owner(3, safe=False)
    assert e.value.args[0] == "shared_root"


def test_without_root_only_the_own_folder(monkeypatch):
    monkeypatch.setattr(notesfolder_remote.os, "geteuid", lambda: 12345678)
    with pytest.raises(notesfolder_remote.Stop) as e:
        notesfolder_remote.become_owner(notesfolder_remote.open_vault("/usr")[0], safe=True)
    assert e.value.args[0] == "owner"


def test_a_folder_others_can_write_is_not_safe(tmp_path):
    assert notesfolder_remote.open_vault("/usr")[1] is True
    assert notesfolder_remote.open_vault(str(tmp_path))[1] is False


# --- secrets ----------------------------------------------------------------------------------------------
def test_a_held_page_is_not_written_and_an_older_version_is_reported(place):
    r = place.c.post("/api/secrets", json={"name": "x/y", "value": "hunter2-hunter2", "kind": "password"})
    assert r.status_code in (200, 201), r.text
    place.describe("test01", "it is hunter2-hunter2")
    old = place.read(ONE)
    place.write()
    assert place.read(ONE) == old and place.status()["left"] == [ONE] and not place.waiting()
    (place.vault / ONE).unlink()  # the user takes it away
    place.write(background=False)
    assert place.status()["left"] == [] and ONE not in place.files()
    assert not any("hunter2" in s for s in place.conn.scripts)
    place.describe("test01", "harmless again")
    place.write()
    assert "harmless" in place.read(ONE)


def test_without_the_secret_store_nothing_is_written(place, monkeypatch):
    from proxer.vault import VaultError

    def locked(*_a, **_k):
        raise VaultError("no key")
    monkeypatch.setattr(type(place.c.main.store.vault), "entries", locked)
    asked = len(place.conn.scripts)
    assert place.fails() == "secrets" and len(place.conn.scripts) == asked


def test_no_text_of_a_page_in_the_log(place, caplog):
    caplog.set_level("DEBUG")
    place.describe("test01", "words-of-a-page")
    place.write()
    place.conn.rc = 1
    place.describe("test01", "words-of-another")
    assert place.fails() == "failed"
    assert "words-of" not in caplog.text and "no route" not in caplog.text and "base64" not in caplog.text
    assert "no route" not in json.dumps(place.status())


# --- a machine that does not answer -----------------------------------------------------------------------
def test_an_unreachable_machine_is_told_once_and_tried_again(place):
    place.conn.rc = 255
    place.describe("test01", "new")
    waits = []
    for _ in range(6):
        assert place.fails() == "unreachable"
        waits.append(round(place.status()["next"] - time.time(), -1))
    assert waits == [60, 300, 900, 3600, 3600, 3600] and len(place.told) == 1
    place.w.notify()  # a run started the machine: it may take a minute to boot
    assert place.fails() == "unreachable" and place.status()["next"] - time.time() <= 60
    place.conn.rc = 0
    place.write()
    assert "new" in place.read(ONE) and place.status()["next"] is None and place.status()["last"]["ok"]
    place.conn.rc = 255
    assert place.fails(background=False) == "unreachable" and len(place.told) == 1  # the person sees it
    place.describe("test01", "newer")
    assert place.fails() and len(place.told) == 2


def test_an_answer_that_got_lost(place, monkeypatch):
    """The pages were written, but Proxer never heard of it: they are its own all the same."""
    place.describe("test01", "written unheard")
    real = LocalConnection.run
    monkeypatch.setattr(LocalConnection, "run", lambda self, s, timeout=900: (real(self, s, timeout),
                                                                              Result(255, "", ""))[1])
    assert place.fails() == "unreachable" and "written unheard" in place.read(ONE)
    monkeypatch.setattr(LocalConnection, "run", real)
    place.describe("test01", "the next one")
    place.write()
    assert "the next one" in place.read(ONE) and not place.waiting()


def test_a_first_attempt_that_never_arrived(quiet):
    quiet.conn.rc = 255
    quiet.c.put(URL, json={"enabled": True, "machine": "test01", "path": str(quiet.vault)})
    assert quiet.fails() == "unreachable"
    quiet.conn.rc = 0
    quiet.write()  # an empty folder is right: nothing was written yet
    assert ONE in quiet.files()


def test_a_machine_that_is_off_on_purpose_is_no_failure_to_tell(place, monkeypatch):
    monkeypatch.setattr(place.c.main.engine, "reach", lambda m: (None, "not started in the spec", None))
    place.describe("test01", "new")
    assert place.fails() == "off" and not place.told


def test_the_machine_is_deleted(place):
    files = place.files()
    assert any(u["kind"] == "documentation" for u in place.c.get("/api/usage/machine/test01").json()["used_by"])
    place.c.delete("/api/vms/test01")
    assert place.fails() == "machine" and place.files() == files
    assert place.told[0][0] == "test01" and "Choose another" in place.told[0][1]
    place.describe("test01", "a new one with the name")  # nothing is known about its folder
    place.write()
    assert set(place.waiting().values()) <= {"there"}


def test_an_older_version_of_proxers_own_is_no_change_by_hand(place):
    """After a power cut, or when the machine came back from a backup."""
    first = place.read(ONE)
    for text in ("two", "three"):
        place.describe("test01", text)
        place.write()
    (place.vault / ONE).write_text(first)
    place.write(background=False)
    assert not place.waiting() and "three" in place.read(ONE)


def test_a_restored_older_state_overwrites_nothing(place):
    state = place.c.main.store.state_dir / "documentation.json"
    before = state.read_text()
    place.describe("test01", "newer than the backup")
    place.write()
    state.write_text(before)
    place.write(background=False)  # the same text is taken over
    assert not place.waiting()
    state.write_text(before)
    place.describe("test01", "newest")
    place.write()
    assert place.waiting()[ONE] == "changed" and "newer than the backup" in place.read(ONE)


def test_a_run_on_the_machine_comes_first(place, monkeypatch):
    monkeypatch.setattr(place.w, "busy", lambda name: name == "test01")
    with pytest.raises(notesfolder.Busy):
        place.w.write(background=True)
    r = place.c.post(f"{URL}/write", json={})
    assert r.status_code == 409 and "a run is working on test01" in r.text


def test_a_machine_without_python(place, tmp_path):
    out = subprocess.run(["/bin/bash", "-s"], input=notesfolder.script({"path": "/x", "test": True}), text=True,
                         capture_output=True, env={"PATH": "/nowhere"})
    assert out.stdout.strip() == 'PROXER {"stop": "no_python"}'


# --- the thread -------------------------------------------------------------------------------------------
def test_several_changes_are_written_together(quiet, monkeypatch):
    w = quiet.w
    w.debounce, calls, done = 0.15, [], threading.Event()
    monkeypatch.setattr(w, "write", lambda background: (calls.append(background), done.set()))
    w._thread = None
    w.start()
    for _ in range(4):
        w.notify()
        time.sleep(0.03)
    assert done.wait(5)
    time.sleep(0.3)
    assert calls == [True]
    w.stop()
    w._thread.join(5)
    assert not w._thread.is_alive()


def test_what_starts_it(quiet, monkeypatch):
    called: list[int] = []
    main = quiet.c.main
    monkeypatch.setattr(quiet.w._wake, "set", lambda: called.append(1))
    quiet.describe("test01", "a commit")
    assert called
    called.clear()
    quiet.c.post("/api/secrets", json={"name": "x/y", "value": "hunter2-hunter2", "kind": "password"})
    assert called
    called.clear()

    class Job:
        action, target = "plan", ""
    main.after_job(Job())
    assert called


# --- settings and accounts --------------------------------------------------------------------------------
def test_paths():
    for path in ("notes", "/", "//", "/a/../b", "/a/./b", "/a//b", "/a\nb", "~/vault"):
        with pytest.raises(ValueError):
            NotesFolder(enabled=True, machine="web", path=path)
    assert NotesFolder(enabled=True, machine="web", path="/srv/My vault/").path == "/srv/My vault"
    with pytest.raises(ValueError):
        NotesFolder(enabled=True)


def test_the_test_writes_nothing(quiet):
    def test(path):
        return quiet.c.post(f"{URL}/test", json={"machine": "test01", "path": str(path)}).json()
    r = test(quiet.vault)
    assert r["ok"] and r["empty"] and not r["obsidian"] and not r["homelab"] and r["owner"]
    assert not list(quiet.vault.iterdir()) and not quiet.status()["enabled"]
    (quiet.vault / ".obsidian").mkdir()
    assert test(quiet.vault)["obsidian"]
    r = test(quiet.vault / "nothing")
    assert not r["ok"] and "does not exist" in r["message"]


def test_which_machines(quiet, monkeypatch):
    c = quiet.c
    r = c.put(URL, json={"enabled": True, "machine": "nobody", "path": "/srv/x"})
    assert r.status_code == 422 and "no machine nobody" in r.text
    monkeypatch.setattr(c.main.engine, "hands_off", lambda m, client: "an appliance")
    for call in (c.put(URL, json={"enabled": True, "machine": "test01", "path": "/srv/x"}),
                 c.post(f"{URL}/test", json={"machine": "test01", "path": "/srv/x"})):
        assert call.status_code == 422 and "an appliance" in call.text
    assert [m["name"] for m in quiet.status()["machines"]] == ["test01", "test02"]


def test_switching_off_keeps_the_rest(place):
    r = place.c.put(URL, json={"enabled": False})
    assert (r.json()["machine"], r.json()["path"]) == ("test01", str(place.vault))
    place.describe("test01", "new")
    assert place.write() == 0 and place.c.post(f"{URL}/write", json={}).status_code == 409


def test_an_older_settings_form_keeps_it(place):
    s = place.c.get("/api/settings").json()
    s = s.get("settings", s)
    s.pop("documentation")
    assert place.c.put("/api/settings", json=s).status_code == 200
    assert place.status()["enabled"]


def test_only_admins_change_it(place):
    c = place.c
    for name, role in (("vera", "viewer"), ("olga", "operator")):
        c.post("/api/users", json={"name": name, "password": f"{name}-password", "role": role})
        who = _login(c, name, f"{name}-password")
        got = who.get(URL)
        assert got.status_code == 200 and got.json()["enabled"] and got.json()["machines"] == []
        for method, path, body in (("put", "", {"enabled": False}), ("post", "/write", {}),
                                   ("post", "/test", {"machine": "test01", "path": "/x"}),
                                   ("post", "/choice", {"paths": [ONE], "keep": True})):
            assert getattr(who, method)(URL + path, json=body).status_code == 403


def test_closed_for_an_account_with_some_machines(team):  # noqa: F811
    c, olga = team
    group(c, ["test01"], "read")
    assert olga.get(URL).status_code == 403


def test_a_choice_nobody_asked_for(place):
    r = place.c.post(f"{URL}/choice", json={"paths": [ONE], "keep": True})
    assert r.status_code == 404
