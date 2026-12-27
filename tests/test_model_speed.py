"""A slow or silent language model must not hold up a reply (BUILD_LOG Step 57). The waits here
are about 8 times shorter than the real ones."""

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from marine.agents import llm as llm_mod
from marine.agents.llm import GeminiLLM, LLMUnavailable
from marine.agents.planner import Intent
from marine.config import settings
from marine.graph import ask, ask_streaming
from marine.tools import ToolContext


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    monkeypatch.setattr(settings, "llm_first_word_s", 0.3)
    monkeypatch.setattr(settings, "llm_deadline_s", 1.5)
    monkeypatch.setattr(settings, "llm_stall_s", 1.0)


def _line(text: str) -> bytes:
    chunk = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
    return f"data: {json.dumps(chunk)}\n\n".encode()


class _Talk(httpx.AsyncByteStream):
    """`script`: seconds to wait and what to say then, piece by piece."""

    def __init__(self, script, closed: list[str], model: str):
        self.script, self.closed, self.model = script, closed, model

    async def __aiter__(self):
        for wait, text in self.script:
            await asyncio.sleep(wait)
            yield _line(text)

    async def aclose(self):
        self.closed.append(self.model)


def gemini(models: dict):
    """A client whose models follow a script, refuse with a status, or fail with an exception."""
    asked: list[str] = []
    closed: list[str] = []

    async def handler(req: httpx.Request) -> httpx.Response:
        model = req.url.path.split("/models/")[1].split(":")[0]
        asked.append(model)
        does = models[model]
        if isinstance(does, int):
            return httpx.Response(does, text="busy")
        if isinstance(does, type):
            raise does("trouble", request=req)
        return httpx.Response(200, stream=_Talk(does, closed, model))

    first, *rest = models
    g = GeminiLLM("k", first, fallbacks=rest)
    g.transport = httpx.MockTransport(handler)
    g.asked, g.closed = asked, closed
    return g


NEVER = [(60, "too late")]
QUICK = 10  # seconds; far under NEVER, far over what a busy computer needs


async def test_a_quick_model_is_the_only_one_asked():
    g = gemini({"main": [(0, "GO "), (0.01, "for Kochi")], "backup": [(0, "backup")]})
    assert [w async for w in g.stream("s", "u")] == ["GO ", "for Kochi"]
    assert g.asked == ["main"] and not llm_mod._QUICKER


async def test_a_silent_model_is_overtaken_and_the_quicker_one_asked_first_from_then_on():
    g = gemini({"main": NEVER, "backup": [(0, "ok")]})
    t0 = time.monotonic()
    assert await g.complete("s", "u") == "ok"
    assert time.monotonic() - t0 < QUICK
    assert g.asked == ["main", "backup"] and g.model == "backup"
    assert set(g.closed) == {"main", "backup"}  # none left open
    assert await g.complete("s", "u") == "ok"
    assert g.asked == ["main", "backup", "backup"]  # the second step does not wait for it again
    llm_mod._QUICKER["backup"] = 0.0  # five minutes later
    await g.complete("s", "u")
    assert g.asked[3:] == ["main", "backup"]


async def test_a_slow_model_still_answers_if_it_speaks_before_the_backup():
    g = gemini({"main": [(0.6, "main "), (0.05, "answer")], "backup": [(5, "backup")]})
    assert await g.complete("s", "u") == "main answer"  # and no word of the backup in between


async def test_when_the_first_is_silent_all_the_others_are_asked_at_once():
    g = gemini({"main": NEVER, "b1": NEVER, "b2": [(0, "ok")]})
    assert await g.complete("s", "u") == "ok"
    assert g.asked == ["main", "b1", "b2"] and list(llm_mod._QUICKER) == ["b2"]


async def test_the_last_model_left_is_asked_a_second_time():
    """Seen live: one request hung for 30 s, and the same model answered the next one in 1 s."""
    replies = [NEVER, [(0, "ok")]]

    async def handler(req):
        return httpx.Response(200, stream=_Talk(replies.pop(0), [], "main"))

    g = gemini({"main": NEVER})
    g.transport = httpx.MockTransport(handler)
    assert await g.complete("s", "u") == "ok" and replies == []


