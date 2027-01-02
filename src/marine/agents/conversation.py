"""Follow-up questions: "What about Veraval?", "and in the evening?", "why?", or just "Kochi".

The page keeps a small `Memory` of what the conversation is about and sends it with the next
question; the server keeps nothing. What a message leaves out is filled in here, by plain code,
from what was said before. The model is only asked what the new message itself says, so it can
never quietly put in a place or a day (CLAUDE.md: never answer for another town, day or zone
than the one asked about). Everything taken over is listed in `Plan.carried` and shown.

A verdict is never carried over. Each question goes through the data and the engine again.

- **Every word understood** (English, Hindi in Latin letters, Tamil, Hindi, Malayalam): no model.
- **A word we do not know**: the model reads the message, with the last question and answer.
- **No model, and an unknown word**: it may be the name of a place, so we ask, never assume.
"""

from __future__ import annotations

import re
from datetime import date, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

from marine.agents import indic
from marine.agents.llm import LLM, LLMUnavailable, complete_structured
from marine.agents.planner import (
    DAY_WORDS,
    HINGLISH,
    KEYWORDS,
    NEEDS_LOCATION,
    PART_WORDS,
    PLANNER_SYSTEM,
    STOP,
    TOPICS,
    VESSEL_WORDS,
    Intent,
    Plan,
    Said,
    ask_back,
    detect_script,
    plan_from,
    read_english,
)
from marine.risk.thresholds import VesselClass
from marine.tools import windows
from marine.tools.locations import (
    INDIC_STEMS,
    LocationQuery,
    ResolvedLocation,
    resolve_location,
    suggest_places,
)
from marine.tools.when import INDIC_WORDS as INDIC_WHEN_WORDS
from marine.tools.when import LATIN_WORDS as LATIN_WHEN_WORDS
from marine.tools.when import read_when
from marine.tools.windows import IST, MAX_DAYS_AHEAD, DayPart, part_or_default

KEEP_FOR = timedelta(hours=3)  # our own choice: after that it is a new conversation
ANSWER_KEPT = 800  # characters of our last answer, enough to know what "that" is


