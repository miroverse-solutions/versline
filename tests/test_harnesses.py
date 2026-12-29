"""CLI agents use only synthetic inputs. No account or network is required."""
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from loguru import logger
from typer.testing import CliRunner

from versline.config import LLMSettings, settings
from versline.services import ai, harnesses
from versline.services.channel_archive.llm import TextLLM
from versline.services.pricing import TokenTracker, cost_summary
from versline.services.summarizer import TextSummarizer
from versline.services.transcription import AudioTranscriber
from versline.services.translation import TextTranslator


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    llm = LLMSettings(harness="codex", api_key=None, model="api-model", harness_model=None,
                      audio_harness=None, image_harness=None, audio_harness_model=None,
                      image_harness_model=None, harness_concurrency=1, harness_max_chars=32000)
    monkeypatch.setattr(settings, "llm", llm)
    monkeypatch.setattr(settings.transcription, "timestamp_provider", None)
    monkeypatch.setenv("VERSLINE_CACHE_DIR", str(tmp_path / "cache"))
    for method in ("configure_gemini", "configure_openai", "configure_openrouter"):
        monkeypatch.setattr(ai, method, lambda *_: pytest.fail("unexpected API call"))
    yield
    logger.remove()
    logger.add(sys.stderr, level="INFO")


@pytest.fixture
def agent(monkeypatch):
    calls = []

    def run(argv, root, timeout):
        calls.append((argv, root, {p.name: p.read_bytes() for p in root.iterdir()}))
        (root / "result.md").write_text("سلام دنیا", encoding="utf-8")
        return 0, '{"usage":{"input_tokens":123,"output_tokens":5}}', ""

    monkeypatch.setattr(harnesses, "check", lambda name, kind: (name, "test"))
    monkeypatch.setattr(harnesses, "_run", run)
    return calls


@pytest.mark.parametrize("name,flag", [
    ("antigravity", "--sandbox"), ("claude", "--restricted"),
    ("codex", "--ignore-user-config"), ("opencode", "--standalone"),
])
def test_document_job(agent, name, flag):
    settings.llm.select("text", name)
    settings.llm.select_model("vendor/model")
    src = Path("سند شخصی ۱.md")
    text = "اصل متن\n\n" * 750
    src.write_text(text, encoding="utf-8")
    translator = TextTranslator()
    assert translator.process_file(str(src)) == "سلام دنیا"
    assert src.read_text(encoding="utf-8") == text
    assert len(agent) == 1
    argv, root, files = agent[0]
    assert flag in argv and "vendor/model" in argv and "api-model" not in argv
    assert not root.exists() and src.name not in str(argv) and text not in str(argv)
    assert text in files["task.md"].decode()
    assert not any("dangerously" in arg for arg in argv)
    if name == "opencode":
        rules = json.loads(files["opencode.json"])["permissions"]
        assert rules[0]["effect"] == "deny"
        assert rules[-1] == {"action": "edit", "resource": "result.md", "effect": "allow"}
    summary = cost_summary(translator.tracker)
    assert summary["input_tokens"] == 123 and summary["usd"] is None
    assert summary["harnesses"] == [name + "/vendor/model"]


def test_task_newlines(agent):
    harnesses.generate("Translate:\nاصل متن\r\n\r\nبند دوم\r\n")
    assert agent[0][2]["task.md"] == "Translate:\nاصل متن\n\nبند دوم\n".encode("utf-8")


def test_mixed_media_routes(agent):
    settings.llm.select_model("custom")
    settings.llm.select("audio", "antigravity")
    settings.llm.select("image", "claude")
    audio = Path("صدای من.mp3")
    image = Path("عکس.png")
    audio.write_bytes(b"synthetic sound")
    image.write_bytes(b"synthetic image")
    llm = TextLLM(TokenTracker())
    assert llm.generate_with_image("OCR", image) == "سلام دنیا"
    assert AudioTranscriber().transcribe_chunk_with_retry("api-model", audio, "transcribe") == "سلام دنیا"
    llm.generate("summarize")
    assert [args[0] for args, *_ in agent] == ["claude", "antigravity", "codex"]
    assert agent[0][2]["source.png"] == image.read_bytes()
    assert agent[1][2]["source.mp3"] == audio.read_bytes()
    assert "--model" not in agent[1][0] and "custom" in agent[2][0]
    assert settings.llm.model == "api-model"


def test_unsupported_media_and_missing_cli(monkeypatch):
    monkeypatch.setattr(harnesses.shutil, "which", lambda _: None)
    with pytest.raises(harnesses.HarnessError, match="--audio-harness"):
        AudioTranscriber().transcribe_chunk_with_retry("", "not-read.mp3", "test")
    with pytest.raises(harnesses.HarnessError, match="PATH"):
        TextLLM(TokenTracker()).generate("test")
    with pytest.raises(ValueError, match="Unknown harness"):
        settings.llm.select("audio", "arbitrary.exe")


