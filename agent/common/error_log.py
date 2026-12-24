"""Best-effort error reports from GitHub Actions runs to the D1 table error_log (through the Worker).

Only types, codes and numbers are sent: never exception messages, URLs or tokens. Reporting never raises.
Without AGENT_API_BASE_URL / AGENT_API_TOKEN (tests, local runs) it does nothing.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.request

from agent.common import rubika_route

MAX_PER_RUN = 30
CODE_RE = re.compile(r"^[A-Za-z0-9_]{1,80}$")
_sent = 0


def build(feature: str, stage: str, exc: Exception | None = None, **fields) -> dict:
    entry = {"source": os.environ.get("GITHUB_WORKFLOW", ""), "feature": feature, "stage": stage}
    if exc is not None:
        entry["error"] = type(exc).__name__
        code = getattr(exc, "code", None)
        if isinstance(code, int):
            entry["http_status"] = code
        text = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else ""
        if CODE_RE.fullmatch(text):  # our own short codes such as rubika_sendFile_INVALID_INPUT
            entry["rubika_status"] = text
    names = {"size": "size_bytes"}
    for key, value in fields.items():
        if isinstance(value, int) or (isinstance(value, str) and CODE_RE.fullmatch(value)):
            entry[names.get(key, key)] = value
    return entry


def report(feature: str, stage: str, exc: Exception | None = None, **fields) -> None:
    global _sent
    base, token = os.environ.get("AGENT_API_BASE_URL", ""), os.environ.get("AGENT_API_TOKEN", "")
    if not base.startswith("https://") or not token or _sent >= MAX_PER_RUN:
        return
    _sent += 1
    try:
        entry = build(feature, stage, exc, **fields)
        try:
            entry["route"] = "bridge" if rubika_route.get_route()["bridge"] else "direct"
        except Exception:
            pass
        request = urllib.request.Request(
            base.rstrip("/") + "/api/errlog", data=json.dumps(entry).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + token, "User-Agent": "rubika-agent-brain/1.0"},
        )
        with urllib.request.urlopen(request, timeout=10):
            pass
    except Exception:
        pass


if __name__ == "__main__":  # workflow step "if: failure()"
    report("workflow", sys.argv[1] if len(sys.argv) > 1 else "workflow_failed")
