"""Running on a small free server: shortcuts that must not change a result, limits that must not
cost anyone a verdict, and wording that is reused only while every fact is the same."""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime

import numpy as np
import pytest
import shapely
from fastapi.testclient import TestClient

from marine import api, config
from marine.agents import reuse
from marine.config import SNAPSHOT_DIR, STATIC_DIR
from marine.fixtures import HARBOURS, KNOWN_PORTS
from marine.geo import boundaries, stored
from marine.geo.geodesy import LocalPlane
from marine.geo.pfz import nearest_zones
from marine.geo.route import _km_to_boundary, _nearest_index, route_bbox
from marine.graph import ask
from marine.limits import DAY, HOUR, MINUTE, Limits
from marine.sources import base
from marine.sources.incois_pfz import parse_zones
from marine.tools import ToolContext

PORTS = {**HARBOURS, **KNOWN_PORTS}

# -- shortcuts -------------------------------------------------------------------------------------


@pytest.mark.parametrize("max_km", [20.0, 150.0, 400.0])
def test_skipping_far_fishing_zones_loses_none(max_km):
    zones = parse_zones(json.loads((SNAPSHOT_DIR / "incois_pfz_lines.json").read_text("utf-8")))
    every = [replace(z, box=None) for z in zones]  # without a box nothing is skipped
    found = 0
    for lat, lon in PORTS.values():
        quick = nearest_zones(lat, lon, zones, k=50, max_km=max_km)
        assert quick == nearest_zones(lat, lon, every, k=50, max_km=max_km)
        found += len(quick)
    assert found


@pytest.mark.parametrize("port", ["rameswaram", "veraval", "paradip", "port_blair", "kochi"])
def test_the_border_index_gives_the_same_distances(port):
    lat, lon = PORTS[port]
    south, west, north, east = route_bbox((lat, lon), (lat - 0.4, lon + 0.3))
    lons, lats = np.meshgrid(np.linspace(west, east, 25), np.linspace(south, north, 25))
    plane = LocalPlane(lat, lon)
    pts = shapely.points(plane.to_xy_array(np.column_stack([lons.ravel(), lats.ravel()])))
    lines = shapely.multilinestrings(
        [shapely.linestrings(plane.to_xy_array(b.coords)) for b in boundaries.load_imbl()]
    )
    np.testing.assert_allclose(_km_to_boundary(plane, pts), shapely.distance(pts, lines), atol=1e-9)


def test_the_nearest_cell_is_found_by_arithmetic_as_by_search():
    rng = np.random.default_rng(1)
    for _ in range(300):
        axis = np.arange(rng.uniform(5, 90), 95, 0.02)[: rng.integers(1, 90)]
        for x in [*rng.uniform(axis[0] - 1, axis[-1] + 1, 8), axis[0], axis[-1]]:
            assert _nearest_index(axis, x) == int(np.argmin(np.abs(axis - x)))


def test_a_stored_shape_is_the_same_shape_and_follows_its_source(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path)
    source = STATIC_DIR / "india_eez_land_union.geojson"
    first = stored.stored("x", source, lambda: shapely.box(0.1, 0.2, 1.0 / 3.0, 1))
    never = stored.stored("x", source, lambda: pytest.fail("was stored already"))
    assert shapely.equals_exact(first, never, tolerance=0)
    os.utime(tmp_path / "x.wkb", (0, 0))  # older than its source now
    assert stored.stored("x", source, lambda: shapely.box(5, 5, 6, 6)).bounds == (5, 5, 6, 6)
    (tmp_path / "x.wkb").write_bytes(b"damaged")
    assert stored.stored("x", source, lambda: shapely.box(7, 7, 8, 8)).bounds == (7, 7, 8, 8)


def test_a_cached_file_is_parsed_once_and_again_when_it_changes():
    now = datetime.now(UTC)
    base.cache_write("https://x/a", {"n": 1}, now)
    first = base.cache_read("https://x/a")[0]
    assert base.cache_read("https://x/a")[0] is first
    path = base._cache_path("https://x/a")
    path.write_text(json.dumps({"fetched_at": now.isoformat(), "payload": {"n": 2}}), "utf-8")
    os.utime(path, (1, 1))
    assert base.cache_read("https://x/a")[0] == {"n": 2}
    path.unlink()
    assert base.cache_read("https://x/a") is None


# -- limits ----------------------------------------------------------------------------------------


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def test_a_flood_is_turned_away_and_only_from_where_it_comes():
    clock = Clock()
    lim = Limits(clock)
    assert [lim.ask("a") for _ in range(lim.per_minute)] == ["ok"] * lim.per_minute
    assert lim.ask("a") == "too_many" and lim.ask("b") == "ok"
    clock.now += MINUTE
    assert lim.ask("a") == "ok"


