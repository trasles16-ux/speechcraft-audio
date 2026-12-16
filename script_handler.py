"""
Script Handler Module for SpeechCraft

Reads and parses audio description scripts from:
- Excel files (.xlsx)
- SRT subtitle files (.srt)

Supports automatic line placement for audio descriptions.
"""

import datetime
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple
from pathlib import Path


@dataclass
class ScriptLine:
    """Represents a single line in an audio description script"""
    line_number: int
    time_in_ms: int          # Start time in milliseconds
    time_out_ms: int         # End time in milliseconds
    description: str         # The text to be recorded
    original_line: str       # Original line for reference
    
    @property
    def duration_ms(self) -> int:
        """Get duration in milliseconds"""
        return self.time_out_ms - self.time_in_ms


@dataclass
class ScriptSheet:
    """One sheet of a workbook, read as a script"""
    name: str
    lines: List[ScriptLine]
    skipped: List[str] = field(default_factory=list)  # rows with text that couldn't be used, and why
    frame_rate: Optional[int] = None                  # when its times end in frames
    active: bool = False                              # the sheet that was open when it was saved


class ScriptParser:
    """Parse audio description scripts from various formats"""
    
    @staticmethod
    def parse_srt(file_path: str) -> List[ScriptLine]:
        """Parse SRT subtitle file format.
        
        SRT format:
        1
        00:00:05,000 --> 00:00:10,000
        Description text here
        
        Args:
            file_path: Path to .srt file
            
        Returns:
            List of ScriptLine objects
        """
        lines = []
        
        try:
            with open(file_path, 'r', encoding='utf-8-sig') as f:
                content = f.read()
        except UnicodeDecodeError:
            # Try with different encoding
            with open(file_path, 'r', encoding='latin-1') as f:
                content = f.read()
        
        # Split into subtitle blocks
        blocks = content.strip().split('\n\n')
        for block in blocks:
            block_lines = block.strip().split('\n')

            if len(block_lines) < 3:
                continue

            try:
                # Line 1: sequence number (must be a plain integer)
                seq_num_str = block_lines[0].strip()
                # Reject malformed SRT blocks where line 1 is not a number
                # (e.g. continuation lines from wrapped descriptions)
                if not seq_num_str.isdigit():
                    continue
                seq_num = int(seq_num_str)

                # Line 2: timecode
                timecode_line = block_lines[1].strip()
                if ' --> ' not in timecode_line:
                    print(f"Warning: Missing timecode in SRT block {seq_num}")
                    continue
                time_in_str, time_out_str = timecode_line.split(' --> ', 1)
                
                time_in_ms = ScriptParser._srt_time_to_ms(time_in_str.strip())
                time_out_ms = ScriptParser._srt_time_to_ms(time_out_str.strip())
                
                # Lines 3+: description
                description = ' '.join(block_lines[2:]).strip()
                
                if description:  # Only add if there's actual text
                    lines.append(ScriptLine(
                        line_number=seq_num,
                        time_in_ms=time_in_ms,
                        time_out_ms=time_out_ms,
                        description=description,
                        original_line=description
                    ))
            except (ValueError, IndexError) as e:
                print(f"Warning: Could not parse SRT block: {e}")
                continue
        
        return lines
    
    @staticmethod
    def parse_excel(file_path: str, sheet: Optional[str] = None) -> List[ScriptLine]:
        """The script lines from one sheet of a workbook: the one named, or
        else the sheet that was open when it was saved, or else the first
        with a script in it."""
        sheets = ScriptParser.read_excel(file_path)
        if sheet is not None:
            sheets = [s for s in sheets if s.name == sheet]
        with_lines = sorted((s for s in sheets if s.lines), key=lambda s: not s.active)
        return with_lines[0].lines if with_lines else []

    @staticmethod
    def read_excel(file_path: str) -> List[ScriptSheet]:
        """Every sheet of a workbook, read as a script.

        The columns are found by their headings (for example Time In, Time
        Out, Description), in any of the first 20 rows. A sheet without
        headings is read as start, end, text. Times may end in milliseconds
        or in frames (00:00:05:25).
        """
        try:
            import openpyxl
        except ImportError:
            raise ImportError(
                "openpyxl not installed. Install with: pip install openpyxl"
            )
        
        wb = openpyxl.load_workbook(file_path, data_only=True)
        try:
            return [ScriptParser._read_sheet(ws, ws is wb.active) for ws in wb.worksheets]
        finally:
            wb.close()

    @staticmethod
    def _read_sheet(ws, active: bool) -> ScriptSheet:
        rows = [list(row) for row in ws.iter_rows(values_only=True)]
        first, (in_col, out_col, text_col) = ScriptParser._find_columns(rows)
        
        found = []
        for number, row in enumerate(rows[first:], first + 1):
            start, end, text = (row[c] if c < len(row) else None for c in (in_col, out_col, text_col))
            text = " ".join(str(text).split()) if text is not None else ""
            if text:
                found.append((number, start, end, text))
        
        frame_rate = ScriptParser._frame_rate([t for _, start, end, _ in found for t in (start, end)])
        sheet = ScriptSheet(ws.title, [], frame_rate=frame_rate, active=active)
        for number, start, end, text in found:
            time_in_ms = ScriptParser._time_to_ms(start, frame_rate)
            time_out_ms = ScriptParser._time_to_ms(end, frame_rate)
            if time_in_ms is None or time_out_ms is None:
                sheet.skipped.append(f"Row {number}: the start or end time is missing or can't be read.")
            elif time_out_ms <= time_in_ms:
                sheet.skipped.append(f"Row {number}: it ends before it starts.")
            else:
                sheet.lines.append(ScriptLine(
                    line_number=len(sheet.lines) + 1,
                    time_in_ms=time_in_ms,
                    time_out_ms=time_out_ms,
                    description=text,
                    original_line=text
                ))
        return sheet

    @staticmethod
    def _find_columns(rows) -> Tuple[int, Tuple[int, int, int]]:
        """(the first row of the script, its start, end and text columns)."""
        for index, row in enumerate(rows[:20]):
            columns = {}
            for col, value in enumerate(row):
                if not isinstance(value, str) or len(value) > 40:
                    continue
                words = set(re.findall(r"[a-z]+", value.lower()))
                if words & {"in", "start", "begin"}:
                    columns.setdefault("in", col)
                elif words & {"out", "end", "stop"}:
                    columns.setdefault("out", col)
                elif words & {"description", "descriptions"}:
                    columns["text"] = col
                elif words & {"text", "ad", "narration", "script"}:
                    columns.setdefault("text", col)
            if "in" in columns and "out" in columns:
                return index + 1, (columns["in"], columns["out"], columns.get("text", 2))
        return 0, (0, 1, 2)

    @staticmethod
    def _frame_rate(times) -> Optional[int]:
        """Frames a second, judged by the highest frame number used. None
        when the times have no frames."""
        frames = [int(m.group(1)) for t in times if isinstance(t, str)
                  and (m := re.fullmatch(r"\d+:\d+:\d+[:;](\d+)", t.strip()))]
        if not frames:
            return None
        top = max(frames)
        return 25 if top < 25 else 30 if top < 30 else 50 if top < 50 else 60
    
    @staticmethod
    def _srt_time_to_ms(time_str: str) -> int:
        """Convert SRT time format (HH:MM:SS,mmm) to milliseconds.
        
        Args:
            time_str: Time string like "00:00:05,000"
            
        Returns:
            Time in milliseconds
        """
        time_str = time_str.replace(',', '.')
        parts = time_str.split(':')
        
        hours = int(parts[0])
        minutes = int(parts[1])
        seconds = float(parts[2])
        
        total_ms = (hours * 3600 + minutes * 60 + seconds) * 1000
        return int(total_ms)
    
    @staticmethod
    def _time_to_ms(time_str, frame_rate: Optional[int] = None) -> Optional[int]:
        """Convert a time, as text or an Excel time, to milliseconds.
        
        Supports formats:
        - HH:MM:SS.mmm
        - MM:SS.mmm
        - MM:SS
        - HH:MM:SS
        - HH:MM:SS:FF (or ;FF), with the frame rate
        
        Args:
            time_str: Time string
            frame_rate: Frames a second, for times that end in frames
            
        Returns:
            Time in milliseconds, or None if invalid
        """
        if isinstance(time_str, datetime.timedelta):
            return int(time_str.total_seconds() * 1000)
        if isinstance(time_str, datetime.time):
            return (time_str.hour * 3600 + time_str.minute * 60 + time_str.second) * 1000 + time_str.microsecond // 1000
        if not isinstance(time_str, str) or not time_str.strip():
            return None
        
        # Clean up
        time_str = time_str.strip().replace(',', '.').replace(';', ':')
        
        try:
            # Try different patterns
            parts = time_str.split(':')
            
            if len(parts) == 3:
                # HH:MM:SS.mmm
                hours = int(parts[0])
                minutes = int(parts[1])
                seconds = float(parts[2])
            elif len(parts) == 2:
                # MM:SS.mmm
                hours = 0
                minutes = int(parts[0])
                seconds = float(parts[1])
            elif len(parts) == 4 and frame_rate:
                # HH:MM:SS:FF
                hours = int(parts[0])
                minutes = int(parts[1])
                seconds = int(parts[2]) + int(parts[3]) / frame_rate
            else:
                return None
            
            total_ms = (hours * 3600 + minutes * 60 + seconds) * 1000
            return int(total_ms)
        except (ValueError, IndexError):
            return None