class Memory(BaseModel):
    """What the conversation is about. Holds only what the person said, never our defaults and
    never a verdict."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="", max_length=500)
    answer: str = Field(default="", max_length=ANSWER_KEPT)
    language: str = Field(default="en", max_length=8)
    intent: Intent | None = None  # the last thing asked that needs sea data
    location: ResolvedLocation | None = None
    on: date | None = None  # as a date: after midnight "tomorrow" is another day
    part: DayPart | None = None
    start_hour: int | None = Field(default=None, ge=0, le=23)
    hours: int | None = Field(default=None, ge=1, le=24)
    vessel: VesselClass | None = None
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    speed_kt: float | None = Field(default=None, ge=0, le=40)
    pfz_index: int | None = Field(default=None, ge=1, le=10)
    about_storms: bool = False
    going: bool = False  # they have asked whether to go, now or earlier in the conversation
    at: AwareDatetime | None = None

    @field_validator("intent")
    @classmethod
    def _needs_data(cls, v: Intent | None) -> Intent | None:
        return v if v in TOPICS else None

    @field_validator("location")
    @classmethod
    def _on_the_map(cls, v: ResolvedLocation | None) -> ResolvedLocation | None:
        ok = v is None or (-90 <= v.lat <= 90 and -180 <= v.lon <= 180 and len(v.name) <= 80)
        if not ok:
            raise ValueError("not a place")
        return v

    def fresh(self) -> bool:
        return self.at is not None and abs(windows.utcnow() - self.at) <= KEEP_FOR


def remember(plan: Plan, query: str, before: Memory | None) -> Memory:
    """The memory after this question."""
    now, question = windows.utcnow(), query[:500]
    asked = plan.asked or plan.intent
    if asked not in TOPICS:
        # An explanation or small talk does not change what the conversation is about.
        base = before if before and before.fresh() else Memory()
        return base.model_copy(
            update={"question": question, "answer": "", "language": plan.language, "at": now}
        )
    return Memory(
        question=question,
        language=plan.language,
        intent=asked,
        location=plan.location,
        on=plan.window()[0].astimezone(IST).date() if plan.day_said else None,
        part=plan.part if plan.hours_said and plan.start_hour is None else None,
        start_hour=plan.start_hour % 24
        if plan.hours_said and plan.start_hour is not None
        else None,
        hours=plan.hours if plan.hours_said else None,
        vessel=plan.vessel,
        heading_deg=plan.heading_deg,
        speed_kt=plan.speed_kt,
        pfz_index=plan.pfz_index,
        about_storms=plan.about_storms,
        going=asked in (Intent.SAFETY, Intent.ROUTE)
        or bool(before and before.fresh() and before.going),
        at=now,
    )


# -- do we understand every word? ------------------------------------------------------------------

_LATIN = re.compile(r"[a-z]+")
_FISH = re.compile(r"\bfish(?:es)?\b|\bmachh?li\b|மீன்|मछली|മീൻ|മത്സ്യ")
# Hindi in Latin letters, beyond the words that make a question Hindi (planner.HINGLISH).
_HINDI_LATIN = HINGLISH | frozenset(
    "aur toh to phir fir agar ka ke ki par pe bhi wahan vahan yahan din mujhe batao kyun kyon wala "
    "door samay lagega hawa lehar laher machli bandar ka".split()
)
_FILLER = frozenset(
    "and also but so then or if when what how about where which why who there that this these those "
    "same one it its on by with up us me you your he she they them do does did would could shall "
    "will might may must am was were been being have has had having get got going gone go come "
    "please tell show give check say ok okay well now still again instead rather just only even "
    "not no any some more less much many very really sure exactly mean while before after later "
    "day days time hour hours place harbour harbor port side trip conditions condition situation "
    "sea water like look looking happen happens be here s t re ll ve d m".split()
) - {"mean"}
# Only about something with a distance: "how far is it?" after a fishing zone.
_DISTANCE = frozenset("far long take takes reach distance away close near nearest closest".split())
_BOAT = frozenset(
    "heading head headed course bearing direction degree degrees deg north south east west knot "
    "knots kt kts speed slow fast metre metres meter meters km kilometre kilometres turn towards "
    "toward straight out".split()
)
_LATIN_KNOWN = (
    _FILLER
    | _BOAT
    | STOP
    | _HINDI_LATIN
    | LATIN_WHEN_WORDS
    | {w for table in (DAY_WORDS, PART_WORDS, VESSEL_WORDS) for k in table for w in k.split()}
    | {w for words in KEYWORDS.values() for k in words for w in k.split()}
    | {"zone", "zones", "first", "second", "third", "caution", "unsafe", "bigger"}
    | set(
        "ban bans banned closed close season allowed permitted legal illegal fish trawling trolling "
        "start starts begin begins end ends over until lifted apply applies pabandi kab".split()
    )
) - {"bigger", "than"}
# One-word topics also count with an ending: "winds", "waves", "sailing".
_LATIN_TOPICS = tuple({k for words in KEYWORDS.values() for k in words if " " not in k} - {"eez"})
# "What is a swell?" wants an explanation; "what is the swell?" wants a number.
_EXPLAIN = re.compile(
    r"\bwhat(?:'s| is| are| does| do)\s+(?!the\b|my\b|our\b|it\b|that\b|there\b|its\b|this\b)"
    r"|என்றால் என்ன|அர்த்தம்|मतलब|क्या होता|എന്ന് പറഞ്ഞാൽ|അർത്ഥം"
)
_AGAIN = re.compile(
    r"\bwhy\b|\breally\b|\bsure\b|\bagain\b|\bkyun\b|\bkyon\b|ஏன்|क्यों|എന്തുകൊണ്ട്|എന്താണ് കാരണം"
)
# "So I can go then?" is the safety question again. Decided here, so that the model can never
# take it for small talk and say yes by itself (rule 1).
_MAY_I_GO = re.compile(
    r"\b(?:can|could|should|shall|may|ok(?:ay)?|fine|allowed|better)\b(?:\s+[a-z']+){0,4}?"
    r"\s+(?:go|sail|leave|set\s+out|head\s+out|start)\b(?!\s+wrong)"
    r"|\b(?:safe|unsafe|dangerous|risky)\b"
)
_INDIC_FILLER = (
    # ta
    "அப்ப", "அப்போ", "அப்படி", "அப்புற", "பிறகு", "எப்படி", "என்ன", "இருக்க", "இருக்கு", "இருந்து",
    "பற்றி", "பத்தி", "அங்க", "அங்கே", "அங்கு", "ஏன்", "அது", "அந்த", "இந்த", "எவ்வளவு", "தூர",
    "தடை", "எப்போது", "எப்ப", "முடிய", "முடியும்", "தொடங்", "உள்ள", "நேரம்", "ஆகும்", "போனால்", "போனா", "எங்கே", "நாள்", "ஆனால்", "ஒரு", "அன்று", "அன்னை",
    "கிழமை", "சரி", "மற்றும்", "கடல்", "கடலு", "மீன்", "படகு", "படகி", "நான்", "நாங்கள்", "செல்ல",
    "போக", "நிலை", "திசை", "நோக்கி", "பக்கம்", "மணி", "அடுத்த", "மறுநாள்", "டிகிரி", "நாட்", "மீட்டர்",
    # hi
    "और", "तो", "फिर", "कैसा", "कैसी", "कैसे", "क्या", "है", "हैं", "हो", "रहेग", "रहेंगे", "के",
    "का", "की", "को", "से", "में", "पर", "बारे", "वहाँ", "वहां", "यह", "वह", "वो", "उस", "इस",
    "क्यों", "कितन", "कितनी", "दूर", "समय", "लगेगा", "अगर", "भी", "दिन", "एक", "ही", "अब", "जाने",
    "जाना", "जाए", "सकते", "सकता", "हूँ", "हूं", "मैं", "हम", "समुद्र", "मछली", "नाव", "दिशा", "ओर",
    "प्रतिबंध", "पाबंदी", "रोक", "कब", "खत्म", "ख़त्म", "शुरू", "पकड़ने", "लागू", "तक", "तरफ", "बजे", "डिग्री", "नॉट", "मीटर", "वाले", "वाली", "ठीक", "हाल", "कल", "अगले", "उसके",
    # ml
    "എങ്ങനെ", "എന്ത്", "എന്തു", "എന്താ", "അടുത്ത", "പിറ്റേ", "ഉണ്ട", "ഉണ്ടോ", "ആണ്", "ആണോ", "പിന്നെ", "അപ്പോൾ", "അവിടെ", "നിന്ന്",
    "എത്ര", "ദൂരം", "സമയം", "അത്", "ആ", "ഈ", "ഒരു", "കാര്യം", "പറ്റി", "ദിവസം", "കടൽ", "കടലി",
    "നിരോധ", "ട്രോളി", "എപ്പോൾ", "എന്നാണ്", "തീര", "തുടങ്ങ", "മത്സ്യ", "മീൻ", "ബോട്ട", "പോയാൽ", "പോക", "മണി", "ഡിഗ്രി", "നോട്ട്", "മീറ്റർ", "ദിശ",
)  # fmt: skip
_INDIC_SPLIT = re.compile(r"[\s,.;:!?।॥\"'()\-/]+")


def _indic_known() -> tuple[str, ...]:
    tables = (indic.DAY_WORDS, indic.PART_WORDS, indic.VESSEL_WORDS, indic.COMPASS)
    words = {w for t in tables for k in t for w in _INDIC_SPLIT.split(k)}
    words |= {w for ks in indic.KEYWORDS.values() for k in ks for w in _INDIC_SPLIT.split(k)}
    words |= {w for stem, _ in INDIC_STEMS for w in _INDIC_SPLIT.split(stem)}
    words |= {*INDIC_WHEN_WORDS, *_INDIC_FILLER}
    return tuple(w for w in words if len(w) > 1 or w in _INDIC_FILLER)


_INDIC_KNOWN = _indic_known()


def _words(said: Said) -> list[str]:
    """The Latin words of a message, without the name of the place."""
    text = said.text
    if said.place_name:
        text = re.sub(rf"\b{re.escape(said.place_name)}\b", " ", text, count=1)
    return _LATIN.findall(text)


def unknown_words(said: Said, about: Intent | None = None) -> list[str]:
    """Words of the message that mean nothing to us: perhaps a place, perhaps the whole point."""
    if detect_script(said.text) != "en":
        tokens = [t for t in _INDIC_SPLIT.split(said.text) if t and not t.isdigit()]
        return [t for t in tokens if not t.startswith(_INDIC_KNOWN)]
    known = _LATIN_KNOWN
    if about in (Intent.PFZ, Intent.ROUTE, Intent.BOUNDARY):
        known = known | _DISTANCE
    return [w for w in _words(said) if w not in known and not any(t in w for t in _LATIN_TOPICS)]


def understood(said: Said, before: Memory) -> bool:
    """Is it clear, without a model, what this message adds to the conversation?"""
    if _EXPLAIN.search(said.text) or unknown_words(said, before.intent):
        return False
    says_something = (
        said.intent or said.place or said.day or said.part or said.vessel or said.pfz_index
    )
    return bool(
        says_something
        or said.heading_deg is not None
        or said.speed_kt is not None
        or _names_a_time(said)
        or _NEXT_DAY.search(said.text)
        or _FISH.search(said.text)
        or (before.intent and (_AGAIN.search(said.text) or _MAY_I_GO.search(said.text)))
        or (before.intent and set(_words(said)) & _DISTANCE)
    )


def _names_a_time(said: Said) -> bool:
    w = read_when(said.text, said.part, said.day)
    return w.days is not None or w.start_hour is not None or w.problem is not None


# -- small talk ------------------------------------------------------------------------------------

_THANKS = re.compile(
    r"(?:\s|[.,!]|ok(?:ay)?|thanks?|thank (?:you|u)|thx|great|good|fine|nice|bye|alright|got it"
    r"|very much|so much|a lot|shukriya|dhanya?vaa?d|nandri|nanni|sari|theek hai|bahut"
    r"|நன்றி|மிக்க|ரொம்ப|சரி|धन्यवाद|शुक्रिया|बहुत|ठीक है|നന്ദി|വളരെ|ശരി)+",
    re.IGNORECASE,
)
WELCOME = {
    "en": "You are welcome. Ask me again any time, about another day or another harbour.",
    "ta": "நன்றி. வேறு நாள் அல்லது வேறு துறைமுகம் பற்றி எப்போது வேண்டுமானாலும் கேளுங்கள்.",
    "hi": "आपका स्वागत है। किसी और दिन या किसी और बंदरगाह के बारे में कभी भी पूछिए।",
    "ml": "സന്തോഷം. മറ്റൊരു ദിവസത്തെക്കുറിച്ചോ മറ്റൊരു തുറമുഖത്തെക്കുറിച്ചോ എപ്പോൾ വേണമെങ്കിലും ചോദിക്കൂ.",
}


def thanks(query: str, before: Memory | None) -> Plan | None:
    """ "ok, thanks" is not a question: no data, no model, no verdict."""
    if not _THANKS.fullmatch(query.strip()) or not re.search(r"\w", query):
        return None
    lang = detect_script(query)
    if lang == "en" and before and before.language in WELCOME:
        lang = before.language
    text = WELCOME.get(lang, WELCOME["en"])
    plan = Plan(language=lang, english_query=query, intent=Intent.CLARIFY, clarify_question=text)
    plan.small_talk = True
    return plan


# -- putting the two together ----------------------------------------------------------------------

# "And the day after?" counts from the day we were talking about, not from today.
_NEXT_DAY = re.compile(
    r"\b(?:the\s+)?(?:next|following)\s+day\b|\b(?:the\s+)?day\s+after(?:\s+that)?\b(?!\s+tomorrow)"
    r"|\b(?:a|one)\s+day\s+later\b|\bagle\s+din\b"
    r"|அடுத்த நாள்|(?<!நாளை )(?<!நாளைக்கு )மறுநாள்|(?:उसके )?अगले दिन|അടുത്ത ദിവസം|പിറ്റേന്ന്|പിറ്റേ ദിവസം"
)
# "Is it safe to go there?", asked about a fishing zone, is about the way to it.
_THERE = re.compile(r"\bthere\b|\bthat (?:zone|one|place)\b|அங்க|वहाँ|वहां|wahan|അവിടെ")

_VESSEL_LABEL = {
    VesselClass.TRADITIONAL: "traditional boat",
    VesselClass.MOTORISED: "motorised boat",
    VesselClass.MECHANISED: "mechanised boat",
}


def _language(said: Said, before: Memory) -> str:
    """ "Veraval?" in a Tamil conversation is answered in Tamil: a name has no language."""
    if said.language == "en" and before.language != "en":
        words = _words(said)
        if all(w in _HINDI_LATIN for w in words) and (before.language == "hi" or not words):
            return before.language
    return said.language


def _another_trip(said: Said, before: Memory) -> bool:
    """After "is it safe?" and "any cyclone?", "what about Veraval?" is about going from there. The
    answer must hold the engine's verdict, not only the last detail asked for."""
    if said.vessel or said.heading_deg is not None or said.speed_kt is not None:
        return True
    # "And Veraval?" after a ban question is about the ban there; "and on Friday?" is a trip.
    place = said.place if before.intent != Intent.BAN else None
    new = place or said.day or said.part or _names_a_time(said) or _NEXT_DAY.search(said.text)
    return bool(before.going and new)


