"""SessionRow — variable-height widget with tree characters, indicator, name, git info, and optional note."""

import time

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.widgets import Static, TextArea

from ccmux.notes import note_text
from ccmux.ui.sidebar.widgets.offsets import cells_offset

EDIT_INACTIVITY_TIMEOUT = 10  # seconds before auto-saving an open note editor
REMOVE_SLIDE_DURATION = 0.2  # seconds for the Remove box to slide in or out
REMOVE_BOX_WIDTH = 10
REMOVE_CONFIRM_WIDTH = 28

# Breathing animation: dot color steps for one full cycle (grey→green→grey).
# Uses exact 256-color palette entries to avoid rounding artifacts in tmux.
#   247=#9e9e9e  108=#87af87  71=#5faf5f  77=#5fd75f  40=#00d700  46=#00ff00
BREATH_COLORS = [
    "#9e9e9e",  # 247 — grey (rest)
    "#87af87",  # 108
    "#5faf5f",  #  71
    "#5fd75f",  #  77
    "#00d700",  #  40
    "#00ff00",  #  46 — green (peak)
    "#00d700",  #  40
    "#5fd75f",  #  77
    "#5faf5f",  #  71
    "#87af87",  # 108
]
BREATH_INTERVAL = 0.2  # seconds between color steps (10 × 0.2s = 2s cycle)


class NoteInput(TextArea):
    """Multi-line note editor: Tab submits, double-click submits."""

    class Submitted(Message):
        """Posted when the user presses Tab or double-clicks to save."""

        def __init__(self, value: str) -> None:
            super().__init__()
            self.value = value

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._last_click_time: float = 0

    async def _on_key(self, event: events.Key) -> None:
        if self.read_only:
            return
        if event.key == "tab":
            event.prevent_default()
            event.stop()
            self.post_message(self.Submitted(self.text))
        else:
            await super()._on_key(event)

    async def on_click(self, event: events.Click) -> None:
        now = time.monotonic()
        elapsed = now - self._last_click_time
        self._last_click_time = now
        if elapsed < 0.4 and not self.read_only:
            event.stop()
            self.post_message(self.Submitted(self.text))
        elif not self.read_only:
            event.stop()


