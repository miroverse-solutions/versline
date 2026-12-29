import json
import typer
from versline.commands._export import export_frontmatter_option, export_option, run_exports
from versline.commands._common import EXTRA_BODY_HELP, INTERSPERSED, apply_extra_body_option
from typing import List, Optional
from pathlib import Path
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from loguru import logger
from versline.commands.audio_index import align_audio, write_index
from versline.services.audio_index import atomic_write, index_path
from versline.services.timed_input import from_data

from versline.services.transcription import AudioTranscriber
from versline.services import tinyasr
from versline.config import settings, parse_extra_body
from versline.services.network import download_file
from versline.services.pricing import print_cost_report
from versline.core.prompts import load_prompt, resolve_user_note
from versline.commands._batch import (
    DONE, MEDIA_EXTENSIONS, SKIPPED, expand_inputs, is_url, output_is_complete, resolve_batch_output, run_batch,
)

app = typer.Typer(help="Transcribe audio/video files.", context_settings=INTERSPERSED)

# Parts of the audio left out of the last run's transcripts (read by the bridge tool after a run).
warnings: List[dict] = []


def skipped_message(media_name: str, output_path: Path, ranges: List[dict]) -> str:
    spans = ", ".join(f"{r['start_label']} to {r['end_label']}" for r in ranges)
    models = []
    for r in ranges:
        models.extend(m for m in r.get("models", []) if m not in models)
    tried = " and ".join(models) or "the model"
    return (
        f"{media_name}: from {spans} was NOT transcribed — blocked by the content policy of {tried}. "
        f"A placeholder marks the gap in {output_path}."
    )


def report_skipped(media_path: Path, output_path: Path, ranges: List[dict]) -> None:
    """Log a clear error naming the missing time ranges and remember them for the bridge."""
    if not ranges:
        return
    message = skipped_message(Path(media_path).name, Path(output_path), ranges)
    logger.error(f"⚠️ {message}")
    warnings.append({
        "kind": "skipped_ranges",
        "input": str(media_path),
        "output": str(output_path),
        "message": message,
        "ranges": [
            {k: r[k] for k in ("start", "end", "start_label", "end_label", "models", "chunks", "reason") if k in r}
            for r in ranges
        ],
    })

