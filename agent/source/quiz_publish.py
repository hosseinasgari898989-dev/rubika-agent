"""Scheduled auto-publish of ONE wiki template quiz (real Quiz poll) to the MAIN channel.

Fail-closed: needs the source-quiz gate, the MAIN destination, an unpaused bot and a readable
MEGA ledger. One quiz per run; daily cap and minimum gap come from the ledger; repeats are
blocked for COOLDOWN_DAYS. --test posts to the pinned TEST channel and never touches the ledger.
The ledger is pruned by AGE (entries older than the cooldown + 1 day), not by a fixed count.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import random
import tempfile
from pathlib import Path
from typing import Any, Callable

from agent.source import quiz_templates, wiki_source

GATE_ENV = "RUBIKA_AGENT_SOURCE_QUIZ_MAIN_CHANNEL_GATE"
CAP_ENV = "RUBIKA_AGENT_SOURCE_QUIZ_DAILY_CAP"
DEFAULT_CAP = 16
MAX_CAP = 40
MIN_GAP_MINUTES = 35
COOLDOWN_DAYS = 45
PRUNE_EXTRA_DAYS = 1
HARD_MAX_ENTRIES = 5000  # safety net only; normal pruning is by age
LEDGER_DIR = "source"
LEDGER_PREFIX = "quiz_ledger-"


def daily_cap() -> int:
    raw = os.getenv(CAP_ENV, "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CAP
    except ValueError:
        value = DEFAULT_CAP
    return max(1, min(MAX_CAP, value))


def draft_key(draft: dict[str, Any]) -> str:
    """Key of the ORIGINAL (English) draft; never call it on a localized copy."""
    answer = draft["options"][draft["answer_index"]]
    text = "|".join((draft["title"], draft["kind"], answer))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def all_drafts(characters: list[dict[str, Any]], seed: str) -> list[dict[str, Any]]:
    """Every viable (character, question kind) pair with two distinct distractors, shuffled."""
    rng = random.Random(seed)
    pools: dict[str, list[str]] = {}
    for key, _, _ in quiz_templates.SPECS:
        found = {a for a in (quiz_templates._answer(c["fields"], key) for c in characters) if a}
        pools[key] = sorted(found)
    drafts: list[dict[str, Any]] = []
    for character in characters:
        for key, kind, template in quiz_templates.SPECS:
            answer = quiz_templates._answer(character["fields"], key)
            if not answer:
                continue
            seen = {quiz_templates._norm(answer)}
            chosen: list[str] = []
            for value in rng.sample(pools[key], len(pools[key])):
                value_key = quiz_templates._norm(value)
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
            name = quiz_templates._answer(character["fields"], "Full Name") or character["title"]
            drafts.append({
                "kind": kind, "title": character["title"], "name": name, "url": character["url"],
                "question": template.format(name=name), "options": options,
                "answer_index": options.index(answer),
            })
    rng.shuffle(drafts)
    return drafts


def _parse(value: str) -> dt.datetime:
    parsed = dt.datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def clean_ledger(raw: Any) -> dict[str, Any]:
    sent: list[dict[str, Any]] = []
    rows = raw.get("sent", []) if isinstance(raw, dict) else []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and isinstance(row.get("k"), str) and isinstance(row.get("t"), str):
            try:
                _parse(row["t"])
            except ValueError:
                continue
            sent.append({"k": row["k"][:32], "t": row["t"][:40]})
    return {"sent": sent[-HARD_MAX_ENTRIES:]}


def prune_ledger(ledger: dict[str, Any], now: dt.datetime,
                 cooldown_days: int = COOLDOWN_DAYS) -> dict[str, Any]:
    """Keep only entries newer than cooldown + 1 day (older ones can no longer block anything)."""
    keep_for = dt.timedelta(days=cooldown_days + PRUNE_EXTRA_DAYS)
    sent = [row for row in ledger.get("sent", []) if now - _parse(row["t"]) < keep_for]
    return {"sent": sent[-HARD_MAX_ENTRIES:]}


def limit_reason(ledger: dict[str, Any], now: dt.datetime, cap: int,
                 gap_minutes: int = MIN_GAP_MINUTES) -> str | None:
    sent = ledger.get("sent", [])
    today = now.date().isoformat()
    if sum(1 for row in sent if row["t"][:10] == today) >= cap:
        return "daily_cap_reached"
    if sent and now - _parse(sent[-1]["t"]) < dt.timedelta(minutes=gap_minutes):
        return "min_gap_not_elapsed"
    return None


def pick(drafts: list[dict[str, Any]], ledger: dict[str, Any], now: dt.datetime,
         cooldown_days: int = COOLDOWN_DAYS) -> dict[str, Any] | None:
    window = dt.timedelta(days=cooldown_days)
    recent = {row["k"] for row in ledger.get("sent", []) if now - _parse(row["t"]) < window}
    for draft in drafts:
        if draft_key(draft) not in recent:
            return draft
    return None


class MegaLedgerFile:
    """Crash-safe ledger: upload a new timestamped file first, then delete the older ones."""

    def __init__(self, storage: Any) -> None:
        self.storage = storage

    def _remote(self, name: str) -> str:
        return self.storage.root + "/" + LEDGER_DIR + "/" + name

    def load(self) -> tuple[dict[str, Any], list[str]]:
        names = sorted(n for n in self.storage.list_directory(LEDGER_DIR)
                       if n.startswith(LEDGER_PREFIX) and n.endswith(".json"))
        if not names:
            return {"sent": []}, []
        with tempfile.TemporaryDirectory() as folder:
            path = self.storage.download(self._remote(names[-1]), folder)
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return clean_ledger(raw), names

    def save(self, ledger: dict[str, Any], old_names: list[str], now: dt.datetime) -> None:
        name = LEDGER_PREFIX + now.strftime("%Y%m%d%H%M%S") + ".json"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_text(json.dumps(ledger, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            self.storage.upload(path, LEDGER_DIR)
        for old in old_names:
            if old != name:
                try:
                    self.storage.delete(self._remote(old))
                except Exception:
                    pass


def destination(test: bool) -> tuple[str | None, str | None]:
    from agent.brain import test_channel
    if test:
        guid = os.getenv("RUBIKA_CHANNEL_GUID", "").strip()
        return (guid, None) if guid and test_channel.is_test_channel_guid(guid) else (None, "test_destination_invalid")
    if os.getenv(GATE_ENV, "") != "open":
        return None, "source_quiz_gate_closed"
    main = os.getenv("RUBIKA_MAIN_CHANNEL_GUID", "").strip()
    if not main or test_channel.is_test_channel_guid(main):
        return None, "main_destination_invalid"
    return main, None


def _default_pause_check() -> None:
    from agent.brain.cloud_state import CloudState
    CloudState(
        os.getenv("AGENT_API_BASE_URL", "https://rubika-agent.h98609294.workers.dev"),
        token=os.getenv("AGENT_API_TOKEN", ""), timeout_seconds=25,
    ).get_publishing_control()


def _default_ledger_io() -> MegaLedgerFile:
    from agent.storage.mega import MegaStorage
    return MegaLedgerFile(MegaStorage(root="/Rubika-Agent", timeout_seconds=90))


def _default_characters() -> list[dict[str, Any]]:
    return wiki_source.load_characters(max_pages=60)


def send_poll(draft: dict[str, Any], chat_id: str) -> bool:
    from agent.brain import owner_notify
    shown = quiz_templates.localize(draft)  # Persian labels for display only
    bot = owner_notify._make_rubika_bot(os.getenv("RUBIKA_TOKEN", "").strip())
    raw = bot._post("sendPoll", {
        "chat_id": chat_id, "question": shown["question"], "options": shown["options"],
        "type": "Quiz", "correct_option_index": shown["answer_index"],
        "explanation": quiz_templates.quiz_explanation(shown), "is_anonymous": True,
    })
    return bool(owner_notify._rubika_ok(raw))


def run(*, test: bool = False, now: dt.datetime | None = None, ledger_io: Any = None,
        characters_loader: Callable[[], list[dict[str, Any]]] | None = None,
        sender: Callable[[dict[str, Any], str], bool] | None = None,
        pause_check: Callable[[], None] | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    chat_id, error = destination(test)
    if error or not chat_id:
        return {"ok": True, "status": "skipped", "reason": error or "destination_missing"}
    try:
        (pause_check or _default_pause_check)()
    except Exception as exc:
        code = str(getattr(exc, "code", "") or "publishing_control_unavailable")[:80]
        return {"ok": code == "publishing_paused", "status": "blocked", "reason": code}

    cap = daily_cap()
    io: Any = None
    ledger: dict[str, Any] = {"sent": []}
    old_names: list[str] = []
    if not test:
        try:
            io = ledger_io or _default_ledger_io()
            ledger, old_names = io.load()
        except Exception as exc:
            return {"ok": False, "status": "ledger_unavailable", "reason": type(exc).__name__}
        reason = limit_reason(ledger, now, cap)
        if reason:
            return {"ok": True, "status": "skipped", "reason": reason}

    try:
        characters = (characters_loader or _default_characters)()
    except Exception:
        characters = []
    if not characters:
        return {"ok": True, "status": "skipped", "reason": "wiki_unavailable"}
    draft = pick(all_drafts(characters, now.strftime("%Y%m%d%H")), ledger, now)
    if draft is None:
        return {"ok": True, "status": "skipped", "reason": "pool_exhausted", "characters": len(characters)}

    try:
        delivered: bool | None = (sender or send_poll)(draft, chat_id)
    except Exception:
        delivered = None  # transport outcome unknown: never auto-resend, record it as used
    if delivered is False:
        return {"ok": False, "status": "send_rejected", "kind": draft["kind"], "title": draft["title"]}
    report: dict[str, Any] = {
        "ok": delivered is True, "status": "sent" if delivered else "send_uncertain",
        "test": test, "kind": draft["kind"], "title": draft["title"],
    }
    if not test:
        ledger["sent"].append({"k": draft_key(draft), "t": now.isoformat(timespec="seconds")})
        ledger = prune_ledger(ledger, now)
        try:
            io.save(ledger, old_names, now)
        except Exception as exc:
            report.update(ok=False, status="sent_ledger_save_failed", reason=type(exc).__name__)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="send to the pinned TEST channel; ledger untouched")
    args = parser.parse_args(argv)
    report = run(test=args.test)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
