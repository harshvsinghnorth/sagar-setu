"""Deterministic planning for Tamil, Hindi and Malayalam questions — no model needed.

The language model plans anything unusual, but with the network down (CLAUDE.md rule 3) a
fisherman asking in Tamil must still get an answer. This is the Indic counterpart of the
English fast path: keyword stems per intent, day and time words, boat words, a heading from a
compass word, a speed in knots, and harbour names written in Tamil, Devanagari and Malayalam
script mapped to the landing-centre names the resolver knows (`tools.locations.INDIC_NAMES`).

Matching is by substring on STEMS, because Tamil and Malayalam attach case endings to the
word: "நாகப்பட்டினத்தில்" (at Nagapattinam) contains the stem "நாகப்பட்டின". Hindi keeps
postpositions as separate words (से, के), so whole words work there.

The vocabulary was written from general fishing usage, not from the question bank; the bank
is the test set (see tests/test_indic.py for phrasings that are not in the bank). A native
speaker should review it — logged in docs/BUILD_LOG.md.
"""

from __future__ import annotations

import re
from datetime import timedelta

from marine.agents.planner import (
    BAN_WORDS,
    NEEDS_LOCATION,
    STORM_WORDS,
    Day,
    DayPart,
    Intent,
    Plan,
    Said,
    ask_back,
    detect_script,
    parts_named,
    plan_from,
    read_english,
)
from marine.risk.thresholds import VesselClass
from marine.tools import LocationQuery, ResolvedLocation, resolve_location, windows
from marine.tools.locations import find_indic_place, starts_a_word
from marine.tools.when import Problem
from marine.tools.windows import IST, MAX_DAYS_AHEAD

SUPPORTED = ("ta", "hi", "ml")

