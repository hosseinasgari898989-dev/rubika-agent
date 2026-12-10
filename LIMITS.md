# محدودیت‌ها و زمان‌بندی دانلود

این جدول مقادیر پیش‌فرض و سقف‌های فعلی دانلودر را ثبت می‌کند. متغیرهای محیطیِ ذکرشده از تنظیمات موجود GitHub خوانده می‌شوند؛ تغییر مستندات به‌تنهایی مقدار اجرایی را عوض نمی‌کند.

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| سقف لینک موقت MEGA: پیش‌فرض **۳۰۰۰ MB** و سقف سخت **۳۰۰۰ MB** | `agent/source/media_download.py`، تابع `link_bytes()`؛ متغیر `RUBIKA_DL_LINK_MAX_MB` | مقدار Repository Variable با همین نام را تغییر بده. برای تغییر سقف سخت یا پیش‌فرض، عددهای `3000` در تابع `link_bytes()` را هم هماهنگ تغییر بده. |
| حداکثر مدت ویدیو: پیش‌فرض **۱۰ دقیقه**؛ بازهٔ مجاز **۱ تا ۱۸۰ دقیقه** | `agent/source/media_download.py`، تابع `max_duration()`؛ متغیر `RUBIKA_DL_MAX_MIN` | مقدار Repository Variable را تغییر بده. برای بازه‌ای خارج از ۱ تا ۱۸۰ دقیقه، حدهای `max()` و `min()` در `max_duration()` باید تغییر کنند. |
| مهلت اجرای دانلود yt-dlp: **۱۸۰۰ ثانیه** | `agent/source/media_download.py`، تابع `download()`، آرگومان `timeout=1800` در `subprocess.run` | مقدار آرگومان `timeout` همان فراخوانی را تغییر بده. |
| مهلت فشرده‌سازی ffmpeg: **۳۰۰ ثانیه** | `agent/source/media_download.py`، تابع `compress_video()`، آرگومان `timeout=300` | مقدار آرگومان `timeout` در همان تابع را تغییر بده؛ این مهلت مستقل از timeout دانلود است. |
| مهلت فرمان `mega-put`: حداقل **۳۶۰۰ ثانیه** | `agent/storage/mega.py`، تابع `upload()`، عبارت `max(self.timeout_seconds, 3600)` | مقدار `3600` را تغییر بده. این حد فقط برای `mega-put` اعمال می‌شود؛ فرمان‌های دیگر از `timeout_seconds` پایه استفاده می‌کنند. |
| حداکثر زمان workflow دانلود: **۱۲۰ دقیقه** | `.github/workflows/media-download.yml`، مقدار `jobs.download.timeout-minutes` | مقدار `timeout-minutes` را تغییر بده. این فایل در این PR تغییر داده نشده است. |
| پنجرهٔ jobهای صف‌شده: **۳۰ دقیقه** | `src/dl_intake.js` و `src/dl_api.js`، ثابت `WINDOW_MS` | مقدار هر دو ثابت `WINDOW_MS` را با هم تغییر بده؛ این پنجره برای سن jobهای queued و رفتارهای صف/ارسال وابسته به آن استفاده می‌شود. |
| مهلت job در حال اجرا پس از claim: **۱۱۰ دقیقه** | `src/dl_intake.js`، ثابت `RUNNING_WINDOW_MS`؛ بر پایهٔ `claimed_at` | مقدار ثابت `RUNNING_WINDOW_MS` را تغییر بده. این پنجره از سن `created_at` مستقل است. |
| مهلت پاسخ به سؤال کیفیت یا کیفیت پایین‌تر: **۳ دقیقه** | `src/dl_intake.js` و `src/dl_cron.js`، ثابت `PENDING_MS` | مقدار هر دو ثابت `PENDING_MS` را با هم تغییر بده تا بررسی هنگام پاسخ و پاک‌سازی زمان‌بندی‌شده هماهنگ بمانند. |

## نکتهٔ صف

گروه concurrency در `.github/workflows/media-download.yml` باید روی `cancel-in-progress: false` بماند. یک دانلود طولانی slot صف را اشغال می‌کند؛ در این مدت jobهای queued سایر اعضا همچنان پنجرهٔ ۳۰ دقیقه‌ای خود را دارند و پس از آن منقضی می‌شوند.
