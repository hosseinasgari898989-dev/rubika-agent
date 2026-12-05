"""Run one explicitly confirmed Mob X link to durable pending-review state.

No channel publishing occurs in this module. It uses the existing Worker/D1,
translation ledger, public metadata mirrors and MEGA storage wrapper.
"""
from __future__ import annotations

import argparse
import ipaddress
import math
import json
import mimetypes
import os
import re
import socket
import subprocess
import shutil
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlsplit

import requests

from agent.brain import speech_gate
from agent.brain.cloud_state import CloudState
from agent.brain.mob_x_identity import mob_x_identity_aliases, normalize_mob_x_external_id
from agent.brain.inspector import inspect_media
from agent.brain.models import Candidate
from agent.brain.mob_translation import translate_to_persian
from agent.brain.mob_x_caption import build_mob_x_caption, clean_caption
from scripts import subtitle_pipeline
from agent.brain.official import evaluate_official_media
from agent.brain.pipeline import StagedMedia
from agent.storage.mega import MegaStorage, sha256_file
from agent.storage.router import wrap_storage
from agent.brain.failed_media import preserve_failed_media
from agent.brain.mob_x_rubika import (
    upload_preview_media, send_owner_preview, send_owner_translation_failure,
    send_owner_worker_request_failure,
)

MAX_MEDIA_BYTES = 100 * 1024 * 1024
MAX_VIDEO_SECONDS = 600
TIMEOUT = 20
WORKER_REQUEST_ATTEMPTS = 3
WORKER_RETRY_BACKOFF_SECONDS = (2, 5)
HANDLE = "mobgamesstudios"
MEDIA_HOSTS = {"pbs.twimg.com", "video.twimg.com"}


def _safe_exception_message(exc: BaseException) -> str:
    """Return a short exception message safe for logs and the owner's private notification."""
    rendered = str(exc or "")
    for name, value in os.environ.items():
        upper_name = name.upper()
        if value and len(value) >= 4 and any(
            marker in upper_name for marker in ("TOKEN", "SECRET", "PASSWORD", "API_KEY", "COOKIE", "CREDENTIAL", "OWNER_CHAT_ID")
        ):
            rendered = rendered.replace(value, "[REDACTED]")
    rendered = re.sub(r"https?://\S+", "[URL omitted]", rendered, flags=re.IGNORECASE)
    rendered = re.sub(
        r"(?i)\b(?:token|password|secret|authorization|cookie|api[_-]?key)\s*[:=]\s*\S+",
        "[REDACTED]",
        rendered,
    )
    rendered = re.sub(r"\b[A-Za-z0-9_-]{32,}\b", "[REDACTED]", rendered)
    rendered = re.sub(r"[\x00-\x1f\x7f]+", " ", rendered)
    return " ".join(rendered.split()).strip()[:150]


ASR_QUALITY_WARNING_CODES = {
    "low_cue_coverage", "long_cue_duration",
    "low_cue_coverage_and_long_cue_duration",
}


def _safe_asr_diagnostics(value: object) -> dict[str, Any]:
    """Whitelist bounded numeric ASR diagnostics; never pass through cue text."""
    source = value if isinstance(value, dict) else {}

    def nonnegative_int(key: str) -> int:
        try:
            return max(0, int(source.get(key) or 0))
        except (TypeError, ValueError, OverflowError):
            return 0

    def safe_ranges(value: object, width: int = 2) -> list[list[int | None]]:
        ranges = []
        if not isinstance(value, list):
            return ranges
        for entry in value[:200]:
            if not isinstance(entry, (list, tuple)) or len(entry) != width:
                continue
            row = []
            valid = True
            for item in entry:
                if item is None and width == 2:
                    row.append(None)
                    continue
                try:
                    number = int(item)
                except (TypeError, ValueError, OverflowError):
                    valid = False
                    break
                row.append(max(0, number))
            if valid:
                ranges.append(row)
        return ranges

    def safe_gaps(value: object) -> list[list[int]]:
        gaps = []
        if not isinstance(value, list):
            return gaps
        for entry in value[:200]:
            if not isinstance(entry, (list, tuple)) or len(entry) != 3:
                continue
            try:
                start_ms, end_ms, gap_ms = (int(item) for item in entry)
            except (TypeError, ValueError, OverflowError):
                continue
            start_ms, end_ms = max(0, start_ms), max(0, end_ms)
            actual_gap = end_ms - start_ms
            if actual_gap > 3000 and gap_ms >= 0:
                gaps.append([start_ms, end_ms, actual_gap])
        return gaps

    try:
        coverage = float(source.get("asr_cue_coverage_ratio") or 0.0)
        if not math.isfinite(coverage):
            coverage = 0.0
    except (TypeError, ValueError, OverflowError):
        coverage = 0.0

    timeline = []
    raw_timeline = source.get("asr_timeline")
    if isinstance(raw_timeline, list):
        for entry in raw_timeline[:200]:
            if not isinstance(entry, (list, tuple)) or len(entry) != 3:
                continue
            try:
                start_ms, end_ms, char_count = (int(item) for item in entry)
            except (TypeError, ValueError, OverflowError):
                continue
            timeline.append([max(0, start_ms), max(0, end_ms), max(0, char_count)])

    warning = source.get("asr_quality_warning")
    if not isinstance(warning, str) or warning not in ASR_QUALITY_WARNING_CODES:
        warning = None

    allowed_drop_reasons = {
        "empty_segment_text", "missing_word_timing", "invalid_word_timing",
    }
    passes = []
    raw_passes = source.get("asr_passes")
    if isinstance(raw_passes, list):
        for item in raw_passes[:3]:
            if not isinstance(item, dict) or item.get("name") not in {"A", "B", "C"}:
                continue
            row = {"name": item["name"]}
            for key in ("raw_cues", "chars", "max_cue_ms", "dropped_duplicates",
                        "segments_before_word_timing_count", "segments_after_word_timing_count"):
                try:
                    row[key] = max(0, int(item.get(key) or 0))
                except (TypeError, ValueError, OverflowError):
                    row[key] = 0
            for key in ("coverage", "elapsed_seconds"):
                try:
                    number = float(item.get(key) or 0.0)
                    row[key] = round(number, 4 if key == "coverage" else 1) if math.isfinite(number) and number >= 0 else 0.0
                except (TypeError, ValueError, OverflowError):
                    row[key] = 0.0

            for key in (
                "segments_before_word_timing_ranges_ms",
                "segments_after_word_timing_ranges_ms",
            ):
                row[key] = safe_ranges(item.get(key))
            for key in (
                "segments_before_word_timing_ranges_truncated",
                "segments_after_word_timing_ranges_truncated",
            ):
                row[key] = item.get(key) is True

            dropped_rows = []
            raw_dropped = item.get("segments_dropped_word_timing")
            if isinstance(raw_dropped, list):
                for dropped in raw_dropped[:3]:
                    if not isinstance(dropped, dict):
                        continue
                    reason = dropped.get("reason")
                    if not isinstance(reason, str) or reason not in allowed_drop_reasons:
                        continue
                    try:
                        count = max(0, int(dropped.get("count") or 0))
                    except (TypeError, ValueError, OverflowError):
                        count = 0
                    dropped_rows.append({
                        "reason": reason,
                        "count": count,
                        "ranges_ms": safe_ranges(dropped.get("ranges_ms")),
                        "ranges_truncated": dropped.get("ranges_truncated") is True,
                    })
            row["segments_dropped_word_timing"] = dropped_rows
            row["cue_free_gaps_over_3s"] = safe_gaps(item.get("cue_free_gaps_over_3s"))
            row["cue_free_gaps_over_3s_truncated"] = item.get("cue_free_gaps_over_3s_truncated") is True
            passes.append(row)

    safe = {
        "asr_raw_cues": nonnegative_int("asr_raw_cues"),
        "asr_clean_cues": nonnegative_int("asr_clean_cues"),
        "asr_dropped_duplicates": nonnegative_int("asr_dropped_duplicates"),
        "asr_max_cue_ms": nonnegative_int("asr_max_cue_ms"),
        "asr_first_start_ms": nonnegative_int("asr_first_start_ms"),
        "asr_last_end_ms": nonnegative_int("asr_last_end_ms"),
        "asr_cue_coverage_ratio": round(max(0.0, coverage), 4),
        "non_speech_tags_removed": nonnegative_int("non_speech_tags_removed"),
        "asr_timeline": timeline,
        "asr_quality_warning": warning,
        "asr_passes": passes,
    }
    selected_pass = source.get("asr_selected_pass")
    if selected_pass in {"A", "B", "C"}:
        safe["asr_selected_pass"] = selected_pass
    try:
        chars_per_second = float(source.get("chars_per_speech_second"))
        if math.isfinite(chars_per_second) and 0 <= chars_per_second <= 1000000:
            safe["chars_per_speech_second"] = round(chars_per_second, 3)
    except (TypeError, ValueError, OverflowError):
        pass
    return safe

