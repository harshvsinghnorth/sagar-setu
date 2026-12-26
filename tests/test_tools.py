"""Tool belt tests. Network is stubbed: `offline` makes every request fail so the chain must
answer from the committed snapshot; `live_from_snapshot` serves snapshot payloads as if
they were live. Neither test touches the real internet."""

import json
import re
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from marine.config import SNAPSHOT_DIR
from marine.fixtures import GULF_OF_MANNAR, HARBOURS, KNOWN_PORTS
from marine.risk.thresholds import Level, VesselClass
from marine.sources import base
from marine.tools import (
    LocationQuery,
    Point,
    RiskQuery,
    ToolContext,
    get_pfz_advisory,
    named_window,
    resolve_location,
    safety_briefing,
)

MANIFEST = json.loads((SNAPSHOT_DIR / "manifest.json").read_text(encoding="utf-8"))
SNAP_DAY = datetime.fromisoformat(MANIFEST["created_at"]).astimezone(UTC)


def _client_with(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=2.0)


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """Every request raises ConnectError; cache dir is empty → snapshot is the only way."""

    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(base, "client", lambda: _client_with(handler))
    base._inflight.clear()


@pytest.fixture
def live_from_snapshot(monkeypatch, tmp_path):
    """Serve the Kochi snapshot payloads as 200s so provenance is 'live'."""

    def handler(request):
        host = request.url.host
        key = {
            "marine-api.open-meteo.com": "open_meteo_marine",
            "api.open-meteo.com": "open_meteo_weather",
            "coastwatch.noaa.gov": "noaa_viirs_chl",
        }.get(host)
        if host == "incois.gov.in":
            return httpx.Response(
                200,
                json=json.loads(
                    (SNAPSHOT_DIR / "incois_pfz_lines.json").read_text(encoding="utf-8")
                ),
            )
        if key is None:
            return httpx.Response(404)
        # Off Kochi the coast is at 76.2 E: a request further west is for the sea 30 km out.
        lon = request.url.params.get("longitude", "")
        at_sea = lon.replace(".", "").isdigit() and float(lon) < 76.1
        point = "kochi_offshore" if at_sea else "kochi"
        return httpx.Response(
            200,
            json=json.loads((SNAPSHOT_DIR / point / f"{key}.json").read_text(encoding="utf-8")),
        )

    monkeypatch.setattr(base, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(base, "client", lambda: _client_with(handler))
    base._inflight.clear()


def snapshot_window():
    """A morning window the snapshot actually covers (day after the snapshot was taken)."""
    return named_window("tomorrow", "morning", now=SNAP_DAY)


# -- location resolver --------------------------------------------------------------------------


def test_resolve_harbour_exact():
    r = resolve_location(LocationQuery(name="Kochi"))
    assert r and r.match == "harbour" and (r.lat, r.lon) == HARBOURS["kochi"]


def test_resolve_landing_centre_with_sector():
    r = resolve_location(LocationQuery(name="Vypeen"))
    assert r and r.match == "landing_centre" and r.sector_id == "SEC005"


def test_resolve_fuzzy_spelling():
    r = resolve_location(LocationQuery(name="neendakra"))
    assert r and r.name == "Neendakara" and r.match == "fuzzy"


@pytest.mark.parametrize(
    "asked, lat",
    [
        ("Kollam", 8.88),  # the data's own "Kollam" is a Kozhikode landing centre at 11.45 N
        ("Vypin", 9.97),
        ("Colachel", 8.17),
        ("Thiruvananthapuram", 8.38),
        ("Goa", 15.49),
    ],
)
def test_everyday_names_reach_the_right_landing_centre(asked, lat):
    r = resolve_location(LocationQuery(name=asked))
    assert r and r.score == 1.0 and abs(r.lat - lat) < 0.05, r


def test_pondicherry_alias_still_works_both_ways():
    for name in ("Pondicherry", "Puducherry"):
        r = resolve_location(LocationQuery(name=name))
        assert r and abs(r.lat - 11.91) < 0.05


def test_resolve_unknown_is_none_not_a_guess():
    assert resolve_location(LocationQuery(name="Atlantis")) is None


# -- windows ---------------------------------------------------------------------------------------


def test_named_window_tomorrow_morning_is_ist():
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)
    s, e = named_window("tomorrow", "morning", now=now)
    assert s == datetime(2026, 9, 15, 23, 30, tzinfo=UTC)  # 05:00 IST on the 16th
    assert e - s == timedelta(hours=7)


def test_named_window_today_rolls_forward_if_already_past():
    now = datetime(2026, 9, 15, 12, 0, tzinfo=UTC)  # 17:30 IST
    s, _ = named_window("today", "morning", now=now)
    assert s.astimezone(UTC).day == 15 and s.hour == 23  # tomorrow's morning


