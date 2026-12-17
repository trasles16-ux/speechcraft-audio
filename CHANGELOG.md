# Changelog

All notable changes to SpeechCraft Audio are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to [Semantic Versioning](https://semver.org/) as far as a single-developer desktop app can.

## [Unreleased]

### Added
- **Studio Recording shows the line to read, on the screen and on a Braille display.** The line has the keyboard focus while recording, so NVDA or JAWS shows it and the display's own keys pan through it. It changes by itself when a line is finished, and starts with "Redo" when a line is to be read again.
- **Redo brings back the line just finished**, if the next one hasn't been started. Before, it only restarted the line on show. "redo" is now a redo word as well as "oops", and you can list your own.
- **Next Line (Ctrl+N)** keeps a line as it is and goes on, for when speech recognition doesn't recognise it. Signal Redo has a key too: Ctrl+R.

- **Studio Recording cuts each line down to your last reading of it.** Hesitation, breaths, key presses and failed attempts before the line go, even when the redo word wasn't heard, and a pause of more than a second inside the line becomes 0.6 seconds. It listens again to check that the whole line is still there; if not, nothing is cut from the start. This happens while you read the next line.
- **The uncut recordings are kept** in `Documents\SpeechCraft Studio Takes`, in a folder for each session. The session report gives the folder, and says how much was left out of each line.

- **Studio Recording carries on where you stopped.** Every finished line is saved as you go, so closing SpeechCraft, pressing Cancel or a crash doesn't lose it. Open the same script again and Studio Recording offers to carry on at the first line that isn't recorded yet, or to start again in a new folder. It still works when lines were added to the script; a line whose words changed is recorded again.
- **Start at any line**, also to record one again later. The old recording stays until the new one is finished. After each line it skips lines that are already recorded, which can be switched off.
- **A line that's too long for its gap is mentioned straight away**, in front of the next line on the screen and Braille display: "5 is 1.2 s too long", or "5 runs 0.8 s into the next" when it talks over the next line. Redo then brings it back, if the next line hasn't been started. "Start at line" and the session report name these lines too.
- **Speed up lines that are slightly too long**, a checkbox that's off at first. A line that fits when it's up to 10 percent faster is speeded up in the film, at the same pitch. The recording itself isn't changed, so it can be switched off again.
- Studio Recording asks first when it would replace other tracks in the editor, or changes you made to the last recording.

### Removed
- `braille_support.py`. Its way of sending text to a Braille display failed every time, while reporting that a display was connected.

### Security
- **The voice actor monitor needs a pairing code.** The director's computer used to send the script and the live transcription to any computer on the same network that connected. Choosing "Network monitor" now shows a six-digit code, new each time, next to the address; both stay readable in the Studio Recording window. Nothing is sent until the voice actor's program has proved it knows the code. The code itself never crosses the network, and five wrong codes from one computer mean a minute's wait. The updates aren't encrypted, so use a network you trust for a confidential script. **Voice actors need the new `voice_actor_client.py`.**
- The studio recorder no longer opens a second, unprotected connection of its own on the same port. It did so in every session, even without a monitor.

### Changed
- **Studio Recording records at 48 kHz** instead of 16 kHz, which cut off everything above 8 kHz and sounded dull. A microphone that can't do 48 kHz is recorded at its own rate, and the session report gives the rate used. Speech recognition gets a separate 16 kHz copy.

### Fixed
- **Studio Recording froze after each line of a long script**, for about a minute per line by line 100. The recording so far now goes to the editor when you press Play or finish, instead of after every line, and is put together in one go.
- **"Oops" and the other redo words are recognised more often.** The speech recognition tends to leave such words out; it's now given an example. One that gets written onto the end of spelled-out letters ("T-L-A-Oops") counts too.
- A line with a few failed attempts before it is recognised as finished, instead of waiting for Next Line.
- **Excel scripts with video timecodes loaded as "0 lines".** Times that end in frames (`00:00:05:25`) are understood, with the frame rate worked out from the script. Headings may be on any of the first 20 rows, and a sheet without headings works too.
- A workbook with several scripts asks which sheet to use.
- A script that can't be read says so, and why, instead of loading nothing. Rows that had to be left out are listed in the log.
- **Subtitle (`.srt`) scripts couldn't be opened at all.**
- **A project couldn't be saved once a script was loaded**, and a script is now usable again when the project is reopened.
- The installer now includes what's needed to read Excel scripts.
- **Studio Recording lost the audio it recorded.** The recorder emptied its sound every second, before anything was saved, and compared each second on its own with the whole script line, so a finished line was saved silent and a longer line was never recognised. Each line is now one continuous take, kept until it's saved, and checked as a whole at every pause.
  - Stopping part-way through a line keeps that recording, and the session report says which line to listen to.
  - A line that's longer than its gap is no longer cut off. The report says by how much it's too long.
  - After a redo, the next attempt is no longer partly thrown away. Saying the redo word keeps what's said straight after it.
  - A microphone that can't be opened is reported at once, instead of a session that records nothing. If speech recognition fails, the window says so and the recording is kept.
  - Cancelling the window lets go of the microphone. Recordings are no longer left behind in the Temp folder.
- **The voice actor monitor never received an update.** The studio window crashed on a text box that doesn't exist before it sent anything on; the live transcription and second monitor had the same problem. The first line is now sent as soon as recording starts, and the monitor shows the line to read next rather than the one just finished.
- **Finishing a studio session crashed**, because the session report was defined where nothing could reach it.
- Closing the Studio Recording window now closes the voice actor's connection and second-monitor window. Both used to stay open until SpeechCraft was closed.

## [1.3.9] — 2026-09-29

### Fixed
- **Piper TTS "unable to synthesize": the executable was downloaded without its runtime.** The piper Windows release zip is not just `piper.exe` — it bundles `espeak-ng.dll`, `onnxruntime.dll`, `piper_phonemize.dll`, `libtashkeel_model.ort` and the entire `espeak-ng-data` directory (~140 phoneme dictionaries and language-definition files) that the exe loads at startup. v1.3.8 extracted only `piper.exe`, so the download "succeeded", the state file recorded Piper as ready, and synthesis then died with Windows loader error 0xC0000135 (DLL not found) — reported as "unable to synthesize" (found live 2026-09-29). Extraction now unpacks the WHOLE zip tree (stripping the repeated `piper/` top-level folder, zip-slip guarded, temp-and-swap as in v1.3.8) into the asset directory, records every extracted file in `feature_state.json` (forward-slash keys) so `is_ready()` can detect an incomplete install, and `PiperTTSEngine._find_piper` additionally requires `espeak-ng.dll` + `espeak-ng-data` beside the exe before it will use it. **Upgrading installs self-heal**: the stale v1.3.8 state (ready with only `piper.exe`) no longer counts as ready, so the first attempt to use Piper — or the wizard's Download page — offers the re-download and replaces the broken exe with the full runtime; no SpeechCraft reinstall needed.
- A zip that no longer contains the expected entry (upstream re-layout) now fails the asset with a clear "zip did not contain piper/piper.exe" error instead of recording a ready-but-empty install.
- **Wizard Download page could not be found on v1.3.8 installs** because the state file claimed every asset was ready, so the page rendered its empty "everything you chose is ready" state with no controls at all. With the self-heal above, the page again shows the Piper re-download row on affected installs; on healthy installs the empty state keeps the v1.3.8 NVDA announcement.

### Fixed
- **Piper TTS could never install its executable** (found live on the first v1.3.7 install). The wizard downloaded all three model assets fine, but the 22 MB `piper_windows_amd64.zip` failed with `Unexpected error: name 'os' is not defined` and left a 0-byte `piper.exe` behind. Four defects stacked up: (1) `_extract_from_zip`'s truncation handler used `os.unlink`/`os.path` but `feature_manager.py` never imported `os`, so the friendly-truncation path itself crashed with a `NameError`; (2) the v1.3.7 refactor **skipped SHA-256 verification for zip assets** — the hardcoded piper.zip SHA from v1.3.6.2 was never consulted, so a truncated zip reached extraction; (3) extraction wrote its output **in place over the zip it was reading** (both are named `piper.exe` in the same directory), truncating the input mid-read — `EOFError` on every attempt, the original v1.3.6.2 "Piper EOFError" bug returning through a new door; (4) `PiperTTSEngine._find_piper` treated a 0-byte `piper.exe` as installed. Extraction now writes to a temp file and swaps after the zip is closed (and when the extracted file IS the zip, the swap replaces it safely), the SHA is verified before extraction with fresh re-download retries (bounded by the updater's retry constants), the truncation handler cleans up the temp copy, and the engine ignores empty executables. Ten new regression tests (`tests/test_v138_piper_zip_fix.py`) reproduce each layer.
- **Empty Download page was a focus dead-end**. With everything already downloaded, the page has no interactive controls; focus landed nowhere and NVDA announced nothing, which read as an accessibility regression. Landing on a control-free page now says why: "No controls on this page. Everything you selected is already downloaded and ready. Use the Back and Next buttons at the bottom of the window."

