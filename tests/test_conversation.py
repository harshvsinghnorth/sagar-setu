"""Follow-up questions (agents/conversation.py). The clock is Saturday 26 Dec 2026, 16:03 IST."""

import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from marine.agents import synthesis
from marine.agents.conversation import KEEP_FOR, Memory, remember
from marine.agents.planner import Intent, make_plan
from marine.api import app
from marine.graph import ask
from marine.risk.thresholds import VesselClass
from marine.tools import windows
from marine.tools.context import ToolContext
from marine.tools.windows import IST


class FakeModel:
    """Says what it is told to say as the plan, writes no answer, and keeps what it was asked."""

    name = "fake"

    def __init__(self, **plan):
        self.plan = {"language": "en", "english_query": "", "intent": "safety", **plan}
        self.asked: list[str] = []

    async def complete(self, system, user, *a, **k):
        self.asked.append(user)
        return json.dumps(self.plan)

    async def stream(self, *a, **k):
        yield ""


async def talk(*questions, llm=None, before=None):
    """Plan each question with the memory of the ones before it; the last plan and memory."""
    plan = None
    for i, q in enumerate(questions):
        plan = await make_plan(q, llm if i == len(questions) - 1 else None, before=before)
        before = remember(plan, q, before)
    return plan, before


def starts(plan):
    s = plan.window()[0].astimezone(IST)
    return s.date(), s.hour


TUESDAY = "Is it safe to go out from Kochi on Tuesday?"
THE_29TH = date(2026, 12, 29)


# -- what a follow-up leaves out is taken from the question before ---------------------------------


@pytest.mark.parametrize(
    "follow_up, intent, place, day, hour",
    [
        ("What about Veraval?", "safety", "Veraval", 29, 5),
        ("Veraval", "safety", "Veraval", 29, 5),
        ("and in the evening?", "safety", "Kochi", 29, 17),
        ("at 4 am?", "safety", "Kochi", 29, 4),
        ("and on Wednesday?", "safety", "Kochi", 30, 5),
        ("and the day after?", "safety", "Kochi", 30, 5),
        ("tomorrow?", "safety", "Kochi", 27, 5),
        ("how about the wind?", "conditions", "Kochi", 29, 5),
        ("why?", "safety", "Kochi", 29, 5),
        ("are you sure?", "safety", "Kochi", 29, 5),
        ("aur Veraval se?", "safety", "Veraval", 29, 5),
    ],
)
async def test_a_follow_up_keeps_what_it_does_not_change(follow_up, intent, place, day, hour):
    p, _ = await talk(TUESDAY, follow_up)
    assert (p.intent, p.location.name) == (intent, place)
    assert starts(p) == (date(2026, 12, day), hour)
    assert not p.model_unavailable  # understood without a model
    assert p.follows == TUESDAY


@pytest.mark.parametrize(
    "first, second, third",
    [
        ("நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?", "மாலையில்?", "Veraval?"),
        ("क्या कल सुबह कोच्चि से समुद्र में जाना सुरक्षित है?", "और शाम को?", "Veraval?"),
        ("നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?", "വൈകുന്നേരം?", "Veraval?"),
    ],
)
async def test_the_same_in_the_other_languages(first, second, third):
    p1, m1 = await talk(first)
    p2, m2 = await talk(second, before=m1)
    p3, _ = await talk(third, before=m2)
    assert [p.location.name for p in (p1, p2, p3)] == ["Kochi", "Kochi", "Veraval"]
    assert [starts(p)[1] for p in (p1, p2, p3)] == [5, 17, 17]
    assert p1.language == p2.language == p3.language != "en"  # a name alone has no language


async def test_the_answer_to_our_own_question_completes_the_first_one():
    p, m = await talk("is it safe tomorrow evening?")
    assert p.intent == Intent.CLARIFY
    p, _ = await talk("Kochi", before=m)
    assert (p.intent, p.location.name) == (Intent.SAFETY, "Kochi")
    assert starts(p) == (date(2026, 12, 27), 17)


async def test_boat_heading_and_speed_stay_until_something_else_is_said():
    p, m = await talk(
        "Is it safe from Rameswaram tomorrow with a trawler if I head 90 at 8 knots?",
        "and at 12 knots?",
    )
    assert (p.heading_deg, p.speed_kt, p.vessel) == (90, 12, VesselClass.MECHANISED)
    # A new question about another harbour does not keep the course steered from the first.
    p, _ = await talk("is it safe from Kochi?", before=m)
    assert (p.heading_deg, p.speed_kt, p.vessel) == (None, None, VesselClass.MECHANISED)


async def test_going_there_after_a_fishing_zone_is_about_the_way_to_it():
    p, _ = await talk("where are the fish near Paradip?", "the second one?", "is it safe there?")
    assert (p.intent, p.location.name, p.pfz_index) == (Intent.ROUTE, "Paradip", 2)


