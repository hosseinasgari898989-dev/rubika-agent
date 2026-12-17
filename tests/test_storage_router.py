from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.storage.mega import MegaStorage, MegaStorageError
from agent.storage.rubika_vault import RubikaVaultProvider
from agent.storage.router import StorageRouter, build_storage, mega_used_fraction, wrap_storage


class FakeMega:
    root = "/Rubika-Agent"
    timings = {"mega_calls": 0, "mega_ms": 0.0}

    def __init__(self, fail=False):
        self.uploads, self.deleted, self.fail = [], [], fail

    def upload(self, path, rel="staging"):
        if self.fail:
            raise MegaStorageError("megacmd_command_failed_put")
        self.uploads.append((str(path), rel))
        return f"/Rubika-Agent/{rel}/{Path(path).name}"

    def download(self, key, dest):
        return Path(dest) / "m"

    def delete(self, key):
        self.deleted.append(key)

    def list_directory(self, rel=""):
        return ["a.mp4"]

    def _validate_remote_path(self, p):
        return p


class FakeExtra:
    kind = "fake"

    def __init__(self, name, used=0, quota=100, fail=False):
        self.name, self.used, self.quota_bytes, self.fail = name, used, quota, fail
        self.root = "/Rubika-Agent"
        self.uploads, self.deleted = [], []

    def owns(self, key):
        return key.startswith(self.name + ":/")

    def used_bytes(self):
        return self.used

    def upload(self, path, rel="staging"):
        if self.fail:
            raise MegaStorageError(self.name + "_http_500")
        self.uploads.append(rel)
        return f"{self.name}:/Rubika-Agent/{rel}/{Path(path).name}"

    def download(self, key, dest):
        return Path(dest) / self.name

    def delete(self, key):
        self.deleted.append(key)


def tmpfile(size=10):
    d = tempfile.mkdtemp()
    p = Path(d) / "v.mp4"
    p.write_bytes(b"x" * size)
    return p


class RouterTests(unittest.TestCase):
    def test_primary_used_while_below_threshold(self):
        m, e = FakeMega(), FakeExtra("r2")
        r = StorageRouter(m, [e], primary_fraction=lambda: 0.50)
        self.assertTrue(r.upload(tmpfile(), "staging").startswith("/Rubika-Agent/"))
        self.assertEqual(e.uploads, [])

    def test_switches_to_extra_at_85_percent(self):
        m, e = FakeMega(), FakeExtra("r2")
        r = StorageRouter(m, [e], primary_fraction=lambda: 0.86)
        self.assertTrue(r.upload(tmpfile(), "staging").startswith("r2:/"))
        self.assertEqual(m.uploads, [])

    def test_skips_full_extra_and_uses_next(self):
        m, a, b = FakeMega(), FakeExtra("r2", used=90), FakeExtra("b2", used=10)
        r = StorageRouter(m, [a, b], primary_fraction=lambda: 0.90)
        self.assertTrue(r.upload(tmpfile(), "official").startswith("b2:/"))

    def test_all_full_picks_least_full(self):
        m, a = FakeMega(), FakeExtra("r2", used=95)
        r = StorageRouter(m, [a], primary_fraction=lambda: 0.90)
        self.assertTrue(r.upload(tmpfile(), "staging").startswith("/Rubika-Agent/"))

    def test_failover_when_provider_errors(self):
        m, a = FakeMega(fail=True), FakeExtra("r2")
        r = StorageRouter(m, [a], primary_fraction=lambda: 0.10)
        self.assertTrue(r.upload(tmpfile(), "staging").startswith("r2:/"))

    def test_all_fail_raises(self):
        r = StorageRouter(FakeMega(fail=True), [FakeExtra("r2", fail=True)], primary_fraction=lambda: 0.1)
        with self.assertRaises(MegaStorageError):
            r.upload(tmpfile(), "staging")

    def test_state_and_failed_always_primary(self):
        m, e = FakeMega(), FakeExtra("r2")
        r = StorageRouter(m, [e], primary_fraction=lambda: 0.99)
        for d in ("state", "failed", "ledger/x"):
            self.assertTrue(r.upload(tmpfile(), d).startswith("/Rubika-Agent/"))
        self.assertEqual(e.uploads, [])

    def test_unknown_mega_usage_does_not_block(self):
        m, e = FakeMega(), FakeExtra("r2")
        r = StorageRouter(m, [e], primary_fraction=lambda: None)
        self.assertTrue(r.upload(tmpfile(), "staging").startswith("/Rubika-Agent/"))

    def test_download_delete_dispatch_by_key(self):
        m, e = FakeMega(), FakeExtra("r2")
        r = StorageRouter(m, [e], primary_fraction=lambda: 0.1)
        r.delete("r2:/Rubika-Agent/staging/a.mp4")
        r.delete("/Rubika-Agent/staging/b.mp4")
        self.assertEqual(e.deleted, ["r2:/Rubika-Agent/staging/a.mp4"])
        self.assertEqual(m.deleted, ["/Rubika-Agent/staging/b.mp4"])
        with self.assertRaises(ValueError):
            r.delete("zzz:/Rubika-Agent/x")

    def test_duplicate_names_rejected(self):
        with self.assertRaises(ValueError):
            StorageRouter(FakeMega(), [FakeExtra("r2"), FakeExtra("r2")])

    def test_mega_df_parse(self):
        class P:
            def _run(self, a):
                return "Cloud drive\nUSED STORAGE:  8.60 GBytes   86.00% of 10.00 GBytes\n"
        self.assertAlmostEqual(mega_used_fraction(P()), 0.86)

        class Q:
            def _run(self, a):
                raise MegaStorageError("x")
        self.assertIsNone(mega_used_fraction(Q()))

    def test_build_storage_default_and_bad_config(self):
        self.assertIsInstance(build_storage({}), MegaStorage)
        self.assertIsInstance(build_storage({"STORAGE_PROVIDERS_JSON": "not json"}), MegaStorage)
        self.assertIsInstance(build_storage({"STORAGE_PROVIDERS_JSON": json.dumps([{"type": "rubika"}])}), MegaStorage)
        cfg = [{"name": "rb", "type": "rubika", "chat_id": "c0vault"}]
        env = {"STORAGE_PROVIDERS_JSON": json.dumps(cfg), "RUBIKA_STORAGE_SWITCH_PERCENT": "80", "RUBIKA_TOKEN": "t"}
        r = build_storage(env)
        self.assertIsInstance(r, StorageRouter)
        self.assertAlmostEqual(r.switch, 0.8)


