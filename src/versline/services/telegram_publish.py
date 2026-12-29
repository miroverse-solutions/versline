"""Publish an Obsidian note to a Telegram channel with its mapped custom emoji."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import unquote

from versline.services import telegram_format

PROFILE_NAME = "telegram-publish.json"
_EMBED = re.compile(r"!\[\[([^\]\n]+)\]\]|!\[[^\]\n]*\]\(([^)\n]+)\)")
_WIKI = re.compile(r"\[\[([^\]\n]+)\]\]")
_CODE = re.compile(r"(`+[^`\n]*`+)")


@dataclass(frozen=True)
class PublishProfile:
    channel: str
    heading: str
    emojis: Dict[str, int]
    published_folder: Optional[str]
    mark_published: bool
    link_preview: bool

    @classmethod
    def load(cls, path: Path) -> "PublishProfile":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict) or not isinstance(raw.get("channel"), str) or not raw["channel"].strip():
            raise ValueError("The publication profile needs a non-empty channel.")
        entries = raw.get("emojis", {})
        if not isinstance(entries, dict):
            raise ValueError("Publication profile emojis must be an object mapping embed names to document-ID strings.")
        emojis = {}
        for name, doc in entries.items():
            if not isinstance(name, str) or not name.strip() or not isinstance(doc, str) or not doc.isdecimal():
                raise ValueError("Emoji mappings must map non-empty names to decimal document-ID strings.")
            ident = int(doc)
            if not 0 < ident < 2**63:
                raise ValueError(f"Invalid custom emoji document ID for {name}.")
            emojis[name.replace("\\", "/")] = ident
        heading = raw.get("heading", "")
        folder = raw.get("published_folder")
        if not isinstance(heading, str) or (folder is not None and not isinstance(folder, str)):
            raise ValueError("heading and published_folder must be strings.")
        for key in ("mark_published", "link_preview"):
            if key in raw and not isinstance(raw[key], bool):
                raise ValueError(f"{key} must be a JSON boolean.")
        if folder and (Path(folder).is_absolute() or ".." in folder.replace("\\", "/").split("/") or re.match(r"^[A-Za-z]:", folder)):
            raise ValueError("published_folder must be a vault-relative path.")
        return cls(raw["channel"].strip(), heading.strip(), emojis, folder, raw.get("mark_published", True),
                   raw.get("link_preview", False))


def note_body(text: str, heading: str) -> str:
    """Remove note metadata, select one named Markdown section, and strip Obsidian comments."""
    text = text.replace("\r\n", "\n")
    text = re.sub(r"\A---\n[\s\S]*?\n---(?:\n|$)", "", text, count=1)
    if heading:
        headers = list(re.finditer(r"(?m)^(#{1,6})[ \t]+([^\n]+?)[ \t]*$", text))
        matches = [h for h in headers if h.group(2).strip() == heading]
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one heading named {heading!r}.")
        current = matches[0]
        end = next((h.start() for h in headers if h.start() > current.start() and
                    len(h.group(1)) <= len(current.group(1))), len(text))
        text = text[current.end():end]
    # Comments and automatic footer metadata are Obsidian-only, outside the post.
    text = re.split(r"(?m)^<!-- vault-operator:", text, maxsplit=1)[0]
    text = re.sub(r"%%[\s\S]*?%%", "", text)
    return text.strip()


def _image_key(match: re.Match) -> str:
    value = match.group(1) or match.group(2)
    if match.group(1):
        value = value.split("|", 1)[0]
    else:
        value = value.strip().strip("<>")
    return unquote(value).replace("\\", "/")


def _convert(text: str, profile: PublishProfile, documents: Optional[Dict[int, str]]):
    """Replace mapped embeds outside code spans/fences with Versline's custom-emoji Markdown."""
    used = []
    def image(match):
        key = _image_key(match)
        ident = profile.emojis.get(key, profile.emojis.get(key.rsplit("/", 1)[-1]))
        if ident is None:
            raise ValueError(f"No custom emoji mapping for embedded file {key!r}.")
        used.append(ident)
        if documents is None:
            return match.group(0)
        if ident not in documents:
            raise ValueError(f"Telegram custom emoji {ident} was not found for {key!r}.")
        return f"![{documents[ident]}](emoji:{ident})"

    lines = []
    fence = None
    for line in text.splitlines():
        fenced = re.match(r"^\s*(```+|~~~+)", line)
        if fenced:
            mark = fenced.group(1)
            if fence is None:
                fence = mark
            elif mark[0] == fence[0] and len(mark) >= len(fence):
                fence = None
            lines.append(line)
            continue
        if fence is not None:
            lines.append(line)
            continue
        separator = re.fullmatch(r"\s*\*?([_─ـ]{3,})\*?\s*", line)
        if separator:
            lines.append("`" + separator.group(1) + "`")
            continue
        chunks = _CODE.split(line)
        for i in range(0, len(chunks), 2):
            # Keep wiki links readable in Telegram. For the discovery pass leave embeds untouched.
            chunks[i] = _EMBED.sub(image, chunks[i])
            if documents is not None:
                chunks[i] = _WIKI.sub(lambda m: m.group(1).split("|")[-1], chunks[i])
        lines.append("".join(chunks))
    return "\n".join(lines), used


