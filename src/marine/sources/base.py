"""Source protocol and the cache → network → snapshot chain (CLAUDE.md rule 3).

A `JsonSource` knows how to build a URL for a point query and how to parse the payload into
`Observation`s. Everything about *where the bytes came from* — fresh cache, live network with
a 2 s budget, stale cache, or the frozen snapshot — lives here, so every source degrades the
same way and every observation carries honest provenance and confidence.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path

import httpx
import truststore
from pydantic import BaseModel

from marine import net
from marine.config import CACHE_DIR, SNAPSHOT_DIR, settings
from marine.ledger import Observation, Provenance
from marine.sources import relay

log = logging.getLogger(__name__)

# INCOIS serves an incomplete TLS chain that only the OS trust store can complete.
truststore.inject_into_ssl()

USER_AGENT = "Mozilla/5.0 SagarSetu/0.1 (marine decision support; research)"

CONFIDENCE: dict[Provenance, float] = {
    "live": 1.0,
    "cache": 0.95,
    "stale_cache": 0.7,
    "snapshot": 0.5,
}


# A saved forecast speaks only for the sea around the place it was saved for. Measured over 60
# landing centres, 15 Jun-15 Sep 2026 (BUILD_LOG Step 52): of the mornings that were not GO, a
# copy from up to 25 km away said GO on 14 %, from 25-50 km on 24 %, from 150-200 km on 50 %.
SNAPSHOT_MAX_KM = 25.0


class PointQuery(BaseModel):
    lat: float
    lon: float
    start: datetime
    end: datetime


class SourceUnavailable(Exception):
    """Raised when a source produced nothing — no live data, no cache, no snapshot."""


@dataclass
class FetchOutcome:
    payload: dict
    provenance: Provenance
    fetched_at: datetime
    latency_ms: int
    note: str | None = None


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi, dlmb = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# -- HTTP client ---------------------------------------------------------------------------

_client: httpx.AsyncClient | None = None


def client() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=settings.fetch_timeout_s,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
            verify=net.tls(),
        )
    return _client


# -- disk cache ----------------------------------------------------------------------------


def _cache_path(url: str) -> Path:
    return CACHE_DIR / (hashlib.sha1(url.encode()).hexdigest() + ".json")


# The latest files as they were parsed: reading 1 MB of fishing zones again for every question was
# a third of its processor time, and the free server has a tenth of a processor. The payloads are
# shared, so nobody may change one.
_parsed: OrderedDict[Path, tuple[int, dict, datetime]] = OrderedDict()
PARSED_MAX = 64


def _keep_parsed(p: Path, payload: dict, fetched_at: datetime) -> None:
    _parsed[p] = (p.stat().st_mtime_ns, payload, fetched_at)
    _parsed.move_to_end(p)
    while len(_parsed) > PARSED_MAX:
        _parsed.popitem(last=False)


def cache_read(url: str) -> tuple[dict, datetime] | None:
    p = _cache_path(url)
    try:
        changed = p.stat().st_mtime_ns
    except OSError:
        return None
    if (kept := _parsed.get(p)) and kept[0] == changed:
        _parsed.move_to_end(p)
        return kept[1], kept[2]
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
        payload, fetched_at = rec["payload"], datetime.fromisoformat(rec["fetched_at"])
    except (ValueError, KeyError):
        return None
    _keep_parsed(p, payload, fetched_at)
    return payload, fetched_at


def cache_write(url: str, payload: dict, fetched_at: datetime) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = _cache_path(url)
    p.write_text(
        json.dumps({"fetched_at": fetched_at.isoformat(), "payload": payload}), encoding="utf-8"
    )
    _keep_parsed(p, payload, fetched_at)


# -- snapshot ------------------------------------------------------------------------------


@lru_cache(maxsize=1)
def snapshot_manifest() -> dict:
    p = SNAPSHOT_DIR / "manifest.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"points": {}, "global": {}}


def _nearest_copy(key: str, lat: float | None, lon: float | None) -> tuple[float, str] | None:
    """(distance in km, name) of the nearest place with a saved copy of this source."""
    if lat is None or lon is None:
        return None
    return min(
        (
            (haversine_km(lat, lon, p["lat"], p["lon"]), name)
            for name, p in snapshot_manifest().get("points", {}).items()
            if p.get("sources", {}).get(key, {}).get("status") == 200
        ),
        default=None,
    )


def snapshot_too_far(
    key: str, lat: float | None, lon: float | None, max_km: float = SNAPSHOT_MAX_KM
) -> str | None:
    """Why the snapshot cannot answer here, when its nearest copy is for somewhere else."""
    if key in snapshot_manifest().get("global", {}):
        return None
    near = _nearest_copy(key, lat, lon)
    if near is None or near[0] <= max_km:
        return None
    place = near[1].removesuffix("_offshore").replace("_", " ").title()
    return (
        f"the nearest saved copy is for {place}, {near[0]:.0f} km away, too far to use "
        f"(limit {max_km:g} km)"
    )


def snapshot_lookup(
    key: str, lat: float | None, lon: float | None, max_km: float = SNAPSHOT_MAX_KM
) -> tuple[dict, datetime, str] | None:
    """Return (payload, fetched_at, note) from the frozen snapshot. A per-place source answers
    only from a copy within `max_km`: another harbour's calm sea is not this one's."""
    m = snapshot_manifest()
    if key in m.get("global", {}):
        rec = m["global"][key]
        path, where = SNAPSHOT_DIR / f"{key}.json", "global"
    else:
        near = _nearest_copy(key, lat, lon)
        if near is None or near[0] > max_km:
            return None
        dist, name = near
        rec = m["points"][name]["sources"][key]
        path, where = (
            SNAPSHOT_DIR / name / f"{key}.json",
            f"{name} snapshot point, {dist:.0f} km away",
        )
    if not path.exists():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    fetched_at = datetime.fromisoformat(rec["fetched_at"])
    return payload, fetched_at, f"served from frozen snapshot ({where}), network unavailable"


# -- the chain -----------------------------------------------------------------------------


_inflight: dict[str, asyncio.Task] = {}


# httpx counts connecting and reading separately, so its limit alone let a "6 s" fetch take 9.5 s.
# A source without a limit of its own gets 2 s for each step and this much in all: a new connection
# to Open-Meteo has taken 2.8 s, and a late forecast is better than none (measured 2026-12-27).
WHOLE_FETCH_S = 4.0
# A source that is no safety input and has just failed is not waited for again for this long.
RETRY_LATER_S = 300.0
_failed_lately: dict[str, tuple[float, str]] = {}  # host -> (time.monotonic(), error)
# "Too many requests": a service that says so is left alone for a while.
REFUSED = "HTTP 429"
ASK_AGAIN_S = 600.0
_refused: dict[str, float] = {}  # host -> time.monotonic()


async def try_live(
    url: str, ttl: timedelta, timeout_s: float | None = None, *, optional: bool = False
) -> FetchOutcome | str:
    """Fresh cache, else live network within the time limit. Returns an error string on failure.
    Concurrent callers of the same URL (wind + visibility share one weather request) await
    one in-flight fetch instead of firing twice. `optional`: not a safety input."""
    now = datetime.now(UTC)
    cached = cache_read(url)
    if cached and now - cached[1] <= ttl:
        return FetchOutcome(cached[0], "cache", cached[1], 0, None)
    if optional and (rec := _failed_lately.get(net.host_of(url))):
        if (age := time.monotonic() - rec[0]) < RETRY_LATER_S:
            return f"{rec[1]} {age:.0f} s ago; not asked again yet"
    host = net.host_of(url)
    if (refused := _refused.get(host)) and time.monotonic() - refused < ASK_AGAIN_S:
        return await _from_the_asker(url, REFUSED)
    task = _inflight.get(url)
    if task is None or task.get_loop() is not asyncio.get_running_loop():
        task = _inflight[url] = asyncio.create_task(_network(url, now, timeout_s))

        def forget(done: asyncio.Task) -> None:
            if _inflight.get(url) is done:
                del _inflight[url]

        task.add_done_callback(forget)
    # The fetch belongs to nobody: an asker who closes the page must not cancel it for the others,
    # and an answer that comes too late for this question is in the cache for the next one.
    limit = timeout_s or WHOLE_FETCH_S
    try:
        out = await asyncio.wait_for(asyncio.shield(task), limit)
    except TimeoutError:
        log.warning("not waiting longer than %g s: %s", limit, url[:120])
        out = f"no answer in {limit:g} s"
    if optional and isinstance(out, str):
        _failed_lately[net.host_of(url)] = (time.monotonic(), out)
    if out == REFUSED:
        _refused[host] = time.monotonic()
        return await _from_the_asker(url, out)
    return out


async def _from_the_asker(url: str, error: str) -> FetchOutcome | str:
    """This server was refused: may the asker's own device fetch it? (sources/relay.py)"""
    helper = relay.current.get()
    t0 = time.perf_counter()
    got = await helper.fetch(url) if helper else None
    if got is None:
        return error
    payload, fetched_at = got
    return FetchOutcome(
        payload,
        "live",
        fetched_at,
        round((time.perf_counter() - t0) * 1000),
        "fetched by your own device, because the service refused this server",
    )