class FakeResp:
    def __init__(self, payload=None, status=200, chunks=None):
        self.payload, self.status_code, self._chunks = payload or {}, status, chunks or [b"data"]

    def json(self):
        return self.payload

    def iter_content(self, n):
        return iter(self._chunks)


class FakeDownloadResp(FakeResp):
    def __init__(self, chunks, headers=None, status=200):
        super().__init__(status=status, chunks=chunks)
        self.headers = headers or {}


class FailingDownloadResp(FakeDownloadResp):
    def iter_content(self, n):
        import requests
        yield b"partial"
        raise requests.ConnectionError("connection reset")


class FakeSession:
    def __init__(self, posts=(), gets=()):
        self.posts, self.gets, self.calls = list(posts), list(gets), []

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return self.posts.pop(0)

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        return self.gets.pop(0)


def ok(data):
    return FakeResp({"status": "OK", "data": data})


class VaultTests(unittest.TestCase):
    def vault(self, posts=(), gets=()):
        s = FakeSession(posts, gets)
        return RubikaVaultProvider("rb", "TOKEN", "c0chat", session=s), s

    def test_upload_returns_key_with_ids(self):
        v, s = self.vault([ok({"upload_url": "https://up.example/x"}), FakeResp({"data": {"file_id": "123"}}), ok({"message_id": "77"})])
        key = v.upload(tmpfile(), "staging")
        self.assertEqual(key, "/Rubika-Agent/staging/@rb/123/77/v.mp4")
        self.assertIn("/TOKEN/requestSendFile", s.calls[0][1])
        self.assertEqual(s.calls[0][2]["json"], {"type": "File"})
        self.assertEqual(s.calls[2][2]["json"]["chat_id"], "c0chat")

    def test_upload_errors_become_storage_errors(self):
        v, _ = self.vault([FakeResp({"status": "INVALID_INPUT", "status_det": "bad"})])
        with self.assertRaises(MegaStorageError):
            v.upload(tmpfile(), "staging")
        v2, _ = self.vault([ok({"upload_url": "http://insecure"})])
        with self.assertRaises(MegaStorageError):
            v2.upload(tmpfile(), "staging")
        v3, _ = self.vault([ok({"upload_url": "https://up.example/x"}), FakeResp({"data": {}})])
        with self.assertRaises(MegaStorageError):
            v3.upload(tmpfile(), "staging")

    def test_download_writes_file(self):
        v, _ = self.vault([ok({"download_url": "https://dl.example/f"})], [FakeResp(chunks=[b"ab", b"cd"])])
        out = v.download("/Rubika-Agent/staging/@rb/123/77/v.mp4", tempfile.mkdtemp())
        self.assertEqual(out.read_bytes(), b"abcd")

    def test_download_rejects_short_content_length_and_removes_partial_file(self):
        folder = Path(tempfile.mkdtemp())
        response = FakeDownloadResp([b"x" * 300], headers={"content-length": "1000"})
        v, _ = self.vault([ok({"download_url": "https://dl.example/f"})], [response])
        with self.assertRaisesRegex(MegaStorageError, "incomplete"):
            v.download("/Rubika-Agent/staging/@rb/123/77/v.mp4", folder)
        self.assertFalse((folder / "v.mp4").exists())

    def test_download_network_error_removes_partial_file(self):
        folder = Path(tempfile.mkdtemp())
        v, _ = self.vault([ok({"download_url": "https://dl.example/f"})], [FailingDownloadResp([])])
        with self.assertRaisesRegex(MegaStorageError, "network_error"):
            v.download("/Rubika-Agent/staging/@rb/123/77/v.mp4", folder)
        self.assertFalse((folder / "v.mp4").exists())

    def test_download_with_matching_content_length_succeeds(self):
        folder = Path(tempfile.mkdtemp())
        v, _ = self.vault(
            [ok({"download_url": "https://dl.example/f"})],
            [FakeDownloadResp([b"ab", b"cd"], headers={"content-length": "4"})],
        )
        out = v.download("/Rubika-Agent/staging/@rb/123/77/v.mp4", folder)
        self.assertEqual(out.read_bytes(), b"abcd")

    def test_download_without_content_length_still_succeeds(self):
        folder = Path(tempfile.mkdtemp())
        v, _ = self.vault(
            [ok({"download_url": "https://dl.example/f"})],
            [FakeDownloadResp([b"abcd"], headers={})],
        )
        out = v.download("/Rubika-Agent/staging/@rb/123/77/v.mp4", folder)
        self.assertEqual(out.read_bytes(), b"abcd")

    def test_delete_calls_deleteMessage(self):
        v, s = self.vault([ok({})])
        v.delete("/Rubika-Agent/staging/@rb/123/77/v.mp4")
        self.assertIn("/deleteMessage", s.calls[0][1])
        self.assertEqual(s.calls[0][2]["json"], {"chat_id": "c0chat", "message_id": "77"})

    def test_key_safety(self):
        v, _ = self.vault()
        for bad in ("/Rubika-Agent/staging/@rb/../77/v.mp4", "/Rubika-Agent/staging/@rb/1/2", "/Rubika-Agent/staging/@zz/1/2/v.mp4",
                    "/other/staging/@rb/1/2/v.mp4", "/Rubika-Agent/staging/@rb/1/2/..", "/Rubika-Agent/staging/v.mp4"):
            with self.assertRaises(ValueError):
                v._parse(bad)
        with self.assertRaises(ValueError):
            RubikaVaultProvider("Bad Name", "t", "c")
        with self.assertRaises(ValueError):
            RubikaVaultProvider("rb", "", "c")

    def test_router_dispatches_vault_and_mega_keys(self):
        v, s = self.vault([ok({})])
        m = FakeMega()
        r = StorageRouter(m, [v], primary_fraction=lambda: 0.1)
        r.delete("/Rubika-Agent/staging/@rb/123/77/v.mp4")
        self.assertIn("/deleteMessage", s.calls[0][1])
        r.delete("/Rubika-Agent/staging/b.mp4")
        self.assertEqual(m.deleted, ["/Rubika-Agent/staging/b.mp4"])

    def test_wrap_storage_returns_primary_without_config(self):
        m = FakeMega()
        self.assertIs(wrap_storage(m, {}), m)
        self.assertIs(wrap_storage(m, {"STORAGE_PROVIDERS_JSON": "bad"}), m)
        cfg = json.dumps([{"name": "rb", "type": "rubika", "chat_id": "c0vault"}])
        r = wrap_storage(m, {"STORAGE_PROVIDERS_JSON": cfg, "RUBIKA_TOKEN": "t"})
        self.assertIsInstance(r, StorageRouter)
        self.assertIs(r.primary, m)

    def test_size_limits_by_type(self):
        v, s = self.vault()
        big = Path(tempfile.mkdtemp()) / "v.mp4"
        with big.open("wb") as fh:
            fh.truncate(50 * 1024 * 1024 + 1)
        with self.assertRaises(MegaStorageError):
            v.upload(big, "staging")
        img = Path(tempfile.mkdtemp()) / "a.png"
        with img.open("wb") as fh:
            fh.truncate(10 * 1024 * 1024 + 1)
        with self.assertRaises(MegaStorageError):
            v.upload(img, "staging")
        self.assertEqual(s.calls, [])

    def test_router_uses_vault_when_mega_full(self):
        v, _ = self.vault([ok({"upload_url": "https://up.example/x"}), FakeResp({"data": {"file_id": "9"}}), ok({"message_id": "5"})])
        r = StorageRouter(FakeMega(), [v], primary_fraction=lambda: 0.9)
        self.assertEqual(r.upload(tmpfile(), "staging"), "/Rubika-Agent/staging/@rb/9/5/v.mp4")


if __name__ == "__main__":
    unittest.main()
