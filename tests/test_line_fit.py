"""Lines that are too long for their gap: said straight away, and speeded up
when that's wanted and enough."""

from __future__ import annotations

from types import SimpleNamespace as Obj

import numpy as np
import pytest

pytest.importorskip("sounddevice", reason="needs PortAudio")
pytest.importorskip("faster_whisper", reason="needs faster-whisper")
import line_fit  # noqa: E402
import reading_line  # noqa: E402
import studio_recorder  # noqa: E402
import take_tidy  # noqa: E402
from studio_work import StudioWork  # noqa: E402

RATE = studio_recorder.RECORD_RATE


def script(*times):
    return [Obj(line_number=i + 1, description=f"This is line number {i + 1} of the film.", time_in_ms=a, time_out_ms=b)
            for i, (a, b) in enumerate(times)]


LINES = script((0, 2000), (3000, 5000), (9000, 11000))


@pytest.mark.parametrize("length, faster, expected", [
    (2.1, False, None),             # nobody hears a tenth of a second
    (2.5, False, (0.5, 0)),
    (3.5, False, (1.5, 0.5)),       # and over the next line
    (2.15, True, None),             # 8 percent is enough
    (2.5, True, (0.5, 0)),          # it isn't here, so the voice is left alone
    (3.2, True, (1.0, 0)),          # enough to end before the next line
])
def test_what_fits(length, faster, expected):
    found = line_fit.problem(length, LINES, 0, faster)
    assert found == (pytest.approx(expected) if expected else None)


def test_the_last_line_and_odd_times():
    assert line_fit.problem(9, LINES, 2) == (7, 0)
    assert line_fit.problem(9, script((0, 0)), 0) is None       # no gap given
    assert line_fit.speed(9, script((0, 0)), 0) == 1
    assert line_fit.problem(3, script((5000, 7000), (1000, 2000)), 0) == (1, 0)     # out of order


def test_the_words_for_it():
    assert line_fit.short(5, None) == ""
    assert line_fit.short(5, (1.23, 0)) == "5 is 1.2 s too long"
    assert line_fit.short(5, (3.0, 0.8)) == "5 runs 0.8 s into the next"
    assert line_fit.sentence((3.0, 0.8)) == "3.0 seconds too long for its gap, and 0.8 seconds into the next line"
    assert reading_line.line_text(6, "He waves.", note="5 is 1.2 s too long") == "5 is 1.2 s too long. 6: He waves."


def test_the_length_is_known_before_the_cut():
    """Not the failed attempt, what's said afterwards, or all of a long pause."""
    def sound(seconds):
        return np.full(int(RATE * seconds), 0.5, dtype=np.float32)

    def quiet(seconds):
        return np.zeros(int(RATE * seconds), dtype=np.float32)
    take = np.concatenate([sound(1), quiet(1), sound(1), quiet(2), sound(1), quiet(1), sound(1)])
    words = [("He", 0, .5), ("op-", .5, 1), ("He", 2, 2.5), ("opens", 2.5, 3), ("the", 5, 5.5), ("door", 5.5, 6),
             ("okay", 7, 8)]
    length = take_tidy.line_length(take, RATE, "He opens the door.", words)
    assert length == pytest.approx(0.15 + 1 + 0.6 + 1, abs=0.1)
    assert take_tidy.line_length(quiet(2), RATE, "He opens the door.", None) == 0


def tone(seconds, rate=RATE):
    return (0.4 * np.sin(2 * np.pi * 200 * np.arange(int(rate * seconds)) / rate)).astype(np.float32)


