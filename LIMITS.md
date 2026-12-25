# محدودیت‌ها و زمان‌بندی دانلود

این جدول مقادیر پیش‌فرض و سقف‌های فعلی دانلودر را ثبت می‌کند. متغیرهای محیطیِ ذکرشده از تنظیمات موجود GitHub خوانده می‌شوند؛ تغییر مستندات به‌تنهایی مقدار اجرایی را عوض نمی‌کند.

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| مسیر Bridge روبیکا: پیش‌فرض مستقیم؛ cache مسیر در Worker **۳۰ ثانیه**؛ خواندن `bridge_on` و `bridge_url` از `panel_state` حداکثر یک‌بار در هر ۳۰ ثانیه برای هر نمونهٔ Worker | `src/rubika_base.js`، ثابت `CACHE_MS`؛ `agent/common/rubika_route.py`، ثابت `CACHE_SECONDS` | مقدار هر دو ثابت را هماهنگ تغییر بده. |
| ثبت آخرین مشاهدهٔ گوشی (`phone_last_seen`): حداکثر هر **۵ دقیقه** یک D1 write؛ تغییر تنظیمات Bridge فقط هنگام تغییر واقعی نوشته می‌شود (به‌همراه یک ردیف audit)؛ کلیدها در `panel_state`: `bridge_on`، `bridge_url`، `bot_kind`، `phone_last_seen`؛ جدول جدید D1 ساخته نمی‌شود؛ `PHONE_RELAY_SECRET` فقط در Cloudflare Secret و GitHub Secret؛ هشدار «گوشی در دسترس نیست» در کنسول بعد از **۱۰ دقیقه** بی‌خبری؛ مسیر heartbeat فقط با PHONE_RELAY_SECRET کار می‌کند (POST /api/bridge/heartbeat) | `src/bridge_api.js`، ثابت `PHONE_SEEN_WRITE_MS` | مقدار `PHONE_SEEN_WRITE_MS` را تغییر بده. |
| سقف لینک موقت MEGA: پیش‌فرض **۳۰۰۰ MB** و سقف سخت **۳۰۰۰ MB** | `agent/source/media_download.py`، تابع `link_bytes()`؛ متغیر `RUBIKA_DL_LINK_MAX_MB` | مقدار Repository Variable با همین نام را تغییر بده. برای تغییر سقف سخت یا پیش‌فرض، عددهای `3000` در تابع `link_bytes()` را هم هماهنگ تغییر بده. |
| حساب لینک‌های موقت دانلود: پوشهٔ `/Rubika-Agent/tmp-links` روی حساب دوم به‌صورت خودکار ساخته می‌شود؛ همین حساب `MEGA_DL` برای لینک موقت آهنگ هم استفاده می‌شود؛ دلیل‌های ارسال لینک `over_limit`، `bridge_limit`، `upload_failed` و `link_mode` هستند؛ سقف فضا و ترافیک را مالک از داشبورد MEGA بررسی کند | `agent/source/dl_mega_link.py`، تابع `ensure_folders()`؛ `agent/source/media_download.py`، تابع `send_link()`؛ `agent/source/dl_link_cleanup.py`، تابع `run()` | secretهای `MEGA_DL_EMAIL` و `MEGA_DL_PASSWORD` را در GitHub Settings جایگزین کن. |
| حداکثر مدت ویدیو: پیش‌فرض **۱۰ دقیقه**؛ بازهٔ مجاز **۱ تا ۱۸۰ دقیقه** | `agent/source/media_download.py`، تابع `max_duration()`؛ متغیر `RUBIKA_DL_MAX_MIN` | مقدار Repository Variable را تغییر بده. برای بازه‌ای خارج از ۱ تا ۱۸۰ دقیقه، حدهای `max()` و `min()` در `max_duration()` باید تغییر کنند. |
| مهلت اجرای دانلود yt-dlp: **۱۸۰۰ ثانیه** | `agent/source/media_download.py`، تابع `download()`، آرگومان `timeout=1800` در `subprocess.run` | مقدار آرگومان `timeout` همان فراخوانی را تغییر بده. |
| مهلت فشرده‌سازی ffmpeg: **۳۰۰ ثانیه** | `agent/source/media_download.py`، تابع `compress_video()`، آرگومان `timeout=300` | مقدار آرگومان `timeout` در همان تابع را تغییر بده؛ این مهلت مستقل از timeout دانلود است. |
| مهلت فرمان `mega-put`: حداقل **۳۶۰۰ ثانیه** | `agent/storage/mega.py`، تابع `upload()`، عبارت `max(self.timeout_seconds, 3600)` | مقدار `3600` را تغییر بده. این حد فقط برای `mega-put` اعمال می‌شود؛ فرمان‌های دیگر از `timeout_seconds` پایه استفاده می‌کنند. |
| حداکثر زمان workflow دانلود: **۱۲۰ دقیقه** | `.github/workflows/media-download.yml`، مقدار `jobs.download.timeout-minutes` | مقدار `timeout-minutes` را تغییر بده. در این PR از ۲۵ به ۱۲۰ دقیقه تغییر کرد و متغیر `RUBIKA_DL_MAX_MIN` هم به env اضافه شد. |
| حداکثر دانلود هم‌زمان: **۳ job** (وضعیت‌های queued، running و sending) | `src/dl_intake.js`، ثابت `MAX_ACTIVE` | مقدار ثابت `MAX_ACTIVE` را تغییر بده. |
| سقف روزانهٔ دانلود: پیش‌فرض **۴۰**؛ بازهٔ مجاز **۱ تا ۲۰۰**؛ روز از نیمه‌شب UTC آغاز می‌شود (ساعت **۰۳:۳۰ تهران**) | `src/dl_intake.js`، تابع `dailyCap()`؛ متغیر `RUBIKA_DL_DAILY_CAP` | مقدار Repository Variable را تغییر بده؛ مقدار خارج از بازهٔ ۱ تا ۲۰۰ پذیرفته نمی‌شود و پیش‌فرض ۴۰ است. |
| محدودیت هر عضو: هر **۱۰ دقیقه یک دانلود**؛ یوتیوب هر **۳۰ دقیقه یک بار** با شمارندهٔ جدا؛ مالک معاف است | `src/dl_intake.js`، ثابت‌های `LIMIT_MS` و `YT_LIMIT_MS` | مقدار ثابت‌های `LIMIT_MS` و `YT_LIMIT_MS` را تغییر بده. |
| حداکثر حجم ارسال مستقیم به روبیکا: پیش‌فرض **۴۰ MB**؛ بازهٔ مجاز **۵ تا ۱۰۰ MB** | `agent/source/media_download.py`، تابع `max_bytes()`؛ متغیر `RUBIKA_DL_MAX_MB` | مقدار Repository Variable را تغییر بده؛ تابع `max_bytes()` مقدار را در بازهٔ ۵ تا ۱۰۰ نگه می‌دارد. |
| حداکثر تعداد job در هر اجرا: **۳**؛ بودجهٔ زمانی شروع job جدید: **۶۰۰ ثانیه** | `agent/source/media_download.py`، ثابت‌های `MAX_JOBS_PER_RUN` و `RUN_BUDGET_SECONDS` | مقدار ثابت‌های `MAX_JOBS_PER_RUN` و `RUN_BUDGET_SECONDS` را تغییر بده. |
| عمر لینک موقت MEGA: پیش‌فرض **۶۰ دقیقه**؛ بازهٔ مجاز **۱۰ تا ۱۲۰ دقیقه** | `agent/source/media_download.py`، تابع `send_link()`، مقدار `ttl_minutes`؛ `src/dl_api.js`، clamp مقدار TTL | مقدار `ttl_minutes` در `send_link()` و حدهای clamp یعنی `10` و `120` در `src/dl_api.js` را هماهنگ تغییر بده. |
| پنجرهٔ jobهای صف‌شده: **۳۰ دقیقه** | `src/dl_intake.js` و `src/dl_api.js`، ثابت `WINDOW_MS` | مقدار هر دو ثابت `WINDOW_MS` را با هم تغییر بده؛ این پنجره فقط برای سن jobهای queued استفاده می‌شود؛ مدت running و sending ثابت‌های جداگانه دارند (`RUNNING_WINDOW_MS` و `SENDING_WINDOW_MS`). |
| مهلت job در حال اجرا پس از claim: **۱۱۰ دقیقه** | `src/dl_intake.js`، ثابت `RUNNING_WINDOW_MS`؛ بر پایهٔ `claimed_at` | مقدار ثابت `RUNNING_WINDOW_MS` را تغییر بده. این پنجره از سن `created_at` مستقل است. اگر runner وسط کار بمیرد، آن job تا ۱۱۰ دقیقه یکی از ۳ جای فعال را اشغال می‌کند. |
| مهلت job در مرحلهٔ ارسال (sending): **۹۰ دقیقه** از شروع ارسال؛ بعد از آن uncertain می‌شود (هرگز دوباره ارسال نمی‌شود) و هم هنگام claim بعدی و هم از Worker cron بسته می‌شود | `src/dl_intake.js`، ثابت `SENDING_WINDOW_MS` | مقدار را از ۶۰ دقیقه (حداکثر آپلود MEGA) بیشتر نگه دار. |
| مهلت پاسخ به سؤال کیفیت یا کیفیت پایین‌تر: **۳ دقیقه** | `src/dl_intake.js` و `src/dl_cron.js`، ثابت `PENDING_MS` | مقدار هر دو ثابت `PENDING_MS` را با هم تغییر بده تا بررسی هنگام پاسخ و پاک‌سازی زمان‌بندی‌شده هماهنگ بمانند. |
| نگهداری کش: ردیف‌های `dl_cache` و `song_cache` قدیمی‌تر از **۶۰ روز** حذف می‌شوند؛ حداکثر **۵۰۰** ردیف برای هر نوع حذف (در مجموع حداکثر **۱۵۰۰** ردیف در هر اجرا) و حداکثر ساعتی یک بار (Worker cron) | `src/cache_cleanup.js`، ثابت‌های `CACHE_KEEP_MS` و `CACHE_BATCH` | مقدار ثابت‌ها را تغییر بده. |

