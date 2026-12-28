"""Adaptive layout (issue #70): the outer window's bash pane follows the window size.

Runs against a throwaway tmux server (its own TMUX_TMPDIR, TMUX unset), never the user's sessions.
"""

import shutil
import subprocess

import pytest

from ccmux import session_layout
from ccmux.config import LayoutConfig, get_layout_config
from ccmux.naming import BASH_SESSION, OUTER_SESSION

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")

CFG = LayoutConfig()


def tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def outer(tmp_path, monkeypatch):
    """An outer window like create_outer_session() builds: sidebar | inner over a full-width bash pane."""
    sock = tmp_path / "tmux"
    sock.mkdir()
    monkeypatch.setenv("TMUX_TMPDIR", str(sock))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(session_layout, "LAYOUT_LOCK", tmp_path / "layout.lock")
    tmux("new-session", "-d", "-s", BASH_SESSION, "-x", "160", "-y", "45", "sleep 600")
    tmux("new-session", "-d", "-s", OUTER_SESSION, "-x", "160", "-y", "45", "sleep 600 # ccmux.ui.sidebar")
    tmux("split-window", "-t", f"{OUTER_SESSION}:0.0", "-v", "-l", "4", session_layout._bash_attach_command())
    tmux("split-window", "-t", f"{OUTER_SESSION}:0.0", "-h", "-l", "50%", "sleep 600 # =ccmux-inner")
    tmux("resize-pane", "-t", f"{OUTER_SESSION}:0.0", "-x", "41")
    yield f"{OUTER_SESSION}:0"
    subprocess.run(["tmux", "kill-server"], capture_output=True)


def resize(target: str, w: int, h: int) -> None:
    tmux("resize-window", "-t", target, "-x", str(w), "-y", str(h))


def bash_pane(target: str):
    return session_layout._find_bash_pane(target)


def test_compact_decision():
    assert session_layout.is_compact(45, 30, CFG)        # phone, portrait
    assert session_layout.is_compact(110, 20, CFG)       # phone, landscape: too short
    assert not session_layout.is_compact(160, 45, CFG)   # desktop
    assert session_layout.is_compact(90, 45, LayoutConfig(compact_width=100))
    assert not session_layout.is_compact(90, 45, LayoutConfig(compact_width=80))


def test_expanded_sidebar_leaves_room_for_claude():
    assert session_layout.expanded_sidebar_width(160) == 41
    assert session_layout.expanded_sidebar_width(45) == 25
    assert session_layout.expanded_sidebar_width(10) == 1


def test_layout_config_defaults_and_overrides():
    assert get_layout_config({}) == LayoutConfig(100, 24, False, 3)   # desktop auto-hide is off by default
    got = get_layout_config({"layout": {"compact_width": 80, "compact_height": "x"},
                             "sidebar": {"auto_hide": True, "strip_width": 0}})
    assert got == LayoutConfig(compact_width=80, compact_height=24, auto_hide=True, strip_width=3)


def geometry(pane: str) -> dict:
    keys = ("pane_width", "pane_height", "pane_top", "pane_left", "pane_at_bottom", "window_width")
    vals = tmux("display-message", "-t", pane, "-p", " ".join(f"#{{{k}}}" for k in keys)).split()
    return dict(zip(keys, map(int, vals)))


def panes(target: str) -> dict:
    """pane id -> (width, height, left, top) of the window's layout."""
    out = tmux("list-panes", "-t", target, "-F", "#{pane_id} #{pane_width} #{pane_height} #{pane_left} #{pane_top}")
    return {p[0]: tuple(map(int, p[1:])) for p in (l.split() for l in out.splitlines())}


def zoomed(target: str) -> bool:
    return tmux("display-message", "-t", target, "-p", "#{window_zoomed_flag}") == "1"


def shown(target: str) -> str:
    return tmux("display-message", "-t", target, "-p", "#{pane_start_command}")


def test_mobile_zooms_claude_and_shows_the_buttons(outer):
    ids_before = set(panes(outer))
    resize(outer, 60, 30)
    assert session_layout.sync_layout(CFG) == "mobile"
    assert zoomed(outer) and "=ccmux-inner" in shown(outer)          # Claude, full screen
    assert tmux("show-options", "-v", "-t", OUTER_SESSION, "status") == "on"
    assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_view") == "agent"
    assert set(panes(outer)) == ids_before                           # nothing killed or created
    assert session_layout.sync_layout(CFG) == "unchanged"


