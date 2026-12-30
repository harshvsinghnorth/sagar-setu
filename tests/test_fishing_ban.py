"""Fishing banned by law (geo/closed_season.py, tools/ban.py, agents/ban_text.py). The clock is
Saturday 26 Dec 2026, 16:03 IST, unless a test moves it."""

import json
from datetime import UTC, date, datetime

import pytest
from fastapi.testclient import TestClient

from marine.agents import synthesis
from marine.agents.ban_text import LANGS, STATE, T, ban_lines, ban_title
from marine.agents.conversation import remember
from marine.agents.planner import Intent, make_plan
from marine.api import app
from marine.fixtures import HARBOURS, KNOWN_PORTS
from marine.geo.closed_season import CENTRE, STATES, Where, Who, bans_for, coast_at
from marine.graph import ask
from marine.tools import BanQuery, ToolContext, check_fishing_ban, windows

PORTS = {**HARBOURS, **KNOWN_PORTS}


def notice(port, on, asked=False, ctx=None):
    lat, lon = PORTS[port]
    q = BanQuery(on=on, lat=lat, lon=lon, asked=asked)
    return check_fishing_ban(ctx or ToolContext(), q)


def in_force(state, coast, on, where):
    return any(b.in_force(on) for b in bans_for(state, coast, on) if b.where == where)


# -- the calendar ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "coast, first, last",
    [
        ("east", date(2026, 4, 15), date(2026, 6, 14)),
        ("west", date(2026, 6, 1), date(2026, 7, 31)),
    ],
)
def test_the_centres_order_of_2026_to_the_day(coast, first, last):
    state = {"east": "TAMIL NADU", "west": "KARNATAKA"}[coast]
    assert in_force(state, coast, first, Where.FAR) and in_force(state, coast, last, Where.FAR)
    assert not in_force(state, coast, date(2026, first.month - 1, 28), Where.FAR)
    assert not in_force(state, coast, last.replace(month=last.month + 1, day=1), Where.FAR)
    assert (last - first).days + 1 == 61  # as the order counts them
    assert all(r.who == Who.ENGINE for r in CENTRE.values())


@pytest.mark.parametrize(
    "state, coast, on, banned",
    [
        ("KERALA", "west", date(2026, 6, 9), False),  # until midnight
        ("KERALA", "west", date(2026, 6, 10), True),
        ("GUJARAT", "west", date(2027, 8, 15), True),
        ("GUJARAT", "west", date(2027, 8, 16), False),
        ("MAHARASHTRA", "west", date(2026, 8, 15), True),  # extended that year
        ("MAHARASHTRA", "west", date(2027, 8, 1), False),  # and only that year, as far as we know
    ],
)
def test_the_states_own_dates(state, coast, on, banned):
    assert in_force(state, coast, on, Where.NEAR) == banned


def test_the_turtle_season_runs_over_new_year():
    for on in (date(2026, 11, 1), date(2026, 12, 28), date(2027, 1, 1), date(2027, 5, 31)):
        assert in_force("ODISHA", "east", on, Where.TURTLES)
    assert not in_force("ODISHA", "east", date(2027, 6, 1), Where.TURTLES)
    assert not any(
        b.where == Where.TURTLES for b in bans_for("WEST BENGAL", "east", date(2027, 1, 1))
    )


@pytest.mark.parametrize(
    "lat, lon, expected",
    [
        (*HARBOURS["kochi"], ("KERALA", "west")),
        (*HARBOURS["veraval"], ("GUJARAT", "west")),
        (*HARBOURS["chennai"], ("TAMIL NADU", "east")),
        (*HARBOURS["paradip"], ("ODISHA", "east")),
        (*HARBOURS["port_blair"], ("ANDAMAN AND NICOBAR", "east")),
        (8.17, 77.25, ("TAMIL NADU", "west")),  # Colachel, on the Arabian Sea
        (8.09, 77.565, ("TAMIL NADU", "east")),  # Chinnamuttom, round the cape
        (10.91, 79.85, ("PUDUCHERRY", "east")),  # Karaikal, filed under Tamil Nadu by INCOIS
        (11.70, 75.53, ("PUDUCHERRY", "west")),  # Mahe, inside Kerala
        (15.0, 65.0, None),  # the open Arabian Sea
    ],
)
def test_which_law_holds_at_a_harbour(lat, lon, expected):
    assert coast_at(lat, lon) == expected


def test_every_harbour_has_a_rule_and_a_name():
    for lat, lon in PORTS.values():
        assert coast_at(lat, lon) in STATES
    assert {s for s, _ in STATES} == set(STATE)


# -- when it is told -------------------------------------------------------------------------------


