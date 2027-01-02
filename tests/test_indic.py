"""Tamil / Hindi / Malayalam without a model: deterministic planning and the localised
template. Most phrasings here are deliberately NOT in data/question_bank/bank.json — the bank
is the test set for the whole system and must not be what the vocabulary was fitted to.
No network, no model."""

from __future__ import annotations

import json

import pytest

from marine.agents.conversation import Memory
from marine.agents.indic import indic_plan
from marine.agents.localize import localized_template
from marine.agents.planner import Intent, detect_script, make_plan
from marine.agents.synthesis import Brief, verify
from marine.graph import ask
from marine.risk.thresholds import VesselClass
from marine.tools import ToolContext
from marine.tools.locations import LocationQuery, find_indic_place, resolve_location, starts_a_word
from marine.tools.windows import IST, utcnow

T, M, ME = VesselClass.TRADITIONAL, VesselClass.MOTORISED, VesselClass.MECHANISED


@pytest.mark.parametrize(
    "q, intent, place, day, part, vessel, heading, speed",
    [
        # Tamil
        (
            "நாளை அதிகாலை ராமேஸ்வரத்தில் இருந்து கடலுக்குச் செல்லலாமா?",
            "safety",
            "Rameswaram",
            "tomorrow",
            "early_morning",
            None,
            None,
            None,
        ),
        (
            "இன்று இரவு சென்னை கடலில் காற்று எவ்வளவு?",
            "conditions",
            "Chennai",
            "today",
            "night",
            None,
            None,
            None,
        ),
        (
            "தூத்துக்குடிக்கு அருகே மீன் எங்கு கிடைக்கும்?",
            "pfz",
            "Thoothukudi|Tuticorin",
            "tomorrow",
            "morning",
            None,
            None,
            None,
        ),
        (
            "கன்னியாகுமரியில் இருந்து தென்மேற்கு நோக்கி 8 நாட் வேகத்தில் சென்றால் எல்லை எவ்வளவு தூரம்?",
            "boundary",
            "Kanyakumari",
            "tomorrow",
            "morning",
            None,
            225.0,
            8.0,
        ),
        (
            "விசைப்படகில் நாளை கடலூரில் இருந்து போகலாமா?",
            "safety",
            "Cuddalore",
            "tomorrow",
            "morning",
            ME,
            None,
            None,
        ),
        (
            "பாம்பனில் இருந்து மீன்பிடி மண்டலத்துக்கு வழி சொல்லுங்கள்",
            "route",
            "Pamban",
            "tomorrow",
            "morning",
            None,
            None,
            None,
        ),
        (
            "காசிமேட்டில் இருந்து நாளை மாலை வள்ளத்தில் போகலாமா?",
            "safety",
            "Kasimedu",
            "tomorrow",
            "evening",
            T,
            None,
            None,
        ),
        # Hindi
        (
            "परसों शाम ओखा से नाव ले जाना ठीक रहेगा?",
            "safety",
            "Okha",
            "day_after",
            "evening",
            None,
            None,
            None,
        ),
        (
            "मंगलौर के पास आज लहरें कितनी ऊँची हैं?",
            "conditions",
            "Mangalore",
            "today",
            "now",
            None,
            None,
            None,
        ),
        (
            "रत्नागिरी से सबसे नज़दीकी मछली क्षेत्र का रास्ता बताओ",
            "route",
            "Ratnagiri",
            "tomorrow",
            "morning",
            None,
            None,
            None,
        ),
        (
            "क्या पोरबंदर से पश्चिम की ओर १२ नॉट पर चलने से सीमा पार होगी?",
            "boundary",
            "Porbandar",
            "tomorrow",
            "morning",
            None,
            270.0,
            12.0,
        ),
        (
            "विशाखापत्तनम के पास पानी का रंग हरा क्यों है?",
            "chlorophyll",
            "Visakhapatnam",
            "tomorrow",
            "morning",
            None,
            None,
            None,
        ),
        (
            "कल ट्रॉलर लेकर वेरावल से समुद्र में जाऊँ?",
            "safety",
            "Veraval",
            "tomorrow",
            "morning",
            ME,
            None,
            None,
        ),
        # Malayalam
        (
            "നാളെ പുലർച്ചെ നീണ്ടകരയിൽ നിന്ന് കടലിൽ പോകാമോ?",
            "safety",
            "Neendakara",
            "tomorrow",
            "early_morning",
            None,
            None,
            None,
        ),
        (
            "ഇന്ന് കൊല്ലം കടലിൽ തിരമാല എത്ര ഉയരം?",
            "conditions",
            "Quilon",
            "today",
            "now",
            None,
            None,
            None,
        ),
    ],
)
def test_indic_questions_plan_without_a_model(q, intent, place, day, part, vessel, heading, speed):
    p = indic_plan(q)
    assert p is not None, q
    assert p.intent == intent and p.location
    assert any(name.lower() in p.location.name.lower() for name in place.split("|"))
    assert (p.day, p.part, p.vessel) == (day, part, vessel)
    assert (p.heading_deg, p.speed_kt) == (heading, speed)
    assert p.language == detect_script(q) and p.source == "fast_path"