def test_view_buttons_switch_the_shown_pane(outer):
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    for name, marker in (("projects", "ccmux.ui.sidebar"), ("terminal", "=ccmux-bash"), ("agent", "=ccmux-inner")):
        assert session_layout.show_view(name)
        assert zoomed(outer) and marker in shown(outer)
        assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_view") == name
    assert session_layout.show_view("bash") and "=ccmux-bash" in shown(outer)   # old names still work
    assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_view") == "terminal"
    assert not session_layout.show_view("nonsense")


def test_desktop_again_restores_the_exact_layout(outer):
    before = panes(outer)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    session_layout.show_view("projects")
    resize(outer, 160, 45)
    assert session_layout.sync_layout(CFG, auto_hide=False) == "desktop"
    assert not zoomed(outer)
    assert tmux("show-options", "-v", "-t", OUTER_SESSION, "status") == "off"
    assert panes(outer) == before                                    # same panes, same geometry


def test_mobile_resizes_never_touch_the_layout_underneath(outer):
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    for w, h in ((58, 28), (61, 18), (55, 31)):   # keyboard opening, tiny nudges
        resize(outer, w, h)
        assert session_layout.sync_layout(CFG) == "unchanged"
        assert zoomed(outer)


def test_old_bottom_bar_layout_is_repaired_on_desktop(outer):
    side = session_layout._find_sidebar_pane(outer)
    bash = session_layout._find_bash_pane(outer)
    tmux("kill-pane", "-t", bash)
    others = [p for p in panes(outer) if p != side]
    tmux("join-pane", "-d", "-f", "-v", "-l", "1", "-s", side, "-t", others[0])   # what the earlier build did
    session_layout.sync_layout(CFG, auto_hide=False)
    side_geo = panes(outer)[side]
    assert side_geo[2] == 0 and side_geo[3] == 0 and side_geo[0] == 41   # left column again
    assert session_layout._find_bash_pane(outer) is not None


def test_status_buttons_format_has_a_click_range_per_pane():
    fmt = session_layout._status_buttons_format()
    for name in ("projects", "agent", "terminal"):
        assert f"#[range=user|{name}]" in fmt and f"#{{==:#{{@ccmux_view}},{name}}}" in fmt
    assert fmt.index("Projects") < fmt.index("Agent") < fmt.index("Terminal") and "#d7af5f" in fmt
    left, right = fmt.split("#[align=right", 1)
    assert "@ccmux_label" in left and "fg=#9e9e9e" in left          # grey "repo: session" on the left
    assert right.count("|") - right.count("range=user|") == 4       # | Projects | Agent | Terminal |


def test_view_buttons_binding_installed_for_ccmux_only(outer):
    session_layout.install_view_buttons()
    binding = tmux("list-keys", "-T", "root", "MouseDown1Status")
    assert "ccmux view" in binding and "select-window" in binding   # other sessions keep the default
    assert "range=user|agent" in tmux("show-options", "-v", "-t", OUTER_SESSION, "status-format[0]")


def test_restart_sidebar_respawns_the_sidebar_not_pane_zero(outer, monkeypatch):
    # Regression: in the compact layout the sidebar is the bottom bar, so pane 0 is Claude's pane.
    # `ccmux reload` used to respawn ":0.0" and replaced the Claude view with a second sidebar.
    monkeypatch.setattr(session_layout, "_sidebar_command", lambda: "sleep 601 # ccmux.ui.sidebar")
    monkeypatch.setattr(session_layout, "_send_sigwinch_to_pane", lambda target: None)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    session_layout.show_view("agent")   # mobile: Claude (Agent) is the shown (zoomed, active) pane
    assert session_layout.restart_sidebar()
    starts = tmux("list-panes", "-t", outer, "-F", "#{pane_start_command}").splitlines()
    assert sum("=ccmux-inner" in s for s in starts) == 1
    assert sum("ccmux.ui.sidebar" in s for s in starts) == 1
    assert any("sleep 601" in s for s in starts)   # the sidebar pane was the one respawned


