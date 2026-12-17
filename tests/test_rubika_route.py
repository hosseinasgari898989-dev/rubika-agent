from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from agent.common import rubika_route as route


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "bridge_urls.json"
API_TOKEN = "agent-api-token-that-is-at-least-thirty-two-characters"
RELAY_SECRET = "phone-relay-secret-that-is-at-least-thirty-two-characters"
WORKER_URL = "https://worker.example.test"


class FakeResponse(BytesIO):
    def __init__(self, value: bytes, status: int = 200):
        super().__init__(value)
        self.status = status


class RubikaRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.env = patch.dict(
            os.environ,
            {
                "AGENT_API_BASE_URL": WORKER_URL,
                "AGENT_API_TOKEN": API_TOKEN,
                "PHONE_RELAY_SECRET": RELAY_SECRET,
            },
        )
        self.env.start()
        route.reset_route_cache_for_tests()

    def tearDown(self) -> None:
        route.reset_route_cache_for_tests()
        self.env.stop()

    def _response(self, *, bridge_on: bool = True, bridge_url: str = "https://phone-123.trycloudflare.com/"):
        body = {
            "ok": True,
            "bridge_on": bridge_on,
            "bridge_url": bridge_url,
            "phone_last_seen": None,
            "bot_kind": "api",
            "last_ok": None,
            "last_error": None,
        }
        return FakeResponse(json.dumps(body).encode("utf-8"))

    def test_reads_authenticated_status_and_returns_bridge_route(self):
        with patch.object(route.urllib.request, "urlopen", return_value=self._response()) as open_url:
            result = route.get_route()

        self.assertEqual(
            result,
            {
                "base": "https://phone-123.trycloudflare.com/v3",
                "secret": RELAY_SECRET,
                "bridge": True,
            },
        )
        request = open_url.call_args.args[0]
        self.assertEqual(request.full_url, WORKER_URL + "/api/bridge/status")
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.get_header("Authorization"), "Bearer " + API_TOKEN)
        self.assertEqual(open_url.call_args.kwargs["timeout"], route.STATUS_TIMEOUT_SECONDS)
        self.assertLessEqual(route.STATUS_TIMEOUT_SECONDS, 5)

    def test_bridge_off_or_missing_relay_secret_uses_direct(self):
        with patch.object(route.urllib.request, "urlopen", return_value=self._response(bridge_on=False)):
            self.assertEqual(route.get_route(), route._direct_route())

        route.reset_route_cache_for_tests()
        os.environ["PHONE_RELAY_SECRET"] = "short"
        with patch.object(route.urllib.request, "urlopen", return_value=self._response()):
            self.assertEqual(route.get_route(), route._direct_route())

    def test_invalid_bridge_url_uses_direct(self):
        for address in ("http://phone.trycloudflare.com", "https://phone.trycloudflare.com/path"):
            route.reset_route_cache_for_tests()
            with self.subTest(address=address), patch.object(
                route.urllib.request, "urlopen", return_value=self._response(bridge_url=address)
            ):
                self.assertEqual(route.get_route(), route._direct_route())

    def test_missing_token_does_not_make_request(self):
        os.environ.pop("AGENT_API_TOKEN")
        with patch.object(route.urllib.request, "urlopen") as open_url:
            self.assertEqual(route.get_route(), route._direct_route())
        open_url.assert_not_called()

    def test_http_network_and_invalid_json_fail_to_direct(self):
        with patch.object(route.urllib.request, "urlopen", return_value=FakeResponse(b"{}", status=503)):
            self.assertEqual(route.get_route(), route._direct_route())

        route.reset_route_cache_for_tests()
        with patch.object(route.urllib.request, "urlopen", side_effect=TimeoutError("private timeout detail")):
            self.assertEqual(route.get_route(), route._direct_route())

        route.reset_route_cache_for_tests()
        with patch.object(route.urllib.request, "urlopen", return_value=FakeResponse(b"not-json")):
            self.assertEqual(route.get_route(), route._direct_route())

    def test_result_is_cached_for_30_seconds(self):
        with patch.object(route.time, "monotonic", side_effect=[10.0, 39.9, 40.1]), patch.object(
            route.urllib.request, "urlopen", side_effect=lambda *args, **kwargs: self._response()
        ) as open_url:
            first = route.get_route()
            second = route.get_route()
            third = route.get_route()

        self.assertEqual(first, second)
        self.assertEqual(third, first)
        self.assertEqual(open_url.call_count, 2)

    def test_cache_is_rebuilt_when_api_token_or_relay_secret_changes(self):
        with patch.object(
            route.urllib.request, "urlopen",
            side_effect=lambda *args, **kwargs: self._response(),
        ) as open_url:
            first = route.get_route()
            os.environ["AGENT_API_TOKEN"] = API_TOKEN + "-rotated"
            second = route.get_route()
            os.environ["PHONE_RELAY_SECRET"] = RELAY_SECRET + "-rotated"
            third = route.get_route()

        self.assertEqual(open_url.call_count, 3)
        self.assertEqual(first["secret"], RELAY_SECRET)
        self.assertEqual(second["secret"], RELAY_SECRET)
        self.assertEqual(third["secret"], RELAY_SECRET + "-rotated")
        self.assertEqual(
            open_url.call_args_list[1].args[0].get_header("Authorization"),
            "Bearer " + API_TOKEN + "-rotated",
        )

    @unittest.skipUnless(shutil.which("node"), "node is not available")
    def test_javascript_and_python_regex_parity_uses_one_shared_address_list(self):
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        addresses = fixture["good"] + fixture["bad"]
        python_results = [route.is_bridge_url(address) for address in addresses]
        result = subprocess.run(
            ["node", "tests/rubika_route_check.mjs", "--parity-json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        javascript_results = json.loads(result.stdout)
        self.assertEqual(javascript_results, python_results)
        self.assertEqual(python_results, [True] * len(fixture["good"]) + [False] * len(fixture["bad"]))


if __name__ == "__main__":
    unittest.main()