## محدودیت‌های صف تیک‌تاک

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| ارسال مجدد گروهی تیک‌تاک: حداکثر **۲۰ مورد در هر بار** | `src/console_tiktok.js`، ثابت `RETRY_BATCH_MAX` | مقدار ثابت `RETRY_BATCH_MAX` را تغییر بده؛ سقف درخواست را کنترل می‌کند. |
| ارسال دوباره از PV (`/ارسال_تیکتاک`): فقط موردهایی که قطعاً ارسال نشده‌اند؛ حداکثر **۲۰ مورد در هر بار** | `src/console_tiktok.js`، ثابت `RETRY_BATCH_MAX` | مقدار ثابت را تغییر بده. |
| صف تیک‌تاک هر **۳ ساعت** خودکار اجرا می‌شود و موردهای در صف (از جمله `not_sent_`) دوباره امتحان می‌شوند؛ در حالت ربات خاموش اجرا نمی‌شود | `src/workflow_cron.js`، تابع `workflowsDueForTick` | عدد `tick % 6` را تغییر بده (هر tick برابر ۳۰ دقیقه است). |
| توقف صف تیک‌تاک بعد از **۲ خطای آپلود پشت‌سرهم** (چیزی ارسال نشده؛ موردها در صف می‌مانند) | `agent/brain/queue_worker.py`، ثابت `MAX_CONSECUTIVE_NOT_SENT` | مقدار ثابت را تغییر بده. |
| حداکثر **۳ تلاش** برای موردی که قبل از ارسال خطا می‌دهد؛ تلاش فقط وقتی شمرده می‌شود که در همان اجرا ویدیوی دیگری موفق ارسال شده باشد. بعد از آن `failed` می‌شود و از کنسول قابل ارسال مجدد است | `agent/brain/queue_worker.py`، ثابت `MAX_NOT_SENT_TRIES` | مقدار ثابت را تغییر بده. |