def read(r, seconds):
    with r._lock:
        r._take.append(np.concatenate([np.zeros(RATE // 2, dtype=np.float32), tone(seconds), np.zeros(RATE // 2, dtype=np.float32)]))
    assert r.accept_line()
    note = r.said[-1][0]["note"]
    while r._tidy_next():
        pass
    return note


def recorder(work=None, speed_up=False):
    r = studio_recorder.StudioRecorder(LINES, work=work, speed_up=speed_up)
    r.said = []
    r.progress_callback = lambda progress, text, line: r.said.append((progress, text))
    r.recording = True
    return r


def test_the_reader_hears_about_it_with_the_next_line():
    r = recorder()
    assert read(r, 2.42) == "1 is 0.6 s too long"
    assert r.said[-1][1].startswith("(Line 1 is ready to play) It's 0.6 seconds too long for its gap")
    r.trigger_redo()
    assert r.said[-1][0]["note"] == "" and r.get_current_line().line_number == 1
    assert read(r, 1.5) == ""
    assert r.said[-1][1] == "(Line 1 is ready to play)"
    read(r, 2.42)
    report = r.get_session_report()
    assert "Too long for their gap: 1 (line 2)" in report and "The line was kept whole" in report


def test_speeding_up_fits_the_line_and_keeps_the_recording(tmp_path):
    work = StudioWork.new(LINES, tmp_path)
    r = recorder(work, speed_up=True)
    assert read(r, 2.0) == ""               # 2.15 with the bit before it
    [line] = r.completed_segments
    assert line_fit.seconds(line["audio"]) == pytest.approx(2.15, abs=0.05)
    film = r.get_final_audio()
    samples = np.array(film.get_array_of_samples(), dtype=np.float64) / 32767
    heard = np.flatnonzero(np.abs(samples) > 0.05)
    assert heard[-1] / RATE <= 2.02
    middle = samples[RATE // 2:RATE // 2 + RATE]
    assert abs(int(np.argmax(np.abs(np.fft.rfft(middle)))) - 200) <= 1          # the same pitch
    assert np.sqrt(np.mean(middle ** 2)) == pytest.approx(0.4 / 2 ** 0.5, rel=0.1)  # and loudness
    assert "Speeded up a little to fit: 1" in r.get_session_report()
    # It's a choice that can be changed later, for the lines recorded before too.
    found = StudioWork.find(LINES, tmp_path)
    assert line_fit.seconds(found.load()[0]["audio"]) == pytest.approx(2.15, abs=0.05)
    r.speed_up = False
    film = np.abs(np.array(r.get_final_audio().get_array_of_samples())) > 1600
    assert np.flatnonzero(film)[-1] / RATE > 2.1


def test_a_speed_up_that_fails_keeps_the_line(monkeypatch):
    def broken(audio, factor):
        raise ImportError("no pedalboard")
    monkeypatch.setattr(line_fit, "faster", broken)
    r = recorder(speed_up=True)
    read(r, 2.0)
    assert r.get_final_audio() is not None
    assert "couldn't be speeded up: no pedalboard" in r.get_session_report()


def test_the_window_shows_it(tmp_path, monkeypatch, wx_app):
    import prefs
    from dialogs.recording_dialogs import StudioRecordingDialog
    saved = {"features": {"kept": True}}
    monkeypatch.setattr(prefs, "load_prefs", lambda **_: dict(saved))
    monkeypatch.setattr(prefs, "save_prefs", lambda new, **_: saved.update(new))
    r = recorder(StudioWork.new(LINES, tmp_path))
    for seconds in (2.0, 2.42):
        read(r, seconds)
    dlg = StudioRecordingDialog(None, LINES, work=StudioWork.find(LINES, tmp_path))
    try:
        assert dlg.start_at.GetSelection() == 2
        assert dlg.start_at.GetString(1).startswith("2, recorded, 0.6 seconds too long for its gap: This is")
        dlg.speed_up.SetValue(True)
        dlg.on_speed_up(None)
        assert saved == {"features": {"kept": True}, "studio_speed_up": True}
        assert dlg.start_at.GetString(0).startswith("1, recorded: ") and dlg.start_at.GetSelection() == 2
        progress = dict(r.get_progress(), note="2 is 0.6 s too long")
        dlg._update_ui(progress, "(Line 2 saved)", LINES[2])
        assert dlg.line_to_read.GetValue() == "2 is 0.6 s too long. 3: This is line number 3 of the film."
        dlg.line_to_read.SetInsertionPoint(30)
        dlg._update_ui(progress, "this is", LINES[2])           # still reading it
        assert dlg.line_to_read.GetInsertionPoint() == 30
        dlg._update_ui(progress, "(Line 3 saved)", None)
        assert dlg.line_to_read.GetValue().startswith("2 is 0.6 s too long. End of the script, 1 line")
    finally:
        dlg.Destroy()
