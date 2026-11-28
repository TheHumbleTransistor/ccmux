"""Session layout management: sidebar hooks, outer session, bash windows."""

import fcntl
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from ccmux import state
from ccmux.config import LayoutConfig, get_layout_config
from ccmux.display import console
from ccmux.naming import (
    BASH_PANE_HEIGHT,
    BASH_SESSION,
    INNER_SESSION,
    OUTER_SESSION,
    SIDEBAR_WIDTH,
    expanded_sidebar_width,
)
from ccmux.tmux_ops import (
    create_session_simple,
    create_tmux_session,
    create_tmux_window,
    get_tmux_windows,
    kill_tmux_session,
    resize_pane,
    respawn_pane,
    select_pane,
    set_hook,
    set_session_option,
    set_window_option,
    split_window,
    tmux_session_exists,
    unset_hook,
)
from ccmux.ui.sidebar.process_id import SIDEBAR_PIDS_DIR
from ccmux.ui.tmux import (
    apply_claude_inner_session_config,
    apply_outer_session_config,
    apply_server_global_config,
)

HOOKS_DIR = Path.home() / ".ccmux" / "hooks"
LAYOUT_LOCK = Path.home() / ".ccmux" / "layout.lock"
LAYOUT_SETTLE_FILE = Path.home() / ".ccmux" / "layout-settle"
RESIZE_SETTLE_SECONDS = 1.0   # apply the layout only once the window has stopped resizing this long


def _send_sigwinch_to_pane(target: str) -> None:
    """Send SIGWINCH to the process in a tmux pane so it recalculates layout."""
    try:
        result = subprocess.run(
            ["tmux", "display-message", "-t", target, "-p", "#{pane_pid}"],
            capture_output=True, text=True, check=True,
        )
        pid = int(result.stdout.strip())
        os.kill(pid, signal.SIGWINCH)
    except (subprocess.CalledProcessError, ValueError, ProcessLookupError):
        pass


# ---------------------------------------------------------------------------
# Sidebar communication
# ---------------------------------------------------------------------------

def notify_sidebars() -> None:
    """Send SIGUSR1 to all active sidebar processes."""
    if not SIDEBAR_PIDS_DIR.is_dir():
        return
    for pid_file in SIDEBAR_PIDS_DIR.iterdir():
        if not pid_file.suffix == ".pid":
            continue
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGUSR1)
        except (ProcessLookupError, ValueError):
            try:
                pid_file.unlink(missing_ok=True)
            except OSError:
                pass
        except PermissionError:
            pass


def install_inner_hook() -> None:
    """Install hooks on the inner session for sidebar refresh and bash sync."""
    HOOKS_DIR.mkdir(parents=True, exist_ok=True)
    script_path = HOOKS_DIR / "notify-sidebar.sh"

    script_content = _build_hook_script()
    script_path.write_text(script_content)
    script_path.chmod(0o755)

    set_hook(INNER_SESSION, "alert-bell",
             f"run-shell '{script_path}'")
    set_hook(INNER_SESSION, "after-select-window",
             f"run-shell '{script_path}'")
    set_hook(INNER_SESSION, "alert-activity",
             f"run-shell '{script_path}'")


def _build_hook_script() -> str:
    """Build the shell script content for the inner hook."""
    return f"""\
#!/bin/sh
WIN=$(tmux display-message -t "{INNER_SESSION}" -p '#{{window_name}}' 2>/dev/null)
if [ -n "$WIN" ]; then
    if ! tmux select-window -t "{BASH_SESSION}:$WIN" 2>/dev/null; then
        DIR=$(tmux display-message -t "{INNER_SESSION}" -p '#{{pane_current_path}}' 2>/dev/null)
        [ -z "$DIR" ] && DIR="$HOME"
        tmux new-window -t "{BASH_SESSION}" -n "$WIN" -c "$DIR" \
            "export CCMUX_SESSION=$WIN; export COLORTERM=truecolor; while true; do \\$SHELL; done" 2>/dev/null
        tmux set-option -w -t "{BASH_SESSION}:$WIN" window-style 'bg=#1e1e1e' 2>/dev/null
        SID=$(tmux display-message -t "{INNER_SESSION}" -p '#{{@ccmux_sid}}' 2>/dev/null)
        [ -n "$SID" ] && tmux set-option -w -t "{BASH_SESSION}:$WIN" @ccmux_sid "$SID" 2>/dev/null
        tmux select-window -t "{BASH_SESSION}:$WIN" 2>/dev/null
    fi
fi
for f in "$HOME/.ccmux/sidebar_pids"/*.pid; do
    [ -f "$f" ] && kill -USR1 "$(cat "$f")" 2>/dev/null
done
"""


