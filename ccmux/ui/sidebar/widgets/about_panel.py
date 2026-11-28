"""AboutPanel — info/about panel widget for the sidebar."""

from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Checkbox, Static

from ccmux import __version__

ABOUT_TEXT = f"""\
[dim]version {__version__}[/]

Made by [bold #bcbcbc]The Humble Transistor[/]
Embedded electronics development
[dim]https://TheHumbleTransistor.com[/]

Contribute here:
[dim]https://github.com/TheHumbleTransistor/ccmux[/]
"""


class AboutPanel(Vertical):
    """Info/about panel shown when the title banner is clicked."""

    class Closed(Message):
        """Posted when the back button is clicked."""

    class AutoHideChanged(Message):
        """Posted when the desktop auto-hide setting is toggled."""

        def __init__(self, value: bool) -> None:
            super().__init__()
            self.value = value

    class _BackButton(Static):
        def on_click(self) -> None:
            self.post_message(AboutPanel.Closed())

    def compose(self):
        yield self._BackButton("[#666666]\u2190 back[/]", id="about-back")
        yield Static(ABOUT_TEXT, id="about-content")
        yield Static("[bold #bcbcbc]Settings[/]", id="about-settings-title")
        yield Checkbox("Auto-hide sidebar on desktop", False, id="about-auto-hide", compact=True)
        yield Static("[dim]A strip of status dots until clicked.[/]", id="about-auto-hide-help")

    def set_auto_hide(self, value: bool) -> None:
        """Show the current setting without posting a change."""
        box = self.query_one("#about-auto-hide", Checkbox)
        with box.prevent(Checkbox.Changed):
            box.value = value

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id == "about-auto-hide":
            event.stop()
            self.post_message(self.AutoHideChanged(event.value))