@pytest.mark.parametrize(
    "q", ["what about Veraval?", "and on Friday?", "what if I head west at 8 knots?", "by canoe?"]
)
async def test_a_side_question_does_not_lose_the_verdict(q):
    _, m = await talk(TUESDAY, "any cyclone?")
    p, _ = await talk(q, before=m)
    assert p.intent == Intent.SAFETY and p.about_storms
    # Who only ever asked about the weather still gets the weather.
    p, _ = await talk("how high are the waves at Kochi tomorrow?", "and at Veraval?")
    assert p.intent == Intent.CONDITIONS


async def test_what_was_carried_over_is_told_and_our_own_default_is_not():
    p, _ = await talk("Is it safe from Kochi?", "Veraval?")
    assert p.carried == []  # nobody said "tomorrow morning": that is our default
    p, _ = await talk(TUESDAY, "in the evening?")
    assert p.carried == ["Kochi", "Tue 29 Dec"]


async def test_the_day_is_told_for_fishing_zones_too_because_an_advisory_runs_out():
    p, _ = await talk("Is it safe from Kochi on Wednesday evening?", "where are the fish?")
    assert p.carried == ["Kochi", "Wed 30 Dec"]
    p, _ = await talk("Is it safe from Kochi on Wednesday?", "why are there fewer fish?")
    assert p.carried == ["Kochi"]


async def test_two_days_at_once_are_asked_back_and_the_town_is_kept():
    p, m = await talk(TUESDAY, "Saturday or Sunday?")
    assert p.when_problem == "which_day"
    p, _ = await talk("Sunday", before=m)
    assert (p.location.name, starts(p)[0]) == ("Kochi", date(2026, 12, 27))


# -- never for another town ------------------------------------------------------------------------


async def test_an_unknown_town_is_asked_about_and_the_old_one_forgotten():
    p, m = await talk(TUESDAY, "what about Atlantis?")
    assert p.intent == Intent.CLARIFY and p.location is None
    p, m = await talk("and on Wednesday?", before=m)
    assert p.intent == Intent.CLARIFY and p.location is None  # not Kochi
    p, _ = await talk("Veraval", before=m)
    assert (p.location.name, starts(p)[0]) == ("Veraval", date(2026, 12, 30))


@pytest.mark.parametrize("named", ["Atlantis", None])  # None: the model did not notice it either
async def test_the_same_when_a_model_reads_it(named):
    p, m = await talk(TUESDAY, "what about Atlantis?", llm=FakeModel(location_name=named))
    assert p.intent == Intent.CLARIFY and p.location is None
    assert "atlantis" in p.clarify_question.lower()
    assert m.location is None


async def test_the_model_only_reads_the_new_message_and_our_code_fills_in_the_rest():
    llm = FakeModel(english_query="is it rough for a small one?", intent="conditions")
    p, _ = await talk(TUESDAY, "bit choppy for a wee one, you reckon?", llm=llm)
    assert (p.intent, p.location.name, starts(p)) == ("conditions", "Kochi", (THE_29TH, 5))
    assert TUESDAY in llm.asked[0]


# -- the five rules --------------------------------------------------------------------------------


@pytest.mark.parametrize("q", ["so I can go then?", "ok to leave then mate?", "safe then innit?"])
async def test_may_i_go_is_always_for_the_engine_never_for_the_model(q):
    llm = FakeModel(intent="general_knowledge", knowledge_answer="Yes, off you go.")
    p, _ = await talk(TUESDAY, q, llm=llm)
    assert (p.intent, p.location.name) == (Intent.SAFETY, "Kochi")
    assert p.knowledge_answer is None


async def test_numbers_of_the_last_answer_are_not_shown_to_the_planner():
    _, m = await talk(TUESDAY)
    m = m.model_copy(update={"answer": "CAUTION. Waves reach 1.73 m, wind 21.4 kt."})
    llm = FakeModel(intent="general_knowledge", knowledge_answer="Swell is an old wave.")
    p, after = await talk("what is a swell?", llm=llm, before=m)
    assert p.intent == Intent.GENERAL_KNOWLEDGE
    assert "1.73" not in llm.asked[0] and "21.4" not in llm.asked[0]
    # An explanation in between does not end the conversation.
    p, _ = await talk("and in the evening?", before=after)
    assert (p.location.name, starts(p)) == ("Kochi", (THE_29TH, 17))


async def test_every_follow_up_goes_through_the_engine_again(live_from_snapshot):
    first = await ask("Is it safe from Kochi tomorrow?", llm=None, ctx=ToolContext())
    second = await ask("Veraval?", llm=None, ctx=ToolContext(), before=first["memory"])
    assert second["verdict"] is not None and second["verdict"] is not first["verdict"]
    assert second["ctx"].ledger is not first["ctx"].ledger
    assert second["answer"].verification.ok
    assert "Veraval" in second["answer"].text


