import json
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from versline.commands import audio_index as command, transcribe
from versline.services import audio_index as service
from versline.services.audio_index import generate_index, render
from versline.services.timed_input import from_data, read_timed
from versline.services.transcription import AudioTranscriber

TALK = "صاحب یعنی همراه و رفیق"
TITLE = "معنای «صاحب»: همراه و رفیق"
DATA = {"text": TALK, "segments": [{"start": 1032.95, "end": 1036, "text": TALK}],
        "timestamp_method": "api_native_verbose_json"}


def topic(i=1, anchor=TALK, title=TITLE, **fields):
    return dict(id=i, anchor=anchor, title=title, **fields)


def response(*items):
    return json.dumps({"entries": items}, ensure_ascii=False)


def model(*responses):
    return Mock(generate=Mock(side_effect=responses))


@pytest.mark.parametrize("suffix,content", [
    (".srt", "1\n00:17:12,950 --> 00:17:16,000\nصاحب یعنی\nهمراه و رفیق\n"),
    (".vtt", "WEBVTT\n\nNOTE ignored\n\nspeaker\n17:12.950 --> 17:16.000 align:start\n<b>" + TALK + "</b>"),
    (".txt", "۱۷:۱۲٫۹۵ " + TALK),
    (".md", "---\ntitle: درس\n---\n- [17:12.95] " + TALK),
    (".md", "[00:17:12.95 تا 00:17:16] " + TALK),
    (".lrc", "[ti:lesson]\n[17:12.95]" + TALK),
    (".json", json.dumps(DATA)),
    (".json", json.dumps(DATA["segments"])),
    (".json", json.dumps({"chunks": [{"timestamp": [1032.95, 1036], "text": TALK}]})),
])
def test_consistent_times(tmp_path, suffix, content):
    path = tmp_path / ("test" + suffix)
    path.write_text(content, encoding="utf-8-sig")
    transcript = read_timed(path)
    assert transcript.segments[0]["start"] == 1032.95
    entries = generate_index(model(response(topic(start="6:00"))), transcript)
    assert render(entries) == f"17:12 {TITLE}.\n"


@pytest.mark.parametrize("shape", ["array", "words", "segments", "word_segments"])
def test_word_times_and_nested_whisperx(shape):
    words = [{"start": i / 2 + 10, "end": i / 2 + 10.5, "word": w}
             for i, w in enumerate(("خب دیگر " + TALK).split())]
    if shape == "array":
        data = words
    elif shape == "segments":
        data = {"segments": [{"start": 10, "end": 15, "text": "خب دیگر " + TALK,
                              "words": [{"word": "خب"}] + words}]}
    else:
        data = {shape: words}
    t = from_data(data)
    assert len(t.words) == len(words)
    assert generate_index(model(response(topic())), t)[0].start == 11


def test_nearby_topics_are_distinct_and_hour_is_formatted():
    segments = [{"start": t, "text": text} for t, text in [
        (2844, "پرهیز از مصاحبت با احمق"), (2850, "تفاوت احمق و مجنون"), (3645, "توسّل به اهل‌بیت")]]
    items = [topic(i, s["text"], s["text"]) for i, s in enumerate(segments, 1)]
    entries = generate_index(model(response(*reversed(items), items[0])), from_data(segments))
    assert render(entries, markdown=False) == (
        "47:24 پرهیز از مصاحبت با احمق.\n47:30 تفاوت احمق و مجنون.\n1:00:45 توسّل به اهل‌بیت.\n")


def test_evidence_is_verbatim_and_local():
    quote = "صُحْبَةُ الْأَحْمَقِ عَذَابُ الرُّوحِ"
    source = "تصنیف غررالحکم/ح۹۸۵۱"
    t = from_data([{"start": 2943, "text": "در روایت آمده " + quote}, {"start": 2948, "text": source}])
    answer = topic(1, "در روایت آمده", "عذاب روح", evidence=[{"quote": quote, "source": source}])
    bad = dict(answer, evidence=[{"quote": quote, "source": "الکافی/۳۷۶/۲"}])
    llm = model(response(bad), response(answer))
    assert render(generate_index(llm, t)) == f"49:03 عذاب روح «{quote}» ({source}).\n"
    assert "Copy source" in llm.generate.call_args.args[0]


@pytest.mark.parametrize("bad", ["broken", response(topic(99)), response(topic(anchor="متن ساختگی")),
                                 response(topic(evidence=[{"quote": "نقل ساختگی"}])),
                                 response(topic(title="سخن (الکافی/۵)")), response()])
