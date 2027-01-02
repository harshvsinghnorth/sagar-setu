"""Synthesis & Verify.

`build_brief` turns everything the specialists found into one compact, deterministic
brief. That brief is both the model's entire world (it sees nothing else) and the source of
the template answer used when no model is available. The model may only restate what is in
the brief, in the user's language. It never computes, adjusts or softens the verdict.

`verify` then scans the draft: every number must be traceable to the ledger (or to a
threshold / window hour / count that the brief itself states). An unsupported number gets
one corrective retry; if it persists, the template answer ships instead. The verdict badge
the UI shows comes from the engine, never from the text, so prose cannot soften it.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from marine.agents import reuse
from marine.agents.ban_text import LANGS as BAN_LANGS
from marine.agents.ban_text import ban_lines
from marine.agents.llm import LLM, LLMUnavailable
from marine.agents.localize import LANGS as LOCALIZED
from marine.agents.localize import Localizer, localized_template, verdict_phrase
from marine.agents.planner import SCRIPTS, Intent, Plan
from marine.agents.specialists import AnalyticsFinding, GeoFinding, OceanFinding
from marine.ledger import EvidenceLedger
from marine.risk.rules import RiskVerdict
from marine.risk.thresholds import (
    CAPE_CAUTION_JKG,
    CAPE_WITH_RAIN_JKG,
    LIGHTNING_WARNING_CAUTION_KM,
    TABLES,
)
from marine.tools.ocean import SEA_VARS, VIS_VARS, WAVE_VARS, WIND_VARS
from marine.tools.windows import IST, days_ahead, describe_window

LANG_NAMES = {
    "ta": "Tamil",
    "hi": "Hindi",
    "ml": "Malayalam",
    "te": "Telugu",
    "kn": "Kannada",
    "mr": "Marathi",
    "gu": "Gujarati",
    "or": "Odia",
    "bn": "Bengali",
    "pa": "Punjabi",
    "en": "English",
}


class Brief(BaseModel):
    """Everything the answer may say. Numbers here are ledger numbers or table thresholds."""

    intent: Intent
    language: str
    location: str
    window: str | None = None
    outlook: str | None = None  # a trip several days away: the forecast will still change
    verdict: str | None = None  # "GO" | "CAUTION" | "DO NOT SAIL"
    verdict_status: str | None = None
    vessel: str | None = None
    reasons: list[str] = Field(default_factory=list)
    # Which places the engine graded, and what the sea is like at the second one.
    places: str | None = None
    offshore: str | None = None
    conditions: list[str] = Field(
        default_factory=list
    )  # "wave height 1.02 m (open_meteo/marine, forecast for 06:00 IST, 8 km from your point)"
    # Cyclone, lightning and sea-warning checks, fixed-format lines (tools/hazards.py).
    hazards: list[str] = Field(default_factory=list)
    about_storms: bool = False  # "is there a cyclone / a warning?": the hazard lines answer it
    pfz: list[str] = Field(default_factory=list)
    pfz_date: str | None = None
    boundary: list[str] = Field(default_factory=list)
    route: list[str] = Field(default_factory=list)
    analytics: list[str] = Field(default_factory=list)
    # Fishing banned by law (agents/ban_text.py): in English for the model, in the asker's
    # language for the template and the page. Not a safety finding.
    ban: list[str] = Field(default_factory=list)
    ban_local: list[str] = Field(default_factory=list)
    ban_url: str | None = None
    ban_status: str | None = None  # "in_force" | "soon" | "none"
    gaps: list[str] = Field(default_factory=list)
    degradation: list[str] = Field(default_factory=list)
    knowledge_answer: str | None = None
    # A follow-up question and the one before it. Kept out of `brief_text`: a number in someone's
    # question is not evidence, and the verifier reads that text.
    question: str | None = None
    follows: str | None = None
    day: str | None = None  # the window's day as a word: the model once called Monday "today"
    allowed_numbers: set[float] = Field(default_factory=set)  # what verify() accepts


def _fmt_obs(o, label: str) -> str:
    age = o.age()
    age_s = (
        f"{age.total_seconds() / 60:.0f} min"
        if age.total_seconds() < 7200
        else f"{age.total_seconds() / 3600:.0f} h"
    )
    # A fresh cache hit is "current" to the user; only stale cache / snapshot are degraded.
    freshness = {
        "live": "current",
        "cache": "current",
        "stale_cache": "OLDER CACHED DATA",
        "snapshot": "STORED SNAPSHOT",
    }[o.provenance]
    return f"{label} {o.value:g} {o.unit} [{o.id}; {o.source}; for {o.valid_time.astimezone(IST).strftime('%H:%M')} IST; grid {o.distance_km:g} km away; fetched {age_s} ago; {freshness}]"


# From here on the forecast is only a first look: say so, and to ask again. Our own choice.
FAR_AHEAD_DAYS = 3


def _route_brief(r, compact: bool = False) -> tuple[list[str], set[float], list[str]]:
    """Route lines for the brief, the numbers they introduce, and any degradation note.
    Distances, bearings and times are geometry computed from the route, like PFZ distances;
    the sea-state numbers are route_* ledger observations.

    `compact` drops the leg-by-leg breakdown and the straight-line comparison, keeping the
    distance, the time, the sea state and the caveats. A "where are the fish" answer carries
    the route as one sentence; the map already shows its shape. The full form belongs to a
    question that actually asked for the route."""
    lines = [
        f"destination: {r.destination}, {r.direct_distance_km:g} km to the {r.direct_compass} "
        "in a straight line"
    ]
    nums: set[float] = {r.direct_distance_km, r.direct_bearing_deg}
    degraded: list[str] = []
    if not r.found:
        lines.append(f"no route: {r.reason}")
        if r.direct_crosses_border:
            lines.append("the straight line to it crosses into another country's waters")
        return lines, nums, degraded
    h, m = divmod(round(r.eta_min), 60)
    lines.append(f"suggested route: {r.distance_km:g} km, about {h} h {m} min at {r.speed_kt:g} kt")
    if not compact:
        lines.append(
            "legs: " + "; ".join(f"{leg.distance_km:g} km {leg.compass}" for leg in r.legs)
        )
    lines.append(
        f"the route stays at least {r.min_imbl_km:g} km inside the maritime boundary "
        f"(safety margin {r.margin_km:g} km)"
    )
    extra = round(r.distance_km - r.direct_distance_km, 1)
    if r.direct_crosses_border:
        lines.append(
            "the straight line would cross into another country's waters"
            + (f"; the route adds {extra:g} km to stay out of them" if extra > 0.1 else "")
        )
    elif r.direct_crosses_land:
        lines.append("the straight line crosses land; the route goes round it")
    elif not compact:
        # Only worth a line when the straight line was an option the answer should rule in.
        lines.append(
            f"the straight line stays in Indian waters, closest {r.direct_min_imbl_km:g} km "
            "to the boundary"
        )
    lines.append(
        f"worst on the route: waves {r.max_wave_m:g} m (period {r.period_at_max_wave_s:g} s), "
        f"wind {r.max_wind_kt:g} kt"
    )
    if r.avoided_hazard:
        lines.append("the route detours around water that is at do-not-sail level for this boat")
    if r.reason:
        lines.append(f"{r.reason} for this boat")
    if r.sea_state_source != "grid":
        degraded.append(
            "route sea state: no forecast grid could be fetched — the harbour forecast was "
            "applied to the whole route"
        )
    lines.append(
        "advisory only: the coastline is approximate and shallow water and sandbanks are not "
        "modelled — this is not a navigation chart"
    )
    nums |= {
        r.distance_km,
        float(h),
        float(m),
        r.eta_min,
        r.speed_kt,
        r.min_imbl_km,
        r.margin_km,
        abs(extra),
        r.direct_min_imbl_km,
        r.max_wave_m,
        r.period_at_max_wave_s,
        r.max_wind_kt,
    }
    nums |= {leg.distance_km for leg in r.legs} | {leg.bearing_deg for leg in r.legs}
    return lines, {x for x in nums if x is not None}, degraded


def _places_line(places) -> str | None:
    """One fixed-format line; agents/localize.py matches it."""
    if len(places) < 2:
        return None
    a, b = places
    if a.label == b.label:
        return f"checked in two places: {a.where} and {b.where} — both {a.label}"
    return (
        f"checked in two places: {a.where} — {a.label}; {b.where} — {b.label}; "
        "the worse one decides"
    )


def _offshore_line(ocean: OceanFinding) -> str | None:
    """The worst wave (with its own period), wind and gust about 30 km out."""
    o = ocean.offshore
    hs, wind = o.get("offshore_wave_height"), o.get("offshore_wind_speed")
    if not hs or not wind:
        return None
    per, gust = o.get("offshore_wave_period"), o.get("offshore_wind_gust")
    return (
        f"{ocean.offshore_label}: waves {hs.value:g} m"
        + (f" (period {per.value:g} s)" if per else "")
        + f", wind {wind.value:g} kt"
        + (f", gusts {gust.value:g} kt" if gust else "")
    )


def build_brief(
    plan: Plan,
    ledger: EvidenceLedger,
    ocean: OceanFinding | None,
    geo: GeoFinding | None,
    analytics: AnalyticsFinding | None,
    verdict: RiskVerdict | None,
) -> Brief:
    b = Brief(
        intent=plan.intent,
        language=plan.language,
        location=plan.location.name if plan.location else (plan.location_name or "your location"),
        knowledge_answer=plan.knowledge_answer,
        about_storms=plan.about_storms,
        follows=plan.follows,
    )
    nums: set[float] = set(ledger.values())
    if plan.intent == Intent.GENERAL_KNOWLEDGE:
        # "What does a 2 metre swell mean?" — the 2 is the asker's own premise, not a
        # measurement the model invented. Only for general knowledge: for a forecast question,
        # echoing the asker's number ("0.5 m tomorrow, right?") would look like confirmation.
        q = (plan.english_query or "").translate(_DIGIT_MAP)
        nums |= {float(m.group(1).replace(",", ".")) for m in _NUM.finditer(q)}
    if ocean:
        b.window = describe_window(ocean.window_start, ocean.window_end)
        ahead = days_ahead(ocean.window_start)
        b.day = {0: "today", 1: "tomorrow, not today", 2: "the day after tomorrow"}.get(
            ahead, "later this week, not today"
        )
        nums |= {ocean.window_start.astimezone(IST).hour, ocean.window_end.astimezone(IST).hour}
        if (ahead := days_ahead(ocean.window_start)) >= FAR_AHEAD_DAYS:
            b.outlook = (
                f"this is {ahead} days ahead; forecasts change, so check again the day before"
            )
            nums.add(float(ahead))
        labels = {
            "significant_wave_height": "wave height",
            "wave_period": "wave period",
            "swell_height": "swell height",
            "swell_period": "swell period",
            "wind_speed": "wind",
            "wind_gust": "gusts",
            "wind_direction": "wind direction",
            "visibility": "visibility",
            "sea_surface_temperature": "sea temperature",
            "current_speed": "current",
            "current_direction": "current direction",
        }
        for var, label in labels.items():
            if var in ocean.summary:
                b.conditions.append(_fmt_obs(ocean.summary[var], label))
        # A route brings its own sea state; the general point 30 km out was not graded then.
        if verdict is None or verdict.places:
            b.offshore = _offshore_line(ocean)
        b.degradation += [
            f"{s}: {p}" for s, p in ocean.sources.items() if p in ("stale_cache", "snapshot")
        ]
        # With no verdict, an all-clear line ("no active cyclone") read as a safety judgement:
        # the model wrote "GO" and the verifier had to reject it. Without a verdict, only
        # lines that report a threat or an incomplete check are kept, unless the question was
        # about storms: then "none" is the answer.
        b.hazards = [
            h
            for h in ocean.hazards
            if verdict is not None or plan.about_storms or not any(q in h for q in ALL_CLEAR)
        ]
        nums |= {LIGHTNING_WARNING_CAUTION_KM, CAPE_CAUTION_JKG, CAPE_WITH_RAIN_JKG}
        # The times a sea warning runs from and to, for a reply that writes the month's name in
        # its own language (the scanner knows only the English ones).
        nums |= {
            float(x)
            for h in b.hazards
            for m in re.findall(r"(\d\d):(\d\d) IST (\d+) [A-Z][a-z]{2}", h)
            for x in m
        }
        b.gaps += ocean.missing
        b.gaps += [f"disagreement: {d}" for d in ocean.disagreements]
    if verdict:
        b.verdict, b.verdict_status, b.vessel = (
            verdict.label,
            verdict.status,
            verdict.vessel_class.value,
        )
        b.reasons = verdict.reasons
        # With no forecast at either place there is nothing to compare; the reason says why.
        if any(p.status == "verdict" for p in verdict.places):
            b.places = _places_line(verdict.places)
        nums |= {
            float(m)
            for r in b.reasons
            for m in re.findall(r"saved copy(?: is for .+?)?, (\d+) (?:km|h|days)", r)
        }
        b.gaps += verdict.data_gaps
        th = TABLES[verdict.vessel_class]
        for band in (
            th.wave_height_m,
            th.wind_kt,
            th.visibility_km,
            th.steepness,
            th.cyclone_hours,
            th.lightning_km,
        ):
            nums |= {band.caution, band.no_go}
        for p in verdict.parameters:
            if p.value is not None:
                nums.add(p.value)
    if geo:
        if geo.ban:
            b.ban_status, b.ban_url = geo.ban.status, geo.ban.order_url
            b.ban = ban_lines(geo.ban, b.location, "en")
            b.ban_local = ban_lines(geo.ban, b.location, b.language)
            nums |= {float(x) for ln in b.ban + b.ban_local for x in re.findall(r"\d+", ln)}
        if geo.pfz:
            b.pfz_date = geo.pfz_date
            for i, z in enumerate(geo.pfz, 1):
                b.pfz.append(
                    f"PFZ #{i}: {z.distance_km:g} km {z.compass} (bearing {z.bearing_deg:g}°) from {b.location}, {z.state.title()} sector, advisory dated {z.advisory_date}"
                )
                nums |= {z.distance_km, z.bearing_deg, float(i)}
            nums.add(float(len(geo.pfz)))
        elif geo.pfz_note:
            b.pfz.append(geo.pfz_note)
            nums |= {float(m) for m in re.findall(r", (\d+) days ago", geo.pfz_note)}
        if geo.position:
            n = geo.position.nearest_imbl
            zone = {
                "eez": "inside India's EEZ",
                "land_or_port": "at an Indian harbour / on Indian land",
                "outside_india": "OUTSIDE Indian waters",
            }[geo.position.zone]
            b.boundary.append(
                f"position: {zone}"
                + (
                    f"; nearest maritime boundary: {n.name} ({n.other_state}) {n.distance_km:g} km to the {n.compass}"
                    if n
                    else ""
                )
            )
            if n:
                nums |= {n.distance_km, n.bearing_deg}
        if geo.crossing and geo.crossing.boundary:
            c = geo.crossing
            b.boundary.append(
                (
                    f"on the stated heading, at an assumed {geo.crossing_assumed_kt:g} kt,"
                    if geo.crossing_assumed_kt
                    else "on the stated heading and speed"
                )
                + f" the track reaches {c.boundary} in {c.minutes_to_crossing:g} min ({c.distance_to_crossing_km:g} km)"
                + (
                    " — WITHIN the 90 min warning horizon"
                    if c.crosses_within_horizon
                    else " — beyond the 90 min horizon"
                )
            )
            nums |= {c.minutes_to_crossing, c.distance_to_crossing_km, 90.0}
            nums |= {geo.crossing_assumed_kt or 0.0}
        if geo.route_note:
            b.route.append(geo.route_note)
        if geo.route:
            lines, route_nums, degraded = _route_brief(geo.route, compact=plan.intent == Intent.PFZ)
            b.route += lines
            b.degradation += degraded
            nums |= route_nums
    if analytics:
        if analytics.latest:
            b.analytics.append(_fmt_obs(analytics.latest, "chlorophyll-a"))
            b.analytics.append(
                f"{analytics.baseline_days}-day baseline mean {analytics.baseline_mean:g} mg/m3 (sd {analytics.baseline_sd:g}); latest is {analytics.z_score:g} standard deviations from it; 7-day trend {analytics.trend}"
            )
            b.analytics.append(f"interpretation: {analytics.interpretation}")
            nums |= {
                analytics.baseline_days,
                analytics.baseline_mean,
                analytics.baseline_sd,
                analytics.z_score,
                7.0,
            }
        b.gaps += analytics.missing
    for m in ledger.missing:
        line = f"{m.variable}: {m.reason}"
        if line not in b.gaps and not any(m.variable in g for g in b.gaps):
            b.gaps.append(line)
    b.gaps = _merge_forecast_gaps(b.gaps)
    b.degradation += sorted(
        {f"{s}: {p}" for s, p in ledger.sources().items() if p in ("stale_cache", "snapshot")}
        - set(b.degradation)
    )
    # Every observation line in the brief prints its grid distance ("grid 1.8 km away"), which
    # is part of the ledger record but not its value — without this the deterministic template
    # failed its own verification whenever it quoted a chlorophyll line.
    nums |= {o.distance_km for o in ledger.observations}
    # …and its age ("fetched 14 min ago"), rounded exactly as _fmt_obs prints it.
    now = datetime.now(UTC)
    for o in ledger.observations:
        secs = o.age(now).total_seconds()
        nums |= {round(secs / 60), round(secs / 3600)}
    # The distance in "30 km out to sea" is geometry (geo/offshore.py), like a PFZ distance.
    for line in (b.places, b.offshore):
        nums |= {float(m) for m in re.findall(r"(\d+(?:\.\d+)?) km out to sea", line or "")}
    allowed = {float(x) for x in nums if x is not None}
    # The scanner reads "-0.62" as 0.62 (a leading hyphen is too often a dash or a range), so a
    # negative ledger value must also be accepted by its magnitude.
    b.allowed_numbers = allowed | {abs(x) for x in allowed if x < 0}
    return b


# -- template answer (no model needed) ---------------------------------------------------------


# Hazard-check lines that say nothing was found (tools/hazards.py wording).
ALL_CLEAR = (
    "no active tropical cyclone",
    "outside the forecast cone and wind field",
    "has already passed this area",
    "no official lightning or thunderstorm warning",
    "official warnings are issued only a few hours ahead",
    "INCOIS has no high wave",
    "none can cover this window yet",
)

# Ledger gap variables → the words a person would use.
GAP_LABELS = {
    "forecast": "wave, wind and weather forecast",
    "lightning_strikes": "lightning strike locations",
    "lightning_warnings": "official lightning warnings",
    "airport_thunder": "thunder reports from airports",
    "sea_warnings": "official sea warnings from INCOIS",
    "cyclone": "cyclone check",
    "pfz_distance_km": "fishing zones near this harbour",
    "offshore_conditions": "conditions further out at sea",
    "near_shore_conditions": "conditions near the shore",
    "fishing_ban": "fishing-ban dates",
}


# One failed forecast used to be listed as twenty missing variables.
_FORECAST_GAPS = {
    *WAVE_VARS,
    *WIND_VARS,
    *VIS_VARS,
    *SEA_VARS,
    "wave_height",
    "wind",
    "steepness",
    "offshore_conditions",
    "near_shore_conditions",
}


def _merge_forecast_gaps(gaps: list[str]) -> list[str]:
    """When both waves and wind are missing, name the forecast once instead of every part."""
    names = {g.split(":")[0]: g for g in gaps}
    if not {"significant_wave_height", "wind_speed"} <= names.keys():
        return gaps
    drop = _FORECAST_GAPS | ({"lightning"} if "lightning_warnings" in names else set())
    why = names["significant_wave_height"].partition(":")[2].strip()
    return [f"forecast: {why}"] + [g for g in gaps if g.split(":")[0] not in drop]


def gap_label(gap: str) -> str:
    var = gap.split(":")[0]
    return GAP_LABELS.get(var, var.replace("_", " "))


def template_language(b: Brief) -> str:
    return b.language if b.language in LOCALIZED else "en"


def template_answer(b: Brief) -> str:
    """Deterministic answer, valid by construction — in Tamil, Hindi or Malayalam when the
    asker used one (agents/localize.py), else English. The floor when no LLM is available,
    and the fallback when the verifier rejects the model's draft twice."""
    if b.intent == Intent.BAN:
        return "\n".join(b.ban_local)
    localized = localized_template(b)
    if localized is not None:
        return localized
    lines: list[str] = []
    if b.intent == Intent.OFF_TOPIC:
        return "I can only help with sea conditions, fishing zones and maritime boundaries along the Indian coast. Ask me, for example: 'Is it safe to go out from Kochi tomorrow morning?'"
    if b.intent == Intent.GENERAL_KNOWLEDGE:
        return (
            (b.knowledge_answer or "")
            + "\n\nThis is general guidance, not today's forecast. Ask me about a specific harbour and day for live conditions."
        )
    if b.verdict:
        lines.append(
            f"{b.verdict} — {b.vessel} craft off {b.location}, {b.window}."
            + (
                " (Insufficient data for a full assessment.)"
                if b.verdict_status == "insufficient_data"
                else ""
            )
        )
        if b.places:
            lines.append(f"• {b.places}")
        for r in b.reasons:
            lines.append(f"• {r}")
    elif b.window:
        lines.append(f"Conditions off {b.location}, {b.window}:")
    lines += b.ban_local
    if b.outlook:
        lines.append(f"• {b.outlook}")
    hazards = [f"• {h}" for h in b.hazards]
    if b.about_storms:
        lines += hazards
    if b.offshore:
        lines += [f"• {b.offshore}", "Near the shore:"]
    for c in b.conditions:
        lines.append(f"• {c.split(' [')[0]}")
    if not b.about_storms:
        lines += hazards
    if b.pfz:
        lines.append(
            f"Fishing zones (INCOIS PFZ advisory {b.pfz_date or ''}):"
            if b.pfz_date
            else "Fishing zones:"
        )
        lines += [f"• {p}" for p in b.pfz]
    lines += [f"• {x}" for x in b.boundary]
    if b.route:
        lines.append("Route:")
        lines += [f"• {x}" for x in b.route]
    lines += [f"• {x}" for x in b.analytics]
    if b.degradation:
        lines.append("Data note: " + "; ".join(b.degradation) + ".")
    if b.gaps:
        lines.append(
            "Not available: " + "; ".join(dict.fromkeys(gap_label(g) for g in b.gaps)) + "."
        )
    return "\n".join(lines)


