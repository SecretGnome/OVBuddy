"""BLE Nordic UART peripheral (Pi / BlueZ via bless when available)."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from typing import Callable, Optional

NUS_SERVICE = "6e400001-b5a3-f393-e0a9-e50e24dcca9e"
NUS_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
NUS_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


def _bt_mac_suffix() -> str:
    try:
        out = subprocess.check_output(["hciconfig", "hci0"], text=True, timeout=2)
        for line in out.splitlines():
            if "BD Address" in line or "Address:" in line:
                parts = line.split()
                mac = parts[-1].replace(":", "")
                if len(mac) >= 4:
                    return mac[-4:].upper()
    except Exception:
        pass
    return "0000"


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
                await self._server.update_value(NUS_SERVICE, NUS_TX, data)
            except Exception as e:
                print(f"BLE TX error: {e}")

    def _run_bless_server(self):
        asyncio.run(self._async_main())

    async def _async_main(self):
        from bless import BlessServer, GATTCharacteristicProperties, GATTAttributePermissions  # type: ignore

        def read_request(characteristic, **kwargs):
            return bytearray()

        def write_request(characteristic, value, **kwargs):
            if value:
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
        self._set_connected(True)
        print(f"claude_buddy: BLE advertising as {self.name}")
        try:
            while True:
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            pass
        finally:
            await self._server.stop()

    def _set_connected(self, connected: bool):
        self._connected = connected
        if self.on_connected:
            self.on_connected(connected)

    def _mock_loop(self):
        """Simulated heartbeats for dev without BLE hardware."""
        time.sleep(1)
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