# Checked in this order — the same priority as the English fast path: a route phrase first,
# then fish-finding, then safety, boundary, productivity, conditions.
KEYWORDS: dict[Intent, tuple[str, ...]] = {
    Intent.ROUTE: (
        # ta: way, path, how to go/reach
        "வழி",
        "பாதை",
        "எப்படி செல்வது",
        "எப்படி போவது",
        "எப்படி அடைவது",
        # hi
        "रास्ता",
        "रास्ते",
        "मार्ग",
        "कैसे पहुँच",
        "कैसे पहुंच",
        # ml
        "വഴി",
        "റൂട്ട്",
    ),
    Intent.PFZ: (
        "மீன் எங்கே",
        "மீன் எங்கு",
        "மீன் கிடைக்கும்",
        "மீன்பிடி மண்டல",
        "மீன் மண்டல",
        "மீன்பிடி பகுதி",
        "மீன் அதிகம்",
        "मछली कहाँ",
        "मछली कहां",
        "मछली मिल",
        "मछली वाले क्षेत्र",
        "मछली पकड़ने का क्षेत्र",
        "मत्स्य क्षेत्र",
        "मछली ज़्यादा",
        "मछली ज्यादा",
        "മീൻ എവിടെ",
        "മത്സ്യ മേഖല",
        "മീൻ കിട്ടും",
        "മീൻ ലഭിക്കും",
        "pfz",
        "PFZ",
    ),
    Intent.SAFETY: (
        "போகலாமா",
        "செல்லலாமா",
        "போகலாம்",
        "பாதுகாப்பா",
        "பாதுகாப்பான",
        "ஆபத்",
        "போகக்கூடாதா",
        "போவது சரியா",
        "கடலுக்கு போக",
        "கடலுக்குச் செல்",
        "सुरक्षित",
        "खतरा",
        "ख़तरा",
        "खतरनाक",
        "जाना ठीक",
        "जा सकत",
        "जाऊं",
        "जाऊँ",
        "जाएं",
        "निकल",
        "नाव ले जा",
        "समुद्र में जा",
        "പോകാമോ",
        "പോകാൻ പറ്റുമോ",
        "സുരക്ഷിത",
        "അപകട",
    ),
    Intent.BOUNDARY: (
        "எல்லை",
        "இலங்கை",
        "கைது",
        "தாண்டு",
        "सीमा",
        "बॉर्डर",
        "पाकिस्तान",
        "श्रीलंका",
        "गिरफ्तार",
        "गिरफ़्तार",
        "पार कर",
        "അതിർത്തി",
        "ശ്രീലങ്ക",
        "അറസ്റ്റ്",
    ),
    Intent.CHLOROPHYLL: (
        "பிடிப்பு குறை",
        "குறைந்து வருகிறது",
        "மீன் குறை",
        "நீரின் நிறம்",
        "நிறம் மாறி",
        "பச்சை நிற",
        "पानी का रंग",
        "रंग बदल",
        "मछली कम",
        "कम मछली",
        "पकड़ कम",
        "हरा पानी",
        "മീൻ കുറ",
        "വെള്ളത്തിന്റെ നിറം",
        "നിറം മാറി",
    ),
    Intent.CONDITIONS: (
        "அலை ",
        "அலைக",
        "அலைய",
        "காற்று",
        "நீரோட்ட",
        "மூடுபனி",
        "பார்வை",
        "வெப்பநிலை",
        "கடல் எப்படி",
        "लहर",
        "हवा",
        "धारा",
        "कोहरा",
        "दृश्यता",
        "तापमान",
        "समुद्र कैसा",
        "मौसम कैसा",
        "തിര ",
        "തിരമാല",
        "തിരയുടെ",
        "കാറ്റ്",
        "ഒഴുക്ക്",
        "മൂടൽമഞ്ഞ്",
        "കടൽ എങ്ങനെ",
        # a cyclone, a storm, lightning, an official warning
        "எச்சரிக்கை",
        "கள்ளக்கடல்",
        "चेतावनी",
        "മുന്നറിയിപ്പ്",
        "കള്ളക്കടൽ",
        "புயல்",
        "சூறாவளி",
        "மின்னல்",
        "चक्रवात",
        "तूफ़ान",
        "तूफान",
        "बिजली",
        "ചുഴലിക്കാറ്റ്",
        "കൊടുങ്കാറ്റ്",
        "മിന്നൽ",
        "ഇടിമിന്നൽ",
    ),
}
# Bare intent order as checked; PFZ before SAFETY because "where will I find fish" questions
# often also say "go" ("மீன் பிடிக்க எங்கே போகலாம்?").
ORDER = (
    Intent.ROUTE,
    Intent.PFZ,
    Intent.SAFETY,
    Intent.BOUNDARY,
    Intent.CHLOROPHYLL,
    Intent.CONDITIONS,
)