def _safe_subtitle_error_diagnostics(exc: BaseException) -> dict[str, Any]:
    """Whitelist ASR model metadata and numeric cue diagnostics from SubtitleError."""
    source = getattr(exc, "diagnostics", None)
    if not isinstance(source, dict):
        return {}
    diagnostic_keys = {
        "asr_raw_cues", "asr_clean_cues", "asr_dropped_duplicates",
        "asr_max_cue_ms", "asr_first_start_ms", "asr_last_end_ms",
        "asr_cue_coverage_ratio", "non_speech_tags_removed", "asr_timeline", "asr_quality_warning",
        "asr_passes", "asr_selected_pass", "chars_per_speech_second",
    }
    if not any(key in source for key in diagnostic_keys):
        return {}
    safe = _safe_asr_diagnostics(source)
    for key in ("asr_initial_model", "asr_model"):
        value = source.get(key)
        if value in {"medium", "small"}:
            safe[key] = value
    if source.get("asr_fallback_reason") == "medium_runtime_exceeded_15m":
        safe["asr_fallback_reason"] = "medium_runtime_exceeded_15m"
    for key in ("asr_elapsed_seconds", "asr_medium_elapsed_seconds", "asr_fallback_elapsed_seconds"):
        try:
            value = float(source.get(key) or 0)
            if math.isfinite(value) and 0 <= value <= 86400:
                safe[key] = round(value, 1)
        except (TypeError, ValueError, OverflowError):
            continue
    return safe


class MobXTestForcePreviewUploadFailure(RuntimeError):
    """Raised only when the owner explicitly enables the preview-failure test flag."""


class MobXLinkError(RuntimeError):
    def __init__(
        self, code: str, *, error_class: str | None = None, error_detail: str | None = None,
    ):
        super().__init__(code)
        self.code = code if re.fullmatch(r"[a-z0-9_-]{1,80}", code) else "mob_x_processing_failed"
        self.error_class = (
            error_class[:80]
            if isinstance(error_class, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,79}", error_class)
            else None
        )
        self.error_detail = str(error_detail or "")[:150] if error_detail is not None else None


def parse_official_link(value: str) -> tuple[str, str] | None:
    raw = str(value or "").strip()
    if not raw or len(raw) > 300 or any(ord(char) <= 32 or ord(char) == 127 for char in raw):
        return None
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return None
    allowed_hosts = {
        "x.com", "www.x.com", "mobile.x.com",
        "twitter.com", "www.twitter.com", "mobile.twitter.com",
    }
    # Exact netloc equality rejects userinfo, every explicit port (including :443),
    # suffix hosts such as x.com.evil.test, and trailing-dot host aliases.
    if (
        parsed.scheme.lower() != "https"
        or host not in allowed_hosts
        or parsed.netloc.lower() != host
    ):
        return None
    match = re.fullmatch(r"/mobgamesstudios/status/([0-9]{15,22})/?", parsed.path, re.I)
    if not match:
        return None
    external_id = match.group(1)
    return f"https://x.com/{HANDLE}/status/{external_id}", external_id


def build_owner_preview_caption(
    caption: str, media_type: str, subtitle_processing: dict[str, Any] | None,
) -> str:
    """Add video subtitle status to the private owner preview only."""
    if media_type != "video":
        return caption
    state = subtitle_processing if isinstance(subtitle_processing, dict) else {}
    if state.get("status") == "burned":
        try:
            cue_count = max(0, int(state.get("cues") or 0))
        except (TypeError, ValueError):
            cue_count = 0
        status_line = f"زیرنویس فارسی: دارد ({cue_count} خط)"
        if state.get("asr_fallback_reason") == "medium_runtime_exceeded_15m":
            status_line += "\nمدل زیرنویس به small برگشت؛ اجرای medium بیش از ۱۵ دقیقه طول کشید."
    elif state.get("status") == "failed":
        reason = re.sub(r"[^a-z0-9_]", "", str(state.get("reason") or "unknown").lower())[:60] or "unknown"
        status_line = (
            f"⚠️ زیرنویس ناموفق ({reason}): ویدیوی اصلی بدون زیرنویس آماده است؛ "
            "انتشار با تصمیم شما."
        )
    elif state.get("status") == "skipped_no_detectable_speech":
        status_line = "بدون زیرنویس: گفتار تشخیص داده نشد (no_cues)"
    else:
        status_line = "بدون زیرنویس: ویدیو گفتار ندارد"
    base = str(caption or "").rstrip()
    return f"{base}\n\n{status_line}" if base else status_line


