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
"""

import re
import threading
import time
import numpy as np
import sounddevice as sd
from pydub import AudioSegment

# Faster Whisper — downloaded once, cached locally
from faster_whisper import WhisperModel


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
    """
    
    def __init__(
        self,
        script_lines=None,
        redo_trigger="oops",
        progress_callback=None,
        whisper_model="small",
        device=None
    ):
        self.script_lines = script_lines or []
        self.redo_trigger = redo_trigger.lower()
        self.progress_callback = progress_callback
        
        # Recording state
        self.recording = False
        self.current_line_index = 0
        
        # Audio settings
        self.sample_rate = RECORD_RATE  # or the microphone's own, see _open_stream
        self.channels = 1
        
        # Recorded lines
        self.completed_segments = []
        
        # The current line's take. The lock covers these, the line index and
        # completed_segments: the microphone, the worker and the window all
        # use them.
        self._lock = threading.Lock()
        self._take = []         # float32 blocks, mono
        self._take_id = 0       # changes when the take is saved or redone
        self._checked_to = 0    # samples already transcribed
        self._matched = False   # what's been transcribed matches the script
        self._last_text = ""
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
            
        self.current_line_index = 0
        self.completed_segments = []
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
            self.transcription_thread.join(timeout=2.0)
        self._save_unfinished_take()
        return self.get_final_audio()
    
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
        loud, size, top = self._loudness(samples)
        return bool(loud.sum() * size >= self.sample_rate * 0.3 and top >= 0.01)
    
    def _started_line(self, heard):
        """What was heard is the beginning of the current line, rather than
        somebody talking about the last one."""
        line = self.get_current_line()
        heard = self._plain(heard)
        if not line or not heard:
            return False
        script = self._plain(line.description)
        return self._calculate_similarity(heard, script[:len(heard) + 5]) > 0.5
    
    def _back_to_the_line(self, started):
        """Before a redo: return to the line just finished, unless the next
        one has been started. Only once for each finished line. Lock held."""
        if self._can_go_back and not started and self.completed_segments:
            self.current_line_index = self.completed_segments.pop()['line_index']
        self._can_go_back = False
    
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
            'current_line': current + 1,
            'progress_percent': (completed / total_lines * 100) if total_lines > 0 else 0
        }
    
    def _report(self, text):
        """Tell the window, with the line to read now."""
        if self.progress_callback:
            self.progress_callback(self.get_progress(), text, self.get_current_line())
    
    # ── The take ──────────────────────────────────────────────────────────────
    
    def _new_take(self, blocks):
        """Start a take with these blocks. Call with the lock held."""
        self._take = blocks
        self._take_id += 1
        self._checked_to = 0
        self._matched = False
        self._last_text = ""
    
    def _audio_callback(self, indata, frames, time_info, status):
        """Callback for audio input. Adds to the current take."""
        if status:
            print(f"Microphone: {status}")
        if self.recording:
            with self._lock:
                self._take.append(indata[:, 0].copy())
    
    def _loudness(self, samples):
        """(which frames are loud, samples in a frame, the loud level)."""
        size = int(self.sample_rate * 0.03)
        count = len(samples) // size
        if not count:
            return np.zeros(0, dtype=bool), size, 0.0
        levels = np.sqrt(np.mean(samples[:count * size].reshape(count, size) ** 2, axis=1))
        top = float(np.percentile(levels, 95))
        # About 22 dB under the voice, and never as low as a silent microphone.
        return levels > max(0.003, top * 0.08), size, top
    
    def _save(self, samples, checked):
        """Keep a line's audio, without the quiet around it. Lock held."""
        loud, size, _ = self._loudness(samples)
        where = np.flatnonzero(loud)
        if len(where):
            first = max(0, where[0] * size - int(self.sample_rate * 0.15))
            last = (where[-1] + 1) * size + int(self.sample_rate * 0.25)
            samples = samples[first:last]
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
        self.completed_segments.append({
            'line_index': self.current_line_index,
            'script_line': self.script_lines[self.current_line_index],
            'audio': AudioSegment(pcm.tobytes(), frame_rate=self.sample_rate,
                                  sample_width=2, channels=self.channels),
            'checked': checked,
        })
        self.current_line_index += 1
    
    def _save_unfinished_take(self):
        """On stop: keep what was said for a line that wasn't recognised yet."""
        with self._lock:
            if self.get_current_line() and (self._last_text or self._has_speech()):
                self._save(np.concatenate(self._take), checked=self._matched)
            self._new_take([])
    
    # ── Transcription worker ──────────────────────────────────────────────────
    
    def _transcription_worker(self):
        """Worker thread for Faster Whisper transcription."""
        told = False
        while self.recording:
            time.sleep(0.1)
            try:
                self._check_take()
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
            matched, last_text = self._matched, self._last_text
        
        new = len(samples) - checked_to
        if new < self.sample_rate * 0.5:
            return
        loud, size, _ = self._loudness(samples)
        if not loud[checked_to // size:].any():
            # Quiet since the last look: a line that matched is finished.
            if matched and new >= self.sample_rate:
                self._finish_line(take_id, samples, checked_to, f"(Line {line.line_number} saved)")
            elif not last_text and new >= self.sample_rate * 3:
                self._drop_quiet_start(take_id, len(samples))
            return
        paused = not loud[-int(0.5 * self.sample_rate / size):].any()
        if not paused and new < self.sample_rate * 3:
            return
        
        text, redo_at, before_redo = self._transcribe(samples)
        if redo_at is not None:
            with self._lock:
                if take_id != self._take_id:
                    return
                self._back_to_the_line(self._started_line(before_redo))
                self._new_take([np.concatenate(self._take)[redo_at:]])
            self._report("REDO")
            return
        if not text or not line:
            self._drop_quiet_start(take_id, len(samples))
            return
        
        matched, ends_right = self._compare(text, line.description)
        if matched and ((paused and ends_right) or text == last_text):
            self._finish_line(take_id, samples, len(samples), text)
            return
        with self._lock:
            if take_id != self._take_id:
                return  # Redone while it was being transcribed
            self._checked_to = len(samples)
            self._matched, self._last_text = matched, text
        self._report(text)
    
    def _drop_quiet_start(self, take_id, seen):
        """Nothing was said: keep the last second, in case a word starts there."""
        with self._lock:
            if take_id == self._take_id:
                keep_from = max(0, seen - self.sample_rate)
                self._new_take([np.concatenate(self._take)[keep_from:]])
    
    def _finish_line(self, take_id, samples, end, text):
        """Save the take up to ``end``; what came after starts the next line."""
        with self._lock:
            if take_id != self._take_id:
                return
            rest = np.concatenate(self._take)[end:]
            self._save(samples[:end], checked=True)
            self._new_take([rest])
            self._can_go_back = True
        self._report(text)
    
    def _transcribe(self, samples):
        """(what was said, where a spoken redo word ends or None, what was
        said before it)."""
        segments, _ = self.whisper_model.transcribe(
            for_speech(samples, self.sample_rate),
            beam_size=5,
            language="en",
            word_timestamps=True,
            vad_filter=True,  # Voice activity detection — skips silence
            vad_parameters=dict(min_silence_duration_ms=300)
        )
        segments = list(segments)
        text = " ".join(seg.text for seg in segments).strip()
        line = self.get_current_line()
        script = f" {self._plain(line.description)} " if line else ""
        heard = f" {self._plain(text)} "
        said = [word for word in map(self._plain, self.redo_trigger.split(","))
                if word and f" {word} " in heard and f" {word} " not in script]   # not one in the line itself
        if not said:
            return text, None, ""
        last_words = {word.split()[-1] for word in said}
        ends = [word.end for seg in segments for word in (seg.words or [])
                if self._plain(word.word) in last_words]
        end = min(len(samples), int(ends[-1] * self.sample_rate)) if ends else len(samples)
        return text, end, heard[:min(heard.index(f" {word} ") for word in said)]
    
    @staticmethod
    def _plain(text):
        """Lower-case words only, so punctuation doesn't count."""
        return " ".join(re.findall(r"\w+", text.lower().replace("'", "").replace("\u2019", "").replace("-", "")))
    
    def _compare(self, heard, script):
        """(it's this line and nearly all of it, its last word was said)."""
        heard, script = self._plain(heard), self._plain(script)
        if not heard or not script:
            return False, False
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
        total_duration_ms = max(
            max(seg['script_line'].time_out_ms, seg['script_line'].time_in_ms + len(seg['audio']))
            for seg in saved
        )
        output_audio = AudioSegment.silent(duration=total_duration_ms, frame_rate=self.sample_rate)

        for segment in saved:
            output_audio = output_audio.overlay(segment['audio'], position=segment['script_line'].time_in_ms)

        return output_audio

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
        if unchecked:
            report += f"Kept but not recognised: {unchecked}\n"
        report += f"Success Rate: {(completed/total_lines*100):.1f}%\n\n"
        
        report += "Recorded Lines:\n"
        for i, segment in enumerate(self.completed_segments):
            line = segment['script_line']
            report += f"  Line {line.line_number}: {line.description[:50]}...\n"
            if not segment['checked']:
                report += "    Stopped before this line was recognised. Its recording is kept: please listen to it.\n"
            over = len(segment['audio']) - (line.time_out_ms - line.time_in_ms)
            if over > 0:
                report += f"    {over / 1000:.1f} seconds too long for its gap. Nothing was cut.\n"
            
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