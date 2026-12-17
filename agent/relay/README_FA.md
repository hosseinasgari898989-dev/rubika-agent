# پل گوشی (Termux)

## اجرا
در Termux این یک خط را بزن:

```
curl -fsSLo start_relay.sh https://raw.githubusercontent.com/hosseinasgari898989-dev/rubika-agent/main/agent/relay/start_relay.sh && bash start_relay.sh
```

- بار اول رمز پل و توکن ربات را می‌پرسد و فقط روی گوشی ذخیره می‌کند.
- رمز پل باید در سه جا یکی باشد: گوشی، GitHub Secrets و Cloudflare (Worker `rubika-agent`).
- لینکی که چاپ می‌شود را در کنسول وب، بخش «مسیر ارتباط»، بچسبان و پل را روشن کن.
- VPN روشن است؟ Termux را از VPN جدا کن (per-app bypass).
- با هر اجرای تازه لینک عوض می‌شود.
- توقف: `Ctrl` و `C`. وقتی روبیکا درست شد، پل را در کنسول خاموش کن.
- عوض کردن رمز یا توکن: `bash start_relay.sh --reset`
