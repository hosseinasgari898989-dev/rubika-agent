"""Song finder: identify a song from a link/file and fetch the real audio file."""
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

MAX_BYTES = 50 * 1024 * 1024
DL_TIMEOUT = 180
LIST_TIMEOUT = 120
PY = sys.executable or "python3"
YTDLP = [PY, "-m", "yt_dlp"]
SEG_STARTS = (0, 20, 45, 75)
HOSTS = ("instagram.com", "tiktok.com")
YT_HOSTS = ("youtube.com", "www.youtube.com", "m.youtube.com")  # YouTube is accepted only as a Shorts link
SHORTS_PATH = re.compile(r"^/shorts/[A-Za-z0-9_-]{11}/?$")
BAD_WORDS = ("slowed", "reverb", "sped up", "speed up", "nightcore", "8d", "cover",
             "remix", "live", "karaoke", "instrumental", "edit", "mashup", "bootleg",
             "remake", "tiktok version")
SHAZAM_CODE = '''import asyncio, json, sys
from shazamio import Shazam
async def main():
    async with Shazam() as s:
        out = await s.recognize(sys.argv[1])
    t = out.get('track') if isinstance(out, dict) else None
    print(json.dumps({'title': (t or {}).get('title'), 'artist': (t or {}).get('subtitle'), 'url': (t or {}).get('url')}))
asyncio.run(main())
'''


class _Fail(Exception):
    def __init__(self, code):
        Exception.__init__(self, code)
        self.code = code


# ---------------------------------------------------------------- helpers
def _emitter(progress):
    def emit(stage, detail=""):
        if progress is None:
            return
        try:
            progress(stage, detail)
        except Exception:
            pass
    return emit


