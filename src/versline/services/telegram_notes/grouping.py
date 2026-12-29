"""Which messages of a notes inbox make one note.

Two layers decide it. First the explicit signs a user can leave in Telegram, which always win:

* an album stays together;
* a reply joins the message it replies to, and when that message is already in a written note, the reply is added
  to that note;
* a message starting with ``+`` or «ادامه» joins the message before it;
* a message that is only a separator (``---``, ``—``, ``***``, ``/``) ends a run of messages; it is not a note itself;
* ``#جدا`` keeps a message (with its album and replies) in a note of its own.

Then the model groups what is left by meaning: pages of one book and the comment about them, a thought that stands
on its own, a link with its explanation. Its answer is checked (every message in exactly one note) and bent to the
explicit signs. Without a model, or when its answer can't be used, messages closer than 30 minutes are put together.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

from loguru import logger

from versline.core.prompts import load_prompt

PROMPT = "telegram_notes_group_prompt.md"
GAP = timedelta(minutes=30)
ALONE_TAG = "#جدا"
_SEPARATOR_RE = re.compile(r"^\s*(-{3,}|[—–]+|\*{3,}|_{3,}|/{1,2})\s*$")
_CONTINUE_RE = re.compile(r"^\s*(\+|ادامه(?=[\s:.…،]|$))")
_TITLE_JUNK_RE = re.compile(r"[#*_`>\[\]|]+")
_FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def is_separator(rec: dict) -> bool:
    return rec["kind"] == "text" and bool(_SEPARATOR_RE.match(rec["text"] or ""))


def continues_previous(rec: dict) -> bool:
    return bool(_CONTINUE_RE.match(rec["text"] or ""))


def wants_alone(rec: dict) -> bool:
    return ALONE_TAG in (rec["text"] or "")


def default_role(rec: dict) -> str:
    """'source' for quoted material (forwarded from someone else), 'comment' for the user's own words."""
    return "source" if rec.get("forwarded_from") else "comment"


def _date(rec: dict) -> datetime:
    return datetime.fromisoformat(rec["date"])


# ---------- explicit signs ----------

class Unit:
    """Messages that must stay together, with what the user asked for them."""

    def __init__(self, ids: List[int], segment: int):
        self.ids = sorted(ids)
        self.segment = segment  # separators passed before the unit's first message
        self.alone = False
        self.append_to: Optional[str] = None


def hard_units(records: List[dict], note_of: Callable[[int], Optional[str]]) -> tuple:
    """(units in message order, ids of separator messages)."""
    ordered = sorted(records, key=lambda r: r["id"])
    by_id = {r["id"]: r for r in ordered}
    separators = [r["id"] for r in ordered if is_separator(r)]
    parent = {r["id"]: r["id"] for r in ordered if r["id"] not in separators}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    albums: Dict[str, int] = {}
    previous: Optional[int] = None
    forced: Dict[int, str] = {}
    for rec in ordered:
        mid = rec["id"]
        if mid not in parent:
            continue
        if rec.get("album"):
            if rec["album"] in albums:
                union(albums[rec["album"]], mid)
            else:
                albums[rec["album"]] = mid
        target = rec.get("reply_to")
        if target and target in parent:
            union(target, mid)
        elif target and note_of(target):
            forced[mid] = note_of(target)
        if previous is not None and continues_previous(rec) and not rec.get("album"):
            union(previous, mid)
        previous = mid

    groups: Dict[int, List[int]] = {}
    for mid in parent:
        groups.setdefault(find(mid), []).append(mid)
    units = []
    for ids in sorted(groups.values(), key=min):
        unit = Unit(ids, segment=sum(1 for s in separators if s < min(ids)))
        unit.alone = any(wants_alone(by_id[i]) for i in ids)
        unit.append_to = next((forced[i] for i in unit.ids if i in forced), None)
        units.append(unit)
    return units, separators


# ---------- titles ----------