def test_repair_only_once(bad):
    llm = model(bad, bad)
    with pytest.raises(ValueError, match="failed validation"):
        generate_index(llm, from_data(DATA))
    assert llm.generate.call_count == 2


@pytest.mark.parametrize("data", [
    {"text": "بدون زمان"}, [{"start": -1, "text": "test"}],
    [{"start": 9, "end": 3, "text": "test"}], [{"start": "1:90", "text": "test"}],
    [{"start": 23, "text": "test"}, {"start": 0, "text": "reset"}],
])
def test_invalid_times(data):
    with pytest.raises(ValueError):
        from_data(data)


def test_windows_resume_and_keep_context(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "WINDOW_CHARS", 1)
    t = from_data([{"start": i*10, "text": TALK} for i in range(2)])
    part = response(topic(), topic(2))
    interrupted = model(part, RuntimeError("lost"))
    with pytest.raises(RuntimeError):
        generate_index(interrupted, t, cache=tmp_path)
    llm = model(part)
    assert [e.start for e in generate_index(llm, t, cache=tmp_path)] == [0, 10]
    assert llm.generate.call_count == 1
    assert "[1] " + TALK in llm.generate.call_args.args[0]
    assert "[2] " + TALK in llm.generate.call_args.args[0]


def test_approximate_requires_opt_in_and_gaps_are_omitted():
    t = from_data(dict(DATA, timestamp_method="chunk_based",
                       skipped_ranges=[{"start": 0, "end": 4}],
                       segments=[{"start": 1, "text": "افتادگی"}] + DATA["segments"]))
    llm = model(response(topic()))
    with pytest.raises(ValueError, match="allow-approximate"):
        generate_index(llm, t)
    assert generate_index(llm, t, allow_approximate=True)[0].start == 1032.95
    assert "[1] افتادگی" not in llm.generate.call_args.args[0]