def uninstall_inner_hook() -> None:
    """Remove the alert-bell and after-select-window hooks from the inner session."""
    for hook_name in ("alert-bell", "after-select-window", "alert-activity"):
        unset_hook(INNER_SESSION, hook_name)
    script_path = HOOKS_DIR / "notify-sidebar.sh"
    try:
        script_path.unlink(missing_ok=True)
    except OSError:
        pass
    # Clean up the detach hook and restore default keybinding
    try:
        (HOOKS_DIR / "detach-outer.sh").unlink(missing_ok=True)
    except OSError:
        pass
    _restore_detach_key()


# ---------------------------------------------------------------------------
# Detach helper: correct-terminal detach for nested sessions
# ---------------------------------------------------------------------------


def install_detach_hook() -> None:
    """Install the detach-outer.sh helper script used by the wrapper and keybinding."""
    HOOKS_DIR.mkdir(parents=True, exist_ok=True)
    script_path = HOOKS_DIR / "detach-outer.sh"
    script_content = f"""\
#!/bin/sh
OUTER="{OUTER_SESSION}"
CLIENT=$(tmux list-clients -t "$OUTER" -F '#{{client_activity}}:#{{client_tty}}' 2>/dev/null \\
    | sort -t: -k1 -rn | head -1 | cut -d: -f2-)
[ -n "$CLIENT" ] && tmux detach-client -t "$CLIENT"
"""
    script_path.write_text(script_content)
    script_path.chmod(0o755)


def _rebind_detach_key() -> None:
    """Rebind prefix-d in the outer session so it detaches the correct terminal.

    Uses ``if-shell`` to check if the active pane belongs to a ccmux inner
    or bash session. If so, runs detach-outer.sh; otherwise, falls through
    to the normal ``detach-client``.
    """
    hook_path = HOOKS_DIR / "detach-outer.sh"
    # The if-shell test checks whether the current session name starts with
    # "ccmux-inner" or "ccmux-bash" (the nested sessions).
    subprocess.run(
        [
            "tmux", "bind-key", "-T", "prefix", "d",
            "if-shell",
            f"tmux display-message -p '#{{session_name}}' | grep -qE '^({INNER_SESSION}|{BASH_SESSION})$'",
            f"run-shell '{hook_path}'",
            "detach-client",
        ],
        capture_output=True,
    )


