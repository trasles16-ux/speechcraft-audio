"""Recording dialogs extracted from audio_editor.py.

Pattern: PR #4 of the audio_editor.py decomposition plan. These two
``wx.Dialog`` subclasses were the second extraction target because
they have zero coupling to ``SpeechCraftFrame`` -- they only take
initial data via constructor arguments (``script_lines``,
``input_device_id``) and use lazy imports of local helper modules
(``reading_line``, ``network_monitor``, ``studio_recorder``).

Why a separate file from ``effects_dialogs.py``?
-----------------------------------------------
The decomposition puts dialogs that share concerns together.
``effects_dialogs.py`` is for the effects / preset / batch family;
this file is for the recording family. As the plan progresses,
each concern family grows its own dialogs file rather than
ballooning ``effects_dialogs.py``.

The dialogs in this file
------------------------
``RecordingDialog`` -- simple input-level monitor with a gauge and a
start-recording button. No state coupling beyond ``monitor_stream``
which is owned by the dialog itself.

``StudioRecordingDialog`` -- the full director console for in-studio
recording with optional second monitor for the voice actor and
optional network monitor for remote recording. Uses lazy imports
of ``reading_line``, ``network_monitor``, and ``studio_recorder``
so a missing module degrades gracefully.

Both dialogs are pure UI: no callback back to ``SpeechCraftFrame``
beyond what the dialog returns through ``ShowModal()``.
"""

import wx

import prefs

# Accessibility helpers. Same conventions as effects_dialogs.py so
# every dialog in the project announces the same way to NVDA.
from dialogs._a11y import name_dialog, name_group, name_widget


# sounddevice and numpy are used by RecordingDialog.toggle_monitor (level
# monitoring) and would raise NameError if either is genuinely missing or
# if any future refactor moves the toggle_monitor body somewhere that
# loses a local `import sounddevice as sd`. Bind them at module load
# via the same safe_import pattern used in audio_editor.py — if either
# module is missing, they become a placeholder whose attribute accesses
# pop a friendly install-dialog instead of crashing.
#
# Without this, RecordingDialog.toggle_monitor raises
# "name 'sd' is not defined" / "name 'np' is not defined" the moment a
# user opens the Record dialog with a default input device selected,
# because the auto-start at init_ui() fires before any code path can
# import them. (Reported 2026-09-07.)
#
# Note: we cannot import audio_editor.DummyModule directly because
# audio_editor imports this module at its top level (circular). Inline
# a minimal version that pops the same kind of dialog.
import importlib as _importlib


class _MissingAudioModule:
    """Placeholder that pops a dialog and raises NameError on any attribute access."""

    def __init__(self, name: str, err: str):
        self._name = name
        self._err = err

    def __getattr__(self, attr: str):
        def _raise(*args, **kwargs):
            wx.MessageBox(
                f"The '{attr}' feature requires the '{self._name}' module, which is missing.\n\n"
                f"Error: {self._err}\n\n"
                "Please reinstall SpeechCraft or check your installation.",
                "Recording — Feature Unavailable",
                wx.ICON_ERROR,
            )
            raise NameError(f"name '{self._name}.{attr}' is not defined (module missing)")
        return _raise


def _safe_import(name: str):
    try:
        return _importlib.import_module(name)
    except Exception as e:
        print(f"recording_dialogs: {name} not available: {e}")
        return _MissingAudioModule(name, str(e))


sd = _safe_import("sounddevice")
np = _safe_import("numpy")