@pytest.fixture
def offline(tmp_path, monkeypatch):
    monkeypatch.setenv("VERSLINE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(command.settings.llm, "model", "text-model")
    monkeypatch.setattr(command, "print_cost_report", Mock())
    monkeypatch.setattr(transcribe, "print_cost_report", Mock())
    for method in ("process_file", "timestamp_text"):
        monkeypatch.setattr(AudioTranscriber, method, Mock(return_value=TALK if method == "process_file" else DATA))
    llm = model(response(topic()), response(topic()))
    monkeypatch.setattr(command, "TextLLM", Mock(return_value=llm))
    return llm


def test_cli_timed_files_batch_and_skip(tmp_path, offline):
    directory = tmp_path / "data"
    directory.mkdir()
    (directory / "a.txt").write_text("17:12 " + TALK, encoding="utf-8")
    (directory / "b.json").write_text(json.dumps(DATA), encoding="utf-8")
    (directory / "old_audio_index.md").write_text("ignored", encoding="utf-8")
    prompt = tmp_path / "custom.md"
    prompt.write_text("راهنمای خاص", encoding="utf-8")
    args = [str(directory), "--format", "txt", "--note", "تعریف‌ها", "--prompt-file", str(prompt)]
    runner = CliRunner()
    result = runner.invoke(command.app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    for stem in ("a", "b"):
        assert (directory / f"{stem}_audio_index.txt").read_text(encoding="utf-8") == "17:12 " + TITLE + ".\n"
    assert "تعریف‌ها" in offline.generate.call_args.args[0]
    assert "راهنمای خاص" in offline.generate.call_args.args[0]
    assert runner.invoke(command.app, args).exit_code == 0
    assert offline.generate.call_count == 1
    AudioTranscriber.process_file.assert_not_called()
    AudioTranscriber.timestamp_text.assert_not_called()


@pytest.mark.parametrize("timestamped", [True, False])
def test_transcribe_and_reuse(tmp_path, offline, timestamped):
    source = tmp_path / "talk.mp3"
    source.write_bytes(b"test")
    output = tmp_path / "name.md"
    args = [str(source), "--audio-index", "-o", str(output), "--index-model", "custom", "--index-note", "مفهوم"]
    if timestamped:
        args += ["--timestamped"]
    runner = CliRunner()
    result = runner.invoke(transcribe.app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert output.read_text(encoding="utf-8") == TALK
    if timestamped:
        assert json.loads(output.with_suffix(".json").read_text(encoding="utf-8"))["segments"] == DATA["segments"]
    assert command.TextLLM.call_args.kwargs["model"] == "custom"
    assert "مفهوم" in offline.generate.call_args.args[0]
    target = tmp_path / "name_audio_index.md"
    assert target.read_text(encoding="utf-8").startswith("17:12")
    target.unlink()
    assert runner.invoke(transcribe.app, args).exit_code == 0
    assert target.exists()
    assert runner.invoke(command.app, [str(source), "--force"]).exit_code == 0
    assert (tmp_path / "talk_audio_index.md").exists()
    AudioTranscriber.process_file.assert_called_once()
    AudioTranscriber.timestamp_text.assert_called_once()
    assert AudioTranscriber.timestamp_text.call_args.kwargs["native_timestamps_only"]


def test_timestamp_failure_preserves_transcription(tmp_path, offline):
    source = tmp_path / "a.mp3"
    source.write_bytes(b"media")
    output = tmp_path / "a.md"
    AudioTranscriber.timestamp_text.side_effect = RuntimeError("no timing")
    args = [str(source), "-o", str(output), "--audio-index"]
    assert CliRunner().invoke(transcribe.app, args).exit_code == 1
    assert output.read_text(encoding="utf-8") == TALK
    assert not (tmp_path / "a_audio_index.md").exists()
    offline.generate.assert_not_called()


def test_mcp_options(monkeypatch):
    from versline.mcp import server

    run = Mock()
    monkeypatch.setattr(server, "_versline_subprocess", run)
    server.audio_index("a.srt", format="txt")
    run.assert_called_with("audio-index", "a.srt", "--format", "txt")
    server.transcribe("a.mp3", audio_index=True, index_note="درس")
    run.assert_called_with("transcribe", "a.mp3", "--audio-index", "--index-note", "درس")


def test_native_clocks_and_original_phrases_stay_paired(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    transcriber = AudioTranscriber()
    raw = dict(DATA, source="api_native_verbose_json", segments_native=True)
    monkeypatch.setattr(transcriber, "_native_timestamps_chunked", Mock(return_value=raw))
    result = transcriber.timestamp_text("test.wav", "متن با ویرایش", timestamp_model="whisper-test",
                                        native_timestamps_only=True, keep_native_segments=True)
    assert result["segments"] == DATA["segments"]
    assert result["text"] == "متن با ویرایش"


def test_chunk_fallback_accounts_for_overlapping_audio(tmp_path, monkeypatch):
    from versline.services import media

    monkeypatch.chdir(tmp_path)
    transcriber = AudioTranscriber()
    monkeypatch.setattr(media, "split_audio_with_ffmpeg", Mock(return_value=["a", "b", "c"]))
    monkeypatch.setattr(transcriber, "transcribe_chunk_with_retry", Mock(return_value=TALK))
    data = transcriber.timestamp_text("a.wav", TALK * 10, timestamp_model="audio-test")
    assert [s["start"] for s in data["segments"]] == [0, 27, 54]
    assert from_data(data).approximate


def test_repeated_anchor_uses_indicated_phrase():
    words = [{"word": w, "start": offset + i / 2, "end": offset + (i + 1) / 2}
             for offset in [5, 50] for i, w in enumerate(TALK.split())]
    transcript = from_data({"words": words})
    assert generate_index(model(response(topic(2))), transcript)[0].start == 50


def test_transcribe_recovers_after_timestamp_failure(tmp_path, offline):
    source = tmp_path / "lesson.mp3"
    source.write_bytes(b"audio")
    target = tmp_path / "saved.json"
    AudioTranscriber.timestamp_text.side_effect = [RuntimeError("no timestamps"), DATA]
    args = [str(source), "--timestamped", "--audio-index", "-o", str(target)]
    runner = CliRunner()
    assert runner.invoke(transcribe.app, args).exit_code == 1
    assert not target.exists()
    assert target.with_suffix(".md").read_text(encoding="utf-8") == TALK
    assert runner.invoke(transcribe.app, args).exit_code == 0
    AudioTranscriber.process_file.assert_called_once()
    assert target.exists()
    assert (tmp_path / "saved_audio_index.md").exists()


def test_invalid_answer_does_not_replace_existing_index(tmp_path, offline):
    source = tmp_path / "input.json"
    source.write_text(json.dumps(DATA), encoding="utf-8")
    target = tmp_path / "existing.txt"
    target.write_text("edited index", encoding="utf-8")
    offline.generate.side_effect = ["invalid", "invalid"]
    result = CliRunner().invoke(command.app, [str(source), "-o", str(target), "--force"])
    assert result.exit_code == 1
    assert target.read_text(encoding="utf-8") == "edited index"
