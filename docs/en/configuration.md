# Configuration

[Index](index.md) · **English** · [فارسی](../fa/configuration.md)

## Where settings live

Run `versline init` to select a CLI harness or API. For API access, it asks for the provider (Google, OpenAI, OpenRouter, AvalAI, OpenAICompatible), API key (hidden), model, endpoint (OpenAICompatible only) and an optional proxy, and saves them as `VERSLINE_LLM_*` variables in a per-user file `config.env` (permissions 600).

| Item | Location |
| :--- | :--- |
| Per-user config folder | `$VERSLINE_CONFIG_DIR`, else `%APPDATA%\versline` (Windows), else `$XDG_CONFIG_HOME/versline` or `~/.config/versline` |
| Settings file | `<config folder>/config.env` |
| Update-check cache | `<config folder>/last_update_check.json` |
| Telegram session | `<config folder>/telegram.session` |

Default models chosen by `init`: Google `gemini-2.0-flash`, OpenAI `gpt-4o-mini`, OpenRouter `~google/gemini-flash-latest`, AvalAI `gemini-2.0-flash`.

```sh
versline config          # show saved settings (keys/tokens/secrets masked)
versline config --path   # print the config.env path only
```

## Precedence (highest first)

1. Command-line options (`--api-key`, `--model`, `--proxy`, ...)
2. `versline --env-file /path/.env <command>` (global option; also accepted after the command and its inputs)
3. Real process environment variables (`VERSLINE_*`)
4. File named by `VERSLINE_ENV_FILE`
5. `.env` in the current directory
6. Per-user `config.env`

In library mode use `reload_settings("/path/.env")` for a guaranteed override from a specific file.

## Global CLI options

Written before the command name (`versline [OPTIONS] COMMAND ...`) or after its inputs (`versline COMMAND FILE ... [OPTIONS]`); `-v`, `--env-file` and `--extra-body` work in both positions.

| Option | Description |
| :--- | :--- |
| `--version` | Print the version and exit |
| `-v`, `--verbose` | Debug logging (default level is INFO) |
| `--env-file PATH` | Load this env file before running (must exist) |
| `--extra-body JSON` | JSON object merged into every OpenAI-compatible request body, e.g. `'{"reasoning": {"max_tokens": 1500}}'`. Not applied to native Gemini. |
| `--install-completion`, `--show-completion` | Shell completion |

## Environment variables

### LLM

| Variable | Default | Description |
| :--- | :--- | :--- |
| `VERSLINE_LLM_PROVIDER` | `Google` | `Google`, `OpenAI`, `OpenRouter`, `AvalAI`, `OpenAICompatible` |
| `VERSLINE_LLM_API_KEY` | | API key |
| `VERSLINE_LLM_MODEL` | `gemini-2.0-flash` | Model id |
| `VERSLINE_LLM_API_ENDPOINT` | | Custom base URL (required for `OpenAICompatible`; AvalAI defaults to `https://api.avalai.ir/v1`, OpenRouter to `https://openrouter.ai/api/v1`) |
| `VERSLINE_LLM_PROXY` | | `socks5://host:port` or `http://host:port` |
| `VERSLINE_LLM_AVALAI_PROVIDER` | | Upstream hint for AvalAI routing (`google`, `openai`, `anthropic`) |
| `VERSLINE_LLM_EXTRA_BODY` | | JSON merged into OpenAI-compatible request bodies |
| `VERSLINE_MAX_RETRIES` | `3` | Tries per LLM/transcription request (1–10) before a chunk fails; read from the process environment only (the Obsidian plugin sets it) |

### Transcription timestamps