# -- model draft -------------------------------------------------------------------------------------

SYNTHESIS_SYSTEM = """You write the reply of a marine safety assistant for small-craft fishermen on the Indian coast. You will receive a BRIEF containing a verdict computed by a deterministic safety engine and the evidence behind it.

Absolute rules:
1. If the BRIEF has a VERDICT line, that verdict (GO / CAUTION / DO NOT SAIL) is final: begin the reply with the exact words given after "begin the reply with", and never soften it, hedge it, or add your own judgement about safety. Unless the verdict is GO, never say that any place, time or condition is safe, and when it is DO NOT SAIL never say they can or may go. If the BRIEF has NO VERDICT line, no safety assessment was made: do not write GO, CAUTION, DO NOT SAIL, safe, or unsafe anywhere in the reply — report the facts only.
2. Use ONLY numbers that appear in the BRIEF. Do not compute, convert, round differently, or estimate any number. If a value is not in the BRIEF, do not mention one.
3. If the BRIEF has a "degradation" section, one sentence of your reply MUST say that some data is old or from a stored copy, naming only the data the degradation section actually lists. Say it in everyday words. If it lists "data gaps", say in one short sentence what could not be checked, naming only the items listed there. If the BRIEF has NO "data gaps" section, never write that anything could not be checked, and never list what the BRIEF does not mention — a question about fishing zones is not asked about waves or wind, and their absence is not a gap.
4. Write in {language}. Simple spoken register, as to a working fisherman, not a scientist. Short sentences. No markdown headers, no bullet symbols, at most 6 sentences unless the BRIEF has many findings.
5. Give the practical bearing and distance for fishing zones as a fisherman would use them (compass point and km).
6. Do not add safety tips, disclaimers or advice beyond what the BRIEF supports.
7. Do not mention the evidence ids like obs_0012, the source names, or the word BRIEF.
8. Keep each number with the unit the BRIEF gives it, translated correctly: kt = knots (a SPEED — wind, gusts, boat speed; never seconds), s = seconds (wave period), m = metres, km = kilometres, mg/m3 = milligrams per cubic metre. Knots in Tamil is நாட், in Hindi नॉट, in Malayalam നോട്ട്.
9. If the BRIEF has "hazard checks", say in one or two short sentences what the cyclone check and the lightning check found, exactly as stated there (a storm's name, the office that issued a lightning warning and the airport that reported thunder may be mentioned). If there is a "sea warning check", say what INCOIS has issued, for what (high waves, swell surge, ocean current) and until when, and keep its level word in English in brackets, (WATCH), (ALERT) or (WARNING): a watch is not a warning. If a line says no warning can cover this window yet, say it is too early to know, never that there is none. These lines report checks; they are not a safety judgement of their own.
10. If the BRIEF has a "places" line, two places were checked: say in one short sentence which one decides the verdict and how the other differs. The verdict is for the whole trip: never present the milder place as permission to go. "out at sea" gives the conditions at the far place, "conditions near the shore" those at the near one; do not mix them up.
11. If the BRIEF has a route: give the legs as compass direction and km, the time, how far inside the maritime boundary it stays, and what the straight line would have meant. End with one short sentence that this is advice, not a navigation chart.
12. If the BRIEF has an "outlook" line, say it in one short sentence.
13. If the boundary line says a speed was assumed, say so: the fisherman did not give one."""


