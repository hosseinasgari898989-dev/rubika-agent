"""Deletes expired temporary MEGA files created for big downloads. --check only reports whether there is work."""
from __future__ import annotations

import os
import sys

from agent.source import dl_mega_link
from agent.source.art_publish import _api


def run(env: dict, argv: list[str]) -> int:
    for name in ("AGENT_API_BASE_URL", "AGENT_API_TOKEN"):
        if not env.get(name):
            print("dl_cleanup_missing_" + name.lower())
            return 1
    items = _api(env, "/api/dl/expired", {}).get("items") or []
    if "--check" in argv:
        out = env.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a", encoding="utf-8") as handle:
                handle.write("has_work=%s\n" % ("true" if items else "false"))
        print("dl_cleanup_pending", len(items))
        return 0
    if not items:
        print("dl_cleanup_empty")
        return 0
    if not (dl_mega_link.ensure_megacmd() and dl_mega_link.login(env)):
        print("dl_cleanup_mega_unavailable")
        return 1
    try:
        if not dl_mega_link.ensure_folders():
            print("dl_cleanup_mega_unavailable")
            return 1
        for item in items:
            try:
                result = dl_mega_link.delete_if_present(str(item.get("remote_path") or ""))
                _api(env, "/api/dl/expired_done", {"id": int(item["id"])})
                print("dl_cleanup", item.get("id"), result)
            except Exception as exc:  # keep going: one bad row must not block the rest
                print("dl_cleanup_error", item.get("id"), type(exc).__name__)
    finally:
        dl_mega_link.logout()
    return 0


def main() -> int:
    return run(dict(os.environ), sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
