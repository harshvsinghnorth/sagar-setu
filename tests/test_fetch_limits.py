"""The time limit of a fetch covers all of it, and a source that is no safety input is not waited
for twice (BUILD_LOG Step 57)."""

import asyncio
from datetime import timedelta

import httpx
import pytest

from marine.sources import base
from marine.sources.noaa_chl import NoaaViirsChlorophyll
from marine.sources.open_meteo import OpenMeteoMarine, OpenMeteoWeather

URL = "https://data.example/{}"
HOUR = timedelta(hours=1)


def server(monkeypatch, *answers):
    """Each answer: (seconds before it comes, status). The last one repeats."""
    todo, asked = list(answers), []

    async def handler(req):
        asked.append(str(req.url))
        wait, status = todo.pop(0) if len(todo) > 1 else todo[0]
        await asyncio.sleep(wait)
        return httpx.Response(status, json={"n": len(asked)})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(base, "client", lambda: client)
    return asked


async def test_the_limit_covers_the_whole_fetch_and_a_late_answer_is_kept(monkeypatch):
    asked = server(monkeypatch, (1.0, 200))
    assert await base.try_live(URL.format("a"), HOUR, 0.2) == "no answer in 0.2 s"
    assert await base.try_live(URL.format("a"), HOUR, 10) != "no answer in 10 s"  # still coming
    late = await base.try_live(URL.format("a"), HOUR, 0.2)
    assert (late.provenance, late.payload, len(asked)) == ("cache", {"n": 1}, 1)


async def test_a_source_that_is_no_safety_input_is_not_waited_for_twice(monkeypatch):
    asked = server(monkeypatch, (0, 503), (0, 200))
    a, b = URL.format("a"), URL.format("b")
    assert await base.try_live(a, HOUR, optional=True) == "HTTP 503"
    assert "not asked again yet" in await base.try_live(b, HOUR, optional=True)
    assert asked == [a]
    monkeypatch.setattr(base, "RETRY_LATER_S", 0.0)  # five minutes later
    assert (await base.try_live(b, HOUR, optional=True)).provenance == "live"
    assert base._failed_lately == {}


async def test_a_saved_copy_still_answers_while_the_source_is_being_left_alone(monkeypatch):
    server(monkeypatch, (0, 200), (0, 503))
    a, b = URL.format("a"), URL.format("b")
    await base.try_live(a, HOUR, optional=True)
    assert await base.try_live(b, HOUR, optional=True) == "HTTP 503"
    assert (await base.try_live(a, HOUR, optional=True)).provenance == "cache"


async def test_a_safety_source_is_asked_every_time(monkeypatch):
    asked = server(monkeypatch, (0, 503), (0, 200))
    assert await base.try_live(URL.format("a"), HOUR) == "HTTP 503"
    assert (await base.try_live(URL.format("a"), HOUR)).provenance == "live" and len(asked) == 2


@pytest.mark.parametrize(
    "source, optional",
    [(OpenMeteoMarine, False), (OpenMeteoWeather, False), (NoaaViirsChlorophyll, True)],
)
def test_only_plankton_may_be_skipped(source, optional):
    assert source.optional is optional