# The model repeats what it is given: "some data is old, naming open_meteo/weather" (2027-01-01).
DATA_NAMES = {
    "open_meteo/marine": "waves and currents",
    "open_meteo/weather": "wind and weather",
    "noaa_coastwatch/viirs_chl": "plankton (chlorophyll)",
    "incois/pfz": "the fishing-zone advisory",
    "incois/sea_warnings": "INCOIS sea warnings",
    "gdacs": "cyclone information",
    "ndma/sachet": "lightning warnings",
    "aviationweather/metar": "thunder reports from airports",
}


def _plainly(degraded: str) -> str:
    """ "open_meteo/weather: snapshot" → "wind and weather: from a stored copy"."""
    source, _, how = degraded.partition(": ")
    name = next((n for k, n in DATA_NAMES.items() if source.startswith(k)), source)
    return f"{name}: " + {"snapshot": "from a stored copy", "stale_cache": "old"}.get(how, how)


def brief_text(b: Brief) -> str:
    parts = [f"intent: {b.intent}", f"location: {b.location}"]
    if b.window:
        # "17:00–21:00" came back as "between 17:00 and 17:00".
        parts.append(f"window: {b.window.replace('–', ' to ')} ({b.day})")
    if b.verdict:
        parts.append(f"VERDICT: {b.verdict} (status {b.verdict_status}) for a {b.vessel} craft")
        parts.append(f"begin the reply with: {verdict_phrase(b.language, b.verdict)}")
        parts.append(
            "reasons:\n"
            + ("\n".join(f"- {r}" for r in b.reasons) or "- none; all parameters within limits")
        )
    elif b.intent not in (Intent.GENERAL_KNOWLEDGE, Intent.OFF_TOPIC):
        # Said outright: with only the VERDICT line left out, the smaller model made one up in
        # 3 of 5 first drafts (2026-12-26).
        parts.append("NO VERDICT: no safety assessment was made; begin with the facts themselves")
    if b.ban:
        parts.append("fishing ban:\n" + "\n".join(f"- {x}" for x in b.ban))
    if b.outlook:
        parts.append(f"outlook: {b.outlook}")
    if b.places:
        parts.append(f"places: {b.places}")
    if b.offshore:
        parts.append(f"out at sea (worst in window): {b.offshore}")
    if b.conditions:
        near = "conditions near the shore" if b.offshore else "conditions"
        parts.append(f"{near} (worst in window):\n" + "\n".join(f"- {c}" for c in b.conditions))
    if b.hazards:
        # In the asker's language where we have the sentence. Given the English one, the model
        # wrote "INCOIS has issued a (WATCH)" without saying of what, and "there is no lightning
        # warning" where it is too early for one (Hindi, Tamil, Malayalam, 2027-01-02).
        own = Localizer(b.language).hazard if b.language in LOCALIZED else str
        parts.append("hazard checks:\n" + "\n".join(f"- {own(h)}" for h in b.hazards))
    if b.pfz:
        parts.append("fishing zones:\n" + "\n".join(f"- {p}" for p in b.pfz))
    if b.boundary:
        parts.append("boundary:\n" + "\n".join(f"- {x}" for x in b.boundary))
    if b.route:
        parts.append("route:\n" + "\n".join(f"- {x}" for x in b.route))
    if b.analytics:
        parts.append("analytics:\n" + "\n".join(f"- {x}" for x in b.analytics))
    if b.degradation:
        parts.append("degradation:\n" + "\n".join(f"- {_plainly(d)}" for d in b.degradation))
    if b.gaps:
        # Plain words, not variable names: the model copies whatever it is given.
        parts.append(
            "data gaps:\n"
            + "\n".join(f"- {gap_label(g)}: {g.partition(':')[2].strip()}" for g in b.gaps)
        )
    if b.knowledge_answer:
        parts.append(f"knowledge answer to convey: {b.knowledge_answer}")
    return "\n".join(parts)


