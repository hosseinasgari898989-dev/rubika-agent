import json
import tempfile
import unittest
from pathlib import Path

from agent.relay import phone_relay as relay


class _Resp:
    status = 200

    def __init__(self, body):
        self.raw = json.dumps(body).encode()

    def read(self, size):
        return self.raw

    def close(self):
        pass


class HeartbeatBlipTests(unittest.TestCase):
    def test_failed_heartbeat_does_not_drop_messages(self):
        now, inbox, got, online = [0.0], [], [], [True]

        def fetch(method, url, headers, body, timeout):
            if url.endswith("/heartbeat"):
                if not online[0]:
                    raise OSError("blip")
                return _Resp({"ok": True, "bridge_on": True})
            if url.endswith("/getUpdates"):
                offset = int(json.loads(body).get("offset_id") or 0)
                new = inbox[offset:]
                return _Resp({"data": {"updates": new, "next_offset_id": str(offset + len(new))}})
            got.append(json.loads(body)["id"])
            return _Resp({"ok": True})

        cfg = {"secret": "s" * 40, "worker_url": "https://worker.example", "token": "t" * 20}
        with tempfile.TemporaryDirectory() as folder:
            poller = relay.Poller(cfg, fetch, Path(folder) / "offset.json", lambda: now[0])
            poller.step()
            online[0] = False
            now[0] = 61
            poller.step()
            inbox.append({"id": "m1"})
            online[0] = True
            now[0] = 122
            poller.step()
        self.assertEqual(got, ["m1"])


if __name__ == "__main__":
    unittest.main()
