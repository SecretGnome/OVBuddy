#!/usr/bin/env python3
"""
claude-buddy-bridge
───────────────────
Connects Claude Code (CLI) to a Claude Desktop Buddy-compatible device
(Raspberry Pi, M5StickC, etc.) over Bluetooth LE using the same Nordic
UART Service JSON protocol as the official Claude Desktop app.

Hookup: runs as an MCP stdio server that Claude Code spawns. It receives
all tool-use events from the Claude Code session and translates them into
BLE heartbeat snapshots + permission prompts — identical to what Claude
Desktop would send — so the Pi firmware works unchanged.

Usage:
    claude --mcp-server buddy:python3 bridge.py
    or add to ~/.config/claude/mcp_servers.json (see README)
"""

import asyncio
import json
import os
import sys
import time
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError


class AuthFailedError(Exception):
    """Raised when the Pi rejects our passcode."""


def _load_passcode() -> Optional[str]:
    """Return CLAUDE_BUDDY_PASSCODE from env / .env, or None if not set anywhere."""
    val = os.environ.get("CLAUDE_BUDDY_PASSCODE")
    if val is not None:
        return val
    # Try .env next to this script, then cwd
    for base in (Path(__file__).parent, Path.cwd()):
        env_file = base / ".env"
        if env_file.is_file():
            try:
                for raw in env_file.read_text(encoding="utf-8").splitlines():
                    line = raw.strip()
                    if line.startswith("CLAUDE_BUDDY_PASSCODE="):
                        return line.split("=", 1)[1].strip().strip('"').strip("'")
            except OSError:
                pass
    return None

# ── NUS UUIDs (Nordic UART Service) ──────────────────────────────────────────
NUS_SERVICE   = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX        = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # desktop → device (write)
NUS_TX        = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # device → desktop (notify)

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="[buddy-bridge] %(levelname)s %(message)s",
    stream=sys.stderr,
)
log = logging.getLogger("buddy-bridge")


# ── Session state ─────────────────────────────────────────────────────────────
@dataclass
class SessionState:
    total: int = 0
    running: int = 0
    waiting: int = 0
    msg: str = "idle"
    entries: list = field(default_factory=list)
    tokens: int = 0
    tokens_today: int = 0
    pending_prompt: Optional[dict] = None   # {id, tool, hint}
    pending_futures: dict = field(default_factory=dict)  # id → asyncio.Future

    def heartbeat(self) -> dict:
        snap = {
            "total":        self.total,
            "running":      self.running,
            "waiting":      self.waiting,
            "msg":          self.msg,
            "entries":      self.entries[-5:],          # newest first, capped at 5
            "tokens":       self.tokens,
            "tokens_today": self.tokens_today,
        }
        if self.pending_prompt:
            snap["prompt"] = self.pending_prompt
        return snap


