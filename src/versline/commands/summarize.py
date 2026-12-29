import typer
from versline.commands._export import export_frontmatter_option, export_option, run_exports
from versline.commands._common import EXTRA_BODY_HELP, INTERSPERSED, apply_extra_body_option
from typing import List, Optional
from pathlib import Path
from rich.progress import Progress, SpinnerColumn, TextColumn, BarColumn, TaskProgressColumn
from loguru import logger

from versline.services.summarizer import TextSummarizer, MODES, _AUTO_LANG
from versline.config import settings
from versline.services.pricing import print_cost_report
from versline.core.prompts import resolve_user_note
from versline.commands._batch import (
    DONE, SKIPPED, TEXT_EXTENSIONS, expand_inputs, output_is_complete, resolve_batch_output, run_batch,
)

app = typer.Typer(help="Summarize files in multiple modes.", context_settings=INTERSPERSED)


def _resolve_output_path(file_path: Path, output: Optional[Path], mode: str, output_dir: bool = False) -> Path:
    if output and output_dir:
        base = output / f"{file_path.stem}_summary_{mode}"
    elif output:
        base = output.with_suffix("") if output.suffix else output
    else:
        base = file_path.with_name(f"{file_path.stem}_summary_{mode}")
    return base.with_suffix(".md")


