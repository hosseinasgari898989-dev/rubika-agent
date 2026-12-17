from __future__ import annotations

import unittest
from unittest import mock

from agent.common import rubika_route
from agent.source import art_publish, media_download
from agent.storage.rubika_vault import RubikaVaultProvider

SECRET = "s" * 40
BRIDGE = {"base": "https://a-b.trycloudflare.com/v3", "secret": SECRET, "bridge": True}
DIRECT = {"base": "https://botapi.rubika.ir/v3", "secret": "", "bridge": False}
UPLOAD = "https://messengerg2f1.rubika.ir/upload?x=1"


def route(value):
    return mock.patch.object(rubika_route, "get_route", return_value=dict(value))


class HelperTests(unittest.TestCase):
    def test_direct_is_unchanged(self):
        with route(DIRECT):
            self.assertEqual(rubika_route.api_request("T", "getMe"), ("https://botapi.rubika.ir/v3/T/getMe", {}))
            self.assertEqual(rubika_route.file_request(UPLOAD), (UPLOAD, {}))

    def test_bridge_urls_and_headers(self):
        with route(BRIDGE):
            self.assertEqual(rubika_route.api_request("T", "getMe"),
                             ("https://a-b.trycloudflare.com/v3/T/getMe", {"x-relay-secret": SECRET}))
            self.assertEqual(rubika_route.file_request(UPLOAD),
                             ("https://a-b.trycloudflare.com/proxy", {"x-relay-secret": SECRET, "x-target-url": UPLOAD}))

    def test_non_rubika_file_url_never_gets_the_secret(self):
        with route(BRIDGE):
            for url in ("https://example.com/f", "https://rubika.ir.example.com/f"):
                self.assertEqual(rubika_route.file_request(url), (url, {}))


class CallerTests(unittest.TestCase):
    def test_api_call_goes_through_bridge_once(self):
        with route(BRIDGE), mock.patch.object(art_publish, "_json_call", return_value={"status": "OK", "data": {}}) as call:
            art_publish._rubika("T", "sendFile", {})
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args[0], "https://a-b.trycloudflare.com/v3/T/sendFile")
        self.assertEqual(call.call_args.args[2], {"x-relay-secret": SECRET})

    def test_upload_goes_through_proxy(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b'{"data":{"file_id":"f1"}}'
        with route(BRIDGE), mock.patch.object(art_publish.urllib.request, "urlopen", return_value=response) as urlopen:
            self.assertEqual(art_publish._upload(UPLOAD, b"x", "video.mp4"), "f1")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://a-b.trycloudflare.com/proxy")
        self.assertEqual(request.get_header("X-target-url"), UPLOAD)

    def test_vault_api_call_goes_through_bridge(self):
        session = mock.Mock()
        session.post.return_value.json.return_value = {"status": "OK", "data": {}}
        with route(BRIDGE):
            RubikaVaultProvider("vault", "T", "c0", session=session)._call("getFile", {})
        self.assertEqual(session.post.call_args.args[0], "https://a-b.trycloudflare.com/v3/T/getFile")
        self.assertEqual(session.post.call_args.kwargs["headers"]["x-relay-secret"], SECRET)

    def test_direct_send_limit_is_10_mb_only_through_bridge(self):
        with route(BRIDGE):
            self.assertEqual(media_download.direct_bytes({}), 10 * 1024 * 1024)
            self.assertEqual(media_download.direct_bytes({"RUBIKA_DL_MAX_MB": "5"}), 5 * 1024 * 1024)
        with route(DIRECT):
            self.assertEqual(media_download.direct_bytes({}), 40 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