# ── BLE connection ─────────────────────────────────────────────────────────────
class BLELink:
    """Manages the BLE connection to the Pi buddy device."""

    def __init__(self, state: SessionState, passcode: Optional[str] = None):
        self.state = state
        self.client: Optional[BleakClient] = None
        self._rx_buf = b""
        self._connected = False
        self._passcode = passcode  # None = no auth; "" = send empty code
        self._auth_future: Optional[asyncio.Future] = None

    async def find_devices(self, timeout: float = 10.0) -> list:
        """Scan and return all devices advertising a name starting with 'Claude'."""
        log.info("Scanning for Claude buddy device(s)…")
        devices = await BleakScanner.discover(timeout=timeout)
        candidates = [d for d in devices if (d.name or "").startswith("Claude")]
        if candidates:
            for d in candidates:
                log.info("Found: %s  [%s]", d.name, d.address)
        else:
            log.warning("No Claude buddy found in scan.")
        return candidates

    def _on_rx(self, _handle, data: bytearray):
        """Called whenever the device sends us data over TX characteristic."""
        self._rx_buf += bytes(data)
        while b"\n" in self._rx_buf:
            line, self._rx_buf = self._rx_buf.split(b"\n", 1)
            try:
                msg = json.loads(line.decode())
                asyncio.get_event_loop().create_task(self._handle_device_msg(msg))
            except json.JSONDecodeError:
                log.debug("Unparseable line from device: %r", line)

    async def _handle_device_msg(self, msg: dict):
        """Handle messages arriving from the Pi (button presses, acks, status)."""
        # Auth ack
        if msg.get("ack") == "auth":
            if self._auth_future and not self._auth_future.done():
                self._auth_future.set_result(bool(msg.get("ok", False)))
            return

        # Permission decision from button press
        if msg.get("cmd") == "permission":
            req_id   = msg.get("id")
            decision = msg.get("decision")  # "once" or "deny"
            fut = self.state.pending_futures.pop(req_id, None)
            if fut and not fut.done():
                fut.set_result(decision)
                log.info("Permission decision from device: %s → %s", req_id, decision)
            return

        # Status poll
        if msg.get("cmd") == "status":
            await self.send({
                "ack": "status", "ok": True,
                "data": {
                    "name": "claude-buddy-bridge",
                    "sec":  self._passcode is not None,
                    "sys":  {"up": int(time.time()), "heap": 0},
                    "stats": {"appr": 0, "deny": 0, "vel": 0, "nap": 0, "lvl": 1},
                }
            })
            return

        # Generic ack — nothing needed
        if "ack" in msg:
            log.debug("Ack: %s ok=%s", msg.get("ack"), msg.get("ok"))

    async def connect(self, address: str):
        self.client = BleakClient(address, disconnected_callback=self._on_disconnect)
        await self.client.connect()
        await self.client.start_notify(NUS_TX, self._on_rx)
        self._connected = True
        log.info("Connected to %s", address)

        # Time sync on connect
        now = int(time.time())
        tz_offset = -time.timezone  # seconds east of UTC
        await self.send({"time": [now, tz_offset]})

        # Auth handshake (only when passcode is configured)
        if self._passcode is not None:
            loop = asyncio.get_event_loop()
            self._auth_future = loop.create_future()
            await self.send({"cmd": "auth", "code": self._passcode})
            try:
                ok = await asyncio.wait_for(self._auth_future, timeout=5.0)
                if not ok:
                    log.warning("Wrong passcode for %s — disconnecting.", address)
                    await self.client.disconnect()
                    raise AuthFailedError(address)
                log.info("Authenticated with %s.", address)
            except asyncio.TimeoutError:
                # Old firmware without auth support — proceed anyway
                log.info("Auth timeout for %s — old firmware, proceeding.", address)
            finally:
                self._auth_future = None

    def _on_disconnect(self, _client):
        self._connected = False
        log.warning("Device disconnected — will attempt reconnect.")

    async def send(self, obj: dict):
        if not self._connected or self.client is None:
            return
        payload = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        # BLE MTU is typically 20 bytes for notifications; chunk writes
        for i in range(0, len(payload), 20):
            await self.client.write_gatt_char(NUS_RX, payload[i:i+20], response=False)

    async def send_heartbeat(self):
        await self.send(self.state.heartbeat())

    @property
    def connected(self):
        return self._connected