def _topic(said: Said, before: Memory) -> Intent | None:
    if said.intent is None:
        if _FISH.search(said.text) or (
            said.pfz_index and before.intent not in (Intent.PFZ, Intent.ROUTE)
        ):
            return Intent.PFZ
        about_going = _MAY_I_GO.search(said.text) or (
            before.intent in (Intent.CONDITIONS, Intent.BAN) and _another_trip(said, before)
        )
        if not (before.intent and about_going):
            return before.intent
    after_a_zone = before.intent in (Intent.PFZ, Intent.ROUTE) and said.place is None
    if said.intent in (None, Intent.SAFETY) and after_a_zone and _THERE.search(said.text):
        return Intent.ROUTE  # the engine then grades the sea along the way
    return said.intent or Intent.SAFETY


def carry_on(query: str, said: Said, before: Memory) -> Plan | None:
    """The plan for what this message says, completed with what was said before. None if the two
    together are still not a question."""
    said = said.model_copy()
    topic = _topic(said, before)
    if topic is None:
        return None
    same_question = said.intent is None
    said.intent, said.language = topic, _language(said, before)
    judged = topic in (Intent.SAFETY, Intent.BOUNDARY, Intent.ROUTE)
    carried: list[str] = []  # shown to the person: only what matters for this answer

    moved = bool(said.place and before.location and said.place.name != before.location.name)
    if said.place is None and before.location is not None:
        said.place = before.location
        carried.append(before.location.name)
    if said.vessel is None and before.vessel is not None:
        said.vessel = before.vessel
        carried += [_VESSEL_LABEL[before.vessel]] * judged
    if same_question or not moved:  # a course steered from one harbour is not one from another
        if said.heading_deg is None and before.heading_deg is not None:
            said.heading_deg = before.heading_deg
            carried += [f"heading {before.heading_deg:g}°"] * judged
        if said.speed_kt is None and before.speed_kt is not None:
            said.speed_kt = before.speed_kt
            carried += [f"{before.speed_kt:g} kt"] * judged
    if same_question:
        said.about_storms |= before.about_storms
    to_the_zone = topic in (Intent.PFZ, Intent.ROUTE) and _THERE.search(said.text)
    if not moved and (same_question or to_the_zone):
        said.pfz_index = said.pfz_index or before.pfz_index

    today = windows.utcnow().astimezone(IST).date()
    on = before.on
    if _NEXT_DAY.search(said.text):
        said.text = _NEXT_DAY.sub(" ", said.text)
        said.day, on = None, (on or today + timedelta(days=1)) + timedelta(days=1)

    if said.place is None and topic in NEEDS_LOCATION:
        text = indic.CLARIFY_PLACE.get(said.language, indic.CLARIFY_PLACE["en"])
        plan = Plan(
            language=said.language,
            english_query=query,
            intent=Intent.CLARIFY,
            location_name=said.place_name,
        )
        plan = ask_back(plan, said, text)
        plan.follows = before.question or None
        if not plan.day_said and on:
            _set_day(plan, said, (on - today).days)
        _keep_hours(plan, before)
        return plan

    plan = plan_from(said, query)
    plan.follows = (before.question or None) if carried or same_question else None
    plan.carried = carried
    if plan.when_problem:
        return plan
    # A fishing-zone advisory holds for a few days, whatever the hour; the plankton trend is not
    # about a day at all.
    by_day = topic not in (Intent.CHLOROPHYLL, Intent.BAN)
    kept_day = not plan.day_said and on is not None
    if kept_day:
        ahead = (on - today).days
        if by_day and ahead > MAX_DAYS_AHEAD:
            plan.asked, plan.intent, plan.when_problem = plan.intent, Intent.CLARIFY, "too_far"
            plan.clarify_question = indic.when_reply("too_far", plan.language)
            return plan
        _set_day(plan, said, ahead)
    kept_hours = _keep_hours(plan, before)
    # From the hours really checked: "at 4 am?" in a talk about today can only mean tomorrow.
    start = plan.window()[0].astimezone(IST)
    if kept_day and by_day and start.date() == on:
        carried.append(f"{start:%a} {start.day} {start:%b}")
    if kept_hours and by_day and topic != Intent.PFZ:
        named = str(before.part or "").replace("_", " ")
        carried.append(named if before.start_hour is None else f"{before.start_hour:02d}:00")
    return plan