def test_desktop_strip_only_with_auto_hide(outer):
    side = session_layout._find_sidebar_pane(outer)
    inner = next(p for p in tmux("list-panes", "-t", outer, "-F", "#{pane_id}").splitlines() if p != side)
    tmux("select-pane", "-t", inner)
    session_layout.sync_layout(CFG, auto_hide=False)
    assert geometry(side)["pane_width"] == 41          # off (the default): always full width
    session_layout.sync_layout(CFG, auto_hide=True)
    assert geometry(side)["pane_width"] == 3           # on: a strip while Claude has focus
    tmux("select-pane", "-t", side)
    session_layout.sync_layout(CFG, auto_hide=True)
    assert geometry(side)["pane_width"] == 41          # clicked: expanded


def test_desktop_auto_hide_pref_overrides_config():
    from ccmux import state
    assert session_layout.desktop_auto_hide(LayoutConfig(auto_hide=False)) is False
    state.update_sidebar_prefs(auto_hide=True)
    assert session_layout.desktop_auto_hide(LayoutConfig(auto_hide=False)) is True


def test_layout_changes_keep_focus_on_claude(outer):
    inner = session_layout._find_pane(outer, "=ccmux-inner")
    tmux("select-pane", "-t", inner)
    for w, h in ((60, 30), (160, 45), (60, 30), (160, 45)):
        resize(outer, w, h)
        session_layout.sync_layout(CFG, auto_hide=False)
        assert tmux("display-message", "-t", outer, "-p", "#{pane_id}") == inner


def test_no_outer_session_is_a_no_op(tmp_path, monkeypatch):
    sock = tmp_path / "tmux"
    sock.mkdir()
    monkeypatch.setenv("TMUX_TMPDIR", str(sock))
    monkeypatch.delenv("TMUX", raising=False)
    assert session_layout.sync_layout(CFG) == "unchanged"


def test_resize_burst_settles_to_the_last_request(tmp_path):
    import threading, time
    marker = tmp_path / "settle"
    results = {}
    def call(name, start):
        time.sleep(start)
        results[name] = session_layout.wait_for_settle(0.4, marker)
    threads = [threading.Thread(target=call, args=(n, s)) for n, s in (("first", 0), ("second", 0.15))]
    for t in threads: t.start()
    for t in threads: t.join()
    assert results == {"first": False, "second": True}   # only the last of a burst applies the layout


def test_resize_hook_waits_to_settle_but_focus_does_not(outer):
    session_layout.install_layout_hook()
    resized = tmux("show-hooks", "-w", "-t", outer)
    assert "window-resized" in resized and "layout-sync --settle" in resized
    focus_line = next(l for l in resized.splitlines() if l.startswith("pane-focus-in"))
    assert "--settle" not in focus_line


def test_notify_hook_survives_stale_sidebar_pid_files(tmp_path, monkeypatch):
    # Regression: a dead sidebar's pid file made notify-sidebar.sh exit 1, and tmux printed
    # "'…notify-sidebar.sh' returned 1" into the active pane on every window switch.
    import os, subprocess
    home = tmp_path / "home"
    pids = home / ".ccmux" / "sidebar_pids"
    pids.mkdir(parents=True)
    dead = pids / "999999.pid"
    dead.write_text("999999")
    script = tmp_path / "notify.sh"
    script.write_text(session_layout._build_hook_script())
    p = subprocess.run(["sh", str(script)], env={**os.environ, "HOME": str(home)}, capture_output=True)
    assert p.returncode == 0 and not dead.exists()


def _inner_session(name="marlin", repo="/home/me/work/infra"):
    tmux("new-session", "-d", "-s", "ccmux-inner", "-n", name,
         f"export CCMUX_SESSION={name}; export CCMUX_REPO_ROOT={repo}; sleep 600")


def test_session_label_is_repo_and_session(outer):
    _inner_session()
    assert session_layout.session_label() == "infra: marlin"
    session_layout.update_label()
    assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_label") == "infra: marlin"


def test_switching_sessions_updates_the_label_via_the_hook(outer, tmp_path):
    import os
    _inner_session("condor", "/home/me/personal/mushroom-book")
    script = tmp_path / "notify.sh"
    script.write_text(session_layout._build_hook_script())
    env = {**os.environ, "HOME": str(tmp_path)}
    assert subprocess.run(["sh", str(script)], env=env, capture_output=True).returncode == 0
    assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_label") == "mushroom-book: condor"


