"""Template quiz drafts built only from wiki infobox fields (no AI needed)."""
from __future__ import annotations

import random
import re
from typing import Any

SPECS = (
    ("Debut", "debut", "اولین حضور «{name}» در کدام فصل بود؟"),
    ("Species", "species", "گونهٔ «{name}» چیست؟"),
    ("Voiced by", "voiced_by", "صداپیشهٔ «{name}» کیست؟"),
    ("Scent", "scent", "رایحهٔ «{name}» چیست؟"),
    ("Pendant", "pendant", "آویزِ «{name}» چیست؟"),
)
_UNKNOWN = re.compile(r"^(unknown|n/?a|none|\?+)\b", re.IGNORECASE)
_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
ATTRIBUTION = "ویکی Poppy Playtime · CC BY-SA"
EXPLANATION_MAX = 190

# Small, safe glossaries: only exact matches are translated; everything else stays English.
_SPECIES_FA = {
    "Dinosaur": "دایناسور", "Bear": "خرس", "Cat": "گربه", "Dog": "سگ", "Rabbit": "خرگوش",
    "Spider": "عنکبوت", "Mouse": "موش", "Elephant": "فیل", "Bird": "پرنده", "Fox": "روباه",
    "Frog": "قورباغه", "Octopus": "هشت‌پا", "Human": "انسان", "Doll": "عروسک", "Robot": "ربات",
    "Monster": "هیولا", "Fish": "ماهی", "Crocodile": "تمساح", "Snake": "مار", "Penguin": "پنگوئن",
    "Owl": "جغد", "Pig": "خوک", "Sheep": "گوسفند", "Cow": "گاو", "Horse": "اسب", "Lion": "شیر",
    "Giraffe": "زرافه", "Bat": "خفاش", "Toy": "اسباب‌بازی", "Caterpillar": "کرم ابریشم",
}
_SCENT_FA = {
    "Honey": "عسل", "Pine": "کاج", "Vanilla": "وانیل", "Strawberry": "توت‌فرنگی",
    "Cotton candy": "پنبه‌نبات", "Chocolate": "شکلات", "Lavender": "اسطوخودوس", "Mint": "نعناع",
    "Cinnamon": "دارچین", "Lemon": "لیمو", "Peach": "هلو", "Cherry": "گیلاس", "Apple": "سیب",
    "Orange": "پرتقال", "Bubblegum": "آدامس", "Coconut": "نارگیل", "Blueberry": "بلوبری",
    "Grape": "انگور", "Banana": "موز", "Popcorn": "ذرت بوداده", "Rose": "گل رز", "Jasmine": "یاس",
}

_FACTS = {
    "debut": "اولین حضور «{name}» در {answer} بود.",
    "species": "«{name}» از گونهٔ {answer} است.",
    "voiced_by": "صداپیشهٔ «{name}»، {answer} است.",
    "scent": "رایحهٔ «{name}»، {answer} است.",
    "pendant": "آویزِ «{name}»، {answer} است.",
}


def plain(value: str) -> str:
    first = value.split("|")[0]
    first = re.sub(r"\[\w+\]", "", first)
    first = re.sub(r"\([^)]*\)", "", first)
    return re.sub(r"\s+", " ", first).strip(" :-")[:60]


def _answer(fields: dict[str, str], key: str) -> str | None:
    raw = fields.get(key)
    if not isinstance(raw, str):
        return None
    if key == "Debut":
        match = re.search(r"chapter\s*(\d)", raw, re.IGNORECASE)
        return f"Chapter {match.group(1)}" if match else None
    value = plain(raw)
    if len(value) < 2 or _UNKNOWN.match(value):
        return None
    return value


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.casefold()).rstrip("s")


_TABLES = {
    "species": {_norm(k): v for k, v in _SPECIES_FA.items()},
    "scent": {_norm(k): v for k, v in _SCENT_FA.items()},
}


def _digits(number: int) -> str:
    return "".join(_DIGITS[int(ch)] for ch in str(number))


def localize_option(kind: str, value: str) -> str:
    """Persian display form of one option; unknown values are returned unchanged."""
    if kind == "debut":
        match = re.fullmatch(r"Chapter\s*(\d)", value)
        return f"فصل {_digits(int(match.group(1)))}" if match else value
    fa = _TABLES.get(kind, {}).get(_norm(value))
    return f"{fa} ({value})" if fa else value


def localize(draft: dict[str, Any]) -> dict[str, Any]:
    """Copy of the draft with Persian option labels; the ledger key must use the ORIGINAL draft."""
    options = [localize_option(draft["kind"], o) for o in draft["options"]]
    if len(set(options)) != len(options):
        options = list(draft["options"])
    out = dict(draft)
    out["options"] = options
    return out


def quiz_explanation(draft: dict[str, Any]) -> str:
    """Short Persian explanation of the correct answer + attribution, no raw URL, <= 190 chars."""
    try:
        answer = draft["options"][draft["answer_index"]]
    except (KeyError, IndexError, TypeError):
        return ATTRIBUTION
    name = str(draft.get("name") or draft.get("title") or "")
    template = _FACTS.get(str(draft.get("kind")), "پاسخ درست: {answer}")
    fact = template.format(name=name, answer=answer)
    room = EXPLANATION_MAX - len(ATTRIBUTION) - 1
    if len(fact) > room:
        fact = fact[: room - 1].rstrip() + "…"
    return fact + "\n" + ATTRIBUTION


def build_drafts(characters: list[dict[str, Any]], count: int = 3, seed: str | None = None) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    pool = list(characters)
    rng.shuffle(pool)
    value_pools: dict[str, list[str]] = {}
    for key, _, _ in SPECS:
        found = {answer for answer in (_answer(c["fields"], key) for c in characters) if answer}
        value_pools[key] = sorted(found)
    drafts: list[dict[str, Any]] = []
    for character in pool:
        if len(drafts) >= count:
            break
        specs = list(SPECS)
        rng.shuffle(specs)
        for key, kind, template in specs:
            answer = _answer(character["fields"], key)
            if not answer:
                continue
            chosen: list[str] = []
            seen = {_norm(answer)}
            for value in rng.sample(value_pools[key], len(value_pools[key])):
                value_key = _norm(value)
                if value_key in seen:
                    continue
                seen.add(value_key)
                chosen.append(value)
                if len(chosen) == 2:
                    break
            if len(chosen) < 2:
                continue
            options = chosen + [answer]
            rng.shuffle(options)
            name = _answer(character["fields"], "Full Name") or character["title"]
            drafts.append({
                "kind": kind,
                "title": character["title"],
                "name": name,
                "url": character["url"],
                "question": template.format(name=name),
                "options": options,
                "answer_index": options.index(answer),
            })
            break
    return drafts[:count]


def render_message(draft: dict[str, Any], number: int) -> str:
    lines = [f"🧩 پیش‌نویس آزمون {_digits(number)} (منبع: ویکی Poppy Playtime)", "", draft["question"]]
    for index, option in enumerate(draft["options"], 1):
        lines.append(f"{_digits(index)}) {option}")
    lines += ["", f"✅ پاسخ: {_digits(draft['answer_index'] + 1)}", f"📎 {draft['url']} (CC BY-SA)"]
    return "\n".join(lines)
