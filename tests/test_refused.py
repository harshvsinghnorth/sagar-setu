"""The weather service refuses this server (HTTP 429), as it did on the first day online: the
asker's device fetches the forecast instead, and a forecast that is too old never gives GO."""

import asyncio
import gzip
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from marine import api
from marine.config import SNAPSHOT_DIR
from marine.graph import ask
from marine.risk.rules import RiskInputs, evaluate, worst_of_places
from marine.risk.thresholds import FORECAST_GOOD_FOR_H, Level
from marine.sources import base, relay
from marine.sources.base import PointQuery
from marine.sources.open_meteo import OpenMeteoWeather
from marine.tools import ToolContext, windows

Q = "Is it safe to go out from Kochi tomorrow morning?"
WEATHER = "api.open-meteo.com"
SAVED = {
    "marine-api.open-meteo.com": "open_meteo_marine",
    WEATHER: "open_meteo_weather",
}


def saved(host, where="kochi"):
    return json.loads((SNAPSHOT_DIR / where / f"{SAVED[host]}.json").read_text("utf-8"))


@pytest.fixture
def weather_refused(monkeypatch, tmp_path):
    """Waves answer, the weather says "too many requests". Returns how often it was asked."""
    asked = []

    def handler(request):
        host = request.url.host
        if host == WEATHER:
            asked.append(str(request.url))
            return httpx.Response(429, json={"error": True})
        if host in SAVED and "," not in request.url.params["latitude"]:
            return httpx.Response(200, json=saved(host))
        return httpx.Response(404)

    monkeypatch.setattr(
        base, "client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    return asked


def days_later(monkeypatch, n):
    now = windows.utcnow() + timedelta(days=n)
    monkeypatch.setattr(windows, "utcnow", lambda: now)


# -- the rule --------------------------------------------------------------------------------------

CALM = {"wave_height_m": 0.5, "wave_period_s": 9.0, "wind_kt": 6.0, "gust_kt": 8.0}


def graded(**k):
    return evaluate(RiskInputs(**{**CALM, "visibility_km": 15.0, **k}))


def test_go_only_from_a_forecast_of_the_last_day():
    assert graded(forecast_age_h=0.2).level == Level.GO
    assert graded(forecast_age_h=FORECAST_GOOD_FOR_H).level == Level.GO
    v = graded(forecast_age_h=FORECAST_GOOD_FOR_H + 0.1, forecast_old_part="wind")
    assert v.level == Level.CAUTION
    assert v.reasons == ["the wind forecast is a saved copy, 24 h old, too old to rely on"]


def test_an_old_forecast_still_keeps_a_boat_in():
    v = graded(forecast_age_h=150.0, forecast_old_part="wave", wave_height_m=3.0)
    assert v.level == Level.NO_GO and "wave_height" in v.reasons[0]
    assert "6 days old" in v.reasons[1]


def test_one_old_place_is_enough():
    fresh = RiskInputs(**CALM, forecast_age_h=0.1)
    old = RiskInputs(**CALM, forecast_age_h=50.0, forecast_old_part="wave and wind")
    for near, far in ((fresh, old), (old, fresh)):
        assert worst_of_places(near, far, "30 km out to sea (W)").level == Level.CAUTION


@pytest.mark.parametrize(
    "q, words",
    [
        (Q, "the wind forecast is a saved copy, 2 days old, too old to rely on"),
        ("நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?", "காற்று முன்னறிவிப்பு"),
        ("क्या कल सुबह कोच्चि से समुद्र में जाना सुरक्षित है?", "हवा का पूर्वानुमान"),
        ("നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?", "കാറ്റ് പ്രവചനം"),
    ],
)
async def test_what_happened_on_the_first_day_online(weather_refused, monkeypatch, q, words):
    out = await ask(q, llm=None, ctx=ToolContext())
    assert out["verdict"].level == Level.GO  # the copy was saved today
    days_later(monkeypatch, 2)
    base._parsed.clear()
    out = await ask(q, llm=None, ctx=ToolContext())
    assert out["verdict"].level == Level.CAUTION
    assert words in out["answer"].text and out["answer"].verification.ok
    assert "saved copy" not in out["answer"].text or q == Q  # every language has its sentence


async def test_the_writer_gets_plain_words_for_old_data(weather_refused):
    from marine.agents.synthesis import DATA_NAMES, brief_text

    out = await ask(Q, llm=None, ctx=ToolContext())
    told = brief_text(out["brief"]).split("degradation:")[1].split("data gaps:")[0]
    assert "- wind and weather: from a stored copy" in told
    assert not any(source in told for source in DATA_NAMES)


# -- the asker's device helps ----------------------------------------------------------------------


def page(answers, log=None):
    """A page that fetches what it is asked for and hands it over, like web/src/api.ts."""

    async def on_fetch(wanted):
        if log is not None:
            log.append(wanted["url"])

        async def go():
            body = json.dumps(answers(wanted["url"])).encode()
            relay.find(wanted["token"]).deliver(wanted["n"], gzip.compress(body))

        asyncio.get_running_loop().create_task(go())

    return on_fetch


def fetched(url):
    return {"payload": saved(WEATHER), "age_s": 3}


async def test_the_forecast_comes_from_the_asker_when_we_are_refused(weather_refused):
    log = []
    with relay.Relay(page(fetched, log)):
        out = await ask(Q, llm=None, ctx=ToolContext())
    wind = [o for o in out["ctx"].ledger.observations if o.variable == "wind_speed"]
    assert wind and all(o.provenance == "live" and "own device" in o.note for o in wind)
    assert len(log) == len(set(log)) == 2  # the harbour and 30 km out, each only once
    assert len(weather_refused) <= 2  # a service that says "too many" is not asked again
    assert not any("open_meteo" in d for d in out["answer"].degradation)


async def test_it_is_kept_for_nobody_else(weather_refused):
    with relay.Relay(page(fetched)):
        await ask(Q, llm=None, ctx=ToolContext())
    out = await ask(Q, llm=None, ctx=ToolContext())
    assert out["ctx"].ledger.sources()["open_meteo/weather"] == "snapshot"


async def test_refused_there_too_or_silent_the_saved_copy_answers(weather_refused, monkeypatch):
    monkeypatch.setattr(relay, "ANSWER_WITHIN_S", 0.2)

    async def silent(wanted):
        pass

    for helper in (page(lambda url: {"refused": True}), silent):
        t0 = time.perf_counter()
        with relay.Relay(helper):
            out = await ask(Q, llm=None, ctx=ToolContext())
        assert out["ctx"].ledger.sources()["open_meteo/weather"] == "snapshot"
        assert time.perf_counter() - t0 < 5


async def test_a_refusal_is_remembered_for_a_while_and_not_for_ever(weather_refused, monkeypatch):
    now = windows.utcnow()
    q = PointQuery(lat=9.97, lon=76.28, start=now, end=now + timedelta(hours=3))
    for _ in range(3):
        assert await OpenMeteoWeather().fetch_live(q) == base.REFUSED
    assert len(weather_refused) == 1
    base._refused[WEATHER] -= base.ASK_AGAIN_S
    await OpenMeteoWeather().fetch_live(q)
    assert len(weather_refused) == 2


# -- what a device may send ------------------------------------------------------------------------


def _url():
    now = windows.utcnow()
    return OpenMeteoWeather().url(PointQuery(lat=9.97, lon=76.28, start=now, end=now))


def _changed(change):
    p = saved(WEATHER)
    change(p)
    return p


@pytest.mark.parametrize(
    "payload",
    [
        _changed(lambda p: p.update(latitude=20.9)),  # Veraval's
        _changed(lambda p: p["hourly"].pop("wind_speed_10m")),
        _changed(lambda p: p["hourly"]["wind_speed_10m"].pop()),
        _changed(lambda p: p["hourly"]["wind_speed_10m"].__setitem__(0, "calm")),
        _changed(lambda p: p["hourly"]["wind_speed_10m"].__setitem__(0, float("nan"))),
        _changed(lambda p: p["hourly"].update(time=[])),
        _changed(lambda p: p.update(latitude=float("nan"))),
        [saved(WEATHER), saved(WEATHER)],
        "a string",
        None,
    ],
)
def test_anything_but_the_forecast_asked_for_is_refused(payload):
    relay.check(_url(), saved(WEATHER))
    with pytest.raises((ValueError, TypeError, KeyError)):
        relay.check(_url(), payload)


async def test_only_weather_addresses_are_ever_asked_for():
    async def never(wanted):
        pytest.fail("asked the page")

    with relay.Relay(never) as r:
        for url in ("https://incois.gov.in/x", "https://api.open-meteo.com.evil.example/x"):
            assert await r.fetch(url) is None


def test_the_door_is_open_only_while_the_question_is():
    async def opened():
        return relay.Relay(page(fetched))

    r = asyncio.run(opened())
    with TestClient(api.app) as c:
        assert c.post(f"/relay/{r.token}/0", content=b"{}").status_code == 404
        relay._open[r.token] = r
        try:
            assert c.post(f"/relay/{r.token}/0", content=b"{}").status_code == 422
            big = b"x" * (relay.MAX_BYTES + 1)
            assert c.post(f"/relay/{r.token}/0", content=big).status_code == 413
        finally:
            relay._open.pop(r.token)


def test_a_small_parcel_cannot_unpack_to_something_huge():
    with pytest.raises(ValueError, match="too large"):
        relay.unpack(gzip.compress(b" " * (relay.MAX_BYTES + 10)))


# -- the whole way, with a real server -------------------------------------------------------------


def test_the_whole_way_over_the_wire(weather_refused):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(api.app, port=port, log_level="error", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    at, result, wanted = f"http://127.0.0.1:{port}", None, 0
    try:
        deadline = time.time() + 10
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        with httpx.Client(timeout=30) as c:
            body = {"query": Q, "llm": "none", "can_fetch": True}
            with c.stream("POST", f"{at}/ask", json=body) as r:
                event = ""
                for line in r.iter_lines():
                    if line.startswith("event: "):
                        event = line[7:]
                    elif line.startswith("data: ") and event == "fetch":
                        w = json.loads(line[6:])
                        parcel = gzip.compress(json.dumps(fetched(w["url"])).encode())
                        reply = httpx.post(f"{at}/relay/{w['token']}/{w['n']}", content=parcel)
                        assert reply.status_code == 204
                        wanted += 1
                    elif line.startswith("data: ") and event == "result":
                        result = json.loads(line[6:])
    finally:
        server.should_exit = True
        thread.join(5)
    assert wanted == 2
    assert result["ledger"]["sources"]["open_meteo/weather"] == "live"
    assert result["verdict"]["label"]
    assert not any("open_meteo" in d for d in result["degradation"])
    wind = [o for o in result["ledger"]["observations"] if o["variable"] == "wind_speed"]
    ages = [datetime.now(UTC) - datetime.fromisoformat(o["fetched_at"]) for o in wind]
    assert ages and max(ages) < timedelta(minutes=1)