# INCOIS's warning service sends its complete answer with 202 ("accepted") instead of 200.
OK_STATUS = (200, 202)


async def _network(url: str, now: datetime, timeout_s: float | None = None) -> FetchOutcome | str:
    skipped = net.skip_reason(url)
    if skipped:  # the host failed to connect moments ago: don't wait out another timeout
        return f"host unreachable: {skipped}"
    t0 = time.perf_counter()
    try:
        r = await client().get(url, timeout=timeout_s or settings.fetch_timeout_s)
        net.record_success(url)
        if r.status_code in OK_STATUS:
            payload = r.json()
            _failed_lately.pop(net.host_of(url), None)
            cache_write(url, payload, now)
            return FetchOutcome(payload, "live", now, round((time.perf_counter() - t0) * 1000))
        error = f"HTTP {r.status_code}"
    except (TimeoutError, httpx.HTTPError, ValueError) as e:
        net.record_failure(url, e)
        error = type(e).__name__
    log.warning(
        "fetch failed (%s) after %d ms: %s", error, (time.perf_counter() - t0) * 1000, url[:120]
    )
    return error


# The cache holds the forecast for the exact place, the snapshot one from up to 25 km away, so the
# cache goes first, unless the snapshot is newer by at least this much. Our own choice.
SNAPSHOT_NEWER_BY = timedelta(days=1)


