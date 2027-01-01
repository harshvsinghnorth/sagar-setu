"""The deterministic safety verdict (CLAUDE.md rule 1).

Plain Python over plain numbers. No model anywhere near this file. The LLM receives the
`RiskVerdict` and explains it; it does not compute, adjust or soften it.

Worst-of wins. Never average. One no-go parameter makes the whole verdict no-go.
A missing critical parameter (wave height, wind) can never produce GO.
"""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

from marine.risk.thresholds import (
    CALIBRATION,
    CAPE_CAUTION_JKG,
    CAPE_WITH_RAIN_JKG,
    FORECAST_GOOD_FOR_H,
    LIGHTNING_WARNING_CAUTION_KM,
    SEA_WARNING_BAND,
    TABLE_SOURCE,
    TABLES,
    THUNDERSTORM_CODES,
    Band,
    Level,
    Thresholds,
    VesselClass,
)

CRITICAL = ("wave_height", "wind")


class RiskInputs(BaseModel):
    """Worst-case values over the sailing window. None = we do not have it."""

    wave_height_m: float | None = None
    wave_period_s: float | None = None
    wind_kt: float | None = None
    gust_kt: float | None = None
    visibility_km: float | None = None
    # Lightning: nearest strike distance if a lightning feed exists.
    lightning_km: float | None = None
    lightning_closing: bool | None = None
    lightning_data_available: bool = False
    # Official lightning / thunderstorm warnings (no strike feed needed): distance from the
    # point to the nearest warned area in force during the window; 0 = the area covers it.
    lightning_warning_km: float | None = None
    lightning_warning_text: str | None = None  # "Thunderstorm with Lightning, IMD Chennai"
    lightning_warnings_checked: bool = False  # the warning feed answered for this window
    # Thunder reported by an airport in the last hour, for a window that starts soon: distance
    # to that airport. None says nothing: most of the coast has no airport nearby.
    thunder_km: float | None = None
    thunder_airport: str | None = None
    # Cyclone: hours until the cone of uncertainty intersects the area; None = no intersect.
    cyclone_hours: float | None = None
    cyclone_name: str | None = None
    cyclone_data_available: bool = False
    # The highest INCOIS sea warning in force for this coast in the window: 1 watch, 2 alert,
    # 3 warning (thresholds.SEA_WARNING_LEVELS). None = none in force, if they were checked.
    sea_warning_level: float | None = None
    sea_warning_text: str | None = None  # "INCOIS swell surge WARNING for Kollam"
    sea_warnings_checked: bool = False  # all three kinds answered for this window
    # Convective proxies from the weather model (used only when no lightning feed).
    weather_code: int | None = None
    cape_jkg: float | None = None
    # Morning trips only (thresholds.MORNING_HOURS): the highest CAPE in an hour with rain, 0 if
    # there is no such hour. None = the plain CAPE rule applies.
    cape_with_rain_jkg: float | None = None
    # Predictive geofence: minutes until the projected track crosses an IMBL / EEZ edge.
    boundary_crossing_min: float | None = None
    boundary_horizon_min: float = 90.0
    outside_indian_waters: bool | None = None
    boundary_name: str | None = None
    boundary_track_checked: bool = False  # a heading was known, so a crossing could be looked for
    boundary_assumed_kt: float | None = None  # the speed used when none was given
    # How long ago the oldest forecast used here was fetched, and what it is a forecast of:
    # "wave" | "wind" | "wave and wind" (wind stands for everything from the weather service).
    forecast_age_h: float | None = None
    forecast_old_part: str | None = None
    # parameter name → ledger observation ids that produced the value
    evidence: dict[str, list[str]] = Field(default_factory=dict)


class ParameterVerdict(BaseModel):
    parameter: str
    status: Literal["evaluated", "proxy", "missing"]
    level: Level | None
    value: float | None = None
    unit: str | None = None
    caution_at: float | None = None
    no_go_at: float | None = None
    reason: str
    evidence: list[str] = Field(default_factory=list)


LABELS = {Level.GO: "GO", Level.CAUTION: "CAUTION", Level.NO_GO: "DO NOT SAIL"}


class PlaceVerdict(BaseModel):
    """What the engine says about one of the places it graded."""

    where: str  # "near the shore" | "30 km out to sea (W)"
    label: str  # "GO" | "CAUTION" | "DO NOT SAIL"
    level: Level
    status: Literal["verdict", "insufficient_data"]


