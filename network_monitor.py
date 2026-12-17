"""
Network Monitor Support for SpeechCraft Studio
Allows voice actor's computer to serve as remote second monitor.

Server (NetworkMonitorServer):
  Runs on the director's machine (audio_editor.py side).
  Listens on port 8765, broadcasts JSON updates to all connected monitors.
  Handles multiple simultaneous client connections.
  Sends nothing until the other computer gives the session's pairing code
  (monitor_pairing.py).

Client (NetworkMonitorClient):
  Standalone wx.Frame that connects to the director's machine.
  Displays current line, progress, and status.
  Its line has the keyboard focus, so a Braille display shows it (reading_line.py).
"""

import socket
import threading
import json
import time
import wx
import sys

import monitor_pairing
import reading_line

MAX_WAITING = 20  # computers that may be pairing at the same time


class NetworkMonitorServer:
    """Server that broadcasts studio session data to remote monitors.
    
    Runs on the director's machine. The StudioRecordingDialog calls
    broadcast_update() whenever state changes, and all connected
    monitor clients receive the update via TCP JSON stream.
    """
    
    def __init__(self, port=8765, host='0.0.0.0'):
        self.port = port
        self.host = host
        self.running = False
        self.clients = []  # [socket, ...]
        self.clients_lock = threading.Lock()  # Guards all client list operations
        self.server_socket = None
        self.gatekeeper = monitor_pairing.Gatekeeper()
        self._waiting = threading.BoundedSemaphore(MAX_WAITING)
        self.current_data = {
            'status': 'Ready',
            'current_line': None,
            'progress': {
                'current_line': 0,
                'total_lines': 0,
                'progress_percent': 0
            },
            'transcription': ''
        }
    
    @property
    def pairing_code(self):
        """This session's code, as the director reads it out."""
        return monitor_pairing.shown(self.gatekeeper.code)

    def start_server(self):
        """Start the TCP server and return the LAN IP address for clients."""
        try:
            self.server_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if sys.platform != "win32":
                # On Windows this would let another program share the port.
                self.server_socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            # All interfaces, so the voice actor can connect from any machine on
            # the LAN. The pairing code decides who gets in.
            self.server_socket.bind((self.host, self.port))
            self.port = self.server_socket.getsockname()[1]
            self.server_socket.listen(5)
            self.server_socket.settimeout(1.0)  # Poll every 1s for clean shutdown
            self.running = True
            
            local_ip = self._get_lan_ip()
            print(f"Network monitor server started on {local_ip}:{self.port}")
            
            threading.Thread(target=self._accept_connections, daemon=True).start()
            return local_ip
            
        except OSError as e:
            print(f"Failed to start network server: {e}")
            return None
    
    def _get_lan_ip(self):
        """Get the LAN IP address of this machine.
        
        Tries multiple methods to handle different network configurations.
        """
        # Method 1: connect to a dummy address and read the local socket name
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(('8.8.8.8', 80))  # Doesn't actually send packets
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            pass
        
        # Method 2: gethostbyname (usually works on Windows)
        try:
            hostname = socket.gethostname()
            ip = socket.gethostbyname(hostname)
            # Reject loopback — loopback is useless for LAN connections
            if not ip.startswith(('127.', '0.')):
                return ip
        except Exception:
            pass
        
        # Method 3: scan common LAN ranges
        for hint in ('192.168.1.', '192.168.0.', '10.0.'):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.settimeout(0.1)
                s.connect((f'{hint}1', 53))
                ip = s.getsockname()[0]
                s.close()
                if not ip.startswith('127.'):
                    return ip
            except Exception:
                pass
        
        return '127.0.0.1'  # Fallback — won't work for LAN but tells user something is wrong
    
    def _accept_connections(self):
        """Accept incoming client connections."""
        while self.running:
            try:
                client_socket, addr = self.server_socket.accept()
                # Enable keepalive so dead connections are detected quickly
                client_socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

                if not self._waiting.acquire(blocking=False):
                    client_socket.close()
                    continue

                threading.Thread(
                    target=self._handle_client,
                    args=(client_socket, addr),
                    daemon=True
                ).start()
                
            except socket.timeout:
                continue  # Polling loop — check self.running and continue
            except OSError:
                if self.running:
                    pass  # Socket was closed during accept — expected on shutdown
                break
    
    def _handle_client(self, client_socket, addr):
        """Pair with one computer, send it the current state, then wait for it to leave."""
        try:
            try:
                paired = self.gatekeeper.admit(client_socket, addr[0])
            finally:
                self._waiting.release()
            if not paired or not self.running:
                return
            print(f"Voice actor monitor paired from {addr}")

            # Also the limit on sending, so a stuck computer can't hold up the director.
            client_socket.settimeout(5.0)
            with self.clients_lock:
                self._send_to_client(client_socket, self.current_data)
                self.clients.append(client_socket)

            while self.running:
                try:
                    if not client_socket.recv(1024):
                        break  # The voice actor closed their monitor
                except socket.timeout:
                    continue

        except OSError:
            pass  # Client disconnected or network error
        finally:
            self._drop(client_socket)

    def _drop(self, client_socket):
        with self.clients_lock:
            if client_socket in self.clients:
                self.clients.remove(client_socket)
        try:
            client_socket.close()
        except OSError:
            pass

    def _send_to_client(self, client_socket, data):
        """Send JSON data to one paired client. OSError if it has gone."""
        client_socket.sendall((json.dumps(data) + '\n').encode('utf-8'))

    def broadcast_update(self, data):
        """Broadcast update to all connected clients.
        
        Called by StudioRecordingDialog whenever state changes.
        Thread-safe — copies the client list under the lock.
        """
        with self.clients_lock:
            self.current_data.update(data)
            clients_snapshot = list(self.clients)

        for client in clients_snapshot:
            try:
                self._send_to_client(client, self.current_data)
            except OSError:
                self._drop(client)
    
    def stop_server(self):
        """Stop the server and disconnect all clients."""
        self.running = False
        
        with self.clients_lock:
            for client in self.clients:
                try:
                    client.close()
                except OSError:
                    pass
            self.clients = []
        
        if self.server_socket:
            try:
                self.server_socket.close()
            except OSError:
                pass


