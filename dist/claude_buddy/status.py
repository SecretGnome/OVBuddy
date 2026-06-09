"""Write runtime status for the web UI (display process is separate from Flask)."""

from __future__ import annotations

import json
import os
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .state import AppState

STATUS_FILENAME = ".claude_buddy_status.json"


def status_path(base_dir: str) -> str:
    return os.path.join(base_dir, STATUS_FILENAME)


def write_status(
    base_dir: str,
    state: "AppState",
    ble_name: str = "",
    *,
    ble_mock: bool = False,
    ble_advertising: bool = False,
) -> None:
    from .state import STATE_NAMES

    path = status_path(base_dir)
    persona = int(state.current_persona())
    hb = state.heartbeat
    payload = {
        "ts": time.time(),
        "ble_mock": bool(ble_mock),
        "ble_advertising": bool(ble_advertising),
        "ble_connected": bool(state.ble_connected) and not ble_mock,
        "ble_secure": bool(state.ble_secure),
        "ble_name": ble_name or state.device_name,
        "device_name": state.device_name,
        "msg": hb.msg or "",
        "persona": STATE_NAMES[persona] if 0 <= persona < len(STATE_NAMES) else "unknown",
        "passkey": int(state.passkey) if state.passkey else 0,
        "screen_off": bool(state.screen_off),
        "species_index": int(state.species_index),
    }
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except OSError as e:
        print(f"claude_buddy: could not write status: {e}")