# Dict order is priority: "day after tomorrow" before "tomorrow".
DAY_WORDS: dict[str, Day] = {
    "நாளை மறுநாள்": "day_after",
    "நாளைக்கு மறுநாள்": "day_after",
    "நாளை": "tomorrow",
    "இன்று": "today",
    "இன்னைக்கு": "today",
    "இப்போது": "today",
    "இப்ப": "today",
    "परसों": "day_after",
    "कल ": "tomorrow",  # also "yesterday", but a forward-looking question means tomorrow
    "आज": "today",
    "अभी": "today",
    "മറ്റന്നാൾ": "day_after",
    "നാളെ": "tomorrow",
    "ഇന്ന്": "today",
    "ഇപ്പോൾ": "today",
}
PART_WORDS: dict[str, DayPart] = {
    "அதிகாலை": "early_morning",
    "விடியற்காலை": "early_morning",
    "காலை சீக்கிர": "early_morning",
    "காலையில் சீக்கிர": "early_morning",
    "காலை": "morning",
    "மதியம்": "afternoon",
    "மாலை": "evening",
    "சாயங்கால": "evening",
    "சாயந்தர": "evening",
    "சாயந்திர": "evening",
    "இரவு": "night",
    "तड़के": "early_morning",
    "भोर": "early_morning",
    "सुबह-सुबह": "early_morning",
    "सुबह सुबह": "early_morning",
    "सुबह जल्दी": "early_morning",
    "जल्दी सुबह": "early_morning",
    "सुबह सवेरे": "early_morning",
    "सुबह-सवेरे": "early_morning",
    "सुबह": "morning",
    "सवेरे": "morning",
    "दोपहर": "afternoon",
    "शाम": "evening",
    "रात": "night",
    "പുലർച്ചെ": "early_morning",
    "അതിരാവിലെ": "early_morning",
    "രാവിലെ നേരത്തെ": "early_morning",
    "രാവിലെ": "morning",
    "ഉച്ച": "afternoon",
    "വൈകുന്നേര": "evening",
    "വൈകിട്ട": "evening",
    "രാത്രി": "night",
}
VESSEL_WORDS: dict[str, VesselClass] = {
    "கட்டுமர": VesselClass.TRADITIONAL,
    "வள்ள": VesselClass.TRADITIONAL,
    "நாட்டுப்பட": VesselClass.TRADITIONAL,
    "நாட்டுப் பட": VesselClass.TRADITIONAL,
    "பைபர் பட": VesselClass.TRADITIONAL,
    "விசைப்பட": VesselClass.MECHANISED,
    "விசைப் பட": VesselClass.MECHANISED,
    "இழுவை": VesselClass.MECHANISED,
    "डोंगी": VesselClass.TRADITIONAL,
    "छोटी नाव": VesselClass.TRADITIONAL,
    "मोटर": VesselClass.MOTORISED,
    "ट्रॉलर": VesselClass.MECHANISED,
    "ट्रालर": VesselClass.MECHANISED,
    "വള്ളം": VesselClass.TRADITIONAL,
    "ട്രോളർ": VesselClass.MECHANISED,
}
# Longest first so "வடகிழக்கு" (north-east) wins over "கிழக்கு" (east).
COMPASS: dict[str, float] = dict(
    sorted(
        {
            "வடகிழக்கு": 45,
            "தென்கிழக்கு": 135,
            "தென்மேற்கு": 225,
            "வடமேற்கு": 315,
            "வடக்கு": 0,
            "கிழக்கு": 90,
            "தெற்கு": 180,
            "மேற்கு": 270,
            "उत्तर-पूर्व": 45,
            "पूर्वोत्तर": 45,
            "दक्षिण-पूर्व": 135,
            "दक्षिण-पश्चिम": 225,
            "उत्तर-पश्चिम": 315,
            "उत्तर": 0,
            "पूर्व": 90,
            "दक्षिण": 180,
            "पश्चिम": 270,
            "വടക്കുകിഴക്ക്": 45,
            "തെക്കുകിഴക്ക്": 135,
            "തെക്കുപടിഞ്ഞാറ്": 225,
            "വടക്കുപടിഞ്ഞാറ്": 315,
            "വടക്ക്": 0,
            "കിഴക്ക്": 90,
            "തെക്ക്": 180,
            "പടിഞ്ഞാറ്": 270,
        }.items(),
        key=lambda kv: -len(kv[0]),
    )
)
_DIGITS = {
    ord(c): str(i)
    for digits in ("०१२३४५६७८९", "௦௧௨௩௪௫௬௭௮௯", "൦൧൨൩൪൫൬൭൮൯")
    for i, c in enumerate(digits)
}
_DEGREES = re.compile(r"(\d{1,3})\s*(?:டிகிரி|डिग्री|ഡിഗ്രി|°|degrees?)")
# "8 நாட்" is knots, "3 நாட்கள்" is days. A number after the word for wind is the wind's.
_SPEED = re.compile(r"(\d{1,3}(?:\.\d)?)\s*(?:நாட்(?!க|ட)|नॉट|नाट|നോട്ട്|knots?|kt)")
_WIND = re.compile(r"(?:காற்று|காற்றின்|हवा|കാറ്റ്|കാറ്റിന്റെ)[^,.?!।]{0,20}$")
_LENGTH = re.compile(r"(\d{1,2}(?:\.\d)?)\s*(?:மீட்டர்|மீ(?!\S)|मीटर|മീറ്റർ|m\b)")
_BOAT = re.compile(r"படகு|படகி|வள்ள|नाव|नौका|बोट|जहाज|ബോട്ട|വള്ള|boat")
# A compass word is the boat's direction only with a word for "direction" or "towards".
_TOWARDS = re.compile(r"திசை|நோக்கி|பக்கம்|दिशा|की ओर|की तरफ|ദിശ|ഭാഗത്തേക്ക|ലേക്ക")


