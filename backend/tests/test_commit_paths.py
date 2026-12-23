"""A save through the API is one commit with exactly its own files and its own author: written and
committed under the store's lock, next to whatever else is lying in the workspace."""
import subprocess
import threading

import pytest
from test_api import env  # noqa: F401 - pytest fixture
from test_bugs_0_7 import static

from proxer.models import VM
from proxer.store import PENDING_COMMITS, Store


def git(st: Store, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=st.root, capture_output=True, text=True, check=True).stdout


def commits(st: Store, n: int) -> list[tuple[str, str, list[str]]]:
    """The last n commits, newest first: (author, subject, files)."""
    out = []
    for h in git(st, "log", f"-{n}", "--format=%H").split():
        author, subject, *files = git(st, "show", "--name-only", "--format=%an%n%s", h).strip().splitlines()
        out.append((author, subject, sorted(f for f in files if f)))
    return out


def status(st: Store) -> list[str]:
    return sorted(git(st, "status", "--porcelain", "-uall").splitlines())


@pytest.fixture
def st(tmp_path):
    store = Store(tmp_path / "ws")
    store.vault.key_file = tmp_path / "vault.key"
    store.init()
    return store


def vm(name: str) -> VM:
    return VM(name=name, modules=[])


def test_two_saves_at_once_are_two_commits_with_their_own_author_and_files(st):
    # Somebody works in the workspace by hand: one file edited, one new, one already staged.
    (st.root / "baseline.yaml").write_text("# edited by hand\nenabled: false\nmodules: []\n")
    (st.root / "notes.txt").write_text("mine")
    (st.root / "staged.txt").write_text("staged by hand")
    git(st, "add", "staged.txt")
    foreign = status(st)
    barrier = threading.Barrier(2)
    errors: list[Exception] = []

    def save(who: str, name: str) -> None:
        try:
            barrier.wait(timeout=10)
            with st.change(f"proxer: add vm {name}", author=who):
                st.save_vm(vm(name))
        except Exception as e:  # noqa: BLE001 - collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=save, args=a) for a in (("user-anna", "web01"), ("user-ben", "db01"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(commits(st, 2)) == [("user-anna", "proxer: add vm web01", ["vms/web01.yaml"]),
                                      ("user-ben", "proxer: add vm db01", ["vms/db01.yaml"])]
    assert status(st) == foreign  # the manual changes are as they were, the staged one still staged
    assert "A  staged.txt" in foreign


def test_a_write_waits_for_the_commit_of_the_one_before(st):
    """The old order was write, write, commit: the first commit took both files under one name."""
    inside, late = threading.Event(), threading.Event()

    def second() -> None:
        inside.wait(timeout=10)
        late.set()
        with st.change("proxer: add vm db01", author="user-ben"):
            st.save_vm(vm("db01"))

    t = threading.Thread(target=second)
    t.start()
    with st.change("proxer: add vm web01", author="user-anna"):
        inside.set()
        late.wait(timeout=10)
        t.join(timeout=0.3)  # the other save is on its way and has to wait for the lock
        assert not (st.vms_dir / "db01.yaml").exists()
        st.save_vm(vm("web01"))
    t.join(timeout=10)
    assert commits(st, 2) == [("user-ben", "proxer: add vm db01", ["vms/db01.yaml"]),
                              ("user-anna", "proxer: add vm web01", ["vms/web01.yaml"])]


def test_deletions_and_module_folders_are_part_of_the_change(st):
    with st.change("proxer: add module demo", author="user-anna") as ch:
        st.save_module("demo", "id: demo\nname: Demo\nsteps: []\n", {"a.conf.j2": "a", "b.conf.j2": "b"}, {"f": "x"})
    assert ch.commit and not ch.pending
    assert ch.paths == ["modules/demo/files/f", "modules/demo/module.yaml", "modules/demo/templates/a.conf.j2",
                        "modules/demo/templates/b.conf.j2"]
    assert commits(st, 1)[0][2] == ch.paths
    with st.change("proxer: update module demo", author="user-ben") as ch:
        st.save_module("demo", "id: demo\nname: Demo\nsteps: []\n", {"a.conf.j2": "changed"}, None)
    assert commits(st, 1) == [("user-ben", "proxer: update module demo",
                               ["modules/demo/templates/a.conf.j2", "modules/demo/templates/b.conf.j2"])]
    (st.root / "notes.txt").write_text("mine")
    with st.change("proxer: remove module demo", author="user-anna"):
        st.delete_module("demo")
    assert commits(st, 1) == [("user-anna", "proxer: remove module demo",
                               ["modules/demo/files/f", "modules/demo/module.yaml",
                                "modules/demo/templates/a.conf.j2"])]
    assert status(st) == ["?? notes.txt"]
    assert git(st, "rev-parse", "--short", "HEAD").strip() != ch.commit