def test_heading_in_degrees_and_speed_in_knots():
    p = indic_plan("நாளை காலை இராமேஸ்வரத்தில் இருந்து 90 டிகிரி திசையில் 8 நாட் வேகத்தில் போகலாமா?")
    assert p and p.intent == "safety" and (p.heading_deg, p.speed_kt) == (90.0, 8.0)
    p = indic_plan("पोरबंदर से २७० डिग्री पर १० नॉट से जाऊँ तो सीमा कितनी दूर?")
    assert p and (p.heading_deg, p.speed_kt) == (270.0, 10.0)


def test_words_inside_other_words_do_not_match():
    # रात (night) inside गुजरात, कल (tomorrow) inside निकलना — whole-word / word-start only.
    p = indic_plan("गुजरात के पोरबंदर से आज निकलना ठीक है?")
    assert p and p.intent == "safety" and (p.day, p.part) == ("today", "now")
    # തിര (wave) begins തിരുവനന്തപുരം: a safety question from there is not about waves.
    p = indic_plan("തിരുവനന്തപുരത്ത് നിന്ന് നാളെ കടലിൽ പോകാമോ?")
    assert p and p.intent == "safety"
    assert not starts_a_word("कलकत्ता", "कल ")


def test_inflected_place_names_are_found_by_stem():
    assert find_indic_place("நாகப்பட்டினத்தில்") == "nagapattinam"
    assert find_indic_place("காசிமேட்டில்") == "kasimedu"
    assert find_indic_place("കൊല്ലത്ത്") == "kollam"
    assert find_indic_place("വിഴിഞ്ഞത്ത്") == "vizhinjam"
    assert find_indic_place("அலைபேசி") is None


def test_unknown_shapes_are_left_to_the_model():
    assert indic_plan("அலை உயரம் என்றால் என்ன?") is None  # general knowledge, no place
    assert indic_plan("मेरे फोन का रिचार्ज कैसे करूँ?") is None
    assert indic_plan("Is it safe off Kochi?") is None  # English has its own fast path


async def test_model_down_tamil_without_place_asks_for_the_harbour_in_tamil():
    p = await make_plan("நாளைக்கு கடல் எப்படி இருக்கும்?", None)
    assert p.intent == Intent.CLARIFY and p.model_unavailable
    assert detect_script(p.clarify_question) == "ta"


@pytest.mark.parametrize(
    "q", ["What is a potential fishing zone?", "அலை உயரம் என்றால் என்ன?", "PFZ क्या होता है?"]
)
async def test_model_down_explanations_are_not_answered_with_which_harbour(q):
    p = await make_plan(q, None)
    assert p.intent == Intent.CLARIFY and p.model_unavailable
    asks_for_place = ("Which harbour", "துறைமுகத்தில் இருந்து போகிறீர்கள்", "किस बंदरगाह")
    assert not any(a in p.clarify_question for a in asks_for_place)


async def test_model_down_off_topic_hindi_says_so_in_hindi():
    p = await make_plan("मेरे फोन का रिचार्ज कैसे करूँ?", None)
    assert p.intent == Intent.CLARIFY and p.model_unavailable
    assert detect_script(p.clarify_question) == "hi"


# -- end to end, network down, no model ------------------------------------------------------


@pytest.mark.parametrize(
    "q, lang",
    [
        ("நாளை காலை கொச்சியில் இருந்து கடலுக்குச் செல்லலாமா?", "ta"),
        ("क्या कल सुबह कोच्चि से समुद्र में जाना सुरक्षित है?", "hi"),
        ("നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?", "ml"),
    ],
)
async def test_offline_safety_answer_in_the_askers_language(network_down, q, lang):
    out = await ask(q, llm=None, ctx=ToolContext())
    ans = out["answer"]
    assert out["plan"].model_unavailable and out["verdict"] is not None
    assert ans.language == lang and detect_script(ans.text) == lang
    assert ans.verification.ok, ans.verification.unsupported
    assert ans.degradation  # rule 3: the answer says it is from the snapshot
    # The fixed English formats were all translated.
    for english in (
        "threshold",
        "Data note",
        "Not available",
        "craft off",
        "checked in two places",
        "out to sea",
        "near the shore",
    ):
        assert english not in ans.text, english