def fallbacks(
    url: str,
    error: str,
    snapshot_key: str | None,
    lat: float | None,
    lon: float | None,
    max_km: float = SNAPSHOT_MAX_KM,
) -> list[FetchOutcome]:
    """The saved copies that could answer without a network, best first."""
    out: list[FetchOutcome] = []
    cached = cache_read(url)
    if cached:
        age_h = (datetime.now(UTC) - cached[1]).total_seconds() / 3600
        note = f"network failed ({error}); serving cached data {age_h:.1f} h old"
        out.append(FetchOutcome(cached[0], "stale_cache", cached[1], 0, note))
    snap = snapshot_lookup(snapshot_key, lat, lon, max_km) if snapshot_key else None
    if snap:
        payload, fetched_at, note = snap
        out.append(FetchOutcome(payload, "snapshot", fetched_at, 0, f"{note} ({error})"))
        if cached and fetched_at - cached[1] >= SNAPSHOT_NEWER_BY:
            out.reverse()
    return out


def try_fallback(
    url: str,
    error: str,
    snapshot_key: str | None,
    lat: float | None,
    lon: float | None,
    max_km: float = SNAPSHOT_MAX_KM,
) -> FetchOutcome | None:
    """The best saved copy, or None if there is none."""
    return next(iter(fallbacks(url, error, snapshot_key, lat, lon, max_km)), None)