def test_nothing_is_said_out_of_season_but_the_check_is_in_the_ledger():
    ctx = ToolContext()
    assert notice("kochi", date(2026, 12, 27), ctx=ctx) is None
    (o,) = ctx.ledger.observations
    assert (o.variable, o.value) == ("fishing_ban_in_force", 0.0)


def test_a_ban_is_told_two_weeks_ahead_and_not_before():
    assert notice("kochi", date(2027, 5, 17)) is None
    n = notice("kochi", date(2027, 5, 18))
    assert n.status == "soon"
    assert "starts on 1 June 2027" in ban_lines(n, "Kochi", "en")[0]


def test_dates_nobody_has_ordered_yet_never_sound_certain():
    for lang, usual in (("en", "usual dates"), ("ta", "வழக்கமான"), ("hi", "सामान्य"), ("ml", "പതിവ്")):
        lines = ban_lines(notice("kochi", date(2027, 6, 5)), "Kochi", lang)
        assert usual in lines[0] and usual in lines[-1]
        assert "usual" not in " ".join(ban_lines(notice("kochi", date(2026, 6, 5)), "Kochi", "en"))


def test_only_the_turtle_zones_is_not_called_a_ban_everywhere():
    n = notice("paradip", date(2026, 12, 28))
    assert "part of the sea off Odisha" in ban_lines(n, "Paradip", "en")[0]


def test_where_no_order_was_found_it_says_ask():
    near = [x for x in ban_lines(notice("digha", date(2026, 5, 1)), "Digha", "en") if "nearer" in x]
    assert "ask the fisheries office" in near[0]


def test_every_sentence_exists_in_every_language():
    assert set(T) == set(LANGS)
    for lang in LANGS:
        assert set(T[lang]) == set(T["en"])
        for (state, coast), rule in STATES.items():
            on = date(2027, rule.start[0], rule.start[1])
            for asked in (True, False):
                b = [x for x in bans_for(state, coast, on)]
                n = check_fishing_ban(ToolContext(), BanQuery(on=on, asked=True))
                n = n.model_copy(update={"bans": b, "state": state, "coast": coast, "asked": asked})
                text = "\n".join(ban_lines(n, "X", lang))
                assert "{" not in text and len(text.splitlines()) >= 2 and ban_title(lang)


# -- the reply -------------------------------------------------------------------------------------