FOLLOW_UP = """

This reply continues a conversation. Before, they asked: "{before}"
Now they say: "{now}"
Answer what they say now, first and directly, from the BRIEF, in two to five short sentences. They have read the earlier reply and every measurement is on their screen, so leave out the measurements, fishing zones and boundaries that do not matter for this question, even where a rule above asks for them. If the place or the day is new, give the waves and the wind at the worse of the two places, and any fishing ban.
Never leave out: the VERDICT if there is one, and what causes it; an official warning; that some data is old or stored; a check that could not be made.
If they ask why, give the reasons in the BRIEF. Name the place and the day once, so that it is clear what the reply is about. Never confirm a number from their message unless it is in the BRIEF, and do not say what the earlier reply was: you do not have it."""


# Sent only when it applies: as a rule with an "if" it made the model write "regarding your
# question about storms" to people who had not asked about any (seen 2026-12-27).
STORMS_FIRST = """

They asked about storms and warnings: say what the hazard checks found before anything else."""


BAN_FIRST = """

The BRIEF has "fishing ban" lines. This is the law, not the safety check: it does not change the verdict and the verdict does not lift it. Right after the verdict and its cause (or first, if there is no verdict), {how} Then add at most one short sentence: where, for which boats and until when, as those lines say. The full text is on their screen. Never say that anyone is exempt unless a line says it."""
# Told in its own words, the model dropped "part of" from "banned in part of the sea off Odisha"
# (seen in Hindi, 2026-12-27). So the first sentence is ours, and verify() looks for it.
BAN_COPY = 'copy this sentence exactly, changing nothing: "{line}"'
BAN_TRANSLATE = (
    'say this faithfully in the language of the reply, keeping "part of", "usual dates" and '
    '"that I know of" if they are there: "{line}"'
)


