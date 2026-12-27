"""INCOIS's official sea warnings: high waves, swell surge (Kallakkadal) and ocean currents.

No key. Read 2026-12-26 (docs/data-sources.md, BUILD_LOG Step 56). These are the two addresses
behind INCOIS's own warning map (incois.gov.in/site/services/hwa.jsp) and its mobile app. They
are not documented, so everything here expects that a field may change.

What this is and is not:
- A forecast, issued by INCOIS once a day (in the evening on the days sampled) for named coastal
  districts and islands, reaching about two days ahead.
- Three levels, read the way INCOIS's own page reads them: WARNING, else ALERT, else WATCH.
- An empty list is an answer: nothing is in force. Its issue date moves on every day even when
  the list is empty, so it counts only while that date is recent.
- The service answers with HTTP 202, not 200, and puts the rows in a string of JSON.
- A row whose level cannot be read is kept with level None. The caller must say so; it is never
  taken as harmless. A row whose times cannot be read is taken as in force.
- Never served from the snapshot. A saved copy counts for MAX_AGE: asked in the evening and gone
  before dawn, the evening's warnings still hold.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone

from marine.sources.base import CONFIDENCE, FetchOutcome, SourceUnavailable, try_fallback, try_live

WAVES_URL = "https://sarat.incois.gov.in/incoismobileappdata/rest/incois/hwassalatestdata"
CURRENTS_URL = "https://samudra.incois.gov.in/incoismobileappdata/rest/incois/currentslatestdata"
SOURCE_NAME = "incois/sea_warnings"
TTL = timedelta(minutes=30)
MAX_AGE = timedelta(hours=12)
TIMEOUT_S = 4.0
IST = timezone(timedelta(hours=5, minutes=30))
# kind → (address, field with the issue date, field with the rows)
PARTS = {
    "high wave": (WAVES_URL, "LatestHWADate", "HWAJson"),
    "swell surge": (WAVES_URL, "LatestSSADate", "SSAJson"),
    "ocean current": (CURRENTS_URL, "LatestCurrentsDate", "CurrentsJson"),
}
LEVELS = ("WARNING", "ALERT", "WATCH")  # in the order INCOIS's own page looks for them
# A list issued longer ago than this many days says nothing about today. (The currents list is
# dated one day behind its own rows, so before the evening's issue it is two days old.)
MAX_ISSUE_DAYS = 2
# Warnings sampled ran to the end of the second day after they were issued.
DAYS_AHEAD = 2

_PERIOD = re.compile(
    r"(\d{1,2}):(\d{2}) hours on (\d{1,2})-(\d{1,2})-(\d{4}) to "
    r"(\d{1,2}):(\d{2}) hours on (\d{1,2})-(\d{1,2})-(\d{4})"
)
_RANGE = re.compile(r"([\d.]+)\s*-\s*([\d.]+)\s*(m/s(?:ec)?|sec|met(?:er|re)s?|m)\b", re.IGNORECASE)


def _utcnow() -> datetime:
    return datetime.now(UTC)  # one place for tests to set the clock


@dataclass(frozen=True)
class SeaNotice:
    kind: str  # a key of PARTS
    level: str | None  # one of LEVELS; None = the row's level could not be read
    district: str  # exactly as issued: "KANNIYAKUMARI"
    state: str
    start: datetime | None  # None = the times could not be read
    end: datetime | None
    height_m: float | None = None  # the highest value INCOIS names, not a value of ours
    period_s: float | None = None
    speed_ms: float | None = None


@dataclass
class SeaNoticeFeed:
    notices: list[SeaNotice]
    missing: dict[str, str]  # kind → why it could not be read
    issued: date  # the newest issue date among the kinds that answered
    outcome: FetchOutcome


def _when(hh: str, mm: str, d: str, m: str, y: str) -> datetime:
    day = datetime(int(y), int(m), int(d), tzinfo=IST)
    return day + timedelta(hours=int(hh), minutes=int(mm))  # "24:00 hours" is midnight


def parse_message(text: str) -> dict:
    """The period and the highest values named in a warning's text. Pure."""
    out: dict = {"start": None, "end": None}
    m = _PERIOD.search(text)
    if m:
        try:
            start, end = _when(*m.groups()[:5]), _when(*m.groups()[5:])
            if end > start:
                out["start"], out["end"] = start, end
        except ValueError:
            pass
    for _, high, unit in _RANGE.findall(text):
        unit = unit.lower()
        key = "speed_ms" if "/" in unit else "period_s" if unit == "sec" else "height_m"
        try:
            out[key] = float(high)
        except ValueError:
            continue
    return out


def parse_part(payload: dict, kind: str) -> tuple[date, list[SeaNotice]]:
    """The issue date and the rows of one kind. Raises ValueError when the shape is not the one
    we know, so that a changed service is reported and never read as "no warnings"."""
    _, date_key, rows_key = PARTS[kind]
    try:
        issued = datetime.strptime(str(payload[date_key]), "%Y%m%d").date()
        rows = payload[rows_key]
        rows = json.loads(rows) if isinstance(rows, str) else rows
    except (KeyError, TypeError) as e:
        raise ValueError(f"unexpected shape: {type(e).__name__}") from e
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise ValueError("unexpected shape: rows are not a list")
    out = []
    for r in rows:
        said = str(r.get("Alert") or "").upper()
        if "NO THREAT" in said:
            continue
        out.append(
            SeaNotice(
                kind=kind,
                level=next((x for x in LEVELS if x in said), None),
                district=str(r.get("District") or "").strip(),
                state=str(r.get("STATE") or "").strip(),
                **parse_message(str(r.get("Message") or "")),
            )
        )
    return issued, out


async def _get(url: str, now: datetime) -> FetchOutcome | str:
    out = await try_live(url, TTL, TIMEOUT_S)
    if isinstance(out, str):
        saved = try_fallback(url, out, None, None, None)
        if saved is None or now - saved.fetched_at > MAX_AGE:
            hours = MAX_AGE.total_seconds() / 3600
            return f"{out}; no copy newer than {hours:g} h"
        return saved
    return out


async def fetch_sea_warnings(now: datetime | None = None) -> SeaNoticeFeed:
    """All three kinds. A kind that cannot be read is named in `missing`; only when none can be
    read is the source unavailable."""
    now = now or _utcnow()
    urls = list(dict.fromkeys(url for url, _, _ in PARTS.values()))
    got = dict(zip(urls, await asyncio.gather(*(_get(u, now) for u in urls)), strict=True))
    today = now.astimezone(IST).date()
    notices: list[SeaNotice] = []
    missing: dict[str, str] = {}
    dates: list[date] = []
    used: list[FetchOutcome] = []
    for kind, (url, _, _) in PARTS.items():
        out = got[url]
        if isinstance(out, str):
            missing[kind] = out
            continue
        try:
            issued, rows = parse_part(out.payload, kind)
        except ValueError as e:
            missing[kind] = str(e)
            continue
        if (today - issued).days > MAX_ISSUE_DAYS:
            missing[kind] = f"last issued on {issued:%d %b %Y}"
            continue
        notices += rows
        dates.append(issued)
        used.append(out)
    if not used:
        why = "; ".join(f"{k}: {v}" for k, v in missing.items())
        raise SourceUnavailable(f"{SOURCE_NAME}: {why}")
    worst = min(used, key=lambda o: CONFIDENCE[o.provenance])
    return SeaNoticeFeed(notices, missing, max(dates), worst)
