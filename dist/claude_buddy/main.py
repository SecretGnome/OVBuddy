#!/usr/bin/env python3
"""ClaudeBuddy main loop — LCD HAT + BLE."""

from __future__ import annotations

import json
import os
import sys
import time

# Ensure dist/ is on path when run as script
_DIST = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _DIST not in sys.path:
    sys.path.insert(0, _DIST)

import ovbuddy  # noqa: E402
from ovbuddy_display import (  # noqa: E402
    HardwareLCDBackend,
    create_display_backend,
    init_hardware_lcd,
)

from claude_buddy.ble_server import BLEServer
from claude_buddy.input import handle_input
from claude_buddy.lcd_hat_input import LCDHatInput
from claude_buddy.protocol import ProtocolHandler
from claude_buddy.render import render_frame
from claude_buddy.species import species_count
from claude_buddy.state import AppState, Heartbeat
from claude_buddy.stats import load_stats, save_stats
from claude_buddy.status import write_status


def _load_claude_config(base_dir: str) -> dict:
    path = os.path.join(base_dir, "config.json")
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def _parse_bool(value, default=False) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "y", "on"):
            return True
        if v in ("0", "false", "no", "n", "off", ""):
            return False
    return default


def run():
    base_dir = os.path.dirname(os.path.abspath(ovbuddy.__file__))
    os.chdir(base_dir)
    ovbuddy.load_config(force=True)

    if ovbuddy.DISPLAY_TYPE != "lcd":
        print("ClaudeBuddy requires display_type 'lcd' in config.json")
        sys.exit(1)

    cfg = _load_claude_config(base_dir)
    state = AppState()
    state.device_name = str(cfg.get("claude_buddy_device_name", getattr(ovbuddy, "CLAUDE_BUDDY_DEVICE_NAME", "Claude")))
    state.species_index = int(cfg.get("claude_buddy_species", getattr(ovbuddy, "CLAUDE_BUDDY_SPECIES", 0)))
    mock_ble = _parse_bool(
        cfg.get("claude_buddy_mock_ble", getattr(ovbuddy, "CLAUDE_BUDDY_MOCK_BLE", False)),
        False,
    )
    if mock_ble:
        os.environ["CLAUDE_BUDDY_MOCK_BLE"] = "1"

    display = create_display_backend(
        ovbuddy.OUTPUT_MODE,
        test_mode=ovbuddy.TEST_MODE,
        config_file="config.json",
        script_dir=base_dir,
        display_type="lcd",
        inverted_getter=lambda: ovbuddy.INVERTED,
        epd_available=ovbuddy.EPD_AVAILABLE,
        lcd_available=ovbuddy.LCD_AVAILABLE,
    )

    if not isinstance(display, HardwareLCDBackend):
        print(
            "ERROR: ClaudeBuddy requires hardware LCD but display backend is "
            f"{display.name!r}. Check luma.lcd install and SPI/GPIO (journalctl -u ovbuddy)."
        )
        sys.exit(1)

    if not init_hardware_lcd(
        display,
        inverted=ovbuddy.INVERTED,
        splash_title="ClaudeBuddy",
        splash_subtitle=state.device_name[:18],
    ):
        print("ERROR: Failed to initialize LCD hardware for ClaudeBuddy")
        sys.exit(1)

    stats = load_stats(base_dir)
    outbound: list[dict] = []

    def on_send(obj: dict):
        outbound.append(obj)

    def on_hb(hb: Heartbeat):
        state.heartbeat = hb
        state.ble_connected = True
        state.update_persona_from_heartbeat()
        if hb.tokens > stats.tokens:
            stats.add_tokens(hb.tokens - stats.tokens)

    protocol = ProtocolHandler(on_heartbeat=on_hb, on_send=on_send)

    def on_ble_rx(data: bytes):
        protocol.feed_bytes(data)

    ble = BLEServer(
        state.device_name,
        on_rx=on_ble_rx,
        on_connected=lambda c: setattr(state, "ble_connected", c),
        mock_ble=mock_ble,
    )
    ble.start()

    hat_pins = cfg.get("claude_buddy_input") if isinstance(cfg.get("claude_buddy_input"), dict) else None
    inputs = LCDHatInput(base_dir, pins=hat_pins)

    fps = max(1, min(60, int(cfg.get("lcd_refresh_rate", ovbuddy.LCD_REFRESH_RATE))))
    frame_interval = 1.0 / fps
    status_interval = 2.0
    last_status = 0.0
    print(f"ClaudeBuddy started ({display.name}, {fps} FPS, mock_ble={mock_ble})")

    try:
        last_frame = 0.0
        while True:
            for obj in outbound:
                ble.send(protocol.format_line(obj))
            outbound.clear()

            for ev in inputs.poll():
                handle_input(state, ev, stats, protocol, species_count())

            now = time.time()
            state.tick += 1
            state.update_persona_from_heartbeat()

            if now - last_frame >= frame_interval:
                if not state.screen_off:
                    img = render_frame(state)
                    display.show_pil(img)
                last_frame = now

            if now - last_status >= status_interval:
                write_status(
                    base_dir,
                    state,
                    ble_name=ble.advertised_name,
                    ble_mock=ble.is_mock,
                    ble_advertising=ble.le_advertising_active(),
                )
                last_status = now

            if stats._dirty:
                save_stats(base_dir, stats)

            time.sleep(0.01)
    except KeyboardInterrupt:
        print("\nClaudeBuddy stopping...")
    finally:
        inputs.close()
        ble.stop()
        try:
            display.sleep()
        except Exception:
            pass


if __name__ == "__main__":
    run()
