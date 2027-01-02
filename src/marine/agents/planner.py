"""The Planner — the only free-form LLM step. Turns a question in any language into a
typed `Plan`: language, English query, intent, location, window, vessel, heading.

Two paths:
- **fast path** (no model): English/Latin-script questions in the common shapes are parsed
  deterministically — location name, day-part words, intent keywords. ~1 ms, and most
  demo questions take it. This is how we live inside the 600 ms planner budget on a free
  tier whose round-trip is 2–3 s.
- **LLM path**: everything else (Indic scripts, vague phrasing, follow-ups). One call does
  language detection, translation and intent in a single JSON object.

The task DAG is derived from the intent by `tasks_for` — typed and explicit, so independent
fetches are marked parallel by construction rather than by prompt luck.
"""

from __future__ import annotations

import re
import time
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, Field, field_validator
from pydantic.json_schema import SkipJsonSchema

from marine.agents.llm import LLM, LLMUnavailable, complete_structured
from marine.risk.thresholds import VesselClass
from marine.tools.locations import (
    ALIASES,
    LocationQuery,
    ResolvedLocation,
    resolve_location,
    suggest_places,
)
from marine.tools.when import Problem, read_when
from marine.tools.windows import Day, DayPart, days_ahead, named_window, part_or_default

if TYPE_CHECKING:
    from marine.agents.conversation import Memory


class Intent(StrEnum):
    SAFETY = "safety"  # go / no-go for a trip
    PFZ = "pfz"  # where are the fish (INCOIS advisory)
    BOUNDARY = "boundary"  # distance to / crossing of IMBL / EEZ
    ROUTE = "route"  # best / safest way to a fishing zone
    CONDITIONS = "conditions"  # waves, wind, visibility, currents, SST — no verdict asked
    CHLOROPHYLL = "chlorophyll"  # productivity, catch decline, anomaly
    BAN = "fishing_ban"  # is fishing banned by law, from when, for which boats
    GENERAL_KNOWLEDGE = "general_knowledge"  # marine knowledge, no live data needed
    OFF_TOPIC = "off_topic"
    CLARIFY = "clarify"  # cannot proceed without asking (no location, etc.)


NEEDS_LOCATION = {
    Intent.SAFETY,
    Intent.PFZ,
    Intent.BOUNDARY,
    Intent.CONDITIONS,
    Intent.CHLOROPHYLL,
    Intent.ROUTE,
}
# What a conversation can be about. A ban question without a place gets both coasts' dates.
TOPICS = NEEDS_LOCATION | {Intent.BAN}


class Plan(BaseModel):
    language: str = Field(
        description="ISO 639-1 code of the user's message: ta, hi, ml, te, kn, en, ..."
    )
    english_query: str = Field(description="The user's question translated to English")
    intent: Intent
    location_name: str | None = Field(
        default=None, description="Place name exactly as the user wrote it, or null"
    )
    day: Day = "tomorrow"
    part: DayPart = "morning"
    vessel: VesselClass | None = None
    heading_deg: float | None = Field(default=None, ge=0, lt=360)
    speed_kt: float | None = Field(default=None, ge=0, le=40)
    pfz_index: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="For a route: which fishing zone, 1 = nearest ('PFZ #2', 'second zone'), or null",
    )
    clarify_question: str | None = Field(
        default=None,
        description="If intent is clarify: the question to ask, in the user's language",
    )
    knowledge_answer: str | None = Field(
        default=None,
        description="If intent is general_knowledge: a short factual answer in the user's language, with NO specific forecast numbers",
    )
    # filled in by the planner, not the model
    location: ResolvedLocation | None = None
    source: Literal["fast_path", "llm"] = "fast_path"
    model_unavailable: bool = False  # the model was needed and could not be reached
    elapsed_ms: int = 0
    # Read from the text by tools/when.py, never by the model. When set, `days_ahead` replaces
    # `day` ("on Sunday") and `start_hour` replaces `part` ("at 4 am").
    days_ahead: SkipJsonSchema[int | None] = None
    start_hour: SkipJsonSchema[int | None] = None
    hours: SkipJsonSchema[int | None] = None
    when_problem: SkipJsonSchema[Problem | None] = None  # why that day cannot be answered
    # asks about a cyclone, a storm, lightning or an official warning
    about_storms: SkipJsonSchema[bool] = False
    # For the next question in the conversation (agents/conversation.py).
    asked: SkipJsonSchema[Intent | None] = None  # what was wanted, when we had to ask back
    day_said: SkipJsonSchema[bool] = False  # the person named the day; else it is our default
    hours_said: SkipJsonSchema[bool] = False  # the same for the part of the day or the hour
    follows: SkipJsonSchema[str | None] = None  # the question before, if this one leans on it
    carried: SkipJsonSchema[list[str]] = Field(default_factory=list)  # what was taken from it
    small_talk: SkipJsonSchema[bool] = False  # "thanks": nothing was asked

    @field_validator("heading_deg", mode="before")
    @classmethod
    def _heading_on_the_compass(cls, v):
        """ "Heading 360" is north. Anything else off the compass was not a heading."""
        if isinstance(v, int | float):
            return v % 360 if 0 <= v <= 360 else None
        return v

    @field_validator("speed_kt", mode="before")
    @classmethod
    def _speed_of_a_boat(cls, v):
        """45 knots is the wind someone described, not their boat."""
        return None if isinstance(v, int | float) and not 0 <= v <= 40 else v

    @property
    def day_label(self) -> str:
        return self.day if self.days_ahead is None else f"+{self.days_ahead}"

    def window(self):
        """The hours this question is about, as UTC (start, end)."""
        return named_window(
            self.day,
            self.part,
            days=self.days_ahead,
            start_hour=self.start_hour,
            hours=self.hours,
        )


