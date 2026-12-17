#: SpeechCraft Studio version. Bumped in lockstep with the NSIS installer
#: version (installer/speechcraft_setup.nsi) and with the GitHub release tag.
__version__ = "1.3.9"

import wx
import os
import sys
import threading
import time
import webbrowser  # Used for Help menu
from pydub import AudioSegment  # pydub is small + cheap, used by setup_ffmpeg
import audio_tracks  # Needed by SpeechCraftFrame (small, fast)
import project_handler  # Used by SpeechCraftFrame (small, fast)
import config  # Built-in presets
import preset_manager  # Custom preset save/load
from dialogs.effects_dialogs import (AudioClipboard, EffectSettingsDialog, BreathSmoothingPresetDialog, CompressorPresetDialog, EQPresetDialog, RoomToneMatchDialog, BatchProcessDialog)
from dialogs.recording_dialogs import (RecordingDialog, StudioRecordingDialog)
from main_frame_tts import TTSMenuMixin

# These are imported lazily inside SpeechCraftFrame.__init__ so the
# splash can show construction progress instead of an invisible freeze.
# sounddevice (~3 MB), pyaudio (~6 MB), and batch_processor (which
# pulls in pedalboard and scipy via audio_effects) are deferred until
# the relevant UI section runs, so the first-paint splash can show
# progress while they're loading.
_LAZY_IMPORTS = {
    "sounddevice": "sound device input/output (AudioClipboard, live monitoring)",
    "pyaudio": "PyAudio (recording engine)",
    "batch_processor": "Batch processor (Effects → Batch Process…)",
}


def _ffmpeg_persistent_dir():
    """Return a writable directory that survives app restarts.

    Three cases:
    - Frozen EXE in Program Files: %LOCALAPPDATA%/SpeechCraft/ (the
      EXE directory is admin-only and PyInstaller's MEIPASS is wiped
      on every launch — both bad choices for storing ffmpeg.exe).
    - Source-tree run: the project directory (so devs see ffmpeg.exe
      next to audio_editor.py, where the spec will pick it up).
    - Tests / oddballs: a temp dir (last-resort; user loses ffmpeg
      on next launch, but we never silently fall through to MEIPASS
      which is invisible).
    """
    import sys

    if getattr(sys, "frozen", False):
        # Packaged EXE — write to LOCALAPPDATA so we have user-write
        # access and the file survives across launches.
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        target = os.path.join(base, "SpeechCraft")
    else:
        # Dev run — write next to audio_editor.py so the spec picks
        # it up on the next build.
        target = os.path.dirname(os.path.abspath(__file__))
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        # Last resort: temp dir. Won't survive a restart but at least
        # the session works.
        import tempfile
        target = tempfile.mkdtemp(prefix="speechcraft-")
    return target


def _ffmpeg_exe_path():
    """Where ffmpeg.exe should live (and where we look for it)."""
    return os.path.join(_ffmpeg_persistent_dir(), "ffmpeg.exe")

# Configure FFmpeg path - simplified startup check
def setup_ffmpeg():
    """Setup FFmpeg if available. Returns (ok, message)."""
    import shutil

    # Check the persistent location first (LOCALAPPDATA in packaged
    # EXE, project dir in dev). This is where check_ffmpeg_with_dialog
    # writes the downloaded binary to, so it survives across launches.
    local_ffmpeg = _ffmpeg_exe_path()
    if os.path.exists(local_ffmpeg):
        AudioSegment.converter = local_ffmpeg
        AudioSegment.ffmpeg = local_ffmpeg
        AudioSegment.ffprobe = local_ffmpeg
        print(f"Using FFmpeg from persistent location: {local_ffmpeg}")
        return True, f"Found FFmpeg at {local_ffmpeg}"

    # Then check the legacy "next to the running script" path. In a
    # packaged EXE this resolves to PyInstaller's MEIPASS, which is
    # read-only and wiped on every launch; it works for dev runs and
    # for any user who dropped ffmpeg.exe next to audio_editor.py.
    legacy_ffmpeg = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg.exe")
    if os.path.exists(legacy_ffmpeg):
        AudioSegment.converter = legacy_ffmpeg
        AudioSegment.ffmpeg = legacy_ffmpeg
        AudioSegment.ffprobe = legacy_ffmpeg
        print(f"Using local FFmpeg: {legacy_ffmpeg}")
        return True, f"Found FFmpeg in project folder"

    # Finally check system PATH
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        AudioSegment.converter = system_ffmpeg
        AudioSegment.ffmpeg = system_ffmpeg
        AudioSegment.ffprobe = shutil.which("ffprobe") or system_ffmpeg
        print(f"Using system FFmpeg: {system_ffmpeg}")
        return True, f"Found FFmpeg on system PATH"

    # FFmpeg not found - will be handled by dialog later
    print("FFmpeg not found - audio import will be limited")
    return False, "FFmpeg not found - some features will be limited"


# Setup FFmpeg on startup (silent)
setup_ffmpeg()

# --- LOGIC IMPORTS ---
class DummyModule:
    """A placeholder module that provides helpful errors when accessed"""
    def __init__(self, name, error_msg):
        self._name = name
        self._error_msg = error_msg
    def __getattr__(self, attr):
        # Return a function that raises the error when called
        def missing_feature(*args, **kwargs):
            import wx
            wx.MessageBox(
                f"The feature '{attr}' requires the '{self._name}' module, which is missing.\n\n"
                f"Error: {self._error_msg}\n\n"
                "Please check your installation.",
                "Feature Unavailable",
                wx.ICON_ERROR
            )
        return missing_feature

def safe_import(module_name):
    try:
        return __import__(module_name)
    except ImportError as e:
        print(f"Warning: Module {module_name} not available: {e}")
        return DummyModule(module_name, str(e))

def _audio_effects_available() -> bool:
    """True iff the audio_effects module actually loaded (pedalboard etc.).

    On Core builds ``audio_effects`` is a :class:`DummyModule` (the
    pedalboard / scipy stack isn't bundled), so pedalboard-dependent
    effects must stay disabled even when the user's feature flag is
    on — the flag is a preference, not a guarantee the engine exists.
    """
    return not isinstance(audio_effects, DummyModule)


def _show_core_effects_hint_once() -> None:
    """One-time explanation when advanced-effects items stay greyed out.

    v1.3.6+: the single EXE bundles pedalboard, so this should never
    fire. It remains as defensive code for the rare case where
    audio_effects becomes a :class:`DummyModule` (corrupted install,
    partially-extracted PyInstaller bundle, etc.).
    """
    from prefs import load_prefs, save_prefs
    prefs = load_prefs()
    if prefs.get("core_effects_hint_shown"):
        return
    prefs["core_effects_hint_shown"] = True
    save_prefs(prefs)
    wx.MessageBox(
        "Some effects (Room Remover, Compressor, De-esser, Equalizer, "
        "Auto-Ducker) are greyed out because the pedalboard engine "
        "couldn't load.\n\n"
        "Reinstall SpeechCraft Studio to restore the missing components. "
        "Your settings and projects are kept.",
        "Advanced effects unavailable",
        wx.OK | wx.ICON_INFORMATION,
    )


transcription = safe_import('transcription')
breath_smoothing = safe_import('breath_smoothing')
auto_ducker = safe_import('auto_ducker')
audio_effects = safe_import('audio_effects')
line_placer = safe_import('line_placer')


def _temp_wav(name: str) -> str:
    """Absolute path for a scratch WAV, under the user's temp dir.

    These used to be CWD-relative ("temp_playback.wav"), which meant
    a Start-Menu launch (CWD = the install dir, v1.3.2 and earlier)
    wrote ~1.6 GB of WAVs into C:\\Program Files — and would fail
    outright for a standard (non-admin) user. The temp dir is always
    writable and never needs elevation. Deterministic per name so
    every call site agrees on the same file.
    """
    import tempfile
    return os.path.join(tempfile.gettempdir(), f"speechcraft_{name}")
script_handler = safe_import('script_handler')
word_alignment = safe_import('word_alignment')
audio_recorder = safe_import('audio_recorder')

# sounddevice and pyaudio are also bound via safe_import so that
# on_audio_setup() and _play_test_tone() can reference `sd` and `pyaudio`
# unconditionally. The lazy re-import inside SpeechCraftFrame.__init__
# then promotes the module to the real one if it loaded successfully
# (it usually does — these are first-party deps in requirements.txt).
# This fixes a NameError surfaced as "Error enumerating devices" when
# the device dialog is opened before __init__ finishes its lazy import.
sd = safe_import('sounddevice')
pyaudio = safe_import('pyaudio')

# numpy is bound at module level for the same reason — _play_test_tone(),
# the level-monitor audio callback, and the ASIO playback callback all
# use `np` unconditionally but only some call sites had a local
# `import numpy as np`. The function-scope imports remain (they're cheap
# and let future refactors move functions around safely), but having a
# module-level `np` means any new code path that touches audio data
# can rely on it. If numpy is genuinely missing, np becomes a
# DummyModule whose attribute accesses pop a friendly install dialog.
np = safe_import('numpy')

