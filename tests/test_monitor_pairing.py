"""The voice actor monitor: nothing is sent without the pairing code, and
with it the updates arrive. Uses real connections on this computer."""

from __future__ import annotations

import json
import socket
import sys
import time
from types import SimpleNamespace

import pytest

import monitor_pairing as mp

pytest.importorskip("wx", reason="network_monitor needs wxPython")
import network_monitor  # noqa: E402

SECRET = "The safe is behind the painting"


def _until(check, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def server():
    s = network_monitor.NetworkMonitorServer(port=0, host="127.0.0.1")
    assert s.start_server()
    s.broadcast_update({"current_line": {"line_number": 1, "description": SECRET}})
    yield s
    s.stop_server()


def _connect(server):
    return socket.create_connection(("127.0.0.1", server.port), timeout=5)


def _everything(sock) -> bytes:
    data = b""
    try:
        while more := sock.recv(4096):
            data += more
    except OSError:
        pass
    return data


def test_codes_are_six_digits_and_typed_any_way():
    codes = {mp.new_code() for _ in range(200)}
    assert all(len(c) == 6 and c.isdigit() for c in codes) and len(codes) > 190
    assert mp.shown("012345") == "012 345"
    assert mp.clean(" 012-345 ") == "012345"
    assert mp.answer("012 345", "x") == mp.answer("012345", "x") != mp.answer("012346", "x")


def test_the_right_code_gets_the_updates(server):
    with _connect(server) as sock:
        outcome, rest = mp.pair(sock, server.pairing_code)
        assert outcome == "paired"
        messages = sock.makefile("r", encoding="utf-8")
        first = json.loads(rest.decode() + messages.readline())
        assert first["current_line"]["description"] == SECRET
        assert _until(lambda: server.clients)
        server.broadcast_update({"current_line": {"line_number": 2, "description": "Léa waits"}})
        assert json.loads(messages.readline())["current_line"]["description"] == "Léa waits"
        messages.close()
    assert _until(lambda: not server.clients)   # leaving is noticed


def test_without_the_code_nothing_of_the_script_is_sent(server, monkeypatch):
    monkeypatch.setattr(mp, "PAIR_SECONDS", 0.5)
    wrong = "000000" if server.gatekeeper.code != "000000" else "111111"
    silent = _connect(server)
    server.broadcast_update({"transcription": SECRET})
    for said in (None, b"\n", b"[]\n", b'{"answer": null}\n', b'{"answer": "\\ud800"}\n', b"x" * 9000,
                 json.dumps({"answer": mp.answer(wrong, "guess")}).encode() + b"\n"):
        server.gatekeeper._wrong.clear()
        with _connect(server) as sock:
            if said:
                sock.sendall(said)
            got = _everything(sock)
            assert SECRET.encode() not in got and server.gatekeeper.code.encode() not in got
    assert SECRET.encode() not in _everything(silent)
    silent.close()
    assert server.clients == []


def test_wrong_codes_run_out(server, monkeypatch):
    wrong = "000000" if server.gatekeeper.code != "000000" else "111111"
    for _ in range(mp.TRIES):
        with _connect(server) as sock:
            assert mp.pair(sock, wrong)[0] == "wrong"
    with _connect(server) as sock:
        assert mp.pair(sock, server.pairing_code)[0] == "wait"   # even the right one
    monkeypatch.setattr(mp, "WAIT_SECONDS", 0)
    with _connect(server) as sock:
        assert mp.pair(sock, server.pairing_code)[0] == "paired"


def test_silent_computers_dont_lock_out_the_voice_actor_for_long(server, monkeypatch):
    monkeypatch.setattr(mp, "PAIR_SECONDS", 1)
    idle = [_connect(server) for _ in range(network_monitor.MAX_WAITING + 5)]
    try:
        def paired():
            try:
                with _connect(server) as sock:
                    return mp.pair(sock, server.pairing_code)[0] == "paired"
            except (OSError, ValueError):
                return False
        assert _until(paired, 10)
    finally:
        for sock in idle:
            sock.close()


def test_the_window_can_be_opened_again_on_the_same_port(server):
    port, code = server.port, server.gatekeeper.code
    with _connect(server) as sock:
        assert mp.pair(sock, code)[0] == "paired"
        server.stop_server()
        _everything(sock)   # ends, rather than hanging
    again = network_monitor.NetworkMonitorServer(port=port, host="127.0.0.1")
    try:
        assert again.start_server()
        second = network_monitor.NetworkMonitorServer(port=port, host="127.0.0.1")
        assert second.start_server() is None   # never two on one port
    finally:
        again.stop_server()


def test_the_standalone_program_pairs_the_same_way(server):
    client = pytest.importorskip("voice_actor_client", reason="needs tkinter")
    assert client.answer("012 345", "abc") == mp.answer("012345", "abc")
    wrong = "000000" if server.gatekeeper.code != "000000" else "111111"
    for code, ok in ((wrong, False), (server.pairing_code, True)):
        with _connect(server) as sock:
            messages = sock.makefile("r", encoding="utf-8", newline="\n")
            problem = client.pair(messages, sock, code)
            assert (problem is None) == ok
            if ok:
                assert SECRET in messages.readline()
            else:
                assert "isn't right" in problem


def test_an_older_director_is_explained():
    client = pytest.importorskip("voice_actor_client", reason="needs tkinter")
    old = json.dumps({"status": "Ready", "progress": {}}).encode() + b"\n"
    a, b = socket.socketpair()
    with a, b:
        a.sendall(old * 2)
        assert mp.pair(b, "123456")[0] == "old"
    a, b = socket.socketpair()
    with a, b:
        a.sendall(old)
        assert "older version" in client.pair(b.makefile("r", encoding="utf-8"), b, "123456")


def test_the_voice_actors_window_shows_the_line(wx_app, server):
    import wx
    frame = network_monitor.NetworkMonitorClient("127.0.0.1", server.pairing_code, port=server.port)
    try:
        def shown():
            wx.GetApp().ProcessPendingEvents()
            return SECRET in frame.current_line_text.GetValue()
        assert _until(shown)
        assert frame.connection_status.GetLabel() == "Connected to 127.0.0.1"
    finally:
        server.stop_server()
        _until(lambda: not frame.connected)
        wx.GetApp().ProcessPendingEvents()
        frame.Destroy()


def test_the_studio_window_sends_updates_and_closes_the_connection(wx_app, monkeypatch):
    import wx
    from dialogs import recording_dialogs as rd
    real = network_monitor.NetworkMonitorServer
    monkeypatch.setattr(network_monitor, "NetworkMonitorServer", lambda: real(port=0, host="127.0.0.1"))
    said = []
    monkeypatch.setattr(wx, "MessageBox", lambda text, *a, **k: said.append(text))
    monkeypatch.setitem(sys.modules, "braille_support", None)
    lines = [SimpleNamespace(line_number=n, description=d, time_in_ms=0, time_out_ms=900)
             for n, d in ((1, "One"), (2, "Two"))]
    dlg = rd.StudioRecordingDialog(None, lines, use_network_monitor=True)
    server = dlg.network_server
    code = server.pairing_code
    assert code in said[0] and code in dlg.connection_details.GetValue()
    progress = {"progress_percent": 50, "current_line": 2, "total_lines": 2, "completed_lines": 1}
    dlg._update_ui(progress, "one", lines[1])
    assert server.current_data["current_line"]["description"] == "Two"
    assert dlg.get_session_report()   # what audio_editor asks for at the end
    dlg.Destroy()
    assert server.running is False