class Said(BaseModel):
    """What one message says by itself, read without a model. None = not mentioned."""

    language: str
    text: str  # lower case, western digits: what tools/when.py reads the day from
    intent: Intent | None = None
    place: ResolvedLocation | None = None
    place_name: str | None = None  # as it was written
    day: Day | None = None
    part: DayPart | None = None
    vessel: VesselClass | None = None
    heading_deg: float | None = None
    speed_kt: float | None = None
    pfz_index: int | None = None
    about_storms: bool = False

    @property
    def complete(self) -> bool:
        """A question that needs nothing from anywhere else."""
        return self.intent is not None and (
            self.place is not None or self.intent not in NEEDS_LOCATION
        )


class Task(BaseModel):
    id: str
    agent: Literal["ocean_weather", "geospatial", "analytics", "risk", "synthesis"]
    tool: str
    depends_on: list[str] = Field(default_factory=list)


def tasks_for(plan: Plan) -> list[Task]:
    """The typed DAG. Tasks with no shared dependency run in parallel."""
    i = plan.intent
    t: list[Task] = []
    # A boundary question is a safety question: the engine grades the crossing. So is a
    # route: the engine grades the worst conditions anywhere along it.
    if i in (Intent.SAFETY, Intent.CONDITIONS, Intent.BOUNDARY, Intent.ROUTE):
        t.append(Task(id="ocean", agent="ocean_weather", tool="fan_out"))
    if i in (Intent.SAFETY, Intent.PFZ, Intent.BOUNDARY, Intent.ROUTE):
        t.append(
            Task(
                id="geo",
                agent="geospatial",
                tool="get_pfz_advisory+check_position+check_fishing_ban+predict_boundary_crossing"
                + ("+plan_sea_route" if i in (Intent.ROUTE, Intent.PFZ) else ""),
            )
        )
    if i == Intent.BAN:
        t.append(Task(id="geo", agent="geospatial", tool="check_fishing_ban"))
    if i in (Intent.CHLOROPHYLL, Intent.PFZ):
        t.append(Task(id="analytics", agent="analytics", tool="get_chlorophyll+anomaly"))
    if i in (Intent.SAFETY, Intent.BOUNDARY, Intent.ROUTE):
        t.append(
            Task(id="risk", agent="risk", tool="assess_sailing_risk", depends_on=["ocean", "geo"])
        )
    if i not in (Intent.CLARIFY,):
        t.append(
            Task(
                id="synthesis", agent="synthesis", tool="draft+verify", depends_on=[x.id for x in t]
            )
        )
    return t


# -- fast path ---------------------------------------------------------------------------------

