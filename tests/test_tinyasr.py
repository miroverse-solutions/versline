import gzip
import io
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from versline.commands import transcribe
from versline.config import LLMSettings, TranscriptionSettings, settings
from versline.services import tinyasr
from versline.services._tinyasr_native import unpack
from versline.services.timed_input import from_data
from versline.services.transcription import AudioTranscriber


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VERSLINE_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(settings, "llm", LLMSettings.model_construct(model="text-model", api_key=None))
    monkeypatch.setattr(
        settings, "transcription", TranscriptionSettings.model_construct(tinyasr_home=tmp_path)
    )
    monkeypatch.setattr(settings, "output_directory", tmp_path / "output")
    monkeypatch.setattr(transcribe, "print_cost_report", Mock())
    Path("talk.wav").write_bytes(b"media")


def example():
    return tinyasr._format(
        [
            {"start": 0.25, "end": 1.0, "language": "fa", "word": "سلام"},
            {"start": 1.1, "end": 2.0, "language": "en", "word": "Hello"},
        ],
        3,
        ["fa", "en"],
    )


def test_blocks_keep_all_samples_and_split_at_pause():
    import numpy as np

    pcm = np.repeat(np.array([0.2, 0, 0.3, 0.4], dtype=np.float32), [32000, 6400, 120000, 1]).tobytes()
    blocks = list(tinyasr._blocks(io.BytesIO(pcm), True))
    assert len(blocks[0]) == 35200 * 4
    assert b"".join(blocks) == pcm


def test_switch_flushes_last_word_and_preserves_silence():
    engine = Mock()
    engine.detect.side_effect = [("fa", 0.98), (None, 0), ("ar", 0.99), ("fa", 0.99)]
    engine.feed.side_effect = lambda pcm: [] if pcm else [{"text": "test", "start": 0.2, "end": 0.8}]
    blocks = [bytes(tinyasr.BYTES_PER_SECOND)] * 4
    words, duration = tinyasr._recognize(engine, blocks, ["fa", "ar"], Mock())
    assert duration == 4
    assert [w["start"] for w in words] == [0.2, 2.2, 3.2]
    assert [w["language"] for w in words] == ["fa", "ar", "fa"]
    assert engine.start.call_count == 3
    assert len(tinyasr._format(words, duration, ["fa", "ar"])["segments"]) == 3


def test_uncertain_guess_does_not_interrupt_speech():
    engine = Mock()
    engine.detect.side_effect = [("ar", 0.9), ("fa", 0.01), ("ar", 0.8)]
    assert [lang for _, lang in tinyasr._classified(engine, [b"a", b"b", b"c"], ["fa", "ar"])] == ["ar"] * 3


def test_one_language_skips_lid_and_respects_join():
    engine = Mock()
    engine.feed.side_effect = [
        [{"text": "سلام", "start": 0.1, "end": 0.5}],
        [{"text": "!", "start": 0.5, "end": 0.6, "join": True}],
    ]
    words, duration = tinyasr._recognize(engine, [bytes(64000)], ["fa"], Mock())
    data = tinyasr._format(words, duration, ["fa"])
    assert data["text"] == data["segments"][0]["text"] == "سلام!"
    assert from_data(data).words == words
    engine.detect.assert_not_called()


def test_silent_file_and_invalid_word_times_fail():
    with pytest.raises(RuntimeError, match="no speech"):
        tinyasr._format([], 5, ["fa"])
    engine = Mock()
    engine.feed.return_value = [{"text": "x", "start": 0.6, "end": 0.5}]
    with pytest.raises(RuntimeError, match="word times"):
        tinyasr._recognize(engine, [bytes(64000)], ["fa"], Mock())


