"""BLE Nordic UART peripheral (Pi / BlueZ via bless when available)."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
import time
from typing import Callable, Optional

NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


def _bt_mac_suffix() -> str:
    """Last 4 hex digits of hci0 MAC for the advertised name (e.g. Claude-507E)."""
    try:
        out = subprocess.check_output(["hciconfig", "hci0"], text=True, timeout=2)
        match = re.search(r"([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", out)
        if match:
            mac = match.group(0).replace(":", "")
            if len(mac) >= 4:
                return mac[-4:].upper()
    except Exception:
        pass
    return "0000"


def _le_advertisement_count() -> int:
    """How many LE advertisements BlueZ has active (0 if query fails)."""
    try:
        out = subprocess.check_output(
            [
                "busctl", "call", "org.bluez", "/org/bluez/hci0",
                "org.freedesktop.DBus.Properties", "Get", "ss",
                "org.bluez.LEAdvertisingManager1", "ActiveInstances",
            ],
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
        # e.g. 'v u 1'
        for token in out.replace("(", " ").replace(")", " ").split():
            if token.isdigit():
                return int(token)
    except Exception:
        pass
    return 0


def _ensure_le_advertising() -> None:
    """Bless/BlueZ sometimes leaves LE advertising off; enable it for discovery."""
    for cmd in (
        ["btmgmt", "-i", "hci0", "advertising", "on"],
        ["sudo", "-n", "btmgmt", "-i", "hci0", "advertising", "on"],
        ["sudo", "btmgmt", "-i", "hci0", "advertising", "on"],
    ):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
            if r.returncode == 0:
                return
        except Exception:
            continue
    print("claude_buddy: warning: could not enable LE advertising (try: sudo btmgmt advertising on)")


class BLEServer:
    """Async BLE NUS server; falls back to mock mode when bless/bluez unavailable."""

    def __init__(
        self,
        name_prefix: str,
        on_rx: Callable[[bytes], None],
        on_connected: Optional[Callable[[bool], None]] = None,
        on_passkey: Optional[Callable[[int], None]] = None,
        mock_ble: Optional[bool] = None,
    ):
        self.name = f"{name_prefix}-{_bt_mac_suffix()}"
        self.on_rx = on_rx
        self.on_connected = on_connected
        self.on_passkey = on_passkey
        self._tx_queue: list[bytes] = []
        self._connected = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._server = None
        self._mock = (
            mock_ble
            if mock_ble is not None
            else (
                os.getenv("CLAUDE_BUDDY_MOCK_BLE", "0") == "1"
                or os.getenv("TEST_MODE", "0") == "1"
            )
        )

    @property
    def advertised_name(self) -> str:
        return self.name

    def start(self):
        if self._mock:
            self._thread = threading.Thread(target=self._mock_loop, daemon=True)
            self._thread.start()
            return
        try:
            import bless  # type: ignore
        except ImportError:
            print("claude_buddy: bless not installed; using mock BLE (pip install bless)")
            self._mock = True
            self._thread = threading.Thread(target=self._mock_loop, daemon=True)
            self._thread.start()
            return
        self._thread = threading.Thread(target=self._run_bless_server, daemon=True)
        self._thread.start()

    def stop(self):
        if self._loop and self._server:
            try:
                asyncio.run_coroutine_threadsafe(self._server.stop(), self._loop)
            except Exception:
                pass

    def send(self, data: bytes):
        if self._mock:
            return
        if self._loop and self._server:
            asyncio.run_coroutine_threadsafe(self._async_send(data), self._loop)

    async def _async_send(self, data: bytes):
        if self._server and hasattr(self._server, "get_characteristic"):
            try:
                char = self._server.get_characteristic(NUS_TX)
                if char is not None:
                    char.value = bytearray(data)
                result = self._server.update_value(NUS_SERVICE, NUS_TX)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as e:
                print(f"BLE TX error: {e}")

    def _run_bless_server(self):
        asyncio.run(self._async_main())

    async def _async_main(self):
        from bless import BlessServer, GATTCharacteristicProperties, GATTAttributePermissions  # type: ignore

        self._last_write_time: float = 0.0

        def read_request(characteristic, **kwargs):
            return bytearray()

        def write_request(characteristic, value, **kwargs):
            if value:
                # First write after a gap → new client connected; notify so the
                # protocol RX buffer can be reset before we feed the new bytes.
                if not self._connected:
                    self._set_connected(True)
                self._last_write_time = time.time()
                self.on_rx(bytes(value))

        self._server = BlessServer(name=self.name)
        await self._server.add_new_service(NUS_SERVICE)
        await self._server.add_new_characteristic(
            NUS_SERVICE,
            NUS_RX,
            properties=GATTCharacteristicProperties.write | GATTCharacteristicProperties.write_without_response,
            value=None,
            permissions=GATTAttributePermissions.writeable,
        )
        await self._server.add_new_characteristic(
            NUS_SERVICE,
            NUS_TX,
            properties=GATTCharacteristicProperties.read | GATTCharacteristicProperties.notify,
            value=bytearray(),
            permissions=GATTAttributePermissions.readable,
        )
        self._server.read_request_func = read_request
        self._server.write_request_func = write_request
        await self._server.start()
        self._loop = asyncio.get_event_loop()
        _ensure_le_advertising()
        active = _le_advertisement_count()
        try:
            adv_ok = await self._server.is_advertising()
        except Exception:
            adv_ok = active > 0
        if not adv_ok and active == 0:
            print(
                "claude_buddy: ERROR: BLE advertisement not active. "
                "Run: sudo /home/pi/ovbuddy/setup-claude-ble.sh && sudo systemctl restart ovbuddy"
            )
        elif active == 0:
            print("claude_buddy: warning: BlueZ ActiveInstances=0 (name may not appear in scans)")
        print(f"claude_buddy: BLE advertising as {self.name} (active_instances={active})")
        try:
            tick = 0
            while True:
                await asyncio.sleep(1)
                tick += 1

                # Detect client disconnect: the bridge sends a keepalive heartbeat
                # every 10 s, so >35 s of silence means the client is gone.
                if self._connected and self._last_write_time > 0:
                    if time.time() - self._last_write_time > 35:
                        self._set_connected(False)

                # Re-enable LE advertising every 10 s while not connected.
                # BlueZ stops advertising when a client connects and does not
                # always restart it after disconnect — this nudge fixes that.
                if not self._connected and tick % 10 == 0:
                    _ensure_le_advertising()

        except asyncio.CancelledError:
            pass
        finally:
            await self._server.stop()

    def _set_connected(self, connected: bool):
        self._connected = connected
        if self.on_connected:
            self.on_connected(connected)

    @property
    def is_mock(self) -> bool:
        return self._mock

    def le_advertising_active(self) -> bool:
        if self._mock:
            return False
        return _le_advertisement_count() > 0

    def _mock_loop(self):
        """Simulated heartbeats for dev without BLE hardware."""
        time.sleep(1)
        print("claude_buddy: mock BLE (not visible on Bluetooth; enable real BLE in config)")
        self._set_connected(True)
        import json
        while True:
            line = json.dumps({
                "total": 1,
                "running": 0,
                "waiting": 0,
                "msg": "mock: idle",
                "entries": [],
                "tokens": 0,
                "tokens_today": 0,
            }) + "\n"
            self.on_rx(line.encode("utf-8"))
            time.sleep(10)
