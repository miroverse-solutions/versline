"""What a notes inbox remembers between runs: the state (where reading stopped, which message went into which note)
and the draft (messages read and the notes proposed for them, waiting for review).

Both live in the output folder, so a vault synced to another computer keeps them:

* ``.versline-notes.json``: per chat, ``last_id`` (newest message handled) and ``notes`` (message id → note path
  relative to the output folder, so a later reply to that message is added to the same note).
* ``.versline-notes-draft.json``: one pending draft per chat; a new run reopens it instead of reading again.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

STATE_NAME = ".versline-notes.json"
DRAFT_NAME = ".versline-notes-draft.json"


def _load(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


class NotesState:
    def __init__(self, out_dir: Path):
        self.path = Path(out_dir) / STATE_NAME
        self.data = _load(self.path)
        self.data.setdefault("version", 1)
        self.data.setdefault("chats", {})

    def chat(self, chat_id: int) -> dict:
        entry = self.data["chats"].setdefault(str(chat_id), {})
        entry.setdefault("last_id", 0)
        entry.setdefault("notes", {})
        return entry

    def note_of(self, chat_id: int, msg_id: int) -> Optional[str]:
        return self.chat(chat_id)["notes"].get(str(msg_id))

    def recent_notes(self, chat_id: int, out_dir: Path, count: int = 20) -> List[dict]:
        """The last notes written from this chat that still exist: [{'title', 'path'}], newest first."""
        seen: List[str] = []
        for _, rel in sorted(self.chat(chat_id)["notes"].items(), key=lambda kv: int(kv[0]), reverse=True):
            if rel not in seen and (Path(out_dir) / rel).is_file():
                seen.append(rel)
            if len(seen) >= count:
                break
        return [{"title": Path(rel).stem, "path": rel} for rel in seen]

    def save(self) -> None:
        _save(self.path, self.data)


class DraftStore:
    def __init__(self, out_dir: Path):
        self.path = Path(out_dir) / DRAFT_NAME

    def _all(self) -> dict:
        data = _load(self.path)
        data.setdefault("version", 1)
        data.setdefault("drafts", {})
        return data

    def get(self, chat_id: int) -> Optional[dict]:
        return self._all()["drafts"].get(str(chat_id))

    def find(self, draft_id: str) -> Optional[dict]:
        return next((d for d in self._all()["drafts"].values() if d.get("id") == draft_id), None)

    def put(self, draft: dict) -> None:
        data = self._all()
        data["drafts"][str(draft["chat_id"])] = draft
        _save(self.path, data)

    def drop(self, chat_id: int) -> None:
        data = self._all()
        if data["drafts"].pop(str(chat_id), None) is not None:
            if data["drafts"]:
                _save(self.path, data)
            else:
                self.path.unlink(missing_ok=True)


def new_draft(chat_id: int, chat_title: str, link_base: Optional[str]) -> Dict[str, Any]:
    return {
        "id": uuid.uuid4().hex[:12],
        "chat_id": chat_id,
        "chat_title": chat_title,
        "link_base": link_base,  # https://t.me/<name>/ for linkable chats, else None
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "newest_id": 0,
        "messages": [],
        "plan": {"notes": [], "ignored": []},
    }