def _set_day(plan: Plan, said: Said, ahead: int) -> None:
    """Move the plan to the day the conversation is about, `ahead` days from today."""
    if ahead < 0:  # "tonight", and midnight has passed
        ahead = 0
    if said.part == "night" and plan.start_hour is not None and plan.start_hour < 6:
        ahead += 1  # "at 2 at night" belongs to the night of that day
    plan.days_ahead, plan.day_said = ahead, True
    plan.day = {0: "today", 1: "tomorrow", 2: "day_after"}.get(ahead, plan.day)
    if not plan.hours_said:
        plan.part = part_or_default("today" if ahead == 0 else "tomorrow", None)


def _keep_hours(plan: Plan, before: Memory) -> bool:
    """ "In the evening" holds for the next day asked about too, but "today" means from now."""
    if plan.hours_said or (before.part is None and before.start_hour is None):
        return False
    if (
        plan.day_said
        and plan.day == "today"
        and before.on != plan.window()[0].astimezone(IST).date()
    ):
        return False
    plan.part = before.part or plan.part
    plan.start_hour, plan.hours, plan.hours_said = before.start_hour, before.hours, True
    return True


# -- with the model --------------------------------------------------------------------------------

FOLLOW_UP_SYSTEM = """

The message comes in the middle of a conversation, shown under CONVERSATION. Read it as the next thing said there, and extract ONLY what the new message itself says:
- What it leaves out (place, day, hour, boat, direction) stays null or default. Do NOT copy it from the conversation: our code fills it in.
- If it names ANY place, even one you do not know or that is not on the coast, put it in `location_name` as written.
- Use the conversation only to understand words like "there", "it", "that one", "the second one", or a bare "yes". If the message points to a place or a zone that way, set `location_name` or `pfz_index` to it.
- `intent`: if the message only changes the place, day, hour or boat, or asks why or whether you are sure, use the intent of the conversation. If it asks something new, use the new intent. If it asks what a word means, use general_knowledge and explain the word. Whether they can go, or whether it is safe, is always safety, never general_knowledge.
- `knowledge_answer` explains the word or the thing in general. Never mention their place, their day, their trip or the present conditions in it. Our own words: GO = every check is within the limits for their boat; CAUTION = nothing is over a limit, but at least one check is close to it, so go only with extra care, or wait; DO NOT SAIL = at least one check is over its limit; WATCH, ALERT and WARNING = INCOIS's three levels of sea warning, from lowest to highest.
- Do not use clarify because a place or day is missing when the conversation has one.
- `english_query`: the translation of the new message alone.
- `language`: the language of the new message; if it is only a name or a number, the language of the conversation."""


