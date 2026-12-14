"""Private Rubika owner digest: one editable message per rolling 24-hour window.

All events are stored by the authenticated Worker/D1 API. Provider and transport
failures are sanitized; notifications never block the underlying automation.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote, urlparse


DIGEST_MAX_CHARS = 3400
DIGEST_CLAIM_ATTEMPTS = 8
DIGEST_CLAIM_DELAY_SECONDS = 0.35

D1_FREE_SIZE_BYTES = 500 * 1024 * 1024
D1_SIZE_WARNING_BYTES = 50 * 1024 * 1024
D1_SIZE_ALERT_BYTES = 250 * 1024 * 1024
D1_DAILY_WRITES_LIMIT = 100_000
D1_DAILY_READS_LIMIT = 5_000_000
WORKER_DAILY_REQUESTS_LIMIT = 100_000
WORKERS_AI_DAILY_NEURONS_LIMIT = 10_000
MEGA_WATCH_LIMIT_BYTES = 20_000_000_000
GITHUB_REPOSITORY = "hosseinasgari898989-dev/rubika-agent"
GITHUB_WORKFLOW_MONITORS = (
    ("termux", "termux-docker-discovery.yml", True),
    ("daily_queue", "daily-queue-processor.yml", True),
    ("mob_x", "mob-x-link-processor.yml", True),
    # Deploy is push-triggered, not scheduled; include its latest main workflow runs.
    ("deploy", "deploy-worker.yml", False),
)
FAILED_WORKFLOW_CONCLUSIONS = {
    "failure", "timed_out", "action_required", "startup_failure", "stale",
}


def _safe_diagnostic_value(value: Any, secrets: list[str]) -> str | None:
    if value is None or not isinstance(value, (str, int, float, bool)):
        return None
    rendered = str(value)
    for secret in secrets:
        if secret:
            rendered = rendered.replace(secret, "[REDACTED]")
    rendered = re.sub(r"[A-Za-z0-9_-]{32,}", "[REDACTED]", rendered)
    rendered = re.sub(r"[\r\n\t]+", " ", rendered)
    rendered = re.sub(r"[^A-Za-z0-9_. \-\[\]]", "_", rendered)
    return rendered[:100]


def _response_diagnostic(raw: Any, secrets: list[str]) -> dict[str, Any]:
    diagnostic: dict[str, Any] = {
        "stage": "api_response",
        "response_type": type(raw).__name__,
    }
    payload: dict[str, Any] | None = None
    if isinstance(raw, dict):
        payload = raw
        diagnostic["json_decoded"] = True
    elif isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                payload = parsed
                diagnostic["json_decoded"] = True
            else:
                diagnostic["json_decoded"] = False
        except json.JSONDecodeError:
            diagnostic["json_decoded"] = False
    else:
        diagnostic["json_decoded"] = False

    if payload is not None:
        diagnostic["response_keys"] = sorted(str(key)[:60] for key in payload.keys())[:12]
        for key in ("status", "status_det", "error_code", "code"):
            value = _safe_diagnostic_value(payload.get(key), secrets)
            if value is not None:
                diagnostic[key] = value
    return diagnostic


def _sanitize_text(value: Any, max_chars: int = 600) -> str:
    rendered = str(value or "")
    rendered = re.sub(r"Bearer\s+\S+", "[REDACTED]", rendered, flags=re.IGNORECASE)
    rendered = re.sub(
        r"(?:token|password|secret|authorization|cookie)\s*[:=]\s*[^\s,;]+",
        "[REDACTED]",
        rendered,
        flags=re.IGNORECASE,
    )
    rendered = re.sub(r"https?://\S+", "[URL omitted]", rendered, flags=re.IGNORECASE)
    rendered = re.sub(r"\b[A-Za-z0-9_-]{36,}\b", "[REDACTED]", rendered)
    rendered = "".join(ch if ch in "\n\t" or ord(ch) >= 32 else " " for ch in rendered)
    rendered = rendered.replace("**", "* *").replace("__", "_ _").replace("||", "| |").replace("~~", "~ ~")
    rendered = re.sub(r"(?m)^>", "›", rendered)
    return rendered.strip()[:max_chars]


def _worker_url() -> str:
    base = os.getenv(
        "AGENT_API_BASE_URL",
        "https://rubika-agent.h98609294.workers.dev",
    ).strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("owner_digest_api_url_invalid")
    return base


def _worker_post(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    token = os.getenv("AGENT_API_TOKEN", "").strip()
    if len(token) < 32:
        raise RuntimeError("owner_digest_api_token_missing")

    url = _worker_url() + path
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "Rubika-Agent-Owner-Digest",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=12) as response:
            raw = response.read(64 * 1024 + 1)
            if len(raw) > 64 * 1024:
                raise RuntimeError("owner_digest_api_response_too_large")
            decoded = json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as exc:
        raise RuntimeError("owner_digest_api_http_" + str(exc.code)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # Do not expose the exception text; it may contain a URL or request data.
        raise RuntimeError("owner_digest_api_" + type(exc).__name__) from None

    if not isinstance(decoded, dict) or decoded.get("ok") is not True:
        code = decoded.get("error", "owner_digest_api_response_invalid") if isinstance(decoded, dict) else "owner_digest_api_response_invalid"
        if not re.fullmatch(r"[a-z0-9_-]{1,80}", str(code)):
            code = "owner_digest_api_response_invalid"
        raise RuntimeError(str(code))
    return decoded


def _infer_category(message: str) -> str:
    text = message.strip().casefold()
    if text.startswith(("🚨", "⚠️", "❌")) or any(
        token in text for token in ("workflow failed", "خطا رخ داد", "ناموفق شد", "شکست خورد", "error:")
    ):
        return "error"
    if text.startswith(("✅", "🎉")) or any(
        token in text for token in ("با موفقیت انجام شد", "با موفقیت ثبت شد", "successfully completed")
    ):
        return "success"
    return "info"


def _parse_rubika_response(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _rubika_ok(raw: Any) -> bool:
    result = _parse_rubika_response(raw)
    if result.get("status") == "OK" or result.get("ok") is True:
        return True
    data = result.get("data")
    return isinstance(data, dict) and bool(data.get("message_id")) and result.get("status") not in {"ERROR", "FAILED"}


def _rubika_message_id(raw: Any) -> str | None:
    result = _parse_rubika_response(raw)
    candidates: list[Any] = [
        result.get("message_id"),
        result.get("result", {}).get("message_id") if isinstance(result.get("result"), dict) else None,
        result.get("data", {}).get("message_id") if isinstance(result.get("data"), dict) else None,
    ]
    data = result.get("data")
    if isinstance(data, dict) and isinstance(data.get("message"), dict):
        candidates.append(data["message"].get("message_id"))
    for item in candidates:
        if isinstance(item, (str, int)) and str(item).strip():
            value = str(item).strip()
            if len(value) <= 120:
                return value
    return None


def _make_rubika_bot(token: str) -> Any:
    # The supplied rubka-main.zip exports Bot as an alias of synchronous Robot.
    from rubka import Bot
    from agent.common.rubika_route import install_requests_bridge
    install_requests_bridge()
    return Bot(token=token, timeout=25, show_progress=False)



def _github_workflow_runs(workflow_file: str) -> list[dict[str, Any]] | None:
    allowed = {entry[1] for entry in GITHUB_WORKFLOW_MONITORS}
    if workflow_file not in allowed:
        return None
    url = (
        "https://api.github.com/repos/" + GITHUB_REPOSITORY
        + "/actions/workflows/" + quote(workflow_file, safe="")
        + "/runs?per_page=50&exclude_pull_requests=true"
    )
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "Rubika-Agent-Health-Monitor/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            return None
        payload = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeError, json.JSONDecodeError):
        return None
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    return runs if isinstance(runs, list) else None


def collect_workflow_failures() -> dict[str, int | None]:
    """Read consecutive workflow failures from public GitHub run metadata only."""
    result: dict[str, int | None] = {}
    for key, workflow_file, scheduled_only in GITHUB_WORKFLOW_MONITORS:
        runs = _github_workflow_runs(workflow_file)
        if runs is None:
            result[key] = None
            continue
        candidates = [
            row for row in runs
            if isinstance(row, dict)
            and row.get("status") == "completed"
            and row.get("head_branch") == "main"
            and (not scheduled_only or row.get("event") == "schedule")
        ]
        candidates.sort(key=lambda row: str(row.get("created_at") or ""), reverse=True)
        if not candidates:
            result[key] = None
            continue
        failures = 0
        for row in candidates:
            conclusion = str(row.get("conclusion") or "")
            if conclusion == "success":
                break
            if conclusion in FAILED_WORKFLOW_CONCLUSIONS:
                failures += 1
                continue
            if conclusion in {"cancelled", "skipped", "neutral"}:
                continue
            break
        result[key] = failures
    return result


def _daily_usage_line(label: str, value: Any, limit: int, unit: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return f"{label}: نامشخص / {limit:,} {unit} (مجموع روزانه در runtime در دسترس نیست)"
    percent = (float(value) / limit) * 100 if limit else 0.0
    warning = "⚠️ " if percent >= 70 else ""
    return f"{warning}{label}: {int(value):,}/{limit:,} {unit} ({percent:.1f}%)"


def _health_section_lines(state: dict[str, Any]) -> list[str]:
    health = state.get("health") if isinstance(state.get("health"), dict) else {}
    size = health.get("d1_size_bytes")
    lines: list[str] = []
    if isinstance(size, (int, float)) and not isinstance(size, bool) and size >= 0:
        size_bytes = int(size)
        percent = size_bytes * 100 / D1_FREE_SIZE_BYTES
        if size_bytes >= D1_SIZE_ALERT_BYTES:
            label = "🚨 هشدار PV در اندازهٔ D1"
        elif size_bytes >= D1_SIZE_WARNING_BYTES:
            label = "⚠️ هشدار اندازهٔ D1"
        else:
            label = "D1"
        lines.append(
            f"{label}: {size_bytes / (1024 * 1024):.2f}/500 MiB ({percent:.1f}%)"
        )
    else:
        lines.append("D1 storage: اندازهٔ فعلی از metadata query قابل‌خواندن نیست.")

    lines.append(_daily_usage_line(
        "D1 writes/day", health.get("daily_d1_writes"), D1_DAILY_WRITES_LIMIT, "rows"
    ))
    lines.append(_daily_usage_line(
        "D1 reads/day", health.get("daily_d1_reads"), D1_DAILY_READS_LIMIT, "rows"
    ))
    lines.append(_daily_usage_line(
        "Worker requests/day", health.get("daily_worker_requests"),
        WORKER_DAILY_REQUESTS_LIMIT, "requests"
    ))
    lines.append(_daily_usage_line(
        "Workers AI neurons/day", health.get("workers_ai_neurons"),
        WORKERS_AI_DAILY_NEURONS_LIMIT, "neurons"
    ))

    mega_used = health.get("mega_used_bytes")
    if isinstance(mega_used, (int, float)) and not isinstance(mega_used, bool) and mega_used >= 0:
        mega_percent = float(mega_used) * 100 / MEGA_WATCH_LIMIT_BYTES
        warning = "⚠️ " if mega_percent >= 70 else ""
        lines.append(
            f"{warning}Mega: {int(mega_used) / 1_000_000_000:.2f}/20 GB "
            f"({mega_percent:.1f}%)"
        )
    else:
        lines.append(
            "Mega: مصرف و فضای آزاد قابل‌خواندن نیست؛ دسترسی quota حساب در digest وجود ندارد."
        )

    failures = state.get("workflow_failures")
    if not isinstance(failures, dict):
        failures = {}
    labels = (
        ("termux", "Termux"),
        ("daily_queue", "Daily queue"),
        ("mob_x", "Mob X"),
        ("deploy", "Deploy"),
    )
    values = []
    for key, label in labels:
        count = failures.get(key)
        rendered = str(count) if type(count) is int and count >= 0 else "نامشخص"
        values.append(f"{label}={rendered}")
    lines.append("خطای پیاپی workflowها: " + " | ".join(values))
    lines.append(
        "در صورت قابل‌سنجش شدن سقف ۷۰٪، فقط log/refresh غیرضروری کاهش می‌یابد؛ صف، dedupe و ارسال هرگز محدود نمی‌شوند. "
        "چون مجموع‌های روزانه در runtime در دسترس نیستند، trigger خودکار هنوز فعال نشده است."
    )
    return lines


def render_daily_digest(state: dict[str, Any]) -> str:
    counts = state.get("counts") if isinstance(state.get("counts"), dict) else {}
    successful = int(counts.get("success", 0) or 0) + int(counts.get("ai_success", 0) or 0)
    errors = int(counts.get("error", 0) or 0) + int(counts.get("ai_error", 0) or 0)
    info = int(counts.get("info", 0) or 0)
    start = str(state.get("window_started_at") or "نامشخص").replace("T", " ").replace("Z", " UTC")
    end = str(state.get("window_ends_at") or "نامشخص").replace("T", " ").replace("Z", " UTC")
    header = [
        "🧠 اعلامیهٔ روزانهٔ مغز Rubika-Agent",
        f"🕒 بازهٔ ۲۴ ساعته: {start} تا {end}",
        f"✅ موفقیت‌ها: {successful} | ❌ خطاها: {errors} | ℹ️ اطلاعیه‌ها: {info}",
        "━━━━━━━━━━━━━━━━━━",
    ]

    health_lines = _health_section_lines(state)
    events = state.get("events") if isinstance(state.get("events"), list) else []
    event_lines: list[str] = []
    for event in events:
        if not isinstance(event, dict):
            continue
        category = str(event.get("category") or "info")
        icon = {
            "success": "✅",
            "ai_success": "🤖✅",
            "error": "❌",
            "ai_error": "🤖❌",
            "info": "ℹ️",
        }.get(category, "ℹ️")
        at = str(event.get("occurred_at") or "")[:16].replace("T", " ")
        source = _sanitize_text(event.get("source"), 50)
        title = _sanitize_text(event.get("title"), 140)
        detail = _sanitize_text(event.get("detail"), 220)
        row = f"{icon} {at} · {source}: {title}"
        if detail and detail != title:
            row += f"\n   {detail}"
        event_lines.append(row)

    total_events = max(0, int(state.get("total_event_count", len(event_lines)) or 0))
    omitted = max(0, total_events - len(event_lines))
    note = "این پیام طی بازه ویرایش می‌شود؛ پس از پایان ۲۴ ساعت، بازه و پیام تازه‌ای آغاز می‌شود."

    def build() -> str:
        rows = list(header)
        rows.append("🩺 پایش سلامت (فقط‌خواندنی)")
        rows.extend(health_lines)
        rows.append("━━━━━━━━━━━━━━━━━━")
        rows.extend(event_lines)
        if omitted:
            rows.append(f"… {omitted} رویداد قدیمی‌تر در سوابق همین بازه نگهداری می‌شود.")
        elif not event_lines:
            rows.append("هنوز رویدادی ثبت نشده؛ این پیام با رخدادهای جدید ویرایش می‌شود.")
        rows.append(note)
        return "\n".join(rows)

    rendered = build()
    while len(rendered) > DIGEST_MAX_CHARS and event_lines:
        event_lines.pop(0)
        omitted += 1
        rendered = build()

    if len(rendered) > DIGEST_MAX_CHARS:
        return rendered[:DIGEST_MAX_CHARS]
    return rendered


def _commit_digest(
    *,
    window_id: str,
    lock_token: str,
    message_id: str | None,
    message_body: str,
    message_creation_uncertain: bool,
) -> bool:
    result = _worker_post(
        "/api/brain/owner-digest/commit",
        {
            "window_id": window_id,
            "lock_token": lock_token,
            "message_id": message_id,
            "message_body": message_body[:3800],
            "message_creation_uncertain": message_creation_uncertain,
        },
    )
    return result.get("ok") is True


def refresh_daily_digest() -> dict[str, Any]:
    """Refresh the current Rubika message, without creating a new event."""
    token = os.getenv("RUBIKA_TOKEN", "").strip()
    owner_id = os.getenv("RUBIKA_OWNER_CHAT_ID", "").strip()
    if not token or not owner_id:
        return {"sent": False, "reason": "owner_notification_not_configured"}

    try:
        bot = _make_rubika_bot(token)
    except Exception as exc:
        return {
            "sent": False,
            "reason": "rubika_client_" + type(exc).__name__,
        }

    workflow_failures = collect_workflow_failures()
    for source in ("termux", "daily_queue", "mob_x"):
        consecutive = workflow_failures.get(source) if isinstance(workflow_failures, dict) else None
        if type(consecutive) is int and 0 <= consecutive <= 100:
            try:
                _worker_post(
                    "/api/brain/owner-digest/failure-alert",
                    {"source": source, "consecutive_failures": consecutive},
                )
            except Exception:
                # Keep the existing digest refresh alive; the next scheduled refresh retries
                # this source without creating an additional Rubika message.
                pass

    for attempt in range(DIGEST_CLAIM_ATTEMPTS):
        try:
            claim = _worker_post("/api/brain/owner-digest/claim", {})
        except Exception as exc:
            return {"sent": False, "reason": _sanitize_text(exc, 90) or "digest_claim_failed"}

        if claim.get("claimed") is not True:
            if attempt + 1 < DIGEST_CLAIM_ATTEMPTS:
                time.sleep(DIGEST_CLAIM_DELAY_SECONDS)
                continue
            return {"sent": False, "reason": "digest_update_busy"}

        lock_token = str(claim.get("lock_token") or "")
        state = claim.get("state") if isinstance(claim.get("state"), dict) else {}
        window_id = str(state.get("window_id") or "")
        old_message_id = state.get("message_id")
        old_message_id = str(old_message_id) if old_message_id else None
        old_body = str(state.get("message_body") or "")
        uncertain = state.get("message_creation_uncertain") is True
        state["workflow_failures"] = workflow_failures
        new_body = render_daily_digest(state)

        if not window_id or not lock_token:
            return {"sent": False, "reason": "digest_claim_response_invalid"}

        if not old_message_id and uncertain:
            try:
                _commit_digest(
                    window_id=window_id,
                    lock_token=lock_token,
                    message_id=None,
                    message_body=old_body,
                    message_creation_uncertain=True,
                )
            except Exception:
                pass
            return {"sent": False, "reason": "digest_message_creation_uncertain"}

        try:
            if old_message_id and new_body == old_body:
                _commit_digest(
                    window_id=window_id,
                    lock_token=lock_token,
                    message_id=old_message_id,
                    message_body=old_body,
                    message_creation_uncertain=False,
                )
                return {"sent": True, "updated": False, "message_id": old_message_id}

            if old_message_id:
                edit = getattr(bot, "edit_message_text", None)
                if not callable(edit):
                    _commit_digest(
                        window_id=window_id,
                        lock_token=lock_token,
                        message_id=old_message_id,
                        message_body=old_body,
                        message_creation_uncertain=False,
                    )
                    return {"sent": False, "reason": "rubika_edit_message_unavailable"}

                raw = edit(chat_id=owner_id, message_id=old_message_id, text=new_body)
                if not _rubika_ok(raw):
                    diagnostic = _response_diagnostic(raw, [token, owner_id])
                    response = _parse_rubika_response(raw)
                    if response.get("status") == "INVALID_ACCESS":
                        # The API definitively rejected editing the recorded message.
                        # Create one replacement, then persist its ID so later runs edit
                        # that new message. Never retry a send with an ambiguous outcome.
                        try:
                            replacement_raw = bot.send_message(chat_id=owner_id, text=new_body)
                        except Exception:
                            try:
                                _commit_digest(
                                    window_id=window_id,
                                    lock_token=lock_token,
                                    message_id=None,
                                    message_body=new_body,
                                    message_creation_uncertain=True,
                                )
                            except Exception:
                                pass
                            return {
                                "sent": False,
                                "reason": "rubika_digest_replacement_send_uncertain",
                            }

                        if not _rubika_ok(replacement_raw):
                            replacement_response = _parse_rubika_response(replacement_raw)
                            replacement_status = replacement_response.get("status")
                            if replacement_status in {"INVALID_ACCESS", "ERROR", "FAILED"}:
                                _commit_digest(
                                    window_id=window_id,
                                    lock_token=lock_token,
                                    message_id=old_message_id,
                                    message_body=old_body,
                                    message_creation_uncertain=False,
                                )
                                return {
                                    "sent": False,
                                    "reason": "rubika_digest_replacement_rejected",
                                    "diagnostic": _response_diagnostic(replacement_raw, [token, owner_id]),
                                }
                            try:
                                _commit_digest(
                                    window_id=window_id,
                                    lock_token=lock_token,
                                    message_id=None,
                                    message_body=new_body,
                                    message_creation_uncertain=True,
                                )
                            except Exception:
                                pass
                            return {
                                "sent": False,
                                "reason": "rubika_digest_replacement_outcome_uncertain",
                                "diagnostic": _response_diagnostic(replacement_raw, [token, owner_id]),
                            }

                        replacement_id = _rubika_message_id(replacement_raw)
                        if not replacement_id:
                            try:
                                _commit_digest(
                                    window_id=window_id,
                                    lock_token=lock_token,
                                    message_id=None,
                                    message_body=new_body,
                                    message_creation_uncertain=True,
                                )
                            except Exception:
                                pass
                            return {
                                "sent": False,
                                "reason": "rubika_digest_replacement_message_id_missing",
                            }

                        try:
                            committed = _commit_digest(
                                window_id=window_id,
                                lock_token=lock_token,
                                message_id=replacement_id,
                                message_body=new_body,
                                message_creation_uncertain=False,
                            )
                        except Exception:
                            committed = False
                        if not committed:
                            try:
                                _commit_digest(
                                    window_id=window_id,
                                    lock_token=lock_token,
                                    message_id=None,
                                    message_body=new_body,
                                    message_creation_uncertain=True,
                                )
                            except Exception:
                                pass
                            return {
                                "sent": False,
                                "reason": "rubika_digest_replacement_commit_uncertain",
                            }
                        return {"sent": True, "replaced": True}

                    _commit_digest(
                        window_id=window_id,
                        lock_token=lock_token,
                        message_id=old_message_id,
                        message_body=old_body,
                        message_creation_uncertain=False,
                    )
                    return {
                        "sent": False,
                        "reason": "rubika_digest_edit_rejected",
                        "diagnostic": diagnostic,
                    }

                _commit_digest(
                    window_id=window_id,
                    lock_token=lock_token,
                    message_id=old_message_id,
                    message_body=new_body,
                    message_creation_uncertain=False,
                )
                return {"sent": True, "updated": True, "message_id": old_message_id}

            raw = bot.send_message(chat_id=owner_id, text=new_body)
            if not _rubika_ok(raw):
                _commit_digest(
                    window_id=window_id,
                    lock_token=lock_token,
                    message_id=None,
                    message_body="",
                    message_creation_uncertain=False,
                )
                return {
                    "sent": False,
                    "reason": "rubika_digest_send_rejected",
                    "diagnostic": _response_diagnostic(raw, [token, owner_id]),
                }

            message_id = _rubika_message_id(raw)
            if not message_id:
                # A success response without an ID is ambiguous. Never create duplicates
                # automatically; keep the window blocked until it expires/manual recovery.
                _commit_digest(
                    window_id=window_id,
                    lock_token=lock_token,
                    message_id=None,
                    message_body=new_body,
                    message_creation_uncertain=True,
                )
                return {"sent": False, "reason": "rubika_digest_message_id_missing"}

            _commit_digest(
                window_id=window_id,
                lock_token=lock_token,
                message_id=message_id,
                message_body=new_body,
                message_creation_uncertain=False,
            )
            return {"sent": True, "created": True, "message_id": message_id}

        except Exception as exc:
            # For sends, a transport error can be ambiguous; do not resend and duplicate.
            if not old_message_id:
                try:
                    _commit_digest(
                        window_id=window_id,
                        lock_token=lock_token,
                        message_id=None,
                        message_body=old_body,
                        message_creation_uncertain=True,
                    )
                except Exception:
                    pass
            else:
                try:
                    _commit_digest(
                        window_id=window_id,
                        lock_token=lock_token,
                        message_id=old_message_id,
                        message_body=old_body,
                        message_creation_uncertain=False,
                    )
                except Exception:
                    pass
            return {"sent": False, "reason": "rubika_digest_" + type(exc).__name__}

    return {"sent": False, "reason": "digest_update_busy"}


def send_tiktok_owner_review_notifications(cloud: Any) -> dict[str, Any]:
    """Claim at most five daily review rows and send a links-only private message."""
    token = os.getenv("RUBIKA_TOKEN", "").strip()
    owner_id = os.getenv("RUBIKA_OWNER_CHAT_ID", "").strip()
    if not token or not owner_id:
        return {"sent": False, "reason": "owner_review_notification_not_configured"}
    try:
        items = cloud.claim_tiktok_owner_review_notifications()
    except Exception as exc:
        return {"sent": False, "reason": "owner_review_claim_" + type(exc).__name__}
    if not items:
        return {"sent": True, "sent_count": 0}

    rendered: list[str] = []
    for item in items[:5]:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        parsed = urlparse(url)
        if (
            parsed.scheme != "https"
            or parsed.hostname not in {"www.tiktok.com", "tiktok.com"}
            or not re.fullmatch(r"/@[A-Za-z0-9._]{2,24}/video/[0-9]{10,25}", parsed.path)
        ):
            continue
        handle = re.search(r"/@([A-Za-z0-9._]{2,24})/video/", parsed.path)
        if not handle:
            continue
        caption = re.sub(r"[\r\n\t]+", " ", str(item.get("caption") or ""))[:110]
        caption = re.sub(r"[*_\[\]]", "", caption).strip()
        reason = str(item.get("reason") or "")
        probability = item.get("music_probability")
        if reason == "music_probability_ambiguous" and type(probability) in {int, float}:
            localized_probability = format(float(probability), ".2f").replace(".", "٫").translate(
                str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
            )
            reason_fa = "موسیقی نامشخص (" + localized_probability + ")"
        elif reason == "edit_signal_not_found_by_brain":
            reason_fa = "نشانهٔ ادیت پیدا نشد"
        else:
            continue
        rendered.append(
            "@" + handle.group(1) + "\n" +
            (caption if caption else "بدون کپشن") + "\n" +
            reason_fa + "\n" + url
        )
    if not rendered:
        return {"sent": False, "reason": "owner_review_notification_items_invalid", "claimed_count": len(items)}

    message = "بازبینی مالک — فقط لینک‌ها\n\n" + "\n\n".join(rendered)
    try:
        bot = _make_rubika_bot(token)
        raw = bot.send_message(chat_id=owner_id, text=message)
    except Exception as exc:
        # The claim is already persisted; do not automatically send a duplicate after
        # an ambiguous transport outcome. The owner can still inspect the review list.
        return {"sent": False, "reason": "owner_review_rubika_" + type(exc).__name__}
    if not _rubika_ok(raw):
        return {"sent": False, "reason": "owner_review_rubika_rejected"}
    return {"sent": True, "sent_count": len(rendered), "claimed_count": len(items)}


def send_owner_notification(
    message: str,
    *,
    category: str | None = None,
    source: str = "automation",
) -> dict[str, Any]:
    """Append an event, then create/edit the single owner digest message."""
    token = os.getenv("RUBIKA_TOKEN", "").strip()
    owner_id = os.getenv("RUBIKA_OWNER_CHAT_ID", "").strip()
    content = _sanitize_text(message, 1200)
    if not token or not owner_id or not content:
        return {"sent": False, "reason": "owner_notification_not_configured"}

    picked_category = category or _infer_category(content)
    if picked_category not in {"info", "success", "error", "ai_success", "ai_error"}:
        picked_category = "info"
    title, _, detail = content.partition("\n")
    title = _sanitize_text(title, 180) or "Automation event"
    detail = _sanitize_text(detail or content, 600)

    try:
        _worker_post(
            "/api/brain/owner-digest/events",
            {
                "category": picked_category,
                "source": re.sub(r"[^A-Za-z0-9_.:-]", "_", source)[:64] or "automation",
                "title": title,
                "detail": detail,
            },
        )
    except Exception as exc:
        return {
            "sent": False,
            "reason": _sanitize_text(exc, 90) or "owner_digest_event_write_failed",
        }

    return refresh_daily_digest()


def queue_inventory_lines(counts: dict[str, int] | None) -> str:
    counts = counts or {}

    def get(key: str) -> int:
        value = counts.get(key, 0)
        return value if type(value) is int and value >= 0 else 0

    return (
        "📦 وضعیت صف: "
        f"در انتظار {get('queued')} | در حال پردازش {get('processing')} | "
        f"ارسال‌شده {get('sent')} | ناموفق {get('failed')} | "
        f"نامشخص {get('uncertain')} | ردشده {get('skipped')}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--event",
        choices=("workflow_failed", "queue_intake", "daily_digest_start", "digest_refresh", "success", "test"),
        default="test",
    )
    parser.add_argument("--message", default="")
    parser.add_argument("--workflow", default="Rubika-Agent automation")
    parser.add_argument("--reason", default="unknown_error")
    parser.add_argument("--detail", default="")
    args = parser.parse_args()

    if args.event == "digest_refresh":
        result = refresh_daily_digest()
    else:
        if args.message.strip():
            message = args.message.strip()
        elif args.event == "workflow_failed":
            reason = re.sub(r"[^A-Za-z0-9_-]", "", args.reason)[:80] or "unknown_error"
            detail = _sanitize_text(args.detail, 230) if args.detail.strip() else ""
            message = "\n".join([
                "🚨 هشدار عامل روبیکا",
                f"گردش‌کار: {args.workflow[:100]}",
                f"کد خطا: {reason}",
                f"error_detail: {detail}" if detail else "جزئیات محرمانه در این اعلان درج نشده است.",
            ])
        elif args.event == "queue_intake":
            message = "📥 دریافت فهرست جدید انجام شد."
        elif args.event == "daily_digest_start":
            message = "📌 بازهٔ تازهٔ گزارش روزانه آغاز شد؛ رخدادهای ۲۴ ساعت آینده در همین پیام جمع می‌شوند."
        elif args.event == "success":
            message = "✅ " + args.workflow[:150] + " با موفقیت انجام شد."
        else:
            message = "ℹ️ آزمایش مسیر اعلان روزانهٔ مالک."
        category = {
            "workflow_failed": "error",
            "queue_intake": "info",
            "daily_digest_start": "info",
            "success": "success",
            "test": "info",
        }[args.event]
        source = re.sub(r"[^A-Za-z0-9_.:-]", "_", args.workflow)[:64] or "automation"
        result = send_owner_notification(message, category=category, source=source)

    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0 if result.get("sent") or result.get("reason") == "owner_notification_not_configured" else 1


if __name__ == "__main__":
    raise SystemExit(main())
