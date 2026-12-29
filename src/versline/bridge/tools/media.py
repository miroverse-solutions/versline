"""Transcription tools."""
from pathlib import Path
from typing import List, Literal, Optional

from versline.bridge.adapter import run_command
from versline.bridge.registry import F, Params, tool, tr
from versline.bridge.tools._common import MEDIA, as_paths, force_field, note_field, parent_dirs
from versline.services.timed_input import TIMED_EXTENSIONS


class TranscribeParams(Params):
    inputs: List[str] = F(..., en="Audio/video files or links", fa="فایل‌ها یا لینک‌های صوت/ویدیو",
                          widget="files", accept=MEDIA, min_length=1,
                          help_en="Local files, folders or http(s) links.", help_fa="فایل، پوشه یا لینک http(s).")
    output: Optional[str] = F(None, en="Output", fa="خروجی", widget="output-file", output="{dir}/{stem}.md",
                              help_en="A .md file for one input, a folder for several.",
                              help_fa="برای یک ورودی فایل ‎.md‎ و برای چند ورودی یک پوشه.")
    model: Optional[str] = F(None, en="Transcription model (tinyasr for offline)", fa="مدل پیاده‌سازی (tinyasr برای آفلاین)", advanced=True)
    timestamp_model: Optional[str] = F(None, en="Timestamp model", fa="مدل زمان‌گذاری", advanced=True)
    languages: Optional[str] = F(None, en="TinyASR languages (fa,ar,en)", fa="زبان‌های TinyASR (fa,ar,en)", advanced=True)
    timestamped: bool = F(False, en="With timestamps", fa="همراه با زمان‌بندی",
                          help_en="Also produce time-aligned segments (JSON + .md).",
                          help_fa="بخش‌های زمان‌دار هم ساخته شود (JSON و ‎.md‎).")
    audio_index: bool = F(False, en="Also create a timed topic index", fa="تولید فهرست صوتی در فایل جداگانه")
    index_note: Optional[str] = F(None, en="Index guidance", fa="راهنمای فهرست‌نگاری", widget="textarea", advanced=True)
    index_model: Optional[str] = F(None, en="Index text model", fa="مدل متنی فهرست", advanced=True)
    index_prompt_file: Optional[str] = F(None, en="Index prompt", fa="فایل پرامپت فهرست", widget="file", advanced=True)
    allow_approximate: bool = F(False, en="Allow approximate index times", fa="پذیرش زمان تقریبی فهرست", advanced=True)
    json_output: bool = F(False, en="Structured JSON", fa="خروجی JSON ساختاریافته", advanced=True)
    chunk_size: int = F(900, en="Chunk length (s)", fa="طول هر تکه (ثانیه)", ge=60, advanced=True)
    overlap: int = F(180, en="Chunk overlap (s)", fa="هم‌پوشانی تکه‌ها (ثانیه)", ge=0, advanced=True)
    compress: bool = F(False, en="Compress audio first", fa="فشرده‌سازی صوت پیش از ارسال",
                       help_en="Avoids provider payload limits for long files.",
                       help_fa="برای فایل‌های طولانی از محدودیت حجم سرویس جلوگیری می‌کند.", advanced=True)
    skip_blocked: bool = F(False, en="Skip blocked chunks", fa="رد شدن از تکه‌های مسدودشده", advanced=True,
                           help_en="Without a fallback model: skip chunks the provider blocks instead of stopping.",
                           help_fa="بدون مدل جایگزین: به‌جای توقف، از تکه‌هایی که سرویس مسدود می‌کند رد شود.")
    fallback_model: Optional[str] = F(None, en="Fallback model", fa="مدل جایگزین", advanced=True,
                                      help_en="Gets only the chunks the main model blocks (content policy). "
                                              "Empty = the one in Versline's settings.",
                                      help_fa="فقط تکه‌هایی که مدل اصلی به‌خاطر سیاست محتوا رد می‌کند به این مدل داده می‌شود. "
                                              "خالی = همان که در تنظیمات ورس‌لاین است.")
    recursive: bool = F(False, en="Include sub-folders", fa="شامل زیرپوشه‌ها", advanced=True)
    note: Optional[str] = note_field()
    force: bool = force_field()