async def draft(llm: LLM, b: Brief, *, correction: str | None = None) -> AsyncIterator[str]:
    system = SYNTHESIS_SYSTEM.format(language=LANG_NAMES.get(b.language, b.language))
    user = "BRIEF:\n" + brief_text(b)
    if b.about_storms:
        user += STORMS_FIRST
    if b.ban:
        how = BAN_COPY if b.language in BAN_LANGS else BAN_TRANSLATE
        user += BAN_FIRST.format(how=how.format(line=b.ban_local[0]))
    if b.follows and b.question and b.intent != Intent.GENERAL_KNOWLEDGE:
        user += FOLLOW_UP.format(before=b.follows, now=b.question)
    if correction:
        user += f"\n\nYour previous draft was rejected: {correction}\nWrite it again following the rules."
    async for chunk in llm.stream(system, user, max_tokens=700):
        yield chunk


# -- verifier ----------------------------------------------------------------------------------------

_DIGIT_MAP = {
    ord(c): str(i)
    for digits in (
        "०१२३४५६७८९",
        "௦௧௨௓௔௕௖ௗ௘௙",
        "൦൧൨൩൪൫൬൭൮൯",
        "౦౧౨౩౪౫౬౭౮౯",
        "೦೧೨೩೪೫೬೭೮೯",
        "૦૧૨૩૪૫૬૭૮૯",
        "০১২৩৪৫৬৭৮৯",
        "୦୧୨୩୪୫୬୭୮୯",
    )
    for i, c in enumerate(digits)
}
_NUM = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)(?![\w.]*\d)")
_UNIT_AFTER = re.compile(
    r"^\s*(?:m\b|km\b|kt\b|knots?\b|metres?\b|meters?\b|°|deg|nm\b|mg|h\b|hours?\b|min)",
    re.IGNORECASE,
)
# The units a wrong number would be dangerous in, as English, Tamil, Hindi and Malayalam write
# them. The exclusions are words that begin the same way: fish, days, country boat, mile.
_UNITS = {
    "km": re.compile(
        r"^\s*-?(?:kms?\b|kilomet|கி\.?\s?மீ|கிலோ\s?மீ|कि\.?\s?मी|किलो\s?मी|കി\.?\s?മീ|കിലോ\s?മീ)",
        re.IGNORECASE,
    ),
    "m": re.compile(r"^\s*-?(?:m\b(?!/)|met(?:re|er)s?\b|மீ(?!ன)|मी(?!ल)|മീ(?!ൻ|ന))", re.IGNORECASE),
    "kt": re.compile(r"^\s*-?(?:kts?\b|knots?\b|நாட்(?!க|ட)|नॉट|നോട്ട്)", re.IGNORECASE),
    "s": re.compile(r"^\s*-?(?:s\b|sec|வினாடி|விநாடி|सेकंड|सेकेंड|സെക്കൻഡ്)", re.IGNORECASE),
}