class RiskVerdict(BaseModel):
    level: Level
    status: Literal["verdict", "insufficient_data"]
    vessel_class: VesselClass
    parameters: list[ParameterVerdict]
    # Filled when two places were graded (`worst_of_places`); the worse one is the verdict.
    places: list[PlaceVerdict] = Field(default_factory=list)
    reasons: list[str]  # worst first, only CAUTION / NO_GO parameters
    data_gaps: list[str]
    calibration: str = CALIBRATION
    computed_ms: float = 0.0

    @property
    def label(self) -> str:
        return LABELS[self.level]


def _band_verdict(
    name: str, value: float | None, unit: str, band: Band, evidence: list[str], missing_reason: str
) -> ParameterVerdict:
    if value is None:
        return ParameterVerdict(
            parameter=name,
            status="missing",
            level=None,
            unit=unit,
            caution_at=band.caution,
            no_go_at=band.no_go,
            reason=missing_reason,
        )
    lvl = band.level(value)
    cmp = "≤" if band.lower_is_worse else "≥"
    if lvl == Level.NO_GO:
        reason = f"{name} {value:g} {unit} {cmp} no-go threshold {band.no_go:g} {unit}"
    elif lvl == Level.CAUTION:
        reason = f"{name} {value:g} {unit} {cmp} caution threshold {band.caution:g} {unit}"
    else:
        reason = f"{name} {value:g} {unit} within limits"
    return ParameterVerdict(
        parameter=name,
        status="evaluated",
        level=lvl,
        value=value,
        unit=unit,
        caution_at=band.caution,
        no_go_at=band.no_go,
        reason=reason,
        evidence=evidence,
    )


