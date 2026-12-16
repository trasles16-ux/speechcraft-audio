"""Pairing code for the voice actor monitor.

The director's SpeechCraft shows a six-digit code, new for every session.
Nothing about the script is sent to another computer until it has proved
that it knows the code.

How it goes (one JSON message per line):
  director -> actor   {"hello": "speechcraft-monitor", "challenge": "<random>"}
  actor -> director   {"answer": "<HMAC-SHA256 of the challenge, keyed with the code>"}
  director -> actor   {"paired": true}, then the session's updates
                      or {"paired": false, "reason": "wrong" | "wait"}

The code itself is never sent. The updates are not encrypted: the code
decides who may connect, it doesn't hide the traffic from somebody who can
already listen in on the network.

No wx here, so it can be tested anywhere. ``voice_actor_client.py`` is sent
to voice actors as a single file, so it carries its own copy of ``answer``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import socket
import threading
import time

HELLO = "speechcraft-monitor"
PAIR_SECONDS = 10       # to answer the challenge
MAX_LINE = 4096         # the longest pairing message that's read
TRIES = 5               # wrong codes from one address, before it must wait
WAIT_SECONDS = 60


def new_code() -> str:
    return f"{secrets.randbelow(10 ** 6):06d}"


def shown(code: str) -> str:
    """Two groups of three, easier to read out and to hear."""
    return f"{code[:3]} {code[3:]}"


def clean(code: str) -> str:
    """What was typed, without the spaces or dashes."""
    return "".join(c for c in (code or "") if c in "0123456789")


def answer(code: str, challenge: str) -> str:
    return hmac.new(clean(code).encode(), f"{HELLO}:{challenge}".encode(), hashlib.sha256).hexdigest()


def _send(sock: socket.socket, message: dict) -> None:
    sock.sendall((json.dumps(message) + "\n").encode("utf-8"))


def _read_line(sock: socket.socket, deadline: float) -> tuple[dict, bytes]:
    """(message, whatever came after it). OSError or ValueError if there's none."""
    data = b""
    while b"\n" not in data:
        left = deadline - time.monotonic()
        if left <= 0 or len(data) > MAX_LINE:
            raise ValueError("no pairing message")
        sock.settimeout(left)
        more = sock.recv(1024)
        if not more:
            raise ValueError("closed")
        data += more
    line, rest = data.split(b"\n", 1)
    message = json.loads(line.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("not a pairing message")
    return message, rest


class Gatekeeper:
    """The director's side: one for each session."""

    def __init__(self, code: str | None = None):
        self.code = code or new_code()
        self._wrong: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _must_wait(self, address: str) -> bool:
        with self._lock:
            recent = [t for t in self._wrong.get(address, []) if time.monotonic() - t < WAIT_SECONDS]
            self._wrong[address] = recent
            return len(recent) >= TRIES

    def admit(self, sock: socket.socket, address: str) -> bool:
        """True once the other computer has proved it knows the code."""
        try:
            if self._must_wait(address):
                _send(sock, {"paired": False, "reason": "wait"})
                return False
            challenge = secrets.token_hex(16)
            _send(sock, {"hello": HELLO, "challenge": challenge})
            message, _ = _read_line(sock, time.monotonic() + PAIR_SECONDS)
            given = str(message.get("answer") or "").encode("utf-8", "replace")
            # Counted before it's checked, so many at once can't slip past the limit.
            with self._lock:
                tries = self._wrong.setdefault(address, [])
                if len(tries) >= TRIES:
                    reason = "wait"
                else:
                    tries.append(time.monotonic())
                    reason = "" if hmac.compare_digest(given, answer(self.code, challenge).encode()) else "wrong"
                    if not reason:
                        tries.clear()
            if reason:
                _send(sock, {"paired": False, "reason": reason})
                return False
            _send(sock, {"paired": True})
            return True
        except (OSError, ValueError):
            return False


def pair(sock: socket.socket, code: str) -> tuple[str, bytes]:
    """The voice actor's side: (outcome, what arrived after it). The outcome
    is "paired", "wrong", "wait", or "old" when the director's SpeechCraft is
    from before pairing codes."""
    deadline = time.monotonic() + PAIR_SECONDS
    message, rest = _read_line(sock, deadline)
    if message.get("reason") == "wait":
        return "wait", b""
    if not message.get("challenge"):
        return "old", b""
    _send(sock, {"answer": answer(code, str(message["challenge"]))})
    while b"\n" not in rest:
        sock.settimeout(max(0.1, deadline - time.monotonic()))
        more = sock.recv(1024)
        if not more:
            raise ValueError("closed")
        rest += more
    line, rest = rest.split(b"\n", 1)
    result = json.loads(line.decode("utf-8"))
    if result.get("paired"):
        return "paired", rest
    return ("wait" if result.get("reason") == "wait" else "wrong"), b""


PROBLEMS = {
    "wrong": "That pairing code isn't right. Check it with the director and try again.",
    "wait": "Too many wrong codes. Wait a minute, then try again.",
    "old": "The director's SpeechCraft is an older version without pairing codes. Ask them to update it.",
}