SCRIPTS = {
    "ta": (0x0B80, 0x0BFF),
    "hi": (0x0900, 0x097F),  # Devanagari: hi / mr — the LLM path disambiguates
    "ml": (0x0D00, 0x0D7F),
    "te": (0x0C00, 0x0C7F),
    "kn": (0x0C80, 0x0CFF),
    "gu": (0x0A80, 0x0AFF),
    "or": (0x0B00, 0x0B7F),
    "bn": (0x0980, 0x09FF),
    "pa": (0x0A00, 0x0A7F),
}


def detect_script(text: str) -> str:
    """Language by Unicode block; 'en' if Latin. Cheap, and right for the scripts we serve."""
    counts: dict[str, int] = {}
    for ch in text:
        cp = ord(ch)
        for lang, (lo, hi) in SCRIPTS.items():
            if lo <= cp <= hi:
                counts[lang] = counts.get(lang, 0) + 1
    return max(counts, key=counts.get) if counts else "en"


KEYWORDS: dict[Intent, tuple[str, ...]] = {
    # First: "safest way to the fishing zone" is a route, not a safety or PFZ question.
    Intent.ROUTE: (
        "route",
        "best way",
        "safest way",
        "shortest way",
        "how do i get to",
        "how to reach",
        "how do i reach",
        "path to",
        "way to the fishing",
        "way to the pfz",
        "navigate to",
    ),
    Intent.SAFETY: (
        "safe",
        "safety",
        "go out",
        "go to sea",
        "sail",
        "venture",
        "risk",
        "dangerous",
        "ok to go",
        "can i go",
        "should i go",
        "go fishing",
        "take my",
        "take the boat",
        "take our",
        "head out",
        "set out",
        "leave",
    ),
    Intent.PFZ: (
        "pfz",
        "fishing zone",
        "where are the fish",
        "where is the fish",
        "fish today",
        "potential fishing",
        "catch today",
        "where to fish",
        "good fishing",
    ),
    Intent.BOUNDARY: (
        "border",
        "boundary",
        "sri lanka",
        "imbl",
        "eez",
        "cross",
        "international",
        "maritime line",
        "detain",
        "arrest",
        "pakistan",
    ),
    Intent.CHLOROPHYLL: (
        "chlorophyll",
        "plankton",
        "productivity",
        "catch declining",
        "less fish",
        "fewer fish",
        "catch dropped",
        "green water",
        "greener",
        "water colour",
        "water color",
        "colour of the water",
        "color of the water",
        "upwelling",
    ),
    Intent.CONDITIONS: (
        "wave",
        "swell",
        "wind",
        "visibility",
        "fog",
        "current",
        "temperature",
        "sst",
        "sea state",
        "how rough",
        "how high",
        "breeze",
        "cyclone",
        "storm",
        "lightning",
        "thunder",
        "warning",
        "alert",
        "kallakkadal",
        "kallakadal",
    ),
}


def _mentions(q: str, word: str) -> bool:
    """Substring, so "winds" finds "wind"; but "breeze" is not a question about the EEZ."""
    return re.search(rf"\b{word}\b", q) is not None if word == "eez" else word in q


