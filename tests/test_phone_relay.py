from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path

from agent.relay import phone_relay as pr

SECRET = "relay-test-secret-that-is-at-least-thirty-two-chars"
TOKEN = "TESTTOKEN12345678"


class FakeResp:
    def __init__(self, body: bytes):
        self.body = body
        self.pos = 0

    def read(self, size: int) -> bytes:
        chunk = self.body[self.pos:self.pos + size]
        self.pos += len(chunk)
        return chunk

    def close(self) -> None:
        pass


def upstream(status: int, body: bytes, ctype: str = "application/json") -> pr.Upstream:
    return pr.Upstream(status, ctype, FakeResp(body))


class FakeFetch:
    def __init__(self, handler=None):
        self.calls: list[dict] = []
        self.handler = handler or (lambda call: upstream(200, b'{"status":"OK"}'))

    def __call__(self, method, url, headers, body, timeout):
        call = {"method": method, "url": url, "headers": headers, "body": body, "timeout": timeout}
        self.calls.append(call)
        return self.handler(call)


class ServerCase(unittest.TestCase):
    cap_bytes = 10 * 1024 * 1024

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.fetch = FakeFetch()
        cfg = {"secret": SECRET, "daily_cap_bytes": self.cap_bytes, "port": 0, "worker_url": "https://w.example", "token": TOKEN}
        self.usage = pr.Usage(Path(self.tmp.name) / "usage.json", self.cap_bytes)
        self.server = pr.RelayServer(("127.0.0.1", 0), cfg, self.usage, self.fetch)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None, secret=SECRET, send_length=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest(method, path)
        if secret is not None:
            conn.putheader("x-relay-secret", secret)
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        if body is not None and send_length:
            conn.putheader("content-length", str(len(body)))
        conn.endheaders()
        if body:
            conn.send(body)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data


class RelayServerTests(ServerCase):
    def test_health_needs_secret(self):
        self.assertEqual(self.request("GET", "/health", secret=None)[0], 401)
        self.assertEqual(self.request("GET", "/health", secret="wrong")[0], 401)
        status, body = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"ok": True})
        self.assertEqual(self.fetch.calls, [])

    def test_api_call_is_forwarded_once_to_botapi(self):
        status, body = self.request("POST", "/v3/" + TOKEN + "/sendMessage", b'{"chat_id":"b0"}')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), {"status": "OK"})
        self.assertEqual(len(self.fetch.calls), 1)
        call = self.fetch.calls[0]
        self.assertEqual(call["url"], "https://botapi.rubika.ir/v3/" + TOKEN + "/sendMessage")
        self.assertEqual(call["body"], b'{"chat_id":"b0"}')
        self.assertNotIn("x-relay-secret", {k.lower() for k in call["headers"]})

    def test_bad_api_paths_are_rejected(self):
        for path in ("/v3/short/sendMessage", "/v3/" + TOKEN + "/send/Message", "/v3/" + TOKEN, "/other", "/v3/" + TOKEN + "/1bad"):
            status, _ = self.request("POST", path, b"{}")
            self.assertEqual(status, 404, path)
        self.assertEqual(self.fetch.calls, [])

    def test_missing_length_is_411(self):
        status, _ = self.request("POST", "/v3/" + TOKEN + "/sendMessage", b"{}", send_length=False)
        self.assertEqual(status, 411)
        self.assertEqual(self.fetch.calls, [])

    def test_api_body_too_large(self):
        # Announce an oversized body without sending it: the relay answers 413 before reading any body, so there is no unread data that could reset the socket (sending 1 MB here was racy and failed with BrokenPipeError).
        status, _ = self.request("POST", "/v3/" + TOKEN + "/sendMessage", None, headers={"content-length": str(pr.MAX_API_BODY + 1)})
        self.assertEqual(status, 413)
        self.assertEqual(self.fetch.calls, [])

    def test_proxy_allows_only_single_label_rubika_hosts(self):
        good = "https://messengerg2f1.rubika.ir/upload?x=1"
        status, _ = self.request("POST", "/proxy", b"filebytes", {"x-target-url": good, "content-type": "multipart/form-data; boundary=b"})
        self.assertEqual(status, 200)
        self.assertEqual(self.fetch.calls[-1]["url"], good)
        self.assertEqual(self.fetch.calls[-1]["body"], b"filebytes")
        self.assertEqual(self.fetch.calls[-1]["headers"]["content-type"], "multipart/form-data; boundary=b")
        count = len(self.fetch.calls)
        bad = [
            "https://evil.com/x",
            "https://rubika.ir/x",
            "https://rubika.ir.evil.com/x",
            "https://a.b.rubika.ir/x",
            "https://a.rubika.ir:8443/x",
            "https://a.rubika.ir@evil.com/x",
            "http://a.rubika.ir/x",
            "https://A.rubika.ir.evil.com/x",
            "ftp://a.rubika.ir/x",
            "https://-a.rubika.ir/x",
            "",
        ]
        for target in bad:
            status, _ = self.request("POST", "/proxy", b"x", {"x-target-url": target})
            self.assertEqual(status, 403, target)
        status, _ = self.request("POST", "/proxy", b"x")
        self.assertEqual(status, 403)
        self.assertEqual(len(self.fetch.calls), count)

    def test_proxy_get_streams_and_counts_download(self):
        self.fetch.handler = lambda call: upstream(200, b"A" * 150000, "video/mp4")
        status, body = self.request("GET", "/proxy", headers={"x-target-url": "https://dl1.rubika.ir/f/1"})
        self.assertEqual(status, 200)
        self.assertEqual(len(body), 150000)
        self.assertEqual(self.usage.used, 150000)

    def test_upstream_timeout_is_504_and_never_retried(self):
        def boom(call):
            raise TimeoutError("slow")
        self.fetch.handler = boom
        status, body = self.request("POST", "/v3/" + TOKEN + "/sendFile", b"{}")
        self.assertEqual(status, 504)
        self.assertEqual(json.loads(body)["error"], "upstream_timeout")
        self.assertEqual(len(self.fetch.calls), 1)

    def test_url_error_timeout_is_504_and_other_errors_502(self):
        def timeout_urlerror(call):
            raise urllib.error.URLError(TimeoutError("t"))
        self.fetch.handler = timeout_urlerror
        self.assertEqual(self.request("POST", "/v3/" + TOKEN + "/sendFile", b"{}")[0], 504)

        def refused(call):
            raise ConnectionRefusedError("no")
        self.fetch.handler = refused
        status, body = self.request("POST", "/v3/" + TOKEN + "/sendFile", b"{}")
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body)["error"], "upstream_unreachable")
        self.assertEqual(len(self.fetch.calls), 2)

    def test_upstream_status_is_passed_through(self):
        self.fetch.handler = lambda call: upstream(429, b'{"status":"TOO_MANY"}')
        status, body = self.request("POST", "/v3/" + TOKEN + "/sendMessage", b"{}")
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body)["status"], "TOO_MANY")


