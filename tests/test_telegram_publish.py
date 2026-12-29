from types import SimpleNamespace

import pytest

from versline.services.telegram_publish import PublishProfile, prepare, publish_note


class FakeSource:
    def __init__(self):
        self.calls = []

    def entity_of(self, ref):
        return SimpleNamespace(title=ref)

    def require_publish_channel(self, entity):
        pass

    def peer_id(self, entity):
        return -100123

    def custom_emoji_documents(self, ids):
        return {1: "🔶", 2: "1️⃣"}

    def publish_message(self, entity, plain, entities, link_preview, random_id):
        self.calls.append((plain, entities, random_id))
        return {"message_id": 55, "url": "https://t.me/example/55", "date": "2026-12-19T09:00:00+00:00"}


def profile():
    return PublishProfile("@example", "Post", {"seal.gif": 1, "foot.gif": 2}, None, True, False)


def test_note_preview_and_custom_emoji_entities(tmp_path):
    note = tmp_path / "post.md"
    note.write_text("---\nstatus: draft\n---\n# Metadata\n%% hidden %%\n## Post\n"
                    "![[seal.gif|24]] **متن** ![[foot.gif|18]]\n## Private\nsecret", encoding="utf-8")
    plain, entities, count = prepare(note, profile(), FakeSource())
    assert plain == "🔶 متن 1️⃣"
    assert count == 2
    assert [(e.offset, e.length, e.document_id) for e in entities if hasattr(e, "document_id")] == [(0, 2, 1), (7, 3, 2)]


def test_preview_is_required_and_retry_is_idempotent(tmp_path):
    note = tmp_path / "post.md"
    note.write_text("## Post\n![[seal.gif|24]] hello", encoding="utf-8")
    source = FakeSource()
    db = tmp_path / "receipts.db"
    preview = publish_note(source, note, profile(), db)
    assert not source.calls and not db.exists()
    with pytest.raises(ValueError, match="changed"):
        publish_note(source, note, profile(), db, "incorrect")
    receipt = publish_note(source, note, profile(), db, preview["approval_key"])
    assert receipt["message_id"] == 55
    assert not receipt["already_published"]
    repeat = publish_note(source, note, profile(), db, preview["approval_key"])
    assert repeat["already_published"] and len(source.calls) == 1
    note.write_text("## Post\n![[seal.gif|24]] changed", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        publish_note(source, note, profile(), db, preview["approval_key"])
    new_preview = publish_note(source, note, profile(), db)
    assert publish_note(source, note, profile(), db, new_preview["approval_key"])["already_published"]
    assert len(source.calls) == 1


def test_unmapped_embed_blocks_publication(tmp_path):
    note = tmp_path / "post.md"
    note.write_text("## Post\n![[unknown.gif|24]]", encoding="utf-8")
    with pytest.raises(ValueError, match="No custom emoji mapping"):
        prepare(note, profile(), FakeSource())
