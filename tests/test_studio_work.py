"""Recording a script over several sessions: the finished lines are on disk,
found again by the script, and put back."""

from __future__ import annotations

import json
from types import SimpleNamespace as Obj

import numpy as np
import pytest

pytest.importorskip("sounddevice", reason="needs PortAudio")
pytest.importorskip("faster_whisper", reason="needs faster-whisper")
import studio_recorder  # noqa: E402
import studio_work  # noqa: E402
from studio_work import StudioWork  # noqa: E402

RATE = studio_recorder.RECORD_RATE
TEXTS = ["The old man climbs the stairs.", "He opens the door.", "He smiles.", "A dog barks at him."]


def script(*texts, start=0):
    return [Obj(line_number=i + 1, description=text, time_in_ms=start + i * 5000, time_out_ms=start + i * 5000 + 4000)
            for i, text in enumerate(texts)]


class Mic:
    def __init__(self, **options):
        pass

    def start(self):
        pass

    def close(self):
        pass


@pytest.fixture
def session(monkeypatch, tmp_path):
    """Start a session on the script's earlier work. No worker thread: the
    test does its steps."""
    monkeypatch.setattr(studio_recorder.sd, "InputStream", Mic)
    monkeypatch.setattr(studio_recorder.StudioRecorder, "_transcription_worker", lambda self: None)

    def start(lines, work=None, **options):
        work = work or StudioWork.find(lines, tmp_path) or StudioWork.new(lines, tmp_path)
        options.setdefault("start_at", work.first_to_record())
        r = studio_recorder.StudioRecorder(lines, work=work, keep_in=work.folder, **options)
        assert r.start_studio_session()
        return r
    return start


