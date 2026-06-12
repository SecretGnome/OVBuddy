#!/bin/bash
# install-terminal-buddy-standalone.sh
#
# Self-contained installer for Terminal Buddy (Claude Code CLI → Pi LCD buddy).
# No other files needed — everything is embedded in this script.
#
# Usage:
#   bash install-terminal-buddy-standalone.sh          # global install (default)
#   bash install-terminal-buddy-standalone.sh --project [DIR]  # also add to a project
#
# What it installs (global — works across all your Claude Code projects):
#   ~/.claude-buddy/bridge.py          BLE bridge MCP server (Claude Desktop parity)
#   ~/.claude-buddy/terminal_buddy.py  HTTP hook (lightweight, no BLE needed)
#   ~/.claude.json                     mcpServers.buddy → bridge.py (global MCP)
#   ~/.claude/settings.json            hooks → terminal_buddy.py (global hooks)
#
#   With --project DIR: also writes an empty .claude/settings.json stub there
#   (no-op if the project already has settings).
#
# Requirements: Python 3.8+, pip3

set -e

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; BOLD='\033[1m'; NC='\033[0m'

# ── Args ──────────────────────────────────────────────────────────────────────
PROJECT_DIR=""
i=1
while [ $i -le $# ]; do
    arg="${!i}"
    if [ "$arg" = "--project" ]; then
        i=$((i+1))
        PROJECT_DIR="${!i:-$(pwd)}"
    elif [ "$arg" != "" ] && [ "${arg:0:2}" != "--" ]; then
        # Legacy positional arg: treat as project dir
        PROJECT_DIR="$arg"
    fi
    i=$((i+1))
done

BUDDY_HOME="$HOME/.claude-buddy"
CLAUDE_DIR="$HOME/.claude"
GLOBAL_SETTINGS="$CLAUDE_DIR/settings.json"
GLOBAL_MCP="$HOME/.claude.json"

echo ""
echo -e "${BOLD}Terminal Buddy — global installer${NC}"
echo -e "────────────────────────────────────────────────────"
echo -e "  Install location: ${BLUE}${BUDDY_HOME}${NC}"
[ -n "$PROJECT_DIR" ] && echo -e "  Project dir:      ${BLUE}${PROJECT_DIR}${NC}"
echo ""

# ── Step 1: write bridge.py ───────────────────────────────────────────────────
echo -e "${YELLOW}[1/4] Installing BLE bridge → ${BUDDY_HOME}/bridge.py ...${NC}"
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
    or add to ~/.claude.json mcpServers (see README)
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
    # Try ~/.claude-buddy/.env then ~/.env
    for base in (Path(__file__).parent, Path.home()):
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
        if msg.get("ack") == "auth":
            if self._auth_future and not self._auth_future.done():
                self._auth_future.set_result(bool(msg.get("ok", False)))
            return

        if msg.get("cmd") == "permission":
            req_id   = msg.get("id")
            decision = msg.get("decision")  # "once" or "deny"
            fut = self.state.pending_futures.pop(req_id, None)
            if fut and not fut.done():
                fut.set_result(decision)
                log.info("Permission decision from device: %s → %s", req_id, decision)
            return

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

        if "ack" in msg:
            log.debug("Ack: %s ok=%s", msg.get("ack"), msg.get("ok"))

    async def connect(self, address: str):
        self.client = BleakClient(address, disconnected_callback=self._on_disconnect)
        await self.client.connect()
        await self.client.start_notify(NUS_TX, self._on_rx)
        self._connected = True
        log.info("Connected to %s", address)

        now = int(time.time())
        tz_offset = -time.timezone  # seconds east of UTC
        await self.send({"time": [now, tz_offset]})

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
        for i in range(0, len(payload), 20):
            await self.client.write_gatt_char(NUS_RX, payload[i:i+20], response=False)

    async def send_heartbeat(self):
        await self.send(self.state.heartbeat())

    @property
    def connected(self):
        return self._connected


# ── MCP stdio server ──────────────────────────────────────────────────────────
class MCPServer:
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

        if method == "notifications/tools/call_start":
            params = msg.get("params", {})
            tool   = params.get("name", "tool")
            hint   = params.get("hint", "")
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

            await self._notify("notifications/permission/response", {
                "id": req_id,
                "decision": decision,
            })
            return

        if method == "notifications/turn":
            params = msg.get("params", {})
            content = params.get("content", [])
            payload = {"evt": "turn", "role": "assistant", "content": content}
            raw = json.dumps(payload)
            if len(raw.encode()) <= 4096:
                await self.ble.send(payload)
            return

        log.debug("Unhandled MCP method: %s", method)

    async def _reply(self, req_id, result: dict):
        msg = {"jsonrpc": "2.0", "id": req_id, "result": result}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()

    async def _notify(self, method: str, params: dict):
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


async def keepalive_loop(ble: BLELink, state: SessionState, interval: float = 10.0):
    while True:
        await asyncio.sleep(interval)
        if ble.connected:
            await ble.send_heartbeat()


async def reconnect_loop(ble: BLELink, scan_timeout: float = 10.0, retry_interval: float = 5.0):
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
                    address = None
        await asyncio.sleep(retry_interval)


def _hhmm() -> str:
    t = time.localtime()
    return f"{t.tm_hour:02d}:{t.tm_min:02d}"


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
CLAUDE_BUDDY_BRIDGE_PY
echo -e "${GREEN}  ✓ bridge.py → ${BUDDY_HOME}/bridge.py${NC}"

# ── Step 2: write terminal_buddy.py (global) ──────────────────────────────────
echo ""
echo -e "${YELLOW}[2/4] Installing HTTP hook → ${BUDDY_HOME}/terminal_buddy.py ...${NC}"
HOOK_PATH="$BUDDY_HOME/terminal_buddy.py"

cat > "$HOOK_PATH" << 'CLAUDE_BUDDY_HOOK_PY'
#!/usr/bin/env python3
"""
Claude Code hook bridge for Terminal Buddy (global installation).

Reads a Claude Code hook event from stdin, maps it to a heartbeat payload,
and POSTs it to the Pi's /api/terminal-buddy/heartbeat endpoint so the
ClaudeBuddy display reacts in real time.

Pi URL resolution order:
  1. CLAUDE_BUDDY_PI_URL environment variable
  2. CLAUDE_BUDDY_PI_URL from ~/.claude-buddy/.env
  3. PI_HOST from ~/.claude-buddy/.env  ->  http://<PI_HOST>:8080
  4. PI_HOST from ~/.env
  5. Fallback: http://ovbuddy.local:8080

Session-level counters persisted in ~/.claude_terminal_buddy_state.json.
SessionStart resets them; SessionEnd clears the file.

Passcode resolution:
  1. CLAUDE_BUDDY_PASSCODE environment variable
  2. CLAUDE_BUDDY_PASSCODE from ~/.claude-buddy/.env
  3. CLAUDE_BUDDY_PASSCODE from ~/.env
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

_STATE_FILE = os.path.expanduser("~/.claude_terminal_buddy_state.json")
_BUDDY_DIR = Path(__file__).parent  # ~/.claude-buddy/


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


def _read_env_files(key: str) -> str | None:
    """Search ~/.claude-buddy/.env then ~/.env for KEY=value."""
    for env_file in (_BUDDY_DIR / ".env", Path.home() / ".env"):
        if env_file.is_file():
            try:
                for raw in env_file.read_text(encoding="utf-8").splitlines():
                    line = raw.strip()
                    if line.startswith(f"{key}="):
                        return line.split("=", 1)[1].strip().strip("'\"")
            except Exception:
                pass
    return None


def _resolve_passcode() -> str | None:
    val = os.environ.get("CLAUDE_BUDDY_PASSCODE")
    if val is not None:
        return val
    return _read_env_files("CLAUDE_BUDDY_PASSCODE")


def _resolve_pi_url() -> str:
    url = os.environ.get("CLAUDE_BUDDY_PI_URL", "").strip()
    if url:
        return url.rstrip("/")
    direct = _read_env_files("CLAUDE_BUDDY_PI_URL")
    if direct:
        return direct.rstrip("/")
    host = _read_env_files("PI_HOST")
    if host:
        return f"http://{host}:8080"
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
        # PermissionRequest events don't include tool_use_id; generate a unique fallback
        tool_use_id = event.get("tool_use_id") or f"perm_{int(time.time() * 1000)}"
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

    # For permission requests, poll the Pi for the button decision (up to 55 s)
    if event_name == "PermissionRequest" and pi_url:
        perm_id = (heartbeat or {}).get("prompt", {}).get("id", "")
        if perm_id:
            poll_url = f"{pi_url}/api/terminal-buddy/permission"
            deadline = time.time() + 55
            while time.time() < deadline:
                try:
                    poll_req = urllib.request.Request(
                        f"{poll_url}?id={perm_id}",
                        headers=headers,
                    )
                    with urllib.request.urlopen(poll_req, timeout=3) as r:
                        data = json.loads(r.read())
                    if not data.get("pending", True):
                        behavior = "allow" if data.get("decision") == "once" else "deny"
                        sys.stdout.write(json.dumps({
                            "hookSpecificOutput": {
                                "hookEventName": "PermissionRequest",
                                "decision": {"behavior": behavior},
                            }
                        }) + "\n")
                        sys.stdout.flush()
                        sys.exit(0)
                except Exception:
                    pass
                time.sleep(1.0)
        # Timed out — fall through to Claude Code's normal approval prompt

    sys.exit(0)


if __name__ == "__main__":
    main()
CLAUDE_BUDDY_HOOK_PY
chmod +x "$HOOK_PATH"
echo -e "${GREEN}  ✓ terminal_buddy.py → ${HOOK_PATH}${NC}"

# ── Step 3: install bleak ─────────────────────────────────────────────────────
echo ""
echo -e "${YELLOW}[3/4] Checking Python dependency: bleak ...${NC}"
VENV_PYTHON="$BUDDY_HOME/venv/bin/python3"
VENV_PIP="$BUDDY_HOME/venv/bin/pip"

if [ -x "$VENV_PYTHON" ] && "$VENV_PYTHON" -c "import bleak" 2>/dev/null; then
    BLEAK_VER=$("$VENV_PYTHON" -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
    echo -e "${GREEN}  ✓ bleak already installed in venv (${BLEAK_VER})${NC}"
elif python3 -c "import bleak" 2>/dev/null; then
    BLEAK_VER=$(python3 -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
    echo -e "${GREEN}  ✓ bleak already installed system-wide (${BLEAK_VER})${NC}"
    VENV_PYTHON="python3"
else
    echo -e "${YELLOW}  Installing bleak into dedicated venv at ${BUDDY_HOME}/venv ...${NC}"
    if [ ! -x "$VENV_PYTHON" ]; then
        python3 -m venv "$BUDDY_HOME/venv" 2>/dev/null
    fi
    if "$VENV_PIP" install --quiet bleak 2>/dev/null; then
        BLEAK_VER=$("$VENV_PYTHON" -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
        echo -e "${GREEN}  ✓ bleak installed in venv (${BLEAK_VER})${NC}"
    else
        echo -e "${YELLOW}  ⚠ Could not install bleak automatically.${NC}"
        echo -e "${YELLOW}    Run: python3 -m venv ${BUDDY_HOME}/venv && ${BUDDY_HOME}/venv/bin/pip install bleak${NC}"
        echo -e "${YELLOW}    The HTTP hooks fallback still works without bleak.${NC}"
        VENV_PYTHON="python3"
    fi
fi

# ── Step 4: merge global Claude Code settings ─────────────────────────────────
echo ""
echo -e "${YELLOW}[4/4] Updating global Claude Code settings ...${NC}"

python3 - "$GLOBAL_MCP" "$GLOBAL_SETTINGS" "$CLAUDE_DIR" "$BUDDY_HOME/bridge.py" "$HOOK_PATH" "$VENV_PYTHON" << 'MERGE_PY'
import json, sys, os, pathlib

global_mcp_path     = sys.argv[1]   # ~/.claude.json
global_settings_path = sys.argv[2]  # ~/.claude/settings.json
claude_dir          = sys.argv[3]   # ~/.claude/
bridge_path         = sys.argv[4]
hook_path           = sys.argv[5]
venv_python         = sys.argv[6]

# ── 4a: ~/.claude.json — add buddy to mcpServers ──────────────────────────────
if os.path.isfile(global_mcp_path):
    try:
        with open(global_mcp_path, "r", encoding="utf-8") as f:
            mcp_data = json.load(f)
    except (json.JSONDecodeError, OSError):
        mcp_data = {}
else:
    mcp_data = {}

mcp_data.setdefault("mcpServers", {})
mcp_data["mcpServers"]["buddy"] = {
    "command": venv_python,
    "args": [bridge_path],
    "env": {},
    "type": "stdio",
}

with open(global_mcp_path, "w", encoding="utf-8") as f:
    json.dump(mcp_data, f, indent=2)
    f.write("\n")
print("  ✓ ~/.claude.json: mcpServers.buddy registered")

# ── 4b: ~/.claude/settings.json — add hooks ───────────────────────────────────
pathlib.Path(claude_dir).mkdir(parents=True, exist_ok=True)

if os.path.isfile(global_settings_path):
    try:
        with open(global_settings_path, "r", encoding="utf-8") as f:
            settings = json.load(f)
    except (json.JSONDecodeError, OSError):
        settings = {}
else:
    settings = {}

HOOK_EVENTS = {
    "SessionStart":      {"type": "command", "command": hook_path, "timeout": 5},
    "PreToolUse":        {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "PermissionRequest": {"type": "command", "command": hook_path, "timeout": 60},
    "PostToolUse":       {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "Stop":              {"type": "command", "command": hook_path, "timeout": 5, "async": True},
    "SessionEnd":        {"type": "command", "command": hook_path, "timeout": 5},
}

settings.setdefault("hooks", {})
for event, hook_def in HOOK_EVENTS.items():
    existing = settings["hooks"].get(event, [])
    # Remove any existing terminal_buddy.py entries to avoid duplicates
    cleaned = [
        e for e in existing
        if not any("terminal_buddy.py" in h.get("command", "")
                   for h in e.get("hooks", []))
    ]
    cleaned.append({"hooks": [hook_def]})
    settings["hooks"][event] = cleaned

with open(global_settings_path, "w", encoding="utf-8") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")
print("  ✓ ~/.claude/settings.json: hooks registered")
MERGE_PY

# ── Optional: touch project settings ─────────────────────────────────────────
if [ -n "$PROJECT_DIR" ]; then
    PROJECT_SETTINGS="$PROJECT_DIR/.claude/settings.json"
    mkdir -p "$PROJECT_DIR/.claude"
    if [ ! -f "$PROJECT_SETTINGS" ]; then
        echo "{}" > "$PROJECT_SETTINGS"
        echo -e "${GREEN}  ✓ Created empty ${PROJECT_SETTINGS}${NC}"
    else
        echo -e "${GREEN}  ✓ Existing ${PROJECT_SETTINGS} left unchanged${NC}"
    fi
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "────────────────────────────────────────────────────"
echo -e "${GREEN}${BOLD}Terminal Buddy installed globally!${NC}"
echo ""
echo -e "${BOLD}Files installed:${NC}"
echo -e "  ${BLUE}${BUDDY_HOME}/bridge.py${NC}          BLE MCP server"
echo -e "  ${BLUE}${BUDDY_HOME}/terminal_buddy.py${NC}  HTTP hook"
echo -e "  ${BLUE}~/.claude.json${NC}               mcpServers.buddy → bridge.py"
echo -e "  ${BLUE}~/.claude/settings.json${NC}      hooks → terminal_buddy.py"
echo ""
echo -e "${BOLD}Configuration:${NC}"
echo -e "  Pi URL (optional): add ${BLUE}CLAUDE_BUDDY_PI_URL=http://<ip>:8080${NC} to ${BLUE}~/.claude-buddy/.env${NC}"
echo -e "  or set ${BLUE}CLAUDE_BUDDY_PI_URL${NC} as a shell env var."
echo -e "  Default fallback: ${BLUE}http://ovbuddy.local:8080${NC} (mDNS)"
echo ""
echo -e "${BOLD}On the Pi${NC} — set claude_buddy_source in config.json:"
echo -e "  ${BLUE}\"claude_buddy_source\": \"ble\"${NC}       BLE bridge — full parity, approve/deny buttons work"
echo -e "  ${BLUE}\"claude_buddy_source\": \"terminal\"${NC}   HTTP hooks — no BLE needed, one-way only"
echo -e "  ${BLUE}\"claude_buddy_source\": \"both\"${NC}       whichever delivers heartbeats first wins"
echo ""
echo -e "${BOLD}BLE bridge${NC} starts automatically with every Claude Code session."
echo -e "  macOS will ask for Bluetooth permission on first run — grant it."
echo ""
