"""
versline MCP Server

Exposes versline CLI commands as MCP tools. Uses subprocess to call versline,
so it does NOT import versline modules directly.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

try:
    from mcp.server.mcpserver import MCPServer
except ImportError:  # MCP Python SDK 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer

# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------

mcp = MCPServer(
    "versline",
    instructions="Miroverse Toolkit — transcription, translation, summarization, Q&A, slides, and more.",
)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

_VERSLINE_PYTHON = sys.executable


def _versline_subprocess(*args: str, timeout: int = 600) -> str:
    """Run versline CLI as a subprocess and return captured output."""
    env = os.environ.copy()
    # Launch the same source tree even when another checkout is installed editable.
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[2]), env.get("PYTHONPATH"))))

    cmd = [_VERSLINE_PYTHON, "-m", "versline.cli", *args]
    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"versline CLI failed (exit {result.returncode}):\n"
            f"{result.stderr.strip() or result.stdout.strip()}"
        )
    # versline logs go to stderr (loguru), actual result to stdout
    return result.stdout.strip() or result.stderr.strip()


def _save_temp_file(content: str, suffix: str = ".md") -> str:
    """Write content to a temp file, return its path."""
    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=suffix, delete=False, encoding="utf-8"
    )
    tmp.write(content)
    tmp.close()
    return tmp.name


# ---------------------------------------------------------------------------
# Helper: build common args
# ---------------------------------------------------------------------------

def _build_llm_args(
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    api_key: Optional[str] = None,
    endpoint: Optional[str] = None,
) -> list[str]:
    args = []
    for flag, value in (("--harness", harness), ("--audio-harness", audio_harness), ("--image-harness", image_harness)):
        if value:
            args += [flag, value]
    if model:
        args += ["--model", model]
    if provider:
        args += ["--provider", provider]
    if api_key:
        args += ["--api-key", api_key]
    if endpoint:
        args += ["--api-endpoint", endpoint]
    return args


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


@mcp.tool(
    name="transcribe",
    description="Transcribe audio/video. Use model=tinyasr for local timed text, or timestamp_model=tinyasr for timing only. languages accepts fa,ar,en.",
)
def transcribe(
    file_path: str,
    *,
    output: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    json_output: bool = False,
    note: Optional[str] = None,
    timestamped: bool = False,
    timestamp_model: Optional[str] = None,
    languages: Optional[str] = None,
    audio_index: bool = False,
    index_note: Optional[str] = None,
    index_model: Optional[str] = None,
    index_prompt_file: Optional[str] = None,
    allow_approximate: bool = False,
) -> str:
    cmd = ["transcribe", file_path]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if output:
        cmd += ["--output", output]
    if json_output:
        cmd += ["--json"]
    if note:
        cmd += ["--note", note]
    if timestamped:
        cmd.append("--timestamped")
    if timestamp_model:
        cmd += ["--timestamp-model", timestamp_model]
    if languages:
        cmd += ["--languages", languages]
    if audio_index:
        cmd.append("--audio-index")
        if index_note:
            cmd += ["--index-note", index_note]
        if index_model:
            cmd += ["--index-model", index_model]
        if index_prompt_file:
            cmd += ["--index-prompt-file", index_prompt_file]
        if allow_approximate:
            cmd.append("--allow-approximate")
    return _versline_subprocess(*cmd)


@mcp.tool(name="audio_index", description="Create a Persian timed topic index from media, JSON, SRT, VTT, LRC or timed text.")
def audio_index(
    file_path: str, *, output: Optional[str] = None, format: Optional[str] = None,
    model: Optional[str] = None, provider: Optional[str] = None,
    harness: Optional[str] = None, audio_harness: Optional[str] = None, image_harness: Optional[str] = None,
    note: Optional[str] = None,
    prompt_file: Optional[str] = None, allow_approximate: bool = False, force: bool = False, recursive: bool = False,
) -> str:
    cmd = ["audio-index", file_path, *_build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)]
    for option, value in (("--output", output), ("--format", format), ("--note", note), ("--prompt-file", prompt_file)):
        if value:
            cmd += [option, value]
    if allow_approximate:
        cmd.append("--allow-approximate")
    if force:
        cmd.append("--force")
    if recursive:
        cmd.append("--recursive")
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="translate",
    description="Translate a text/markdown file to another language.",
)
def translate(
    file_path: str,
    target_lang: str = "Persian",
    *,
    output: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    cmd = ["translate", file_path, "--lang", target_lang]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if output:
        cmd += ["--output", output]
    if note:
        cmd += ["--note", note]
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="export_documents",
    description="Export Markdown files/folders to Word (.docx) and/or PDF, Persian/RTL aware. formats: docx, pdf, 'docx,pdf' or all.",
)
def export_documents(
    path: str,
    formats: str = "docx,pdf",
    *,
    output: Optional[str] = None,
    front_matter: bool = True,
    recursive: bool = False,
) -> str:
    cmd = ["export", path, "--to", formats, "--front-matter" if front_matter else "--no-front-matter"]
    if output:
        cmd += ["--output", output]
    if recursive:
        cmd += ["--recursive"]
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="telegram_taqrir",
    description=(
        "Write a taqrir (scholarly write-up) of the discussions in a Telegram chat (private chat, group or channel) "
        "between two dates: voice messages are transcribed, documents and photos read. style: descriptive, claims "
        "(propositions with their evidence as bullets) or both. Needs a prior `versline telegram login`. "
        "Returns the taqrir note (Markdown) and its path."
    ),
)
def telegram_taqrir(
    chat: str,
    since: str,
    until: Optional[str] = None,
    style: str = "both",
    *,
    attribute: bool = False,
    output_lang: Optional[str] = None,
    instruction: Optional[str] = None,
    output_dir: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
) -> str:
    if style not in ("descriptive", "claims", "both"):
        raise ValueError("style must be descriptive, claims or both")
    cmd = ["telegram", "taqrir", "--since", since, "--style", style]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if until:
        cmd += ["--until", until]
    if attribute:
        cmd += ["--attribute"]
    if output_lang:
        cmd += ["--output-lang", output_lang]
    if instruction:
        cmd += ["--instruction", instruction]
    if output_dir:
        cmd += ["--output", output_dir]
    output = _versline_subprocess(*cmd, "--", chat, timeout=6 * 3600)
    for line in output.splitlines():
        if line.startswith("Taqrir: "):
            path = Path(line[len("Taqrir: "):].strip())
            if path.is_file():
                return f"{path}\n\n{path.read_text(encoding='utf-8')}"
    return output


@mcp.tool(
    name="summarize",
    description="Summarize a file in multiple modes: outline, detailed, slides, or didactic.",
)
def summarize(
    file_path: str,
    mode: str = "detailed",
    *,
    output_lang: Optional[str] = None,
    compression: Optional[int] = None,
    didactic: bool = False,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    supported = ("outline", "detailed", "slides")
    if mode not in supported:
        raise ValueError(f"Unsupported mode '{mode}'. Choose: {', '.join(supported)}")
    cmd = ["summarize", file_path, "--mode", mode]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if output_lang:
        cmd += ["--output-lang", output_lang]
    if compression is not None:
        cmd += ["--compression", str(compression)]
    if didactic:
        cmd += ["--didactic"]
    if note:
        cmd += ["--note", note]
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="generate_questions",
    description="Generate questions (MCQ or open-ended) from a document.",
)
def generate_questions(
    file_path: str,
    question_type: str = "mcq",
    *,
    language: str = "en",
    count: Optional[int] = None,
    output_dir: Optional[str] = None,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    if question_type not in ("mcq", "open"):
        raise ValueError("question_type must be 'mcq' or 'open'")
    cmd = ["qude", file_path, "--type", question_type, "--lang", language]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if count is not None:
        cmd += ["--count", str(count)]
    if output_dir:
        cmd += ["--output", output_dir]
    if note:
        cmd += ["--note", note]
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="generate_slides",
    description="Generate an HTML/CSS/TS slide deck from a markdown file.",
)
def generate_slides(
    file_path: str,
    *,
    output_dir: Optional[str] = None,
    use_impress: bool = False,
    use_revealjs: bool = False,
    build: bool = False,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    cmd = ["slides", file_path]
    cmd += _build_llm_args(model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    if output_dir:
        cmd += ["--output", output_dir]
    if use_impress:
        cmd += ["--impress"]
    if use_revealjs:
        cmd += ["--revealjs"]
    if build:
        cmd += ["--build"]
    if note:
        cmd += ["--note", note]
    return _versline_subprocess(*cmd)


@mcp.tool(
    name="transcribe_text",
    description="Transcribe text content directly (writes to temp file first).",
)
def transcribe_text(
    text: str,
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    tmp = _save_temp_file(text, suffix=".txt")
    try:
        return transcribe(tmp, model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness, note=note)
    finally:
        os.unlink(tmp)


@mcp.tool(
    name="translate_text",
    description="Translate plain text directly without a file on disk.",
)
def translate_text(
    text: str,
    target_lang: str = "Persian",
    *,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
) -> str:
    tmp = _save_temp_file(text, suffix=".txt")
    try:
        return translate(tmp, target_lang, model=model, provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness)
    finally:
        os.unlink(tmp)


@mcp.tool(
    name="summarize_text",
    description="Summarize plain text directly without a file on disk.",
)
def summarize_text(
    text: str,
    mode: str = "detailed",
    *,
    output_lang: Optional[str] = None,
    compression: Optional[int] = None,
    didactic: bool = False,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    harness: Optional[str] = None,
    audio_harness: Optional[str] = None,
    image_harness: Optional[str] = None,
) -> str:
    tmp = _save_temp_file(text, suffix=".md")
    try:
        return summarize(
            tmp,
            mode=mode,
            output_lang=output_lang,
            compression=compression,
            didactic=didactic,
            model=model,
            provider=provider, harness=harness, audio_harness=audio_harness, image_harness=image_harness,
        )
    finally:
        os.unlink(tmp)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    mcp.run()


if __name__ == "__main__":
    main()