def speak(r, level, seconds=1.0):
    sound = np.concatenate([np.full(int(RATE * seconds), level, dtype=np.float32), np.zeros(RATE // 2, dtype=np.float32)])
    r._audio_callback(sound.reshape(-1, 1), len(sound), None, None)


def read(r, level):
    """Read the current line, and let the worker finish it."""
    speak(r, level)
    assert r.accept_line()
    while r._tidy_next():
        pass


def level_at(audio, ms):
    return round(audio.get_array_of_samples()[int(ms * audio.frame_rate / 1000)] / 32767, 2)


def test_a_second_session_carries_on_and_has_the_first_ones_lines(session, tmp_path):
    lines = script(*TEXTS)
    assert StudioWork.find(lines, tmp_path) is None
    assert StudioWork.find(lines, tmp_path / "not there") is None
    first = session(lines)
    read(first, 0.2)
    read(first, 0.3)
    # No stop: SpeechCraft crashed here.
    work = StudioWork.find(lines, tmp_path)
    assert work.finished() == {0, 1} and work.first_to_record() == 2
    second = session(lines)
    assert second.get_current_line().line_number == 3 and second.get_progress()["completed_lines"] == 2
    read(second, 0.4)
    audio = second.stop_studio_session()
    assert [level_at(audio, i * 5000 + 600) for i in range(3)] == [0.2, 0.3, 0.4]
    report = second.get_session_report()
    assert "Completed Lines: 3" in report and "Recorded in this session: 1" in report
    assert "Line 3: " in report and "Line 1: " not in report and "again to carry on" in report
    assert work.folder == StudioWork.find(lines, tmp_path).folder     # one folder for all of it


def test_one_line_is_recorded_again_and_then_the_missing_ones(session, tmp_path):
    lines = script(*TEXTS)
    r = session(lines)
    for level in (0.2, 0.3, 0.4):
        read(r, level)
    r.stop_studio_session()
    r = session(lines, start_at=1)
    read(r, 0.6)
    assert r.get_current_line().line_number == 4                # 3 is recorded
    assert r.get_progress()["completed_lines"] == 3
    r.trigger_redo()                                            # back to 2, with its old recording
    assert r.get_current_line().line_number == 2
    assert level_at(r.get_final_audio(), 5600) == 0.3
    r._save_work()
    assert level_at(StudioWork.find(lines, tmp_path).load()[1]["audio"], 600) == 0.3
    read(r, 0.7)
    r.stop_studio_session()
    assert level_at(StudioWork.find(lines, tmp_path).load()[1]["audio"], 600) == 0.7


def test_all_lines_in_a_row_when_nothing_is_skipped(session):
    lines = script(*TEXTS)
    r = session(lines)
    for level in (0.2, 0.3, 0.4):
        read(r, level)
    r.stop_studio_session()
    r = session(lines, start_at=0, skip_recorded=False)
    read(r, 0.5)
    assert r.get_current_line().line_number == 2


def test_after_the_last_line_it_goes_back_to_what_was_left_out(session):
    r = session(script(*TEXTS), start_at=2)
    read(r, 0.2)
    read(r, 0.3)
    assert r.get_current_line().line_number == 1
    read(r, 0.4)
    read(r, 0.5)
    assert r.get_current_line() is None and r.get_progress()["completed_lines"] == 4


def test_stopping_part_way_never_replaces_a_good_recording(session, tmp_path):
    lines = script(*TEXTS)
    r = session(lines)
    read(r, 0.2)
    speak(r, 0.3)                       # line 2 isn't finished
    r.stop_studio_session()
    work = StudioWork.find(lines, tmp_path)
    assert work.finished() == {0} and len(work.load()) == 2 and work.first_to_record() == 1
    r = session(lines, start_at=0)
    speak(r, 0.9)
    audio = r.stop_studio_session()
    assert level_at(audio, 600) == 0.2
    assert "Line 1: you stopped part-way" in r.get_session_report()
    r = session(lines)
    read(r, 0.4)                        # line 2 in full takes the place of the part
    assert StudioWork.find(lines, tmp_path).finished() == {0, 1} and len(r.completed_segments) == 2


def test_cancelling_keeps_the_finished_lines(session, tmp_path):
    lines = script(*TEXTS)
    r = session(lines)
    speak(r, 0.2)
    r.accept_line()                     # finished, but not cut or saved yet
    speak(r, 0.3)
    r.cancelled = True
    assert r.stop_studio_session() is None
    [line] = StudioWork.find(lines, tmp_path).load()
    assert line["line_index"] == 0 and level_at(line["audio"], 600) == 0.2


def test_lines_are_found_again_after_the_script_changed(session, tmp_path):
    r = session(script("He smiles.", "He waves.", "He smiles.", "He leaves."))
    for level in (0.2, 0.3, 0.4):
        read(r, level)
    r.stop_studio_session()
    changed = script("A title.", "He smiles.", "He waves slowly.", "He smiles.", "He leaves.", start=60000)
    work = StudioWork.find(changed, tmp_path)
    assert work.finished() == {1, 3} and work.lost == 1
    assert [level_at(seg["audio"], 600) for seg in work.load()] == [0.2, 0.4]
    assert StudioWork.find(script("Another film.", "He smiles.", "The end."), tmp_path) is None


def test_starting_again_leaves_the_earlier_recording_alone(session, tmp_path):
    lines = script(*TEXTS)
    read(session(lines), 0.2)
    old = StudioWork.find(lines, tmp_path)
    again = StudioWork.new(lines, tmp_path)
    assert again.folder != old.folder and StudioWork.find(lines, tmp_path).folder == old.folder
    index = studio_work.os.path.join(old.folder, studio_work.FINISHED, studio_work.INDEX)
    studio_work.os.utime(index, (1, 1))
    read(session(lines, work=again), 0.3)
    assert StudioWork.find(lines, tmp_path).folder == again.folder
    assert level_at(old.load()[0]["audio"], 600) == 0.2


def test_damaged_files_dont_get_in_the_way(session, tmp_path):
    lines = script(*TEXTS)
    r = session(lines)
    for level in (0.2, 0.3, 0.4):
        read(r, level)
    finished = studio_work.os.path.join(r.work.folder, studio_work.FINISHED)
    studio_work.os.remove(studio_work.os.path.join(finished, "Line 0001.wav"))
    with open(studio_work.os.path.join(finished, "Line 0002.wav"), "wb") as f:
        f.write(b"not a sound")
    work = StudioWork.find(lines, tmp_path)
    assert work.finished() == {1, 2}
    assert [seg["line_index"] for seg in work.load()] == [2]
    for i, text in enumerate(("{", "[]", json.dumps({"script": 5, "lines": []}))):
        bad = tmp_path / f"bad {i}" / studio_work.FINISHED
        bad.mkdir(parents=True)
        (bad / studio_work.INDEX).write_text(text)
    assert StudioWork.find(lines, tmp_path).folder == work.folder


def test_a_disk_that_wont_save_is_said_and_costs_nothing(session, tmp_path):
    lines = script(*TEXTS)
    (tmp_path / "file").write_text("in the way")
    r = session(lines, work=StudioWork(lines, str(tmp_path / "file")))
    read(r, 0.2)
    assert level_at(r.stop_studio_session(), 600) == 0.2
    assert "save your project now" in r.get_session_report()


def test_a_microphone_with_another_rate_can_add_to_it(session, monkeypatch):
    lines = script(*TEXTS)
    r = session(lines)
    read(r, 0.2)
    r.stop_studio_session()
    r = session(lines)
    r.sample_rate = 44100
    audio = r.stop_studio_session()
    assert audio.frame_rate == 44100 and level_at(audio, 600) == 0.2


def test_the_window_offers_where_to_start(session, tmp_path, wx_app):
    from dialogs.recording_dialogs import StudioRecordingDialog
    lines = script(*TEXTS)
    read(session(lines), 0.2)
    dlg = StudioRecordingDialog(None, lines, work=StudioWork.find(lines, tmp_path))
    try:
        assert dlg.start_at.GetStringSelection() == "2: He opens the door."
        assert dlg.start_at.GetString(0) == "1, recorded: The old man climbs the stairs."
        assert dlg.line_to_read.GetValue() == "2: He opens the door."
        dlg.start_at.SetSelection(3)
        dlg.on_start_at(None)
        assert dlg.line_to_read.GetValue() == "4: A dog barks at him."
        dlg.on_start_recording(None)
        assert dlg.recording and dlg.studio_recorder.get_current_line().line_number == 4
        assert dlg.studio_recorder.get_progress()["completed_lines"] == 1
        assert not dlg.start_at.IsEnabled()
    finally:
        dlg.Destroy()


@pytest.mark.parametrize("button", ["Carry On", "Start Again", "Cancel"])
def test_the_question_about_carrying_on(session, tmp_path, monkeypatch, wx_app, button):
    import wx
    import audio_editor
    lines = script(*TEXTS)
    read(session(lines), 0.2)
    monkeypatch.setattr(studio_work, "takes_folder", lambda: str(tmp_path))
    asked = []

    class Ask:
        def __init__(self, parent, message, *rest):
            asked.append(message)

        def __enter__(self):
            return self

        def __exit__(self, *rest):
            pass

        def SetYesNoCancelLabels(self, *labels):
            self.labels = labels

        def ShowModal(self):
            return (wx.ID_YES, wx.ID_NO, wx.ID_CANCEL)[self.labels.index(button)]
    monkeypatch.setattr(wx, "MessageDialog", Ask)
    answer = audio_editor.SpeechCraftFrame._work_to_carry_on(Obj(current_script=lines))
    assert "recorded 1 of the 4 lines" in asked[0] and "Carry on at line 2?" in asked[0]
    if button == "Carry On":
        assert answer.finished() == {0}
    else:
        assert answer is (None if button == "Start Again" else False)
