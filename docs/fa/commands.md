# مرجع دستورها

[فهرست](index.md) · [English](../en/commands.md) · **فارسی**

گزینه‌های سراسری (`-v`، `--env-file`، `--extra-body`، `--version`) **قبل از** نام دستور می‌آیند؛ [تنظیمات](configuration.md#global-cli-options) را ببینید. مرجع دقیق و همیشه به‌روز: `versline <command> --help`.

گزینه‌های `--harness`، `--audio-harness` و `--image-harness` قبل یا بعد از دستور پذیرفته می‌شوند. [راهنمای انتخاب هارنس](configuration.md#harnesses)

**گزینه‌های مشترک LLM** (در بیشتر دستورها؛ مقدار تنظیمات را بازنویسی می‌کنند): `--model`، `--provider` (Google، OpenAI، OpenRouter، AvalAI، OpenAICompatible)، `--api-key`، `--api-endpoint`، `--proxy`، `--extra-body`.
**یادداشت برای پرامپت** (بیشتر دستورها): `--note TEXT` یک دستور اضافه به پرامپت می‌افزاید؛ `--note-file FILE` همین کار را از فایل `.md`/`.txt` انجام می‌دهد.

**حالت دسته‌ای** (`transcribe`، `audio-index`، `translate`، `summarize`، `qualcode`، `slides`، `qude`): هر تعداد فایل، پوشه یا الگوی glob بدهید و گزینه‌ها را بعد از آن‌ها بنویسید؛ مثلاً `versline translate notes/ extra.md -l French`. پوشه‌ها به فایل‌های قابل‌پردازش باز می‌شوند (`--recursive` زیرپوشه‌ها را هم می‌گردد و خروجی‌های تولیدشده مثل `*_translated.md` نادیده گرفته می‌شوند). فایل‌های تمام‌شده رد می‌شوند (برای اجرای دوباره از `-f/--force` استفاده کنید) و فایلی که نیمه‌کاره مانده از پیشرفت ذخیره‌شده ادامه می‌یابد. خطا در یک فایل بقیه را متوقف نمی‌کند و در صورت هر خطا کد خروج ۱ است. با چند ورودی، `-o` یک **پوشه** است.

## دستورهای تنظیم

| دستور | توضیح |
| :--- | :--- |
| `versline harness list` | فهرست ابزارهای نصب‌شده و ورودی‌های پشتیبانی‌شده |
| `versline harness doctor` | بررسی نسخه، گزینه‌های لازم و وضعیت ورود در صورت امکان، بدون درخواست مدل |
| `versline init` | تنظیم تعاملی اولیه؛ `config.env` کاربر را می‌نویسد |
| `versline config [--show] [--path]` | نمایش تنظیمات (رازها پوشانده) یا فقط مسیر فایل |
| `versline update` | به‌روزرسانی به آخرین انتشار GitHub |
| `versline obsidian vaults/install/status` | نصب یا به‌روزرسانی افزونه‌ی Versobs در والت Obsidian؛ [افزونه‌ی Obsidian](obsidian.md) |
| `versline bridge info/run` | رابط JSON برای برنامه‌های دیگر؛ [پروتکل bridge](library.md#پروتکل-bridge) |

## `transcribe`

```sh
versline transcribe FILE_OR_URL_OR_FOLDER... [OPTIONS]
```

صوت/ویدیو با ffmpeg به تکه‌های هم‌پوشان (پیش‌فرض ۹۰۰ ثانیه با ۱۸۰ ثانیه هم‌پوشانی) تقسیم می‌شود، هر تکه با مدل و با بافت تکه‌های قبلی پیاده می‌شود و در پایان ادغام می‌گردد. لینک‌ها (`http(s)://`) ابتدا در `temp/downloads` دانلود می‌شوند. پیشرفت در `work_dir/<name>/progress.json` ذخیره می‌شود، پس اجرای ناتمام ادامه می‌یابد. در پایان گزارش هزینه چاپ می‌شود.

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-o, --output PATH` | فایل خروجی | `output/<name>.md` (با `--json` برابر `.json`) |
| `--chunk-size N`، `--overlap N` | طول تکه / هم‌پوشانی (ثانیه) | `900` / `180` |
| `--prompt-file FILE` | پرامپت سیستمی سفارشی | پرامپت فارسی داخلی |
| `-j, --json` | خروجی ساخت‌یافته‌ی JSON | خاموش |
| `-f, --force` | نادیده گرفتن کش | خاموش |
| `--fallback-model NAME` | مدلی که فقط تکه‌های ردشده توسط مدل اصلی (سیاست محتوا) را می‌گیرد؛ [تکه‌های مسدودشده](#blocked-chunks) را ببینید | `VERSLINE_TRANSCRIPTION_FALLBACK_MODEL` |
| `--fallback-provider/-api-key/-api-endpoint/-proxy` | اتصال مدل جایگزین (کلید و endpoint فقط وقتی سرویس یکی باشد به ارث می‌رسند) | تنظیمات LLM |
| `--fallback-extra-body JSON` / `--fallback-own-settings` | extra body فقط برای مدل جایگزین؛ تنظیمات جداگانه مانع به ارث رسیدن extra body مدل اصلی (با همان سرویس‌دهنده) می‌شود | `VERSLINE_TRANSCRIPTION_FALLBACK_EXTRA_BODY` / `…_OWN_SETTINGS` |
| `--skip-blocked` | بدون مدل جایگزین: به‌جای توقف، از تکه‌های مسدودشده رد شو (جای خالی با یک نشانه مشخص می‌شود) | خاموش |
| `--compress` | بازکدگذاری صوت به mp3 تک‌کاناله با بیت‌ریت پایین پیش از تکه‌کردن، تا حجم تکه‌ها کم بماند (برای محدودیت حجم درخواست) | خاموش |
| `--compress-kbps` | بیت‌ریت (kbps) برای `--compress` | 32 |
| `--audio-index` | ساخت فهرست موضوعی در کنار متن. [راهنمای فهرست صوتی](#audio-index) | خاموش |
| `--timestamped` | تولید بخش‌های زمان‌بندی‌شده. ابتدا STT بومی (`verbose_json`) و در صورت نبود، روش مبتنی بر تکه. نتیجه‌ی JSON و متن کامل در `.md` هم‌نام ذخیره می‌شود. | خاموش |
| `--timestamp-model` | مدل STT | `gpt-4o-mini-transcribe`؛ با OpenRouter: `elevenlabs/scribe-v2` |
| `--chunk-minutes N` | دقیقه در هر تکه برای مراحل مبتنی بر تکه | تنظیمات |
| `--native-timestamps-only` | به‌جای بازگشت به روش مبتنی بر تکه، خطا بده | خاموش |
| `--reuse-transcript` | رونویسی را رد کن، متن کش‌شده را استفاده کن و فقط زمان‌بندی را دوباره بساز (`--force` در این حالت فقط کش زمان‌بندی را پاک می‌کند) | خاموش |
| `--timestamp-provider/-api-key/-api-endpoint/-proxy/-language/-timeout` | اتصال STT (پیش‌فرض از تنظیمات LLM؛ زبان `fa`) | |

به‌علاوه‌ی گزینه‌های مشترک LLM و یادداشت.

<a id="blocked-chunks"></a>
**تکه‌های مسدودشده.** وقتی سرویس یک تکه را به‌خاطر سیاست محتوا رد کند (`content_filter`، `PROHIBITED_CONTENT`، `SAFETY` و …)، آن تکه با همان مدل دوباره امتحان نمی‌شود. اگر مدل جایگزین تنظیم شده باشد، فقط همان تکه به آن داده می‌شود و تکه‌ی بعدی دوباره با مدل اصلی می‌رود. اگر مدل جایگزین هم رد کند، آن تکه کنار گذاشته می‌شود، بقیه پیاده می‌شود، جای خالی با نشانه‌ای مثل `[⚠️ 15:00 تا 24:00 پیاده نشد: …]` مشخص می‌شود و در پایان یک خطا بازه‌ی زمانیِ پیاده‌نشده را اعلام می‌کند (هم‌پوشانی‌ای که تکه‌های همسایه پوشانده‌اند جزو بخش گم‌شده حساب نمی‌شود). بدون مدل جایگزین، کار روی تکه‌ی مسدودشده متوقف می‌شود، مگر اینکه `--skip-blocked` داده شود. به‌هم‌چسباندن تکه‌ها به‌صورت محلی (با تطبیق هم‌پوشانی متن) انجام می‌شود و هیچ مدلی را صدا نمی‌زند.

مدل‌های تبدیل گفتار به متن (نام شامل `whisper`، `scribe` یا `transcribe`، یا `--api-endpoint` که به `/audio/transcriptions` ختم شود) به‌جای `chat/completions` به نقطه‌ی `/audio/transcriptions` فرستاده می‌شوند. خروجی متن ساده است: پرامپت، `--note` و برچسب گوینده اثری ندارد.

### TinyASR

برای پیاده‌سازی محلی [TinyASR](https://huggingface.co/TelegramMessenger/TinyASR) به FFmpeg و کتابخانهٔ بومی با رابط C نسخهٔ ۱۰ نیاز دارید. نمونهٔ نصب در لینوکس

```sh
git clone https://github.com/dkaraush/tinyasr.git ~/Apps/tinyasr
cd ~/Apps/tinyasr
cargo build --release --features c-api
```

اگر کتابخانه قبلاً ساخته شده، نیازی به ساخت دوباره نیست. با `--tinyasr-home /path/to/tinyasr` می‌توانید پوشهٔ دیگری بدهید. ورس‌لاین در اولین اجرا با `cc` از `target/release/libtinyasr.a` کتابخانهٔ قابل بارگذاری می‌سازد و مدل‌ها را از حالت فشرده در کش کاربر باز می‌کند. فایل‌های نصب و مدل‌های اصلی تغییر نمی‌کنند.

```sh
versline transcribe lecture.mp3 --model tinyasr
versline transcribe lesson.mp3 --model tinyasr --languages fa,ar
versline transcribe interview.mp4 --model tinyasr --languages fa,en
versline transcribe session.mp3 --model tinyasr --languages fa,ar,en
versline transcribe talk.mp3 --timestamp-model tinyasr --languages fa,en --reuse-transcript --force
```

- با `--model tinyasr` صوت محلی بدون کلید API پردازش می‌شود. متن در Markdown و زمان‌های مطلق برحسب ثانیه در JSON هم‌نام ذخیره می‌شوند. هر عضو `words` شامل `word`، `start`، `end` و `language` است. با `-o result.md` هر دو فایل `result.md` و `result.json` ساخته می‌شوند.
- با `--languages` یک یا چند زبان تعیین کنید. پیش‌فرض فارسی (`fa`) است. TinyLID برای هر عبارت از میان زبان‌های داده‌شده انتخاب می‌کند. در حالت چندزبانه `native_language` برابر `mul` است. تشخیص تغییر زبان در کلمه‌های پراکنده، عبارت‌های کوتاه، لهجه‌ها یا گفتار هم‌زمان خطاپذیر است.
- بسته‌ها از `models/` انتخاب می‌شوند. برای فارسی `fa.tzf.gz`، برای عربی `ar.tzf.gz` و برای انگلیسی در نصب پیش‌فرض `en-fa.tzf.gz` استفاده می‌شود. فایل `silero_vad.onnx.gz` و در حالت چندزبانه `tinylid.bin.gz` هم لازم‌اند. نسخه‌های بازشده قابل استفاده‌اند. `--tinyasr-model` مسیر یا نام بستهٔ زبان اول را تغییر می‌دهد.
- با `--timestamp-model tinyasr` متن مدل اصلی حفظ می‌شود و `words` کلمه‌های شنیده‌شده توسط TinyASR را دارد. مدل اصلی ممکن است صوت را به سرویس بیرونی بفرستد. مثال آخر متن کامل قبلی را از کش پیاده‌سازی ورس‌لاین می‌خواند. برای ساخت فهرست با مدل محلی، `--audio-index --index-model NAME` به مدل متنی جدا نیاز دارد.
- تنظیمات پایدار در `.env.example` با پیشوند `VERSLINE_TRANSCRIPTION_TINYASR_` آمده‌اند. در تغییر زبان یا مدل از نام خروجی جدید یا `--force` استفاده کنید. اگر اجرا قطع شود، آخرین فایل ناتمام از ابتدا پردازش می‌شود.

## `audio-index`

```sh
versline transcribe lecture.mp3 --audio-index --timestamped
versline audio-index lecture.mp3
versline audio-index lecture.json --format txt
versline audio-index lesson.srt -o index.md --note "تعریف‌ها و شواهد را جدا بیاور"
versline audio-index "lessons/*.vtt" -o indexes/
```

خروجی مستقل کنار ورودی ذخیره می‌شود. در `transcribe --audio-index` فهرست کنار فایل پیاده‌سازی نوشته می‌شود. نام پیش‌فرض `lecture_audio_index.md` است. `--timestamped` اختیاری است و JSON زمان‌دار را هم ذخیره می‌کند. در مسیر تولید فهرست، متن کامل ویرایش‌شده در `text` و عبارت‌های اصلی سرویس زمان‌بندی در `segments` می‌آیند. برای استفادهٔ مجدد از زمان‌ها همین JSON را نگه دارید.

```text
17:12 معنای «صاحب»: همراه و رفیق در عمل صالح.
18:30 مصادیق «صاحب»: همسر، والدین، فرزند، شریک کاری و هم‌سفر.
1:00:45 توسّل به اهل‌بیت علیهم السلام.
```

- **ورودی آماده** می‌تواند JSON ورس‌لاین، Whisper یا WhisperX با `words`، `word_segments`، `segments`، کلمه‌های تو‌در‌تو یا آرایهٔ مستقیم باشد. نمونهٔ کلمه‌ای `[{"start":1032.5,"end":1033,"word":"صاحب"}]` و نمونهٔ عبارتی `[{"start":1032.5,"end":1036,"text":"صاحب یعنی همراه و رفیق"}]` است. زمان عددی بر حسب ثانیه و مطلق است. بازگشت زمان به ابتدای تکهٔ جدید خطا می‌دهد.
- **زیرنویس و متن** شامل SRT، WebVTT، LRC و TXT یا Markdown با سطرهایی مانند `[۱۷:۱۲] متن`، `17:12 متن` و `00:17:12.500 --> 00:17:16 متن` است. فایل باید UTF-8 باشد. متن بدون زمان پذیرفته نمی‌شود. متن آماده فقط به مدل متنی ارسال می‌شود.
- **زمان آغاز** از تطبیق عبارت آغازین با کلمه‌های زمان‌دار به دست می‌آید. در نبود تطبیق، ابتدای عبارت ثبت می‌شود. کسری ثانیه برای نمایش حذف می‌شود. برای صوت، سرویس زمان‌بندی با پشتیبانی از زمان کلمه یا عبارت لازم است. با `--timestamp-model` مدل آن را انتخاب کنید. اگر زمان دقیق در دسترس نیست، متن پیاده‌شده حفظ می‌شود. فقط با `--allow-approximate` فهرست تقریبی با هشدار مجاز است.
- **تنظیمات مستقل** شامل `--format md|txt`، `--note` یا `--note-file`، `--prompt-file`، `--model` برای مدل متنی و گزینه‌های اتصال معمول است. در `transcribe` از `--index-note`، `--index-prompt-file` و `--index-model` استفاده کنید. اگر مدل اصلی فقط تبدیل گفتار به متن انجام می‌دهد، برای فهرست مدل متنی جدا تعیین کنید.
- **پرامپت** در [فایل راهنمای فهرست‌نگاری](../../src/versline/resources/prompts/audio_index_prompt.md) قرار دارد. فایل سفارشی جای راهنما را می‌گیرد. برنامه قرارداد JSON و متن ورودی را به آن می‌افزاید. نقل‌قول و منبع باید در گفتار موجود باشند. جست‌وجوی منبع خارجی انجام نمی‌شود.
- **اجرای مجدد** خروجی موجود را رد می‌کند. برای بازسازی فهرست بدون تکرار پیاده‌سازی ذخیره‌شده از `audio-index --force` استفاده کنید. در `transcribe` گزینهٔ `--force` پیاده‌سازی را هم تکرار می‌کند. پاسخ بخش‌های کامل‌شده در کش محلی نگه داشته می‌شود.
- **رابط‌ها** در Bridge ابزار `audio.index` با `inputs` و در MCP ابزار `audio_index` با `file_path` در دسترس است. در ابزار `transcribe` هر دو رابط، `audio_index=true` فهرست را فعال می‌کند.

## `translate`

```sh
versline translate FILE_OR_FOLDER... [-l LANGUAGE] [-o BASE_PATH] [-f]
```

`-l/--lang` پیش‌فرض `Persian`. `-o` مسیر پایه است: **هم** `.md` و **هم** `.txt` (بدون Markdown) نوشته می‌شود. `-f` کش را نادیده می‌گیرد. به‌علاوه‌ی گزینه‌های مشترک.

## `summarize`

```sh
versline summarize FILE_OR_FOLDER... [OPTIONS]
```

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-m, --mode` | `outline`، `detailed`، `slides` | `detailed` |
| `-c, --compression 1-100` | طول هدف به‌درصدِ متن اصلی | تصمیم مدل |
| `-l, --output-lang` | زبان خلاصه؛ `auto` یعنی همان زبان منبع | `auto` |
| `--preserve-terms / --no-preserve-terms` | هنگام تفاوت زبان، اصطلاح اصلی در پرانتز بیاید | روشن |
| `-d, --didactic` | بازساختار آموزشی دو مرحله‌ای (نقشه‌ی آموزش، سپس خروجی بازچیده‌شده؛ با کش پرامپت) | خاموش |
| `-o, --output` | فایل `.md` خروجی | `output/...` |

ورودی می‌تواند هر فایل پشتیبانی‌شده‌ی پردازشگر سند باشد (Markdown، متن، PDF، DOCX، PPTX و ...).

## `qude`

تولید سؤال و خروجی گرفتن.

```sh
versline qude INPUT_PATH... [OPTIONS]    # فایل‌ها و/یا پوشه‌ها
```

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-o, --output` | پوشه‌ی خروجی | `output` |
| `-p, --provider` | `openai`، `avalai`، `gemini`، `openrouter`، `custom` | تنظیمات |
| `-m, --model`، `-k, --api-key`، `-b, --base-url`، `--proxy`، `--extra-body` | تنظیمات سرویس‌دهنده | |
| `-t, --type` | `mcq` یا `open` | `mcq` |
| `-l, --lang` | کد زبان | `en` |
| `-c, --count` | تعداد سؤال برای هر تکه/اسلاید | حداکثر ممکن |
| `--formats` | `csv`، `anki`، `html`، `all` (با ویرگول) | `all` |
| `--style FILE` | CSS سفارشی برای Anki/HTML | |
| `--prompt FILE` | پرامپت سفارشی | |
| `--slides-per-batch / --pages-per-batch / --words-per-batch` | اندازه‌ی دسته برای PPTX / PDF و DOCX / Markdown و متن | `5` / `5` / `2000` |
| `--answer-length` | برای `open`: تعداد کلمه (`200`)، `short`/`medium`/`long` یا `mixed` | |
| `-f, --force` / `--no-cache` / `-r, --regenerate` / `--debug` | نادیده گرفتن کش / خاموش کردن کش / بازسازی خروجی فقط از کش / اشکال‌زدایی | |
| `--note`، `--note-file` | دستور اضافه | |

## `qualcode`

کدگذاری کیفی فایل مصاحبه/متن.

```sh
versline qualcode INPUT_PATH_OR_FOLDER... [OPTIONS]
```

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-m, --method` (تکرارپذیر) | `thematic`، `grounded`، `content`، `framework`، `colaizzi` | `thematic` |
| `--format` (تکرارپذیر) | `json`، `markdown`، `csv`، `segments-csv`، `detailed-csv` | json و markdown |
| `--code TEXT` (تکرارپذیر)، `--codebook FILE` | کدهای اولیه / کدبوک (`.txt .md .csv .json`) | |
| `--central-concepts FILE` | فایل مفاهیم محوری | |
| `--code-mode` | `guided` یا `strict` | `guided` |
| `--analysis-language` | `auto`، `fa`، `en` | `auto` |
| `--words-per-batch` | سقف کلمه در هر دسته | `1200` |
| `--citation / --no-citation` | افزودن نقل‌قول‌های شاهد | خاموش |
| `--csv-fill-quotes-from-segments / --no-...` | پر کردن نقل‌قول‌های خالی CSV از متن بخش | روشن |
| `--excel / --no-excel` | کنار هر CSV فایل `.xlsx` هم بنویس | روشن |
| `--fail-on-parse-error` | اگر JSON یک دسته خوانده نشد، شکست بخور | خاموش |
| `-o`، `-f`، `-p/--provider`، `--model`، `--api-key`، `--api-endpoint`، `--proxy`، `--extra-body`، `--note`، `--note-file` | مثل بقیه | `-o output` |

## `research`

نگارش مرحله‌ای دانشگاهی؛ فعلاً بخش **یافته‌ها** (فصل ۴) با روش `thematic-colaizzi`.

1. `--stage outline` طرح کلی فصل را می‌سازد.
2. شما طرح را بازبینی/ویرایش می‌کنید.
3. `--stage full` متن نهایی را می‌نویسد. بدون هر دو گزینه‌ی `--approved-outline-file` و `--approve-outline` **مسدود** است.

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-i, --input-json FILE` | اطلاعات و مواد پژوهش (الگو در ادامه) | |
| `-s, --stage` | `outline` یا `full` | `outline` |
| `--section`، `-m, --method` | بخش / روش | `findings` / `thematic-colaizzi` |
| `-l, --output-lang` | `auto` یعنی زبان منبع | `auto` |
| `--approved-outline-file`، `--approve-outline` | برای `full` الزامی | |
| `--demographics-file`، `--themes-table-file`، `--central-concepts-file` | فایل‌های مواد (csv/xlsx/md/txt/docx/pdf) | |
| `--coded-segments-file` (تکرارپذیر)، `--coded-segments-dir` | خروجی‌های تحلیل (کدها، MAXQDA، ماتریس مضامین) | |
| `--interview-file` (تکرارپذیر)، `--interviews-dir` | فقط متن خام مصاحبه‌ها | |
| `--writing-guide-file` | ساختار و سبک الزامی فصل | |
| `--sample-output-file` | نمونه‌ی سبک | |
| `--revision-file` | شرح اصلاحات برای اجرای مجدد | |
| `--revision-history-file` | تاریخچه‌ی تجمعی اصلاحات (JSON) | فایل خودکار `<outline_stem>.revision-history.json` |
| `-o, --output` | فایل `.md` خروجی | `output/<stem>_<section>_<stage>.md` |

به‌علاوه‌ی گزینه‌های مشترک LLM و یادداشت. نکته‌ها: فقط متن توصیفی فصل ۴ نوشته می‌شود (بدون بحث و نتیجه‌گیری)؛ داده‌ی ناموجود به‌صورت `[NEEDS DATA: ...]` می‌آید؛ نقل‌قول و فراوانی باید از مواد داده‌شده باشد. همه‌ی شرح اصلاحات در فایل تاریخچه جمع می‌شود و در اجراهای بعدی دوباره اعمال می‌شود. ورودی `.docx` از طریق MarkItDown خوانده می‌شود.

```json
{
  "study": {
    "title": "عنوان پایان‌نامه", "domain": "روان‌شناسی",
    "section_goal": "Chapter 4 findings", "method": "thematic-colaizzi",
    "research_questions": ["سؤال ۱", "سؤال ۲"]
  },
  "materials": {
    "demographics_table": "اختیاری",
    "themes_table": "اختیاری", "central_concepts": "اختیاری", "coded_segments": "اختیاری",
    "interviews": [{ "name": "interview_01.md", "content": "متن اختیاری" }]
  }
}
```

```sh
versline research -i study.json --stage outline --demographics-file demo.xlsx \
  --coded-segments-dir ./coded --writing-guide-file guide.md -o output/ch4_outline.md
versline research -i study.json --stage full --approved-outline-file output/ch4_outline_approved.md \
  --approve-outline --revision-file revisions.md -o output/ch4_full.md
```

## `slides`

ساخت اسلاید HTML/CSS/TypeScript از فایل Markdown.

| گزینه | توضیح | پیش‌فرض |
| :--- | :--- | :--- |
| `-o, --output` | پوشه‌ی خروجی | `output` |
| `--prompt-file`، `--font-file`، `--font-family` | پرامپت سفارشی / فونت محلی (`.ttf .otf .woff .woff2`) / نام خانواده در CSS | `Vazirmatn` (همراه برنامه) |
| `--build`، `--single-file`، `--install-deps / --no-install-deps` | ساخت با Vite (نیازمند Node/npm)؛ خروجی تک‌فایل؛ نصب وابستگی‌های npm پیش از ساخت | خاموش، خاموش، روشن |
| `--npm-registry URL` | رجیستری برای `--build` | `VERSLINE_SLIDES_NPM_REGISTRY` |
| `--include-all-content` / `--verbatim-text` | هیچ محتوایی حذف نشود / فقط متن عین منبع | خاموش |
| `--no-scroll / --allow-scroll` | جا دادن همه‌ی محتوا بدون اسکرول | no-scroll |
| `--uniform-size / --no-uniform-size`، `--slide-size` | اندازه‌ی یکسان؛ `small` ‏720×480، `medium` ‏960×640، `large` ‏1280×800 | روشن، `medium` |
| `--chunk-size N` | تولید تدریجی از تکه‌های حدود N نویسه (۰ = کل فایل) | `0` |
| `--impress` | اسلاید سه‌بعدی Impress.js (HTML مستقل) | خاموش |
| `--revealjs` | اسلاید Reveal.js | خاموش |

به‌علاوه‌ی گزینه‌های مشترک LLM و یادداشت.

## `telegram`

`telegram login`، `telegram logout`، `telegram chats` (فیلتر نوع، خوانده‌نشده، بایگانی؛ ذخیره به CSV/MD)، `telegram contacts` (نام، شماره، نام کاربری، شناسه)، `telegram members GROUP`، `telegram archive CHANNEL`، `telegram pack ARCHIVE`، `telegram taqrir CHAT` (تقریر مباحثات یک گفتگو بین دو تاریخ)، `telegram notes CHAT` (گفتگوی صندوق نکته‌ها به یادداشت: مدل پیام‌ها را گروه‌بندی می‌کند و شما بازبینی می‌کنید)، `telegram send LIST` (ارسال یا فوروارد گروهی با سرعت کنترل‌شده به فهرست CSV/MD). توضیح کامل در [بایگانی کانال تلگرام](telegram.md).

## `organize`

`organize scan SOURCE...`، `stats`، `dupes`، `export`، `status`، `plan`، `apply`، `verify`، `revert-moves`. بدون هوش مصنوعی؛ همه جز `apply` فقط‌خواندنی‌اند (`apply` کپی می‌کند و صوت/ویدیو را با امکان بازگشت جابه‌جا می‌کند). توضیح کامل در [سازمان‌دهی آرشیو فایل‌ها](organize.md) و [سند طراحی](organize-design.md).

## خروجی Word/PDF

`export فایل... [--to docx,pdf]` هر Markdown را تبدیل می‌کند؛ همه‌ی دستورهای بالا (جز `slides`) گزینه‌ی `--export docx,pdf` و `--export-frontmatter/--no-export-frontmatter` هم دارند. [راهنما](export.md).

## موجود نیست

`download` در سورس هست (`commands/download.py`) ولی در خط فرمان **ثبت نشده است**. برای دانلود یک لینک، آن را مستقیم به `versline transcribe` بدهید.
