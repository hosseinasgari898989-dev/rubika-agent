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



class RaisingResp:
    def __init__(self, n: int):
        self.body = b"A" * n
        self.returned = False

    def read(self, size: int) -> bytes:
        if self.returned:
            raise ConnectionResetError("upstream reset")
        self.returned = True
        return self.body[:size]

    def close(self) -> None:
        pass


class ShortResp(FakeResp):
    pass


def upstream_len(status: int, resp, length: int | None) -> pr.Upstream:
    return pr.Upstream(status, "application/octet-stream", resp, length)


class RelayTruncationTests(ServerCase):
    def proxy_response(self, response, length):
        self.fetch.handler = lambda call: upstream_len(200, response, length)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.putrequest("GET", "/proxy")
        conn.putheader("x-relay-secret", SECRET)
        conn.putheader("x-target-url", "https://files.rubika.ir/x")
        conn.endheaders()
        return conn, conn.getresponse()

    def test_length_is_passed_through(self):
        body = b"A" * 1000
        conn, resp = self.proxy_response(FakeResp(body), 1000)
        try:
            self.assertEqual(resp.getheader("content-length"), "1000")
            self.assertEqual(len(resp.read()), 1000)
        finally:
            conn.close()

    def test_mid_stream_error_is_detectable(self):
        conn, resp = self.proxy_response(RaisingResp(300), 1000)
        try:
            self.assertEqual(resp.getheader("content-length"), "1000")
            with self.assertRaises(http.client.IncompleteRead):
                resp.read()
            self.assertEqual(len(self.fetch.calls), 1)
        finally:
            conn.close()

    def test_early_end_without_error_is_detectable(self):
        conn, resp = self.proxy_response(ShortResp(b"A" * 300), 1000)
        try:
            with self.assertRaises(http.client.IncompleteRead):
                resp.read()
            self.assertEqual(len(self.fetch.calls), 1)
        finally:
            conn.close()

    def test_unknown_length_uses_chunked_and_complete_body_ok(self):
        body = b"B" * 5000
        conn, resp = self.proxy_response(FakeResp(body), None)
        try:
            self.assertEqual(resp.getheader("transfer-encoding"), "chunked")
            self.assertEqual(resp.read(), body)
        finally:
            conn.close()

    def test_unknown_length_mid_stream_error_is_detectable(self):
        conn, resp = self.proxy_response(RaisingResp(300), None)
        try:
            with self.assertRaises(http.client.IncompleteRead):
                resp.read()
            self.assertEqual(len(self.fetch.calls), 1)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
