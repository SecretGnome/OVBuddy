#!/usr/bin/env python3
"""
buddy-test.py — interactive connectivity tester for BLE and HTTP transports.

Usage:
    python3 tools/buddy-test.py
    python3 tools/buddy-test.py --http http://ovbuddy.local:8080
    python3 tools/buddy-test.py --ble-only
    python3 tools/buddy-test.py --http-only

Reads CLAUDE_BUDDY_PASSCODE and CLAUDE_BUDDY_PI_URL from the environment or
a .env file next to this script / in the project root.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Optional

# ── Dependency availability ────────────────────────────────────────────────────
try:
    import requests
    REQUESTS_OK = True
except ImportError:
    REQUESTS_OK = False

try:
    from bleak import BleakClient, BleakScanner
    from bleak.exc import BleakError
    BLEAK_OK = True
except ImportError:
    BLEAK_OK = False

# ── NUS UUIDs (Nordic UART Service) ───────────────────────────────────────────
NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX      = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"   # write (Mac → Pi)
NUS_TX      = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"   # notify (Pi → Mac)

# ── Colour helpers (ANSI, degrades gracefully) ────────────────────────────────
_USE_COLOR = sys.stdout.isatty()

def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _USE_COLOR else text

def ok(msg: str)    -> str: return _c("32", f"✓  {msg}")
def fail(msg: str)  -> str: return _c("31", f"✗  {msg}")
def info(msg: str)  -> str: return _c("36", f"   {msg}")
def warn(msg: str)  -> str: return _c("33", f"!  {msg}")
def head(msg: str)  -> str: return _c("1;35", msg)
def dim(msg: str)   -> str: return _c("2", msg)


# ── .env loader ───────────────────────────────────────────────────────────────
def _load_env() -> dict:
    result = {}
    for base in (Path(__file__).parent, Path(__file__).parent.parent):
        env_file = base / ".env"
        if env_file.is_file():
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    result[k.strip()] = v.strip().strip('"').strip("'")
            break
    return result


def _load_passcode(env: dict) -> Optional[str]:
    return os.environ.get("CLAUDE_BUDDY_PASSCODE") or env.get("CLAUDE_BUDDY_PASSCODE")


def _load_pi_url(env: dict) -> str:
    url = os.environ.get("CLAUDE_BUDDY_PI_URL") or env.get("CLAUDE_BUDDY_PI_URL")
    if url:
        return url.rstrip("/")
    host = env.get("PI_HOST", "ovbuddy.local")
    return f"http://{host}:8080"


# ── Heartbeat payloads ─────────────────────────────────────────────────────────
def _heartbeat(state: str = "idle", tokens: int = 0, prompt: Optional[dict] = None) -> dict:
    states = {
        "idle":    {"total": 1, "running": 0, "waiting": 0, "msg": "idle",             "entries": []},
        "busy":    {"total": 1, "running": 1, "waiting": 0, "msg": "running: Bash",    "entries": [f"{_hhmm()} ls -la"]},
        "waiting": {"total": 1, "running": 0, "waiting": 1, "msg": "approve: Bash",    "entries": [f"{_hhmm()} rm -rf /tmp/x"]},
        "done":    {"total": 1, "running": 0, "waiting": 0, "msg": "done",             "entries": [f"{_hhmm()} finished"]},
        "error":   {"total": 1, "running": 0, "waiting": 0, "msg": "error in task",    "entries": [f"{_hhmm()} FAILED"]},
        "sleep":   {"total": 0, "running": 0, "waiting": 0, "msg": "idle",             "entries": []},
    }
    base = states.get(state, states["idle"]).copy()
    base["tokens"] = tokens
    base["tokens_today"] = tokens
    if prompt:
        base["prompt"] = prompt
    return base


def _hhmm() -> str:
    t = time.localtime()
    return f"{t.tm_hour:02d}:{t.tm_min:02d}"


def _req_id() -> str:
    return f"req_{int(time.time()*1000)}"


# ══════════════════════════════════════════════════════════════════════════════
# HTTP transport
# ══════════════════════════════════════════════════════════════════════════════
class HTTPTester:
    def __init__(self, base_url: str, passcode: Optional[str]):
        self.base_url = base_url
        self._headers = {}
        if passcode:
            self._headers["X-Claude-Buddy-Passcode"] = passcode

    def _post_heartbeat(self, payload: dict) -> dict:
        r = requests.post(
            f"{self.base_url}/api/terminal-buddy/heartbeat",
            json=payload,
            headers=self._headers,
            timeout=5,
        )
        return r.json()

    def _poll_permission(self, req_id: str, timeout: float = 30.0) -> Optional[str]:
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = requests.get(
                f"{self.base_url}/api/terminal-buddy/permission",
                params={"id": req_id},
                headers=self._headers,
                timeout=5,
            )
            data = r.json()
            if not data.get("pending"):
                return data.get("decision")
            time.sleep(0.5)
        return None

    def run_menu(self):
        print()
        print(head(f"── HTTP Transport  {self.base_url} ──"))
        while True:
            print()
            print(dim("  1) Send idle heartbeat"))
            print(dim("  2) Send busy heartbeat"))
            print(dim("  3) Send waiting-for-permission heartbeat"))
            print(dim("  4) Send permission prompt + wait for device response"))
            print(dim("  5) Rapid-fire: cycle idle → busy → done (10 rounds)"))
            print(dim("  6) Send custom JSON heartbeat"))
            print(dim("  0) Back"))
            choice = input("\n  > ").strip()

            if choice == "1":
                self._send_and_print("idle", _heartbeat("idle"))
            elif choice == "2":
                self._send_and_print("busy", _heartbeat("busy", tokens=1234))
            elif choice == "3":
                self._send_and_print("waiting", _heartbeat("waiting"))
            elif choice == "4":
                self._do_permission_prompt()
            elif choice == "5":
                self._rapid_cycle()
            elif choice == "6":
                self._custom_json()
            elif choice == "0":
                break
            else:
                print(warn("Unknown choice."))

    def _send_and_print(self, label: str, payload: dict):
        print(info(f"POST heartbeat ({label}): {json.dumps(payload)}"))
        try:
            resp = self._post_heartbeat(payload)
            if resp.get("success"):
                print(ok(f"Response: {resp}"))
            else:
                print(fail(f"Response: {resp}"))
        except Exception as e:
            print(fail(f"Request failed: {e}"))

    def _do_permission_prompt(self):
        req_id = _req_id()
        prompt = {"id": req_id, "tool": "Bash", "hint": "rm -rf /tmp/test_file"}
        payload = _heartbeat("waiting", prompt=prompt)
        self._send_and_print("permission-prompt", payload)
        print(info(f"Polling for decision on id={req_id} (30 s timeout)…"))
        decision = self._poll_permission(req_id, timeout=30.0)
        if decision:
            print(ok(f"Decision received: {decision}"))
        else:
            print(warn("Timed out — no decision received within 30 s."))
        # Clear permission state
        self._post_heartbeat(_heartbeat("idle"))

    def _rapid_cycle(self):
        print(info("Sending 10 idle→busy→done cycles…"))
        for i in range(10):
            for state in ("idle", "busy", "done"):
                try:
                    resp = self._post_heartbeat(_heartbeat(state, tokens=i*100))
                    status = ok("ok") if resp.get("success") else fail("fail")
                    print(f"  round {i+1:2d} {state:6s} {status}")
                except Exception as e:
                    print(f"  round {i+1:2d} {state:6s} {fail(str(e))}")
                time.sleep(0.2)
        print(ok("Done."))

    def _custom_json(self):
        print(dim("  Enter JSON payload (single line):"))
        raw = input("  > ").strip()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as e:
            print(fail(f"Invalid JSON: {e}"))
            return
        self._send_and_print("custom", payload)


# ══════════════════════════════════════════════════════════════════════════════
# BLE transport
# ══════════════════════════════════════════════════════════════════════════════
class BLETester:
    def __init__(self, passcode: Optional[str]):
        self._passcode = passcode
        self._client: Optional[BleakClient] = None
        self._rx_buf = b""
        self._connected = False
        self._pending_acks: dict = {}   # ack-key → asyncio.Event + value
        self._permission_event: Optional[asyncio.Event] = None
        self._permission_result: Optional[str] = None

    def _on_rx(self, _handle, data: bytearray):
        self._rx_buf += bytes(data)
        while b"\n" in self._rx_buf:
            line, self._rx_buf = self._rx_buf.split(b"\n", 1)
            try:
                msg = json.loads(line.decode())
                asyncio.get_event_loop().create_task(self._handle_msg(msg))
            except json.JSONDecodeError:
                pass

    async def _handle_msg(self, msg: dict):
        ack = msg.get("ack")
        if ack:
            evt_key = f"ack:{ack}"
            entry = self._pending_acks.get(evt_key)
            if entry:
                entry["value"] = msg
                entry["event"].set()

        cmd = msg.get("cmd")
        if cmd == "permission":
            decision = msg.get("decision")
            if self._permission_event:
                self._permission_result = decision
                self._permission_event.set()

        print(f"\n  {_c('36', '← Pi:')} {json.dumps(msg)}")

    async def _send(self, obj: dict):
        if not self._connected or self._client is None:
            raise RuntimeError("Not connected")
        payload = (json.dumps(obj, separators=(",", ":")) + "\n").encode()
        for i in range(0, len(payload), 20):
            await self._client.write_gatt_char(NUS_RX, payload[i:i+20], response=False)
        print(f"  {_c('35', '→ Mac:')} {json.dumps(obj)}")

    async def _send_heartbeat(self, state: str = "idle", tokens: int = 0, prompt: Optional[dict] = None):
        await self._send(_heartbeat(state, tokens, prompt))

    async def _wait_ack(self, ack_key: str, timeout: float = 5.0) -> Optional[dict]:
        evt = asyncio.Event()
        entry = {"event": evt, "value": None}
        self._pending_acks[f"ack:{ack_key}"] = entry
        try:
            await asyncio.wait_for(evt.wait(), timeout=timeout)
            return entry["value"]
        except asyncio.TimeoutError:
            return None
        finally:
            self._pending_acks.pop(f"ack:{ack_key}", None)

    async def scan_and_connect(self) -> bool:
        print(info("Scanning for BLE devices advertising 'Claude'…"))
        try:
            devices = await BleakScanner.discover(timeout=8.0)
        except Exception as e:
            print(fail(f"Scan failed: {e}"))
            return False

        candidates = [d for d in devices if (d.name or "").startswith("Claude")]
        if not candidates:
            print(warn("No Claude device found in scan."))
            all_names = [d.name for d in devices if d.name]
            if all_names:
                print(dim(f"  Visible devices: {', '.join(all_names[:10])}"))
            return False

        for d in candidates:
            print(ok(f"Found: {d.name}  [{d.address}]"))

        device = candidates[0]
        print(info(f"Connecting to {device.name} [{device.address}]…"))
        try:
            self._client = BleakClient(device.address, disconnected_callback=self._on_disconnect)
            await self._client.connect()
            await self._client.start_notify(NUS_TX, self._on_rx)
            self._connected = True
        except Exception as e:
            print(fail(f"Connect failed: {e}"))
            return False

        print(ok("Connected."))

        # Time sync
        now = int(time.time())
        tz_offset = -time.timezone
        await self._send({"time": [now, tz_offset]})

        # Auth handshake
        if self._passcode is not None:
            await self._send({"cmd": "auth", "code": self._passcode})
            resp = await self._wait_ack("auth", timeout=5.0)
            if resp is None:
                print(warn("Auth timeout — old firmware, proceeding."))
            elif resp.get("ok"):
                print(ok("Authenticated."))
            else:
                print(fail("Wrong passcode — disconnecting."))
                await self._client.disconnect()
                self._connected = False
                return False

        return True

    def _on_disconnect(self, _client):
        self._connected = False
        print(warn("\nDevice disconnected."))

    async def disconnect(self):
        if self._client and self._connected:
            await self._client.disconnect()
            self._connected = False

    async def run_menu_async(self):
        print()
        print(head("── BLE Transport ──"))
        connected = await self.scan_and_connect()
        if not connected:
            print(fail("Could not connect to a device. BLE menu unavailable."))
            return

        while True:
            print()
            print(dim("  1) Send idle heartbeat"))
            print(dim("  2) Send busy heartbeat"))
            print(dim("  3) Send waiting-for-permission heartbeat"))
            print(dim("  4) Send permission prompt + wait for device button press"))
            print(dim("  5) Rapid-fire: cycle idle → busy → done (5 rounds)"))
            print(dim("  6) Send custom JSON"))
            print(dim("  7) Disconnect and reconnect"))
            print(dim("  0) Back"))
            choice = input("\n  > ").strip()

            if not self._connected and choice not in ("7", "0"):
                print(warn("Not connected. Choose 7 to reconnect or 0 to go back."))
                continue

            if choice == "1":
                await self._send_heartbeat("idle")
            elif choice == "2":
                await self._send_heartbeat("busy", tokens=1234)
            elif choice == "3":
                await self._send_heartbeat("waiting")
            elif choice == "4":
                await self._do_permission_prompt()
            elif choice == "5":
                await self._rapid_cycle()
            elif choice == "6":
                await self._custom_json()
            elif choice == "7":
                await self.disconnect()
                await asyncio.sleep(1)
                await self.scan_and_connect()
            elif choice == "0":
                await self.disconnect()
                break
            else:
                print(warn("Unknown choice."))

    async def _do_permission_prompt(self):
        req_id = _req_id()
        prompt = {"id": req_id, "tool": "Bash", "hint": "rm -rf /tmp/test_file"}
        print(info(f"Sending permission prompt (id={req_id})…"))
        await self._send_heartbeat("waiting", prompt=prompt)

        self._permission_event = asyncio.Event()
        self._permission_result = None
        print(info("Waiting for button press on device (30 s timeout)…"))
        try:
            await asyncio.wait_for(self._permission_event.wait(), timeout=30.0)
            print(ok(f"Decision received: {self._permission_result}"))
        except asyncio.TimeoutError:
            print(warn("Timed out — no button press within 30 s."))
        finally:
            self._permission_event = None

        await self._send_heartbeat("idle")

    async def _rapid_cycle(self):
        print(info("Sending 5 idle→busy→done cycles…"))
        for i in range(5):
            for state in ("idle", "busy", "done"):
                await self._send_heartbeat(state, tokens=i*100)
                await asyncio.sleep(0.3)
        print(ok("Done."))

    async def _custom_json(self):
        print(dim("  Enter JSON payload (single line):"))
        raw = input("  > ").strip()
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as e:
            print(fail(f"Invalid JSON: {e}"))
            return
        await self._send(obj)

    def run_menu(self):
        asyncio.run(self.run_menu_async())


# ══════════════════════════════════════════════════════════════════════════════
# Top-level menu
# ══════════════════════════════════════════════════════════════════════════════
def main():
    parser = argparse.ArgumentParser(description="BLE / HTTP buddy connectivity tester")
    parser.add_argument("--http",      metavar="URL", help="Pi base URL (overrides .env)")
    parser.add_argument("--ble-only",  action="store_true")
    parser.add_argument("--http-only", action="store_true")
    args = parser.parse_args()

    env = _load_env()
    passcode = _load_passcode(env)
    pi_url   = args.http or _load_pi_url(env)

    ble_enabled  = BLEAK_OK  and not args.http_only
    http_enabled = REQUESTS_OK and not args.ble_only

    print()
    print(head("╔══════════════════════════════╗"))
    print(head("║   Claude Buddy  test tool    ║"))
    print(head("╚══════════════════════════════╝"))
    print()
    print(info(f"Pi URL   : {pi_url}"))
    print(info(f"Passcode : {'(set)' if passcode else '(none)'}"))
    print(info(f"BLE      : {'available (bleak)' if ble_enabled else 'unavailable — pip install bleak'}"))
    print(info(f"HTTP     : {'available (requests)' if http_enabled else 'unavailable — pip install requests'}"))

    if not ble_enabled and not http_enabled:
        print(fail("No transport available. Install bleak and/or requests."))
        sys.exit(1)

    http = HTTPTester(pi_url, passcode) if http_enabled else None
    ble  = BLETester(passcode)          if ble_enabled  else None

    while True:
        print()
        print(head("── Main menu ──"))
        options = []
        if http:
            options.append(("h", "HTTP transport"))
        if ble:
            options.append(("b", "BLE  transport"))
        options.append(("q", "Quit"))

        for key, label in options:
            print(dim(f"  {key}) {label}"))

        choice = input("\n  > ").strip().lower()

        if choice == "h" and http:
            http.run_menu()
        elif choice == "b" and ble:
            ble.run_menu()
        elif choice == "q":
            print(dim("Bye."))
            break
        else:
            print(warn("Unknown choice."))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrupted.")
