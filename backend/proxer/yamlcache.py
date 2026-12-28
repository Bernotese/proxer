"""Reading YAML fast. Most pages of the UI read many workspace files, and parsing them was nearly all of the time.
A text is parsed once: the answer is kept by its content, so a changed file can never be served from an old copy."""
from __future__ import annotations

import pickle
import threading
from collections import OrderedDict
from typing import Any

import yaml

INT, STR = "tag:yaml.org,2002:int", "tag:yaml.org,2002:str"


class _Fast(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # type: ignore[misc]  # the safe loader, in C
    """An unquoted file mode stays as it is written. YAML reads ``mode: 0644`` as the number 420, and 420 is a file
    mode too, one that lets nobody write the file."""

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        for key, value in node.value if isinstance(node, yaml.MappingNode) else []:
            if key.value == "mode" and value.tag == INT and value.value.startswith("0"):
                value.tag = STR
        return super().construct_mapping(node, deep)


MAX_BYTES = 16 * 2**20
_kept: OrderedDict[str, bytes] = OrderedDict()
_size = 0
_lock = threading.Lock()


def parse(text: str) -> Any:
    """``yaml.safe_load`` in C (a file mode keeps its zero, see above), nothing is kept."""
    try:
        return yaml.load(text, Loader=_Fast)
    except yaml.YAMLError:
        return yaml.safe_load(text)  # the same error with the line it is about, as people know it


def load(text: str) -> Any:
    """``yaml.safe_load`` for text that is read again and again. Every caller gets its own copy.
    Not for texts with secrets: they would stay in memory."""
    global _size
    with _lock:
        if (hit := _kept.get(text)) is not None:
            _kept.move_to_end(text)
    if hit is not None:
        return pickle.loads(hit)  # made below, never from outside
    data = parse(text)
    try:
        packed = pickle.dumps(data, pickle.HIGHEST_PROTOCOL)
    except RecursionError:
        return data
    cost = len(text) + len(packed)
    with _lock:
        if text not in _kept and cost <= MAX_BYTES // 8:
            _kept[text] = packed
            _size += cost
            while _size > MAX_BYTES:
                old, gone = _kept.popitem(last=False)
                _size -= len(old) + len(gone)
    return data
