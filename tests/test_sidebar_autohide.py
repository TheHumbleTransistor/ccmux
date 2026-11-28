"""Sidebar auto-hide (issue #70): the collapsed strip / bottom bar rendering. Headless, no tmux."""

import pytest

from ccmux.ui import SessionRow, SidebarApp
from ccmux.ui.sidebar.sidebar_app import SidebarApp as _App


@pytest.fixture
def demo_app():
    from tests.demo_sidebar import make_demo_provider
    return SidebarApp(snapshot_fn=make_demo_provider(), poll_interval=1.0)


def test_sidebar_never_touches_tmux_without_its_pane(demo_app):
    # only the entry point passes $TMUX_PANE; tests and the demo never query or resize panes
    assert demo_app._own_pane is None


def test_collapsed_look_follows_the_width_tmux_gives():
    assert _App.collapsed_for_size(3, strip_width=3)        # desktop auto-hide strip
    assert not _App.collapsed_for_size(41, strip_width=3)   # desktop column
    assert not _App.collapsed_for_size(50, strip_width=3)   # phone: the Sessions view, full screen


def _demo():
    from tests.demo_sidebar import make_demo_provider
    return SidebarApp(snapshot_fn=make_demo_provider(), poll_interval=1.0)


def _names(app):
    return [str(row.query_one(".name").render()) for row in app.query(SessionRow)]


@pytest.mark.asyncio
async def test_full_size_shows_names():
    app = _demo()
    async with app.run_test(size=(41, 30)) as pilot:
        await pilot.pause(0.2)
        assert not app.screen.has_class("strip")
        rows = list(app.query(SessionRow))
        assert rows and all(row.session_name in name for row, name in zip(rows, _names(app)))


@pytest.mark.asyncio
async def test_narrow_pane_shows_only_status_dots():
    app = _demo()
    async with app.run_test(size=(3, 30)) as pilot:   # tmux made it a strip
        await pilot.pause(0.2)
        assert app.screen.has_class("strip") and app.query_one("#title").display is False
        for row, name in zip(app.query(SessionRow), _names(app)):
            assert row.session_name not in name and ("\u25cf" in name or "\u25cb" in name)


@pytest.mark.asyncio
async def test_about_page_toggle_controls_desktop_auto_hide(demo_app):
    from textual.widgets import Checkbox
    async with demo_app.run_test(size=(41, 40)) as pilot:
        app = pilot.app
        box = app.query_one("#about-auto-hide", Checkbox)
        assert box.value is False and app._desktop_auto_hide is False   # off by default
        box.value = True
        await pilot.pause()
        assert app._desktop_auto_hide is True
        box.value = False
        await pilot.pause()
        assert app._desktop_auto_hide is False


def test_auto_hide_pref_defaults_to_unset(tmp_path, monkeypatch):
    from ccmux.state import store
    monkeypatch.setattr(store, "STATE_DIR", tmp_path)
    monkeypatch.setattr(store, "STATE_FILE", tmp_path / "state.json")
    assert store.get_sidebar_prefs()["auto_hide"] is None
    store.update_sidebar_prefs(auto_hide=True)
    assert store.get_sidebar_prefs()["auto_hide"] is True
