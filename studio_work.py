"""Studio Recording's finished lines on disk, so that a script can be recorded
over several sessions.

Each recording has a folder of its own in Documents, with the uncut takes in
it. Its "Finished lines" folder has one sound file for each line, and
``recording.json``, which says which script line each one belongs to. It's
written after every line, so a crash or a power cut costs one line at most.

A recording is found again by its script, not by the script's file name, so it
also works after the script was moved, or had lines added or changed. A line
whose words were changed counts as not recorded.
"""

from __future__ import annotations

import json
import os
import threading
import time

from pydub import AudioSegment

import line_fit

FINISHED = "Finished lines"
INDEX = "recording.json"


def takes_folder():
    return os.path.join(os.path.expanduser("~"), "Documents", "SpeechCraft Studio Takes")


def _words(text):
    return " ".join(str(text).split())


def match_lines(old, new):
    """{old index: new index} for lines with the same words. Each script is a
    list of (start time, text). Lines with the same time pair up first, the
    others in order."""
    found, taken = {}, set()
    for key in (lambda line: (line[0], _words(line[1])), lambda line: _words(line[1])):
        waiting = {}
        for i, line in enumerate(new):
            if i not in taken:
                waiting.setdefault(key(line), []).append(i)
        for i, line in enumerate(old):
            if i not in found and waiting.get(key(line)):
                found[i] = waiting[key(line)].pop(0)
                taken.add(found[i])
    return found


class StudioWork:
    """One recording of a script. Nothing is written until a line is kept."""

    def __init__(self, script_lines, folder, entries=None, when=None, lost=0):
        self.script_lines = script_lines
        self.folder = folder
        self.entries = entries or {}    # script line index: its entry in the file
        self.when = when                # last recorded, seconds since 1970
        self.lost = lost                # recorded lines that the script no longer has
        self._lock = threading.Lock()

    @classmethod
    def new(cls, script_lines, root=None):
        root = root or takes_folder()
        name = time.strftime("%Y-%m-%d %H.%M.%S")
        folder, again = os.path.join(root, name), 2
        while os.path.exists(folder):
            folder, again = os.path.join(root, f"{name} ({again})"), again + 1
        return cls(script_lines, folder)

    @classmethod
    def find(cls, script_lines, root=None):
        """The last recording of this script, or None."""
        root = root or takes_folder()
        wanted = [(line.time_in_ms, line.description) for line in script_lines]
        best, best_rank = None, None
        for name in os.listdir(root) if os.path.isdir(root) else []:
            folder = os.path.join(root, name)
            path = os.path.join(folder, FINISHED, INDEX)
            try:
                when = os.path.getmtime(path)
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                script = [(line["time_in_ms"], line["text"]) for line in data["script"]]
                pairs = match_lines(script, wanted)
                # A script that has grown a lot is still the same one, but one
                # of the same size comes first.
                if not pairs or len(pairs) * 2 < len(script):
                    continue
                entries, lost = {}, 0
                for entry in data["lines"]:
                    if entry["line"] not in pairs:
                        lost += 1
                    elif os.path.isfile(os.path.join(folder, FINISHED, os.path.basename(entry["file"]))):
                        entries[pairs[entry["line"]]] = entry
            except FileNotFoundError:
                continue    # no finished lines in it
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"Can't read the recording in {folder}: {e}")
                continue
            rank = (len(pairs) * 2 >= len(wanted), when)
            if entries and (best is None or rank > best_rank):
                best, best_rank = cls(script_lines, folder, entries, when, lost), rank
        return best

    def finished(self):
        """Indexes of the lines that are done. One that was cut short by
        stopping isn't."""
        return {i for i, entry in self.entries.items() if entry.get("checked")}

    def trouble(self, index, speed_up):
        """How much too long a recorded line is, see line_fit.problem."""
        length = self.entries.get(index, {}).get("seconds")
        return line_fit.problem(length, self.script_lines, index, speed_up) if length else None

    def first_to_record(self):
        done = self.finished()
        return next((i for i in range(len(self.script_lines)) if i not in done), 0)

    def load(self):
        """The recorded lines, as the recorder keeps them."""
        segments = []
        for i, entry in sorted(self.entries.items()):
            name = os.path.basename(entry["file"])
            try:
                audio = AudioSegment.from_wav(os.path.join(self.folder, FINISHED, name))
            except Exception as e:
                print(f"{name} can't be read, so that line counts as not recorded: {e}")
                continue
            segments.append({
                'line_index': i, 'script_line': self.script_lines[i], 'audio': audio,
                'checked': bool(entry.get("checked")), 'ready': True,
                'left_out': float(entry.get("left_out") or 0), 'file': name, 'earlier': True,
            })
        return segments

    def keep(self, segment):
        """Write a finished line's sound. Earlier versions of it stay."""
        folder = os.path.join(self.folder, FINISHED)
        os.makedirs(folder, exist_ok=True)
        number = segment['script_line'].line_number
        name, version = f"Line {int(number):04}.wav", 2
        while os.path.exists(os.path.join(folder, name)):
            name, version = f"Line {int(number):04} version {version}.wav", version + 1
        segment['audio'].export(os.path.join(folder, name), format="wav").close()
        segment['file'] = name

    def save(self, segments):
        """Write which lines are recorded, and in which files."""
        data = {
            "version": 1,
            "script": [{"number": line.line_number, "time_in_ms": line.time_in_ms,
                        "time_out_ms": line.time_out_ms, "text": line.description}
                       for line in self.script_lines],
            "lines": [{"line": seg['line_index'], "file": seg['file'], "checked": seg['checked'],
                       "left_out": round(seg['left_out'], 2),
                       "seconds": round(line_fit.seconds(seg['audio']), 2)}
                      for seg in sorted(segments, key=lambda seg: seg['line_index']) if seg.get('file')],
        }
        path = os.path.join(self.folder, FINISHED, INDEX)
        with self._lock:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".new", "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(path + ".new", path)     # never half a file