def run_video_speech_gate(path: str | Path, inspection: Any) -> dict:
    """Classify speech before a video can be staged; ASR failure never bypasses the gate."""
    probe = {
        "format": {"duration": float(inspection.duration_seconds or 0)},
        "streams": [{"codec_type": "video"}],
    }
    segments = []
    language = None
    language_probability = 0.0
    if inspection.has_audio:
        probe["streams"].append({"codec_type": "audio"})
    try:
        if inspection.has_audio:
            segments, language, language_probability = speech_gate.transcribe(
                str(path), model_size="small",
            )
        result = speech_gate.evaluate(probe, segments, language, language_probability)
    except Exception as exc:
        error_class = type(exc).__name__
        error_detail = _safe_exception_message(exc)
        print(json.dumps({
            "event": "mob_x_speech_gate_failed",
            "error_code": "mob_x_speech_gate_failed",
            "error_class": error_class,
            "error_detail": error_detail,
        }, ensure_ascii=False, sort_keys=True))
        raise MobXLinkError(
            "mob_x_speech_gate_failed", error_class=error_class, error_detail=error_detail,
        ) from None
    return {
        "decision": result.decision,
        "reason": result.reason,
        "speech_seconds": round(float(result.speech_seconds), 3),
        "speech_ratio": round(float(result.speech_ratio), 4),
        "language": result.language,
        "language_prob": round(float(result.language_prob), 4),
    }


def author_is_official(value: object) -> bool:
    if isinstance(value, dict):
        value = value.get("screen_name") or value.get("username") or value.get("user_screen_name") or value.get("handle")
    return str(value or "").strip().lstrip("@").casefold() == HANDLE


def _fxtwitter(payload: dict, external_id: str) -> dict:
    post = payload.get("tweet") or payload.get("status")
    if not isinstance(post, dict):
        raise MobXLinkError("mob_x_metadata_shape_invalid")
    if not author_is_official(post.get("author") or post.get("user") or post.get("screen_name")):
        raise MobXLinkError("mob_x_author_mismatch")
    actual_id = post.get("id") or post.get("tweetID") or post.get("rest_id")
    if str(actual_id or "") != external_id:
        raise MobXLinkError("mob_x_post_id_mismatch")
    media = post.get("media") if isinstance(post.get("media"), dict) else {}
    rows = []
    for key in ("all", "videos", "photos", "images"):
        rows.extend(row for row in media.get(key, []) if isinstance(row, dict))
    return {
        "provider": "fxtwitter", "external_id": external_id,
        "text": post.get("text") or post.get("full_text") or post.get("caption") or "",
        "title": post.get("title") or "",
        "published_at": post.get("created_at") or post.get("date") or post.get("published_at"),
        "media": rows, "media_url_list": [],
    }


def _vxtwitter(payload: dict, external_id: str) -> dict:
    author = payload.get("user_screen_name") or payload.get("screen_name") or payload.get("username") or payload.get("author")
    if not author_is_official(author):
        raise MobXLinkError("mob_x_author_mismatch")
    actual_id = payload.get("tweetID") or payload.get("id") or payload.get("rest_id")
    if str(actual_id or "") != external_id:
        raise MobXLinkError("mob_x_post_id_mismatch")
    media = payload.get("media_extended")
    rows = [row for row in media if isinstance(row, dict)] if isinstance(media, list) else []
    urls = payload.get("mediaURLs")
    urls = [str(item) for item in urls if isinstance(item, str)] if isinstance(urls, list) else []
    return {
        "provider": "vxtwitter", "external_id": external_id,
        "text": payload.get("text") or payload.get("tweet") or payload.get("description") or "",
        "title": payload.get("title") or "",
        "published_at": payload.get("date") or payload.get("created_at") or payload.get("date_epoch"),
        "media": rows, "media_url_list": urls,
    }


def _fetch_provider(session: requests.Session, provider: str, external_id: str, timeout: int = TIMEOUT):
    if provider == "fxtwitter":
        endpoint = f"https://api.fxtwitter.com/{HANDLE}/status/{external_id}"
        parser = _fxtwitter
    else:
        endpoint = f"https://api.vxtwitter.com/Twitter/status/{external_id}"
        parser = _vxtwitter
    summary = {
        "provider": provider, "http_status": None, "author_verified": False,
        "id_verified": False, "json_valid": False, "media_count": 0, "error_code": None,
    }
    try:
        response = session.get(
            endpoint, headers={"Accept": "application/json", "User-Agent": "RubikaAgent-MobXLink/1.0"},
            timeout=timeout, allow_redirects=False,
        )
        summary["http_status"] = response.status_code
        if response.status_code != 200:
            summary["error_code"] = f"mob_x_metadata_http_{response.status_code}"
            return None, summary
        try:
            payload = response.json()
        except (ValueError, TypeError):
            summary["error_code"] = "mob_x_metadata_invalid_json"
            return None, summary
        if not isinstance(payload, dict):
            summary["error_code"] = "mob_x_metadata_invalid_json"
            return None, summary
        summary["json_valid"] = True
        try:
            post = parser(payload, external_id)
        except MobXLinkError as exc:
            summary["error_code"] = exc.code
            return None, summary
        summary.update(author_verified=True, id_verified=True, media_count=len(post["media"]) + len(post["media_url_list"]))
        return post, summary
    except requests.RequestException:
        summary["error_code"] = "mob_x_metadata_request_failed"
        return None, summary


def probe_public_sources(external_id: str, *, session: requests.Session | None = None) -> dict:
    if not re.fullmatch(r"[0-9]{15,22}", external_id):
        raise MobXLinkError("invalid_external_id")
    session = session or requests.Session()
    results, usable = [], []
    for provider in ("fxtwitter", "vxtwitter"):
        post, summary = _fetch_provider(session, provider, external_id, timeout=10)
        results.append(summary)
        if post is not None:
            usable.append(provider)
    return {
        "mode": "read_only_public_api_probe", "external_id_tail": external_id[-6:],
        "api_keys_used": False, "media_downloaded": False, "publishing_attempted": False,
        "results": results, "usable_sources": usable, "available": bool(usable),
    }


