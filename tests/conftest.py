"""Test-wide safety: no test may ever reach the user's real tmux server.

Every test gets its own empty tmux socket directory (TMUX_TMPDIR) and TMUX is unset, so any
tmux command a test runs, mocked or not, talks to a private server that starts out empty.
"""

import pytest


@pytest.fixture(autouse=True)
def _isolated_tmux(tmp_path_factory, monkeypatch):
    sock = tmp_path_factory.mktemp("tmux")
    monkeypatch.setenv("TMUX_TMPDIR", str(sock))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    yield