class ScriptValidator:
    """Validate and check script files"""
    
    @staticmethod
    def validate_script(script_lines: List[ScriptLine]) -> Tuple[bool, str]:
        """Validate script for issues.
        
        Args:
            script_lines: List of ScriptLine objects
            
        Returns:
            Tuple of (is_valid, error_message)
        """
        if not script_lines:
            return False, "Script file is empty"
        
        # Check for overlapping times
        for i, line1 in enumerate(script_lines):
            for line2 in script_lines[i+1:]:
                if line1.time_in_ms < line2.time_out_ms and line2.time_in_ms < line1.time_out_ms:
                    return False, f"Lines {line1.line_number} and {line2.line_number} have overlapping times"
        
        # Check for reasonable durations
        for line in script_lines:
            duration = line.duration_ms
            if duration <= 0:
                return False, f"Line {line.line_number} has invalid duration"
            if duration > 600000:  # More than 10 minutes
                return False, f"Line {line.line_number} has suspiciously long duration"
        
        return True, ""
    
    @staticmethod
    def suggest_fixes(script_lines: List[ScriptLine]) -> List[str]:
        """Suggest fixes for common script issues.
        
        Args:
            script_lines: List of ScriptLine objects
            
        Returns:
            List of suggestions
        """
        suggestions = []
        
        # Check for very short lines
        short_lines = [line for line in script_lines if line.duration_ms < 1000]
        if short_lines:
            suggestions.append(f"{len(short_lines)} lines are shorter than 1 second")
        
        # Check for very long lines
        long_lines = [line for line in script_lines if line.duration_ms > 120000]
        if long_lines:
            suggestions.append(f"{len(long_lines)} lines are longer than 2 minutes")
        
        # Check for very short descriptions (might be typos)
        short_desc = [line for line in script_lines if len(line.description) < 5]
        if short_desc:
            suggestions.append(f"{len(short_desc)} lines have very short descriptions (< 5 chars)")
        
        return suggestions


