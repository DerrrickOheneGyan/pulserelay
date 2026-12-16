from __future__ import annotations

import csv
import re
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from client.api import PulseRelayClient, PulseRelayError

app = typer.Typer(help="PulseRelay Client — Control your self-hosted social automation server.", no_args_is_help=True)
console = Console()

STATUS_STYLE = {"scheduled": "yellow", "published": "green", "failed": "red", "cancelled": "dim"}


def get_client() -> PulseRelayClient:
    return PulseRelayClient()


def _fail(exc: PulseRelayError) -> None:
    console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
    raise typer.Exit(code=1)


def _csv_list(value: Optional[str]) -> List[str]:
    return [v.strip() for v in re.split(r"[,;|]", value) if v.strip()] if value else []


def _when(at: Optional[str], in_minutes: Optional[int]) -> str:
    if at and in_minutes is not None:
        raise typer.BadParameter("Use either --at or --in-minutes, not both.")
    if at:
        try:
            dt = datetime.fromisoformat(at.replace("Z", "+00:00"))
        except ValueError:
            raise typer.BadParameter(f"Could not parse '{at}'. Use ISO format, e.g. 2026-12-25T09:00 (UTC).")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    minutes = 1 if in_minutes is None else in_minutes
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat()


def _status(status: str) -> str:
    return f"[{STATUS_STYLE.get(status, 'white')}]{status}[/]"


@app.command()
def health():
    """Verify connection between client and automation server."""
    try:
        data = get_client().health()
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold green]Connected to PulseRelay Server:[/bold green] {data}")


@app.command()
def platforms():
    """Show supported platforms and whether the server has credentials for them."""
    try:
        items = get_client().platforms()
    except PulseRelayError as exc:
        _fail(exc)
    table = Table(title="Platforms")
    table.add_column("Platform", style="cyan")
    table.add_column("Configured")
    table.add_column("Max length")
    table.add_column("Server env vars")
    for p in items:
        table.add_row(
            p["name"],
            "[green]yes[/green]" if p["configured"] else "[red]no[/red]",
            str(p["max_length"] or "-"),
            ", ".join(p["required_env"]) or "-",
        )
    console.print(table)


@app.command()
def stats():
    """Show queue counts by status."""
    try:
        data = get_client().stats()
    except PulseRelayError as exc:
        _fail(exc)
    for status, n in data["counts"].items():
        console.print(f"{_status(status):>22}  {n}")
    console.print(f"Total: {data['total']}   Next due (UTC): {data['next_scheduled_at'] or '-'}")


@app.command()
def schedule(
    content: str = typer.Argument(..., help="Text content to publish"),
    platforms: str = typer.Option("mock", "--platforms", "-p", help="Comma-separated: mock,x,linkedin,discord,mastodon,bluesky,telegram"),
    in_minutes: Optional[int] = typer.Option(None, "--in-minutes", "-m", help="Delay in minutes from now (default 1)"),
    at: Optional[str] = typer.Option(None, "--at", "-a", help="Absolute time, ISO format (naive = UTC)"),
    tags: Optional[str] = typer.Option(None, "--tags", "-t", help="Comma-separated hashtags without #"),
    repeat: str = typer.Option("none", "--repeat", "-r", help="none | daily | weekly"),
):
    """Schedule a post on the remote server."""
    run_at = _when(at, in_minutes)
    try:
        data = get_client().schedule(content, [p.lower() for p in _csv_list(platforms)], run_at, _csv_list(tags), repeat)
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold green]Scheduled Post #{data['id']}[/bold green] for {data['scheduled_at']}")


@app.command("import")
def import_csv(
    path: str = typer.Argument(..., help="CSV file with columns: content,platforms,scheduled_at[,tags,recurrence]"),
):
    """Bulk-schedule posts from a CSV file. List columns accept , ; or | separators."""
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as exc:
        console.print(f"[bold red]Error:[/bold red] {escape(str(exc))}")
        raise typer.Exit(code=1)

    client = get_client()
    ok = failed = 0
    for n, row in enumerate(rows, start=2):  # line 1 is the header
        try:
            data = client.schedule(
                (row.get("content") or "").strip(),
                [p.lower() for p in _csv_list(row.get("platforms"))] or ["mock"],
                _when((row.get("scheduled_at") or "").strip() or None, None),
                _csv_list(row.get("tags")),
                (row.get("recurrence") or "none").strip().lower(),
            )
            ok += 1
            console.print(f"line {n}: [green]scheduled #{data['id']}[/green]")
        except (PulseRelayError, typer.BadParameter) as exc:
            failed += 1
            console.print(f"line {n}: [red]skipped[/red] - {escape(str(exc))}")
    console.print(f"Done: {ok} scheduled, {failed} skipped.")
    if failed:
        raise typer.Exit(code=1)


