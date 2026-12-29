<div dir="rtl">

# ورس‌لاین (Versline)

**ابزار هوشمند تبدیل صوت و ویدیو به متن، ترجمه، خلاصه‌سازی و بایگانی کانال‌های تلگرام**

ورس‌لاین با کمک هوش مصنوعی کارهای زیر را برای شما انجام می‌دهد:

- 🎙️ **پیاده‌سازی متن** فایل‌های صوتی و ویدیویی (فایل یا لینک)
- 🌐 **ترجمه‌ی** متن و سند
- 📄 **خلاصه‌سازی** مقاله، کتاب و جزوه
- 📣 **بایگانی کانال تلگرام** به‌صورت یادداشت‌های Obsidian (با متن پیاده‌شده‌ی صوت‌ها، خلاصه و تقریر)
- 🗂️ **سازمان‌دهی هارد و آرشیو بزرگ**: فهرست کامل، پیدا کردن تکراری‌ها و ساخت ساختار مرتب با قاعده؛ بدون پاک کردن چیزی و بدون کلید API
- ❓ ساخت **سؤال و فلش‌کارت**، 🎞️ ساخت **اسلاید**، 🧩 **کدگذاری کیفی** و 🎓 **نگارش فصل یافته‌ها**

> برای کارهای هوش مصنوعی از حساب CLI خود در Codex، Claude Code، Antigravity یا OpenCode یا از کلید API سرویس‌های فعلی استفاده کنید. هزینه و سهمیه به حساب و مدل انتخابی بستگی دارد.

---

## ۱. نصب

### ویندوز

برنامه‌ی **PowerShell** را باز کنید، این خط را کپی و اجرا کنید:

```powershell
irm https://raw.githubusercontent.com/miroverse-solutions/versline/main/install.ps1 | iex
```

(حدود ۱۵۰ مگابایت دانلود می‌شود. نیازی به نصب پایتون نیست و ffmpeg هم همراه برنامه است.)

### مک و لینوکس

```sh
curl -LsSf https://raw.githubusercontent.com/miroverse-solutions/versline/main/install.sh | sh
```

### مهم

بعد از نصب، ترمینال را **ببندید و دوباره باز کنید**؛ سپس بررسی کنید:

```sh
versline --version
```

---

## ۲. تنظیم اولیه (فقط یک بار)

```sh
versline init
```

ابتدا مسیر اصلی و در صورت نیاز مسیر جداگانهٔ صوت و تصویر را انتخاب کنید. در حالت `api` برنامه سرویس، کلید، مدل و پروکسی را می‌پرسد. برای هارنس‌ها ابتدا CLI را نصب کنید و در خود آن وارد حساب شوید. برای دیدن تنظیمات ذخیره‌شده از `versline config` استفاده کنید.

### استفاده از هارنس‌ها

```sh
versline harness list
versline harness doctor
versline translate book.pdf --lang Persian --harness claude
versline summarize article.md --harness codex
versline transcribe lecture.mp3 --audio-harness antigravity
versline telegram archive @channel --summary --harness codex --audio-harness antigravity
```

