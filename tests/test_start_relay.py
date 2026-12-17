from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.relay import phone_relay as pr

SCRIPT = Path(__file__).resolve().parents[1] / "agent" / "relay" / "start_relay.sh"


class UserAgentTests(unittest.TestCase):
    def test_real_fetch_never_uses_the_default_python_user_agent(self):
        response = mock.Mock(status=200, headers={"content-type": "application/json"})
        with mock.patch.object(pr.urllib.request, "urlopen", return_value=response) as urlopen:
            pr.real_fetch("POST", "https://worker.example/bridge/in", {"x-relay-secret": "s"}, b"{}", 5)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("User-agent"), "curl/8.5.0")
        self.assertEqual(request.get_header("X-relay-secret"), "s")


class StartScriptTests(unittest.TestCase):
    def extract(self, text: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "tunnel.log"
            log.write_text(text, encoding="utf-8")
            done = subprocess.run(
                ["bash", "-c", 'RELAY_LIB_ONLY=1; . "$1"; extract_url "$2"', "_", str(SCRIPT), str(log)],
                capture_output=True, text=True, check=False,
            )
            return done.stdout.strip()

    def test_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_tunnel_url_is_found(self):
        text = "INF |  https://blue-sky-one-two.trycloudflare.com  |\n"
        self.assertEqual(self.extract(text), "https://blue-sky-one-two.trycloudflare.com")

    def test_api_error_url_is_not_taken_as_the_tunnel(self):
        text = 'ERR Post "https://api.trycloudflare.com/tunnel": timeout\n'
        self.assertEqual(self.extract(text), "")


if __name__ == "__main__":
    unittest.main()
