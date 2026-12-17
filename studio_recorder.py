"""
Real-time Studio Recording System for SpeechCraft
Provides live transcription, automatic line placement, and redo functionality.

Scenario 1: One person — voice actor + director on same machine
Scenario 2: Two people — director's monitor (audio_editor.py) + voice actor's monitor (voice_actor_client.py)
           The dialog passes progress on through network_monitor.py, which asks
           for a pairing code. The recorder itself opens no connections.

Uses Faster Whisper (local, offline) for SA-accent-aware transcription.

How a line is recorded: everything the microphone hears goes into one take,
which belongs to the current line. At each pause the whole take is
transcribed and compared with the script. When it matches, the take is saved
and the next line starts with whatever was heard after it. Sound leaves the
take only when it's saved, when the line is redone, or when nothing was said
in it. Stopping saves an unfinished take too, and the report says so.

Once the next line is on show, the saved take is cut down to the line itself
(take_tidy.py). With ``keep_in`` the uncut take goes into that folder first.

With ``work`` (studio_work.py) every finished line is also written to disk, and
the lines from earlier sessions are there from the start: a script can be
recorded in parts, and a line can be recorded again later.
"""

import os
import threading
import time
import numpy as np
import sounddevice as sd
from pydub import AudioSegment

# Faster Whisper — downloaded once, cached locally
from faster_whisper import WhisperModel

import line_fit
from take_tidy import last_attempt, line_length, loudness, plain, tidy


RECORD_RATE = 48000  # what's saved: the usual rate for video and broadcast
SPEECH_RATE = 16000  # what Whisper listens to


def for_speech(samples, rate):
    """A 16 kHz copy for the speech recognition. What's above 16 kHz sound
    can carry is filtered out first, or it would come back as noise."""
    if rate == SPEECH_RATE or not len(samples):
        return samples
    if rate > SPEECH_RATE:
        n = np.arange(-48, 49)
        cut = 0.9 * SPEECH_RATE / rate
        low_pass = np.sinc(cut * n) * np.hamming(len(n))
        samples = np.convolve(samples, low_pass / low_pass.sum(), mode="full")[48:48 + len(samples)]
    wanted = np.arange(int(len(samples) * SPEECH_RATE / rate)) * (rate / SPEECH_RATE)
    return np.interp(wanted, np.arange(len(samples)), samples).astype(np.float32)


