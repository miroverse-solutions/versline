# Command reference

[Index](index.md) · **English** · [فارسی](../fa/commands.md)

Global options (`-v`, `--env-file`, `--extra-body`) may be written before or after the command and its inputs; see [Configuration](configuration.md#global-cli-options). Run `versline <command> --help` for the authoritative list.

**Batch mode** (`transcribe`, `audio-index`, `translate`, `summarize`, `qualcode`, `slides`, `qude`): give any number of files, folders or glob patterns, with options after them, e.g. `versline translate notes/ extra.md -l French`. Folders are expanded to the files the command understands (`--recursive` also searches sub-folders; files this toolkit generated, such as `*_translated.md`, are ignored). Files already finished are skipped (output exists; use `-f/--force` to redo) and an interrupted file resumes from its saved progress. One failing file does not stop the others; the exit code is 1 if any failed. With several inputs, `-o` is an output **directory**.

Use `--harness`, `--audio-harness` and `--image-harness` before or after the command. See [CLI harnesses](configuration.md#harnesses).

**Common LLM options** (available on most commands, override the configured values): `--model`, `--provider` (Google, OpenAI, OpenRouter, AvalAI, OpenAICompatible), `--api-key`, `--api-endpoint`, `--proxy`, `--extra-body`.
**Prompt notes** (most commands): `--note TEXT` appends an instruction to the prompt; `--note-file FILE` does the same from a `.md`/`.txt` file.

## Setup commands

| Command | Description |
| :--- | :--- |
| `versline harness list` | Show CLI locations and possible inputs |
| `versline harness doctor` | Check versions, required flags and available login status without a model call |
| `versline init` | Interactive first-time setup; writes the per-user `config.env` |
| `versline config [--show] [--path]` | Show saved settings (secrets masked) or just the file path |
| `versline update` | Update to the latest GitHub release |
| `versline obsidian vaults/install/status` | Install or update the Versobs Obsidian plugin in a vault; see [Obsidian plugin](obsidian.md) |
| `versline bridge info/run` | JSON interface for other programs; see [Bridge protocol](library.md#bridge-protocol) |

## `transcribe`

```sh
versline transcribe FILE_OR_URL_OR_FOLDER... [OPTIONS]
```

Audio/video is split with ffmpeg into overlapping chunks (default 900 s, 180 s overlap), each chunk is transcribed by the LLM with context from earlier chunks, then merged. URLs (`http(s)://`) are downloaded to `temp/downloads` first. Progress is cached in `work_dir/<name>/progress.json`, so interrupted runs resume. A cost report is printed at the end.

| Option | Description | Default |
| :--- | :--- | :--- |
| `-o, --output PATH` | Output file | `output/<name>.md` (`.json` with `--json`) |
| `--chunk-size N`, `--overlap N` | Chunk length / overlap in seconds | `900` / `180` |
| `--prompt-file FILE` | Custom system prompt | built-in Persian prompt |
| `-j, --json` | Structured JSON output | off |
| `-f, --force` | Ignore the cache | off |
| `--fallback-model NAME` | Model that gets only the chunks the main model blocks (content policy); see [Blocked chunks](#blocked-chunks) | `VERSLINE_TRANSCRIPTION_FALLBACK_MODEL` |
| `--fallback-provider/-api-key/-api-endpoint/-proxy` | Connection for the fallback model (key and endpoint are inherited only when the provider is the same) | LLM settings |
| `--fallback-extra-body JSON` / `--fallback-own-settings` | Extra body only for the fallback model; own settings stop it inheriting the LLM extra body on the same provider | `VERSLINE_TRANSCRIPTION_FALLBACK_EXTRA_BODY` / `…_OWN_SETTINGS` |
| `--skip-blocked` | Without a fallback model: skip blocked chunks (a placeholder marks the gap) instead of aborting | off |
| `--compress` | Re-encode audio to mono low-bitrate mp3 before splitting so chunks stay small (avoids provider payload limits) | off |
| `--compress-kbps` | Bitrate (kbps) used by `--compress` | 32 |
| `--audio-index` | Save a [timed topic index](#audio-index) alongside the transcript | off |
| `--timestamped` | Also produce time-aligned segments. Tries the native STT endpoint (`verbose_json`) and falls back to chunk-based timestamping. Writes a JSON result plus the full text in a sibling `.md`. | off |
| `--timestamp-model` | STT model | `gpt-4o-mini-transcribe`; `elevenlabs/scribe-v2` on OpenRouter |
| `--chunk-minutes N` | Minutes per chunk for chunk-based phases | config |
| `--native-timestamps-only` | Fail instead of falling back to chunk-based timestamps | off |
| `--reuse-transcript` | Skip transcription, reuse the cached transcript, redo only timestamping (`--force` then resets only the timestamp caches) | off |
| `--timestamp-provider/-api-key/-api-endpoint/-proxy/-language/-timeout` | STT connection overrides (default to LLM settings; language `fa`) | |

Plus the common LLM and prompt-note options.

<a id="blocked-chunks"></a>
**Blocked chunks.** When the provider refuses a chunk for content-policy reasons (`content_filter`, `PROHIBITED_CONTENT`, `SAFETY`, …), the chunk is not retried with the same model. With a fallback model set, only that chunk is sent to it and the next chunk goes back to the main model. If the fallback blocks it too, the chunk is skipped, the rest is transcribed, a placeholder such as `[⚠️ 15:00 تا 24:00 پیاده نشد: …]` marks the gap, and an error at the end names the missing time range (the overlap that neighbouring chunks cover is not counted as missing). Without a fallback model the run stops at the blocked chunk unless `--skip-blocked` is given. Merging the chunks is done locally (text overlap matching) and calls no model.

Speech-to-text models (names containing `whisper`, `scribe` or `transcribe`, or an `--api-endpoint` ending in `/audio/transcriptions`) are sent to the `/audio/transcriptions` endpoint instead of `chat/completions`. They return plain text: the prompt, `--note` and speaker labels do not apply.

### TinyASR

For local [TinyASR](https://huggingface.co/TelegramMessenger/TinyASR) install FFmpeg and build C API v10. Example for Linux

```sh
git clone https://github.com/dkaraush/tinyasr.git ~/Apps/tinyasr
cd ~/Apps/tinyasr
cargo build --release --features c-api
```

Skip the build if already installed. Use `--tinyasr-home /path/to/tinyasr` for a different checkout. On first use, Versline links `target/release/libtinyasr.a` into a shared library with `cc` and unpacks model files in the user cache. The original installation stays intact.

```sh
versline transcribe lecture.mp3 --model tinyasr
versline transcribe lesson.mp3 --model tinyasr --languages fa,ar
versline transcribe interview.mp4 --model tinyasr --languages fa,en
versline transcribe session.mp3 --model tinyasr --languages fa,ar,en
versline transcribe talk.mp3 --timestamp-model tinyasr --languages fa,en --reuse-transcript --force
```

- `--model tinyasr` processes local recordings without an API key. It writes Markdown and JSON together, e.g. `-o result.md` produces `result.md` and `result.json`. Each entry in `words` has `word`, `language`, `start` and `end` in seconds from the start of the recording.
- Persian (`fa`) is the default. With multiple candidate languages, TinyLID selects a language per phrase and `native_language` is `mul`. Short insertions, accented speech, rapid switches and overlapping voices can be misclassified.
- The default checkout provides `models/fa.tzf.gz`, `ar.tzf.gz`, `en-fa.tzf.gz` (English), `silero_vad.onnx.gz` and, for mixed speech, `tinylid.bin.gz`. Uncompressed files also work. Override the first language pack with `--tinyasr-model` (filename under `models/` or absolute path).
- `--timestamp-model tinyasr` keeps the main transcript and the native TinyASR words separately. The primary model may upload audio. The last example reuses a complete cached main transcript. For topic indexing, add `--audio-index --index-model NAME` to select a separate text model.
- See `VERSLINE_TRANSCRIPTION_TINYASR_*` in `.env.example` for persistent settings. Use a new output path or `--force` when switching languages or models. Interrupted TinyASR files restart from the beginning.

## `audio-index`

```sh
versline transcribe lecture.mp3 --audio-index --timestamped
versline audio-index lecture.mp3
versline audio-index lecture.json --format txt
versline audio-index lesson.srt -o index.md --note "تعریف‌ها و شواهد را جدا بیاور"
versline audio-index "lessons/*.vtt" -o indexes/
```

Create a Persian topic index, one start time and descriptive title per line. The standalone command writes `lecture_audio_index.md` beside the input. With `transcribe --audio-index`, the file goes beside the primary output. Add `--timestamped` to retain reusable JSON with edited `text` and the timing provider’s original `segments`.

- **Timed transcripts** may be UTF-8 JSON (Versline, Whisper, WhisperX, top-level lists, `words`, `segments`, `segments[].words`, `word_segments`), SRT, WebVTT, LRC or TXT/Markdown. Examples include `[{"word":"صاحب","start":1032.5,"end":1033}]`, `[{"text":"صاحب یعنی همراه","start":1032.5,"end":1036}]`, `17:12 text`, `[۱۷:۱۲] text` and `00:17:12.500 --> 00:17:16 text`. Use absolute seconds or clock times. Untimed text and clocks that reset at chunk boundaries are rejected. Only the text model is needed for timed files.
- **Timing** comes from the first matched word or the start of its phrase, rounded down for display. Media requires a timestamp-capable provider. Use `--timestamp-model` to select its model. Transcription is saved before indexing. Opt into coarse timestamps with `--allow-approximate` to accept an approximate index with a warning.
- **Options** include `--format md|txt`, `--note` or `--note-file`, `--prompt-file`, `--model` for text generation and the common connection options. With `transcribe`, use `--index-note`, `--index-prompt-file` and `--index-model`. Select a separate text model if the primary model only accepts speech.
- **Prompt** overrides replace the [editorial instructions](../../src/versline/resources/prompts/audio_index_prompt.md). The JSON contract and transcript are appended automatically. Quotations and citations are checked against the transcript. There is no external source lookup.
- **Resume** reuses completed sections from local cache. Existing files are skipped. Use `audio-index --force` to rebuild the index while retaining the saved transcript. With `transcribe`, `--force` also rebuilds the transcript.
- **Integrations** expose `audio.index` with `inputs` in Bridge and `audio_index` with `file_path` in MCP. Both support `audio_index=true` on `transcribe`.

## `translate`

```sh
versline translate FILE_OR_FOLDER... [-l LANGUAGE] [-o BASE_PATH] [-f]
```

`-l/--lang` default `Persian`. `-o` is a base path: **both** a `.md` and a Markdown-stripped `.txt` are written. Finished chunks are saved in `work_dir/`, so an interrupted translation resumes; `-f` redoes everything. Plus the common options.

## `summarize`

```sh
versline summarize FILE_OR_FOLDER... [OPTIONS]
```

| Option | Description | Default |
| :--- | :--- | :--- |
| `-m, --mode` | `outline`, `detailed`, `slides` | `detailed` |
| `-c, --compression 1-100` | Target length as % of the original | LLM decides |
| `-l, --output-lang` | Language of the summary; `auto` keeps the source language | `auto` |
| `--preserve-terms / --no-preserve-terms` | Put the original term in parentheses when output language differs | on |
| `-d, --didactic` | Two-phase pedagogical restructuring (teaching blueprint, then reordered output; uses prompt caching) | off |
| `-o, --output` | Output `.md` | `output/...` |

Input can be any file supported by the document processor (Markdown, text, PDF, DOCX, PPTX, ...).

## `qude`

Generate questions and export them.

```sh
versline qude INPUT_PATH... [OPTIONS]    # files and/or directories
```

| Option | Description | Default |
| :--- | :--- | :--- |
| `-o, --output` | Output directory | `output` |
| `-p, --provider` | `openai`, `avalai`, `gemini`, `openrouter`, `custom` | config |
| `-m, --model`, `-k, --api-key`, `-b, --base-url`, `--proxy`, `--extra-body` | Provider settings | |
| `-t, --type` | `mcq` or `open` | `mcq` |
| `-l, --lang` | Language code | `en` |
| `-c, --count` | Questions per chunk/slide | as many as possible |
| `--formats` | `csv`, `anki`, `html`, `all` (comma-separated) | `all` |
| `--style FILE` | Custom CSS for Anki/HTML | |
| `--prompt FILE` | Custom prompt | |
| `--slides-per-batch / --pages-per-batch / --words-per-batch` | Batch sizes for PPTX / PDF,DOCX / Markdown,text | `5` / `5` / `2000` |
| `--answer-length` | For `open`: word count (`200`), `short`/`medium`/`long`, or `mixed` | |
| `-f, --force` / `--no-cache` / `-r, --regenerate` / `--debug` | Ignore cache / disable cache / rebuild outputs from cache only / debug | |
| `--note`, `--note-file` | Extra instructions | |

## `qualcode`

Qualitative coding of an interview/text file.

```sh
versline qualcode INPUT_PATH_OR_FOLDER... [OPTIONS]
```

| Option | Description | Default |
| :--- | :--- | :--- |
| `-m, --method` (repeatable) | `thematic`, `grounded`, `content`, `framework`, `colaizzi` | `thematic` |
| `--format` (repeatable) | `json`, `markdown`, `csv`, `segments-csv`, `detailed-csv` | json, markdown |
| `--code TEXT` (repeatable), `--codebook FILE` | Seed codes / codebook (`.txt .md .csv .json`) | |
| `--central-concepts FILE` | Central concepts file | |
| `--code-mode` | `guided` or `strict` | `guided` |
| `--analysis-language` | `auto`, `fa`, `en` | `auto` |
| `--words-per-batch` | Word budget per batch | `1200` |
| `--citation / --no-citation` | Include evidence quotes | off |
| `--csv-fill-quotes-from-segments / --no-...` | Fill empty CSV quotes from segment text | on |
| `--excel / --no-excel` | Also write `.xlsx` next to each CSV | on |
| `--fail-on-parse-error` | Fail if any batch JSON cannot be parsed | off |
| `-o`, `-f`, `-p/--provider`, `--model`, `--api-key`, `--api-endpoint`, `--proxy`, `--extra-body`, `--note`, `--note-file` | As elsewhere | `-o output` |

## `research`

Staged academic writing, currently the **findings** section (chapter 4) with the `thematic-colaizzi` method profile.

1. `--stage outline` produces the chapter outline.
2. You review/edit the outline.
3. `--stage full` writes the final text. It is **blocked** unless you pass both `--approved-outline-file` and `--approve-outline`.

| Option | Description | Default |
| :--- | :--- | :--- |
| `-i, --input-json FILE` | Study metadata/materials (template below) | |
| `-s, --stage` | `outline` or `full` | `outline` |
| `--section`, `-m, --method` | Section key / method profile | `findings` / `thematic-colaizzi` |
| `-l, --output-lang` | `auto` keeps source language | `auto` |
| `--approved-outline-file`, `--approve-outline` | Required for `full` | |
| `--demographics-file`, `--themes-table-file`, `--central-concepts-file` | Material files (csv/xlsx/md/txt/docx/pdf) | |
| `--coded-segments-file` (repeatable), `--coded-segments-dir` | Analysis exports (codes, MAXQDA, theme matrices) | |
| `--interview-file` (repeatable), `--interviews-dir` | Raw interview transcripts only | |
| `--writing-guide-file` | Required chapter structure/style | |
| `--sample-output-file` | Style exemplar | |
| `--revision-file` | Correction brief for a re-run | |
| `--revision-history-file` | Cumulative revision history JSON | auto sidecar `<outline_stem>.revision-history.json` |
| `-o, --output` | Output `.md` | `output/<stem>_<section>_<stage>.md` |

Plus the common LLM and prompt-note options. Notes: the profile writes descriptive chapter-4 text only (no discussion/conclusion); missing data becomes `[NEEDS DATA: ...]` placeholders; quotes and frequencies must come from supplied materials. All revision briefs accumulate in the history file and are re-applied in later runs. `.docx` inputs work through MarkItDown.

```json
{
  "study": {
    "title": "Thesis title", "domain": "Psychology",
    "section_goal": "Chapter 4 findings", "method": "thematic-colaizzi",
    "research_questions": ["Question 1", "Question 2"]
  },
  "materials": {
    "demographics_table": "optional inline table",
    "themes_table": "optional", "central_concepts": "optional", "coded_segments": "optional",
    "interviews": [{ "name": "interview_01.md", "content": "optional inline text" }]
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

Generate an HTML/CSS/TypeScript slide deck from a Markdown file.

| Option | Description | Default |
| :--- | :--- | :--- |
| `-o, --output` | Output directory | `output` |
| `--prompt-file`, `--font-file`, `--font-family` | Custom prompt / local font (`.ttf .otf .woff .woff2`) / CSS family | `Vazirmatn` (bundled) |
| `--build`, `--single-file`, `--install-deps / --no-install-deps` | Build with Vite (needs Node/npm); one-file output; install npm deps first | off, off, on |
| `--npm-registry URL` | Registry for `--build` | `VERSLINE_SLIDES_NPM_REGISTRY` |
| `--include-all-content` / `--verbatim-text` | Don't omit content / use exact source text only | off |
| `--no-scroll / --allow-scroll` | Fit all content without scrolling | no-scroll |
| `--uniform-size / --no-uniform-size`, `--slide-size` | Equal slide size; `small` 720×480, `medium` 960×640, `large` 1280×800 | on, `medium` |
| `--chunk-size N` | Generate incrementally from chunks of ~N characters (0 = whole file) | `0` |
| `--impress` | Impress.js 3D deck (standalone HTML) | off |
| `--revealjs` | Reveal.js deck | off |

Plus the common LLM and prompt-note options.

## `telegram`

`telegram login`, `telegram logout`, `telegram chats` (filter by type, unread, archived; save as CSV/MD), `telegram contacts` (name, phone, username, id), `telegram members GROUP`, `telegram archive CHANNEL`, `telegram pack ARCHIVE`, `telegram taqrir CHAT` (taqrir of a chat's discussions between two dates), `telegram notes CHAT` (a notes inbox chat to notes: the model groups the messages, you review), `telegram send LIST` (paced bulk send or forward to a CSV/MD list). Fully documented in [Telegram channel archive](telegram.md).

## `organize`

`organize scan SOURCE...`, `stats`, `dupes`, `export`, `status`, `plan`, `apply`, `verify`, `revert-moves`. No AI; everything but `apply` is read-only (`apply` copies, and moves audio/video reversibly). Fully documented in [Organizing a file archive](organize.md).

## Export (Word/PDF)

`export FILES... [--to docx,pdf]` converts any Markdown; every module above (except `slides`) also takes `--export docx,pdf` and `--export-frontmatter/--no-export-frontmatter`. See [Word and PDF export](export.md).

## Not available

`download` exists in the source (`commands/download.py`) but is **not registered** in the CLI. To download a URL, pass it directly to `versline transcribe`.