class NetworkMonitorClient(wx.Frame):
    """Client window that connects to the director's machine.
    
    Provides the voice actor with a live view of the current script line,
    session progress, and status updates. The current line keeps the focus,
    so a screen reader shows it on a Braille display.
    """
    
    def __init__(self, server_ip, code, port=8765):
        super().__init__(None, title="Voice Actor Monitor (Network)", size=(600, 500))
        # v1.3.6: accessible names on every interactive widget so NVDA
        # announces a meaningful description instead of "staticText" /
        # "frame" / "groupBox" / "gauge".
        self.SetName(
            "Voice Actor Monitor (Network) window. Read-only display for "
            "the voice actor in the studio, showing the current line to "
            "record, session progress, and director status."
        )

        self.server_ip = server_ip
        self.code = code
        self.port = port
        self.socket = None
        self.connected = False

        self.init_ui()
        self.connect_to_server()

    def init_ui(self):
        panel = wx.Panel(self)
        panel.SetName("Voice Actor Monitor (Network) panel")
        vbox = wx.BoxSizer(wx.VERTICAL)

        # Connection status
        self.connection_status = wx.StaticText(panel, label="Connecting...")
        self.connection_status.SetName("Connection status, connecting")
        status_font = self.connection_status.GetFont()
        status_font.SetPointSize(10)
        self.connection_status.SetFont(status_font)
        vbox.Add(self.connection_status, 0, wx.ALL | wx.ALIGN_CENTER, 5)

        # Large title
        title = wx.StaticText(panel, label="Voice Actor Monitor")
        title.SetName("Voice Actor Monitor, heading")
        title_font = title.GetFont()
        title_font.SetPointSize(18)
        title_font.SetWeight(wx.FONTWEIGHT_BOLD)
        title.SetFont(title_font)
        vbox.Add(title, 0, wx.ALL | wx.ALIGN_CENTER, 15)

        # Current line display
        line_box = wx.StaticBox(panel, label="Current Line to Record")
        line_box.SetName("Current line to record group")
        line_sizer = wx.StaticBoxSizer(line_box, wx.VERTICAL)

        self.current_line_text = wx.TextCtrl(
            panel,
            style=wx.TE_MULTILINE | wx.TE_READONLY,
            size=(-1, 200)
        )
        self.current_line_text.SetName(
            "Current line to record, read-only. Updated by the director."
        )
        line_font = self.current_line_text.GetFont()
        line_font.SetPointSize(14)
        line_font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.current_line_text.SetFont(line_font)
        line_sizer.Add(self.current_line_text, 1, wx.EXPAND | wx.ALL, 5)

        vbox.Add(line_sizer, 1, wx.EXPAND | wx.ALL, 10)

        # Progress display
        progress_box = wx.StaticBox(panel, label="Session Progress")
        progress_box.SetName("Session progress group")
        progress_sizer = wx.StaticBoxSizer(progress_box, wx.VERTICAL)

        self.progress_gauge = wx.Gauge(panel, range=100, size=(-1, 40))
        self.progress_gauge.SetName("Session progress gauge")
        progress_sizer.Add(self.progress_gauge, 0, wx.EXPAND | wx.ALL, 5)

        self.progress_text = wx.StaticText(panel, label="Waiting for session...")
        self.progress_text.SetName("Session progress, waiting for session")
        progress_font = self.progress_text.GetFont()
        progress_font.SetPointSize(12)
        self.progress_text.SetFont(progress_font)
        progress_sizer.Add(self.progress_text, 0, wx.ALL | wx.ALIGN_CENTER, 5)

        vbox.Add(progress_sizer, 0, wx.EXPAND | wx.ALL, 10)

        # Status display
        self.status_text = wx.StaticText(panel, label="Ready")
        self.status_text.SetName("Director status, ready")
        status_font = self.status_text.GetFont()
        status_font.SetPointSize(14)
        status_font.SetWeight(wx.FONTWEIGHT_BOLD)
        self.status_text.SetFont(status_font)
        vbox.Add(self.status_text, 0, wx.ALL | wx.ALIGN_CENTER, 15)

        panel.SetSizer(vbox)
    
    def connect_to_server(self):
        """Connect to the director's computer in a background thread."""
        def connect_worker():
            try:
                self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
                self.socket.settimeout(10.0)  # Initial connection timeout
                self.socket.connect((self.server_ip, self.port))
                outcome, first = monitor_pairing.pair(self.socket, self.code)
                if outcome != "paired":
                    self.socket.close()
                    wx.CallAfter(self._not_paired, outcome)
                    return
                self.socket.settimeout(None)  # No timeout on recv after connect
                self.connected = True
                wx.CallAfter(self.current_line_text.SetFocus)

                wx.CallAfter(self.connection_status.SetLabel, f"Connected to {self.server_ip}")
                # v1.3.6: re-call SetName so NVDA re-announces the new state
                wx.CallAfter(
                    self.connection_status.SetName,
                    f"Connection status: connected to {self.server_ip}",
                )
                self._receive_data(first)

            except (OSError, ValueError) as e:
                wx.CallAfter(
                    self.connection_status.SetLabel,
                    f"Connection failed: {e}"
                )
                wx.CallAfter(
                    self.connection_status.SetName,
                    f"Connection status: connection failed, {e}",
                )

        threading.Thread(target=connect_worker, daemon=True).start()

    def _not_paired(self, outcome):
        """Say why, and offer another go when the code was wrong."""
        if not self:
            return  # The window was closed while it was pairing
        problem = monitor_pairing.PROBLEMS[outcome]
        self.connection_status.SetLabel(problem)
        self.connection_status.SetName(f"Connection status: {problem}")
        if outcome == "wrong":
            code = ask_for_code(self, problem)
            if code:
                self.code = code
                self.connection_status.SetLabel("Connecting...")
                self.connection_status.SetName("Connection status, connecting")
                self.connect_to_server()
        else:
            wx.MessageBox(problem, "Not connected", wx.ICON_WARNING, self)

    def _receive_data(self, first=b""):
        """Receive JSON updates from the server and update the UI."""
        buffer = first
        while self.connected:
            try:
                while b'\n' in buffer:
                    line, buffer = buffer.split(b'\n', 1)
                    if line.strip():
                        try:
                            update = json.loads(line)
                            wx.CallAfter(self._update_ui, update)
                        except ValueError:
                            pass

                data = self.socket.recv(4096)
                if not data:
                    break  # Server closed connection
                buffer += data

            except OSError:
                break  # Network error or server closed connection

        self.connected = False
        wx.CallAfter(self.connection_status.SetLabel, "Disconnected")
        # v1.3.6: re-call SetName so NVDA re-announces the disconnect state
        wx.CallAfter(
            self.connection_status.SetName,
            "Connection status: disconnected",
        )

    def _update_ui(self, data):
        """Update UI with received server data."""
        if 'status' in data:
            status = data['status']
            self.status_text.SetLabel(status)
            # v1.3.6: re-call SetName so NVDA re-announces the director status
            self.status_text.SetName(f"Director status: {status}")

        if 'progress' in data:
            progress = data['progress']
            self.progress_gauge.SetValue(int(progress.get('progress_percent', 0)))
            current = progress.get('current_line', 0)
            total = progress.get('total_lines', 0)
            self.progress_text.SetLabel(f"Line {current} of {total}")
            # v1.3.6: re-call SetName on every progress tick so NVDA re-speaks
            self.progress_text.SetName(
                f"Session progress: line {current} of {total}"
            )

        if 'current_line' in data and data['current_line']:
            line = data['current_line']
            redo = str(data.get('status', '')).startswith('REDO')
            number, text = line.get('line_number', '?'), line.get('description', 'No description')
            shown = self.current_line_text.GetValue()
            # Every update carries the line: only a new line, or the start of
            # a redo, sends the reader back to its beginning.
            if redo or shown != reading_line.line_text(number, text, redo=True):
                reading_line.show(self.current_line_text, reading_line.line_text(
                    number, text, redo, data.get('progress', {}).get('note', '')), again=redo)


def ask_for_code(parent, problem=""):
    """The pairing code from the director, or "" when cancelled."""
    question = "Enter the pairing code shown on the director's computer (6 digits):"
    with wx.TextEntryDialog(parent, f"{problem}\n\n{question}" if problem else question, "Pairing code") as dlg:
        return monitor_pairing.clean(dlg.GetValue()) if dlg.ShowModal() == wx.ID_OK else ""


def start_network_monitor_client():
    """Start the network monitor client application.
    
    Called as a standalone script (python network_monitor.py) or launched
    from audio_editor.py when the voice actor is on a separate machine.
    """
    app = wx.App()
    
    dlg = wx.TextEntryDialog(
        None,
        "Enter director's computer IP address:",
        "Connect to Studio"
    )
    if dlg.ShowModal() == wx.ID_OK:
        server_ip = dlg.GetValue().strip()
        code = ask_for_code(None) if server_ip else ""
        if code:
            frame = NetworkMonitorClient(server_ip, code)
            frame.Show()
            app.MainLoop()
    
    dlg.Destroy()


if __name__ == "__main__":
    start_network_monitor_client()