"""Local file transcription with native word times, optionally switching languages between phrases."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryFile

from versline.config import settings
from versline.services import media, transcript_cache
from versline.services._tinyasr_native import Recognizer, identity
from versline.utils.common import atomic_write

RATE = 16000
BYTES_PER_SECOND = RATE * 4
METHOD = "tinyasr_native"


def is_model(name):
    return (name or "").strip().lower() in ("tinyasr", "telegrammessenger/tinyasr")


def audio_model():
    """Resolve the actual audio model before deciding whether to invoke a CLI harness."""
    llm = settings.llm
    return llm.model if llm.route("audio") == "api" else llm.cli_model("audio")


def languages():
    cfg = settings.transcription
    value = cfg.tinyasr_languages or cfg.timestamp_language or "fa"
    codes = list(dict.fromkeys(lang.strip().lower() for lang in value.split(",")))
    if any(not re.fullmatch("[a-z]{2,3}(-[a-z]+)?", code) for code in codes):
        raise ValueError("Use comma-separated language codes, e.g. --languages fa,ar,en")
    return codes


def _asset(folder, name):
    plain = folder / name
    return plain if plain.is_file() else folder / (name + ".gz")


def _pack(folder, lang):
    # Prefer monolingual packs. English has several packs, including one trained with Persian.
    code = lang.split("-")[0]
    path = _asset(folder, code + ".tzf")
    if path.is_file():
        return path
    if code == "en":
        path = _asset(folder, "en-fa.tzf")
        if path.is_file():
            return path
    for pack in sorted(folder.glob("*.tzf*")):
        if code in pack.name.split(".")[0].split("-") and pack.name.endswith((".tzf", ".tzf.gz")):
            return pack
    raise RuntimeError(f"No TinyASR pack for {lang} in {folder}. Check --tinyasr-home or --tinyasr-model.")


def _options():
    cfg = settings.transcription
    home = Path(cfg.tinyasr_home).expanduser().resolve()
    folder = home / "models"
    packs = {}
    for lang in languages():
        if not packs and cfg.tinyasr_model:
            packs[lang] = folder / Path(cfg.tinyasr_model).expanduser()
        else:
            packs[lang] = _pack(folder, lang)
    return {
        "archive": home / "target/release/libtinyasr.a",
        "vad": _asset(folder, "silero_vad.onnx"),
        "packs": packs,
        "lid": _asset(folder, "tinylid.bin") if len(packs) > 1 else None,
        "threads": cfg.tinyasr_threads,
        "beam": cfg.tinyasr_beam,
    }


def _cut(pcm: bytes) -> int:
    """Pick a pause between 1.5 and 5 seconds. Without a pause, prefer a quiet word boundary."""
    import numpy as np

    frame = RATE // 50
    audio = np.frombuffer(pcm, dtype=np.float32)
    frames = audio[: len(audio) // frame * frame].reshape(-1, frame)
    energy = np.mean(frames**2, axis=1)
    quiet = energy < max(0.000004, np.percentile(energy, 90) * 0.01)
    starts = np.flatnonzero(quiet & ~np.r_[False, quiet[:-1]])
    ends = np.flatnonzero(quiet & ~np.r_[quiet[1:], False]) + 1
    for start, end in zip(starts, ends):
        if start >= 65 and end - start >= 10:
            return int((start + end) // 2) * frame * 4
    if len(pcm) < 6 * BYTES_PER_SECOND:
        return len(pcm)
    return int(175 + np.argmin(energy[175:250])) * frame * 4


def _blocks(stream, mixed):
    size = (6 if mixed else 2) * BYTES_PER_SECOND
    buf = b""
    while True:
        buf += stream.read(size - len(buf))
        if not buf:
            return
        if len(buf) % 4:
            raise RuntimeError("Incomplete PCM sample from FFmpeg")
        cut = _cut(buf) if mixed and len(buf) >= 2 * BYTES_PER_SECOND else len(buf)
        yield buf[:cut]
        buf = buf[cut:]


def _classified(engine, blocks, codes):
    """Look one phrase ahead so a weak prediction alone cannot split a sentence."""
    if len(codes) == 1:
        for block in blocks:
            yield block, codes[0]
        return
    previous = None
    pending = None
    for block in blocks:
        lang, confidence = engine.detect(block)
        if pending:
            audio, guess, score = pending
            if previous and guess != previous and score < 0.10:
                # A short foreign phrase may be clearer together with its continuation.
                if guess and guess == lang:
                    combined, score = engine.detect(audio + block)
                    if combined != guess:
                        score = 0
                if score < 0.10:
                    guess = previous
            previous = guess or previous
            yield audio, previous or codes[0]
        pending = block, lang, confidence
    if pending:
        audio, guess, score = pending
        yield audio, (previous if previous and score < 0.10 else guess) or previous or codes[0]


def _recognize(engine, blocks, codes, progress):
    words = []
    current = None
    position = origin = 0

    def collect(chunk):
        for row in engine.feed(chunk):
            text = row["text"].strip()
            if not text:
                continue
            start, end = float(row["start"]), float(row["end"])
            if not 0 <= start <= end < math.inf:
                raise RuntimeError("Invalid TinyASR word times")
            word = {
                "word": text,
                "language": current,
                "start": round(origin + start, 6),
                "end": round(origin + end, 6),
            }
            if words and word["start"] < words[-1]["start"]:
                raise RuntimeError("TinyASR timestamps went backwards")
            if row.get("join"):
                word["join"] = True
            words.append(word)

    # Keep silent blocks on the timeline. Start a new session only on a language change.
    for block, lang in _classified(engine, blocks, codes):
        if lang != current:
            if current:
                collect(None)
            current, origin = lang, position / BYTES_PER_SECOND
            engine.start(lang)
        collect(block)
        position += len(block)
        progress(position / BYTES_PER_SECOND, lang)
    if current:
        collect(None)
    return words, position / BYTES_PER_SECOND


def _decode(source, engine, codes, callback):
    # The general media resolver can download a bundled FFmpeg on first use.
    # Keep local recognition offline even when an executable is missing.
    ffmpeg = settings.ffmpeg.ffmpeg_path or shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("TinyASR needs FFmpeg installed locally or VERSLINE_FFMPEG_FFMPEG_PATH.")
    probe = settings.ffmpeg.ffprobe_path or shutil.which("ffprobe")
    total = media.get_audio_duration(str(source)) if callback and probe else None

    def report(seconds, lang):
        if callback:
            callback(seconds, max(total or 0, seconds), f"TinyASR ({lang}) {seconds:.0f}s")

    fmt = "f32le" if sys.byteorder == "little" else "f32be"
    args = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(source),
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(RATE),
        "-f",
        fmt,
        "pipe:1",
    ]
    with TemporaryFile() as err, subprocess.Popen(args, stdout=subprocess.PIPE, stderr=err) as proc:
        try:
            result = _recognize(engine, _blocks(proc.stdout, len(codes) > 1), codes, report)
        except BaseException:
            proc.kill()
            raise
        if proc.wait():
            err.seek(0)
            raise RuntimeError(
                f"FFmpeg could not decode {source}: {err.read().decode(errors='replace')[-500:]}"
            )
        return result


def _format(words, duration, codes):
    if not words:
        raise RuntimeError("TinyASR detected no speech in the recording.")
    segments, parts = [], []
    for w in words:
        sep = "" if w.get("join") else " "
        parts.append(sep + w["word"])
        prev = segments[-1] if segments else None
        if (
            not prev
            or prev["language"] != w["language"]
            or w["start"] - prev["end"] > 0.8
            or w["end"] - prev["start"] > 12
            or prev["text"].endswith((".", "!", "?", "؟", "…", "。"))
        ):
            segments.append(
                {"start": w["start"], "end": w["end"], "text": w["word"], "language": w["language"]}
            )
        else:
            prev["text"] += sep + w["word"]
            prev["end"] = w["end"]
    return {
        "text": "".join(parts).strip(),
        "words": words,
        "segments": segments,
        "segments_count": len(segments),
        "native_duration": duration,
        "native_language": codes[0] if len(codes) == 1 else "mul",
        "languages": codes,
        "timestamp_method": METHOD,
    }


def transcribe(path, *, force=False, progress_callback=None, reuse_only=False):
    source = Path(path)
    opts = _options()
    codes = list(opts["packs"])
    # Include pack order (the first is the default language), file revisions and decoding settings.
    fingerprint = json.dumps(opts, default=identity)
    key = hashlib.sha256(("v1:" + fingerprint).encode()).hexdigest()[:20]
    cache = transcript_cache.cache_dir() / "tinyasr" / key / (transcript_cache.file_key(source) + ".json")
    if cache.is_file() and not force:
        try:
            result = json.loads(cache.read_text(encoding="utf-8"))
            if (
                isinstance(result, dict)
                and result.get("words")
                and result.get("segments")
                and result.get("text")
            ):
                if progress_callback:
                    progress_callback(1, 1, "Using cached TinyASR transcript")
                return result
        except (ValueError, OSError):
            pass
    if reuse_only:
        raise RuntimeError("No cached TinyASR transcript for this file and language selection.")
    with closing(Recognizer(**opts)) as engine:
        words, duration = _decode(source, engine, codes, progress_callback)
    result = _format(words, duration, codes)
    atomic_write(cache, json.dumps(result, ensure_ascii=False))
    return result
