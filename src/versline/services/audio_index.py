"""Build a Persian, navigable topic index. Only input timestamps can reach the renderer."""
from __future__ import annotations

import hashlib
import json
import re
from bisect import bisect_left
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

from loguru import logger

from versline.core.prompts import load_prompt
from versline.services.audio_points import normalize, parse_json
from versline.services.transcript_cache import Transcript
from versline.services.transcription import format_clock

WINDOW_CHARS = 36000
CONTEXT_CHARS = 3000
_CONTRACT = """
پاسخ فقط JSON معتبر باشد. entries آرایه‌ای به ترتیب گفتار است. هر عضو به این شکل است
{"id":1,"anchor":"عبارت آغازین عین متن","title":"عنوان فارسی","evidence":[{"quote":"نقل عینی","source":"مأخذ عینی"}]}
id عدد صحیحِ شناسهٔ شروع است. اگر شاهدی نیست evidence را [] بگذار. اگر هیچ موضوع مستقلی شروع نمی‌شود {"entries":[]} بده.
"""
_GAP = re.compile(r"\[⚠️?[^\]]*پیاده نشد[^\]]*\]")
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


@dataclass(frozen=True)
class Entry:
    start: float
    label: str


def index_path(path: Path, fmt: str = "md") -> Path:
    return path.with_name(f"{path.stem}_audio_index.{fmt}")


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            f.write(text)
            f.close()  # Windows needs the temporary file closed before replacing it.
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def _windows(lines):
    """Each global id has one owner. Neighbours on both sides provide read-only context."""
    start = 0
    while start < len(lines):
        end, size = start, 0
        while end < len(lines) and size < WINDOW_CHARS:
            size += len(lines[end]) + 1
            end += 1
        left, right = start, end
        size = 0
        while left and size < CONTEXT_CHARS:
            left -= 1
            size += len(lines[left])
        size = 0
        while right < len(lines) and size < CONTEXT_CHARS:
            size += len(lines[right])
            right += 1
        yield start, end, left, right
        start = end


def _tokens(value):
    return normalize(value.translate(_DIGITS)).split()


def _start(seg, anchor, words, times):
    if not words:
        return seg["start"]
    # Match in order, close to this particular occurrence, even if the phrase recurs later.
    lo = bisect_left(times, seg["start"] - 1)
    hi = bisect_left(times, max(seg["end"], seg["start"]) + 1)
    tokens, owners = [], []
    for i in range(lo, min(len(words), hi + len(anchor))):
        for token in _tokens(words[i]["word"]):
            owners.append(i)
            tokens.append(token)
    hits = [times[owner] for j, owner in enumerate(owners)
            if owner < hi and tokens[j:j+len(anchor)] == anchor]
    # Prefer occurrences inside the actual segment to the 1s tolerance at either edge.
    inside = [t for t in hits if seg["start"] <= t < seg["end"]]
    if inside:
        return inside[0]
    return min(hits, key=lambda t: abs(t - seg["start"])) if hits else seg["start"]


def _string(obj, key, *, required=True):
    value = obj.get(key, "")
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"Invalid {key}")
    return " ".join(value.split())


def _label(item, passage):
    title = _string(item, "title").rstrip(".")
    if not title or re.match(r"^(?:\d+:\d+|[-*#•]|\d+[.)]\s)", title):
        raise ValueError("Keep time and list markers out of title")
    if re.search(r"[/]|[(（][^()]*[0-9۰-۹٠-٩]", title):
        raise ValueError("Move citations to evidence, omit parentheses in title")
    if title.count("«") != title.count("»") or '"' in title:
        raise ValueError("Use paired guillemets for quoted terms")
    for term in re.findall("«([^»]+)»", title):
        if term not in passage:
            raise ValueError("Quoted term absent from transcript")
    evidence = item.get("evidence", [])
    if not isinstance(evidence, list):
        raise ValueError("evidence must be an array")
    parts = []
    for pair in evidence:
        if not isinstance(pair, dict):
            raise ValueError("Invalid evidence")
        quote = _string(pair, "quote", required=False).strip("«»")
        source = _string(pair, "source", required=False)
        if source.startswith("(") and source.endswith(")"):
            source = source[1:-1].strip()
        excerpt = quote.strip(".… ")
        if quote and (not excerpt or excerpt not in passage):
            raise ValueError("Copy quote verbatim from this passage or omit it")
        if source and source.translate(_DIGITS) not in passage.translate(_DIGITS):
            raise ValueError("Copy source verbatim from this passage or omit it")
        if quote or source:
            parts.append(" ".join(x for x in (f"«{quote}»" if quote else "", f"({source})" if source else "") if x))
    label = title + (" " + "، ".join(parts) if parts else "")
    return label if label.endswith(("؟", "!", "…")) else label + "."