def _unit_after(text: str, end: int) -> str | None:
    tail = text[end : end + 20]
    return next((u for u, rx in _UNITS.items() if rx.match(tail)), None)


def _by_unit(text: str) -> dict[str, set[float]]:
    out: dict[str, set[float]] = {}
    for m in _NUM.finditer(text):
        u = _unit_after(text, m.end())
        if u:
            out.setdefault(u, set()).add(float(m.group(1).replace(",", ".")))
    return out


# Prose that contradicts the engine. Each pattern is looked for clause by clause, and a clause that
# also holds a word for "not" is left alone: "it is not safe to go" agrees with DO NOT SAIL.
# (No \b beside Indian letters: Python counts a vowel sign as the end of a word.)
_SAFE = re.compile(
    r"\b(?:is|are|be|it's|looks?|seems?|remains?|stays?|feels?|completely|perfectly|quite)"
    r"\s+(?:\w+\s+)?safe\b"
    r"|\bsafe\s+(?:to|for|enough|conditions?|trip|sailing|weather)\b|\bsafely\b"
    r"|பாதுகாப்பா[னக]|(?<!अ)सुरक्षित|സുരക്ഷിതമാ[ണയ]",
    re.IGNORECASE,
)
_MAY_GO = re.compile(
    r"\byou\s+(?:can|may|could)\s+(?:\w+\s+)?(?:go|sail|leave|fish|head|set out|venture)\b"
    r"|\bgo ahead\b|\b(?:fine|okay|ok|good|alright)\s+to\s+(?:go|sail|leave|fish|head)\b"
    r"|(?:போக|செல்ல|புறப்பட)லாம்|(?:जा|निकल)\s+सकत[ेा]|(?:പോക|പുറപ്പെട)ാം",
    re.IGNORECASE,
)
_NOT = re.compile(
    r"\b(?:not|never|no|cannot|nor|neither|unsafe|until|unless)\b|n['’]t\b"
    r"|வேண்டாம்|கூடாது|இல்லை|அல்ல|முடியாது|नहीं|(?<!\S)(?:मत|न)(?!\S)|जब तक|അല്ല|ഇല്ല|രുത്|മല്ല",
    re.IGNORECASE,
)
_CLAUSE = re.compile(
    r"[.!?।;:,\n]|\s[—–-]\s|\b(?:but|although|though|while)\b|ஆனால்|लेकिन|(?<!\S)पर(?!\S)|പക്ഷേ"
)
_LABEL = re.compile(r"\bDO NOT SAIL\b|\bCAUTION\b|(?<!NOT )(?<!NO-)(?<!NO )\bGO\b")
_VERDICT_WORDS = re.compile(r"\b(GO|CAUTION|DO NOT SAIL|NO[- ]GO)\b|(?i:\b(un)?safe\b)")


