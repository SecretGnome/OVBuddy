#!/bin/bash
# install-terminal-buddy-standalone.sh
#
# Self-contained installer for Terminal Buddy (Claude Code CLI → Pi LCD buddy).
# No other files needed — everything is embedded in this script.
#
# Usage:
#   bash install-terminal-buddy-standalone.sh [TARGET_PROJECT_DIR]
#
#   TARGET_PROJECT_DIR  The project where you use Claude Code.
#                       Defaults to the current directory.
#
# What it installs:
#   Option A — BLE bridge (full parity with Claude Desktop):
#     ~/.claude-buddy/bridge.py        MCP server Claude Code spawns automatically.
#     Connects to the Pi over BLE and forwards session state + approve/deny.
#     Requires: pip3 install bleak   (done automatically below)
#
#   Option B — HTTP hooks (lightweight fallback, no BLE):
#     <project>/.claude/hooks/terminal_buddy.py
#     <project>/.claude/settings.json   (hooks + MCP server config merged in)
#     Uses only Python stdlib. Sends heartbeats to the Pi over WiFi (HTTP).
#
# Requirements: Python 3.8+, pip3

set -e

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; BOLD='\033[1m'; NC='\033[0m'

# ── Target project ────────────────────────────────────────────────────────────
TARGET_DIR="${1:-$(pwd)}"
mkdir -p "$TARGET_DIR"
TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"

echo ""
echo -e "${BOLD}Terminal Buddy — standalone installer${NC}"
echo -e "────────────────────────────────────────────────────"
echo -e "  Target project: ${BLUE}${TARGET_DIR}${NC}"
echo ""

# ── Step 1: write bridge.py ───────────────────────────────────────────────────
echo -e "${YELLOW}[1/4] Installing BLE bridge to ~/.claude-buddy/bridge.py ...${NC}"
BUDDY_HOME="$HOME/.claude-buddy"
mkdir -p "$BUDDY_HOME"

cat > "$BUDDY_HOME/bridge.py" << 'CLAUDE_BUDDY_BRIDGE_PY'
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


# ── Reconnect loop ─────────────────────────────────────────────────────────────
async def reconnect_loop(ble: BLELink, address: str, interval: float = 5.0):
    while True:
        if not ble.connected:
            try:
                log.info("Attempting reconnect to %s…", address)
                await ble.connect(address)
            except (BleakError, OSError) as e:
                log.warning("Reconnect failed: %s — retrying in %ss", e, interval)
        await asyncio.sleep(interval)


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

    # Find the Pi buddy(ies) over BLE and pick the one that accepts our passcode
    address: Optional[str] = None
    candidates = await ble.find_devices(timeout=10.0)
    if not candidates:
        log.error(
            "No Claude buddy device found.\n"
            "Make sure the Pi is on and advertising 'Claude*' over BLE."
        )
    else:
        for device in candidates:
            try:
                await ble.connect(device.address)
                address = device.address
                break
            except AuthFailedError:
                log.info("Auth failed for %s — trying next device.", device.address)
            except (BleakError, OSError) as e:
                log.warning("Connect failed for %s: %s — trying next.", device.address, e)
        if address is None:
            log.error("Could not authenticate with any Claude buddy device.")

    mcp = MCPServer(state, ble)

    tasks = [
        asyncio.create_task(mcp.run()),
        asyncio.create_task(keepalive_loop(ble, state)),
    ]
    if address:
        tasks.append(asyncio.create_task(reconnect_loop(ble, address)))

    await asyncio.gather(*tasks)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
CLAUDE_BUDDY_BRIDGE_PY
echo -e "${GREEN}  ✓ bridge.py → ${BUDDY_HOME}/bridge.py${NC}"

# ── Step 2: write terminal_buddy.py hook ─────────────────────────────────────
echo ""
echo -e "${YELLOW}[2/4] Installing HTTP hook to .claude/hooks/terminal_buddy.py ...${NC}"
HOOKS_DIR="$TARGET_DIR/.claude/hooks"
mkdir -p "$HOOKS_DIR"
HOOK_DEST="$HOOKS_DIR/terminal_buddy.py"

