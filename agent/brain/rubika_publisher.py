"""Media-type-aware Rubka publisher with safe Markdown metadata for captions.

The pinned Rubka package supports Markdown-to-Rubika metadata parsing, but its
high-level media methods strictly index the response's data.message_id field.
All media types therefore upload once and call sendFile directly, preserving
the raw response for the guarded receipt parser. Formatted captions include
the parsed metadata payload; plain captions retain their plain text.
"""
from __future__ import annotations

import hmac
import os
import re
from pathlib import Path
from typing import Any

from agent.brain import test_channel
from agent.brain.delivery import RubikaNotSentError


MARKDOWN_SIGNAL = re.compile(r"\*\*.+?\*\*|__(.+?)__|--(.+?)--|~~(.+?)~~|\|\|.+?\|\||`.+?`|^>.+?$", re.MULTILINE | re.DOTALL)




class RubikaDestinationGuardError(ValueError):
    code = "rubika_destination_not_test_channel"


_MAIN_GATE_ENV_NAMES = (
    "RUBIKA_AGENT_MOB_X_NEWS_MAIN_CHANNEL_GATE",
    "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE",
)


def _mob_main_destination_allowed(destination: str) -> bool:
    """MAIN needs one exact open gate (Mob X news or TikTok edit queue), the separate MAIN secret, and never the TEST pin."""
    if not any(os.getenv(name, "") == "open" for name in _MAIN_GATE_ENV_NAMES):
        return False
    main = str(os.getenv("RUBIKA_MAIN_CHANNEL_GUID", "") or "").strip()
    if not main or test_channel.is_test_channel_guid(main):
        return False
    return hmac.compare_digest(destination.encode("utf-8"), main.encode("utf-8"))


def assert_test_channel_destination(channel_guid: str) -> str:
    """TEST is always allowed; MAIN only through the Mob X gate (name kept for compatibility)."""
    destination = str(channel_guid or "").strip()
    if test_channel.is_test_channel_guid(destination):
        return destination
    if destination and _mob_main_destination_allowed(destination):
        return destination
    raise RubikaDestinationGuardError("rubika_destination_not_test_channel")


def _escape_source_markup(value: str) -> str:
    """Prevent source-caption text from injecting formatting metadata."""
    for marker in ("**", "__", "~~", "||"):
        value = value.replace(marker, marker[0] + "\u200b" + marker[1])
    value = value.replace("`", "ˋ").replace("$", "＄")
    return re.sub(r"(?m)^>", "›", value)


def _decorate_official_mob_caption(caption: str) -> str:
    """Bold only the translated Persian body in official Mob news captions."""
    lines = caption.splitlines()
    if not lines or lines[0].strip() != "🎮 ماب انترتینمنت پستی منتشر کرد و گفت:":
        return caption

    translation_index = next(
        (i for i, line in enumerate(lines) if line.strip() == "📝 ترجمه فارسی:"),
        -1,
    )
    if translation_index < 0:
        return caption

    source_lines = lines[2:translation_index]
    while source_lines and not source_lines[0].strip():
        source_lines.pop(0)
    while source_lines and not source_lines[-1].strip():
        source_lines.pop()
    translation_lines = lines[translation_index + 1:]
    while translation_lines and not translation_lines[0].strip():
        translation_lines.pop(0)

    # Keep the source and both labels unformatted. Source-provided markup is
    # escaped so an official post cannot inject bold/quote/spoiler metadata.
    safe_source = [_escape_source_markup(line) for line in source_lines]
    safe_translation = [_escape_source_markup(line) for line in translation_lines]
    output = ["🎮 ماب انترتینمنت پستی منتشر کرد و گفت:", ""]
    output.extend(safe_source)
    output.extend(["", "📝 ترجمه فارسی:"])
    translated_body = "\n".join(safe_translation).strip()
    if translated_body:
        output.append("**" + translated_body + "**")
    return "\n".join(output)

