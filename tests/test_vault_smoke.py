from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.storage import vault_smoke
from agent.storage.mega import MegaStorageError


class GoodVault:
    def __init__(self):
        self.deleted = []

    def upload(self, path, rel="staging"):
        self.data = Path(path).read_bytes()
        return "/Rubika-Agent/staging/@rb/1/2/x.png"

    def download(self, key, dest):
        Path(dest).mkdir(parents=True, exist_ok=True)
        out = Path(dest) / "x.png"
        out.write_bytes(self.data)
        return out

    def delete(self, key):
        self.deleted.append(key)


class BadHashVault(GoodVault):
    def download(self, key, dest):
        out = super().download(key, dest)
        out.write_bytes(b"other")
        return out


class FailingUpload(GoodVault):
    def upload(self, path, rel="staging"):
        raise MegaStorageError("rb_sendFile_INVALID_ACCESS")


class VaultSmokeTests(unittest.TestCase):
    def test_round_trip_ok_and_deletes(self):
        v = GoodVault()
        report = vault_smoke.run({}, v)
        self.assertTrue(report["ok"])
        self.assertEqual(report["sizes"][0], report["sizes"][1])
        self.assertEqual(v.deleted, ["/Rubika-Agent/staging/@rb/1/2/x.png"])

    def test_hash_mismatch_fails_but_still_deletes(self):
        v = BadHashVault()
        report = vault_smoke.run({}, v)
        self.assertFalse(report["ok"])
        self.assertEqual(len(v.deleted), 1)

    def test_upload_error_reported_without_secrets(self):
        report = vault_smoke.run({}, FailingUpload())
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "rb_sendFile_INVALID_ACCESS")

    def test_not_configured(self):
        self.assertEqual(vault_smoke.run({})["error"], "vault_not_configured")
        self.assertEqual(vault_smoke.run({"STORAGE_PROVIDERS_JSON": "bad"})["error"], "vault_not_configured")
        cfg = json.dumps([{"type": "rubika", "name": "rb", "chat_id": "c0x"}])
        self.assertEqual(vault_smoke.run({"STORAGE_PROVIDERS_JSON": cfg})["error"], "vault_not_configured")

    def test_tiny_png_is_a_png(self):
        self.assertTrue(vault_smoke.tiny_png(5).startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertNotEqual(vault_smoke.tiny_png(1), vault_smoke.tiny_png(2))


if __name__ == "__main__":
    unittest.main()
