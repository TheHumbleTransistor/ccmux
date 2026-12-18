"""Rich table and info display for ccmux."""

import subprocess
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from ccmux import state
from ccmux.git_ops import get_branch_name
from ccmux.notes import note_plain, note_text
from ccmux.naming import is_session_window_active

console = Console()


def display_session_table() -> None:
    """Display a table of sessions."""
    sessions = state.get_all_sessions()

    if not sessions:
        console.print(f"\n[yellow]No sessions found.[/yellow]")
        return

    table = Table(title="Claude Code Sessions", show_header=True)
    table.add_column("Repository", style="yellow")
    table.add_column("Session", style="cyan", no_wrap=True)
    table.add_column("Type", style="green")
    table.add_column("Branch")
    table.add_column("Note", style="dim")
    table.add_column("Status", style="bold")
    table.add_column("Window", style="blue")
    table.add_column("Path", style="dim")

    active_count = 0
    for sess in sessions:
        row = _build_session_row(sess)
        if row["is_active"]:
            active_count += 1
        table.add_row(
            row["repo_name"], sess.name, row["session_type"],
            row["branch"], row["note"], row["status"], row["tmux_window_name"],
            str(sess.session_path),
        )

    console.print()
    console.print(table)
    console.print()

    total_count = len(sessions)
    console.print(f"Total: {total_count} sessions, {active_count} active, {total_count - active_count} inactive")
    console.print()


def _build_session_row(sess) -> dict:
    """Build display data for one session row."""
    repo_name = Path(sess.repo_path).name
    session_type = "worktree" if sess.is_worktree else "root"

    branch_raw = get_branch_name(sess.session_path)
    if branch_raw == "HEAD":
        branch = "[dim](detached)[/dim]"
    elif branch_raw == "(unknown)":
        branch = branch_raw
    else:
        branch = f"[magenta]{branch_raw}[/magenta]"

    tmux_window_name = ""
    status = "[dim]\u25cb Inactive[/dim]"
    is_active = is_session_window_active(sess.tmux_cc_window_id)

    if is_active:
        tmux_window_name = _get_window_display_name(sess.tmux_cc_window_id)
        status = "[green]\u25cf Active[/green]"

    note = note_text(sess.note or "")
    if len(note_plain(sess.note or "")) > 30:
        note.truncate(27)
        note.append("...")

    return {
        "repo_name": repo_name,
        "session_type": session_type,
        "branch": branch,
        "note": note,
        "status": status,
        "tmux_window_name": tmux_window_name,
        "is_active": is_active,
    }


def _get_window_display_name(tmux_window_id: Optional[str]) -> str:
    """Get the display name of a tmux window by ID."""
    if not tmux_window_id:
        return ""
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-t", tmux_window_id, "-p", "#{window_name}"],
            capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()
    except subprocess.CalledProcessError:
        return ""


def show_session_info(session_name: str, session_data) -> None:
    """Display info about a specific session."""
    repo_name = Path(session_data.repo_path).name
    session_path = Path(session_data.session_path)
    is_worktree = session_data.is_worktree

    branch = get_branch_name(str(session_path))
    if branch == "HEAD":
        branch = "(detached)"

    console.print(f"\n[bold cyan]Session:[/bold cyan]    {session_name}")
    console.print(f"[bold cyan]Repository:[/bold cyan] {repo_name}")
    console.print(f"[bold cyan]Type:[/bold cyan]       {'worktree' if is_worktree else 'main repo'}")
    console.print(f"[bold cyan]Branch:[/bold cyan]     {branch}")
    note = session_data.note or "(none)"
    console.print(f"[bold cyan]Note:[/bold cyan]       {escape(note)}")
    console.print(f"[bold cyan]Path:[/bold cyan]       {session_path}\n")
