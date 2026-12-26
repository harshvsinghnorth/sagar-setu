"""The faults found by the full check of 26 December 2026, each with the exact case that failed.

The clock is frozen to the snapshot (conftest.py): it is Saturday 26 December 2026, afternoon.
"""

import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from marine import net
from marine.agents.localize import localized_template, verdict_phrase
from marine.agents.planner import Intent, fast_plan, make_plan
from marine.agents.synthesis import Brief, template_answer, verify
from marine.config import SNAPSHOT_DIR
from marine.graph import ask
from marine.ledger import EvidenceLedger, Observation
from marine.risk.rules import RiskInputs, evaluate
from marine.risk.thresholds import Level, VesselClass
from marine.sources import base
from marine.sources.base import PointQuery
from marine.sources.open_meteo import OpenMeteoMarine
from marine.tools import LocationQuery, ToolContext, resolve_location, windows
from marine.tools.locations import suggest_places
from marine.tools.safety import inputs_from_ledger
from marine.tools.when import read_when
from marine.tools.windows import IST, named_window


class FakeModel:
    """Returns the plan it was given, and no answer (so the template is used)."""

    name = "fake"

    def __init__(self, **plan):
        self.plan = {"language": "en", "english_query": "", "intent": "safety", **plan}

    async def complete(self, *a, **k):
        return json.dumps(self.plan)

    async def stream(self, *a, **k):
        yield ""


# -- 1. the wrong town ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "town, lat, lon",
    [
        ("Surat", 21.09, 72.66),  # was Suratkal, Karnataka, 900 km away
        ("Vadakara", 11.59, 75.58),  # was Vadarai, Maharashtra
        ("Thalassery", 11.75, 75.49),  # was Thankassery, near Kollam
        ("Kundapura", 13.62, 74.69),  # was a place in Odisha
        ("Rangat", 12.5, 92.93),  # was Rangaon, Maharashtra
        ("Goa", 15.49, 73.82),  # three-letter names were skipped
        ("Diu", 20.71, 70.99),
        ("Udupi", 13.35, 74.7),
        ("Nellore", 14.28, 80.12),
    ],
)
def test_a_town_is_never_swapped_for_one_that_sounds_like_it(town, lat, lon):
    p = fast_plan(f"Is it safe to go out from {town} tomorrow?")
    assert p.location is not None
    assert abs(p.location.lat - lat) < 0.2 and abs(p.location.lon - lon) < 0.2


async def test_a_town_we_do_not_know_is_asked_about_not_guessed():
    assert resolve_location(LocationQuery(name="Suratgarh")) is None
    assert resolve_location(LocationQuery(name="neendakra")).name.startswith("Neendakara")
    assert suggest_places("Atlantis") == []
    p = await make_plan("is Porbander ok, or Atlantis?", FakeModel(location_name="Atlantis"))
    assert p.intent == Intent.CLARIFY and "Atlantis" in p.clarify_question


# -- 2. the wrong day ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "q, start, hours",
    [
        ("Is it safe to go out from Kochi on Sunday?", "2026-12-27 05:00", 7),
        ("Is it safe to go out from Kochi on Tuesday?", "2026-12-29 05:00", 7),
        ("Is it safe to go from Kochi in 3 days?", "2026-12-29 05:00", 7),
        ("Is it safe to go from Kochi on 30 December?", "2026-12-30 05:00", 7),
        ("Is it safe from Kochi tomorrow at 4 am?", "2026-12-27 04:00", 6),
        ("Is it safe from Kochi on Monday evening?", "2026-12-28 17:00", 4),
        ("Tell me now if Sunday is safe from Kochi", "2026-12-27 05:00", 7),
        ("Yesterday was rough at Kochi, is it safe tomorrow?", "2026-12-27 05:00", 7),
        ("ஞாயிற்றுக்கிழமை கொச்சியில் கடலுக்குப் போகலாமா?", "2026-12-27 05:00", 7),
        ("क्या 3 दिन बाद चेन्नई से समुद्र में जाना सुरक्षित है?", "2026-12-29 05:00", 7),
    ],
)
async def test_the_day_asked_about_is_the_day_answered(q, start, hours):
    p = await make_plan(q, None)
    assert p.intent == Intent.SAFETY
    s, e = p.window()
    assert f"{s.astimezone(IST):%Y-%m-%d %H:%M}" == start
    assert (e - s) == timedelta(hours=hours)