class StudioRecorder:
    """Real-time recording with live transcription and line placement.
    
    Args:
        script_lines: List of ScriptLine objects with .description, .time_in_ms, .time_out_ms, .line_number
        redo_trigger: Words that trigger a redo, with commas between them (default: "oops")
        progress_callback: Function called on transcription progress
        whisper_model: "tiny", "base", "small" (default: "small" — best for SA accents)
        device: "cpu" or "cuda" (auto-detected)
        keep_in: Folder for the uncut takes, made when needed (default: not kept)
        work: The StudioWork to carry on with, or a new one (default: nothing is written)
        start_at: Index of the line to start with
        skip_recorded: After a line, go to the next one that isn't recorded yet
        speed_up: Make lines that are a little too long for their gap fit (line_fit.py)
    """
    
    def __init__(
        self,
        script_lines=None,
        redo_trigger="oops",
        progress_callback=None,
        whisper_model="small",
        device=None,
        keep_in=None,
        work=None,
        start_at=0,
        skip_recorded=True,
        speed_up=False
    ):
        self.script_lines = script_lines or []
        self.redo_trigger = redo_trigger.lower()
        self.progress_callback = progress_callback
        
        # Recording state
        self.recording = False
        self.start_at = start_at
        self.skip_recorded = skip_recorded
        self.speed_up = speed_up
        self._note = ""     # the line just finished doesn't fit: shown before the next one
        self.current_line_index = start_at
        
        # Audio settings
        self.sample_rate = RECORD_RATE  # or the microphone's own, see _open_stream
        self.channels = 1
        
        # Recorded lines, at most one for each script line. Those from earlier
        # sessions come first, and the one just finished is last.
        self.work = work
        self.completed_segments = []
        self.audio_version = 0  # changes whenever the finished lines do
        self._work_changed = False
        self._work_problem = ""
        self._speed_problem = ""
        self._kept_old = []     # lines whose unfinished new take wasn't used
        
        # The current line's take. The lock covers these, the line index and
        # completed_segments: the microphone, the worker and the window all
        # use them.
        self._lock = threading.Lock()
        self._take = []         # float32 blocks, mono
        self._take_id = 0       # changes when the take is saved or redone
        self._checked_to = 0    # samples already transcribed
        self._matched = False   # what's been transcribed matches the script
        self._last_text = ""
        self._after_redo = False    # the take starts with a redo
        self._words = None      # (word, start, end) for what's been transcribed
        self._to_tidy = []      # (segment or None, line number, uncut samples, words)
        self.keep_in = keep_in
        self.cancelled = False  # don't spend time on takes nobody will use
        self._keep_problem = ""
        self._can_go_back = False  # a line was just finished, and may still be redone
        
        # Whisper model — loaded lazily on first use
        self._whisper_model = None
        self._whisper_model_size = whisper_model
        self._whisper_device = device  # None = auto
        
        # Threading
        self._stream = None
        self.transcription_thread = None
        
    @property
    def whisper_model(self):
        """Lazy-load Whisper model on first transcription."""
        if self._whisper_model is None:
            device = self._whisper_device or ("cuda" if self._has_cuda() else "cpu")
            print(f"Loading Faster Whisper '{self._whisper_model_size}' on {device}...")
            self._whisper_model = WhisperModel(
                self._whisper_model_size,
                device=device,
                compute_type="int8"  # Fast, good accuracy, low CPU
            )
            print("Whisper model loaded.")
        return self._whisper_model
    
    def _has_cuda(self):
        try:
            import torch
            return torch.cuda.is_available()
        except ImportError:
            return False
        
    def start_studio_session(self, input_device_id=None):
        """Start the studio recording session.

        Raises when the microphone can't be opened, so the director hears
        about it straight away."""
        if self.recording or not self.script_lines:
            return False
            
        self.current_line_index = self.start_at
        self.completed_segments = self.work.load() if self.work else []
        self._kept_old = []
        self._note = ""
        self._to_tidy = []
        self._can_go_back = False
        self._new_take([])
        
        try:
            self._open_stream(input_device_id, RECORD_RATE)
        except Exception as e:
            own_rate = int(sd.query_devices(input_device_id, 'input')['default_samplerate'])
            if own_rate == RECORD_RATE:
                raise
            print(f"The microphone doesn't do {RECORD_RATE} Hz ({e}); trying {own_rate} Hz")
            self._open_stream(input_device_id, own_rate)
        
        # Start transcription thread
        self.transcription_thread = threading.Thread(
            target=self._transcription_worker,
            daemon=True
        )
        self.transcription_thread.start()
        
        return True
    
    def stop_studio_session(self):
        """Stop the session and return the audio, with the unfinished take."""
        self.recording = False
        self._close_stream()
        if self.transcription_thread:
            # The model may still be loading: don't wait for that.
            waits = self.cancelled or self._whisper_model is None
            self.transcription_thread.join(timeout=2.0 if waits else 30.0)
        self._save_unfinished_take()
        while self._tidy_next():
            pass
        self._save_work()
        return None if self.cancelled else self.get_final_audio()
    
    def _open_stream(self, input_device_id, rate):
        self.sample_rate = rate
        self._stream = sd.InputStream(
            samplerate=rate,
            channels=self.channels,
            dtype=np.float32,
            device=input_device_id,
            blocksize=int(rate * 0.1),
            callback=self._audio_callback
        )
        self.recording = True
        try:
            self._stream.start()
        except Exception:
            self.recording = False
            self._close_stream()
            raise
    
    def _close_stream(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.close()
            except Exception as e:
                print(f"Closing the microphone: {e}")
    
    def trigger_redo(self):
        """Redo the line being read, or the one just finished when the next
        hasn't been started.
        
        Called when the director presses Signal Redo.
        """
        if self.recording:
            with self._lock:
                started = self._started_line(self._last_text) if self._last_text else self._has_speech()
                self._back_to_the_line(started)
                self._new_take([])
            print(f"Redo triggered for line {self.current_line_index + 1}")
            self._report("REDO")
    
    def accept_line(self):
        """Save the current line as it is and go to the next, without waiting
        for the speech recognition. False when nothing has been said."""
        with self._lock:
            line = self.get_current_line()
            if not self.recording or not line or not (self._last_text or self._has_speech()):
                return False
            self._save(np.concatenate(self._take), checked=True)
            self._new_take([])
            self._can_go_back = True
        self._report(f"(Line {line.line_number} saved)")
        return True
    
    def _has_speech(self):
        """Something was said in the current take. Lock held."""
        samples = np.concatenate(self._take) if self._take else np.zeros(0, dtype=np.float32)
        loud, size, top = loudness(samples, self.sample_rate)
        return bool(loud.sum() * size >= self.sample_rate * 0.3 and top >= 0.01)
    
    def _started_line(self, heard):
        """What was heard is the beginning of the current line, rather than
        somebody talking about the last one."""
        line = self.get_current_line()
        heard = plain(heard)
        if not line or not heard:
            return False
        script = plain(line.description)
        return self._calculate_similarity(heard, script[:len(heard) + 5]) > 0.5
    
    def _back_to_the_line(self, started):
        """Before a redo: return to the line just finished, unless the next
        one has been started. Only once for each finished line. Lock held."""
        if self._can_go_back and not started and self.completed_segments:
            finished = self.completed_segments.pop()
            self.current_line_index = finished['line_index']
            if finished['before']:      # the earlier recording counts until then
                self.completed_segments.insert(0, finished['before'])
            self.audio_version += 1
            self._work_changed = True
        self._can_go_back = False
        self._note = ""
    
    def get_current_line(self):
        """Get the current script line being recorded."""
        if self.current_line_index < len(self.script_lines):
            return self.script_lines[self.current_line_index]
        return None
    
    def get_progress(self):
        """Get recording progress."""
        total_lines = len(self.script_lines)
        completed = len(self.completed_segments)
        current = self.current_line_index
        
        return {
            'total_lines': total_lines,
            'completed_lines': completed,
            'audio_version': self.audio_version,
            'note': self._note,
            'current_line': current + 1,
            'progress_percent': (completed / total_lines * 100) if total_lines > 0 else 0
        }
    
    def _report(self, text):
        """Tell the window, with the line to read now."""
        if self.progress_callback:
            self.progress_callback(self.get_progress(), text, self.get_current_line())
    
    # ── The take ──────────────────────────────────────────────────────────────
    
    def _new_take(self, blocks, after_redo=False):
        """Start a take with these blocks. Call with the lock held."""
        self._take = blocks
        self._after_redo = after_redo
        self._take_id += 1
        self._checked_to = 0
        self._matched = False
        self._last_text = ""
        self._words = None
    
    def _audio_callback(self, indata, frames, time_info, status):
        """Callback for audio input. Adds to the current take."""
        if status:
            print(f"Microphone: {status}")
        if self.recording:
            with self._lock:
                self._take.append(indata[:, 0].copy())
    
    def _as_audio(self, samples):
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        return AudioSegment(pcm.tobytes(), frame_rate=self.sample_rate,
                            sample_width=2, channels=self.channels)
    
    def _save(self, samples, checked, words=None):
        """Keep a line's audio, without the quiet around it. The worker cuts
        it down to the line itself afterwards. Lock held."""
        whole = samples
        loud, size, _ = loudness(samples, self.sample_rate)
        where = np.flatnonzero(loud)
        if len(where):
            first = max(0, where[0] * size - int(self.sample_rate * 0.15))
            last = (where[-1] + 1) * size + int(self.sample_rate * 0.25)
            samples = samples[first:last]
        line = self.script_lines[self.current_line_index]
        # Said now, while going back to it is easy. The cut gives the real length.
        length = line_length(whole, self.sample_rate, line.description, words or self._words)
        self._note = line_fit.short(line.line_number, self._trouble(length, self.current_line_index))
        segment = {
            'line_index': self.current_line_index,
            'script_line': line,
            'audio': self._as_audio(samples),
            'checked': checked,
            'ready': False,     # not cut down to the line yet
            'left_out': 0.0,    # seconds
            'before': self._recorded(self.current_line_index),  # what it replaces
        }
        self.completed_segments = [seg for seg in self.completed_segments if seg is not segment['before']]
        self.completed_segments.append(segment)
        self._to_tidy.append((segment, line.line_number, whole, words))
        self.current_line_index = self._line_after(self.current_line_index)
    
    def _trouble(self, length, index):
        return line_fit.problem(length, self.script_lines, index, self.speed_up)
    
    def _fitted(self, segment):
        """The line as it goes into the film: speeded up when that's wanted
        and makes it fit. The recording itself stays as it is."""
        audio = segment['audio']
        factor = line_fit.speed(line_fit.seconds(audio), self.script_lines, segment['line_index']) \
            if self.speed_up else 1
        if factor == 1:
            return audio
        if segment.get('fast_from') is not audio:
            try:
                segment['fast'], segment['fast_from'] = line_fit.faster(audio, factor), audio
            except Exception as e:
                self._speed_problem = str(e) or type(e).__name__
                print(f"Speeding up line {segment['script_line'].line_number}: {e}")
                return audio
        return segment['fast']
    
    def _recorded(self, index):
        """The recording of this line, or None. Lock held."""
        return next((seg for seg in self.completed_segments if seg['line_index'] == index), None)
    
    def _line_after(self, index):
        """The line to read next. Past the end it goes back to what was left
        out, unless the reader goes through all lines. Lock held."""
        if not self.skip_recorded:
            return index + 1
        done = {seg['line_index'] for seg in self.completed_segments if seg['checked']}
        total = len(self.script_lines)
        return next((i for i in (*range(index + 1, total), *range(index)) if i not in done), total)
    
    def _save_unfinished_take(self):
        """On stop: keep what was said for a line that wasn't recognised yet."""
        with self._lock:
            line = self.get_current_line()
            if line and (self._last_text or self._has_speech()):
                old = self._recorded(self.current_line_index)
                if old and old['checked'] and not self._matched:
                    # Part of a line never replaces a good recording of it.
                    self._kept_old.append(line.line_number)
                    self._to_tidy.append((None, line.line_number, np.concatenate(self._take), None))
                else:
                    self._save(np.concatenate(self._take), checked=self._matched)
            self._new_take([])
    
    def _tidy_next(self):
        """Cut the oldest waiting take down to its line. False if none waits."""
        with self._lock:
            if not self._to_tidy:
                return False
            segment, number, samples, words = self._to_tidy.pop(0)
        self._keep_untouched(number, samples)
        if segment is None or (self.cancelled and not segment['checked']):
            return True
        audio = None
        try:
            if self._whisper_model is not None and not self.cancelled:
                audio = self._as_audio(tidy(samples, self.sample_rate, segment['script_line'].description,
                                            self._listen, words))
        except Exception as e:
            print(f"Line {number} keeps its pauses: {e}")
        with self._lock:
            if audio is not None:
                segment['left_out'] = (len(segment['audio']) - len(audio)) / 1000
                segment['audio'] = audio
            segment['ready'] = True
            wanted = any(segment is kept for kept in self.completed_segments)
            self.audio_version += 1
        if wanted and not self.cancelled:
            self._fitted(segment)       # now, rather than when Play is pressed
        if wanted and self.work:
            try:
                self.work.keep(segment)
            except Exception as e:
                self._work_problem = str(e)
                print(f"Saving line {number}: {e}")
            self._work_changed = True
            self._save_work()
        if wanted and self.recording:
            trouble = self._trouble(line_fit.seconds(segment['audio']), segment['line_index'])
            self._report(f"(Line {number} is ready to play)" +
                         (f" It's {line_fit.sentence(trouble)}." if trouble else ""))
        return True
    
    def _save_work(self):
        """Write down which lines are recorded, if that has changed."""
        if not self.work or not self._work_changed:
            return
        with self._lock:
            self._work_changed = False
            segments = list(self.completed_segments)
        try:
            self.work.save(segments)
        except Exception as e:
            self._work_problem = str(e)
            print(f"Saving the recording: {e}")
    
    def _keep_untouched(self, number, samples):
        """The take as it was recorded, in case a cut is wrong."""
        if not self.keep_in:
            return
        try:
            os.makedirs(self.keep_in, exist_ok=True)
            take = 1
            while os.path.exists(path := os.path.join(self.keep_in, f"Line {int(number):04} take {take}.wav")):
                take += 1
            self._as_audio(samples).export(path, format="wav").close()
        except Exception as e:
            self._keep_problem = str(e)
            print(f"Keeping the uncut take of line {number}: {e}")
    
    # ── Transcription worker ──────────────────────────────────────────────────
    
    def _transcription_worker(self):
        """Worker thread for Faster Whisper transcription."""
        told = False
        while self.recording:
            time.sleep(0.1)
            try:
                self._check_take()
                self._tidy_next()
                self._save_work()
            except Exception as e:
                # The sound is kept, and saved when the session stops.
                print(f"Transcription worker error: {e}")
                if self.recording and not told:
                    told = True
                    self._report("Speech recognition isn't working, so lines can't be ticked off. "
                                 f"The recording is still kept. ({e})")
                time.sleep(5 if self.recording else 0)
        self._close_stream()
    
    def _check_take(self):
        """Look at the current take, and save it if the line is done."""
        with self._lock:
            # No line when all are done: still listening, for a redo of the last.
            line = self.get_current_line()
            if not self._take or not (line or self._can_go_back):
                return
            samples = np.concatenate(self._take)
            take_id, checked_to = self._take_id, self._checked_to
            matched, last_text, words = self._matched, self._last_text, self._words
        
        new = len(samples) - checked_to
        if new < self.sample_rate * 0.5:
            return
        loud, size, _ = loudness(samples, self.sample_rate)
        if not loud[checked_to // size:].any():
            # Quiet since the last look: a line that matched is finished.
            if matched and new >= self.sample_rate:
                self._finish_line(take_id, samples, checked_to, f"(Line {line.line_number} saved)", words)
            elif not last_text and new >= self.sample_rate * 3:
                self._drop_quiet_start(take_id, len(samples))
            return
        paused = not loud[-int(0.5 * self.sample_rate / size):].any()
        if not paused and new < self.sample_rate * 3:
            return
        
        text, redo_at, before_redo, words = self._transcribe(samples)
        if redo_at is not None:
            with self._lock:
                if take_id != self._take_id:
                    return
                started = self._started_line(before_redo)
                if started:     # in case the word was misheard
                    self._to_tidy.append((None, line.line_number, samples[:redo_at], None))
                self._back_to_the_line(started)
                # The same redo heard again, or said twice: the line is back
                # already, and the reader may be in the middle of it.
                again = self._after_redo and not before_redo.strip()
                self._new_take([np.concatenate(self._take)[redo_at:]], after_redo=True)
            if not again:
                self._report("REDO")
            return
        if not text or not line:
            self._drop_quiet_start(take_id, len(samples))
            return
        
        matched, ends_right = self._compare(text, line.description)
        if matched and ((paused and ends_right) or text == last_text):
            self._finish_line(take_id, samples, len(samples), text, words)
            return
        with self._lock:
            if take_id != self._take_id:
                return  # Redone while it was being transcribed
            self._checked_to = len(samples)
            self._matched, self._last_text, self._words = matched, text, words
        self._report(text)
    
    def _drop_quiet_start(self, take_id, seen):
        """Nothing was said: keep the last second, in case a word starts there."""
        with self._lock:
            if take_id == self._take_id:
                keep_from = max(0, seen - self.sample_rate)
                self._new_take([np.concatenate(self._take)[keep_from:]], self._after_redo)
    
    def _finish_line(self, take_id, samples, end, text, words):
        """Save the take up to ``end``; what came after starts the next line."""
        with self._lock:
            if take_id != self._take_id:
                return
            rest = np.concatenate(self._take)[end:]
            self._save(samples[:end], checked=True, words=words)
            self._new_take([rest])
            self._can_go_back = True
        self._report(text)
    
    def _hear(self, samples, hint=None):
        """(what was said, [(word, start, end)]), the times in seconds."""
        segments, _ = self.whisper_model.transcribe(
            for_speech(samples, self.sample_rate),
            beam_size=5,
            language="en",
            word_timestamps=True,
            vad_filter=True,  # Voice activity detection — skips silence
            vad_parameters=dict(min_silence_duration_ms=300),
            initial_prompt=hint
        )
        segments = list(segments)
        return (" ".join(seg.text for seg in segments).strip(),
                [(word.word, word.start, word.end) for seg in segments for word in (seg.words or [])])
    
    def _listen(self, samples):
        return self._hear(samples)[1]
    
    def _redo_hint(self):
        """Whisper leaves words like "oops" out of its text, along with the
        attempt before them. An example of one in a sentence helps."""
        words = [word.strip() for word in self.redo_trigger.split(",") if word.strip()]
        if not words:
            return None
        return " ".join(f"{word.capitalize()}!" for word in words) + \
            f" He walks to the, {words[0]}, he walks to the door."
    
    def _transcribe(self, samples):
        """(what was said, where a spoken redo word ends or None, what was
        said before it, the words with their times)."""
        text, words = self._hear(samples, self._redo_hint())
        line = self.get_current_line()
        script = f" {plain(line.description)} " if line else ""
        heard = f" {plain(text)} "      # "re-do" is one word here ...
        apart = f" {plain(text.replace('-', ' '))} "    # ... and "T-L-A-oops" several
        if not any(f" {word} " in heard for word in map(plain, self.redo_trigger.split(",")) if word):
            heard = apart
        said = [word for word in map(plain, self.redo_trigger.split(","))
                if word and f" {word} " in heard and f" {word} " not in script]   # not one in the line itself
        if not said:
            return text, None, "", words
        last_words = {word.split()[-1] for word in said}
        ends = [end for word, _, end in words
                if last_words & {plain(word), plain(word.replace("-", " ")).split(" ")[-1]}]
        end = self._after_the_word(samples, ends[-1]) if ends else len(samples)
        return text, end, heard[:min(heard.index(f" {word} ") for word in said)], words
    
    def _after_the_word(self, samples, seconds):
        """Where a word is really over. Whisper's times are often early, and
        what's left of the word would be heard as the word again."""
        loud, size, _ = loudness(samples, self.sample_rate)
        at = int(seconds * self.sample_rate)
        for frame in range(at // size, min(len(loud), (at + self.sample_rate // 2) // size)):
            if not loud[frame:frame + 4].any():
                return min(len(samples), frame * size)
        return min(len(samples), at)
    
    def _compare(self, heard, script):
        """(it's this line and nearly all of it, its last word was said)."""
        heard, script = plain(heard).split(), plain(script)
        if not heard or not script:
            return False, False
        first, end = last_attempt(heard, script.split())    # not the failed ones before it
        heard = " ".join(heard[first:end])
        matched = self._calculate_similarity(heard, script) > 0.65 and len(heard) >= len(script) * 0.8
        ends_right = self._calculate_similarity(heard.split()[-1], script.split()[-1]) > 0.6
        return matched, ends_right
    
    def _calculate_similarity(self, text1, text2):
        """Calculate similarity between two texts."""
        from difflib import SequenceMatcher
        return SequenceMatcher(None, text1, text2).ratio()
    
    def get_progressive_audio(self):
        """Get audio assembled from all completed lines placed at their time positions.

        Called after each line completes so the director can hear the recording
        building up in real time — lines 1 through N placed in the correct
        timeline positions, with silence where lines N+1 onwards will go.
        """
        with self._lock:
            saved = list(self.completed_segments)
        if not saved:
            return None

        # A line that's longer than its gap is kept whole: the report names it.
        fitted = [(seg['script_line'], self._fitted(seg)) for seg in saved]
        total_duration_ms = max(max(line.time_out_ms, line.time_in_ms + len(audio)) for line, audio in fitted)
        # All in one go: pydub's overlay copies the whole film for every line.
        rate = self.sample_rate
        whole = np.zeros(int(total_duration_ms * rate / 1000) + rate // 100, dtype=np.int16)
        for script_line, audio in fitted:
            if audio.frame_rate != rate:        # recorded with another microphone
                audio = audio.set_frame_rate(rate)
            line = np.array(audio.get_array_of_samples(), dtype=np.int32)
            at = int(script_line.time_in_ms * rate / 1000)
            place = whole[at:at + len(line)]
            place[:] = np.clip(line[:len(place)] + place, -32768, 32767)

        return AudioSegment(whole.tobytes(), frame_rate=rate, sample_width=2, channels=1)

    def get_final_audio(self):
        """Get the final compiled audio with proper timing.

        Alias for get_progressive_audio() — the final audio is simply the
        progressive audio once all lines have been recorded.
        """
        return self.get_progressive_audio()
    
    def get_session_report(self):
        """Get a report of the recording session."""
        total_lines = len(self.script_lines)
        completed = sum(1 for seg in self.completed_segments if seg['checked'])
        unchecked = len(self.completed_segments) - completed
        
        report = f"Studio Recording Session Report\n"
        report += f"Model: Faster Whisper ({self._whisper_model_size})\n"
        report += f"Recorded at: {self.sample_rate / 1000:g} kHz\n"
        report += f"Total Lines: {total_lines}\n"
        report += f"Completed Lines: {completed}\n"
        new = sorted((seg for seg in self.completed_segments if not seg.get('earlier')),
                     key=lambda seg: seg['line_index'])
        if len(new) < len(self.completed_segments):
            report += f"Recorded in this session: {len(new)}\n"
        if unchecked:
            report += f"Kept but not recognised: {unchecked}\n"
        report += f"Success Rate: {(completed/total_lines*100):.1f}%\n"
        if self._keep_problem:
            report += f"Some uncut recordings couldn't be kept: {self._keep_problem}\n"
        elif self.keep_in and self.completed_segments:
            report += f"Uncut recordings: {self.keep_in}\n"
        if self._work_problem:
            report += ("Some lines couldn't be saved for carrying on later, so save your project now: "
                       f"{self._work_problem}\n")
        elif self.work and completed < total_lines:
            report += "Choose Studio Recording again to carry on with the other lines.\n"
        for number in self._kept_old:
            report += f"Line {number}: you stopped part-way, so its earlier recording was kept.\n"
        troubles = {seg['line_index']: self._trouble(line_fit.seconds(seg['audio']), seg['line_index'])
                    for seg in self.completed_segments}
        long = [str(self.script_lines[i].line_number) for i in sorted(troubles) if troubles[i]]
        if long:
            report += f"Too long for their gap: {len(long)} ({'line' if len(long) == 1 else 'lines'} {', '.join(long)})\n"
        fast = [seg for seg in self.completed_segments if self.speed_up and seg.get('fast_from') is seg['audio']]
        if fast:
            report += f"Speeded up a little to fit: {len(fast)}\n"
        if self._speed_problem:
            report += f"Some lines couldn't be speeded up: {self._speed_problem}\n"
        report += "\n"
        
        report += "Recorded Lines:\n"
        for segment in new:
            line = segment['script_line']
            report += f"  Line {line.line_number}: {line.description[:50]}...\n"
            if not segment['checked']:
                report += "    Stopped before this line was recognised. Its recording is kept: please listen to it.\n"
            if segment['left_out'] >= 1:
                report += f"    {segment['left_out']:.1f} seconds of hesitation, pauses or earlier attempts left out.\n"
            if troubles[segment['line_index']]:
                report += f"    {line_fit.sentence(troubles[segment['line_index']])}. The line was kept whole.\n"
            elif segment in fast:
                percent = (line_fit.speed(line_fit.seconds(segment['audio']), self.script_lines,
                                          segment['line_index']) - 1) * 100
                report += f"    Speeded up by {max(1, round(percent))} percent to fit.\n"
            
        return report


# ── Script line helper ──────────────────────────────────────────────────────

class ScriptLine:
    """Represents a single line in a recording script."""
    
    def __init__(self, line_number, description, time_in_ms=0, time_out_ms=5000):
        self.line_number = line_number
        self.description = description
        self.time_in_ms = time_in_ms
        self.time_out_ms = time_out_ms
    
    def __repr__(self):
        return f"ScriptLine({self.line_number}: {self.description[:30]})"