def evaluate(inputs: RiskInputs, vessel: VesselClass = VesselClass.TRADITIONAL) -> RiskVerdict:
    t0 = time.perf_counter()
    th: Thresholds = TABLES[vessel]
    ev = inputs.evidence
    params: list[ParameterVerdict] = []

    # 1. Significant wave height
    params.append(
        _band_verdict(
            "wave_height",
            inputs.wave_height_m,
            "m",
            th.wave_height_m,
            ev.get("wave_height", []),
            "no wave height data",
        )
    )

    # 2. Sustained wind, with gusts as an escalator
    wind = _band_verdict(
        "wind", inputs.wind_kt, "kt", th.wind_kt, ev.get("wind", []), "no wind data"
    )
    if (
        wind.status == "evaluated"
        and inputs.gust_kt is not None
        and inputs.gust_kt >= th.wind_kt.no_go
        and wind.level < Level.CAUTION
    ):
        wind.level = Level.CAUTION
        wind.reason += f"; gusts to {inputs.gust_kt:g} kt reach the no-go threshold"
        wind.evidence = wind.evidence + ev.get("gust", [])
    params.append(wind)

    # 3. Sea steepness Hs / T²
    if inputs.wave_height_m is not None and inputs.wave_period_s:
        steep = round(inputs.wave_height_m / (inputs.wave_period_s**2), 4)
        p = _band_verdict(
            "steepness",
            steep,
            "m/s²",
            th.steepness,
            ev.get("wave_height", []) + ev.get("wave_period", []),
            "",
        )
        p.reason = p.reason.replace(
            "steepness",
            f"steepness Hs/T² ({inputs.wave_height_m:g} m / {inputs.wave_period_s:g} s²)",
        )
        params.append(p)
    else:
        params.append(
            ParameterVerdict(
                parameter="steepness",
                status="missing",
                level=None,
                unit="m/s²",
                reason="needs both wave height and period",
            )
        )

    # 4. Visibility
    params.append(
        _band_verdict(
            "visibility",
            inputs.visibility_km,
            "km",
            th.visibility_km,
            ev.get("visibility", []),
            "no visibility data",
        )
    )

    # 5. Lightning — real feed if available, otherwise a clearly-labelled convective proxy
    if inputs.lightning_data_available:
        p = _band_verdict(
            "lightning",
            inputs.lightning_km,
            "km",
            th.lightning_km,
            ev.get("lightning", []),
            "lightning feed returned nothing",
        )
        if p.level == Level.CAUTION and inputs.lightning_closing:
            p.reason += ", closing"
        params.append(p)
    else:
        proxy_level: Level | None = None
        why: list[str] = []
        if inputs.weather_code in THUNDERSTORM_CODES:
            proxy_level = Level.CAUTION
            why.append(f"forecast weather code {inputs.weather_code} (thunderstorm)")
        if inputs.cape_with_rain_jkg is not None:
            if inputs.cape_with_rain_jkg >= CAPE_WITH_RAIN_JKG:
                proxy_level = Level.CAUTION
                why.append(
                    f"CAPE {inputs.cape_with_rain_jkg:g} J/kg ≥ {CAPE_WITH_RAIN_JKG:g} "
                    "with rain in the same hour"
                )
        elif inputs.cape_jkg is not None and inputs.cape_jkg >= CAPE_CAUTION_JKG:
            proxy_level = Level.CAUTION
            why.append(f"CAPE {inputs.cape_jkg:g} J/kg ≥ {CAPE_CAUTION_JKG:g}")
        # An official warning outranks the model proxy. Covers the point → no-go; a warned
        # area within the caution distance → caution (thresholds.LIGHTNING_WARNING_CAUTION_KM).
        km = inputs.lightning_warning_km
        who = f" ({inputs.lightning_warning_text})" if inputs.lightning_warning_text else ""
        checked = (
            "no official lightning warning near this area for the window; "
            if inputs.lightning_warnings_checked
            else "no lightning feed; "
        )
        if km is not None and km <= LIGHTNING_WARNING_CAUTION_KM:
            if km <= 0:
                lvl, reason = Level.NO_GO, f"official lightning warning covers this area{who}"
            else:
                lvl = Level.CAUTION
                reason = (
                    f"official lightning warning {km:g} km away, inside the "
                    f"{LIGHTNING_WARNING_CAUTION_KM:g} km caution distance{who}"
                )
            params.append(
                ParameterVerdict(
                    parameter="lightning",
                    status="evaluated",
                    level=lvl,
                    value=km,
                    unit="km",
                    caution_at=LIGHTNING_WARNING_CAUTION_KM,
                    no_go_at=0.0,
                    reason=reason,
                    evidence=ev.get("lightning_warning", []),
                )
            )
        elif proxy_level is None:
            if inputs.weather_code is None and inputs.cape_jkg is None:
                if inputs.lightning_warnings_checked:
                    params.append(
                        ParameterVerdict(
                            parameter="lightning",
                            status="evaluated",
                            level=Level.GO,
                            unit="km",
                            caution_at=LIGHTNING_WARNING_CAUTION_KM,
                            no_go_at=0.0,
                            reason="no official lightning warning near this area for the window",
                            evidence=ev.get("lightning_warning", []),
                        )
                    )
                else:
                    params.append(
                        ParameterVerdict(
                            parameter="lightning",
                            status="missing",
                            level=None,
                            unit="km",
                            reason="no lightning warning feed answered and no convective proxy",
                        )
                    )
            else:
                params.append(
                    ParameterVerdict(
                        parameter="lightning",
                        status="proxy",
                        level=Level.GO,
                        unit="km",
                        reason=checked + "weather model shows no thunderstorm signal (proxy)",
                        evidence=ev.get("lightning_warning", [])
                        + ev.get("weather_code", [])
                        + ev.get("cape", []),
                    )
                )
        else:
            params.append(
                ParameterVerdict(
                    parameter="lightning",
                    status="proxy",
                    level=proxy_level,
                    unit="km",
                    reason=checked + "convective proxy: " + "; ".join(why),
                    evidence=ev.get("lightning_warning", [])
                    + ev.get("weather_code", [])
                    + ev.get("cape", [])
                    + ev.get("rain", []),
                )
            )

    # Thunder heard at an airport can only make this stricter. On a tie it speaks, being an
    # observation; the official warning still has its own line in the answer.
    heard = None if inputs.thunder_km is None else th.lightning_km.level(inputs.thunder_km)
    if heard and heard >= (params[-1].level or Level.GO):
        limit, kind = (
            (th.lightning_km.no_go, "no-go")
            if heard == Level.NO_GO
            else (th.lightning_km.caution, "caution")
        )
        params[-1] = ParameterVerdict(
            parameter="lightning",
            status="evaluated",
            level=heard,
            value=inputs.thunder_km,
            unit="km",
            caution_at=th.lightning_km.caution,
            no_go_at=th.lightning_km.no_go,
            reason=(
                f"thunder reported at {inputs.thunder_airport or 'an'} airport, "
                f"{inputs.thunder_km:g} km away, inside the {limit:g} km {kind} distance"
            ),
            evidence=ev.get("thunder", []) + params[-1].evidence,
        )

    # 6. Cyclone cone
    if inputs.cyclone_data_available:
        if inputs.cyclone_hours is None:
            params.append(
                ParameterVerdict(
                    parameter="cyclone",
                    status="evaluated",
                    level=Level.GO,
                    unit="h",
                    reason="no cyclone cone intersects the area",
                    evidence=ev.get("cyclone", []),
                )
            )
        else:
            p = _band_verdict(
                "cyclone",
                inputs.cyclone_hours,
                "h",
                th.cyclone_hours,
                ev.get("cyclone", []),
                "",
            )
            # Say it the way a person would, with the limit it was judged against.
            band = th.cyclone_hours
            rel, limit, kind = (
                ("inside", band.no_go, "no-go")
                if p.level == Level.NO_GO
                else ("inside", band.caution, "caution")
                if p.level == Level.CAUTION
                else ("beyond", band.caution, "caution")
            )
            p.reason = (
                f"storm {inputs.cyclone_name or 'unnamed'} is forecast to reach this area in "
                f"{inputs.cyclone_hours:g} h, {rel} the {limit:g} h {kind} limit"
            )
            params.append(p)
    else:
        params.append(
            ParameterVerdict(
                parameter="cyclone",
                status="missing",
                level=None,
                unit="h",
                reason="no cyclone feed answered",
            )
        )

    # 7. Boundary — a legal hazard, but a hazard: detention is not a lesser outcome than a swamping
    if inputs.outside_indian_waters:
        params.append(
            ParameterVerdict(
                parameter="boundary",
                status="evaluated",
                level=Level.NO_GO,
                unit="min",
                reason=f"position is outside Indian waters ({inputs.boundary_name or 'IMBL'})",
                evidence=ev.get("boundary", []),
            )
        )
    elif inputs.boundary_crossing_min is not None:
        # Inside the horizon: no-go. Inside twice the horizon: caution — the heading must
        # change before then. A fisherman steering at the line 95 min out gets a warning.
        mins, horizon = inputs.boundary_crossing_min, inputs.boundary_horizon_min
        if mins <= horizon:
            lvl, tail = Level.NO_GO, ""
        elif mins <= 2 * horizon:
            lvl, tail = Level.CAUTION, " — change heading before then"
        else:
            lvl, tail = Level.GO, f" (beyond the {horizon:g} min horizon)"
        params.append(
            ParameterVerdict(
                parameter="boundary",
                status="evaluated",
                level=lvl,
                value=mins,
                unit="min",
                caution_at=2 * horizon,
                no_go_at=horizon,
                reason=(
                    f"current heading crosses {inputs.boundary_name or 'the boundary'} "
                    f"in {mins:g} min"
                    + (
                        f" at an assumed {inputs.boundary_assumed_kt:g} kt"
                        if inputs.boundary_assumed_kt
                        else ""
                    )
                    + tail
                ),
                evidence=ev.get("boundary", []),
            )
        )
    elif inputs.outside_indian_waters is False:
        params.append(
            ParameterVerdict(
                parameter="boundary",
                status="evaluated",
                level=Level.GO,
                unit="min",
                reason=(
                    "inside Indian waters; no boundary on the projected track"
                    if inputs.boundary_track_checked
                    else "inside Indian waters; no heading given, so a border crossing was not "
                    "checked"
                ),
                evidence=ev.get("boundary", []),
            )
        )

    # 8. INCOIS's own sea warnings. They can only make the verdict stricter: a watch, or none at
    # all, leaves the other parameters to decide.
    level = inputs.sea_warning_level
    if level is None and not inputs.sea_warnings_checked:
        params.append(
            ParameterVerdict(
                parameter="sea_warnings",
                status="missing",
                level=None,
                reason="INCOIS sea warnings could not be checked",
            )
        )
    else:
        said = inputs.sea_warning_text or "INCOIS sea warning"
        lvl = Level.GO if level is None else SEA_WARNING_BAND.level(level)
        params.append(
            ParameterVerdict(
                parameter="sea_warnings",
                status="evaluated",
                level=lvl,
                value=level,
                unit="of 3",
                caution_at=SEA_WARNING_BAND.caution,
                no_go_at=SEA_WARNING_BAND.no_go,
                reason="no INCOIS alert or warning issued for this coast for the window"
                if level is None
                else f"{said}, which does not change the verdict"
                if lvl == Level.GO
                else said,
                evidence=ev.get("sea_warnings", []),
            )
        )

    params.append(_forecast_age(inputs))
    return _combine(params, vessel, t0)