def find_place(text: str) -> tuple[str, ResolvedLocation] | None:
    """The harbour named in the text (longest stem in the shared table), resolved."""
    latin = find_indic_place(text)
    r = resolve_location(LocationQuery(name=latin)) if latin else None
    return (r.name, r) if r else None


def detect_intent(text: str) -> Intent | None:
    return next((i for i in ORDER if any(starts_a_word(text, k) for k in KEYWORDS[i])), None)


def _first(table: dict, text: str):
    return next((v for k, v in table.items() if starts_a_word(text, k)), None)


def read_indic(query: str) -> Said | None:
    """What a Tamil / Hindi / Malayalam message says, or None for another script."""
    lang = detect_script(query)
    if lang not in SUPPORTED:
        return None
    q = query.translate(_DIGITS)
    intent = Intent.BAN if BAN_WORDS.search(q) else detect_intent(q)
    loc = find_place(q)
    vessel = _first(VESSEL_WORDS, q)
    m = _LENGTH.search(q)
    if vessel is None and m and _BOAT.search(q):
        vessel = VesselClass.from_length_m(float(m.group(1)))
    sm = next((x for x in _SPEED.finditer(q) if not _WIND.search(q[: x.start()])), None)
    hm = _DEGREES.search(q)
    heading = (
        float(hm.group(1))
        if hm
        else _first(COMPASS, q)
        if (sm or intent == Intent.BOUNDARY or _TOWARDS.search(q))
        else None
    )
    return Said(
        language=lang,
        text=q,
        intent=intent,
        place_name=loc[0] if loc else None,
        place=loc[1] if loc else None,
        day=_first(DAY_WORDS, q),
        part=_first(PART_WORDS, q),
        vessel=vessel,
        heading_deg=heading,
        speed_kt=float(sm.group(1)) if sm else None,
        about_storms=STORM_WORDS.search(q) is not None,
    )


def own_part(query: str, english: str, model: DayPart | None) -> DayPart | None:
    """The part of the day a question names, or None if it names none. The asker's own word
    decides, then the model's translation of it. The model's own pick counts only where more
    than one is named ("it was rough this morning, can I go in the evening?").

    Seen live 2027-01-02: for सुबह (morning) the model picked "early_morning", and the hours
    after 08:00 were not checked."""
    found: set[DayPart] = set()
    if detect_script(query) in SUPPORTED:
        found = {p for w, p in PART_WORDS.items() if starts_a_word(query, w)}
    found = found or parts_named(english)
    if "early_morning" in found:
        found.discard("morning")  # "early morning" holds both words
    return found.pop() if len(found) == 1 else model if found else None


def indic_plan(query: str) -> Plan | None:
    """A Plan for a Tamil / Hindi / Malayalam question in the common shapes, else None (the
    model, if reachable, plans the rest)."""
    said = read_indic(query)
    return plan_from(said, query) if said and said.complete else None


# -- what to say when the model is needed but unreachable ----------------------------------

