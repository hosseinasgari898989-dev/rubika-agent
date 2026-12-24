from __future__ import annotations

import json
import os
import re
import time
import urllib.request
from typing import Any
from urllib.parse import urlparse


DEFAULT_RUBIKA_BASE = "https://botapi.rubika.ir/v3"
DEFAULT_WORKER_URL = "https://rubika-agent.h98609294.workers.dev"
STATUS_TIMEOUT_SECONDS = 5
CACHE_SECONDS = 30
MAX_STATUS_BYTES = 64 * 1024
BRIDGE_URL_PATTERN = r"https://[a-z0-9-]{1,63}\.trycloudflare\.com/?"

_route_cache_key: tuple[str, str, str] | None = None
_route_cache_expires_at = 0.0
_route_cache_value: dict[str, Any] | None = None


def is_bridge_url(value: Any) -> bool:
    """Return whether value matches the Worker bridge URL regex exactly."""
    return isinstance(value, str) and re.fullmatch(BRIDGE_URL_PATTERN, value) is not None


def _direct_route() -> dict[str, Any]:
    return {"base": DEFAULT_RUBIKA_BASE, "secret": "", "bridge": False}


def _worker_base_url(value: str) -> str:
    base = value.strip().rstrip("/")
    parsed = urlparse(base)
    if parsed.scheme != "https" or not parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError("bridge_status_url_invalid")
    return base


def get_route() -> dict[str, Any]:
    """Read the authenticated Worker bridge status; every failure falls back to direct."""
    global _route_cache_key, _route_cache_expires_at, _route_cache_value

    worker_setting = os.getenv("AGENT_API_BASE_URL", DEFAULT_WORKER_URL)
    api_token = os.getenv("AGENT_API_TOKEN", "").strip()
    relay_secret = os.getenv("PHONE_RELAY_SECRET", "")
    cache_key = (worker_setting.strip().rstrip("/"), api_token, relay_secret)
    now = time.monotonic()

    if (
        _route_cache_value is not None
        and _route_cache_key == cache_key
        and now < _route_cache_expires_at
    ):
        return dict(_route_cache_value)

    route = _direct_route()
    try:
        if len(api_token) < 32:
            raise ValueError("bridge_status_token_missing")

        worker_base = _worker_base_url(worker_setting)
        request = urllib.request.Request(
            worker_base + "/api/bridge/status",
            method="GET",
            headers={
                "Authorization": "Bearer " + api_token,
                "Accept": "application/json",
                "User-Agent": "Rubika-Agent-Bridge-Route",
            },
        )
        with urllib.request.urlopen(request, timeout=STATUS_TIMEOUT_SECONDS) as response:
            if getattr(response, "status", 200) != 200:
                raise ValueError("bridge_status_http_error")
            raw = response.read(MAX_STATUS_BYTES + 1)
            if len(raw) > MAX_STATUS_BYTES:
                raise ValueError("bridge_status_response_too_large")

        status = json.loads(raw.decode("utf-8")) if raw else None
        if not isinstance(status, dict) or status.get("ok") is not True:
            raise ValueError("bridge_status_response_invalid")

        if (
            status.get("bridge_on") is True
            and is_bridge_url(status.get("bridge_url"))
            and len(relay_secret) >= 32
        ):
            route = {
                "base": status["bridge_url"].rstrip("/") + "/v3",
                "secret": relay_secret,
                "bridge": True,
            }
    except Exception:
        # A status, network, authentication, parsing, or configuration failure is direct.
        route = _direct_route()

    _route_cache_key = cache_key
    _route_cache_expires_at = now + CACHE_SECONDS
    _route_cache_value = dict(route)
    return dict(route)


FILE_HOST_PATTERN = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.rubika\.ir"


def api_request(token: str, method: str) -> tuple[str, dict[str, str]]:
    """URL and extra headers for one Bot API call (direct, or through the phone bridge)."""
    route = get_route()
    headers = {"x-relay-secret": route["secret"]} if route["bridge"] else {}
    return route["base"] + "/" + token + "/" + method, headers


def file_request(url: str) -> tuple[str, dict[str, str]]:
    """URL and extra headers for one Rubika file upload or download. Only *.rubika.ir goes through the bridge."""
    route = get_route()
    if not route["bridge"] or not re.fullmatch(FILE_HOST_PATTERN, urlparse(url).netloc):
        return url, {}
    proxy = route["base"][: -len("/v3")] + "/proxy"
    return proxy, {"x-relay-secret": route["secret"], "x-target-url": url}


def reset_route_cache_for_tests() -> None:
    global _route_cache_key, _route_cache_expires_at, _route_cache_value
    _route_cache_key = None
    _route_cache_expires_at = 0.0
    _route_cache_value = None


def bridge_request(url: str) -> tuple[str, dict[str, str]]:
    """Rewrite any Rubika URL (Bot API or file host) for the current route."""
    if url.startswith(DEFAULT_RUBIKA_BASE + "/"):
        route = get_route()
        if not route["bridge"]:
            return url, {}
        return route["base"] + url[len(DEFAULT_RUBIKA_BASE):], {"x-relay-secret": route["secret"]}
    return file_request(url)


def _report_failure(url: str, exc: Exception | None = None, http_status: int | None = None) -> None:
    from agent.common import error_log  # lazy: error_log imports this module

    name = urlparse(url).path.rsplit("/", 1)[-1]
    stage = name if re.fullmatch(r"[A-Za-z]{3,40}", name) else "file_transfer"
    error_log.report("rubika", stage, exc, http_status=http_status)


def install_requests_bridge() -> None:
    """Make requests-based libraries (rubka hardcodes its URLs) follow the bridge route."""
    try:
        import requests
    except ImportError:
        return
    session = getattr(requests, "Session", None)
    if session is None or getattr(session, "_rubika_bridge", False) is True:
        return
    original = session.request

    def request(self, method, url, *args, **kwargs):
        target, extra = bridge_request(str(url))
        if extra:
            kwargs["headers"] = {**(kwargs.get("headers") or {}), **extra}
            url = target
        source = str(url)
        rubika = bool(extra) or ".rubika.ir/" in source
        try:
            response = original(self, method, url, *args, **kwargs)
        except Exception as exc:
            if rubika:
                _report_failure(source, exc=exc)
            raise
        status = getattr(response, "status_code", 200)
        if rubika and isinstance(status, int) and status >= 400:
            _report_failure(source, http_status=status)
        return response
    
    session.request = request
    session._rubika_bridge = True