@app.callback(invoke_without_command=True)
def transcribe_file(
    ctx: typer.Context,
    file_paths: Optional[List[str]] = typer.Argument(None, help="Audio/video file(s), URL(s), folder(s) or glob(s). Options may follow them."),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output file path (a directory when several inputs are given)"),
    chunk_size: int = typer.Option(900, help="Chunk size in seconds"),
    overlap: int = typer.Option(180, help="Overlap size in seconds"),
    model: Optional[str] = typer.Option(None, help="Transcription model, including tinyasr for offline word timestamps"),
    languages: Optional[str] = typer.Option(None, "--languages", help="TinyASR languages, e.g. fa,ar or fa,en (default: fa)"),
    tinyasr_home: Optional[Path] = typer.Option(None, "--tinyasr-home", help="Local TinyASR build directory"),
    tinyasr_model: Optional[str] = typer.Option(None, "--tinyasr-model", help="TinyASR pack for the first language (.tzf or .tzf.gz)"),
    provider: Optional[str] = typer.Option(None, help="LLM Provider (Google, OpenAI, OpenRouter, AvalAI, OpenAICompatible)"),
    api_key: Optional[str] = typer.Option(None, help="API Key for the provider"),
    api_endpoint: Optional[str] = typer.Option(None, help="Custom API Endpoint"),
    proxy: Optional[str] = typer.Option(None, help="Proxy URL"),
    extra_body: Optional[str] = typer.Option(None, "--extra-body", help=EXTRA_BODY_HELP),
    compress: bool = typer.Option(False, "--compress", help="Re-encode audio to mono low-bitrate mp3 before splitting, so chunks stay small (avoids provider payload-size limits)"),
    compress_kbps: int = typer.Option(32, "--compress-kbps", help="Bitrate in kbps used by --compress"),
    export: Optional[str] = export_option(),
    export_frontmatter: Optional[bool] = export_frontmatter_option(),
    # Advanced options
    prompt_file: Optional[Path] = typer.Option(None, help="Custom system prompt file"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Output in JSON format (using predefined schema)"),
    force: bool = typer.Option(False, "--force", "-f", help="Force re-transcription (ignore cache and existing output)"),
    recursive: bool = typer.Option(False, "--recursive", help="Also search sub-folders of folder inputs"),
    note: Optional[str] = typer.Option(None, "--note", help="Additional instruction to append to the prompt"),
    note_file: Optional[Path] = typer.Option(None, "--note-file", help="Path to a .md or .txt file with an additional instruction"),
    audio_index: bool = typer.Option(False, "--audio-index", help="Also save a Persian timed topic index"),
    index_note: Optional[str] = typer.Option(None, "--index-note", help="Guidance for indexing only"),
    index_prompt_file: Optional[Path] = typer.Option(None, "--index-prompt-file", exists=True, dir_okay=False),
    index_model: Optional[str] = typer.Option(None, "--index-model", help="Text model for the index"),
    allow_approximate: bool = typer.Option(False, "--allow-approximate", help="Allow coarse timestamps for the index"),
    # Timestamp options
    timestamped: bool = typer.Option(False, "--timestamped", help="Produce timestamp-aligned segments along with the full text"),
    timestamp_model: Optional[str] = typer.Option(None, "--timestamp-model", help="Model to use for timestamp annotation (e.g. gpt-4o-transcribe)"),
    chunk_minutes: Optional[int] = typer.Option(None, "--chunk-minutes", help="Minutes per chunk for the primary transcription phase"),
    native_timestamps_only: bool = typer.Option(False, "--native-timestamps-only", help="Only use native STT API for timestamps; fail instead of falling back to chunk-based"),
    reuse_transcript: bool = typer.Option(False, "--reuse-transcript", help="Skip the main transcription and reuse the cached transcript (work_dir/<name>/progress.json); only redo timestamping. --force then only resets timestamp caches"),
    skip_blocked: bool = typer.Option(False, "--skip-blocked", help="Skip chunks the provider blocks for content-policy reasons (leaves a placeholder in the output) instead of aborting"),
    # STT options (default to the LLM settings when omitted)
    timestamp_provider: Optional[str] = typer.Option(None, "--timestamp-provider", help="STT provider (OpenAI, AvalAI, OpenRouter, OpenAICompatible). Defaults to LLM settings"),
    timestamp_api_key: Optional[str] = typer.Option(None, "--timestamp-api-key", help="API key for the STT endpoint. Defaults to the LLM API key"),
    timestamp_api_endpoint: Optional[str] = typer.Option(None, "--timestamp-api-endpoint", help="STT base URL (without /audio/transcriptions). Defaults to provider/LLM endpoint"),
    timestamp_proxy: Optional[str] = typer.Option(None, "--timestamp-proxy", help="Proxy URL for STT requests. Defaults to the LLM proxy"),
    timestamp_language: Optional[str] = typer.Option(None, "--timestamp-language", help="Language code for STT (e.g. fa, en). Default: fa"),
    timestamp_timeout: Optional[int] = typer.Option(None, "--timestamp-timeout", help="HTTP timeout in seconds for timestamp (STT) requests"),
    # Fallback for chunks the main model blocks (content policy)
    fallback_model: Optional[str] = typer.Option(None, "--fallback-model", help="Model that gets only the chunks the main model blocks (content policy); if it blocks too, the chunk is skipped and reported"),
    fallback_provider: Optional[str] = typer.Option(None, "--fallback-provider", help="Provider of the fallback model. Defaults to the LLM provider"),
    fallback_api_key: Optional[str] = typer.Option(None, "--fallback-api-key", help="API key for the fallback model (needed when its provider differs)"),
    fallback_api_endpoint: Optional[str] = typer.Option(None, "--fallback-api-endpoint", help="API endpoint for the fallback model"),
    fallback_proxy: Optional[str] = typer.Option(None, "--fallback-proxy", help="Proxy for the fallback model. Defaults to the LLM proxy"),
    fallback_extra_body: Optional[str] = typer.Option(None, "--fallback-extra-body", help="Extra JSON for the fallback model's request body (instead of the LLM one)"),
    fallback_own_settings: bool = typer.Option(False, "--fallback-own-settings", help="Do not pass the LLM extra body to the fallback model even with the same provider"),
):
    """
    Transcribe one or more files, URLs or folders. Finished files are skipped; interrupted ones resume.
    """
    if ctx.invoked_subcommand is not None:
        return

    if not file_paths:
        typer.echo(ctx.get_help())
        raise typer.Exit()
        
    if audio_index and native_timestamps_only and allow_approximate:
        raise typer.BadParameter("--native-timestamps-only conflicts with --allow-approximate")
    local = tinyasr.is_model(model or tinyasr.audio_model())
    local_timing = local or tinyasr.is_model(timestamp_model or settings.transcription.timestamp_model)
    if (languages or tinyasr_home or tinyasr_model) and not local_timing:
        raise typer.BadParameter("TinyASR options require --model tinyasr or --timestamp-model tinyasr")
    if local and timestamp_model and not tinyasr.is_model(timestamp_model):
        raise typer.BadParameter("TinyASR already supplies native timestamps. Remove --timestamp-model.")
    if not local_timing and getattr(ctx, "parent", None) is not None:
        # Defer the CLI update check until we know whether this is an offline run.
        from versline.commands.setup import maybe_notify_update
        maybe_notify_update()
    if local_timing:
        timestamped = True
        if tinyasr_home:
            settings.transcription.tinyasr_home = tinyasr_home
        if tinyasr_model:
            settings.transcription.tinyasr_model = tinyasr_model
        if languages or timestamp_language:
            settings.transcription.tinyasr_languages = languages or timestamp_language
    if model:
        settings.llm.select_model(model, "audio")
    transcription_model = tinyasr.audio_model() if local else settings.llm.label("audio")
    if provider:
        settings.llm.provider = provider
    if api_key:
        settings.llm.api_key = api_key
    if api_endpoint:
        settings.llm.api_endpoint = api_endpoint
    if proxy:
        settings.llm.proxy = proxy
    if extra_body:
        apply_extra_body_option(extra_body)
    if timestamp_provider:
        settings.transcription.timestamp_provider = timestamp_provider
    if timestamp_api_key:
        settings.transcription.timestamp_api_key = timestamp_api_key
    if timestamp_api_endpoint:
        settings.transcription.timestamp_api_endpoint = timestamp_api_endpoint
    if timestamp_proxy:
        settings.transcription.timestamp_proxy = timestamp_proxy
    if timestamp_language:
        settings.transcription.timestamp_language = timestamp_language
    if timestamp_timeout:
        settings.transcription.timestamp_timeout_seconds = timestamp_timeout
    if fallback_model:
        settings.transcription.fallback_model = fallback_model
    if fallback_provider:
        settings.transcription.fallback_provider = fallback_provider
    if fallback_api_key:
        settings.transcription.fallback_api_key = fallback_api_key
    if fallback_api_endpoint:
        settings.transcription.fallback_api_endpoint = fallback_api_endpoint
    if fallback_proxy:
        settings.transcription.fallback_proxy = fallback_proxy
    if fallback_extra_body:
        try:
            settings.transcription.fallback_extra_body = parse_extra_body(fallback_extra_body)
        except ValueError as e:
            raise typer.BadParameter(str(e).replace("--extra-body", "--fallback-extra-body"), param_hint="--fallback-extra-body")
    if fallback_own_settings:
        settings.transcription.fallback_own_settings = True
        
    inputs = expand_inputs(file_paths, MEDIA_EXTENSIONS, recursive=recursive, allow_urls=True)
    if not inputs:
        logger.error("No input files found.")
        raise typer.Exit(code=1)
    output = resolve_batch_output(output, len(inputs))
    output_is_dir = len(inputs) > 1

    user_note = resolve_user_note(note=note, note_file=str(note_file) if note_file else None)
    transcriber = AudioTranscriber(user_note=user_note)
    transcriber.json_output = json_output and not local_timing and not (audio_index and timestamped)
    if local and (prompt_file or user_note):
        logger.warning("TinyASR does not use LLM prompts or notes.")
    elif prompt_file:
        if prompt_file.exists():
            transcriber.transcription_prompt = prompt_file.read_text(encoding="utf-8")
            logger.info("Loaded custom prompt from file.")
        else:
            logger.warning(f"Prompt file not found: {prompt_file}. Using default.")
    elif json_output and not local_timing and not (audio_index and timestamped):
        try:
            transcriber.transcription_prompt = load_prompt("transcription_json_prompt.md")
            logger.info("Loaded JSON transcription prompt.")
        except Exception as e:
            logger.error(f"Failed to load JSON prompt: {e}")
            raise typer.Exit(code=1)

    def output_path_for(media_path: Path, as_json: bool) -> Path:
        if output and not output_is_dir:
            if local_timing:
                if output.is_dir():
                    return output / Path(media_path).with_suffix(".json").name
                return output.with_suffix(".json")
            if audio_index and timestamped and output.suffix.lower() == ".md":
                return output.with_suffix(".json")
            return output
        name = Path(media_path).with_suffix(".json" if as_json else ".md").name
        return (output if output else Path(settings.output_directory)) / name

    produced: List[Path] = []
    warnings.clear()

    def create_index(source, expected, content, skipped, progress):
        # Structured --json can contain chunk-local clocks. Only --timestamped is
        # already aligned. Otherwise take just the text and timestamp it independently.
        if timestamped and isinstance(content, dict):
            timed = from_data(content)
        else:
            text = content["text"] if isinstance(content, dict) else content
            timed = align_audio(source, transcriber, text=text, skipped=skipped, timestamp_model=timestamp_model,
                                allow_approximate=allow_approximate, force=force, progress=progress)
            if timestamped:
                data = {"text": timed.text, "segments": timed.segments, "segments_count": len(timed.segments),
                        "words": timed.words, "timestamp_method": timed.timestamp_method,
                        "native_duration": timed.duration, "native_language": timed.native_language,
                        "skipped_ranges": timed.skipped_ranges}
                atomic_write(expected, json.dumps(data, ensure_ascii=False, indent=2))
                logger.success(f"Timed transcription saved to: {expected}")
        target = index_path(expected)
        write_index(timed, target, transcriber.tracker, model=index_model, note=index_note,
                    prompt_file=index_prompt_file, allow_approximate=allow_approximate, force=force,
                    progress=progress, notices=warnings)
        produced.append(target)

    def process_one(item):
        if is_url(str(item)):
            logger.info(f"Detected URL. Downloading content from {item}...")
            download_dir = settings.temp_directory / "downloads"
            try:
                with Progress(
                    SpinnerColumn(),
                    TextColumn("[progress.description]{task.description}"),
                    transient=True
                ) as progress:
                    task = progress.add_task(description="Downloading file...", total=None)
                    resolved_path = download_file(str(item), download_dir)
                    progress.update(task, description="Download complete!")
            except Exception as e:
                logger.error(f"Failed to download file: {e}")
                raise typer.Exit(code=1)
        else:
            resolved_path = Path(item)

        expected = output_path_for(resolved_path, json_output or timestamped)
        if local_timing and not force and output_is_complete(expected):
            saved = json.loads(expected.read_text(encoding="utf-8-sig"))
            if (not isinstance(saved, dict) or saved.get("timestamp_method") != tinyasr.METHOD
                    or saved.get("languages") != tinyasr.languages() or not saved.get("words")
                    or saved.get("transcription_model") != transcription_model
                    or saved.get("tinyasr_model") != settings.transcription.tinyasr_model
                    or saved.get("tinyasr_beam") != settings.transcription.tinyasr_beam):
                raise ValueError(f"Existing output does not match TinyASR settings. Choose -o or --force: {expected}")
            text_path = expected.with_suffix(".md")
            if not output_is_complete(text_path):
                atomic_write(text_path, saved["text"])
            produced.append(text_path)
        if not force and output_is_complete(expected):
            if expected.suffix == ".md":
                produced.append(expected)
            if audio_index and not output_is_complete(index_path(expected)):
                logger.info(f"Indexing saved transcript: {expected}")
                content = expected.read_text(encoding="utf-8-sig")
                if timestamped or json_output:
                    content = json.loads(content)
                create_index(resolved_path, expected, content, None, logger.info)
                return DONE
            logger.info(f"Skipping {item}: requested output already exists (use --force to redo)")
            return SKIPPED

        if audio_index and timestamped and not local_timing and not force and output_is_complete(expected.with_suffix(".md")):
            # Timestamping may have failed after the primary pass finished.
            text_path = expected.with_suffix(".md")
            produced.append(text_path)
            create_index(resolved_path, expected, text_path.read_text(encoding="utf-8-sig"), None, logger.info)
            return DONE

        logger.info(f"Starting transcription for: {resolved_path}")

        try:
            full_text = ""
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                redirect_stdout=True,
                redirect_stderr=True,
            ) as progress:
                main_task = progress.add_task("[green]Transcribing...", total=100)

                def progress_handler(current, total, message):
                    progress.update(main_task, completed=current, total=total, description=message)

                full_text = transcriber.process_file(
                    str(resolved_path),
                    chunk_length=chunk_size,
                    overlap=overlap,
                    progress_callback=progress_handler,
                    force=force,
                    timestamped=timestamped and (not audio_index or local_timing),
                    timestamp_model=timestamp_model,
                    keep_native_segments=audio_index and local_timing,
                    chunk_minutes=chunk_minutes,
                    native_timestamps_only=native_timestamps_only,
                    reuse_transcript=reuse_transcript,
                    skip_blocked=skip_blocked,
                    compress_kbps=compress_kbps if compress else None,
                )

            if local_timing:
                if not isinstance(full_text, dict) or not full_text.get("words"):
                    raise RuntimeError("TinyASR returned no word timestamps")
                if transcriber.skipped_ranges:
                    full_text["skipped_ranges"] = transcriber.skipped_ranges
                text_path = expected.with_suffix(".md")
                full_text["transcription_model"] = transcription_model
                full_text["tinyasr_model"] = settings.transcription.tinyasr_model
                full_text["tinyasr_beam"] = settings.transcription.tinyasr_beam
                if not force and output_is_complete(text_path):
                    if text_path.read_text(encoding="utf-8-sig").strip() != full_text["text"].strip():
                        raise ValueError(f"Refusing to overwrite {text_path}. Choose -o or --force.")
                else:
                    atomic_write(text_path, full_text["text"])
                atomic_write(expected, json.dumps(full_text, ensure_ascii=False, indent=2))
                produced.append(text_path)
                logger.success(f"Transcription and word timestamps saved to {text_path} and {expected}")
                report_skipped(resolved_path, expected, transcriber.skipped_ranges)
                if audio_index:
                    create_index(resolved_path, expected, full_text, transcriber.skipped_ranges, logger.info)
                return DONE

            if audio_index:
                output_path = expected.with_suffix(".md") if timestamped else expected
                atomic_write(output_path, full_text)
                logger.success(f"Transcription saved to: {output_path}")
                if output_path.suffix == ".md":
                    produced.append(output_path)
                report_skipped(resolved_path, output_path, transcriber.skipped_ranges)
                if json_output and not timestamped:
                    full_text = json.loads(full_text)["text"]
                with Progress() as progress:
                    task = progress.add_task("Preparing audio index…", total=None)
                    create_index(resolved_path, expected, full_text, transcriber.skipped_ranges,
                                 lambda msg: progress.update(task, description=msg))
                return DONE

            output_path = output_path_for(
                resolved_path, json_output or (timestamped and isinstance(full_text, dict))
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)

            content = json.dumps(full_text, ensure_ascii=False, indent=2) if isinstance(full_text, dict) else full_text
            with open(output_path, "w", encoding="utf-8") as f:
                f.write(content)

            logger.success(f"Transcription saved to: {output_path}")
            if Path(output_path).suffix == ".md":
                produced.append(Path(output_path))

            if isinstance(full_text, dict) and full_text.get("text"):
                text_path = Path(output_path).with_suffix(".md")
                if text_path == Path(output_path):
                    text_path = Path(output_path).with_name(f"{Path(output_path).stem}_full.md")
                text_path.write_text(full_text["text"], encoding="utf-8")
                logger.success(f"Full transcription text saved to: {text_path}")
                produced.append(text_path)

            report_skipped(resolved_path, output_path, transcriber.skipped_ranges)
        except Exception as e:
            stage = "Audio index" if audio_index and output_is_complete(expected) else "Transcription"
            logger.error(f"{stage} failed for {resolved_path}: {e}")
            raise typer.Exit(code=1)
        return DONE

    try:
        run_batch(inputs, process_one)
    finally:
        if not local or audio_index:
            print_cost_report(transcriber.tracker, api_key=settings.llm.api_key)
        if local_timing:
            for path in produced:
                if path.suffix == ".md" and path.with_suffix(".json").is_file():
                    typer.echo(f"{path}\n{path.with_suffix('.json')}")
        missing = [w for w in warnings if w["kind"] == "skipped_ranges"]
        if len(missing) > 1 or (missing and len(inputs) > 1):
            logger.error("⚠️ Some parts of the audio were not transcribed:")
            for w in missing:
                logger.error(f"   • {w['message']}")

    run_exports(produced, export, export_frontmatter, {
        "type": "transcript", "model": transcription_model,
        "provider": "local" if local else (
            settings.llm.provider if settings.llm.route("audio") == "api" else settings.llm.route("audio")
        ),
    }, force=force)


if __name__ == "__main__":
    app()