def _clean_line(text: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [label](url) → label
    text = _TITLE_JUNK_RE.sub(" ", text.replace(ALONE_TAG, " "))
    text = re.sub(r"https?://\S+", " ", text)
    text = re.sub(r"^\s*(\+|ادامه)\s*", "", text)
    return " ".join(text.split())


def fallback_title(records: List[dict]) -> str:
    for rec in records:
        if rec["kind"] == "text" or rec["text"]:
            line = _clean_line((rec["text"] or "").strip().split("\n", 1)[0])
            if len(line) >= 3:
                return line if len(line) <= 70 else line[:70].rsplit(" ", 1)[0] + "…"
    for rec in records:
        if rec.get("file_name"):
            stem = Path(rec["file_name"]).stem.replace("_", " ").strip()
            if stem:
                return stem[:70]
    from versline.services.channel_archive.discussion import shamsi_datetime

    return f"یادداشت {shamsi_datetime(_date(records[0])).translate(_FA_DIGITS)}" if records else "یادداشت"


# ---------- the plan ----------

def _note(key: str, title: str, ids: List[int], by_id: Dict[int, dict], sources: Set[int] = frozenset(),
          append_to: Optional[str] = None, tags: Optional[List[str]] = None) -> dict:
    ids = sorted(ids)
    roles = {str(i): ("source" if i in sources else default_role(by_id[i])) for i in ids}
    return {"key": key, "title": title.strip() or fallback_title([by_id[i] for i in ids]), "message_ids": ids,
            "roles": roles, "append_to": append_to, "related": [], "tags": list(tags or [])}


def _gap_grouping(units: List[Unit], by_id: Dict[int, dict]) -> List[List[Unit]]:
    groups: List[List[Unit]] = []
    for unit in units:
        if groups:
            last = groups[-1][-1]
            close = _date(by_id[unit.ids[0]]) - _date(by_id[last.ids[-1]]) <= GAP
            if close and not unit.alone and not last.alone and unit.segment == last.segment \
                    and unit.append_to == last.append_to:
                groups[-1].append(unit)
                continue
        groups.append([unit])
    return groups


def _split_by_rules(units: List[Unit]) -> List[List[Unit]]:
    """A proposed group, cut where the explicit signs say it can't stay together."""
    alone = [[u] for u in units if u.alone]
    rest = [u for u in units if not u.alone]
    parts: Dict[tuple, List[Unit]] = {}
    for unit in rest:
        parts.setdefault((unit.segment, unit.append_to or ""), []).append(unit)
    return sorted([*parts.values(), *alone], key=lambda group: group[0].ids[0])


def _llm_payload(records: List[dict], units: List[Unit], recent: List[dict], preview: int) -> str:
    unit_of = {i: n for n, unit in enumerate(units, 1) for i in unit.ids}
    rows = []
    for rec in sorted(records, key=lambda r: r["id"]):
        if rec["id"] not in unit_of:
            continue
        row: Dict[str, Any] = {"id": rec["id"], "time": _date(rec).strftime("%Y-%m-%d %H:%M"), "kind": rec["kind"],
                               "unit": unit_of[rec["id"]]}
        for key in ("file_name", "forwarded_from", "reply_to"):
            if rec.get(key):
                row[key] = rec[key]
        if rec["text"]:
            row["text"] = rec["text"][:preview]
        extracted = rec.get("extracted") or ""
        if extracted:
            row["file_text"] = extracted if len(extracted) <= preview * 2 else \
                f"{extracted[:preview]} […] {extracted[-preview // 2:]}"
        rows.append(row)
    return json.dumps({"messages": rows, "recent_notes": recent}, ensure_ascii=False, indent=1)


def _ask_llm(llm, records, units, recent) -> Optional[dict]:
    from versline.services.audio_points import parse_json
    from versline.services.harnesses import HarnessError

    prompt = load_prompt(PROMPT).replace("{payload}", _llm_payload(records, units, recent, preview=500))
    try:
        data = parse_json(llm.generate(prompt))
    except HarnessError:
        raise
    except Exception as exc:
        logger.warning(f"The model could not group the messages; grouping them by time instead: {exc}")
        return None
    return data if isinstance(data.get("notes"), list) else None


def propose(records: List[dict], note_of: Callable[[int], Optional[str]], llm=None,
            recent: Optional[List[dict]] = None, first_key: int = 1) -> dict:
    """The plan for these records: {'notes': [...], 'ignored': [ids]}."""
    by_id = {r["id"]: r for r in records}
    units, separators = hard_units(records, note_of)
    recent = recent or []
    known_paths = {n["path"] for n in recent}
    answer = _ask_llm(llm, records, units, recent) if llm is not None and units else None

    groups: List[tuple] = []  # (units, title, sources, append_to, tags, llm index)
    ignored: List[int] = list(separators)
    if answer is not None:
        unit_of = {i: unit for unit in units for i in unit.ids}
        assigned: Dict[int, int] = {}  # id(unit) → llm note index
        llm_notes = [n for n in answer["notes"] if isinstance(n, dict)]
        votes: Dict[int, Dict[int, int]] = {}
        for index, note in enumerate(llm_notes):
            for raw in note.get("messages") or []:
                try:
                    unit = unit_of.get(int(raw))
                except (TypeError, ValueError):
                    continue
                if unit is not None:
                    votes.setdefault(id(unit), {}).setdefault(index, 0)
                    votes[id(unit)][index] += 1
        for unit in units:
            if id(unit) in votes:
                tally = votes[id(unit)]
                assigned[id(unit)] = max(tally, key=lambda i: (tally[i], -i))
        llm_ignored = {int(i) for i in answer.get("ignored") or [] if str(i).lstrip("-").isdigit()}
        for index, note in enumerate(llm_notes):
            members = [u for u in units if assigned.get(id(u)) == index]
            members_kept = [u for u in members if not (set(u.ids) <= llm_ignored)]
            ignored += [i for u in members if u not in members_kept for i in u.ids]
            if not members_kept:
                continue
            sources = {int(i) for i in note.get("sources") or [] if str(i).lstrip("-").isdigit()}
            append_to = note.get("append_to") if note.get("append_to") in known_paths else None
            tags = [str(t).strip().lstrip("#").replace(" ", "_") for t in note.get("tags") or [] if str(t).strip()]
            for n, part in enumerate(_split_by_rules(members_kept)):
                title = str(note.get("title") or "").strip() if n == 0 else ""
                groups.append((part, title, sources, part[0].append_to or (append_to if n == 0 else None), tags, index))
        for unit in units:
            if id(unit) not in assigned and not set(unit.ids) <= llm_ignored:
                groups.append(([unit], "", set(), unit.append_to, [], None))
            elif id(unit) not in assigned:
                ignored += unit.ids
    else:
        llm_notes = []
        for part in _gap_grouping(units, by_id):
            groups.append((part, "", set(), part[0].append_to, [], None))

    groups.sort(key=lambda g: g[0][0].ids[0])
    notes: List[dict] = []
    first_part: Dict[int, dict] = {}  # llm note index → the note made from its first part
    for number, (part, title, sources, append_to, tags, index) in enumerate(groups, first_key):
        note = _note(f"n{number}", title, [i for unit in part for i in unit.ids], by_id, sources, append_to, tags)
        notes.append(note)
        if index is not None:
            first_part.setdefault(index, note)
    for index, note in first_part.items():
        for raw in llm_notes[index].get("related") or []:  # 1-based numbers of the model's notes
            try:
                other = first_part.get(int(raw) - 1)
            except (TypeError, ValueError):
                continue
            if other is not None and other is not note and other["key"] not in note["related"]:
                note["related"].append(other["key"])
    return {"notes": notes, "ignored": sorted(set(ignored))}


# ---------- an edited plan ----------

def normalize(plan: dict, records: List[dict]) -> dict:
    """A plan sent back after review, made safe to write: known ids only, each in one place, notes in order."""
    by_id = {r["id"]: r for r in records}
    seen: Set[int] = set()
    notes = []
    for raw in plan.get("notes") or []:
        ids = []
        for value in raw.get("message_ids") or []:
            try:
                mid = int(value)
            except (TypeError, ValueError):
                continue
            if mid in by_id and mid not in seen:
                seen.add(mid)
                ids.append(mid)
        if not ids:
            continue
        roles = raw.get("roles") or {}
        note = _note(str(raw.get("key") or f"n{len(notes) + 1}"), str(raw.get("title") or ""), ids, by_id,
                     append_to=(str(raw["append_to"]).strip() or None) if raw.get("append_to") else None,
                     tags=[str(t).strip().lstrip("#") for t in raw.get("tags") or [] if str(t).strip()])
        note["roles"] = {str(i): roles.get(str(i)) if roles.get(str(i)) in ("source", "comment")
                         else note["roles"][str(i)] for i in note["message_ids"]}
        note["related"] = [str(k) for k in raw.get("related") or []]
        notes.append(note)
    keys = {n["key"] for n in notes}
    for note in notes:
        note["related"] = [k for k in note["related"] if k in keys and k != note["key"]]
    ignored = sorted(set(by_id) - seen)
    notes.sort(key=lambda n: n["message_ids"][0])
    return {"notes": notes, "ignored": ignored}
