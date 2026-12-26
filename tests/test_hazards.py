"""Cyclone (GDACS) and official lightning-warning (NDMA SACHET) checks, on real responses saved
on 2026-11-04 (tests/fixtures, trimmed but unchanged in structure). No network.

Murasu-26 was a 157 km/h storm that came ashore on the Andhra coast on 3 November 2026; the
SACHET file holds the lightning warnings in force that morning over the Godavari delta."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from marine.agents.localize import localized_template
from marine.agents.planner import Intent, detect_script
from marine.agents.synthesis import Brief, verify
from marine.geo.hazards import cyclone_threat, nearest_lightning_warning, nearest_thunder
from marine.risk.rules import RiskInputs, evaluate
from marine.risk.thresholds import Level
from marine.sources import gdacs, metar, sachet
from marine.sources.base import FetchOutcome, SourceUnavailable
from marine.tools import RiskQuery, ToolContext, assess_sailing_risk
from marine.tools.hazards import HazardQuery, check_hazards

FIX = Path(__file__).parent / "fixtures"
NIZAMPATNAM, MACHILIPATNAM, KOCHI = (15.90, 80.67), (16.14, 81.20), (9.97, 76.28)
KAKINADA, VISAKHAPATNAM = (16.94, 82.26), (17.69, 83.29)
DURING_MURASU = datetime(2026, 11, 4, 2, tzinfo=UTC)
DAWN_2_NOV = datetime(2026, 11, 1, 23, 30, tzinfo=UTC)  # 05:00 IST, 2 November
IST = sachet.IST


def _json(name: str):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def murasu(advisory: int) -> gdacs.Storm:
    props = gdacs.active_in_basin(_json("gdacs_tc_list_2026-11-04.json"), DURING_MURASU)[0]
    return gdacs.parse_storm(
        {**props, "episodeid": advisory}, _json(f"gdacs_murasu_advisory_{advisory}.json")
    )


def warnings() -> list[sachet.Warning]:
    return sachet.parse_alerts(_json("sachet_alerts_2026-11-04.json"))


def _outcome(prov="live") -> FetchOutcome:
    return FetchOutcome(payload={}, provenance=prov, fetched_at=datetime.now(UTC), latency_ms=5)


# -- GDACS parsing -------------------------------------------------------------------------------


def test_only_current_storms_in_the_north_indian_ocean_are_active():
    listing = _json("gdacs_tc_list_2026-11-04.json")
    # In-fa (west Pacific) and Vance (east Pacific) are outside the basin; Arnab had ended.
    assert [p["eventname"] for p in gdacs.active_in_basin(listing, DURING_MURASU)] == ["MURASU-26"]
    # GDACS still lists Murasu as "current" a week later; 48 h without an advisory = ended.
    assert gdacs.active_in_basin(listing, datetime(2026, 11, 12, tzinfo=UTC)) == []


def test_advisory_is_parsed_into_cone_wind_field_and_timed_track():
    s = murasu(3)
    assert s.agency == "JTWC" and s.episode_id == 3
    assert s.issued == datetime(2026, 11, 1, 12, tzinfo=UTC)
    assert s.cone is not None and s.swath is not None and len(s.radii) == 6
    # Track times come from the labels ("02/11 12:00 UTC"), not polygondate (= advisory time).
    assert [p.time.day for p in s.track] == [1, 1, 1, 2, 2, 3, 3, 4]
    assert s.track[3].time == datetime(2026, 11, 2, 0, tzinfo=UTC)


def test_label_time_crosses_the_year_boundary():
    near = datetime(2027, 1, 1, 6, tzinfo=UTC)
    assert gdacs._label_time("31/12 18:00 UTC", near) == datetime(2026, 12, 31, 18, tzinfo=UTC)


# -- cyclone geometry ----------------------------------------------------------------------------


def test_harbour_inside_the_forecast_wind_field_is_threatened_with_the_arrival_time():
    t = cyclone_threat(murasu(3), *NIZAMPATNAM, DAWN_2_NOV)
    assert t.affected and t.via == "wind field" and t.hours == 0.5
    # A later advisory moved the landfall north: the winds now arrive on 3 November.
    later = cyclone_threat(murasu(10), *NIZAMPATNAM, DAWN_2_NOV)
    assert later.affected and later.hours == 30.5
    assert later.arrives == datetime(2026, 11, 3, 6, tzinfo=UTC)


def test_harbour_outside_cone_and_wind_field_is_not_threatened_but_distance_is_given():
    t = cyclone_threat(murasu(10), *MACHILIPATNAM, DAWN_2_NOV)
    assert not t.affected and t.track_km == pytest.approx(113.3, abs=0.1)
    k = cyclone_threat(murasu(10), *KOCHI, DAWN_2_NOV)
    assert not k.affected and k.track_km > 600


def test_a_storm_that_has_passed_no_longer_threatens():
    t = cyclone_threat(murasu(10), *NIZAMPATNAM, datetime(2026, 11, 6, 23, 30, tzinfo=UTC))
    assert not t.affected and t.passed


@pytest.mark.parametrize(
    "hours, level", [(0.5, Level.NO_GO), (30.5, Level.NO_GO), (100, Level.CAUTION), (130, Level.GO)]
)
def test_cyclone_hours_follow_the_specification_bands(hours, level):
    v = evaluate(
        RiskInputs(
            wave_height_m=0.5,
            wind_kt=5,
            cyclone_data_available=True,
            cyclone_hours=hours,
            cyclone_name="MURASU-26",
        )
    )
    p = next(p for p in v.parameters if p.parameter == "cyclone")
    assert p.level == level and "MURASU-26" in p.reason


# -- lightning warnings --------------------------------------------------------------------------


def test_sachet_times_and_alerts_are_parsed():
    assert sachet.parse_when("Wed Nov 04 09:40:00 IST 2026") == datetime(
        2026, 11, 4, 9, 40, tzinfo=IST
    )
    assert sachet.parse_when("04/11/2026 09:40") is None
    ws = warnings()
    assert len(ws) == 11  # 15 alerts in force; the 4 rain-only ones are not lightning
    assert all(w.radius_km and w.radius_km > 0 for w in ws)


def test_warning_covering_the_harbour_and_one_nearby_are_told_apart():
    s, e = datetime(2026, 11, 4, 8, tzinfo=IST), datetime(2026, 11, 4, 10, tzinfo=IST)
    hit, n = nearest_lightning_warning(warnings(), *KAKINADA, s, e)
    assert n == 11 and hit.covered and hit.distance_km == 0.0
    hit, _ = nearest_lightning_warning(warnings(), *VISAKHAPATNAM, s, e)
    assert not hit.covered and hit.distance_km == pytest.approx(82.9, abs=0.1)


def test_a_warning_that_names_the_district_covers_it_even_outside_the_circle():
    s, e = datetime(2026, 11, 4, 8, tzinfo=IST), datetime(2026, 11, 4, 10, tzinfo=IST)
    hit, _ = nearest_lightning_warning(warnings(), 25.0, 80.0, s, e, district="South 24 Parganas")
    assert hit.covered and hit.named


def test_warnings_do_not_reach_into_tomorrow():
    s, e = datetime(2026, 11, 5, 5, tzinfo=IST), datetime(2026, 11, 5, 12, tzinfo=IST)
    assert nearest_lightning_warning(warnings(), *KAKINADA, s, e) == (None, 0)


@pytest.mark.parametrize(
    "km, level, words",
    [(0.0, Level.NO_GO, "covers this area"), (30.0, Level.CAUTION, "30 km away")],
)
def test_lightning_warning_rule(km, level, words):
    v = evaluate(
        RiskInputs(
            wave_height_m=0.5,
            wind_kt=5,
            weather_code=3,
            cape_jkg=100,
            lightning_warnings_checked=True,
            lightning_warning_km=km,
            lightning_warning_text="Lightning, IMD Chennai",
        )
    )
    p = next(p for p in v.parameters if p.parameter == "lightning")
    assert p.level == level and words in p.reason and "IMD Chennai" in p.reason
    assert v.level == level  # worst-of: calm sea does not soften it


def test_a_warning_beyond_50_km_leaves_the_weather_model_signal_in_charge():
    v = evaluate(
        RiskInputs(
            wave_height_m=0.5,
            wind_kt=5,
            weather_code=95,
            lightning_warnings_checked=True,
            lightning_warning_km=80.0,
        )
    )
    p = next(p for p in v.parameters if p.parameter == "lightning")
    assert p.level == Level.CAUTION and p.status == "proxy"
    assert p.reason.startswith("no official lightning warning near this area")


# -- the tool: fetch, ledger, verdict ------------------------------------------------------------


@pytest.fixture
def murasu_morning(monkeypatch):
    """Both feeds answer with what they said around landfall, without the network."""

    async def storms(now=None):
        return gdacs.CycloneFeed(storms=[murasu(10)], outcome=_outcome())

    async def alerts(now=None):
        return sachet.WarningFeed(warnings=warnings(), outcome=_outcome())

    monkeypatch.setattr(gdacs, "fetch_active_storms", storms)
    monkeypatch.setattr(sachet, "fetch_lightning_warnings", alerts)


async def test_cyclone_threat_reaches_the_verdict_through_the_ledger(murasu_morning):
    ctx = ToolContext()
    s, e = DAWN_2_NOV, DAWN_2_NOV + timedelta(hours=7)
    res = await check_hazards(
        ctx, HazardQuery(lat=NIZAMPATNAM[0], lon=NIZAMPATNAM[1], start=s, end=e)
    )
    assert res.cyclone_checked and res.lightning_checked
    assert any("MURASU-26 is forecast to affect this area in about 30.5 h" in x for x in res.lines)
    hours = ctx.ledger.series("cyclone_cone_hours")[0]
    assert hours.value == 30.5 and hours.source == "gdacs/tc" and "JTWC" in hours.note
    v = assess_sailing_risk(ctx, RiskQuery(lat=NIZAMPATNAM[0], lon=NIZAMPATNAM[1], start=s, end=e))
    cyc = next(p for p in v.parameters if p.parameter == "cyclone")
    assert v.level == Level.NO_GO and cyc.evidence == [hours.id]


async def test_lightning_warning_reaches_the_verdict_through_the_ledger(murasu_morning):
    ctx = ToolContext()
    s, e = datetime(2026, 11, 4, 8, tzinfo=IST), datetime(2026, 11, 4, 10, tzinfo=IST)
    res = await check_hazards(ctx, HazardQuery(lat=KAKINADA[0], lon=KAKINADA[1], start=s, end=e))
    assert any("covers this area until" in x for x in res.lines)
    v = assess_sailing_risk(ctx, RiskQuery(lat=KAKINADA[0], lon=KAKINADA[1], start=s, end=e))
    lit = next(p for p in v.parameters if p.parameter == "lightning")
    assert lit.level == Level.NO_GO and lit.evidence
    # Lightning WAS checked, so no gap is recorded: official warnings are this project's
    # lightning source, and listing "no strike locations" implied it had not been checked.
    assert not ctx.ledger.missing


async def test_a_configured_imd_key_cannot_disable_the_official_warning_rule(
    murasu_morning, monkeypatch
):
    """The engine switches to observed strikes only when strike observations exist. Branching
    on `settings.imd_api_key` instead would skip the warning rule and report lightning as
    missing — a key in .env would quietly make lightning safety worse."""
    from marine.config import settings

    monkeypatch.setattr(settings, "imd_api_key", "pretend-key")
    ctx = ToolContext()
    s, e = datetime(2026, 11, 4, 8, tzinfo=IST), datetime(2026, 11, 4, 10, tzinfo=IST)
    await check_hazards(ctx, HazardQuery(lat=KAKINADA[0], lon=KAKINADA[1], start=s, end=e))
    v = assess_sailing_risk(ctx, RiskQuery(lat=KAKINADA[0], lon=KAKINADA[1], start=s, end=e))
    lit = next(p for p in v.parameters if p.parameter == "lightning")
    assert lit.status == "evaluated" and lit.level == Level.NO_GO


async def test_a_feed_that_fails_is_never_read_as_no_threat(monkeypatch):
    async def down(now=None):
        raise SourceUnavailable("gdacs/tc: ConnectError; no copy newer than 6 h")

    monkeypatch.setattr(gdacs, "fetch_active_storms", down)
    monkeypatch.setattr(sachet, "fetch_lightning_warnings", down)
    monkeypatch.setattr(metar, "fetch_airport_reports", down)
    ctx = ToolContext()
    s = datetime.now(UTC)
    res = await check_hazards(
        ctx, HazardQuery(lat=KOCHI[0], lon=KOCHI[1], start=s, end=s + timedelta(hours=3))
    )
    assert not res.cyclone_checked and not res.lightning_checked
    v = assess_sailing_risk(
        ctx, RiskQuery(lat=KOCHI[0], lon=KOCHI[1], start=s, end=s + timedelta(hours=3))
    )
    cyc = next(p for p in v.parameters if p.parameter == "cyclone")
    assert cyc.status == "missing" and cyc.level is None
    assert {m.variable for m in ctx.ledger.missing} >= {
        "cyclone",
        "lightning_warnings",
        "airport_thunder",
    }


async def test_an_active_storm_without_a_forecast_makes_the_check_incomplete(monkeypatch):
    async def partial(now=None):
        return gdacs.CycloneFeed(
            storms=[], outcome=_outcome(), unresolved=[("MURASU-26", 15.8, 80.2)]
        )

    monkeypatch.setattr(gdacs, "fetch_active_storms", partial)
    ctx = ToolContext()
    s = DAWN_2_NOV
    res = await check_hazards(
        ctx,
        HazardQuery(lat=NIZAMPATNAM[0], lon=NIZAMPATNAM[1], start=s, end=s + timedelta(hours=3)),
    )
    assert not res.cyclone_checked
    assert any("could not be loaded" in x for x in res.lines)
    v = assess_sailing_risk(
        ctx, RiskQuery(lat=NIZAMPATNAM[0], lon=NIZAMPATNAM[1], start=s, end=s + timedelta(hours=3))
    )
    assert next(p for p in v.parameters if p.parameter == "cyclone").status == "missing"


async def test_nothing_is_ever_served_from_the_frozen_snapshot(monkeypatch, tmp_path):
    """A cyclone or warning answer from an old copy would be a confident falsehood."""
    from marine.sources import base

    async def offline(url, ttl, timeout_s=None):
        return "ConnectError"

    monkeypatch.setattr(gdacs, "try_live", offline)
    monkeypatch.setattr(sachet, "try_live", offline)
    monkeypatch.setattr(metar, "try_live", offline)
    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    with pytest.raises(SourceUnavailable):
        await gdacs.fetch_active_storms()
    with pytest.raises(SourceUnavailable):
        await sachet.fetch_lightning_warnings()
    with pytest.raises(SourceUnavailable):
        await metar.fetch_airport_reports()


# -- thunder reported by airports ------------------------------------------------------------------
# Real reports from Kochi and Chennai airports, evening of 20 October 2026 (metar_2026-10-20.json):
# nothing at 13:00 UTC, thunder at both from 13:30 to 17:00.

CHENNAI = (13.09, 80.29)


def airport_reports() -> list[metar.AirportReport]:
    return metar.parse_reports(_json("metar_2026-10-20.json"))


def oct20(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 10, 20, hour, minute, tzinfo=UTC)


@pytest.fixture
def thunder_evening(monkeypatch):
    """The three feeds on the evening of 20 October at a chosen time; no cyclone, no warning."""

    def at(now: datetime):
        async def storms(now=None):
            return gdacs.CycloneFeed(storms=[], outcome=_outcome())

        async def alerts(now=None):
            return sachet.WarningFeed(warnings=[], outcome=_outcome())

        async def airports(n=None):
            seen = [r for r in airport_reports() if r.observed <= now]
            return metar.AirportFeed(reports=seen, outcome=_outcome())

        monkeypatch.setattr(gdacs, "fetch_active_storms", storms)
        monkeypatch.setattr(sachet, "fetch_lightning_warnings", alerts)
        monkeypatch.setattr(metar, "fetch_airport_reports", airports)
        monkeypatch.setattr(metar, "_utcnow", lambda: now)

    return at


@pytest.mark.parametrize(
    "raw, thunder",
    [
        ("METAR VOCI 201400Z 32003KT 4000 TS SCT012 FEW025CB 29/26 Q1011 NOSIG", True),
        ("METAR VOMM 201400Z 01010KT 3000 -TSRA SCT015 27/26 Q1011 TEMPO 1500 TSRA", True),
        ("METAR VOCL 201400Z 32003KT 4000 VCTS SCT012 29/26 Q1011", True),
        ("METAR VOCI 201400Z 32003KT 4000 RETSRA SCT012 29/26 Q1011", True),
        # Only expected, not heard: the forecast at the end of a report.
        ("METAR VOMM 201300Z 04008KT 4000 BR FEW025CB 29/26 Q1010 TEMPO 3000 -TSRA", False),
        ("METAR VOCI 021330Z 02004KT 4000 BR FEW025CB 29/26 Q1012 BECMG 2000 TS", False),
        ("METAR VOMM 201230Z 03008KT 4000 VCSH SCT015 FEW025CB 29/27 Q1010 NOSIG", False),
        ("", False),
    ],
)
def test_thunder_is_read_from_the_observation_not_the_forecast_after_it(raw, thunder):
    assert metar.reports_thunder(raw) is thunder


def test_airport_reports_are_parsed_and_bad_rows_skipped():
    good = _json("metar_2026-10-20.json")
    assert metar.parse_reports([{"icaoId": "VOCI"}, {}, *good[:1]])[0].name == "Kochi"
    assert metar.parse_reports({"status": "error"}) == []
    assert {r.name for r in airport_reports()} == {"Kochi", "Chennai"}
    assert sum(r.thunder for r in airport_reports()) == 16  # all but the two of 13:00


def test_thunder_counts_for_an_hour_and_only_near_the_point():
    reports = airport_reports()
    hit, near = nearest_thunder(reports, *KOCHI, oct20(14, 10), 100.0)
    assert hit.report.name == "Kochi" and hit.report.observed == oct20(14)
    assert 15 < hit.distance_km < 30 and near == ["Kochi"]
    assert nearest_thunder(reports, *KOCHI, oct20(13, 10), 100.0) == (None, ["Kochi"])
    assert nearest_thunder(reports, *KOCHI, oct20(18, 0), 100.0)[0] is not None  # 60 min old
    assert nearest_thunder(reports, *KOCHI, oct20(18, 1), 100.0) == (None, [])
    assert nearest_thunder(reports, *VISAKHAPATNAM, oct20(14, 10), 100.0) == (None, [])


@pytest.mark.parametrize(
    "km, level, limit",
    [(23.9, Level.NO_GO, "50 km no-go"), (50.0, Level.NO_GO, "50 km no-go")]
    + [(50.1, Level.CAUTION, "100 km caution"), (100.0, Level.CAUTION, "100 km caution")],
)
def test_reported_thunder_uses_the_bands_for_strikes(km, level, limit):
    x = RiskInputs(wave_height_m=0.5, wave_period_s=8, wind_kt=5, visibility_km=10)
    x.lightning_warnings_checked, x.weather_code = True, 1
    x.thunder_km, x.thunder_airport = km, "Kochi"
    v = evaluate(x)
    p = next(p for p in v.parameters if p.parameter == "lightning")
    assert v.level == p.level == level and p.status == "evaluated"
    assert p.reason.startswith("thunder reported at Kochi airport") and limit in p.reason


def test_reported_thunder_never_makes_the_verdict_milder():
    for warned in (None, 0.0, 30.0):
        for code in (None, 1, 95):
            for km in (None, 5.0, 80.0, 250.0):
                x = RiskInputs(wave_height_m=0.5, wave_period_s=8, wind_kt=5, visibility_km=10)
                x.lightning_warning_km, x.weather_code = warned, code
                x.lightning_warnings_checked = True
                before = evaluate(x)
                x.thunder_km = km
                after = evaluate(x)
                assert after.level >= before.level
                assert len(after.parameters) == len(before.parameters)


async def test_thunder_at_the_airport_stops_a_trip_that_starts_soon(thunder_evening):
    thunder_evening(oct20(14, 40))
    ctx = ToolContext()
    q = dict(lat=KOCHI[0], lon=KOCHI[1], start=oct20(15), end=oct20(20))
    res = await check_hazards(ctx, HazardQuery(**q))
    # 14:30 UTC is 20:00 in India.
    assert any("thunder reported at Kochi airport" in x and "at 20:00 IST" in x for x in res.lines)
    v = assess_sailing_risk(ctx, RiskQuery(**q))
    lit = next(p for p in v.parameters if p.parameter == "lightning")
    seen = ctx.ledger.series("airport_thunder_distance_km")[0]
    assert v.level == Level.NO_GO and lit.level == Level.NO_GO
    assert lit.value == seen.value and lit.evidence[0] == seen.id
    assert seen.source == "aviationweather/metar" and "VOCI 201430Z" in seen.note


async def test_thunder_now_says_nothing_about_a_trip_much_later(thunder_evening, monkeypatch):
    thunder_evening(oct20(14, 40))

    async def never(now=None):
        raise AssertionError("no airport report is needed for a window this far ahead")

    monkeypatch.setattr(metar, "fetch_airport_reports", never)
    ctx = ToolContext()
    q = dict(lat=KOCHI[0], lon=KOCHI[1], start=oct20(17, 41), end=oct20(22))
    await check_hazards(ctx, HazardQuery(**q))
    assert not ctx.ledger.missing
    v = assess_sailing_risk(ctx, RiskQuery(**q))
    assert next(p for p in v.parameters if p.parameter == "lightning").level == Level.GO


async def test_a_quiet_airport_is_logged_but_never_called_an_all_clear(thunder_evening):
    thunder_evening(oct20(13, 5))  # Chennai's report ends "TEMPO 3000 -TSRA": expected, not heard
    ctx = ToolContext()
    q = dict(lat=CHENNAI[0], lon=CHENNAI[1], start=oct20(14), end=oct20(18))
    res = await check_hazards(ctx, HazardQuery(**q))
    assert ctx.ledger.series("airport_reports_nearby")[0].value == 1
    assert not ctx.ledger.series("airport_thunder_distance_km")
    assert not any("airport" in x for x in res.lines)


# -- the answer ----------------------------------------------------------------------------------

HAZARD_LINES = [
    "cyclone check: MURASU-26 is forecast to affect this area in about 30.5 h; "
    "its forecast track passes 51.3 km away",
    "lightning check: official Lightning warning from Andhra Pradesh SDMA is 82.9 km away, "
    "in force until 11:40 IST",
]


@pytest.mark.parametrize("lang", ["ta", "hi", "ml"])
def test_hazard_lines_are_translated_with_every_number_kept(lang):
    b = Brief(
        intent=Intent.SAFETY,
        language=lang,
        location="Nizampatnam",
        window="Mon 02 Nov 05:00–12:00 IST",
        verdict="DO NOT SAIL",
        verdict_status="verdict",
        vessel="traditional",
        reasons=[
            "storm MURASU-26 is forecast to reach this area in 30.5 h, inside the 48 h no-go limit"
        ],
        hazards=HAZARD_LINES,
        allowed_numbers={30.5, 48.0, 51.3, 82.9, 26.0, 2.0, 5.0, 12.0},
    )
    text = localized_template(b)
    assert detect_script(text) == lang
    assert (
        "cyclone check" not in text and "lightning check" not in text and "no-go limit" not in text
    )
    for n in ("30.5", "51.3", "82.9", "48"):
        assert n in text
    assert verify(text, b).ok


# -- an old fishing-zone advisory is said to be old ----------------------------------------------


def test_an_old_pfz_advisory_is_flagged_in_the_answer_with_its_age():
    from marine.agents.localize import Localizer
    from marine.agents.planner import Plan
    from marine.agents.specialists import GeoFinding
    from marine.agents.synthesis import build_brief, pfz_age_days
    from marine.ledger import EvidenceLedger

    assert pfz_age_days("2026-09-04", today=datetime(2026, 11, 13).date()) == 70
    assert pfz_age_days(None) is None
    plan = Plan(language="en", english_query="where are the fish", intent=Intent.PFZ)
    b = build_brief(plan, EvidenceLedger(), None, GeoFinding(pfz_date="2026-01-01"), None, None)
    note = next(d for d in b.degradation if d.startswith("incois/pfz: advisory dated 2026-01-01"))
    age = int(note.split(" is ")[1].split()[0])
    assert age > 300 and float(age) in b.allowed_numbers
    ta = Localizer("ta").degradation([note])
    assert str(age) in ta and "days old" not in ta


def test_without_a_verdict_all_clear_check_lines_stay_out_of_the_brief():
    """An all-clear "no active cyclone" line made the model write "GO" on a conditions question
    (2026-11-13); lines reporting a threat still go in."""
    from marine.agents.planner import Plan
    from marine.agents.specialists import OceanFinding
    from marine.agents.synthesis import brief_text, build_brief
    from marine.ledger import EvidenceLedger

    clear = "cyclone check: no active tropical cyclone in the north Indian Ocean"
    threat = "cyclone check: MURASU-26 is forecast to affect this area in about 30.5 h"
    ocean = OceanFinding(window_start=DAWN_2_NOV, window_end=DAWN_2_NOV, hazards=[clear, threat])
    plan = Plan(language="en", english_query="fog at Puri?", intent=Intent.CONDITIONS)
    b = build_brief(plan, EvidenceLedger(), ocean, None, None, None)
    assert b.hazards == [threat]
    b.gaps = ["lightning_strikes: no strike-location feed is available"]
    assert "lightning strike locations: no strike-location" in brief_text(b)


@pytest.mark.parametrize("lang", ["ta", "hi", "ml"])
def test_reported_thunder_is_worded_in_the_askers_language(lang):
    b = Brief(
        intent=Intent.SAFETY,
        language=lang,
        location="Kochi",
        window="Tue 20 Oct 20:00–23:00 IST",
        verdict="DO NOT SAIL",
        verdict_status="verdict",
        vessel="traditional",
        reasons=[
            "thunder reported at Kochi airport, 23.9 km away, inside the 50 km no-go distance"
        ],
        hazards=["lightning check: thunder reported at Kochi airport, 23.9 km away, at 20:00 IST"],
        gaps=["airport_thunder: no copy newer than 45 min"],
        allowed_numbers={23.9, 50.0},
    )
    text = localized_template(b)
    assert "thunder" not in text and "airport" not in text and "away" not in text
    assert text.count("23.9") == 2 and "20:00" in text
    assert detect_script(text) == lang and verify(text, b).ok
