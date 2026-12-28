"""Writes the documentation into a folder. This file is sent to the machine that has the folder (notesfolder.py)
and runs there under its python3, so it uses the standard library only and works from Python 3.8 on. Its input is one
JSON document on stdin, its answer one line of JSON.

It starts as root and gives that up before it reads or writes anything in the folder: it becomes the owner of the
folder. A folder of root stays with root only when nobody else can change it or a folder above it. Every folder is
opened by its name in the one before (``dir_fd``) and never through a link, so nobody can swap one for a link on the
way. A page is compared, and right before it is replaced its identity is compared once more.
"""
import base64
import errno
import hashlib
import json
import os
import pwd
import stat
import sys

try:
    import ctypes
except ImportError:  # a small python3: rename_new() is done in two steps
    ctypes = None

TOP, ARCHIVE = "Homelab", "Archive"
# Syncthing never syncs a file with this beginning (docs.syncthing.net/users/syncing.html), and it has no .md ending
TEMP = ".syncthing.proxer-"
WALK = os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
BIG = 20 * 2**20  # no page is that long: not read, and so never the same
NO_LINKS = (errno.EPERM, errno.EOPNOTSUPP, errno.ENOSYS, errno.EMLINK, errno.EACCES, errno.EINVAL)
FULL = {errno.ENOSPC: "full", errno.EDQUOT: "full", errno.EROFS: "read_only"}


class Stop(Exception):
    """Nothing more is written. ``args``: the kind of problem, a detail."""


class Blocked(Exception):
    """This page is not written: something that is no folder is in its way."""


def others_may_write(st):
    return st.st_uid != 0 or bool(st.st_mode & 0o022)


def enter(name, parent):
    try:
        return os.open(name, WALK, dir_fd=parent)
    except OSError as e:
        if e.errno in (errno.ENOTDIR, errno.ELOOP):
            st = os.stat(name, dir_fd=parent, follow_symlinks=False)
            raise Blocked("link" if stat.S_ISLNK(st.st_mode) else "no_folder") from None
        raise


def open_vault(path):
    """The folder, and whether root alone decides what is at this path."""
    fd = os.open("/", WALK)
    safe, so_far = not others_may_write(os.fstat(fd)), ""
    for part in path.strip("/").split("/"):
        so_far += "/" + part
        try:
            below = enter(part, fd)
        except FileNotFoundError:
            raise Stop("missing", so_far) from None
        except PermissionError:
            raise Stop("denied", so_far) from None
        except Blocked as e:
            raise Stop(str(e), so_far) from None
        os.close(fd)
        fd = below
        safe = safe and not others_may_write(os.fstat(fd))
    return fd, safe


def become_owner(fd, safe):
    """Root's rights are given up here, for good."""
    st, me = os.fstat(fd), os.geteuid()
    if me != 0:
        if st.st_uid != me:
            raise Stop("owner", str(st.st_uid))
        return
    if st.st_uid == 0:
        if not safe:
            raise Stop("shared_root")
        return
    try:
        user = pwd.getpwuid(st.st_uid)
        os.initgroups(user.pw_name, user.pw_gid)
        gid = user.pw_gid
    except KeyError:  # a number without an account, as on an NFS share
        os.setgroups([])
        gid = st.st_gid or st.st_uid
    os.setresgid(gid, gid, gid)
    os.setresuid(st.st_uid, st.st_uid, st.st_uid)
    if os.getresuid() != (st.st_uid,) * 3 or os.getresgid() != (gid,) * 3:
        raise Stop("denied", "")


class Look:
    """What is at the name of a page: its hash ("" for what is no readable file) and its identity."""

    def __init__(self, sha, st):
        self.sha, self.id = sha, identity(st)


