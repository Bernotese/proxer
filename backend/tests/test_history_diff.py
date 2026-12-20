"""The history shows, per commit, the files and a bounded diff without credentials and without the
paths the file browser hides; a run is linked to the commit it started from. Nothing is put back."""
import subprocess

import pytest
from test_api import env, run  # noqa: F401 - pytest fixture
from test_bugs_0_7 import static

from proxer.logs import redact
from proxer.models import VM
from proxer.store import DIFF_MAX_BYTES, DIFF_MAX_FILES, DIFF_MAX_LINES, Store


def git(st: Store, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=st.root, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def st(tmp_path):
    store = Store(tmp_path / "ws")
    store.vault.key_file = tmp_path / "vault.key"
    store.init()
    return store


def commit(st: Store, message: str) -> str:
    assert st.commit(message)
    return git(st, "rev-parse", "HEAD").strip()


def by_path(detail: dict) -> dict[str, dict]:
    return {f["path"]: f for f in detail["files"]}


def test_first_commit_lists_every_file_as_added(st):
    first = git(st, "rev-list", "--max-parents=0", "HEAD").strip()
    d = st.commit_detail(first)
    assert (d["id"], d["subject"], d["author"]) == (first, "proxer: initialize workspace", "Proxer")
    assert d["hash"] == git(st, "rev-parse", "--short", first).strip()
    files = by_path(d)
    assert {"proxer.yaml", "baseline.yaml", ".gitignore"} <= set(files)
    assert all(f["status"] == "added" and f["deleted"] == 0 for f in files.values())
    assert files[".gitignore"]["diff"] == "@@ -0,0 +1,2 @@\n+# Managed by Proxer\n+.proxer/"


def test_change_and_deletion(st):
    st.save_vm(VM(name="web01", modules=[]))
    commit(st, "add")
    st.save_vm(VM(name="web01", modules=[], cores=4))
    changed = st.commit_detail(commit(st, "more cores"))
    f = by_path(changed)["vms/web01.yaml"]
    assert (f["status"], f["added"], f["deleted"], f["binary"], f["truncated"]) == ("modified", 1, 1, False, False)
    assert "-cores: 2" in f["diff"] and "+cores: 4" in f["diff"] and f["diff"].startswith("@@ ")
    assert "diff --git" not in f["diff"] and "+++" not in f["diff"]
    st.delete_vm("web01")
    gone = st.commit_detail(commit(st, "remove")[:8])  # a short hash names the commit as well
    f = by_path(gone)["vms/web01.yaml"]
    assert (f["status"], f["added"]) == ("deleted", 0) and f["deleted"] > 3
    assert all(line.startswith(("-", "@@")) for line in f["diff"].splitlines())
    assert [x["path"] for x in gone["files"]] == ["vms/web01.yaml"]


def test_binary_file_is_listed_without_content(st):
    d = st.modules_dir / "demo" / "files"
    d.mkdir(parents=True)
    (d / "blob.bin").write_bytes(bytes(range(256)) * 8)
    f = by_path(st.commit_detail(commit(st, "a binary file")))["modules/demo/files/blob.bin"]
    assert (f["status"], f["binary"], f["diff"], f["added"], f["deleted"]) == ("added", True, None, 0, 0)


def test_large_changes_are_cut_per_file_per_commit_and_by_file_count(st):
    (st.root / "long.txt").write_text("".join(f"line {i}\n" for i in range(DIFF_MAX_LINES * 3)))
    f = by_path(st.commit_detail(commit(st, "a long file")))["long.txt"]
    assert f["truncated"] and f["added"] == DIFF_MAX_LINES * 3
    assert len(f["diff"].splitlines()) == DIFF_MAX_LINES

    wide = "x" * (DIFF_MAX_BYTES // DIFF_MAX_LINES)
    for n in range(3):  # each file fits its line limit; together they are more than one answer may carry
        (st.root / f"wide-{n}.txt").write_text("".join(f"{wide}\n" for _ in range(DIFF_MAX_LINES - 5)))
    files = st.commit_detail(commit(st, "three wide files"))["files"]
    assert sum(len(f["diff"] or "") for f in files) <= DIFF_MAX_BYTES
    assert [f["truncated"] for f in files] == [False, True, True] and files[2]["diff"] is None

    for n in range(DIFF_MAX_FILES + 5):
        (st.root / f"many-{n:03}.txt").write_text("x\n")
    files = st.commit_detail(commit(st, "many files"))["files"]
    assert len(files) == DIFF_MAX_FILES + 5  # every file is named
    assert [f["diff"] is not None for f in files] == [True] * DIFF_MAX_FILES + [False] * 5
    assert all(f["truncated"] for f in files[DIFF_MAX_FILES:])


def test_protected_paths_are_counted_never_shown(st):
    """An old workspace could have .proxer/ or a secrets.yml in git: the file browser hides those paths."""
    (st.root / "secrets.yml").write_text("db:\n  password: hunter2hunter2\n")
    (st.state_dir / "outputs.json").write_text('{"web01": 100}')
    git(st, "add", "-f", "secrets.yml", ".proxer/outputs.json")
    (st.root / "notes.txt").write_text("hello\n")
    d = st.commit_detail(commit(st, "old workspace"))
    assert [f["path"] for f in d["files"]] == ["notes.txt"]
    assert d["hidden"] == 2
    assert "hunter2" not in str(d) and "outputs.json" not in str(d)


def test_the_diff_passes_the_scrub_before_it_leaves_the_store(st):
    (st.root / "notes.txt").write_text("db_password = hunter2hunter2\nplain line\n")
    f = by_path(st.commit_detail(commit(st, "notes"), scrub=redact))["notes.txt"]
    assert "hunter2" not in f["diff"] and "db_password = ***" in f["diff"] and "+plain line" in f["diff"]


@pytest.mark.parametrize("ref", ["", "HEAD", "main", "HEAD~1", "--all", "zzzz", "abc", "deadbeef", "-p", "a" * 41])
def test_only_a_hash_of_an_existing_commit_is_a_commit(st, ref):
    assert st.commit_detail(ref) is None


def test_api_shows_the_scrubbed_diff_and_the_runs_of_a_commit(env):  # noqa: F811
    c = env
    st = c.main.store
    c.main.vault.put("apps/db", "s3cr3t-in-the-vault", "password", "", "test")
    assert c.put("/api/vms/web01", json=static("web01", 5)).status_code == 200
    (c.ws / "notes.txt").write_text("api_token=abcdef123456\nthe value s3cr3t-in-the-vault typed by mistake\n")
    st.commit("notes by hand")
    head = git(st, "rev-parse", "HEAD").strip()
    short = c.get("/api/history").json()[0]["hash"]

    d = c.get(f"/api/history/{short}").json()
    assert (d["id"], d["hash"], d["subject"], d["hidden"], d["runs"]) == (head, short, "notes by hand", 0, [])
    diff = d["files"][0]["diff"]
    assert "abcdef123456" not in diff and "s3cr3t" not in diff
    assert "+api_token=***" in diff and "+the value *** typed by mistake" in diff

    # a run remembers the commit it started from; the commit names the run (the run's own commit comes after)
    j = run(c, "plan")
    assert j["commit"] == head
    assert c.get("/api/jobs").json()[0]["commit"] == head
    runs = c.get(f"/api/history/{head}").json()["runs"]
    assert [(r["id"], r["action"], r["status"]) for r in runs] == [(j["id"], "plan", "succeeded")]

    assert c.get("/api/history/pending").json() == []  # still its own route
    for bad in ("deadbeef", "HEAD", "main"):
        assert c.get(f"/api/history/{bad}").status_code == 404
    assert git(st, "status", "--porcelain").strip() == ""  # looking at the history changes nothing
