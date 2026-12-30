"""The fishing-ban notice in words: English, Tamil, Hindi and Malayalam.

Fixed sentences, never written by the model: it is about the law, and a wrong date or a boat
wrongly called exempt can cost someone the boat. For other languages the model translates them.

NOT YET READ BY NATIVE SPEAKERS (the same open point as agents/localize.py).
"""

from __future__ import annotations

from datetime import date

from marine.geo.closed_season import CHECKED, Ban, Where, Who
from marine.tools.ban import BanNotice

MONTHS = {
    "en": "January February March April May June July August September October November December",
    "ta": "ஜனவரி பிப்ரவரி மார்ச் ஏப்ரல் மே ஜூன் ஜூலை ஆகஸ்ட் செப்டம்பர் அக்டோபர் நவம்பர் டிசம்பர்",
    "hi": "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर",
    "ml": "ജനുവരി ഫെബ്രുവരി മാർച്ച് ഏപ്രിൽ മേയ് ജൂൺ ജൂലൈ ഓഗസ്റ്റ് സെപ്റ്റംബർ ഒക്ടോബർ നവംബർ ഡിസംബർ",
}

STATE = {
    "PUDUCHERRY": ("Puducherry", "புதுச்சேரி", "पुडुचेरी", "പുതുച്ചേരി"),
    "TAMIL NADU": ("Tamil Nadu", "தமிழ்நாடு", "तमिलनाडु", "തമിഴ്നാട്"),
    "ANDHRA PRADESH": ("Andhra Pradesh", "ஆந்திரப் பிரதேசம்", "आंध्र प्रदेश", "ആന്ധ്രാപ്രദേശ്"),
    "ODISHA": ("Odisha", "ஒடிசா", "ओडिशा", "ഒഡിഷ"),
    "WEST BENGAL": ("West Bengal", "மேற்கு வங்காளம்", "पश्चिम बंगाल", "പശ്ചിമ ബംഗാൾ"),
    "ANDAMAN AND NICOBAR": (
        "Andaman and Nicobar",
        "அந்தமான் நிக்கோபார்",
        "अंडमान और निकोबार",
        "ആൻഡമാൻ നിക്കോബാർ",
    ),
    "KERALA": ("Kerala", "கேரளா", "केरल", "കേരള"),
    "KARNATAKA": ("Karnataka", "கர்நாடகா", "कर्नाटक", "കർണാടക"),
    "GOA": ("Goa", "கோவா", "गोवा", "ഗോവ"),
    "MAHARASHTRA": ("Maharashtra", "மகாராஷ்டிரா", "महाराष्ट्र", "മഹാരാഷ്ട്ര"),
    "GUJARAT": ("Gujarat", "குஜராத்", "गुजरात", "ഗുജറാത്ത്"),
    "DAMAN AND DIU": ("Daman and Diu", "டாமன் டையூ", "दमन और दीव", "ദാമൻ ദിയു"),
    "LAKSHADWEEP": ("Lakshadweep", "லட்சத்தீவு", "लक्षद्वीप", "ലക്ഷദ്വീപ്"),
}
LANGS = ("en", "ta", "hi", "ml")