# ── MCP stdio server ──────────────────────────────────────────────────────────
class MCPServer:
    """
    Minimal MCP stdio server.

    Claude Code talks MCP (JSON-RPC 2.0) over stdin/stdout. We implement
    just enough to register as a server and receive tool-use notifications.

    Reference: https://modelcontextprotocol.io/specification
    """

    def __init__(self, state: SessionState, ble: BLELink):
        self.state = state
        self.ble = ble
        self._req_counter = 0

    async def run(self):
        loop = asyncio.get_event_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)

        while True:
            try:
                line = await reader.readline()
                if not line:
                    break
                msg = json.loads(line.decode())
                await self._dispatch(msg)
            except (json.JSONDecodeError, EOFError):
                break

    async def _dispatch(self, msg: dict):
        method = msg.get("method", "")
        msg_id = msg.get("id")

        # ── Initialisation handshake ──────────────────────────────────────────
        if method == "initialize":
            await self._reply(msg_id, {
                "protocolVersion": "2024-11-05",
                "serverInfo": {"name": "claude-buddy-bridge", "version": "1.0.0"},
                "capabilities": {},
            })
            return

        if method == "notifications/initialized":
            log.info("MCP session initialised with Claude Code.")
            self.state.total = 1
            self.state.running = 0
            self.state.msg = "ready"
            await self.ble.send_heartbeat()
            return

        # ── Tool-use lifecycle ────────────────────────────────────────────────
        if method == "notifications/tools/call_start":
            params = msg.get("params", {})
            tool   = params.get("name", "tool")
            hint   = params.get("hint", "")
            req_id = params.get("id", f"req_{int(time.time()*1000)}")

            self.state.running = 1
            self.state.msg = f"running: {tool}"
            self.state.entries.insert(0, f"{_hhmm()} {hint or tool}")
            await self.ble.send_heartbeat()
            return

        if method == "notifications/tools/call_end":
            params = msg.get("params", {})
            self.state.running = max(0, self.state.running - 1)
            self.state.msg = "idle" if self.state.running == 0 else self.state.msg
            tokens = params.get("output_tokens", 0)
            self.state.tokens += tokens
            self.state.tokens_today += tokens
            await self.ble.send_heartbeat()
            return

        # ── Permission prompts ────────────────────────────────────────────────
        if method == "notifications/permission/request":
            params = msg.get("params", {})
            req_id = params.get("id", f"req_{int(time.time()*1000)}")
            tool   = params.get("tool", "tool")
            hint   = params.get("hint", "")

            fut = asyncio.get_event_loop().create_future()
            self.state.pending_futures[req_id] = fut
            self.state.pending_prompt = {"id": req_id, "tool": tool, "hint": hint}
            self.state.waiting = 1
            self.state.msg = f"approve: {tool}"
            await self.ble.send_heartbeat()

            # Wait for Pi button press (or timeout after 60 s → auto-deny)
            try:
                decision = await asyncio.wait_for(fut, timeout=60.0)
            except asyncio.TimeoutError:
                decision = "deny"
                log.warning("Permission request %s timed out — denying.", req_id)

            self.state.pending_prompt = None
            self.state.waiting = 0
            self.state.running = max(0, self.state.running - 1)
            self.state.msg = "idle"
            await self.ble.send_heartbeat()

            # Send the decision back to Claude Code via MCP
            await self._notify("notifications/permission/response", {
                "id": req_id,
                "decision": decision,
            })
            return

        # ── Turn events (assistant text / tool results) ───────────────────────
        if method == "notifications/turn":
            params = msg.get("params", {})
            content = params.get("content", [])
            payload = {"evt": "turn", "role": "assistant", "content": content}
            raw = json.dumps(payload)
            if len(raw.encode()) <= 4096:
                await self.ble.send(payload)
            return

        # ── Default: ignore ───────────────────────────────────────────────────
        log.debug("Unhandled MCP method: %s", method)

    async def _reply(self, req_id, result: dict):
        msg = {"jsonrpc": "2.0", "id": req_id, "result": result}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()

    async def _notify(self, method: str, params: dict):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


# ── Heartbeat keepalive ────────────────────────────────────────────────────────
async def keepalive_loop(ble: BLELink, state: SessionState, interval: float = 10.0):
    """Send a heartbeat snapshot every 10 s so the device stays alive."""
    while True:
        await asyncio.sleep(interval)
        if ble.connected:
            await ble.send_heartbeat()


# ── Reconnect / discovery loop ────────────────────────────────────────────────
async def reconnect_loop(ble: BLELink, scan_timeout: float = 10.0, retry_interval: float = 5.0):
    """Continuously ensure BLE connection — re-scans when no address is known."""
    address: Optional[str] = None
    while True:
        if not ble.connected:
            if address is None:
                candidates = await ble.find_devices(timeout=scan_timeout)
                for device in candidates:
                    try:
                        await ble.connect(device.address)
                        address = device.address
                        break
                    except AuthFailedError:
                        log.info("Auth failed for %s — trying next device.", device.address)
                    except (BleakError, OSError) as e:
                        log.warning("Connect failed for %s: %s — trying next.", device.address, e)
                if not ble.connected:
                    log.warning("No device connected — retrying scan in %ss", retry_interval)
            else:
                try:
                    log.info("Attempting reconnect to %s…", address)
                    await ble.connect(address)
                except (BleakError, OSError) as e:
                    log.warning("Reconnect failed: %s — re-scanning.", e)
                    address = None  # fall back to full scan next iteration
        await asyncio.sleep(retry_interval)


# ── Helpers ────────────────────────────────────────────────────────────────────
def _hhmm() -> str:
    t = time.localtime()
    return f"{t.tm_hour:02d}:{t.tm_min:02d}"


# ── Entry point ────────────────────────────────────────────────────────────────
async def main():
    passcode = _load_passcode()
    if passcode is not None:
        log.info("Passcode configured (%s chars).", len(passcode) if passcode else "empty")

    state = SessionState()
    ble   = BLELink(state, passcode=passcode)
    mcp   = MCPServer(state, ble)

    await asyncio.gather(
        asyncio.create_task(mcp.run()),
        asyncio.create_task(keepalive_loop(ble, state)),
        asyncio.create_task(reconnect_loop(ble)),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