def test_past_the_hour_and_the_day_the_answer_comes_without_the_model():
    clock = Clock()
    lim = Limits(clock)
    lim.per_minute = 10**6
    for _ in range(lim.with_model_per_hour):
        assert lim.ask("a") == "ok"
    assert lim.ask("a") == "without_model"
    clock.now += HOUR
    assert lim.ask("a") == "ok"
    lim.with_model_per_day_all = len(lim._all)
    assert lim.ask("someone else") == "without_model"
    clock.now += DAY
    assert lim.ask("someone else") == "ok"


def _post(client, q, **headers):
    r = client.post("/ask", json={"query": q, "llm": "none"}, headers=headers)
    if r.status_code != 200:
        return r.status_code, None
    block = next(b for b in r.text.split("\n\n") if b.startswith("event: result"))
    return 200, json.loads(block.split("data: ", 1)[1])


def test_over_the_limit_there_is_still_a_verdict(live_from_snapshot, monkeypatch):
    lim = Limits()
    lim.per_minute, lim.with_model_per_hour = 2, 1
    monkeypatch.setattr(api, "limits", lim)
    monkeypatch.setattr(api.settings, "open_to_all", True)
    q = "Is it safe from Kochi tomorrow?"
    with TestClient(api.app) as c:
        (_, one), (_, two), (code, _) = (_post(c, q) for _ in range(3))
        assert _post(c, q, **{"x-forwarded-for": "203.0.113.9, 10.0.0.1"})[0] == 200
    assert (one["limited"], two["limited"], code) == (False, True, 429)
    assert one["verdict"]["label"] == two["verdict"]["label"]


def test_at_home_nothing_is_counted(live_from_snapshot, monkeypatch):
    monkeypatch.setattr(api, "limits", None)
    monkeypatch.setattr(api.settings, "open_to_all", False)
    with TestClient(api.app) as c:
        assert _post(c, "Is there a fishing ban at Kochi?")[0] == 200


# -- reuse -----------------------------------------------------------------------------------------


class Counted:
    """A model that may be reused, and counts how often it is really asked."""

    name, reuse = "counted", True

    def __init__(self):
        self.read = self.written = 0

    async def complete(self, *a, **k):
        self.read += 1
        return json.dumps(
            {"language": "en", "english_query": "how is it off Kochi", "intent": "conditions",
             "location_name": "Kochi"}
        )  # fmt: skip

    async def stream(self, *a, **k):
        self.written += 1
        yield "The sea off Kochi is as the numbers on the screen say."


async def test_the_same_question_with_the_same_facts_asks_the_model_once(live_from_snapshot):
    llm, q = Counted(), "how do things look for Kochi pls?"
    first = await ask(q, llm=llm, ctx=ToolContext())
    second = await ask(q, llm=llm, ctx=ToolContext())
    assert (llm.read, llm.written) == (1, 1)
    assert second["answer"].text == first["answer"].text and second["answer"].verification.ok
    assert second["ctx"].ledger is not first["ctx"].ledger  # the data was looked up again
    await ask("and how do they look for Kochi now?", llm=llm, ctx=ToolContext())
    assert llm.read == 2


async def test_a_changed_fact_is_worded_anew(live_from_snapshot):
    llm = Counted()
    out = await ask("how do things look for Kochi pls?", llm=llm, ctx=ToolContext())
    from marine.agents.synthesis import synthesize

    b = out["brief"].model_copy(deep=True)
    await synthesize(llm, b)
    assert llm.written == 1
    b.conditions = [c.replace("wave height", "wave height ~", 1) for c in b.conditions]
    await synthesize(llm, b)
    assert llm.written == 2


def test_only_what_says_nothing_about_the_sea_is_ignored():
    a = "- waves 1.2 m [obs_0012; open_meteo/marine; for 06:00 IST; fetched 14 min ago; current]"
    b = a.replace("obs_0012", "obs_0040").replace("14 min", "15 min")
    assert reuse.facts(a) == reuse.facts(b)
    for other in ("1.3 m", "07:00 IST", "OLDER CACHED DATA"):
        old = {"1.3 m": "1.2 m", "07:00 IST": "06:00 IST"}.get(other, "current")
        assert reuse.facts(a) != reuse.facts(a.replace(old, other))


# -- waking up -------------------------------------------------------------------------------------


def test_a_question_right_after_waking_waits_for_the_warnings(live_from_snapshot, monkeypatch):
    import asyncio

    order = []

    async def slow_start(ready):
        await asyncio.sleep(0.4)
        order.append("ready")
        ready.set()

    monkeypatch.setattr(api, "prewarm", slow_start)
    with TestClient(api.app) as c:
        assert c.get("/health").json()["waking_up"] is True
        assert _post(c, "Is there a fishing ban at Kochi?")[0] == 200
        order.append("answered")
        assert c.get("/health").json()["waking_up"] is False
    assert order == ["ready", "answered"]


def test_a_start_that_fails_does_not_block_anyone(live_from_snapshot, monkeypatch):
    async def broken(ready):
        raise RuntimeError("no network at all")

    monkeypatch.setattr(api, "prewarm", broken)
    with TestClient(api.app) as c:
        assert _post(c, "Is there a fishing ban at Kochi?")[0] == 200
