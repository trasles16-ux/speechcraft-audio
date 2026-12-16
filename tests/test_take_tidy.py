"""Cutting a take down to the line. The speech recognition is a stand-in that
reads words off the sound: each word has its own level."""

from __future__ import annotations

import numpy as np
import pytest

from take_tidy import last_attempt, tidy

RATE = 16000
LINE = "She covers her mouth with her hand and turns away"
WORDS = LINE.lower().split()


def quiet(seconds):
    return np.zeros(int(RATE * seconds), dtype=np.float32)


def say(count=len(WORDS), start=0):
    """The line's words from ``start``, a third of a second each."""
    return np.concatenate([np.full(RATE // 3, 0.3 + 0.02 * i, dtype=np.float32) for i in range(start, count)])


def listener(deaf_to_failed=False):
    def listen(samples):
        found, at = [], 0
        while at < len(samples):
            level = samples[at]
            size = int(np.argmax(samples[at:] != level)) or len(samples) - at
            if level >= 0.29 and size > RATE // 6:
                found.append((WORDS[round((level - 0.3) / 0.02)], at / RATE, (at + size) / RATE))
            at += size
        if deaf_to_failed and WORDS[0] in (words := [w for w, _, _ in found]):
            found = found[len(words) - 1 - words[::-1].index(WORDS[0]):]
        return found
    return listen


CLICK = np.full(RATE // 20, 0.2, dtype=np.float32)


@pytest.mark.parametrize("before", [
    [quiet(2)],
    [CLICK, quiet(1.5), CLICK, quiet(0.5)],
    [say(4), quiet(0.5)],
    [say(4), quiet(0.5), say(6), quiet(0.5)],
    [say(), quiet(1)],
])
@pytest.mark.parametrize("deaf", [False, True])
def test_only_the_last_reading_is_left(before, deaf):
    take = np.concatenate([quiet(0.5), *before, say(), quiet(1), CLICK, quiet(0.5)])
    cut = tidy(take, RATE, LINE, listener(deaf))
    words = [w for w, _, _ in listener()(cut)]
    assert words == WORDS
    assert len(cut) / RATE == pytest.approx(len(say()) / RATE + 0.4, abs=0.1)


def test_a_pause_inside_the_line_is_shortened_and_nothing_lost():
    take = np.concatenate([quiet(1), say(5), quiet(3), say(start=5), quiet(1)])
    cut = tidy(take, RATE, LINE, listener())
    assert [w for w, _, _ in listener()(cut)] == WORDS
    assert len(cut) / RATE == pytest.approx(len(say()) / RATE + 1.0, abs=0.1)
    short = np.concatenate([quiet(1), say(5), quiet(0.8), say(start=5), quiet(1)])
    assert len(tidy(short, RATE, LINE, listener())) / RATE == pytest.approx(len(say()) / RATE + 1.2, abs=0.1)


def test_an_unrecognised_line_only_loses_its_quiet():
    take = np.concatenate([quiet(2), say(3), quiet(0.6), say(4), quiet(2)])
    cut = tidy(take, RATE, "Something else entirely: zebras!", listener())
    assert np.count_nonzero(cut) == np.count_nonzero(take)
    assert len(tidy(quiet(2), RATE, LINE, listener())) == 2 * RATE


def test_the_last_attempt_in_the_text():
    script = "he opens the door".split()
    assert last_attempt("he opens he opens the door".split(), script) == (2, 6)
    assert last_attempt("he opens the door he opens the door".split(), script) == (4, 8)
    assert last_attempt("he opens the door okay next one".split(), script) == (0, 4)
    assert last_attempt([], script) == (0, 0)
