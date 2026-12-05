"""A Telegram chat used as a notes inbox, turned into Obsidian notes in two steps.

``propose`` reads the messages sent since the last run, reads their files (pages, PDFs, photos, voice notes) and
asks the model which messages belong in the same note. The result is a draft kept in the output folder. A draft
that is still open is reopened, with any newer messages added to it, so nothing is read or paid for twice.

``write`` takes the draft's plan as the user left it after review (notes merged, split, retitled, messages moved
or ignored), writes the notes, and moves the chat's cursor past every message in the draft.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, List, Optional

from loguru import logger

from versline.services.telegram_notes.collect import MARK, Extractor, is_skipped, to_record
from versline.services.telegram_notes.grouping import normalize, propose
from versline.services.telegram_notes.store import DraftStore, NotesState, new_draft
from versline.services.telegram_notes.writer import WriteResult, write_notes

PREVIEW_CHARS = 1200

__all__ = ["NotesInbox", "NotesOptions", "WriteResult", "draft_view"]


@dataclass
class NotesOptions:
    output_dir: Path
    temp_dir: Path
    lookback_days: int = 3
    limit: Optional[int] = None
    max_size_mb: Optional[float] = 50
    max_ocr_pages: int = 60
    reread: bool = False  # drop an open draft and read its messages again


def _is_note_material(msg: Any, item: Any) -> bool:
    if is_skipped(msg) or getattr(msg, "sticker", None) or getattr(msg, "gif", None):
        return False
    return bool((getattr(msg, "message", None) or "").strip() or item is not None)


def draft_view(draft: dict, recent: Optional[List[dict]] = None) -> dict:
    """The draft as sent to a client: each message with a preview of its file's text instead of all of it."""
    messages = []
    for rec in draft["messages"]:
        extracted = rec.get("extracted") or ""
        view = {k: v for k, v in rec.items() if k != "extracted"}
        view["preview"] = extracted[:PREVIEW_CHARS]
        view["chars"] = len(extracted)
        messages.append(view)
    return {"id": draft["id"], "chat_id": draft["chat_id"], "chat_title": draft["chat_title"],
            "created": draft["created"], "messages": messages, "plan": draft["plan"], "recent_notes": recent or []}


def _join_replies_to_draft(plan: dict, records: List[dict], draft: dict) -> None:
    """A new note whose message replies to a message already in the open draft joins that message's note."""
    in_draft = {mid: note for note in draft["plan"]["notes"] for mid in note["message_ids"]}
    reply_of = {r["id"]: r.get("reply_to") for r in records}
    for note in list(plan["notes"]):
        if note.get("append_to"):
            continue
        target = next((in_draft[reply_of[m]] for m in note["message_ids"] if reply_of.get(m) in in_draft), None)
        if target is not None:
            target["message_ids"] = sorted([*target["message_ids"], *note["message_ids"]])
            target["roles"].update(note["roles"])
            plan["notes"].remove(note)


class NotesInbox:
    def __init__(self, source, llm, transcriber, options: NotesOptions,
                 progress: Callable[[str], None] = lambda message: None):
        self.source = source
        self.llm = llm
        self.transcriber = transcriber
        self.opts = options
        self.progress = progress
        self.out = Path(options.output_dir)
        self.state = NotesState(self.out)
        self.drafts = DraftStore(self.out)

    # -- step 1 --

    def propose(self, chat_ref: str) -> dict:
        from versline.services.channel_archive.sources.telegram import chat_kind, display_name

        entity = self.source.entity_of(chat_ref)
        chat_id = self.source.peer_id(entity)
        title = display_name(entity) or str(chat_id)
        entry = self.state.chat(chat_id)
        if self.opts.reread:
            self.drafts.drop(chat_id)
        draft = self.drafts.get(chat_id)
        if draft is None:
            username = getattr(entity, "username", None)
            kind = chat_kind(entity)
            link_base = None
            if kind not in ("user", "group", None):
                link_base = f"https://t.me/{username}/" if username else f"https://t.me/c/{getattr(entity, 'id', abs(chat_id))}/"
            draft = new_draft(chat_id, title, link_base)
        draft["chat_ref"] = chat_ref
        after = max(draft["newest_id"], entry["last_id"])
        since = None if after else datetime.now(timezone.utc) - timedelta(days=self.opts.lookback_days)
        self.progress("Reading new messages…")
        raw = self.source.messages_after(entity, after, since, self.opts.limit)
        if not raw:
            return draft

        extractor = Extractor(self.source, self.llm, self.transcriber, self.out, Path(self.opts.temp_dir),
                              self.opts.max_size_mb, self.opts.max_ocr_pages, self.progress)
        records = []
        for number, msg in enumerate(raw, 1):
            item = self.source._media_item(msg)
            if not _is_note_material(msg, item):
                continue
            self.progress(f"Message {number}/{len(raw)}…")
            record = to_record(msg, item)
            extractor.extract(msg, item, record)
            records.append(record)
        newest = max(m.id for m in raw)
        if records:
            self.progress("Grouping the messages into notes…")
            recent = self.state.recent_notes(chat_id, self.out)
            next_key = 1 + max((int(n["key"][1:]) for n in draft["plan"]["notes"] if n["key"][1:].isdigit()), default=0)
            plan = propose(records, lambda mid: self.state.note_of(chat_id, mid), self.llm, recent, first_key=next_key)
            _join_replies_to_draft(plan, records, draft)
            draft["messages"].extend(records)
            draft["plan"]["notes"].extend(plan["notes"])
            draft["plan"]["ignored"] = sorted({*draft["plan"]["ignored"], *plan["ignored"]})
        draft["newest_id"] = max(draft["newest_id"], newest)
        if draft["messages"]:
            self.drafts.put(draft)
        else:  # nothing to keep (only 🤖 replies, stickers…): just move past them
            entry["last_id"] = max(entry["last_id"], newest)
            self.state.save()
        return draft

    def recent(self, chat_id: int) -> List[dict]:
        return self.state.recent_notes(chat_id, self.out)

    # -- step 2 --

    def write(self, draft_id: str, plan: dict, reply: bool = False) -> WriteResult:
        draft = self.drafts.find(draft_id)
        if draft is None:
            raise ValueError("This draft is no longer open (it was written or discarded); read the chat again.")
        plan = normalize(plan, draft["messages"])
        result = write_notes(plan, draft["messages"], self.out, draft["chat_title"], draft.get("link_base"))
        entry = self.state.chat(draft["chat_id"])
        entry["notes"].update({str(mid): rel for mid, rel in result.note_of.items()})
        entry["last_id"] = max(entry["last_id"], draft["newest_id"])
        self.state.save()
        self.drafts.drop(draft["chat_id"])
        if reply and self.source is not None and result.first_of:
            self._reply(draft, result)
        return result

    def _reply(self, draft: dict, result: WriteResult) -> None:
        try:
            entity = self.source.entity_of(draft.get("chat_ref") or draft["chat_id"])
        except Exception as exc:
            logger.warning(f"Could not open the chat to reply: {exc}")
            return
        for rel, first in result.first_of.items():
            try:
                self.source.send(entity, f"{MARK} → {Path(rel).stem}", reply_to=first, link_preview=False)
            except Exception as exc:  # the note is written either way
                logger.warning(f"Could not reply in Telegram to message {first}: {exc}")