@app.command("list")
def list_queue(
    status_filter: Optional[str] = typer.Option(None, "--status", "-s", help="scheduled | published | failed | cancelled"),
    limit: int = typer.Option(50, "--limit", "-n"),
):
    """Inspect the server's post queue and delivery history."""
    try:
        posts = get_client().list_posts(status_filter, limit=limit)
    except PulseRelayError as exc:
        _fail(exc)

    table = Table(title="PulseRelay Server Queue")
    table.add_column("ID", style="cyan")
    table.add_column("Status")
    table.add_column("Platforms")
    table.add_column("Scheduled (UTC)")
    table.add_column("Tries", justify="right")
    table.add_column("Content")
    for p in posts:
        table.add_row(
            str(p["id"]), _status(p["status"]), ", ".join(p["platforms"]),
            p["scheduled_at"], str(p["attempts"]), escape(p["content"][:45]),
        )
    console.print(table)


@app.command()
def show(post_id: int = typer.Argument(..., help="Post ID")):
    """Show one post with its per-platform delivery state."""
    try:
        p = get_client().get_post(post_id)
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold]Post #{p['id']}[/bold]  {_status(p['status'])}  repeat={p['recurrence']}")
    console.print(f"Scheduled: {p['scheduled_at']}   Next attempt: {p['next_attempt_at'] or '-'}   Published: {p['published_at'] or '-'}")
    console.print(f"Tags: {', '.join(p['tags']) or '-'}\n{escape(p['content'])}\n")
    for platform, d in p["deliveries"].items():
        err = f" - {escape(d['error'])}" if d.get("error") else ""
        console.print(f"  {platform}: {d['status']} (attempts {d['attempts']}){err}")
    if p["last_error"] and not p["deliveries"]:
        console.print(f"Last error: {escape(p['last_error'])}")


@app.command()
def edit(
    post_id: int = typer.Argument(..., help="Post ID"),
    content: Optional[str] = typer.Option(None, "--content", "-c"),
    platforms: Optional[str] = typer.Option(None, "--platforms", "-p"),
    at: Optional[str] = typer.Option(None, "--at", "-a", help="New time, ISO format (naive = UTC)"),
    in_minutes: Optional[int] = typer.Option(None, "--in-minutes", "-m"),
    tags: Optional[str] = typer.Option(None, "--tags", "-t"),
    repeat: Optional[str] = typer.Option(None, "--repeat", "-r"),
):
    """Edit or reschedule a post that has not been published yet."""
    changes: dict = {}
    if content is not None:
        changes["content"] = content
    if platforms is not None:
        changes["platforms"] = [p.lower() for p in _csv_list(platforms)]
    if at is not None or in_minutes is not None:
        changes["scheduled_at"] = _when(at, in_minutes)
    if tags is not None:
        changes["tags"] = _csv_list(tags)
    if repeat is not None:
        changes["recurrence"] = repeat
    if not changes:
        raise typer.BadParameter("Nothing to change. Pass at least one option.")
    try:
        data = get_client().edit_post(post_id, **changes)
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold green]Updated Post #{data['id']}[/bold green] ({data['status']}, {data['scheduled_at']})")


@app.command()
def trigger(post_id: int = typer.Argument(..., help="Post ID to publish immediately")):
    """Force the server to execute a post right away (also retries failed posts)."""
    try:
        data = get_client().trigger(post_id)
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold green]Triggered Post #{post_id}:[/bold green] {data['status']}")
    if data.get("last_error"):
        console.print(f"[yellow]{escape(data['last_error'])}[/yellow]")


@app.command()
def cancel(post_id: int = typer.Argument(..., help="Post ID to cancel")):
    """Cancel a queued post on the server."""
    try:
        get_client().cancel(post_id)
    except PulseRelayError as exc:
        _fail(exc)
    console.print(f"[bold yellow]Cancelled Post #{post_id}[/bold yellow]")


if __name__ == "__main__":
    app()
