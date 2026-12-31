"""Rule-based backup for citizen auto-triage when the AI model is unavailable or unsure.

Matches common civic complaints in English, Hinglish (Roman Hindi/Marathi) and Devanagari against
the verified category list. It only ever suggests an existing category; the citizen still reviews it
and routing, sensitivity and human-review rules apply exactly as for an AI suggestion.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

_LATIN = re.compile(r"^[a-z0-9 ]+$")


@dataclass(frozen=True)
class _Rule:
    category_id: str
    title: str
    keywords: tuple[str, ...]


# "Specific" words point at one category. Water words alone are handled separately below.
_RULES: tuple[_Rule, ...] = (
    _Rule("C010", "Exposed or sparking electrical wire", (
        "live wire", "exposed wire", "wire hanging", "hanging wire", "sparking", "sparks", "spark",
        "electric shock", "current lag", "tar latak", "khula tar", "खुला तार", "तार लटक", "करंट", "स्पार्क",
        "विजेची तार", "उघडी तार", "shock")),
    _Rule("C009", "Streetlight not working", (
        "streetlight", "street light", "street lamp", "light not working", "lights not working",
        "no street light", "light band", "batti band", "batti kharab", "बत्ती बंद", "लाइट बंद", "पथदिवे",
        "दिवा बंद", "स्ट्रीट लाइट", "street-light")),
    _Rule("C003", "Water pipeline leakage", (
        "pipeline leakage", "pipeline leak", "pipeline", "pipe leak", "leaking pipe", "pipe burst", "burst pipe", "pipe broken",
        "water leaking", "leakage", "leak", "pipe toot", "pipe phat", "paani leak", "pani leak",
        "गळती", "रिसाव", "पाइप फट", "पाईप फुट", "पाइप टूट", "पाईप गळती")),
    _Rule("C005", "Dirty or unsafe drinking water", (
        "dirty water", "muddy water", "contaminated water", "water smell", "smelly water", "bad smell water",
        "gandha paani", "gande paani", "ganda pani", "गंदा पानी", "दूषित पाणी", "दूषित पानी", "गढूळ पाणी",
        "पाण्याला वास", "water quality", "cloudy water", "yellow water")),
    _Rule("C004", "No or irregular water supply", (
        "no water", "water not coming", "water supply", "water shortage", "low pressure", "water pressure",
        "tanker", "nal", "nal mein", "nal me", "paani nahi", "pani nahi", "paani nhi", "pani nhi",
        "paani nahin", "pani nahin", "paani nai", "paani nahi aa", "पानी नहीं", "पानी नही", "पाणी नाही",
        "पानी नहीं आ", "पाणी येत नाही", "नळ", "पाणीपुरवठा", "पानी की सप्लाई", "water nahi", "water nhi")),
    _Rule("C001", "Pothole or damaged road", (
        "pothole", "potholes", "damaged road", "broken road", "road damage", "road broken", "bad road",
        "gaddha", "gadda", "gadde", "sadak toot", "sadak kharab", "खड्डा", "खड्डे", "गड्ढा", "गड्ढे",
        "सड़क खराब", "रस्ता खराब", "रस्त्यावर खड्डा", "sadak")),
    _Rule("C002", "Damaged footpath", (
        "footpath", "sidewalk", "pavement broken", "paving", "फुटपाथ", "पदपथ")),
    _Rule("C006", "Garbage not collected", (
        "garbage not", "waste not collected", "garbage collection", "kachra nahi", "kachra nhi",
        "kachra gadi", "ghanta gadi", "कचरा नहीं", "कचरा उठ", "कचरा गाड़ी", "कचरा गाडी", "कचरा उचल",
        "dustbin full", "bin overflow")),
    _Rule("C007", "Open dumping or litter", (
        "dumping", "litter", "garbage dump", "kachra pada", "kachra fek", "कचरा पड़ा", "कचरा फेक",
        "कचरा टाक", "waste dumped", "garbage on road", "garbage heap")),
    _Rule("C008", "Blocked drainage", (
        "drain blocked", "blocked drain", "drainage", "gutter", "sewer", "sewage", "naali", "nali jam",
        "naala", "नाली", "गटर", "गटार", "सीवर", "नाला जाम", "overflowing drain", "manhole")),
    _Rule("C012", "Unsafe public sanitation", (
        "public toilet", "toilet dirty", "toilet not clean", "शौचालय", "सार्वजनिक शौचालय", "mosquito", "मच्छर",
        "dengue", "malaria")),
    _Rule("C011", "Health centre facility issue", (
        "hospital", "health centre", "health center", "clinic", "doctor not", "medicine not", "अस्पताल",
        "दवाखाना", "दवा नहीं", "औषध", "phc")),
    _Rule("C021", "Bus stop or transport issue", (
        "bus stop", "bus shelter", "bus not", "bus nahi", "बस स्टॉप", "बस स्टैंड", "बस थांबा", "bus service")),
    _Rule("C020", "School infrastructure issue", (
        "school building", "school roof", "school toilet", "classroom", "school", "स्कूल", "शाळा")),
    _Rule("C025", "Ration shop issue", (
        "ration", "ration card", "ration shop", "राशन", "रेशन")),
    _Rule("C016", "Public park maintenance", (
        "park", "garden", "playground", "बगीचा", "उद्यान", "पार्क")),
    _Rule("C027", "Flooding or storm damage", (
        "flood", "flooding", "waterlogging", "water logging", "storm damage", "बाढ़", "पूर", "पाणी साचले")),
)

# Words that mean "water" but not which problem; used only to avoid returning nothing.
_GENERIC_WATER = ("water", "paani", "pani", "पानी", "पाणी", "jal")
_NEGATION = ("nahi", "nhi", "nahin", "nai", "no ", "not ", "नहीं", "नही", "नाही", "band", "बंद", "without")


def _norm(text: str) -> str:
    return " " + re.sub(r"\s+", " ", text.lower()).strip() + " "


def _hit(norm_text: str, keyword: str) -> bool:
    kw = keyword.lower()
    if _LATIN.match(kw):
        return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", norm_text) is not None
    return kw in norm_text


def rule_based_triage(
    text: str, available_category_ids: set[str]
) -> tuple[str, str, float] | None:
    """Return (category_id, title, confidence) or None when nothing matches clearly."""
    norm = _norm(text)
    scored: list[tuple[int, _Rule]] = []
    for rule in _RULES:
        if rule.category_id not in available_category_ids:
            continue
        hits = sum(1 for kw in rule.keywords if _hit(norm, kw))
        if hits:
            scored.append((hits, rule))

    if not scored:
        # "water" with a negative word but no better clue: most likely no/irregular supply.
        has_water = any(_hit(norm, w) for w in _GENERIC_WATER)
        has_negation = any(n in norm for n in _NEGATION)
        if has_water and has_negation and "C004" in available_category_ids:
            return "C004", "No or irregular water supply", 0.66
        return None

    scored.sort(key=lambda item: (-item[0], item[1].category_id))
    top_hits, top = scored[0]
    if len(scored) > 1 and scored[1][0] == top_hits:
        return top.category_id, top.title, 0.64  # multi-issue tie: pick primary; other depts attach as secondary issues
    confidence = min(0.80, 0.62 + 0.06 * top_hits)
    return top.category_id, top.title, round(confidence, 4)


def rule_based_matches(text: str, available_category_ids: set[str]) -> list[tuple[str, int]]:
    """Every category the text clearly mentions, strongest first, as (category_id, keyword_hits).

    Used to spot complaints that involve more than one department (for example a water leak next to a
    live wire) so the citizen and officers can see all of them, not only the first.
    """
    norm = _norm(text)
    found: list[tuple[str, int]] = []
    for rule in _RULES:
        if rule.category_id not in available_category_ids:
            continue
        hits = sum(1 for kw in rule.keywords if _hit(norm, kw))
        if hits:
            found.append((rule.category_id, hits))
    found.sort(key=lambda item: (-item[1], item[0]))
    return found
