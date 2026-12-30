"""How much one visitor may ask when the app is online for anyone (settings.open_to_all).

A fisherman asking about the sea is never refused because of a quota. Past the limits the answer
is planned and written without the model: the verdict, the warnings and every number are the
same. Only a flood is turned away, because it would block the server for everyone.

The numbers are OUR OWN CHOICES. The free Gemini models allow roughly 1 000 calls a day together
and a question needs one or two. Kept in memory: a restart forgets them, and nothing is stored
about anyone.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from typing import Literal

Decision = Literal["ok", "without_model", "too_many"]

MINUTE, HOUR, DAY = 60.0, 3600.0, 86400.0


class Limits:
    # A class or a family behind one address counts as one visitor, so these are generous.
    per_minute = 20
    with_model_per_hour = 60
    with_model_per_day_all = 400

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._asked: dict[str, deque[float]] = {}  # visitor -> questions of the last minute
        self._model: dict[str, deque[float]] = {}  # visitor -> with the model, the last hour
        self._all: deque[float] = deque()  # everyone, with the model, the last day

    @staticmethod
    def _recent(times: deque[float], now: float, span: float) -> int:
        while times and now - times[0] >= span:
            times.popleft()
        return len(times)

    def _forget_the_idle(self, now: float) -> None:
        for table, span in ((self._asked, MINUTE), (self._model, HOUR)):
            for who in [w for w, t in table.items() if not self._recent(t, now, span)]:
                del table[who]

    def ask(self, visitor: str) -> Decision:
        """Count one question and say how it may be answered."""
        now = self._clock()
        if len(self._asked) > 1000:
            self._forget_the_idle(now)
        asked = self._asked.setdefault(visitor, deque())
        if self._recent(asked, now, MINUTE) >= self.per_minute:
            return "too_many"
        asked.append(now)
        mine = self._model.setdefault(visitor, deque())
        if (
            self._recent(mine, now, HOUR) >= self.with_model_per_hour
            or self._recent(self._all, now, DAY) >= self.with_model_per_day_all
        ):
            return "without_model"
        mine.append(now)
        self._all.append(now)
        return "ok"