def test_local_cli_always_saves_pair_and_reuses_json(monkeypatch):
    local = Mock(return_value=example())
    monkeypatch.setattr(tinyasr, "transcribe", local)
    monkeypatch.setattr(AudioTranscriber, "_process_file_internal", Mock(side_effect=AssertionError))
    monkeypatch.setattr(AudioTranscriber, "timestamp_text", Mock(side_effect=AssertionError))
    args = ["talk.wav", "--model", "TelegramMessenger/TinyASR", "--languages", "fa,en", "-o", "out.md"]
    runner = CliRunner()
    assert runner.invoke(transcribe.app, args).exit_code == 0
    assert Path("out.md").read_text(encoding="utf-8") == "سلام Hello"
    data = json.loads(Path("out.json").read_text(encoding="utf-8"))
    assert data["words"] == example()["words"]
    Path("out.md").unlink()
    assert runner.invoke(transcribe.app, args).exit_code == 0
    assert Path("out.md").is_file()
    local.assert_called_once()
    assert runner.invoke(transcribe.app, args + ["--force"]).exit_code == 0
    assert local.call_count == 2


def test_hybrid_retains_original_text_and_raw_words(monkeypatch):
    result = example()
    monkeypatch.setattr(tinyasr, "transcribe", Mock(return_value=result))
    t = AudioTranscriber()
    t._process_file_internal = Mock(return_value="سلام Hello!")
    t._native_timestamps_chunked = Mock(side_effect=AssertionError)
    out = t.process_file("talk.wav", timestamped=True, timestamp_model="tinyasr", reuse_transcript=True)
    assert out["text"] == "سلام Hello!"
    assert out["words"] == result["words"]
    assert t._process_file_internal.call_args.kwargs["reuse_only"]
    assert out["timestamp_method"] == "tinyasr_native"
    assert (
        t.timestamp_text("talk.wav", "edited", timestamp_model="tinyasr", keep_native_segments=True)[
            "segments"
        ]
        == result["segments"]
    )


def test_errors_do_not_fall_back_to_network(monkeypatch):
    t = AudioTranscriber()
    t._native_timestamps_chunked = Mock(side_effect=AssertionError)
    with pytest.raises(RuntimeError, match="No TinyASR pack"):
        t.timestamp_text("talk.wav", "hello", timestamp_model="tinyasr")
    monkeypatch.setattr(tinyasr, "transcribe", Mock(side_effect=RuntimeError("No native model")))
    settings.llm.model = "tinyasr"
    t._process_file_internal = Mock(side_effect=AssertionError)
    with pytest.raises(RuntimeError, match="No native model"):
        t.process_file("talk.wav")


def test_packs_and_cache_isolation(monkeypatch, tmp_path):
    folder = tmp_path / "models"
    folder.mkdir()
    for name in ("fa.tzf", "en-fa.tzf", "ar.tzf", "silero_vad.onnx", "tinylid.bin"):
        (folder / (name + ".gz")).write_bytes(gzip.compress(name.encode()))
    lib = tmp_path / "target/release/libtinyasr.a"
    lib.parent.mkdir(parents=True)
    lib.touch()
    assert tinyasr.languages() == ["fa"]
    assert tinyasr._options()["lid"] is None
    cfg = settings.transcription
    cfg.tinyasr_languages = "fa, en,fa"
    opts = tinyasr._options()
    assert [p.name for p in opts["packs"].values()] == ["fa.tzf.gz", "en-fa.tzf.gz"]
    assert unpack(opts["lid"]).read_bytes() == b"tinylid.bin"
    monkeypatch.setattr(tinyasr, "Recognizer", Mock())
    decode = Mock(return_value=(example()["words"], 3.0))
    monkeypatch.setattr(tinyasr, "_decode", decode)
    tinyasr.transcribe("talk.wav")
    tinyasr.transcribe("talk.wav", reuse_only=True)
    assert decode.call_count == 1
    cfg.tinyasr_languages = "fa,ar"
    with pytest.raises(RuntimeError, match="No cached"):
        tinyasr.transcribe("talk.wav", reuse_only=True)
    tinyasr.transcribe("talk.wav")
    cfg.tinyasr_model = "en-fa.tzf.gz"
    tinyasr.transcribe("talk.wav")
    Path("talk.wav").write_bytes(b"changed")
    tinyasr.transcribe("talk.wav")
    tinyasr.transcribe("talk.wav", force=True)
    assert decode.call_count == 5