# In any language the app reads: fishing banned by law. Looked for before everything else ("is
# fishing allowed near the border?"), and as whole words: "bandar" is a harbour.
BAN_WORDS = re.compile(
    r"\bban(?:s|ned)?\b|\bclosed? season\b|\bpabandi\b|\bnirodhanam\b|\bmeenpidi thadai\b"
    r"|\bfish(?:ing)?\b(?:\s+\w+){0,3}?\s+(?:allowed|permitted|legal|prohibited|forbidden|illegal)\b"
    r"|\b(?:allowed|permitted|legal|illegal|forbidden)\s+to\s+fish\b"
    r"|தடைக்கால|தடை(?!யின்றி|யில்லா)|प्रतिबंध|प्रतिबन्ध|पाबंदी|पाबन्दी"
    r"|मछली (?:पकड़ने|मारने) (?:पर|की) (?:रोक|मनाही|बंदी)|നിരോധ|ട്രോളിങ്|ട്രോളിംഗ്|വിലക്ക",
    re.IGNORECASE,
)
# In any language the app reads: a cyclone, a storm, lightning or an official warning is what is
# asked about.
STORM_WORDS = re.compile(
    r"\b(?:cyclon|storm|hurricane|typhoon|depression|lightning|thunder|toofan|tufan|bijli"
    r"|warnings?\b|alerts?\b|swell surge|kallakka?dal|chetavani)"
    r"|புயல்|சூறாவளி|மின்னல்|இடி(?:மின்|யுடன்|(?!\S))|चक्रवात|तूफ़ान|तूफान|बिजली|आँधी|आंधी"
    r"|ചുഴലിക്കാറ്റ്|കൊടുങ്കാറ്റ്|മിന്നൽ|ഇടിമിന്നൽ"
    r"|எச்சரிக்கை|கள்ளக்கடல்|चेतावनी|മുന്നറിയിപ്പ്|കള്ളക്കടൽ",
    re.IGNORECASE,
)
# Matched as whole words (see _day): a substring test read "know" as "now" → today.
# Dict order is priority: "day after tomorrow" must be day_after, not tomorrow.
DAY_WORDS: dict[str, Day] = {
    "day after": "day_after",
    "parso": "day_after",  # Hindi in Latin script
    "tomorrow": "tomorrow",
    "tmrw": "tomorrow",
    "tmr": "tomorrow",
    "kal": "tomorrow",  # Hindi "kal" — tomorrow in a forward-looking question
    "this morning": "today",
    "this afternoon": "today",
    "this evening": "today",
    "tonight": "today",
    "today": "today",
    "aaj": "today",
    "now": "today",
    "abhi": "today",  # Hindi "abhi" — right now
}
PART_WORDS: dict[str, DayPart] = {
    "early morning": "early_morning",
    "before dawn": "early_morning",
    "dawn": "early_morning",
    "morning": "morning",
    "subah": "morning",
    "afternoon": "afternoon",
    "dopahar": "afternoon",
    "evening": "evening",
    "shaam": "evening",
    "night": "night",
    "tonight": "night",
    "raat": "night",
    "all day": "all_day",
    "whole day": "all_day",
}
# "Which direction should I go to find fish?" asks about fishing zones even though it also
# contains a safety phrase ("should I go"). Checked before the keyword table.
FISH_FINDING = re.compile(
    r"\b(find|locate|catch|get)\b[^.?!]*\bfish\b|\bwhere\b[^.?!]*\bfish\b|\bdirection\b[^.?!]*\bfish\b"
)
# Hindi typed in Latin letters ("Kal subah Porbandar se boat nikalna safe hai kya?"). Two or
# more of these words → answer in Hindi. Deterministic, so it needs no model call.
HINGLISH = frozenset(
    "kal aaj abhi parso subah shaam raat dopahar hai hain kya kaisa kaise kitna kitni kitne nahi "
    "mein se ko jana jaana jaun nikalna nikal machli machhli samundar samudra mausam hoga "
    "hogi rahega chahiye sakta sakte".split()
)


_PFZ_NUMBER = re.compile(r"\b(?:pfz|zone)\s*(?:#|no\.?|number)?\s*(\d{1,2})\b")
_ORDINALS = {"nearest": 1, "closest": 1, "shortest": 1, "first": 1, "second": 2, "third": 3}


def _pfz_index(q: str) -> int | None:
    m = _PFZ_NUMBER.search(q)
    if m and 1 <= int(m.group(1)) <= 10:
        return int(m.group(1))
    return next((n for w, n in _ORDINALS.items() if re.search(rf"\b{w}\b", q)), None)


def _day(q: str) -> Day | None:
    """The day a plain word names, or None if there is none ("on Sunday": see tools/when.py)."""
    return next((d for w, d in DAY_WORDS.items() if re.search(rf"\b{re.escape(w)}\b", q)), None)


# "Early tomorrow morning", "kal subah jaldi".
_EARLY = re.compile(
    r"\bearly\b(?:\W+\w+){0,2}?\W+morning\b|\bmorning\W+early\b"
    r"|\bsubah\W+(?:subah|jaldi)\b|\bjaldi\W+subah\b"
)


def _part(q: str) -> DayPart | None:
    if _EARLY.search(q):
        return "early_morning"
    return next((p for w, p in PART_WORDS.items() if w in q), None)


def parts_named(q: str) -> set[DayPart]:
    """Every part of the day that English (or Latin-script Hindi) words name."""
    return {p for w, p in PART_WORDS.items() if w in q} | {p for p in [_part(q)] if p}


