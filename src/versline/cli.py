import typer
from loguru import logger
import re
import sys
from pathlib import Path
from typing import Optional
from versline.config import settings, reload_settings
from versline.commands._common import EXTRA_BODY_HELP, apply_extra_body_option
from versline import __version__
from versline.commands import setup

# Windows consoles default to a legacy code page; make output UTF-8 safe (Persian text, emoji).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


_GLOBAL_FLAGS = {"-v", "--verbose"}
_GLOBAL_VALUE_OPTIONS = {"--env-file", "--extra-body", "--harness", "--audio-harness", "--image-harness"}


def hoist_global_options(args: list) -> list:
    """Move global options written after the subcommand (``versline translate a.md -v``) in front of it.

    The root callback owns global flags and harness options. Click only accepts those before the
    subcommand name. Everything after a bare ``--`` is left alone.
    """
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in _GLOBAL_VALUE_OPTIONS else 1
    if index >= len(args):
        return list(args)

    head, command, rest = list(args[:index]), args[index], args[index + 1:]
    hoisted, kept = [], []
    position = 0
    while position < len(rest):
        token = rest[position]
        if token == "--":
            kept.extend(rest[position:])
            break
        if token in _GLOBAL_FLAGS:
            hoisted.append(token)
        elif token in _GLOBAL_VALUE_OPTIONS and position + 1 < len(rest):
            hoisted.extend(rest[position:position + 2])
            position += 1
        elif token.split("=", 1)[0] in _GLOBAL_VALUE_OPTIONS and "=" in token:
            hoisted.append(token)
        else:
            kept.append(token)
        position += 1
    return head + hoisted + [command] + kept


_CHAT_ID_RE = re.compile(r"-\d{5,}")


def protect_chat_ids(args: list) -> list:
    """Let ``versline telegram taqrir -1001234567890`` work without ``--``.

    click reads any token starting with '-' as an option, so a negative chat id (-100… channels/supergroups,
    -… basic groups) after the ``telegram`` command is moved behind a ``--``, where it is taken as the argument.
    """
    if "telegram" not in args:
        return list(args)
    start = args.index("telegram") + 1
    end = args.index("--") if "--" in args else len(args)
    ids = [a for a in args[start:end] if _CHAT_ID_RE.fullmatch(a)]
    if not ids:
        return list(args)
    head = args[:start] + [a for a in args[start:end] if not _CHAT_ID_RE.fullmatch(a)]
    tail = args[end + 1:] if end < len(args) else []
    return head + ["--"] + ids + tail


sys.argv[1:] = hoist_global_options(protect_chat_ids(sys.argv[1:]))

app = typer.Typer(
    name="versline",
    help="[bold green]Miroverse Toolkit[/bold green] CLI and Library for [yellow]Media Transcription, Document Translation, and Question Generation using LLMs.",
    add_completion=True,
    rich_markup_mode="rich",
)

# Setup commands are light; the processing commands pull in pandas, openai, markitdown etc. (seconds of
# import time, much more on a first Windows run), so skip them when only a setup command is requested.
_LIGHT_COMMANDS = {"harness", "init", "config", "update", "organize", "export", "bridge", "obsidian", "--version"}
if not (len(sys.argv) > 1 and sys.argv[1] in _LIGHT_COMMANDS):
    from versline.commands import audio_index, transcribe, translate, qude, qualcode, slides, summarize, research, telegram

    app.add_typer(audio_index.app, name="audio-index", help="Create a timed Persian topic index from audio or a timed transcript.")
    app.add_typer(transcribe.app, name="transcribe", help="[cyan]Convert audio/video to text[/cyan] with local TinyASR or remote models.")
    app.add_typer(translate.app, name="translate", help="[cyan]Translate text files[/cyan] to other languages.")
    app.add_typer(qude.app, name="qude", help="[cyan]Generate questions[/cyan] from documents (Flashcards, MCQs).")
    app.add_typer(qualcode.app, name="qualcode", help="[cyan]Run qualitative coding[/cyan] on markdown files.")
    app.add_typer(slides.app, name="slides", help="[cyan]Generate immersive HTML/TS slides[/cyan] from markdown files.")
    app.add_typer(summarize.app, name="summarize", help="[cyan]Summarize files[/cyan] (outline, detailed, or slides mode).")
    app.add_typer(research.app, name="research", help="[cyan]Write research sections[/cyan] with a staged outline-to-full pipeline.")
    app.add_typer(telegram.app, name="telegram", help="[cyan]Archive a Telegram channel[/cyan] (captions + transcripts) as Obsidian notes.")