@tool("transcribe", category="media", params=TranscribeParams,
      title=tr("Transcribe audio/video", "پیاده‌سازی صوت/ویدیو"),
      description=tr("Convert speech in audio or video files (or links) to text.",
                     "گفتار فایل‌ها یا لینک‌های صوتی و ویدیویی را به متن تبدیل می‌کند."),
      tags=["audio", "video"])
def transcribe(p: TranscribeParams, ctx):
    output = Path(p.output).expanduser() if p.output else None
    from versline.config import settings

    watch = [output] if output else [Path(settings.output_directory)]
    from versline.services.tinyasr import audio_model, is_model

    local = is_model(p.model or audio_model()) or is_model(p.timestamp_model or settings.transcription.timestamp_model)
    if output and not output.is_dir() and len(p.inputs) == 1:
        if p.audio_index:
            watch.append(output.with_name(output.stem + "_audio_index.md"))
        if local or (p.timestamped and p.audio_index):
            watch.extend([output.with_suffix(".json"), output.with_suffix(".md")])
    produced = run_command(
        ctx, "versline.commands.transcribe", "transcribe_file", outputs=watch,
        file_paths=p.inputs, output=output, timestamped=p.timestamped, json_output=p.json_output,
        model=p.model or None, timestamp_model=p.timestamp_model or None, languages=p.languages or None,
        audio_index=p.audio_index, index_note=p.index_note, index_model=p.index_model,
        index_prompt_file=p.index_prompt_file or None, allow_approximate=p.allow_approximate,
        chunk_size=p.chunk_size, overlap=p.overlap, compress=p.compress, skip_blocked=p.skip_blocked,
        recursive=p.recursive, note=p.note, force=p.force, fallback_model=p.fallback_model or None,
    )
    from versline.commands.transcribe import warnings

    return {"outputs": [str(x) for x in produced], "warnings": [dict(w) for w in warnings]}


class AudioIndexParams(Params):
    inputs: List[str] = F(..., en="Audio/video or timed transcripts", fa="صوت، ویدیو یا متن زمان‌دار",
                          widget="files", accept=MEDIA + sorted(TIMED_EXTENSIONS), min_length=1)
    output: Optional[str] = F(None, en="Output", fa="خروجی", widget="output-file",
                              output="{dir}/{stem}_audio_index.{format}")
    format: Literal["md", "txt"] = F("md", en="Format", fa="قالب خروجی")
    note: Optional[str] = note_field()
    model: Optional[str] = F(None, en="Index text model", fa="مدل متنی فهرست", advanced=True)
    prompt_file: Optional[str] = F(None, en="Index prompt", fa="فایل پرامپت فهرست", widget="file", advanced=True)
    allow_approximate: bool = F(False, en="Allow approximate times", fa="پذیرش زمان تقریبی", advanced=True)
    recursive: bool = F(False, en="Include subfolders", fa="شامل زیرپوشه‌ها", advanced=True)
    force: bool = F(False, en="Rebuild index", fa="ساخت دوبارهٔ فهرست", advanced=True)


@tool("audio.index", category="media", params=AudioIndexParams,
      title=tr("Audio topic index", "فهرست صوتی"),
      description=tr("Create a Persian topic index from audio, video or timed text.",
                     "ساخت فهرست موضوعی زمان‌دار از صوت، ویدیو یا متن زمان‌دار."), tags=["audio", "video"])
def audio_index(p: AudioIndexParams, ctx):
    from versline.commands.audio_index import warnings

    output = Path(p.output).expanduser() if p.output else None
    watch = [output] if output else parent_dirs(as_paths(p.inputs))
    produced = run_command(ctx, "versline.commands.audio_index", "audio_index", outputs=watch,
                           file_paths=p.inputs, output=output, fmt=p.format, model=p.model, note=p.note,
                           prompt_file=p.prompt_file or None, allow_approximate=p.allow_approximate,
                           recursive=p.recursive, force=p.force)
    return {"outputs": [str(x) for x in produced], "warnings": list(warnings)}