def settle_when(plan: Plan, text: str, day: Day | None, part: DayPart | None) -> Plan:
    """Fix the day and hours the question is about. `day` and `part` are what its words said,
    None if nothing. A day that cannot be answered becomes a question back to the asker: it is
    never quietly swapped for another one."""
    plan.day_said, plan.hours_said = day is not None, part is not None
    if plan.intent not in NEEDS_LOCATION or plan.intent == Intent.CHLOROPHYLL:
        return plan  # "fewer fish since last week" is not asking for last week's forecast
    w = read_when(text, part, day)
    plan.day_said |= w.days is not None and not w.day_guessed
    plan.hours_said |= w.start_hour is not None
    plan.days_ahead, plan.start_hour, plan.hours = w.days, w.start_hour, w.hours
    if w.days is not None:
        plan.day = {0: "today", 1: "tomorrow", 2: "day_after"}.get(w.days, plan.day)
        plan.part = part or ("now" if w.days == 0 else "morning")
    elif (
        plan.about_storms
        and plan.intent == Intent.CONDITIONS
        and day is None
        and part is None
        and w.start_hour is None
    ):
        plan.day, plan.part = "today", "now"  # "is there a cyclone?" means now
    plan.when_problem = w.problem
    named_today = (day is None and w.days == 0) or (
        # "tonight at 2" is after midnight: tomorrow by the calendar, not a time that has passed
        day == "today" and w.start_hour is not None and part != "night"
    )
    if named_today and days_ahead(plan.window()[0]) != 0:
        plan.when_problem = "past"  # "on Saturday morning", asked on Saturday evening
    if plan.when_problem:
        from marine.agents.indic import when_reply  # indic imports this module

        plan.asked, plan.intent, plan.day_said = plan.intent, Intent.CLARIFY, False
        plan.clarify_question = when_reply(plan.when_problem, plan.language)
    return plan


def ask_back(plan: Plan, said: Said, question: str) -> Plan:
    """Turn a question without a usable place into a question back, and keep what it did say, so
    that "Kochi" is enough of an answer."""
    if said.intent in TOPICS:
        plan.intent = said.intent
        plan.vessel = plan.vessel or said.vessel
        plan.day = said.day or plan.day
        plan.part = part_or_default(plan.day, said.part)
        plan = settle_when(plan, said.text, said.day, said.part)
        plan.asked, plan.when_problem = said.intent, None
    plan.intent, plan.clarify_question = Intent.CLARIFY, question
    return plan


def _is_hinglish(q: str) -> bool:
    return sum(w in HINGLISH for w in re.findall(r"[a-z]+", q)) >= 2


VESSEL_WORDS: dict[str, VesselClass] = {
    "canoe": VesselClass.TRADITIONAL,
    "catamaran": VesselClass.TRADITIONAL,
    "vallam": VesselClass.TRADITIONAL,
    "fibre": VesselClass.TRADITIONAL,
    "fiber": VesselClass.TRADITIONAL,
    "small boat": VesselClass.TRADITIONAL,
    "motor": VesselClass.MOTORISED,
    "motorised": VesselClass.MOTORISED,
    "motorized": VesselClass.MOTORISED,
    "trawler": VesselClass.MECHANISED,
    "mechanised": VesselClass.MECHANISED,
    "mechanized": VesselClass.MECHANISED,
}
STOP = {
    "is",
    "it",
    "the",
    "a",
    "to",
    "off",
    "near",
    "from",
    "at",
    "in",
    "of",
    "for",
    "go",
    "out",
    "and",
    "tomorrow",
    "today",
    "morning",
    "safe",
    "sea",
    "fish",
    "fishing",
    "can",
    "i",
    "we",
    "my",
    "boat",
    "should",
    "what",
    "how",
    "where",
    "are",
    "will",
    "be",
    "there",
}


# -- the boat in the question: which way, how fast, how long -------------------------------------