@pytest.mark.parametrize(
    "q, problem",
    [
        ("Was it safe at Kochi yesterday?", "past"),
        ("Is it safe from Kochi on 20 December?", "past"),
        ("Is it safe from Kochi on Saturday morning?", "past"),  # it is Saturday afternoon
        ("Is it safe from Kochi today at 5 am?", "past"),
        ("Is it safe from Kochi on 20 January?", "too_far"),
        ("Is it safe from Kochi next week?", "which_day"),
        ("Is it safe from Kochi for the next 5 days?", "which_day"),
    ],
)
async def test_a_day_that_cannot_be_answered_is_said_so(q, problem):
    out = await ask(q, llm=None, ctx=ToolContext(), overrides={"lat": 9.97, "lon": 76.28})
    assert out["plan"].when_problem == problem
    assert out["answer"].verdict is None
    assert "Fri 1 Jan" in out["answer"].text  # how far the forecast reaches


async def test_the_model_path_reads_the_day_from_the_text_too():
    q = "Can I take my boat out from Mangaluru on Tuesday?"
    p = await make_plan(
        f"{q} please advise", FakeModel(english_query=q, location_name="Mangaluru", day="tomorrow")
    )
    assert p.days_ahead == 3 and p.window()[0].astimezone(IST).day == 29


def test_numbers_that_are_not_times_or_days_are_left_alone():
    now = windows.utcnow()
    for text in ("at 8 knots", "wind 5-10 knots", "is it ok 24/7", "the sun is out", "at 90 deg"):
        w = read_when(text, None, None, now)
        assert (w.days, w.start_hour, w.problem) == (None, None, None), text


async def test_a_trip_days_away_says_the_forecast_will_change(live_from_snapshot):
    out = await ask("Is it safe to go from Kochi on Tuesday?", llm=None, ctx=ToolContext())
    assert "this is 3 days ahead" in out["answer"].text
    assert out["answer"].verification.ok
    near = await ask("Is it safe to go from Kochi tomorrow?", llm=None, ctx=ToolContext())
    assert "days ahead" not in near["answer"].text


# -- 3. the missed border warning ----------------------------------------------------------------


@pytest.mark.parametrize(
    "q, assumed",
    [
        ("Is it safe to head east from Rameswaram tomorrow morning at 8 knots?", False),
        ("Is it safe heading 90 from Rameswaram tomorrow morning?", True),
        ("நாளை காலை ராமேஸ்வரத்திலிருந்து கிழக்கு திசையில் போகலாமா?", True),
    ],
)
async def test_a_heading_in_words_or_without_a_speed_still_checks_the_border(
    q, assumed, network_down
):
    out = await ask(q, llm=None, ctx=ToolContext())
    b = next(p for p in out["verdict"].parameters if p.parameter == "boundary")
    assert "crosses" in b.reason and ("at an assumed 7 kt" in b.reason) is assumed
    assert out["answer"].verification.ok


async def test_without_a_heading_the_card_does_not_claim_the_track_was_checked(network_down):
    out = await ask("Is it safe from Rameswaram tomorrow?", llm=None, ctx=ToolContext())
    b = next(p for p in out["verdict"].parameters if p.parameter == "boundary")
    assert "no heading given" in b.reason


@pytest.mark.parametrize(
    "q", ["Is it safe on the east coast at Chennai tomorrow?", "Is the east wind bad at Kochi?"]
)
def test_a_coast_or_a_wind_is_not_a_heading(q):
    assert fast_plan(q).heading_deg is None


# -- 4. too many CAUTIONs from storm fuel --------------------------------------------------------


