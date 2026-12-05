"""Reviewed notes written into the vault.

A note keeps the user's own words first (their comments and voice notes, verbatim) and the source material after
them, one section per file or forwarded post, so the passage is there to read and search:

    ---
    type: telegram-note
    ...
    ---
    # آداب مطالعه در فصل سوم

    خلاصه‌ی خوبی از فصل سوم …

    ## کتاب آداب مطالعه فصل سوم

    <text of the pages>

    مرتبط: [[…]]

A note that is added to an existing one becomes a dated section at its end. Nothing is rewritten by a model.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from versline.services.channel_archive import obsidian
from versline.services.telegram_notes.collect import SPOKEN_KINDS
from versline.services.telegram_notes.grouping import ALONE_TAG
from versline.utils.common import sanitize_filename

_UNSAFE_TITLE_RE = re.compile(r"[\[\]#^|:/\\*?\"<>]")
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
_KIND_LABELS = {"photo": "تصویر", "document": "سند", "audio": "فایل صوتی", "video": "ویدیو", "voice": "پیام صوتی",
                "video_note": "پیام ویدیویی"}


@dataclass
class WriteResult:
    outputs: List[Path] = field(default_factory=list)
    written: int = 0
    appended: int = 0
    ignored: int = 0
    note_of: Dict[int, str] = field(default_factory=dict)  # message id → note path (relative when in out_dir)
    first_of: Dict[str, int] = field(default_factory=dict)  # note path → its first message (for replies)
    warnings: List[str] = field(default_factory=list)


def _clean_comment(text: str) -> str:
    text = re.sub(r"^\s*\+\s*", "", text or "")
    text = re.sub(rf"\s*{re.escape(ALONE_TAG)}\b", "", text)
    return text.strip()


def _source_label(rec: dict) -> str:
    if rec.get("forwarded_from"):
        return f"نقل از {rec['forwarded_from']}"
    if rec.get("file_name"):
        return Path(rec["file_name"]).stem.replace("_", " ").strip() or rec["file_name"]
    if rec["kind"] == "text":
        return "متن منبع"
    return _KIND_LABELS.get(rec["kind"], "پیوست")


def safe_title(title: str) -> str:
    cleaned = " ".join(_UNSAFE_TITLE_RE.sub(" ", title).split())
    return sanitize_filename(cleaned)[:120].strip(" .") or "یادداشت"


def _body(note: dict, by_id: Dict[int, dict], heading: str = "##") -> tuple:
    """(Markdown body, file names used as sources)."""
    comments: List[str] = []
    sections: List[tuple] = []  # (label, [texts])
    files: List[str] = []
    for mid in note["message_ids"]:
        rec = by_id[mid]
        role = note["roles"].get(str(mid), "comment")
        spoken = rec["kind"] in SPOKEN_KINDS
        own_text = _clean_comment(rec["text"]) if role == "comment" else rec["text"].strip()
        source_texts: List[str] = []
        if own_text:
            (comments.append(own_text) if role == "comment" else source_texts.append(own_text))
        extracted = (rec.get("extracted") or "").strip()
        if extracted:
            (comments.append(extracted) if spoken and role == "comment" else source_texts.append(extracted))
        if rec.get("error"):
            name = rec.get("file_name") or _KIND_LABELS.get(rec["kind"], "فایل")
            source_texts.append(f"> [!warning] «{name}» خوانده نشد\n> {rec['error']}")
        elif rec["kind"] in ("audio", "video") or (rec["kind"] == "document" and not extracted):
            name = rec.get("file_name") or _KIND_LABELS.get(rec["kind"], "فایل")
            source_texts.append(f"> [!note] {_KIND_LABELS.get(rec['kind'], 'فایل')}: {name}")
        if rec.get("file_name") and rec["file_name"] not in files:
            files.append(rec["file_name"])
        if not source_texts:
            continue
        label = _source_label(rec)
        if sections and sections[-1][0] == label:
            sections[-1][1].extend(source_texts)
        else:
            sections.append((label, source_texts))
    parts = ["\n\n".join(comments)] if comments else []
    for label, texts in sections:
        parts.append(f"{heading} {label}\n\n" + "\n\n".join(texts))
    return "\n\n".join(parts), files


def _tags(note: dict, by_id: Dict[int, dict]) -> List[str]:
    tags: List[str] = []
    for tag in [*note.get("tags", []), *(t for i in note["message_ids"] for t in obsidian.extract_hashtags(by_id[i]["text"]))]:
        tag = obsidian.normalize_tag(str(tag))
        if tag and tag != ALONE_TAG.lstrip("#") and tag not in tags:
            tags.append(tag)
    return tags


def _unique_path(out_dir: Path, title: str, taken: set) -> Path:
    stem = safe_title(title)
    path = out_dir / f"{stem}.md"
    number = 2
    while path.exists() or path.name in taken:
        path = out_dir / f"{stem} ({number}).md"
        number += 1
    taken.add(path.name)
    return path


def _resolve(out_dir: Path, ref: str) -> Path:
    path = Path(ref).expanduser()
    path = path if path.is_absolute() else out_dir / path
    return path if path.suffix == ".md" else path.with_name(path.name + ".md")


def _relative(out_dir: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(out_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def write_notes(plan: dict, records: List[dict], out_dir: Path, chat_title: str,
                link_base: Optional[str] = None) -> WriteResult:
    out_dir = Path(out_dir)
    by_id = {r["id"]: r for r in records}
    result = WriteResult(ignored=len(plan.get("ignored") or []))
    taken: set = set()
    paths: Dict[str, Path] = {}
    for note in plan["notes"]:
        paths[note["key"]] = _resolve(out_dir, note["append_to"]) if note.get("append_to") \
            else _unique_path(out_dir, note["title"], taken)
    now = datetime.now().astimezone()
    for note in plan["notes"]:
        path = paths[note["key"]]
        recs = [by_id[i] for i in note["message_ids"]]
        related = [f"[[{paths[k].stem}]]" for k in note.get("related") or [] if k in paths and paths[k] != path]
        first = datetime.fromisoformat(recs[0]["date"]).astimezone()
        if note.get("append_to") and path.is_file():
            body, _ = _body(note, by_id, heading="###")
            stamp = obsidian.to_shamsi(first).translate(_FA_DIGITS)
            section = f"## افزوده {stamp}\n\n{body}"
            if related:
                section += "\n\nمرتبط: " + " · ".join(related)
            text = path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + section.strip() + "\n"
            obsidian.write_text_atomic(path, text)
            result.appended += 1
        else:
            if note.get("append_to"):
                result.warnings.append(f"«{path.name}» was not found; a new note was written instead")
            body, files = _body(note, by_id)
            front = {
                "type": "telegram-note",
                "source": "telegram",
                "chat": chat_title,
                "message_ids": note["message_ids"],
                "url": f"{link_base}{recs[0]['id']}" if link_base else None,
                "date": first,
                "date_shamsi": obsidian.to_shamsi(first),
                "sources": files or None,
                "forwarded_from": sorted({r["forwarded_from"] for r in recs if r.get("forwarded_from")}) or None,
                "tags": _tags(note, by_id),
                "created": now,
            }
            parts = [obsidian.render_frontmatter(front), "", f"# {note['title'].strip()}", ""]
            if body:
                parts += [body, ""]
            if related:
                parts += ["مرتبط: " + " · ".join(related), ""]
            obsidian.write_text_atomic(path, "\n".join(parts))
            result.written += 1
        if path not in result.outputs:
            result.outputs.append(path)
        rel = _relative(out_dir, path)
        result.first_of.setdefault(rel, note["message_ids"][0])
        for mid in note["message_ids"]:
            result.note_of[mid] = rel
    return result
