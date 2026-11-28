"""Sidebar auto-hide (issue #70): the collapsed strip / bottom bar rendering. Headless, no tmux."""

import pytest

from ccmux.ui import SessionRow, SidebarApp
from ccmux.ui.sidebar.sidebar_app import SidebarApp as _App


@pytest.fixture
def demo_app():
    from tests.demo_sidebar import make_demo_provider
    return SidebarApp(snapshot_fn=make_demo_provider(), poll_interval=1.0)


def test_auto_hide_only_inside_a_real_tmux_pane(demo_app):
    # demo/test apps (persist_prefs=False) never resize panes
    assert demo_app._own_pane is None and not demo_app._auto_hide_enabled()


@pytest.mark.asyncio
async def test_strip_shows_only_status_dots(demo_app):
    async with demo_app.run_test(size=(41, 30)) as pilot:
        app = pilot.app
        rows = list(app.query(SessionRow))
        assert rows and all(row.session_name in str(row.query_one(".name").render()) for row in rows)

        app._set_strip(True)
        await pilot.pause()
        assert app.screen.has_class("strip")
        assert app.query_one("#title").display is False
        for row in rows:
            text = str(row.query_one(".name").render())
            assert row.session_name not in text and ("●" in text or "○" in text)

        app._set_strip(False)
        await pilot.pause()
        assert not app.screen.has_class("strip")
        assert all(row.session_name in str(row.query_one(".name").render()) for row in rows)


@pytest.mark.asyncio
async def test_bottom_bar_line_has_menu_and_one_dot_per_session(demo_app):
    async with demo_app.run_test(size=(60, 1)) as pilot:
        app = pilot.app
        app.screen.add_class("bar")
        app._set_strip(True)
        await pilot.pause()
        bar = app.query_one("#bar-line")
        text = str(bar.render())
        assert text.startswith("☰")
        assert text.count("●") + text.count("○") == len(app.query(SessionRow))
        assert bar.display is True
        assert app.screen.children[0].id == "bar-line"   # first, so a 1-row pane shows only the ☰ line

        app._set_strip(False)   # tapped: the bar expands upward and shows the list (no big title)
        await pilot.pause()
        assert bar.display is False and app.query_one("#title").display is False
        assert app.query_one("#instance-list").display is True


def test_is_bar_geometry():
    assert _App._is_bar({"pane_width": 60, "pane_height": 1, "pane_at_bottom": 1, "window_width": 60, "window_height": 30, "pane_active": 0})
    assert not _App._is_bar({"pane_width": 41, "pane_height": 40, "pane_at_bottom": 0, "window_width": 160, "window_height": 45, "pane_active": 1})