T: dict[str, dict[str, str]] = {
    "en": {
        "title": "Fishing ban",
        "in_force": "A fishing ban is in force on {day}.",
        "in_force_part": "Fishing is banned in part of the sea off Odisha on {day}.",
        "soon": "A fishing ban starts on {day}.",
        "by_usual": "By the usual dates: {line}",
        "none": "No fishing ban that I know of is in force at {place} today, {day}. Next:",
        "general": "The yearly fishing ban in India:",
        "range": "{a} to {b}",
        "far": "{when}, more than 12 nautical miles (22 km) from the coast: no boat with an "
        "engine may fish. Boats without an engine are exempt.",
        "far_east": "East coast, {when}",
        "far_west": "West coast, {when}",
        "near": "{when}, nearer the coast in {state}: {who}.",
        "turtles": "{when}, turtle season in Odisha: no fishing within 20 km of the coast around "
        "the mouths of the Dhamra, Devi and Rushikulya rivers. In the Gahirmatha sanctuary "
        "fishing is banned all year.",
        "usual": "The order for {year} was not out when this was last checked ({day}). These are "
        "the usual dates: ask the fisheries office.",
        "extended": "In 2026 Maharashtra extended it to 15 August.",
        "why": "The ban protects the fish while they breed.",
        "only": "This is only about the ban. For the sea itself, ask me about a day.",
        Who.ENGINE: "no boat with an engine may fish",
        Who.ENGINE_10HP: "no boat with an engine above 10 HP may fish",
        Who.TRAWL: "no trawling; traditional boats may fish",
        Who.MECHANISED: "no mechanised boat or trawler may fish; country boats may",
        Who.NOT_TRADITIONAL: "only traditional boats may fish (catamaran, country craft, canoe, "
        "dinghy)",
        Who.ALL: "no boat may fish",
        Who.ASK: "ask the fisheries office which boats may fish",
    },
    "ta": {
        "title": "மீன்பிடித் தடை",
        "in_force": "{day} அன்று மீன்பிடித் தடை அமலில் உள்ளது.",
        "in_force_part": "{day} அன்று ஒடிசா கடலின் ஒரு பகுதியில் மீன்பிடித் தடை உள்ளது.",
        "soon": "{day} அன்று மீன்பிடித் தடை தொடங்குகிறது.",
        "by_usual": "வழக்கமான தேதிகளின்படி: {line}",
        "none": "எனக்குத் தெரிந்தவரை, {place} பகுதியில் இன்று ({day}) மீன்பிடித் தடை இல்லை. அடுத்தது:",
        "general": "இந்தியாவின் ஆண்டு மீன்பிடித் தடை:",
        "range": "{a} முதல் {b} வரை",
        "far": "{when}, கரையிலிருந்து 12 கடல் மைலுக்கு (22 km) அப்பால்: இயந்திரப் படகுகள் "
        "மீன்பிடிக்கக் கூடாது. இயந்திரம் இல்லாத படகுகளுக்கு விலக்கு உண்டு.",
        "far_east": "கிழக்குக் கடற்கரை, {when}",
        "far_west": "மேற்குக் கடற்கரை, {when}",
        "near": "{when}, {state} கரைக்கு அருகில்: {who}.",
        "turtles": "{when}, ஒடிசாவில் ஆமைப் பருவம்: தம்ரா, தேவி, ருஷிகுல்யா ஆறுகளின் "
        "முகத்துவாரங்களைச் சுற்றி கரையிலிருந்து 20 km வரை மீன்பிடிக்கக் கூடாது. கஹிர்மாதா "
        "சரணாலயத்தில் ஆண்டு முழுவதும் தடை.",
        "usual": "{year} ஆணை, கடைசியாகப் பார்த்தபோது ({day}) வெளியாகவில்லை. இவை வழக்கமான "
        "தேதிகள்: மீன்வளத் துறை அலுவலகத்தில் கேளுங்கள்.",
        "extended": "2026 இல் மகாராஷ்டிரா இதை 15 ஆகஸ்ட் வரை நீட்டித்தது.",
        "why": "மீன்கள் இனப்பெருக்கம் செய்யும் காலத்தில் அவற்றைப் பாதுகாக்கவே இந்தத் தடை.",
        "only": "இது தடையைப் பற்றியது மட்டுமே. கடல் நிலை அறிய, எந்த நாள் என்று சொல்லிக் கேளுங்கள்.",
        Who.ENGINE: "இயந்திரப் படகுகள் மீன்பிடிக்கக் கூடாது",
        Who.ENGINE_10HP: "10 HP-க்கு மேல் இயந்திரம் உள்ள படகுகள் மீன்பிடிக்கக் கூடாது",
        Who.TRAWL: "இழுவலை மீன்பிடிப்பு கூடாது; பாரம்பரிய படகுகள் மீன்பிடிக்கலாம்",
        Who.MECHANISED: "விசைப்படகுகளும் இழுவலைப் படகுகளும் மீன்பிடிக்கக் கூடாது; நாட்டுப் படகுகள் மீன்பிடிக்கலாம்",
        Who.NOT_TRADITIONAL: "கட்டுமரம், நாட்டுப் படகு, வள்ளம் போன்ற பாரம்பரிய படகுகள் மட்டுமே மீன்பிடிக்கலாம்",
        Who.ALL: "எந்தப் படகும் மீன்பிடிக்கக் கூடாது",
        Who.ASK: "எந்தப் படகுகள் மீன்பிடிக்கலாம் என்று மீன்வளத் துறை அலுவலகத்தில் கேளுங்கள்",
    },
    "hi": {
        "title": "मछली पकड़ने पर प्रतिबंध",
        "in_force": "{day} को मछली पकड़ने पर प्रतिबंध लागू है।",
        "in_force_part": "{day} को ओडिशा के समुद्र के एक हिस्से में मछली पकड़ने पर प्रतिबंध है।",
        "soon": "{day} से मछली पकड़ने पर प्रतिबंध शुरू होगा।",
        "by_usual": "सामान्य तारीखों के अनुसार: {line}",
        "none": "मेरी जानकारी में {place} में आज ({day}) मछली पकड़ने पर कोई प्रतिबंध नहीं है। अगला:",
        "general": "भारत में हर साल का मछली पकड़ने का प्रतिबंध:",
        "range": "{a} से {b} तक",
        "far": "{when}, तट से 12 समुद्री मील (22 km) से आगे: इंजन वाली कोई भी नाव मछली नहीं पकड़ "
        "सकती। बिना इंजन वाली नावों को छूट है।",
        "far_east": "पूर्वी तट, {when}",
        "far_west": "पश्चिमी तट, {when}",
        "near": "{when}, {state} के तट के पास: {who}।",
        "turtles": "{when}, ओडिशा में कछुओं का मौसम: धामरा, देवी और ऋषिकुल्या नदियों के मुहाने के "
        "आसपास तट से 20 km तक मछली पकड़ना मना है। गहिरमाथा अभयारण्य में पूरे साल मना है।",
        "usual": "{year} का आदेश पिछली जाँच ({day}) तक जारी नहीं हुआ था। ये हर साल की सामान्य "
        "तारीखें हैं: मत्स्य विभाग के दफ़्तर से पूछिए।",
        "extended": "2026 में महाराष्ट्र ने इसे 15 अगस्त तक बढ़ाया था।",
        "why": "यह प्रतिबंध प्रजनन के समय मछलियों को बचाने के लिए है।",
        "only": "यह सिर्फ़ प्रतिबंध के बारे में है। समुद्र की हालत जानने के लिए दिन बताकर पूछिए।",
        Who.ENGINE: "इंजन वाली कोई भी नाव मछली नहीं पकड़ सकती",
        Who.ENGINE_10HP: "10 HP से ज़्यादा इंजन वाली नावें मछली नहीं पकड़ सकतीं",
        Who.TRAWL: "ट्रॉलिंग मना है; पारंपरिक नावें मछली पकड़ सकती हैं",
        Who.MECHANISED: "मशीनी नावें और ट्रॉलर मछली नहीं पकड़ सकते; देसी नावें पकड़ सकती हैं",
        Who.NOT_TRADITIONAL: "सिर्फ़ पारंपरिक नावें मछली पकड़ सकती हैं (कटमरैन, देसी नाव, डोंगी)",
        Who.ALL: "कोई भी नाव मछली नहीं पकड़ सकती",
        Who.ASK: "कौन सी नावें मछली पकड़ सकती हैं, यह मत्स्य विभाग के दफ़्तर से पूछिए",
    },
    "ml": {
        "title": "മത്സ്യബന്ധന നിരോധനം",
        "in_force": "{day} മത്സ്യബന്ധന നിരോധനം നിലവിലുണ്ട്.",
        "in_force_part": "{day} ഒഡിഷ കടലിന്റെ ഒരു ഭാഗത്ത് മത്സ്യബന്ധന നിരോധനമുണ്ട്.",
        "soon": "{day} മത്സ്യബന്ധന നിരോധനം തുടങ്ങും.",
        "by_usual": "പതിവ് തീയതികൾ പ്രകാരം: {line}",
        "none": "എന്റെ അറിവിൽ {place} ഭാഗത്ത് ഇന്ന് ({day}) മത്സ്യബന്ധന നിരോധനമില്ല. അടുത്തത്:",
        "general": "ഇന്ത്യയിലെ വാർഷിക മത്സ്യബന്ധന നിരോധനം:",
        "range": "{a} മുതൽ {b} വരെ",
        "far": "{when}, കരയിൽ നിന്ന് 12 നോട്ടിക്കൽ മൈലിന് (22 km) അപ്പുറം: എൻജിനുള്ള ഒരു ബോട്ടും "
        "മീൻ പിടിക്കരുത്. എൻജിനില്ലാത്ത വള്ളങ്ങൾക്ക് ഇളവുണ്ട്.",
        "far_east": "കിഴക്കൻ തീരം, {when}",
        "far_west": "പടിഞ്ഞാറൻ തീരം, {when}",
        "near": "{when}, {state} തീരത്തിനടുത്ത്: {who}.",
        "turtles": "{when}, ഒഡിഷയിൽ കടലാമകളുടെ കാലം: ധാമ്ര, ദേവി, ഋഷികുല്യ നദികളുടെ അഴിമുഖങ്ങൾക്ക് "
        "ചുറ്റും കരയിൽ നിന്ന് 20 km വരെ മീൻ പിടിക്കരുത്. ഗഹിർമാഥ സങ്കേതത്തിൽ വർഷം മുഴുവൻ നിരോധനമാണ്.",
        "usual": "{year} വർഷത്തെ ഉത്തരവ് അവസാനം പരിശോധിച്ചപ്പോൾ ({day}) ഇറങ്ങിയിരുന്നില്ല. ഇവ പതിവ് "
        "തീയതികളാണ്: ഫിഷറീസ് ഓഫീസിൽ ചോദിക്കുക.",
        "extended": "2026 ൽ മഹാരാഷ്ട്ര ഇത് 15 ഓഗസ്റ്റ് വരെ നീട്ടി.",
        "why": "പ്രജനനകാലത്ത് മീനുകളെ സംരക്ഷിക്കാനാണ് ഈ നിരോധനം.",
        "only": "ഇത് നിരോധനത്തെക്കുറിച്ച് മാത്രമാണ്. കടലിന്റെ അവസ്ഥ അറിയാൻ ദിവസം പറഞ്ഞ് ചോദിക്കുക.",
        Who.ENGINE: "എൻജിനുള്ള ഒരു ബോട്ടും മീൻ പിടിക്കരുത്",
        Who.ENGINE_10HP: "10 HP യിൽ കൂടുതൽ എൻജിനുള്ള ബോട്ടുകൾ മീൻ പിടിക്കരുത്",
        Who.TRAWL: "ട്രോളിങ് പാടില്ല; പരമ്പരാഗത വള്ളങ്ങൾക്ക് മീൻ പിടിക്കാം",
        Who.MECHANISED: "യന്ത്രവൽകൃത ബോട്ടുകളും ട്രോളറുകളും മീൻ പിടിക്കരുത്; നാടൻ വള്ളങ്ങൾക്ക് മീൻ പിടിക്കാം",
        Who.NOT_TRADITIONAL: "കട്ടമരം, നാടൻ വള്ളം, തോണി തുടങ്ങിയ പരമ്പരാഗത വള്ളങ്ങൾക്ക് മാത്രം മീൻ പിടിക്കാം",
        Who.ALL: "ഒരു ബോട്ടും മീൻ പിടിക്കരുത്",
        Who.ASK: "ഏതൊക്കെ ബോട്ടുകൾക്ക് മീൻ പിടിക്കാമെന്ന് ഫിഷറീസ് ഓഫീസിൽ ചോദിക്കുക",
    },
}


