"""The script line to read now, in a text box a Braille display can follow.

The box is an ordinary read-only edit field that keeps the keyboard focus
while recording, so a screen reader shows it on the Braille display and the
display's own keys pan through it.

NVDA doesn't refresh Braille when a program changes the text of an edit
field, only when its cursor moves to a different place (NVDA 2026,
NVDAObjects/window/edit.py). So after each change the cursor is moved a
little and then back to the start. NVDA doesn't speak for that, which
matters next to an open microphone.
"""

from __future__ import annotations

import wx

ALL_DONE = "All lines recorded. Press Stop and Finish."


def end_text(missing: int) -> str:
    """What to show when there's no next line."""
    if not missing:
        return ALL_DONE
    return f"End of the script, {missing} {'line' if missing == 1 else 'lines'} not recorded. Press Stop and Finish."


def line_text(number, text: str, redo: bool = False, note: str = "") -> str:
    """One unbroken line, short at the front to leave cells for the script.
    ``note`` is about the line just finished."""
    return f"{note + '. ' if note else ''}{'Redo ' if redo else ''}{number}: {' '.join(str(text).split())}"


def show(box: wx.TextCtrl, text: str, again: bool = False) -> None:
    """Put a line in the box. The same text is left alone, so the reader
    isn't sent back to the start of it, unless ``again`` (a redo)."""
    if box.GetValue() == text and not again:
        return
    box.SetValue(text)
    box.SetInsertionPoint(min(2, len(text)))

    def back():
        # Not if the window has gone, or the reader has moved by themselves.
        if box and box.GetInsertionPoint() == min(2, len(box.GetValue())):
            box.SetInsertionPoint(0)

    wx.CallLater(150, back)
