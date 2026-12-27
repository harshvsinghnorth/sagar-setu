"""Cyclone, lightning and official sea-warning checks for a point and a sailing window.

Fetches the feeds concurrently (GDACS tropical cyclones, NDMA SACHET warnings, thunder reported
by airports, INCOIS sea warnings), works out what they mean for the point with the pure geometry in
`marine.geo.hazards`, and writes every number to the ledger. The risk engine reads those
observations back; nothing here decides safety, and no model is involved.

What each ledger variable means:
- active_cyclones             storms active in the north Indian Ocean (its presence is the
                              proof that the cyclone check was made)
- cyclone_cone_hours          hours from the window start until a storm's forecast cone or
                              wind field reaches the point
- cyclone_track_distance_km   closest approach of the forecast track of a storm that does
                              NOT threaten the point
- lightning_warnings_in_force official lightning / thunderstorm warnings in force anywhere
                              in India during the window (proof the warning check was made)
- lightning_warning_distance_km  distance to the nearest warned area; 0 = it covers the point
- airport_reports_nearby      airports within REPORT_WITHIN_KM that reported in the last hour
- airport_thunder_distance_km distance to the nearest of them that reported thunder
- sea_warnings_in_force       INCOIS sea warnings of any level in force for this coast in the
                              window (proof that all three kinds were checked)
- sea_warning_level           the level of one of them: 1 watch, 2 alert, 3 warning
- warned_wave_height, warned_wave_period, warned_current_speed
                              the highest values INCOIS names in it, not values of ours

The airport check runs only for a window that starts soon. Thunder makes the verdict stricter;
its absence is written to the ledger but never to the answer, because an airport cannot speak for
the sea beyond it.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time, timedelta

from pydantic import BaseModel, Field

from marine.geo.geodesy import haversine_km
from marine.geo.hazards import cyclone_threat, nearest_lightning_warning, nearest_thunder
from marine.geo.warning_areas import areas_at, known_areas
from marine.ledger import Observation
from marine.risk.thresholds import (
    LIGHTNING_WARNING_CAUTION_KM,
    SEA_WARNING_LEVELS,
    THUNDER_AHEAD_H,
)
from marine.sources import gdacs, incois_warnings, metar, sachet
from marine.sources.base import CONFIDENCE, FetchOutcome, SourceUnavailable
from marine.tools.context import ToolContext

log = logging.getLogger(__name__)

# Sampled alerts were valid for 1-3 h (BUILD_LOG Step 40): a window that starts later than
# this cannot be covered by any warning issued so far.
NOWCAST_HORIZON = timedelta(hours=3)
REPORT_WITHIN_KM = 100.0  # a warning or thunder farther than this is not worth a line


class HazardQuery(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    start: datetime
    end: datetime
    district: str | None = None  # lets a warning that names the district count as covering


class HazardResult(BaseModel):
    lines: list[str] = Field(default_factory=list)  # fixed-format lines for the brief
    cyclone_checked: bool = False
    lightning_checked: bool = False
    sea_warnings_checked: bool = False
    observations: list[Observation] = Field(default_factory=list)


def _obs(
    variable: str,
    value: float,
    unit: str,
    source: str,
    q: HazardQuery,
    outcome: FetchOutcome,
    note: str,
    distance_km: float = 0.0,
) -> Observation:
    note = f"{note}; {outcome.note}" if outcome.note else note
    return Observation(
        variable=variable,
        value=value,
        unit=unit,
        source=source,
        valid_time=q.start,  # computed FOR this sailing window
        fetched_at=outcome.fetched_at,
        distance_km=distance_km,
        confidence=CONFIDENCE[outcome.provenance],
        note=note,
        provenance=outcome.provenance,
        latency_ms=outcome.latency_ms,
    )


async def _cyclones(ctx: ToolContext, q: HazardQuery, res: HazardResult) -> None:
    try:
        feed = await gdacs.fetch_active_storms()
    except SourceUnavailable as e:
        ctx.ledger.add_missing("cyclone", str(e), [gdacs.SOURCE_NAME])
        return
    out: list[Observation] = []
    for name, lat, lon in feed.unresolved:
        d = round(haversine_km(q.lat, q.lon, lat, lon))
        res.lines.append(
            f"cyclone check: {name} is active {d:g} km from this point but its forecast "
            "could not be loaded"
        )
        ctx.ledger.add_missing(
            "cyclone",
            f"{name} is active but its forecast geometry could not be loaded",
            [gdacs.SOURCE_NAME],
        )
        out.append(
            _obs(
                "cyclone_position_distance_km",
                d,
                "km",
                gdacs.SOURCE_NAME,
                q,
                feed.outcome,
                f"{name}: last reported position; forecast not loaded",
                d,
            )
        )
    for storm in feed.storms:
        t = cyclone_threat(storm, q.lat, q.lon, q.start)
        who = f"{t.name}: {t.agency} forecast via GDACS, advisory {t.advisory}"
        far = (
            f"; its forecast track passes {t.track_km:g} km away" if t.track_km is not None else ""
        )
        if t.affected:
            out.append(
                _obs(
                    "cyclone_cone_hours",
                    t.hours,
                    "h",
                    gdacs.SOURCE_NAME,
                    q,
                    feed.outcome,
                    f"{who}; reaches this area {t.arrives:%d %b %H:%M} UTC ({t.via})",
                    t.track_km or 0.0,
                )
            )
            if t.track_km is not None:
                out.append(
                    _obs(
                        "cyclone_track_distance_km",
                        t.track_km,
                        "km",
                        gdacs.SOURCE_NAME,
                        q,
                        feed.outcome,
                        f"{who}; closest approach of the forecast track",
                        t.track_km,
                    )
                )
            when = (
                f"is forecast to affect this area in about {t.hours:g} h"
                if t.hours
                else "is forecast to be affecting this area when the window starts"
            )
            res.lines.append(f"cyclone check: {t.name} {when}{far}")
        else:
            if t.track_km is not None:
                out.append(
                    _obs(
                        "cyclone_track_distance_km",
                        t.track_km,
                        "km",
                        gdacs.SOURCE_NAME,
                        q,
                        feed.outcome,
                        f"{who}; "
                        + (
                            "already past this area"
                            if t.passed
                            else "outside the forecast cone and wind field"
                        ),
                        t.track_km,
                    )
                )
            if t.passed:
                res.lines.append(
                    f"cyclone check: {t.name} has already passed this area"
                    + (
                        f"; its track came within {t.track_km:g} km"
                        if t.track_km is not None
                        else ""
                    )
                )
            else:
                res.lines.append(
                    f"cyclone check: {t.name} is active"
                    + (
                        f"; its forecast track stays {t.track_km:g} km from this point, "
                        if t.track_km is not None
                        else ", "
                    )
                    + "outside the forecast cone and wind field"
                )
    if not feed.unresolved:  # a complete check: only then may the engine read "no threat"
        names = ", ".join(s.name for s in feed.storms)
        out.append(
            _obs(
                "active_cyclones",
                float(len(feed.storms)),
                "count",
                gdacs.SOURCE_NAME,
                q,
                feed.outcome,
                f"active in the north Indian Ocean: {names}"
                if names
                else "no active tropical cyclone in the north Indian Ocean",
            )
        )
        res.cyclone_checked = True
        if not feed.storms:
            res.lines.append("cyclone check: no active tropical cyclone in the north Indian Ocean")
    res.observations += ctx.ledger.extend(out)


async def _lightning(ctx: ToolContext, q: HazardQuery, res: HazardResult) -> None:
    try:
        feed = await sachet.fetch_lightning_warnings()
    except SourceUnavailable as e:
        ctx.ledger.add_missing("lightning_warnings", str(e), [sachet.SOURCE_NAME])
        return
    hit, in_force = nearest_lightning_warning(
        feed.warnings, q.lat, q.lon, q.start, q.end, q.district
    )
    out = [
        _obs(
            "lightning_warnings_in_force",
            float(in_force),
            "count",
            sachet.SOURCE_NAME,
            q,
            feed.outcome,
            "official lightning / thunderstorm warnings in force in India during the window",
        )
    ]
    if hit is not None and hit.distance_km <= REPORT_WITHIN_KM:
        w = hit.warning
        until = w.end.astimezone(sachet.IST)
        out.append(
            _obs(
                "lightning_warning_distance_km",
                hit.distance_km,
                "km",
                sachet.SOURCE_NAME,
                q,
                feed.outcome,
                f"{w.kind}, {w.sender}; in force until {until:%H:%M} IST {until:%d %b}; "
                f"area: {w.area_text[:90]}"
                + ("; names this district" if hit.named else "")
                + "; area approximated as a circle of the stated size",
                hit.distance_km,
            )
        )
        if hit.covered:
            res.lines.append(
                f"lightning check: official {w.kind} warning from {w.sender} covers this area "
                f"until {until:%H:%M} IST"
            )
        else:
            res.lines.append(
                f"lightning check: official {w.kind} warning from {w.sender} is "
                f"{hit.distance_km:g} km away, in force until {until:%H:%M} IST"
            )
    elif in_force == 0 and q.start - feed.outcome.fetched_at > NOWCAST_HORIZON:
        res.lines.append(
            "lightning check: official warnings are issued only a few hours ahead; none can "
            "cover this window yet"
        )
    else:
        res.lines.append(
            "lightning check: no official lightning or thunderstorm warning within "
            f"{LIGHTNING_WARNING_CAUTION_KM:g} km of this point for the window"
        )
    # No gap is recorded here. Lightning WAS checked — against official warnings, which is
    # this project's lightning source. That those warnings are forecasts over a district
    # rather than observed strikes is a documented property of the source (docs/data-sources.md),
    # not a failure of this request; listing it on every answer wrongly implied lightning had
    # not been checked at all. A real failure — the feed unreachable — is recorded above.
    res.lightning_checked = True
    res.observations += ctx.ledger.extend(out)


async def _airport_thunder(ctx: ToolContext, q: HazardQuery, res: HazardResult) -> None:
    now = metar._utcnow()
    if q.start - now > timedelta(hours=THUNDER_AHEAD_H) or q.end < now:
        return  # thunder now says nothing about a window that far off
    try:
        feed = await metar.fetch_airport_reports(now)
    except SourceUnavailable as e:
        ctx.ledger.add_missing("airport_thunder", str(e), [metar.SOURCE_NAME])
        return
    hit, nearby = nearest_thunder(feed.reports, q.lat, q.lon, now, REPORT_WITHIN_KM)
    out = [
        _obs(
            "airport_reports_nearby",
            float(len(nearby)),
            "count",
            metar.SOURCE_NAME,
            q,
            feed.outcome,
            f"airports within {REPORT_WITHIN_KM:g} km that reported in the last hour: "
            + (", ".join(nearby) or "none"),
        )
    ]
    if hit is not None:
        r, at = hit.report, hit.report.observed.astimezone(sachet.IST)
        out.append(
            _obs(
                "airport_thunder_distance_km",
                hit.distance_km,
                "km",
                metar.SOURCE_NAME,
                q,
                feed.outcome,
                f"{r.name} airport reported thunder at {at:%H:%M} IST {at:%d %b}: {r.raw[:90]}",
                hit.distance_km,
            )
        )
        res.lines.append(
            f"lightning check: thunder reported at {r.name} airport, {hit.distance_km:g} km away, "
            f"at {at:%H:%M} IST"
        )
    res.observations += ctx.ledger.extend(out)


def _sea_warning_line(n: incois_warnings.SeaNotice, start: datetime) -> str:
    """Fixed wording; agents/localize.py matches it."""

    def at(t: datetime) -> str:
        t = t.astimezone(incois_warnings.IST)
        return f"{t:%H:%M} IST {t.day} {t:%b}"

    line = f"sea warning check: INCOIS {n.kind} {n.level} for {n.district.title()}"
    if n.speed_ms is not None:
        line += f", current up to {n.speed_ms:g} m/s"
    if n.height_m is not None:
        what = "swell" if n.kind == "swell surge" else "waves"
        line += f", {what} up to {n.height_m:g} m"
    if n.period_s is not None:
        line += f", period up to {n.period_s:g} s"
    if n.start and n.end:
        line += (f", from {at(n.start)}" if n.start > start else "") + f", until {at(n.end)}"
    if n.level == "WATCH":
        line += "; INCOIS asks for no action yet, only to check again"
    return line


async def _sea_warnings(ctx: ToolContext, q: HazardQuery, res: HazardResult) -> None:
    src = incois_warnings.SOURCE_NAME
    areas = areas_at(q.lat, q.lon)
    if not areas:
        ctx.ledger.add_missing(
            "sea_warnings",
            "INCOIS issues these for the coast and the islands; this position is too far from both",
            [src],
        )
        return
    try:
        feed = await incois_warnings.fetch_sea_warnings()
    except SourceUnavailable as e:
        ctx.ledger.add_missing("sea_warnings", str(e), [src])
        return
    order = {a.name: i for i, a in enumerate(areas)}
    here = [n for n in feed.notices if n.district in order]
    # A warning we cannot read or cannot place is a gap, never "no warning".
    gaps = [f"{kind}: {why}" for kind, why in feed.missing.items()]
    gaps += [
        f"a {n.kind} notice for {n.district.title()} has no readable level"
        for n in here
        if n.level is None
    ]
    states = {a.state for a in areas}
    gaps += [
        f"a {n.kind} notice names an unknown area, {n.district or 'no name'}"
        for n in feed.notices
        if n.district not in known_areas()
        and (n.state in states or n.state not in known_areas().values())
    ]
    in_force = [
        n
        for n in here
        if n.level and not (n.start and n.end and (n.start > q.end or n.end < q.start))
    ]
    out: list[Observation] = []
    # One line per kind: the highest level, and of equals the one for this point's own area.
    for kind in incois_warnings.PARTS:
        same = [n for n in in_force if n.kind == kind]
        if not same:
            continue
        n = max(same, key=lambda n: (SEA_WARNING_LEVELS[n.level], -order[n.district]))
        line = _sea_warning_line(n, q.start)
        res.lines.append(line)
        km = areas[order[n.district]].distance_km
        who = f"INCOIS {n.kind} {n.level} for {n.district.title()}"
        out.append(
            _obs(
                "sea_warning_level",
                float(SEA_WARNING_LEVELS[n.level]),
                "of 3",
                src,
                q,
                feed.outcome,
                f"{who}; {line.partition(': ')[2]}",
                km,
            )
        )
        for variable, value, unit in (
            ("warned_wave_height", n.height_m, "m"),
            ("warned_wave_period", n.period_s, "s"),
            ("warned_current_speed", n.speed_ms, "m/s"),
        ):
            if value is not None:
                note = f"{who}; the highest value INCOIS names"
                out.append(_obs(variable, value, unit, src, q, feed.outcome, note, km))
    if gaps:
        ctx.ledger.add_missing("sea_warnings", "; ".join(gaps), [src])
    else:
        names = ", ".join(a.name.title() for a in areas)
        out.append(
            _obs(
                "sea_warnings_in_force",
                float(len(in_force)),
                "count",
                src,
                q,
                feed.outcome,
                f"INCOIS sea warnings in force in the window for {names}; issued "
                f"{feed.issued:%d %b %Y}",
                areas[0].distance_km,
            )
        )
        res.sea_warnings_checked = True
        # Issued a couple of days ahead: nothing can have been issued yet for a later window.
        last = datetime.combine(
            feed.issued + timedelta(days=incois_warnings.DAYS_AHEAD), time.max, incois_warnings.IST
        )
        if not in_force:
            res.lines.append(
                f"sea warning check: INCOIS warns about {incois_warnings.DAYS_AHEAD} days ahead; "
                "none can cover this window yet"
                if q.start > last
                else "sea warning check: INCOIS has no high wave, swell surge or ocean current "
                "warning for this coast in the window"
            )
    res.observations += ctx.ledger.extend(out)


async def check_hazards(ctx: ToolContext, q: HazardQuery) -> HazardResult:
    """Cyclone threat, official lightning warnings, thunder at nearby airports and INCOIS's sea
    warnings for the point and window. A feed that cannot be reached is recorded as missing —
    it never becomes "no threat"."""
    res = HazardResult()

    async def guarded(fn, variable: str) -> None:
        try:
            await fn(ctx, q, res)
        except Exception as e:  # noqa: BLE001 — a parser surprise degrades, never kills, the answer
            log.exception("hazard check failed: %s", variable)
            ctx.ledger.add_missing(variable, f"check failed: {type(e).__name__}", [])

    await asyncio.gather(
        guarded(_cyclones, "cyclone"),
        guarded(_lightning, "lightning_warnings"),
        guarded(_airport_thunder, "airport_thunder"),
        guarded(_sea_warnings, "sea_warnings"),
    )
    return res