def test_no_implicit_paid_timestamp(monkeypatch):
    from versline.services import media

    settings.llm.audio_harness = "antigravity"
    monkeypatch.setattr(media, "get_audio_duration", lambda _: 10)
    tx = AudioTranscriber()
    with pytest.raises(harnesses.HarnessError, match="timestamp-provider"):
        tx.timestamp_text("audio.mp3", "hello", native_timestamps_only=True)
    assert tx.timestamp_text("audio.mp3", "hello")["approximate"]


@pytest.mark.parametrize("error,match", [
    ("401 not logged in", "sign in"), ("rate limit", "quota"), ("MEDIA_UNSUPPORTED", "media"),
    ("not currently available in your location", "region"),
])
def test_fails_closed(agent, monkeypatch, error, match):
    monkeypatch.setattr(harnesses, "_run", lambda *_: (1, "", error + " secret"))
    with pytest.raises(harnesses.HarnessError, match=match) as exc:
        TextLLM(TokenTracker()).generate("secret")
    assert "secret" not in str(exc.value)


def test_invalid_result_file(agent, monkeypatch, tmp_path):
    external = tmp_path / "outside"
    external.write_text("not a result")

    def run(argv, root, timeout):
        try:
            (root / "result.md").symlink_to(external)
        except OSError:
            pytest.skip("symlinks unavailable")
        return 0, "", ""

    monkeypatch.setattr(harnesses, "_run", run)
    with pytest.raises(harnesses.HarnessError, match="unsafe"):
        harnesses.generate("task")
    assert external.read_text() == "not a result"


def test_structured_retry(agent, monkeypatch, tmp_path):
    from versline.services.qualitative_coding import QualitativeCoder

    responses = iter(["bad", '{"questions":[{"question":"test","answer":"yes"}]}', '{"codes":[]}', "[]", "bad"])

    def run(argv, root, timeout):
        (root / "result.json").write_text(next(responses))
        return 0, "", ""

    monkeypatch.setattr(harnesses, "_run", run)
    client = ai.AIClient("openai", "api-model")
    assert client.send_with_retry("document", "prompt")[0] == [{"question": "test", "answer": "yes"}]
    coder = QualitativeCoder(output_dir=str(tmp_path))
    assert coder._request_llm("prompt") == {"codes": []}
    with pytest.raises(harnesses.HarnessError, match="two attempts"):
        coder._request_llm("prompt")


def test_multistage_services(agent):
    from versline.services.research_writing import BaseResearchSectionWriter
    from versline.services.slides import MarkdownSlideDeckGenerator

    Path("doc.md").write_text("input")
    assert TextSummarizer(didactic=True).process_file("doc.md") == "سلام دنیا"
    assert "سلام دنیا" in agent[1][2]["task.md"].decode()
    assert MarkdownSlideDeckGenerator()._request_generation("slides") == "سلام دنیا"
    assert BaseResearchSectionWriter()._call_llm("research", "api-model") == "سلام دنیا"
    assert len(agent) == 4


def test_resume_and_model_separation(agent, monkeypatch):
    settings.llm.harness_max_chars = 1000
    text = "a" * 1700 + "\n\n" + "b" * 600
    parts = harnesses.document_parts(text)
    assert "".join(parts) == text and max(map(len, parts)) <= 1000
    Path("doc.md").write_text(text)
    real = harnesses._run

    def interrupt(*args):
        if len(agent) == 1:
            raise KeyboardInterrupt
        return real(*args)

    monkeypatch.setattr(harnesses, "_run", interrupt)
    with pytest.raises(KeyboardInterrupt):
        TextSummarizer().process_file("doc.md")
    monkeypatch.setattr(harnesses, "_run", real)
    settings.llm.select_model("another-model")
    TextSummarizer().process_file("doc.md")
    assert len(agent) == 1 + len(parts)
    settings.llm.harness_model = None
    TextSummarizer().process_file("doc.md")
    assert len(agent) == 2 * len(parts)


def test_concurrency_limit(agent, monkeypatch):
    lock = threading.Lock()
    real = harnesses._run

    def run(*args):
        assert lock.acquire(blocking=False)
        try:
            time.sleep(0.025)
            return real(*args)
        finally:
            lock.release()

    monkeypatch.setattr(harnesses, "_run", run)
    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(harnesses.generate, ["a", "b", "c"])) == ["سلام دنیا"] * 3


def test_clean_environment_and_timeout(monkeypatch, tmp_path):
    monkeypatch.setenv("VERSLINE_LLM_API_KEY", "private")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "private")
    monkeypatch.setenv("OPENAI_API_KEY", "private")
    env = harnesses._environment()
    assert "private" not in env.values()
    with pytest.raises(harnesses.HarnessError, match="timed out"):
        harnesses._run([sys.executable, "-c", "import time;time.sleep(5)"], tmp_path, 0.15)


