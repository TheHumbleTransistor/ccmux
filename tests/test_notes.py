"""Tests for note rendering: Markdown links as labels and terminal hyperlinks."""

from unittest.mock import patch

from ccmux.display import _build_session_row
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