class ScriptUtils:
    """Utility functions for script handling"""
    
    @staticmethod
    def get_file_format(file_path: str) -> Optional[str]:
        """Detect file format from extension.
        
        Args:
            file_path: Path to file
            
        Returns:
            'srt', 'excel', or None if unknown format
        """
        ext = Path(file_path).suffix.lower()
        
        if ext == '.srt':
            return 'srt'
        elif ext in ['.xlsx', '.xls']:
            return 'excel'
        
        return None
    
    @staticmethod
    def load_script(file_path: str) -> List[ScriptLine]:
        """Load script from any supported format.
        
        Args:
            file_path: Path to script file
            
        Returns:
            List of ScriptLine objects
            
        Raises:
            ValueError: If format not recognized or file invalid
        """
        file_format = ScriptUtils.get_file_format(file_path)
        
        if file_format == 'srt':
            return ScriptParser.parse_srt(file_path)
        elif file_format == 'excel':
            return ScriptParser.parse_excel(file_path)
        else:
            raise ValueError(
                f"Unknown file format. Supported: .srt, .xlsx"
            )
    
    @staticmethod
    def ms_to_time_str(ms: int) -> str:
        """Convert milliseconds to HH:MM:SS format.
        
        Args:
            ms: Time in milliseconds
            
        Returns:
            Time string like "00:05:30"
        """
        total_seconds = ms // 1000
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    
    @staticmethod
    def ms_to_srt_time_str(ms: int) -> str:
        """Convert milliseconds to SRT time format.
        
        Args:
            ms: Time in milliseconds
            
        Returns:
            Time string like "00:05:30,000"
        """
        total_seconds = ms / 1000
        hours = int(total_seconds // 3600)
        minutes = int((total_seconds % 3600) // 60)
        seconds = total_seconds % 60
        
        return f"{hours:02d}:{minutes:02d}:{seconds:06.3f}".replace('.', ',')
