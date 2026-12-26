"""Thunder reported by coastal airports: METAR reports from NOAA's Aviation Weather Center.

No key, US public data. Verified 2026-12-26 (BUILD_LOG Step 53). One request covers every
airport around the Indian coast; most report every 30 minutes.

What this is and is not:
- It is an OBSERVATION: thunder at or near that airport at that time. Official warnings
  (sources/sachet.py) are forecasts; this is the only observed lightning evidence we have.
- An airport speaks only for its own surroundings, and most of the coast has none nearby. A
  report without thunder is therefore never read as "no lightning".
- The end of a report can carry a short forecast ("TEMPO TSRA"). That is not an observation and
  is cut off before looking for thunder.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from marine.sources.base import FetchOutcome, SourceUnavailable, try_fallback, try_live

# Lat 5.5-24.5 N, lon 66.5-94.5 E: the Indian coast, the islands and the neighbours' airports.
METAR_URL = "https://aviationweather.gov/api/data/metar?format=json&hours=2&bbox=5.5,66.5,24.5,94.5"
SOURCE_NAME = "aviationweather/metar"
TTL = timedelta(minutes=10)
MAX_AGE = timedelta(minutes=45)
TIMEOUT_S = 4.0
_FORECAST_PART = re.compile(r"\s(?:NOSIG|TEMPO|BECMG|RMK)\b.*$", re.DOTALL)
_THUNDER = re.compile(r"[+-]?(?:VC|RE)?TS[A-Z]*")  # TS, -TSRA, VCTS nearby, RETS just ended
# Where the airport's own name would not tell a fisherman which place is meant.
_NAMES = {"VOCI": "Kochi", "VOVZ": "Visakhapatnam", "VOGA": "Goa (Mopa)", "VOCL": "Kozhikode"}


def _utcnow() -> datetime:
    return datetime.now(UTC)  # one place for tests to set the clock


@dataclass
class AirportReport:
    code: str  # "VOCI"
    name: str  # "Kochi"
    lat: float
    lon: float
    observed: datetime
    thunder: bool
    raw: str


@dataclass
class AirportFeed:
    reports: list[AirportReport]
    outcome: FetchOutcome


def reports_thunder(raw: str) -> bool:
    observed = _FORECAST_PART.sub("", raw or "")
    return any(_THUNDER.fullmatch(token) for token in observed.split())


def _name(code: str, name: str) -> str:
    """'Port Blair/Veer Savarkar Intl, AN, IN' → 'Port Blair'."""
    if code in _NAMES:
        return _NAMES[code]
    short = re.sub(r"\s+(?:Intl|Arpt)$", "", name.split(",")[0].split("/")[0].strip())
    return short or code


def parse_reports(payload: list) -> list[AirportReport]:
    """Pure; skips what it cannot read."""
    out: list[AirportReport] = []
    for r in payload if isinstance(payload, list) else []:
        try:
            code, raw = str(r["icaoId"]), str(r["rawOb"])
            out.append(
                AirportReport(
                    code=code,
                    name=_name(code, str(r.get("name") or "")),
                    lat=float(r["lat"]),
                    lon=float(r["lon"]),
                    observed=datetime.fromtimestamp(int(r["obsTime"]), UTC),
                    thunder=reports_thunder(raw),
                    raw=raw,
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def fetch_airport_reports(now: datetime | None = None) -> AirportFeed:
    """Live or fresh cache, else a cache no older than MAX_AGE. Never the snapshot."""
    now = now or _utcnow()
    out = await try_live(METAR_URL, TTL, TIMEOUT_S)
    if isinstance(out, str):
        fb = try_fallback(METAR_URL, out, None, None, None)
        if fb is None or now - fb.fetched_at > MAX_AGE:
            raise SourceUnavailable(
                f"{SOURCE_NAME}: {out}; no copy newer than {MAX_AGE.total_seconds() / 60:g} min"
            )
        out = fb
    return AirportFeed(reports=parse_reports(out.payload), outcome=out)
