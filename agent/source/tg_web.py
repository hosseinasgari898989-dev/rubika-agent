"""Small Chrome (CDP) driver for Telegram Web. Nothing here prints page text, links or session data."""
import base64
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

WEB = "https://web.telegram.org/a/"
LOGGED = "!!document.querySelector('#LeftColumn .chat-list, #LeftColumn .Transition, .chat-list')"
HEX_KEY = re.compile(r"^[0-9a-f]{512}$")
SLOT_FIELDS = ("dcId", "userId", "isTest", "authKeyCreatedAt")


class TgError(Exception):
    """A short upper-case code that is safe to print in a public log."""


def clean_session(storage):
    """Keeps only what Telegram Web needs to stay logged in (no name, phone or avatar)."""
    try:
        slot = json.loads(storage["account1"])
        keep = {k: slot[k] for k in SLOT_FIELDS if k in slot}
        for n in range(1, 6):
            key = slot.get("dc%d_auth_key" % n)
            if key is None:
                continue
            if not (isinstance(key, str) and HEX_KEY.match(key.strip('"'))):
                raise ValueError("key")
            keep["dc%d_auth_key" % n] = key
        if not keep.get("dcId") or "dc%d_auth_key" % int(keep["dcId"]) not in keep:
            raise ValueError("main key")
    except (KeyError, TypeError, ValueError):
        raise TgError("BAD_SESSION") from None
    return {"account1": json.dumps(keep, separators=(",", ":"))}


def pack_session(storage):
    return base64.b64encode(json.dumps(clean_session(storage), separators=(",", ":")).encode()).decode()


def unpack_session(text):
    if not str(text or "").strip():
        raise TgError("NO_SESSION")
    try:
        data = json.loads(base64.b64decode("".join(str(text).split()), validate=True))
    except ValueError:
        raise TgError("BAD_SESSION") from None
    if not isinstance(data, dict):
        raise TgError("BAD_SESSION")
    return clean_session(data)


class Web:
    def __init__(self, url="about:blank"):
        import websocket  # installed only where a browser is really used

        binary = next((b for b in map(shutil.which, ("chromium-browser", "google-chrome", "chromium")) if b), None)
        if not binary:
            raise TgError("NO_BROWSER")
        self.profile = tempfile.mkdtemp(prefix="tgweb_")  # thrown away in close()
        self.proc = subprocess.Popen(
            [binary, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
             "--user-data-dir=" + self.profile, "--window-size=412,915", "--remote-debugging-port=0", url],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.ws, self.n = None, 0
        for _ in range(60):
            try:
                port = (Path(self.profile) / "DevToolsActivePort").read_text().split()[0]
                pages = json.load(urllib.request.urlopen("http://127.0.0.1:%s/json" % port, timeout=2))
                target = [p for p in pages if p["type"] == "page"][0]["webSocketDebuggerUrl"]
                self.ws = websocket.create_connection(target, timeout=60, suppress_origin=True)
                return
            except Exception:
                time.sleep(1)
        self.close()
        raise TgError("BROWSER_FAILED")

    def cdp(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            reply = json.loads(self.ws.recv())
            if reply.get("id") == self.n:
                return reply.get("result", {})

    def js(self, code):
        return self.cdp("Runtime.evaluate", expression=code, returnByValue=True).get("result", {}).get("value")

    def wait(self, code, sec=60):
        end = time.time() + sec
        while True:
            value = self.js(code)
            if value or time.time() >= end:
                return value
            time.sleep(1)

    def click(self, expr, button="left", sec=20):
        pos = self.wait("(()=>{const e=%s;if(!e)return;e.scrollIntoView({block:'center'});"
                        "const r=e.getBoundingClientRect();if(r.width)return [r.x+r.width/2,r.y+r.height/2]})()" % expr, sec)
        if not pos:
            return False
        time.sleep(1)
        for kind in ("mousePressed", "mouseReleased"):
            self.cdp("Input.dispatchMouseEvent", type=kind, x=pos[0], y=pos[1], button=button, clickCount=1)
        return True

    def close(self):
        try:
            if self.ws:
                self.cdp("Browser.close")
            self.proc.wait(15)
        except Exception:
            self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)