# export only imports MdPersia when it actually converts, so it is a light command too.
from versline.commands import export as export_cmd  # noqa: E402

app.add_typer(export_cmd.app, name="export", help="[cyan]Export Markdown to Word/PDF[/cyan] (Persian/RTL aware, with or without metadata table).")

# organize uses only the standard library + typer/rich, so it is registered as a light command.
from versline.commands import organize  # noqa: E402

app.add_typer(organize.app, name="organize", help="[cyan]Organize a large archive[/cyan]: catalogue, find duplicates, plan a clean copy (read-only on sources).")

# bridge (JSON interface for the Obsidian plugin and other programs) and obsidian (plugin installer) are light:
# their tools import the heavy services only when a job actually runs.
from versline.commands import harness as harness_cmd
from versline.commands import bridge as bridge_cmd  # noqa: E402
from versline.commands import obsidian as obsidian_cmd  # noqa: E402

app.add_typer(harness_cmd.app, name="harness")
app.add_typer(bridge_cmd.app, name="bridge", help="[cyan]JSON interface[/cyan] for other programs (used by the Versobs Obsidian plugin).")
app.add_typer(obsidian_cmd.app, name="obsidian", help="[cyan]Install/update the Versobs Obsidian plugin[/cyan] in a vault.")

app.command("init", help="[cyan]First-time setup[/cyan]: choose an API provider or a CLI harness.")(setup.init_command)
app.command("config", help="[cyan]Show saved settings[/cyan] (API keys are masked).")(setup.config_command)
app.command("update", help="[cyan]Update Versline[/cyan] to the latest version.")(setup.update_command)


def _version_callback(value: bool):
    if value:
        typer.echo(f"versline {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    ctx: typer.Context,
    version: bool = typer.Option(False, "--version", callback=_version_callback, is_eager=True, help="Show the version and exit"),
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Enable verbose logging"),
    env_file: Optional[Path] = typer.Option(
        None,
        "--env-file",
        exists=True,
        file_okay=True,
        dir_okay=False,
        resolve_path=True,
        help="Path to a custom .env file loaded before command execution",
    ),
    harness: Optional[str] = typer.Option(None, "--harness", help="api, codex, claude, antigravity or opencode"),
    audio_harness: Optional[str] = typer.Option(None, "--audio-harness", help="Explicit audio route, e.g. antigravity or api"),
    image_harness: Optional[str] = typer.Option(None, "--image-harness", help="Explicit image route"),
    extra_body: Optional[str] = typer.Option(None, "--extra-body", help=EXTRA_BODY_HELP),
):
    """
    [bold]Versline[/bold] is a powerful toolkit for automated media processing.
    
    [underline]Features:[/underline]
    
    * :microphone: [bold green]Transcribe[/bold green]: Accurate audio-to-text with speaker identification context.
    * :globe_with_meridians: [bold blue]Download[/bold blue]: Integrated file downloader (supports auto-download in transcribe).
    * :gear: [bold yellow]Flexible ConfiTranslate[/bold blue]: Context-aware translation for documents
    
    [dim]Run 'versline COMMAND --help' for more info on specific commands.[/dim]
    """
    if env_file is not None:
        reload_settings(env_file=env_file)

    original = settings.llm
    settings.llm = original.model_copy(deep=True)
    ctx.call_on_close(lambda: setattr(settings, "llm", original))
    for kind, value in (("text", harness), ("audio", audio_harness), ("image", image_harness)):
        if value is not None:
            try:
                settings.llm.select(kind, value)
            except ValueError as exc:
                raise typer.BadParameter(str(exc)) from exc

    if extra_body:
        apply_extra_body_option(extra_body)

    configure_logging(verbose)
    if ctx.invoked_subcommand not in ("update", "init", "config", "bridge", "harness", "transcribe"):
        setup.maybe_notify_update()

def configure_logging(verbose: bool):
    logger.remove()
    level = "DEBUG" if verbose else "INFO"
    # Use a lambda to ensure we write to the current sys.stderr (which might be patched by rich)
    logger.add(lambda msg: sys.stderr.write(msg), level=level, format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>\n", colorize=True)

if __name__ == "__main__":
    app()