async def test_the_question_reaches_the_writer_but_is_not_evidence(live_from_snapshot):
    first = await ask("Is it safe from Kochi tomorrow?", llm=None, ctx=ToolContext())
    out = await ask("at 4 am?", llm=None, ctx=ToolContext(), before=first["memory"])
    b = out["brief"]
    assert (b.follows, b.question) == ("Is it safe from Kochi tomorrow?", "at 4 am?")
    b.question = "is it only 77.7 m high?"
    assert "77.7" not in synthesis.brief_text(b)
    assert not synthesis.verify(out["answer"].text + " Waves are 77.7 m.", b).ok


# -- when a conversation ends ----------------------------------------------------------------------


async def test_thanks_is_not_a_question_even_with_a_position():
    _, m = await talk(TUESDAY)
    here = {"lat": 9.97, "lon": 76.28}
    out = await ask("ok, thanks!", llm=None, ctx=ToolContext(), overrides=here, before=m)
    assert out.get("verdict") is None and "welcome" in out["answer"].text
    p, _ = await talk("Veraval?", before=out["memory"])
    assert starts(p)[0] == THE_29TH


async def test_after_a_few_hours_it_is_a_new_conversation(monkeypatch):
    _, m = await talk(TUESDAY)
    later = m.at + KEEP_FOR + timedelta(minutes=1)
    monkeypatch.setattr(windows, "utcnow", lambda: later)
    p, _ = await talk("and in the evening?", before=m)
    assert p.intent == Intent.CLARIFY and p.follows is None


async def test_tomorrow_is_remembered_as_a_date(monkeypatch):
    """Asked at 23:00 about tomorrow; at 01:00 "and in the evening?" is about that same day."""
    eleven = windows.utcnow().astimezone(IST).replace(hour=23, minute=0)
    monkeypatch.setattr(windows, "utcnow", lambda: eleven)
    _, m = await talk("Is it safe from Kochi tomorrow?")
    monkeypatch.setattr(windows, "utcnow", lambda: eleven + timedelta(hours=2))
    p, _ = await talk("and in the evening?", before=m)
    assert starts(p) == (date(2026, 12, 27), 17)


# -- the page keeps the memory ---------------------------------------------------------------------


def _ask_api(body):
    with TestClient(app) as c:
        r = c.post("/ask", json={"llm": "none", **body})
    assert r.status_code == 200, r.text
    block = next(b for b in r.text.split("\n\n") if b.startswith("event: result"))
    return json.loads(block.split("data: ", 1)[1])


def test_the_memory_goes_to_the_page_and_back(live_from_snapshot):
    one = _ask_api({"query": "Is it safe from Kochi tomorrow?", "vessel": "motorised"})
    assert one["memory"]["location"]["name"] == "Kochi"
    assert one["memory"]["answer"] == one["answer"]["text"][:800]
    assert one["memory"]["vessel"] is None  # the boat from the list is not something they said
    two = _ask_api({"query": "and in the evening?", "vessel": "motorised", "memory": one["memory"]})
    assert two["plan"]["carried"][0] == "Kochi"
    assert two["verdict"]["vessel_class"] == "motorised"


@pytest.mark.parametrize("bad", [{"location": {"name": "X", "lat": 900}}, {"at": "2026-12-26"}, 7])
def test_a_memory_we_cannot_read_does_not_block_the_question(live_from_snapshot, bad):
    out = _ask_api({"query": "Is it safe from Kochi tomorrow?", "memory": bad})
    assert out["verdict"]["label"]


def test_the_memory_holds_no_verdict():
    assert not {"verdict", "value", "observations"} & set(Memory.model_fields)


async def test_the_window_is_told_clearly_and_a_garbled_one_is_refused(live_from_snapshot):
    out = await ask("Is it safe from Kochi tomorrow evening?", llm=None, ctx=ToolContext())
    b = out["brief"]
    assert "Sun 27 Dec 17:00 to 21:00 IST (tomorrow, not today)" in synthesis.brief_text(b)
    good = out["answer"].text
    assert synthesis.verify(good + " Between 17:00 and 21:00 IST.", b).ok
    assert not synthesis.verify(good + " Between 17:00 and 17:00 IST.", b).ok


class Listener(FakeModel):
    """Keeps what the writing step was told."""

    async def stream(self, system, user, *a, **k):
        self.asked.append(user)
        yield ""


async def test_the_writer_is_told_what_was_asked_and_nothing_that_was_not(live_from_snapshot):
    first = await ask("Is it safe from Kochi tomorrow?", llm=None, ctx=ToolContext())
    llm = Listener()
    await ask("Veraval?", llm=llm, ctx=ToolContext(), before=first["memory"])
    assert '"Veraval?"' in llm.asked[0] and "Is it safe from Kochi tomorrow?" in llm.asked[0]
    assert synthesis.STORMS_FIRST not in llm.asked[0]
    llm = Listener()
    await ask("is there any cyclone?", llm=llm, ctx=ToolContext(), before=first["memory"])
    assert synthesis.STORMS_FIRST in llm.asked[0]
