#!/usr/bin/env bash
# Rubika-Agent phone bridge for Termux. One command: bash start_relay.sh
# New keys: bash start_relay.sh --reset
set -u

DIR="$HOME/.rubika_relay"
ENV_FILE="$DIR/relay.env"
LOG="$DIR/tunnel.log"
APP="$DIR/phone_relay.py"
REF="${RELAY_REF:-main}"
RAW="https://raw.githubusercontent.com/hosseinasgari898989-dev/rubika-agent/$REF/agent/relay"
PORT="${RELAY_PORT:-8787}"
RELAY_PID=""
TUNNEL_PID=""

say() { printf '%s\n' "$*"; }

extract_url() {
  grep -aoE 'https://[a-z0-9-]+\.trycloudflare\.com' "$1" 2>/dev/null |
    grep -v '^https://api\.trycloudflare\.com$' | head -n 1
}

cleanup() {
  [ -n "$TUNNEL_PID" ] && kill "$TUNNEL_PID" 2>/dev/null
  [ -n "$RELAY_PID" ] && kill "$RELAY_PID" 2>/dev/null
  command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock
}

need() {
  command -v "$1" >/dev/null 2>&1 && return 0
  say "در حال نصب $1 ..."
  pkg install -y "$1" || { say "نصب $1 ناموفق بود."; exit 1; }
}

ask_keys() {
  if [ "${#PHONE_RELAY_SECRET}" -lt 32 ]; then
    say "رمز پل (PHONE_RELAY_SECRET) را بچسبان و Enter بزن."
    say "اگر هنوز نداری، فقط Enter بزن تا ساخته شود."
    read -r -s PHONE_RELAY_SECRET
    PHONE_RELAY_SECRET="$(printf '%s' "$PHONE_RELAY_SECRET" | tr -d '[:space:]')"
    if [ -z "$PHONE_RELAY_SECRET" ]; then
      PHONE_RELAY_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
      say ""
      say "رمز جدید (در GitHub و Cloudflare با نام PHONE_RELAY_SECRET ذخیره کن، برای هیچ‌کس در چت نفرست):"
      say "$PHONE_RELAY_SECRET"
      say ""
      say "بعد از کپی، Enter بزن."
      read -r _
    fi
    if [ "${#PHONE_RELAY_SECRET}" -lt 32 ]; then
      say "رمز باید حداقل ۳۲ حرف باشد. دوباره اجرا کن."
      exit 1
    fi
  fi
  if [ -z "$RUBIKA_TOKEN" ]; then
    say "توکن ربات (RUBIKA_TOKEN) را بچسبان و Enter بزن (روی صفحه دیده نمی‌شود)."
    read -r -s RUBIKA_TOKEN
    RUBIKA_TOKEN="$(printf '%s' "$RUBIKA_TOKEN" | tr -d '[:space:]')"
    [ -n "$RUBIKA_TOKEN" ] || { say "توکن خالی است."; exit 1; }
  fi
  (umask 077; printf 'PHONE_RELAY_SECRET=%q\nRUBIKA_TOKEN=%q\n' "$PHONE_RELAY_SECRET" "$RUBIKA_TOKEN" > "$ENV_FILE")
}

[ "${RELAY_LIB_ONLY:-}" = "1" ] && return 0

mkdir -p "$DIR"
chmod 700 "$DIR"
[ "${1:-}" = "--reset" ] && rm -f "$ENV_FILE"
need python
need cloudflared
need curl

PHONE_RELAY_SECRET=""
RUBIKA_TOKEN=""
[ -f "$ENV_FILE" ] && . "$ENV_FILE"
ask_keys
export PHONE_RELAY_SECRET RUBIKA_TOKEN RELAY_PORT="$PORT"

if curl -fsSL "$RAW/phone_relay.py" -o "$APP.new"; then
  mv "$APP.new" "$APP"
else
  rm -f "$APP.new"
  say "دریافت نسخه‌ی تازه نشد."
fi
[ -f "$APP" ] || { say "فایل phone_relay.py پیدا نشد. اینترنت را بررسی کن."; exit 1; }

trap cleanup EXIT
trap 'exit 130' INT TERM
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock

python "$APP" &
RELAY_PID=$!
sleep 2
kill -0 "$RELAY_PID" 2>/dev/null || { say "relay اجرا نشد."; exit 1; }

: > "$LOG"
cloudflared tunnel --protocol http2 --url "http://127.0.0.1:$PORT" > "$LOG" 2>&1 &
TUNNEL_PID=$!

say "در حال ساخت لینک تونل ..."
URL=""
for _ in $(seq 1 60); do
  URL="$(extract_url "$LOG")"
  [ -n "$URL" ] && break
  kill -0 "$TUNNEL_PID" 2>/dev/null || break
  sleep 1
done
[ -n "$URL" ] || { say "لینک ساخته نشد. چند خط آخر:"; tail -n 15 "$LOG"; exit 1; }

say ""
say "=================================================="
say "  این لینک را در کنسول وب، بخش پل، بچسبان:"
say ""
say "$URL"
say ""
say "=================================================="
say "این پنجره را نبند. برای توقف: Ctrl و C"

while kill -0 "$RELAY_PID" 2>/dev/null && kill -0 "$TUNNEL_PID" 2>/dev/null; do
  sleep 5
done
say "پل قطع شد. دوباره اجرا کن (لینک تازه می‌شود)."
exit 1
