"""When the weather service refuses this server, the asker's own device fetches the forecast.

Open-Meteo counts requests by internet address. A free server shares its address with other
people's programs, and on 1 January 2027 they had used up the allowance before we asked once. The
asker's phone has an address, and an allowance, of its own.

How it goes: a question is open; the service answers 429; the page is told the address to fetch
(the `fetch` event of /ask) and sends what it got to /relay/{token}/{number}; the question goes on.

What comes from a device is not trusted beyond the question it belongs to. It must have the
shape of the forecast that was asked for, for that place. It is used for this answer only and never
kept for anyone else: whoever sends a false forecast fools only themselves.
"""

from __future__ import annotations

import asyncio
import json
import math
import secrets
import zlib
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

# The page refuses any other address as well (web/src/api.ts).
HOSTS = ("api.open-meteo.com", "marine-api.open-meteo.com")
ANSWER_WITHIN_S = 8.0
MAX_BYTES = 3_000_000  # unpacked; the forecast for a whole route is 0.3 MB
PAGE_KEEPS = timedelta(minutes=30)  # the page may send again what it fetched this long ago
NEAR_DEG = 1.0  # the service answers for its nearest sea point, a few tenths of a degree away

Ask = Callable[[dict[str, Any]], Awaitable[None]]

_open: dict[str, Relay] = {}
# The relay of the question being answered, if its page offered to help.
current: ContextVar[Relay | None] = ContextVar("relay", default=None)


class Relay:
    """The forecasts one question asked its page for."""

    def __init__(self, ask: Ask) -> None:
        self.token = secrets.token_urlsafe(16)
        self._ask = ask
        self._urls: list[str] = []
        self._answers: dict[str, asyncio.Future[tuple[dict | list, datetime] | None]] = {}
        self._silent = False

    def __enter__(self) -> Relay:
        _open[self.token] = self
        self._reset = current.set(self)
        return self

    def __exit__(self, *exc: object) -> None:
        _open.pop(self.token, None)
        current.reset(self._reset)

    async def fetch(self, url: str) -> tuple[dict | list, datetime] | None:
        """(forecast, when it was fetched), or None if the page could not get it either."""
        if urlsplit(url).hostname not in HOSTS:
            return None
        answer = self._answers.get(url)
        if answer is None:
            if self._silent:
                return None
            answer = self._answers[url] = asyncio.get_running_loop().create_future()
            self._urls.append(url)
            await self._ask({"token": self.token, "n": len(self._urls) - 1, "url": url})
        try:
            return await asyncio.wait_for(asyncio.shield(answer), ANSWER_WITHIN_S)
        except TimeoutError:
            self._silent = True  # do not wait for it a second time in the same question
            return None

    def deliver(self, n: int, body: bytes) -> None:
        """What the page sent for request number `n`. ValueError: not what was asked for."""
        if not 0 <= n < len(self._urls):
            raise ValueError("nothing was asked for under this number")
        url = self._urls[n]
        answer = self._answers[url]
        if answer.done():
            return
        try:
            data = json.loads(unpack(body))
            if not isinstance(data, dict) or "payload" not in data:
                answer.set_result(None)  # the page says that it was refused too
                return
            check(url, data["payload"])
            age = timedelta(seconds=min(max(float(data.get("age_s") or 0.0), 0.0), 86400.0))
            if age > PAGE_KEEPS:
                raise ValueError("fetched too long ago")
        except (ValueError, TypeError, KeyError, zlib.error) as e:
            answer.set_result(None)
            raise ValueError(str(e)) from e
        answer.set_result((data["payload"], datetime.now(UTC) - age))


def find(token: str) -> Relay | None:
    return _open.get(token)


def unpack(body: bytes) -> bytes:
    """The page packs what it sends (30 kB instead of 300 over a phone's connection)."""
    if body[:2] != b"\x1f\x8b":
        return body
    out = zlib.decompressobj(wbits=31)
    plain = out.decompress(body, MAX_BYTES + 1)
    if len(plain) > MAX_BYTES:
        raise ValueError("too large")
    return plain


def check(url: str, payload: Any) -> None:
    """Is this the forecast that `url` stands for? Same places, same variables, whole hours and
    proper numbers. Raises ValueError if not."""
    q = parse_qs(urlsplit(url).query)
    lats = [float(x) for x in q["latitude"][0].split(",")]
    lons = [float(x) for x in q["longitude"][0].split(",")]
    wanted = q["hourly"][0].split(",")
    places = payload if isinstance(payload, list) else [payload]
    if len(places) != len(lats):
        raise ValueError(f"{len(places)} places instead of {len(lats)}")
    for place, lat, lon in zip(places, lats, lons, strict=True):
        off = (float(place["latitude"]) - lat, float(place["longitude"]) - lon)
        if not all(abs(d) <= NEAR_DEG for d in off):  # also when one is not a number
            raise ValueError("a forecast for somewhere else")
        hourly = place["hourly"]
        times = hourly["time"]
        if not times:
            raise ValueError("no hours")
        datetime.fromisoformat(times[0]), datetime.fromisoformat(times[-1])
        for name in wanted:
            values = hourly[name]
            if len(values) != len(times):
                raise ValueError(f"{name}: {len(values)} values for {len(times)} hours")
            if not all(v is None or (type(v) in (int, float) and math.isfinite(v)) for v in values):
                raise ValueError(f"{name}: not a number")