### Removed
- Stale local `dist` installers (the superseded pre-release local build was corrupt on disk and failed NSIS's integrity check when run manually).

## [1.3.7] — 2026-09-25

### Fixed
- **The wizard's Download page works now**. Four defects made the "I can't find the button to start the download" experience: (1) the wizard handed `setup.json` to the Download page as its asset-state file instead of `feature_state.json`, so the wizard disagreed with every engine about what was already installed; (2) downloads went to three different folders depending on which path triggered them — the wizard wrote `PREFS_DIR/models`, the engines read `PREFS_DIR/feature_assets`, and the lazy-install prompt downloaded into the process's current working directory (inside `C:\Program Files` on installed copies, where a non-admin app cannot write); (3) page-entry focus landed on a `wx.StaticText` heading, which wxMSW accepts as a no-op, so screen readers announced nothing on page change and the page sounded empty; (4) fixed-height pages clipped the per-row Download buttons below the visible area with no scrolling. The pipeline is now unified on `feature_manager.ASSETS_ROOT` (`%APPDATA%\SpeechCraft\feature_assets`, which the uninstaller already removed), the wizard reads the real state file, focus lands on the first interactive control, and pages scroll.
- **NSIS installer could not compile**. `VIProductVersion "1.3.6.2.0"` has five segments; makensis requires exactly four. The version now arrives as a `/DAPP_VERSION` define (parsed from `audio_editor.__version__`, the single source of truth) and the fourth segment is appended by the script.
- **Installer output path was hardcoded to `C:/Users/trace/...`**, which could never work on CI or any other machine. Output now goes to `/DOUT_DIR` (default `..\dist`), and the installer reads both the EXE and the ReadMe from `/DSTAGING` — the v1.3.6 script ignored the staging argument `build_all.py` was already passing and reached into its working directory instead.
- **Setup wizard announcements on page change**. Page changes are now raised as UIA notifications (new `a11y_notify.py`, Windows 10 1703+, no new dependencies) because NVDA does not read status bars inside dialogs — the v1.3.6 wizard's only announcement channel was exactly that. Download start/finish/failure are announced the same way, with the feature's human-readable name.
- **Download rows announced with real names** ("Download English (Great Britain) — Cori, female, medium quality (60 MB)") instead of internal keys ("Download piper_tts/en_GB.cori"). Row status labels and the Editing/TTS page status rows update to "Ready" the moment a download finishes.

### Changed
- **Installer smoke gate in CI** (new `scripts/installer_smoke.py`). Every push/PR build and every release now silently installs the freshly built Setup.exe (`/S`), verifies the Program Files payload (EXE size, ReadMe, uninstaller), the Add/Remove Programs registry keys (both WOW64 views — the 32-bit NSIS binary's HKLM writes land in the 32-bit view), the Setup.exe version resource against `__version__`, the Start Menu shortcuts — then silently uninstalls and verifies the install dir, registry keys, Start Menu folder, and `%APPDATA%\SpeechCraft\feature_assets` are all removed. Runs before release artifacts are attached, so a broken installer can never ship. Failure uploads `build/installer-smoke/` logs as a workflow artifact. Writing the script caught three live gotchas, each fixed: NSIS's `/D=` switch must be passed unquoted even with spaces (quoted → silent exit 2); a running uninstaller must be invoked **without** `_?=` or it cannot delete itself and the install dir survives; and NSIS silent installs always require an elevated context even without `RequestExecutionLevel admin` (the script now fails with a clean message instead of a traceback). The uninstaller (and now the installer's upgrade path) also sweep the v1.3.6.1 CWD-download debris (`piper_tts\`, `models\`, stray `piper.exe`) that kept the install dir alive after "uninstall" — verified on this machine, which still carries 500+ MB of it; feature assets are self-healing after the sweep (`is_ready` fails and the lazy-install prompt re-downloads to the correct location).
- **Tag-driven release workflow**. Pushing a `v*` tag now runs the test suite, builds the EXE, compiles the NSIS installer with the vendored NSIS 3.10, verifies the tag matches `__version__`, writes SHA-256 checksums, and attaches both EXEs + checksums to the GitHub Release. The previous workflow was manual-only, carried dead `release:`-trigger code, and never built the Setup.exe at all. `build.yml` now compiles the installer on every push/PR so installer regressions fail CI before they reach a tag.
- **`build_all.py`** parses the version from `audio_editor.py`, stages `installer/ReadMe.txt` into the staging dir, passes `/DAPP_VERSION` + `/DOUT_DIR`, and fails early if staging is incomplete.
- Version is defined once (`audio_editor.__version__`); `tests/test_version_consistency.py` fails the build if any copy drifts again.

## [1.3.6] — 2026-09-23

### Changed
- **Single-EXE install**. Dropped the Core / Full edition split. The NSIS installer now ships **one** `SpeechCraft_Studio.exe` that bundles every Python dep (pedalboard, librosa, scipy, faster_whisper, torch) but no model files. The installer's Welcome page no longer asks the user to pick an edition.
- **In-app wizard drives feature selection**. The setup wizard (Help → Personalise SpeechCraft…) is now the single source of truth for which features are enabled. Model files (Piper voices, Whisper model, piper.exe) are downloaded on first use via the wizard's Download page. SHA-256 verified.
- **`SpeechCraft_Studio_Core.spec`** removed. The Core / Full branch of `build_all.py` removed; only one EXE is built now.
- **`PreferredBundle.txt`** sidecar no longer written by the installer (no edition to record). Existing v1.3.x sidecars still get ingested by `prefs.merge_installer_edition` as a no-op.

### Fixed
- **NSIS installer bug**: the v1.3.4 BundlePage defaulted to "Core" so users who clicked Next without explicitly clicking Full silently got Core installed. v1.3.6 has no BundlePage.
- **Updater NVDA silence** (`audio_editor.py:_run_update_download`): v1.3.5's non-modal `Show()` left focus on the parent frame so screen readers announced nothing for the dialog. v1.3.6 uses `ShowModal()` so focus transfers and the live-region label is announced as state transitions.
- **Updater file log** (`%LOCALAPPDATA%\SpeechCraft\update.log`): every step in the check + download flow now writes to this file because `console=False` makes stderr invisible in the bundled EXE.
- **Updater rate-limit error** (`updater.py:fetch_latest_release`): HTTP 403 from GitHub now produces a clear "rate-limited, try again in an hour" message instead of a generic HTTP error.

### Removed
- **`SpeechCraft_Studio_Core.exe`** — no longer built or installed.
- **`installer/ReadMe_Core.txt`**, **`installer/ReadMe_Full.txt`** — replaced by a single `installer/ReadMe.txt` that doesn't mention editions.
- **`installer/speechcraft_setup.nsi:BundlePage_Create`** and **`BundlePage_Leave`** — the Core / Full radio choice page is gone.

## [1.3.5] — 2026-09-23

### Added
- **Reliable update downloads**. `updater.download_with_progress` now sends `Accept: application/octet-stream,*/*` and `Accept-Encoding: identity` so the GitHub CDN doesn't return HTML when the request looks browser-less, and Content-Length never drifts because of transparent gzip. Timeouts are split (30 s connect, 120 s per-chunk read) so a stuck mid-stream read dies in 2 minutes instead of 30. Transient errors retry up to 3 times with exponential backoff (2 / 4 / 8 s). If a `.part` is on disk at call time, the next attempt sends `Range: bytes=N-` and resumes from byte N; a 416 reply triggers a clean restart. The progress callback gains a third arg — `state` ∈ `{"connecting", "downloading", "retrying", "verifying", "done"}` — and `DownloadProgressDialog` reads it as a live-region label so NVDA hears "Connecting to GitHub…", "Downloading… 8 percent", "Verifying checksum…", etc.
- **Lazy install on first use**. New `dialogs.lazy_install.prompt_and_install(feature, asset_name, parent)` returns True when the asset is already on disk; otherwise it shows a Yes/No prompt and a `DownloadProgressDialog` while `feature_manager.ensure_ready` runs. Piper voices, Whisper models, and `piper.exe` itself now use this from their first invocation, so a Core install that picked the wizard's "skip the download" path can still use Piper TTS — the menu click offers to download instead of failing with "Piper executable not found". Piper voice resolution and Whisper resolution both honour an `allow_prompt=False` kwarg for headless / test contexts.
- **Piper.exe is now a feature_manager asset** (`piper_tts / executable`). The asset ships with an empty embedded SHA and a `sha256_url` pointing at the GitHub-generated `.sha256` sidecar — `feature_manager.download_asset` fetches the digest at install time, so we don't pin a specific Piper release but still verify what we downloaded. The zip is auto-extracted into `piper.exe`.
- **Per-feature status rows in the wizard**. Editing, TTS, and Summary pages now show each feature as `Ready`, `Needs download (~60 MB)`, `Not available in this build`, or `Off`, derived from `feature_toggling.build_gates(flags)` via the new `status_for_feature` helper. The rows refresh when the user navigates to the page.

### Fixed
- **Auto-update crashed on first run after install**: the installer staging folder (`%LOCALAPPDATA%\SpeechCraft\updates\`) doesn't exist on a fresh install, so the download raised `FileNotFoundError` (`[Errno 2] No such file or directory`). `download_with_progress` now creates the destination directory before writing.
- **Misleading "Update Error" dialog** when a release has no installer asset — the message now explains it's a release-ops gap and links to the GitHub release page for a manual download.
- **Piper TTS failed on Core installs with a hard "Piper executable not found"**. Core bundles `piper_models/` (the voice `.onnx` files) but not `piper.exe`. The engine now offers to download `piper.exe` from the rhasspy/piper GitHub release the first time it's used; on a network-restricted machine the user gets a clear "Download Piper now?" prompt rather than a silent RuntimeError.
- **Wizard's TTS / Editing pages didn't reflect on-disk state**. Users couldn't see whether a feature's asset was already installed before clicking the checkbox. The new status rows fix this.

## [1.3.4] — 2026-09-16

### Fixed
- **Post-install / auto-update launch died with "Security validation failure: parent process has different executable!"**: a PyInstaller 6.22.1+ onefile bootloader security check (mandatory when the process runs elevated — which our admin installer forces) aborts a launch that inherits *another* onefile app's internal `_PYI_*` environment. In the auto-update flow, the running app spawned the installer and it inherited those vars; the new app launched from the finish page saw a dead "originating parent" and the bootloader killed it before the app ever started. The installer's finish-page launch now sets `PYINSTALLER_RESET_ENVIRONMENT=1` (PyInstaller's documented hook for the "application restart scenario"), and the updater scrubs `_PYI_*` variables before spawning the installer, so the contamination chain is broken at both ends.
- **Upgrades left debris in the install folder**: NSIS `File`/`Rename` silently no-op when the target exists, so re-running the installer over v1.3.2/v1.3.3 left stale `SpeechCraft_Studio_*.exe` binaries, old `ReadMe` files, and — the big one — up to ~1.6 GB of scratch `temp_*.wav` files that pre-v1.3.4 wrote CWD-relative into `C:\Program Files` (and would have failed for a standard user). The installer now deletes known legacy names before writing the new edition, and the uninstaller sweeps them too.
- **Scratch WAV files wrote into the working directory** (`temp_original.wav`, `temp_playback.wav`, `temp_processed.wav`): a Start-Menu launch has the install dir as CWD, so the Before/After and Breath Smoothing paths dumped gigabytes into `C:\Program Files` and would crash for non-admin users. All call sites now use `tempfile.gettempdir()` via a single `_temp_wav()` helper.

## [1.3.3] — 2026-09-16

### Fixed
- **Choosing "Full" at install still behaved like Core**: the NSIS installer now installs *only the chosen edition's EXE* and writes a `PreferredBundle.txt` sidecar to `%APPDATA%\SpeechCraft\`; on first launch `run_speechcraft.py` merges it into `setup.json` (`prefs.merge_installer_edition`), so the app and the wizard know which edition you picked.
- **ReadMe.txt always said "Core"**: the installer now copies an edition-specific ReadMe (Full/Core) so the finish page and the installed `ReadMe.txt` describe the edition actually installed.
- **"Download all" button missing on the wizard's Download page**: the page is now rebuilt live from the current checkbox state on navigation (`DownloadPage.flags_provider` + `refresh()`), and the wizard's progressive save now persists the *merged* live flag state instead of clobbering other pages' choices.
- **Pedalboard effects errored on Core builds** ("pedalboard not installed"): the feature gate now ANDs the user's flag with actual module availability, so on a Core build the five pedalboard effects stay disabled and a one-time hint (persisted in `setup.json`) explains why and points at the Full edition.
- **NVDA didn't read the wizard's pages**: the dialog now carries a status bar that announces "Page N of M: <page>" on every Next/Back (the channel NVDA watches without stealing focus), focus lands on each page's heading when you arrive so the page title is read on focus-change, and the checkbox description labels now announce the real description text instead of "X description".
- **Silent auto-update install failure**: `launch_installer` now confirms the installer process actually started (and is alive) before the app quits; if the launch fails — e.g. UAC can't prompt on a remote session — the user gets a visible "Could not start the installer" dialog instead of the app disappearing.

## [1.3.0] — 2026-09-14

### Added
- **Modular setup wizard** (`setup_wizard.py` + `setup_wizard_pages.py`). Six pages: Welcome → Editing features → TTS engines → **Download & ready** → Data location → Summary. Replaces the v1.2.0 Core/Full onboarding dialog with a per-feature choice story. Each toggleable feature has a checkbox plus a one-line description; the Download page lists every enabled-and-missing asset with a live gauge, Download + Cancel buttons, and a Download-all option; downloads run in daemon threads and verify SHA-256 before installing.
- **Help → Personalise SpeechCraft…** menu item. Re-runnable any time; lets the user toggle any feature on or off and persist the choice to `setup.json`, re-applies menu gates live so the menu bar updates without a relaunch.
- **`feature_flags.py`** — pure-logic module with the data layer for every v1.3.0 PR. Exposes a frozen `FeatureFlags` dataclass (8 fields), `load_feature_flags`, `save_feature_flags`, `set_feature_flag`, plus `mark_wizard_completed` / `is_wizard_completed`. Permissive read: missing/empty/corrupt `setup.json` returns defaults, never raises. Unknown feature name in `set_feature_flag` raises `KeyError` (typos fail loud).
- **`prefs.py`** — shared read/write of `~/.speechcraft/setup.json`. Single source of truth for the prefs file path; `onboarding_dialog` and the auto-update wrappers in `audio_editor` now use it. Onboarding/auto-update/feature_flags all preserve each other's top-level keys via read-modify-write.
- **`feature_manager.py`** — SHA-verified asset registry + download layer for feature models (Piper TTS voices, faster-whisper ASR models). Assets install to `PREFS_DIR/feature_assets/`, state lives in `PREFS_DIR/feature_state.json`, both written atomically with `.part` + `os.replace`. All Piper voices are `en_GB` (Cori/Alan) — the dead `en_ZA` URLs are gone.
- **`feature_toggling.py`** — pure gate-decision layer. Given `FeatureFlags` + feature state, decides per-feature "enabled / needs-download / not-downloadable" so the menu bar, wizard, and engines all agree.
- **Menu gating** — `create_menus` captures the feature-dependent items; `_apply_feature_gates()` disables (not hides) off-flag items so the layout stays stable and NVDA skips them cleanly.
- **Main-frame accessibility** — `audio_editor.py` gained `SetName()` on the frame, main panel, all three region labels, the tracks list, the transcript workspace, the log area, and every control in the inline Audio Setup dialog (engine/output/input comboboxes, level gauge, dB readout, monitor toggle, Test Output / Test Input / Apply buttons). NVDA now announces each control by a meaningful name instead of its wxPython default.

### Changed
- First-launch onboarding now uses the wizard (auto-shows when `wizard_completed=False`). The v1.2.0 `OnboardingDialog` and its `Core` / `Full` choice are removed.
- Help menu: **Switch Edition (Core / Full)** is gone; **Personalise SpeechCraft…** replaces it.
- **Piper engine** now reads `en_GB.cori` / `en_GB.alan` from the feature_manager install dir, downloading on demand when missing — replaces the hardcoded dead `en_ZA` URLs.
- **faster-whisper transcriber** prefers a locally installed `tiny.en` / `base.en` model from feature_manager, falling back to faster-whisper's built-in lookup when not on disk.
- **NSIS installer** — `DisplayVersion` corrected from `1.1.0` to `1.3.0`, edition-choice text reframed for v1.3.0 semantics (Core = on-demand model downloads, Full = all models pre-bundled), `ReadMe.txt` bundled and shown on the finish page, uninstaller now cleans `%APPDATA%\SpeechCraft\feature_assets` while keeping the user's `setup.json`.

### Tests
- 81 new tests across the v1.3.0 PRs: `tests/test_feature_flags.py` (20 pure-logic), `tests/test_prefs.py` (10 pure-logic), `tests/test_setup_wizard.py` (21 — incl. 6-page wizard + download-page smoke), `tests/test_feature_manager.py` (26 pure-logic), `tests/test_feature_toggling.py` (18 pure-logic), `tests/test_menu_gating.py` (7 wx), `tests/test_engine_wiring.py` (6 pure-logic), `tests/test_setup_wizard_download_page.py` (5 wx), `tests/test_a11y_main_frame.py` (2 wx — main-frame + audio-setup dialog names pinned).
- Total: **263 passing**.

### Installer
- `installer/speechcraft_setup.nsi` + `installer/ReadMe.txt` — v1.3.0 feature-flag installer (Core/Full edition choice, SHA-verified model downloads, clean uninstall of downloaded assets while preserving user prefs).

## [1.2.0] — 2026-09-14

### Added
- **m4a (AAC) audio support** in File → Open Audio and File → Export Audio. M4A is the format used by iPhone Voice Memos and many podcast tools. FFmpeg is still required; the ffmpeg-missing dialog now mentions M4A alongside MP3. `project_handler.export_mixdown` maps user-facing `"m4a"` to pydub's `"mp4"` container format.
- **In-app auto-update**. Two seconds after SpeechCraft launches, it checks GitHub for a newer release. If one exists, an accessible prompt dialog appears with three choices: Download and install, Skip this version permanently, or Remind me next launch (the default — Enter never silently installs). If the user picks Download, the installer is streamed to `%LOCALAPPDATA%\SpeechCraft\updates\SpeechCraft-Setup-<version>.exe` with a percentage progress dialog and a live NVDA-readable status label. The download is verified against its SHA-256 digest before launching, then SpeechCraft quits and the installer runs to replace it.
- **Help → Check for updates…** as a manual entry point to the same flow.
- **`updater.py`** — new pure-logic module: `UpdateInfo`, `AssetInfo`, `compare_versions`, `parse_release`, `fetch_latest_release`, `download_with_progress`, `verify_asset_sha256`, `fetch_expected_sha256`, `launch_installer`. Stdlib only (`urllib.request`, `hashlib`); no new dependencies.
- **`dialogs/update_dialog.py`** — accessible prompt dialog (Install / Skip / Remind).
- **`dialogs/download_progress_dialog.py`** — accessible progress dialog with `wx.Gauge` + live-region status label + Cancel button.

### Security
- Every installer download is SHA-256 verified before launching. Mismatches discard the file and surface a clear error dialog. Verified via the asset's `digest` field when GitHub provides one, otherwise via a sibling `.sha256` sidecar uploaded with the release.

### Changed
- Centralised `__version__ = "1.2.0"` at the top of `audio_editor.py` (was a buried `"3.0.2"` literal in the bug-report dialog). Bump in lockstep with the NSIS installer version and the GitHub release tag.

### Tests
- 16 new tests across `tests/test_updater.py` (14 pure-logic, Linux CI) and `tests/test_dialog_smoke.py` (2 new dialog tests).