def _day(d: date, lang: str, year: bool = True) -> str:
    return f"{d.day} {MONTHS[lang].split()[d.month - 1]}" + (f" {d.year}" if year else "")


def _when(b: Ban, lang: str) -> str:
    return T[lang]["range"].format(
        a=_day(b.start, lang, year=b.start.year != b.end.year), b=_day(b.end, lang)
    )


def _rule(b: Ban, lang: str) -> str:
    t, when = T[lang], _when(b, lang)
    if b.where == Where.TURTLES:
        return t["turtles"].format(when=when)
    if b.where == Where.FAR:
        # Without a place both coasts are told, so each must name its own.
        named = when if b.state else t[f"far_{b.coast}"].format(when=when)
        return t["far"].format(when=named)
    line = t["near"].format(when=when, state=STATE[b.state][LANGS.index(lang)], who=t[b.who])
    if b.state == "MAHARASHTRA" and b.start.year != 2026:
        line += " " + t["extended"]
    return line


def ban_lines(n: BanNotice, place: str, lang: str) -> list[str]:
    """The notice as sentences, the first one saying how things stand."""
    lang = lang if lang in LANGS else "en"
    t = T[lang]
    if n.status in ("in_force", "soon"):
        now = [b for b in n.bans if b.in_force(n.on)] or [b for b in n.bans if b.soon(n.on)]
        first = min(now, key=lambda b: b.start)
        if n.status == "soon":
            line = t["soon"].format(day=_day(first.start, lang))
        elif all(b.where == Where.TURTLES for b in now):
            line = t["in_force_part"].format(day=_day(n.on, lang))
        else:
            line = t["in_force"].format(day=_day(n.on, lang))
        # A date nobody has ordered yet must not sound like the law.
        lines = [line if any(b.confirmed for b in now) else t["by_usual"].format(line=line)]
    elif n.state:
        lines = [t["none"].format(place=place, day=_day(n.on, lang))]
    else:
        lines = [t["general"]]
    lines += [_rule(b, lang) for b in n.bans]
    if unread := sorted({b.start.year for b in n.bans if not b.confirmed}):
        lines.append(t["usual"].format(year=", ".join(map(str, unread)), day=_day(CHECKED, lang)))
    if n.asked:
        lines += [t["why"], t["only"]]
    return lines


def ban_title(lang: str) -> str:
    return T[lang if lang in LANGS else "en"]["title"]