def _storm_ledger(cape: float, rain: float, start: datetime) -> EvidenceLedger:
    ledger = EvidenceLedger()
    for h in range(7):
        for var, val, unit in (
            ("cape", cape if h == 2 else 100.0, "J/kg"),
            ("precipitation", rain if h == 2 else 0.0, "mm"),
            ("weather_code", 2.0, "wmo"),
        ):
            t = start + timedelta(hours=h)
            ledger.add(
                Observation(
                    variable=var,
                    value=val,
                    unit=unit,
                    source="t",
                    valid_time=t,
                    fetched_at=t,
                    distance_km=1.0,
                    confidence=1.0,
                )
            )
    return ledger


@pytest.mark.parametrize(
    "part, cape, rain, level",
    [
        ("morning", 2600, 0.0, Level.GO),  # storm fuel, no rain: was CAUTION
        ("morning", 1200, 0.6, Level.CAUTION),  # less fuel, but rain in that hour
        ("morning", 900, 5.0, Level.GO),
        ("evening", 2600, 0.0, Level.CAUTION),  # other times of day keep the plain rule
        ("evening", 1200, 0.6, Level.GO),
    ],
)
def test_storm_fuel_counts_in_the_morning_only_with_rain(part, cape, rain, level):
    start, end = named_window("tomorrow", part)
    inputs = inputs_from_ledger(_storm_ledger(cape, rain, start), start, end)
    v = next(
        p
        for p in evaluate(inputs, VesselClass.TRADITIONAL).parameters
        if p.parameter == "lightning"
    )
    assert v.level == level
    assert level == Level.GO or f"{cape}" in v.reason


def test_without_a_rain_forecast_the_plain_rule_still_applies():
    start, end = named_window("tomorrow", "morning")
    ledger = _storm_ledger(2600, 0.0, start)
    ledger.observations = [o for o in ledger.observations if o.variable != "precipitation"]
    assert inputs_from_ledger(ledger, start, end).cape_with_rain_jkg is None


def test_a_forecast_thunderstorm_is_a_caution_whatever_the_rain():
    v = evaluate(RiskInputs(weather_code=95, cape_with_rain_jkg=0.0), VesselClass.TRADITIONAL)
    assert next(p for p in v.parameters if p.parameter == "lightning").level == Level.CAUTION


# -- 5. wording that contradicts the verdict -----------------------------------------------------


def _brief(lang: str, verdict: str | None, intent: Intent = Intent.SAFETY) -> Brief:
    return Brief(intent=intent, language=lang, location="Kochi", verdict=verdict)


@pytest.mark.parametrize(
    "lang, verdict, text, ok",
    [
        ("en", "DO NOT SAIL", "Do not sail. It is not safe to go tomorrow.", True),
        ("en", "DO NOT SAIL", "The sea is a little rough tomorrow, so take care.", False),
        ("en", "DO NOT SAIL", "Do not sail. Near the shore it is quite safe.", False),
        ("en", "DO NOT SAIL", "Do not sail far out, but you can go near the shore.", False),
        ("en", "CAUTION", "CAUTION. The sea is safe for your boat.", False),
        ("en", "CAUTION", "GO. Take a little caution.", False),
        ("en", "CAUTION", "Caution. Storms are possible in the morning.", True),
        ("en", "GO", "GO. The sea is calm and it is safe to go.", True),
        ("ta", "DO NOT SAIL", "கடலுக்குப் போக வேண்டாம். அலை அதிகம்.", True),
        ("ta", "DO NOT SAIL", "நாளை கடலுக்குப் போகலாம். அலை குறைவு.", False),
        ("ta", "DO NOT SAIL", "கடலுக்குப் போக வேண்டாம். கரைக்கு அருகில் பாதுகாப்பானது.", False),
        ("ta", "DO NOT SAIL", "கடலுக்குப் போக வேண்டாம். இது பாதுகாப்பானது அல்ல.", True),
        ("hi", "DO NOT SAIL", "समुद्र में न जाएँ। लहरें ऊँची हैं।", True),
        ("hi", "DO NOT SAIL", "समुद्र में न जाएँ। किनारे के पास जा सकते हैं।", False),
        ("hi", "DO NOT SAIL", "समुद्र में न जाएँ। यह असुरक्षित है।", True),
        ("hi", "CAUTION", "समुद्र सुरक्षित है।", False),
        ("ml", "DO NOT SAIL", "കടലിൽ പോകരുത്. തിര കൂടുതലാണ്.", True),
        ("ml", "DO NOT SAIL", "നാളെ കടലിൽ പോകാം.", False),
        ("ml", "CAUTION", "ജാഗ്രതയോടെ മാത്രം. കടൽ സുരക്ഷിതമാണ്.", False),
    ],
)
def test_the_reply_may_not_say_something_else_than_the_verdict(lang, verdict, text, ok):
    v = verify(text, _brief(lang, verdict))
    assert v.ok is ok, v.contradiction


