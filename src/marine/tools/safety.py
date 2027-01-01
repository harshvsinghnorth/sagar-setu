"""Safety tools. `assess_sailing_risk` reads worst-case values out of the ledger and hands
them to the deterministic engine; `safety_briefing` is the one-call version that fans out
the fetches first. No model here (CLAUDE.md rule 1)."""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime

from pydantic import BaseModel, Field

from marine.geo.offshore import offshore_point
from marine.ledger import EvidenceLedger, Observation
from marine.risk.rules import RiskInputs, RiskVerdict, evaluate, worst_of_places
from marine.risk.thresholds import (
    FORECAST_GOOD_FOR_H,
    MORNING_HOURS,
    RAIN_WITH_CAPE_MM,
    VesselClass,
)
from marine.tools import windows
from marine.tools.context import ToolContext
from marine.tools.hazards import HazardQuery, check_hazards
from marine.tools.ocean import OFFSHORE_VARS, PointWindow, SeriesResult, fan_out
from marine.tools.spatial import (
    DEFAULT_SPEED_KT,
    HeadingQuery,
    check_position,
    predict_boundary_crossing,
)
from marine.tools.windows import describe_window, is_morning


class RiskQuery(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    start: datetime
    end: datetime
    vessel: VesselClass = VesselClass.TRADITIONAL
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    speed_kt: float | None = Field(default=None, ge=0, le=40)
    # Ledger ids of route_* observations (plan_sea_route): the verdict then covers the whole
    # trip — the worst of harbour and route — not just the departure point.
    route_obs: list[str] = Field(default_factory=list)
    # The harbour's district, when known: a lightning warning that names it covers the point.
    district: str | None = None


class FeedStatus(BaseModel):
    feed: str
    available: bool
    reason: str


def _status(ctx: ToolContext, feed: str, proof: str, gap: str) -> FeedStatus:
    """A check counts only if `check_hazards` left its proof observation in the ledger. If it
    was never run, or the feed failed, the gap is recorded so the answer can say so."""
    if proof in ctx.ledger.variables():
        return FeedStatus(feed=feed, available=True, reason="ok")
    known = next((m.reason for m in ctx.ledger.missing if m.variable == gap), None)
    if known is None:
        known = f"the {feed} check was not run for this request"
        ctx.ledger.add_missing(gap, known, [])
    return FeedStatus(feed=feed, available=False, reason=known)


def cyclone_status(ctx: ToolContext) -> FeedStatus:
    """Was the cyclone check (GDACS, via `check_hazards`) made for this request?"""
    return _status(ctx, "cyclone", "active_cyclones", "cyclone")


def lightning_status(ctx: ToolContext) -> FeedStatus:
    """Were official lightning warnings (NDMA SACHET, via `check_hazards`) checked?"""
    return _status(ctx, "lightning", "lightning_warnings_in_force", "lightning_warnings")


def sea_warning_status(ctx: ToolContext) -> FeedStatus:
    """Were INCOIS's sea warnings (via `check_hazards`) checked, all three kinds?"""
    return _status(ctx, "sea warning", "sea_warnings_in_force", "sea_warnings")


def _ids(obs) -> list[str]:
    return [o.id for o in obs]


def _oldest_forecast(
    waves: list[Observation], weather: list[Observation]
) -> tuple[float | None, str | None, Observation | None]:
    """(age in hours, what it is a forecast of, the observation) of the oldest forecast used."""
    now = windows.utcnow()

    def age(o: Observation) -> float:
        return max((now - o.fetched_at).total_seconds() / 3600, 0.0)

    used = [(age(o), name, o) for name, obs in (("wave", waves), ("wind", weather)) for o in obs]
    if not used:
        return None, None, None
    top = max(used, key=lambda u: u[0])
    old = {name for a, name, _ in used if a > FORECAST_GOOD_FOR_H}
    return top[0], "wave and wind" if len(old) == 2 else next(iter(old), None), top[2]


def inputs_from_ledger(
    ledger: EvidenceLedger, start: datetime, end: datetime, names: dict[str, str] | None = None
) -> RiskInputs:
    """Worst-of over the window: max wave/wind/gust/CAPE, min visibility, the period at the
    time of the highest wave, any thunderstorm code in the window. `names` reads another
    place's readings (OFFSHORE_VARS); hazard checks are the same for both places."""
    ev: dict[str, list[str]] = {}

    def nm(variable: str) -> str:
        return (names or {}).get(variable, variable)

    hs = ledger.worst(nm("significant_wave_height"), start, end)
    period = ledger.at(nm("wave_period"), hs.valid_time) if hs else None
    wind = ledger.worst(nm("wind_speed"), start, end)
    gust = ledger.worst(nm("wind_gust"), start, end)
    vis = ledger.worst(nm("visibility"), start, end, higher_is_worse=False)
    cape = ledger.worst(nm("cape"), start, end)
    cape_with_rain = None
    if cape and is_morning(start, end, MORNING_HOURS):
        # Known only if the rain forecast covers every hour that has a CAPE value.
        rain = {o.valid_time: o for o in ledger.series(nm("precipitation"), start, end)}
        capes = ledger.series(nm("cape"), start, end)
        if all(o.valid_time in rain for o in capes):
            wet = [o for o in capes if rain[o.valid_time].value >= RAIN_WITH_CAPE_MM]
            top = max(wet, key=lambda o: o.value, default=None)
            cape_with_rain = top.value if top else 0.0
            if top:
                cape = top
                ev["rain"] = [rain[top.valid_time].id]
    codes = ledger.series(nm("weather_code"), start, end)
    storm = next((o for o in codes if int(o.value) in (95, 96, 99)), None)
    code_obs = storm or (max(codes, key=lambda o: o.value) if codes else None)
    for k, o in (
        ("wave_height", hs),
        ("wave_period", period),
        ("wind", wind),
        ("gust", gust),
        ("visibility", vis),
        ("cape", cape),
        ("weather_code", code_obs),
    ):
        if o:
            ev[k] = [o.id]
    # Hazard checks (tools/hazards.py). Each leaves a proof observation when it was made;
    # only then may the engine read the absence of a threat as "no threat".
    cyc_proof = ledger.series("active_cyclones", start, end)
    cyc = ledger.worst("cyclone_cone_hours", start, end, higher_is_worse=False)
    lit_proof = ledger.series("lightning_warnings_in_force", start, end)
    lit = ledger.worst("lightning_warning_distance_km", start, end, higher_is_worse=False)
    thunder = ledger.worst("airport_thunder_distance_km", start, end, higher_is_worse=False)
    if thunder:
        ev["thunder"] = [thunder.id]
    sea_proof = ledger.series("sea_warnings_in_force", start, end)
    sea = ledger.worst("sea_warning_level", start, end)
    if sea or sea_proof:
        ev["sea_warnings"] = [(sea or sea_proof[-1]).id]
    # Observed strikes, if a strike feed is ever wired in. The engine switches to them only
    # when real observations exist — never because a key is configured, which would otherwise
    # silently disable the official-warning rule below.
    strikes = ledger.worst("lightning_distance_km", start, end, higher_is_worse=False)
    if strikes:
        ev["lightning"] = [strikes.id]
    if cyc or cyc_proof:
        ev["cyclone"] = [(cyc or cyc_proof[-1]).id]
    if lit or lit_proof:
        ev["lightning_warning"] = [(lit or lit_proof[-1]).id]
    age, part, oldest = _oldest_forecast(
        [o for o in (hs, period) if o], [o for o in (wind, gust, vis, cape, code_obs) if o]
    )
    if oldest:
        ev["forecast_age"] = [oldest.id]
    return RiskInputs(
        forecast_age_h=age,
        forecast_old_part=part,
        cyclone_hours=cyc.value if cyc else None,
        cyclone_name=(cyc.note or "").split(":")[0] if cyc else None,
        lightning_warning_km=lit.value if lit else None,
        lightning_warning_text=(lit.note or "").split(";")[0] if lit else None,
        lightning_warnings_checked=bool(lit_proof),
        thunder_km=thunder.value if thunder else None,
        thunder_airport=(thunder.note or "").split(" airport")[0] if thunder else None,
        sea_warning_level=sea.value if sea else None,
        sea_warning_text=(sea.note or "").split(";")[0] if sea else None,
        sea_warnings_checked=bool(sea_proof),
        wave_height_m=hs.value if hs else None,
        wave_period_s=period.value if period else None,
        wind_kt=wind.value if wind else None,
        gust_kt=gust.value if gust else None,
        visibility_km=vis.value if vis else None,
        cape_jkg=cape.value if cape else None,
        cape_with_rain_jkg=cape_with_rain,
        weather_code=int(code_obs.value) if code_obs else None,
        lightning_km=strikes.value if strikes else None,
        lightning_data_available=strikes is not None,
        cyclone_data_available=bool(cyc_proof) or cyc is not None,
        evidence=ev,
    )


def merge_route_conditions(inputs: RiskInputs, ledger: EvidenceLedger, ids: list[str]) -> None:
    """Raise wave and wind to the worst point on the route when that is worse than the
    harbour. The wave period comes from the SAME route node as the worst wave (paired by the
    observation note), so steepness is never computed from two different places."""
    obs = [o for o in (ledger.get(i) for i in ids) if o is not None]
    waves = [o for o in obs if o.variable == "route_wave_height"]
    if waves:
        w = max(waves, key=lambda o: o.value)
        if inputs.wave_height_m is None or w.value > inputs.wave_height_m:
            per = next(
                (o for o in obs if o.variable == "route_wave_period" and o.note == w.note), None
            )
            inputs.wave_height_m = w.value
            inputs.wave_period_s = per.value if per and per.value > 0 else None
            inputs.evidence["wave_height"] = [w.id]
            inputs.evidence["wave_period"] = [per.id] if per else []
    winds = [o for o in obs if o.variable == "route_wind_speed"]
    if winds:
        v = max(winds, key=lambda o: o.value)
        if inputs.wind_kt is None or v.value > inputs.wind_kt:
            inputs.wind_kt = v.value
            inputs.evidence["wind"] = [v.id]
    age, part, oldest = _oldest_forecast(waves, winds)
    if oldest and age > (inputs.forecast_age_h or 0.0):
        inputs.forecast_age_h, inputs.forecast_old_part = age, part
        inputs.evidence["forecast_age"] = [oldest.id]


def _why_no_forecast(ledger: EvidenceLedger) -> str:
    """Said first when there is no wave or wind forecast for the position itself. Fixed wording;
    agents/localize.py matches it."""
    why = [
        m.reason
        for m in ledger.missing
        if m.variable in ("significant_wave_height", "wind_speed")
        and not m.reason.startswith("source returned no values")
    ]
    if not why:  # it answered, or a saved copy did, but not for these hours
        return "no forecast for this place at that time"
    out = "no forecast for this place: the weather service could not be reached"
    for reason in why:
        if c := re.search(r"nearest saved copy is for (.+?), (\d+) km away", reason):
            out += f", and the nearest saved copy is for {c[1]}, {c[2]} km away, too far to use"
            break
    return out


def assess_sailing_risk(ctx: ToolContext, q: RiskQuery) -> RiskVerdict:
    """Deterministic verdict from whatever is already in the ledger for the window.
    Call the fetch tools (or `safety_briefing`) first.

    Two places are graded and the worse one decides: the position itself and a point about
    30 km out to sea. A planned route replaces that second place with the sea it actually
    crosses. A position already at sea is graded on its own."""
    inputs = inputs_from_ledger(ctx.ledger, q.start, q.end)
    out = None
    if q.route_obs:
        merge_route_conditions(inputs, ctx.ledger, q.route_obs)
    else:
        out = offshore_point(q.lat, q.lon)
    pos = check_position(ctx, q)
    inputs.outside_indian_waters = pos.status.zone == "outside_india"
    inputs.boundary_name = pos.status.nearest_imbl.name if pos.status.nearest_imbl else None
    inputs.evidence["boundary"] = _ids(pos.observations)
    if q.heading_deg is not None:
        # A heading alone is enough to warn: say which speed was assumed, never skip the check.
        speed = DEFAULT_SPEED_KT if q.speed_kt is None else q.speed_kt
        inputs.boundary_track_checked = True
        inputs.boundary_assumed_kt = speed if q.speed_kt is None else None
        cr = predict_boundary_crossing(
            ctx, HeadingQuery(lat=q.lat, lon=q.lon, heading_deg=q.heading_deg, speed_kt=speed)
        )
        if cr.prediction.minutes_to_crossing is not None:
            inputs.boundary_crossing_min = cr.prediction.minutes_to_crossing
            inputs.boundary_horizon_min = cr.prediction.horizon_min
            inputs.boundary_name = cr.prediction.boundary
            inputs.evidence["boundary"] += _ids(cr.observations)
    cyclone_status(ctx)
    lightning_status(ctx)
    sea_warning_status(ctx)
    no_forecast = inputs.wave_height_m is None and inputs.wind_kt is None
    if out is None:
        v = evaluate(inputs, q.vessel)
        if no_forecast:
            v.reasons.insert(0, _why_no_forecast(ctx.ledger))
        return v
    far = inputs_from_ledger(ctx.ledger, q.start, q.end, OFFSHORE_VARS)
    # The boundary is a matter of where the boat is and how it is heading, not of the sea.
    for f in (
        "outside_indian_waters",
        "boundary_name",
        "boundary_crossing_min",
        "boundary_horizon_min",
        "boundary_track_checked",
        "boundary_assumed_kt",
    ):
        setattr(far, f, getattr(inputs, f))
    far.evidence["boundary"] = inputs.evidence["boundary"]
    v = worst_of_places(inputs, far, out.label, q.vessel)
    if no_forecast:
        v.reasons.insert(0, _why_no_forecast(ctx.ledger))
    return v


class SafetyBriefing(BaseModel):
    verdict: RiskVerdict
    window: str
    fetched: dict[str, SeriesResult]
    elapsed_ms: int


async def safety_briefing(ctx: ToolContext, q: RiskQuery) -> SafetyBriefing:
    """Fan out waves/wind/visibility/sea and the cyclone, lightning and sea-warning checks
    concurrently, then the deterministic verdict."""
    t0 = time.perf_counter()
    fetched, _ = await asyncio.gather(
        fan_out(ctx, PointWindow(lat=q.lat, lon=q.lon, start=q.start, end=q.end)),
        check_hazards(
            ctx,
            HazardQuery(lat=q.lat, lon=q.lon, start=q.start, end=q.end, district=q.district),
        ),
    )
    verdict = assess_sailing_risk(ctx, q)
    return SafetyBriefing(
        verdict=verdict,
        window=describe_window(q.start, q.end),
        fetched=fetched,
        elapsed_ms=round((time.perf_counter() - t0) * 1000),
    )
