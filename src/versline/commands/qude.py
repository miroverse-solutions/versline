import typer
from versline.commands._export import export_frontmatter_option, export_option, run_exports
from versline.commands._common import EXTRA_BODY_HELP, INTERSPERSED, apply_extra_body_option
from typing import List, Optional
from pathlib import Path
import os

from versline.services.question_generator import QuestionDesigner
from versline.core.constants import (
    DEFAULT_SLIDES_PER_BATCH,
    DEFAULT_PAGES_PER_BATCH,
    DEFAULT_WORDS_PER_BATCH,
)
from versline.core.prompts import resolve_user_note

app = typer.Typer(help="Generate questions from documents.", context_settings=INTERSPERSED)

@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    input_paths: Optional[List[Path]] = typer.Argument(None, help="Input file(s) or folder(s). Options may follow them.", exists=True),
    output_dir: Path = typer.Option("output", "--output", "-o", help="Output directory"),
    provider: Optional[str] = typer.Option(None, "--provider", "-p", help="AI Provider (openai, avalai, gemini, openrouter, custom)"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="AI Model name"),
    api_key: Optional[str] = typer.Option(None, "--api-key", "-k", help="API Key"),
    base_url: Optional[str] = typer.Option(None, "--base-url", "-b", help="Base URL for custom/OpenAI provider"),
    proxy: Optional[str] = typer.Option(None, "--proxy", help="Proxy URL"),
    extra_body: Optional[str] = typer.Option(None, "--extra-body", help=EXTRA_BODY_HELP),
    question_type: str = typer.Option("mcq", "--type", "-t", help="Question type (mcq, open)"),
    language: str = typer.Option("en", "--lang", "-l", help="Language code"),
    count: Optional[int] = typer.Option(None, "--count", "-c", help="Questions per chunk/slide (default: max possible)"),
    
    # Output control
    formats: str = typer.Option("all", "--formats", help="Output formats (csv, anki, html, all) - comma separated"),
    style: Optional[Path] = typer.Option(None, "--style", help="Path to custom CSS file for Anki/HTML"),
    prompt_file: Optional[Path] = typer.Option(None, "--prompt", help="Path to custom prompt file"),

    # Chunking options
    slides_per_batch: int = typer.Option(DEFAULT_SLIDES_PER_BATCH, "--slides-per-batch", help="Number of slides per batch (PPTX)"),
    pages_per_batch: int = typer.Option(DEFAULT_PAGES_PER_BATCH, "--pages-per-batch", help="Number of pages per batch (PDF/DOCX)"),
    words_per_batch: int = typer.Option(DEFAULT_WORDS_PER_BATCH, "--words-per-batch", help="Number of words per batch (Markdown/Text)"),

    export: Optional[str] = export_option(),
    export_frontmatter: Optional[bool] = export_frontmatter_option(),
    force: bool = typer.Option(False, "--force", "-f", help="Force regeneration (ignore cache)"),
    debug: bool = typer.Option(False, "--debug", help="Enable debug mode"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Disable caching"),
    regenerate: bool = typer.Option(False, "--regenerate", "-r", help="Regenerate outputs from cache only"),
    note: Optional[str] = typer.Option(None, "--note", help="Additional instruction to append to the prompt"),
    note_file: Optional[Path] = typer.Option(None, "--note-file", help="Path to a .md or .txt file with additional instructions"),
    answer_length: Optional[str] = typer.Option(
        None,
        "--answer-length",
        help=(
            "Target answer length for descriptive questions. "
            "Use a word count (e.g. '200'), a preset ('short', 'medium', 'long'), or 'mixed' for varied lengths."
        ),
    ),
):
    """
    Generate questions (Flashcards, MCQs) from documents (PDF, PPTX, DOCX, etc.).
    """
    if ctx.invoked_subcommand is not None:
        return

    # If no input path provided and not showing help
    if not input_paths:
        typer.echo(ctx.get_help())
        raise typer.Exit()

    if extra_body:
        apply_extra_body_option(extra_body)

    from versline.config import settings
    if model:
        settings.llm.select_model(model)
    designer = QuestionDesigner(
        input_path=[str(p) for p in input_paths],
        output_dir=str(output_dir),
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url,
        proxy_url=proxy,
        question_type=question_type,
        language=language,
        num_questions=count,
        slides_per_batch=slides_per_batch,
        pages_per_batch=pages_per_batch,
        words_per_batch=words_per_batch,
        output_formats=f"{formats},md" if export else formats,
        style_path=str(style) if style else None,
        prompt_path=str(prompt_file) if prompt_file else None,
        force=force,
        debug=debug,
        no_cache=no_cache,
        user_note=resolve_user_note(note, str(note_file) if note_file else None),
        answer_length=answer_length,
    )

    if regenerate:
        designer.regenerate_from_cache()
    else:
        designer.process()

    run_exports(designer.markdown_outputs, export, export_frontmatter, {
        "type": f"questions ({question_type})", "model": settings.llm.label(), "language": language,
    }, force=True)