def _x_cli_public_post(external_id: str, binary: str) -> dict:
    """Read one official post with the pinned, guest-only x-cli binary."""
    if not re.fullmatch(r"[0-9]{15,22}", external_id):
        raise MobXLinkError("invalid_external_id")
    if not binary or not Path(binary).is_file():
        raise MobXLinkError("mob_x_x_cli_unavailable")

    with tempfile.TemporaryDirectory(prefix="mob-x-x-cli-guest-") as temporary:
        root = Path(temporary)
        home = root / "home"
        config_dir = root / "config"
        data_dir = root / "data"
        cache_dir = root / "cache"
        for directory in (home, config_dir, data_dir, cache_dir):
            directory.mkdir(parents=True, exist_ok=True)

        # Do not inherit runner environment variables, HOME, XDG config, or any
        # account/session credentials. x-cli gets a fresh guest-only data root.
        child_env = {
            "PATH": os.defpath,
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(config_dir),
            "XDG_DATA_HOME": str(data_dir),
            "XDG_CACHE_HOME": str(cache_dir),
            "LANG": "C.UTF-8",
        }
        command = [
            binary,
            "--guest",
            "--tier=guest",
            "--retries=0",
            "--timeout=15s",
            "--data-dir", str(data_dir),
            "--no-cache",
            "tweet", f"https://x.com/{HANDLE}/status/{external_id}",
            "-o", "json",
        ]
        try:
            completed = subprocess.run(
                command, stdin=subprocess.DEVNULL, capture_output=True,
                text=True, timeout=20, check=False, env=child_env,
            )
        except subprocess.TimeoutExpired:
            raise MobXLinkError("mob_x_x_cli_timeout") from None
        except (OSError, subprocess.SubprocessError):
            raise MobXLinkError("mob_x_x_cli_unavailable") from None

    if completed.returncode != 0:
        raise MobXLinkError("mob_x_x_cli_failed")
    try:
        payload = json.loads(completed.stdout or "")
    except (ValueError, TypeError):
        raise MobXLinkError("mob_x_x_cli_invalid_json") from None
    if isinstance(payload, list):
        if len(payload) != 1 or not isinstance(payload[0], dict):
            raise MobXLinkError("mob_x_x_cli_response_shape_invalid")
        payload = payload[0]
    if not isinstance(payload, dict):
        raise MobXLinkError("mob_x_x_cli_response_shape_invalid")

    if str(payload.get("id") or "") != external_id:
        raise MobXLinkError("mob_x_post_id_mismatch")
    author = payload.get("author")
    if not author_is_official(author):
        raise MobXLinkError("mob_x_author_mismatch")
    source_text = payload.get("text") or payload.get("full_text")
    if not isinstance(source_text, str) or not source_text.strip():
        raise MobXLinkError("mob_x_x_cli_text_missing")
    published_at = normalize_published_at(payload.get("created_at"))
    if not published_at:
        raise MobXLinkError("mob_x_x_cli_created_at_missing")

    media_rows = []
    raw_media = payload.get("media")
    if isinstance(raw_media, list):
        for source in raw_media:
            if not isinstance(source, dict):
                continue
            kind = str(source.get("type") or "").casefold()
            row = {
                "type": kind,
                "url": str(source.get("url") or ""),
                "preview_image": str(source.get("preview_image") or ""),
                "width": max(0, int(source.get("width") or 0)),
                "height": max(0, int(source.get("height") or 0)),
                "duration_ms": max(0, int(source.get("duration_ms") or 0)),
                "variants": source.get("variants") if isinstance(source.get("variants"), list) else [],
            }
            if kind in {"video", "animated_gif"}:
                mp4_variants = []
                for variant in row["variants"]:
                    if not isinstance(variant, dict):
                        continue
                    variant_url = str(variant.get("url") or "")
                    content_type = str(variant.get("content_type") or "").split(";", 1)[0].strip().lower()
                    if variant_url and content_type == "video/mp4":
                        try:
                            bitrate = max(0, int(variant.get("bitrate") or 0))
                        except (TypeError, ValueError, OverflowError):
                            bitrate = 0
                        mp4_variants.append((bitrate, variant_url))
                if mp4_variants:
                    mp4_variants.sort(key=lambda item: item[0], reverse=True)
                    # The media row URL from x-cli may be a poster; the existing
                    # downloader needs a direct, validated video.twimg.com MP4.
                    row["url"] = mp4_variants[0][1]
                else:
                    row["url"] = ""
            if kind in {"photo", "video", "animated_gif"}:
                media_rows.append(row)

    post = {
        "provider": "x-cli",
        "external_id": external_id,
        "text": source_text.strip()[:5000],
        "title": "",
        "published_at": published_at,
        "media": media_rows,
        "media_url_list": [],
    }
    # A post without a supported media URL is not a usable answer for this
    # pipeline; let FxTwitter/VxTwitter try before the job fails.
    select_media(post)
    return post


def _log_fetch_source(source: str) -> None:
    """Log only the answering source name; never log post data or tool output."""
    if source in {"x-cli", "fxtwitter", "vxtwitter"}:
        print(json.dumps({"event": "mob_x_fetch_source", "source": source}, sort_keys=True))

def fetch_public_post(external_id: str, *, session: requests.Session | None = None) -> dict:
    if not re.fullmatch(r"[0-9]{15,22}", external_id):
        raise MobXLinkError("invalid_external_id")
    session = session or requests.Session()
    summaries = []
    for provider in ("fxtwitter", "vxtwitter"):
        post, summary = _fetch_provider(session, provider, external_id)
        summaries.append(summary)
        if post is not None:
            _log_fetch_source(provider)
            return post

    # Keep the original Fx/Vx error-code priority. x-cli is only a final
    # recovery source and must not replace a clean mirror failure if it fails.
    codes = {item.get("error_code") for item in summaries}
    original_error_code = "mob_x_source_unavailable"
    for code in (
        "mob_x_author_mismatch", "mob_x_post_id_mismatch",
        "mob_x_metadata_http_403", "mob_x_metadata_http_404",
        "mob_x_metadata_http_429",
    ):
        if code in codes:
            original_error_code = code
            break

    x_cli_path = str(os.getenv("MOB_X_CLI_PATH") or "").strip()
    if x_cli_path:
        try:
            post = _x_cli_public_post(external_id, x_cli_path)
        except MobXLinkError as exc:
            # A structurally valid x-cli response from the wrong author or
            # post ID is a rejection, not a reason to accept untrusted media.
            if exc.code in {"mob_x_author_mismatch", "mob_x_post_id_mismatch"}:
                raise
        except Exception:
            pass
        else:
            _log_fetch_source("x-cli")
            return post

    raise MobXLinkError(original_error_code)


