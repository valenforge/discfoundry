from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from discfoundry.config import get_settings, is_containerized, save_settings_to_env
from discfoundry.utils import safe_filename, setup_logging

console = Console()
logger = logging.getLogger("discfoundry.cli")
app = typer.Typer(name="discfoundry", help="DiscFoundry - Disc ripping automation")


@app.callback()
def main() -> None:
    setup_logging()
    from discfoundry.database import close_db, init_db

    try:
        async def load_settings() -> None:
            await init_db()
            save_settings_to_env()
            await close_db()

        asyncio.run(load_settings())
    except Exception as exc:
        logger.warning("Unable to load database settings; using environment defaults: %s", exc)


@app.command()
def scan(
    device: Annotated[str, typer.Option("--device", "-d")] = "",
    json_output: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    import json as json_mod
    from discfoundry.services.makemkv import MakeMKVService

    dev = device
    mkv = MakeMKVService()

    console.print(f"[bold]Scanning disc in {dev}...[/bold]")
    result = mkv.scan_titles(dev)

    if json_output:
        console.print(json_mod.dumps(result.model_dump(), indent=2))
        return

    table = Table(title=f"Disc: {result.disc_title}")
    table.add_column("ID", style="dim", width=4)
    table.add_column("Name", style="bold")
    table.add_column("Chapters", width=8)
    table.add_column("Duration", width=10)
    table.add_column("Size", width=10)
    table.add_column("Playlist", width=10)

    for t in result.titles:
        table.add_row(
            str(t.id),
            t.name or "",
            str(t.chapters or ""),
            t.duration_text or "",
            t.size_text or "",
            t.playlist or "",
        )

    console.print(table)


@app.command()
def rip(
    device: Annotated[str, typer.Option("--device", "-d")] = "",
    title: Annotated[int, typer.Option("--title", "-t")] = -1,
    output: Annotated[str, typer.Option("--output", "-o")] = "",
    eject: Annotated[bool, typer.Option("--eject")] = False,
) -> None:
    from discfoundry.services.makemkv import MakeMKVService

    settings = get_settings()
    dev = device
    out = output or str(settings.rip_dir)
    mkv = MakeMKVService()

    console.print(f"[bold]Ripping title {title} from {dev}...[/bold]")

    def progress(line: str) -> None:
        console.print(f"  {line}", end="")

    result = mkv.rip_title(title, device=dev, output_dir=out, progress_callback=progress)

    if result.get("status") == "complete":
        console.print(f"\n[green]Rip complete![/green] Output: {result.get('output_file')}")
    else:
        console.print(f"\n[red]Rip failed![/red] {result.get('error', '')}")

    if eject:
        mkv.eject(dev)
        console.print("Disc ejected.")


@app.command()
def transcode(
    input_file: Annotated[str, typer.Argument()],
    output_file: Annotated[str, typer.Option("--output", "-o")] = "",
    preset: Annotated[str, typer.Option("--preset", "-p")] = "",
    quality: Annotated[int, typer.Option("--quality", "-q")] = 0,
) -> None:
    from discfoundry.services.transcode import TranscodeService

    settings = get_settings()
    out = output_file
    if not out:
        stem = Path(input_file).stem
        out = str(
            settings.transcode_dir
            / "unidentified"
            / (safe_filename(stem) or "unidentified")
            / f"{stem}_transcoded.mkv"
        )

    ts = TranscodeService()

    console.print(f"[bold]Transcoding {input_file}...[/bold]")

    def progress(current: int, maximum: int) -> None:
        pct = (current / max(maximum, 1)) * 100
        console.print(f"  Progress: {pct:.1f}%", end="\r")

    result = ts.transcode(
        input_file,
        out,
        preset=preset,
        quality=quality,
        progress_callback=progress,
    )

    if result.get("status") == "complete":
        console.print(f"\n[green]Transcode complete![/green] Output: {result.get('output_file')}")
    else:
        console.print(f"\n[red]Transcode failed![/red] {str(result.get('error', ''))[:200]}")


@app.command()
def verify(
    filepath: Annotated[str, typer.Argument()],
) -> None:
    from discfoundry.services.verification import VerificationService

    vs = VerificationService()
    result = vs.verify_file(filepath)

    if result.verified:
        console.print("[green]Verification passed![/green]")
    else:
        console.print(f"[red]Verification failed: {result.error}[/red]")
        return

    table = Table(title="Media Info")
    table.add_column("Property", style="bold")
    table.add_column("Value")
    table.add_row("Container", result.container_format or "")
    table.add_row("Video Codec", result.video_codec or "")
    table.add_row("Resolution", f"{result.video_width}x{result.video_height}" if result.video_width else "")
    table.add_row("Duration", str(result.duration_seconds or ""))
    table.add_row("MD5", result.md5_hash or "")
    console.print(table)


@app.command()
def dedupe(
    directory: Annotated[str, typer.Argument()],
    dry_run: Annotated[bool, typer.Option("--dry-run/--delete")] = True,
) -> None:
    from discfoundry.services.dedupe import DedupeService

    ds = DedupeService()
    duplicates = ds.find_duplicates(directory)

    if not duplicates:
        console.print("[green]No duplicates found.[/green]")
        return

    table = Table(title=f"Found {len(duplicates)} duplicate(s)")
    table.add_column("Duplicate", style="red")
    table.add_column("Keep", style="green")

    for dup, original in duplicates:
        table.add_row(Path(dup).name, Path(original).name)

    console.print(table)

    if dry_run:
        console.print("[dim]Dry run - no files deleted. Use --delete to remove.[/dim]")
    else:
        ds.remove_duplicates(directory, dry_run=False)
        console.print("[yellow]Duplicates removed.[/yellow]")


@app.command()
def serve(
    host: Annotated[str, typer.Option("--host")] = "",
    port: Annotated[int, typer.Option("--port")] = 0,
    reload: Annotated[bool, typer.Option("--reload")] = False,
) -> None:
    import uvicorn

    settings = get_settings()
    if is_containerized():
        h = host or os.getenv("DISCFOUNDRY_WEB_HOST", "0.0.0.0")
        p = port or int(os.getenv("DISCFOUNDRY_WEB_PORT", "8320"))
    else:
        h = host or settings.web_host
        p = port or settings.web_port

    console.print(f"[bold green]Starting DiscFoundry web UI on {h}:{p}[/bold green]")
    uvicorn.run(
        "discfoundry.ui:app",
        host=h,
        port=p,
        reload=reload,
    )


@app.command()
def doctor() -> None:
    from discfoundry.cli.doctor import run_diagnostics

    run_diagnostics()