class RecordingDialog(wx.Dialog):
    """Dialog for recording with level monitoring"""
    
    def __init__(self, parent, input_device_id=None):
        super().__init__(parent, title="Recording Setup", size=(400, 300))
        # Accessible name: NVDA otherwise reads 'dialog'.
        name_dialog(self, "Recording Setup")
        # v1.3.6: keyboard accessibility — Escape dismisses the dialog.
        from dialogs._a11y import bind_escape_to_cancel
        bind_escape_to_cancel(self)

        self.input_device_id = input_device_id
        self.monitoring = False
        self.monitor_stream = None

        self.init_ui()

    def init_ui(self):
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Title
        title = wx.StaticText(self, label="Recording Level Monitor")
        title.SetName("Recording Level Monitor heading")
        title_font = title.GetFont()
        title_font.SetPointSize(12)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        vbox.Add(title, 0, wx.ALL | wx.ALIGN_CENTER, 10)

        # Level monitor
        level_box = wx.StaticBox(self, label="Input Level")
        name_group(level_box, "Input Level")
        level_sizer = wx.StaticBoxSizer(level_box, wx.VERTICAL)

        self.level_gauge = wx.Gauge(self, range=100, style=wx.GA_HORIZONTAL, size=(-1, 25))
        self.level_gauge.SetName("Input level gauge, 0 to 100 percent")
        level_sizer.Add(self.level_gauge, 0, wx.EXPAND | wx.ALL, 5)

        self.level_text = wx.StaticText(self, label="Level: -∞ dB")
        self.level_text.SetName("Input level readout in decibels, currently minus infinity")
        level_sizer.Add(self.level_text, 0, wx.ALL, 5)

        self.monitor_btn = wx.Button(self, label="Start Level Monitor")
        self.monitor_btn.SetName("Start Level Monitor, toggle input level metering")
        self.monitor_btn.Bind(wx.EVT_BUTTON, self.toggle_monitor)
        level_sizer.Add(self.monitor_btn, 0, wx.ALL, 5)

        vbox.Add(level_sizer, 1, wx.EXPAND | wx.ALL, 10)

        # Instructions
        instructions = wx.StaticText(self, label="Monitor your levels before recording.\nAim for -12dB to -6dB for optimal quality.")
        instructions.SetName(
            "Monitor your levels before recording. "
            "Aim for minus 12 to minus 6 decibels for optimal quality."
        )
        vbox.Add(instructions, 0, wx.ALL | wx.ALIGN_CENTER, 10)

        # Buttons
        btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
        ok_btn = wx.Button(self, wx.ID_OK, label="Start Recording")
        cancel_btn = wx.Button(self, wx.ID_CANCEL, label="Cancel")
        ok_btn.SetName("Start Recording, begin recording audio")
        cancel_btn.SetName("Cancel, close dialog without recording")
        btn_sizer.Add(ok_btn, 0, wx.ALL, 5)
        btn_sizer.Add(cancel_btn, 0, wx.ALL, 5)
        vbox.Add(btn_sizer, 0, wx.ALIGN_CENTER | wx.ALL, 10)

        self.SetSizer(vbox)

        # Auto-start monitoring if device available
        if self.input_device_id is not None:
            wx.CallAfter(self.toggle_monitor, None)
            
    def toggle_monitor(self, event):
        # Guard against an orphaned wx.CallAfter callback firing after the
        # dialog was destroyed (e.g. a test destroys the dialog before the
        # auto-start CallAfter queued in __init__ gets a chance to run).
        # Without this, the call would touch dead widgets / wx.MessageBox
        # and can trigger a Windows fatal exception (0x8001010d) via COM.
        # We track destruction ourselves because wxPython has no
        # window.IsDestroyed() method — see _destroyed flag set in Destroy().
        if getattr(self, "_destroyed", False):
            return
        if not self.monitoring:
            try:
                def audio_callback(indata, frames, time, status):
                    rms = np.sqrt(np.mean(indata**2))
                    db_level = 20 * np.log10(max(rms, 1e-10))
                    level_percent = max(0, min(100, (db_level + 60) / 60 * 100))
                    wx.CallAfter(self.update_level, level_percent, db_level)
                
                self.monitor_stream = sd.InputStream(
                    device=self.input_device_id,
                    channels=1,
                    samplerate=44100,
                    callback=audio_callback,
                    blocksize=1024
                )
                self.monitor_stream.start()
                
                self.monitoring = True
                self.monitor_btn.SetLabel("Stop Monitor")
                # v1.3.6: re-call SetName so NVDA re-announces the new state
                # when the user lands back on this button.
                self.monitor_btn.SetName("Stop live level monitor. Currently running.")

            except Exception as e:
                wx.MessageBox(f"Failed to start monitoring: {e}", "Error", wx.ICON_ERROR)
        else:
            if self.monitor_stream:
                self.monitor_stream.stop()
                self.monitor_stream.close()
                self.monitor_stream = None

            self.monitoring = False
            self.monitor_btn.SetLabel("Start Level Monitor")
            self.monitor_btn.SetName("Start live level monitor. Currently stopped.")
            self.level_gauge.SetValue(0)
            self.level_text.SetLabel("Level: -∞ dB")
            self.level_text.SetName("Input level readout in decibels, currently minus infinity")
            
    def update_level(self, level_percent, db_level):
        self.level_gauge.SetValue(int(level_percent))
        
        # Color coding
        if level_percent > 85:
            self.level_gauge.SetForegroundColour(wx.Colour(255, 0, 0))
        elif level_percent > 70:
            self.level_gauge.SetForegroundColour(wx.Colour(255, 255, 0))
        else:
            self.level_gauge.SetForegroundColour(wx.Colour(0, 255, 0))
            
        self.level_text.SetLabel(f"Level: {db_level:.1f} dB")
        # v1.3.6: re-call SetName so NVDA re-announces the live level when
        # the user navigates back to this label.
        self.level_text.SetName(
            f"Input level readout in decibels, currently {db_level:.1f}"
        )
        
    def Destroy(self):
        self._destroyed = True
        if self.monitor_stream:
            self.monitor_stream.stop()
            self.monitor_stream.close()
        super().Destroy()

