"""In-game lore text from real wiki sections (grounding for the AI writer). Stdlib only.

Kinds: theory (sections "Theorizing"/"Theories" of character pages), story (the "History" section of
character/experiment pages) and plot (the "Plot" section of chapter pages). Trivia, Development,
Promotion etc. are NOT used: they are mostly meta (trailers, other games, making-of).
"""
from __future__ import annotations

import html as _html
import random
import re
import time
from html.parser import HTMLParser

from agent.source.wiki_source import _get, category_titles, page_url

SECTION_KINDS = {
    "theorizing": "theory", "theories": "theory", "theory": "theory", "speculation": "theory",
    "history": "story", "backstory": "story", "plot": "plot",
}
TEXT_SECTIONS = SECTION_KINDS  # kept for older imports
MIN_CHARS = 120
MAX_FULL_CHARS = 1500
CHUNK_TARGET = 1300
MIN_CHUNK = 150
SKIP_TITLES = re.compile(r"^(Experiment Notes|Experiments|Abridged|Characters|Chapters)\b", re.I)
CHAPTER_TITLE = re.compile(r"^Chapter \d+\b")


def _strip_html(markup: str) -> str:
    markup = re.sub(r"<sup\b.*?</sup>", " ", markup, flags=re.S | re.I)
    markup = re.sub(r"<(style|script)\b.*?</\1>", " ", markup, flags=re.S | re.I)
    text = _html.unescape(re.sub(r"<[^>]+>", " ", markup))
    text = re.sub(r"\[\s*\w{1,3}\s*\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


class _LiTree(HTMLParser):
    """Nested <li> tree; each node keeps its own text and its child items."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.roots: list[dict] = []
        self._stack: list[dict] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag == "sup":
            self._skip += 1
        elif tag == "li":
            node = {"own": [], "children": []}
            (self._stack[-1]["children"] if self._stack else self.roots).append(node)
            self._stack.append(node)

    def handle_endtag(self, tag):
        if tag == "sup" and self._skip:
            self._skip -= 1
        elif tag == "li" and self._stack:
            self._stack.pop()

    def handle_data(self, data):
        if self._stack and not self._skip:
            self._stack[-1]["own"].append(data)


def _clean(text: str) -> str:
    text = re.sub(r"\[\s*\w{1,3}\s*\]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _full(node: dict) -> str:
    return _clean(" ".join(["".join(node["own"])] + [_full(child) for child in node["children"]]))


def _emit(node: dict, out: list[str]) -> None:
    full = _full(node)
    if len(full) <= MAX_FULL_CHARS:
        if len(full) >= MIN_CHARS:
            out.append(full)
        return
    own = _clean("".join(node["own"]))
    if len(own) >= MIN_CHARS:
        out.append(own)
    for child in node["children"]:
        _emit(child, out)


def theory_texts(markup: str) -> list[str]:
    parser = _LiTree()
    parser.feed(markup)
    out: list[str] = []
    for root in parser.roots:
        _emit(root, out)
    seen: set[str] = set()
    return [t for t in out if not (t in seen or seen.add(t))]


def paragraph_chunks(markup: str) -> list[tuple[str, str]]:
    """(sub-heading, text) chunks of up to ~1300 chars, built from <p> paragraphs of a section."""
    tokens = re.findall(r"<h([2-6])\b[^>]*>(.*?)</h\1>|<p\b[^>]*>(.*?)</p>", markup, flags=re.S | re.I)
    chunks: list[tuple[str, str]] = []
    heading, buf = "", []

    def flush() -> None:
        text = " ".join(buf).strip()
        if len(text) >= MIN_CHUNK:
            chunks.append((heading, text[:MAX_FULL_CHARS]))
        buf.clear()

    for level, head_html, para_html in tokens:
        if level:
            flush()
            heading = _strip_html(head_html) if int(level) >= 3 else ""
            continue
        text = _strip_html(para_html)
        if len(text) < 30:
            continue
        if buf and sum(len(b) for b in buf) + len(text) > CHUNK_TARGET:
            flush()
        buf.append(text)
    flush()
    return chunks


def section_items(title: str) -> list[dict[str, str]]:
    """Theory / story / plot items of one page (empty list when it has none of those sections)."""
    _, payload = _get({"action": "parse", "page": title, "prop": "sections", "redirects": "1"})
    sections = payload.get("parse", {}).get("sections", []) if isinstance(payload, dict) and isinstance(payload.get("parse"), dict) else []
    items: list[dict[str, str]] = []
    taken: set[str] = set()
    for section in sections if isinstance(sections, list) else []:
        if not isinstance(section, dict):
            continue
        name = _strip_html(str(section.get("line", ""))).lower()
        kind = SECTION_KINDS.get(name)
        index = str(section.get("index", ""))
        if not kind or not index.isdigit():
            continue
        if kind != "theory" and section.get("level") not in (None, "2", 2):
            continue  # only top-level History/Plot; sub-sections are already inside them
        if kind in taken and kind != "theory":
            continue  # History wins over a separate top-level Backstory
        _, body = _get({"action": "parse", "page": title, "prop": "text", "section": index, "redirects": "1", "disableeditsection": "1"})
        markup = body.get("parse", {}).get("text", {}).get("*", "") if isinstance(body, dict) and isinstance(body.get("parse"), dict) else ""
        markup = markup if isinstance(markup, str) else ""
        if kind == "theory":
            for text in theory_texts(markup):
                items.append({"title": title, "url": page_url(title), "kind": kind, "text": text, "part": ""})
        else:
            for part, text in paragraph_chunks(markup):
                items.append({"title": title, "url": page_url(title), "kind": kind, "text": text, "part": part})
        taken.add(kind)
    return items


def _members(category: str, limit: int = 60) -> list[str]:
    _, payload = _get({"action": "query", "list": "categorymembers", "cmtitle": "Category:" + category,
                       "cmnamespace": "0", "cmlimit": str(limit)})
    rows = payload.get("query", {}).get("categorymembers", []) if isinstance(payload, dict) else []
    return [m["title"] for m in rows if isinstance(m, dict) and isinstance(m.get("title"), str)]


def load_text_items(seed: str, max_pages: int = 14, max_chapters: int = 3, sleep_seconds: float = 0.3) -> list[dict[str, str]]:
    """Items from a seeded random sample of character/experiment pages plus a few chapter pages."""
    rng = random.Random(seed)
    people = sorted({t for t in category_titles(limit=60) + _members("Experiments", 60) if not SKIP_TITLES.match(t)})
    chapters = sorted(t for t in _members("Chapters", 40) if CHAPTER_TITLE.match(t))
    rng.shuffle(people)
    rng.shuffle(chapters)
    items: list[dict[str, str]] = []
    for title in people[:max_pages] + chapters[:max_chapters]:
        items.extend(section_items(title))
        if sleep_seconds:
            time.sleep(sleep_seconds)
    return items
