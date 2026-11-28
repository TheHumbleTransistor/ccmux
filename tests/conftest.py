"""Test-wide safety: no test may ever reach the user's real tmux server or ccmux state.

Every test gets its own empty tmux socket directory (TMUX_TMPDIR) and TMUX is unset, so any
tmux command a test runs, mocked or not, talks to a private server that starts out empty.
The state file (~/.ccmux/state.json) is redirected to a temporary directory too.
"""

import pytest

from ccmux.state import store as state_store


@pytest.fixture(autouse=True)
def _isolated_tmux(tmp_path_factory, monkeypatch):
    sock = tmp_path_factory.mktemp("tmux")
    monkeypatch.setenv("TMUX_TMPDIR", str(sock))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    state_dir = tmp_path_factory.mktemp("ccmux-state")
    monkeypatch.setattr(state_store, "STATE_DIR", state_dir)
    monkeypatch.setattr(state_store, "STATE_FILE", state_dir / "state.json")
    yield