class StudioRecordingDialog(wx.Dialog):
    """Main director dialog for studio recording with full controls"""
    
    def __init__(self, parent, script_lines, input_device_id=None, use_second_monitor=False, use_network_monitor=False, work=None):
        super().__init__(parent, title="Studio Recording - Director Control", size=(700, 600))
        # Accessible name: NVDA otherwise reads 'dialog'.
        name_dialog(self, "Studio Recording Director Control")
        # v1.3.6: keyboard accessibility — Escape dismisses the dialog.
        from dialogs._a11y import bind_escape_to_cancel
        bind_escape_to_cancel(self)

        self._destroyed = False

        self.script_lines = script_lines
        self.work = work  # earlier recordings of this script to carry on with, see studio_work.py
        self.input_device_id = input_device_id
        self.studio_recorder = None
        self.recording = False
        self.use_second_monitor = use_second_monitor
        self.use_network_monitor = use_network_monitor
        self.voice_actor_monitor = None
        self.network_server = None
        self._audio_loaded = None  # which version of the recording the editor has

        self.init_ui()
        
        # Create voice actor monitor if requested
        if self.use_second_monitor:
            self.create_voice_actor_monitor()
            
        # Start network server if requested
        if self.use_network_monitor:
            self.start_network_server()
            

    def Destroy(self):
        """Also closes the voice actor's monitor and its connection."""
        self._destroyed = True
        if self.studio_recorder and self.recording:
            # Cancelled while recording: let go of the microphone.
            self.recording = False
            self.studio_recorder.cancelled = True
            self.studio_recorder.stop_studio_session()
        if self.voice_actor_monitor:
            self.voice_actor_monitor.Destroy()
            self.voice_actor_monitor = None
        if self.network_server:
            self.network_server.stop_server()
            self.network_server = None
        return super().Destroy()

    def create_voice_actor_monitor(self):
        """Create a simplified monitor window for voice actor in studio"""
        self.voice_actor_monitor = wx.Frame(None, title="Voice Actor Monitor", size=(500, 400))
        # v1.3.6: accessible names on every interactive widget so NVDA
        # announces a meaningful description instead of "staticText" /
        # "frame" / "groupBox" / "gauge".
        self.voice_actor_monitor.SetName(
            "Voice Actor Monitor window. Read-only display for the voice "
            "actor in the studio, showing the current line to record, "
            "session progress, and director status."
        )

        panel = wx.Panel(self.voice_actor_monitor)
        panel.SetName("Voice Actor Monitor panel")
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Large, clear title
        title = wx.StaticText(panel, label="Voice Actor Monitor")
        title.SetName("Voice Actor Monitor, heading")
        title_font = title.GetFont()
        title_font.SetPointSize(18)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        vbox.Add(title, 0, wx.ALL | wx.ALIGN_CENTER, 15)

        # Current line display (large text for studio visibility)
        line_box = wx.StaticBox(panel, label="Current Line to Record")
        name_group(line_box, "Current line to record")
        line_sizer = wx.StaticBoxSizer(line_box, wx.VERTICAL)

        self.actor_current_line = wx.TextCtrl(panel, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 150))
        name_widget(
            self.actor_current_line,
            "Current line to record, read-only. Updated by the director.",
        )
        line_font = self.actor_current_line.GetFont()
        line_font.SetPointSize(14)
        line_font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.actor_current_line.SetFont(line_font)
        line_sizer.Add(self.actor_current_line, 1, wx.EXPAND | wx.ALL, 5)

        vbox.Add(line_sizer, 1, wx.EXPAND | wx.ALL, 10)

        # Progress display (simple and clear)
        progress_box = wx.StaticBox(panel, label="Session Progress")
        name_group(progress_box, "Session progress")
        progress_sizer = wx.StaticBoxSizer(progress_box, wx.VERTICAL)

        self.actor_progress_gauge = wx.Gauge(panel, range=100, size=(-1, 40))
        name_widget(self.actor_progress_gauge, "Session progress gauge")
        progress_sizer.Add(self.actor_progress_gauge, 0, wx.EXPAND | wx.ALL, 5)

        self.actor_progress_text = wx.StaticText(panel, label="Ready to start...")
        name_widget(self.actor_progress_text, "Session progress, ready to start")
        progress_text_font = self.actor_progress_text.GetFont()
        progress_text_font.SetPointSize(12)
        self.actor_progress_text.SetFont(progress_text_font)
        progress_sizer.Add(self.actor_progress_text, 0, wx.ALL | wx.ALIGN_CENTER, 5)

        vbox.Add(progress_sizer, 0, wx.EXPAND | wx.ALL, 10)

        # Status display
        self.actor_status = wx.StaticText(panel, label="Waiting for director...")
        name_widget(self.actor_status, "Director status, waiting for director")
        status_font = self.actor_status.GetFont()
        status_font.SetPointSize(14)
        status_font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.actor_status.SetFont(status_font)
        vbox.Add(self.actor_status, 0, wx.ALL | wx.ALIGN_CENTER, 15)

        panel.SetSizer(vbox)

        # Position on second display if available
        displays = wx.Display.GetCount()
        if displays > 1:
            display = wx.Display(1)
            geometry = display.GetGeometry()
            self.voice_actor_monitor.SetPosition((geometry.x + 100, geometry.y + 100))
        else:
            main_pos = self.GetPosition()
            self.voice_actor_monitor.SetPosition((main_pos.x + 50, main_pos.y + 50))

        self.voice_actor_monitor.Show()
        
    def start_network_server(self):
        """Start network server for remote voice actor monitor"""
        try:
            import network_monitor
            self.network_server = network_monitor.NetworkMonitorServer()
            server_ip = self.network_server.start_server()
            
            if server_ip:
                # Show connection info to director
                details = f"Address: {server_ip}\nPairing code: {self.network_server.pairing_code}"
                self.connection_details.SetValue(details)
                info_msg = (
                    f"The voice actor can connect now.\n\n{details}\n\n"
                    "Give them both. On their computer, they open "
                    "voice_actor_client.py (from SpeechCraft's GitHub page) with "
                    "Python, type the address and the code, and press Connect.\n\n"
                    "Both stay shown in the Studio Recording window. The code is "
                    "new each time."
                )
                wx.MessageBox(info_msg, "Network Monitor Ready", wx.ICON_INFORMATION)
            else:
                self.network_server = None
                self.connection_details.SetValue("Not available: the connection couldn't be started.")
                wx.MessageBox(
                    "The voice actor's connection couldn't be started. Another "
                    "program, or a second SpeechCraft, may be using it.",
                    "Error", wx.ICON_ERROR,
                )
                
        except ImportError:
            wx.MessageBox("Network monitor module not available.", "Error", wx.ICON_ERROR)
        
    def on_volume_change(self, event):
        """Handle volume changes from director"""
        volume = self.volume_slider.GetValue() / 100.0
        if hasattr(self.GetParent(), 'set_monitor_volume'):
            self.GetParent().set_monitor_volume(volume)
            
    def on_director_play(self, event):
        """Director play control"""
        self._load_into_editor()
        if hasattr(self.GetParent(), 'on_play_pause'):
            self.GetParent().on_play_pause(None)
            
    def _load_into_editor(self):
        """Give the editor the recording so far, when it has changed: every
        finished line in its place in the film. Only before playing, because
        it takes longer and longer as the recording grows."""
        editor, recorder = self.GetParent(), self.studio_recorder
        if not recorder or not hasattr(editor, 'load_audio_from_segment') or getattr(editor, '_playing', False):
            return
        version = recorder.audio_version
        if version == self._audio_loaded:
            return
        with wx.BusyCursor():
            audio = recorder.get_progressive_audio()
            if audio is not None:
                editor.load_audio_from_segment(
                    audio, name=f"Studio Recording ({recorder.get_progress()['completed_lines']} lines)",
                    studio=True)
        self._audio_loaded = version

    def on_director_stop(self, event):
        """Director stop control"""
        if hasattr(self.GetParent(), 'on_stop'):
            self.GetParent().on_stop(None)
            
    def show_line(self, line, redo=False, missing=0, note=""):
        """The line to read now, on the screen and the Braille display."""
        import reading_line
        if line:
            text = reading_line.line_text(line.line_number, line.description, redo, note)
        else:
            text = f"{note}. {reading_line.end_text(missing)}" if note else reading_line.end_text(missing)
        if not redo and self.line_to_read.GetValue() == f"Redo {text}":
            return  # Still the same attempt: don't send the reader back to the start
        reading_line.show(self.line_to_read, text, again=redo)
        
    def init_ui(self):
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Title
        title = wx.StaticText(self, label="Director Control - Studio Recording")
        title.SetName("Director Control, Studio Recording heading")
        title_font = title.GetFont()
        title_font.SetPointSize(14)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        vbox.Add(title, 0, wx.ALL | wx.ALIGN_CENTER, 10)

        # How the voice actor connects, kept here so it can be read again
        if self.use_network_monitor:
            connect_box = wx.BoxSizer(wx.HORIZONTAL)
            connect_label = wx.StaticText(self, label="Voice actor connection:")
            name_widget(connect_label, "Voice actor connection label")
            connect_box.Add(connect_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 5)
            self.connection_details = wx.TextCtrl(
                self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 50))
            self.connection_details.SetName("Voice actor connection: address and pairing code, read-only")
            connect_box.Add(self.connection_details, 1, wx.ALL, 5)
            vbox.Add(connect_box, 0, wx.EXPAND | wx.ALL, 5)

        # The line to read. It has the focus while recording, so a Braille
        # display shows it. Not wrapped: the display pans through it unbroken.
        line_label = wx.StaticText(self, label="Line to read:")
        name_widget(line_label, "Line to read label")
        vbox.Add(line_label, 0, wx.LEFT | wx.TOP, 10)
        self.line_to_read = wx.TextCtrl(
            self, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_DONTWRAP, size=(-1, 60))
        self.line_to_read.SetName("Line to read")
        line_font = self.line_to_read.GetFont()
        line_font.SetPointSize(14)
        self.line_to_read.SetFont(line_font)
        vbox.Add(self.line_to_read, 0, wx.EXPAND | wx.ALL, 10)

        # Where to start: the first line that isn't recorded yet, or any other
        start_box = wx.BoxSizer(wx.HORIZONTAL)
        start_label = wx.StaticText(self, label="Start at line:")
        name_widget(start_label, "Start at line label")
        start_box.Add(start_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 5)
        self.start_at = wx.Choice(self)
        self.start_at.SetName("Start at line")
        self.start_at.Bind(wx.EVT_CHOICE, self.on_start_at)
        start_box.Add(self.start_at, 1, wx.ALL, 5)
        vbox.Add(start_box, 0, wx.EXPAND | wx.ALL, 5)
        self.skip_recorded = wx.CheckBox(self, label="After each line, skip lines that are already recorded")
        self.skip_recorded.SetName("After each line, skip lines that are already recorded")
        self.skip_recorded.SetValue(True)
        vbox.Add(self.skip_recorded, 0, wx.LEFT | wx.BOTTOM, 10)
        self.speed_up = wx.CheckBox(self, label="Speed up lines that are slightly too long, by up to 10 percent")
        self.speed_up.SetName("Speed up lines that are slightly too long, by up to 10 percent")
        self.speed_up.SetValue(bool(prefs.load_prefs().get("studio_speed_up")))
        self.speed_up.Bind(wx.EVT_CHECKBOX, self.on_speed_up)
        vbox.Add(self.speed_up, 0, wx.LEFT | wx.BOTTOM, 10)
        self._list_lines()
        if self.script_lines:
            self.start_at.SetSelection(self.work.first_to_record() if self.work else 0)
            self.on_start_at(None)

        # Audio controls for director
        audio_box = wx.StaticBox(self, label="Audio Controls")
        name_group(audio_box, "Audio Controls")
        audio_sizer = wx.StaticBoxSizer(audio_box, wx.HORIZONTAL)

        # Volume control
        vol_box = wx.BoxSizer(wx.VERTICAL)
        vol_label = wx.StaticText(self, label="Monitor Volume:")
        name_widget(vol_label, "Monitor volume label")
        vol_box.Add(vol_label, 0, wx.ALL, 5)
        self.volume_slider = wx.Slider(self, value=80, minValue=0, maxValue=100, style=wx.SL_VERTICAL | wx.SL_LABELS)
        self.volume_slider.SetName("Monitor volume slider, 0 to 100 percent")
        self.volume_slider.Bind(wx.EVT_SLIDER, self.on_volume_change)
        vol_box.Add(self.volume_slider, 1, wx.EXPAND | wx.ALL, 5)
        audio_sizer.Add(vol_box, 0, wx.EXPAND | wx.ALL, 5)

        # Playback controls
        playback_box = wx.BoxSizer(wx.VERTICAL)
        self.play_btn = wx.Button(self, label="Play")
        self.play_btn.SetName("Play, start playback of the current take")
        self.stop_btn = wx.Button(self, label="Stop")
        self.stop_btn.SetName("Stop, halt playback")
        self.play_btn.Bind(wx.EVT_BUTTON, self.on_director_play)
        self.stop_btn.Bind(wx.EVT_BUTTON, self.on_director_stop)
        playback_box.Add(self.play_btn, 0, wx.EXPAND | wx.ALL, 5)
        playback_box.Add(self.stop_btn, 0, wx.EXPAND | wx.ALL, 5)
        audio_sizer.Add(playback_box, 0, wx.ALL, 5)

        vbox.Add(audio_sizer, 0, wx.EXPAND | wx.ALL, 10)

        # Redo trigger setting
        redo_box = wx.BoxSizer(wx.HORIZONTAL)
        redo_label = wx.StaticText(self, label="Redo words, commas between:")
        name_widget(redo_label, "Redo words label")
        redo_box.Add(redo_label, 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, 5)
        self.redo_word = wx.TextCtrl(self, value="oops, redo", size=(160, -1))
        self.redo_word.SetName("Redo words, with commas between them. Saying one of them records the line again")
        redo_box.Add(self.redo_word, 0, wx.ALL, 5)
        vbox.Add(redo_box, 0, wx.ALL, 5)

        # Progress display
        progress_box = wx.StaticBox(self, label="Recording Progress")
        name_group(progress_box, "Recording Progress")
        progress_sizer = wx.StaticBoxSizer(progress_box, wx.VERTICAL)

        self.progress_gauge = wx.Gauge(self, range=100)
        self.progress_gauge.SetName("Recording progress gauge, 0 to 100 percent")
        progress_sizer.Add(self.progress_gauge, 0, wx.EXPAND | wx.ALL, 5)

        self.progress_text = wx.StaticText(self, label="Ready to start...")
        self.progress_text.SetName("Recording progress text, currently ready to start")
        progress_sizer.Add(self.progress_text, 0, wx.ALL, 5)

        vbox.Add(progress_sizer, 0, wx.EXPAND | wx.ALL, 10)

        # Live transcription display
        trans_box = wx.StaticBox(self, label="Live Transcription")
        name_group(trans_box, "Live Transcription")
        trans_sizer = wx.StaticBoxSizer(trans_box, wx.VERTICAL)

        self.transcription_text = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 120))
        self.transcription_text.SetName("Live transcription of the recording as it happens")
        trans_sizer.Add(self.transcription_text, 1, wx.EXPAND | wx.ALL, 5)

        vbox.Add(trans_sizer, 1, wx.EXPAND | wx.ALL, 10)

        # Control buttons
        btn_box = wx.BoxSizer(wx.HORIZONTAL)

        self.start_btn = wx.Button(self, label="Start Recording")
        self.start_btn.SetName("Start Recording, begin the recording session")
        self.start_btn.Bind(wx.EVT_BUTTON, self.on_start_recording)
        btn_box.Add(self.start_btn, 0, wx.ALL, 5)

        self.redo_btn = wx.Button(self, label="Signal Redo (Ctrl+R)")
        self.redo_btn.SetName("Signal Redo (Ctrl+R), record the line again")
        self.redo_btn.Bind(wx.EVT_BUTTON, self.on_redo_line)
        self.redo_btn.Enable(False)
        btn_box.Add(self.redo_btn, 0, wx.ALL, 5)

        self.next_btn = wx.Button(self, label="Next Line (Ctrl+N)")
        self.next_btn.SetName("Next Line (Ctrl+N), keep this line as it is and go on")
        self.next_btn.Bind(wx.EVT_BUTTON, self.on_next_line)
        self.next_btn.Enable(False)
        btn_box.Add(self.next_btn, 0, wx.ALL, 5)

        # The keys work from the line to read, so the reader can stay there.
        self.Bind(wx.EVT_MENU, self.on_redo_line, id=self.redo_btn.GetId())
        self.Bind(wx.EVT_MENU, self.on_next_line, id=self.next_btn.GetId())
        self.SetAcceleratorTable(wx.AcceleratorTable([
            (wx.ACCEL_CTRL, ord("R"), self.redo_btn.GetId()),
            (wx.ACCEL_CTRL, ord("N"), self.next_btn.GetId()),
        ]))

        self.stop_btn = wx.Button(self, label="Stop & Finish")
        self.stop_btn.SetName("Stop & Finish, end the recording session")
        self.stop_btn.Bind(wx.EVT_BUTTON, self.on_stop_recording)
        self.stop_btn.Enable(False)
        btn_box.Add(self.stop_btn, 0, wx.ALL, 5)

        btn_box.AddStretchSpacer()

        cancel_btn = wx.Button(self, wx.ID_CANCEL, label="Cancel")
        cancel_btn.SetName("Cancel, close dialog without ending the session normally")
        btn_box.Add(cancel_btn, 0, wx.ALL, 5)
        
        vbox.Add(btn_box, 0, wx.EXPAND | wx.ALL, 10)
        
        self.SetSizer(vbox)
        
    def _list_lines(self):
        """Fill "Start at line", with what's recorded and what doesn't fit"""
        import line_fit
        done = self.work.finished() if self.work else set()
        items = []
        for i, line in enumerate(self.script_lines):
            state = ""
            if i in done:
                trouble = self.work.trouble(i, self.speed_up.GetValue())
                state = ", recorded" + (f", {line_fit.sentence(trouble)}" if trouble else "")
            items.append(f"{getattr(line, 'line_number', i + 1)}{state}: "
                         f"{' '.join(str(getattr(line, 'description', line)).split())[:80]}")
        chosen = self.start_at.GetSelection()
        self.start_at.Set(items)
        if chosen >= 0:
            self.start_at.SetSelection(chosen)

    def on_speed_up(self, event):
        """Remembered for next time"""
        prefs.save_prefs({**prefs.load_prefs(), "studio_speed_up": self.speed_up.GetValue()})
        self._list_lines()

    def on_start_at(self, event):
        """Show the line that recording will start with"""
        line = self.script_lines[self.start_at.GetSelection()]
        if hasattr(line, "description"):
            self.show_line(line)

    def on_start_recording(self, event):
        """Start the studio recording session"""
        try:
            import studio_recorder
            import studio_work
            
            if self.work is None:
                self.work = studio_work.StudioWork.new(self.script_lines)
            start_at = max(0, self.start_at.GetSelection())
            redo_word = self.redo_word.GetValue().strip().lower()
            self.studio_recorder = studio_recorder.StudioRecorder(
                script_lines=self.script_lines,
                redo_trigger=redo_word,
                progress_callback=self.on_progress_update,
                keep_in=self.work.folder,
                work=self.work,
                start_at=start_at,
                skip_recorded=self.skip_recorded.GetValue(),
                speed_up=self.speed_up.GetValue()
            )
            
            with wx.BusyCursor():   # the earlier lines are read in first
                started = self.studio_recorder.start_studio_session(self.input_device_id)
            if started:
                self.recording = True
                self._audio_loaded = None
                first = self.script_lines[start_at]
                self.show_line(first)
                self.line_to_read.SetFocus()
                self.start_btn.Enable(False)
                self.redo_btn.Enable(True)
                self.next_btn.Enable(True)
                self.stop_btn.Enable(True)
                self.redo_word.Enable(False)
                self.start_at.Enable(False)
                self.skip_recorded.Enable(False)
                self.speed_up.Enable(False)
                
                self.progress_text.SetLabel("Recording in progress...")
                # v1.3.6: re-call SetName so NVDA re-announces progress state
                self.progress_text.SetName("Recording progress text, recording in progress")

                # Update voice actor monitor
                if self.voice_actor_monitor:
                    self.actor_status.SetLabel("Recording in progress...")
                    self.actor_status.SetName("Director status, recording in progress")
                    
                # Update network clients
                if self.network_server:
                    self.network_server.broadcast_update({
                        'status': 'Recording in progress...',
                        'current_line': {'line_number': first.line_number, 'description': first.description,
                                         'time_in_ms': first.time_in_ms, 'time_out_ms': first.time_out_ms},
                        'progress': self.studio_recorder.get_progress()
                    })
            else:
                wx.MessageBox("Failed to start recording session.", "Error", wx.ICON_ERROR)
                
        except ImportError:
            wx.MessageBox("Studio recording module not available.", "Error", wx.ICON_ERROR)
        except Exception as e:
            wx.MessageBox(f"Error starting recording: {e}", "Error", wx.ICON_ERROR)
            
    def on_stop_recording(self, event):
        """Stop the recording session"""
        if self.studio_recorder and self.recording:
            # A few seconds: the last line is still cut down to itself.
            with wx.BusyCursor():
                self.final_audio = self.studio_recorder.stop_studio_session()
            self.session_report = self.studio_recorder.get_session_report()
            
            self.recording = False
            self.start_btn.Enable(True)
            self.redo_btn.Enable(False)
            self.next_btn.Enable(False)
            self.stop_btn.Enable(False)
            self.redo_word.Enable(True)
            self.start_at.Enable(True)
            self.skip_recorded.Enable(True)
            self.speed_up.Enable(True)
            
            self.progress_text.SetLabel("Recording completed!")
            # v1.3.6: re-call SetName so NVDA re-announces completion state
            self.progress_text.SetName("Recording progress text, recording completed")

            # Update voice actor monitor
            if self.voice_actor_monitor:
                self.actor_status.SetLabel("Session completed!")
                self.actor_status.SetName("Director status, session completed")
                
            # Update network clients
            if self.network_server:
                self.network_server.broadcast_update({
                    'status': 'Session completed!',
                    'current_line': None
                })
            
            # Close dialog with OK
            self.EndModal(wx.ID_OK)
            
    def on_redo_line(self, event):
        """Redo the line being read, or the one just finished"""
        if self.studio_recorder and self.recording:
            self.studio_recorder.trigger_redo()
            self.line_to_read.SetFocus()

    def on_next_line(self, event):
        """Keep the line as it is and go on, without waiting to be recognised"""
        if self.studio_recorder and self.recording:
            if not self.studio_recorder.accept_line():
                wx.Bell()  # Nothing has been said yet
            self.line_to_read.SetFocus()
            
    def on_progress_update(self, progress, transcription, current_line):
        """Update UI with recording progress"""
        wx.CallAfter(self._update_ui, progress, transcription, current_line)
        
    def _update_ui(self, progress, transcription, current_line):
        """Update UI elements (called on main thread)"""
        # Guard: this is invoked via wx.CallAfter from a worker thread. If
        # the dialog was destroyed before the callback fired (session
        # aborted, window closed early), touching dead widgets can trigger
        # a Windows fatal exception (0x8001010d) via COM.
        if getattr(self, "_destroyed", False):
            return
        # Update main dialog
        self.progress_gauge.SetValue(int(progress['progress_percent']))
        progress_label = (
            f"Line {progress['current_line']} of {progress['total_lines']} "
            f"({progress['completed_lines']} completed)"
        )
        all_done = progress['current_line'] > progress['total_lines']
        missing = progress['total_lines'] - progress['completed_lines']
        if all_done:
            progress_label = (f"End of the script. {missing} of {progress['total_lines']} lines aren't recorded yet."
                              if missing else f"All {progress['total_lines']} lines recorded.") + " Press Stop & Finish."
        self.progress_text.SetLabel(progress_label)
        # v1.3.6: re-call SetName so NVDA re-announces on every progress tick
        self.progress_text.SetName(
            f"Recording progress text, line {progress['current_line']} "
            f"of {progress['total_lines']}, {progress['completed_lines']} completed"
        )

        if all_done:
            self.progress_text.SetName(
                f"Recording progress text, end of the script, {missing} lines not recorded, press Stop and Finish"
                if missing else "Recording progress text, all lines recorded, press Stop and Finish")

        # Update transcription
        if transcription == "REDO":
            trans_text = "REDO TRIGGERED - Restarting current line..."
            self.transcription_text.SetValue(trans_text)
        else:
            current_text = self.transcription_text.GetValue()
            self.transcription_text.SetValue(current_text + "\n" + transcription)

        # Update current line
        self.show_line(current_line, redo=transcription == "REDO", missing=missing, note=progress.get('note', ''))
        
        # Update voice actor monitor if active
        if self.voice_actor_monitor and self.voice_actor_monitor.IsShown():
            self.actor_progress_gauge.SetValue(int(progress['progress_percent']))
            self.actor_progress_text.SetLabel(progress_label)
            # v1.3.6: re-call SetName on every progress tick so the actor's
            # screen reader (if any) hears "Line 3 of 12, 2 completed".
            self.actor_progress_text.SetName(
                f"Session progress, line {progress['current_line']} "
                f"of {progress['total_lines']}, {progress['completed_lines']} completed"
            )
            if all_done:
                self.actor_progress_text.SetName(f"Session progress. {progress_label}")

            if transcription == "REDO":
                self.actor_status.SetLabel("Redo in progress...")
                self.actor_status.SetName("Director status, redo in progress")
            else:
                self.actor_status.SetLabel("Recording...")
                self.actor_status.SetName("Director status, recording")
                
            # Update actor current line
            if current_line:
                import reading_line
                reading_line.show(self.actor_current_line, reading_line.line_text(
                    current_line.line_number, current_line.description, transcription == "REDO",
                    progress.get('note', '')))
                
            else:
                self.actor_current_line.SetValue(progress_label)
                    
        # Update network clients
        if self.network_server:
            network_data = {
                'progress': progress,
                'transcription': transcription if transcription != "REDO" else "REDO - Restarting line",
                'status': 'REDO in progress...' if transcription == "REDO" else 'Recording...'
            }
            
            if current_line:
                network_data['current_line'] = {
                    'line_number': current_line.line_number,
                    'description': current_line.description,
                    'time_in_ms': current_line.time_in_ms,
                    'time_out_ms': current_line.time_out_ms
                }
                
            self.network_server.broadcast_update(network_data)
        
    def get_final_audio(self):
        """Get the final recorded audio"""
        return getattr(self, 'final_audio', None)

    def get_session_report(self):
        """Get the session report"""
        return getattr(self, 'session_report', "No session data available.")