class SessionRow(Vertical):
    """A clickable 4-line row showing tree hierarchy, session status, name, and git info."""

    class Selected(Message):
        """Posted when the user clicks a session row."""

        def __init__(self, session_name: str, session_id: int = 0) -> None:
            super().__init__()
            self.session_name = session_name
            self.session_id = session_id

    class NoteEdited(Message):
        """Posted when the user edits a session note via double-click."""

        def __init__(self, session_name: str, note: str) -> None:
            super().__init__()
            self.session_name = session_name
            self.note = note

    class RemoveRequested(Message):
        """Posted when the user clicks a row's trash icon."""

        def __init__(self, session_name: str, session_path: str, session_type: str) -> None:
            super().__init__()
            self.session_name = session_name
            self.session_path = session_path
            self.session_type = session_type

    class RemoveConfirmed(Message):
        """Posted when the user confirms removal despite uncommitted changes."""

        def __init__(self, session_name: str) -> None:
            super().__init__()
            self.session_name = session_name

    class _RemoveBox(Static):
        def on_click(self, event: events.Click) -> None:
            event.stop()
            row = next(node for node in self.ancestors if isinstance(node, SessionRow))
            if row.remove_pending:
                self.post_message(SessionRow.RemoveConfirmed(row.session_name))
            else:
                self.post_message(
                    SessionRow.RemoveRequested(row.session_name, row.session_path, row.session_type),
                )

    def __init__(
        self,
        session_name: str,
        session_type: str,
        is_active: bool,
        is_current: bool,
        status: str = "idle",
        has_blocker_alert: bool = False,
        is_last: bool = False,
        branch: str | None = None,
        short_sha: str = "",
        lines_added: int = 0,
        lines_removed: int = 0,
        session_id: int = 0,
        note: str = "",
        is_shallow: bool = False,
        session_path: str = "",
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.session_name = session_name
        self.session_id = session_id
        self.session_path = session_path
        self._remove_shown = False
        self._remove_pending = False
        self.note = note
        self._last_click_time: float = 0
        self._editing: bool = False
        self.session_type = session_type
        self.is_active = is_active
        self.is_current = is_current
        self.status = status
        self.has_blocker_alert = has_blocker_alert
        self.is_last = is_last
        self.branch = branch
        self.short_sha = short_sha
        self.lines_added = lines_added
        self.lines_removed = lines_removed
        self.is_shallow = is_shallow
        self._flash_timer = None
        self._edit_timeout_timer = None
        self._breath_timer = None
        self._breath_frame = 0
        self._breath_offset = hash(session_name) % len(BREATH_COLORS)
        if is_current:
            self.add_class("current")
        self._apply_blocker_alert_class(has_blocker_alert)
        self._update_flash()
        self._update_breathing()

    def _tree_chars(self) -> tuple[str, str, str]:
        """Return (top, branch, tail) tree characters."""
        if self.is_last:
            return ("│", "└── ", "")
        return ("│", "├── ", "│")

    def set_strip(self, strip: bool) -> None:
        """Collapsed (auto-hidden) sidebar: show only the status dot."""
        if getattr(self, "_strip", False) == strip:
            return
        self._strip = strip
        try:
            self.query_one(".name", Static).update(self._format_name_text())
        except Exception:
            pass

    def _format_name_text(self) -> str:
        """Build the name text (without worktree suffix — that's a separate widget)."""
        branch_char = self._tree_chars()[1]
        indicator = self.indicator_markup()
        if getattr(self, "_strip", False):
            return indicator
        return f"{branch_char}{indicator} {self.session_name}"

    def indicator_markup(self) -> str:
        """The session's status dot, as Rich markup (also used by the sidebar's bottom bar)."""
        if self.status == "deactivated":
            indicator = "\u25cb"  # ○ grey
        elif self.status == "blocked":
            indicator = "[#d70000]\u25cf[/]"  # ● static red
        elif self.status == "active" and self._breath_timer is not None:
            color = BREATH_COLORS[(self._breath_frame + self._breath_offset) % len(BREATH_COLORS)]
            indicator = f"[{color}]\u25cf[/]"  # ● animated green
        else:
            indicator = "\u25cf"  # ● grey (idle)
        return indicator

    def _tree_prefix(self) -> str:
        """Return the tree-drawing prefix for line3."""
        return "│     " if not self.is_last else "      "

    def _format_branch_text(self) -> str:
        """Build the branch/ref text (without tree prefix)."""
        if self.branch is not None:
            ref_text = self.branch
        elif self.short_sha:
            ref_text = f"HEAD: {self.short_sha}"
        else:
            return ""

        # Truncate ref to fit: sidebar is ~39 usable chars, prefix is 6
        max_ref = 39 - 6
        return ref_text[:max_ref] if max_ref > 0 else ""

    def compose(self) -> ComposeResult:
        top, branch_char, tail = self._tree_chars()
        yield Static(top, classes="line1")
        with Horizontal(classes="line2"):
            yield Static(self._format_name_text(), classes="name")
            if self.session_type == "worktree":
                suffix = " (worktree, shallow)" if self.is_shallow else " (worktree)"
                yield Static(suffix, classes="worktree-suffix")
        with Horizontal(classes="line3"):
            yield Static(self._tree_prefix(), classes="tree-prefix")
            yield Static(self._format_branch_text(), classes="branch")
            if self.lines_added:
                yield Static(f"+{self.lines_added}", classes="additions")
            if self.lines_removed:
                yield Static(f"-{self.lines_removed}", classes="deletions")
        note_view = Static(
            note_text(self.note),
            classes="note-view" if self.is_last else "note-view tree",
            id=f"note-view-{self.session_name}",
        )
        note_view.display = bool(self.note)
        yield note_view
        note_input = NoteInput(
            self.note,
            soft_wrap=True,
            compact=True,
            read_only=True,
            show_cursor=False,
            show_line_numbers=False,
            tab_behavior="focus",
            classes="note-input" if self.is_last else "note-input tree",
            id=f"note-input-{self.session_name}",
        )
        note_input.display = False
        yield note_input
        yield Static(tail, classes="line4")
        remove_box = self._RemoveBox("Remove", classes="remove")
        remove_box.styles.offset = (REMOVE_CONFIRM_WIDTH, 0)
        yield remove_box

    @property
    def remove_shown(self) -> bool:
        return self._remove_shown

    @property
    def remove_pending(self) -> bool:
        return self._remove_pending

    def set_removable(self, removable: bool) -> None:
        """Slide the Remove box in from the right, or back out, dropping any pending confirmation."""
        if removable == self._remove_shown:
            return
        self._remove_shown = removable
        box = self.query_one(".remove", Static)
        if removable:
            box.styles.animate("offset", value=cells_offset(0), duration=REMOVE_SLIDE_DURATION)
        else:
            self.hide_remove_confirmation()
            box.styles.animate("offset", value=cells_offset(REMOVE_CONFIRM_WIDTH), duration=REMOVE_SLIDE_DURATION)

    def show_remove_confirmation(self, text: str) -> None:
        """Widen the Remove box with the reason removal needs confirming; the next click confirms."""
        self._remove_pending = True
        self._set_remove_box(f"{text}\nRemove anyway", REMOVE_CONFIRM_WIDTH)

    def hide_remove_confirmation(self) -> None:
        self._remove_pending = False
        self._set_remove_box("Remove", REMOVE_BOX_WIDTH)

    def _set_remove_box(self, text: str, width: int) -> None:
        box = self.query_one(".remove", Static)
        box.update(Text(text))
        box.styles.width = width

    def _toggle_flash(self) -> None:
        """Toggle the blocker-alert-flash CSS class for the flash animation."""
        self.toggle_class("blocker-alert-flash")

    def _update_flash(self) -> None:
        """Start or stop the flash timer based on current + blocker alert state."""
        should_flash = self.is_current and self.has_blocker_alert
        if should_flash and self._flash_timer is None:
            self._flash_timer = self.set_interval(0.5, self._toggle_flash)
        elif not should_flash and self._flash_timer is not None:
            self._flash_timer.stop()
            self._flash_timer = None
            self.remove_class("blocker-alert-flash")

    def _update_breathing(self) -> None:
        """Start or stop the breathing dot timer based on active status."""
        should_breathe = self.status == "active"
        if should_breathe and self._breath_timer is None:
            self._breath_timer = self.set_interval(
                BREATH_INTERVAL, self._advance_breath
            )
        elif not should_breathe and self._breath_timer is not None:
            self._breath_timer.stop()
            self._breath_timer = None
            self._breath_frame = 0
            try:
                self.query_one(".name", Static).update(self._format_name_text())
            except Exception:
                pass  # widget not yet mounted

    def _advance_breath(self) -> None:
        """Advance the breathing animation by one frame."""
        self._breath_frame = (self._breath_frame + 1) % len(BREATH_COLORS)
        try:
            self.query_one(".name", Static).update(self._format_name_text())
        except Exception:
            pass  # widget not yet mounted

    def _apply_blocker_alert_class(self, has_blocker_alert: bool) -> None:
        """Add/remove the blocker-alert CSS class for the row red background."""
        if has_blocker_alert:
            self.add_class("blocker-alert")
        else:
            self.remove_class("blocker-alert")

    def update_state(
        self, is_active: bool, is_current: bool,
        status: str, has_blocker_alert: bool,
        branch: str | None = None, short_sha: str = "",
        lines_added: int = 0, lines_removed: int = 0,
        note: str = "",
        is_shallow: bool = False,
    ) -> None:
        """Update mutable display state without rebuilding the widget."""
        if is_active != self.is_active:
            self.is_active = is_active
        if is_current != self.is_current:
            self.is_current = is_current
            if is_current:
                self.add_class("current")
            else:
                self.remove_class("current")
        if status != self.status:
            self.status = status
            self._update_breathing()
            self.query_one(".name", Static).update(self._format_name_text())
        if has_blocker_alert != self.has_blocker_alert:
            self.has_blocker_alert = has_blocker_alert
            self._apply_blocker_alert_class(has_blocker_alert)
        if (branch != self.branch or short_sha != self.short_sha
                or lines_added != self.lines_added or lines_removed != self.lines_removed):
            self.branch = branch
            self.short_sha = short_sha
            self.lines_added = lines_added
            self.lines_removed = lines_removed
            self.query_one(".branch", Static).update(self._format_branch_text())
            # Update additions widget
            additions = self.query(".additions")
            if self.lines_added:
                if additions:
                    additions.first().update(f"+{self.lines_added}")
                else:
                    line3 = self.query_one(".line3", Horizontal)
                    line3.mount(Static(f"+{self.lines_added}", classes="additions"))
            elif additions:
                additions.first().remove()
            # Update deletions widget
            deletions = self.query(".deletions")
            if self.lines_removed:
                if deletions:
                    deletions.first().update(f"-{self.lines_removed}")
                else:
                    line3 = self.query_one(".line3", Horizontal)
                    line3.mount(Static(f"-{self.lines_removed}", classes="deletions"))
            elif deletions:
                deletions.first().remove()
        if note != self.note and not self._editing:
            self.note = note
            try:
                self._refresh_note_view()
                self.query_one(f"#note-input-{self.session_name}", NoteInput).load_text(note)
            except Exception:
                pass
        if is_shallow != self.is_shallow:
            self.is_shallow = is_shallow
            try:
                suffix_widget = self.query_one(".worktree-suffix", Static)
                suffix = " (worktree, shallow)" if is_shallow else " (worktree)"
                suffix_widget.update(suffix)
            except Exception:
                pass
        self._update_flash()

    async def on_click(self) -> None:
        """Handle click: single-click selects, double-click edits note."""
        now = time.monotonic()
        elapsed = now - self._last_click_time
        self._last_click_time = now
        if self._editing:
            self.save_and_close_editor()
        elif elapsed < 0.4:
            self._enter_edit_mode()
        else:
            self.post_message(self.Selected(self.session_name, self.session_id))

    def _refresh_note_view(self) -> None:
        view = self.query_one(f"#note-view-{self.session_name}", Static)
        view.update(note_text(self.note))
        view.display = bool(self.note)

    def _enter_edit_mode(self) -> None:
        """Swap the rendered note for the raw-text editor."""
        self._editing = True
        try:
            note_input = self.query_one(f"#note-input-{self.session_name}", NoteInput)
        except Exception:
            self._editing = False
            return
        self.query_one(f"#note-view-{self.session_name}").display = False
        note_input.display = True
        note_input.read_only = False
        note_input.show_cursor = True
        note_input.add_class("editing")
        note_input.focus()
        self._edit_timeout_timer = self.set_timer(EDIT_INACTIVITY_TIMEOUT, self._on_edit_timeout)

    def _reset_edit_timeout(self) -> None:
        """Reset the inactivity timer (called on text changes)."""
        if self._edit_timeout_timer is not None:
            self._edit_timeout_timer.stop()
        self._edit_timeout_timer = self.set_timer(EDIT_INACTIVITY_TIMEOUT, self._on_edit_timeout)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        """Reset inactivity timer when the user types."""
        if self._editing:
            self._reset_edit_timeout()

    def _on_edit_timeout(self) -> None:
        """Auto-save after inactivity."""
        self._edit_timeout_timer = None
        self.save_and_close_editor()

    def _exit_edit_mode(self, new_note: str | None = None) -> None:
        """Hide the editor and show the rendered note again."""
        self._editing = False
        if self._edit_timeout_timer is not None:
            self._edit_timeout_timer.stop()
            self._edit_timeout_timer = None
        if new_note is not None:
            self.note = new_note
        try:
            note_input = self.query_one(f"#note-input-{self.session_name}", NoteInput)
        except Exception:
            return
        note_input.read_only = True
        note_input.show_cursor = False
        note_input.remove_class("editing")
        note_input.load_text(self.note)
        note_input.move_cursor((0, 0))
        note_input.display = False
        self._refresh_note_view()

        def _scroll_top() -> None:
            note_input.scroll_home(animate=False)

        self.call_after_refresh(_scroll_top)

    def save_and_close_editor(self) -> None:
        """Save the current note and close the editor (used when clicking away)."""
        if not self._editing:
            return
        try:
            note_input = self.query_one(f"#note-input-{self.session_name}", NoteInput)
            new_note = note_input.text.strip()
        except Exception:
            new_note = self.note
        self.post_message(self.NoteEdited(self.session_name, new_note))
        self._exit_edit_mode(new_note)

    def on_note_input_submitted(self, event: NoteInput.Submitted) -> None:
        """Save the note on Enter."""
        if not self._editing:
            return
        new_note = event.value.strip()
        self.post_message(self.NoteEdited(self.session_name, new_note))
        self._exit_edit_mode(new_note)

    def key_escape(self) -> None:
        """Save and close on Escape."""
        if self._editing:
            self.save_and_close_editor()
