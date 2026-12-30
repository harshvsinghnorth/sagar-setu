"""When is fishing banned by law, where, and for which boats?

India stops most sea fishing for about two months a year so that the fish can breed. Two
governments decide it: the Centre for the sea beyond the territorial waters (12 nautical miles),
each state for its own waters inside them. Odisha adds a turtle season. This module is only the
table and the calendar: plain data, no network, no model, and nothing here is a safety check.

Each rule names where it was read. The Centre's order is made for one year at a time, so for a
year whose order we have not read, the usual dates are given and `confirmed` is False.

READ THE NEW ORDERS EVERY MARCH: add the year to `published`, correct the dates if they differ
(they did in 2020: 47 days instead of 61), and move `CHECKED`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from typing import Literal

from marine.geo.geodesy import haversine_km
from marine.geo.warning_areas import areas_at

CHECKED = date(2026, 12, 27)
# OUR OWN CHOICE: how long before its first day a ban is worth telling about, unasked.
SOON = timedelta(days=14)

Coast = Literal["east", "west"]
MonthDay = tuple[int, int]


class Where(StrEnum):
    FAR = "far"  # beyond 12 nautical miles: the Centre
    NEAR = "near"  # inside them: the state
    TURTLES = "turtles"  # Odisha, around three river mouths


class Who(StrEnum):
    """Who may not fish."""

    ENGINE = "engine"  # every boat with an engine
    ENGINE_10HP = "engine_10hp"  # engines above 10 HP
    TRAWL = "trawl"  # trawling only
    MECHANISED = "mechanised"  # mechanised boats and trawlers; country boats may
    NOT_TRADITIONAL = "not_traditional"  # all but catamaran, country craft, canoe, dinghy
    ALL = "all"  # every fishing boat
    ASK = "ask"  # we found no order that says


@dataclass(frozen=True)
class Rule:
    where: Where
    who: Who
    start: MonthDay
    end: MonthDay
    source: str
    published: frozenset[int] = frozenset()  # years (of the first day) whose order was read
    by_year: dict[int, tuple[MonthDay, MonthDay]] = field(default_factory=dict)  # other dates


@dataclass(frozen=True)
class Ban:
    """One rule in one year."""

    where: Where
    who: Who
    start: date
    end: date
    confirmed: bool
    source: str
    state: str | None = None  # as INCOIS writes it: "TAMIL NADU"
    coast: Coast | None = None

    def in_force(self, on: date) -> bool:
        return self.start <= on <= self.end

    def soon(self, on: date) -> bool:
        return on < self.start <= on + SOON


EAST: tuple[MonthDay, MonthDay] = ((4, 15), (6, 14))
WEST: tuple[MonthDay, MonthDay] = ((6, 1), (7, 31))

# Department of Fisheries, Government of India, order J-2103035/1/2026-Fy (E-27594) of 16 March
# 2026: all fishing vessels, "in the Indian Exclusive Economic Zone (EEZ) beyond territorial
# waters"; "traditional non-motorized units shall be exempted".
# https://fsi.gov.in/sites/default/files/ministry-notifications-Document/FishingBan.pdf
_CENTRE = "dof/order-2026-03-16"
CENTRE: dict[Coast, Rule] = {
    "east": Rule(Where.FAR, Who.ENGINE, *EAST, _CENTRE, frozenset({2026})),
    "west": Rule(Where.FAR, Who.ENGINE, *WEST, _CENTRE, frozenset({2026})),
}

_Y26 = frozenset({2026})
# Inside 12 nautical miles. Puducherry's is the gazette itself; the others are press reports of
# the state orders, listed in docs/data-sources.md. Where none said who is covered: ASK.
STATES: dict[tuple[str, Coast], Rule] = {
    # Gazette No. 81, 10 April 2026.
    ("PUDUCHERRY", "east"): Rule(
        Where.NEAR, Who.NOT_TRADITIONAL, *EAST, "puducherry/gazette-2026-81", _Y26
    ),
    ("PUDUCHERRY", "west"): Rule(
        Where.NEAR, Who.NOT_TRADITIONAL, *WEST, "puducherry/gazette-2026-81", _Y26
    ),
    ("TAMIL NADU", "east"): Rule(Where.NEAR, Who.MECHANISED, *EAST, "press/tamil-nadu-2026", _Y26),
    ("TAMIL NADU", "west"): Rule(Where.NEAR, Who.MECHANISED, *WEST, "press/tamil-nadu-2026"),
    ("ANDHRA PRADESH", "east"): Rule(Where.NEAR, Who.ENGINE, *EAST, "press/andhra-2026", _Y26),
    ("ODISHA", "east"): Rule(Where.NEAR, Who.ALL, *EAST, "press/odisha-2026", _Y26),
    # One report says small boats are covered here too; nothing official was found.
    ("WEST BENGAL", "east"): Rule(Where.NEAR, Who.ASK, *EAST, _CENTRE),
    ("ANDAMAN AND NICOBAR", "east"): Rule(Where.NEAR, Who.ASK, *EAST, _CENTRE),
    # Bottom trawling only, from the midnight that ends 9 June.
    ("KERALA", "west"): Rule(Where.NEAR, Who.TRAWL, (6, 10), (7, 31), "press/kerala-2026", _Y26),
    ("KARNATAKA", "west"): Rule(Where.NEAR, Who.ENGINE_10HP, *WEST, "press/karnataka-2026", _Y26),
    # Mechanical propulsion, trawls and purse seines. The 2025 order let gill-netters with up to
    # 10 HP fish; whether 2026 does was not found.
    ("GOA", "west"): Rule(Where.NEAR, Who.ENGINE, *WEST, "press/goa-2026", _Y26),
    # Extended on 29 June 2026, for that year only as far as the reports say.
    ("MAHARASHTRA", "west"): Rule(
        Where.NEAR,
        Who.ENGINE,
        *WEST,
        "press/maharashtra-2026",
        _Y26,
        {2026: ((6, 1), (8, 15))},
    ),
    # Gujarat Fisheries (Amendment) Rules 2020, as changed on 31 July 2024: "any type of fishing".
    ("GUJARAT", "west"): Rule(Where.NEAR, Who.ALL, (6, 1), (8, 15), "press/gujarat-2024"),
    ("DAMAN AND DIU", "west"): Rule(Where.NEAR, Who.ASK, *WEST, _CENTRE),
    ("LAKSHADWEEP", "west"): Rule(Where.NEAR, Who.ASK, *WEST, _CENTRE),
}

# Within 20 km of the coast around the mouths of the Dhamra, Devi and Rushikulya; in force when
# this was written. The exact stretches are not in any report found, so it is told for all Odisha.
TURTLES = Rule(Where.TURTLES, Who.ALL, (11, 1), (5, 31), "press/odisha-turtles-2026", _Y26)

# INCOIS files Karaikal under Tamil Nadu and has no area for Mahe. Both follow Puducherry's order.
_PUDUCHERRY_DISTRICTS = {"KARAIKAL"}
_MAHE = (11.70, 75.53)
_MAHE_KM = 4.0
# Tamil Nadu has both coasts; they meet at Kanniyakumari, 77.55° E.
_CAPE_LON = 77.545
_WEST_STATES = {s for s, coast in STATES if coast == "west"} - {"TAMIL NADU", "PUDUCHERRY"}


def coast_at(lat: float, lon: float) -> tuple[str, Coast] | None:
    """The state whose law holds at a harbour, and which coast it is on. None: not known."""
    if haversine_km(lat, lon, *_MAHE) <= _MAHE_KM:
        return "PUDUCHERRY", "west"
    areas = areas_at(lat, lon)
    if not areas:
        return None
    state = "PUDUCHERRY" if areas[0].name in _PUDUCHERRY_DISTRICTS else areas[0].state
    west = state in _WEST_STATES or (state == "TAMIL NADU" and lon < _CAPE_LON)
    return state, "west" if west else "east"


def _in_year(rule: Rule, year: int, state: str | None, coast: Coast) -> Ban:
    start, end = rule.by_year.get(year, (rule.start, rule.end))
    return Ban(
        where=rule.where,
        who=rule.who,
        start=date(year, *start),
        end=date(year + (end < start), *end),  # the turtle season runs into the next year
        confirmed=year in rule.published,
        source=rule.source,
        state=state,
        coast=coast,
    )


def _current_or_next(rule: Rule, on: date, state: str | None, coast: Coast) -> Ban:
    years = (on.year - 1, on.year, on.year + 1)
    return next(b for y in years if (b := _in_year(rule, y, state, coast)).end >= on)


def bans_for(state: str, coast: Coast, on: date) -> list[Ban]:
    """Every ban for boats from this state: the one in force on that day, or the next."""
    rules = [CENTRE[coast]]
    if own := STATES.get((state, coast)):
        rules.append(own)
    if state == "ODISHA":
        rules.append(TURTLES)
    found = [_current_or_next(r, on, state, coast) for r in rules]
    return sorted(found, key=lambda b: (b.start > on, b.start))


def national(on: date) -> list[Ban]:
    """The Centre's ban on both coasts, for a question that names no place."""
    return [_current_or_next(CENTRE[c], on, None, c) for c in ("east", "west")]
