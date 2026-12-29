"""Messages of a notes inbox as plain records, with the text of their files.

A record is a JSON-friendly dict:

    id, date (ISO), kind (text | photo | document | voice | video_note | audio | video), file_name, size,
    text (the message or caption, Markdown), extracted (text read from the file), reply_to, album (grouped_id),
    forwarded_from, error

PDF/Office documents are converted page by page (scans read with OCR), photos and image files are read with the
multimodal model, and voice/video notes are transcribed. Audio and video files are left as they are: a talk
belongs in ``telegram.requests``, not in a note. Every OCR page is cached in the output folder
(``.versline-ocr.json``), so a run that stops halfway never pays for a page twice.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from loguru import logger

from versline.services.harnesses import HarnessError

from versline.services.channel_archive.documents import (
    CONVERTIBLE_EXTS,
    IMAGE_EXTS,
    OCR_CACHE_NAME,
    OcrReader,
    convert_document,
    document_extension,
)

MARK = "🤖"
_PAGE_MARKER_RE = re.compile(r"%% صفحه [۰-۹0-9]+ %%\s*")
# A caption that is only a file name (a page shared as a photo, captioned with the book's PDF name) names the
# source; it is not the user's own words.
_FILE_NAME_CAPTION_RE = re.compile(
    r"^[^\n]{1,150}\.(pdf|epub|docx?|pptx?|xlsx?|djvu|jpe?g|png|webp|tiff?|txt|md)$", re.IGNORECASE)
SPOKEN_KINDS = {"voice", "video_note"}


def _markdown(text: str) -> str:
    # Telethon marks italics with __x__, which Obsidian renders as bold.
    return re.sub(r"__(.+?)__", r"*\1*", text or "", flags=re.DOTALL)


def _forwarded_from(msg: Any) -> Optional[str]:
    fwd = getattr(msg, "forward", None)
    if fwd is None:
        return None
    chat = getattr(fwd, "chat", None)
    sender = getattr(fwd, "sender", None)
    name = getattr(chat, "title", None) or getattr(fwd, "from_name", None)
    if not name and sender is not None:
        name = " ".join(filter(None, [getattr(sender, "first_name", None), getattr(sender, "last_name", None)]))
    return name or "?"


def is_skipped(msg: Any) -> bool:
    """Service messages, empty ones, and Versline's own 🤖 replies are never notes."""
    if getattr(msg, "action", None) is not None:
        return True
    text = (getattr(msg, "message", None) or "").strip()
    return text.startswith(MARK)


def to_record(msg: Any, item: Any) -> Dict[str, Any]:
    text = getattr(msg, "text", None)
    if not isinstance(text, str):
        text = getattr(msg, "message", None) or ""
    record = {
        "id": msg.id,
        "date": msg.date.isoformat(),
        "kind": item.kind if item is not None else "text",
        "file_name": getattr(item, "file_name", None) if item is not None else None,
        "size": getattr(item, "size", None) if item is not None else None,
        "text": _markdown(text).strip(),
        "extracted": "",
        "reply_to": getattr(msg, "reply_to_msg_id", None),
        "album": str(msg.grouped_id) if getattr(msg, "grouped_id", None) else None,
        "forwarded_from": _forwarded_from(msg),
        "error": None,
    }
    if record["kind"] != "text" and _FILE_NAME_CAPTION_RE.match(record["text"]):
        record["file_name"] = record["file_name"] or record["text"]
        record["text"] = ""
    return record


def readable(item: Any) -> bool:
    """Whether the text of this file can be extracted for a note."""
    if item is None:
        return False
    if item.kind in ("photo", *SPOKEN_KINDS):
        return True
    if item.kind != "document":
        return False
    ext = document_extension(item)
    return bool(ext) and (ext in CONVERTIBLE_EXTS or ext in IMAGE_EXTS)


class Extractor:
    def __init__(self, source, llm, transcriber, out_dir: Path, temp_dir: Path, max_size_mb: Optional[float] = 50,
                 max_ocr_pages: int = 60, progress: Callable[[str], None] = lambda message: None):
        self.source = source
        self.transcriber = transcriber
        self.temp_dir = Path(temp_dir)
        self.max_size_mb = max_size_mb
        self.progress = progress
        self.ocr = OcrReader(llm, Path(out_dir) / OCR_CACHE_NAME, max_pages=max_ocr_pages) if llm is not None else None

    def extract(self, msg: Any, item: Any, record: Dict[str, Any]) -> None:
        """Fill record['extracted'] (or record['error']) for a message with a readable file."""
        if not readable(item):
            return
        if self.max_size_mb and item.size and item.size > self.max_size_mb * 1048576:
            record["error"] = f"larger than {self.max_size_mb:g} MB; not read"
            return
        work = self.temp_dir / f"msg_{msg.id}"
        try:
            name = item.file_name or f"{item.kind} {msg.id}"
            self.progress(f"Reading {name}…")
            path = self.source.download_message(msg, work, f"m{msg.id}")
            if item.kind in SPOKEN_KINDS:
                record["extracted"] = self._transcribe(path)
            else:
                ext = document_extension(item) if item.kind == "document" else None
                result = convert_document(path, ext, ocr=self.ocr, temp_dir=work)
                record["extracted"] = _PAGE_MARKER_RE.sub("", result.text).strip()
                if result.warnings and not record["extracted"]:
                    record["error"] = "; ".join(result.warnings)
        except HarnessError:
            raise
        except Exception as exc:
            logger.warning(f"Could not read the file of message {msg.id}: {exc}")
            record["error"] = str(exc)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _transcribe(self, path: Path) -> str:
        if self.transcriber is None:
            raise RuntimeError("no transcriber")
        try:
            text = self.transcriber.process_file(str(path), chunk_length=900, overlap=0, force=True)
        finally:
            shutil.rmtree(Path("work_dir") / path.stem, ignore_errors=True)
        return (text if isinstance(text, str) else str(text)).strip()