class SpeechCraftFrame(TTSMenuMixin, wx.Frame):
    def __init__(self, progress=None):
        """Build the main window.

        Parameters
        ----------
        progress : callable | None
            Optional ``(step_name, status) -> None`` callback that gets
            called after each major setup chunk. Used by the Splash
            window to show construction progress. The callback is
            permitted to be None (e.g. tests, headless boots) — every
            call site guards against that.
        """
        if progress is None:
            def progress(_step, _status=""):  # noqa: F811
                return None

        print("STARTING INIT")
        super().__init__(parent=None, title='SpeechCraft Studio', size=(1000, 800))
        # Explicit accessible name so NVDA announces the window itself,
        # not just the title. The title is "SpeechCraft Studio" but the
        # name carries the role so a screen-reader user hears
        # "SpeechCraft Studio, main window" on focus rather than an
        # anonymous frame.
        self.SetName("SpeechCraft Studio main window. An accessible audio editor for recording, transcription, and audio description work.")

        # Check FFmpeg before continuing
        progress("Preparing workspace", "Checking audio engine")
        self.check_ffmpeg_with_dialog()

        # Lazy-load sounddevice here. On the bundle this module is
        # ~3 MB; deferring it until the frame is being constructed
        # lets the splash update before this slow import.
        progress("Preparing workspace", "Loading audio device module")
        # NOTE: do NOT do `import sounddevice as sd` here — that would
        # mark `sd` as a local variable throughout __init__, breaking any
        # earlier reference to the module-level `sd` (which is bound via
        # safe_import at module load — see issue #14). `sd` stays a free
        # variable; this import upgrades the DummyModule fallback to the
        # real module if it was missing at startup.
        import sounddevice  # noqa: F811

        # Safety / Late Init for UI components
        self.workspace = None
        self.log_area = None
        self.tracks_list = None

        progress("Preparing workspace", "Building the menu bar")
        self.init_ui()
        self.create_menus()

        # --- AUDIO ENGINE ---
        self.audio_loaded = False
        self._studio_audio = None  # what Studio Recording last put in the editor
        self.stream = None # For sounddevice
        self.current_samples_float = None
        self.current_samples_int16 = None
        self.sample_rate = 44100

        # Track Manager Integration
        self.track_manager = audio_tracks.TrackManager()
        self.active_track_index = -1

        self.playhead_ms = 0

        # Data State
        self.current_script = None
        self.current_transcript = ""
        self.word_alignment = None

        # Project State
        self.default_project_dir = project_handler.ProjectHandler.get_default_project_dir()
        print(f"DEBUG: Default Project Dir: {self.default_project_dir}")

        # Audio Engine State
        self.audio_engine = "sounddevice" # Options: "sounddevice", "pyaudio", "custom_asio"
        progress("Preparing workspace", "Initialising PyAudio for recording")
        import pyaudio  # noqa: F811  # PyAudio is heavyweight (~6 MB) but needed for recording
        self.pyaudio_instance = pyaudio.PyAudio()
        self._playing = False
        self.monitor_volume = 1.0  # Director volume control

        # Custom ASIO support
        self.asio_manager = None

        # Before/After comparison state
        self._original_samples_float = None   # Saved original audio for A/B compare
        self._original_samples_int16 = None
        self._playback_mode = "processed"      # "processed" or "original"
        self._has_original = False              # True once original has been saved
        try:
            import custom_asio
            self.asio_manager = custom_asio.get_asio_manager()
        except ImportError:
            pass

        # Safety Init
        self.workspace = None
        self.log_area = None
        self.tracks_list = None

        # Audio Engine
        progress("Preparing workspace", "Setting up audio recorder")
        import audio_recorder  # noqa: F811
        self.recorder = audio_recorder.AudioRecorder(progress_callback=self.update_record_time)
        self.is_recording = False

        # Undo History
        self.undo_stack = []
        self.redo_stack = []

        # Initialize UI (THIS WAS MISSING!)
        self.init_ui()
        self.create_menus()
        self.CreateStatusBar()  # Create status bar AFTER menus

        progress("Preparing workspace", "Almost there, finishing UI…")

        # Bind key events after controls are created
        if self.workspace:
            self.workspace.Bind(wx.EVT_KEY_UP, self.on_workspace_key_up)
        if self.log_area:
            self.log_area.Bind(wx.EVT_KEY_DOWN, self.on_key_down)

        wx.CallAfter(self.announce_welcome)

    def announce(self, text):
        """Update status bar for screen reader accessibility"""
        self.SetStatusText(text)

    def announce_welcome(self):
        if self.tracks_list:
            self.tracks_list.SetFocus()
        self.SetStatusText("SpeechCraft Studio loaded. Press F6 to navigate regions.")

    def on_global_key(self, event):
        keycode = event.GetKeyCode()
        
        # Debug: Log all key presses to verify this handler is working
        if keycode == wx.WXK_SPACE:
            print(f"DEBUG: on_global_key called! KeyCode={keycode}, Focus={self.FindFocus()}")
        
        # Space = Play/Pause (global override)
        if keycode == wx.WXK_SPACE:
            focus = self.FindFocus()
            
            # Only allow Space to type normally in the workspace (Region 2)
            # In all other regions (Tracks List, Log Area), Space = Play/Pause
            if focus == self.workspace and not event.ControlDown():
                event.Skip()  # Let space type in workspace
                return
            
            # Trigger playback
            print("DEBUG: Space key intercepted - triggering playback")
            self.on_play_pause(None)
            return
        
        # Let other keys pass through
        event.Skip()

    def init_ui(self):
        self.panel = wx.Panel(self)
        self.panel.SetName("SpeechCraft main panel")
        self.main_sizer = wx.BoxSizer(wx.VERTICAL)

        # REGION 1: Tracks (Timeline)
        self.tracks_label = wx.StaticText(self.panel, label="Region 1: Tracks (Timeline)")
        self.tracks_label.SetName("Tracks timeline region label")
        self.tracks_list = wx.ListBox(self.panel, style=wx.LB_SINGLE)
        self.tracks_list.SetName("Audio tracks list. Press arrow keys to move between tracks, Enter to select.")
        self.tracks_list.Bind(wx.EVT_KEY_DOWN, self.on_tracks_key_down)

        # REGION 2: Workspace (Transcript)
        self.workspace_label = wx.StaticText(self.panel, label="Region 2: Transcript Workspace")
        self.workspace_label.SetName("Transcript workspace region label")
        self.workspace = wx.TextCtrl(self.panel, style=wx.TE_MULTILINE | wx.TE_RICH2)
        self.workspace.SetName("Transcript workspace. Edit text here to drive word-aligned audio changes.")
        self.workspace.Bind(wx.EVT_TEXT, self.on_text_changed)
        self.workspace.Bind(wx.EVT_KEY_DOWN, self.on_workspace_key_down)

        # REGION 3: Log Area (For transcription output and status)
        self.log_label = wx.StaticText(self.panel, label="Region 3: Process Logs and Output")
        self.log_label.SetName("Process logs region label")
        self.log_area = wx.TextCtrl(self.panel, style=wx.TE_MULTILINE | wx.TE_READONLY)
        self.log_area.SetName("Process log output. Read-only transcription and status messages.")

        self.main_sizer.Add(self.tracks_label, 0, wx.ALL, 5)
        self.main_sizer.Add(self.tracks_list, 1, wx.EXPAND | wx.ALL, 5)
        self.main_sizer.Add(self.workspace_label, 0, wx.ALL, 5)
        self.main_sizer.Add(self.workspace, 3, wx.EXPAND | wx.ALL, 5)
        self.main_sizer.Add(self.log_label, 0, wx.ALL, 5)
        self.main_sizer.Add(self.log_area, 1, wx.EXPAND | wx.ALL, 5)

        
        self.panel.SetSizer(self.main_sizer)
        
        # Global key handler for Space (must be bound AFTER controls are created)
        self.Bind(wx.EVT_CHAR_HOOK, self.on_global_key)

    def create_menus(self):
        self.menubar = wx.MenuBar()
        # --- 1. FILE ---
        m_file = wx.Menu()
        self.add_item(m_file, "&Open Audio\tCtrl+O", self.on_open_audio)
        self.add_item(m_file, "&Record / Stop\tCtrl+R", self.on_toggle_record)
        self.add_item(m_file, "Open &Script\tCtrl+I", self.on_open_script)
        m_file.AppendSeparator()
        self.add_item(m_file, "&Load Project...\tCtrl+L", self.on_load_project)
        self.add_item(m_file, "&Save Project\tCtrl+S", self.on_save_project)
        m_file.AppendSeparator()
        self.add_item(m_file, "Save &Transcript\tCtrl+Shift+S", self.on_save_transcript)
        self.add_item(m_file, "&Export Audio...\tCtrl+E", self.on_export_audio)
        m_file.AppendSeparator()
        self.add_item(m_file, "&Export Presets...\tCtrl+Shift+E", self.on_export_presets)
        self.add_item(m_file, "&Import Presets...\tCtrl+Shift+I", self.on_import_presets)
        m_file.AppendSeparator()
        self.add_item(m_file, "&Batch Process...\tCtrl+Shift+B", self.on_batch_process)
        m_file.AppendSeparator()
        self.add_item(m_file, "&Exit\tAlt+F4", self.on_exit)
        self.menubar.Append(m_file, "&File")
        
        # --- 2. EDIT ---
        m_edit = wx.Menu()
        self.add_item(m_edit, "Cu&t (Audio+Text)\tCtrl+X", self.on_cut_destructive)
        self.add_item(m_edit, "&Copy\tCtrl+C", self.on_copy)
        self.add_item(m_edit, "&Paste\tCtrl+V", self.on_paste)
        m_edit.AppendSeparator()
        self.undo_menu_item = self.add_item(m_edit, "&Undo\tCtrl+Z", self.on_undo)
        self.redo_menu_item = self.add_item(m_edit, "&Redo\tCtrl+Y", self.on_redo)
        self.undo_menu_item.Enable(False)
        self.redo_menu_item.Enable(False)
        m_edit.AppendSeparator()
        self.add_item(m_edit, "&Jump to Time...\tCtrl+J", self.on_jump_to_time)
        m_edit.AppendSeparator()
        self.add_item(m_edit, "Nudge &Left\t,", self.on_nudge_left)
        self.add_item(m_edit, "Nudge &Right\t.", self.on_nudge_right)
        self.add_item(m_edit, "Nudge Left (&Fine)\tShift+,", self.on_nudge_left_fine)
        self.add_item(m_edit, "Nudge Right (F&ine)\tShift+.", self.on_nudge_right_fine)
        m_edit.AppendSeparator()
        self.edit_mode_item = m_edit.AppendCheckItem(wx.ID_ANY, "Destructive Edit Mode")
        self.Bind(wx.EVT_MENU, self.on_toggle_destructive_mode, self.edit_mode_item)
        self.menubar.Append(m_edit, "&Edit")

        # --- 2. TOOLS ---
        m_tools = wx.Menu()
        self.transcribe_item = self.add_item(m_tools, "&Transcribe\tCtrl+T", self.on_transcribe)
        self.line_placer_item = self.add_item(m_tools, "Auto &Line Placer\tCtrl+P", self.on_line_placer)
        m_tools.AppendSeparator()
        self.add_item(m_tools, "&Studio Recording\tCtrl+Shift+R", self.on_studio_recording)
        self.menubar.Append(m_tools, "&Tools")

        # --- 3. MULTI-TRACK ---
        m_track = wx.Menu()
        self.add_item(m_track, "&Add New Track", self.on_add_track_menu)
        self.add_item(m_track, "&Rename Track", None)
        m_track.AppendSeparator()
        self.add_item(m_track, "Toggle &Mute\tCtrl+M", self.on_toggle_mute)
        self.add_item(m_track, "Toggle &Solo\tCtrl+Shift+M", self.on_toggle_solo)
        self.menubar.Append(m_track, "&Multi-track")

        # --- 4b. AUDIO (channel conversion) ---
        m_audio = wx.Menu()
        mono_item = self.add_item(m_audio, "To &Mono\tCtrl+Alt+M", self.on_convert_mono)
        stereo_item = self.add_item(m_audio, "To &Stereo\tCtrl+Alt+S", self.on_convert_stereo)
        m_audio.AppendSeparator()
        self.add_item(m_audio, "&Room Tone Match...\tCtrl+Shift+R", self.on_room_tone_match)
        m_audio.AppendSeparator()
        self.channel_info_item = m_audio.Append(wx.ID_ANY, "Channel Info: —")
        self.channel_info_item.Enable(False)  # read-only status item
        self.menubar.Append(m_audio, "&Audio")

        # --- 4. EFFECTS ---
        m_effects = wx.Menu()
        self.add_item(m_effects, "&Breath Smoothing\tCtrl+B", self.on_effect_breath)
        self.ba_toggle_item = m_effects.AppendCheckItem(
            wx.ID_ANY,
            "&Before / After (B)",
            "Toggle between original and processed audio.")
        self.ba_toggle_item.Check(False)
        self.ba_toggle_item.Enable(False)  # Enable only after first effect is applied
        self.Bind(wx.EVT_MENU, self.on_before_after_toggle, self.ba_toggle_item)
        m_effects.AppendSeparator()
        self.add_item(m_effects, "Trim Beginning Silence\tCtrl+Shift+T", self.on_trim_silence)
        self.add_item(m_effects, "&Normalize\tF5", self.on_normalize)
        self.add_item(m_effects, "Denoise / Noise Gate\tF6", self.on_denoise)
        m_effects.AppendSeparator()
        # Pedalboard-dependent effects — gated on the pedalboard_effects flag
        self.effects_pedalboard_items = [
            self.add_item(m_effects, "Room Remover\tCtrl+Shift+H", self.on_effect_room),
            self.add_item(m_effects, "Compressor\tCtrl+Shift+P", self.on_effect_compressor),
            self.add_item(m_effects, "De-esser\tCtrl+Shift+S", self.on_effect_deesser),
            self.add_item(m_effects, "Equalizer\tCtrl+Shift+Q", self.on_effect_equalizer),
            self.add_item(m_effects, "Auto-&Ducker\tCtrl+D", self.on_auto_ducker),
        ]
        self.menubar.Append(m_effects, "&Effects")

        # --- 5. PLAYBACK ---
        m_play = wx.Menu()
        self.add_item(m_play, "&Play / Pause\tSpace", self.on_play_pause)
        self.add_item(m_play, "&Stop\tCtrl+Period", self.on_stop)
        self.add_item(m_play, "Rewind (5s)\tCtrl+Left", self.on_rewind)
        self.add_item(m_play, "Fast Forward (5s)\tCtrl+Right", self.on_forward)
        self.add_item(m_play, "Volume &Up\tCtrl+Up", self.on_vol_up)
        self.add_item(m_play, "Volume &Down\tCtrl+Down", self.on_vol_down)
        m_play.AppendSeparator()
        self.add_item(m_play, "Audio &Setup...", self.on_audio_setup)
        self.add_item(m_play, "&Reset Audio Engine", self.on_reset_audio)
        self.add_item(m_play, "&Check Signal Integrity (Open wav)", self.on_check_integrity)
        self.menubar.Append(m_play, "&Playback")

        # --- 5b. SPEECH (TTS) ---
        m_speech = wx.Menu()
        self.edge_tts_item = self.add_item(m_speech, "&Edge TTS (Microsoft) — Free", self.on_edge_tts)
        self.piper_tts_item = self.add_item(m_speech, "&Piper TTS — On-device neural", self.on_piper_tts)
        self.menubar.Append(m_speech, "&Speech")

        # --- 6. HELP ---
        m_help = wx.Menu()
        self.add_item(m_help, "&User Manual\tF1", self.on_help_manual)
        self.add_item(m_help, "&Quick Reference\tF2", self.on_help_quick)
        m_help.AppendSeparator()
        self.add_item(m_help, "&Report a Bug...", self.on_report_bug)
        m_help.AppendSeparator()
        self.add_item(m_help, "&Check for updates…", self.on_check_updates)
        m_help.AppendSeparator()
        self.add_item(m_help, "&Personalise SpeechCraft…", self.on_personalise_speechcraft)
        self.menubar.Append(m_help, "&Help")

        self.SetMenuBar(self.menubar)

        # Gate feature-dependent menu items on the user's choices.
        # A disabled feature's items are disabled (not hidden) so the
        # layout is stable and NVDA skips them cleanly. Re-enable via
        # Help → Personalise SpeechCraft, then relaunch.
        self._apply_feature_gates()

    def _apply_feature_gates(self):
        """Disable menu items whose feature flag is off.

        Uses the gate layer (feature_toggling) so the menu bar and the
        wizard always agree. Only touches items that exist on ``self``
        (create_menus may be called from contexts where some items
        haven't been built yet, so every access is guarded).
        """
        from feature_flags import load_feature_flags
        from feature_toggling import build_gates

        try:
            flags = load_feature_flags()
            gates = build_gates(flags)
        except Exception:
            # Flags module or file unavailable — leave everything enabled
            # (fail-open) rather than locking the user out of features.
            return

        def _set(item, enabled: bool) -> None:
            if item is not None:
                item.Enable(enabled)

        # Transcription (Tools menu)
        _set(getattr(self, "transcribe_item", None),
             gates["local_transcription"].enabled)
        # Line placing depends on transcription being available
        line_placing_ok = gates["line_placing"].enabled and (
            gates["local_transcription"].enabled or gates["cloud_transcription"].enabled
        )
        _set(getattr(self, "line_placer_item", None), line_placing_ok)

        # Pedalboard effects (Effects menu). The user's flag is a
        # preference; in v1.3.6+ the single EXE bundles pedalboard,
        # so audio_effects is the real module unless something is wrong
        # (corrupted install, etc.). These items must stay disabled
        # if audio_effects fell back to DummyModule.
        pedalboard_on = (
            gates["pedalboard_effects"].enabled
            and _audio_effects_available()
        )
        for item in getattr(self, "effects_pedalboard_items", []):
            _set(item, pedalboard_on)
        # One-time hint if the user wanted effects but they're unavailable.
        if gates["pedalboard_effects"].enabled and not pedalboard_on:
            _show_core_effects_hint_once()

        # TTS (Speech menu)
        _set(getattr(self, "edge_tts_item", None), gates["edge_tts"].enabled)
        _set(getattr(self, "piper_tts_item", None), gates["piper_tts"].enabled)

        # Destructive edit mode (Edit menu)
        _set(getattr(self, "edit_mode_item", None),
             gates["destructive_editing"].enabled)

    def on_help_manual(self, event):
        help_path = self._get_resource_path("help/index.html")
        webbrowser.open(f"file://{help_path}")
        
    def on_help_quick(self, event):
        help_path = self._get_resource_path("help/quick-reference.html")
        webbrowser.open(f"file://{help_path}")
    
    def _get_resource_path(self, relative_path):
        """Get absolute path to resource, works for dev and for PyInstaller"""
        try:
            # PyInstaller creates a temp folder and stores path in _MEIPASS
            base_path = sys._MEIPASS
        except Exception:
            base_path = os.path.abspath(".")
        return os.path.join(base_path, relative_path)

    def on_report_bug(self, event):
        """Open the in-app bug-report dialog.

        Imports lazily so the dialog module is not a hard dependency
        of audio_editor.py and so a missing/crashing dialog does not
        take the whole app down.
        """
        try:
            from bug_report_dialog import BugReportDialog
            from crash_submit import read_log_tail
        except ImportError as e:
            wx.MessageBox(
                f"The bug-report dialog could not be loaded:\n\n{e}\n\n"
                f"You can file the report directly at:\n"
                f"https://github.com/trasles16-ux/speechcraft-audio/issues/new",
                "Report a Bug",
                wx.OK | wx.ICON_WARNING,
            )
            return

        log_tail = read_log_tail()
        dlg = BugReportDialog(
            self,
            app_version=__version__,
            log_tail=log_tail,
        )
        dlg.show()

    def on_personalise_speechcraft(self, event):
        """Open the Personalise SpeechCraft setup wizard.

        Re-runnable from the Help menu. Lets the user toggle any
        feature on or off, persist changes to setup.json, and
        re-evaluate feature-dependent menus / code paths.

        What v1.3.0-wizard-shell does: opens the wizard, persists
        choices, marks wizard_completed=True on Finish.

        What v1.3.0-feature-manager will add: when the user enables
        something not installed, trigger a SHA-verified download
        (same plumbing as the auto-updater from v1.2.0).
        """
        try:
            from setup_wizard import run_setup_wizard
        except ImportError as e:
            wx.MessageBox(
                f"Could not load the Personalise SpeechCraft wizard:\n\n{e}",
                "Personalise SpeechCraft",
                wx.OK | wx.ICON_ERROR,
            )
            return

        completed, aborted = run_setup_wizard(parent=self)
        if completed:
            # Re-apply the gates so the menu reflects the new choices
            # immediately, without a full relaunch.
            self._apply_feature_gates()
            self.SetStatusText("Personalisation saved. Menu updated.")
        elif aborted:
            self.SetStatusText("Personalisation wizard closed. Partial changes were saved.")

    def add_item(self, menu, label, callback):
        item = menu.Append(wx.ID_ANY, label)
        if callback: self.Bind(wx.EVT_MENU, callback, item)
        return item

    def push_undo_state(self):
        """Save a snapshot of the current state for undo.

        Saves: all track audio segments, word alignment, and transcript text.
        Clears the redo stack (once you make a new change, redo is discarded).
        Respects config['max_undo_levels'] for stack size.
        """
        from copy import deepcopy
        state = {
            "tracks_audio": [deepcopy(t.audio_segment) for t in self.track_manager.tracks],
            "alignment": deepcopy(self.word_alignment),
            "transcript": self.workspace.GetValue()
        }
        self.undo_stack.append(state)

        # Respect configured limit (default 10)
        max_levels = config.MEMORY.get('max_undo_levels', 10)
        while len(self.undo_stack) > max_levels:
            self.undo_stack.pop(0)

        self.redo_stack.clear()
        self._update_undo_menu_state()

    def _update_undo_menu_state(self):
        """Enable/disable Undo and Redo menu items based on stack contents."""
        can_undo = bool(self.undo_stack)
        can_redo = bool(self.redo_stack)
        if hasattr(self, 'undo_menu_item'):
            self.undo_menu_item.Enable(can_undo)
        if hasattr(self, 'redo_menu_item'):
            self.redo_menu_item.Enable(can_redo)

    # --- REGION NAVIGATION ---
    def on_f6(self, event=None): # Added event arg for consistency
        focus = self.FindFocus()
        if focus == self.tracks_list:
            self.workspace.SetFocus()
            self.SetStatusText("Region: Transcript Workspace")
        elif focus == self.workspace:
            self.log_area.SetFocus()
            self.SetStatusText("Region: Process Logs")
        else:
            self.tracks_list.SetFocus()
            self.SetStatusText("Region: Tracks List")

    # --- TRACKS & NAVIGATION ---
    def on_add_track_menu(self, event):
        self.on_add_track(name="New Track")

    def on_add_track(self, event=None, name="New Track", audio=None):
        print(f"DEBUG: on_add_track called. Name: {name}, Has audio: {audio is not None}")
        # Use TrackManager
        t_type = audio_tracks.TrackType.VOICE # Default
        track = self.track_manager.add_track(name, audio_segment=audio, track_type=t_type)
        
        self._refresh_track_list()
        
        # Select new track
        count = len(self.track_manager.tracks)
        self.active_track_index = count - 1
        self.tracks_list.SetSelection(self.active_track_index)
        self.SetStatusText(f"Added track: {name}.")
        
        # Update mix
        self._remix_audio()

    def _refresh_track_list(self):
        self.tracks_list.Clear()
        for i, t in enumerate(self.track_manager.tracks):
            # Format: Track N: [M][S] Name
            prefix = ""
            if t.muted: prefix += "[M]"
            if t.solo: prefix += "[S]"
            label = f"Track {i+1}: {prefix} {t.name}"
            self.tracks_list.Append(label)
        
        if self.active_track_index >= 0 and self.active_track_index < self.tracks_list.GetCount():
            self.tracks_list.SetSelection(self.active_track_index)

    def on_toggle_mute(self, event):
        idx = self.tracks_list.GetSelection()
        if idx == wx.NOT_FOUND: return
        
        track = self.track_manager.tracks[idx]
        track.muted = not track.muted
        self._refresh_track_list()
        self._remix_audio()
        state = "Muted" if track.muted else "Unmuted"
        self.SetStatusText(f"Track {state}.")

    def on_toggle_solo(self, event):
        idx = self.tracks_list.GetSelection()
        if idx == wx.NOT_FOUND: return
        
        track = self.track_manager.tracks[idx]
        track.solo = not track.solo
        self._refresh_track_list()
        self._remix_audio()
        state = "Soloed" if track.solo else "Unsoloed"
        self.SetStatusText(f"Track {state}.")

    def _remix_audio(self):
        print("DEBUG: _remix_audio called")
        # Mix down and get numpy array for output
        mixed = self.track_manager.mix_down()
        print(f"DEBUG: mix_down returned: {mixed is not None}")
        if mixed:
             # Stop current playback
            try: sd.stop()
            except: pass
            
            # 1. Determine Native Hardware Rate
            try:
                device_id = getattr(self, 'output_device_id', sd.default.device[1])
                if device_id == -1: device_id = None
                info = sd.query_devices(device_id, 'output')
                target_rate = int(info['default_samplerate'])
            except:
                target_rate = 44100
                
            # 2. Resample if necessary (Using pydub)
            if mixed.frame_rate != target_rate:
                print(f"DEBUG: Resampling from {mixed.frame_rate} to {target_rate}")
                mixed = mixed.set_frame_rate(target_rate)
            
            # 3. Convert to Float32 for Pedalboard/SoundDevice
            samples = np.array(mixed.get_array_of_samples()).astype(np.float32)
            max_val = float(1 << (8 * mixed.sample_width - 1))
            samples = samples / max_val
            
            # 4. Ensure Stereo
            if mixed.channels == 1:
                samples = np.column_stack((samples, samples))
            elif mixed.channels > 1:
                samples = samples.reshape((-1, mixed.channels))
                if mixed.channels > 2:
                    samples = samples[:, :2] # Truncate to stereo
            
            self.current_samples_float = samples
            self.current_samples_int16 = (samples * 32767).astype(np.int16)
            self.sample_rate = target_rate
            
            # Validation
            peak = np.max(np.abs(samples))
            print(f"DEBUG: Audio Remixed. Rate: {self.sample_rate}, Peak: {peak:.3f}")
            
            if peak < 0.001:
                 print("WARNING: Audio signal is very weak or silent!")
            
            self.current_audio = mixed
            self.audio_loaded = True
            
            # Save temp for reference (user temp dir, not CWD — see _temp_wav)
            threading.Thread(target=lambda: mixed.export(_temp_wav("temp_playback.wav"), format="wav"), daemon=True).start()

    def on_tracks_key_down(self, event):
        keycode = event.GetKeyCode()
        ctrl = event.ControlDown()
        
        print(f"DEBUG: on_tracks_key_down called! KeyCode={keycode}")
        
        if keycode == wx.WXK_LEFT:
            if ctrl: self.on_rewind(None)
            else: self.scrub(-1000)
        elif keycode == wx.WXK_RIGHT:
            if ctrl: self.on_forward(None)
            else: self.scrub(1000)
        elif keycode == wx.WXK_SPACE:
            print("DEBUG: Space detected in tracks list - calling on_play_pause")
            self.on_play_pause(None)
        elif keycode == ord(',') or keycode == ord('<'):
            if event.ShiftDown(): self.on_nudge_left_fine(None)
            else: self.on_nudge_left(None)
        elif keycode == ord('.') or keycode == ord('>'):
            if event.ShiftDown(): self.on_nudge_right_fine(None)
            else: self.on_nudge_right(None)
        elif keycode == wx.WXK_F6:
            self.on_f6()
        elif keycode == ord('B') or keycode == ord('b'):
            self.on_before_after_toggle(None)
        elif keycode == wx.WXK_F5:
            self.on_normalize(None)
        elif keycode == wx.WXK_F6:
            self.on_denoise(None)
        elif keycode == wx.WXK_ESCAPE:
            # Close any open effect dialog
            if hasattr(self, 'dlg') and self.dlg:
                self.dlg.EndModal(wx.ID_CANCEL)
            self.announce("Cancelled.")
        else:
            event.Skip() # Allow default listbox navigation (Up/Down)

    def on_key_down(self, event):
        keycode = event.GetKeyCode()
        ctrl = event.ControlDown()
        
        if keycode == wx.WXK_F6:
            self.on_f6()
        elif keycode == wx.WXK_ESCAPE:
            if hasattr(self, 'dlg') and self.dlg:
                self.dlg.EndModal(wx.ID_CANCEL)
                self.announce("Cancelled.")
        elif keycode == wx.WXK_UP and ctrl:
            self.on_vol_up(None)
        elif keycode == wx.WXK_DOWN and ctrl:
            self.on_vol_down(None)
        elif keycode == wx.WXK_LEFT and ctrl: # Scrub
             self.on_rewind(None)
        elif keycode == wx.WXK_RIGHT and ctrl: # Scrub
             self.on_forward(None)
        elif keycode == wx.WXK_SPACE and ctrl: # Play
             self.on_play_pause(None)
        else:
            event.Skip()

    def on_workspace_key_down(self, event):
        """Handle key presses in workspace for navigation and destructive editing"""
        keycode = event.GetKeyCode()
        ctrl = event.ControlDown()
        shift = event.ShiftDown()
        
        # Word-by-word navigation
        if ctrl and keycode == wx.WXK_LEFT:
            # Move to previous word
            pos = self.workspace.GetInsertionPoint()
            text = self.workspace.GetValue()
            new_pos = self._find_word_boundary(text, pos, -1)
            if shift:
                # Extend selection
                start, end = self.workspace.GetSelection()
                if start == end:  # No current selection
                    self.workspace.SetSelection(pos, new_pos)
                else:
                    self.workspace.SetSelection(start, new_pos)
            else:
                self.workspace.SetInsertionPoint(new_pos)
            return
            
        elif ctrl and keycode == wx.WXK_RIGHT:
            # Move to next word
            pos = self.workspace.GetInsertionPoint()
            text = self.workspace.GetValue()
            new_pos = self._find_word_boundary(text, pos, 1)
            if shift:
                # Extend selection
                start, end = self.workspace.GetSelection()
                if start == end:  # No current selection
                    self.workspace.SetSelection(pos, new_pos)
                else:
                    self.workspace.SetSelection(start, new_pos)
            else:
                self.workspace.SetInsertionPoint(new_pos)
            return
            
        # Handle destructive editing triggers
        if self.edit_mode_item.IsChecked():
            if keycode in [wx.WXK_DELETE, wx.WXK_BACK]:
                wx.CallAfter(self.sync_text_to_audio)
                
        # Other workspace shortcuts
        if keycode == wx.WXK_F6:
            self.on_f6()
            return
        elif keycode == wx.WXK_ESCAPE:
            if hasattr(self, 'dlg') and self.dlg:
                self.dlg.EndModal(wx.ID_CANCEL)
                self.announce("Cancelled.")
            
        event.Skip()
        
    def _find_word_boundary(self, text, pos, direction):
        """Find word boundary for Ctrl+Arrow navigation"""
        if direction == -1:  # Moving left
            # Skip current whitespace
            while pos > 0 and text[pos-1].isspace():
                pos -= 1
            # Skip current word
            while pos > 0 and not text[pos-1].isspace():
                pos -= 1
        else:  # Moving right
            # Skip current word
            while pos < len(text) and not text[pos].isspace():
                pos += 1
            # Skip whitespace
            while pos < len(text) and text[pos].isspace():
                pos += 1
        return max(0, min(pos, len(text)))

    def on_workspace_key_up(self, event):
        """Handle key releases in workspace for destructive editing"""
        if self.edit_mode_item.IsChecked():
            keycode = event.GetKeyCode()
            if keycode in [wx.WXK_DELETE, wx.WXK_BACK]:
                wx.CallAfter(self.sync_text_to_audio)
        event.Skip()

    def check_ffmpeg_with_dialog(self):
        """Check FFmpeg with user dialog if download needed"""
        import shutil

        # setup_ffmpeg() already wired AudioSegment.converter if the
        # binary is present. We just need to decide whether to prompt
        # the user to download.
        if shutil.which("ffmpeg") or os.path.exists(_ffmpeg_exe_path()):
            return  # Already available

        # Same legacy path as setup_ffmpeg checks (next to audio_editor.py
        # in dev, MEIPASS in packaged EXE).
        legacy = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ffmpeg.exe")
        if os.path.exists(legacy):
            return

        # Ask user if they want to download FFmpeg
        dlg = wx.MessageDialog(
            self,
            "FFmpeg is required for MP3 support but was not found.\n\n"
            "Would you like to download it automatically?\n"
            "(This is a one-time download of about 100MB)",
            "FFmpeg Required",
            wx.YES_NO | wx.ICON_QUESTION
        )
        
        if dlg.ShowModal() == wx.ID_YES:
            # Show progress dialog
            progress_dlg = wx.ProgressDialog(
                "Downloading FFmpeg",
                "Downloading FFmpeg for MP3 support...",
                maximum=100,
                parent=self,
                style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE
            )
            progress_dlg.Pulse()
            
            # Download in thread
            import threading
            def download_worker():
                success = self.download_ffmpeg()
                wx.CallAfter(self.on_ffmpeg_download_complete, progress_dlg, success)
                
            threading.Thread(target=download_worker, daemon=True).start()
        else:
            wx.MessageBox(
                "FFmpeg was not installed. MP3 files will not be supported.\n"
                "You can still use WAV files for all features.",
                "FFmpeg Skipped",
                wx.ICON_INFORMATION
            )
        
        dlg.Destroy()
        
    def download_ffmpeg(self):
        """Download FFmpeg (called from thread).

        Writes to the persistent FFmpeg location (LOCALAPPDATA in a
        packaged EXE, project dir in dev) instead of next to this
        script's __file__ — which in a PyInstaller EXE points to a
        read-only temp dir that's wiped on every launch. That was
        the silent-failure mode reported in issue #12.
        """
        try:
            import urllib.request
            import zipfile
            import tempfile
            import shutil

            ffmpeg_url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip"

            # Show some progress in the ProgressDialog while we work
            with tempfile.TemporaryDirectory() as temp_dir:
                zip_path = os.path.join(temp_dir, "ffmpeg.zip")
                urllib.request.urlretrieve(ffmpeg_url, zip_path)

                with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                    zip_ref.extractall(temp_dir)

                # Find ffmpeg.exe in extracted files
                src_ffmpeg = None
                for root, dirs, files in os.walk(temp_dir):
                    if "ffmpeg.exe" in files:
                        src_ffmpeg = os.path.join(root, "ffmpeg.exe")
                        break

                if not src_ffmpeg:
                    print(f"FFmpeg download failed: no ffmpeg.exe in extracted zip")
                    return False

                # Copy to the persistent location so it survives
                # across launches.
                dst_ffmpeg = _ffmpeg_exe_path()
                shutil.copy2(src_ffmpeg, dst_ffmpeg)

                # Verify the copy landed where we expected
                if not os.path.exists(dst_ffmpeg):
                    print(f"FFmpeg download failed: copy to {dst_ffmpeg} failed")
                    return False

                # Configure pydub
                AudioSegment.converter = dst_ffmpeg
                AudioSegment.ffmpeg = dst_ffmpeg
                AudioSegment.ffprobe = dst_ffmpeg
                print(f"FFmpeg installed at {dst_ffmpeg}")
                return True
        except Exception as e:
            print(f"FFmpeg download failed: {e}")
            return False
            
    def on_ffmpeg_download_complete(self, progress_dlg, success):
        """Handle FFmpeg download completion"""
        progress_dlg.Destroy()

        # Verify the file actually exists at the persistent location.
        # Worker returns True based on shutil.copy2 not raising, but
        # we want a belt-and-braces check before showing the success
        # message.
        ffmpeg_path = _ffmpeg_exe_path()
        actually_installed = success and os.path.exists(ffmpeg_path)

        if actually_installed:
            wx.MessageBox(
                f"FFmpeg downloaded successfully!\n\n"
                f"Installed to: {ffmpeg_path}\n\n"
                f"MP3 files are now supported.",
                "Download Complete",
                wx.ICON_INFORMATION
            )
        else:
            wx.MessageBox(
                "FFmpeg download failed.\n\n"
                "MP3 files will not be supported, but WAV files will work.\n\n"
                "If this keeps happening, you can download FFmpeg manually from\n"
                "https://www.gyan.dev/ffmpeg/builds/ and place ffmpeg.exe in\n"
                f"{ffmpeg_path}",
                "Download Failed",
                wx.ICON_WARNING
            )

    def on_studio_recording(self, event):
        """Start studio recording session with live transcription"""
        if not self.current_script:
            wx.MessageBox(
                "Studio Recording requires a script file.\n\n"
                "Please load a script first using File > Open Script.",
                "Script Required", wx.ICON_WARNING
            )
            return

        tracks = self.track_manager.tracks
        if any(t.audio_segment and t.audio_segment is not self._studio_audio for t in tracks):
            if wx.MessageBox(
                "Studio Recording replaces the tracks that are in the editor now.\n\n"
                "If you want to keep them, choose No and save your project first. Go on?",
                "Replace the Tracks?", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING
            ) != wx.YES:
                return

        work = self._work_to_carry_on()
        if work is False:
            return
            
        # Ask about second monitor
        monitor_choice = wx.MessageBox(
            "Choose monitor setup:\n\n"
            "YES = Physical second monitor\n"
            "NO = Network monitor (voice actor's computer)\n"
            "CANCEL = Director monitor only",
            "Monitor Setup", wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION
        )
        
        use_second_monitor = monitor_choice == wx.YES
        use_network_monitor = monitor_choice == wx.NO
            
        # Show studio recording dialog
        dlg = StudioRecordingDialog(self, self.current_script, 
                                   input_device_id=getattr(self, 'input_device_id', None),
                                   use_second_monitor=use_second_monitor,
                                   use_network_monitor=use_network_monitor,
                                   work=work)
        
        if dlg.ShowModal() == wx.ID_OK:
            # Get the recorded audio
            final_audio = dlg.get_final_audio()
            if final_audio:
                # The report comes first: it says where the lines are kept
                report = dlg.get_session_report()
                self.log_area.AppendText("\n--- Studio Recording Report ---\n" + report + "\n")

                # Replace the progressive audio with the final assembled audio
                try:
                    with wx.BusyCursor():
                        self.load_audio_from_segment(final_audio, name="Studio Recording", studio=True)
                    self.SetStatusText("Studio recording completed successfully.")
                except Exception as e:      # a whole film takes a lot of memory
                    wx.MessageBox(
                        f"The recording couldn't be opened in the editor: {str(e) or type(e).__name__}\n\n"
                        f"Your finished lines are safe in this folder:\n{dlg.work.folder}",
                        "Not Opened in the Editor", wx.ICON_ERROR)
            else:
                self.SetStatusText("Nothing was recorded.")
        elif dlg.recording:
            self.SetStatusText("Studio Recording closed. Finished lines are kept: "
                               "choose Studio Recording again to carry on.")
                
        dlg.Destroy()

    def _work_to_carry_on(self):
        """The earlier recording of this script, None to begin a new one, or
        False when the user changed their mind."""
        import studio_work
        work = studio_work.StudioWork.find(self.current_script)
        if work is None:
            return None
        total, done = len(self.current_script), len(work.finished())
        day = time.strftime("%d %B %Y", time.localtime(work.when)).lstrip("0")
        message = (f"You have recorded {'all' if done == total else f'{done} of the'} {total} lines "
                   f"in this script, last on {day}.")
        if work.lost:
            message += (f" Another {work.lost} recorded {'line is' if work.lost == 1 else 'lines are'} "
                        "no longer in the script, or their words have changed.")
        if done < total:
            message += f"\n\nCarry on at line {self.current_script[work.first_to_record()].line_number}?"
        else:
            message += "\n\nCarry On lets you record lines again."
        message += " You can choose another line in the next window."
        message += "\n\nStart Again begins a new recording. The earlier one stays in its folder."
        with wx.MessageDialog(self, message, "Carry On Recording?",
                              wx.YES_NO | wx.CANCEL | wx.ICON_QUESTION) as ask:
            ask.SetYesNoCancelLabels("Carry On", "Start Again", "Cancel")
            answer = ask.ShowModal()
        return {wx.ID_YES: work, wx.ID_NO: None}.get(answer, False)

    def on_text_changed(self, event):
        """Handle text changes for destructive editing"""
        if self.edit_mode_item.IsChecked() and self.word_alignment:
            # Debounce text changes to avoid excessive processing
            if hasattr(self, '_text_change_timer'):
                self._text_change_timer.Stop()
            self._text_change_timer = wx.CallLater(500, self.sync_text_to_audio)
        event.Skip()

    def sync_text_to_audio(self):
        """Sync current text content with audio using word alignment"""
        if not self.word_alignment or not self.edit_mode_item.IsChecked():
            return
            
        current_text = self.workspace.GetValue()
        original_text = self.word_alignment.get_transcript_text()
        
        if current_text == original_text:
            return  # No changes
            
        # Find differences and apply destructive edits
        self._apply_text_diff_to_audio(original_text, current_text)

    def cycle_tracks(self, direction):
        pass # Removed

    # --- SCRUBBING WITH SOUND ---
    def scrub(self, ms):
        self.playhead_ms = max(0, self.playhead_ms + ms)
        
        if self.audio_loaded and hasattr(self, 'current_samples_float') and self.current_samples_float is not None:
            # Calculate scrub position
            start_idx = int((self.playhead_ms / 1000) * self.sample_rate)
            
            # Ensure we don't go past the end
            if start_idx >= len(self.current_samples_float):
                self.playhead_ms = (len(self.current_samples_float) / self.sample_rate) * 1000
                start_idx = len(self.current_samples_float) - int(0.1 * self.sample_rate)
                
            # Create 100ms audio blip for scrubbing
            blip_duration = int(0.1 * self.sample_rate)  # 100ms
            end_idx = min(start_idx + blip_duration, len(self.current_samples_float))
            
            if end_idx > start_idx:
                blip_f32 = self.current_samples_float[start_idx:end_idx]
                
                # Stop any current playback first
                try:
                    sd.stop()
                except:
                    pass
                    
                # Play scrub audio
                try:
                    sd.play(blip_f32, self.sample_rate, device=getattr(self, 'output_device_id', None))
                except Exception as e:
                    print(f"Scrub audio failed: {e}")
        
        # Update status for screen reader
        self.SetStatusText(f"Position: {self.playhead_ms/1000:.1f} seconds")

    def on_forward(self, event):
        self.scrub(5000)
        self.SetStatusText(f"Forward 5s. Pos: {self.playhead_ms/1000:.1f}s")

    def on_rewind(self, event):
        self.scrub(-5000)
        self.SetStatusText(f"Rewind 5s. Pos: {self.playhead_ms/1000:.1f}s")

    def on_jump_to_time(self, event):
        dlg = wx.TextEntryDialog(self, "Enter time (MM:SS or SS):", "Jump to Time")
        if dlg.ShowModal() == wx.ID_OK:
            val = dlg.GetValue().strip()
            try:
                if ":" in val:
                    parts = val.split(":")
                    if len(parts) == 2:
                        m, s = map(int, parts)
                        ms = (m * 60 + s) * 1000
                    elif len(parts) == 3:
                        h, m, s = map(int, parts)
                        ms = (h * 3600 + m * 60 + s) * 1000
                    else:
                        raise ValueError
                else:
                    ms = int(val) * 1000
                
                self.playhead_ms = ms
                self.scrub(0)
                self.SetStatusText(f"Jumped to {val}. Pos: {self.playhead_ms/1000:.1f}s")
            except ValueError:
                wx.MessageBox("Invalid time format. Use MM:SS or SS.", "Error", wx.ICON_ERROR)
        dlg.Destroy()

    def on_nudge_left(self, event):
        self.scrub(-500)
        self.SetStatusText(f"Nudge Left. Pos: {self.playhead_ms/1000:.1f}s")

    def on_nudge_right(self, event):
        self.scrub(500)
        self.SetStatusText(f"Nudge Right. Pos: {self.playhead_ms/1000:.1f}s")

    def on_nudge_left_fine(self, event):
        self.scrub(-50)
        self.SetStatusText(f"Nudge Left (Fine). Pos: {self.playhead_ms/1000:.1f}s")

    def on_nudge_right_fine(self, event):
        self.scrub(50)
        self.SetStatusText(f"Nudge Right (Fine). Pos: {self.playhead_ms/1000:.1f}s")

    # --- FILE & EFFECTS ---
    def on_open_audio(self, event):
        with wx.FileDialog(self, "Open Audio", wildcard="Audio (*.wav;*.mp3;*.m4a)|*.wav;*.mp3;*.m4a") as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                # Reset before/after state for new file — original audio is now this file
                self._has_original = False
                self._playback_mode = "processed"
                self.ba_toggle_item.Check(False)
                self.load_audio(path)

    def load_audio(self, path):
        print(f"DEBUG: load_audio called with path: {path}")
        # New logic: Add as track
        try:
            seg = AudioSegment.from_file(path)
            print(f"DEBUG: AudioSegment loaded. Duration: {len(seg)}ms, Channels: {seg.channels}")
        except FileNotFoundError as e:
            # pydub shells out to ffprobe for non-WAV. If ffprobe/ffmpeg is
            # missing, Python reports THAT missing binary in e.filename
            # (not our audio file). Distinguish so the user gets a real
            # diagnostic instead of a wrong-path "file not found" message.
            ffmpeg_path = e.filename if hasattr(e, "filename") and e.filename else None
            ffmpeg_missing = bool(ffmpeg_path) and (
                "ffmpeg" in str(ffmpeg_path).lower()
                or "ffprobe" in str(ffmpeg_path).lower()
            )
            if ffmpeg_missing:
                wx.MessageBox(
                    f"Cannot load {os.path.basename(path)}.\n\n"
                    f"FFmpeg is required for M4A, MP3, and other non-WAV "
                    f"formats, but it was not found at:\n{ffmpeg_path}\n\n"
                    "Please reinstall SpeechCraft from the official "
                    "installer so ffmpeg is bundled correctly, or use WAV files.",
                    "FFmpeg Missing", wx.ICON_ERROR,
                )
                return
            # Genuine "the audio file isn't there" case
            wx.MessageBox(
                f"File not found:\n{path}",
                "Cannot Open Audio", wx.ICON_ERROR
            )
            return
        except Exception as e:
            # Pydub raises CouldntEncodeError / CouldntDecodeError (subclasses of
            # Exception, NOT FileNotFoundError) when ffmpeg is missing or fails
            # to spawn — previously this branch was unreachable and the error
            # bubbled up uncaught, silently killing Open Audio. Now we surface
            # a clear dialog for both WAV-fallback and MP3-needs-ffmpeg cases.
            from pydub.exceptions import CouldntEncodeError, CouldntDecodeError
            err_name = type(e).__name__
            err_msg = str(e) or "(no message)"
            ffmpeg_missing = (
                "ffmpeg" in err_msg.lower()
                or "couldn't find" in err_msg.lower()
                or "could not find" in err_msg.lower()
                or "no such file" in err_msg.lower()
                or isinstance(e, (CouldntEncodeError, CouldntDecodeError))
            )
            if path.lower().endswith('.wav') and ffmpeg_missing:
                try:
                    import wave
                    with wave.open(path, 'rb') as wav:
                        frames = wav.readframes(wav.getnframes())
                        seg = AudioSegment(
                            data=frames,
                            sample_width=wav.getsampwidth(),
                            frame_rate=wav.getframerate(),
                            channels=wav.getnchannels()
                        )
                    self.log_area.AppendText("Loaded WAV directly (ffmpeg not found)\n")
                    self.load_audio_from_segment(seg, name=os.path.basename(path))
                    return
                except Exception as wav_err:
                    wx.MessageBox(
                        f"Cannot load {os.path.basename(path)}.\n\n"
                        f"WAV fallback failed: {wav_err}\n\n"
                        f"Original pydub error ({err_name}): {err_msg}",
                        "Cannot Open Audio", wx.ICON_ERROR
                    )
                    return
            if ffmpeg_missing:
                wx.MessageBox(
                    f"Cannot load {os.path.basename(path)}.\n\n"
                    "FFmpeg is required for MP3, M4A, and other non-WAV formats.\n"
                    "Please install ffmpeg or use WAV files.\n\n"
                    f"Details: {err_msg}",
                    "FFmpeg Missing", wx.ICON_ERROR
                )
                return
            # Generic audio-load failure — surface it instead of swallowing silently.
            wx.MessageBox(
                f"Cannot load {os.path.basename(path)}.\n\n"
                f"Error ({err_name}): {err_msg}",
                "Cannot Open Audio", wx.ICON_ERROR
            )
            return

        self.load_audio_from_segment(seg, name=os.path.basename(path))

    def load_audio_from_segment(self, audio_segment, name="Studio Recording", studio=False):
        """Load an AudioSegment directly, replacing all existing tracks.

        Used by the studio recorder (``studio=True``): the director can hear
        the recording building up, with all finished lines at their correct
        time positions.
        """
        # Stop any current playback
        try:
            sd.stop()
        except Exception:
            pass

        # Clear all existing tracks (progressive audio replaces everything)
        self.track_manager.tracks = []
        self.active_track_index = -1

        # Add the segment as the single track
        self._studio_audio = audio_segment if studio else None  # to notice a later change to it
        self.on_add_track(name=name, audio=audio_segment)

    def on_save_transcript(self, event):
        with wx.FileDialog(self, "Save Transcript", wildcard="Text (*.txt)|*.txt", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                try:
                    with open(path, 'w', encoding='utf-8') as f:
                        f.write(self.workspace.GetValue())
                    self.SetStatusText(f"Saved transcript to {os.path.basename(path)}")
                except Exception as e:
                    wx.MessageBox(f"Error saving: {e}", "Error", wx.ICON_ERROR)

    def on_exit(self, event):
        self.Close()
    
    # --- EDITING ---
    def on_cut_destructive(self, event):
        # Check Edit Mode
        is_destructive = self.edit_mode_item.IsChecked()
        
        # 1. Get Selection (Text)
        start_idx, end_idx = self.workspace.GetSelection()
        if start_idx == end_idx: return
        
        self.push_undo_state() # Save state before destructive operation
        
        if not is_destructive:
            # Standard Cut
            self.workspace.Cut()
            self.SetStatusText("Text Cut (Clipboard). Audio unaffected.")
            return

        # 2. Destructive Mode
        if not self.word_alignment:
             wx.MessageBox("No sync data (Word Alignment) available.\nPlease 'Transcribe' or 'Sync' to enable destructive editing.", "Cannot Cut Audio", wx.ICON_ERROR)
             return
             
        # 3. Find Audio Range
        indices = self.word_alignment.get_indices_in_char_range(start_idx, end_idx)
        if not indices:
             self.SetStatusText("Selection does not cover complete words. Cutting text only.")
             self.workspace.Cut()
             return
             
        start_word = self.word_alignment.word_segments[min(indices)]
        end_word = self.word_alignment.word_segments[max(indices)]
        
        start_time = int(start_word.start_ms)
        end_time = int(end_word.end_ms)
        duration_ms = end_time - start_time

        # 4. Perform Cut
        # A. Cut Audio
        if self.active_track_index == -1:
             wx.MessageBox("No active track selected.", "Error", wx.ICON_ERROR)
             return
             
        track = self.track_manager.tracks[self.active_track_index]
        if track.audio_segment:
             # Extract
             cut_audio = track.audio_segment[start_time:end_time]
             
             # Capture word segments being cut
             cut_word_segments = [self.word_alignment.word_segments[idx] for idx in range(min(indices), max(indices) + 1)]
             # Deep copy segments (create new instances) to avoid side effects
             from copy import deepcopy
             AudioClipboard.set(cut_audio, deepcopy(cut_word_segments))
             
             # Remove audio
             before = track.audio_segment[:start_time]
             after = track.audio_segment[end_time:]
             track.audio_segment = before + after
             
             # Update Mix
             self._remix_audio()
             
             # B. Cut Text (Standard)
             self.workspace.Cut()
             
             # C. Update Alignment
             # We remove the words from alignment
             for idx in sorted(indices, reverse=True):
                 self.word_alignment.word_segments.pop(idx)
             
             # D. Shift subsequent audio timing in alignment
             for i in range(min(indices), len(self.word_alignment.word_segments)):
                 seg = self.word_alignment.word_segments[i]
                 seg.start_ms -= duration_ms
                 seg.end_ms -= duration_ms
             
             # E. Re-calculate char offsets for text matches
             self.word_alignment.update_char_offsets()
             
             self.SetStatusText(f"Destructive Cut: Removed {duration_ms}ms of audio.")
             wx.Bell()

    def _apply_text_diff_to_audio(self, original_text, current_text):
        """Apply text differences to audio using word alignment"""
        if self.active_track_index == -1:
            return
            
        self.push_undo_state()
        
        # Get current track
        track = self.track_manager.tracks[self.active_track_index]
        if not track.audio_segment:
            return
            
        # Find removed words by comparing original and current text
        original_words = original_text.split()
        current_words = current_text.split()
        
        # Create a mapping of which original words are still present
        removed_segments = []
        current_idx = 0
        
        for orig_idx, orig_word in enumerate(original_words):
            if current_idx < len(current_words) and current_words[current_idx] == orig_word:
                current_idx += 1
            else:
                # This word was removed
                if orig_idx < len(self.word_alignment.word_segments):
                    removed_segments.append(self.word_alignment.word_segments[orig_idx])
        
        if not removed_segments:
            return  # No words removed
            
        # Sort by start time and remove audio segments
        removed_segments.sort(key=lambda x: x.start_ms)
        total_removed_ms = 0
        
        for segment in removed_segments:
            # Adjust for previously removed audio
            start_ms = int(segment.start_ms - total_removed_ms)
            end_ms = int(segment.end_ms - total_removed_ms)
            duration_ms = end_ms - start_ms
            
            # Remove audio segment
            before = track.audio_segment[:start_ms]
            after = track.audio_segment[end_ms:]
            track.audio_segment = before + after
            
            total_removed_ms += duration_ms
        
        # Update word alignment to match current text
        self.word_alignment.sync_with_text(current_text)
        
        # Shift remaining word timings
        removed_duration = 0
        for segment in removed_segments:
            removed_duration += segment.end_ms - segment.start_ms
            
        # Adjust timings of remaining segments
        for segment in self.word_alignment.word_segments:
            # Find how much audio was removed before this segment
            removed_before = sum(
                (rs.end_ms - rs.start_ms) for rs in removed_segments 
                if rs.start_ms < segment.start_ms
            )
            segment.start_ms -= removed_before
            segment.end_ms -= removed_before
        
        # Remix audio and update status
        self._remix_audio()
        
        if total_removed_ms > 0:
            self.SetStatusText(f"Destructive Edit: Removed {total_removed_ms}ms of audio.")

    def on_paste_destructive(self, event):
        is_destructive = self.edit_mode_item.IsChecked()
        
        if not is_destructive:
            self.workspace.Paste()
            return

        self.push_undo_state()  # Save state before destructive paste

        if not AudioClipboard.has_content():
            self.SetStatusText("Audio Clipboard empty. Pasting text only.")
            self.workspace.Paste()
            return

        # 1. Get Insertion Point (Char Index)
        ins_char_idx = self.workspace.GetInsertionPoint()
        
        # 2. Find Insertion Time and Word Index
        insert_time = 0
        insert_word_idx = 0
        
        if self.word_alignment and self.word_alignment.word_segments:
            for i, seg in enumerate(self.word_alignment.word_segments):
                if ins_char_idx <= seg.char_start:
                    insert_time = int(seg.start_ms)
                    insert_word_idx = i
                    break
            else:
                # Past end of last word
                last_seg = self.word_alignment.word_segments[-1]
                insert_time = int(last_seg.end_ms)
                insert_word_idx = len(self.word_alignment.word_segments)
        else:
            # No alignment yet, use total audio duration
            insert_time = self.track_manager.get_total_duration_ms()
            insert_word_idx = 0

        # 3. Paste Audio
        clip, clip_segments = AudioClipboard.get()
        if self.active_track_index == -1: 
             wx.MessageBox("No active track selected for pasting audio.", "Error", wx.ICON_ERROR)
             return
        
        track = self.track_manager.tracks[self.active_track_index]
        if track.audio_segment:
            before = track.audio_segment[:insert_time]
            after = track.audio_segment[insert_time:]
            track.audio_segment = before + clip + after
            
            self._remix_audio()
            
            # 4. Paste Text
            self.workspace.Paste()
            
            # 5. Update Alignment
            duration_ms = len(clip)
            
            # A. Shift existing words that come after the insertion point
            if self.word_alignment:
                for i in range(insert_word_idx, len(self.word_alignment.word_segments)):
                    seg = self.word_alignment.word_segments[i]
                    seg.start_ms += duration_ms
                    seg.end_ms += duration_ms
                
                # B. Insert new segments from clipboard
                # Shift clipboard segments to start at insert_time
                offset_time = insert_time - clip_segments[0].start_ms if clip_segments else 0
                for seg in clip_segments:
                    seg.start_ms += offset_time
                    seg.end_ms += offset_time
                
                # Insert into list
                for i, seg in enumerate(clip_segments):
                    self.word_alignment.word_segments.insert(insert_word_idx + i, seg)
                
                # C. Re-calculate char offsets for everything
                self.word_alignment.update_char_offsets()
            
            self.SetStatusText(f"Destructive Paste: Added {duration_ms}ms of audio and restored alignment.")
            wx.Bell()

    def on_copy(self, event): self.workspace.Copy()
    def on_paste(self, event): 
        if self.edit_mode_item.IsChecked():
             self.on_paste_destructive(event)
        else:
             self.workspace.Paste()

    def enable_destructive_mode(self):
        """Enable destructive editing mode with proper setup"""
        if not self.word_alignment:
            wx.MessageBox(
                "Destructive editing requires word alignment.\n\n"
                "Please transcribe your audio first using Tools > Transcribe.",
                "Word Alignment Required", wx.ICON_WARNING
            )
            self.edit_mode_item.Check(False)
            return False
            
        if self.active_track_index == -1:
            wx.MessageBox(
                "Please select an active track for destructive editing.",
                "No Active Track", wx.ICON_WARNING
            )
            self.edit_mode_item.Check(False)
            return False
            
        # Sync current text with word alignment
        current_text = self.workspace.GetValue()
        self.word_alignment.sync_with_text(current_text)
        
        self.SetStatusText("Destructive Edit Mode enabled. Text changes will modify audio.")
        return True

    def on_toggle_destructive_mode(self, event):
        """Handle destructive edit mode toggle"""
        if self.edit_mode_item.IsChecked():
            if not self.enable_destructive_mode():
                return  # Mode was disabled due to missing requirements
        else:
            self.SetStatusText("Destructive Edit Mode disabled. Text changes won't affect audio.")

    def on_open_script(self, event):
        with wx.FileDialog(self, "Open Script", wildcard="Script (*.srt;*.xlsx)|*.srt;*.xlsx") as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                try:
                    self._open_script_file(path)
                except Exception as e:
                    wx.MessageBox(f"Error loading script: {e}", "Error", wx.ICON_ERROR)

    def _open_script_file(self, path):
        """Load a script, asking which sheet when a workbook has several.
        A file with no usable lines leaves the current script as it was."""
        notes = []
        if script_handler.ScriptUtils.get_file_format(path) == 'excel':
            sheets = script_handler.ScriptParser.read_excel(path)
            usable = [s for s in sheets if s.lines]
            sheet = usable[0] if usable else None
            if len(usable) > 1:
                opened = next((i for i, s in enumerate(usable) if s.active), 0)
                with wx.SingleChoiceDialog(
                    self, "This workbook has more than one script. Which sheet do you want?", "Choose a Sheet",
                    [f"{s.name} ({len(s.lines)} lines)" for s in usable]
                ) as dlg:
                    dlg.SetSelection(opened)
                    if dlg.ShowModal() != wx.ID_OK:
                        return
                    sheet = usable[dlg.GetSelection()]
            lines = sheet.lines if sheet else []
            if sheet:
                notes.append(f"Sheet: {sheet.name}.")
                if sheet.frame_rate:
                    notes.append(f"Its times end in frames, read as {sheet.frame_rate} frames a second.")
            skipped = sheet.skipped if sheet else [f"{s.name}, {row}" for s in sheets for row in s.skipped]
        else:
            lines, skipped = script_handler.ScriptUtils.load_script(path), []

        if not lines:
            reason = f"\n\n{skipped[0]}" if skipped else ""
            self.log_area.AppendText(f"No script lines found in {os.path.basename(path)}.\n")
            wx.MessageBox(
                f"No script lines could be read from {os.path.basename(path)}.{reason}\n\n"
                "SpeechCraft looks for three columns: the start time, the end time and the description. "
                "Times can look like 00:01:05.500 or, with frames, 00:01:05:12.",
                "Script Not Loaded", wx.ICON_WARNING
            )
            return

        self.current_script = lines
        if skipped:
            notes.append(f"{len(skipped)} rows were left out:\n" + "\n".join(skipped[:20]))
            if len(skipped) > 20:
                notes.append(f"and {len(skipped) - 20} more.")
        self.SetStatusText(f"Loaded script: {os.path.basename(path)} ({len(lines)} lines)")
        self.log_area.AppendText(f"Loaded script with {len(lines)} lines.\n" + "".join(n + "\n" for n in notes))
        wx.Bell()
        if skipped:
            wx.MessageBox(
                f"Loaded {len(lines)} lines, but {len(skipped)} rows were left out. The log lists them.",
                "Some Rows Left Out", wx.ICON_WARNING
            )

    def _get_current_segment(self):
        """Return the currently active AudioSegment (from focused track or first track).
        Returns (segment, track_index) or (None, -1) if no audio loaded.
        """
        # Try focused track first
        focused = self.notebook.GetSelection()
        if focused >= 0 and focused < len(self.track_manager.tracks):
            seg = self.track_manager.tracks[focused].audio_segment
            if seg is not None:
                return seg, focused
        # Fall back to first track with audio
        for i, track in enumerate(self.track_manager.tracks):
            if track.audio_segment is not None:
                return track.audio_segment, i
        return None, -1

    def _update_channel_info(self):
        """Refresh the channel info status item in the Audio menu."""
        seg, idx = self._get_current_segment()
        if seg is None:
            label = "Channel Info: No audio loaded"
        elif seg.channels == 1:
            label = f"Channel Info: Mono ({seg.channels} ch, {seg.sample_width*8}-bit, {seg.frame_rate}Hz)"
        else:
            label = f"Channel Info: Stereo ({seg.channels} ch, {seg.sample_width*8}-bit, {seg.frame_rate}Hz)"
        if hasattr(self, 'channel_info_item'):
            self.channel_info_item.SetItemLabel(label)

    def on_convert_mono(self, event):
        """Convert the current track to mono (mix stereo L+R to single channel)."""
        seg, track_idx = self._get_current_segment()
        if seg is None:
            self.announce("No audio loaded.")
            wx.MessageBox("No audio loaded.", "Cannot Convert", wx.ICON_WARNING)
            return

        if seg.channels == 1:
            self.announce("Already mono.")
            wx.MessageBox("This track is already mono.", "No Change Needed", wx.ICON_INFORMATION)
            return

        self.push_undo_state()
        import numpy as np
        # Convert to numpy: (channels, samples)
        arr = np.array(seg.get_array_of_samples(), dtype=np.float32).reshape(seg.channels, -1) / (2**15)
        # Average all channels to mono
        mono_arr = arr.mean(axis=0)
        mono_seg = AudioSegment(
            data=(mono_arr * (2**15)).astype(np.int16).tobytes(),
            sample_width=seg.sample_width,
            frame_rate=seg.frame_rate,
            channels=1,
        )
        self.track_manager.tracks[track_idx].audio_segment = mono_seg
        self._refresh_track_list()
        self._update_channel_info()
        ch_str = "mono (1 channel)"
        self.announce(f"Converted to {ch_str}.")

    def on_convert_stereo(self, event):
        """Convert the current track to stereo (duplicate mono to both channels)."""
        seg, track_idx = self._get_current_segment()
        if seg is None:
            self.announce("No audio loaded.")
            wx.MessageBox("No audio loaded.", "Cannot Convert", wx.ICON_WARNING)
            return

        if seg.channels == 2:
            self.announce("Already stereo.")
            wx.MessageBox("This track is already stereo.", "No Change Needed", wx.ICON_INFORMATION)
            return

        self.push_undo_state()
        import numpy as np
        # Convert mono to numpy: (1, samples)
        arr = np.array(seg.get_array_of_samples(), dtype=np.float32).reshape(1, -1) / (2**15)
        # Duplicate to stereo: (2, samples)
        stereo_arr = np.vstack([arr, arr])
        stereo_seg = AudioSegment(
            data=(stereo_arr * (2**15)).astype(np.int16).tobytes(),
            sample_width=seg.sample_width,
            frame_rate=seg.frame_rate,
            channels=2,
        )
        self.track_manager.tracks[track_idx].audio_segment = stereo_seg
        self._refresh_track_list()
        self._update_channel_info()
        self.announce("Converted to stereo (2 channels).")

    # ------------------------------------------------------------------
    # ROOM TONE MATCH
    # ------------------------------------------------------------------
    def on_room_tone_match(self, event):
        """Open the Room Tone Match dialog to generate a looped room-tone track."""
        if not self.track_manager.tracks:
            self.announce("No tracks available.")
            wx.MessageBox("No tracks available. Load audio first.", "No Tracks", wx.ICON_WARNING)
            return

        # Build list of track names + durations for the dialog
        track_names = []
        track_durations = []
        for t in self.track_manager.tracks:
            dur_s = len(t.audio_segment) / 1000.0 if t.audio_segment else 0
            label = f"{t.name} ({dur_s:.1f}s)"
            track_names.append(label)
            track_durations.append(dur_s)

        dlg = RoomToneMatchDialog(self, track_names, track_durations)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return

        # Collect values from dialog
        track_idx = dlg.selected_track
        ref_start_s = dlg.ref_start_s
        ref_end_s = dlg.ref_end_s
        num_loops = dlg.num_loops
        crossfade_ms = dlg.crossfade_ms
        new_track_name = dlg.track_name
        level_db = dlg.level_db
        dlg.Destroy()

        ref_track = self.track_manager.tracks[track_idx]
        ref_seg = ref_track.audio_segment

        if ref_seg is None:
            self.announce("Selected track has no audio.")
            wx.MessageBox("Selected track has no audio.", "Error", wx.ICON_WARNING)
            return

        total_ref_ms = int((ref_end_s - ref_start_s) * 1000)
        if total_ref_ms <= 0:
            self.announce("Invalid reference region.")
            wx.MessageBox("Start time must be before end time.", "Invalid Region", wx.ICON_WARNING)
            return

        # Extract reference region as numpy: (channels, samples)
        import numpy as np
        ref_samples = ref_seg.get_array_of_samples()
        arr = np.array(ref_samples, dtype=np.float32).reshape(ref_seg.channels, -1) / (2**15)

        ref_len = arr.shape[1]
        frame_rate = ref_seg.frame_rate

        # Extract the reference region
        start_sample = int(ref_start_s * frame_rate)
        region_len = int((ref_end_s - ref_start_s) * frame_rate)
        end_sample = start_sample + region_len
        ref_region = arr[:, start_sample:end_sample]

        if ref_region.size == 0:
            self.announce("Reference region is empty.")
            wx.MessageBox(
                "The selected reference region is empty — it may extend past the end of the track.\n\n"
                "Please choose a smaller region or check that the start/end times are within the track's duration.",
                "Empty Reference Region",
                wx.ICON_WARNING,
            )
            return

        # Build the output by looping segments with crossfades
        fade_len = int(crossfade_ms * frame_rate / 1000) if crossfade_ms > 0 else 0

        # Assemble segments list: each is (channel_count, samples)
        # For N loops, we need N copies of ref_region
        # Crossfades are applied between consecutive segments
        parts = []
        for i in range(num_loops):
            parts.append(ref_region.copy())

        # Build output array
        if fade_len == 0 or num_loops == 1:
            # No crossfade — just concatenate
            output = np.hstack(parts)
        else:
            # Crossfade at each segment boundary
            seg_len = parts[0].shape[1]
            # Overlap per boundary = fade_len, each segment contributes fade_len at its end
            # Total output length = num_loops * seg_len - (num_loops-1) * fade_len
            out_len = num_loops * seg_len - (num_loops - 1) * fade_len
            output = np.zeros((ref_region.shape[0], out_len), dtype=np.float32)

            pos = 0
            for i, seg in enumerate(parts):
                if i == 0:
                    # First segment goes in at full volume, no overlap
                    output[:, :seg_len] = seg
                    pos = seg_len
                else:
                    # Crossfade region: fade out previous tail, fade in current head
                    overlap_start = pos - fade_len
                    # Previous segment's tail
                    prev_tail = output[:, overlap_start:pos]
                    # Current segment's head (fade in)
                    curr_head = seg[:, :fade_len] * np.linspace(0, 1, fade_len)
                    # Previous segment's tail (fade out)
                    prev_tail_faded = prev_tail * np.linspace(1, 0, fade_len)
                    output[:, overlap_start:pos] = prev_tail_faded + curr_head
                    # Rest of current segment (after the head that was just blended)
                    output[:, pos:pos + seg_len - fade_len] = seg[:, fade_len:]
                    pos += seg_len - fade_len

        # Apply level (gain)
        if level_db != 0:
            scale = 10 ** (level_db / 20.0)
            output *= scale

        # Convert to mono AudioSegment
        mono_output = output.mean(axis=0)
        mono_int = (np.clip(mono_output, -1.0, 1.0) * (2**15)).astype(np.int16)
        new_seg = AudioSegment(
            data=mono_int.tobytes(),
            sample_width=ref_seg.sample_width,
            frame_rate=frame_rate,
            channels=1,
        )

        # Add as a new AMBIENCE track at the bottom of the list
        self.track_manager.add_track(
            new_track_name,
            audio_segment=new_seg,
            track_type=audio_tracks.TrackType.AMBIENCE,
        )

        self._refresh_track_list()
        self._remix_audio()
        dur_s = len(new_seg) / 1000.0
        self.announce(f"Room tone track '{new_track_name}' created. Duration: {dur_s:.1f} seconds.")
        self.SetStatusText(f"Room Tone track created: {new_track_name} ({dur_s:.1f}s).")

    def on_transcribe(self, event):
        if not self.audio_loaded:
            wx.MessageBox("No audio loaded.", "Error", wx.ICON_ERROR)
            return

        self.log_area.AppendText("Transcription started...\n")
        self.SetStatusText("Transcription in progress...")
        
        self.dlg = wx.ProgressDialog("Transcription", 
                                   "Transcribing audio (this may take a moment)...", 
                                   maximum=100, 
                                   parent=self, 
                                   style=wx.PD_APP_MODAL | wx.PD_ELAPSED_TIME | wx.PD_AUTO_HIDE)
        self.dlg.Pulse()
        
        thread = threading.Thread(target=self._transcribe_worker)
        thread.start()

    def _transcribe_worker(self):
        try:
            # Use factory to get engine, then transcribe with alignment
            # transcribe_with_alignment() works for both FasterWhisper
            # (real word timestamps) and Google SR (estimated timestamps)
            transcriber = transcription.create_transcriber()
            text, alignment = transcriber.transcribe_with_alignment(_temp_wav("temp_playback.wav"))
            self.word_alignment = alignment
            
            wx.CallAfter(self._on_transcribe_success, text)
        except Exception as e:
            wx.CallAfter(self._on_transcribe_error, str(e))

    def _on_transcribe_success(self, text):
        if self.dlg: self.dlg.Destroy()
        self.current_transcript = text
        self.log_area.AppendText("Transcription Result:\n" + text + "\n")
        self.workspace.SetValue(text)
        self.SetStatusText("Transcription complete.")
        wx.Bell()
        self.workspace.SetFocus()

    def _on_transcribe_error(self, error):
        if self.dlg: self.dlg.Destroy()
        self.log_area.AppendText(f"Transcription Error: {error}\n")
        wx.MessageBox(f"Error: {error}", "Transcription Failed", wx.ICON_ERROR)

    def on_line_placer(self, event):
        if not self.audio_loaded:
            wx.MessageBox("No audio loaded.", "Error", wx.ICON_ERROR)
            return
        if not self.current_script:
            wx.MessageBox("No script loaded. Please Open Script first.", "Error", wx.ICON_ERROR)
            return
        if not self.current_transcript:
            wx.MessageBox("No transcript available. Please Transcribe first.", "Error", wx.ICON_ERROR)
            return

        self.SetStatusText("Running Line Placer...")
        self.dlg = wx.ProgressDialog("Line Placer", 
                                   "Matching script lines to audio...", 
                                   maximum=100, 
                                   parent=self, 
                                   style=wx.PD_APP_MODAL | wx.PD_ELAPSED_TIME | wx.PD_AUTO_HIDE)
        self.dlg.Pulse()
        
        thread = threading.Thread(target=self._line_placer_worker)
        thread.start()

    def _line_placer_worker(self):
        try:
            placer = line_placer.LinePlacerAlgorithm()
            matches = placer.match_lines(self.current_script, self.current_transcript, self.word_alignment)
            
            # Generate output audio
            output_audio, stats = line_placer.AudioSegmentPlacer.create_output_audio(
                self.current_audio, 
                matches, 
                total_duration_ms=max(m.script_time_out_ms for m in matches) + 1000 
            )
            
            # Save to temp
            output_audio.export("temp_placed.wav", format="wav")
            
            report = line_placer.AudioSegmentPlacer.get_placement_report(matches)
            wx.CallAfter(self._on_line_placer_success, report)
        except Exception as e:
            import traceback
            wx.CallAfter(self._on_line_placer_error, str(e) + "\n" + traceback.format_exc())

    def _on_line_placer_success(self, report):
        if self.dlg: self.dlg.Destroy()
        self.load_audio("temp_placed.wav")
        self.log_area.AppendText("\n--- Line Placer Report ---\n" + report + "\n")
        self.SetStatusText("Line Placer complete. Audio updated.")
        wx.Bell()

    def _on_line_placer_error(self, error):
        if self.dlg: self.dlg.Destroy()
        self.SetStatusText("Line Placer failed.")
        self.log_area.AppendText(f"Line Placer Error: {error}\n")
        wx.MessageBox(f"Error: {error}", "Line Placer Failed", wx.ICON_ERROR)

    def _save_original_if_needed(self):
        """Save the current audio as the original 'before' version, if not already saved.

        Called before applying any effect, so we always compare against
        the true original — not the result of a previous effect pass.
        """
        if self._has_original:
            return  # Already saved

        if self.current_samples_float is None:
            return  # Nothing to save

        self._original_samples_float = self.current_samples_float.copy()
        self._original_samples_int16 = self.current_samples_int16.copy()
        self._has_original = True

        # Export to a WAV file for tools that need to read it directly
        orig_audio = self.current_audio
        threading.Thread(
            target=lambda: orig_audio.export(_temp_wav("temp_original.wav"), format="wav"),
            daemon=True
        ).start()

    def on_before_after_toggle(self, event):
        """Toggle between original ('before') and processed ('after') audio."""
        if not self._has_original:
            self.announce("No original audio saved. Apply an effect first.")
            return

        if self._playing:
            self.stop_audio()

        if self._playback_mode == "processed":
            # Switch to original
            self.current_samples_float = self._original_samples_float
            self.current_samples_int16 = self._original_samples_int16
            self._playback_mode = "original"
            self.ba_toggle_item.Check(True)
            mode_label = "Original (before processing)"
            self.log_area.AppendText(f"Before/After: now playing ORIGINAL.{self._get_playhead_label()}\n")
        else:
            # Switch back to processed — reload from the temp playback WAV
            try:
                seg = AudioSegment.from_file(_temp_wav("temp_playback.wav"))
                self.current_samples_float = self._get_samples_float(seg)
                self.current_samples_int16 = (self.current_samples_float * 32767).astype(np.int16)
                self._playback_mode = "processed"
                self.ba_toggle_item.Check(False)
                mode_label = "Processed (after processing)"
                self.log_area.AppendText(f"Before/After: now playing PROCESSED.{self._get_playhead_label()}\n")
            except FileNotFoundError:
                # temp_playback.wav gone — fall back to keeping original
                self.current_samples_float = self._original_samples_float
                self.current_samples_int16 = self._original_samples_int16
                self._playback_mode = "original"
                mode_label = "Original (playback file missing)"

        self.announce(f"Playing {mode_label}. Press B to switch back.")
        self.SetStatusText(f"Before/After: {mode_label}  |  Press B to toggle.")

    def _get_samples_float(self, seg):
        """Convert an AudioSegment to a normalised float32 numpy stereo array."""
        samples = np.array(seg.get_array_of_samples()).astype(np.float32)
        max_val = float(1 << (8 * seg.sample_width - 1))
        samples = samples / max_val
        if seg.channels == 1:
            samples = np.column_stack((samples, samples))
        else:
            samples = samples.reshape((-1, seg.channels))
            if seg.channels > 2:
                samples = samples[:, :2]
        return samples

    def _get_playhead_label(self):
        secs = self.playhead_ms / 1000
        mins = int(secs // 60)
        secs_rem = secs % 60
        return f"  [{mins:02d}:{secs_rem:05.2f}]"

    def on_effect_breath(self, e):
        if not self.audio_loaded: return
        self._save_original_if_needed()

        with BreathSmoothingPresetDialog(self) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                vals = dlg.get_values()
                self._breath_params = vals

                self.announce("Running Breath Smoothing...")
                self.dlg = wx.ProgressDialog(
                    "Breath Smoothing",
                    f"Detecting and smoothing breaths...",
                    maximum=100,
                    parent=self,
                    style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE
                )
                self.dlg.Pulse()

                thread = threading.Thread(target=self._breath_worker)
                thread.start()

    def _breath_worker(self):
        try:
            vals = getattr(self, '_breath_params', {
                'reduction_db': 6, 'dry_wet': 1.0, 'rms_thresh': 0.02
            })
            breath_smoothing.process_file(
                _temp_wav("temp_playback.wav"),
                _temp_wav("temp_processed.wav"),
                reduction_db=vals.get('reduction_db', 6),
                rms_thresh=vals.get('rms_thresh', 0.02),
                dry_wet=vals.get('dry_wet', 1.0),
            )
            wx.CallAfter(self._on_breath_success)
        except Exception as e:
            wx.CallAfter(self._on_breath_error, str(e))

    def _on_breath_success(self):
        if self.dlg: self.dlg.Destroy()
        self.push_undo_state()  # Save full state so undo restores pre-effect audio
        self.load_audio(_temp_wav("temp_processed.wav"))
        # Reset to processed mode after applying an effect
        self._playback_mode = "processed"
        self.ba_toggle_item.Check(False)
        self.ba_toggle_item.Enable(True)  # Enable Before/After toggle now that we have original saved
        preset = getattr(self, '_breath_params', {}).get('preset_name', 'applied')
        self.announce(f"Breath Smoothing ({preset}) complete.  Audio updated. Press B to compare with original.")
        self.log_area.AppendText(f"Breath Smoothing ({preset}) applied successfully.\n")
        wx.Bell()
        self._update_channel_info()

    def _on_breath_error(self, error):
        if self.dlg: self.dlg.Destroy()
        self.announce("Breath Smoothing failed.")
        self.log_area.AppendText(f"Breath Smoothing Error: {error}\n")

    def on_trim_silence(self, event):
        if not self.audio_loaded: return
        self._save_original_if_needed()
        if self.active_track_index == -1:
            wx.MessageBox("No active track selected.", "Error", wx.ICON_ERROR)
            return

        params = {"Threshold (dB)": (-50, -80, -20)}
        with EffectSettingsDialog(self, "Trim Silence Options", params) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                vals = dlg.get_values()
                threshold = vals["Threshold (dB)"]
                
                self.announce("Trimming leading silence...")
                self.push_undo_state()
                
                track = self.track_manager.tracks[self.active_track_index]
                effect = audio_effects.TrimSilence(threshold_db=threshold)
                
                try:
                    new_seg, trim_ms = effect.apply_to_segment(track.audio_segment)
                    if trim_ms > 0:
                        track.audio_segment = new_seg
                        
                        if self.word_alignment:
                            for seg in self.word_alignment.word_segments:
                                seg.start_ms -= trim_ms
                                seg.end_ms -= trim_ms
                            self.word_alignment.update_char_offsets()
                        
                        self._remix_audio()
                        msg = f"Trimmed {trim_ms}ms of silence."
                        self.announce(msg)
                        wx.MessageBox(msg, "Success", wx.ICON_INFORMATION)
                        wx.Bell()
                    else:
                        self.announce("No leading silence detected at this threshold.")
                        wx.MessageBox("No leading silence detected at this threshold.", "Trim Silence", wx.ICON_INFORMATION)
                except Exception as e:
                    wx.MessageBox(f"Error trimming silence: {e}", "Error", wx.ICON_ERROR)

    def on_normalize(self, event):
        """Normalize audio to a target peak level (default -1 dB)."""
        if not self.audio_loaded: return
        self._save_original_if_needed()
        if self.active_track_index == -1:
            wx.MessageBox("No active track selected.", "Error", wx.ICON_ERROR)
            return
        params = {"Target Peak (dB)": (-1, -12, 0)}
        with EffectSettingsDialog(self, "Normalize Options", params) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                target_db = dlg.get_values()["Target Peak (dB)"]
                self.apply_effect(audio_effects.PB_Normalizer(target_db=target_db), f"Normalize ({target_db} dB)")

    def on_denoise(self, event):
        """Apply noise gate to reduce background noise."""
        if not self.audio_loaded: return
        self._save_original_if_needed()
        if self.active_track_index == -1:
            wx.MessageBox("No active track selected.", "Error", wx.ICON_ERROR)
            return
        params = {"Threshold (dB)": (-40, -80, 0)}
        with EffectSettingsDialog(self, "Denoise Options", params) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                threshold_db = dlg.get_values()["Threshold (dB)"]
                self.apply_effect(audio_effects.PB_NoiseGate(threshold_db=threshold_db), f"Denoise ({threshold_db} dB)")

    def on_effect_room(self, e):
        if not self.audio_loaded: return
        self._save_original_if_needed()
        params = {"Sensitivity (0-100)": (50, 0, 100)}
        with EffectSettingsDialog(self, "Room Tone Remover Options", params) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                sens = dlg.get_values()["Sensitivity (0-100)"] / 100.0
                self.apply_effect(audio_effects.RoomToneRemover(sensitivity=sens), "Room Tone Removal")

    def on_effect_compressor(self, e):
        if not self.audio_loaded: return
        self._save_original_if_needed()
        with CompressorPresetDialog(self) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                vals = dlg.get_values()
                eff = audio_effects.Compressor(
                    threshold_db=vals["threshold_db"],
                    ratio=vals["ratio"],
                    attack_ms=vals["attack_ms"],
                    release_ms=vals["release_ms"],
                    makeup_db=vals["makeup_db"],
                )
                self.apply_effect(eff, f"Compression ({dlg.selected_preset if hasattr(dlg, 'selected_preset') else 'Custom'})")

    def on_effect_deesser(self, e):
        if not self.audio_loaded: return
        self._save_original_if_needed()
        params = {"Threshold (dB)": (-20, -60, 0)}
        with EffectSettingsDialog(self, "De-esser Options", params) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                val = dlg.get_values()["Threshold (dB)"]
                self.apply_effect(audio_effects.DeEsser(threshold_db=val), "De-essing")

    def on_effect_equalizer(self, e):
        if not self.audio_loaded: return
        self._save_original_if_needed()
        with EQPresetDialog(self) as dlg:
            if dlg.ShowModal() == wx.ID_OK:
                bands = dlg.get_values()
                eff = audio_effects.Equalizer(bands=bands)
                self.apply_effect(eff, f"Equalizer ({dlg.get_preset_name()})")

    def apply_effect(self, effect_obj, name):
        self.announce(f"Applying {name}...")
        self.dlg = wx.ProgressDialog(name, f"Processing audio with {name}...", 
                                   maximum=100, parent=self, style=wx.PD_APP_MODAL | wx.PD_AUTO_HIDE)
        self.dlg.Pulse()
        
        def worker():
            try:
                track = self.track_manager.tracks[self.active_track_index]
                track.audio_segment = effect_obj.apply(track.audio_segment)
                wx.CallAfter(self._on_effect_success, name)
            except Exception as e:
                wx.CallAfter(self._on_effect_error, name, str(e))

        threading.Thread(target=worker).start()

    def _on_effect_success(self, name):
        if self.dlg: self.dlg.Destroy()
        self.push_undo_state()  # Must be on main thread — push_undo_state calls _update_undo_menu_state
        self._remix_audio()
        msg = f"{name} applied successfully."
        self.announce(msg)
        wx.MessageBox(msg, "Success", wx.ICON_INFORMATION)
        wx.Bell()

    def _on_effect_error(self, name, error):
        if self.dlg: self.dlg.Destroy()
        self.announce(f"{name} failed.")
        self.log_area.AppendText(f"{name} Error: {error}\n")
        wx.MessageBox(f"Error applying {name}: {error}", "Effect Error", wx.ICON_ERROR)

    def set_monitor_volume(self, volume):
        """Set monitor volume from director controls"""
        self.monitor_volume = volume
        self.SetStatusText(f"Director set volume: {int(volume*100)}%")

    # --- RECORDING ---
    def on_toggle_record(self, event):
        if not self.is_recording:
            # Show recording dialog with level monitor
            dlg = RecordingDialog(self, getattr(self, 'input_device_id', None))
            if dlg.ShowModal() == wx.ID_OK:
                try:
                    self.recorder.start()
                    self.is_recording = True
                    self.SetStatusText("Recording... Press Ctrl+R to stop.")
                except Exception as e:
                    wx.MessageBox(str(e), "Recording Error", wx.ICON_ERROR)
            dlg.Destroy()
        else:
            seg = self.recorder.stop()
            self.is_recording = False
            if seg:
                self.on_add_track(name="Recording", audio=seg)
                self.SetStatusText("Recording finished.")
            else:
                self.SetStatusText("Recording failed or was empty.")

    def update_record_time(self, seconds):
        wx.CallAfter(self.SetStatusText, f"Recording: {seconds:.1f}s")

    def on_stop(self, e):
        sd.stop()
        if self.is_recording:
            self.on_toggle_record(None)
        self.SetStatusText("Playback stopped.")

    def on_play_pause(self, e):
        print(f"DEBUG: on_play_pause called. audio_loaded={self.audio_loaded}")
        if not self.audio_loaded:
            self.announce("No audio loaded.")
            return

        if self._playing:
            self.stop_audio()
            self.announce("Paused.")
        else:
            mode_suffix = " (Original)" if self._playback_mode == "original" else ""
            self.start_audio()
            self.announce(f"Playing{mode_suffix} from {self.playhead_ms/1000:.1f} seconds. Press B to toggle.")
            pos = f"{self.playhead_ms/1000:.1f}s"
            self.SetStatusText(f"Playing{mode_suffix}  |  Pos: {pos}  |  Press B to toggle.")

    def start_audio(self):
        if self._playing: return
        
        start_ms = self.playhead_ms
        start_idx = int((start_ms / 1000) * self.sample_rate)
        
        if self.current_samples_int16 is None or len(self.current_samples_int16) == 0:
            self.announce("Playback buffer is empty.")
            return

        if start_idx >= len(self.current_samples_int16):
            self.playhead_ms = 0
            start_idx = 0

        chunk_f32 = self.current_samples_float[start_idx:]
        chunk_i16 = self.current_samples_int16[start_idx:]
        
        peak = np.max(np.abs(chunk_f32))
        print(f"DEBUG: Starting Playback. Engine: {self.audio_engine}, Rate: {self.sample_rate}, Offset: {start_ms}ms, Peak: {peak:.3f}")
        
        if peak < 0.001:
            self.announce("Warning: Starting playback of silence.")

        if self.audio_engine == "sounddevice":
            try:
                # Apply director volume control
                volume_adjusted = chunk_f32 * self.monitor_volume
                sd.play(volume_adjusted, self.sample_rate, 
                        device=getattr(self, 'output_device_id', None))
                self._playing = True
            except Exception as ex:
                print(f"DEBUG: SoundDevice failed: {ex}")
                self.announce(f"SoundDevice failed. Falling back to PyAudio.")
                self.audio_engine = "pyaudio"
                self.start_audio()
        elif self.audio_engine == "custom_asio":
            try:
                if self.asio_manager and self.asio_manager.is_active():
                    # Custom ASIO playback with ultra-low latency
                    volume_adjusted = chunk_f32 * self.monitor_volume
                    
                    def asio_callback(indata, frames):
                        # Return the audio data for playback
                        if len(volume_adjusted) >= frames:
                            return volume_adjusted[:frames]
                        else:
                            # Pad with zeros if not enough data
                            padded = np.zeros((frames, 2), dtype=np.float32)
                            padded[:len(volume_adjusted)] = volume_adjusted
                            return padded
                    
                    self.asio_manager.start_audio(asio_callback)
                    self._playing = True
                else:
                    raise Exception("Custom ASIO not initialized")
            except Exception as ex:
                print(f"DEBUG: Custom ASIO failed: {ex}")
                self.announce(f"Custom ASIO failed. Falling back to SoundDevice.")
                self.audio_engine = "sounddevice"
                self.start_audio() 
        else:
            try:
                self.pa_stream = self.pyaudio_instance.open(
                    format=pyaudio.paInt16,
                    channels=2,
                    rate=self.sample_rate,
                    output=True,
                    output_device_index=getattr(self, 'output_device_id', None)
                )
                self._playing = True
                threading.Thread(target=self._pyaudio_worker, args=(chunk_i16,), daemon=True).start()
            except Exception as ex:
                print(f"DEBUG: PyAudio failed: {ex}")
                self.announce(f"PyAudio failed: {ex}")
                wx.MessageBox(f"Audio Engines failing: {ex}", "Audio Error", wx.ICON_ERROR)

    def _pyaudio_worker(self, data):
        print(f"DEBUG: PyAudio Worker started. Data size: {len(data)} samples.")
        try:
            chunk_size = 1024
            written = 0
            for i in range(0, len(data), chunk_size):
                if not self._playing: break
                chunk = data[i:i+chunk_size].tobytes()
                self.pa_stream.write(chunk)
                written += chunk_size
            
            print(f"DEBUG: PyAudio Worker finished. Samples written: {written}")
            if self._playing:
                self._playing = False
                wx.CallAfter(self.announce, "Playback finished.")
        except Exception as e:
            print(f"DEBUG: PyAudio Worker crashed: {e}")
        finally:
            if hasattr(self, 'pa_stream'):
                try: self.pa_stream.stop_stream()
                except: pass
                try: self.pa_stream.close()
                except: pass

    def stop_audio(self):
        self._playing = False
        if self.audio_engine == "sounddevice":
            sd.stop()
        elif self.audio_engine == "custom_asio":
            if self.asio_manager:
                self.asio_manager.stop_audio()
        # PyAudio worker will close itself when self._playing is False

    def on_stop(self, e):
        self.stop_audio()
        if self.is_recording:
            self.on_toggle_record(None)
        self.announce("Playback stopped.")

    def on_audio_setup(self, event):
        # Advanced Audio Setup Dialog with Level Monitoring
        dlg = wx.Dialog(self, title="Advanced Audio Setup", size=(500, 650))
        dlg.SetName("Advanced audio setup dialog. Choose audio engine, input and output devices, and test them.")
        vbox = wx.BoxSizer(wx.VERTICAL)
        
        # Engine Choice
        engine_label = wx.StaticText(dlg, label="Audio Engine:")
        engine_label.SetName("Audio engine label")
        vbox.Add(engine_label, 0, wx.ALL, 5)
        engine_cb = wx.ComboBox(dlg, choices=["SoundDevice (WASAPI/MME)", "PyAudio (Compatibility)", "Custom ASIO (Ultra-Low Latency)"], style=wx.CB_READONLY)
        engine_cb.SetName("Audio engine selection. Options: SoundDevice WASAPI or MME, PyAudio compatibility, or Custom ASIO for ultra-low latency.")
        engine_cb.SetSelection(0 if self.audio_engine == "sounddevice" else 1)
        vbox.Add(engine_cb, 0, wx.EXPAND | wx.ALL, 5)
        
        # Output Device
        output_label = wx.StaticText(dlg, label="Output Device (Playback):")
        output_label.SetName("Output device label")
        vbox.Add(output_label, 0, wx.ALL, 5)
        output_cb = wx.ComboBox(dlg, style=wx.CB_READONLY)
        output_cb.SetName("Playback output device selection")
        
        # Input Device
        input_label = wx.StaticText(dlg, label="Input Device (Microphone):")
        input_label.SetName("Input device label")
        vbox.Add(input_label, 0, wx.ALL, 5)
        input_cb = wx.ComboBox(dlg, style=wx.CB_READONLY)
        input_cb.SetName("Microphone input device selection")
        
        # Recording Level Monitor
        level_box = wx.StaticBox(dlg, label="Recording Level Monitor")
        level_box.SetName("Recording level monitor group")
        level_sizer = wx.StaticBoxSizer(level_box, wx.VERTICAL)
        
        level_gauge = wx.Gauge(dlg, range=100, style=wx.GA_HORIZONTAL)
        level_gauge.SetName("Microphone level gauge. Shows current input level as a percentage from quiet to loud.")
        level_sizer.Add(level_gauge, 0, wx.EXPAND | wx.ALL, 5)
        
        level_text = wx.StaticText(dlg, label="Level: -∞ dB")
        level_text.SetName("Microphone level in decibels, updating live while the monitor is running")
        level_sizer.Add(level_text, 0, wx.ALL, 5)
        
        monitor_btn = wx.Button(dlg, label="Start Level Monitor")
        monitor_btn.SetName("Toggle the live microphone level monitor. Currently stopped.")
        level_sizer.Add(monitor_btn, 0, wx.ALL, 5)
        
        vbox.Add(level_sizer, 0, wx.EXPAND | wx.ALL, 10)
        
        # Level monitoring state
        monitoring = [False]  # Use list for closure
        monitor_stream = [None]
        
        def populate_devices():
            try:
                engine_sel = engine_cb.GetSelection()
                
                if engine_sel == 0:  # SoundDevice
                    devices = sd.query_devices()
                    
                    # Output devices
                    output_choices = []
                    input_choices = []
                    
                    for i, d in enumerate(devices):
                        if d['max_output_channels'] > 0:
                            output_choices.append(f"{i}: {d['name']}")
                        if d['max_input_channels'] > 0:
                            input_choices.append(f"{i}: {d['name']}")
                    
                    output_cb.SetItems(output_choices)
                    input_cb.SetItems(input_choices)
                    
                elif engine_sel == 1:  # PyAudio
                    output_choices = []
                    input_choices = []
                    try:
                        for i in range(self.pyaudio_instance.get_device_count()):
                            info = self.pyaudio_instance.get_device_info_by_index(i)
                            if info['maxOutputChannels'] > 0:
                                output_choices.append(f"{i}: {info['name']}")
                            if info['maxInputChannels'] > 0:
                                input_choices.append(f"{i}: {info['name']}")
                    except:
                        output_choices = ["PyAudio error - check installation"]
                        input_choices = ["PyAudio error - check installation"]
                        
                    output_cb.SetItems(output_choices)
                    input_cb.SetItems(input_choices)
                    
                else:  # Custom ASIO
                    if self.asio_manager:
                        try:
                            # sd is module-level via safe_import (issue #14);
                            # no need to re-import here. Previously this branch
                            # did `import sounddevice as sd`, which made Python
                            # treat `sd` as local throughout populate_devices()
                            # — so line 2356's sd.query_devices() hit
                            # UnboundLocalError when reached before this branch.
                            devices = sd.query_devices()
                            
                            # Show all devices for ASIO selection
                            output_choices = []
                            input_choices = []
                            
                            for i, d in enumerate(devices):
                                if d['max_output_channels'] > 0:
                                    output_choices.append(f"{i}: {d['name']} (ASIO)")
                                if d['max_input_channels'] > 0:
                                    input_choices.append(f"{i}: {d['name']} (ASIO)")
                            
                            if not output_choices:
                                output_choices = ["No output devices found"]
                            if not input_choices:
                                input_choices = ["No input devices found"]
                                
                            output_cb.SetItems(output_choices)
                            input_cb.SetItems(input_choices)
                        except:
                            output_cb.SetItems(["Custom ASIO device enumeration failed"])
                            input_cb.SetItems(["Custom ASIO device enumeration failed"])
                    else:
                        output_cb.SetItems(["Custom ASIO not available - check installation"])
                        input_cb.SetItems(["Custom ASIO not available - check installation"])
                    
                if output_cb.GetCount() > 0:
                    output_cb.SetSelection(0)
                if input_cb.GetCount() > 0:
                    input_cb.SetSelection(0)
                    
            except Exception as e:
                wx.MessageBox(f"Error enumerating devices: {e}", "Error", wx.ICON_ERROR)
            
        def toggle_level_monitor(e):
            if not monitoring[0]:
                # Start monitoring
                sel = input_cb.GetStringSelection()
                if not sel or "error" in sel.lower() or "requires" in sel.lower():
                    wx.MessageBox("Please select a valid input device first.", "Error", wx.ICON_ERROR)
                    return
                    
                try:
                    input_id = int(sel.split(":")[0])
                    
                    def audio_callback(indata, frames, time, status):
                        try:
                            if status:
                                print(f"Audio callback status: {status}")
                            
                            # Calculate RMS level
                            rms = np.sqrt(np.mean(indata**2))
                            db_level = 20 * np.log10(max(rms, 1e-10))  # Avoid log(0)
                            
                            # Convert to 0-100 scale (-60dB to 0dB)
                            level_percent = max(0, min(100, (db_level + 60) / 60 * 100))
                            
                            wx.CallAfter(update_level_display, level_percent, db_level)
                        except Exception as ex:
                            print(f"Callback error: {ex}")
                    
                    monitor_stream[0] = sd.InputStream(
                        device=input_id,
                        channels=1,
                        samplerate=44100,
                        callback=audio_callback,
                        blocksize=1024
                    )
                    monitor_stream[0].start()
                    
                    monitoring[0] = True
                    monitor_btn.SetLabel("Stop Level Monitor")
                    monitor_btn.SetName("Toggle the live microphone level monitor. Currently running — click to stop.")
                    
                except Exception as ex:
                    wx.MessageBox(f"Failed to start level monitor: {ex}", "Error", wx.ICON_ERROR)
            else:
                # Stop monitoring
                if monitor_stream[0]:
                    try:
                        monitor_stream[0].stop()
                        monitor_stream[0].close()
                    except:
                        pass
                    monitor_stream[0] = None
                    
                monitoring[0] = False
                monitor_btn.SetLabel("Start Level Monitor")
                monitor_btn.SetName("Toggle the live microphone level monitor. Currently stopped.")
                level_gauge.SetValue(0)
                level_text.SetLabel("Level: -∞ dB")
                # v1.3.5: re-call SetName so NVDA re-announces the reset value
                level_text.SetName("Microphone level in decibels, currently minus infinity, updating live while the monitor is running")

        def update_level_display(level_percent, db_level):
            try:
                level_gauge.SetValue(int(level_percent))
                level_text.SetLabel(f"Level: {db_level:.1f} dB")
                # v1.3.5: re-call SetName on every level tick so NVDA re-speaks
                # when focus returns to the level readout.
                level_text.SetName(
                    f"Microphone level in decibels, currently {db_level:.1f}, "
                    "updating live while the monitor is running"
                )
            except:
                pass
        
        populate_devices()
        engine_cb.Bind(wx.EVT_COMBOBOX, lambda e: populate_devices())
        monitor_btn.Bind(wx.EVT_BUTTON, toggle_level_monitor)
        
        vbox.Add(output_cb, 0, wx.EXPAND | wx.ALL, 5)
        vbox.Add(input_cb, 0, wx.EXPAND | wx.ALL, 5)
        
        # Tools
        btn_box = wx.BoxSizer(wx.HORIZONTAL)
        test_out_btn = wx.Button(dlg, label="Test Output")
        test_out_btn.SetName("Play a short test tone through the selected output device to verify playback")
        test_in_btn = wx.Button(dlg, label="Test Input")
        test_in_btn.SetName("Record a two-second test from the selected microphone and play it back on the output device")
        btn_box.Add(test_out_btn, 1, wx.ALL, 5)
        btn_box.Add(test_in_btn, 1, wx.ALL, 5)
        vbox.Add(btn_box, 0, wx.EXPAND)
        
        def test_output(e):
            try:
                self._play_test_tone()
            except Exception as ex:
                wx.MessageBox(f"Output test failed: {ex}", "Error", wx.ICON_ERROR)
            
        def test_input(e):
            sel = input_cb.GetStringSelection()
            if not sel or "error" in sel.lower():
                wx.MessageBox("Please select a valid input device.", "Error", wx.ICON_ERROR)
                return

            try:
                input_id = int(sel.split(":")[0])

                self.SetStatusText("Recording 2-second test from input device...")
                test_data = sd.rec(int(2 * 44100), samplerate=44100, channels=1, device=input_id)
                sd.wait()

                # Confirm the recording isn't silence — a dead mic would
                # otherwise play back 2 seconds of silence and the user
                # would think the output path is broken.
                peak = float(np.max(np.abs(test_data))) if len(test_data) else 0.0
                if peak < 1e-4:
                    self.SetStatusText(
                        "Input test recorded near-silence (peak=%.4f). "
                        "Check that the microphone is connected and unmuted." % peak
                    )
                else:
                    self.SetStatusText(
                        "Input test recorded (peak=%.4f). Playing back on output device..."
                        % peak
                    )

                # Play back on the SELECTED output device, not the system
                # default — otherwise the user hears nothing if their default
                # output is wrong. output_cb is the playback combobox.
                output_sel = output_cb.GetStringSelection()
                output_id = None
                if output_sel and "error" not in output_sel.lower():
                    try:
                        output_id = int(output_sel.split(":")[0])
                    except ValueError:
                        output_id = None
                sd.play(test_data, 44100, device=output_id)
            except Exception as ex:
                wx.MessageBox(f"Microphone test failed: {ex}", "Error", wx.ICON_ERROR)
                
        test_out_btn.Bind(wx.EVT_BUTTON, test_output)
        test_in_btn.Bind(wx.EVT_BUTTON, test_input)
        
        vbox.AddStretchSpacer()
        ok_btn = wx.Button(dlg, wx.ID_OK, label="Apply Settings")
        ok_btn.SetName("Apply the audio engine and device selections and close the dialog")
        vbox.Add(ok_btn, 0, wx.ALIGN_CENTER | wx.ALL, 10)
        
        dlg.SetSizer(vbox)
        
        # Cleanup on dialog close
        def on_close(event):
            if monitor_stream[0]:
                try:
                    monitor_stream[0].stop()
                    monitor_stream[0].close()
                except:
                    pass
            event.Skip()
            
        dlg.Bind(wx.EVT_CLOSE, on_close)
        
        try:
            if dlg.ShowModal() == wx.ID_OK:
                # Stop monitoring before applying settings
                if monitor_stream[0]:
                    try:
                        monitor_stream[0].stop()
                        monitor_stream[0].close()
                    except:
                        pass
                    
                engine_sel = engine_cb.GetSelection()
                if engine_sel == 0:
                    self.audio_engine = "sounddevice"
                elif engine_sel == 1:
                    self.audio_engine = "pyaudio"
                else:
                    self.audio_engine = "custom_asio"
                    # Initialize custom ASIO if selected
                    if self.asio_manager:
                        # Get selected devices
                        output_sel = output_cb.GetStringSelection()
                        input_sel = input_cb.GetStringSelection()
                        
                        output_device_id = None
                        input_device_id = None
                        
                        if output_sel and "not found" not in output_sel.lower() and "failed" not in output_sel.lower():
                            try:
                                output_device_id = int(output_sel.split(":")[0])
                            except:
                                pass
                                
                        if input_sel and "not found" not in input_sel.lower() and "failed" not in input_sel.lower():
                            try:
                                input_device_id = int(input_sel.split(":")[0])
                            except:
                                pass
                        
                        buffer_size = 128  # Ultra-low latency
                        if self.asio_manager.initialize_asio(44100, buffer_size, input_device_id, output_device_id):
                            latency = self.asio_manager.get_latency_ms()
                            wx.MessageBox(
                                f"Custom ASIO initialized successfully!\n\n"
                                f"Input: {input_sel.split(':')[1] if input_sel else 'Default'}\n"
                                f"Output: {output_sel.split(':')[1] if output_sel else 'Default'}\n"
                                f"Latency: {latency:.1f}ms\n"
                                f"Buffer size: {buffer_size} samples\n\n"
                                f"This bypasses WASAPI for minimal latency.",
                                "ASIO Ready", wx.ICON_INFORMATION
                            )
                        else:
                            wx.MessageBox("Failed to initialize Custom ASIO.", "Error", wx.ICON_ERROR)
                            self.audio_engine = "sounddevice"  # Fallback
                
                # Save output device
                output_sel = output_cb.GetStringSelection()
                if output_sel and "error" not in output_sel.lower() and "requires" not in output_sel.lower():
                    try:
                        self.output_device_id = int(output_sel.split(":")[0])
                    except:
                        pass
                        
                # Save input device
                input_sel = input_cb.GetStringSelection()
                if input_sel and "error" not in input_sel.lower() and "requires" not in input_sel.lower():
                    try:
                        self.input_device_id = int(input_sel.split(":")[0])
                        # Update recorder with new input device
                        if hasattr(self, 'recorder'):
                            self.recorder.input_device_id = self.input_device_id
                    except:
                        pass
                        
                self.SetStatusText(f"Audio configured: {self.audio_engine.upper()}")
                
        except Exception as e:
            wx.MessageBox(f"Audio setup error: {e}", "Error", wx.ICON_ERROR)
        finally:
            dlg.Destroy()

    def on_reset_audio(self, event):
        try:
            sd.stop()
            sd.query_devices()
            self.announce("Audio engine reset. Please try playing again.")
        except Exception as e:
            self.announce(f"Reset failed: {e}")

    def on_check_integrity(self, event):
        path = _temp_wav("temp_playback.wav")
        if os.path.exists(path):
            self.announce("Opening mixed audio in system player...")
            webbrowser.open(f"file:///{path}")
        else:
            wx.MessageBox("No temporary mixed audio found. Try loading a track first.", "Error", wx.ICON_ERROR)

    def _play_test_tone(self):
        fs = 44100
        duration = 1.0 # seconds
        f = 440.0 # Hz
        t = np.arange(fs * duration)
        # Create Stereo Tone
        left = np.sin(2 * np.pi * t * f / fs).astype(np.float32)
        right = np.sin(2 * np.pi * t * (f * 1.5) / fs).astype(np.float32)
        samples_f32 = np.column_stack((left, right))
        
        try:
            self.announce(f"Playing stereo test tone ({self.audio_engine})...")
            if self.audio_engine == "sounddevice":
                sd.play(samples_f32, fs, device=getattr(self, 'output_device_id', None))
            else:
                # PyAudio Test
                samples_i16 = (samples_f32 * 32767).astype(np.int16)
                stream = self.pyaudio_instance.open(
                    format=pyaudio.paInt16,
                    channels=2,
                    rate=fs,
                    output=True,
                    output_device_index=getattr(self, 'output_device_id', None)
                )
                stream.write(samples_i16.tobytes())
                stream.stop_stream()
                stream.close()
        except Exception as e:
            wx.MessageBox(f"Test tone failed: {e}", "Error", wx.ICON_ERROR)

    def on_undo(self, e):
        if not self.undo_stack:
            self.announce("Nothing to undo.")
            self.SetStatusText("Nothing to undo.")
            return

        # Push current state to redo
        from copy import deepcopy
        current_state = {
            "tracks_audio": [deepcopy(t.audio_segment) for t in self.track_manager.tracks],
            "alignment": deepcopy(self.word_alignment),
            "transcript": self.workspace.GetValue()
        }
        self.redo_stack.append(current_state)

        # Pop and restore
        state = self.undo_stack.pop()

        # Restore tracks
        for i, audio in enumerate(state["tracks_audio"]):
            if i < len(self.track_manager.tracks):
                self.track_manager.tracks[i].audio_segment = audio

        self.word_alignment = state["alignment"]
        self.workspace.SetValue(state["transcript"])

        self._remix_audio()
        self._refresh_track_list()
        self._update_undo_menu_state()
        undo_count = len(self.undo_stack)
        msg = f"Undone. {undo_count} undo steps remaining."
        self.announce(msg)
        self.SetStatusText(msg)

    def on_redo(self, e):
        if not self.redo_stack:
            self.announce("Nothing to redo.")
            self.SetStatusText("Nothing to redo.")
            return

        # Push current state back to undo
        from copy import deepcopy
        current_state = {
            "tracks_audio": [deepcopy(t.audio_segment) for t in self.track_manager.tracks],
            "alignment": deepcopy(self.word_alignment),
            "transcript": self.workspace.GetValue()
        }
        self.undo_stack.append(current_state)

        # Pop and restore from redo
        state = self.redo_stack.pop()

        for i, audio in enumerate(state["tracks_audio"]):
            if i < len(self.track_manager.tracks):
                self.track_manager.tracks[i].audio_segment = audio

        self.word_alignment = state["alignment"]
        self.workspace.SetValue(state["transcript"])

        self._remix_audio()
        self._refresh_track_list()
        self._update_undo_menu_state()
        redo_count = len(self.redo_stack)
        msg = f"Redone. {redo_count} redo steps remaining."
        self.announce(msg)
        self.SetStatusText(msg)

    def on_vol_up(self, e):
        idx = self.tracks_list.GetSelection()
        if idx != wx.NOT_FOUND:
            self.track_manager.tracks[idx].volume_db += 2.0
            self._remix_audio()
            self.SetStatusText(f"Volume Up: {self.track_manager.tracks[idx].volume_db}dB")

    def on_vol_down(self, e): 
        idx = self.tracks_list.GetSelection()
        if idx != wx.NOT_FOUND:
            self.track_manager.tracks[idx].volume_db -= 2.0
            self._remix_audio()
            self.SetStatusText(f"Volume Down: {self.track_manager.tracks[idx].volume_db}dB")

    # --- PROJECT MANAGEMENT ---
    def on_save_project(self, event):
        with wx.FileDialog(self, "Save Project", defaultDir=self.default_project_dir, 
                           wildcard="SpeechCraft Project (*.scproj)|*.scproj", 
                           style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                # Ensure .scproj extension
                if not path.endswith(".scproj"): path += ".scproj"
                
                success, msg = project_handler.ProjectHandler.save_project(
                    path, self.track_manager, self.workspace.GetValue(), self.word_alignment, self.current_script)
                if success:
                    self.SetStatusText(f"Project saved: {os.path.basename(path)}")
                    wx.MessageBox(msg, "Success", wx.ICON_INFORMATION)
                else:
                    wx.MessageBox(msg, "Error", wx.ICON_ERROR)

    def on_load_project(self, event):
         with wx.FileDialog(self, "Load Project", defaultDir=self.default_project_dir, 
                           wildcard="SpeechCraft Project (*.scproj)|*.scproj", 
                           style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                
                # Unload audio to release locks
                try:
                    import pygame
                    if pygame.mixer.get_init():
                        pygame.mixer.music.unload()
                except ImportError:
                    pass  # pygame not available
                
                success, data = project_handler.ProjectHandler.load_project(path, self.track_manager)
                if success:
                    self.workspace.SetValue(data["transcript"])
                    self.word_alignment = data["alignment"]
                    self.current_script = data["script"]
                    
                    self._refresh_track_list()
                    self._remix_audio()
                    
                    self.SetStatusText(f"Loaded project: {os.path.basename(path)}")
                    self.log_area.AppendText(f"Project loaded: {path}\n")
                    wx.Bell()
                else:
                    wx.MessageBox(data, "Error", wx.ICON_ERROR)

    def on_export_audio(self, event):
            wildcard = (
                "WAV Audio (*.wav)|*.wav"
                "|MP3 Audio (*.mp3)|*.mp3"
                "|M4A Audio (*.m4a)|*.m4a"
            )
            with wx.FileDialog(self, "Export Audio", defaultDir=os.path.expanduser("~/Music"),
                               wildcard=wildcard,
                               style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as fd:
                if fd.ShowModal() == wx.ID_OK:
                    path = fd.GetPath()
                    ext = os.path.splitext(path)[1].lower().lstrip(".")
                    fmt = ext if ext in ("wav", "mp3", "m4a") else "wav"

                    success, msg = project_handler.ProjectHandler.export_mixdown(path, self.track_manager, fmt)
                    if success:
                         self.SetStatusText(f"Exported to {path}")
                         wx.MessageBox(msg, "Success", wx.ICON_INFORMATION)
                    else:
                         wx.MessageBox(msg, "Error", wx.ICON_ERROR)

    def on_export_presets(self, event):
        """Export custom presets to a JSON file."""
        with wx.FileDialog(
            self,
            "Export Presets",
            defaultDir=os.path.expanduser("~/Documents"),
            wildcard="SpeechCraft Presets (*.scpresets)|*.scpresets",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        ) as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                # Ensure extension
                if not path.lower().endswith(".scpresets"):
                    path += ".scpresets"

                eq, comp, breath = preset_manager.load_custom_presets()
                if not eq and not comp and not breath:
                    wx.MessageBox(
                        "No custom presets to export. Save some presets first using the effect dialogs.",
                        "Nothing to Export",
                        wx.ICON_INFORMATION,
                    )
                    return

                if preset_manager.export_presets_to_file(path, eq, comp, breath):
                    self.announce(f"Exported {len(eq) + len(comp) + len(breath)} presets to {path}")
                    wx.MessageBox(
                        f"Exported presets to:\n{path}",
                        "Export Successful",
                        wx.ICON_INFORMATION,
                    )

    def on_import_presets(self, event):
        """Import presets from a JSON file."""
        with wx.FileDialog(
            self,
            "Import Presets",
            defaultDir=os.path.expanduser("~/Documents"),
            wildcard="SpeechCraft Presets (*.scpresets)|*.scpresets|All Files (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        ) as fd:
            if fd.ShowModal() == wx.ID_OK:
                path = fd.GetPath()
                result = preset_manager.import_presets_from_file(path)
                if result is not None:
                    eq, comp, breath = result
                    total = len(eq) + len(comp) + len(breath)
                    self.announce(f"Imported {total} presets from {path}")
                    wx.MessageBox(
                        f"Imported presets from:\n{path}\n\n"
                        f"EQ presets: {len(eq)}\n"
                        f"Compressor presets: {len(comp)}\n"
                        f"Breath smoothing presets: {len(breath)}\n\n"
                        "Restart the app or open an effect dialog to see the new presets.",
                        "Import Successful",
                        wx.ICON_INFORMATION,
                    )

    def on_batch_process(self, event):
        """Open the batch processing dialog."""
        dlg = BatchProcessDialog(self)
        dlg.ShowModal()
        dlg.Destroy()

    def on_auto_ducker(self, event):
        # Interactive Ducker
        if not self.audio_loaded: return
        self._save_original_if_needed()
        tracks = self.track_manager.tracks
        choices = [t.name for t in tracks]
        if not choices:
             wx.MessageBox("No tracks available.", "Error", wx.ICON_ERROR)
             return
             
        dlg = wx.SingleChoiceDialog(self, 
            "Select the Voice (Leader) Track.\nAll other tracks will be ducked (volume lowered) when this track has audio.", 
            "Auto-Ducker", choices)
            
        if dlg.ShowModal() == wx.ID_OK:
            self.push_undo_state()  # Save state before destructive ducking
            selection_idx = dlg.GetSelection()
            voice_track = tracks[selection_idx]
            
            # 1. Update Track Type for Auto-Ducker Logic
            # The logic in audio_tracks.py relies on TrackType.VOICE
            # Unset VOICE from others to be safe
            for t in tracks:
                if t.track_type == audio_tracks.TrackType.VOICE:
                     t.track_type = audio_tracks.TrackType.MUSIC # Default fallback
            
            voice_track.track_type = audio_tracks.TrackType.VOICE
            
            # 2. Run Ducker
            msg = self.track_manager.apply_auto_ducking(reduction_db=-12.0)
            
            self._remix_audio()
            self.SetStatusText(msg)
            wx.MessageBox(msg, "Auto-Ducker Result", wx.ICON_INFORMATION)

        dlg.Destroy()

    # --- Auto-update -------------------------------------------------------
    # Imported lazily here so the main module imports stay light. The dialog
    # modules themselves are wx-only and live under dialogs/.

    _SKIPPED_VERSIONS_KEY = "skipped_versions"
    _AUTO_CHECK_KEY = "auto_check_updates"
    _AUTO_CHECK_DEFAULT = True

    def _load_prefs_for_update(self):
        """Read the user prefs dict. Wrapper around prefs.load_prefs."""
        from prefs import load_prefs
        return load_prefs()

    def _save_prefs_for_update(self, prefs):
        """Write the user prefs dict. Wrapper around prefs.save_prefs."""
        from prefs import save_prefs
        save_prefs(prefs=prefs)

    def _is_auto_check_enabled(self):
        prefs = self._load_prefs_for_update()
        return bool(prefs.get(self._AUTO_CHECK_KEY, self._AUTO_CHECK_DEFAULT))

    def _is_version_skipped(self, version):
        prefs = self._load_prefs_for_update()
        return version in (prefs.get(self._SKIPPED_VERSIONS_KEY) or [])

    def _mark_version_skipped(self, version):
        prefs = self._load_prefs_for_update()
        skipped = list(prefs.get(self._SKIPPED_VERSIONS_KEY, []))
        if version not in skipped:
            skipped.append(version)
        prefs[self._SKIPPED_VERSIONS_KEY] = skipped
        self._save_prefs_for_update(prefs)

    def on_check_updates(self, event=None):
        """Help -> Check for updates - manual GitHub release check."""
        self._start_update_check(manual=True)

    def schedule_launch_update_check(self):
        """Kick off a background update check shortly after launch."""
        if not self._is_auto_check_enabled():
            return
        wx.CallLater(2000, lambda: self._start_update_check(manual=False))

    def _start_update_check(self, *, manual):
        from updater import fetch_latest_release, UpdateCheckError
        import threading
        import time
        self.SetStatusText("Checking for updates...")
        log_path = os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
            "SpeechCraft",
            "update.log",
        )

        def _ulog(msg: str) -> None:
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            except Exception:
                pass

        _ulog(f"_start_update_check manual={manual} current=v{__version__}")
        def _worker():
            try:
                info = fetch_latest_release()
                _ulog(f"fetch_latest_release OK version={info.version}")
            except UpdateCheckError as exc:
                _ulog(f"fetch_latest_release UpdateCheckError: {exc}")
                wx.CallAfter(self._on_update_check_failed, str(exc), manual)
                return
            except Exception as exc:
                import traceback
                _ulog(f"fetch_latest_release exception:\n{traceback.format_exc()}")
                wx.CallAfter(self._on_update_check_failed, f"Unexpected error: {exc}", manual)
                return
            wx.CallAfter(self._on_update_check_ok, info, manual)
        threading.Thread(target=_worker, daemon=True).start()

    def _on_update_check_ok(self, info, manual):
        if not info.is_newer_than(__version__):
            self.SetStatusText(f"You are up to date (v{__version__})")
            if manual:
                from dialogs.update_dialog import UpdatePromptDialog
                dlg = UpdatePromptDialog(self, current_version=__version__, update_info=info)
                try:
                    dlg.ShowModal()
                finally:
                    dlg.Destroy()
            return
        if self._is_version_skipped(info.version):
            self.SetStatusText(f"Skipping v{info.version} (per your preference)")
            return
        from dialogs.update_dialog import UpdatePromptDialog
        dlg = UpdatePromptDialog(self, current_version=__version__, update_info=info)
        try:
            result = dlg.ShowModal()
        finally:
            dlg.Destroy()
        if result != wx.ID_OK:
            return
        choice = dlg.get_choice()
        if choice == "skip":
            self._mark_version_skipped(info.version)
            self.SetStatusText(f"Will not remind about v{info.version} again")
            return
        if choice == "remind":
            self.SetStatusText("Will check again next launch")
            return
        self._run_update_download(info)

    def _on_update_check_failed(self, message, manual):
        self.SetStatusText("Update check failed")
        if not manual:
            return
        wx.MessageBox(
            f"Could not check for updates.\n\n{message}",
            "Update Check Failed", wx.ICON_WARNING,
        )

    def _no_installer_message(self, info) -> str:
        """Human-readable explanation of why the update can't proceed.

        A release with no SpeechCraft installer asset is a release-ops
        gap (the EXE wasn't uploaded to the GitHub release), not a
        user error. The message points at the fix and at the release
        page so the user can still download manually.
        """
        return (
            f"Release v{info.version} doesn't include a downloadable "
            "installer.\n\n"
            "This usually means the installer wasn't uploaded to the "
            "GitHub release. You can still download it manually from:\n"
            "https://github.com/trasles16-ux/speechcraft-audio/releases"
        )

    def _run_update_download(self, info):
        from updater import (
            UpdateCheckError,
            download_with_progress,
            fetch_expected_sha256,
            installer_staging_path,
            verify_asset_sha256,
        )
        import threading
        import time
        installer = info.find_installer()
        if installer is None:
            wx.MessageBox(
                self._no_installer_message(info),
                "Update Error", wx.ICON_ERROR,
            )
            return
        dest_path = installer_staging_path(info.version)

        # v1.3.5: ShowModal so NVDA focus transfers to the progress
        # dialog when it appears (non-modal Show() leaves focus on the
        # parent frame — screen readers announce nothing for the dialog).
        # ShowModal also runs a nested event loop, so worker CallAfter
        # posts still flow into the dialog for byte-level updates.
        from dialogs.download_progress_dialog import DownloadProgressDialog
        progress_dlg = DownloadProgressDialog(
            self, file_name=installer.name,
            total_bytes=installer.size_bytes or 1,
        )

        # File logger — PyInstaller builds with console=False, so
        # print(..., file=sys.stderr) is invisible. The log gives us a
        # trail to diagnose silent update failures (the user's reported
        # "NVDA says unknown, then nothing happens" symptom).
        log_path = os.path.join(
            os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
            "SpeechCraft",
            "update.log",
        )

        def _ulog(msg: str) -> None:
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            except Exception:
                pass

        _ulog(f"_run_update_download START url={installer.url} dest={dest_path}")

        # Worker → main-thread state. Held in a dict so the closures in
        # _worker can write without the enclosing scope complaint.
        result: dict[str, "UpdateCheckError | None | bool"] = {
            "ok": False,
            "err": None,
        }

        def _worker():
            _ulog("worker thread started")
            # Wrap the entire body so non-UpdateCheckError exceptions don't
            # vanish into wx's event loop — which is what produced the
            # "clicked Update, nothing happened" symptom on Tracy's machine.
            try:
                _ulog(f"calling download_with_progress url={installer.url}")
                try:
                    download_with_progress(
                        installer.url, dest_path,
                        progress_cb=lambda d, t, s: wx.CallAfter(
                            progress_dlg.update, s, d, t
                        ),
                        cancel_check=progress_dlg.is_cancelled,
                    )
                    _ulog("download_with_progress returned (success)")
                except UpdateCheckError as exc:
                    _ulog(f"download_with_progress raised UpdateCheckError: {exc}")
                    result["err"] = exc
                    wx.CallAfter(progress_dlg.EndModal, wx.ID_CANCEL)
                    return
                expected = installer.sha256
                if expected is None:
                    expected = fetch_expected_sha256(
                        digest_url=installer.url + ".sha256",
                        asset_name=installer.name,
                    )
                _ulog(f"verifying sha256 expected={expected}")
                if expected is not None and not verify_asset_sha256(dest_path, expected):
                    try:
                        os.unlink(dest_path)
                    except OSError:
                        pass
                    _ulog("checksum mismatch")
                    result["err"] = UpdateCheckError(
                        "Installer checksum did not match. The download was discarded."
                    )
                    wx.CallAfter(progress_dlg.EndModal, wx.ID_CANCEL)
                    return
                _ulog("checksum ok, signalling success")
                result["ok"] = True
                wx.CallAfter(progress_dlg.EndModal, wx.ID_OK)
            except Exception as exc:
                import traceback
                tb = traceback.format_exc()
                _ulog(f"WORKER EXCEPTION:\n{tb}")
                result["err"] = UpdateCheckError(f"Unexpected error: {exc}")
                wx.CallAfter(progress_dlg.EndModal, wx.ID_CANCEL)

        threading.Thread(target=_worker, daemon=True).start()
        _ulog(f"calling ShowModal — dialog name={progress_dlg.GetName()!r} title={progress_dlg.GetTitle()!r}")
        rc = progress_dlg.ShowModal()
        _ulog(f"ShowModal returned rc={rc} ok={result['ok']} err={result['err']}")
        progress_dlg.Destroy()

        if not result["ok"]:
            self._on_download_failed(
                str(result["err"]) if result["err"] else "Download cancelled."
            )
            return
        self._on_download_verified(dest_path, info)

    def _on_download_failed(self, message):
        self.SetStatusText("Update download failed")
        wx.MessageBox(
            f"Could not download the update.\n\n{message}",
            "Update Failed", wx.ICON_ERROR,
        )

    def _on_download_verified(self, dest_path, info):
        from updater import launch_installer, UpdateCheckError
        confirm = wx.MessageDialog(
            self,
            (
                f"SpeechCraft {info.version} is ready to install.\n\n"
                f"Installer: {dest_path}\n\n"
                f"SpeechCraft will close and the installer will run. Continue?"
            ),
            "Ready to install update",
            wx.YES_NO | wx.ICON_QUESTION,
        )
        choice = confirm.ShowModal()
        confirm.Destroy()
        if choice != wx.ID_YES:
            self.SetStatusText("Update cancelled; installer still downloaded")
            return
        # Pre-launch hint: the installer is spawned detached. SmartScreen
        # or UAC can put up a blocking dialog outside the foreground session
        # which would otherwise look like "Update silently failed".
        # The dialog below gives the user a chance to see it.
        wx.MessageBox(
            f"SpeechCraft is about to close so the v{info.version} "
            "installer can run. It should appear in a few seconds. If "
            "you don't see it, check the taskbar or right-click it for "
            "'Run as administrator'.",
            "Installer starting",
            wx.ICON_INFORMATION,
        )
        try:
            launch_installer(dest_path)
        except UpdateCheckError as exc:
            wx.MessageBox(
                f"Could not start the installer.\n\n{exc}",
                "Update Failed", wx.ICON_ERROR,
            )
            return
        self.SetStatusText(f"Installing v{info.version}...")
        wx.CallLater(500, self._quit_for_update)

    def _quit_for_update(self):
        # os._exit(0) skips interpreter shutdown and tears down active
        # sounddevice / pyaudio streams mid-operation, which on Windows
        # surfaces as STATUS_INVALID_PARAMETER (exit code -22) when the
        # spawned installer tries to take over. wx.Exit() flushes the
        # event loop cleanly before exiting.
        try:
            self.Close(force=True)
        except Exception:
            pass
        wx.CallLater(2000, wx.Exit)


def main(splash=None):
    """Launch the main SpeechCraft window.

    Parameters
    ----------
    splash : Splash | None
        Optional Splash window shown during startup. If provided, we'll
        update each milestone as the main frame initialises and close
        the splash just before MainLoop() runs. If None, no splash was
        available (e.g. running headless) and we proceed directly.
    """
    app = wx.App()

    if splash is not None:
        # Mark the FFmpeg step. setup_ffmpeg() already ran at import
        # time (so AudioSegment was configured), but we re-run to get
        # a message string for the splash. The second call is cheap
        # because AudioSegment.<field> assignments are idempotent.
        try:
            ffmpeg_ok, ffmpeg_msg = setup_ffmpeg()
            splash.update(
                "Checking FFmpeg",
                ffmpeg_msg,
            )
        except Exception:
            splash.update("Checking FFmpeg", "Skipped")

        # Piper TTS check.
        try:
            from piper_tts_engine import PiperTTSEngine  # noqa: F401
            piper_path = _find_piper()
            if piper_path:
                splash.update(
                    "Checking Piper TTS",
                    f"Found Piper at {piper_path}",
                )
            else:
                splash.update(
                    "Checking Piper TTS",
                    "Piper.exe not found - TTS still works via Edge",
                )
        except Exception:
            splash.update("Checking Piper TTS", "Skipped")

        splash.update("Loading effects presets", "Built-in presets ready")
        splash.update("Loading recent projects", "Workspace ready")

    def _progress(step_name: str, status: str = "") -> None:
        """Called from SpeechCraftFrame.__init__ to update the splash.

        Lifecycle: this callback fires from inside the frame
        constructor, so it must be safe against a None splash. When
        splash is None the callback is a no-op so production code that
        built without a splash doesn't need to special-case it.
        """
        if splash is not None:
            splash.update(step_name, status)

    _progress("Preparing workspace", "Building the main window…")

    # Build the frame under the splash so the user sees progress
    # instead of an apparent freeze.
    frame = SpeechCraftFrame(progress=_progress)

    if splash is not None:
        # Frame is built. Close the splash before MainLoop so the user
        # sees the splash go away at the same instant the main
        # window appears — no flash of empty screen between.
        splash.close()

    frame.Show()
    # Force a refresh before MainLoop so the window paints at least
    # one frame even on machines where MainLoop is slow to enter.
    frame.Update()
    # Kick off a background update check shortly after launch. The
    # dialog only appears if a newer version exists; failures are
    # silent. Disable by setting "auto_check_updates": false in
    # setup.json.
    frame.schedule_launch_update_check()
    app.MainLoop()
    return 0


def _find_piper() -> str | None:
    """Return path to piper.exe or None.

    Mirrors the lookup in piper_tts_engine for the splash.
    """
    import shutil
    piper_path = shutil.which("piper")
    if piper_path:
        return piper_path
    here = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.join(here, "piper.exe")
    return candidate if os.path.exists(candidate) else None


if __name__ == "__main__":
    main()