class JsonSource(ABC):
    """A JSON-over-HTTP source for point queries. Subclasses provide `url` and `parse`."""

    name: str
    snapshot_key: str | None = None
    snapshot_max_km: float = SNAPSHOT_MAX_KM
    ttl: timedelta = timedelta(hours=1)
    base_confidence: float = 1.0
    # Safety inputs keep the 2 s budget (settings.fetch_timeout_s). A slower, non-critical
    # source may declare a longer one rather than falling to the snapshot every time.
    timeout_s: float | None = None
    optional: bool = False  # not a safety input: see try_live

    @abstractmethod
    def url(self, q: PointQuery) -> str: ...

    @abstractmethod
    def parse(self, payload: dict, q: PointQuery) -> list[Observation]:
        """Pure: payload → observations. Set variable/value/unit/valid_time/distance_km only;
        source, provenance, confidence, fetched_at, note are stamped by `_stamp`."""

    def _stamp(self, obs: list[Observation], outcome: FetchOutcome) -> list[Observation]:
        for o in obs:
            o.source = self.name
            o.provenance = outcome.provenance
            o.fetched_at = outcome.fetched_at
            o.confidence = round(self.base_confidence * CONFIDENCE[outcome.provenance], 3)
            o.latency_ms = outcome.latency_ms
            if outcome.note:
                o.note = f"{o.note}; {outcome.note}" if o.note else outcome.note
        return obs

    async def fetch_live(self, q: PointQuery) -> list[Observation] | str:
        out = await try_live(self.url(q), self.ttl, self.timeout_s, optional=self.optional)
        if isinstance(out, str):
            return out
        return self._stamp(self.parse(out.payload, q), out)

    def shift_window(self, payload: dict, q: PointQuery) -> PointQuery | None:  # noqa: ARG002
        """Optional: when a fallback payload does not cover `q`, propose a window it does cover
        (e.g. same hours on the snapshot's last day). Default: no shifting."""
        return None

    def covers(self, obs: list[Observation], q: PointQuery) -> bool:  # noqa: ARG002
        """Do these readings, from a saved copy, answer for the whole of `q`?"""
        return bool(obs)

    def fetch_fallback(self, q: PointQuery, error: str) -> list[Observation] | None:
        saved = fallbacks(self.url(q), error, self.snapshot_key, q.lat, q.lon, self.snapshot_max_km)
        for out in saved:
            obs = self.parse(out.payload, q)
            if self.covers(obs, q):
                return self._stamp(obs, out)
        obs = []
        for out in saved:
            shifted = self.shift_window(out.payload, q)
            if shifted is not None:
                obs = self.parse(out.payload, shifted)
                if obs:
                    out.note = (
                        f"{out.note}; requested window not covered, showing "
                        f"{shifted.start:%Y-%m-%d %H:%M}–{shifted.end:%H:%M} UTC instead"
                    )
                    return self._stamp(obs, out)
        return [] if saved else None

    async def fetch(self, q: PointQuery) -> list[Observation]:
        """Single-source convenience: live, then this source's own fallback."""
        return await SourceChain(self).fetch(q)


class SourceChain:
    """Rule 3: live down the chain first; only when every source failed, fall back to
    stale cache / snapshot, again in priority order. The snapshot is always available."""

    def __init__(self, *sources: JsonSource):
        self.sources = sources

    async def fetch(self, q: PointQuery) -> list[Observation]:
        errors: dict[str, str] = {}
        for s in self.sources:
            out = await s.fetch_live(q)
            if isinstance(out, list):
                if out:
                    return out
                errors[s.name] = "empty"
            else:
                errors[s.name] = out
        for s in self.sources:
            out = s.fetch_fallback(q, errors[s.name])
            if out:
                return out
            if s.snapshot_key and (
                far := snapshot_too_far(s.snapshot_key, q.lat, q.lon, s.snapshot_max_km)
            ):
                errors[s.name] = f"{far}; {errors[s.name]}"
        raise SourceUnavailable("; ".join(f"{k}: {v}" for k, v in errors.items()))

    @property
    def names(self) -> list[str]:
        return [s.name for s in self.sources]