def prepare(note: Path, profile: PublishProfile, source: Any):
    body = note_body(note.read_text(encoding="utf-8"), profile.heading)
    _, ids = _convert(body, profile, None)
    docs = source.custom_emoji_documents(list(dict.fromkeys(ids))) if ids else {}
    markdown, _ = _convert(body, profile, docs)
    plain, entities = telegram_format.parse(markdown)
    if not plain.strip():
        raise ValueError("The selected post is empty.")
    if len(plain.encode("utf-16-le")) // 2 > telegram_format.MAX_LEN:
        raise ValueError("The post exceeds Telegram's 4096-character limit. Divide it into separate posts.")
    from telethon.tl.types import MessageEntityCustomEmoji
    actual = [e.document_id for e in entities if isinstance(e, MessageEntityCustomEmoji)]
    if actual != ids:
        raise ValueError("One or more mapped emoji could not be rendered; check Markdown formatting around the embeds.")
    return plain, entities, len(ids)


def publication_key(note: Path, peer: str, plain: str, entities: list, profile: PublishProfile) -> str:
    data = [str(note.resolve()), peer, plain, [bytes(e).hex() for e in entities],
            profile.link_preview, profile.published_folder, profile.mark_published]
    return hashlib.sha256(json.dumps(data, ensure_ascii=False).encode()).hexdigest()


def publish_note(source: Any, note: Path, profile: PublishProfile, receipt_db: Path,
                 approved_key: Optional[str] = None) -> dict:
    """Preview unless approved_key matches. A local receipt plus Telegram random_id prevents duplicate retry sends."""
    entity = source.entity_of(profile.channel)
    source.require_publish_channel(entity)
    plain, entities, count = prepare(note, profile, source)
    peer = str(source.peer_id(entity))
    key = publication_key(note, peer, plain, entities, profile)
    result = {
        "preview": plain, "custom_emoji_count": count, "approval_key": key,
        "channel": profile.channel, "channel_title": getattr(entity, "title", profile.channel),
        "published_folder": profile.published_folder, "mark_published": profile.mark_published,
    }
    if approved_key is None:
        return result
    if approved_key != key:
        raise ValueError("The post or destination changed after preview. Preview it again before publishing.")
    receipt_key = hashlib.sha256(json.dumps([str(note.resolve()), peer], ensure_ascii=False).encode()).hexdigest()
    receipt_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(receipt_db), timeout=60) as db:
        db.execute("CREATE TABLE IF NOT EXISTS published (key TEXT PRIMARY KEY, receipt TEXT NOT NULL)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT receipt FROM published WHERE key = ?", (receipt_key,)).fetchone()
        if row:
            return {**result, **json.loads(row[0]), "already_published": True}
        random_id = int.from_bytes(bytes.fromhex(receipt_key[:16]), "big", signed=True) or 1
        receipt = source.publish_message(entity, plain, entities, profile.link_preview, random_id)
        db.execute("INSERT INTO published VALUES (?, ?)", (receipt_key, json.dumps(receipt)))
        return {**result, **receipt, "already_published": False}