def identity(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class Folder:
    def __init__(self, vault):
        self.vault = vault
        mode = stat.S_IMODE(os.fstat(vault).st_mode)
        # the rights of the vault folder, but nothing for everybody to write
        self.dir_mode = (mode & 0o775) | 0o700
        self.file_mode = (mode & 0o664) | 0o600
        self.dirs, self.clean = {}, set()

    def dir(self, parts, create=False):
        """The folder ``parts`` below the vault, None when it is not there."""
        parts = tuple(parts)
        if not parts:
            return self.vault
        if parts in self.dirs:
            return self.dirs[parts]
        parent = self.dir(parts[:-1], create)
        if parent is None:
            return None
        try:
            fd = enter(parts[-1], parent)
        except FileNotFoundError:
            if not create:
                return None
            os.mkdir(parts[-1], self.dir_mode, dir_fd=parent)
            fd = enter(parts[-1], parent)
        if os.geteuid() == 0 and others_may_write(os.fstat(fd)):
            raise Blocked("shared_root")
        self.dirs[parts] = fd
        return fd

    def sync(self):
        """The new names have to survive a power cut, not only the content."""
        for fd in self.dirs.values():
            real = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=fd)
            try:
                os.fsync(real)
            except OSError:  # not every file system can
                pass
            finally:
                os.close(real)

    def tidy(self, parts):
        """Temporary files of an earlier attempt that was cut off."""
        fd = self.dir(parts)
        if fd is None or parts in self.clean:
            return
        self.clean.add(parts)
        real = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=fd)
        try:
            names = os.listdir(real)
        finally:
            os.close(real)
        for name in names:
            if name.startswith(TEMP) and name.endswith(".tmp"):
                remove(name, fd)

    def look(self, fd, name):
        if fd is None:
            return None
        try:
            st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_size > BIG:
            return Look("", st)
        f = os.open(name, READ, dir_fd=fd)
        try:
            st, sha = os.fstat(f), hashlib.sha256()
            if not stat.S_ISREG(st.st_mode):
                return Look("", st)
            while True:
                part = os.read(f, 1 << 16)
                if not part:
                    return Look(sha.hexdigest(), st)
                sha.update(part)
        finally:
            os.close(f)

    def put(self, fd, name, data, seen):
        """Write a page in one step. ``seen``: what is there and may be replaced, None: nothing is there. False when
        that is not true any more."""
        temp = TEMP + os.urandom(8).hex() + ".tmp"
        f = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, self.file_mode,
                    dir_fd=fd)
        try:
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(f, view):]
                os.fsync(f)
            finally:
                os.close(f)
            if seen is None:
                return take_name(fd, temp, fd, name)
            try:
                if identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != seen.id:
                    return False
            except FileNotFoundError:
                return False
            os.rename(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
            return True
        finally:
            remove(temp, fd)

    def archive(self, fd, parts, name):
        """Move what is at this name to the archive, whatever it is by now. Nothing there is overwritten."""
        to = self.dir((TOP, ARCHIVE) + tuple(parts[1:]), create=True)
        stem, dot, ending = name.rpartition(".")
        for n in range(1, 1000):
            target = name if n == 1 else f"{stem} ({n}){dot}{ending}"
            if take_name(fd, name, to, target):
                return
        raise OSError(errno.EEXIST, "too many versions in the archive")


def take_name(src, old, dst, new):
    """Rename, but never over something. False when the name is taken."""
    try:
        return rename_new(src, old, dst, new)
    except OSError as e:
        if e.errno not in NO_LINKS:
            raise
    # The file system cannot do it in one step: take the name with an empty file, then rename over that
    try:
        f = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dst)
    except FileExistsError:
        return False
    os.close(f)
    try:
        os.rename(old, new, src_dir_fd=src, dst_dir_fd=dst)
    except OSError:
        remove(new, dst)
        raise
    return True


