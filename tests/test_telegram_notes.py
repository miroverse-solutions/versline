import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from versline.services.channel_archive.documents import DocResult
from versline.services.channel_archive.models import MediaItem
from versline.services.telegram_notes import NotesInbox, NotesOptions, draft_view
from versline.services.telegram_notes.grouping import hard_units, normalize, propose
from versline.services.telegram_notes.store import DRAFT_NAME, STATE_NAME

T0 = datetime(2026, 12, 5, 9, 23, tzinfo=timezone.utc)
BOOK = "کتاب_آداب_مطالعه_فصل_سوم.pdf"


def msg(id, text="", minutes=0, kind=None, file_name=None, reply_to=None, album=None, forward=None):
    return SimpleNamespace(id=id, message=text, date=T0 + timedelta(minutes=minutes), out=True, action=None,
                           reply_to_msg_id=reply_to, grouped_id=album, forward=forward, kind=kind,
                           file_name=file_name, sticker=None, gif=None)


def rec(id, text="", minutes=0, kind="text", **extra):
    base = {"id": id, "date": (T0 + timedelta(minutes=minutes)).isoformat(), "kind": kind, "file_name": None,
            "size": None, "text": text, "extracted": "", "reply_to": None, "album": None, "forwarded_from": None,
            "error": None}
    base.update(extra)
    return base