def _contradicts(text: str, b: Brief) -> str | None:
    """Prose that says something else than the engine's verdict, or hides it. The badge on the
    screen always shows the engine's own; but a reply is read aloud, copied and forwarded."""
    phrases = {v: verdict_phrase(b.language, v) for v in ("GO", "CAUTION", "DO NOT SAIL")}
    marked = text
    for v, phrase in phrases.items():
        if phrase != v:
            marked = marked.replace(f"{phrase} ({v})", v).replace(phrase, v)
    if b.language == "en":
        marked = re.sub(r"\bdo not sail\b", "DO NOT SAIL", marked, flags=re.IGNORECASE)
        marked = re.sub(r"\bcaution\b", "CAUTION", marked, flags=re.IGNORECASE)
    first = _LABEL.search(marked)
    if b.verdict and first and first.group(0) != b.verdict:
        return f"the verdict is {b.verdict} but the draft begins with {first.group(0)}"
    if b.verdict in ("CAUTION", "DO NOT SAIL") and (first is None or first.start() > 160):
        return f"the reply must begin with the verdict: {phrases[b.verdict]}"
    if b.verdict == "GO":
        return None
    prose = _LABEL.sub(" ", marked)
    for clause in _CLAUSE.split(prose):
        hit = _SAFE.search(clause) or (b.verdict == "DO NOT SAIL" and _MAY_GO.search(clause))
        if hit and not _NOT.search(clause):
            said = f"the draft says '{hit.group(0).strip()}'"
            if b.verdict is None:
                return f"no safety verdict was computed but {said}"
            return f"the verdict is {b.verdict} but {said}"
    return None


def _foreign_script(text: str, language: str) -> str | None:
    """The script that has crept into a reply meant for `language`, if any. Letters only: the
    danda (।) and the digits are shared between Indian scripts. Latin letters are always fine."""
    own = "hi" if language == "mr" else language  # Marathi is written in Devanagari too
    counts = {
        lang: sum(lo <= ord(ch) <= hi and ch.isalpha() for ch in text)
        for lang, (lo, hi) in SCRIPTS.items()
        if lang != own
    }
    counts = {LANG_NAMES[lang]: n for lang, n in counts.items()}
    # Seen 2026-12-26: a Russian word in the middle of a Tamil reply.
    counts["a foreign"] = sum(
        ch.isalpha()
        and ord(ch) > 0x24F  # beyond the Latin letters
        and not any(lo <= ord(ch) <= hi for lo, hi in SCRIPTS.values())
        for ch in text
    )
    worst = max(counts, key=counts.get)
    return worst if counts[worst] > 2 else None


class Verification(BaseModel):
    ok: bool
    numbers_found: list[float] = Field(default_factory=list)
    unsupported: list[str] = Field(default_factory=list)
    contradiction: str | None = None


def _close(x: float, allowed: set[float]) -> bool:
    for a in allowed:
        if (
            x == a
            or abs(x - a) <= 0.011
            or (a != 0 and abs(x - round(a)) < 1e-9)
            or (a != 0 and abs(x - round(a, 1)) < 1e-9)
        ):
            return True
    return False


_DATE_TIME = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"  # 2026-09-15
    r"|\b\d{1,2}:\d{2}\b"  # 05:00
    r"|\b\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\b"  # 17 Sep
    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\s+\d{1,2}\b"  # Sep 17
    r"|\b(?:19|20)\d{2}\b",  # a bare year
    re.IGNORECASE,
)


