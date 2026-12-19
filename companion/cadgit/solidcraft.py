"""SolidCraft's local control channel (docs/control-protocol.md): one JSON object per line over
127.0.0.1, the first request carrying the launch token. Used to open designs, export STEP and hear
`design.saved` so a save can ask for a comment."""
from __future__ import annotations

import json
import socket
import threading
import time
from typing import Callable

from .config import solidcraft_control_dir


class SolidCraftError(Exception):
    pass


def _endpoint() -> tuple[int, str]:
    d = solidcraft_control_dir()
    try:
        port = int((d / "current.port").read_text().strip())
        token = (d / f"{port}.token").read_text().strip()
    except (OSError, ValueError) as e:
        raise SolidCraftError("SolidCraft isn't running (or its control channel is turned off in Preferences).") from e
    return port, token


class Control:
    """A short-lived request connection."""

    def call(self, method: str, params: dict | None = None, timeout: float = 60) -> dict:
        # SolidCraft serves at most 16 control connections; when it's full, wait a moment and retry.
        for attempt in range(6):
            try:
                return self._call(method, params, timeout)
            except SolidCraftError as e:
                if "too many connections" not in str(e) or attempt == 5:
                    raise
                time.sleep(0.5 * (attempt + 1))
        raise SolidCraftError("SolidCraft is busy")

    def _call(self, method: str, params: dict | None, timeout: float) -> dict:
        port, token = _endpoint()
        req = {"id": 1, "method": method, "params": params or {}, "token": token}
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
                s.sendall((json.dumps(req) + "\n").encode())
                buf = b""
                while b"\n" not in buf:
                    chunk = s.recv(65536)
                    if not chunk:
                        break
                    buf += chunk
        except OSError as e:
            raise SolidCraftError(f"Can't reach SolidCraft: {e}") from e
        reply = json.loads(buf.split(b"\n", 1)[0] or b"{}")
        if not reply.get("ok"):
            raise SolidCraftError(str(reply.get("error", "SolidCraft refused the request")))
        return reply.get("result") or {}

    def execute(self, command: str, params: dict | None = None) -> dict:
        return self.call("engine.execute", {"command": command, "params": params or {}})

    def running(self) -> bool:
        try:
            _endpoint()
            self.execute("doc.info")
            return True
        except Exception:
            return False

    def open(self, path: str) -> dict:
        return self.execute("doc.open", {"path": path})

    def info(self) -> dict:
        return self.execute("doc.info")

    def export_step(self, path: str) -> dict:
        return self.execute("file.export", {"path": path, "format": "step"})


class Listener(threading.Thread):
    """Follows SolidCraft's events (`design.saved`, `design.opened`) and reconnects when the app
    restarts. Callbacks run on this thread."""

    def __init__(self, on_event: Callable[[str, dict], None], on_state: Callable[[bool], None]):
        super().__init__(daemon=True, name="solidcraft-listener")
        self.on_event = on_event
        self.on_state = on_state
        self._stop = threading.Event()
        self.connected = False

    def stop(self) -> None:
        self._stop.set()

    def _set(self, up: bool) -> None:
        if up != self.connected:
            self.connected = up
            try:
                self.on_state(up)
            except Exception:
                pass

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                port, token = _endpoint()
                with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
                    s.sendall((json.dumps({"id": 1, "method": "control.subscribe", "params": {}, "token": token}) + "\n").encode())
                    s.settimeout(2)
                    buf = b""
                    while not self._stop.is_set():
                        try:
                            chunk = s.recv(65536)
                        except socket.timeout:
                            continue
                        if not chunk:
                            break
                        buf += chunk
                        while b"\n" in buf:
                            line, buf = buf.split(b"\n", 1)
                            try:
                                msg = json.loads(line)
                            except ValueError:
                                continue
                            if "event" in msg:
                                try:
                                    self.on_event(msg["event"], msg.get("params") or {})
                                except Exception:
                                    pass
                            elif msg.get("id") == 1:
                                self._set(bool(msg.get("ok")))
                                if not msg.get("ok"):
                                    break
            except (SolidCraftError, OSError):
                pass
            self._set(False)
            self._stop.wait(5)