def test_label_is_clipped_so_it_never_covers_the_tabs():
    long = "a-very-long-repository-name: some-long-session-name"
    for width in (36, 40, 50, 70, 120):
        fitted = session_layout.fit_label(long, width)
        assert len(fitted) <= max(0, width - session_layout.LABEL_RESERVED)
    assert session_layout.fit_label(long, 50).endswith("…")
    assert session_layout.fit_label("infra: marlin", 70) == "infra: marlin"
    assert session_layout.fit_label("infra: marlin", 30) == ""   # too narrow: only the tabs


def test_tabs_width_matches_the_format():
    fmt = session_layout._status_buttons_format()
    import re
    right = fmt.split("#[align=right", 1)[1]
    visible = re.sub(r"#\[[^\]]*\]|#\{\?[^,]*\},[^}]*\},[^}]*\}", "", right.split("]", 1)[1])
    assert len(visible) == session_layout.TABS_WIDTH, repr(visible)


# --- notify-sidebar.sh pile-up (issue #76) ---------------------------------------------------

def _run_hook(tmp_path, timeout=20):
    import os
    script = tmp_path / "notify.sh"
    script.write_text(session_layout._build_hook_script())
    env = {**os.environ, "HOME": str(tmp_path)}
    return subprocess.run(["sh", str(script)], env=env, capture_output=True, timeout=timeout)


def _bash_windows():
    return tmux("list-windows", "-t", f"={BASH_SESSION}", "-F", "#{window_id} #{@ccmux_sid} #{window_name}").splitlines()


def test_hook_selects_bash_window_by_sid_even_with_duplicate_names(outer, tmp_path):
    # Duplicate names made `select-window -t ccmux-bash:<name>` ambiguous; the old fallback
    # then created yet another window with that name.
    _inner_session("condor")
    tmux("set-option", "-w", "-t", "ccmux-inner:condor", "@ccmux_sid", "7")
    tmux("new-window", "-d", "-t", BASH_SESSION, "-n", "condor", "sleep 600")
    target = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", BASH_SESSION, "-n", "condor", "sleep 600")
    tmux("set-option", "-w", "-t", target, "@ccmux_sid", "7")
    before = _bash_windows()
    assert _run_hook(tmp_path).returncode == 0
    assert _bash_windows() == before
    assert tmux("display-message", "-t", f"={BASH_SESSION}:", "-p", "#{window_id}") == target


def test_hook_creates_a_missing_bash_window_only_once(outer, tmp_path):
    _inner_session("springbok")
    tmux("set-option", "-w", "-t", "ccmux-inner:springbok", "@ccmux_sid", "9")
    for _ in range(3):
        assert _run_hook(tmp_path).returncode == 0
    made = [w for w in _bash_windows() if w.endswith(" springbok")]
    assert len(made) == 1 and made[0].split()[1] == "9"


def test_hook_finds_a_window_without_sid_by_exact_name(outer, tmp_path):
    _inner_session("marlin")   # no @ccmux_sid (older sessions)
    target = tmux("new-window", "-d", "-P", "-F", "#{window_id}", "-t", BASH_SESSION, "-n", "marlin", "sleep 600")
    tmux("new-window", "-d", "-t", BASH_SESSION, "-n", "marlin-2", "sleep 600")
    before = _bash_windows()
    assert _run_hook(tmp_path).returncode == 0
    assert _bash_windows() == before
    assert tmux("display-message", "-t", f"={BASH_SESSION}:", "-p", "#{window_id}") == target


@pytest.mark.skipif(shutil.which("flock") is None, reason="flock not installed")
def test_hook_gives_up_quietly_when_another_copy_holds_the_lock(tmp_path):
    import time
    lock = tmp_path / ".ccmux" / "hooks" / ".notify-sidebar.lock"
    lock.parent.mkdir(parents=True)
    holder = subprocess.Popen(["flock", str(lock), "sleep", "30"])
    try:
        time.sleep(0.3)
        start = time.monotonic()
        p = _run_hook(tmp_path)
        assert p.returncode == 0 and time.monotonic() - start < 10
    finally:
        holder.kill()


