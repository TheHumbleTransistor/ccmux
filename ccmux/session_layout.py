"""Session layout management: sidebar hooks, outer session, bash windows."""

import fcntl
import os
import re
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
    BASH_MIN_INNER_HEIGHT,
    OUTER_SESSION,
    SIDEBAR_MIN_INNER_WIDTH,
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

    # -b: tmux must never wait on the script. Blocking hooks piled up 728 deep and
    # exhausted the task limit, crashing every session (#76). The script serializes itself.
    for hook_name in ("alert-bell", "after-select-window", "alert-activity"):
        set_hook(INNER_SESSION, hook_name, f"run-shell -b '{script_path}'")


def _build_hook_script() -> str:
    """Build the shell script content for the inner hook."""
    return f"""\
#!/bin/sh
# One copy at a time: a burst of alerts must not fork hundreds of copies (#76).
LOCK="$HOME/.ccmux/hooks/.notify-sidebar.lock"
if command -v flock >/dev/null 2>&1 && mkdir -p "${{LOCK%/*}}" 2>/dev/null; then
    exec 9>"$LOCK"
    flock -w 3 9 || exit 0
fi
# Never let a tmux server that stops answering hold a copy forever.
if command -v timeout >/dev/null 2>&1; then
    tmux() {{ timeout 5 tmux "$@"; }}  # timeout execs the binary, not this function
fi
WIN=$(tmux display-message -t "{INNER_SESSION}" -p '#{{window_name}}' 2>/dev/null)
if [ -n "$WIN" ]; then
    # Find the bash window by @ccmux_sid, else by exact name, and select it by id. Never by
    # name: a failed name select used to create a duplicate, which made the next one
    # ambiguous, and so on (#76).
    SID=$(tmux display-message -t "{INNER_SESSION}" -p '#{{@ccmux_sid}}' 2>/dev/null)
    BWIN=""
    [ -n "$SID" ] && BWIN=$(tmux list-windows -t "={BASH_SESSION}" -F '#{{window_id}} #{{@ccmux_sid}}' 2>/dev/null \
        | awk -v sid="$SID" '$2 == sid {{ print $1; exit }}')
    [ -z "$BWIN" ] && BWIN=$(tmux list-windows -t "={BASH_SESSION}" -F '#{{window_id}} #{{window_name}}' 2>/dev/null \
        | awk -v name="$WIN" 'substr($0, index($0, " ") + 1) == name {{ print $1; exit }}')
    if [ -n "$BWIN" ]; then
        tmux select-window -t "$BWIN" 2>/dev/null
    else
        DIR=$(tmux display-message -t "{INNER_SESSION}" -p '#{{pane_current_path}}' 2>/dev/null)
        [ -z "$DIR" ] && DIR="$HOME"
        BWIN=$(tmux new-window -P -F '#{{window_id}}' -t "={BASH_SESSION}:" -n "$WIN" -c "$DIR" \
            "export CCMUX_SESSION=$WIN; export COLORTERM=truecolor; while true; do \\$SHELL; done" 2>/dev/null)
        if [ -n "$BWIN" ]; then
            tmux set-option -w -t "$BWIN" window-style 'bg=#1e1e1e' 2>/dev/null
            [ -n "$SID" ] && tmux set-option -w -t "$BWIN" @ccmux_sid "$SID" 2>/dev/null
        fi
    fi
fi
# The mobile status bar's "repo: session" label (outer window option @ccmux_label).
REPO=$(tmux display-message -t "{INNER_SESSION}" -p '#{{pane_start_command}}' 2>/dev/null | sed -n 's/.*CCMUX_REPO_ROOT=\\([^;]*\\);.*/\\1/p')
if [ -n "$WIN" ]; then
    LABEL="$WIN"; [ -n "$REPO" ] && LABEL="$(basename "$REPO"): $WIN"
    # Clip to the room left of the tabs (never cover them); see fit_label().
    ROOM=$(( $(tmux display-message -t "{OUTER_SESSION}:0" -p '#{{window_width}}' 2>/dev/null || echo 0) - {LABEL_RESERVED} ))
    if [ "$ROOM" -lt 2 ]; then LABEL=""
    elif [ "${{#LABEL}}" -gt "$ROOM" ]; then LABEL="$(printf '%s' "$LABEL" | cut -c1-$((ROOM - 1)))…"; fi
    tmux set-option -w -t "{OUTER_SESSION}:0" @ccmux_label "$LABEL" 2>/dev/null
    tmux refresh-client -S 2>/dev/null
fi
for f in "$HOME/.ccmux/sidebar_pids"/*.pid; do
    [ -f "$f" ] || continue
    # A sidebar killed without cleanup leaves its pid file: drop it rather than fail the hook.
    kill -USR1 "$(cat "$f")" 2>/dev/null || rm -f "$f"
done
exit 0   # tmux shows "returned 1" in the active pane for any non-zero exit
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
    install_view_buttons()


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
    """True for a sidebar left at the bottom by an earlier build (moved back on the next full layout)."""
    out = _tmux_out("display-message", "-t", pane, "-p", "#{pane_at_bottom} #{pane_width} #{window_width}")
    parts = out.split()
    return len(parts) == 3 and parts[0] == "1" and parts[1] == parts[2]


# Mobile mode shows one pane at a time (tmux zoom) with a status bar of buttons, one per pane.
VIEWS = {"projects": "ccmux.ui.sidebar", "agent": f"={INNER_SESSION}", "terminal": f"={BASH_SESSION}"}
VIEW_ALIASES = {"claude": "agent", "bash": "terminal", "sessions": "projects"}


def desktop_auto_hide(config: LayoutConfig) -> bool:
    """Desktop auto-hide: the About page toggle (a saved sidebar pref) wins over config.toml."""
    pref = state.get_sidebar_prefs().get("auto_hide")
    return pref if pref is not None else config.auto_hide


def sidebar_target_width(window_width: int, focused: bool, config: LayoutConfig, auto_hide: bool,
                         expanded: int | None = None) -> int:
    """Desktop sidebar column: full width (the user's, if they dragged it), or the strip when
    auto-hide is on and it isn't focused."""
    if focused or not auto_hide:
        if expanded is None:
            return expanded_sidebar_width(window_width)
        return max(1, min(expanded, window_width - SIDEBAR_MIN_INNER_WIDTH))
    return config.strip_width


def _fit_sidebar(target: str, active: str, window_width: int, config: LayoutConfig, auto_hide: bool,
                 expanded: int | None = None) -> bool:
    """Resize the desktop sidebar column for the current focus. Returns True if it changed."""
    sidebar = _find_sidebar_pane(target)
    if sidebar is None:
        return False
    want = sidebar_target_width(window_width, sidebar == active, config, auto_hide, expanded)
    if _tmux_out("display-message", "-t", sidebar, "-p", "#{pane_width}") == str(want):
        return False
    subprocess.run(["tmux", "resize-pane", "-t", sidebar, "-x", str(want)], capture_output=True)
    return True


def _is_zoomed(target: str) -> bool:
    return _tmux_out("display-message", "-t", target, "-p", "#{window_zoomed_flag}") == "1"


def _set_status(on: bool) -> bool:
    """Show or hide the outer session's status bar (the mobile buttons). Returns True if it changed."""
    want = "on" if on else "off"
    if _tmux_out("show-options", "-v", "-t", OUTER_SESSION, "status") == want:
        return False
    subprocess.run(["tmux", "set-option", "-t", OUTER_SESSION, "status", want], capture_output=True)
    return True


def session_label() -> str:
    """\"repo: session\" for the Claude session shown in the inner session (the mobile status bar's label)."""
    win = _tmux_out("display-message", "-t", INNER_SESSION, "-p", "#{window_name}")
    start = _tmux_out("display-message", "-t", INNER_SESSION, "-p", "#{pane_start_command}")
    m = re.search(r"CCMUX_REPO_ROOT=([^;]*);", start)
    repo = os.path.basename(m.group(1).rstrip("/")) if m and m.group(1) else ""
    if not win:
        return repo
    return f"{repo}: {win}" if repo else win


TABS_WIDTH = 32       # "| Projects | Agent | Terminal | " (see _status_buttons_format)
LABEL_RESERVED = TABS_WIDTH + 2   # plus the leading space and a gap before the tabs


def fit_label(label: str, window_width: int) -> str:
    """Clip the label to the room left of the tabs, so it can never cover them ("…" when clipped)."""
    room = window_width - LABEL_RESERVED
    if room < 2:
        return ""
    return label if len(label) <= room else label[:room - 1] + "\u2026"


def update_label() -> None:
    size = _window_size(f"{OUTER_SESSION}:0")
    label = fit_label(session_label(), size[0]) if size else session_label()
    subprocess.run(["tmux", "set-option", "-w", "-t", f"{OUTER_SESSION}:0", "@ccmux_label", label],
                   capture_output=True)


def show_view(name: str) -> bool:
    """Mobile mode: show only the *name* pane (projects, agent or terminal), zoomed, and highlight its button."""
    target = f"{OUTER_SESSION}:0"
    name = VIEW_ALIASES.get(name, name)
    marker = VIEWS.get(name)
    pane = _find_pane(target, marker) if marker else None
    if pane is None:
        return False
    if _is_zoomed(target):
        subprocess.run(["tmux", "select-pane", "-Z", "-t", pane], capture_output=True)   # -Z: stay zoomed
    else:
        subprocess.run(["tmux", "select-pane", "-t", pane], capture_output=True)
        subprocess.run(["tmux", "resize-pane", "-Z", "-t", pane], capture_output=True)
    subprocess.run(["tmux", "set-option", "-w", "-t", target, "@ccmux_view", name], capture_output=True)
    update_label()
    subprocess.run(["tmux", "refresh-client", "-S"], capture_output=True)
    return True


GOLD, DARK, GREY = "#d7af5f", "#1e1e1e", "#9e9e9e"


def _status_buttons_format() -> str:
    """tmux status-format for the mobile bar: "repo: session" in grey on the left, and on the right three tabs
    "| Projects | Agent | Terminal |", one click range each, in ccmux's gold (the shown tab filled)."""
    on = f"#[fg={DARK}#,bg={GOLD}#,bold]"
    off = f"#[fg={GOLD}#,bg={DARK}#,nobold]"
    parts = [f"#[align=left,bg={DARK},fg={GREY}] #{{@ccmux_label}}",
             f"#[align=right,fg={GOLD},bg={DARK}]|"]
    for name, label in (("projects", "Projects"), ("agent", "Agent"), ("terminal", "Terminal")):
        parts.append(f"#[range=user|{name}]#{{?#{{==:#{{@ccmux_view}},{name}}},{on},{off}}} {label} "
                     f"#[norange]#[fg={GOLD},bg={DARK},nobold]|")
    parts.append(" ")
    return "".join(parts)


def install_view_buttons() -> None:
    """The mobile status bar: its format, and clicks on it switch the shown pane (other sessions keep tmux's default)."""
    for key, val in (("status-position", "bottom"), ("status-style", f"bg={DARK},fg={GOLD}"),
                     ("status-format[0]", _status_buttons_format())):
        subprocess.run(["tmux", "set-option", "-t", OUTER_SESSION, key, val], capture_output=True)
    python_exe = sys.executable or "python3"
    subprocess.run(
        ["tmux", "bind-key", "-T", "root", "MouseDown1Status",
         "if-shell", "-F", f"#{{==:#{{session_name}},{OUTER_SESSION}}}",
         f"run-shell -b '{python_exe} -m ccmux view #{{mouse_status_range}}'",
         "select-window -t ="],
        capture_output=True,
    )


def sync_layout(config: LayoutConfig | None = None, auto_hide: bool | None = None) -> str:
    """Fit the outer window to its current size and focus.

    Mobile (small window): show one pane at a time, zoomed (Claude to start), with the status bar of
    buttons. Desktop: unzoomed (the normal 3-pane layout, untouched underneath), status bar off, and
    the sidebar column sized for focus (the strip when desktop auto-hide is on and it isn't focused).
    No pane is moved, killed or resized for mobile mode. Returns "mobile", "desktop", "resized"
    (only the sidebar's width changed) or "unchanged". Serialized with a lock; re-reads the state.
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
        if is_compact(*size, config):
            changed = False
            if not _is_zoomed(target):
                show_view("agent")
                changed = True
            update_label()   # re-fit "repo: session" to the new width
            changed = _set_status(True) or changed
            # Panes under the zoom get redistributed: the next desktop sync must restore, not record.
            subprocess.run(["tmux", "set-option", "-w", "-u", "-t", target, "@ccmux_layout_size"],
                           capture_output=True)
            return "mobile" if changed else "unchanged"
        changed = False
        if _is_zoomed(target):
            subprocess.run(["tmux", "resize-pane", "-Z", "-t", target], capture_output=True)   # toggles off
            changed = True
        changed = _set_status(False) or changed
        changed = _restore_panes(target, size[0]) or changed
        size_key = f"{size[0]}x{size[1]}"
        if not changed and _tmux_out("show-options", "-w", "-v", "-t", target, "@ccmux_layout_size") == size_key:
            _remember_pane_sizes(target, config)   # same window size: the panes are as the user left them
            restore = False
        else:
            restore = True   # first sync, window resized or back from mobile: tmux redistributed the rows
        active = _tmux_out("display-message", "-t", target, "-p", "#{pane_id}")
        hide = desktop_auto_hide(config) if auto_hide is None else auto_hide
        resized = _fit_sidebar(target, active, size[0], config, hide, _remembered(target, "@ccmux_sidebar_width"))
        if restore:
            resized = _fit_bash(target, size[1]) or resized
        set_window_option(target, "@ccmux_layout_size", size_key)
        return "desktop" if changed else ("resized" if resized else "unchanged")


def _remembered(target: str, option: str) -> int | None:
    """A pane size the user chose by dragging (a window option), if any."""
    value = _tmux_out("show-options", "-w", "-v", "-t", target, option)
    return int(value) if value.isdigit() and int(value) > 0 else None


def _remember_pane_sizes(target: str, config: LayoutConfig) -> None:
    """Save the bash height and the expanded sidebar width as the user left them."""
    bash = _find_bash_pane(target)
    if bash is not None:
        set_window_option(target, "@ccmux_bash_height", _tmux_out("display-message", "-t", bash, "-p", "#{pane_height}"))
    sidebar = _find_sidebar_pane(target)
    if sidebar is not None:
        width = _tmux_out("display-message", "-t", sidebar, "-p", "#{pane_width}")
        if width.isdigit() and int(width) > config.strip_width:   # a collapsed strip isn't the user's width
            set_window_option(target, "@ccmux_sidebar_width", width)


def _fit_bash(target: str, window_height: int) -> bool:
    """Put the bash pane back at the user's height (default BASH_PANE_HEIGHT) after a window resize."""
    bash = _find_bash_pane(target)
    if bash is None:
        return False
    want = _remembered(target, "@ccmux_bash_height") or BASH_PANE_HEIGHT
    want = str(max(1, min(want, window_height - BASH_MIN_INNER_HEIGHT)))
    if _tmux_out("display-message", "-t", bash, "-p", "#{pane_height}") == want:
        return False
    subprocess.run(["tmux", "resize-pane", "-t", bash, "-y", want], capture_output=True)
    return True


def _restore_panes(target: str, window_width: int) -> bool:
    """Repair a layout left by an earlier build (sidebar moved to the bottom, bash pane removed)."""
    changed = False
    sidebar = _find_sidebar_pane(target)
    if sidebar is not None and _sidebar_is_bar(sidebar):
        others = [p for p in _tmux_out("list-panes", "-t", target, "-F", "#{pane_id}").splitlines() if p != sidebar]
        if others:
            subprocess.run(["tmux", "join-pane", "-d", "-f", "-h", "-b", "-l",
                            str(expanded_sidebar_width(window_width)), "-s", sidebar, "-t", others[0]],
                           capture_output=True)
            changed = True
    if _find_bash_pane(target) is None and tmux_session_exists(BASH_SESSION):
        subprocess.run(["tmux", "split-window", "-d", "-f", "-v", "-l", str(BASH_PANE_HEIGHT),
                        "-t", target, _bash_attach_command()], capture_output=True)
        changed = True
    return changed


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
