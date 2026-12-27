"""Which day and hour a question is about, read without a model.

"On Sunday", "in 3 days", "30 December" and "at 4 am" used to be answered, silently, for
tomorrow morning. This reads them from the English question, or from the model's English
translation, and from Tamil, Hindi and Malayalam when no model can be reached. What cannot be
answered (the past, beyond the forecast, several days at once) is reported as a `problem`, so
the asker is told instead.

"today", "tomorrow" and their like stay in the planner's word lists; this covers the rest.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from marine.tools import windows
from marine.tools.windows import IST, MAX_DAYS_AHEAD, Day, DayPart

Problem = Literal["past", "too_far", "which_day"]


class When(BaseModel):
    days: int | None = None  # 0 = today in India; None = no day was named here
    day_guessed: bool = False  # only an hour was named; `days` is the next time the clock says so
    start_hour: int | None = None  # a clock time was named
    hours: int | None = None  # how long the window is; None = the usual length
    problem: Problem | None = None


_NUMBER_WORDS = {
    w: n
    for n, w in enumerate(
        "one two three four five six seven eight nine ten eleven twelve".split(), start=1
    )
} | {"a": 1, "an": 1, "couple of": 2, "a couple of": 2}
_N = r"(\d{1,3}|" + "|".join(sorted(_NUMBER_WORDS, key=len, reverse=True)) + ")"


def _num(s: str) -> int:
    return _NUMBER_WORDS[s] if s in _NUMBER_WORDS else int(s)


# -- weekdays and months, in the four languages the app answers in without a model --------------

_EN_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_LATIN_HINDI_DAYS = {
    "somvar": 0, "somwar": 0, "mangalvar": 1, "mangalwar": 1, "budhvar": 2, "budhwar": 2,
    "guruvar": 3, "guruwar": 3, "shukravar": 4, "shukrawar": 4, "shanivar": 5, "shaniwar": 5,
    "ravivar": 6, "raviwar": 6, "itwar": 6, "itvar": 6,
}  # fmt: skip
_DAY_FULL = re.compile(rf"\b({'|'.join([*_EN_DAYS, *_LATIN_HINDI_DAYS])})s?\b")
# "sat" and "sun" are also ordinary words, so the short forms need "on" / "this" / "next".
_DAY_SHORT = re.compile(r"\b(?:on|this|next|coming)\s+(mon|tues?|wed|thu(?:rs)?|fri|sat|sun)\b")
_INDIC_DAYS: dict[str, int] = {
    # Tamil: stems, because the word for "day" is joined on (ஞாயிற்றுக்கிழமை)
    "திங்கள்கிழமை": 0, "திங்கட்கிழமை": 0, "திங்களன்று": 0, "செவ்வாய்": 1, "புதன்": 2,
    "வியாழ": 3, "வெள்ளிக்கிழமை": 4, "வெள்ளியன்று": 4, "சனிக்கிழமை": 5, "சனியன்று": 5,
    "ஞாயிறு": 6, "ஞாயிற்று": 6, "ஞாயிறன்று": 6,
    "सोमवार": 0, "मंगलवार": 1, "बुधवार": 2, "गुरुवार": 3, "गुरूवार": 3, "बृहस्पतिवार": 3,
    "वीरवार": 3, "शुक्रवार": 4, "शनिवार": 5, "रविवार": 6, "इतवार": 6,
    "തിങ്കളാഴ്ച": 0, "ചൊവ്വാഴ്ച": 1, "ബുധനാഴ്ച": 2, "വ്യാഴാഴ്ച": 3, "വെള്ളിയാഴ്ച": 4,
    "ശനിയാഴ്ച": 5, "ഞായറാഴ്ച": 6,
}  # fmt: skip
_EN_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH = (
    r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_INDIC_MONTHS: dict[str, int] = {
    "ஜனவரி": 1, "பிப்ரவரி": 2, "மார்ச்": 3, "ஏப்ரல்": 4, "மே": 5, "ஜூன்": 6, "ஜூலை": 7,
    "ஆகஸ்ட்": 8, "செப்டம்பர்": 9, "அக்டோபர்": 10, "நவம்பர்": 11, "டிசம்பர்": 12,
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6, "जुलाई": 7,
    "अगस्त": 8, "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10, "नवंबर": 11,
    "नवम्बर": 11, "दिसंबर": 12, "दिसम्बर": 12,
    "ജനുവരി": 1, "ഫെബ്രുവരി": 2, "മാർച്ച്": 3, "ഏപ്രിൽ": 4, "മേയ്": 5, "ജൂൺ": 6, "ജൂലൈ": 7,
    "ഓഗസ്റ്റ്": 8, "സെപ്റ്റംബർ": 9, "ഒക്ടോബർ": 10, "നവംബർ": 11, "ഡിസംബർ": 12,
}  # fmt: skip
_INDIC_MONTH = "(" + "|".join(sorted(_INDIC_MONTHS, key=len, reverse=True)) + ")"
_INDIC_MONTH = _INDIC_MONTH.replace("|மே|", "|மே(?!ற)|")  # May, but not மேற்கு (west)

_DAY_MONTH = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b(?:,?\s+(\d{{4}}))?")
_MONTH_DAY = re.compile(rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(\d{{4}}))?")
_ISO = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
# Day first, as in India. A hyphen needs the year: "5-10 knots" is a range.
_NUMERIC = re.compile(r"\b(?!24/7)(\d{1,2})(?:/(\d{1,2})(?:/(\d{2,4}))?|-(\d{1,2})-(\d{2,4}))\b")
_THE_NTH = re.compile(r"\b(?:on\s+)?the\s+(\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:zone|pfz|near|clos))")
_INDIC_DAY_MONTH = re.compile(rf"(?<!\d)(\d{{1,2}})\s*{_INDIC_MONTH}")
_INDIC_MONTH_DAY = re.compile(rf"{_INDIC_MONTH}\s*(\d{{1,2}})(?!\d)")

# The words this module understands, for telling a clear message from one with an unknown word.
LATIN_WORDS = frozenset(
    [*_EN_DAYS, *(d + "s" for d in _EN_DAYS), *_LATIN_HINDI_DAYS, *_EN_MONTHS]
    + "mon tue tues wed thu thurs fri sat sun january february march april june july august "
    "september sept october november december one two three four five six seven eight nine ten "
    "eleven twelve couple in on at from till until by next this coming days day week weeks weekend "
    "month hour hours hrs hr am pm a p m o clock oclock st nd rd th of ago back yesterday last "
    "din baad bad mein".split()
)
INDIC_WORDS = (*_INDIC_DAYS, *_INDIC_MONTHS, "மணி", "बजे", "മണി", "நாட்கள்", "दिन", "ദിവസ", "நேற்று",
               "கழித்து", "பிறகு", "பின்", "बाद", "കഴിഞ്ഞ", "ശേഷം", "ഇന്നലെ")  # fmt: skip

# -- counts of days ----------------------------------------------------------------------------

_IN_DAYS = re.compile(
    rf"\b(?:in|after)\s+{_N}\s+days?\b|\b{_N}\s+days?\s+(?:from\s+(?:now|today)|later|ahead)\b"
    rf"|\b{_N}\s+din\s+(?:baad|bad|mein)\b"
)
_IN_WEEKS = re.compile(
    rf"\b(?:in|after)\s+{_N}\s+weeks?\b|\b{_N}\s+weeks?\s+(?:from\s+now|later)\b"
)
_IN_HOURS = re.compile(rf"\b(?:in|after)\s+{_N}\s+(?:hours?|hrs?)\b|\b{_N}\s+hours?\s+from\s+now\b")
_NEXT_HOURS = re.compile(rf"\bnext\s+{_N}\s+(?:hours?|hrs?)\b")
_INDIC_AFTER_DAYS = re.compile(
    r"(\d{1,2})\s*(?:நாள்|நாட்கள்|நாட்களுக்கு|दिन|दिनों|ദിവസം|ദിവസങ്ങൾ|ദിവസത്തിന്)\s*"
    r"(?:கழித்து|பிறகு|பின்|के बाद|बाद|കഴിഞ്ഞ|ശേഷം)"
)
_SEVERAL_DAYS = re.compile(
    r"\bweek-?ends?\b|\b(?:this|next|coming|whole|entire)\s+week\b"
    rf"|\bnext\s+(?:{_N}|few|several)\s+days\b|\b(?:coming|few|following)\s+days\b"
    r"|வார இறுதி|அடுத்த வாரம்|இந்த வாரம்|सप्ताहांत|अगले हफ़?्ते|अगले सप्ताह|इस हफ़?्ते"
    r"|വാരാന്ത്യ|അടുത്ത ആഴ്ച|ഈ ആഴ്ച"
    r"|(?:அடுத்த|अगले|അടുത്ത)\s+\d{1,2}\s*(?:நாட்க|दिन|ദിവസ)"
)
_FAR_OFF = re.compile(r"\bnext\s+(?:month|year|season)\b|அடுத்த மாதம்|अगले महीने|അടുത്ത മാസം")
_LAST_WEEKDAY = re.compile(rf"\blast\s+(?:{'|'.join(_EN_DAYS)})\b")
_PAST = re.compile(
    r"\byesterday\b|\blast\s+(?:night|week|month|year)\b"
    rf"|\b(?:{_N}|few|several)\s+(?:days?|weeks?|months?)\s+(?:ago|back)\b"
    r"|நேற்று|கடந்த வாரம்|पिछले (?:हफ़?्ते|सप्ताह|दिन)|ഇന്നലെ|കഴിഞ്ഞ ആഴ്ച"
)

# -- clock times -------------------------------------------------------------------------------

# "back by 6 pm" is when the trip ends, not when it starts.
_ENDS = r"(?<!until )(?<!till )(?<!back by )(?<!back at )(?<!return by )(?<!return at )"
_AMPM = re.compile(rf"{_ENDS}\b(\d{{1,2}})(?:[:.]\d{{2}})?\s*(am|pm|a\.m\b\.?|p\.m\b\.?)(?![a-z])")
_H24 = re.compile(rf"{_ENDS}\b([01]?\d|2[0-3]):[0-5]\d\b(?!\s*(?:am|pm|a\.m|p\.m))")
_OCLOCK = re.compile(rf"{_ENDS}\b(\d{{1,2}})\s*o'?\s?clock\b")
# "at 5 tomorrow morning": a bare number after "at" that no unit follows.
_AT = re.compile(
    r"\bat\s+(\d{1,2})\b(?![.:]?\d)(?!\s*(?:k\b|kts?\b|knots?|kn\b|km|kilo|m\b|met|deg|°|ft\b|feet|nm\b|%))"
)
_INDIC_CLOCK = re.compile(
    r"(\d{1,2})(?:[:.]\d{2})?\s*(?:மணி(?!\s*நேர)|बजे|മണി(?!ക്കൂ))"
)  # but not "3 hours long"
_MORNING: tuple[DayPart, ...] = ("early_morning", "morning")


def _clock(q: str, part: DayPart | None) -> list[int]:
    """Clock hours named in the text, in the order they are written."""
    found: list[tuple[int, int]] = []
    for m in _AMPM.finditer(q):
        h = int(m[1])
        if 1 <= h <= 12:
            found.append((m.start(), h % 12 + (12 if m[2][0] == "p" else 0)))
    if not found:
        found = [(m.start(), int(m[1])) for m in _H24.finditer(q)]
    if not found:
        for rx in (_OCLOCK, _INDIC_CLOCK, _AT):
            for m in rx.finditer(q):
                h = int(m[1])
                if rx is _AT and part in (None, "now", "all_day"):
                    continue  # "at 5" alone could be anything
                if not 1 <= h <= 12:
                    if h < 24:
                        found.append((m.start(), h))
                    continue
                h %= 12
                late = part in ("afternoon", "evening") or (part == "night" and h >= 6)
                found.append((m.start(), h + 12 if late else h))
            if found:
                break
    return [h for _, h in sorted(found)]


def _date_days(d: date, today: date, *, year_given: bool) -> int:
    """Days from today to a date; one named without a year is the nearest sensible one."""
    if not year_given and (today - d).days > 180:
        d = date(d.year + 1, d.month, d.day)
    return (d - today).days


def _named_date(q: str, today: date) -> int | None:
    def days(y: str | None, m: int, d: int) -> int | None:
        year = today.year if not y else int(y) + (2000 if len(y) == 2 else 0)
        try:
            return _date_days(date(year, m, d), today, year_given=bool(y))
        except ValueError:  # 31 February, or "24/7"
            return None

    if m := _ISO.search(q):
        return days(m[1], int(m[2]), int(m[3]))
    if m := _DAY_MONTH.search(q):
        return days(m[3], _EN_MONTHS.index(m[2][:3]) + 1, int(m[1]))
    if m := _MONTH_DAY.search(q):
        return days(m[3], _EN_MONTHS.index(m[1][:3]) + 1, int(m[2]))
    if m := _INDIC_DAY_MONTH.search(q):
        return days(None, _INDIC_MONTHS[m[2]], int(m[1]))
    if m := _INDIC_MONTH_DAY.search(q):
        return days(None, _INDIC_MONTHS[m[1]], int(m[2]))
    if m := _NUMERIC.search(q):
        return days(m[3] or m[5], int(m[2] or m[4]), int(m[1]))
    if m := _THE_NTH.search(q):  # "the 30th": this month's, or next month's if it has passed
        d = int(m[1])
        for k in range(3):
            month0 = today.month - 1 + k
            try:
                cand = date(today.year + month0 // 12, month0 % 12 + 1, d)
            except ValueError:
                continue
            if cand >= today:
                return (cand - today).days
    return None


def _two_weekdays(q: str) -> bool:
    """ "Saturday or Sunday?" is two trips; answering for the first one named would hide that."""
    names = {**{d: i for i, d in enumerate(_EN_DAYS)}, **_LATIN_HINDI_DAYS}
    latin = {names[m[1]] for m in _DAY_FULL.finditer(q)}
    return len(latin | {i for w, i in _INDIC_DAYS.items() if w in q}) > 1


def _weekday(q: str) -> int | None:
    if m := _DAY_FULL.search(q):
        w = m[1]
        return _EN_DAYS.index(w) if w in _EN_DAYS else _LATIN_HINDI_DAYS[w]
    if m := _DAY_SHORT.search(q):
        return next(i for i, d in enumerate(_EN_DAYS) if d.startswith(m[1][:3]))
    return next((i for w, i in _INDIC_DAYS.items() if w in q), None)


def _first_group(m: re.Match) -> int:
    return _num(next(g for g in m.groups() if g))


def read_when(
    text: str,
    part: DayPart | None = None,
    day: Day | None = None,
    now: datetime | None = None,
) -> When:
    """What `text` says about the day and hour, beyond the planner's own day words.

    `part` and `day` are what those words gave, None if nothing was said. "Tomorrow" and "day
    after" settle the day. "Today" and "now" do not: "tell me now if Sunday is safe"."""
    q = text.lower()
    now_ist = (now or windows.utcnow()).astimezone(IST)
    today = now_ist.date()
    out = When()

    if day in (None, "today"):
        forward = _LAST_WEEKDAY.sub(" ", q)
        if m := _IN_HOURS.search(q):
            at = now_ist + timedelta(hours=_first_group(m))
            out.days, out.start_hour = (at.date() - today).days, at.hour
        elif m := _NEXT_HOURS.search(q):
            n = _first_group(m)
            if n > 24:
                return When(problem="which_day")
            out.days, out.start_hour, out.hours = 0, now_ist.hour, max(n, 1)
        elif (n := _named_date(q, today)) is not None:
            out.days = n
        elif m := _IN_DAYS.search(q):
            out.days = _first_group(m)
        elif m := _IN_WEEKS.search(q):
            out.days = 7 * _first_group(m)
        elif m := _INDIC_AFTER_DAYS.search(q):
            out.days = int(m[1])
        elif _two_weekdays(forward):
            return When(problem="which_day")
        elif (w := _weekday(forward)) is not None:
            out.days = (w - today.weekday()) % 7
        elif day is None:  # "yesterday was rough, is it safe today?" is about today
            if _PAST.search(q) or forward != q:
                return When(problem="past")
            if _FAR_OFF.search(q):
                return When(problem="too_far")
            if _SEVERAL_DAYS.search(q):
                return When(problem="which_day")

    if out.start_hour is None and (clock := _clock(q, part)):
        h = out.start_hour = clock[0]
        if len(clock) > 1:  # "from 4 am to 10 am"
            out.hours = (clock[1] - h) % 24 or None
        if part == "night" and h < 6 and not _AMPM.search(q) and (out.days or day != "today"):
            # "Tomorrow night at 2" is the small hours of the day after. ("Tonight at 2" needs
            # nothing: 2 am today has passed, and the window rolls on by itself.)
            out.days = (out.days or {"tomorrow": 1, "day_after": 2}.get(day, 0)) + 1
        elif out.days is None and day is None:
            out.days = 0 if h >= now_ist.hour else 1  # the next time the clock says so
            out.day_guessed = True

    if out.days is not None:
        if out.days < 0:
            return When(problem="past")
        if out.days > MAX_DAYS_AHEAD:
            return When(problem="too_far")
    return out