def _safe_media_url(value: str, kind: str) -> str:
    url = urlparse(str(value or ""))
    host = (url.hostname or "").lower().rstrip(".")
    if (
        url.scheme != "https" or url.username or url.password or url.port not in (None, 443)
        or host not in MEDIA_HOSTS
        or (kind == "image" and host != "pbs.twimg.com")
        or (kind == "video" and host != "video.twimg.com")
    ):
        raise MobXLinkError("mob_x_media_host_rejected")
    try:
        addresses = {record[4][0] for record in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if not addresses:
            raise MobXLinkError("mob_x_media_dns_failed")
        for address in addresses:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
            if not ip.is_global:
                raise MobXLinkError("mob_x_media_host_rejected")
    except MobXLinkError:
        raise
    except OSError:
        raise MobXLinkError("mob_x_media_dns_failed") from None
    return url.geturl()


def select_media(post: dict) -> tuple[str, str]:
    for row in post.get("media") or []:
        if not isinstance(row, dict):
            continue
        kind = str(row.get("type") or row.get("media_type") or "").casefold()
        candidate = row.get("url") or row.get("media_url_https") or row.get("media_url") or row.get("src")
        variants = row.get("variants")
        if not candidate and kind in {"video", "animated_gif", "gif"} and isinstance(variants, list):
            valid = [v for v in variants if isinstance(v, dict) and v.get("url") and str(v.get("content_type") or "").lower() in {"video/mp4", ""}]
            valid.sort(key=lambda v: int(v.get("bitrate") or 0), reverse=True)
            if valid:
                candidate = valid[0]["url"]
        if kind in {"video", "animated_gif", "gif"} and candidate:
            return "video", _safe_media_url(candidate, "video")
        if kind in {"photo", "image", "photos"} and candidate:
            return "image", _safe_media_url(candidate, "image")
    for candidate in post.get("media_url_list") or []:
        path = urlparse(str(candidate)).path.casefold()
        if re.search(r"\.(?:mp4|m4v|mov|webm)(?:$|/)", path):
            return "video", _safe_media_url(candidate, "video")
        if re.search(r"\.(?:jpe?g|png|webp|gif)(?:$|/)", path):
            return "image", _safe_media_url(candidate, "image")
    raise MobXLinkError("mob_x_media_missing")


def download_public_media(
    url: str, kind: str, folder: str | Path, *,
    session: requests.Session | None = None, max_bytes: int = MAX_MEDIA_BYTES,
) -> Path:
    if kind not in {"image", "video"}:
        raise MobXLinkError("mob_x_media_type_unsupported")
    current = _safe_media_url(url, kind)
    session = session or requests.Session()
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    response = None
    try:
        for redirects in range(4):
            current = _safe_media_url(current, kind)
            response = session.get(
                current, headers={"Accept": "image/*, video/*;q=0.9, */*;q=0.1", "User-Agent": "RubikaAgent-MobXLink/1.0"},
                timeout=TIMEOUT, stream=True, allow_redirects=False,
            )
            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location")
                response.close()
                response = None
                if redirects == 3 or not location:
                    raise MobXLinkError("mob_x_media_redirect_limit")
                current = urljoin(current, location)
                continue
            if response.status_code != 200:
                raise MobXLinkError(f"mob_x_media_http_{response.status_code}")
            if _safe_media_url(str(response.url or current), kind) != current:
                raise MobXLinkError("mob_x_media_redirect_rejected")
            mime = str(response.headers.get("Content-Type") or "").split(";", 1)[0].lower()
            if (kind == "image" and not mime.startswith("image/")) or (
                kind == "video" and not (mime.startswith("video/") or mime == "application/octet-stream")
            ):
                raise MobXLinkError("mob_x_expected_" + kind)
            length = response.headers.get("Content-Length")
            if length:
                try:
                    if int(length) > max_bytes:
                        raise MobXLinkError("mob_x_video_too_large" if kind == "video" else "mob_x_image_too_large")
                except ValueError:
                    raise MobXLinkError("mob_x_media_content_length_invalid") from None
            suffix = { "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif",
                       "video/mp4": ".mp4", "video/webm": ".webm", "video/quicktime": ".mov" }.get(mime)
            suffix = suffix or mimetypes.guess_extension(mime) or (".mp4" if kind == "video" else ".jpg")
            if kind == "video" and suffix not in {".mp4", ".m4v", ".mov", ".webm", ".mkv"}:
                suffix = ".mp4"
            if kind == "image" and suffix not in {".jpg", ".jpeg", ".png", ".webp", ".gif"}:
                suffix = ".jpg"
            destination = folder / ("mob_x_media" + suffix)
            size = 0
            try:
                with destination.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > max_bytes:
                            destination.unlink(missing_ok=True)
                            raise MobXLinkError("mob_x_video_too_large" if kind == "video" else "mob_x_image_too_large")
                        output.write(chunk)
            except Exception:
                destination.unlink(missing_ok=True)
                raise
            if size <= 1024:
                destination.unlink(missing_ok=True)
                raise MobXLinkError("mob_x_media_too_small")
            return destination
        raise MobXLinkError("mob_x_media_redirect_limit")
    except MobXLinkError:
        raise
    except requests.RequestException:
        raise MobXLinkError("mob_x_media_download_failed") from None
    finally:
        if response is not None:
            response.close()


def normalize_published_at(value: object) -> str | None:
    if not value:
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            dt = datetime.fromtimestamp(float(value), tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class WorkerClient:
    def __init__(self, base_url: str, token: str, *, session: requests.Session | None = None):
        if not base_url.startswith("https://") or len(token.strip()) < 32:
            raise MobXLinkError("worker_credentials_missing_or_invalid")
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.session = session or requests.Session()

    def request(self, method: str, path: str, payload: dict | None = None) -> dict:
        started = time.monotonic()
        safe_path = urlparse(str(path or "")).path or "/"
        safe_path = re.sub(r"[^A-Za-z0-9_./-]", "_", safe_path)
        safe_path = re.sub(r"\b[A-Za-z0-9_-]{32,}\b", "[redacted]", safe_path)
        if not safe_path.startswith("/"):
            safe_path = "/" + safe_path

        def failure_detail(attempts: int, *, exception_name: str | None = None,
                           status: int | None = None) -> str:
            parts = [f"path={safe_path}", f"attempts={attempts}"]
            if status is not None:
                parts.append(f"status={status}")
            elif exception_name:
                parts.append(f"exception={exception_name}")
            parts.append(f"elapsed_ms={max(0, int((time.monotonic() - started) * 1000))}")
            return " ".join(parts)[:150]

        for attempt in range(1, WORKER_REQUEST_ATTEMPTS + 1):
            try:
                response = self.session.request(
                    method, self.base_url + path,
                    headers={"Authorization": "Bearer " + self.token, "Accept": "application/json"},
                    json=payload, timeout=TIMEOUT,
                )
            except requests.RequestException as exc:
                if attempt < WORKER_REQUEST_ATTEMPTS:
                    time.sleep(WORKER_RETRY_BACKOFF_SECONDS[attempt - 1])
                    continue
                name = type(exc).__name__
                raise MobXLinkError(
                    "worker_request_failed", error_class=name,
                    error_detail=failure_detail(attempt, exception_name=name),
                ) from None

            status = int(response.status_code)
            if status == 429 or status >= 500:
                if attempt < WORKER_REQUEST_ATTEMPTS:
                    time.sleep(WORKER_RETRY_BACKOFF_SECONDS[attempt - 1])
                    continue
                raise MobXLinkError(
                    "worker_request_failed", error_class="HTTPStatusError",
                    error_detail=failure_detail(attempt, status=status),
                )

            if status >= 400:
                try:
                    value = response.json()
                except (ValueError, TypeError):
                    value = None
                code = value.get("error") if isinstance(value, dict) else None
                code = str(code or "worker_http_error")
                raise MobXLinkError(
                    code if re.fullmatch(r"[a-z0-9_-]{1,80}", code) else "worker_http_error"
                )

            try:
                value = response.json()
            except (ValueError, TypeError) as exc:
                name = type(exc).__name__
                raise MobXLinkError(
                    "worker_request_failed", error_class=name,
                    error_detail=failure_detail(attempt, exception_name=name),
                ) from None
            if not isinstance(value, dict) or value.get("ok") is not True:
                raise MobXLinkError("worker_response_invalid")
            return value

        raise MobXLinkError(
            "worker_request_failed",
            error_detail=failure_detail(WORKER_REQUEST_ATTEMPTS, exception_name="RequestError"),
        )

    def claim(self, panel_link_id: int | None = None) -> dict | None:
        payload = {} if panel_link_id is None else {"panel_link_id": int(panel_link_id)}
        result = self.request("POST", "/api/console/mob-x/claim", payload)
        job = result.get("job")
        if result.get("claimed") is not True:
            return None
        if not isinstance(job, dict):
            raise MobXLinkError("mob_x_link_claim_payload_invalid")
        return job

    def rules(self) -> dict:
        rules = self.request("GET", "/api/console/rules").get("rules")
        if not isinstance(rules, dict):
            raise MobXLinkError("console_rules_invalid")
        return rules

    def transition(
        self, job_id: str, status: str, *, result: dict | None = None,
        error_code: str | None = None, error_detail: str | None = None,
    ):
        payload = {"status": status}
        if result is not None:
            payload["result"] = result
        if error_code is not None:
            payload["error_code"] = error_code
        if error_detail is not None and status == "failed":
            payload["error_detail"] = str(error_detail)[:150]
        self.request("POST", f"/api/console/mob-x/jobs/{job_id}/transition", payload)

    def record_preview(self, job_id: str, message_id: str | None) -> None:
        payload = {"preview_sent": True}
        if message_id:
            payload["preview_message_id"] = str(message_id)
        self.request("POST", f"/api/console/mob-x/jobs/{job_id}/preview", payload)



MOB_X_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
MOB_X_VIDEO_SUFFIXES = {".mp4", ".m4v", ".mov", ".webm", ".mkv"}


def unique_mob_x_media_path(source_path: str | Path, external_id: str, directory: str | Path,
                            media_type: str) -> Path:
    """Copy final bytes to a Mega-safe basename unique to the post ID and content hash."""
    if not re.fullmatch(r"[0-9]{15,22}", str(external_id or "")):
        raise MobXLinkError("mob_x_media_identity_invalid")
    source = Path(source_path)
    suffix = source.suffix.lower()
    allowed = MOB_X_IMAGE_SUFFIXES if media_type == "image" else MOB_X_VIDEO_SUFFIXES if media_type == "video" else set()
    if suffix not in allowed or not source.is_file() or source.stat().st_size <= 0:
        raise MobXLinkError("mob_x_media_file_invalid")
    try:
        digest = sha256_file(source)
    except OSError:
        raise MobXLinkError("mob_x_media_hash_failed") from None
    if not re.fullmatch(r"[a-f0-9]{64}", str(digest or "")):
        raise MobXLinkError("mob_x_media_hash_invalid")
    target = Path(directory) / f"mob_x_{external_id}_{digest[:12]}{suffix}"
    try:
        if source.resolve() != target.resolve():
            shutil.copy2(source, target)
    except OSError:
        raise MobXLinkError("mob_x_media_copy_failed") from None
    return target


def process_job(job: dict, client: WorkerClient, *, session: requests.Session | None = None,
                storage: MegaStorage | None = None) -> dict:
    job_id = str(job.get("id") or "")
    if not re.fullmatch(r"job_[A-Fa-f0-9]{8,80}", job_id):
        raise MobXLinkError("mob_x_job_id_invalid")
    params = job.get("params") if isinstance(job.get("params"), dict) else {}
    parsed = parse_official_link(str(params.get("url") or job.get("url") or ""))
    external_id = normalize_mob_x_external_id(job.get("external_id"))
    if not parsed or external_id is None or parsed[1] != external_id:
        raise MobXLinkError("mob_x_link_identity_mismatch")
    canonical_url, _ = parsed

    cloud = CloudState(
        os.getenv("AGENT_API_BASE_URL", "https://rubika-agent.h98609294.workers.dev"),
        token=os.getenv("AGENT_API_TOKEN", ""), timeout_seconds=20,
    )
    try:
        seen = cloud.get_seen_index()
        known_official_items = cloud.get_official_items()
        seen_ids = seen.get("ids")
        if not isinstance(seen_ids, set) or not isinstance(known_official_items, list):
            raise ValueError("official_duplicate_index_shape_invalid")
    except Exception as exc:
        raise MobXLinkError(
            "mob_x_duplicate_index_unavailable",
            error_class=type(exc).__name__,
        ) from None

    candidate_aliases = mob_x_identity_aliases(external_id)
    delivery_ids = {
        value for value in seen_ids
        if isinstance(value, str) and value.startswith("mob_official:")
    }
    if candidate_aliases & delivery_ids:
        raise MobXLinkError("mob_x_post_already_delivery_blocked")

    for stored_item in known_official_items:
        if not isinstance(stored_item, dict):
            continue
        stored_external_id = stored_item.get("external_id") or stored_item.get("id")
        if normalize_mob_x_external_id(stored_external_id) == external_id:
            raise MobXLinkError("mob_x_post_already_known")

    post = fetch_public_post(external_id, session=session)
    original = str(post.get("text") or "").strip()[:5000]
    # Resolve media first: text-only posts must never enter the caption/translation path.
    media_type, media_url = select_media(post)
    # Load worker-controlled caption rules once before ffprobe, Whisper or translation.
    rules = client.rules()
    with tempfile.TemporaryDirectory(prefix="rubika-agent-mob-x-") as temp:
        local_path = download_public_media(media_url, media_type, temp, session=session)
        inspection = inspect_media(local_path, media_type, max_bytes=MAX_MEDIA_BYTES)
        if not inspection.ok:
            if "file_size_limit" in inspection.errors:
                raise MobXLinkError("mob_x_video_too_large" if media_type == "video" else "mob_x_image_too_large")
            raise MobXLinkError("mob_x_media_validation_failed")
        if media_type == "video" and inspection.duration_seconds and inspection.duration_seconds > MAX_VIDEO_SECONDS:
            raise MobXLinkError("mob_x_video_duration_limit")

        # All videos pass the speech gate before any staging or owner preview.
        speech_gate_result = run_video_speech_gate(local_path, inspection) if media_type == "video" else None
        publish_path = str(local_path)
        subtitle_processing = {"status": "not_applicable"} if media_type != "video" else {
            "status": "skipped_by_speech_gate",
            "reason": str((speech_gate_result or {}).get("reason") or "speech_not_detected"),
        }

        if media_type == "video" and speech_gate_result and speech_gate_result.get("decision") == "subtitle":
            language = str(speech_gate_result.get("language") or "")
            if not re.fullmatch(r"[a-z]{2,3}", language):
                language = "en"

            def transcribe_subtitles(video_path: str) -> list:
                # Use the measured speech duration and source-video duration for ASR quality checks.
                return subtitle_pipeline.transcribe(
                    video_path, model_size="medium", language=language,
                    speech_seconds=speech_gate_result.get("speech_seconds"),
                    duration_ms=round(float(inspection.duration_seconds or 0) * 1000),
                )

            def translate_subtitle_batch(prompt: str, *, max_tokens: int) -> str:
                if max_tokens != subtitle_pipeline.MAX_OUT_TOKENS:
                    raise subtitle_pipeline.SubtitleError("token_limit_invalid")
                numbered_lines = str(prompt).rsplit("\n\n", 1)[-1].strip()
                translated = translate_to_persian(numbered_lines, kind="subtitle")
                if not translated:  # one retry per failed batch
                    translated = translate_to_persian(numbered_lines, kind="subtitle")
                return translated or ""

            try:
                subtitle_result = subtitle_pipeline.build_subtitled_video(
                    str(local_path), str(Path(temp) / "subtitle-work"), translate_subtitle_batch,
                    fontsdir="assets/fonts", font="Estedad",
                    transcribe_fn=transcribe_subtitles, max_missing_ratio=0.0,
                )
            except subtitle_pipeline.SubtitleError as exc:
                if exc.code == "no_cues":
                    # Repeated ASR found no usable speech cues; retain the original video.
                    subtitle_processing = {
                        "status": "skipped_no_detectable_speech",
                        **_safe_subtitle_error_diagnostics(exc),
                    }
                elif exc.code == "audio_decode_failed":
                    # Fail closed and preserve sanitized decoder details for the owner PV alert.
                    raise MobXLinkError(
                        "mob_x_subtitle_audio_decode_failed",
                        error_class=type(exc).__name__,
                        error_detail=_safe_exception_message(exc.detail or exc),
                    ) from None
                else:
                    # Degrade: keep the original video, never burn partial subtitles.
                    subtitle_processing = {
                        "status": "failed", "reason": str(exc.code),
                        **_safe_subtitle_error_diagnostics(exc),
                    }
            except Exception:
                subtitle_processing = {"status": "failed", "reason": "processing_error"}
            else:
                processed_path = str(subtitle_result.get("out") or "")
                processed_inspection = None
                if processed_path:
                    processed_inspection = inspect_media(
                        processed_path, "video", max_bytes=MAX_MEDIA_BYTES,
                    )
                source_duration = float(inspection.duration_seconds or 0)
                rendered_duration = float(
                    (processed_inspection.duration_seconds if processed_inspection else 0) or 0
                )
                if (
                    not processed_path or not processed_inspection
                    or not processed_inspection.ok or not processed_inspection.has_audio
                    or source_duration <= 0 or rendered_duration <= 0
                    or abs(source_duration - rendered_duration) >
                    subtitle_pipeline.DURATION_TOLERANCE_MS / 1000
                ):
                    subtitle_processing = {"status": "failed", "reason": "output_validation_failed"}
                else:
                    publish_path = processed_path
                    inspection = processed_inspection
                    subtitle_processing = {
                        "status": "burned",
                        "cues": int(subtitle_result.get("cues") or 0),
                        "batches": int(subtitle_result.get("batches") or 0),
                        "missing": int(subtitle_result.get("missing") or 0),
                        "size_bytes": int(subtitle_result.get("size") or 0),
                        "duration_ms": int(subtitle_result.get("duration_ms") or 0),
                        "asr_initial_model": str(subtitle_result.get("asr_initial_model") or "medium"),
                        "asr_model": str(subtitle_result.get("asr_model") or "medium"),
                        "asr_fallback_reason": subtitle_result.get("asr_fallback_reason"),
                        "asr_elapsed_seconds": float(subtitle_result.get("asr_elapsed_seconds") or 0),
                        "asr_medium_elapsed_seconds": float(subtitle_result.get("asr_medium_elapsed_seconds") or 0),
                        "asr_fallback_elapsed_seconds": float(subtitle_result.get("asr_fallback_elapsed_seconds") or 0),
                        **_safe_asr_diagnostics(subtitle_result),
                    }

        translation_source = clean_caption(original, 5000)
        translation = None
        if translation_source:
            try:
                caption_limit = max(1, min(4000, int(rules.get("caption_max_chars", 900))))
            except (TypeError, ValueError):
                caption_limit = 900
            if rules.get("translate_enabled", True) is True:
                try:
                    translation = clean_caption(translate_to_persian(translation_source), caption_limit)
                except Exception:
                    translation = ""
                if not translation:
                    raise MobXLinkError("mob_x_translation_failed")
        caption = build_mob_x_caption(translation_source, translation)
        candidate = Candidate(
            platform="mob_official", canonical_url=canonical_url, external_id=external_id,
            title=clean_caption(post.get("title"), 500) or original[:500],
            caption=caption, source_key=HANDLE, media_type=media_type,
            source_tier="official", published_at=normalize_published_at(post.get("published_at")),
            original_caption=original, persian_translation=translation,
        )
        evaluation = evaluate_official_media(candidate, inspection)
        if evaluation.decision != "eligible":
            raise MobXLinkError("mob_x_media_validation_failed")
        selected_storage = storage or wrap_storage(MegaStorage())
        publish_path = str(unique_mob_x_media_path(publish_path, external_id, temp, media_type))
        storage_key = selected_storage.upload(publish_path, "official")
        rubika_token = os.getenv("RUBIKA_TOKEN", "")
        owner_chat_id = os.getenv("RUBIKA_OWNER_CHAT_ID", "")
        if not rubika_token.strip() or not owner_chat_id.strip():
            raise MobXLinkError("mob_x_preview_credentials_missing")
        try:
            if os.getenv("MOB_X_TEST_FORCE_PREVIEW_FAIL") == "1":
                print(json.dumps({
                    "event": "mob_x_test_force_preview_fail",
                    "test_flag": "MOB_X_TEST_FORCE_PREVIEW_FAIL",
                    "enabled": True,
                    "error_code": "mob_x_preview_upload_failed",
                }, ensure_ascii=False, sort_keys=True))
                raise MobXTestForcePreviewUploadFailure("mob_x_preview_upload_failed")
            rubika_file_id = upload_preview_media(rubika_token, publish_path, media_type)
        except Exception:
            preserve_failed_media(
                client, selected_storage, "mob_x", media_type, publish_path, caption,
                "mob_x_preview_upload_failed", job_id=job_id, item_id="mob_official:" + external_id,
            )
            raise MobXLinkError("mob_x_preview_upload_failed") from None
        staged = StagedMedia(
            candidate=candidate, original_path=str(local_path), publish_path=str(publish_path),
            inspection=inspection, evaluation=evaluation, storage_key=storage_key, caption=caption,
        )
        payload = CloudState.prepare_staged_payload(staged)
        payload.update({
            "caption": caption, "original_caption": original, "persian_translation": translation,
            "platform": "mob_official", "source_tier": "official",
            "review_state": "pending", "status": "ready",
        })
        cloud_result = cloud.upsert_item(payload)
        result = {
            "item_id": cloud_result.get("item_id") or "mob_official:" + external_id,
            "external_id": external_id, "url": canonical_url,
            "title": candidate.title, "published_at": candidate.published_at,
            "media_type": media_type, "caption": caption,
            "original_caption": original, "persian_translation": translation,
            "caption_mode": "no_caption" if not translation_source else "generated",
            "media_url": media_url, "storage_key": storage_key,
            "source_tier": "official", "review_state": "pending",
            "rubika_file_id": rubika_file_id, "preview_sent": False,
            "publishing_attempted": False, "speech_gate": speech_gate_result,
            "subtitle_processing": subtitle_processing,
        }
        client.transition(job_id, "ready_for_review", result=result)
        try:
            preview_caption = build_owner_preview_caption(
                caption, media_type, subtitle_processing,
            )
            preview_message_id = send_owner_preview(
                rubika_token, owner_chat_id, rubika_file_id, preview_caption, job_id,
            )
        except Exception:
            raise MobXLinkError("mob_x_owner_preview_failed") from None
        try:
            client.record_preview(job_id, preview_message_id)
        except MobXLinkError:
            # The preview and controls were sent; preserve the durable reusable file_id.
            pass
        return {
            "status": "ready_for_review", "job_id": job_id,
            "item_id": result["item_id"], "external_id": external_id,
            "speech_gate": speech_gate_result, "subtitle_processing": subtitle_processing,
        }


def _write_report(report: dict, path: str | None, exit_code: int) -> int:
    rendered = json.dumps(report, ensure_ascii=False, sort_keys=True)
    print(rendered)
    if path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with Path(summary).open("a", encoding="utf-8") as stream:
            stream.write("## Mob X link processor\n\n")
            stream.write(f"Status: {report.get('status', 'unknown')}\n")
            if report.get("job_id"):
                stream.write(f"Job: {report['job_id']}\n")
            if report.get("error_code"):
                stream.write(f"Error code: {report['error_code']}\n")
            stream.write("Publishing attempted: no\n")
    return exit_code


def process_one(report_path: str | None = None, panel_link_id: int | None = None) -> int:
    report = {"mode": "process_one", "publishing_attempted": False}
    client = None
    job = None
    failure_detail = None
    failure_class = None
    try:
        client = WorkerClient(
            os.getenv("AGENT_API_BASE_URL", "https://rubika-agent.h98609294.workers.dev"),
            os.getenv("AGENT_API_TOKEN", ""),
        )
        job = client.claim(panel_link_id)
        if job is None:
            report.update(status="idle", reason="no_queued_mob_x_link")
            return _write_report(report, report_path, 0)
        report.update(status="processing", job_id=job.get("id"))
        report.update(process_job(job, client))
        return _write_report(report, report_path, 0)
    except MobXLinkError as exc:
        code = exc.code
        failure_detail = exc.error_detail
        failure_class = exc.error_class
        if failure_class:
            report["error_class"] = failure_class
        if failure_detail:
            report["error_detail"] = failure_detail
    except Exception:
        code = "mob_x_processor_internal_error"
    report.update(status="failed", error_code=code)
    worker_failure_detail = failure_detail if code == "worker_request_failed" else None
    if client is not None and job and isinstance(job.get("id"), str):
        try:
            client.transition(
                job["id"], "failed", error_code=code,
                error_detail=failure_detail if code == "worker_request_failed" else None,
            )
        except MobXLinkError as transition_exc:
            report["transition_error"] = transition_exc.code
            if transition_exc.error_detail:
                report["transition_error_detail"] = transition_exc.error_detail
            if transition_exc.code == "worker_request_failed":
                worker_failure_detail = transition_exc.error_detail or worker_failure_detail
        except Exception:
            report["transition_error"] = "mob_x_failure_transition_failed"
        if code == "mob_x_translation_failed":
            try:
                send_owner_translation_failure(
                    os.getenv("RUBIKA_TOKEN", ""), os.getenv("RUBIKA_OWNER_CHAT_ID", ""), job["id"],
                )
                report["owner_pv_notice"] = "sent"
            except Exception:
                report["owner_pv_notice"] = "failed"
    if worker_failure_detail:
        try:
            send_owner_worker_request_failure(
                os.getenv("RUBIKA_TOKEN", ""), os.getenv("RUBIKA_OWNER_CHAT_ID", ""),
                str(job.get("id") or "") if isinstance(job, dict) else "",
                worker_failure_detail,
            )
            report["owner_pv_notice"] = "sent"
        except Exception:
            report["owner_pv_notice"] = "failed"
        report["error_detail"] = worker_failure_detail
    return _write_report(report, report_path, 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--process-one", action="store_true")
    parser.add_argument("--external-id", default="2107878755079213476")
    parser.add_argument("--panel-link-id", default="")
    parser.add_argument("--report", default="")
    args = parser.parse_args(argv)
    if args.panel_link_id and not re.fullmatch(r"[1-9][0-9]{0,8}", args.panel_link_id):
        parser.error("--panel-link-id must be a positive numeric link ID")
    if args.probe == args.process_one:
        parser.error("choose exactly one of --probe or --process-one")
    try:
        if args.probe:
            result = probe_public_sources(args.external_id)
            print(json.dumps(result, ensure_ascii=False, sort_keys=True))
            summary = os.getenv("GITHUB_STEP_SUMMARY")
            if summary:
                with Path(summary).open("a", encoding="utf-8") as stream:
                    stream.write("## Free X metadata API probe (read-only)\n\n")
                    stream.write("No API key, media download or publication is used.\n\n")
                    stream.write("| Source | HTTP | Author verified | ID verified | Media count | Error code |\n|---|---:|---|---|---:|---|\n")
                    for row in result["results"]:
                        stream.write(
                            f"| {row['provider']} | {row['http_status'] or '-'} | {row['author_verified']} | "
                            f"{row['id_verified']} | {row['media_count']} | {row['error_code'] or '-'} |\n"
                        )
            return 0
        return process_one(
            args.report or None,
            panel_link_id=int(args.panel_link_id) if args.panel_link_id else None,
        )
    except MobXLinkError as exc:
        print(json.dumps({"status": "failed", "error_code": exc.code}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