def test_bad_model_or_languages(tmp_path):
    source = tmp_path / "bad.tzf.gz"
    source.write_bytes(b"bad gzip")
    with pytest.raises(RuntimeError, match="Cannot extract"):
        unpack(source)
    settings.transcription.tinyasr_languages = "fa,,en"
    with pytest.raises(ValueError, match="language codes"):
        tinyasr.languages()


def test_mcp_and_bridge(monkeypatch):
    from versline.bridge.tools import media
    from versline.mcp import server

    run = Mock()
    monkeypatch.setattr(server, "_versline_subprocess", run)
    server.transcribe("talk.wav", model="tinyasr", languages="fa,ar")
    run.assert_called_once_with("transcribe", "talk.wav", "--model", "tinyasr", "--languages", "fa,ar")
    bridge = Mock(return_value=[])
    monkeypatch.setattr(media, "run_command", bridge)
    media.transcribe(
        media.TranscribeParams(
            inputs=["talk.wav"], output="out.md", timestamp_model="tinyasr", languages="fa,en"
        ),
        Mock(),
    )
    args = bridge.call_args.kwargs
    assert args["languages"] == "fa,en"
    assert args["timestamp_model"] == "tinyasr"
    assert set(args["outputs"]) == {Path("out.md"), Path("out.json")}


def test_missing_ffmpeg_does_not_download(monkeypatch):
    monkeypatch.setattr(tinyasr.shutil, "which", lambda name: None)
    monkeypatch.setattr(settings.ffmpeg, "ffmpeg_path", None)
    monkeypatch.setattr(tinyasr.media, "_bundled_binaries", Mock(side_effect=AssertionError))
    with pytest.raises(RuntimeError, match="FFmpeg"):
        tinyasr._decode(Path("talk.wav"), Mock(), ["fa"], None)


def test_existing_markdown_is_not_overwritten(monkeypatch):
    Path("out.md").write_text("edited", encoding="utf-8")
    monkeypatch.setattr(tinyasr, "transcribe", Mock(return_value=example()))
    result = CliRunner().invoke(transcribe.app, ["talk.wav", "--model", "tinyasr", "-o", "out.json"])
    assert result.exit_code == 1
    assert Path("out.md").read_text(encoding="utf-8") == "edited"


def test_local_index_uses_same_words_and_no_second_pass(monkeypatch):
    local = Mock(return_value=example())
    write = Mock()
    monkeypatch.setattr(tinyasr, "transcribe", local)
    monkeypatch.setattr(transcribe, "write_index", write)
    result = CliRunner().invoke(
        transcribe.app,
        [
            "talk.wav",
            "--model",
            "tinyasr",
            "--languages",
            "fa,en",
            "--audio-index",
            "--index-model",
            "text-model",
        ],
    )
    assert result.exit_code == 0, result.output
    local.assert_called_once()
    assert write.call_args.args[0].words == example()["words"]
    assert write.call_args.kwargs["model"] == "text-model"


def test_local_model_bypasses_configured_audio_harness(monkeypatch):
    settings.llm.select("audio", "antigravity")
    native = Mock(return_value=example())
    monkeypatch.setattr(tinyasr, "transcribe", native)
    monkeypatch.setattr(AudioTranscriber, "_process_file_internal", Mock(side_effect=AssertionError))
    result = CliRunner().invoke(
        transcribe.app, ["talk.wav", "--model", "tinyasr", "--languages", "fa,en", "-o", "out.md"]
    )
    assert result.exit_code == 0, result.output
    native.assert_called_once()
    data = json.loads(Path("out.json").read_text(encoding="utf-8"))
    assert data["transcription_model"] == "tinyasr"
    assert data["words"] == example()["words"]


def test_harness_can_use_local_timing_without_stt_credentials(monkeypatch):
    settings.llm.select("audio", "antigravity")
    settings.transcription.timestamp_provider = None
    monkeypatch.setattr(tinyasr, "transcribe", Mock(return_value=example()))
    result = AudioTranscriber().timestamp_text(
        "talk.wav", "سلام Hello", timestamp_model="tinyasr", native_timestamps_only=True
    )
    assert result["timestamp_method"] == "tinyasr_native"
    assert result["words"] == example()["words"]
