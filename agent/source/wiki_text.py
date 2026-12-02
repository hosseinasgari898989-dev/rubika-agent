"""Theories / trivia text from real wiki sections (grounding for the AI writer). Stdlib only."""
from __future__ import annotations

import html as _html
import random
import re
import time

from agent.source.wiki_source import _get, category_titles, page_url


TEXT_SECTIONS = {"theories": "theory", "theory": "theory", "trivia": "trivia"}


def _strip_html(markup: str) -> str:
    markup = re.sub(r"<sup\b.*?</sup>", " ", markup, flags=re.S | re.I)
    markup = re.sub(r"<(style|script)\b.*?</\1>", " ", markup, flags=re.S | re.I)
    text = _html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = re.sub(r"\[\s*\w{1,3}\s*\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def section_items(title: str, min_chars: int = 50, max_chars: int = 600) -> list[dict[str, str]]:
    """Bullet items of the Theories / Trivia sections of one page (empty list when absent)."""
    _, payload = _get({"action": "parse", "page": title, "prop": "sections", "redirects": "1"})
    sections = payload.get("parse", {}).get("sections", []) if isinstance(payload, dict) and isinstance(payload.get("parse"), dict) else []
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        name = _strip_html(str(section.get("line", ""))).lower()
        kind = TEXT_SECTIONS.get(name)
        index = str(section.get("index", ""))
        if not kind or not index.isdigit():
            continue
        _, body = _get({"action": "parse", "page": title, "prop": "text", "section": index, "redirects": "1", "disableeditsection": "1"})
        markup = body.get("parse", {}).get("text", {}).get("*", "") if isinstance(body, dict) and isinstance(body.get("parse"), dict) else ""
        for raw in re.findall(r"<li\b[^>]*>(.*?)</li>", markup if isinstance(markup, str) else "", flags=re.S | re.I):
            text = _strip_html(raw)
            if min_chars <= len(text) <= max_chars and text not in seen:
                seen.add(text)
                items.append({"title": title, "url": page_url(title), "kind": kind, "text": text})
    return items


def load_text_items(seed: str, max_pages: int = 12, sleep_seconds: float = 0.4) -> list[dict[str, str]]:
    """Items from a seeded random sample of character pages (a run only needs a few fresh ones)."""
    titles = category_titles(limit=60)
    random.Random(seed).shuffle(titles)
    items: list[dict[str, str]] = []
    for title in titles[:max_pages]:
        items.extend(section_items(title))
        if sleep_seconds:
            time.sleep(sleep_seconds)
    return items