def test_a_change_that_changes_nothing_is_no_commit(st):
    st.save_vm(vm("web01"))
    st.commit("test: web01")
    head = git(st, "rev-parse", "HEAD")
    with st.change("proxer: update vm web01", author="user-anna") as ch:
        st.save_vm(vm("web01"))
    assert (ch.commit, ch.pending, ch.paths) == (None, False, [])
    assert git(st, "rev-parse", "HEAD") == head


def test_a_file_somebody_edited_by_hand_is_committed_only_when_the_change_writes_it(st):
    st.save_vm(vm("web01"))
    st.save_vm(vm("db01"))
    st.commit("test: two vms")
    for name in ("web01", "db01"):
        p = st.vms_dir / f"{name}.yaml"
        p.write_text(p.read_text() + "description: by hand\n")
    with st.change("proxer: update vm web01", author="user-anna"):
        st.save_vm(vm("web01").model_copy(update={"cores": 4}))
    assert commits(st, 1) == [("user-anna", "proxer: update vm web01", ["vms/web01.yaml"])]
    assert status(st) == [" M vms/db01.yaml"]


def test_a_failed_commit_is_kept_and_committed_under_its_author_before_the_next_one(st, monkeypatch, caplog):
    real, broken = st._git, {"on": True}

    def flaky(*args):
        if broken["on"] and args[0] == "commit":
            raise subprocess.CalledProcessError(128, ["git", "commit"], stderr="fatal: Unable to create index.lock")
        return real(*args)

    monkeypatch.setattr(st, "_git", flaky)
    with caplog.at_level("WARNING"):
        with st.change("proxer: add vm web01", author="user-anna") as ch:
            st.save_vm(vm("web01"))
    assert (ch.commit, ch.pending, ch.paths) == (None, True, ["vms/web01.yaml"])
    assert (st.vms_dir / "web01.yaml").exists()
    assert any("saved but not committed" in m for m in caplog.messages)
    assert st.pending_commits() == [{"message": "proxer: add vm web01", "author": "user-anna",
                                     "paths": ["vms/web01.yaml"]}]
    # git is still broken: the same save again writes nothing new and stays one pending change
    with st.change("proxer: add vm web01", author="user-anna") as ch:
        st.save_vm(vm("web01"))
    assert (ch.commit, ch.paths) == (None, [])
    assert len(st.pending_commits()) == 1

    broken["on"] = False
    with st.change("proxer: add vm db01", author="user-ben") as ch:
        st.save_vm(vm("db01"))
    assert ch.commit and not ch.pending
    assert commits(st, 2) == [("user-ben", "proxer: add vm db01", ["vms/db01.yaml"]),
                              ("user-anna", "proxer: add vm web01", ["vms/web01.yaml"])]
    assert st.pending_commits() == []
    assert not (st.state_dir / PENDING_COMMITS).read_text().strip("[]\n ")


def test_a_full_commit_takes_pending_changes_first_and_then_the_rest(st, monkeypatch):
    real, broken = st._git, {"on": True}

    def flaky(*args):
        if broken["on"] and args[0] == "commit":
            raise subprocess.CalledProcessError(128, ["git", "commit"], stderr="index.lock")
        return real(*args)

    monkeypatch.setattr(st, "_git", flaky)
    with st.change("proxer: add vm web01", author="user-anna"):
        st.save_vm(vm("web01"))
    broken["on"] = False
    (st.root / "notes.txt").write_text("by hand")
    assert st.commit("proxer: after apply") is True
    assert commits(st, 2) == [("Proxer", "proxer: after apply", ["notes.txt"]),
                              ("user-anna", "proxer: add vm web01", ["vms/web01.yaml"])]
    assert status(st) == []


