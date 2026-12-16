"""Studio Recording keeps what was recorded. The microphone and the speech
recognition are stand-ins, so every sample can be accounted for."""

from __future__ import annotations

import time
from types import SimpleNamespace as Obj

import numpy as np
import pytest

pytest.importorskip("sounddevice", reason="needs PortAudio")
pytest.importorskip("faster_whisper", reason="needs faster-whisper")
import studio_recorder  # noqa: E402

RATE = studio_recorder.RECORD_RATE


def voice(seconds, level=0.5):
    return np.full(int(RATE * seconds), level, dtype=np.float32)


def quiet(seconds):
    return np.zeros(int(RATE * seconds), dtype=np.float32)


class Whisper:
    """Says whatever the test put in ``text``."""

    def __init__(self):
        self.text, self.words, self.during = "", [], None

    def transcribe(self, audio, **options):
        if isinstance(self.text, Exception):
            raise self.text
        if self.during:
            self.during()
        return [Obj(text=self.text, words=self.words)] if self.text else [], None


class Mic:
    def __init__(self, **options):
        self.closed = False

    def start(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def rec():
    lines = [Obj(line_number=1, description="The old man climbs the stairs, one by one.", time_in_ms=1000, time_out_ms=9000),
             Obj(line_number=2, description="He opens the door.", time_in_ms=10000, time_out_ms=11000)]
    r = studio_recorder.StudioRecorder(lines)
    r._whisper_model = Whisper()
    r.said = []
    r.progress_callback = lambda progress, text, line: r.said.append((text, line and line.line_number))
    r.recording = True
    return r


def hear(r, *sounds):
    for block in np.array_split(np.concatenate(sounds), 7):
        r._audio_callback(block.reshape(-1, 1), len(block), None, None)


def test_a_long_line_is_saved_whole_across_pauses(rec):
    hear(rec, voice(3), quiet(0.6))
    rec._whisper_model.text = "The old man climbs"
    rec._check_take()
    assert rec.completed_segments == [] and rec.said == [("The old man climbs", 1)]
    hear(rec, voice(2, 0.4), quiet(0.6))
    rec._whisper_model.text = "the old man climbs the stairs one by one"
    rec._check_take()
    [line] = rec.completed_segments
    assert line["checked"] and rec.said[-1][1] == 2          # the next line is asked for
    saved = np.array(line["audio"].get_array_of_samples()) / 32767
    assert np.isclose(saved, 0.5, atol=0.01).sum() == 3 * RATE
    assert np.isclose(saved, 0.4, atol=0.01).sum() == 2 * RATE


def test_what_comes_after_a_line_belongs_to_the_next(rec):
    hear(rec, voice(3), quiet(0.6))
    rec._whisper_model.text = "The old man climbs the stairs, one by one."
    rec._whisper_model.during = lambda: hear(rec, voice(1, 0.3))   # already reading on
    rec._check_take()
    rec._whisper_model.during = None
    hear(rec, quiet(0.6))
    rec._whisper_model.text = "He opens the door"
    rec._check_take()
    second = np.array(rec.completed_segments[1]["audio"].get_array_of_samples()) / 32767
    assert np.isclose(second, 0.3, atol=0.01).sum() == RATE
    assert rec.get_current_line() is None    # that was the last line


def test_half_a_line_is_not_taken_for_all_of_it(rec):
    hear(rec, voice(2), quiet(0.6))
    rec._whisper_model.text = "The old man climbs the stairs"
    rec._check_take()
    hear(rec, quiet(2))
    rec._check_take()
    assert rec.completed_segments == []


def test_stopping_part_way_keeps_the_recording_and_says_so(rec):
    hear(rec, voice(2), quiet(0.6))
    rec._whisper_model.text = "The old man"
    rec._check_take()
    hear(rec, voice(1))          # not even looked at yet
    audio = rec.stop_studio_session()
    assert np.count_nonzero(np.array(audio.get_array_of_samples())) == 3 * RATE
    report = rec.get_session_report()
    assert "Completed Lines: 0" in report and "Kept but not recognised: 1" in report and "please listen" in report


def test_stopping_in_silence_adds_nothing(rec):
    hear(rec, quiet(3))
    assert rec.stop_studio_session() is None


def test_a_line_longer_than_its_gap_is_not_cut(rec):
    rec.current_line_index = 1       # a one-second gap
    hear(rec, voice(2.5), quiet(0.6))
    rec._whisper_model.text = "He opens the door."
    rec._check_take()
    audio = rec.get_final_audio()
    assert np.count_nonzero(np.array(audio.get_array_of_samples())) == 2.5 * RATE
    assert "too long for its gap" in rec.get_session_report()


def test_redo_drops_the_bad_take_and_nothing_after_it(rec):
    hear(rec, voice(2))
    rec.trigger_redo()
    hear(rec, voice(1, 0.3))
    assert sum(len(b) for b in rec._take) == RATE and rec.said == [("REDO", 1)]
    # spoken: keep what follows the word
    hear(rec, voice(1, 0.2), quiet(0.6))
    rec._whisper_model.text = "The old oops the old man"
    rec._whisper_model.words = [Obj(word=" oops", start=0, end=1.0)]
    rec._check_take()
    kept = np.concatenate(rec._take)
    assert np.isclose(kept, 0.2).sum() == RATE and not np.isclose(kept, 0.3).any()


def test_a_redo_during_recognition_wins(rec):
    hear(rec, voice(3), quiet(0.6))
    rec._whisper_model.text = "The old man climbs the stairs, one by one."
    rec._whisper_model.during = rec.trigger_redo
    rec._check_take()
    assert rec.completed_segments == [] and rec.current_line_index == 0


def finish_first_line(rec):
    hear(rec, voice(3), quiet(0.6))
    rec._whisper_model.text = "The old man climbs the stairs, one by one."
    rec._check_take()
    assert rec.said[-1][1] == 2


def test_redo_after_a_line_is_finished_brings_that_line_back(rec):
    finish_first_line(rec)
    rec.trigger_redo()
    assert rec.said[-1] == ("REDO", 1) and rec.completed_segments == []
    rec.trigger_redo()                      # pressed twice: still that line
    assert rec.said[-1] == ("REDO", 1)
    finish_first_line(rec)
    assert len(rec.completed_segments) == 1


@pytest.mark.parametrize("said, line", [("Redo", 1), ("Nice, but redo that please", 1), ("He opens the redo", 2)])
def test_a_spoken_redo_picks_the_right_line(rec, said, line):
    rec.redo_trigger = "oops, redo"
    finish_first_line(rec)
    hear(rec, voice(1, 0.3), quiet(0.6))
    rec._whisper_model.text = said
    rec._check_take()
    assert rec.said[-1] == ("REDO", line)
    assert len(rec.completed_segments) == line - 1


def test_the_button_keeps_to_the_line_being_read(rec):
    finish_first_line(rec)
    hear(rec, voice(1, 0.3))                # the next line has been started
    rec.trigger_redo()
    assert rec.said[-1] == ("REDO", 2) and len(rec.completed_segments) == 1


def test_the_last_line_can_still_be_redone(rec):
    rec.redo_trigger = "oops, redo"
    rec.current_line_index, rec.skip_recorded = 1, False
    hear(rec, voice(2), quiet(0.6))
    rec._whisper_model.text = "He opens the door."
    rec._check_take()
    assert rec.said[-1][1] is None and rec.recording
    hear(rec, voice(1, 0.3), quiet(0.6))
    rec._whisper_model.text = "Re-do."
    rec._check_take()
    assert rec.said[-1] == ("REDO", 2) and rec.completed_segments == []


def test_next_line_keeps_a_line_that_wasnt_recognised(rec):
    assert rec.accept_line() is False       # nothing said yet
    hear(rec, voice(2))
    assert rec.accept_line() is True
    assert rec.said[-1][1] == 2
    saved = np.array(rec.completed_segments[0]["audio"].get_array_of_samples())
    assert np.count_nonzero(saved) == 2 * RATE


def test_failed_attempts_dont_stop_a_line_from_being_recognised(rec):
    hear(rec, voice(6), quiet(0.6))
    rec._whisper_model.text = "The old man cl- the old man climbs the the old man climbs the stairs, one by one."
    rec._check_take()
    assert rec.said[-1][1] == 2 and rec.completed_segments[0]["checked"]


def test_the_saved_line_is_cut_down_and_the_uncut_take_kept(rec, tmp_path):
    rec.keep_in = str(tmp_path / "takes")
    hear(rec, voice(1, 0.2), quiet(1.5), voice(3), quiet(0.6))
    whole = "The old man climbs the stairs, one by one."
    rec._whisper_model.text = whole
    rec._whisper_model.words = [Obj(word=w, start=2.5 + i * 0.3, end=2.8 + i * 0.3) for i, w in enumerate(whole.split())]
    rec._check_take()
    [line] = rec.completed_segments
    assert not line["ready"] and rec.said[-1][1] == 2       # the next line doesn't wait for it
    assert rec._tidy_next() and not rec._tidy_next()
    saved = np.array(line["audio"].get_array_of_samples()) / 32767
    assert not np.isclose(saved, 0.2, atol=0.01).any()      # the sound before it
    assert np.isclose(saved, 0.5, atol=0.01).sum() == 3 * RATE
    assert line["ready"] and rec.said[-1] == ("(Line 1 is ready to play)", 2)
    [kept] = (tmp_path / "takes").iterdir()
    assert kept.name == "Line 0001 take 1.wav" and kept.stat().st_size > 6 * RATE * 2
    report = rec.get_session_report()
    assert "left out" in report and "Uncut recordings: " in report


def test_cutting_that_fails_keeps_the_line(rec, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    rec.keep_in = str(blocked)
    finish_first_line(rec)
    rec._to_tidy[0] = rec._to_tidy[0][:3] + (None,)
    rec._whisper_model.text = RuntimeError("no memory")
    assert rec._tidy_next()
    [line] = rec.completed_segments
    assert line["ready"] and np.count_nonzero(line["audio"].get_array_of_samples()) == 3 * RATE
    assert "couldn't be kept" in rec.get_session_report()


def test_a_line_redone_while_its_cut_waits_stays_gone(rec):
    finish_first_line(rec)
    rec.trigger_redo()
    rec._tidy_next()
    assert rec.completed_segments == [] and rec.said[-1] == ("REDO", 1)


def test_the_rest_of_the_redo_word_isnt_heard_as_another_redo(rec):
    hear(rec, voice(1), quiet(0.3), voice(0.6, 0.2), quiet(0.6))
    rec._whisper_model.text = "The old, oops."
    rec._whisper_model.words = [Obj(word="oops.", start=1.3, end=1.6)]      # it ends at 1.9
    rec._check_take()
    assert not np.concatenate(rec._take).any() and rec.said == [("REDO", 1)]
    hear(rec, voice(1, 0.3), quiet(0.6))
    rec._whisper_model.text = "Oops!"
    rec._check_take()
    assert rec.said == [("REDO", 1)]        # the reader isn't sent back again
    hear(rec, voice(1, 0.3), quiet(0.6))
    rec._whisper_model.text = "The old man, oops!"
    rec._check_take()
    assert rec.said == [("REDO", 1)] * 2


def test_a_redo_word_stuck_to_spelled_out_letters_counts(rec):
    hear(rec, voice(2), quiet(0.6))
    rec._whisper_model.text = "The old man climbs the stairs, one by O-N-E-Oops!"
    rec._whisper_model.words = [Obj(word=" O-N-E-Oops!", start=1.0, end=2.0)]
    rec._check_take()
    assert rec.said == [("REDO", 1)] and rec.completed_segments == []
    assert not np.concatenate(rec._take).any()


def test_the_redo_words_are_hinted_at(rec):
    rec.redo_trigger = "oops, redo"
    assert rec._redo_hint().startswith("Oops! Redo! ")
    rec.redo_trigger = ""
    assert rec._redo_hint() is None


def test_no_redo_word_or_one_in_the_script_never_restarts_a_line(rec):
    rec._whisper_model.text = "He opens the door"
    for word in ("", "stairs"):
        rec.redo_trigger = word
        rec._whisper_model.text = "the old man climbs the stairs"
        assert rec._transcribe(voice(1))[1] is None


def test_recognition_failing_is_said_once_and_the_sound_is_kept(rec, monkeypatch):
    monkeypatch.setattr(studio_recorder.sd, "InputStream", Mic)
    monkeypatch.setattr(studio_recorder.time, "sleep", lambda s, real=time.sleep: real(0.01))
    rec.recording = False
    rec._whisper_model.text = RuntimeError("no model")
    assert rec.start_studio_session()
    mic = rec._stream
    hear(rec, voice(2), quiet(0.6))
    real_end = time.monotonic() + 5
    while not rec.said and time.monotonic() < real_end:
        pass
    audio = rec.stop_studio_session()
    assert len(rec.said) == 1 and "still kept" in rec.said[0][0]
    assert mic.closed and np.count_nonzero(np.array(audio.get_array_of_samples())) == 2 * RATE


def test_a_microphone_that_wont_open_is_an_error(rec, monkeypatch):
    class Broken(Mic):
        def start(self):
            raise OSError("no microphone")
    monkeypatch.setattr(studio_recorder.sd, "InputStream", Broken)
    monkeypatch.setattr(studio_recorder.sd, "query_devices", lambda *a: {"default_samplerate": 44100.0})
    rec.recording = False
    with pytest.raises(OSError):
        rec.start_studio_session()
    assert rec.recording is False and rec._stream is None


def test_a_microphone_without_48_khz_uses_its_own_rate(rec, monkeypatch):
    asked = []

    class Only44(Mic):
        def __init__(self, **options):
            super().__init__()
            asked.append(options["samplerate"])
            if options["samplerate"] != 44100:
                raise OSError("Invalid sample rate")
    monkeypatch.setattr(studio_recorder.sd, "InputStream", Only44)
    monkeypatch.setattr(studio_recorder.sd, "query_devices", lambda *a: {"default_samplerate": 44100.0})
    rec.recording = False
    assert rec.start_studio_session()
    hear(rec, np.full(44100, 0.5, dtype=np.float32))
    audio = rec.stop_studio_session()
    assert asked == [48000, 44100] and audio.frame_rate == 44100
    assert np.count_nonzero(np.array(audio.get_array_of_samples())) == 44100
    assert "44.1 kHz" in rec.get_session_report()


def test_high_sounds_are_kept_in_the_recording_but_not_sent_to_recognition(rec):
    """The saved audio has the 48 kHz detail, through the editor's mix too."""
    import audio_tracks
    t = np.arange(RATE * 2) / RATE
    low, high = (0.3 * np.sin(2 * np.pi * f * t).astype(np.float32) for f in (1000, 12000))

    def strength(samples, rate, f):
        samples = samples[rate // 2:rate // 2 + rate]      # one second, so 1 Hz steps
        return 2 * np.abs(np.fft.rfft(samples))[f] / rate

    for rate in (48000, 44100):
        s = np.arange(rate * 2) / rate
        copy = studio_recorder.for_speech(
            (0.3 * np.sin(2 * np.pi * 1000 * s) + 0.3 * np.sin(2 * np.pi * 12000 * s)).astype(np.float32), rate)
        assert len(copy) == 32000 and copy.dtype == np.float32
        assert strength(copy, 16000, 1000) == pytest.approx(0.3, abs=0.02)
        assert strength(copy, 16000, 4000) < 0.003         # where 12 kHz would fold back to

    hear(rec, low + high)
    audio = rec.stop_studio_session()
    tracks = audio_tracks.TrackManager()
    tracks.add_track("Studio Recording", audio_segment=audio)
    mixed = tracks.mix_down()
    start = rec.script_lines[0].time_in_ms * RATE // 1000
    saved = np.array(mixed.get_array_of_samples(), dtype=np.float64)[start * mixed.channels::mixed.channels] / 32767
    assert mixed.frame_rate == 48000
    assert strength(saved, RATE, 12000) == pytest.approx(0.3, abs=0.02)


def test_cancelling_the_window_stops_the_recorder(wx_app):
    pytest.importorskip("wx")
    from dialogs.recording_dialogs import StudioRecordingDialog
    dlg = StudioRecordingDialog(None, [])
    stopped = []
    dlg.studio_recorder = Obj(stop_studio_session=lambda: stopped.append(True))
    dlg.recording = True
    dlg.Destroy()
    assert stopped == [True]


def test_the_window_loads_the_recording_to_play_it_and_says_when_all_are_done(wx_app):
    pytest.importorskip("wx")
    from dialogs.recording_dialogs import StudioRecordingDialog
    dlg = StudioRecordingDialog(None, [])
    loaded = []
    editor = Obj(load_audio_from_segment=lambda audio, name, studio: loaded.append((audio, name)), _playing=False)
    dlg.GetParent = lambda: editor
    dlg.studio_recorder = Obj(get_progressive_audio=lambda: "sound", audio_version=1,
                              get_progress=lambda: {"completed_lines": 1})
    try:
        for done, current in ((0, 1), (1, 2), (1, 3), (2, 3)):
            dlg._update_ui({"progress_percent": 50 * done, "current_line": current, "total_lines": 2,
                            "completed_lines": done}, "text", None)
            if (done, current) == (1, 3):
                assert dlg.progress_text.GetLabel().startswith("End of the script. 1 of 2 lines aren't")
                assert dlg.line_to_read.GetValue().startswith("End of the script, 1 line not recorded")
        assert loaded == []         # it would freeze the window after every line
        dlg.on_director_play(None)
        dlg.on_director_play(None)  # nothing new
        editor._playing, dlg.studio_recorder.audio_version = True, 2
        dlg.on_director_play(None)  # that pauses
        assert loaded == [("sound", "Studio Recording (1 lines)")]
        assert dlg.progress_text.GetLabel().startswith("All 2 lines recorded")
        assert "all lines recorded" in dlg.progress_text.GetName()
    finally:
        dlg.Destroy()
