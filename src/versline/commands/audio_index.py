"""CLI and shared post-processing for audio indexes."""
from __future__ import annotations

from pathlib import Path
from typing import List, Optional

import typer
from loguru import logger
from rich.progress import Progress

from versline.commands._batch import (
    DONE, MEDIA_EXTENSIONS, SKIPPED, expand_inputs, output_is_complete, resolve_batch_output, run_batch,
)
from versline.commands._common import INTERSPERSED
from versline.config import settings
from versline.core.prompts import resolve_user_note
from versline.services import transcript_cache, tinyasr
from versline.services.audio_index import atomic_write, generate_index, index_path, render
from versline.services.channel_archive.llm import TextLLM
from versline.services.pricing import print_cost_report
from versline.services.timed_input import TIMED_EXTENSIONS, from_data, read_timed
from versline.services.transcription import AudioTranscriber

app = typer.Typer(context_settings=INTERSPERSED)
warnings: List[dict] = []


def align_audio(source, transcriber, *, text=None, skipped=None, timestamp_model=None,
                allow_approximate=False, force=False, progress=logger.info):
    """Reuse native timing for the same audio and text, retrying estimated cache entries when needed."""
    key = transcript_cache.file_key(source)
    local = tinyasr.is_model(tinyasr.audio_model())
    local_timing = local or tinyasr.is_model(timestamp_model or settings.transcription.timestamp_model)
    # TinyASR has its own cache keyed by languages, model files and audio bytes.
    cached = None if force or local_timing else transcript_cache.load(key)
    if cached and (text is None or cached.text == text):
        if (not cached.approximate and cached.timestamp_method != "chunk_based") or allow_approximate:
            progress("Using saved transcript and timestamps")
            return cached
        text, skipped = cached.text, cached.skipped_ranges
    if text is None:
        progress("Transcribing…")
        text = transcriber.process_file(str(source))
        skipped = transcriber.skipped_ranges
    progress("Aligning timestamps…")
    try:
        data = transcriber.timestamp_text(
            str(source), text, timestamp_model=timestamp_model, native_timestamps_only=not allow_approximate,
            force=force, keep_native_segments=True, progress_callback=lambda current, total, message: progress(message),
        )
    except RuntimeError as exc:
        raise RuntimeError(f"Timestamping failed: {exc}. Configure a timestamp model or use --allow-approximate.") from exc
    transcript = from_data(data)
    transcript.source = source.name
    transcript.model = tinyasr.audio_model() if local else settings.llm.label("audio")
    transcript.duration = data.get("native_duration")
    transcript.native_language = data.get("native_language")
    transcript.skipped_ranges = skipped or []
    if not local_timing:
        transcript_cache.save(key, transcript)
    return transcript


def write_index(transcript, target, tracker, *, note=None, prompt_file=None, model=None, force=False,
                allow_approximate=False, progress=logger.info, notices=None):
    model = model or (settings.llm.model if settings.llm.route() == "api" else settings.llm.cli_model())
    if model and (tinyasr.is_model(model) or any(
        key in model.lower().split("/")[-1] for key in AudioTranscriber._STT_MODEL_KEYS
    )):
        raise ValueError("Choose a text model for indexing (--index-model on transcribe, --model on audio-index).")
    if transcript.approximate and allow_approximate and notices is not None:
        notices.append({"kind": "approximate", "output": str(target), "message": "Audio index timestamps are approximate."})
    prompt = prompt_file.read_text(encoding="utf-8-sig").strip() if prompt_file else None
    if prompt_file and not prompt:
        raise ValueError("The index prompt file is empty")
    entries = generate_index(
        TextLLM(tracker, model=model), transcript, note=note, prompt=prompt, allow_approximate=allow_approximate,
        cache=transcript_cache.cache_dir() / "indexes", model_key=f"{settings.llm.provider}/{settings.llm.label(model=model)}",
        force=force, progress=progress,
    )
    atomic_write(target, render(entries, markdown=target.suffix.lower() != ".txt"))
    logger.success(f"Audio index saved to {target} ({len(entries)} topics)")


