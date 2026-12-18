"""Tests for note rendering: Markdown links as labels and terminal hyperlinks."""

import io
from unittest.mock import patch

from rich.console import Console

from ccmux import display, session_ops
from ccmux.display import _build_session_row, show_session_info
from ccmux.notes import note_plain, note_text
from ccmux.state.session import MainRepoSession


def _links(text):
    return [(span.start, span.end, span.style.link) for span in text.spans if span.style.link]


def test_links_become_labels_with_addresses():
    text = note_text("See [FW-1234](https://linear.app/x/issue/FW-1234) and [#1600](https://github.com/o/r/pull/1600) now")
    assert text.plain == "See FW-1234 and #1600 now"
    assert _links(text) == [
        (4, 11, "https://linear.app/x/issue/FW-1234"),
        (16, 21, "https://github.com/o/r/pull/1600"),
    ]


def test_plain_notes_pass_through():
    assert note_text("just words").plain == "just words"
    assert _links(note_text("just words")) == []
    assert note_plain("just words") == "just words"


def test_newlines_and_surrounding_text_are_kept():
    raw = "🤖🔁 round 4\n[FW-1](https://a) [#2](https://b)\nThe driver stamps a batch"
    assert note_plain(raw) == "🤖🔁 round 4\nFW-1 #2\nThe driver stamps a batch"
    assert note_text(raw).plain == note_plain(raw)


def test_malformed_links_are_left_alone():
    assert note_plain("see [this](https://x) and [broken](") == "see this and [broken]("
    assert note_plain("[a](not an address)") == "[a](not an address)"


def _row(note):
    sess = MainRepoSession(name="fox", repo_path="/r", session_path="/r", note=note)
    with patch("ccmux.display.get_branch_name", return_value="main"), \
            patch("ccmux.display.is_session_window_active", return_value=False):
        return _build_session_row(sess)


def test_list_row_counts_shown_text_not_addresses():
    row = _row("[FW-1234](https://a.very.long.example/address/that/would/exceed/thirty) ok")
    assert row["note"].plain == "FW-1234 ok"
    assert _links(row["note"]) == [(0, 7, "https://a.very.long.example/address/that/would/exceed/thirty")]


def test_list_row_cuts_long_shown_text():
    row = _row("x" * 40)
    assert row["note"].plain == "x" * 27 + "..."


RAW = "[FW-1234](https://linear.app/x/issue/FW-1234) [#1600](https://github.com/o/r/pull/1600)\nreview pending"


def _capture(module):
    console = Console(file=io.StringIO(), width=300, force_terminal=False)
    return patch.object(module, "console", console), console


def test_note_command_prints_the_stored_text_raw():
    sess = MainRepoSession(name="fox", repo_path="/r", session_path="/r", note=RAW)
    patcher, console = _capture(session_ops)
    with patcher, patch("ccmux.session_ops.state.get_session", return_value=sess):
        session_ops.do_session_note(name="fox")
    assert console.file.getvalue().strip() == f"Note (fox): {RAW}"


def test_info_prints_the_stored_note_raw():
    sess = MainRepoSession(name="fox", repo_path="/r", session_path="/r", note=RAW)
    patcher, console = _capture(display)
    with patcher, patch("ccmux.display.get_branch_name", return_value="main"):
        show_session_info("fox", sess)
    assert RAW in console.file.getvalue()