def _restore_detach_key() -> None:
    """Restore prefix-d to the default detach-client behavior."""
    subprocess.run(
        ["tmux", "bind-key", "-T", "prefix", "d", "detach-client"],
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# Outer session management
# ---------------------------------------------------------------------------

def _sidebar_command() -> str:
    python_exe = sys.executable or "python3"
    return (
        f"TERM=tmux-256color COLORTERM=truecolor {python_exe} -m ccmux.ui.sidebar ; "
        f"echo 'Sidebar exited. Press enter to close.' ; read"
    )


def _install_outer_hooks() -> None:
    install_inner_hook()
    install_detach_hook()
    _rebind_detach_key()
    install_layout_hook()


def _layout_sync_command() -> str:
    python_exe = sys.executable or "python3"
    return f"{python_exe} -m ccmux layout-sync"


def install_layout_hook() -> None:
    """Re-run the adaptive layout when the outer window changes size, a client attaches, or focus moves."""
    cmd = f"run-shell -b '{_layout_sync_command()}'"
    # Resizes come in bursts while a window edge is dragged (or a phone keyboard animates): wait until
    # the size has settled, so the panes are rearranged once, after the terminal has finished redrawing.
    # window-resized is a window hook: set on the window (-w); a session-level one never fires.
    settle_cmd = f"run-shell -b '{_layout_sync_command()} --settle'"
    subprocess.run(["tmux", "set-hook", "-w", "-t", f"{OUTER_SESSION}:0", "window-resized", settle_cmd],
                   capture_output=True)
    set_hook(OUTER_SESSION, "client-attached", cmd)
    # Focus changes (click, tap, keys) collapse/expand the sidebar. A pane hook, inherited from the window.
    subprocess.run(["tmux", "set-hook", "-w", "-t", f"{OUTER_SESSION}:0", "pane-focus-in", cmd],
                   capture_output=True)


def restart_sidebar() -> bool:
    """Respawn the sidebar pane in place. Returns False if the respawn failed.

    The sidebar isn't always pane 0: the compact layout moves it to the bottom. Find it by
    what it runs; pane 0 is only the fallback (during creation it holds a placeholder).
    """
    target = _find_sidebar_pane(f"{OUTER_SESSION}:0") or f"{OUTER_SESSION}:0.0"
    if not respawn_pane(target, _sidebar_command()):
        return False
    _send_sigwinch_to_pane(target)
    return True


def reload_outer_session() -> bool:
    """Reapply tmux config and hooks and restart the sidebar, keeping clients attached.

    Creates the outer session instead when it is not running. Returns False if
    the sidebar could not be (re)started.
    """
    if not tmux_session_exists(OUTER_SESSION):
        create_outer_session()
        return tmux_session_exists(OUTER_SESSION)
    apply_server_global_config()
    apply_outer_session_config(OUTER_SESSION)
    apply_claude_inner_session_config(INNER_SESSION)
    _install_outer_hooks()
    ok = restart_sidebar()
    sync_layout()   # fit the layout to the current size now, not only on the next resize
    return ok


def create_outer_session() -> None:
    """Create the outer tmux session with sidebar, inner client, and bash pane."""
    if tmux_session_exists(OUTER_SESSION) or not tmux_session_exists(INNER_SESSION):
        return

    try:
        # Phase 1: Create session with placeholder, build pane layout.
        # Starting the sidebar here would expose it to a storm of SIGWINCH
        # signals as panes are split and resized, causing Textual to crash.
        create_session_simple(OUTER_SESSION, "sleep infinity")
        apply_server_global_config()
        apply_outer_session_config(OUTER_SESSION)
        if tmux_session_exists(BASH_SESSION):
            split_window(f"{OUTER_SESSION}:0.0", "-v", str(BASH_PANE_HEIGHT), _bash_attach_command())
        split_window(f"{OUTER_SESSION}:0.0", "-h", "50%",
                     f"TMUX= tmux attach -t ={INNER_SESSION}")
        resize_pane(f"{OUTER_SESSION}:0.0", SIDEBAR_WIDTH)

        # Phase 2: Layout is stable — start the real sidebar.
        if not restart_sidebar():
            print(
                f"ccmux: failed to start sidebar in '{OUTER_SESSION}' (respawn-pane failed)",
                file=sys.stderr,
            )
            return
        _install_outer_hooks()
    except Exception as exc:
        print(
            f"ccmux: failed to create outer session '{OUTER_SESSION}': {exc}",
            file=sys.stderr,
        )


def ensure_outer_session() -> None:
    """Ensure the outer session exists; create if missing."""
    if not tmux_session_exists(INNER_SESSION):
        return
    if tmux_session_exists(OUTER_SESSION):
        install_inner_hook()
        install_detach_hook()
        return
    create_outer_session()


def kill_outer_session() -> bool:
    """Kill the outer tmux session and its associated bash session."""
    kill_tmux_session(BASH_SESSION)
    return kill_tmux_session(OUTER_SESSION)


# ---------------------------------------------------------------------------
# Bash window management
# ---------------------------------------------------------------------------

def create_bash_window(session_name: str, working_dir: str,
                       shell_launch: str = "$SHELL",
                       repo_root: str = "") -> str | None:
    """Create a window in the bash session for a session. Returns window ID or None."""
    rel_dir = os.path.relpath(working_dir, repo_root) if repo_root else "."
    if not rel_dir:
        rel_dir = "."
    bash_cmd = (
        f"export CCMUX_SESSION={session_name}; "
        f"export CCMUX_REPO_ROOT={repo_root}; "
        f"export CCMUX_SESSION_RELATIVE_DIR={rel_dir}; "
        f"export COLORTERM=truecolor; "
        f"while true; do {shell_launch}; done"
    )
    try:
        if not tmux_session_exists(BASH_SESSION):
            window_id = _create_bash_session(BASH_SESSION, session_name, working_dir, bash_cmd)
        else:
            if session_name in get_tmux_windows(BASH_SESSION):
                return None
            window_id = create_tmux_window(BASH_SESSION, session_name, working_dir, bash_cmd)
        set_window_option(f"{BASH_SESSION}:{session_name}", "window-style", "bg=#1e1e1e")
        return window_id
    except Exception:
        return None


def _create_bash_session(bash: str, session_name: str, working_dir: str, bash_cmd: str) -> str | None:
    """Create a new bash tmux session with status off and mouse on. Returns window ID."""
    window_id = create_tmux_session(bash, session_name, working_dir, bash_cmd)
    set_session_option(bash, "status", "off")
    set_session_option(bash, "mouse", "on")
    set_session_option(bash, "window-size", "latest")
    return window_id




# ---------------------------------------------------------------------------
# Adaptive layout: the bash pane follows the window size
# ---------------------------------------------------------------------------

def _bash_attach_command() -> str:
    return f"TMUX= tmux attach -t ={BASH_SESSION}"


def is_compact(width: int, height: int, config: LayoutConfig) -> bool:
    """A window this small (a phone) gets the compact layout: no bash pane."""
    return width < config.compact_width or height < config.compact_height


def _tmux_out(*args: str) -> str:
    result = subprocess.run(["tmux", *args], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def _window_size(target: str) -> tuple[int, int] | None:
    out = _tmux_out("display-message", "-t", target, "-p", "#{window_width} #{window_height}")
    try:
        width, height = (int(v) for v in out.split())
    except ValueError:
        return None
    return width, height


def _find_pane(target: str, marker: str) -> str | None:
    """Pane id of the outer window's pane whose start command contains *marker*, if any."""
    out = _tmux_out("list-panes", "-t", target, "-F", "#{pane_id}\t#{pane_start_command}")
    for line in out.splitlines():
        pane_id, _, start = line.partition("\t")
        if marker in start:
            return pane_id
    return None


def _find_bash_pane(target: str) -> str | None:
    """The bash viewer pane (attached to the bash session)."""
    return _find_pane(target, f"={BASH_SESSION}")


def _find_sidebar_pane(target: str) -> str | None:
    """The sidebar pane (runs ccmux.ui.sidebar)."""
    return _find_pane(target, "ccmux.ui.sidebar")


def _sidebar_is_bar(pane: str) -> bool:
    """True when the sidebar spans the window's full width along the bottom (the compact layout's bar)."""
    out = _tmux_out("display-message", "-t", pane, "-p", "#{pane_at_bottom} #{pane_width} #{window_width}")
    parts = out.split()
    return len(parts) == 3 and parts[0] == "1" and parts[1] == parts[2]


def _move_sidebar(pane: str, target: str, bar: bool, window_width: int) -> None:
    """Move the sidebar pane: a 1-row bar along the bottom (compact), or back to the left column (full).

    join-pane needs a destination pane other than the one being moved (the sidebar is often the
    active pane, which is what a bare window target would resolve to), so name another pane.
    """
    others = [p for p in _tmux_out("list-panes", "-t", target, "-F", "#{pane_id}").splitlines() if p != pane]
    if not others:
        return
    if bar:
        args = ["join-pane", "-d", "-f", "-v", "-l", "1", "-s", pane, "-t", others[0]]
    else:
        args = ["join-pane", "-d", "-f", "-h", "-b", "-l", str(expanded_sidebar_width(window_width)),
                "-s", pane, "-t", others[0]]
    subprocess.run(["tmux", *args], capture_output=True)


def desktop_auto_hide(config: LayoutConfig) -> bool:
    """Desktop auto-hide: the About page toggle (a saved sidebar pref) wins over config.toml."""
    pref = state.get_sidebar_prefs().get("auto_hide")
    return pref if pref is not None else config.auto_hide


def bar_expanded_height(window_height: int) -> int:
    """An opened bottom bar: two thirds of the window, at least 10 rows, leaving Claude 4."""
    return max(1, min(window_height - 4, max(10, window_height * 2 // 3)))


def sidebar_target_size(window: tuple[int, int], bar: bool, focused: bool,
                        config: LayoutConfig, auto_hide: bool) -> tuple[str, int]:
    """("-x" | "-y", size) for the sidebar pane: who has focus decides collapsed or expanded.

    Bottom bar (compact): 1 row unless focused. Left column (full): full width, or the strip
    when desktop auto-hide is on and it isn't focused.
    """
    width, height = window
    if bar:
        return "-y", bar_expanded_height(height) if focused else 1
    if focused or not auto_hide:
        return "-x", expanded_sidebar_width(width)
    return "-x", config.strip_width


def _fit_sidebar(target: str, active: str, size: tuple[int, int], config: LayoutConfig,
                 auto_hide: bool) -> bool:
    """Resize the sidebar pane for the current focus. Returns True if it changed."""
    sidebar = _find_sidebar_pane(target)
    if sidebar is None:
        return False
    bar = _sidebar_is_bar(sidebar)
    flag, want = sidebar_target_size(size, bar, sidebar == active, config, auto_hide)
    current = _tmux_out("display-message", "-t", sidebar, "-p",
                        "#{pane_height}" if flag == "-y" else "#{pane_width}")
    if current == str(want):
        return False
    subprocess.run(["tmux", "resize-pane", "-t", sidebar, flag, str(want)], capture_output=True)
    return True


def sync_layout(config: LayoutConfig | None = None, auto_hide: bool | None = None) -> str:
    """Fit the outer window's layout to its current size and focus.

    Compact (a phone): no bash pane, and the sidebar becomes a 1-row bar along the bottom
    (it expands upward when focused). Full: the sidebar is the left column and the bash pane
    runs full width along the bottom. Then the sidebar is sized for who has focus: expanded
    when focused, else collapsed (the bar always; the column only with desktop auto-hide).
    Returns "compact", "full", "resized" (only the sidebar's size changed) or "unchanged".
    Serialized with a lock so a burst of hooks can't race; each run re-reads the current state.
    """
    target = f"{OUTER_SESSION}:0"
    if not tmux_session_exists(OUTER_SESSION):
        return "unchanged"
    config = config or get_layout_config()
    LAYOUT_LOCK.parent.mkdir(parents=True, exist_ok=True)
    with open(LAYOUT_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        size = _window_size(target)
        if size is None:
            return "unchanged"
        width, _height = size
        active = _tmux_out("display-message", "-t", target, "-p", "#{pane_id}")
        try:
            result = _sync_locked(target, size, width, config)
        finally:
            # Moving or killing panes can shift focus; give it back to the pane the user was in.
            if active and _tmux_out("display-message", "-t", target, "-p", "#{pane_id}") != active:
                subprocess.run(["tmux", "select-pane", "-t", active], capture_output=True)
        hide = desktop_auto_hide(config) if auto_hide is None else auto_hide
        if _fit_sidebar(target, active, size, config, hide) and result == "unchanged":
            result = "resized"
        return result


def _sync_locked(target: str, size: tuple[int, int], width: int, config: LayoutConfig) -> str:
    bash_pane = _find_bash_pane(target)
    sidebar = _find_sidebar_pane(target)
    changed = False
    if is_compact(*size, config):
        if bash_pane is not None:
            subprocess.run(["tmux", "kill-pane", "-t", bash_pane], capture_output=True)
            changed = True
        if sidebar is not None and not _sidebar_is_bar(sidebar):
            _move_sidebar(sidebar, target, bar=True, window_width=width)
            changed = True
        return "compact" if changed else "unchanged"
    if sidebar is not None and _sidebar_is_bar(sidebar):
        # Back to the left column first, so the bash pane added next spans the full width beneath.
        if bash_pane is not None:
            subprocess.run(["tmux", "kill-pane", "-t", bash_pane], capture_output=True)
            bash_pane = None
        _move_sidebar(sidebar, target, bar=False, window_width=width)
        changed = True
    if bash_pane is None and tmux_session_exists(BASH_SESSION):
        # Full width along the bottom (-f), without taking focus (-d).
        subprocess.run(
            ["tmux", "split-window", "-d", "-f", "-v", "-l", str(BASH_PANE_HEIGHT),
             "-t", target, _bash_attach_command()],
            capture_output=True,
        )
        changed = True
    return "full" if changed else "unchanged"



def wait_for_settle(delay: float = RESIZE_SETTLE_SECONDS, marker: Path | None = None) -> bool:
    """Debounce: record this request, wait *delay*, and return True only if no newer request came in.

    Each resize hook run calls this; during a burst of resizes only the last caller proceeds.
    """
    marker = marker or LAYOUT_SETTLE_FILE
    marker.parent.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}-{time.monotonic_ns()}"
    marker.write_text(token)
    time.sleep(delay)
    try:
        return marker.read_text() == token
    except OSError:
        return False
