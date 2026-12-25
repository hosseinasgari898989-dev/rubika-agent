"""Run once in Termux: a separate Telegram Web login for GitHub Actions.

Writes the value of the TG_WEB_SESSION secret to ~/tg_session.txt. It is full account access:
paste it only into GitHub Secrets, never into a chat, then delete the file.
The temporary browser profile is removed without logging out.
"""
import getpass
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from agent.source.tg_web import LOGGED, WEB, TgError, Web, pack_session

PHONE = "document.querySelector('#sign-in-phone-number, input[inputmode=tel]')"


def button(word):
    return "[...document.querySelectorAll('button')].find(e=>/%s/i.test(e.innerText.trim()))" % word


def type_into(web, expr, text):
    if not web.wait("(()=>{const e=%s;if(e){e.focus();e.select();return true}})()" % expr, 60):
        raise TgError("NO_FIELD")
    web.cdp("Input.insertText", text=text)


def login(web):
    web.cdp("Page.navigate", url=WEB)
    for _ in range(5):
        time.sleep(5)
        web.click(button("phone number"), sec=15)
        if web.wait("!!" + PHONE, 10):
            break
    type_into(web, PHONE, input("Phone (+98...): ").strip())
    time.sleep(2)
    if not web.click(button("^next$")):
        raise TgError("NO_NEXT_BUTTON")
    type_into(web, "document.querySelector('#sign-in-code')", getpass.getpass("Code (hidden): ").strip())
    state = web.wait("document.querySelector('#sign-in-password') ? 'pw' : (%s ? 'in' : '')" % LOGGED, 60)
    if state == "pw":
        type_into(web, "document.querySelector('#sign-in-password')", getpass.getpass("2FA password (hidden): "))
        time.sleep(1)
        web.click(button("next"))
    if not web.wait(LOGGED, 90):
        raise TgError("LOGIN_NOT_CONFIRMED")
    time.sleep(15)
    return json.loads(web.js("JSON.stringify({account1: localStorage.getItem('account1')})"))


def main():
    os.umask(0o077)
    web = None
    try:
        web = Web()
        target = Path.home() / "tg_session.txt"
        target.write_text(pack_session(login(web)), encoding="ascii")
    except TgError as exc:
        print("FAILED", exc)
        return 1
    finally:
        if web:
            web.close()
    print("LOGIN_OK. Secret value saved in ~/tg_session.txt")
    if shutil.which("termux-clipboard-set"):
        try:
            subprocess.run(["termux-clipboard-set"], input=target.read_bytes(), timeout=10, check=True)
            print("It is also copied to the clipboard.")
        except (OSError, subprocess.SubprocessError):
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