_NUMBER = re.compile(r"\d(?:[\d.,:]*\d)?")


def _conversation(before: Memory) -> str:
    """The numbers of our last answer are blanked: they are not in this question's ledger, so
    they must not find their way into an explanation (rule 2)."""
    about = [f"intent {before.intent.value}" if before.intent else "nothing settled yet"]
    if before.location:
        about.append(f"place {before.location.name}")
    if before.on:
        about.append(f"day {before.on:%A %d %B}")
    if before.vessel:
        about.append(_VESSEL_LABEL[before.vessel])
    return (
        f'CONVERSATION\nThey asked: "{before.question}"\nLanguage: {before.language}\n'
        f'It was about: {", ".join(about)}\nYou answered: "{_NUMBER.sub("#", before.answer)}"\n\nNEW MESSAGE\n'
    )


# "What about Atlantis?": the word after these is likely a place.
_PLACE_LIKE = re.compile(r"\b(?:what about|how about|and|from|near|off|around|at|in)\s+([a-z]{3,})")


def _missed_place(said: Said, before: Memory) -> str | None:
    """A word that looks like a place and that neither we nor the model could place, in a message
    that says nothing else. The old town must not be taken for it."""
    if said.place or said.day or said.part or said.vessel or said.pfz_index:
        return None
    if said.intent not in (None, before.intent) or said.heading_deg or said.speed_kt:
        return None
    unknown = unknown_words(said, before.intent)
    return next((w for w in _PLACE_LIKE.findall(said.text) if w in unknown), None)