def _parse_formatted_caption(caption: str) -> dict[str, Any] | None:
    """Return a valid Rubika metadata payload only when the caption uses markup."""
    if not caption or not MARKDOWN_SIGNAL.search(caption):
        return None
    from rubka.metadata import Track_parsed

    parsed = Track_parsed().parse(caption, parse_mode="MARKDOWN")
    if not isinstance(parsed, dict) or not isinstance(parsed.get("text"), str):
        raise RuntimeError("rubka_caption_parse_failed")
    metadata = parsed.get("metadata")
    if not isinstance(metadata, dict) or not isinstance(metadata.get("meta_data_parts"), list):
        raise RuntimeError("rubka_caption_metadata_missing")
    parts = metadata["meta_data_parts"]
    if not parts or any(not isinstance(part, dict) for part in parts):
        raise RuntimeError("rubka_caption_metadata_invalid")
    text = parsed["text"]
    if not text.strip() or len(text) > 3800:
        raise ValueError("rubka_caption_text_out_of_range")
    return {"text": text, "metadata": metadata}


class RubikaPublisher:
    def __init__(self, token: str, channel_guid: str, *, bot_factory: Any | None = None) -> None:
        if not token.strip():
            raise ValueError("missing_RUBIKA_TOKEN")
        if not channel_guid.strip():
            raise ValueError("missing_RUBIKA_CHANNEL_GUID")
        self.channel_guid = channel_guid.strip()
        if bot_factory is None:
            from rubka import Bot
            from agent.common.rubika_route import install_requests_bridge
            install_requests_bridge()
            bot_factory = Bot
        self.bot = bot_factory(token=token, timeout=30, show_progress=True)

    def _send_uploaded_media(
        self,
        path: Path,
        media_type: str,
        text: str | None,
        metadata: dict[str, Any] | None = None,
    ) -> Any:
        """Send once through the raw API to preserve all supported response shapes."""
        assert_test_channel_destination(self.channel_guid)
        post = getattr(self.bot, "_post", None)
        get_upload_url = getattr(self.bot, "get_upload_url", None)
        upload_media_file = getattr(self.bot, "upload_media_file", None)
        if not callable(post) or not callable(get_upload_url) or not callable(upload_media_file):
            raise RuntimeError("rubka_formatted_media_api_unavailable")

        rubka_type = {"image": "Image", "video": "Video", "audio": "File"}.get(media_type)
        if rubka_type is None:
            raise ValueError("unsupported_media_type")
        try:
            upload_url = get_upload_url(rubka_type)
            if not isinstance(upload_url, str) or not upload_url.startswith("https://"):
                raise RuntimeError("rubka_media_upload_url_invalid")
            file_id = upload_media_file(upload_url, path.name, path)
            if not isinstance(file_id, str) or not file_id.strip():
                raise RuntimeError("rubka_media_upload_receipt_missing")
        except Exception as exc:
            # sendFile has not been called yet: nothing was posted.
            raise RubikaNotSentError(str(exc)) from exc

        payload = {
            "chat_id": self.channel_guid,
            "file_id": file_id,
            "text": text,
            "disable_notification": False,
            "chat_keypad_type": "None",
        }
        if metadata is not None:
            payload["metadata"] = metadata
        # Deliberately send once: never retry an ambiguous media send and duplicate it.
        return post("sendFile", payload)

    def _send_formatted_media(self, path: Path, media_type: str, caption: dict[str, Any]) -> Any:
        return self._send_uploaded_media(
            path, media_type, caption["text"], metadata=caption["metadata"]
        )

    def send_media(self, path: str | Path, media_type: str, caption: str | None = None) -> Any:
        assert_test_channel_destination(self.channel_guid)
        local_path = Path(path)
        if not local_path.is_file() or local_path.stat().st_size <= 0:
            raise ValueError("media_file_missing_or_empty")
        if media_type not in {"image", "video", "audio"}:
            if media_type == "carousel":
                raise ValueError("carousel_requires_itemized_uploads")
            raise ValueError("unsupported_media_type")

        outgoing_caption = _decorate_official_mob_caption(caption or "")
        formatted_caption = _parse_formatted_caption(outgoing_caption)
        if formatted_caption is not None:
            return self._send_formatted_media(local_path, media_type, formatted_caption)

        # Bypass Rubka's strict resp["data"]["message_id"] indexing. The raw
        # response is parsed by delivery.py, which keeps missing receipts uncertain.
        return self._send_uploaded_media(local_path, media_type, caption or None)
