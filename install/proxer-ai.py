#!/usr/bin/python3 -I
"""The language model of the AI mode, in the container of Proxer itself (proxer-ai.service).

The web service only says whether the model is wanted: it writes a file with a random mark, /run/proxer-ai/on, and
takes it away again. systemd sees the file (proxer-ai.path) and starts this program as the user proxer-ai, who can read
nothing of Proxer's. It loads the program (llama.cpp) and the model, each of a fixed version with its checksum, runs
them, and writes how it goes into /var/lib/proxer-ai/status.json. When the file is gone, everything that was loaded is
deleted again. A new mark is another attempt after one that failed.

Only the standard library of the system's Python.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

WANTED = Path("/run/proxer-ai/on")
HOME = Path("/var/lib/proxer-ai")

# As in backend/proxer/builtin/proxer-ai/module.yaml, which has the model on a machine of its own
# (backend/tests/test_ai_here.py compares them).
PROGRAM = "llama-b13876"
PROGRAM_URL = "https://github.com/ggml-org/llama.cpp/releases/download/b13876/llama-b13876-bin-ubuntu-x64.tar.gz"
PROGRAM_SHA256 = "c6d9e1fc078b2e0de8321f014c93356b2495ccc4522482e255e5f45b161c4fe5"
MODEL = "proxer-chat-1-Q4_K_M.gguf"
MODEL_URL = "https://github.com/Bernotese/proxer/releases/download/chat-model-1/proxer-chat-1-Q4_K_M.gguf"
MODEL_SHA256 = "b5ff63a37a6577b4f581b4a8ea139169d4e96b21bbdc03e43a632acc63049cbe"
PORT = 9001
# It keeps no old conversations in memory: the container is shared with Proxer.
OPTIONS = ["--jinja", "-c", "8192", "-np", "1", "--cache-ram", "0", "--no-ui", "--offline", "--host", "127.0.0.1",
           "--port", str(PORT)]
# After five minutes without a question the model leaves the memory; the next question loads it again. Not with a mark
# that ends like this (backend/proxer/ai/here.py).
IDLE = ["--sleep-idle-seconds", "300"]
KEEP = "-keep"

CHUNK = 1 << 20
ATTEMPTS = 6  # of a download; each goes on where the last one stopped
PAUSE = 10.0  # seconds between them
LOOK = 1.0  # seconds between two looks at the file
START_WITHIN = 180  # seconds until the model answers
QUICK = 60  # seconds: a server that ends sooner than this did not work


class NotWanted(Exception):
    """Switched off, or switched on anew, in the meantime."""


class Failed(Exception):
    """The text is for the person who switched it on."""


class Runner:
    def __init__(self) -> None:
        self.mark = ""
        self.server: subprocess.Popen | None = None

    # --- what is wanted, and how it goes ------------------------------------------------------
    def wanted(self) -> str:
        try:
            with open(WANTED, encoding="ascii", errors="replace") as f:
                return f.read(64).strip()
        except OSError:
            return ""

    def still(self) -> None:
        if self.wanted() != self.mark:
            raise NotWanted

    def rest(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.still()
            time.sleep(min(LOOK, seconds))

    def say(self, state: str, text: str = "") -> None:
        """``state``: loading, running or failed."""
        tmp = HOME / "status.json.new"
        try:
            tmp.write_text(json.dumps({"mark": self.mark, "state": state, "text": text}))
            tmp.chmod(0o644)
            os.replace(tmp, HOME / "status.json")
        except OSError as e:  # a full disk: the download says so
            print(f"the state could not be written ({type(e).__name__})", flush=True)

    # --- the two downloads --------------------------------------------------------------------
    def fetch(self, url: str, sha256: str, to: Path, what: str) -> None:
        part = to.with_name(to.name + ".part")
        for attempt in range(1, ATTEMPTS + 1):
            try:
                self._load(url, part, what)
                break
            except urllib.error.HTTPError as e:
                if e.code == 416:  # nothing is left to load
                    break
                why, again = f"HTTP {e.code}", e.code >= 500 or e.code == 429
            except OSError as e:  # URLError, a timeout, a line that broke, a full disk
                why = str(getattr(e, "reason", None) or e)
                again = e.errno not in (28, 122)  # no space, over quota
            if not again or attempt == ATTEMPTS:
                raise Failed(f"{what} could not be loaded: {why}"[:300])
            print(f"{what}: {why}, trying again", flush=True)
            self.rest(PAUSE)
        self.say("loading", f"Checking {what}")
        found = hashlib.sha256()
        with open(part, "rb") as f:
            while data := f.read(CHUNK):
                found.update(data)
                self.still()
        if found.hexdigest() != sha256:
            part.unlink()
            raise Failed(f"{what} that was loaded is not the one Proxer expects")
        os.replace(part, to)

    def _load(self, url: str, part: Path, what: str) -> None:
        there = part.stat().st_size if part.exists() else 0
        ask = urllib.request.Request(url, headers={"User-Agent": "proxer", **(
            {"Range": f"bytes={there}-"} if there else {})})
        with urllib.request.urlopen(ask, timeout=60) as r:
            if there and r.status != 206:
                there = 0
            size, shown = there + int(r.headers.get("Content-Length") or 0), ""
            with open(part, "ab" if there else "wb") as f:
                while data := r.read(CHUNK):
                    f.write(data)
                    there += len(data)
                    now = f"Downloading {what}" + (f", {100 * there // size} %" if size else "")
                    if now != shown:
                        self.say("loading", now)
                        shown = now
                    self.still()
        if there < size:
            raise ConnectionError("the line broke")

    def install(self) -> None:
        if platform.machine() != "x86_64":
            raise Failed(f"The model needs a 64-bit Intel or AMD processor, this is {platform.machine()}.")
        keep = {PROGRAM, MODEL, MODEL + ".part", "status.json"}
        clear(keep)  # an older version, or half of one
        if not (HOME / PROGRAM / "llama-server").exists():
            archive, new = HOME / "program.tar.gz", HOME / "new"
            self.fetch(PROGRAM_URL, PROGRAM_SHA256, archive, "the program")
            new.mkdir()
            r = subprocess.run(["tar", "-xzf", str(archive), "-C", str(new), "--no-same-owner"], check=False,
                               capture_output=True, text=True)
            if r.returncode or not (new / PROGRAM / "llama-server").exists():
                raise Failed("The program could not be unpacked: " + (r.stderr.strip() or "it is not in there")[:200])
            os.replace(new / PROGRAM, HOME / PROGRAM)
            clear(keep)
        if not (HOME / MODEL).exists():
            self.fetch(MODEL_URL, MODEL_SHA256, HOME / MODEL, "the model")

    # --- the server ---------------------------------------------------------------------------
    def serve(self) -> None:
        """Runs it until it is not wanted any more, and starts it again when it ends."""
        quick = 0
        while True:
            self.say("loading", "Starting the model")
            began = time.monotonic()
            threads = cores()
            self.server = subprocess.Popen([str(HOME / PROGRAM / "llama-server"), "-m", str(HOME / MODEL), *OPTIONS,
                                            *([] if self.mark.endswith(KEEP) else IDLE), "-t", str(threads)], cwd=HOME, stdin=subprocess.DEVNULL)
            up = False
            while self.server.poll() is None:
                if not up and answers():
                    up = True
                    self.say("running")
                elif not up and time.monotonic() - began > START_WITHIN:
                    self.stop()
                    raise Failed("The model did not start in time.")
                elif up and cores() != threads and not busy():
                    print(f"the container has {cores()} cores for the model now, it starts anew", flush=True)
                    self.stop()
                    break
                self.rest(LOOK)
            if self.server is None:
                continue
            code = self.server.returncode
            quick = quick + 1 if time.monotonic() - began < QUICK else 0
            why = "there is not enough memory" if code == -signal.SIGKILL else f"exit code {code}"
            print(f"the server ended: {why}", flush=True)
            if quick >= 3:
                raise Failed(f"The model does not stay up: {why}.")
            self.rest(5)

    def stop(self) -> None:
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(15)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait()
        self.server = None

    def main(self) -> int:
        while mark := self.wanted():
            self.mark = mark
            try:
                try:
                    self.install()
                    self.serve()
                except (Failed, OSError) as e:
                    print(f"failed: {e}", flush=True)
                    self.stop()
                    self.say("failed", str(e)[:400])
                    while True:  # until somebody tries again or switches it off
                        self.rest(3600)
            except NotWanted:
                pass
            finally:
                self.stop()
        clear(set())
        return 0


def clear(keep: set[str]) -> None:
    for p in HOME.iterdir():
        if p.name in keep:
            continue
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)


def cores() -> int:
    """How many the model uses. Somebody may give the container more while it runs."""
    return min(len(os.sched_getaffinity(0)), 4)


def ask(path: str) -> bytes | None:
    try:
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(f"http://127.0.0.1:{PORT}{path}", timeout=5) as r:
            return r.read()
    except OSError:
        return None


def answers() -> bool:
    return ask("/health") is not None


def busy() -> bool:
    """Whether it is answering right now."""
    try:
        return any(slot.get("is_processing") for slot in json.loads(ask("/slots") or b"[]"))
    except (ValueError, AttributeError, TypeError):
        return False


if __name__ == "__main__":
    # systemd stops it: an update, a restart of the container. What was loaded stays.
    def ended(*_: object) -> None:
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, ended)
    sys.exit(Runner().main())