CLARIFY_PLACE = {
    "en": "Which harbour or landing centre are you going from? For example: 'Is it safe off "
    "Kochi tomorrow morning?'",
    "ta": "எந்தத் துறைமுகத்தில் இருந்து போகிறீர்கள்? உதாரணம்: 'நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?'",
    "hi": "आप किस बंदरगाह या घाट से जा रहे हैं? जैसे: 'क्या कल सुबह वेरावल से समुद्र में जाना सुरक्षित है?'",
    "ml": "ഏത് തുറമുഖത്തു നിന്നാണ് പോകുന്നത്? ഉദാഹരണം: 'നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?'",
}
MODEL_DOWN = {
    "en": "The language model is unavailable ({why}), so I can only answer the common "
    "questions right now: safety, waves and wind, fishing zones, the border and routes, for a "
    "named harbour. For example: 'Is it safe off Kochi tomorrow morning?'",
    "ta": "மொழி மாதிரி இப்போது கிடைக்கவில்லை ({why}). இப்போது ஒரு துறைமுகத்தின் பெயருடன் "
    "கேட்கும் கேள்விகளுக்கு மட்டும் பதில் தர முடியும்: பாதுகாப்பு, அலை, காற்று, மீன் "
    "கிடைக்கும் பகுதி, எல்லை, வழி. உதாரணம்: 'நாளை காலை கொச்சியில் இருந்து கடலுக்கு போகலாமா?'",
    "hi": "भाषा मॉडल अभी उपलब्ध नहीं है ({why})। अभी मैं किसी बंदरगाह के नाम के साथ पूछे गए "
    "आम सवालों का ही जवाब दे सकता हूँ: सुरक्षा, लहर, हवा, मछली क्षेत्र, सीमा और रास्ता। जैसे: "
    "'क्या कल सुबह वेरावल से समुद्र में जाना सुरक्षित है?'",
    "ml": "ഭാഷാ മോഡൽ ഇപ്പോൾ ലഭ്യമല്ല ({why}). ഒരു തുറമുഖത്തിന്റെ പേരോടെ ചോദിക്കുന്ന "
    "സാധാരണ ചോദ്യങ്ങൾക്ക് മാത്രമേ ഇപ്പോൾ ഉത്തരം നൽകാനാകൂ: സുരക്ഷ, തിര, കാറ്റ്, മത്സ്യ മേഖല, "
    "അതിർത്തി, വഴി. ഉദാഹരണം: 'നാളെ രാവിലെ കൊച്ചിയിൽ നിന്ന് കടലിൽ പോകാമോ?'",
}

# A day the forecast cannot answer. A native speaker should check these, like the rest.
WHEN_REPLY: dict[Problem, dict[str, str]] = {
    "past": {
        "en": "I can only look ahead, not back. Ask me about any day from today to {last}.",
        "ta": "கடந்து போன நாளைப் பற்றி என்னால் சொல்ல முடியாது. இன்று முதல் {last} வரை உள்ள ஒரு "
        "நாளைப் பற்றிக் கேளுங்கள்.",
        "hi": "मैं बीते हुए दिन के बारे में नहीं बता सकता। आज से {last} तक के किसी दिन के बारे में पूछिए।",
        "ml": "കഴിഞ്ഞുപോയ ദിവസത്തെക്കുറിച്ച് പറയാൻ കഴിയില്ല. ഇന്നു മുതൽ {last} വരെയുള്ള ഒരു ദിവസത്തെക്കുറിച്ച് ചോദിക്കൂ.",
    },
    "too_far": {
        "en": "My sea forecast only reaches {last}. Ask me about a day up to then.",
        "ta": "என்னிடம் உள்ள கடல் முன்னறிவிப்பு {last} வரை மட்டுமே. அதற்குள் உள்ள ஒரு நாளைப் பற்றிக் கேளுங்கள்.",
        "hi": "मेरे पास समुद्र का पूर्वानुमान सिर्फ़ {last} तक का है। तब तक के किसी दिन के बारे में पूछिए।",
        "ml": "എന്റെ പക്കലുള്ള കടൽ പ്രവചനം {last} വരെ മാത്രമാണ്. അതിനുള്ളിലുള്ള ഒരു ദിവസത്തെക്കുറിച്ച് ചോദിക്കൂ.",
    },
    "which_day": {
        "en": "I check one trip at a time. Which day are you going? I can look ahead to {last}.",
        "ta": "ஒரு நேரத்தில் ஒரு பயணத்தை மட்டுமே சரிபார்க்க முடியும். எந்த நாளில் போகிறீர்கள்? {last} "
        "வரை பார்க்க முடியும்.",
        "hi": "मैं एक बार में एक ही यात्रा की जाँच करता हूँ। आप किस दिन जा रहे हैं? मैं {last} तक देख सकता हूँ।",
        "ml": "ഒരു സമയം ഒരു യാത്ര മാത്രമേ പരിശോധിക്കാനാകൂ. ഏത് ദിവസമാണ് പോകുന്നത്? {last} വരെ നോക്കാം.",
    },
}
NOT_FOUND = {
    "en": (
        "I do not know a harbour called '{name}'.{hint} Which harbour or landing centre do you mean?",
        " Did you mean {places}?",
        " or ",
    ),
    "ta": (
        "'{name}' என்ற இடம் எனக்குத் தெரியவில்லை.{hint} எந்தத் துறைமுகத்தைச் சொல்கிறீர்கள்?",
        " {places} என்ற இடமா?",
        " அல்லது ",
    ),
    "hi": (
        "मुझे '{name}' नाम का बंदरगाह नहीं मिला।{hint} आप किस बंदरगाह या घाट की बात कर रहे हैं?",
        " क्या आपका मतलब {places} है?",
        " या ",
    ),
    "ml": (
        "'{name}' എന്ന തുറമുഖം എനിക്കറിയില്ല.{hint} ഏത് തുറമുഖമാണ് ഉദ്ദേശിച്ചത്?",
        " {places} ആണോ ഉദ്ദേശിച്ചത്?",
        " അല്ലെങ്കിൽ ",
    ),
}


