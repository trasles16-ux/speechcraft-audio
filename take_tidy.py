"""Cut a recorded take down to the line itself.

A take starts with whatever happened before the reading: hesitation, a
breath, a key press, or an attempt that went wrong. ``tidy`` looks for the
last place where a sound starts and the whole line can still be heard, by
listening again from there. So a failed attempt goes even when the speech
recognition left it out of its text, which it often does, along with a
spoken "oops". When no such place is found, nothing is cut from the start.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

import numpy as np

FRAME = 0.03        # seconds
BREAK = 0.2         # this much quiet ends a sound
LONG_PAUSE = 1.0    # a pause inside the line that's longer than this ...
SHORT_PAUSE = 0.6   # ... becomes this long
BEFORE, AFTER = 0.15, 0.25      # room left around the line
FASTEST = 25        # letters a second: nobody reads quicker than this
MOST_LISTENS = 6


def plain(text):
    """Lower-case words only, so punctuation doesn't count."""
    return " ".join(re.findall(r"\w+", text.lower().replace("'", "").replace("\u2019", "").replace("-", "")))


def alike(one, other):
    return SequenceMatcher(None, one, other, autojunk=False).ratio()


def last_attempt(heard, script):
    """(first, end) of the words in ``heard`` that are the last reading of
    ``script``. Both are lists of plain words."""
    script = " ".join(script)
    if not heard or not script:
        return 0, len(heard)
    first = max(range(len(heard)), key=lambda i: (alike(" ".join(heard[i:]), script), i))
    end = max(range(first + 1, len(heard) + 1), key=lambda j: (alike(" ".join(heard[first:j]), script), j))
    return first, end


def loudness(samples, rate):
    """(which frames are loud, samples in a frame, the loud level)."""
    size = int(rate * FRAME)
    count = len(samples) // size
    if not count:
        return np.zeros(0, dtype=bool), size, 0.0
    levels = np.sqrt(np.mean(samples[:count * size].reshape(count, size) ** 2, axis=1))
    top = float(np.percentile(levels, 95))
    # About 22 dB under the voice, and never as low as a silent microphone.
    return levels > max(0.003, top * 0.08), size, top


def sounds(samples, rate):
    """[start, end) in samples of each stretch of sound between quiet ones."""
    loud, size, _ = loudness(samples, rate)
    found = []
    for at in np.flatnonzero(loud):
        if found and (at * size - found[-1][1]) < BREAK * rate:
            found[-1][1] = (at + 1) * size
        else:
            found.append([at * size, (at + 1) * size])
    return found


def _whole_line(words, script):
    """How well the words are the whole line, or 0 if its start is missing."""
    heard = [w for word, _, _ in words for w in plain(word).split()]
    first, end = last_attempt(heard, script)
    if not heard or first or alike(heard[0], script[0]) < 0.6:
        return 0
    return alike(" ".join(heard[:end]), " ".join(script))


def tidy(samples, rate, script, listen, words=None):
    """The line on its own. ``listen(samples)`` gives [(word, start, end)]
    with the times in seconds; ``words`` is that for the whole take, if known."""
    parts = sounds(samples, rate)
    script = plain(script).split()
    if not parts:
        return samples
    if script:
        stop = parts[-1][1]
        words = listen(samples) if words is None else words
        heard = [(w, start, end) for word, start, end in words for w in plain(word).split()]
        first, end = last_attempt([w for w, _, _ in heard], script)
        well = alike(" ".join(w for w, _, _ in heard[first:end]), " ".join(script))
        if well > 0.65:
            # What sounds after the last word isn't the line. The times are
            # rough, so only a sound that starts clearly later goes.
            over = heard[end - 1][2] + 0.3
            parts = [p for p in parts if p[0] < over * rate] or parts
            stop = parts[-1][1]
            shortest = len(" ".join(script)) / FASTEST * rate
            later = [i for i, p in enumerate(parts) if i and stop - p[0] >= shortest]
            for i in later[::-1][:MOST_LISTENS]:
                cut = samples[max(0, parts[i][0] - int(BEFORE * rate)):stop + int(AFTER * rate)]
                if _whole_line(listen(cut), script) >= well - 0.04:
                    parts = parts[i:]
                    break
    return _join(samples, parts, rate)


def line_length(samples, rate, script, words):
    """About how many seconds ``tidy`` will leave, without listening again."""
    parts = sounds(samples, rate)
    heard = [(w, start, end) for word, start, end in words or [] for w in plain(word).split()]
    if not parts:
        return 0.0
    if heard:
        first, end = last_attempt([w for w, _, _ in heard], plain(script).split())
        begin, over = heard[first][1], heard[end - 1][2] + 0.3
        parts = [p for p in parts if p[1] > (begin + 0.1) * rate and p[0] < over * rate] or parts
        # One sound can hold the end of a failed attempt too.
        parts[0] = [max(parts[0][0], int((begin - 0.1) * rate)), parts[0][1]]
    saved = sum(pause / rate - SHORT_PAUSE for (_, end), (begin, _) in zip(parts, parts[1:])
                if (pause := begin - end) > LONG_PAUSE * rate)
    return min(BEFORE, parts[0][0] / rate) + (parts[-1][1] - parts[0][0]) / rate - saved


def _join(samples, parts, rate):
    """The sounds with the pauses between them, the long ones shortened."""
    start = max(0, parts[0][0] - int(BEFORE * rate))
    pieces = []
    for (_, end), (begin, _) in zip(parts, parts[1:]):
        if begin - end > LONG_PAUSE * rate:
            half = int(SHORT_PAUSE * rate / 2)
            pieces.append(samples[start:end + half])
            start = begin - half
    pieces.append(samples[start:parts[-1][1] + int(AFTER * rate)])
    # A very short fade on each side of a join, so that it doesn't click.
    ramp = np.linspace(0, 1, int(0.005 * rate), dtype=np.float32)
    for left, right in zip(range(len(pieces) - 1), range(1, len(pieces))):
        pieces[left], pieces[right] = pieces[left].copy(), pieces[right].copy()
        pieces[left][-len(ramp):] *= ramp[::-1]
        pieces[right][:len(ramp)] *= ramp
    return np.concatenate(pieces)
