"""S0 read-only SelfBot probe. Run by hand in Termux only.
Prints message SHAPES only: never message text, never full GUIDs, never the session."""
import argparse
import json
import os
import threading

KNOWN_KINDS = ("u0", "g0", "c0", "b0", "s0")


def guid_kind(value):
    if not isinstance(value, str) or len(value) < 2:
        return "none"
    prefix = value[:2]
    return prefix if prefix in KNOWN_KINDS else "other"


def _flag(event, name):
    value = getattr(event, name, None)
    return value if isinstance(value, bool) else "unknown"


def describe_event(event, group_id=None):
    chat = getattr(event, "chat_guid", None)
    author = getattr(event, "author_guid", None)
    text = getattr(event, "text", None)
    names = [n for n in dir(event) if not n.startswith("_")][:60]
    return {
        "chat_kind": guid_kind(chat),
        "author_kind": guid_kind(author),
        "chat_is_main_group": bool(group_id) and chat == group_id,
        "has_message_id": bool(getattr(event, "message_id", None)),
        "is_group": _flag(event, "is_group"),
        "is_pv": _flag(event, "is_pv"),
        "is_reply": _flag(event, "is_reply"),
        "is_me": _flag(event, "is_me"),
        "text_len": len(text) if isinstance(text, str) else 0,
        "starts_with_slash": isinstance(text, str) and text.startswith("/"),
        "attribute_names": names,
    }


def describe_me(me):
    try:
        if isinstance(me, dict):
            guid = me.get("guid") or (me.get("user") or {}).get("user_guid")
            username = me.get("username") or (me.get("user") or {}).get("username")
        else:
            guid = getattr(me, "guid", None) or getattr(me, "user_guid", None)
            username = getattr(me, "username", None)
        return {"guid_kind": guid_kind(guid), "has_username": bool(username)}
    except Exception as exc:
        return {"error": type(exc).__name__}


def main(argv=None):
    parser = argparse.ArgumentParser(description="S0 read-only SelfBot probe")
    parser.add_argument("--session", default=os.path.expanduser("~/.selfbot/s0_session"))
    parser.add_argument("--group-id", default="")
    parser.add_argument("--seconds", type=int, default=120)
    parser.add_argument("--max-events", type=int, default=5)
    args = parser.parse_args(argv)

    os.umask(0o077)
    os.makedirs(os.path.dirname(args.session), mode=0o700, exist_ok=True)

    from maxrubika import Messenger  # lazy: only installed in Termux

    app = Messenger(args.session)
    seen = {"count": 0}
    lock = threading.Lock()

    def stop():
        print(json.dumps({"probe": "done", "events": seen["count"]}), flush=True)
        os._exit(0)

    @app.on_message()
    async def handler(event):
        with lock:
            seen["count"] += 1
            count = seen["count"]
        print(json.dumps(describe_event(event, args.group_id or None), ensure_ascii=False), flush=True)
        if count >= args.max_events:
            stop()

    with app:
        print(json.dumps({"me": describe_me(app.get_me())}), flush=True)
        print(json.dumps({"probe": "listening", "seconds": args.seconds}), flush=True)
        timer = threading.Timer(args.seconds, stop)
        timer.daemon = True
        timer.start()
        app.run()


if __name__ == "__main__":
    main()
