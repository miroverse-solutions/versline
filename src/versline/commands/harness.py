"""Inspect locally installed CLI agents without submitting model requests."""
import shutil

import typer

from versline.config import settings
from versline.services.harnesses import ADAPTERS, HarnessError, check, login_status

app = typer.Typer(help="Inspect CLI harnesses (no model calls).")


@app.command("list")
def list_harnesses():
    """List supported agents and their possible inputs, subject to model support."""
    for name, adapter in ADAPTERS.items():
        path = shutil.which(adapter.binary) or "not installed"
        typer.echo(f"{name}: {path} [{', '.join(adapter.kinds)}]")


@app.command()
def doctor():
    """Check versions, required flags and available local login status without a model request."""
    failed = False
    for kind in ("text", "image", "audio"):
        name = settings.llm.route(kind)
        typer.echo(f"{kind}: {settings.llm.label(kind)}")
        if name != "api" and kind not in ADAPTERS[name].kinds:
            typer.echo(f"  Unsupported input. Set --{kind}-harness before using {kind}.")
    for name in ADAPTERS:
        try:
            path, version = check(name)
            status, missing = login_status(name, path)
            typer.echo(f"{name}: {version} ({path}) — {status}")
            if missing and any(settings.llm.route(k) == name for k in ("text", "image", "audio")):
                failed = True
        except HarnessError as exc:
            typer.echo(f"{name}: {exc}")
            if any(settings.llm.route(k) == name for k in ("text", "image", "audio")):
                failed = True
    typer.echo("No model calls. Billing and quota depend on the selected CLI account.")
    if failed:
        raise typer.Exit(1)