def test_inner_hooks_never_block_tmux(outer, tmp_path, monkeypatch):
    _inner_session()
    monkeypatch.setattr(session_layout, "HOOKS_DIR", tmp_path / "hooks")
    session_layout.install_inner_hook()
    hooks = tmux("show-hooks", "-t", "ccmux-inner")
    for name in ("alert-bell", "after-select-window", "alert-activity"):
        line = next(l for l in hooks.splitlines() if l.startswith(name))
        assert "run-shell -b" in line, line


# --- dragged pane sizes stick (issue #78) ----------------------------------------------------

def _drag(pane: str, **size) -> None:
    """What dragging a border does: resize one pane, the window stays the same size."""
    args = [a for k, v in size.items() for a in (f"-{k}", str(v))]
    tmux("resize-pane", "-t", pane, *args)


def test_dragged_bash_height_survives_focus_changes(outer):
    session_layout.sync_layout(CFG, auto_hide=False)       # first sync: the defaults
    bash = session_layout._find_bash_pane(outer)
    _drag(bash, y=20)
    for pane in (bash, session_layout._find_pane(outer, "=ccmux-inner"), bash):
        tmux("select-pane", "-t", pane)                     # each click runs layout-sync
        session_layout.sync_layout(CFG, auto_hide=False)
        assert geometry(bash)["pane_height"] == 20
    assert tmux("show-options", "-w", "-v", "-t", outer, "@ccmux_bash_height") == "20"


def test_dragged_sidebar_width_survives_focus_changes(outer):
    session_layout.sync_layout(CFG, auto_hide=False)
    side = session_layout._find_sidebar_pane(outer)
    _drag(side, x=57)
    session_layout.sync_layout(CFG, auto_hide=False)
    assert geometry(side)["pane_width"] == 57


def test_dragged_sizes_come_back_after_a_window_resize(outer):
    session_layout.sync_layout(CFG, auto_hide=False)
    bash, side = session_layout._find_bash_pane(outer), session_layout._find_sidebar_pane(outer)
    _drag(bash, y=20)
    _drag(side, x=57)
    session_layout.sync_layout(CFG, auto_hide=False)        # a click records them
    for w, h in ((200, 60), (160, 45)):
        resize(outer, w, h)                                 # tmux redistributes rows proportionally
        session_layout.sync_layout(CFG, auto_hide=False)
        assert geometry(bash)["pane_height"] == 20 and geometry(side)["pane_width"] == 57


def test_remembered_sizes_are_clamped_to_fit_the_window(outer):
    session_layout.sync_layout(CFG, auto_hide=False)
    bash, side = session_layout._find_bash_pane(outer), session_layout._find_sidebar_pane(outer)
    _drag(bash, y=35)
    _drag(side, x=120)
    session_layout.sync_layout(CFG, auto_hide=False)
    resize(outer, 110, 30)
    session_layout.sync_layout(CFG, auto_hide=False)
    assert geometry(side)["pane_width"] == 110 - 20         # Claude keeps SIDEBAR_MIN_INNER_WIDTH columns
    assert geometry(bash)["pane_height"] <= 30 - 5          # ... and BASH_MIN_INNER_HEIGHT rows


def test_auto_hide_expands_to_the_dragged_width(outer):
    side = session_layout._find_sidebar_pane(outer)
    inner = session_layout._find_pane(outer, "=ccmux-inner")
    tmux("select-pane", "-t", side)
    session_layout.sync_layout(CFG, auto_hide=True)
    _drag(side, x=57)
    tmux("select-pane", "-t", inner)
    session_layout.sync_layout(CFG, auto_hide=True)
    assert geometry(side)["pane_width"] == 3                # collapsed while Claude has focus
    tmux("select-pane", "-t", side)
    session_layout.sync_layout(CFG, auto_hide=True)
    assert geometry(side)["pane_width"] == 57               # expanded to the user's width, not 41


def test_mobile_and_back_restores_instead_of_recording(outer):
    session_layout.sync_layout(CFG, auto_hide=False)
    bash = session_layout._find_bash_pane(outer)
    _drag(bash, y=12)
    session_layout.sync_layout(CFG, auto_hide=False)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)                         # phone: zoomed, rows redistributed underneath
    resize(outer, 160, 45)
    assert session_layout.sync_layout(CFG, auto_hide=False) == "desktop"
    assert geometry(bash)["pane_height"] == 12
