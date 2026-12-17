"""Rubika vault: a private channel used as free file storage (no extra account, no card).

Calls are the same ones already proven live by art_publish.py: requestSendFile -> upload -> sendFile,
getFile -> download_url, deleteMessage. Key: "/Rubika-Agent/<dir>/@<name>/<file_id>/<message_id>/<filename>"
(starts with the Mega root so every existing key check passes; Mega cleanups ignore it).
Usage cannot be measured, so used_bytes() is 0 and the vault is meant to be the LAST provider.
"""
from __future__ import annotations

import mimetypes
import re
from pathlib import Path

import requests

from agent.common import rubika_route
from agent.storage.mega import MegaStorageError

API = "https://botapi.rubika.ir/v3"
ROOT = "/Rubika-Agent"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_VIDEO_BYTES = 50 * 1024 * 1024
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,19}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
_VIDEO = {".mp4", ".m4v", ".mov", ".webm"}
_IMAGE = {".png", ".jpg", ".jpeg", ".webp"}


def _expected_length(resp) -> int | None:
    """Size announced by the server, or None when it is unknown or the body is content-encoded."""
    try:
        if resp.headers.get("content-encoding"):
            return None
        value = int(resp.headers.get("content-length"))
    except (AttributeError, TypeError, ValueError):
        return None
    return value if value >= 0 else None


class RubikaVaultProvider:
    kind = "rubika"

    def __init__(self, name, token, chat_id, quota_bytes=1024 ** 4, timeout_seconds=120, session=None):
        if not _NAME.match(name or ""):
            raise ValueError("invalid_provider_name")
        if not token or not chat_id:
            raise ValueError("vault_token_or_chat_missing")
        self.name, self.token, self.chat_id = name, token, chat_id
        self.quota_bytes, self.timeout = int(quota_bytes), timeout_seconds
        self.session = session or requests.Session()
        self.root = ROOT
        self.timings = {"mega_calls": 0, "mega_ms": 0.0}

    def owns(self, key) -> bool:
        if not isinstance(key, str) or not key.startswith(ROOT + "/"):
            return False
        parts = key[len(ROOT) + 1:].split("/")
        return len(parts) == 5 and parts[1] == "@" + self.name

    def _call(self, method, payload):
        try:
            url, extra = rubika_route.api_request(self.token, method)
            resp = self.session.post(url, json=payload, timeout=self.timeout,
                                     headers={"User-Agent": "rubika-agent-brain/1.0", **extra})
            data = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise MegaStorageError(f"{self.name}_{method}_network_error") from exc
        if data.get("status") != "OK":
            raise MegaStorageError(f"{self.name}_{method}_{str(data.get('status_det') or data.get('status'))[:30]}")
        return data.get("data") or {}

    def _parse(self, key):
        if not self.owns(key):
            raise ValueError("key_not_for_this_provider")
        parts = key[len(ROOT) + 1:].split("/")
        if not _ID.match(parts[2]) or not _ID.match(parts[3]):
            raise ValueError("invalid_vault_key")
        if parts[4] in {"", ".", ".."} or "\\" in parts[4]:
            raise ValueError("invalid_vault_key")
        return parts[0], parts[2], parts[3], parts[4]

    def upload(self, local_path, relative_dir="staging") -> str:
        path = Path(local_path)
        if not path.is_file() or path.stat().st_size <= 0:
            raise MegaStorageError("local_file_missing_or_empty")
        folder = "/".join(p for p in relative_dir.split("/") if p) or "staging"
        if ".." in folder.split("/") or "/" in folder:
            raise ValueError("invalid_relative_directory")
        suffix = path.suffix.lower()
        kind = "Video" if suffix in _VIDEO else "Image" if suffix in _IMAGE else "File"
        limit = MAX_IMAGE_BYTES if kind == "Image" else MAX_VIDEO_BYTES
        if path.stat().st_size > limit:
            raise MegaStorageError(f"{self.name}_file_too_large")
        upload_url = str(self._call("requestSendFile", {"type": "File"}).get("upload_url") or "")  # File keeps the exact bytes
        if not upload_url.startswith("https://"):
            raise MegaStorageError(f"{self.name}_upload_url_invalid")
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        try:
            with path.open("rb") as fh:
                target_url, extra = rubika_route.file_request(upload_url)
                resp = self.session.post(target_url, files={"file": (path.name, fh, mime)}, timeout=self.timeout,
                                         headers={"User-Agent": "rubika-agent-brain/1.0", **extra})
            file_id = str(((resp.json() or {}).get("data") or {}).get("file_id") or "")
        except (requests.RequestException, ValueError) as exc:
            raise MegaStorageError(f"{self.name}_upload_network_error") from exc
        if not _ID.match(file_id):
            raise MegaStorageError(f"{self.name}_upload_no_file_id")
        sent = self._call("sendFile", {"chat_id": self.chat_id, "file_id": file_id, "text": "vault"})
        message_id = str(sent.get("message_id") or "")
        if not _ID.match(message_id):
            raise MegaStorageError(f"{self.name}_send_no_message_id")
        return f"{ROOT}/{folder}/@{self.name}/{file_id}/{message_id}/{path.name}"

    def download(self, key, destination_dir) -> Path:
        _folder, file_id, _mid, filename = self._parse(key)
        url = str(self._call("getFile", {"file_id": file_id}).get("download_url") or "")
        if not url.startswith("https://"):
            raise MegaStorageError(f"{self.name}_download_url_invalid")
        dest = Path(destination_dir)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / filename
        try:
            source_url, extra = rubika_route.file_request(url)
            resp = self.session.get(source_url, stream=True, timeout=self.timeout, headers={"User-Agent": "rubika-agent-brain/1.0", **extra})
            if resp.status_code >= 400:
                raise MegaStorageError(f"{self.name}_download_http_{resp.status_code}")
            expected = _expected_length(resp)
            received = 0
            with target.open("wb") as fh:
                for chunk in resp.iter_content(1024 * 1024):
                    fh.write(chunk)
                    received += len(chunk)
        except requests.RequestException as exc:
            target.unlink(missing_ok=True)
            raise MegaStorageError(f"{self.name}_download_network_error") from exc
        if expected is not None and received != expected:
            target.unlink(missing_ok=True)
            raise MegaStorageError(f"{self.name}_download_incomplete")
        if not target.is_file() or target.stat().st_size <= 0:
            raise MegaStorageError("download_output_missing")
        return target

    def delete(self, key) -> None:
        _folder, _fid, message_id, _name = self._parse(key)
        self._call("deleteMessage", {"chat_id": self.chat_id, "message_id": message_id})

    def list_directory(self, relative_dir="") -> list[str]:
        return []  # the vault cannot list; callers keep keys in the ledger

    def used_bytes(self) -> int:
        return 0