def _how_old(hours: float) -> str:
    return f"{hours:.0f} h" if hours < 47.5 else f"{hours / 24:.0f} days"


def _forecast_age(inputs: RiskInputs) -> ParameterVerdict:
    """An old forecast can keep a boat in, never send it out. The wording is fixed:
    agents/localize.py matches it."""
    age = inputs.forecast_age_h
    old = age is not None and age > FORECAST_GOOD_FOR_H
    return ParameterVerdict(
        parameter="forecast_age",
        status="evaluated",
        # No forecast at all is not judged here: a missing wave or wind is never GO anyway.
        level=None if age is None else Level.CAUTION if old else Level.GO,
        value=None if age is None else round(age, 1),
        unit="h",
        caution_at=FORECAST_GOOD_FOR_H,
        reason="no forecast to judge"
        if age is None
        else f"the {inputs.forecast_old_part or 'saved'} forecast is a saved copy, "
        f"{_how_old(age)} old, too old to rely on"
        if old
        else "the forecast is recent",
        evidence=inputs.evidence.get("forecast_age", []),
    )


def _combine(params: list[ParameterVerdict], vessel: VesselClass, t0: float) -> RiskVerdict:
    """Worst-of wins over whatever parameters were evaluated."""
    levels = [p.level for p in params if p.level is not None]
    worst = max(levels, default=Level.CAUTION)
    gaps = [f"{p.parameter}: {p.reason}" for p in params if p.status == "missing"]
    critical_missing = [p for p in params if p.status == "missing" and p.parameter in CRITICAL]
    status: Literal["verdict", "insufficient_data"] = "verdict"
    if critical_missing:
        status = "insufficient_data"
        worst = max(worst, Level.CAUTION)  # never GO without wave and wind
    reasons = [
        p.reason
        for p in sorted(params, key=lambda p: -(p.level or 0))
        if p.level and p.level > Level.GO
    ]
    return RiskVerdict(
        level=worst,
        status=status,
        vessel_class=vessel,
        parameters=params,
        reasons=reasons,
        data_gaps=gaps,
        calibration=TABLE_SOURCE[vessel.value],
        computed_ms=round((time.perf_counter() - t0) * 1000, 3),
    )