async def test_the_wait_may_end_a_moment_before_the_clock_says_so(monkeypatch):
    """Windows' clock moves in steps of about 15 ms. Found by a test that failed now and then."""
    g = gemini({"main": NEVER})
    stopped = time.monotonic()
    monkeypatch.setattr(llm_mod, "time", SimpleNamespace(monotonic=lambda: stopped))
    with pytest.raises(LLMUnavailable, match="no answer"):
        await g.complete("s", "u")


async def test_a_slow_model_alone_gets_the_whole_time():
    g = gemini({"main": [(0.7, "late but fine")]})
    assert await g.complete("s", "u") == "late but fine"


async def test_when_every_model_is_silent_the_question_waits_once():
    g = gemini({"main": NEVER, "b1": NEVER, "b2": NEVER})
    t0 = time.monotonic()
    with pytest.raises(LLMUnavailable, match="no answer in 1.5 s"):
        await g.complete("s", "u")
    assert time.monotonic() - t0 < QUICK
    assert g.asked == ["main", "b1", "b2"] and set(g.closed) == {"main", "b1", "b2"}
    with pytest.raises(LLMUnavailable, match="moments ago"):
        await g.complete("s", "u")
    assert len(g.asked) == 3


async def test_the_certificates_are_read_once(monkeypatch):
    """Reading them takes up to a second, and stops every other question meanwhile."""
    read = []
    real = llm_mod.net.tls()
    monkeypatch.setattr(httpx, "create_ssl_context", lambda *a, **k: read.append(1) or real)
    llm_mod.net.tls.cache_clear()
    for _ in range(3):
        async with GeminiLLM("k", "main")._client():
            pass
    llm_mod.net.tls.cache_clear()
    assert read == [1]


async def test_a_reply_that_stops_halfway_is_given_up():
    g = gemini({"main": [(0, "GO for "), *NEVER], "backup": [(0, "backup")]})
    got = []
    with pytest.raises(LLMUnavailable, match="stopped mid-reply"):
        async for w in g.stream("s", "u"):
            got.append(w)
    assert got == ["GO for "] and g.asked == ["main"]


@pytest.mark.parametrize("trouble", [429, 503, 500, 404, httpx.ReadTimeout, httpx.ReadError, []])
async def test_whatever_goes_wrong_with_one_model_the_next_is_asked(trouble):
    g = gemini({"main": trouble, "backup": [(0, "ok")]})
    t0 = time.monotonic()
    assert await g.complete("s", "u") == "ok"
    assert g.asked == ["main", "backup"] and time.monotonic() - t0 < QUICK


async def test_a_question_that_is_dropped_closes_its_requests():
    g = gemini({"main": NEVER, "backup": NEVER})
    task = asyncio.create_task(g.complete("s", "u"))
    while len(g.asked) < 2:
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert set(g.closed) == {"main", "backup"}


async def test_a_question_is_answered_in_full_when_no_model_answers(live_from_snapshot):
    g = gemini({"main": NEVER, "backup": NEVER})
    t0 = time.monotonic()
    out = await ask("நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?", llm=g, ctx=ToolContext())
    assert out["plan"].intent == Intent.SAFETY and out["plan"].language == "ta"
    assert out["verdict"].label in out["answer"].text and out["answer"].verification.ok
    assert len(g.asked) == 2, "the answer step waited for the models a second time"
    assert time.monotonic() - t0 < QUICK


async def test_the_verdict_is_sent_before_the_text_is_written(live_from_snapshot):
    order, sent = [], []

    async def on_verdict(verdict, brief):
        order.append("verdict")
        sent.append((verdict, brief.window, list(brief.degradation), list(brief.gaps)))

    async def on_chunk(text):
        order.append("text")

    out = await ask_streaming(
        "Is it safe to go out from Kochi tomorrow morning?",
        llm=gemini({"main": NEVER}),
        ctx=ToolContext(),
        on_verdict=on_verdict,
        on_chunk=on_chunk,
    )
    assert order[0] == "verdict" and order.count("verdict") == 1 and "text" in order
    b = out["answer"].brief
    assert sent == [(out["verdict"], b.window, b.degradation, b.gaps)]
