"""Opening scripts: the layouts people really use, and saying so when one
can't be read."""

from __future__ import annotations

import datetime
from types import SimpleNamespace as Obj

import pytest

import script_handler as sh

openpyxl = pytest.importorskip("openpyxl")


def workbook(path, **sheets):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return str(path)


FRAMES = [["ml, "], ["TIME IN ", "TIME OUT", "DESCRIPTION", "COMMENTS"],
          ["00:00:00:01", "00:00:02:05", "White text fades in.", "Edited"],
          ["00:00:05:25", "00:00:11:29", "Inside the bus,\na man sits."]]


def test_headings_on_row_two_and_times_in_frames(tmp_path):
    [sheet] = sh.ScriptParser.read_excel(workbook(tmp_path / "a.xlsx", One=FRAMES))
    assert sheet.frame_rate == 30 and sheet.skipped == []
    assert [(x.line_number, x.time_in_ms, x.time_out_ms, x.description) for x in sheet.lines] == [
        (1, 33, 2166, "White text fades in."), (2, 5833, 11966, "Inside the bus, a man sits.")]


def test_a_sheet_without_headings_keeps_its_first_row(tmp_path):
    lines = sh.ScriptUtils.load_script(workbook(tmp_path / "a.xlsx", One=[
        ["00:24:48:07", "00:24:49:21", "She pulls the curtain."], ["00:24:51:20", "00:24:56:24", "She opens the door."]]))
    assert [x.description for x in lines] == ["She pulls the curtain.", "She opens the door."]
    assert lines[0].time_in_ms == (24 * 60 + 48) * 1000 + 280     # 25 frames a second


def test_the_older_layouts_still_work(tmp_path):
    lines = sh.ScriptUtils.load_script(workbook(tmp_path / "a.xlsx", One=[
        ["Time In", "Time Out", "Description"], ["00:00:05.500", "00:00:07", "One"], ["01:10", "01:12,25", "Two"],
        [datetime.time(0, 2, 0), datetime.time(0, 2, 3, 500000), "Three"]]))
    assert [(x.time_in_ms, x.time_out_ms) for x in lines] == [(5500, 7000), (70000, 72250), (120000, 123500)]


def test_rows_that_cant_be_used_are_named(tmp_path):
    [sheet] = sh.ScriptParser.read_excel(workbook(tmp_path / "a.xlsx", One=[
        ["Start", "End", "Text"], ["00:00:01", "00:00:02", "Good"], ["soon", "00:00:04", "Bad time"],
        ["00:00:09", "00:00:08", "Backwards"], [None, None, None]]))
    assert [x.description for x in sheet.lines] == ["Good"]
    assert [row.split(":")[0] for row in sheet.skipped] == ["Row 3", "Row 4"]


def test_a_subtitle_file_opens(tmp_path):
    path = tmp_path / "a.srt"
    path.write_text("\ufeff1\n00:00:05,000 --> 00:00:10,500\nHello\nthere\n\n2\n00:00:11,000 --> 00:00:12,000\nBye\n",
                    encoding="utf-8")
    lines = sh.ScriptUtils.load_script(str(path))
    assert [(x.time_in_ms, x.time_out_ms, x.description) for x in lines] == [(5000, 10500, "Hello there"), (11000, 12000, "Bye")]


def test_a_project_keeps_its_script(tmp_path):
    import audio_tracks
    from project_handler import ProjectHandler
    script = [sh.ScriptLine(1, 0, 1000, "Léa waits", "Léa waits")]
    path = str(tmp_path / "a.scproj")
    for given, back in ((script, script), (None, None)):
        ok, message = ProjectHandler.save_project(path, audio_tracks.TrackManager(), "", None, given)
        assert ok, message
        ok, data = ProjectHandler.load_project(path, audio_tracks.TrackManager())
        assert ok and data["script"] == back


@pytest.fixture
def window(monkeypatch, wx_app):
    wx = pytest.importorskip("wx")
    pytest.importorskip("sounddevice")
    import audio_editor
    frame = next(c for c in vars(audio_editor).values() if hasattr(c, "_open_script_file"))
    log, boxes, asked = [], [], []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *a, **k: boxes.append(text))

    class Choice:
        answer = None

        def __init__(self, parent, message, title, choices):
            asked.append(choices)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def SetSelection(self, n):
            self.n = n

        def ShowModal(self):
            return wx.ID_CANCEL if Choice.answer == "cancel" else wx.ID_OK

        def GetSelection(self):
            return self.n if Choice.answer is None else Choice.answer

    monkeypatch.setattr(wx, "SingleChoiceDialog", Choice)
    me = Obj(current_script=["old"], log_area=Obj(AppendText=log.append), SetStatusText=lambda text: None)
    me.open = lambda path: frame._open_script_file(me, path)
    me.log, me.boxes, me.asked, me.choice = log, boxes, asked, Choice
    return me


def test_several_scripts_ask_which_sheet(window, tmp_path):
    other = [["00:00:01", "00:00:02", "Other"]]
    path = workbook(tmp_path / "a.xlsx", First=FRAMES, Notes=[["Call Sam"]], Second=other)
    window.open(path)
    assert window.asked == [["First (2 lines)", "Second (1 lines)"]]
    assert len(window.current_script) == 2 and "30 frames a second" in "".join(window.log)
    window.choice.answer = 1
    window.open(path)
    assert [x.description for x in window.current_script] == ["Other"]
    window.choice.answer = "cancel"
    window.open(path)
    assert [x.description for x in window.current_script] == ["Other"] and window.boxes == []


def test_an_unreadable_script_says_so_and_changes_nothing(window, tmp_path):
    window.open(workbook(tmp_path / "a.xlsx", One=[["Time in", "Time out", "Description"], ["later", "later", "Hm"]]))
    assert window.current_script == ["old"]
    assert "No script lines could be read" in window.boxes[0] and "Row 2" in window.boxes[0]
