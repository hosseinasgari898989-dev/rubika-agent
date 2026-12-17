import contextlib
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.source import song_download as sd  # noqa: E402
from agent.source import art_publish as ap  # noqa: E402


class FakeURLResponse:
    def __init__(self, body, headers=None):
        self.body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, size):
        return self.body[:size]


class FakeRequestsResponse:
    def __init__(self, chunks, headers=None, url="https://dl.example/f"):
        self.chunks = list(chunks)
        self.headers = headers or {}
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size):
        yield from self.chunks


class DownloadCompletenessTests(unittest.TestCase):
    def setUp(self):
        # Keep rubika_route.file_request on its normal direct route without making a Worker status request.
        self.direct_env = mock.patch.dict(
            "os.environ",
            {"AGENT_API_TOKEN": "", "PHONE_RELAY_SECRET": ""},
        )
        self.direct_env.start()
        self.addCleanup(self.direct_env.stop)

    def test_art_short_body_is_rejected(self):
        body = b"A" * 300
        response = FakeURLResponse(body, {"Content-Length": "1000"})
        with mock.patch.object(ap.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "download_incomplete"):
                ap._download("https://files.rubika.ir/x")

    def test_art_complete_body_ok(self):
        body = b"A" * 300
        response = FakeURLResponse(body, {"Content-Length": str(len(body))})
        with mock.patch.object(ap.urllib.request, "urlopen", return_value=response):
            self.assertEqual(ap._download("https://files.rubika.ir/x"), body)

    def test_art_without_length_ok(self):
        body = b"A" * 300
        response = FakeURLResponse(body, {})
        with mock.patch.object(ap.urllib.request, "urlopen", return_value=response):
            self.assertEqual(ap._download("https://files.rubika.ir/x"), body)

    def test_art_content_encoded_skips_check(self):
        body = b"A" * 300
        response = FakeURLResponse(
            body,
            {"Content-Length": "1000", "Content-Encoding": "gzip"},
        )
        with mock.patch.object(ap.urllib.request, "urlopen", return_value=response):
            self.assertEqual(ap._download("https://files.rubika.ir/x"), body)

    def _song_download(self, folder, chunks, headers):
        response = FakeRequestsResponse(chunks, headers)
        dest = Path(folder) / "song.mp3"
        with mock.patch("requests.get", return_value=response):
            sd._fetch_file("https://dl.example/f", str(dest))
        return dest

    def test_song_short_body_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "song.mp3"
            response = FakeRequestsResponse([b"S" * 300], {"Content-Length": "1000"})
            with mock.patch("requests.get", return_value=response):
                with self.assertRaisesRegex(ValueError, "download_incomplete"):
                    sd._fetch_file("https://dl.example/f", str(dest))
            self.assertFalse(dest.exists())

    def test_song_complete_body_ok(self):
        body = b"S" * 300
        with tempfile.TemporaryDirectory() as folder:
            dest = self._song_download(folder, [body], {"Content-Length": str(len(body))})
            self.assertEqual(dest.read_bytes(), body)

    def test_song_without_length_ok(self):
        body = b"S" * 300
        with tempfile.TemporaryDirectory() as folder:
            dest = self._song_download(folder, [body], {})
            self.assertEqual(dest.read_bytes(), body)

    def test_song_content_encoded_skips_check(self):
        body = b"S" * 300
        with tempfile.TemporaryDirectory() as folder:
            dest = self._song_download(
                folder,
                [body],
                {"Content-Length": "1000", "Content-Encoding": "gzip"},
            )
            self.assertEqual(dest.read_bytes(), body)


if __name__ == "__main__":
    unittest.main()