def _run(runner, args, timeout):
    try:
        return runner(args, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise _Fail("ffmpeg_missing" if args and args[0] == "ffmpeg" else "download_failed")
    except (subprocess.TimeoutExpired, OSError):
        return None


def _ok(cp):
    return cp is not None and getattr(cp, "returncode", 1) == 0


def _out(cp):
    o = getattr(cp, "stdout", "") if cp is not None else ""
    if isinstance(o, bytes):
        o = o.decode("utf-8", "replace")
    return o or ""


def _jload(text):
    text = (text or "").strip()
    lines = text.splitlines()
    for cand in (text, lines[-1] if lines else ""):
        try:
            return json.loads(cand)
        except ValueError:
            continue
    return None


def _norm(s):
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def _ratio(a, b):
    return difflib.SequenceMatcher(None, a, b).ratio()


def _sim(a, b):
    return _ratio(_norm(a), _norm(b))


def _clean(s):
    return " ".join(str(s or "").split())


def _rm(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _find(workdir, prefix):
    for n in sorted(os.listdir(workdir)):
        if n.startswith(prefix) and not n.endswith((".part", ".ytdl", ".temp")):
            return os.path.join(workdir, n)
    return None


def _safe_name(artist, title):
    base = "%s - %s" % (artist, title) if artist else title
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", base)
    base = re.sub(r"\s+", " ", base).strip(" .")
    return base[:120].strip(" .") or "song"


def _valid_link(url):
    if not isinstance(url, str):
        return False
    try:
        u = urlparse(url.strip())
        host = (u.hostname or "").lower()
        creds = u.username or u.password
    except ValueError:
        return False
    if u.scheme != "https" or creds:
        return False
    if host in YT_HOSTS:
        return SHORTS_PATH.fullmatch(u.path or "") is not None
    return any(host == d or host.endswith("." + d) for d in HOSTS)


def _validate(source):
    if not isinstance(source, dict):
        raise _Fail("invalid_source")
    kind = source.get("kind")
    if kind == "link" and _valid_link(source.get("url")):
        return kind, source["url"].strip()
    p = source.get("path")
    if kind == "file" and isinstance(p, str) and os.path.isfile(p):
        return kind, p
    raise _Fail("invalid_source")


# ---------------------------------------------------------------- identify
def _meta(info):
    def clean(v):
        if isinstance(v, (list, tuple)):
            v = ", ".join(str(x) for x in v if x)
        v = _clean(v)
        return "" if v.lower().startswith(("original sound", "original audio")) else v
    if not isinstance(info, dict):
        return None
    t = clean(info.get("track"))
    a = clean(info.get("artist")) or clean(info.get("artists"))
    return (t, a) if t and a else None


def _yt_extra(ref, cookies, workdir):
    """yt-dlp options for a YouTube link: Node runtime plus optional cookies. Returns (args, cookie_file or None)."""
    try:
        host = (urlparse(ref).hostname or "").lower()
    except ValueError:
        host = ""
    if host not in YT_HOSTS:
        return [], None
    extra = ["--js-runtimes", "node"]
    if not str(cookies or "").strip():
        return extra, None
    fd, cpath = tempfile.mkstemp(prefix="sf_ck_", suffix=".txt", dir=workdir)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(cookies)
    return extra + ["--cookies", cpath], cpath


def _acquire(kind, ref, workdir, runner, cookies=""):
    """Return (media_path or None, (title, artist) or None)."""
    if kind == "file":
        return ref, None
    extra, cpath = _yt_extra(ref, cookies, workdir)
    try:
        cp = _run(runner, YTDLP + extra + ["-J", "--no-warnings", "--no-playlist", ref], LIST_TIMEOUT)
        meta = _meta(_jload(_out(cp))) if _ok(cp) else None
        if meta:
            return None, meta
        tmpl = os.path.join(workdir, "sf_src").replace("%", "%%") + ".%(ext)s"
        cp = _run(runner, YTDLP + extra + ["--no-playlist", "--no-warnings", "-f", "bestaudio/best",
                                           "--max-filesize", "50M", "-o", tmpl, ref], DL_TIMEOUT)
        path = _find(workdir, "sf_src.") if _ok(cp) else None
        if not path:
            raise _Fail("download_failed")
        return path, None
    finally:
        if cpath:
            _rm(cpath)


def _shazam(wav, runner):
    cp = _run(runner, [PY, "-c", SHAZAM_CODE, wav], 120)
    if not _ok(cp):
        return None
    lines = [l for l in _out(cp).splitlines() if l.strip()]
    d = None
    if lines:
        try:
            d = json.loads(lines[-1])
        except ValueError:
            d = None
    if isinstance(d, dict) and d.get("title"):
        return {"title": _clean(d["title"]), "artist": _clean(d.get("artist")),
                "url": str(d.get("url") or "")}
    return None


def _recognize(media, workdir, runner, emit):
    cut_sent = False
    total = len(SEG_STARTS)
    t0 = time.monotonic()
    for i, start in enumerate(SEG_STARTS, 1):
        if time.monotonic() - t0 > 150:
            break
        if not cut_sent:
            emit("cut")
            cut_sent = True
        wav = os.path.join(workdir, "sf_seg%d.wav" % i)
        cp = _run(runner, ["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", str(start), "-t", "12",
                           "-i", media, "-vn", "-ac", "1", "-ar", "44100", wav], 30)
        if not _ok(cp) or not os.path.isfile(wav) or os.path.getsize(wav) < 4096:
            _rm(wav)
            continue
        emit("recognize", "%d/%d" % (i, total))
        res = _shazam(wav, runner)
        _rm(wav)
        if res:
            return res
    return None


def _diag(name, cp, entries, state):
    if not state.get("diag"):
        return
    err = str(getattr(cp, "stderr", "") or "").lower() if cp is not None else ""
    if cp is None:
        code = "timeout"
    elif "sign in" in err or "not a bot" in err:
        code = "sign_in_required"
    elif "cookies" in err and ("invalid" in err or "expired" in err or "no longer valid" in err):
        code = "cookies_rejected"
    elif entries:
        code = "results_%d" % len(entries)
    elif err.strip():
        code = "error_other"
    else:
        code = "no_results"
    print("song_diag %s %s" % (name, code), file=sys.stderr, flush=True)


def _deezer(session, query):
    if session is None:
        return []
    try:
        r = session.get("https://api.deezer.com/search", params={"limit": 5, "q": query}, timeout=15)
        if getattr(r, "status_code", 200) != 200:
            return []
        data = r.json().get("data")
        return [d for d in data if isinstance(d, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _canon(session, title, artist):
    best, best_score = None, 0.0
    for d in _deezer(session, ("%s %s" % (artist, title)).strip()):
        a = d.get("artist")
        a = a.get("name") if isinstance(a, dict) else ""
        t = d.get("title") or ""
        score = 0.6 * _sim(title, t) + 0.4 * _sim(artist, a)
        if score > best_score:
            best, best_score = {"title": _clean(t), "artist": _clean(a), "link": str(d.get("link") or ""),
                                "preview": str(d.get("preview") or ""), "duration": d.get("duration")}, score
    return best if best and best["title"] and best_score >= 0.6 else None


# ---------------------------------------------------------------- find file
def _has_word(text, phrase):
    pat = r"\s+".join(re.escape(p) for p in phrase.split())
    return re.search(r"(?<![a-z0-9])" + pat + r"(?![a-z0-9])", text) is not None


def _want(canon):
    try:
        d = float((canon or {}).get("duration"))
    except (TypeError, ValueError):
        return None
    return d if 30 <= d <= 1200 else None


def _dur_window(want):
    if want:
        return max(30.0, want * 0.85 - 10), want * 1.15 + 10
    return 90.0, 900.0


def _rank(entries, c_title, c_artist, want=None):
    banned = [w for w in BAD_WORDS if not _has_word(c_title.lower(), w)]
    base = _strip_brackets(c_title).strip() or c_title
    nt, na = _norm(base), _norm(c_artist)
    parts = [p for p in (_norm(x) for x in re.split(r"[,&]|[ ]feat[.]?[ ]|[ ]ft[.]?[ ]", c_artist, flags=re.I)) if len(p) >= 3]
    out = []
    for e in entries:
        if not isinstance(e, dict):
            continue
        url = e.get("webpage_url") or e.get("url")
        if not isinstance(url, str) or not url.startswith("http"):
            continue
        try:
            dur = float(e.get("duration"))
        except (TypeError, ValueError):
            continue
        title = str(e.get("title") or "")
        lo, hi = _dur_window(want)
        if not lo <= dur <= hi or any(_has_word(title.lower(), w) for w in banned):
            continue
        nc = _norm(title)
        stripped = nc.replace(na, "") if na else nc
        for p in parts:
            stripped = stripped.replace(p, "")
        sim = max(_ratio(nt, nc), _ratio(nt, stripped))
        if len(nt) >= 6 and nt in nc:
            sim = max(sim, 0.8)
        up = _norm(e.get("uploader") or e.get("channel") or "")
        art = 1 if any(p and (p in nc or p in up) for p in [na] + parts) else 0
        score = 0.7 * sim + 0.3 * art
        if score >= 0.55:
            out.append((score, url, int(dur)))
    out.sort(key=lambda x: -x[0])
    return out


def _to_mp3(path, runner):
    if path.lower().endswith(".mp3"):
        return path
    out = os.path.splitext(path)[0] + "_c.mp3"
    cp = _run(runner, ["ffmpeg", "-y", "-v", "error", "-i", path, "-vn", "-codec:a", "libmp3lame",
                       "-q:a", "5", out], DL_TIMEOUT)
    _rm(path)
    return out if _ok(cp) and os.path.isfile(out) else None


def _strip_brackets(text):
    out, depth = [], 0
    for ch in str(text or ""):
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _secs(e):
    try:
        return int(float(e.get("duration")))
    except (TypeError, ValueError, AttributeError):
        return 0


def _why(e, c_title, c_artist, want=None):
    if not isinstance(e, dict):
        return "bad_entry"
    url = e.get("webpage_url") or e.get("url")
    if not isinstance(url, str) or not url.startswith("http"):
        return "no_url"
    try:
        dur = float(e.get("duration"))
    except (TypeError, ValueError):
        return "no_duration"
    lo, hi = _dur_window(want)
    if not lo <= dur <= hi:
        return "duration_out"
    title = str(e.get("title") or "").lower()
    if any(_has_word(title, w) for w in BAD_WORDS if not _has_word(c_title.lower(), w)):
        return "bad_word"
    return "low_score"


def _search_source(name, prefix, extra, query, c_title, c_artist, workdir, runner, emit, state):
    emit("search", name)
    # Full (not flat) listing so durations and page URLs are present; DRM tracks make yt-dlp exit non-zero
    # but the JSON of the other entries is still printed, so the exit code is deliberately ignored here.
    cp = _run(runner, YTDLP + extra + ["-J", "--no-warnings", prefix + query], LIST_TIMEOUT)
    data = _jload(_out(cp)) if cp is not None else None
    entries = data.get("entries") if isinstance(data, dict) else None
    _diag(name, cp, entries, state)
    announced = False
    want = state.get("want")
    ranked = _rank(entries or [], c_title, c_artist, want)[:5]
    if not ranked and want:
        ranked = _rank(entries or [], c_title, c_artist)[:5]
    if state.get("diag"):
        print("song_diag %s ranked_%d" % (name, len(ranked)), file=sys.stderr, flush=True)
        if not ranked:
            for e in (entries or [])[:5]:
                print("song_diag %s dur_%d" % (name, _secs(e)), file=sys.stderr, flush=True)
                print("song_diag %s why_%s" % (name, _why(e, c_title, c_artist, want)), file=sys.stderr, flush=True)
    for n, (_, url, dur) in enumerate(ranked):
        if not announced:
            emit("download", name)
            announced = True
        stem = "sf_dl_%s_%d" % (name, n)
        tmpl = os.path.join(workdir, stem).replace("%", "%%") + ".%(ext)s"
        cp = _run(runner, YTDLP + extra + ["--no-playlist", "--no-warnings", "-f", "bestaudio/best",
                                           "-x", "--audio-format", "mp3", "--audio-quality", "5",
                                           "-o", tmpl, url], DL_TIMEOUT)
        if not _ok(cp):
            _diag(name + "_dl", cp, None, state)
            continue
        f = _find(workdir, stem + ".")
        f = _to_mp3(f, runner) if f else None
        if not f or not os.path.isfile(f):
            continue
        if os.path.getsize(f) > MAX_BYTES:
            _rm(f)
            state["too_large"] = True
            continue
        return f, dur
    return None


def _simple_query(title, artist):
    t = _strip_brackets(title)
    a = re.split(r"[,&]|[ ]feat[.]?[ ]|[ ]ft[.]?[ ]", artist, flags=re.I)[0]
    return _clean("%s %s" % (a, t))


def _yt_search(cookies, query, title, artist, workdir, runner, emit, state):
    fd, cpath = tempfile.mkstemp(prefix="sf_ck_", suffix=".txt", dir=workdir)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(cookies)
    try:
        return _search_source("youtube", "ytsearch5:", ["--cookies", cpath, "--js-runtimes", "node"], query, title,
                              artist, workdir, runner, emit, state)
    finally:
        _rm(cpath)


def _preview(session, canon, workdir, emit):
    url = (canon or {}).get("preview")
    if not url or session is None:
        return None
    emit("search", "deezer_preview")
    try:
        r = session.get(url, timeout=30)
        data = r.content if getattr(r, "status_code", 200) == 200 else b""
    except Exception:
        return None
    if not data or len(data) > MAX_BYTES:
        return None
    emit("download", "deezer_preview")
    path = os.path.join(workdir, "sf_dl_preview.mp3")
    with open(path, "wb") as f:
        f.write(data)
    return path, 30


def _tag(path, title, artist):
    try:
        from mutagen.id3 import ID3, TIT2, TPE1, ID3NoHeaderError
        try:
            tags = ID3(path)
        except ID3NoHeaderError:
            tags = ID3()
        tags.add(TIT2(encoding=3, text=title))
        tags.add(TPE1(encoding=3, text=artist))
        tags.save(path)
    except Exception:
        pass


# ---------------------------------------------------------------- main
def _pipeline(kind, ref, workdir, emit, env, runner, session, keep):
    emit("acquire")
    media, meta = _acquire(kind, ref, workdir, runner, str(env.get("YT_COOKIES") or ""))
    shz_url = ""
    if meta:
        title, artist = meta
        by = "metadata"
    else:
        rec = _recognize(media, workdir, runner, emit)
        if not rec:
            raise _Fail("not_recognized")
        title, artist, shz_url, by = rec["title"], rec["artist"], rec["url"], "shazam"
    canon = _canon(session, title, artist)
    if canon:
        title, artist = canon["title"], canon["artist"]
    link = shz_url or (canon or {}).get("link") or ""
    emit("identified", "%s - %s" % (artist, title) if artist else title)

    query = _clean("%s %s" % (artist, title))
    state = {"too_large": False, "diag": str(env.get("SONG_DIAG") or "") == "1", "want": _want(canon)}
    found = _search_source("soundcloud", "scsearch10:", [], query, title, artist,
                           workdir, runner, emit, state)
    src, full = "soundcloud", True
    cookies = str(env.get("YT_COOKIES") or "")
    if not found and cookies.strip():
        fd, cpath = tempfile.mkstemp(prefix="sf_ck_", suffix=".txt", dir=workdir)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(cookies)
        try:
            found = _search_source("youtube", "ytsearch5:", ["--cookies", cpath, "--js-runtimes", "node"], query, title,
                                   artist, workdir, runner, emit, state)
        finally:
            _rm(cpath)
        src = "youtube"
    simple = _simple_query(title, artist)
    if not found and not state["too_large"] and simple and simple != query:
        found = _search_source("soundcloud", "scsearch10:", [], simple, title, artist,
                               workdir, runner, emit, state)
        src = "soundcloud"
        if not found and cookies.strip():
            found = _yt_search(cookies, simple, title, artist, workdir, runner, emit, state)
            src = "youtube"
    if not found and not state["too_large"]:
        found = _preview(session, canon, workdir, emit)
        src, full = "deezer_preview", False
    if not found:
        raise _Fail("file_too_large" if state["too_large"] else "song_not_found")

    path, seconds = found
    emit("tag")
    _tag(path, title, artist)
    final = os.path.join(workdir, _safe_name(artist, title) + ".mp3")
    os.replace(path, final)
    keep["path"] = final
    emit("ready")
    return {"ok": True, "title": title, "artist": artist, "link": link, "audio_path": final,
            "seconds": seconds, "full": full, "source": src, "identified_by": by}


def find_song(source, workdir, progress, env, runner=subprocess.run, session=None):
    emit = _emitter(progress)
    env = env if isinstance(env, dict) else {}
    keep = {"path": None}
    own = None
    try:
        kind, ref = _validate(source)
        os.makedirs(workdir, exist_ok=True)
        cp = _run(runner, ["ffmpeg", "-version"], 20)
        if not _ok(cp):
            raise _Fail("ffmpeg_missing")
        if session is None:
            try:
                import requests
                session = own = requests.Session()
            except Exception:
                session = None
        return _pipeline(kind, ref, workdir, emit, env, runner, session, keep)
    except _Fail as e:
        return {"ok": False, "error": e.code}
    except Exception:
        return {"ok": False, "error": "download_failed"}
    finally:
        try:
            for n in os.listdir(workdir):
                p = os.path.join(workdir, n)
                if n.startswith("sf_") and p != keep["path"]:
                    _rm(p)
        except Exception:
            pass
        if own is not None:
            try:
                own.close()
            except Exception:
                pass
