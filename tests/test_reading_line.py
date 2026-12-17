"""The line to read, as a Braille display follows it."""

from __future__ import annotations

from types import SimpleNamespace as Obj

import pytest

wx = pytest.importorskip("wx")
import reading_line  # noqa: E402

LINES = [Obj(line_number=n, description=d, time_in_ms=0, time_out_ms=900)
         for n, d in ((1, "He holds a\nbriefcase on his lap."), (2, "He opens the door."))]


@pytest.fixture
def later(monkeypatch):
    waiting = []
    monkeypatch.setattr(wx, "CallLater", lambda ms, do: waiting.append(do))
    return waiting


def test_the_cursor_moves_so_nvda_reads_the_new_line(wx_app, later):
    frame = wx.Frame(None)
    box = wx.TextCtrl(frame, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP)
    try:
        reading_line.show(box, "1: One two three")
        assert box.GetInsertionPoint() == 2     # somewhere else first ...
        later.pop()()
        assert box.GetInsertionPoint() == 0     # ... then the start
        box.SetInsertionPoint(7)
        reading_line.show(box, "1: One two three")
        assert box.GetInsertionPoint() == 7 and not later    # the reader isn't disturbed
        reading_line.show(box, "Redo 1: One two three", again=True)
        box.SetInsertionPoint(9)                # already reading on
        later.pop()()
        assert box.GetInsertionPoint() == 9
        reading_line.show(box, "2: Next")
    finally:
        frame.Destroy()
    later.pop()()       # the window has gone: no crash


def test_the_studio_window_follows_the_recording(wx_app, later):
    from dialogs.recording_dialogs import StudioRecordingDialog
    dlg = StudioRecordingDialog(None, LINES)
    shown = dlg.line_to_read.GetValue
    progress = {"progress_percent": 0, "current_line": 1, "total_lines": 2, "completed_lines": 0}
    try:
        assert shown() == "1: He holds a briefcase on his lap."      # before recording starts
        dlg._update_ui(progress, "he holds", LINES[0])
        dlg._update_ui(progress, "(Line 1 saved)", LINES[1])
        assert shown() == "2: He opens the door."
        dlg._update_ui(progress, "REDO", LINES[0])
        assert shown() == "Redo 1: He holds a briefcase on his lap."
        dlg.line_to_read.SetInsertionPoint(12)
        dlg._update_ui(progress, "he holds", LINES[0])               # heard part of it
        assert shown().startswith("Redo 1:") and dlg.line_to_read.GetInsertionPoint() == 12
        dlg._update_ui(dict(progress, completed_lines=2), "(Line 2 saved)", None)
        assert shown() == reading_line.ALL_DONE
    finally:
        dlg.Destroy()


def test_the_keys_reach_the_recorder_only_while_recording(wx_app, later):
    from dialogs.recording_dialogs import StudioRecordingDialog
    dlg = StudioRecordingDialog(None, LINES)
    did = []
    dlg.studio_recorder = Obj(trigger_redo=lambda: did.append("redo"), accept_line=lambda: did.append("next") or True,
                              stop_studio_session=lambda: None)
    try:
        for button in (dlg.redo_btn, dlg.next_btn):
            dlg.ProcessEvent(wx.CommandEvent(wx.EVT_MENU.typeId, button.GetId()))
        assert did == []
        dlg.recording = True
        for button in (dlg.redo_btn, dlg.next_btn):
            dlg.ProcessEvent(wx.CommandEvent(wx.EVT_MENU.typeId, button.GetId()))
        assert did == ["redo", "next"]
    finally:
        dlg.Destroy()
