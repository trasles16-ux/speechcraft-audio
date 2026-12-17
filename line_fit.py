"""Does a recorded line fit its place in the film?

A script line has a gap: from its start time to its end time. A recording
that's longer may talk over the film, and when it's longer still it talks
over the next line. One that's a little too long can be speeded up to fit,
without changing the pitch. The recording itself is never changed for that.
"""

from __future__ import annotations

import numpy as np
from pydub import AudioSegment

from take_tidy import AFTER

MOST = 1.1      # 10 percent faster is hard to notice, much more isn't
WORTH_SAYING = 0.2      # seconds


def seconds(audio):
    """How long the line is, without the bit of quiet after it."""
    return max(0.0, len(audio) / 1000 - AFTER)


def _room(script, index):
    """(seconds in the gap, seconds until the next line or None)."""
    line = script[index]
    following = script[index + 1] if index + 1 < len(script) else None
    until = (following.time_in_ms - line.time_in_ms) / 1000 if following else 0
    return (line.time_out_ms - line.time_in_ms) / 1000, until if until > 0 else None


def speed(length, script, index):
    """How much faster makes it fit the gap, or at least end before the next
    line. 1 when it fits, or when that would take too much."""
    for room in _room(script, index):
        if room and room > 0:
            if length <= room:
                return 1.0
            if length / room <= MOST:
                return length / room
    return 1.0


def problem(length, script, index, speed_up=False):
    """(seconds too long, seconds into the next line), or None if it fits."""
    if speed_up:
        length /= speed(length, script, index)
    gap, until = _room(script, index)
    over = length - gap
    if gap <= 0 or over < WORTH_SAYING:
        return None
    into = length - until if until else 0
    return over, into if into >= WORTH_SAYING else 0


def short(number, trouble):
    """For the front of the next line on a Braille display."""
    if not trouble:
        return ""
    over, into = trouble
    return f"{number} runs {into:.1f} s into the next" if into else f"{number} is {over:.1f} s too long"


def sentence(trouble):
    over, into = trouble
    return f"{over:.1f} seconds too long for its gap" + (
        f", and {into:.1f} seconds into the next line" if into else "")


def faster(audio, factor):
    """The same voice, ``factor`` times as fast. Needs a mono recording."""
    from pedalboard import time_stretch
    samples = np.array(audio.get_array_of_samples(), dtype=np.float32) / 32768
    samples = time_stretch(samples[None], audio.frame_rate, stretch_factor=factor)[0]
    pcm = (np.clip(samples, -1, 1) * 32767).astype(np.int16)
    return AudioSegment(pcm.tobytes(), frame_rate=audio.frame_rate, sample_width=2, channels=1)
