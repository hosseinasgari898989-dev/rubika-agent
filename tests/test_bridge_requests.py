from __future__ import annotations

import unittest
from unittest import mock

from agent.common import rubika_route

try:
    import requests
except ImportError:  # pragma: no cover
    requests = None

SECRET = "s" * 40
BRIDGE = {"base": "https://a-b.trycloudflare.com/v3", "secret": SECRET, "bridge": True}
DIRECT = {"base": "https://botapi.rubika.ir/v3", "secret": "", "bridge": False}
API = "https://botapi.rubika.ir/v3/T/getMe"
UPLOAD = "https://messengerg2f1.rubika.ir/upload"


def route(value):
    return mock.patch.object(rubika_route, "get_route", return_value=dict(value))


class RewriteTests(unittest.TestCase):
    def test_bridge_rewrites_api_and_file_urls(self):
        with route(BRIDGE):
            self.assertEqual(rubika_route.bridge_request(API),
                             ("https://a-b.trycloudflare.com/v3/T/getMe", {"x-relay-secret": SECRET}))
            self.assertEqual(rubika_route.bridge_request(UPLOAD),
                             ("https://a-b.trycloudflare.com/proxy", {"x-relay-secret": SECRET, "x-target-url": UPLOAD}))

    def test_direct_and_foreign_urls_are_untouched(self):
        with route(DIRECT):
            self.assertEqual(rubika_route.bridge_request(API), (API, {}))
        with route(BRIDGE):
            self.assertEqual(rubika_route.bridge_request("https://example.com/x"), ("https://example.com/x", {}))


@unittest.skipIf(requests is None, "requests is not installed")
class HookTests(unittest.TestCase):
    def test_module_and_session_calls_follow_the_bridge(self):
        seen = []

        def fake(self, method, url, *args, **kwargs):
            seen.append((url, kwargs.get("headers")))

        with mock.patch.object(requests.Session, "request", fake), \
                mock.patch.object(requests.Session, "_rubika_bridge", False, create=True), route(BRIDGE):
            rubika_route.install_requests_bridge()
            rubika_route.install_requests_bridge()
            requests.Session().post(API, json={})
            requests.post(UPLOAD, files={"file": ("a", b"x")})
        self.assertEqual(seen[0], ("https://a-b.trycloudflare.com/v3/T/getMe", {"x-relay-secret": SECRET}))
        self.assertEqual(seen[1][0], "https://a-b.trycloudflare.com/proxy")
        self.assertEqual(seen[1][1]["x-target-url"], UPLOAD)


if __name__ == "__main__":
    unittest.main()