@app.callback(invoke_without_command=True)
def audio_index(
    ctx: typer.Context,
    file_paths: Optional[List[str]] = typer.Argument(None, help="Media, JSON, SRT, VTT, LRC, timed TXT/Markdown, folders or globs"),
    output: Optional[Path] = typer.Option(None, "--output", "-o", help="Output file, or directory for multiple files"),
    fmt: Optional[str] = typer.Option(None, "--format", help="md (default) or txt"),
    note: Optional[str] = typer.Option(None, "--note", help="Extra guidance for the index"),
    note_file: Optional[Path] = typer.Option(None, "--note-file", exists=True, dir_okay=False),
    prompt_file: Optional[Path] = typer.Option(None, "--prompt-file", exists=True, dir_okay=False, help="Custom index instructions"),
    allow_approximate: bool = typer.Option(False, "--allow-approximate", help="Allow coarse timing with a warning"),
    recursive: bool = typer.Option(False, "--recursive"),
    force: bool = typer.Option(False, "--force", "-f", help="Rebuild the index, reusing the transcript"),
    model: Optional[str] = typer.Option(None, "--model", help="Text model for the index"),
    provider: Optional[str] = typer.Option(None, "--provider"),
    api_key: Optional[str] = typer.Option(None, "--api-key"),
    api_endpoint: Optional[str] = typer.Option(None, "--api-endpoint"),
    proxy: Optional[str] = typer.Option(None, "--proxy"),
    timestamp_model: Optional[str] = typer.Option(None, "--timestamp-model"),
):
    """Create a Persian topic index with verified start times."""
    if not file_paths:
        typer.echo(ctx.get_help())
        return
    warnings.clear()
    if fmt not in (None, "md", "txt"):
        raise typer.BadParameter("--format must be md or txt")
    for field, value in (("provider", provider), ("api_key", api_key), ("api_endpoint", api_endpoint), ("proxy", proxy)):
        if value:
            setattr(settings.llm, field, value)
    note = resolve_user_note(note, str(note_file) if note_file else None)
    sources = [p for p in expand_inputs(file_paths, MEDIA_EXTENSIONS | TIMED_EXTENSIONS, recursive)
               if not p.stem.endswith("_audio_index")]
    # A folder of --timestamped outputs contains paired plain Markdown and timed JSON.
    explicit = {Path(name).expanduser().resolve() for name in file_paths}
    paired = {p.with_suffix(".md").resolve() for p in sources if p.suffix.lower() == ".json"}
    sources = [p for p in sources if p.resolve() in explicit or p.resolve() not in paired]
    if not sources:
        raise typer.BadParameter("No input files found")
    output = resolve_batch_output(output, len(sources))

    def target_for(source):
        default = index_path(source, fmt or "md")
        if not output:
            return default
        if output.is_dir():
            return output / default.name
        if not output.suffix:
            return output.with_suffix("." + (fmt or "md"))
        if output.suffix.lower() not in (".md", ".txt") or (fmt and output.suffix.lower() != "." + fmt):
            raise typer.BadParameter("Use .md or .txt matching --format")
        return output

    targets = [target_for(p).resolve() for p in sources]
    if set(targets).intersection(p.resolve() for p in sources) or len(set(targets)) != len(sources):
        raise typer.BadParameter("Conflicting output names. Choose separate inputs or a different output.")
    transcriber = AudioTranscriber()

    def process_one(source):
        target = target_for(source)
        if not force and output_is_complete(target):
            logger.info(f"Skipping existing index {target} (use --force to redo)")
            return SKIPPED
        with Progress() as progress:
            task = progress.add_task("Reading transcript…", total=None)

            def report(message):
                progress.update(task, description=message)

            if source.suffix.lower() in MEDIA_EXTENSIONS:
                transcript = align_audio(source, transcriber, allow_approximate=allow_approximate,
                                         timestamp_model=timestamp_model, progress=report)
            else:
                transcript = read_timed(source)
            if transcript.skipped_ranges:
                message = f"{source.name}: index excludes missing parts of the transcript"
                logger.warning(message)
                warnings.append({"kind": "skipped_ranges", "ranges": transcript.skipped_ranges, "message": message})
            write_index(transcript, target, transcriber.tracker, model=model, note=note, prompt_file=prompt_file,
                        allow_approximate=allow_approximate, force=force, progress=report, notices=warnings)
        return DONE

    try:
        run_batch(sources, process_one)
    finally:
        print_cost_report(transcriber.tracker, api_key=settings.llm.api_key)
