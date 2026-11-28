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


def test_compact_hides_bash_and_makes_the_sidebar_a_bottom_bar(outer):
    assert session_layout.sync_layout(CFG) == "unchanged"   # already the full layout

    resize(outer, 60, 30)
    assert session_layout.sync_layout(CFG) == "compact"
    assert bash_pane(outer) is None
    assert tmux("has-session", "-t", f"={BASH_SESSION}") == ""   # the bash session itself keeps running
    bar = geometry(session_layout._find_sidebar_pane(outer))
    assert bar["pane_at_bottom"] == 1 and bar["pane_width"] == 60 and bar["pane_height"] == 1
    assert session_layout.sync_layout(CFG) == "unchanged"


def test_full_again_restores_left_sidebar_and_bash_pane(outer):
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    resize(outer, 160, 45)
    assert session_layout.sync_layout(CFG) == "full"
    side = geometry(session_layout._find_sidebar_pane(outer))
    assert side["pane_left"] == 0 and side["pane_top"] == 0 and side["pane_width"] == 41
    bash = geometry(bash_pane(outer))
    assert bash["pane_width"] == 160 and bash["pane_height"] == 4 and bash["pane_at_bottom"] == 1
    assert session_layout.sync_layout(CFG) == "unchanged"


def test_sidebar_moves_even_when_it_is_the_active_pane(outer):
    side = session_layout._find_sidebar_pane(outer)
    tmux("select-pane", "-t", side)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    # it's focused, so the bar is open (full width along the bottom)
    assert geometry(side)["pane_at_bottom"] == 1 and geometry(side)["pane_width"] == 60
    assert geometry(side)["pane_height"] == session_layout.bar_expanded_height(30)
    resize(outer, 160, 45)
    session_layout.sync_layout(CFG)
    assert geometry(side)["pane_left"] == 0 and geometry(side)["pane_width"] == 41
    assert tmux("display-message", "-t", outer, "-p", "#{pane_id}") == side   # still focused


def test_restart_sidebar_respawns_the_sidebar_not_pane_zero(outer, monkeypatch):
    # Regression: in the compact layout the sidebar is the bottom bar, so pane 0 is Claude's pane.
    # `ccmux reload` used to respawn ":0.0" and replaced the Claude view with a second sidebar.
    monkeypatch.setattr(session_layout, "_sidebar_command", lambda: "sleep 601 # ccmux.ui.sidebar")
    monkeypatch.setattr(session_layout, "_send_sigwinch_to_pane", lambda target: None)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    assert session_layout.restart_sidebar()
    starts = tmux("list-panes", "-t", outer, "-F", "#{pane_start_command}").splitlines()
    assert sum("=ccmux-inner" in s for s in starts) == 1
    assert sum("ccmux.ui.sidebar" in s for s in starts) == 1
    assert any("sleep 601" in s for s in starts)   # the sidebar pane was the one respawned


def test_focus_opens_and_closes_the_phone_bar(outer):
    side = session_layout._find_sidebar_pane(outer)
    inner = next(p for p in tmux("list-panes", "-t", outer, "-F", "#{pane_id}").splitlines() if p != side)
    resize(outer, 60, 30)
    session_layout.sync_layout(CFG)
    tmux("select-pane", "-t", side)
    assert session_layout.sync_layout(CFG) == "resized"
    assert geometry(side)["pane_height"] == session_layout.bar_expanded_height(30) == 20
    tmux("select-pane", "-t", inner)
    session_layout.sync_layout(CFG)
    assert geometry(side)["pane_height"] == 1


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


def test_layout_changes_keep_focus(outer):
    inner = tmux("list-panes", "-t", outer, "-F", "#{pane_id}").splitlines()[1]
    tmux("select-pane", "-t", inner)
    for w, h in ((60, 30), (160, 45), (60, 30)):
        resize(outer, w, h)
        session_layout.sync_layout(CFG)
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