async def test_offline_hindi_route_answer_is_translated_and_verified(network_down):
    out = await ask("कोच्चि से मछली क्षेत्र तक का रास्ता बताओ", llm=None, ctx=ToolContext())
    ans = out["answer"]
    assert out["geo"].route and out["geo"].route.found
    assert ans.verification.ok and detect_script(ans.text) == "hi"
    for english in ("suggested route", "legs:", "navigation chart", "straight line"):
        assert english not in ans.text, english


async def test_offline_tamil_chlorophyll_answer_is_translated_and_verified(network_down):
    out = await ask("கொச்சி அருகே மீன் பிடிப்பு ஏன் குறைந்து வருகிறது?", llm=None, ctx=ToolContext())
    ans = out["answer"]
    assert out["plan"].intent == Intent.CHLOROPHYLL
    assert ans.verification.ok, ans.verification.unsupported
    assert "baseline" not in ans.text and "interpretation" not in ans.text


def test_localised_lines_keep_every_number():
    b = Brief(
        intent=Intent.SAFETY,
        language="ta",
        location="Rameswaram",
        window="Tue 20 Oct 05:00–12:00 IST",
        verdict="DO NOT SAIL",
        verdict_status="verdict",
        vessel="traditional",
        reasons=[
            "wind 28.5 kt ≥ no-go threshold 23.3 kt; gusts to 33.1 kt reach the no-go threshold",
            "visibility 1.4 km ≤ no-go threshold 2 km",
            "current heading crosses Sri Lanka - India in 42 min",
        ],
        conditions=["wave height 1.12 m [obs_1; x]"],
        boundary=[
            "position: inside India's EEZ; nearest maritime boundary: Sri Lanka - India "
            "(Sri Lanka) 14.6 km to the ESE"
        ],
        allowed_numbers={28.5, 23.3, 33.1, 1.4, 2, 42, 1.12, 14.6, 5, 12, 20},
    )
    text = localized_template(b)
    assert verify(text, b).ok
    for n in ("28.5", "23.3", "33.1", "1.4", "42", "1.12", "14.6"):
        assert n in text
    assert "threshold" not in text and "nearest maritime boundary" not in text


@pytest.mark.parametrize("lang", ["ta", "hi", "ml"])
def test_both_places_are_named_in_the_askers_language(lang):
    b = Brief(
        intent=Intent.SAFETY,
        language=lang,
        location="Kochi",
        window="Sat 26 Dec 05:00–12:00 IST",
        verdict="DO NOT SAIL",
        verdict_status="verdict",
        vessel="traditional",
        places=(
            "checked in two places: near the shore — GO; 30 km out to sea (WSW) — DO NOT SAIL; "
            "the worse one decides"
        ),
        offshore="30 km out to sea (WSW): waves 2.1 m (period 8.05 s), wind 21 kt, gusts 26.4 kt",
        reasons=[
            "wave_height 2.1 m ≥ no-go threshold 2 m — 30 km out to sea (WSW)",
            "wind 21 kt ≥ caution threshold 19 kt — at both places, worst 30 km out to sea (WSW)",
            "visibility 4 km ≤ caution threshold 5 km — near the shore",
        ],
        conditions=["wave height 1.4 m [obs_1; x]"],
        allowed_numbers={30, 2.1, 2, 8.05, 21, 19, 26.4, 4, 5, 1.4, 12, 26},
    )
    text = localized_template(b)
    assert verify(text, b).ok, verify(text, b).unsupported
    for n in ("30", "2.1", "8.05", "21", "26.4", "1.4"):
        assert n in text
    # Only the bracketed verdict and compass codes, the place name and the date stay in English.
    for english in ("shore", "out to sea", "places", "waves", "worst", "decides", "threshold"):
        assert english not in text, english


# -- the asker's own word for the part of the day (BUILD_LOG Step 62) ------------------------------