class SmallCapTests(ServerCase):
    cap_bytes = 1000

    def test_daily_cap_blocks_before_forwarding(self):
        status, _ = self.request("POST", "/v3/" + TOKEN + "/sendMessage", b"x" * 900)
        self.assertEqual(status, 200)
        status, body = self.request("POST", "/v3/" + TOKEN + "/sendMessage", b"x" * 900)
        self.assertEqual(status, 429)
        self.assertEqual(json.loads(body)["error"], "relay_daily_cap")
        self.assertEqual(len(self.fetch.calls), 1)


class UsageTests(unittest.TestCase):
    def test_persists_and_rolls_over_at_utc_midnight(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "usage.json"
            now = [1_800_000_000.0]
            usage = pr.Usage(path, 100, clock=lambda: now[0])
            usage.add(60)
            self.assertTrue(usage.fits(40))
            self.assertFalse(usage.fits(41))
            again = pr.Usage(path, 100, clock=lambda: now[0])
            self.assertEqual(again.used, 60)
            now[0] += 86400
            self.assertTrue(again.fits(100))
            self.assertEqual(again.used, 0)


class ConfigTests(unittest.TestCase):
    def test_secret_must_be_long_enough(self):
        with self.assertRaises(pr.ConfigError):
            pr.load_config({"PHONE_RELAY_SECRET": "short"})

    def test_defaults_and_clamps(self):
        cfg = pr.load_config({"PHONE_RELAY_SECRET": SECRET})
        self.assertEqual(cfg["daily_cap_bytes"], 300 * 1024 * 1024)
        self.assertEqual(cfg["port"], 8787)
        cfg = pr.load_config({"PHONE_RELAY_SECRET": SECRET, "RELAY_DAILY_MB": "abc", "RELAY_PORT": "x"})
        self.assertEqual(cfg["daily_cap_bytes"], 300 * 1024 * 1024)
        with self.assertRaises(pr.ConfigError):
            pr.load_config({"PHONE_RELAY_SECRET": SECRET, "AGENT_API_BASE_URL": "http://insecure.example"})


class PollerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "offset.json"
        self.cfg = {"secret": SECRET, "daily_cap_bytes": 1, "port": 0, "worker_url": "https://w.example", "token": TOKEN}
        self.now = [0.0]
        self.bridge_on = True
        self.rubika_pages: list = []  # queue of (updates, next_offset)
        self.rubika_payloads: list = []
        self.worker_status = 200
        self.forwarded: list = []
        self.worker_exc = False

        def handler(call):
            url = call["url"]
            if url.endswith("/api/bridge/heartbeat"):
                return upstream(200, json.dumps({"ok": True, "bridge_on": self.bridge_on}).encode())
            if url.endswith("/bridge/in"):
                if self.worker_exc:
                    raise TimeoutError("x")
                self.forwarded.append(json.loads(call["body"]))
                return upstream(self.worker_status, b'{"ok":true}')
            if url.endswith("/getUpdates"):
                self.rubika_payloads.append(json.loads(call["body"]))
                updates, nxt = self.rubika_pages.pop(0) if self.rubika_pages else ([], None)
                data = {"updates": updates}
                if nxt:
                    data["next_offset_id"] = nxt
                return upstream(200, json.dumps({"status": "OK", "data": data}).encode())
            raise AssertionError(url)

        self.fetch = FakeFetch(handler)
        self.poller = pr.Poller(self.cfg, self.fetch, self.state, clock=lambda: self.now[0])

    def tearDown(self):
        self.tmp.cleanup()

    def saved_offset(self):
        return json.loads(self.state.read_text(encoding="utf-8"))["offset"] if self.state.exists() else None

    def test_bridge_off_never_polls_rubika(self):
        self.bridge_on = False
        self.assertEqual(self.poller.step(), 15)
        self.assertEqual(self.rubika_payloads, [])
        self.assertEqual(self.forwarded, [])

    def test_old_history_is_skipped_then_new_updates_are_forwarded(self):
        self.rubika_pages = [
            ([{"id": "old1"}, {"id": "old2"}], "o2"),
            ([{"id": "old3"}], "o3"),
            ([], None),
            ([{"id": "new1"}], "o4"),
        ]
        self.poller.step()  # drain + first poll
        self.assertEqual(self.forwarded, [{"id": "new1"}])
        self.assertEqual(self.saved_offset(), "o4")
        self.assertTrue(self.poller.active)
        self.assertNotIn("offset_id", self.rubika_payloads[0])
        self.assertEqual(self.rubika_payloads[1]["offset_id"], "o2")

    def test_worker_403_stops_without_saving_offset(self):
        self.rubika_pages = [([], "o1"), ([{"id": "n1"}], "o2")]
        self.worker_status = 403
        delay = self.poller.step()
        self.assertEqual(delay, 15)
        self.assertEqual(self.saved_offset(), "o1")
        self.assertFalse(self.poller.active)
        self.assertFalse(self.poller.bridge_on)

    def test_worker_error_keeps_offset_so_update_is_not_lost(self):
        self.rubika_pages = [([], "o1"), ([{"id": "n1"}], "o2")]
        self.worker_exc = True
        delay = self.poller.step()
        self.assertEqual(delay, 10)
        self.assertEqual(self.saved_offset(), "o1")
        self.assertEqual(self.poller.offset, "o1")

    def test_bridge_turning_on_again_skips_what_arrived_while_off(self):
        self.rubika_pages = [([], "o1")]
        self.poller.step()
        self.assertEqual(self.saved_offset(), "o1")
        self.bridge_on = False
        self.now[0] += 61
        self.poller.step()
        self.assertFalse(self.poller.active)
        self.bridge_on = True
        self.now[0] += 61
        self.rubika_pages = [([{"id": "while_off"}], "o9"), ([], None), ([{"id": "fresh"}], "o10")]
        self.forwarded.clear()
        self.poller.step()
        self.assertEqual(self.forwarded, [{"id": "fresh"}])
        self.assertEqual(self.saved_offset(), "o10")

    def test_no_token_means_no_polling(self):
        self.cfg["token"] = ""
        self.assertEqual(self.poller.step(), 30)
        self.assertEqual(self.rubika_payloads, [])

    def test_token_is_never_printed(self):
        import contextlib
        import io
        buffer = io.StringIO()
        self.rubika_pages = []
        self.fetch.handler = lambda call: upstream(500, b"{}")
        with contextlib.redirect_stdout(buffer):
            self.poller.step()
        self.assertNotIn(TOKEN, buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
