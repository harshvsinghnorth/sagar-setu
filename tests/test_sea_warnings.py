"""INCOIS's official sea warnings. The fixture is the live answer of 26 December 2026, trimmed to
five districts. Only WATCH was in force that day, so ALERT and WARNING rows are the same rows with
the level changed; INCOIS's own page looks for exactly these three words."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from marine.agents.localize import Localizer, W
from marine.agents.planner import Intent, fast_plan
from marine.agents.synthesis import Brief, brief_text, template_answer, verify
from marine.geo.warning_areas import areas_at, known_areas
from marine.graph import ask
from marine.risk.rules import RiskInputs, evaluate
from marine.risk.thresholds import Level, VesselClass
from marine.sources import base, incois_warnings
from marine.sources.base import SourceUnavailable
from marine.sources.incois_warnings import CURRENTS_URL, IST, WAVES_URL, parse_message, parse_part
from marine.tools import RiskQuery, ToolContext, assess_sailing_risk
from marine.tools.hazards import HazardQuery, check_hazards

SAVED = json.loads(
    (Path(__file__).parent / "fixtures" / "incois_sea_warnings_2026-12-26.json").read_text(
        encoding="utf-8"
    )
)
KOCHI, KANYAKUMARI, PARADIP = (9.97, 76.28), (8.08, 77.55), (20.26, 86.67)
DAWN = datetime(2026, 12, 27, 5, tzinfo=IST)


def answers(monkeypatch, waves=None, currents=None, now=None):
    """Serve these payloads (or an HTTP status) from the two real addresses."""
    waves = SAVED["waves"] if waves is None else waves
    currents = SAVED["currents"] if currents is None else currents

    def handler(request):
        got = {WAVES_URL: waves, CURRENTS_URL: currents}.get(str(request.url))
        if got is None:
            return httpx.Response(404)
        return httpx.Response(got) if isinstance(got, int) else httpx.Response(202, json=got)

    monkeypatch.setattr(
        base, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    if now:
        monkeypatch.setattr(incois_warnings, "_utcnow", lambda: now)


def with_level(level: str, district: str, key="SSAJson", **fields) -> dict:
    """The saved wave answer with one row, for `district`, at `level`."""
    row = next(r for r in json.loads(SAVED["waves"]["SSAJson"]) if r["District"] == "ERNAKULAM")
    kind = {"SSAJson": "SWELL SURGE", "HWAJson": "HIGH WAVE"}[key]
    row = {**row, "District": district, "Alert": f"{kind} {level}", **fields}
    return {**SAVED["waves"], "HWAJson": "[]", "SSAJson": "[]", key: json.dumps([row])}


def no_currents() -> dict:
    return {**SAVED["currents"], "CurrentsJson": "[]"}


async def checked(at, start=DAWN, hours=7):
    ctx = ToolContext()
    q = dict(lat=at[0], lon=at[1], start=start, end=start + timedelta(hours=hours))
    res = await check_hazards(ctx, HazardQuery(**q))
    v = assess_sailing_risk(ctx, RiskQuery(**q))
    p = next(p for p in v.parameters if p.parameter == "sea_warnings")
    return ctx, [x for x in res.lines if x.startswith("sea warning")], p, v


# -- reading the feed ----------------------------------------------------------------------------


def test_the_times_and_the_highest_values_are_read_from_the_text():
    rows = {r["District"]: r for r in json.loads(SAVED["currents"]["CurrentsJson"])}
    m = parse_message(rows["KANNIYAKUMARI"]["Message"])
    assert m["start"] == datetime(2026, 12, 26, 16, tzinfo=IST)
    assert m["end"] == datetime(2026, 12, 28, 19, tzinfo=IST)
    assert m["speed_ms"] == 0.9 and "height_m" not in m
    _, swell = parse_part(SAVED["waves"], "swell surge")
    n = next(n for n in swell if n.district == "MINICOY")
    assert (n.level, n.height_m, n.period_s, n.speed_ms) == ("WATCH", 0.6, 15.0, None)
    # The wording INCOIS uses for high waves, as reprinted in IMD's fishermen's bulletins.
    high = parse_message("High waves in the range of 3.6 - 3.7 meters are forecasted during ...")
    assert high["height_m"] == 3.7 and high["start"] is None


@pytest.mark.parametrize(
    "payload",
    [{}, {"LatestSSADate": "20261226"}, {"LatestSSADate": "soon", "SSAJson": "[]"}]
    + [{"LatestSSADate": "20261226", "SSAJson": x} for x in ("", "{}", "null", '["x"]')],
)
def test_a_changed_shape_is_an_error_and_never_no_warnings(payload):
    with pytest.raises(ValueError):
        parse_part(payload, "swell surge")


async def test_an_old_list_does_not_count_as_nothing_in_force(monkeypatch):
    # The currents list is dated a day behind: still good the next afternoon, not two days on.
    answers(monkeypatch, now=datetime(2026, 12, 27, 15, tzinfo=IST))
    assert (await incois_warnings.fetch_sea_warnings()).missing == {}
    answers(monkeypatch, now=datetime(2026, 12, 28, 15, tzinfo=IST))
    feed = await incois_warnings.fetch_sea_warnings()
    assert feed.missing == {"ocean current": "last issued on 25 Dec 2026"}
    answers(monkeypatch, now=datetime(2027, 1, 5, 15, tzinfo=IST))
    with pytest.raises(SourceUnavailable):
        await incois_warnings.fetch_sea_warnings()


async def test_a_saved_copy_holds_overnight_but_not_for_days(monkeypatch):
    answers(monkeypatch)
    assert (await incois_warnings.fetch_sea_warnings()).outcome.provenance == "live"
    urls = (incois_warnings.WAVES_URL, incois_warnings.CURRENTS_URL)
    saved = {u: base.cache_read(u)[0] for u in urls}
    answers(monkeypatch, 503, 503)

    def saved_hours_ago(hours):
        for url, payload in saved.items():
            base.cache_write(url, payload, incois_warnings._utcnow() - timedelta(hours=hours))

    saved_hours_ago(11)
    feed = await incois_warnings.fetch_sea_warnings()
    assert feed.outcome.provenance == "stale_cache" and len(feed.notices) == 7
    with pytest.raises(SourceUnavailable, match="no copy newer than 12 h"):
        saved_hours_ago(13)
        await incois_warnings.fetch_sea_warnings()


# -- whose warning is it? ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "at, first",
    [
        (KOCHI, "ERNAKULAM"),
        ((20.90, 70.37), "GIR SOMNATH"),  # Veraval: our own list still says Junagadh
        ((13.09, 80.29), "CHENNAI"),
        (PARADIP, "JAGATSINGHAPUR"),
        ((11.62, 92.73), "PORT BLAIR"),
        ((9.29, 79.31), "RAMANATHAPURAM"),
        ((9.97, 76.00), "ERNAKULAM"),  # 30 km out at sea
    ],
)
def test_a_place_belongs_to_the_area_it_lies_in(at, first):
    assert areas_at(*at)[0].name == first


def test_a_harbour_at_the_edge_of_a_district_gets_both_and_mid_ocean_none():
    assert [a.name for a in areas_at(*KANYAKUMARI)] == ["KANNIYAKUMARI", "TIRUNELVELI"]
    assert areas_at(12.0, 85.0) == []
    assert len(known_areas()) == 89


# -- the three levels ----------------------------------------------------------------------------


@pytest.mark.parametrize("vessel", list(VesselClass))
@pytest.mark.parametrize("value, level", [(None, 0), (1, 0), (2, 1), (3, 2)])
def test_the_rule_agreed_for_each_level(vessel, value, level):
    x = RiskInputs(wave_height_m=0.5, wave_period_s=8, wind_kt=5, visibility_km=10)
    x.sea_warnings_checked, x.sea_warning_level = True, value
    x.cyclone_data_available, x.weather_code = True, 1
    assert evaluate(x, vessel).level == [Level.GO, Level.CAUTION, Level.NO_GO][level]


def test_a_warning_never_makes_a_verdict_milder():
    for wave in (0.5, 1.7, 3.0):
        x = RiskInputs(wave_height_m=wave, wave_period_s=8, wind_kt=5, visibility_km=10)
        before = evaluate(x).level
        for value in (None, 1, 2, 3):
            x.sea_warnings_checked, x.sea_warning_level = True, value
            assert evaluate(x).level >= before


@pytest.mark.parametrize("key, kind", [("SSAJson", "swell surge"), ("HWAJson", "high wave")])
@pytest.mark.parametrize(
    "level, verdict", [("WATCH", Level.GO), ("ALERT", Level.CAUTION), ("WARNING", Level.NO_GO)]
)
async def test_a_level_reaches_the_engine_with_its_evidence(monkeypatch, key, kind, level, verdict):
    answers(monkeypatch, with_level(level, "ERNAKULAM", key), no_currents())
    ctx, lines, p, v = await checked(KOCHI)
    assert p.level == verdict and v.level >= verdict
    assert len(lines) == 1 and f"INCOIS {kind} {level} for Ernakulam" in lines[0]
    assert ("no action yet" in lines[0]) == (level == "WATCH")
    seen = ctx.ledger.get(p.evidence[0])
    assert seen.variable == "sea_warning_level" and seen.source == "incois/sea_warnings"
    assert (f"INCOIS {kind} {level} for Ernakulam" in v.reasons) == (level != "WATCH")
    # Two places are graded, but it is one warning: no place is added to it.
    assert not any("INCOIS" in r and "—" in r for r in v.reasons)


async def test_the_same_warning_elsewhere_or_at_another_time_does_not_count(monkeypatch):
    over = "are forecasted during 17:30 hours on 26-12-2026 to 02:30 hours on 27-12-2026."
    for at, fields in ((PARADIP, {}), (KOCHI, {"Message": over})):
        answers(monkeypatch, with_level("WARNING", "ERNAKULAM", **fields), no_currents())
        base.CACHE_DIR.joinpath("x").parent.mkdir(exist_ok=True)
        for f in base.CACHE_DIR.glob("*.json"):
            f.unlink()  # the test's own folder: the second answer must not come from the first
        _, lines, p, _ = await checked(at)
        assert p.level == Level.GO and p.value is None
        assert "INCOIS has no high wave" in lines[0]
    # Issued on the 26th, reaching the 28th: about the 30th it can say nothing yet.
    _, lines, p, _ = await checked(KOCHI, DAWN + timedelta(days=3))
    assert "none can cover this window yet" in lines[0] and p.level == Level.GO


async def test_the_highest_level_of_two_neighbours_is_the_one_reported(monkeypatch):
    answers(monkeypatch, with_level("ALERT", "TIRUNELVELI"))
    ctx, lines, p, _ = await checked(KANYAKUMARI)
    assert p.level == Level.CAUTION and "ALERT for Tirunelveli" in lines[0]
    assert "ocean current WATCH for Kanniyakumari, current up to 0.9 m/s" in lines[1]
    assert ctx.ledger.series("sea_warnings_in_force")[0].value == 2


# -- what cannot be read is said, never taken as harmless --------------------------------------


@pytest.mark.parametrize(
    "waves, currents, why",
    [
        (503, 503, "HTTP 503"),
        (503, None, "swell surge: HTTP 503"),
        (with_level("WATCH", "MINICOY"), 503, "ocean current: HTTP 503"),
        ({"message": "moved"}, None, "unexpected shape"),
        (with_level("LEVEL 4", "ERNAKULAM"), None, "no readable level"),
        (with_level("WARNING", "KOCHI TALUK"), None, "unknown area"),
    ],
)
async def test_a_check_that_is_not_complete_is_a_gap(monkeypatch, waves, currents, why):
    answers(monkeypatch, waves, no_currents() if currents is None else currents)
    ctx, lines, p, v = await checked(KOCHI)
    assert p.status == "missing" and not any("INCOIS has no" in x for x in lines)
    gap = next(m for m in ctx.ledger.missing if m.variable == "sea_warnings")
    assert why in gap.reason and any(g.startswith("sea_warnings:") for g in v.data_gaps)


async def test_an_unknown_area_in_another_state_is_no_gap_here(monkeypatch):
    odd = with_level("WARNING", "NEW DISTRICT", STATE="GUJARAT")
    answers(monkeypatch, odd, no_currents())
    assert (await checked(KOCHI))[2].status == "evaluated"
    assert (await checked((20.90, 70.37)))[2].status == "missing"


async def test_a_warning_counts_although_its_times_or_another_list_cannot_be_read(monkeypatch):
    answers(monkeypatch, with_level("WARNING", "ERNAKULAM", Message="Stay ashore."), 503)
    ctx, lines, p, v = await checked(KOCHI)
    assert p.level == v.level == Level.NO_GO
    assert lines == ["sea warning check: INCOIS swell surge WARNING for Ernakulam"]
    assert any(m.variable == "sea_warnings" for m in ctx.ledger.missing)


async def test_far_from_every_coast_the_check_says_so(monkeypatch):
    answers(monkeypatch)
    ctx, lines, p, _ = await checked((12.0, 85.0))
    assert p.status == "missing" and lines == []
    assert "too far" in next(m for m in ctx.ledger.missing if m.variable == "sea_warnings").reason


# -- the answer ----------------------------------------------------------------------------------

LINES = [
    "sea warning check: INCOIS high wave WARNING for Gir Somnath, waves up to 3.7 m, "
    "from 17:30 IST 27 Dec, until 23:30 IST 28 Dec",
    "sea warning check: INCOIS swell surge WATCH for Kasaragod, Kannur, swell up to 0.6 m, "
    "period up to 15 s, until 23:30 IST 28 Dec; INCOIS asks for no action yet, only to check again",
    "sea warning check: INCOIS ocean current ALERT for West & Landfall Island, current up to "
    "1.1 m/s, until 19:00 IST 28 Dec",
    "sea warning check: INCOIS swell surge WARNING for Ernakulam",
    "sea warning check: INCOIS warns about 2 days ahead; none can cover this window yet",
    "sea warning check: INCOIS has no high wave, swell surge or ocean current warning for this "
    "coast in the window",
]


@pytest.mark.parametrize("lang", ["ta", "hi", "ml"])
@pytest.mark.parametrize("line", LINES)
def test_every_line_is_translated_with_its_numbers_and_level(lang, line):
    out = Localizer(lang).hazard(line)
    assert "sea warning check" not in out and "up to" not in out and "until" not in out
    for n in ("3.7", "0.6", "15", "1.1", "17:30 IST 27 Dec", "23:30 IST 28 Dec"):
        assert (n in out) == (n in line)
    for level in ("WATCH", "ALERT", "WARNING"):
        assert (level in out) == (level in line)


@pytest.mark.parametrize("lang", ["ta", "hi", "ml"])
def test_the_reason_is_translated(lang):
    out = Localizer(lang).reason("INCOIS swell surge WARNING for Ernakulam")
    assert "Ernakulam" in out and W[lang]["WARNING"] in out and W[lang]["swell surge"] in out


@pytest.mark.parametrize(
    "q",
    [
        "Is it safe to go out from Kochi tomorrow morning?",
        "நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?",
        "क्या कल सुबह कोच्चि से समुद्र में जाना सुरक्षित है?",
        "നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?",
    ],
)
async def test_a_warning_turns_the_whole_answer_to_do_not_sail(monkeypatch, live_from_snapshot, q):
    async def feed(now=None):
        _, rows = parse_part(with_level("WARNING", "ERNAKULAM"), "swell surge")
        out = base.FetchOutcome({}, "live", datetime.now(UTC), 5)
        return incois_warnings.SeaNoticeFeed(rows, {}, DAWN.date(), out)

    monkeypatch.setattr(incois_warnings, "fetch_sea_warnings", feed)
    r = await ask(q, llm=None)
    answer = r["answer"]
    assert r["verdict"].level == Level.NO_GO and answer.verdict == "DO NOT SAIL"
    assert "WARNING" in answer.text and "28 Dec" in answer.text and answer.verification.ok


@pytest.mark.parametrize(
    "q",
    [
        "Is there any warning for Kochi today?",
        "any INCOIS alert near Kochi",
        "Is kallakkadal expected at Kochi tomorrow?",
        "கொச்சியில் ஏதாவது எச்சரிக்கை உள்ளதா?",
        "क्या कोच्चि के लिए कोई चेतावनी है?",
        "കൊച്ചിയിൽ മുന്നറിയിപ്പ് ഉണ്ടോ?",
    ],
)
async def test_a_question_about_warnings_is_understood_as_one(q):
    plan = (await ask(q, llm=None))["plan"]
    assert plan.about_storms and plan.intent == Intent.CONDITIONS
    assert plan.location and plan.location.name == "Kochi"


def test_a_word_in_russian_letters_is_rejected():
    b = Brief(intent=Intent.SAFETY, language="ta", location="Kochi", verdict="DO NOT SAIL")
    ok = "கடலுக்குப் போக வேண்டாம். INCOIS (WARNING)."
    assert verify(ok, b).ok
    seen = verify(ok + " மீன்பிடி зоныகள்", b)  # the model's own words, 26 December 2026
    assert not seen.ok and "foreign script" in seen.contradiction


def test_a_reply_may_write_the_month_in_its_own_language():
    b = Brief(intent=Intent.SAFETY, language="hi", location="Kochi", verdict="DO NOT SAIL")
    b.hazards = LINES[:1]
    assert "23:30 IST 28 Dec" in brief_text(b) and "3.7" in template_answer(b)
    assert not verify("समुद्र में न जाएँ. लहरें 4.7 मीटर तक", b).ok
    assert fast_plan("Is it safe off Kochi tomorrow?").about_storms is False


@pytest.mark.parametrize("lang", ["ta", "hi", "ml", "en", "te"])
def test_the_model_is_given_the_checks_in_the_askers_language(lang):
    """From the English lines it wrote "INCOIS has issued a (WATCH)" without saying of what, and
    "there is no lightning warning" where it was too early for one (live, 2027-01-02)."""
    lines = [
        LINES[1],
        "lightning check: official warnings are issued only a few hours ahead; none can "
        "cover this window yet",
    ]
    b = Brief(language=lang, intent=Intent.SAFETY, location="Kochi", verdict="GO", hazards=lines)
    text = brief_text(b)
    for line in lines:
        ours = Localizer(lang).hazard(line) if lang in ("ta", "hi", "ml") else line
        assert ours in text and (line in text) == (ours == line)