NEAR_SHORE = "near the shore"


def _worse(near: ParameterVerdict, far: ParameterVerdict) -> bool:
    """Is the far place the one to report for this parameter?"""
    if near.level is None or far.level is None:
        return near.level is None and far.level is not None
    if far.level != near.level:
        return far.level > near.level
    if far.value is None or near.value is None:
        return False
    lower_is_worse = far.parameter == "visibility"
    return far.value < near.value if lower_is_worse else far.value > near.value


def worst_of_places(
    near: RiskInputs, far: RiskInputs, where: str, vessel: VesselClass = VesselClass.TRADITIONAL
) -> RiskVerdict:
    """Grade two places on the trip and let the worse one decide, parameter by parameter. Each
    place is evaluated whole, so a steepness is never built from one place's wave and the
    other's period. A place that lacks wave or wind can never be graded GO, and neither can the
    trip: not knowing what it is like further out is not the same as it being fine."""
    t0 = time.perf_counter()
    a, b = evaluate(near, vessel), evaluate(far, vessel)
    params: list[ParameterVerdict] = []
    for pn, pf in zip(a.parameters, b.parameters, strict=True):
        far_decides = _worse(pn, pf)
        p = (pf if far_decides else pn).model_copy()
        if pn.reason != pf.reason:  # identical checks (cyclone, boundary) need no place
            place = where if far_decides else NEAR_SHORE
            both = pn.level == pf.level and pn.level not in (None, Level.GO)
            p.reason += f" — at both places, worst {place}" if both else f" — {place}"
        params.append(p)
    v = _combine(params, vessel, t0)
    v.places = [
        PlaceVerdict(where=w, label=x.label, level=x.level, status=x.status)
        for w, x in ((NEAR_SHORE, a), (where, b))
    ]
    v.level = max(v.level, a.level, b.level)
    if (a.status == "insufficient_data") != (b.status == "insufficient_data"):
        v.status = "insufficient_data"
        gap, place = (
            ("near_shore_conditions", NEAR_SHORE)
            if a.status == "insufficient_data"
            else ("offshore_conditions", where)
        )
        v.data_gaps.append(f"{gap}: no wave or wind forecast {place}")
    return v