def test_cli_config(monkeypatch, tmp_path):
    from versline.cli import app
    from versline.commands import setup

    path = tmp_path / "config.env"
    monkeypatch.setattr(setup, "user_env_path", lambda: path)
    result = CliRunner().invoke(app, ["init"], input="claude\nantigravity\n\n\n")
    assert result.exit_code == 0, result.output
    assert "API key" not in result.output
    assert "VERSLINE_LLM_AUDIO_HARNESS=antigravity" in path.read_text()
    assert "VERSLINE_LLM_HARNESS=claude" in path.read_text()


def test_bridge_request_scope(tmp_path, agent):
    from versline.bridge.runner import run

    stream = io.StringIO()
    code = run("translate.text", {"params": {"text": "hello"}, "llm": {"harness": "claude", "model": "sonnet"}},
               None, workdir=tmp_path, out=stream)
    events = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert code == 0 and events[-1]["data"]["text"] == "سلام دنیا"
    assert "sonnet" in agent[0][0] and agent[0][0][0] == "claude"
    assert settings.llm.route() == "codex" and settings.llm.cli_model() is None


def test_mcp_args():
    from versline.mcp.server import _build_llm_args

    args = _build_llm_args(harness="claude", audio_harness="antigravity", image_harness="codex")
    assert args == ["--harness", "claude", "--audio-harness", "antigravity", "--image-harness", "codex"]


@pytest.mark.skipif(os.name == "nt", reason="Executable test script uses POSIX shebang")
def test_cli_subprocess(tmp_path):
    binary = tmp_path / "codex"
    binary.write_text(f"""#!{sys.executable}
import sys, pathlib, os
if "--version" in sys.argv:
    print("codex-cli 0.180.0")
elif "--help" in sys.argv:
    print("--ephemeral --ignore-user-config --strict-config --no-subagents")
else:
    assert "VERSLINE_LLM_API_KEY" not in os.environ
    assert "private words" in pathlib.Path("task.md").read_text(encoding="utf8")
    assert "custom" in sys.argv
    pathlib.Path("result.md").write_text("سلام", encoding="utf8")
""", encoding="utf-8")
    binary.chmod(0o755)
    source = tmp_path / "my doc.md"
    source.write_text("private words")
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
               VERSLINE_LLM_HARNESS="claude", VERSLINE_LLM_API_KEY="private",
               PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
    proc = subprocess.run([sys.executable, "-m", "versline.cli", "translate", str(source),
                           "--harness", "codex", "--model", "custom", "-o", "translated.md"],
                          env=env, capture_output=True, timeout=40)
    assert proc.returncode == 0, proc.stderr.decode()
    assert Path("translated.md").read_text(encoding="utf-8") == "سلام"


def test_api_opt_in_does_not_use_cli(monkeypatch):
    settings.llm.select_model("agent-model")
    settings.llm.select("text", "api")
    assert settings.llm.label() == "api-model"
    monkeypatch.setattr(harnesses, "_run", lambda *_: pytest.fail("unexpected agent"))
    monkeypatch.setattr(TextLLM, "_openai_client", lambda *_: object())
    monkeypatch.setattr(ai, "call_openai_with_document_prefix", lambda *args, **kwargs: args[1])
    settings.llm.provider = "openai"
    assert TextLLM(TokenTracker()).generate("test") == "api-model"


def test_doctor_never_prints_account_or_submits_prompt(monkeypatch):
    from versline.cli import app
    from versline.commands import harness

    settings.llm.select("text", "claude")
    monkeypatch.setattr(harness, "check", lambda name: (name, "test-version"))

    def local_status(argv, root, timeout):
        assert "status" in argv or "list" in argv
        if argv[0] == "claude":
            assert "--restricted" in argv
            return 1, '{"loggedIn":false,"email":"sensitive"}', ""
        return 0, "[]", "sensitive"

    monkeypatch.setattr(harnesses, "_run", local_status)
    result = CliRunner().invoke(app, ["harness", "doctor"])
    assert result.exit_code == 1
    assert "no login in restricted mode" in result.output and "sensitive" not in result.output


def test_version_without_isolation_is_rejected(monkeypatch):
    monkeypatch.setattr(harnesses, "_run", lambda *args: (0, "old CLI", ""))
    with pytest.raises(harnesses.HarnessError, match="isolation"):
        harnesses._probe("codex", "old-codex", 0)


def test_audio_cache_separates_models_and_routes(tmp_path):
    from versline.services import transcript_cache as cache

    settings.llm.select("audio", "antigravity")
    cache.save("sample", cache.Transcript(text="saved"))
    settings.llm.select_model("other", "audio")
    assert cache.load("sample") is None
    settings.llm.select("audio", "api")
    assert cache.load("sample") is None
    settings.llm.select("audio", "antigravity")
    assert cache.load("sample").text == "saved"