_WAY = (
    r"(?P<way>(?:north|south|east|west)(?:[\s-]*(?:north|south|east|west)){0,2})(?:wards?|ern)?\b"
    r"(?!\s+(?:coast|side|bay|india|of\b|wind|swell|wave))"
)
_MOVING = (
    r"\b(?:head(?:ed|ing)?|go(?:ing)?|sail(?:ing)?|steer(?:ing)?|travell?(?:ing)?|mov(?:e|ing)"
    r"|course|bearing|turn(?:ing)?)\s+(?:out\s+|straight\s+|due\s+|at\s+|to(?:wards?)?\s+|in\s+"
    r"|the\s+|a\s+|of\s+|is\s+)*"
)
_HEADING_DEG = re.compile(
    r"\b(?:head(?:ing)?|course|bearing)\s*(?:of\s*|is\s*|due\s*|at\s*)?(\d{1,3})\b"
    rf"|{_MOVING}(\d{{1,3}})\s*(?:°|deg)"
)
_HEADING_WORD = re.compile(
    rf"{_MOVING}{_WAY}|\b{_WAY.replace('way', 'way2')}\s+(?:direction\s+)?(?:at|with)\s+\d"
)
_CARDINAL = {"north": 0.0, "east": 90.0, "south": 180.0, "west": 270.0}


def _compass_degrees(words: str) -> float:
    """ "north east" → 45, "east north east" → 67.5."""
    pts = [_CARDINAL[w] for w in re.findall(r"north|south|east|west", words)]
    deg = pts[-1]
    for a in reversed(pts[:-1]):
        diff = (deg - a + 180) % 360 - 180
        if abs(diff) >= 180:  # "north south" is not a direction
            return a
        deg = (a + diff / 2) % 360
    return deg


def find_heading(q: str) -> float | None:
    if m := _HEADING_DEG.search(q):
        return float(m[1] or m[2])
    m = _HEADING_WORD.search(q)
    return _compass_degrees(m["way"] or m["way2"]) if m else None


_SPEED = re.compile(r"(\d{1,3}(?:\.\d)?)\s*(?:kts?\b|knots?\b)")
_WIND_BEFORE = re.compile(
    r"\b(?:wind|gust|breeze|blow|current)\w*(?!.*\b(?:i\b|we\b|go|head|sail|boat|mov))"
)
_WIND_AFTER = re.compile(r"\s*(?:of\s+)?(?:wind|gust|breeze|current)")


def find_speed(q: str) -> float | None:
    """The boat's speed in knots: "the wind is 20 knots" is not it."""
    for m in _SPEED.finditer(q):
        clause = re.split(r"[,;?!]|\.\s", q[: m.start()])[-1]
        if not _WIND_BEFORE.search(clause) and not _WIND_AFTER.match(q[m.end() :]):
            return float(m[1])
    return None


_LENGTH = re.compile(r"(\d{1,2}(?:\.\d)?)\s*-?\s*(?:m|metre|meter)s?\b")
_BOAT = re.compile(r"\b(?:boat|vessel|craft|trawler|canoe|ship|long|length)")
_NOT_A_LENGTH = re.compile(
    r"\s*(?:high\s+|of\s+)?(?:wave|swell|sea|surf|deep|depth|tide|visib|high)"
)


def find_length_m(q: str) -> float | None:
    """The boat's length: "2 m waves" and "fishing at 30 m depth" are not it, and taking them for
    one would pick the limits of a bigger boat."""
    for m in _LENGTH.finditer(q):
        near = q[max(0, m.start() - 25) : m.end() + 25]
        if _BOAT.search(near) and not _NOT_A_LENGTH.match(q[m.end() :]):
            return float(m[1])
    return None


def _find_location(text: str) -> tuple[str, ResolvedLocation] | None:
    """Try 1–3 word spans against the resolver and keep the BEST match, not the first: a weak
    fuzzy hit on an early span ("i have a 15 m boat") must not beat an exact place name later
    in the sentence ("…at Veraval"). An exact match is returned at once (longest spans first)."""
    words = re.findall(r"[a-z]+", text.lower())
    best: tuple[tuple[float, int], str, ResolvedLocation] | None = None
    for n in (3, 2, 1):
        for k in range(len(words) - n + 1):
            span = words[k : k + n]
            name = " ".join(span)
            # Short words are skipped unless they are a town we know: Goa, Diu, Una.
            if all(w in STOP for w in span) or (len(span[-1]) < 4 and name not in ALIASES):
                continue
            r = resolve_location(LocationQuery(name=name))
            if not r or not (r.score >= 0.85 or n > 1):
                continue
            if r.score >= 1.0:
                return " ".join(span), r
            if best is None or (r.score, n) > best[0]:
                best = ((r.score, n), " ".join(span), r)
    return (best[1], best[2]) if best else None


