"""Read timed speech without an audio decoder or a model call. All internal times are seconds."""
from __future__ import annotations

import html
import json
import math
import re
from pathlib import Path

from versline.services.transcript_cache import Transcript

TIMED_EXTENSIONS = {".json", ".srt", ".vtt", ".lrc", ".txt", ".md", ".markdown"}
_CLOCK = r"(?:\d+:)?\d+:\d{1,2}(?:[.,٫]\d+)?"
_RANGE = rf"(?P<start>{_CLOCK})\s*(?:-->|->|–|—|-|تا)\s*(?P<end>{_CLOCK})"
_CUE = re.compile(rf"^{_RANGE}(?:\s+.*)?$")
_LINE = re.compile(
    rf"^(?:[-*+]\s+)?(?:\*\*)?[\[(]?(?P<start>{_CLOCK})"
    rf"(?:\s*(?:-->|->|–|—|-|تا)\s*(?P<end>{_CLOCK}))?"
    r"(?:[\])]|(?=\s|$|\*\*|[:،]))(?:\*\*)?\s*(?:[-:–—،]\s*)?(?P<text>.*)$"
)
_LRC = re.compile(rf"\[({_CLOCK})\]")
_MARKS = re.compile("[\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def seconds(value) -> float:
    raw = str(value).strip().replace(",", ".").replace("٫", ".")
    fields = raw.split(":")
    if not re.fullmatch(r"(?:\d+:){0,2}\d+(?:\.\d+)?", raw):
        raise ValueError(f"Invalid timestamp: {value!r}")
    if any(float(field) >= 60 for field in fields[1:]):
        raise ValueError(f"Invalid timestamp: {value!r}")
    total = 0.0
    for field in fields:
        total = total * 60 + float(field)
    if not math.isfinite(total):
        raise ValueError(f"Invalid timestamp: {value!r}")
    return total


def _normalize(rows, *, words=False, optional=False):
    key = "word" if words else "text"
    result = []
    for i, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ValueError(f"Invalid {key} record #{i}")
        if words and row.get("type", "word") != "word":
            continue
        text = row.get(key) or (row.get("text") if words else "")
        if not isinstance(text, str) or not text.strip():
            continue
        start, end = row.get("start"), row.get("end")
        if isinstance(row.get("timestamp"), (list, tuple)):
            start, end = row["timestamp"]
        if start is None and optional:  # WhisperX can leave individual words unaligned
            continue
        try:
            start = seconds(start)
            end = seconds(end) if end is not None else None
        except ValueError as exc:
            raise ValueError(f"{key} #{i}: {exc}") from exc
        if end is not None and end < start:
            raise ValueError(f"End precedes start at {key} #{i}")
        if result and start < result[-1]["start"]:
            raise ValueError(f"Timestamps go backwards at {key} #{i}. Use absolute times for all chunks.")
        record = {"start": start, "end": end, key: " ".join(text.split())}
        if row.get("language"):
            record["language"] = row["language"]
        if words and row.get("join"):
            record["join"] = True
        result.append(record)
    for i, row in enumerate(result):
        if row["end"] is None:
            row["end"] = result[i+1]["start"] if i+1 < len(result) else row["start"]
    return result


def _group_words(words):
    groups = []
    for word in words:
        if (not groups or word["start"] - groups[-1]["end"] > 0.8
                or word["end"] - groups[-1]["start"] > 12
                or groups[-1]["text"].endswith((".", "!", "?", "؟", "…"))):
            groups.append({"start": word["start"], "end": word["end"], "text": word["word"]})
        else:
            groups[-1]["text"] += " " + word["word"]
            groups[-1]["end"] = word["end"]
    return groups


def from_data(data) -> Transcript:
    if isinstance(data, list):
        data = {"words" if data and isinstance(data[0], dict) and "word" in data[0] else "segments": data}
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object or array of timed records")
    rows = data.get("segments") or data.get("chunks") or []
    raw_words = data.get("words") or data.get("word_segments") or []
    if not isinstance(rows, list) or not isinstance(raw_words, list):
        raise ValueError("Expected arrays for segments and words")
    if not raw_words:
        raw_words = [w for s in rows if isinstance(s, dict) for w in s.get("words") or []]
    words = _normalize(raw_words, words=True, optional=bool(rows))
    segments = _normalize(rows, optional=bool(words)) or _group_words(words)
    if words and len(segments) == 1 and words[-1]["start"] - words[0]["start"] > 60:
        # Some providers put the entire recording in a single segment alongside timed words.
        segments = _group_words(words)
    if not segments:
        raise ValueError("No timed speech found. Supply a transcript with word or phrase timestamps.")
    method = data.get("timestamp_method") or ""
    gaps = []
    for gap in data.get("skipped_ranges") or []:
        if not isinstance(gap, dict):
            raise ValueError("Invalid skipped range")
        start, end = seconds(gap.get("start")), seconds(gap.get("end"))
        if end < start:
            raise ValueError("Invalid skipped range")
        gaps.append({**gap, "start": start, "end": end})
    return Transcript(
        text=data.get("text") or "\n".join(s["text"] for s in segments),
        segments=segments, words=words, timestamp_method=method,
        native_language=data.get("native_language"), duration=data.get("native_duration"),
        approximate=bool(data.get("approximate")) or method in ("chunk_based", "approximate"),
        skipped_ranges=gaps,
    )


def _subtitles(text):
    rows = []
    for block in re.split(r"\n\s*\n", text.strip()):
        lines = block.strip().splitlines()
        if not lines or lines[0].startswith(("WEBVTT", "NOTE", "STYLE", "REGION")):
            continue
        idx = 0 if "-->" in lines[0] else 1
        match = _CUE.fullmatch(lines[idx].strip()) if idx < len(lines) else None
        if not match or any("-->" in line for line in lines[idx+1:]):
            raise ValueError(f"Invalid subtitle cue near {lines[0][:60]}")
        body = html.unescape(re.sub(r"<[^>]+>", "", " ".join(lines[idx+1:])))
        rows.append({**match.groupdict(), "text": body})
    return rows


def _lines(text):
    rows = []
    for line in text.splitlines():
        line = line.strip().rstrip("\\").strip()
        if not line:
            continue
        match = _LINE.match(line)
        if match:
            rows.append(match.groupdict())
        elif re.match(r"^(?:[-*+]\s+)?[\[(]?\d+:\d", line):
            raise ValueError(f"Malformed timed line: {line[:60]}")
        elif rows:
            rows[-1]["text"] += " " + line
    return rows


def read_timed(path: Path) -> Transcript:
    text = path.read_text(encoding="utf-8-sig")
    ext = path.suffix.lower()
    if ext == ".json":
        return from_data(json.loads(text))
    text = _MARKS.sub("", text)
    if ext in (".srt", ".vtt"):
        rows = _subtitles(text)
    elif ext == ".lrc":
        rows = []
        offset = re.search(r"(?im)^\[offset:([+-]?\d+)\]", text)
        shift = int(offset[1]) / 1000 if offset else 0
        for line in text.splitlines():
            body = _LRC.sub("", line).strip()
            for stamp in _LRC.findall(line):
                rows.append({"start": seconds(stamp) - shift, "text": body})
        rows.sort(key=lambda s: s["start"])  # repeated lyrics can have multiple time tags
    elif ext in TIMED_EXTENSIONS:
        rows = _lines(text)
    else:
        raise ValueError(f"Unsupported timed transcript format: {ext}")
    return from_data({"segments": rows})