# "between 17:00 and 17:00": both are in the brief, but it is not the window.
_SAME_HOUR_TWICE = re.compile(r"\b(\d{1,2}:\d{2})\s*(?:-|–|—|to|and|till|until|से|முதல்|മുതൽ)\s*\1\b")


def verify(text: str, b: Brief) -> Verification:
    """Every number in the draft must be in the brief, and one written with a unit must be there
    in that unit: "waves 4.7 m" is not supported by a wind of 4.7 kt. Dates and clock times are
    not measurements and are removed before scanning."""
    t = _DATE_TIME.sub(" ", text.translate(_DIGIT_MAP))
    # An explanation ("what does a 2 metre swell mean?") quotes no measurements.
    measured = {} if b.intent == Intent.GENERAL_KNOWLEDGE else _by_unit(brief_text(b))
    found: list[float] = []
    bad: list[str] = []
    for m in _NUM.finditer(t):
        raw = m.group(1).replace(",", ".")
        try:
            x = float(raw)
        except ValueError:
            continue
        found.append(x)
        unit = _unit_after(t, m.end())
        if unit in measured and not _close(x, measured[unit]):
            bad.append(f"{m.group(0)} {unit}")
            continue
        if _close(x, b.allowed_numbers):
            continue
        # bare small integers not followed by a unit (e.g. "3 things") are tolerated
        if x.is_integer() and 0 <= x <= 3 and not _UNIT_AFTER.match(t[m.end() : m.end() + 8]):
            continue
        bad.append(m.group(0))
    contradiction = None
    if m := _SAME_HOUR_TWICE.search(text.translate(_DIGIT_MAP)):
        bad.append(m.group(0))
    if b.intent not in (Intent.GENERAL_KNOWLEDGE, Intent.OFF_TOPIC):
        contradiction = _contradicts(text, b)
        # No engine verdict exists, so the prose may not supply one (rule 1).
        if b.verdict is None and (m := _VERDICT_WORDS.search(t)):
            contradiction = f"no safety verdict was computed but the draft says '{m.group(0)}'"
    # "GO" read aloud without it would send someone out to break the law. A follow-up may leave
    # it out: it was said before, and it stays on the screen.
    if b.ban_local and b.language in BAN_LANGS and not b.follows and b.ban_local[0] not in text:
        contradiction = (
            contradiction or f'it must contain this sentence exactly: "{b.ban_local[0]}"'
        )
    script = _foreign_script(text, b.language)
    if script:
        # Seen 2026-12-25: the smaller fallback model answered a Tamil question in Malayalam.
        contradiction = (
            f"the reply must be written only in {LANG_NAMES.get(b.language, b.language)}, "
            f"but it contains {script} script"
        )
    return Verification(
        ok=not bad and contradiction is None,
        numbers_found=found,
        unsupported=bad,
        contradiction=contradiction,
    )


# Sentinel passed to on_chunk when a draft was rejected and a fresh one begins.
RESET = "\x00RESET\x00"


class Answer(BaseModel):
    text: str
    language: str
    verdict: str | None
    source: str  # "llm" | "llm_retry" | "template" | "template_fallback"
    verification: Verification
    brief: Brief
    elapsed_ms: int = 0

    @property
    def degradation(self) -> list[str]:
        """For the UI banner: shown from the ledger, never dependent on the prose."""
        return self.brief.degradation

    @property
    def gaps(self) -> list[str]:
        return self.brief.gaps


async def synthesize(llm: LLM | None, b: Brief, *, on_chunk=None) -> Answer:
    """Draft with the model (streaming chunks to `on_chunk`), verify, retry once, else template."""
    t0 = datetime.now(UTC)
    if b.intent == Intent.CLARIFY:
        raise ValueError("clarify plans are answered by the graph, not synthesised")
    # The law is quoted, not retold: fixed sentences wherever we have them.
    if llm is None or (b.intent == Intent.BAN and b.language in BAN_LANGS):
        text = template_answer(b)
        return Answer(
            text=text,
            language=template_language(b),
            verdict=b.verdict,
            source="template",
            verification=verify(text, b),
            brief=b,
        )
    asked = (b.question, b.follows) if b.follows else ()
    key = (
        "write",
        b.language,
        reuse.facts(brief_text(b)),
        b.about_storms,
        *b.ban_local[:1],
        *asked,
    )
    same = getattr(llm, "reuse", False)
    if same and (text := reuse.find(key)) and (v := verify(text, b)).ok:
        if on_chunk:
            await on_chunk(text)
        return Answer(
            text=text,
            language=b.language,
            verdict=b.verdict,
            source="llm",
            verification=v,
            brief=b,
        )
    correction = None
    for attempt in ("llm", "llm_retry"):
        try:
            chunks: list[str] = []
            if attempt == "llm_retry" and on_chunk:
                await on_chunk(RESET)  # the rejected draft must vanish from the screen
            async for ch in draft(llm, b, correction=correction):
                chunks.append(ch)
                if on_chunk:
                    await on_chunk(ch)
            text = "".join(chunks).strip()
        except LLMUnavailable:
            break
        v = verify(text, b)
        if v.ok and text:
            if same:
                reuse.keep(key, text)
            return Answer(
                text=text,
                language=b.language,
                verdict=b.verdict,
                source=attempt,
                verification=v,
                brief=b,
                elapsed_ms=int((datetime.now(UTC) - t0).total_seconds() * 1000),
            )
        correction = (
            f"it contained numbers not in the BRIEF: {', '.join(v.unsupported)}"
            if v.unsupported
            else ""
        ) + (f"; {v.contradiction}" if v.contradiction else "")
    text = template_answer(b)
    return Answer(
        text=text,
        language=template_language(b),
        verdict=b.verdict,
        source="template_fallback",
        verification=verify(text, b),
        brief=b,
        elapsed_ms=int((datetime.now(UTC) - t0).total_seconds() * 1000),
    )