@pytest.fixture
def in_june(monkeypatch):
    """The first of June 2027. The stored forecast is no use then; the law still is."""
    monkeypatch.setattr(windows, "utcnow", lambda: datetime(2027, 6, 1, 3, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    "q",
    [
        "Is it safe to go out from Paradip tomorrow?",
        "நாளை காலை பாரதீப்பில் இருந்து கடலுக்கு போகலாமா?",
        "क्या कल सुबह पारादीप से समुद्र में जाना सुरक्षित है?",
    ],
)
async def test_the_ban_stands_beside_the_verdict_and_never_changes_it(
    live_from_snapshot, q, monkeypatch
):
    out = await ask(q, llm=None, ctx=ToolContext())
    b = out["brief"]
    assert b.ban_status == "in_force" and b.ban_local[0] in out["answer"].text
    assert out["answer"].verification.ok
    assert not any("ban" in p.parameter for p in out["verdict"].parameters)
    from marine.agents import specialists

    monkeypatch.setattr(specialists, "check_fishing_ban", lambda *a: None)
    without = await ask(q, llm=None, ctx=ToolContext())
    assert without["brief"].ban == []
    assert without["verdict"].label == out["verdict"].label
    assert without["verdict"].reasons == out["verdict"].reasons


async def test_a_reply_that_leaves_the_ban_out_is_refused(live_from_snapshot):
    out = await ask("Is it safe to go out from Paradip tomorrow?", llm=None, ctx=ToolContext())
    b = out["brief"]
    draft = f"{b.verdict}. Waves are calm enough near Paradip tomorrow."
    assert "exactly" in synthesis.verify(draft, b).contradiction
    # Told more strictly than the law is: seen from the real model.
    assert not synthesis.verify(draft + " Fishing is banned off Odisha on 27 December 2026.", b).ok
    assert synthesis.verify(f"{draft} {b.ban_local[0]}", b).ok
    b.follows = "Is it safe to go out from Paradip tomorrow?"
    assert synthesis.verify(draft, b).ok  # said before, and still on the screen


async def test_fishing_zones_come_with_the_ban(live_from_snapshot):
    out = await ask("Where are the fish near Paradip?", llm=None, ctx=ToolContext())
    assert "turtle season" in out["answer"].text and out["answer"].verification.ok
    out = await ask("Where are the fish near Kochi?", llm=None, ctx=ToolContext())
    assert not out["brief"].ban


# -- asked about the ban itself --------------------------------------------------------------------


@pytest.mark.parametrize(
    "q, place, lang",
    [
        ("Is there a fishing ban at Chennai now?", "Chennai", "en"),
        ("is fishing allowed from Veraval?", "Veraval", "en"),
        ("when does the trawling ban start in Kochi", "Kochi", "en"),
        ("When is the fishing ban?", None, "en"),
        ("சென்னையில் மீன்பிடித் தடை எப்போது?", "Chennai", "ta"),
        ("वेरावल में मछली पकड़ने पर प्रतिबंध कब से है?", "Veraval", "hi"),
        ("കൊച്ചിയിൽ ട്രോളിങ് നിരോധനം എപ്പോൾ?", "Kochi", "ml"),
    ],
)
async def test_a_question_about_the_ban(live_from_snapshot, q, place, lang):
    out = await ask(q, llm=None, ctx=ToolContext())
    p, a = out["plan"], out["answer"]
    assert (p.intent, p.language) == (Intent.BAN, lang)
    assert (p.location.name if p.location else None) == place
    assert out.get("verdict") is None and a.verification.ok
    assert "2027" in a.text and "2026" in a.text  # the next one, and when we last looked


async def test_the_model_does_not_word_the_law(live_from_snapshot):
    class Inventive:
        name = "fake"

        async def complete(self, *a, **k):
            return json.dumps(
                {"language": "en", "english_query": "x", "intent": "fishing_ban",
                 "location_name": "Kochi", "knowledge_answer": "No ban, go ahead."}
            )  # fmt: skip

        async def stream(self, *a, **k):
            yield "There is no ban, go ahead."

    out = await ask("hey is that closure thing on at Kochi?", llm=Inventive(), ctx=ToolContext())
    assert out["plan"].intent == Intent.BAN
    assert "go ahead" not in out["answer"].text and "1 June to 31 July 2027" in out["answer"].text


@pytest.mark.parametrize(
    "q, intent",
    [
        ("Is it safe from Mormugao bandar tomorrow?", Intent.SAFETY),  # "bandar" is a harbour
        ("where are the fish near Kochi?", Intent.PFZ),
        ("Is it safe to go fishing from Kochi?", Intent.SAFETY),
    ],
)
async def test_other_questions_are_not_taken_for_it(q, intent):
    assert (await make_plan(q, None)).intent == intent


async def test_in_a_conversation():
    async def go(q, before):
        p = await make_plan(q, None, before=before)
        return p, remember(p, q, before)

    p, m = await go("Is it safe to go out from Kochi on Tuesday?", None)
    p, m = await go("is there a fishing ban?", m)
    assert (p.intent, p.location.name, p.carried) == (Intent.BAN, "Kochi", ["Kochi"])
    p, m2 = await go("and in Veraval?", m)
    assert (p.intent, p.location.name) == (Intent.BAN, "Veraval")
    p, _ = await go("and in the evening?", m)  # back to the trip, on the day it was about
    assert (p.intent, p.window()[0].astimezone(windows.IST).day) == (Intent.SAFETY, 29)
    p, _ = await go("is there a fishing ban in Atlantis?", m)
    assert p.location is None  # not Kochi


def test_the_page_gets_the_notice(live_from_snapshot):
    def post(q):
        with TestClient(app) as c:
            r = c.post("/ask", json={"query": q, "llm": "none"})
        events = [b.split("\ndata: ", 1) for b in r.text.split("\n\n") if "\ndata: " in b]
        return {e.removeprefix("event: "): json.loads(d) for e, d in events}

    ev = post("Is it safe to go out from Paradip tomorrow?")
    assert ev["verdict"]["ban"] == ev["result"]["ban"]  # with the verdict, before the text
    assert ev["result"]["ban"]["status"] == "in_force"
    assert ev["result"]["ban"]["source_url"] is None  # Odisha's rule is not in the Centre's order
    assert notice("kochi", date(2027, 6, 5)).order_url
    assert post("Is it safe to go out from Kochi tomorrow?")["result"]["ban"] is None
    assert post("Is there a fishing ban at Paradip?")["result"]["ban"] is None  # it is the answer


async def test_the_day_that_counts_is_the_day_of_the_trip(in_june):
    out = await ask("Is it safe to go out from Kochi today?", llm=None, ctx=ToolContext())
    assert "1 June to 31 July 2027" in " ".join(out["brief"].ban)
    assert "10 June to 31 July 2027" in " ".join(out["brief"].ban)  # Kerala's, starting soon