def _ask_which_place(plan: Plan, query: str, said: Said, before: Memory, question: str) -> Plan:
    """Ask back, and forget the old town: "and on Sunday?" after this must not answer for it."""
    out = carry_on(query, said, before.model_copy(update={"location": None}))
    if out is None or out.intent != Intent.CLARIFY:
        return ask_back(plan, said, question)
    out.source, out.clarify_question = plan.source, question
    out.english_query, out.location_name = plan.english_query, plan.location_name
    out.when_problem = None
    return out


async def _read_with_model(llm: LLM, query: str, before: Memory) -> Plan:
    plan = await complete_structured(
        llm, PLANNER_SYSTEM + FOLLOW_UP_SYSTEM, _conversation(before) + query, Plan, max_tokens=600
    )
    plan.source, plan.location, plan.follows = "llm", None, before.question or None
    english = (query if detect_script(query) == "en" else plan.english_query or "").lower()
    if plan.intent in (Intent.GENERAL_KNOWLEDGE, Intent.OFF_TOPIC):
        if _EXPLAIN.search(english) or not _MAY_I_GO.search(english):
            return plan
        plan.intent, plan.knowledge_answer = Intent.SAFETY, None
    said = read_english(english) or Said(language=plan.language, text=english)
    said.language = plan.language
    said.part = indic.own_part(query, english, plan.part)
    said.place_name = plan.location_name
    said.place = (
        resolve_location(LocationQuery(name=plan.location_name)) if plan.location_name else None
    )
    if plan.intent != Intent.CLARIFY:
        said.intent = plan.intent
    if said.day is None and plan.day == "today":
        said.day = "today"  # "at the moment"
    said.vessel = plan.vessel or said.vessel
    said.heading_deg = plan.heading_deg if plan.heading_deg is not None else said.heading_deg
    said.speed_kt = plan.speed_kt if plan.speed_kt is not None else said.speed_kt
    said.pfz_index = plan.pfz_index or said.pfz_index

    if said.place is None:  # a place we do not know: never the old one
        name = plan.location_name = plan.location_name or _missed_place(said, before)
        if name:
            question = indic.not_found_reply(name, suggest_places(name), plan.language)
            return _ask_which_place(plan, query, said, before, question)
    nothing_new = plan.intent == Intent.CLARIFY and not (said.place or said.intent)
    out = None if nothing_new else carry_on(query, said, before)
    if out is None:
        question = plan.clarify_question or indic.CLARIFY_PLACE.get(
            plan.language, indic.CLARIFY_PLACE["en"]
        )
        return ask_back(plan, said, question)
    out.source, out.english_query = "llm", plan.english_query
    return out


async def next_plan(query: str, llm: LLM | None, before: Memory) -> Plan:
    """The plan for a question asked in the middle of a conversation."""
    said = read_english(query) or indic.read_indic(query)
    clear = said is not None and understood(said, before)
    if said and (clear or (said.complete and said.place and detect_script(query) == "en")):
        if plan := carry_on(query, said, before):
            return plan
    why = "not configured"
    if llm is not None:
        try:
            return await _read_with_model(llm, query, before)
        except LLMUnavailable as e:
            why = str(e)
    plan = None
    if said and said.place is not None and not _EXPLAIN.search(said.text):
        plan = carry_on(query, said, before)
    if plan is None:
        plan = indic.offline_clarify(query, why)
        if said and not _EXPLAIN.search(said.text) and unknown_words(said, before.intent):
            # One of those words may be a place.
            plan = _ask_which_place(plan, query, said, before, plan.clarify_question or "")
        plan.follows = before.question or None
    plan.model_unavailable = True
    return plan