def _verify(data, segments, bounds, words, times):
    start, end, left, right = bounds
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValueError("Expected an object with an entries array")
    items = data["entries"]
    for item in items:
        if not isinstance(item, dict) or type(item.get("id")) is not int or not left < item["id"] <= right:
            raise ValueError("Unknown segment id")
    items = sorted(items, key=lambda x: x["id"])
    result = []
    for n, item in enumerate(items):
        i = item["id"] - 1
        if not start <= i < end:
            continue
        seg = segments[i]
        anchor = _tokens(_string(item, "anchor"))
        first = _tokens(seg["text"])
        context = first.copy()
        for k in range(i + 1, right):
            if len(context) >= len(first) + len(anchor) - 1:
                break
            context.extend(_tokens(segments[k]["text"]))
        if not anchor or not any(context[j:j+len(anchor)] == anchor for j in range(len(first))):
            raise ValueError(f"anchor must begin verbatim in [{i+1}]")
        stop = items[n+1]["id"] - 1 if n+1 < len(items) else right
        passage = " ".join(s["text"] for s in segments[i:max(i+1, stop)])
        result.append(Entry(_start(seg, anchor, words, times), _label(item, passage)))
    return result


def generate_index(llm, transcript: Transcript, *, note="", prompt=None, allow_approximate=False,
                   cache: Path | None = None, model_key="", force=False, progress=logger.info) -> list[Entry]:
    if transcript.approximate or transcript.timestamp_method == "chunk_based":
        if not allow_approximate:
            raise ValueError("Only approximate timestamps available. Configure native timestamps or use --allow-approximate.")
        logger.warning("Audio index timestamps are approximate.")
    gaps = transcript.skipped_ranges
    segments = []
    for s in transcript.segments:
        text = _GAP.sub("", s["text"]).strip()
        if text and not any(g["start"] <= s["start"] < g["end"] or s["start"] < g["start"] < s["end"] for g in gaps):
            segments.append({**s, "text": text})
    if not segments:
        raise ValueError("No timed speech to index")
    lines = [f"[{i}] {s['text']}" for i, s in enumerate(segments, 1)]
    times = [w["start"] for w in transcript.words]
    instructions = prompt or load_prompt("audio_index_prompt.md")
    if note:
        instructions += "\nراهنمای تکمیلی کاربر برای انتخاب و نگارش مدخل‌ها\n" + note
    windows = list(_windows(lines))
    entries = []
    for number, bounds in enumerate(windows, 1):
        start, end, left, right = bounds
        message = (instructions + "\n" + _CONTRACT +
                   f"\nفقط شروع‌های [{start+1}] تا [{end}] مجازند. متن گفتار\n" + "\n".join(lines[left:right]))
        progress(f"Indexing part {number}/{len(windows)}")
        path = None
        if cache is not None:
            key = hashlib.sha256((model_key + "\n" + message).encode()).hexdigest()
            path = cache / f"{key}.json"
            if not force and path.is_file():
                try:
                    entries.extend(_verify(json.loads(path.read_text(encoding="utf-8")), segments, bounds, transcript.words, times))
                    continue
                except (ValueError, OSError):
                    logger.warning("Ignoring invalid audio index checkpoint")
        request = message
        for attempt in range(2):
            reply = llm.generate(request)
            try:
                data = parse_json(reply)
                checked = _verify(data, segments, bounds, transcript.words, times)
                if len(windows) == 1 and not checked:
                    raise ValueError("No index entries found")
                break
            except ValueError as exc:
                if attempt:
                    raise ValueError(f"Audio index part {number} failed validation: {exc}") from exc
                request = (message + f"\nپاسخ قبلی معتبر نبود ({exc}). کل پاسخ اصلاح‌شده را برگردان.\n"
                           + reply[:12000])
        if path:
            atomic_write(path, json.dumps(data, ensure_ascii=False))
        entries.extend(checked)
    if not entries:
        raise ValueError("No index entries found")
    result = []
    seen = set()
    for entry in sorted(entries, key=lambda e: e.start):
        key = (int(entry.start), normalize(entry.label))
        if key not in seen and not any(g["start"] <= entry.start < g["end"] for g in gaps):
            result.append(entry)
            seen.add(key)
    return result


def render(entries: list[Entry], markdown=True) -> str:
    if not entries:
        raise ValueError("No usable audio index entries")
    sep = "  \n" if markdown else "\n"
    return sep.join(f"{format_clock(int(e.start))} {e.label}" for e in entries) + "\n"