def test_now_is_the_next_hours_even_across_midnight():
    now = datetime(2026, 9, 15, 10, 50, tzinfo=UTC)  # 16:20 IST
    s, e = named_window("today", "now", now=now)
    assert s == datetime(2026, 9, 15, 10, 30, tzinfo=UTC) and e - s == timedelta(hours=6)
    late = datetime(2026, 9, 15, 17, 0, tzinfo=UTC)  # 22:30 IST
    s, e = named_window("today", "now", now=late)
    assert s <= late < e and e - s == timedelta(hours=6)
    assert named_window("tomorrow", "now", now=now) == named_window("tomorrow", "morning", now=now)


# -- safety briefing offline -----------------------------------------------------------------------


async def test_offline_briefing_answers_from_snapshot_and_says_so(offline):
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = HARBOURS["kochi"]
    brief = await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))
    v = brief.verdict
    assert v.status == "verdict"
    assert v.level in (Level.GO, Level.CAUTION, Level.NO_GO)
    assert ctx.ledger.degraded()
    hs = next(p for p in v.parameters if p.parameter == "wave_height")
    obs = ctx.ledger.get(hs.evidence[0])
    assert obs.provenance == "snapshot"
    assert obs.confidence == 0.5
    assert "snapshot" in obs.note
    assert ctx.ledger.sources()["open_meteo/marine"] == "snapshot"


async def test_offline_another_harbours_forecast_is_never_borrowed(offline):
    """It used to be, however far: Kakinada was answered GO from Chennai's sea, 496 km away."""
    ctx = ToolContext()
    s, e = snapshot_window()
    brief = await safety_briefing(ctx, RiskQuery(lat=15.5, lon=73.7, start=s, end=e))  # off Goa
    v = brief.verdict
    assert v.status == "insufficient_data" and v.level >= Level.CAUTION
    assert not ctx.ledger.series("significant_wave_height")
    why = next(m.reason for m in ctx.ledger.missing if m.variable == "significant_wave_height")
    assert "the nearest saved copy is for Karwar" in why and "too far to use (limit 25 km)" in why
    assert v.reasons[0].startswith("no forecast for this place: the weather service could not be")
    assert v.reasons[0].endswith("km away, too far to use") and "Karwar" in v.reasons[0]


async def test_offline_every_major_harbour_has_its_own_copy(offline):
    s, e = snapshot_window()
    for name, (lat, lon) in {**HARBOURS, **KNOWN_PORTS}.items():
        ctx = ToolContext()
        v = (await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))).verdict
        assert v.status == "verdict" and len(v.places) == 2, name
        for var in ("significant_wave_height", "offshore_wave_height"):
            note = ctx.ledger.series(var)[0].note
            assert int(re.search(r"snapshot point, (\d+) km away", note)[1]) <= 25, (name, note)


async def test_offline_pfz_from_snapshot(offline):
    ctx = ToolContext()
    lat, lon = HARBOURS["kochi"]
    r = await get_pfz_advisory(ctx, Point(lat=lat, lon=lon))
    assert r.source_status == "snapshot"
    assert r.zones and r.zones[0].state == "KERALA"
    d = next(o for o in r.observations if o.variable == "pfz_distance_km")
    assert d.confidence == 0.5 and d.provenance == "snapshot"


# -- safety briefing 'live' ------------------------------------------------------------------------


async def test_live_briefing_has_full_ledger_and_evidence_links(live_from_snapshot):
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = HARBOURS["kochi"]
    brief = await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))
    v = brief.verdict
    assert not ctx.ledger.degraded()
    assert {
        "significant_wave_height",
        "wave_period",
        "wind_speed",
        "wind_gust",
        "visibility",
        "cape",
        "weather_code",
    } <= ctx.ledger.variables()
    for p in v.parameters:
        for oid in p.evidence:
            assert ctx.ledger.get(oid) is not None
    # every evaluated value is a ledger value (what the verifier will enforce later)
    for p in v.parameters:
        if p.status == "evaluated" and p.parameter in ("wave_height", "wind", "visibility"):
            assert p.value in ctx.ledger.values()
    assert any("cyclone" in g for g in v.data_gaps)
    assert brief.elapsed_ms < 1000


async def test_live_briefing_uses_worst_value_in_window(live_from_snapshot):
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = HARBOURS["kochi"]
    brief = await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))

    def both(near: str, far: str) -> list[float]:
        return [o.value for v in (near, far) for o in ctx.ledger.series(v, s, e)]

    # The worst hour at the worse of the two places.
    hs = next(p for p in brief.verdict.parameters if p.parameter == "wave_height")
    assert hs.value == max(both("significant_wave_height", "offshore_wave_height"))
    vis = next(p for p in brief.verdict.parameters if p.parameter == "visibility")
    assert vis.value == min(both("visibility", "offshore_visibility"))


