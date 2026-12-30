"""The documentation in a private git repository (proxer.yaml ``documentation`` with ``url``): the vault, kept in step
on the devices with git, for example by the Obsidian plugin Git.

It is the folder of notesfolder.py for the length of one attempt: ``open`` fetches the newest commit of the branch and
puts ``Homelab/`` out of it into a temporary folder, the same program as on a machine compares and writes there, and
``send`` makes one commit of what became of it and pushes that. Rules:

- **Only ``Homelab/`` changes.** The rest of the repository is never written to a disk: the commit takes it over from
  the index as it was fetched.
- **Never forced.** Somebody else pushed in between: the push is refused, and everything starts again from their commit.
- **A branch that is not there** is made only in an empty repository. Otherwise its name is probably wrong.
- A key pair and known_hosts of its own (gitsync.GitSsh): a deploy key belongs to one repository. Nothing in the
  repository can run something here: no hooks, no filters, no configuration of the user or the system.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .documentation import TOP
from .gitsync import GitSsh, GitSyncError, classify
from .models import GIT_SCP_URL_RE, GIT_SSH_URL_RE, NotesFolder, git_remote_host

log = logging.getLogger(__name__)
FETCHED = "refs/proxer/fetched"
AUTHOR = {"GIT_AUTHOR_NAME": "Proxer", "GIT_AUTHOR_EMAIL": "proxer@localhost",
          "GIT_COMMITTER_NAME": "Proxer", "GIT_COMMITTER_EMAIL": "proxer@localhost"}
# Bytes as they are in the repository, whatever its own .gitattributes say
ATTRIBUTES = "* -text -eol -filter -ident -working-tree-encoding\n"


def same_repository(a: str | None, b: str | None) -> bool:
    """Whether two addresses name one repository, as far as their text says."""
    def parts(url: str) -> tuple[str | None, str] | None:
        m = GIT_SSH_URL_RE.match(url) or GIT_SCP_URL_RE.match(url)
        return (git_remote_host(url), m["path"].strip("/").removesuffix(".git").lower()) if m else None

    return bool(a and b) and parts(a or "") == parts(b or "")


class Checkout:
    """The newest state of the branch. ``folder``: the vault, with nothing but ``Homelab/`` in it."""

    def __init__(self, repo: NotesRepo, conf: NotesFolder, work: Path, commit: str | None):
        self.repo, self.conf, self.work, self.commit = repo, conf, work, commit
        self.folder = work / conf.path if conf.path else work

    def test(self) -> dict[str, bool]:
        """What is in the vault, and whether Proxer's key may push: a push that sends nothing."""
        self.repo._push(self.conf, self.commit or self.repo._commit(self.repo._git("write-tree"), None, "Test"),
                        dry_run=True)
        names = self.repo._names(self.commit, self.conf.path)
        return {"obsidian": ".obsidian" in names, "empty": not names, "homelab": TOP in names}

    def send(self) -> bool:
        """Commit and push what changed in ``Homelab/``. False when nothing did."""
        git, top = self.repo._git, "/".join(x for x in (self.conf.path, TOP) if x)
        if not (self.folder / TOP).exists() and not git("ls-files", "--", top):
            return False
        git("add", "--all", "--force", "--", top, work=self.work)
        tree = git("write-tree")
        if self.commit and tree == git("rev-parse", f"{self.commit}^{{tree}}"):
            return False
        self.repo._push(self.conf, self.repo._commit(tree, self.commit, "Homelab documentation"))
        return True