def read_english(query: str) -> Said | None:
    """What a Latin-script message says, or None for another script."""
    if detect_script(query) != "en":
        return None
    q = query.lower()
    # Priority: a route phrase, then "find / where … fish", then the keyword table in order.
    intent: Intent | None = None
    if BAN_WORDS.search(q):
        intent = Intent.BAN
    elif any(_mentions(q, w) for w in KEYWORDS[Intent.ROUTE]):
        intent = Intent.ROUTE
    elif FISH_FINDING.search(q):
        intent = Intent.PFZ
    for cand, words in KEYWORDS.items():
        if intent is not None:
            break
        if any(_mentions(q, w) for w in words):
            intent = cand
    loc = _find_location(q)
    vessel = next((v for w, v in VESSEL_WORDS.items() if w in q), None)
    if vessel is None and (length := find_length_m(q)):
        vessel = VesselClass.from_length_m(length)
    return Said(
        language="hi" if _is_hinglish(q) else "en",
        text=q,
        intent=intent,
        place_name=loc[0] if loc else None,
        place=loc[1] if loc else None,
        day=_day(q),
        part=_part(q),
        vessel=vessel,
        heading_deg=find_heading(q),
        speed_kt=find_speed(q),
        pfz_index=_pfz_index(q),
        about_storms=STORM_WORDS.search(q) is not None,
    )


def plan_from(said: Said, query: str) -> Plan:
    """The plan for a complete question."""
    assert said.intent is not None
    day = said.day or "tomorrow"
    plan = Plan(
        language=said.language,
        english_query=query,
        intent=said.intent,
        location_name=said.place_name,
        location=said.place,
        day=day,
        part=part_or_default(day, said.part),
        vessel=said.vessel,
        heading_deg=said.heading_deg,
        speed_kt=said.speed_kt,
        pfz_index=said.pfz_index if said.intent in (Intent.ROUTE, Intent.PFZ) else None,
        source="fast_path",
        about_storms=said.about_storms,
    )
    return settle_when(plan, said.text, said.day, said.part)


def fast_plan(query: str) -> Plan | None:
    """Deterministic plan for Latin-script questions in the common shapes, else None."""
    said = read_english(query)
    # Explanatory phrasing with no place is general knowledge or clarify — the model decides.
    return plan_from(said, query) if said and said.complete else None


# -- LLM path -------------------------------------------------------------------------------------

PLANNER_SYSTEM = """You are the planner for a marine safety assistant used by small-craft fishermen on the Indian coast. You NEVER answer questions about sea conditions yourself — you only classify the question and extract fields so deterministic tools can fetch real data.

Classify `intent`:
- safety: asking whether it is safe / OK to go to sea or fish (go / no-go).
- pfz: asking where the fish are, fishing zones, INCOIS PFZ advisory. Set `pfz_index` if a particular zone is named ("the nearest"/"shortest" = 1, "PFZ #2" or "second zone" = 2), else null.
- boundary: distance to or crossing of the maritime boundary (Sri Lanka, Pakistan, EEZ), detention risk.
- route: the best / safest / shortest way or path to get from the harbour to a fishing zone. Set `pfz_index` if a particular zone is named (1 = nearest, "PFZ #2" or "second zone" = 2), else null. Asking only how FAR a zone is, or where it is, is pfz, not route.
- conditions: asking about waves, wind, swell, visibility, currents, sea temperature — without asking for a verdict.
- chlorophyll: productivity, plankton, why the catch is declining, unusual water colour.
- fishing_ban: asking whether fishing is banned or allowed by law, when the yearly ban (closed season, trawling ban, turtle season) starts or ends, or which boats it is for. Never answer it yourself in `knowledge_answer`.
- general_knowledge: a marine/fishing question that needs no live data (what is a PFZ, what does 2 m swell mean, why is the sea rough in monsoon). Put a short factual answer in `knowledge_answer`, in the user's language, with NO specific forecast numbers for any place or date. NOT general_knowledge if the question names a specific harbour or place and asks what is happening there or why (e.g. "why is the catch falling near Chennai?" is chlorophyll; "how high are the waves at Kochi?" is conditions) — those need live data for that place.
- off_topic: not about the sea, weather, fishing, boats or the coast.
- clarify: the request needs live data but the location is missing and cannot be inferred. Put the question to ask in `clarify_question`, in the user's language.

Rules:
- `language`: ISO 639-1 of the user's message (ta, hi, ml, te, kn, mr, gu, or, bn, en).
- `english_query`: faithful English translation. Keep every day, date, clock time, compass direction and speed exactly as the user said it ("on Sunday", "in 3 days", "at 4 am").
- `location_name`: the place name in LATIN SCRIPT (English spelling, e.g. "Rameswaram", "Kochi", "Veraval"), with any case suffix removed — never Tamil/Devanagari/Malayalam script — or null.
- `day` / `part`: default tomorrow / morning when not stated. For "now", or "today" with no part of the day named, use today / now. Fishermen leave before dawn: "early morning" = 03:00–08:00.
- `vessel`: traditional (canoe, catamaran, vallam, fibre boat, < 12 m), motorised (12–20 m), mechanised (trawler, > 20 m), or null.
- `heading_deg` / `speed_kt`: where the BOAT is going and how fast, only if stated. A compass word counts (east = 90). A wind speed or wind direction is not the boat's: leave null."""