## محدودیت‌های تشخیص آهنگ (`//`)

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| منبع لینک: اینستاگرام، تیک‌تاک و فقط **شورتز یوتیوب** (`youtube.com/shorts/...`)؛ ویدیوی معمولی یوتیوب و `youtu.be` قبل از مصرف سهمیه رد می‌شود | `src/song_links.js` (تابع `parseSongRequest`) و `agent/source/song_finder.py` (`_valid_link`) | هر دو فایل باید با هم تغییر کنند؛ تست `tests/test_song_parity.py` هماهنگی را نگه می‌دارد. |
| سقف روزانهٔ آهنگ: پیش‌فرض **۴۰**؛ بازهٔ مجاز **۱ تا ۲۰۰**. روز از نیمه‌شب UTC شروع می‌شود (ساعت **۰۳:۳۰ تهران**). درخواست ردشده و کارِ ناموفقِ ناشی از خطای شروع workflow (`dispatch_failed`) از سقف کم نمی‌شود؛ شکست‌های دیگر شمرده می‌شوند؛ نوبت ۱۰ دقیقه‌ای عضو در هر شکست برگردانده می‌شود | `src/song_intake.js`، توابع `dailyCap()` و `effectiveCap()` و ثابت `dayStart` | متغیر `RUBIKA_SONG_DAILY_CAP` را تغییر بده، یا مالک در گروه بنویسد `/آهنگ سقف N` (مقدار مالک اولویت دارد). |
| محدودیت هر عضو: هر **۱۰ دقیقه ۱ درخواست**؛ مالک معاف است؛ اگر کار ناموفق شود یا رد شود، نوبت برگردانده می‌شود | `src/song_intake.js`، ثابت `LIMIT_MS` | مقدار `LIMIT_MS` را تغییر بده. |
| حداکثر کار همزمان آهنگ: **۳** (وضعیت‌های queued، running، sending) | `src/song_intake.js`، ثابت `MAX_ACTIVE` | مقدار `MAX_ACTIVE` را تغییر بده. |
| مهلت jobها: queued تا **۳۰ دقیقه** (بعد expired)؛ running تا **۴۰ دقیقه** از claim (بعد expired)؛ sending بدون پیشرفت **۳۰ دقیقه** (بعد uncertain) | `src/song_intake.js`، ثابت‌های `STALE_MS` و `RUN_STALE_MS`؛ `src/song_api.js`، ثابت `CLAIM_MAX_AGE` | ثابت‌های نام‌برده را هماهنگ تغییر بده. |
| حداکثر حجم فایل ورودی و فایل آهنگ خروجی: **۵۰ مگابایت** | `src/song_intake.js` (`MAX_FILE`)، `agent/source/song_finder.py` (`MAX_BYTES`)، `agent/source/song_download.py` (`MAX_FILE`) | هر سه مقدار باید با هم تغییر کنند. |
| مهلت‌ها: دانلود yt-dlp **۱۸۰ ثانیه**، فهرست/جستجو **۱۲۰ ثانیه**، تشخیص صدا حداکثر **۱۵۰ ثانیه** | `agent/source/song_finder.py`، ثابت‌های `DL_TIMEOUT` و `LIST_TIMEOUT` و حد ۱۵۰ در `_recognize` | مقدار ثابت‌ها را تغییر بده. |
| در هر اجرای workflow حداکثر **۳ job** و حداکثر **۹۰۰ ثانیه** | `agent/source/song_download.py`، ثابت‌های `MAX_JOBS` و `MAX_SECONDS` | مقدار ثابت‌ها را تغییر بده. |
| نگهداری ردیف‌ها: `song_msgs` سه روز؛ jobهای پایان‌یافته هفت روز (پاک‌سازی تصادفی هنگام درخواست) | `src/song_intake.js`، تابع `housekeeping` | اعداد داخل `housekeeping` را تغییر بده. |
| پاک‌سازی یک‌باره: ردیف‌های کش یوتیوب (`yt:`) ساخته‌شده قبل از 2026-12-11 ساعت 01:30 UTC حذف می‌شوند (به‌خاطر باگ ویدیوی بی‌صدا، PR #322) | `src/cache_cleanup.js`، ثابت `LEGACY_YT_CUTOFF_MS` و پرچم `dl_cache_yt_purged_v1` در `panel_state` | پس از اجرای کامل، پرچم روشن می‌شود و دیگر اجرا نمی‌شود. |
| سؤال «ویدیو هم فرستاده شود؟» برای درخواست لینک `//`: مهلت پاسخ **۳ دقیقه**. برای شورتز یوتیوب، بعد از «بله» همان پیام به سؤال کیفیت (۳۶۰/۴۸۰/۷۲۰) تبدیل می‌شود با مهلت **۳ دقیقهٔ** جدا؛ در کل حدود **۶ دقیقه**. اگر ویرایش پیام ناموفق باشد، کیفیت ۴۸۰ انتخاب می‌شود. اینستاگرام و تیک‌تاک سؤال کیفیت ندارند. هر عضو فقط یک سؤال باز دارد (سؤال جدید قبلی را جایگزین می‌کند) | `src/dl_intake.js` و `src/dl_cron.js`، ثابت `PENDING_MS`؛ `src/song_intake.js`، نوع‌های `songvideo` و `songvideoq` | مقدار `PENDING_MS` را در هر دو فایل هماهنگ تغییر بده. |

## محدودیت‌های آرت اعضا

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| حداکثر آرت در انتظار بررسی هر عضو: **۳**؛ حداکثر ارسال در روز هر عضو: **۵** (روز از نیمه‌شب UTC، ساعت ۰۳:۳۰ تهران)؛ فاصلهٔ دو ارسال پشت‌سرهم: **۱۵ ثانیه** | `src/art_intake.js`، ثابت‌های `MAX_PENDING` و `DAILY_CAP` و `MIN_GAP_MS` | ثابت‌ها را تغییر بده و متن `MEMBER_HELP` و پیام‌های «۳ آرت» و «۵ آرت» را هم‌زمان اصلاح کن. |
| ضد اسپم: بیش از **۸ پیام در دقیقه** = سکوت **۳۰ دقیقه‌ای**؛ سومین سکوت = مسدودی خودکار (رفع با `/انبن`) | `src/art_intake.js`، ثابت‌های `MAX_PER_MINUTE` و `MUTE_MS` و شرط `mutes >= 3` | مقدار ثابت‌ها را تغییر بده. |
| سقف سهمیهٔ هر عضو: **۵۰ ارسال**؛ حداکثر حجم عکس ورودی: **۱۵ مگابایت** (jpg/png/webp) | `src/art_logic.js`، ثابت‌های `MAX_QUOTA` و `MAX_FILE_BYTES`؛ `agent/source/art_publish.py`، ثابت `MAX_IMAGE_BYTES` | مقدار هر دو فایل را هماهنگ تغییر بده. |
| انتشار در کانال اصلی: پیش‌فرض **۱۰ آرت در روز**؛ بازهٔ مجاز **۱ تا ۴۰**؛ هر اجرا یک آرت؛ تصویر به PNG تبدیل می‌شود و حداکثر **۹ مگابایت** | `agent/source/art_publish.py`، تابع `daily_cap()` و ثابت `MAX_PNG_BYTES`؛ متغیر `RUBIKA_AGENT_ART_DAILY_CAP` | مقدار Repository Variable را تغییر بده. |
| حافظهٔ فرستندهٔ پیام‌های گروه برای ریپلای مالک: **۳ روز** | `src/art_group.js`، ثابت `KEEP_MS` | مقدار را تغییر بده. |

## نکتهٔ صف

گروه concurrency در `.github/workflows/media-download.yml` باید روی `cancel-in-progress: false` بماند. یک دانلود طولانی slot صف را اشغال می‌کند؛ در این مدت jobهای queued سایر اعضا همچنان پنجرهٔ ۳۰ دقیقه‌ای خود را دارند و پس از آن منقضی می‌شوند.


## محدودیت‌های پل گوشی (Termux relay)

| مقدار | محل در کد | روش تغییر |
|---|---|---|
| سقف داده‌ی روزانه‌ی relay: پیش‌فرض **۳۰۰ مگابایت** در روز؛ بازهٔ مجاز **۱ تا ۵۰۰۰ مگابایت**؛ روز از نیمه‌شب UTC (ساعت ۰۳:۳۰ تهران). بعد از سقف، relay پاسخ `relay_daily_cap` (کد 429) می‌دهد و چیزی به روبیکا نمی‌فرستد؛ شمارنده روی گوشی در `~/.rubika_relay/usage.json` ذخیره می‌شود | `agent/relay/phone_relay.py`، ثابت `DEFAULT_DAILY_MB` و تابع `load_config()` | روی گوشی متغیر `RELAY_DAILY_MB` را قبل از اجرای `start_relay.sh` تنظیم کن. |
| حداکثر حجم یک درخواست از طریق relay: فراخوانی API تا **۱ مگابایت**؛ آپلود فایل (`/proxy`) تا **۱۰۰ مگابایت** | `agent/relay/phone_relay.py`، ثابت‌های `MAX_API_BODY` و `MAX_PROXY_BODY` | مقدار ثابت‌ها را تغییر بده. |
| مهلت relay به روبیکا: فراخوانی API **۶۰ ثانیه**؛ فایل **۶۰۰ ثانیه**. مهلت کلاینت‌های GitHub Actions در حالت پل: API **۹۰ ثانیه**، آپلود/دانلود فایل **۶۰۰ ثانیه** | `agent/relay/phone_relay.py`، ثابت‌های `API_TIMEOUT` و `PROXY_TIMEOUT`؛ `agent/source/art_publish.py`، توابع `_rubika`، `_download` و `_upload` | مهلت relay و مهلت کلاینت را هماهنگ تغییر بده (مهلت کلاینت نباید کمتر از مهلت relay باشد). |
| ارسال مستقیم ویدیو در حالت پل: حداکثر **۱۰ مگابایت** (کمتر از `RUBIKA_DL_MAX_MB` اگر آن کوچک‌تر باشد)؛ فایل بزرگ‌تر به‌صورت لینک موقت MEGA فرستاده می‌شود. در حالت مستقیم، سقف عادی (پیش‌فرض ۴۰ مگابایت) برقرار است | `agent/source/media_download.py`، ثابت `BRIDGE_DIRECT_BYTES` و تابع `direct_bytes()` | مقدار `BRIDGE_DIRECT_BYTES` را تغییر بده؛ مصرف اینترنت گوشی و مهلت تونل Cloudflare را در نظر بگیر. |
| دریافت پیام‌های ورودی از روبیکا (فقط وقتی پل روشن است): هر **۲ ثانیه** یک `getUpdates` (اگر پیام باشد هر ۰٫۵ ثانیه)؛ ضربان (heartbeat) به Worker هر **۶۰ ثانیه**؛ هر درخواست حداکثر **۲۰** پیام. هنگام روشن شدن پل، پیام‌های قدیمی رد می‌شوند و دوباره پردازش نمی‌شوند | `agent/relay/phone_relay.py`، کلاس `Poller` و ثابت‌های `HEARTBEAT_SECONDS` و `POLL_LIMIT` | ثابت‌ها را تغییر بده؛ هر heartbeat یک درخواست Worker است (حدود ۱۴۴۰ درخواست در روز از سقف ۱۰۰٬۰۰۰). |
| نتیجهٔ نامعلوم ارسال (timeout یا خطای شبکه) هرگز دوباره ارسال نمی‌شود: relay پاسخ 504 یا 502 می‌دهد و کار `uncertain` می‌شود | `agent/relay/phone_relay.py`، تابع `_forward()` | قانون ثابت پروژه است؛ تغییر نده. |
| مقصدهای مجاز relay: فقط `botapi.rubika.ir` و میزبان‌های تک‌بخشی `<name>.rubika.ir` با https؛ هر درخواست باید هدر `x-relay-secret` (حداقل **۳۲ حرف**) داشته باشد. آدرس پل در کنسول فقط به شکل `https://<name>.trycloudflare.com` پذیرفته می‌شود | `agent/relay/phone_relay.py`، `HOST_RE` و `MIN_SECRET_CHARS`؛ `agent/common/rubika_route.py`، `FILE_HOST_PATTERN` و `BRIDGE_URL_PATTERN`؛ `src/bridge_api.js` | هر تغییر باید در JS و Python هم‌زمان انجام شود؛ تست‌های `tests/test_phone_relay.py` و `tests/test_bridge_callers.py` هماهنگی را نگه می‌دارند. |
| workflowهایی که `secrets.RUBIKA_TOKEN` دارند (به‌جز `ci.yml`) باید در همان env هر سه مورد `PHONE_RELAY_SECRET`، `AGENT_API_TOKEN` و `AGENT_API_BASE_URL` را داشته باشند؛ در غیر این‌صورت مسیر همیشه مستقیم می‌ماند | `.github/workflows/*.yml` | تست `tests/test_workflow_bridge_env.py` این قاعده را کنترل می‌کند. |
| وقتی پل روشن است، Worker هر درخواست به روبیکا را کوتاه‌تر از relay منتظر می‌ماند: توابع `rb` در فایل‌های `src/` حداکثر **۱۰ ثانیه** و تابع `rubika()` پنل مالک حداکثر **۱۲ ثانیه**، در حالی که relay تا **۶۰ ثانیه** صبر می‌کند. اگر Worker زودتر قطع کند، نتیجه نامعلوم است و ارسال دوباره انجام نمی‌شود؛ ممکن است پیام رسیده باشد ولی Worker خطا ببیند | `src/dl_intake.js`، `src/song_intake.js`، `src/art_intake.js`، `src/art_api.js`، `src/dl_api.js` (تابع `rb`) و `src/owner_panel.js` (تابع `rubika`) | مقدار `AbortSignal.timeout` را در هر فایل تغییر بده؛ قانون «نتیجهٔ نامعلوم هرگز دوباره ارسال نشود» را نگه دار. |
| در حالت پل از طریق `/bridge/in` کار می‌کند: دانلودر گروه (`/ <لینک>`)، آهنگ `//`، پاسخ متنی به سؤال کیفیت و بله/نه، دستورهای آرت، دستورهای PV مالک مثل `/دانلود` و `/آهنگ`، پنل متنی مالک. کار نمی‌کند: دکمه‌های شیشه‌ای (تأیید/رد آرت، انتشار Mob X)، چون `getUpdates` فشردن دکمه را نمی‌دهد؛ بازبینی TikTok با کنسول وب یا `/review` کار می‌کند. ضد‌تکرار: webhook و پل از همان کلیدهای `firstSeen` در `panel_events` استفاده می‌کنند، پس یک پیام دوبار پردازش نمی‌شود | `src/worker_entry.js` (مسیر `/bridge/in`)، `src/art_intake.js` (`handleArtBody`)، `src/bridge_api.js` (`handleBridgeIn`) | تست `tests/bridge_in_check.mjs` رفتار را کنترل می‌کند. هر رویداد پل یک خواندن اضافهٔ D1 برای کش مسیر (rubikaRoute) دارد چون env.DB در پنل مالک برای هر رویداد یک Proxy جدید است. |

## ارسال هوشمند (دانلودر و آهنگ)

| محدودیت | محل در کد | چطور عوض شود |
|---|---|---|
| بعد از **۲ کار ناموفق پشت‌سرهم** در آپلود، حالت «فقط لینک» (جدا برای دانلودر و آهنگ، و جدا برای مسیر مستقیم و پل). فایل بزرگ‌تر از حد و نتیجهٔ نامعلوم شمرده نمی‌شود | `src/upload_mode.js`، `FAILS_TO_LINK` | مقدار ثابت را تغییر بده. |
| تست دوبارهٔ آپلود بعد از **۳۰، ۶۰، ۱۲۰، ۲۴۰ و حداکثر ۳۶۰ دقیقه**؛ بعد از **۳ موفقیت پشت‌سرهم** فاصله از اول شروع می‌شود | `src/upload_mode.js`، `DELAYS_MS` و `STABLE_SUCCESSES` | مقدار ثابت‌ها را تغییر بده. |
| تلاش آپلود در هر کار: دانلودر **۲** (اصلی و فشرده)، آهنگ **۲** (`Music` و `File`)؛ تست دوباره فقط **۱** | `agent/source/media_download.py`، تابع `process()`؛ `agent/source/song_download.py`، `_upload_audio()` | همان توابع را تغییر بده. |
| پست عکسی (حداکثر ۱۰ عکس): اگر آپلود fail شود یا حالت «فقط لینک» باشد، برای هر عکس یک لینک موقت MEGA و همه در یک پیام | `agent/source/media_download.py`، `send_photo_links()`؛ `src/dl_api.js` | `MAX_PHOTOS` در `agent/source/media_photos.py` و سقف `10` در `src/dl_api.js` را با هم تغییر بده. |
| لینک موقت آهنگ هم روی حساب `MEGA_DL` و حدود **۶۰ دقیقه** است | `src/song_api.js` (status `link`) | مقدار ۶۰ دقیقه را تغییر بده. |
| مهلت GitHub Actions برای `/api/dl/mark` و `/api/song/mark`: **۶۰ ثانیه** (سایر درخواست‌ها **۳۰ ثانیه**)، چون Worker ممکن است چند درخواست ۱۰ ثانیه‌ای به روبیکا بزند | `agent/source/art_publish.py`، ثابت `SLOW_MARK_TIMEOUT` | مقدار ثابت را تغییر بده؛ نباید از انتظار Worker کمتر شود. |

## ثبت خطا (جدول `error_log`)

| محدودیت | محل در کد | چطور عوض شود |
|---|---|---|
| حداکثر **۵۰۰ ثبت در هر روز** (UTC) و **۳۰ گزارش در هر اجرای** GitHub Actions | `src/error_log.js`، `DAILY_CAP`؛ `agent/common/error_log.py`، `MAX_PER_RUN` | مقدار ثابت را تغییر بده. |
| نگهداری **۱۴ روز** | `src/d1_guard.js`، `RETENTION` | مقدار `days` را تغییر بده. |

خواندن خطاها: `SELECT * FROM error_log ORDER BY id DESC LIMIT 50`

## تست دستی موزیک‌یاب تلگرام (جدا از ربات)

| محدودیت | محل در کد | روش تغییر |
|---|---|---|
| اجرای دستی؛ مهلت هر جواب ربات تلگرام **۹۰ ثانیه**؛ کل اجرا **۱۲ دقیقه**؛ فایل صدا حداکثر **۵۰ مگابایت**؛ نام آهنگ حداکثر **۱۰۰** نویسه | `agent/source/tg_music.py`، ثابت‌های `ANSWER_SECONDS` و `MAX_BYTES` و تابع `clean_query`؛ `.github/workflows/telegram-music-test.yml` | مقدار را در همان فایل تغییر بده. |

## موزیک‌یاب حرفه‌ای `///` (ربات موزیک تلگرام)

| محدودیت | مقدار | محل در کد |
|---|---|---|
| هر عضو | هر ۳۰ دقیقه ۱ درخواست | `src/tg_intake.js` → `MEMBER_GAP_MS` |
| هر عضو در روز | ۳ | `MEMBER_DAY` |
| همهٔ اعضا در روز | ۲۰ | `GROUP_DAY` |
| کار در جریان | ۳ | `MAX_ACTIVE` |
| مالک | از چهار محدودیت بالا معاف | `processTgRequest` |
| فاصلهٔ دو جست‌وجو در تلگرام (برای همه) | ۶۰ ثانیه | `src/tg_api.js` → `TG_GAP_MS` |
| توقف بعد از محدودیت تلگرام / خطای ورود | ۶ ساعت / ۱ ساعت | `FLOOD_PAUSE_MS` / `LOGIN_PAUSE_MS` |
| مهلت انتخاب از لیست | ۳ دقیقه | `CHOOSE_MS` |
| لیست | ۱۰ آهنگ در هر صفحه، ۳ صفحه | `MAX_CHOICES` / `MAX_PAGES` |
| انتظار در صف / اجرا / ارسال | ۳۰ / ۲۰ / ۳۰ دقیقه | `QUEUE_MS` / `RUN_MS` / `SEND_MS` |
| طول اسم | ۱۰۰ حرف | `MAX_NAME` |
| فایل ورودی و خروجی | ۵۰ مگابایت | `MAX_FILE` / `tg_music.MAX_BYTES` |
| کار در هر اجرای GitHub | ۵ (حداکثر ۱۵ دقیقه برای شروع کار تازه) | `agent/source/tg_song.py` |
| پاک‌سازی `tg_jobs` | ۷ روز | `KEEP_MS` |

- «روز» از نیمه‌شب UTC (۰۳:۳۰ تهران) است.
- درخواستی که به تلگرام نرسیده (اجرا نشدن workflow یا تمام شدن نوبت) حساب نمی‌شود.
- پیش‌فرض خاموش است: `/حرفه‌ای روشن` و `/حرفه‌ای خاموش`.