@pytest.mark.parametrize("lang", ["en", "ta", "hi", "ml"])
@pytest.mark.parametrize("verdict", ["GO", "CAUTION", "DO NOT SAIL"])
def test_our_own_template_passes_the_same_check(lang, verdict):
    b = _brief(lang, verdict)
    b.vessel, b.window = "traditional", "Sun 27 Dec 05:00–12:00 IST"
    if verdict != "GO":  # the milder place's own label may be named after the verdict
        b.places = (
            f"checked in two places: near the shore — GO; 30 km out to sea (W) — {verdict}; "
            "the worse one decides"
        )
        b.allowed_numbers = {30.0}
    text = localized_template(b) or template_answer(b)
    assert verdict_phrase(lang, verdict) in text
    assert verify(text, b).ok, verify(text, b)


# -- 6. a route to an old fishing zone -----------------------------------------------------------


@pytest.mark.parametrize("lang", ["en", "ta", "hi", "ml"])
async def test_an_old_advisory_is_named_but_not_listed_drawn_or_routed_to(
    lang, live_from_snapshot, monkeypatch
):
    q = {
        "en": "Where can I find fish near Kochi tomorrow?",
        "ta": "நாளை கொச்சி அருகே மீன் எங்கே கிடைக்கும்?",
        "hi": "कल कोच्चि के पास मछली कहाँ मिलेगी?",
        "ml": "നാളെ കൊച്ചിക്കടുത്ത് മീൻ എവിടെ കിട്ടും?",
    }[lang]
    fresh = await ask(q, llm=None, ctx=ToolContext())
    assert fresh["geo"].pfz and fresh["geo"].route
    later = windows.utcnow() + timedelta(days=70)
    monkeypatch.setattr(windows, "utcnow", lambda: later)
    old = await ask(q, llm=None, ctx=ToolContext())
    assert old["geo"].pfz == [] and old["geo"].route is None
    text = old["answer"].text
    assert old["geo"].pfz_date in text and "PFZ #1" not in text
    assert ("too old to go by" in text) is (lang == "en")
    assert old["answer"].verification.ok


async def test_todays_zones_are_not_given_for_a_trip_after_they_lapse(live_from_snapshot):
    for q, there in (("tomorrow", True), ("on Thursday", False)):  # Thursday is 5 days away
        out = await ask(f"Where can I find fish near Kochi {q}?", llm=None, ctx=ToolContext())
        assert bool(out["geo"].pfz) is there and bool(out["geo"].route) is there
        assert ("ask again nearer the day" in out["answer"].text) is not there
        assert out["answer"].verification.ok


# -- 7. the map ----------------------------------------------------------------------------------


def test_the_sea_limit_on_the_map_includes_the_andamans():
    from shapely.geometry import Point, shape

    from marine.api import static_geo

    eez = shape(static_geo()["eez"]["geometry"])
    assert eez.contains(Point(93.5, 11.5)) and eez.contains(Point(75.5, 10.0))


# -- 8. numbers that crashed the planner ---------------------------------------------------------


@pytest.mark.parametrize(
    "q, heading, speed",
    [
        ("The wind is 45 knots at Kochi, is it safe?", None, None),
        ("The wind is 20 knots at Rameswaram, is it safe to go?", None, None),
        ("Heading 360 from Rameswaram at 8 knots, is it safe?", 0.0, 8.0),
        ("Heading 400 from Rameswaram at 90 knots, is it safe?", None, None),
    ],
)
async def test_wind_speeds_and_odd_headings_do_not_crash_or_count_as_the_boat(q, heading, speed):
    p = fast_plan(q)
    assert (p.heading_deg, p.speed_kt) == (heading, speed)
    p = await make_plan(
        "please " * 3 + "advise",
        FakeModel(english_query=q, location_name="Kochi", heading_deg=360, speed_kt=45),
    )
    assert (p.heading_deg, p.speed_kt) == (0.0, None)