async def llm_plan(llm: LLM, query: str) -> Plan:
    from marine.agents.indic import not_found_reply, own_part  # indic imports this module

    plan = await complete_structured(llm, PLANNER_SYSTEM, query, Plan, max_tokens=600)
    plan.source, plan.model_unavailable, plan.clarify_question = (
        "llm",
        False,
        plan.clarify_question if plan.intent == Intent.CLARIFY else None,
    )
    plan.location = None  # the model names the place; only our own data says where it is
    if plan.location_name:
        plan.location = resolve_location(LocationQuery(name=plan.location_name))
    # What was asked, in English: the asker's own words if they are, else the translation.
    text = (query if detect_script(query) == "en" else plan.english_query or "").lower()
    plan.about_storms = STORM_WORDS.search(f"{query} {plan.english_query}") is not None
    no_place = plan.location is None and (
        plan.intent in NEEDS_LOCATION or (plan.intent == Intent.BAN and plan.location_name)
    )
    if plan.intent == Intent.CLARIFY or no_place:
        said = read_english(text) or Said(language=plan.language, text=text)
        if plan.intent != Intent.CLARIFY:
            said.intent = plan.intent
        question = (
            not_found_reply(plan.location_name, suggest_places(plan.location_name), plan.language)
            if plan.location_name and plan.location is None
            else plan.clarify_question or "Which harbour or landing centre are you asking about?"
        )
        return ask_back(plan, said, question)
    if plan.heading_deg is None:
        plan.heading_deg = find_heading(text)
    day, part = _day(text), own_part(query, text, plan.part)
    if part and read_when(text, part, day).start_hour is None:  # a clock time says more
        plan.part = part
    return settle_when(plan, text, day, part)


async def make_plan(
    query: str, llm: LLM | None, *, before: Memory | None = None, force_llm: bool = False
) -> Plan:
    """English fast path first; the model for everything else. If the model is unreachable,
    Tamil / Hindi / Malayalam questions fall back to the deterministic Indic path, and what
    still cannot be planned gets an honest reply in the asker's language. `before`: what the
    conversation is about, for a message that goes on from the last one."""
    # Both import this module.
    from marine.agents import conversation
    from marine.agents.indic import indic_plan, offline_clarify

    t0 = time.perf_counter()
    before = before if before and before.fresh() else None
    plan = conversation.thanks(query, before)
    if plan is None and before:
        plan = await conversation.next_plan(query, llm, before)
    if plan is None and not force_llm:
        plan = fast_plan(query)
    if plan is None:
        why = "not configured"
        if llm is not None:
            try:
                plan = await llm_plan(llm, query)
            except LLMUnavailable as e:
                why = str(e)
        if plan is None:
            plan = indic_plan(query) or offline_clarify(query, why)
            plan.model_unavailable = True
    plan.elapsed_ms = round((time.perf_counter() - t0) * 1000)
    return plan