class NotesRepo(GitSsh):
    comment = "proxer-documentation"
    timeout = 180  # for a fetch or a push; the first fetch brings the whole vault

    @contextmanager
    def open(self, conf: NotesFolder) -> Iterator[Checkout]:
        """Raises GitSyncError. One at a time."""
        with self._lock:
            try:
                commit = self._fetch(conf)
            except GitSyncError as e:
                if e.kind in ("local", "error"):  # only a copy: the next attempt makes a new one
                    shutil.rmtree(self.repo, ignore_errors=True)
                raise
            if conf.path and not self._names(commit, conf.path):
                raise GitSyncError("no_folder")
            with tempfile.TemporaryDirectory(prefix="proxer-documentation-") as tmp:
                work = Path(os.path.realpath(tmp))
                self._git("read-tree", *([commit] if commit else ["--empty"]))
                (work / conf.path).mkdir(parents=True, exist_ok=True)
                top = "/".join(x for x in (conf.path, TOP) if x)
                pages = self._git("ls-files", "-z", "--", top)
                self._git("checkout-index", "-z", "--stdin", work=work, stdin=pages)
                yield Checkout(self, conf, work, commit)

    def _fetch(self, conf: NotesFolder) -> str | None:
        """The newest commit of the branch, None when the repository is empty."""
        self.public_key()  # makes sure the pair exists
        if not (self.repo / "HEAD").exists():
            shutil.rmtree(self.repo, ignore_errors=True)
            self.repo.mkdir(parents=True, mode=0o700)
            self._git("init", "-q", "--bare", "--template=", ".")
        for lock in self.repo.glob("*.lock"):  # of a git that was cut off: only one runs here at a time
            lock.unlink(missing_ok=True)
        (self.repo / "info").mkdir(exist_ok=True)
        (self.repo / "info" / "attributes").write_text(ATTRIBUTES)
        ref = f"refs/heads/{conf.branch}"
        heads = [line.split("\t")[-1] for line in
                 self._git("ls-remote", "--heads", "--", str(conf.url), remote=True).splitlines()]
        if ref not in heads:
            if heads:
                shown = ", ".join(h.removeprefix("refs/heads/") for h in heads[:5])
                raise GitSyncError("no_branch", re.sub(r"[^\w./, -]", "?", shown))
            return None
        self._git("fetch", "-q", "--depth=1", "--no-tags", "--no-recurse-submodules", "--", str(conf.url),
                  f"+{ref}:{FETCHED}", remote=True)
        return self._git("rev-parse", "-q", "--verify", f"{FETCHED}^{{commit}}")

    def _names(self, commit: str | None, path: str) -> set[str]:
        """What is in this folder of the commit; nothing when it is no folder."""
        if not commit:
            return set()
        try:
            return set(self._git("ls-tree", "-z", "--name-only", f"{commit}:{path}").split("\0")) - {""}
        except GitSyncError:
            return set()

    def _commit(self, tree: str, parent: str | None, message: str) -> str:
        return self._git("commit-tree", "-m", message, *(["-p", parent] if parent else []), tree)

    def _push(self, conf: NotesFolder, commit: str, dry_run: bool = False) -> None:
        self._git("push", "--porcelain", *(["--dry-run"] if dry_run else []), "--", str(conf.url),
                  f"{commit}:refs/heads/{conf.branch}", remote=True)

    def _git(self, *args: str, work: Path | None = None, stdin: str = "", remote: bool = False) -> str:
        """One git command on the bare repository. Raises GitSyncError with what went wrong."""
        env = {**self._env(), **AUTHOR, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_LITERAL_PATHSPECS": "1",
               "GIT_DIR": str(self.repo)}
        if work:
            env["GIT_WORK_TREE"] = str(work)
        try:
            res = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never",
                                  "-c", "core.quotePath=false", "-c", "gc.autoDetach=false", *args],
                                 cwd=work or self.repo, env=env, input=stdin.encode("utf-8", "surrogateescape"),
                                 capture_output=True, timeout=self.timeout)
        except subprocess.TimeoutExpired as e:
            raise GitSyncError("timeout", f"no answer within {self.timeout} s") from e
        except OSError as e:
            raise GitSyncError("error", f"git cannot be started: {type(e).__name__}") from e
        out, err = (b.decode("utf-8", "surrogateescape") for b in (res.stdout, res.stderr))
        if res.returncode != 0:
            if not remote:  # git's words can name files of the vault: not in the log
                raise GitSyncError("local", args[0])
            kind = classify(f"{out}\n{err}")
            raise GitSyncError(kind, "" if kind == "host_key" else self._clean(err or out))
        return out if "-z" in args else out.strip()
