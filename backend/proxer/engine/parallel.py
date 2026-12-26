"""Several machines at once, for what only reads: the checks of a run wait for SSH nearly all of their time.

A run has one log. So a machine that is worked on next to others talks to a buffer, and the thread of the run writes
everything it said in one block when the machine is done.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from . import Reporter, cancelled

log = logging.getLogger(__name__)
T = TypeVar("T")
R = TypeVar("R")
LEFT = "! cancelled: the remaining machines are skipped"


class Buffer:
    """Keeps what is logged until ``replay``. Everything else (who the run is, whether it was cancelled) is asked of
    the reporter behind it."""

    def __init__(self, inner: Reporter):
        self._inner = inner
        self._said: list[tuple[str, dict[str, Any] | None]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    def log(self, line: str) -> None:
        self._said.append((line, None))

    def event(self, etype: str, **data: Any) -> None:
        self._said.append((etype, {"t": time.time(), **data}))  # when it happened, not when it is written

    def replay(self) -> None:
        for what, data in self._said:
            if data is None:
                self._inner.log(what)
            else:
                self._inner.event(what, **data)


@dataclass
class Done(Generic[T, R]):
    results: list[R] = field(default_factory=list)  # in the order of the items
    left: list[T] = field(default_factory=list)  # what a cancel left out
    broken: list[T] = field(default_factory=list)  # what raised
    error: Exception | None = None  # the first of those errors, in the order of the items

    def check(self) -> None:
        """Raise the error. For the end: what the other machines brought is to be used first."""
        if self.error is not None:
            raise self.error


def _nothing(*_: Any) -> None:
    pass


def each(r: Reporter, items: Sequence[T], limit: int, work: Callable[[Reporter, T], R], *,
               begin: Callable[[T], None] = _nothing, block: Callable[[T | None], None] = _nothing,
               end: Callable[[T, R], None] = _nothing, name: Callable[[T], str] = str) -> Done[T, R]:
    """``work(reporter, item)`` for every item, up to ``limit`` of them at once. A cancel starts no further
    item; those in work finish.

    ``begin``: the item starts, said at once (from its thread). ``block``: what is logged from now on belongs to this
    item (None: to none). ``end``: it is done and logged. An item that raises does not stop the others, and
    nothing is raised here: the caller looks at ``Done`` and calls ``check``. With one at a time everything is written
    live, and an error ends it."""
    results: dict[int, R] = {}
    if limit < 2 or len(items) < 2:
        for i, item in enumerate(items):
            if cancelled(r):
                r.log(LEFT)
                return Done(list(results.values()), list(items[i:]))
            block(item)
            begin(item)
            try:
                results[i] = work(r, item)
            except Exception as e:  # noqa: BLE001 - raised by the caller
                return Done(list(results.values()), [], [item], e)
            end(item, results[i])
        return Done(list(results.values()))

    def one(i: int) -> tuple[Buffer, list[R], Exception | None] | None:
        if cancelled(r):
            return None
        begin(items[i])
        out = Buffer(r)
        try:
            return out, [work(out, items[i])], None
        except Exception as e:  # noqa: BLE001 - raised by the caller, when the others are done
            return out, [], e

    errors: dict[int, Exception] = {}
    left: list[int] = []
    workers = min(limit, len(items))
    r.log(f"… {len(items)} machines, up to {workers} at once: the log of each follows when it is done")
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="proxer-machine") as pool:
        running = {pool.submit(one, i): i for i in range(len(items))}
        for f in as_completed(running):
            i, done = running[f], f.result()
            if done is None:
                left.append(i)
                continue
            out, got, error = done
            block(items[i])
            out.replay()
            if error is not None:
                errors[i] = error
                log.warning("%s: %s in a run with several machines at once", name(items[i]), type(error).__name__)
                r.log(f"✘ {name(items[i])}: ended by an error ({type(error).__name__})")
                continue
            results[i] = got[0]
            end(items[i], got[0])
    if left:
        block(None)
        r.log(LEFT)
    return Done([results[i] for i in sorted(results)], [items[i] for i in sorted(left)],
                [items[i] for i in sorted(errors)], errors[min(errors)] if errors else None)
