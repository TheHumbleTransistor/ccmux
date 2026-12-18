"""Session note text: Markdown links shown as labels that act as terminal hyperlinks."""

import re

from rich.style import Style
from rich.text import Text

LINK = re.compile(r"\[([^\]\n]+)\]\((\S+?)\)")


def note_text(note: str) -> Text:
    """Render a note as Rich Text; each [label](address) becomes the label, linked to the address."""
    text = Text()
    pos = 0
    for match in LINK.finditer(note):
        text.append(note[pos:match.start()])
        text.append(match.group(1), Style(link=match.group(2), underline=True))
        pos = match.end()
    text.append(note[pos:])
    return text


def note_plain(note: str) -> str:
    """The note as shown: labels in place of Markdown links."""
    return LINK.sub(r"\1", note)
