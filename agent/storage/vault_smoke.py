"""Manual live check of the Rubika vault: upload -> download -> compare hash -> delete the message.

Reads RUBIKA_TOKEN and STORAGE_PROVIDERS_JSON from the environment and prints a short JSON report
(no tokens). Exit code 0 only when every step worked.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

from agent.storage.mega import MegaStorageError
from agent.storage.router import _parse_provider


def tiny_png(seed: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    raw = b"\x00" + bytes([seed % 256, (seed // 256) % 256, 128])
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def find_vault(env):
    for cfg in json.loads(env.get("STORAGE_PROVIDERS_JSON") or "[]"):
        if str(cfg.get("type", "")).lower() == "rubika":
            return _parse_provider(cfg, env)
    return None


def run(env, provider=None) -> dict:
    report = {"ok": False, "steps": {}}
    try:
        provider = provider or find_vault(env)
    except (ValueError, KeyError, TypeError):
        provider = None
    if provider is None:
        report["error"] = "vault_not_configured"
        return report
    key = None
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / f"vault_smoke_{int(time.time())}.png"
        src.write_bytes(tiny_png(int(time.time())))
        want = hashlib.sha256(src.read_bytes()).hexdigest()
        try:
            key = provider.upload(src, "staging")
            report["steps"]["upload"] = "ok"
            got = provider.download(key, Path(tmp) / "back")
            report["steps"]["download"] = "ok"
            data_out = got.read_bytes()
            report["steps"]["hash_match"] = hashlib.sha256(data_out).hexdigest() == want
            report["sizes"] = [src.stat().st_size, len(data_out)]
        except MegaStorageError as exc:
            report["error"] = str(getattr(exc, "code", exc))[:80]
        finally:
            if key:
                try:
                    provider.delete(key)
                    report["steps"]["delete"] = "ok"
                except MegaStorageError as exc:
                    report["steps"]["delete"] = "failed:" + str(getattr(exc, "code", exc))[:60]
    report["ok"] = (report["steps"].get("upload") == "ok" and report["steps"].get("download") == "ok"
                    and report["steps"].get("hash_match") is True and report["steps"].get("delete") == "ok")
    return report


def main() -> int:
    report = run(os.environ)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