cat > "$HOOK_DEST" << 'CLAUDE_BUDDY_HOOK_PY'
#!/usr/bin/env python3
"""
Claude Code hook bridge for Terminal Buddy.

Reads a Claude Code hook event from stdin, maps it to a heartbeat payload,
and POSTs it to the Pi's /api/terminal-buddy/heartbeat endpoint so the
ClaudeBuddy display reacts in real time.

Pi URL resolution order:
  1. CLAUDE_BUDDY_PI_URL environment variable
  2. PI_HOST variable from the project .env file  ->  http://<PI_HOST>:8080
  3. Fallback: http://ovbuddy.local:8080

Session-level counters (turn count, token accumulation) are persisted in
~/.claude_terminal_buddy_state.json between hook calls within a session.
SessionStart resets them; SessionEnd clears the file so the display goes to
SLEEP naturally when the heartbeat becomes stale after 30 s.

Passcode resolution order (sent as X-Claude-Buddy-Passcode header):
  1. CLAUDE_BUDDY_PASSCODE environment variable
  2. CLAUDE_BUDDY_PASSCODE from .env file (project root or home dir)
  3. Not sent when not set (Pi must have empty passcode)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

_STATE_FILE = os.path.expanduser("~/.claude_terminal_buddy_state.json")


def _load_state() -> dict:
    try:
        with open(_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        with open(_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception:
        pass


def _resolve_passcode() -> str | None:
    """Return passcode from env / .env, or None if not configured."""
    val = os.environ.get("CLAUDE_BUDDY_PASSCODE")
    if val is not None:
        return val
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(hook_dir))
    for env_dir in (project_root, os.path.expanduser("~")):
        env_file = os.path.join(env_dir, ".env")
        if os.path.isfile(env_file):
            try:
                with open(env_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("CLAUDE_BUDDY_PASSCODE="):
                            return line.split("=", 1)[1].strip().strip("'\"")
            except Exception:
                pass
    return None


def _resolve_pi_url() -> str:
    url = os.environ.get("CLAUDE_BUDDY_PI_URL", "").strip()
    if url:
        return url.rstrip("/")
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(hook_dir))
    env_file = os.path.join(project_root, ".env")
    if os.path.isfile(env_file):
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("PI_HOST="):
                        host = line.split("=", 1)[1].strip().strip("'\"")
                        if host:
                            return f"http://{host}:8080"
        except Exception:
            pass
    return "http://ovbuddy.local:8080"


def _tool_msg(tool_name: str, tool_input: dict) -> str:
    if tool_name == "Bash":
        cmd = str(tool_input.get("command", "")).strip()
        return f"$ {cmd[:72]}"
    if tool_name in ("Read", "Write", "Edit", "StrReplace"):
        path = tool_input.get("path", tool_input.get("file_path", ""))
        return f"{tool_name}: {path}"
    if tool_name == "Glob":
        return f"Glob: {tool_input.get('glob_pattern', '')}"
    if tool_name == "Grep":
        return f"Grep: {tool_input.get('pattern', '')}"
    if tool_name == "WebSearch":
        return f"Search: {tool_input.get('search_term', '')[:60]}"
    return tool_name


def map_event(event_name: str, event: dict) -> dict | None:
    state = _load_state()

    if event_name == "SessionStart":
        _save_state({"total": 0, "running": 0, "waiting": 0, "tokens": 0})
        return {
            "total": 0, "running": 0, "waiting": 0,
            "msg": "Claude Code session started",
            "entries": [], "tokens": 0, "tokens_today": 0, "prompt": None,
        }

    if event_name == "SessionEnd":
        _save_state({})
        return None

    if event_name == "PreToolUse":
        tool_name = event.get("tool_name", "tool")
        tool_input = event.get("tool_input") or {}
        msg = _tool_msg(tool_name, tool_input)
        state["running"] = 1
        state["waiting"] = 0
        state.setdefault("total", 0)
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 1, "waiting": 0,
            "msg": msg, "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    if event_name == "PermissionRequest":
        tool_name = event.get("tool_name", "tool")
        tool_input = event.get("tool_input") or {}
        tool_use_id = event.get("tool_use_id", "")
        state["running"] = 0
        state["waiting"] = 1
        state.setdefault("total", 0)
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 1,
            "msg": f"Permission: {tool_name}",
            "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": {
                "id": tool_use_id,
                "tool": tool_name,
                "description": _tool_msg(tool_name, tool_input),
            },
        }

    if event_name in ("PostToolUse", "PostToolBatch"):
        state["running"] = 0
        state["waiting"] = 0
        state["total"] = max(1, state.get("total", 0))
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 0,
            "msg": "", "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    if event_name == "Stop":
        last_msg = str(event.get("last_assistant_message", "")).strip()
        last_msg = last_msg.split("\n")[0][:80]
        state["running"] = 0
        state["waiting"] = 0
        state["total"] = state.get("total", 0) + 1
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 0,
            "msg": last_msg, "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    return None


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    event_name = event.get("hook_event_name", "")
    heartbeat = map_event(event_name, event)
    if heartbeat is None:
        sys.exit(0)

    pi_url = _resolve_pi_url()
    endpoint = f"{pi_url}/api/terminal-buddy/heartbeat"

    headers: dict = {"Content-Type": "application/json"}
    passcode = _resolve_passcode()
    if passcode is not None:
        headers["X-Claude-Buddy-Passcode"] = passcode

    try:
        payload = json.dumps(heartbeat).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3):
            pass
    except Exception:
        pass  # fail open — never block Claude Code

    sys.exit(0)


if __name__ == "__main__":
    main()
CLAUDE_BUDDY_HOOK_PY
chmod +x "$HOOK_DEST"
echo -e "${GREEN}  ✓ terminal_buddy.py → .claude/hooks/terminal_buddy.py${NC}"

# ── Step 3: install bleak ─────────────────────────────────────────────────────
echo ""
echo -e "${YELLOW}[3/4] Checking Python dependency: bleak ...${NC}"
if python3 -c "import bleak" 2>/dev/null; then
    BLEAK_VER=$(python3 -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
    echo -e "${GREEN}  ✓ bleak already installed (${BLEAK_VER})${NC}"
else
    echo -e "${YELLOW}  Installing bleak (BLE library for the bridge)...${NC}"
    if python3 -m pip install --user --quiet bleak 2>/dev/null || \
       python3 -m pip install --quiet bleak 2>/dev/null; then
        BLEAK_VER=$(python3 -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
        echo -e "${GREEN}  ✓ bleak installed (${BLEAK_VER})${NC}"
    else
        echo -e "${YELLOW}  ⚠ Could not install bleak automatically. Run: pip3 install bleak${NC}"
        echo -e "${YELLOW}    The HTTP hooks fallback (Option B) still works without bleak.${NC}"
    fi
fi

# ── Step 4: merge .claude/settings.json ──────────────────────────────────────
echo ""
echo -e "${YELLOW}[4/4] Merging Claude Code settings (.claude/settings.json) ...${NC}"
SETTINGS_FILE="$TARGET_DIR/.claude/settings.json"

python3 - "$SETTINGS_FILE" "$BUDDY_HOME/bridge.py" "$HOOK_DEST" << 'MERGE_SETTINGS_PY'
import json, sys, os

settings_path = sys.argv[1]
bridge_path   = sys.argv[2]
hook_path     = sys.argv[3]

if os.path.isfile(settings_path):
    try:
        with open(settings_path, "r") as f:
            settings = json.load(f)
    except (json.JSONDecodeError, OSError):
        settings = {}
else:
    settings = {}

settings.setdefault("mcpServers", {})
settings["mcpServers"]["buddy"] = {
    "command": "python3",
    "args": [bridge_path],
    "env": {}
}

HOOK_EVENTS = {
    "SessionStart":      {"type": "command", "command": hook_path, "timeout": 5},
    "PreToolUse":        {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "PermissionRequest": {"type": "command", "command": hook_path, "timeout": 5},
    "PostToolUse":       {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "Stop":              {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "SessionEnd":        {"type": "command", "command": hook_path, "timeout": 5},
}

settings.setdefault("hooks", {})
for event, hook_def in HOOK_EVENTS.items():
    existing = settings["hooks"].get(event, [])
    cleaned = [
        e for e in existing
        if not any(h.get("command", "").endswith("terminal_buddy.py")
                   for h in e.get("hooks", []))
    ]
    cleaned.append({"hooks": [hook_def]})
    settings["hooks"][event] = cleaned

with open(settings_path, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
print("ok")
MERGE_SETTINGS_PY

echo -e "${GREEN}  ✓ .claude/settings.json updated${NC}"

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "────────────────────────────────────────────────────"
echo -e "${GREEN}${BOLD}Terminal Buddy installed!${NC}"
echo ""
echo -e "${BOLD}On the Pi${NC} — set claude_buddy_source in config.json:"
echo -e "  ${BLUE}\"claude_buddy_source\": \"ble\"${NC}       BLE bridge — full parity, approve/deny buttons work"
echo -e "  ${BLUE}\"claude_buddy_source\": \"terminal\"${NC}   HTTP hooks — no BLE needed, one-way only"
echo ""
echo -e "${BOLD}Option A: BLE bridge${NC} — starts automatically with Claude Code."
echo -e "  Bridge installed at: ${BLUE}${BUDDY_HOME}/bridge.py${NC}"
echo -e "  macOS will ask for Bluetooth permission on first run — grant it."
echo ""
echo -e "${BOLD}Option B: HTTP hooks${NC} — active automatically, no extra setup."
echo -e "  Set ${BLUE}CLAUDE_BUDDY_PI_URL=http://<pi-ip>:8080${NC} in your shell"
echo -e "  (or add ${BLUE}PI_HOST=<ip>${NC} to a .env file in this project)."
echo ""