async def test_offline_the_far_place_is_answered_from_its_own_copy(offline):
    """Falling to the harbour's copy would quietly bring back the kinder, sheltered reading."""
    ctx = ToolContext()
    s, e = snapshot_window()
    for name in HARBOURS:
        lat, lon = HARBOURS[name]
        ctx = ToolContext()
        v = (await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))).verdict
        assert [p.where for p in v.places][0] == "near the shore" and len(v.places) == 2, name
        assert v.level >= max(p.level for p in v.places)
        for var in ("offshore_wave_height", "offshore_wind_speed"):
            o = ctx.ledger.series(var)[0]
            assert f"({name}_offshore snapshot point, 0 km away)" in o.note, o.note
            assert o.distance_km == 30.0 and o.provenance == "snapshot"


async def test_no_forecast_for_the_far_place_is_never_go(live_from_snapshot, monkeypatch):
    from marine.geo.offshore import offshore_point
    from marine.sources.base import SourceChain, SourceUnavailable

    lat, lon = HARBOURS["kochi"]
    far, real = offshore_point(lat, lon), SourceChain.fetch

    async def fetch(self, q):
        if (q.lat, q.lon) == (far.lat, far.lon):
            raise SourceUnavailable("ConnectError")
        return await real(self, q)

    monkeypatch.setattr(SourceChain, "fetch", fetch)
    ctx = ToolContext()
    s, e = snapshot_window()
    v = (await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))).verdict
    assert v.level >= Level.CAUTION and v.status == "insufficient_data"
    assert any(g.startswith("offshore_conditions") for g in v.data_gaps)
    assert any(m.variable == "offshore_conditions" for m in ctx.ledger.missing)


async def test_a_boat_already_at_sea_is_graded_where_it_is(live_from_snapshot):
    ctx = ToolContext()
    s, e = snapshot_window()
    v = (await safety_briefing(ctx, RiskQuery(lat=9.9, lon=75.6, start=s, end=e))).verdict
    assert v.places == [] and v.status == "verdict"
    assert not any("offshore" in x for x in ctx.ledger.variables())


def test_wind_is_never_asked_for_over_land():
    """Without this the forecast API answers a coastal point from a land cell, where the summer
    wind was a third to a half lighter than satellites measured (BUILD_LOG Step 50)."""
    from marine.sources.base import PointQuery
    from marine.sources.open_meteo import OpenMeteoWeather

    s, e = snapshot_window()
    assert "cell_selection=sea" in OpenMeteoWeather().url(PointQuery(lat=9, lon=76, start=s, end=e))


async def test_gulf_of_mannar_heading_east_is_no_go_regardless_of_sea_state(live_from_snapshot):
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = GULF_OF_MANNAR
    brief = await safety_briefing(
        ctx,
        RiskQuery(
            lat=lat,
            lon=lon,
            start=s,
            end=e,
            heading_deg=90,
            speed_kt=8,
            vessel=VesselClass.MECHANISED,
        ),
    )
    v = brief.verdict
    assert v.level == Level.NO_GO
    b = next(p for p in v.parameters if p.parameter == "boundary")
    assert "Sri Lanka - India" in b.reason and b.level == Level.NO_GO
    assert ctx.ledger.series("boundary_crossing_min")[0].value == b.value


async def test_gulf_of_mannar_heading_west_boundary_is_go(live_from_snapshot):
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = GULF_OF_MANNAR
    brief = await safety_briefing(
        ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e, heading_deg=270, speed_kt=8)
    )
    b = next(p for p in brief.verdict.parameters if p.parameter == "boundary")
    assert b.level == Level.GO


async def test_concurrent_same_url_fetches_share_one_request(live_from_snapshot, monkeypatch):
    calls = {"n": 0}
    real = base._network

    async def counting(url, now, timeout_s=None):
        calls["n"] += "open-meteo" in url  # the hazard feeds are separate requests
        return await real(url, now, timeout_s)

    monkeypatch.setattr(base, "_network", counting)
    ctx = ToolContext()
    s, e = snapshot_window()
    lat, lon = HARBOURS["kochi"]
    await safety_briefing(ctx, RiskQuery(lat=lat, lon=lon, start=s, end=e))
    # One marine and one weather request for each of the two places — not two weather each.
    assert calls["n"] == 4


@pytest.mark.parametrize(
    "name,expected",
    [
        ("இராமேஸ்வரத்தில்", "Rameswaram"),  # Tamil, locative suffix
        ("கொச்சியில் இருந்து", "Kochi"),
        ("वेरावल से", "Veraval"),  # Hindi, "from Veraval"
        ("पारादीप", "Paradip"),
        ("കൊച്ചി", "Kochi"),  # Malayalam
    ],
)
def test_resolve_indic_script_names_deterministically(name, expected):
    r = resolve_location(LocationQuery(name=name))
    assert r is not None and r.name == expected
