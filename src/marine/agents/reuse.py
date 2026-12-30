"""The same question soon after: do not ask the model for the same words twice.

Only the model's own work is reused: how it read a question, and how it worded a set of facts.
The data is fetched and the engine runs every time. A wording is kept under the complete facts it
was written from, so if one number, warning or date has changed it is not found, and it goes
through the verifier again like a new draft.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict

KEEP_S = 3600.0  # our own choice
KEEP_MAX = 300

_kept: OrderedDict[tuple, tuple[float, str]] = OrderedDict()

# These change by the minute or with the order of arrival and say nothing about the sea.
_PASSING = re.compile(r"\bobs_\d+\b|\bfetched \d+ (?:min|h) ago\b")


def facts(text: str) -> str:
    return _PASSING.sub("", text)


def find(key: tuple) -> str | None:
    hit = _kept.get(key)
    if hit is None or time.monotonic() - hit[0] > KEEP_S:
        return None
    return hit[1]


def keep(key: tuple, text: str) -> None:
    _kept[key] = (time.monotonic(), text)
    _kept.move_to_end(key)
    while len(_kept) > KEEP_MAX:
        _kept.popitem(last=False)


def forget() -> None:
    _kept.clear()
