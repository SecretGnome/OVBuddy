"""BLE JSON line protocol (REFERENCE.md)."""

from __future__ import annotations

import base64
import json
from typing import Any, Callable, Dict, List, Optional

from .state import Heartbeat


class ProtocolHandler:
    def __init__(
        self,
        on_heartbeat: Callable[[Heartbeat], None],
        on_send: Callable[[dict], None],
        passcode: str = "",
    ):
        self.on_heartbeat = on_heartbeat
        self.on_send = on_send
        self._rx_buf = ""
        self.owner_name = ""
        self.device_name = "Claude"
        self._char_xfer: Optional[Dict[str, Any]] = None
        self._passcode = passcode
        # No passcode configured → always authenticated (backward-compatible)
        self._authenticated = (passcode == "")

    def reset_auth(self) -> None:
        """Reset to the initial auth state. Call when a session ends (heartbeat goes stale)."""
        self._authenticated = (self._passcode == "")

    def reset_session(self) -> None:
        """Reset per-connection state for a new incoming BLE connection.

        Clears the RX buffer so leftover bytes from the previous session (e.g.
        a partial packet if the client disconnected mid-write) don't corrupt the
        first message of the new session.
        """
        self._rx_buf = ""
        self._authenticated = (self._passcode == "")
        self._char_xfer = None

    def feed_bytes(self, data: bytes):
        self._rx_buf += data.decode("utf-8", errors="replace")
        while "\n" in self._rx_buf:
            line, self._rx_buf = self._rx_buf.split("\n", 1)
            line = line.strip()
            if line:
                self._handle_line(line)

    def _handle_line(self, line: str):
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            return
        if not isinstance(obj, dict):
            return
        if "total" in obj or "msg" in obj:
            if self._authenticated:
                self.on_heartbeat(Heartbeat.from_dict(obj))
            return
        if obj.get("evt") == "turn":
            return
        if "time" in obj and isinstance(obj["time"], list):
            return
        cmd = obj.get("cmd")
        if cmd == "auth":
            code = str(obj.get("code", ""))
            ok = (self._passcode == "" or code == self._passcode)
            self._authenticated = ok
            self.on_send({"ack": "auth", "ok": ok, "n": 0})
            return
        if cmd == "owner":
            self.owner_name = str(obj.get("name", ""))
            self.on_send({"ack": "owner", "ok": True, "n": 0})
        elif cmd == "name":
            self.device_name = str(obj.get("name", self.device_name))
            self.on_send({"ack": "name", "ok": True, "n": 0})
        elif cmd == "status":
            self._handle_status()
        elif cmd == "unpair":
            self.on_send({"ack": "unpair", "ok": True, "n": 0})
        elif cmd == "char_begin":
            self._char_xfer = {"name": obj.get("name", ""), "total": int(obj.get("total", 0)), "files": []}
            self.on_send({"ack": "char_begin", "ok": True, "n": 0})
        elif cmd == "file" and self._char_xfer is not None:
            self._char_xfer["current"] = {"path": obj.get("path", ""), "size": int(obj.get("size", 0)), "data": b""}
            self.on_send({"ack": "file", "ok": True, "n": 0})
        elif cmd == "chunk" and self._char_xfer is not None and "current" in self._char_xfer:
            chunk = base64.b64decode(obj.get("d", ""))
            self._char_xfer["current"]["data"] += chunk
            n = len(self._char_xfer["current"]["data"])
            self.on_send({"ack": "chunk", "ok": True, "n": n})
        elif cmd == "file_end" and self._char_xfer is not None:
            self._char_xfer["files"].append(self._char_xfer.pop("current"))
            self.on_send({"ack": "file_end", "ok": True, "n": 0})
        elif cmd == "char_end" and self._char_xfer is not None:
            self.on_send({"ack": "char_end", "ok": True, "n": 0})
            self._char_xfer = None

    def _handle_status(self, stats_data: Optional[dict] = None):
        data = {
            "name": self.device_name,
            "sec": self._authenticated,
            "bat": {"pct": 100, "mV": 5000, "mA": -100, "usb": True},
            "sys": {"up": int(__import__("time").time()) % 86400, "heap": 0},
        }
        if stats_data:
            data["stats"] = stats_data
        self.on_send({"ack": "status", "ok": True, "data": data})

    def send_permission(self, prompt_id: str, decision: str):
        self.on_send({"cmd": "permission", "id": prompt_id, "decision": decision})

    def format_line(self, obj: dict) -> bytes:
        return (json.dumps(obj, separators=(",", ":")) + "\n").encode("utf-8")