@app.callback(invoke_without_command=True)
def summarize_file(
    ctx: typer.Context,
    file_paths: Optional[List[Path]] = typer.Argument(
        None, help="Input file(s), folder(s) or glob(s). Options may follow them."
    ),
    mode: str = typer.Option(
        "detailed",
        "--mode",
        "-m",
        help=f"Summarization mode: {', '.join(MODES)}",
    ),
    output_lang: str = typer.Option(
        _AUTO_LANG,
        "--output-lang",
        "-l",
        help=(
            "Language to write the summary in. "
            "Default 'auto' keeps the same language as the source. "
            "Example: 'Persian', 'English', 'French'."
        ),
    ),
    preserve_terms: bool = typer.Option(
        True,
        "--preserve-terms/--no-preserve-terms",
        help=(
            "When outputting in a different language, include the original-language "
            "term in parentheses after each specialised technical term."
        ),
    ),
    didactic: bool = typer.Option(
        False,
        "--didactic/--no-didactic",
        "-d",
        help=(
            "Enable pedagogical restructuring mode. "
            "The LLM first analyses the full document to build a teaching blueprint "
            "(concept dependencies, optimal order, sections to expand), then generates "
            "the output using that blueprint — reordering content where needed for "
            "maximum comprehension. Uses prompt caching to avoid re-billing the "
            "document tokens in the second phase."
        ),
    ),    compression: Optional[int] = typer.Option(
        None,
        "--compression",
        "-c",
        min=1,
        max=100,
        help=(
            "Target output length as a percentage of the original text (1\u2013100). "
            "10 = very brief (only essentials); 50 = moderate; 90 = near-complete. "
            "Omit to let the LLM decide based on the selected mode."
        ),
    ),    output: Optional[Path] = typer.Option(
        None, "--output", "-o", help="Output .md file path (a directory when several inputs are given)"
    ),
    export: Optional[str] = export_option(),
    export_frontmatter: Optional[bool] = export_frontmatter_option(),
    force: bool = typer.Option(False, "--force", "-f", help="Re-summarize even if the output already exists (ignore saved progress)"),
    recursive: bool = typer.Option(False, "--recursive", help="Also search sub-folders of folder inputs"),
    model: Optional[str] = typer.Option(None, help="LLM model to use (overrides config)"),
    provider: Optional[str] = typer.Option(
        None, help="LLM provider (Google, OpenAI, OpenRouter, AvalAI, OpenAICompatible)"
    ),
    api_key: Optional[str] = typer.Option(None, help="API key for the provider"),
    api_endpoint: Optional[str] = typer.Option(None, help="Custom API endpoint"),
    proxy: Optional[str] = typer.Option(None, help="Proxy URL"),
    extra_body: Optional[str] = typer.Option(None, "--extra-body", help=EXTRA_BODY_HELP),
    note: Optional[str] = typer.Option(None, "--note", help="Additional instruction to append to the prompt"),
    note_file: Optional[Path] = typer.Option(None, "--note-file", help="Path to a .md or .txt file with an additional instruction"),
):
    """
    [bold blue]Summarize a file[/bold blue] using one of three modes:

    \b
    [cyan]outline[/cyan]   — Hierarchical detailed outline (فهرست تفصیلی)
    [cyan]detailed[/cyan]  — Detailed summary for study (خلاصه تفصیلی)
    [cyan]slides[/cyan]    — Full slide outline for presentation (اوت‌لاین اسلاید)

    Use [bold]--output-lang[/bold] to generate the summary directly in another language
    (the LLM writes in that language natively, no post-translation step).
    Use [bold]--preserve-terms[/bold] to keep technical terms from the source language
    alongside their equivalents, e.g.: شبکه عصبی (neural network).
    Use [bold]--didactic[/bold] for a two-phase pedagogical pipeline that reorders and
    expands content for maximum comprehension, backed by prompt caching.
    """
    if ctx.invoked_subcommand is not None:
        return

    if not file_paths:
        typer.echo(ctx.get_help())
        raise typer.Exit()

    if mode not in MODES:
        typer.echo(
            f"[red]Invalid mode '{mode}'. Choose from: {', '.join(MODES)}[/red]",
            err=True,
        )
        raise typer.Exit(code=1)

    if model:
        settings.llm.select_model(model, "text")
    if provider:
        settings.llm.provider = provider
    if api_key:
        settings.llm.api_key = api_key
    if api_endpoint:
        settings.llm.api_endpoint = api_endpoint
    if proxy:
        settings.llm.proxy = proxy
    if extra_body:
        apply_extra_body_option(extra_body)

    inputs = expand_inputs(file_paths, TEXT_EXTENSIONS, recursive=recursive)
    if not inputs:
        logger.error("No input files found.")
        raise typer.Exit(code=1)
    output = resolve_batch_output(output, len(inputs))
    output_is_dir = len(inputs) > 1

    summarizer = TextSummarizer(
        mode=mode,
        output_lang=output_lang,
        preserve_terms=preserve_terms,
        didactic=didactic,
        compression=compression,
        user_note=resolve_user_note(note=note, note_file=str(note_file) if note_file else None),
    )

    produced: List[Path] = []

    def process_one(file_path: Path):
        out_path = _resolve_output_path(file_path, output, mode, output_is_dir)
        if not force and output_is_complete(out_path):
            logger.info(f"Skipping {file_path}: {out_path} already exists (use --force to redo)")
            produced.append(out_path)
            return SKIPPED

        logger.info(f"Starting summarization [{mode}{'|didactic' if didactic else ''}{'|' + str(compression) + '%' if compression else ''}] for: {file_path}")
        try:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                redirect_stdout=True,
                redirect_stderr=True,
            ) as progress:
                task_id = progress.add_task("[blue]Summarizing…", total=100)

                def progress_handler(current, total, message):
                    progress.update(
                        task_id, completed=current, total=total, description=message
                    )

                result = summarizer.process_file(
                    str(file_path),
                    progress_callback=progress_handler,
                    force=force,
                )

            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(result, encoding="utf-8")

            logger.success(f"Summary saved to: {out_path}")
            produced.append(out_path)
        except Exception as exc:
            logger.error(f"Summarization failed for {file_path}: {exc}")
            raise typer.Exit(code=1)
        return DONE

    try:
        run_batch(inputs, process_one)
    finally:
        print_cost_report(summarizer.tracker, api_key=settings.llm.api_key)

    run_exports(produced, export, export_frontmatter, {
        "type": "summary", "mode": mode, "model": settings.llm.label("text"),
        "compression": f"{compression}%" if compression else None,
    }, force=force)


if __name__ == "__main__":
    app()