class FakeSource:
    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}
        self.entity = SimpleNamespace(id=777, username=None, title="صندوق نکته‌ها")
        self.sent = []
        self.downloads = []

    def add(self, *messages):
        self.messages.update({m.id: m for m in messages})

    def entity_of(self, ref):
        return self.entity

    def peer_id(self, entity):
        return 777

    def messages_after(self, entity, after_id=0, since=None, limit=None):
        return [m for i, m in sorted(self.messages.items()) if i > after_id]

    @staticmethod
    def _media_item(m):
        if m.kind is None:
            return None
        return MediaItem(kind=m.kind, file_name=m.file_name, size=1000, source_ref=m)

    def download_message(self, m, dest_dir, stem):
        self.downloads.append(m.id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = dest_dir / f"{stem}{Path(m.file_name or 'x.jpg').suffix}"
        path.write_bytes(b"file")
        return path

    def send(self, entity, text, parse_mode=None, file=None, link_preview=True, reply_to=None):
        self.sent.append({"text": text, "reply_to": reply_to})
        return {"id": 9000 + len(self.sent)}


class FakeLLM:
    """Answers the grouping prompt with a preset reply (or junk)."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply, ensure_ascii=False)


def fake_convert(path, ext=None, ocr=None, temp_dir=None):
    return DocResult(text=f"%% صفحه ۱ %%\n\nمتن صفحه‌ی {path.stem}", converter="pymupdf", pages=1)


SCREENSHOT = [
    *(msg(i, minutes=i, kind="document", file_name=BOOK) for i in range(1, 6)),
    msg(6, "خلاصه‌ی خوبی از فصل سوم درباره‌ی آداب مطالعه", minutes=8),
    msg(7, "به نظرم این روش برای متن‌های دشوار کافی نیست", minutes=16),
]
SCREENSHOT_REPLY = {"notes": [
    {"title": "آداب مطالعه در فصل سوم", "messages": [1, 2, 3, 4, 5, 6], "sources": [], "append_to": None,
     "related": [], "tags": ["مطالعه"]},
    {"title": "مطالعه‌ی متن‌های دشوار", "messages": [7], "sources": [], "append_to": None, "related": [1],
     "tags": []},
], "ignored": []}


class InboxTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "vault" / "Notes"
        self.options = NotesOptions(output_dir=self.out, temp_dir=Path(self.tmp.name) / "temp")
        patcher = mock.patch("versline.services.telegram_notes.collect.convert_document", side_effect=fake_convert)
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def inbox(self, source, reply):
        return NotesInbox(source, FakeLLM(reply), None, self.options)


class ScreenshotTests(InboxTestCase):
    def test_pages_and_comment_make_one_note_and_the_thought_another(self):
        source = FakeSource(SCREENSHOT)
        inbox = self.inbox(source, SCREENSHOT_REPLY)
        draft = inbox.propose("نکات")
        self.assertTrue((self.out / DRAFT_NAME).is_file())
        self.assertEqual([n["message_ids"] for n in draft["plan"]["notes"]], [[1, 2, 3, 4, 5, 6], [7]])
        self.assertEqual(draft["plan"]["notes"][1]["related"], ["n1"])

        result = inbox.write(draft["id"], draft["plan"])
        self.assertEqual((result.written, result.appended), (2, 0))
        first = (self.out / "آداب مطالعه در فصل سوم.md").read_text(encoding="utf-8")
        self.assertIn("type: \"telegram-note\"", first)
        self.assertIn("message_ids: [1, 2, 3, 4, 5, 6]", first)
        self.assertIn("tags: [\"مطالعه\"]", first)
        self.assertIn("## کتاب آداب مطالعه فصل سوم", first)
        self.assertEqual(first.count("## کتاب آداب"), 1)  # five pages, one section
        self.assertIn("متن صفحه‌ی m5", first)
        self.assertNotIn("%% صفحه", first)
        self.assertLess(first.index("خلاصه‌ی خوبی"), first.index("## کتاب"))  # the user's words first
        second = (self.out / "مطالعه‌ی متن‌های دشوار.md").read_text(encoding="utf-8")
        self.assertIn("مرتبط: [[آداب مطالعه در فصل سوم]]", second)

        self.assertFalse((self.out / DRAFT_NAME).exists())
        state = json.loads((self.out / STATE_NAME).read_text(encoding="utf-8"))["chats"]["777"]
        self.assertEqual(state["last_id"], 7)
        self.assertEqual(state["notes"]["7"], "مطالعه‌ی متن‌های دشوار.md")

        again = self.inbox(source, SCREENSHOT_REPLY).propose("نکات")
        self.assertEqual(again["messages"], [])

    def test_prompt_carries_previews_and_units(self):
        source = FakeSource(SCREENSHOT)
        llm = FakeLLM(SCREENSHOT_REPLY)
        NotesInbox(source, llm, None, self.options).propose("نکات")
        payload = llm.prompts[0]
        self.assertIn("متن صفحه‌ی m1", payload)
        self.assertIn('"unit": 7', payload)
        self.assertNotIn("{payload}", payload)


class OpenDraftTests(InboxTestCase):
    def test_open_draft_is_reopened_with_newer_messages_added(self):
        source = FakeSource(SCREENSHOT[:6])
        reply = {"notes": [{"title": "آداب مطالعه", "messages": [1, 2, 3, 4, 5, 6]}]}
        first = self.inbox(source, reply).propose("نکات")
        self.assertEqual(len(source.downloads), 5)

        source.add(msg(7, "یک فکر تازه", minutes=300), msg(8, "پاسخ به صفحه‌ی اول", minutes=301, reply_to=2))
        second = self.inbox(source, {"notes": [{"title": "فکر تازه", "messages": [7]},
                                               {"title": "پاسخ", "messages": [8]}]}).propose("نکات")
        self.assertEqual(second["id"], first["id"])
        self.assertEqual(len(source.downloads), 5)  # old pages not downloaded again
        self.assertEqual([n["message_ids"] for n in second["plan"]["notes"]], [[1, 2, 3, 4, 5, 6, 8], [7]])
        self.assertEqual(second["plan"]["notes"][1]["key"], "n2")

    def test_reread_discards_the_draft(self):
        source = FakeSource(SCREENSHOT[:2])
        first = self.inbox(source, {"notes": []}).propose("نکات")
        self.options.reread = True
        second = self.inbox(source, {"notes": []}).propose("نکات")
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual(len(second["messages"]), 2)

    def test_discard_marks_messages_handled(self):
        source = FakeSource(SCREENSHOT)
        inbox = self.inbox(source, SCREENSHOT_REPLY)
        draft = inbox.propose("نکات")
        result = inbox.write(draft["id"], {"notes": []})
        self.assertEqual((result.written, result.ignored), (0, 7))
        self.assertEqual(list(self.out.glob("*.md")), [])
        self.assertEqual(self.inbox(source, SCREENSHOT_REPLY).propose("نکات")["messages"], [])

    def test_bots_own_replies_and_stickers_are_skipped(self):
        sticker = msg(2, kind="document", file_name="sticker.webp")
        sticker.sticker = object()
        source = FakeSource([msg(1, "🤖 → یادداشت"), sticker])
        draft = self.inbox(source, {"notes": []}).propose("نکات")
        self.assertEqual(draft["messages"], [])
        self.assertFalse((self.out / DRAFT_NAME).exists())
        state = json.loads((self.out / STATE_NAME).read_text(encoding="utf-8"))["chats"]["777"]
        self.assertEqual(state["last_id"], 2)


class AppendTests(InboxTestCase):
    def test_reply_to_a_written_message_is_added_to_its_note(self):
        source = FakeSource(SCREENSHOT)
        inbox = self.inbox(source, SCREENSHOT_REPLY)
        draft = inbox.propose("نکات")
        inbox.write(draft["id"], draft["plan"])

        source.add(msg(8, "نکته‌ی تکمیلی درباره‌ی همین صفحه", minutes=600, reply_to=3))
        inbox = self.inbox(source, {"notes": [{"title": "چیز دیگری", "messages": [8]}]})
        draft = inbox.propose("نکات")
        self.assertEqual(draft["plan"]["notes"][0]["append_to"], "آداب مطالعه در فصل سوم.md")
        result = inbox.write(draft["id"], draft["plan"])
        self.assertEqual((result.written, result.appended), (0, 1))
        text = (self.out / "آداب مطالعه در فصل سوم.md").read_text(encoding="utf-8")
        self.assertIn("## افزوده ۱۴۰۵-۰۹-۱۴", text)
        self.assertTrue(text.rstrip().endswith("نکته‌ی تکمیلی درباره‌ی همین صفحه"))

    def test_model_may_append_only_to_known_notes(self):
        records = [rec(1, "ادامه‌ی فصل چهارم")]
        recent = [{"title": "آداب مطالعه", "path": "آداب مطالعه.md"}]
        known = propose(records, lambda i: None, FakeLLM({"notes": [{"title": "x", "messages": [1],
                                                                     "append_to": "آداب مطالعه.md"}]}), recent)
        self.assertEqual(known["notes"][0]["append_to"], "آداب مطالعه.md")
        unknown = propose(records, lambda i: None, FakeLLM({"notes": [{"title": "x", "messages": [1],
                                                                       "append_to": "../secret.md"}]}), recent)
        self.assertIsNone(unknown["notes"][0]["append_to"])


class HintTests(unittest.TestCase):
    def test_explicit_signs_override_the_model(self):
        records = [
            rec(1, kind="photo", album="a", extracted="صفحه ۱"),
            rec(2, kind="photo", album="a", extracted="صفحه ۲"),
            rec(3, "توضیح من"),
            rec(4, "---"),
            rec(5, "فکر بعد از جداکننده"),
            rec(6, "+ و ادامه‌اش"),
            rec(7, "این جداست #جدا"),
            rec(8, "پاسخ به ۳", reply_to=3),
        ]
        reply = {"notes": [{"title": "همه با هم", "messages": [1, 3, 5, 6, 7]}, {"title": "تنها", "messages": [2]}]}
        plan = propose(records, lambda i: None, FakeLLM(reply))
        groups = [n["message_ids"] for n in plan["notes"]]
        self.assertEqual(groups, [[1, 2, 3, 8], [5, 6], [7]])
        self.assertEqual(plan["ignored"], [4])
        self.assertEqual(plan["notes"][0]["title"], "همه با هم")

    def test_missing_message_gets_its_own_note(self):
        records = [rec(1, "اول"), rec(2, "دوم", minutes=1)]
        plan = propose(records, lambda i: None, FakeLLM({"notes": [{"title": "اول", "messages": [1]}]}))
        self.assertEqual([n["message_ids"] for n in plan["notes"]], [[1], [2]])
        self.assertEqual(plan["notes"][1]["title"], "دوم")

    def test_without_a_usable_answer_messages_are_grouped_by_time(self):
        records = [rec(1, "صبح"), rec(2, "ده دقیقه بعد", minutes=10), rec(3, "عصر", minutes=400)]
        plan = propose(records, lambda i: None, FakeLLM("not json at all"))
        self.assertEqual([n["message_ids"] for n in plan["notes"]], [[1, 2], [3]])

    def test_forwarded_text_is_a_source(self):
        plan = propose([rec(1, "متن نقل‌شده", forwarded_from="کانال")], lambda i: None, None)
        self.assertEqual(plan["notes"][0]["roles"], {"1": "source"})

    def test_units_follow_replies_and_albums(self):
        units, separators = hard_units([rec(1), rec(2, reply_to=1), rec(3, album="x"), rec(4, album="x")],
                                       lambda i: None)
        self.assertEqual([u.ids for u in units], [[1, 2], [3, 4]])
        self.assertEqual(separators, [])


class NormalizeTests(unittest.TestCase):
    def test_edited_plan_is_made_safe(self):
        records = [rec(1, "a"), rec(2, "b"), rec(3, "c")]
        plan = {"notes": [
            {"key": "n2", "title": "دوم", "message_ids": [3, 1, 99], "roles": {"1": "source", "3": "bogus"},
             "related": ["n1", "n9"]},
            {"key": "n1", "title": "", "message_ids": [1], "related": []},
        ]}
        fixed = normalize(plan, records)
        self.assertEqual([n["message_ids"] for n in fixed["notes"]], [[1, 3]])
        self.assertEqual(fixed["notes"][0]["roles"], {"1": "source", "3": "comment"})
        self.assertEqual(fixed["notes"][0]["related"], [])
        self.assertEqual(fixed["ignored"], [2])


class CaptionTests(InboxTestCase):
    def test_a_file_name_caption_names_the_source(self):
        source = FakeSource([msg(i, BOOK, minutes=i, kind="photo") for i in (1, 2)] + [msg(3, "نظر من", minutes=3)])
        inbox = self.inbox(source, {"notes": [{"title": "صفحه‌ها", "messages": [1, 2, 3]}]})
        draft = inbox.propose("نکات")
        self.assertEqual([(m["text"], m["file_name"]) for m in draft["messages"][:2]], [("", BOOK)] * 2)
        inbox.write(draft["id"], draft["plan"])
        text = (self.out / "صفحه‌ها.md").read_text(encoding="utf-8")
        self.assertEqual(text.count(BOOK), 1)  # only in the frontmatter's sources
        self.assertIn("## کتاب آداب مطالعه فصل سوم", text)
        self.assertLess(text.index("نظر من"), text.index("## کتاب"))


class WriteTests(InboxTestCase):
    def test_review_edits_are_written_and_titles_made_safe(self):
        source = FakeSource([msg(1, "اول", kind=None), msg(2, "دوم", minutes=1),
                             msg(3, minutes=2, kind="document", file_name="broken.pdf")])
        inbox = self.inbox(source, {"notes": [{"title": "x", "messages": [1, 2, 3]}]})
        with mock.patch("versline.services.telegram_notes.collect.convert_document",
                        side_effect=RuntimeError("bad pdf")):
            draft = inbox.propose("نکات")
        self.assertEqual(draft_view(draft)["messages"][2]["error"], "bad pdf")
        plan = {"notes": [{"key": "n1", "title": "عنوان: با/نویسه‌های [بد]", "message_ids": [1, 3]},
                          {"key": "n2", "title": "عنوان: با/نویسه‌های [بد]", "message_ids": [2]}]}
        result = inbox.write(draft["id"], plan, reply=True)
        names = sorted(p.name for p in result.outputs)
        self.assertEqual(names, ["عنوان با نویسه‌های بد (2).md", "عنوان با نویسه‌های بد.md"])
        text = (self.out / "عنوان با نویسه‌های بد.md").read_text(encoding="utf-8")
        self.assertIn("> [!warning] «broken.pdf» خوانده نشد", text)
        self.assertEqual([s["reply_to"] for s in source.sent], [1, 2])
        self.assertTrue(all(s["text"].startswith("🤖") for s in source.sent))

    def test_unknown_draft_is_refused(self):
        with self.assertRaises(ValueError):
            NotesInbox(None, None, None, self.options).write("nope", {"notes": []})


if __name__ == "__main__":
    unittest.main()
