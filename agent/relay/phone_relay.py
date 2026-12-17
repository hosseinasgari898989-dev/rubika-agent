"""Phone relay for Rubika-Agent (runs in Termux on an Iran IP).

Standard library only (nothing to install in Termux).

What it does:
  1. Forwards Bot API calls:   POST /v3/<token>/<method>  ->  https://botapi.rubika.ir/v3/<token>/<method>
  2. Forwards file traffic:    GET|POST /proxy with header x-target-url  ->  one https://<name>.rubika.ir host
  3. Polls getUpdates from Rubika and hands every update to the Worker (/bridge/in),
     but ONLY while the bridge is switched on in the web console.

Safety rules (do not weaken):
  * Every request needs the x-relay-secret header (PHONE_RELAY_SECRET, 32+ characters).
  * Only https://<single-label>.rubika.ir hosts are reachable. Nothing else.
  * The bot token is never logged. Log lines are fixed texts, never request data.
  * An unknown result (timeout, network error) is NEVER retried here: the caller gets 504/502.
  * Daily data cap (default 300 MB, UTC day) is kept on disk in a fixed folder.
  * When the bridge turns on, old updates are skipped (drained), never replayed.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

API_HOST = "botapi.rubika.ir"
DEFAULT_WORKER_URL = "https://rubika-agent.h98609294.workers.dev"
USER_AGENT = "curl/8.5.0"  # Cloudflare blocks the default Python User-Agent (error 1010)
MIN_SECRET_CHARS = 32
DEFAULT_DAILY_MB = 300
MAX_API_BODY = 1024 * 1024
MAX_PROXY_BODY = 100 * 1024 * 1024
CHUNK = 64 * 1024
API_TIMEOUT = 60
PROXY_TIMEOUT = 600
HEARTBEAT_SECONDS = 60
POLL_LIMIT = 20
MAX_DRAIN_PAGES = 2000
MAX_OFFSET_CHARS = 200
HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.rubika\.ir$")
API_PATH_RE = re.compile(r"^/v3/[A-Za-z0-9_:-]{8,200}/[A-Za-z][A-Za-z0-9]{1,40}$")
DATA_DIR = Path.home() / ".rubika_relay"


class ConfigError(Exception):
    pass


def log(text: str) -> None:
    """Fixed texts only. Never pass request data, URLs or tokens here."""
    print(text, flush=True)


def load_config(env: dict[str, str]) -> dict[str, Any]:
    secret = env.get("PHONE_RELAY_SECRET", "")
    if len(secret) < MIN_SECRET_CHARS:
        raise ConfigError("PHONE_RELAY_SECRET must be at least 32 characters")
    try:
        daily_mb = int(env.get("RELAY_DAILY_MB", str(DEFAULT_DAILY_MB)))
    except ValueError:
        daily_mb = DEFAULT_DAILY_MB
    daily_mb = max(1, min(daily_mb, 5000))
    try:
        port = int(env.get("RELAY_PORT", "8787"))
    except ValueError:
        port = 8787
    worker = env.get("AGENT_API_BASE_URL", DEFAULT_WORKER_URL).strip().rstrip("/")
    parts = urlsplit(worker)
    if parts.scheme != "https" or not parts.hostname or parts.query or parts.fragment:
        raise ConfigError("AGENT_API_BASE_URL must be a plain https URL")
    return {
        "secret": secret,
        "daily_cap_bytes": daily_mb * 1024 * 1024,
        "port": port,
        "worker_url": worker,
        "token": env.get("RUBIKA_TOKEN", "").strip(),
    }


class Usage:
    """Bytes passed through the phone today (UTC day). Stored in a fixed file."""

    def __init__(self, path: Path, cap_bytes: int, clock: Callable[[], float] = time.time):
        self.path = path
        self.cap = cap_bytes
        self.clock = clock
        self.lock = threading.Lock()
        self.day = ""
        self.used = 0
        self._load()

    def _today(self) -> str:
        return datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")

    def _load(self) -> None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("day") == self._today() and isinstance(data.get("used"), int):
                self.day, self.used = data["day"], max(0, data["used"])
        except (OSError, ValueError, AttributeError):
            pass

    def _roll(self) -> None:
        today = self._today()
        if self.day != today:
            self.day, self.used = today, 0

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"day": self.day, "used": self.used}), encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError:
            pass

    def fits(self, extra: int = 0) -> bool:
        with self.lock:
            self._roll()
            return self.used + max(0, extra) <= self.cap

    def add(self, count: int) -> None:
        with self.lock:
            self._roll()
            self.used += max(0, count)
            self._save()


class Upstream:
    """Result of one upstream request: status, content type and a reader."""

    def __init__(self, status: int, content_type: str, resp: Any, length: int | None = None):
        self.status = status
        self.content_type = content_type
        self._resp = resp
        self.length = length

    def read(self, size: int) -> bytes:
        return self._resp.read(size)

    def close(self) -> None:
        try:
            self._resp.close()
        except Exception:
            pass


def _content_length(headers: Any) -> int | None:
    try:
        value = int(headers.get("content-length"))
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value >= 0 else None


def real_fetch(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: int) -> Upstream:
    request = urllib.request.Request(url, data=body, method=method, headers={"user-agent": USER_AGENT, **headers})
    try:
        resp = urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 (url is built from validated parts)
        return Upstream(resp.status, resp.headers.get("content-type", "application/octet-stream"), resp, _content_length(resp.headers))
    except urllib.error.HTTPError as err:
        return Upstream(err.code, err.headers.get("content-type", "application/octet-stream"), err, _content_length(err.headers))


def is_timeout(error: BaseException) -> bool:
    if isinstance(error, (TimeoutError, socket.timeout)):
        return True
    return isinstance(error, urllib.error.URLError) and isinstance(error.reason, (TimeoutError, socket.timeout))


def parse_target(value: Any) -> str | None:
    """Return a safe https URL for one <name>.rubika.ir host, or None."""
    if not isinstance(value, str) or not value or len(value) > 2048:
        return None
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or port is not None or parts.fragment:
        return None
    if parts.netloc.lower() != host or not HOST_RE.fullmatch(host):
        return None
    path = parts.path or "/"
    return "https://" + host + path + (("?" + parts.query) if parts.query else "")


class RelayServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, cfg: dict[str, Any], usage: Usage, fetch: Callable[..., Upstream] = real_fetch):
        super().__init__(address, Handler)
        self.cfg = cfg
        self.usage = usage
        self.fetch = fetch


class Handler(BaseHTTPRequestHandler):
    server_version = "PhoneRelay"

    def log_message(self, fmt: str, *args: Any) -> None:  # never log requests (they carry the token)
        return

    def _json(self, status: int, body: dict[str, Any]) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self) -> bool:
        supplied = (self.headers.get("x-relay-secret") or "").encode("utf-8")
        return hmac.compare_digest(supplied, self.server.cfg["secret"].encode("utf-8"))

    def _body_length(self, limit: int) -> int | None:
        """Returns the body size, or None after an error response was sent."""
        raw = self.headers.get("content-length")
        if raw is None:
            self._json(411, {"ok": False, "error": "length_required"})
            return None
        try:
            length = int(raw)
        except ValueError:
            length = -1
        if length < 0:
            self._json(400, {"ok": False, "error": "bad_length"})
            return None
        if length > limit:
            self._json(413, {"ok": False, "error": "too_large"})
            return None
        return length

    def do_GET(self) -> None:
        if not self._authorized():
            return self._json(401, {"ok": False, "error": "unauthorized"})
        route = self.path.split("?", 1)[0]
        if route == "/health":
            return self._json(200, {"ok": True})
        if route == "/proxy":
            return self._proxy("GET")
        return self._json(404, {"ok": False, "error": "not_found"})

    def do_POST(self) -> None:
        if not self._authorized():
            return self._json(401, {"ok": False, "error": "unauthorized"})
        if self.path == "/proxy":
            return self._proxy("POST")
        if API_PATH_RE.fullmatch(self.path):
            return self._api()
        return self._json(404, {"ok": False, "error": "not_found"})

    def _api(self) -> None:
        length = self._body_length(MAX_API_BODY)
        if length is None:
            return
        if not self.server.usage.fits(length):
            return self._json(429, {"ok": False, "error": "relay_daily_cap"})
        body = self.rfile.read(length) if length else b""
        headers = {"content-type": self.headers.get("content-type", "application/json")}
        url = "https://" + API_HOST + self.path
        self._forward("POST", url, headers, body, API_TIMEOUT, length)

    def _proxy(self, method: str) -> None:
        target = parse_target(self.headers.get("x-target-url"))
        if target is None:
            return self._json(403, {"ok": False, "error": "target_not_allowed"})
        length = 0
        body: bytes | None = None
        if method == "POST":
            got = self._body_length(MAX_PROXY_BODY)
            if got is None:
                return
            length = got
        if not self.server.usage.fits(length):
            return self._json(429, {"ok": False, "error": "relay_daily_cap"})
        if method == "POST":
            body = self.rfile.read(length)
        headers: dict[str, str] = {}
        for name in ("content-type", "range"):
            value = self.headers.get(name)
            if value:
                headers[name] = value
        self._forward(method, target, headers, body, PROXY_TIMEOUT, length)

    def _forward(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: int, sent: int) -> None:
        usage = self.server.usage
        try:
            upstream = self.server.fetch(method, url, headers, body, timeout)  # exactly one attempt, never retried
        except Exception as error:
            usage.add(sent)
            if is_timeout(error):
                return self._json(504, {"ok": False, "error": "upstream_timeout"})
            return self._json(502, {"ok": False, "error": "upstream_unreachable"})
        usage.add(sent)  # counted before the client can see the answer
        chunked = upstream.length is None
        try:
            if chunked:
                self.protocol_version = "HTTP/1.1"  # chunked needs HTTP/1.1; the connection is closed after this response anyway
            self.send_response(upstream.status)
            self.send_header("content-type", upstream.content_type)
            self.send_header("connection", "close")
            if chunked:
                self.send_header("transfer-encoding", "chunked")
            else:
                self.send_header("content-length", str(upstream.length))
            self.end_headers()
            while True:
                chunk = upstream.read(CHUNK)
                if not chunk:
                    break
                usage.add(len(chunk))
                if chunked:
                    self.wfile.write(("%x\r\n" % len(chunk)).encode("ascii") + chunk + b"\r\n")
                else:
                    self.wfile.write(chunk)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")  # final chunk ONLY when the upstream body ended normally
        except Exception:
            pass  # no final chunk / short body: the client sees an incomplete response and must treat it as failed
        finally:
            upstream.close()


def http_json(
    fetch: Callable[..., Upstream], method: str, url: str, headers: dict[str, str], payload: Any, timeout: int
) -> tuple[int, Any]:
    """One JSON request. Returns (status, parsed body or None); (0, None) on any network failure."""
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    send_headers = dict(headers)
    if body is not None:
        send_headers["content-type"] = "application/json"
    try:
        upstream = fetch(method, url, send_headers, body, timeout)
        try:
            raw = upstream.read(MAX_API_BODY)
        finally:
            upstream.close()
        try:
            return upstream.status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return upstream.status, None
    except Exception:
        return 0, None


class Poller:
    """Reads getUpdates from Rubika and gives each update to the Worker, only while the bridge is on."""

    def __init__(self, cfg: dict[str, Any], fetch: Callable[..., Upstream], state_path: Path, clock: Callable[[], float] = time.monotonic):
        self.cfg = cfg
        self.fetch = fetch
        self.state_path = state_path
        self.clock = clock
        self.bridge_on = False
        self.active = False
        self.offset: str | None = None
        self.last_heartbeat = -HEARTBEAT_SECONDS
        self.secret_header = {"x-relay-secret": cfg["secret"]}

    # -- helpers
    def _valid(self, value: Any) -> bool:
        return isinstance(value, str) and 1 <= len(value) <= MAX_OFFSET_CHARS

    def _save_offset(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_name(self.state_path.name + ".tmp")
            tmp.write_text(json.dumps({"offset": self.offset}), encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    def _get_updates(self, offset: str | None, limit: int) -> tuple[list[Any], str | None] | None:
        payload: dict[str, Any] = {"limit": limit}
        if offset:
            payload["offset_id"] = offset
        url = "https://" + API_HOST + "/v3/" + self.cfg["token"] + "/getUpdates"
        status, body = http_json(self.fetch, "POST", url, {}, payload, API_TIMEOUT)
        data = body.get("data") if isinstance(body, dict) else None
        if status != 200 or not isinstance(data, dict) or not isinstance(data.get("updates", []), list):
            return None
        nxt = data.get("next_offset_id")
        return data.get("updates", []), (nxt if self._valid(nxt) else None)

    def _heartbeat(self) -> None:
        status, body = http_json(self.fetch, "POST", self.cfg["worker_url"] + "/api/bridge/heartbeat", self.secret_header, {}, 15)
        if status == 200 and isinstance(body, dict) and isinstance(body.get("bridge_on"), bool):
            self.bridge_on = body["bridge_on"]
        elif status == 401:
            self.bridge_on = False
        self.last_heartbeat = self.clock()

    def _drain_history(self) -> bool:
        """Skip everything Rubika still holds. Nothing is forwarded."""
        offset = self.offset
        for _ in range(MAX_DRAIN_PAGES):
            result = self._get_updates(offset, POLL_LIMIT)
            if result is None:
                return False
            updates, nxt = result
            previous = offset
            if nxt is not None:
                offset = nxt
            if not updates or nxt is None or nxt == previous:
                self.offset = offset
                self._save_offset()
                return True
        return False

    # -- one loop step; returns how many seconds to sleep
    def step(self) -> float:
        if self.clock() - self.last_heartbeat >= HEARTBEAT_SECONDS:
            self._heartbeat()
        if not self.bridge_on:
            self.active = False
            return 15
        if not self.cfg["token"]:
            return 30
        if not self.active:
            if not self._drain_history():
                log("relay: could not skip old updates, retrying")
                return 10
            self.active = True
            log("relay: bridge is on, listening for new messages")
        result = self._get_updates(self.offset, POLL_LIMIT)
        if result is None:
            log("relay: getUpdates failed, retrying")
            return 10
        updates, nxt = result
        for update in updates:
            status, _ = http_json(self.fetch, "POST", self.cfg["worker_url"] + "/bridge/in", self.secret_header, update, 20)
            if status == 403:  # Worker says bridge is off: stop and keep the offset untouched
                self.bridge_on = False
                self.active = False
                return 15
            if status != 200:
                log("relay: Worker did not accept an update, retrying")
                return 10
        if nxt is not None and nxt != self.offset:
            self.offset = nxt
            self._save_offset()
        return 0.5 if updates else 2

    def run_forever(self) -> None:
        while True:
            try:
                delay = self.step()
            except Exception:
                log("relay: unexpected poller error")
                delay = 10
            time.sleep(delay)


def main() -> int:
    try:
        cfg = load_config(dict(os.environ))
    except ConfigError as error:
        log("relay config error: " + str(error))
        return 2
    usage = Usage(DATA_DIR / "usage.json", cfg["daily_cap_bytes"])
    server = RelayServer(("127.0.0.1", cfg["port"]), cfg, usage)
    if cfg["token"]:
        poller = Poller(cfg, real_fetch, DATA_DIR / "offset.json")
        try:
            poller.offset = json.loads((DATA_DIR / "offset.json").read_text(encoding="utf-8")).get("offset")
        except (OSError, ValueError, AttributeError):
            poller.offset = None
        threading.Thread(target=poller.run_forever, daemon=True).start()
    else:
        log("relay: RUBIKA_TOKEN is not set, incoming messages are not polled")
    log("relay: listening on port " + str(cfg["port"]))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