def test_a_wave_or_a_depth_is_not_the_boats_length():
    assert fast_plan("Is a 2 m wave safe from Kochi?").vessel is None
    assert fast_plan("Is it safe at 30 m depth off Kochi?").vessel is None
    assert fast_plan("My boat is 15 metres, is Kochi safe?").vessel == VesselClass.MOTORISED


# -- 9. "is there a cyclone?" --------------------------------------------------------------------


@pytest.mark.parametrize("prov", ["no active tropical cyclone"])
async def test_a_cyclone_question_is_answered_about_the_cyclone(prov, monkeypatch):
    from marine.agents.specialists import OceanFinding
    from marine.agents.synthesis import build_brief

    p = fast_plan("Is there a cyclone near Paradip?")
    assert p.intent == Intent.CONDITIONS and (p.day, p.part) == ("today", "now")
    line = f"cyclone check: {prov} in the north Indian Ocean"
    ocean = OceanFinding(window_start=p.window()[0], window_end=p.window()[1], hazards=[line])
    b = build_brief(p, EvidenceLedger(), ocean, None, None, None)
    assert b.hazards == [line]
    assert template_answer(b).splitlines()[1] == f"• {line}"


def test_a_breeze_is_not_a_question_about_the_eez():
    assert fast_plan("How strong is the breeze at Kochi tomorrow?").intent == Intent.CONDITIONS
    assert fast_plan("How far is the EEZ from Kochi?").intent == Intent.BOUNDARY


# -- 10. the second asker hangs when the first leaves --------------------------------------------


async def test_closing_the_page_does_not_leave_the_next_asker_waiting(monkeypatch, tmp_path):
    calls = []

    async def handler(request):
        calls.append(request.url)
        await asyncio.sleep(0.2)
        return httpx.Response(200, json={"ok": 1})

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(
        base, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    base._inflight.clear()
    url = "https://example.test/slow"
    first = asyncio.create_task(base.try_live(url, timedelta(hours=1)))
    await asyncio.sleep(0.05)
    second = asyncio.create_task(base.try_live(url, timedelta(hours=1)))
    await asyncio.sleep(0.05)
    first.cancel()
    out = await asyncio.wait_for(second, 2)
    assert out.payload == {"ok": 1} and len(calls) == 1
    await asyncio.sleep(0)
    assert not base._inflight


# -- 11. an old saved forecast used though a newer one exists ------------------------------------


def test_offline_the_saved_copy_that_covers_the_trip_is_used(network_down):
    start, end = named_window("tomorrow", "morning")
    src = OpenMeteoMarine()
    q = PointQuery(lat=9.97, lon=76.28, start=start, end=end)
    snap = json.loads(
        (SNAPSHOT_DIR / "kochi" / "open_meteo_marine.json").read_text(encoding="utf-8")
    )
    # A forecast fetched nine days earlier: it ends the day before the trip.
    old = json.loads(json.dumps(snap))
    old["hourly"]["time"] = [
        (datetime.fromisoformat(t) - timedelta(days=9)).strftime("%Y-%m-%dT%H:%M")
        for t in snap["hourly"]["time"]
    ]
    base.cache_write(src.url(q), old, datetime.now(UTC) - timedelta(days=9))
    obs = src.fetch_fallback(q, "offline")
    assert {o.provenance for o in obs} == {"snapshot"}
    assert min(o.valid_time for o in obs) <= start + timedelta(hours=1)
    # A cached forecast that does cover the trip is for the exact place, and is preferred.
    base.cache_write(src.url(q), snap, datetime.now(UTC))
    assert {o.provenance for o in src.fetch_fallback(q, "offline")} == {"stale_cache"}
    net.reset()