def when_reply(problem: Problem, lang: str) -> str:
    last = windows.utcnow().astimezone(IST) + timedelta(days=MAX_DAYS_AHEAD)
    table = WHEN_REPLY[problem]
    return table.get(lang, table["en"]).format(last=f"{last:%a} {last.day} {last:%b}")


def not_found_reply(name: str, places: list[str], lang: str) -> str:
    text, hint, either = NOT_FOUND.get(lang, NOT_FOUND["en"])
    return text.format(name=name, hint=hint.format(places=either.join(places)) if places else "")


# "What is …" / "what does … mean" — asks for an explanation, not a place's forecast.
EXPLAIN = (
    "what is",
    "what are",
    "what does",
    "what do",
    "meaning of",
    "explain",
    "why is",
    "why do",
    "why does",
    "என்றால் என்ன",
    "என்ன அர்த்தம்",
    "ஏன்",
    "क्या होता है",
    "क्या है",
    "मतलब",
    "क्यों",
    "എന്താണ്",
    "എന്ന് പറഞ്ഞാൽ",
    "എന്തുകൊണ്ട്",
)


def offline_clarify(query: str, why: str) -> Plan:
    """The reply when the deterministic paths could not plan the question and the model is
    unreachable — in the asker's language. If the question clearly asks for live data but
    names no place, ask for the harbour; otherwise (an explanation, small talk, anything
    unrecognised) say what can be answered without the model."""
    lang = detect_script(query)
    q = query.lower().translate(_DIGITS)
    if lang == "en":
        from marine.agents.planner import KEYWORDS as EN_KEYWORDS
        from marine.agents.planner import _mentions

        intent = next(
            (i for i, ws in EN_KEYWORDS.items() if any(_mentions(q, w) for w in ws)), None
        )
    else:
        intent = detect_intent(q)
    explaining = any(e in q for e in EXPLAIN)
    needs_place = intent is not None and intent in NEEDS_LOCATION and not explaining
    table = CLARIFY_PLACE if needs_place else MODEL_DOWN
    short = why.split(" (")[0]  # "gemini: host unreachable", not the breaker's timings
    text = table.get(lang, table["en"]).format(why=short)
    plan = Plan(language=lang, english_query=query, intent=Intent.CLARIFY, clarify_question=text)
    said = (read_english(query) if lang == "en" else read_indic(query)) if needs_place else None
    return ask_back(plan, said, text) if said else plan