در صورت خطای هارنس، ورس‌لاین خودکار به API نمی‌رود. برای انتخاب صریح API از `--harness api` و برای صوت از `--audio-harness api` استفاده کنید. پشتیبانی از صوت مستقیم به نسخه و مدل Antigravity وابسته است. [راهنمای تنظیم هارنس‌ها](docs/fa/configuration.md#harnesses)

---

## ۳. چند مثال آماده (کپی و اجرا کنید)

### 🎙️ تبدیل صوت یا ویدیو به متن

```sh
versline transcribe فایل.mp3
versline transcribe "https://example.com/lecture.mp4"
```

نتیجه در پوشه‌ی `output` ذخیره می‌شود. اگر کار نیمه‌کاره قطع شد، همان دستور را دوباره بزنید؛ از ادامه کار می‌کند.

### پیاده‌سازی آفلاین با TinyASR

پس از [نصب TinyASR](docs/fa/commands.md#tinyasr)، برای فایل محلی نیازی به کلید API یا اجرای `versline init` ندارید. فارسی پیش‌فرض است. برای فایل چندزبانه، زبان‌های مورد انتظار را با ویرگول جدا کنید.

```sh
versline transcribe lecture.mp3 --model tinyasr
versline transcribe lesson.mp3 --model tinyasr --languages fa,ar
versline transcribe interview.mp4 --model tinyasr --languages fa,en
```

فایل Markdown متن کامل را دارد. فایل JSON هم‌نام، زمان شروع و پایان و زبان هر کلمه را هم نگه می‌دارد.

### فهرست صوتی زمان‌دار

```sh
versline transcribe lecture.mp3 --audio-index --timestamped
versline audio-index lecture.srt
versline audio-index lecture.json --format txt
```

با `--audio-index` فهرست در کنار متن ذخیره می‌شود. اگر متن زمان‌دار دارید، دستور مستقل `audio-index` بدون ارسال صوت، فهرست را می‌سازد. هر سطر زمان آغاز یک نکته و عنوان آن را نشان می‌دهد، مانند «17:12 معنای «صاحب»: همراه و رفیق در عمل صالح.» [راهنمای ورودی‌ها و تنظیمات](docs/fa/commands.md#audio-index)

### 🌐 ترجمه

```sh
versline translate مقاله.md --lang English
```

### 📄 خلاصه‌سازی

```sh
versline summarize جزوه.pdf
versline summarize جزوه.pdf --mode outline        # فقط سرفصل‌ها
versline summarize paper.pdf --output-lang Persian # خلاصه‌ی فارسی از متن انگلیسی
```

### 📣 بایگانی کانال تلگرام

بدون نیاز به ورود به حساب (برای کانال‌های **عمومی**):

```sh
# اول ببینید در این بازه چه پست‌هایی هست (چیزی ذخیره نمی‌شود)
versline telegram archive @نام_کانال --web --since 2026-03-01 --dry-run

# بایگانی در پوشه‌ی Obsidian شما
versline telegram archive @نام_کانال --web --since 2026-03-01 -o ~/Vault/کانال
```

برای کانال خصوصی یا برای دانلود فایل‌های صوتی بزرگ، یک بار با حساب خود وارد شوید:

```sh
versline telegram login
versline telegram archive @نام_کانال --since 1404-07-01 --summary --taqrir -o ~/Vault/کانال
```

- `--summary` یک خلاصه به بالای هر یادداشت اضافه می‌کند.
- `--taqrir` سخنرانی را به یک متن مکتوب منظم تبدیل می‌کند.
- تاریخ را می‌توانید شمسی بنویسید (مثل `1404-07-01`).
- اگر اجرا قطع شد، دوباره همان دستور را بزنید؛ پست‌های تمام‌شده تکرار نمی‌شوند.

تقریر مباحثات یک گروه یا چت بین دو تاریخ (صوت‌ها پیاده، اسناد و عکس‌ها خوانده می‌شوند؛ تقریر توصیفی و فهرست گزاره‌ها با ادله‌شان):

```sh
versline telegram taqrir @گروه_مباحثه --since 1404-07-01 --until 1404-07-15 --style both -o ~/Vault/تقریرات
```

### 🗂️ سازمان‌دهی هارد و آرشیو

```sh
# از ریشهٔ هارد اجرا کنید
versline organize scan "کتابخانه" "دانلودها"   # فهرست‌برداری (فقط خواندن)
versline organize dupes      # گزارش تکراری‌ها در _versline_organize/reports
versline organize plan       # برنامه بر اساس rules.txt (فقط پیش‌نمایش)
versline organize apply      # اجرا: کپی، و جابه‌جایی صوت/ویدیو (قابل بازگشت)
versline organize verify     # تطبیق
```

این دستورها کلید API لازم ندارند. اگر قطع شد، دوباره همان دستور را بزنید. راهنما: [docs/fa/organize.md](docs/fa/organize.md)

### 🔄 به‌روزرسانی

```sh
versline update
```

---

## ۴. همه‌ی دستورها

| دستور | کار |
| :--- | :--- |
| `versline init` | انتخاب هارنس یا تنظیم اتصال API |
| `versline harness list` و `versline harness doctor` | بررسی نصب و آمادگی CLIها |
| `versline config` | نمایش تنظیمات ذخیره‌شده |
| `versline update` | به‌روزرسانی برنامه |
| `versline transcribe` | صوت/ویدیو ← متن |
| `versline audio-index` | فهرست موضوعی زمان‌دار از صوت یا متن زمان‌دار |
| `versline translate` | ترجمه‌ی فایل |
| `versline summarize` | خلاصه‌سازی |
| `versline telegram` | بایگانی کانال تلگرام، تقریر مباحثات یک گفتگو، فهرست مخاطبین/گفتگوها، ارسال و فوروارد گروهی |
| `versline organize` | فهرست‌برداری هارد و پیدا کردن فایل‌های تکراری |
| `versline export` | خروجی Word و PDF از فایل‌های Markdown (همه‌ی دستورها هم `--export` دارند) |
| `versline qude` | ساخت سؤال و فلش‌کارت (CSV، Anki، HTML) |
| `versline qualcode` | کدگذاری کیفی مصاحبه‌ها |
| `versline research` | نگارش مرحله‌ای فصل یافته‌ها |
| `versline slides` | ساخت اسلاید از Markdown |
| `versline obsidian install` | نصب/به‌روزرسانی افزونه‌ی Obsidian یعنی [Versobs](docs/fa/obsidian.md) در والت |
| `versline bridge` | رابط JSON برای برنامه‌های دیگر (مورد استفاده‌ی افزونه‌ی Obsidian) |

برای راهنمای هر دستور بنویسید: `versline <دستور> --help` (مثلاً `versline transcribe --help`).

---

## ۵. مشکلی پیش آمد؟

| مشکل | راه‌حل |
| :--- | :--- |
| `versline` پیدا نمی‌شود | ترمینال را ببندید و **دوباره** باز کنید |
| خطای کلید API | دوباره `versline init` را اجرا کنید |
| به سرویس هوش مصنوعی وصل نمی‌شود | پروکسی بدهید: `--proxy socks5://127.0.0.1:10808` یا آن را در `versline init` وارد کنید |
| متن فارسی در ویندوز به‌هم‌ریخته است | فقط نمایش کنسول است؛ فایل خروجی را با ویرایشگر (مثل Notepad++ یا VS Code) باز کنید |
| تلگرام می‌گوید «Not logged in» | `versline telegram login` را بزنید، یا برای کانال عمومی `--web` اضافه کنید |
| کار طولانی قطع شد | همان دستور را دوباره اجرا کنید؛ ادامه می‌یابد |

مشکلات بیشتر: [رفع اشکال](docs/fa/troubleshooting.md)

---

## ۶. مستندات کامل

| | فارسی | English |
| :--- | :--- | :--- |
| فهرست | [docs/fa/index.md](docs/fa/index.md) | [docs/en/index.md](docs/en/index.md) |
| نصب | [نصب](docs/fa/installation.md) | [Installation](docs/en/installation.md) |
| تنظیمات | [تنظیمات](docs/fa/configuration.md) | [Configuration](docs/en/configuration.md) |
| دستورها | [مرجع دستورها](docs/fa/commands.md) | [Command reference](docs/en/commands.md) |
| تلگرام | [بایگانی تلگرام](docs/fa/telegram.md) | [Telegram archive](docs/en/telegram.md) |
| خروجی Word/PDF | [راهنما](docs/fa/export.md) | [Export guide](docs/en/export.md) |
| افزونه‌ی Obsidian | [Versobs](docs/fa/obsidian.md) | [Versobs](docs/en/obsidian.md) |
| سازمان‌دهی آرشیو | [راهنما](docs/fa/organize.md) · [طراحی](docs/fa/organize-design.md) | [Organize guide](docs/en/organize.md) |
| برنامه‌نویسان | [کتابخانه و MCP](docs/fa/library.md) · [معماری](docs/fa/architecture.md) | [Library & MCP](docs/en/library.md) · [Architecture](docs/en/architecture.md) |

---

مجوز: MIT · ساخته‌شده توسط [Miroverse Solutions](https://github.com/miroverse-solutions)

</div>