Used by `transcribe --timestamped`. Empty connection values fall back to the matching `VERSLINE_LLM_*` setting.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_MODEL` | `gpt-4o-mini-transcribe` (`elevenlabs/scribe-v2` when STT goes to OpenRouter) | STT model |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_CHUNK_MINUTES` | `3` | Chunk length for the chunk-based fallback |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_PROVIDER` | | `OpenAI`, `AvalAI`, `OpenRouter`, `OpenAICompatible` |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_API_KEY` | | STT API key |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_API_ENDPOINT` | | Base URL without `/audio/transcriptions` |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_PROXY` | | STT proxy |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_LANGUAGE` | `fa` | Language code (empty = auto-detect) |
| `VERSLINE_TRANSCRIPTION_TIMESTAMP_TIMEOUT_SECONDS` | `120` | HTTP timeout (legacy alias `VERSLINE_TRANSCRIPTION_STT_TIMEOUT_SECONDS`) |

### Transcription fallback model

Gets only the chunks the main model blocks for content-policy reasons; see [Blocked chunks](commands.md#blocked-chunks). Off while `VERSLINE_TRANSCRIPTION_FALLBACK_MODEL` is empty.

| Variable | Default | Description |
| :--- | :--- | :--- |
| `VERSLINE_TRANSCRIPTION_FALLBACK_MODEL` | | Fallback model, e.g. `openai/gpt-4o-audio-preview` |
| `VERSLINE_TRANSCRIPTION_FALLBACK_PROVIDER` | LLM provider | `Google`, `OpenAI`, `OpenRouter`, `AvalAI`, `OpenAICompatible` |
| `VERSLINE_TRANSCRIPTION_FALLBACK_API_KEY` | LLM key, same provider only | API key for the fallback provider |
| `VERSLINE_TRANSCRIPTION_FALLBACK_API_ENDPOINT` | LLM endpoint, same provider only | Custom endpoint |
| `VERSLINE_TRANSCRIPTION_FALLBACK_PROXY` | LLM proxy | Proxy |
| `VERSLINE_TRANSCRIPTION_FALLBACK_OWN_SETTINGS` | `false` | `true`: even on the same provider the fallback model does not inherit the LLM extra body (key, endpoint and proxy are still inherited when empty) |
| `VERSLINE_TRANSCRIPTION_FALLBACK_EXTRA_BODY` | LLM extra body, same provider only | JSON object sent only with the fallback model's requests; empty with own settings means no extra body |

### Media

| Variable | Description |
| :--- | :--- |
| `VERSLINE_FFMPEG_FFMPEG_PATH`, `VERSLINE_FFMPEG_FFPROBE_PATH` | Explicit binaries. Otherwise ffmpeg is taken from `PATH`, then from the bundled/`static-ffmpeg` copy. |

### General

| Variable | Default | Description |
| :--- | :--- | :--- |
| `VERSLINE_OUTPUT_DIRECTORY` | `output` | Default output folder |
| `VERSLINE_TEMP_DIRECTORY` | `temp` | Downloads and temporary media |
| `VERSLINE_SLIDES_NPM_REGISTRY` | | npm registry used by `slides --build` |
| `VERSLINE_ENV_FILE` | | Fallback env file |
| `VERSLINE_CONFIG_DIR` | | Override the per-user config folder |

### Telegram

| Variable | Description |
| :--- | :--- |
| `VERSLINE_TELEGRAM_API_ID`, `VERSLINE_TELEGRAM_API_HASH` | From <https://my.telegram.org> (only for logged-in mode) |
| `VERSLINE_TELEGRAM_PROXY` | Telegram proxy (falls back to `VERSLINE_LLM_PROXY`) |
| `VERSLINE_TELEGRAM_SESSION_PATH` | Custom session file path |

### Resource limits (library only)

`VERSLINE_RESOURCE_MAX_RAM_MB`, `VERSLINE_RESOURCE_MAX_CPU_CORES`, `VERSLINE_RESOURCE_MAX_GPU_VRAM_FRACTION` (default `0` = unlimited), `VERSLINE_RESOURCE_RAM_SOFT_TRIGGER_PCT` (50-100, default 85) and `VERSLINE_RESOURCE_RUN_WATCHDOG_WITH_CGROUP`.

> The CLI does **not** apply these limits automatically. They take effect only when your code calls `versline.core.resources.apply_resource_limits(...)`:
> RAM via cgroup v2 `memory.max` (Linux, with an RSS watchdog fallback), CPU via `os.sched_setaffinity` (Linux/POSIX), GPU via `torch.cuda.set_per_process_memory_fraction`.

## Example `.env`

See [`.env.example`](../../.env.example) in the repository for a fully commented template.

```dotenv
VERSLINE_LLM_PROVIDER=OpenRouter
VERSLINE_LLM_API_KEY=sk-or-...
VERSLINE_LLM_MODEL=~google/gemini-flash-latest
VERSLINE_LLM_PROXY=socks5://127.0.0.1:10808
```

## AvalAI notes

- Gemini model ids (e.g. `gemini-3-flash-preview`) automatically send provider hint `google`, unless you set `VERSLINE_LLM_AVALAI_PROVIDER`.
- Exact request cost is looked up via `/user/v1/transactions/lookup` using the `x-request-id`; the `avalapis.ir` domain is mirrored.
- In restricted networks a proxy may be required for AvalAI and for the cost lookup.

<a id="harnesses"></a>
## CLI harnesses

Install a recent native CLI on PATH, sign in through that CLI, and run `versline harness doctor`. This checks versions, required options and login status where supported. It sends no model prompts. Use `versline init` to save defaults. Existing API configurations continue to work.

| Value | Executable | Possible inputs |
| --- | --- | --- |
| `codex` | `codex exec` | Text and images |
| `claude` | `claude -p` | Text and images. Check `claude --restricted auth status` |
| `antigravity` | `agy -p` | Text, images and audio if supported by the CLI version, account and model |
| `opencode` | `opencode run` | Text and images with OpenCode V2. Use `--model provider/model` |
| `api` | Existing Versline providers | Depends on provider and model |

```sh
versline summarize paper.pdf --harness codex
versline translate notes.md --lang English --harness claude --model sonnet
versline telegram archive @channel --summary --harness codex --audio-harness antigravity
versline transcribe speech.mp3 --audio-harness api
```

- Each route can be set for a run or saved as `VERSLINE_LLM_HARNESS`, `VERSLINE_LLM_AUDIO_HARNESS`, `VERSLINE_LLM_IMAGE_HARNESS`. A media-specific route overrides the primary, even if saved. Clear it to inherit. Default primary is `api`.
- Use `--model` for the selected text model or, on `transcribe`, the audio model. Use `--index-model` for a separate text model on that command. Saved CLI model keys end in `_HARNESS_MODEL` (see `.env.example`). A blank model uses the CLI default, with no API model passed. A different media harness uses its own default.
- Native timestamps require an explicit STT provider when using a CLI for audio. With no such provider `--timestamped` estimates times from text position and flags them as approximate. Index generation requires native timing, a timed input or `--allow-approximate`. The CLI never silently switches to the Versline API after an error.
- `VERSLINE_LLM_HARNESS_TIMEOUT` defaults to 600 seconds per call. `VERSLINE_LLM_HARNESS_CONCURRENCY` defaults to one call per agent per process. Standard translation and summarization send the full extracted document up to `VERSLINE_LLM_HARNESS_MAX_CHARS` (32000 by default), then split at section or paragraph boundaries when possible. Use `--force` to replace an already completed output.
- Each job runs in a temporary folder with its instructions, input and result. Versline restricts tools through CLI-specific permissions, checks the result and removes the temporary folder. Use trusted installations and accounts. The CLI may send content to its provider and retain history outside this folder. Versline does not copy session tokens or forward API key variables. CLI account settings, including paid overage and provider connections, determine actual billing. Unknown costs are reported separately from API charges.