class Translator:
    """A model that puts the question into English as it is told to."""

    name = "fake"

    def __init__(self, english, **plan):
        self.plan = {"language": "hi", "english_query": english, "intent": "safety", **plan}

    async def complete(self, *a, **k):
        return json.dumps(self.plan)


EARLY = "early_morning"


@pytest.mark.parametrize(
    "query, english, picked, hours",
    [
        # As on the live site, 2027-01-02: only 03:00 to 08:00 was checked for a morning trip.
        ("क्या कल सुबह वेरावल से समुद्र में जाना सुरक्षित है?", "tomorrow morning", EARLY, (5, 12)),
        ("நாளை காலை வெராவலில் இருந்து கடலுக்கு போகலாமா?", "early tomorrow morning", EARLY, (5, 12)),
        ("നാളെ രാവിലെ വെരാവലിൽ നിന്ന് കടലിൽ പോകാമോ?", "before dawn tomorrow", EARLY, (5, 12)),
        ("कल शाम को वेरावल से जा सकते हैं?", "tomorrow night", "night", (17, 21)),
        # Left out of the translation altogether.
        ("कल शाम को वेरावल से जा सकते हैं?", "tomorrow", "morning", (17, 21)),
        ("நாளை சாயங்காலம் வெராவலில் இருந்து போகலாமா?", "tomorrow", "morning", (17, 21)),
        ("നാളെ വൈകിട്ട് വെരാവലിൽ നിന്ന് പോകാമോ?", "tomorrow", "morning", (17, 21)),
        # Early is early, in their words too.
        ("कल सुबह जल्दी वेरावल से जा सकते हैं?", "tomorrow morning", "morning", (3, 8)),
        ("நாளை அதிகாலை வெராவலில் இருந்து போகலாமா?", "tomorrow morning", "morning", (3, 8)),
        ("നാളെ അതിരാവിലെ വെരാവലിൽ നിന്ന് പോകാമോ?", "tomorrow morning", "morning", (3, 8)),
        # A language whose words we do not know: the translation, and not the separate pick.
        ("రేపు ఉదయం వెరావల్ నుండి వెళ్ళవచ్చా?", "tomorrow morning", EARLY, (5, 12)),
        ("రేపు తెల్లవారుజామున వెరావల్ నుండి వెళ్ళవచ్చా?", "early tomorrow morning", "morning", (3, 8)),
        # Two parts of the day: only the model can tell which one is meant.
        ("सुबह समुद्र ख़राब था, कल शाम वेरावल से जा सकते हैं?", "tomorrow evening", "evening", (17, 21)),
    ],
)
async def test_the_askers_word_for_the_hours_decides(query, english, picked, hours):
    text = f"is it safe to go to sea from Veraval {english}?"
    chennai = resolve_location(LocationQuery(name="Chennai"))
    for before in (None, Memory(location=chennai, question="x", at=utcnow())):
        llm = Translator(text, location_name="Veraval", part=picked, day="tomorrow")
        plan = await make_plan(query, llm, before=before)
        start, end = (t.astimezone(IST) for t in plan.window())
        assert (start.hour, end.hour) == hours, plan.source
        assert plan.location.name == "Veraval"


@pytest.mark.parametrize(
    "query, hours",
    [
        ("is it safe off Kochi tomorrow morning?", (5, 12)),
        ("is it safe off Kochi early tomorrow morning?", (3, 8)),
        ("kal subah jaldi Kochi se jana safe hai kya?", (3, 8)),
        ("is it too early to go from Kochi tomorrow morning?", (5, 12)),
    ],
)
async def test_early_morning_in_latin_letters(query, hours):
    llm = Translator(query, language="en", location_name="Kochi", part="night", day="tomorrow")
    plan = await make_plan(query, llm)
    assert tuple(t.astimezone(IST).hour for t in plan.window()) == hours


async def test_a_clock_time_still_decides():
    q = "कल सुबह 4 बजे वेरावल से जा सकते हैं?"
    llm = Translator("can I go from Veraval at 4 am tomorrow?", location_name="Veraval")
    plan = await make_plan(q, llm)
    assert plan.window()[0].astimezone(IST).hour == 4


async def test_yesterday_is_not_turned_into_tomorrow():
    """कल is both. Only the part of the day is taken from the asker's word, never the day."""
    llm = Translator("was it safe off Veraval yesterday morning?", location_name="Veraval")
    plan = await make_plan("क्या कल सुबह वेरावल में समुद्र ठीक था?", llm)
    assert plan.intent == Intent.CLARIFY and plan.when_problem == "past"