def rename_new(src, old, dst, new):
    """renameat2(RENAME_NOREPLACE)."""
    call = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None) if ctypes else None
    if call is None:
        raise OSError(errno.ENOSYS, "renameat2")
    if call(src, os.fsencode(old), dst, os.fsencode(new), ctypes.c_uint(1)) == 0:
        return True
    code = ctypes.get_errno()
    if code == errno.EEXIST:
        return False
    raise OSError(code, os.strerror(code))


def remove(name, fd):
    try:
        os.unlink(name, dir_fd=fd)
    except FileNotFoundError:
        pass


def split(path):
    parts = path.split("/")
    if parts[0] != TOP or len(parts) < 2 or any(p in ("", ".", "..") or "\0" in p for p in parts):
        raise Blocked("name")
    return tuple(parts[:-1]), parts[-1]


def page(folder, item):
    """One page: written, same, or why it was left alone: changed, there (not known), deleted."""
    parts, name = split(item["path"])
    folder.tidy(parts)
    fd = folder.dir(parts)
    now, over = folder.look(fd, name), item["over"]
    if now is None:
        if item["sha"] and not over:
            return "deleted"
    elif now.sha == item["new"]:
        return "same"
    elif now.sha not in item["known"]:
        if not over:
            return "changed" if item["known"] else "there"
        folder.archive(fd, parts, name)
        now = None
    fd = folder.dir(parts, create=True)
    return "written" if folder.put(fd, name, base64.b64decode(item["data"]), now) else "changed"


def gone(folder, item):
    """A page that is not in the documentation any more: archived, missing, or changed."""
    parts, name = split(item["path"])
    fd = folder.dir(parts)
    now = folder.look(fd, name)
    if now is None:
        return "missing"
    if now.sha not in item["known"] and not item["over"]:
        return "changed"
    folder.archive(fd, parts, name)
    return "archived"


def there(folder, path):
    parts, name = split(path)
    try:
        return folder.look(folder.dir(parts), name) is not None
    except Blocked:  # something is
        return True


def write(folder, job, results):
    confirmed = [i["path"] for i in job["files"] + job["gone"] if i["sha"]] + job["others"]
    if confirmed and not any(there(folder, p) for p in confirmed):
        raise Stop("gone")
    for item in job["files"] + job["gone"]:
        try:
            results[item["path"]] = (page if "new" in item else gone)(folder, item)
        except Blocked as e:
            results[item["path"]] = "error: " + str(e)
        except OSError as e:
            if e.errno in FULL:
                raise Stop(FULL[e.errno]) from None
            results[item["path"]] = "error: " + os.strerror(e.errno or 0)
    folder.sync()
    for path in job["held"]:
        results[path] = "present" if there(folder, path) else "missing"


def test(folder):
    vault = folder.vault
    real = os.open(".", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC, dir_fd=vault)
    names = os.listdir(real)
    os.close(real)
    top = folder.dir((TOP,))
    if not os.access(".", os.W_OK | os.X_OK, dir_fd=vault if top is None else top):
        raise Stop("denied", "")
    uid = os.geteuid()
    try:
        owner = pwd.getpwuid(uid).pw_name
    except KeyError:
        owner = str(uid)
    return {"owner": owner, "obsidian": ".obsidian" in names, "empty": not names, "homelab": top is not None}


def main():
    job, results = json.load(sys.stdin), {}
    out = {"results": results}
    os.umask(0)
    try:
        fd, safe = open_vault(job["path"])
        become_owner(fd, safe)
        folder = Folder(fd)
        try:
            if job["test"]:
                out.update(test(folder))
            else:
                write(folder, job, results)
        except Blocked as e:
            raise Stop(str(e), job["path"] + "/" + TOP) from None
        except PermissionError:
            raise Stop("denied", "") from None
        except OSError as e:
            raise Stop(FULL.get(e.errno, "failed"), os.strerror(e.errno or 0)) from None
    except Stop as e:
        out["stop"], out["detail"] = e.args[0], e.args[1] if len(e.args) > 1 else ""
    print("PROXER " + json.dumps(out))


if __name__ == "__main__":
    main()