def test_commit_with_paths_leaves_everything_else(st):
    st.save_vm(vm("web01"))
    (st.root / "notes.txt").write_text("by hand")
    assert st.commit("proxer: web01 is VM 100", paths=["vms/web01.yaml"]) is True
    assert commits(st, 1) == [("Proxer", "proxer: web01 is VM 100", ["vms/web01.yaml"])]
    assert st.commit("again", paths=["vms/web01.yaml", "vms/none.yaml"]) is False
    assert status(st) == ["?? notes.txt"]


def test_api_save_commits_only_its_file_as_the_user(env):  # noqa: F811
    c = env
    st = c.main.store
    (c.ws / "notes.txt").write_text("by hand")
    (c.ws / "baseline.yaml").write_text((c.ws / "baseline.yaml").read_text() + "# by hand\n")
    assert c.put("/api/vms/web01", json=static("web01", 5)).status_code == 200
    assert commits(st, 1) == [("user-admin", "proxer: add vm web01", ["vms/web01.yaml"])]
    assert c.delete("/api/vms/web01").status_code == 200
    assert commits(st, 1) == [("user-admin", "proxer: remove vm web01", ["vms/web01.yaml"])]
    assert c.delete("/api/vms/web01").status_code == 404
    assert status(st) == [" M baseline.yaml", "?? notes.txt"]


def test_the_answer_of_a_save_says_what_became_of_the_commit(env):  # noqa: F811
    c = env
    st = c.main.store
    r = c.post("/api/vms", json=static("web01", 5))
    assert r.status_code == 201
    assert r.headers["X-Proxer-Commit"] == git(st, "rev-parse", "--short", "HEAD").strip()
    assert c.put("/api/vms/web01", json=static("web01", 5)).headers["X-Proxer-Commit"] == "unchanged"
    assert "X-Proxer-Commit" not in c.get("/api/vms/web01").headers
    assert "X-Proxer-Commit" not in c.delete("/api/vms/none").headers  # 404: nothing was saved
    assert c.get("/api/history/pending").json() == []


def test_git_failure_is_saved_locally_commit_pending_and_a_retry_creates_nothing_twice(env):  # noqa: F811
    c = env
    st = c.main.store
    real, broken = st._git, {"on": True}

    def flaky(*args, **kw):
        if broken["on"] and args[0] == "commit":
            raise subprocess.CalledProcessError(128, ["git", "commit"], stderr="fatal: Unable to create index.lock")
        return real(*args, **kw)

    st._git = flaky
    try:
        head = git(st, "rev-parse", "HEAD")
        r = c.post("/api/vms", json=static("web01", 5))
        assert r.status_code == 201, r.text  # saved in the workspace: git's failure is not the request's
        assert r.headers["X-Proxer-Commit"] == "pending"
        assert (c.ws / "vms" / "web01.yaml").exists()
        assert c.get("/api/history/pending").json() == [
            {"message": "proxer: add vm web01", "author": "user-admin", "paths": ["vms/web01.yaml"]}]
        assert git(st, "rev-parse", "HEAD") == head
        assert all("add vm web01" not in row["subject"] for row in c.get("/api/history").json())

        # the retry while git is still down: the machine exists, so creating it again is refused and saving
        # it again changes nothing; the answer still says that a commit is pending
        assert c.post("/api/vms", json=static("web01", 5)).status_code == 409
        r = c.put("/api/vms/web01", json=static("web01", 5))
        assert (r.status_code, r.headers["X-Proxer-Commit"]) == (200, "pending")
        assert len(c.get("/api/history/pending").json()) == 1

        broken["on"] = False
        r = c.put("/api/vms/web01", json=static("web01", 5))  # the retry once git works again
        assert r.status_code == 200
    finally:
        st.__dict__.pop("_git", None)
    assert r.headers["X-Proxer-Commit"] == git(st, "rev-parse", "--short", "HEAD").strip()
    assert commits(st, 1) == [("user-admin", "proxer: add vm web01", ["vms/web01.yaml"])]
    assert c.get("/api/history/pending").json() == []
    assert [row["subject"] for row in c.get("/api/history").json()].count("proxer: add vm web01") == 1
    assert [v["vm"]["name"] if "vm" in v else v["name"] for v in c.get("/api/vms").json()] == ["web01"]
