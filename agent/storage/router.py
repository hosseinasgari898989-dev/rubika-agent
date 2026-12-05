"""Multi-provider storage router: Mega stays primary, extra providers (Rubika vault) take over near full.

- Only media directories rotate (ROTATING_DIRS). Ledgers/state/failed stay on the primary.
- Keys: Mega keeps its plain "/Rubika-Agent/<dir>/<file>" path; the Rubika vault uses "/Rubika-Agent/<dir>/@<name>/<ids>/<file>" (still under the Mega root).
- A provider is skipped for new uploads once used >= switch_percent of its quota (default 85).
- If an upload fails on one provider the next one is tried; the error is raised only if all fail.
- `build_storage()` returns the plain MegaStorage when no extra provider is configured.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from agent.storage.mega import MegaStorage, MegaStorageError
from agent.storage.rubika_vault import RubikaVaultProvider

ROTATING_DIRS = frozenset({"staging", "official"})
_DF_RE = re.compile(r"USED STORAGE:\s*([\d.,]+)\s*([A-Za-z]+)\s+([\d.]+)\s*%", re.IGNORECASE)


def mega_used_fraction(primary: MegaStorage) -> float | None:
    """Parse `mega-df`; None when unknown (treated as 'has room')."""
    try:
        text = primary._run(["mega-df"])
    except Exception:  # noqa: BLE001 - unknown usage must never block uploads
        return None
    match = _DF_RE.search(text or "")
    if not match:
        return None
    return max(0.0, min(1.0, float(match.group(3)) / 100.0))


class StorageRouter:
    def __init__(self, primary: MegaStorage, extras: list | None = None, *,
                 switch_percent: float = 85.0, primary_fraction=None) -> None:
        self.primary = primary
        self.extras = list(extras or [])
        names = [e.name for e in self.extras]
        if len(set(names)) != len(names):
            raise ValueError("duplicate_provider_name")
        self.switch = max(1.0, min(99.0, float(switch_percent))) / 100.0
        self._primary_fraction = primary_fraction or (lambda: mega_used_fraction(primary))
        self._used: dict[str, float] = {}
        self.timings = primary.timings

    @property
    def root(self) -> str:
        return self.primary.root

    def _validate_remote_path(self, remote_path: str) -> str:
        return self.primary._validate_remote_path(remote_path)

    def ensure_directory(self, relative_dir: str = "") -> str:
        return self.primary.ensure_directory(relative_dir)

    def list_directory(self, relative_dir: str = "") -> list[str]:
        """Primary only (callers build Mega keys from these names)."""
        return self.primary.list_directory(relative_dir)

    def verify_roundtrip(self, local_path, relative_dir="staging"):
        return self.primary.verify_roundtrip(local_path, relative_dir)

    # provider selection ------------------------------------------------
    def _provider_for_key(self, key: str):
        for ext in self.extras:
            if ext.owns(key):
                return ext
        if isinstance(key, str) and key.startswith("/"):
            return self.primary
        raise ValueError("unknown_storage_key_provider")

    def _fraction(self, provider) -> float | None:
        if provider is self.primary:
            if "primary" not in self._used:
                value = self._primary_fraction()
                if value is None:
                    return None
                self._used["primary"] = value
            return self._used["primary"]
        if provider.name not in self._used:
            try:
                self._used[provider.name] = provider.used_bytes() / max(1, provider.quota_bytes)
            except Exception:  # noqa: BLE001
                return None
        return self._used[provider.name]

    def _order(self, size: int) -> list:
        everyone = [self.primary] + self.extras
        roomy, full = [], []
        for p in everyone:
            f = self._fraction(p)
            extra = size / max(1, p.quota_bytes) if p is not self.primary else 0.0
            (roomy if (f is None or f + extra < self.switch) else full).append((f if f is not None else 0.0, p))
        full.sort(key=lambda t: t[0])
        return [p for _, p in roomy] + [p for _, p in full]

    def status(self) -> list[dict[str, Any]]:
        out = []
        for p in [self.primary] + self.extras:
            f = self._fraction(p)
            out.append({"name": "mega" if p is self.primary else p.name,
                        "used_percent": None if f is None else round(f * 100, 1),
                        "switch_percent": round(self.switch * 100, 1)})
        return out

    # storage API --------------------------------------------------------
    def upload(self, local_path, relative_dir: str = "staging") -> str:
        first_dir = [p for p in relative_dir.split("/") if p][:1]
        if not self.extras or not first_dir or first_dir[0] not in ROTATING_DIRS:
            return self.primary.upload(local_path, relative_dir)
        size = Path(local_path).stat().st_size
        last: Exception | None = None
        for provider in self._order(size):
            try:
                key = provider.upload(local_path, relative_dir)
            except (MegaStorageError, ValueError, OSError) as exc:
                last = exc
                continue
            f = self._used.get("primary" if provider is self.primary else provider.name)
            if f is not None:
                quota = 1 if provider is self.primary else provider.quota_bytes
                self._used["primary" if provider is self.primary else provider.name] = f + (0 if provider is self.primary else size / quota)
            return key
        raise MegaStorageError("all_storage_providers_failed") from last

    def download(self, key: str, destination_dir) -> Path:
        return self._provider_for_key(key).download(key, destination_dir)

    def delete(self, key: str) -> None:
        self._provider_for_key(key).delete(key)


def _parse_provider(cfg: Mapping[str, Any], env: Mapping[str, str]):
    kind = str(cfg.get("type", "")).lower()
    if kind == "rubika":
        return RubikaVaultProvider(cfg["name"], env.get("RUBIKA_TOKEN", ""), cfg["chat_id"])
    raise ValueError("unknown_provider_type")


def build_storage(env: Mapping[str, str] | None = None, *, root: str = "/Rubika-Agent",
                  timeout_seconds: int = 180):
    """Mega only unless STORAGE_PROVIDERS_JSON lists extra providers (never raises on bad config)."""
    return wrap_storage(MegaStorage(root=root, timeout_seconds=timeout_seconds), env)


def wrap_storage(primary, env: Mapping[str, str] | None = None):
    """Return `primary` itself unless STORAGE_PROVIDERS_JSON lists extra providers."""
    env = os.environ if env is None else env
    raw = (env.get("STORAGE_PROVIDERS_JSON") or "").strip()
    if not raw:
        return primary
    extras = []
    try:
        for cfg in json.loads(raw):
            try:
                extras.append(_parse_provider(cfg, env))
            except (KeyError, ValueError, TypeError):
                continue  # skip a broken entry, keep the others
    except (ValueError, TypeError):
        return primary
    if not extras:
        return primary
    try:
        pct = float(env.get("RUBIKA_STORAGE_SWITCH_PERCENT") or 85)
    except ValueError:
        pct = 85.0
    return StorageRouter(primary, extras, switch_percent=pct)
