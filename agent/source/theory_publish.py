"""Scheduled auto-publish of ONE wiki-grounded Persian theory/trivia post to the MAIN channel.

Same safety shape as quiz_publish: closed gate = nothing, MAIN destination only, pause check,
MEGA ledger (daily cap, minimum gap, no repeat for COOLDOWN_DAYS, age-based pruning), one post
per run, --test goes to the pinned TEST channel and never touches the ledger.
Text comes from real wiki Theories/Trivia bullets; the AI only rewrites them in Persian.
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

from agent.source import quiz_publish as qp
from agent.source import theory_text, wiki_text

GATE_ENV = "RUBIKA_AGENT_SOURCE_THEORY_MAIN_CHANNEL_GATE"
CAP_ENV = "RUBIKA_AGENT_SOURCE_THEORY_DAILY_CAP"
DEFAULT_CAP = 16
MAX_CAP = 40
MIN_GAP_MINUTES = 35
COOLDOWN_DAYS = 90
LEDGER_DIR = "source"
LEDGER_PREFIX = "theory_ledger-"


def daily_cap() -> int:
    raw = os.getenv(CAP_ENV, "").strip()
    try:
        value = int(raw) if raw else DEFAULT_CAP
    except ValueError:
        value = DEFAULT_CAP
    return max(1, min(MAX_CAP, value))


def item_key(item: dict[str, str]) -> str:
    text = "|".join((item["title"], item["kind"], item["text"][:120]))
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:16]


def destination(test: bool) -> tuple[str | None, str | None]:
    from agent.brain import test_channel
    if test:
        guid = os.getenv("RUBIKA_CHANNEL_GUID", "").strip()
        return (guid, None) if guid and test_channel.is_test_channel_guid(guid) else (None, "test_destination_invalid")
    if os.getenv(GATE_ENV, "") != "open":
        return None, "source_theory_gate_closed"
    main = os.getenv("RUBIKA_MAIN_CHANNEL_GUID", "").strip()
    if not main or test_channel.is_test_channel_guid(main):
        return None, "main_destination_invalid"
    return main, None


class TheoryLedgerFile:
    """Crash-safe MEGA ledger (new timestamped file first, then delete the older ones)."""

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
        return qp.clean_ledger(raw), names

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


def _default_ledger_io() -> TheoryLedgerFile:
    from agent.storage.mega import MegaStorage
    return TheoryLedgerFile(MegaStorage(root="/Rubika-Agent", timeout_seconds=90))


def send_text(text: str, chat_id: str) -> bool:
    from agent.brain import owner_notify
    bot = owner_notify._make_rubika_bot(os.getenv("RUBIKA_TOKEN", "").strip())
    raw = bot._post("sendMessage", {"chat_id": chat_id, "text": text})
    return bool(owner_notify._rubika_ok(raw))


def run(*, test: bool = False, now: dt.datetime | None = None, ledger_io: Any = None,
        items_loader: Callable[[str], list[dict[str, str]]] | None = None,
        writer: Callable[[dict[str, str]], str | None] | None = None,
        sender: Callable[[str, str], bool] | None = None,
        pause_check: Callable[[], None] | None = None) -> dict[str, Any]:
    now = now or dt.datetime.now(dt.timezone.utc)
    chat_id, error = destination(test)
    if error or not chat_id:
        return {"ok": True, "status": "skipped", "reason": error or "destination_missing"}
    try:
        (pause_check or qp._default_pause_check)()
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
        reason = qp.limit_reason(ledger, now, cap, MIN_GAP_MINUTES)
        if reason:
            return {"ok": True, "status": "skipped", "reason": reason}

    try:
        items = (items_loader or wiki_text.load_text_items)(now.strftime("%Y%m%d%H"))
    except Exception:
        items = []
    if not items:
        return {"ok": True, "status": "skipped", "reason": "wiki_unavailable"}
    window = dt.timedelta(days=COOLDOWN_DAYS)
    recent = {r["k"] for r in ledger.get("sent", []) if now - qp._parse(r["t"]) < window}
    fresh = [i for i in items if item_key(i) not in recent]
    random.Random(now.strftime("%Y%m%d%H")).shuffle(fresh)
    if not fresh:
        return {"ok": True, "status": "skipped", "reason": "pool_exhausted", "items": len(items)}

    item, body = None, None
    for candidate in fresh[:3]:  # at most 3 AI attempts per run
        body = (writer or theory_text.write_post)(candidate)
        if body:
            item = candidate
            break
    if item is None or body is None:
        return {"ok": True, "status": "skipped", "reason": "ai_unavailable"}

    text = theory_text.render_post(item, body)
    try:
        delivered: bool | None = (sender or send_text)(text, chat_id)
    except Exception:
        delivered = None  # outcome unknown: never auto-resend, record as used
    if delivered is False:
        return {"ok": False, "status": "send_rejected", "title": item["title"]}
    report: dict[str, Any] = {"ok": delivered is True, "status": "sent" if delivered else "send_uncertain",
                              "test": test, "kind": item["kind"], "title": item["title"]}
    if not test:
        ledger["sent"].append({"k": item_key(item), "t": now.isoformat(timespec="seconds")})
        ledger = qp.prune_ledger(ledger, now, COOLDOWN_DAYS)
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