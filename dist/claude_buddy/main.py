#!/usr/bin/env python3
"""ClaudeBuddy main loop — LCD HAT + BLE/Terminal."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import threading
import time
from typing import Callable, Optional

# Ensure dist/ is on path when run as script
_DIST = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _DIST not in sys.path:
    sys.path.insert(0, _DIST)

import ov_buddy.main as ovbuddy  # noqa: E402
from core.display import (  # noqa: E402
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


class TerminalHeartbeatSource:
    """Polls .terminal_buddy_state.json and fires on_heartbeat when new data arrives.

    The file is written by the /api/terminal-buddy/heartbeat Flask endpoint each
    time Claude Code hooks POST a session-state update from the Mac.  When the
    file stops updating the existing Heartbeat.is_stale() logic naturally drives
    the display back to SLEEP after 30 s.
    """

    def __init__(
        self,
        state_path: str,
        on_heartbeat: Callable[[Heartbeat], None],
        poll_interval: float = 1.0,
    ) -> None:
        self._path = state_path
        self._on_heartbeat = on_heartbeat
        self._poll_interval = poll_interval
        # Pre-seed from existing file so stale data from a previous session
        # isn't replayed after a Pi reboot.
        self._last_ts: float = self._read_ts()
        self._thread: Optional[threading.Thread] = None
        self._running = False

    def _read_ts(self) -> float:
        if not os.path.isfile(self._path):
            return 0.0
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return float(data.get("ts", 0.0))
        except Exception:
            return 0.0

    def start(self) -> None:
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="terminal-hb")
        self._thread.start()

    def stop(self) -> None:
        self._running = False

    def _loop(self) -> None:
        while self._running:
            try:
                self._poll()
            except Exception:
                pass
            time.sleep(self._poll_interval)

    def _poll(self) -> None:
        if not os.path.isfile(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        ts = float(data.get("ts", 0.0))
        if ts <= self._last_ts:
            return
        self._last_ts = ts
        self._on_heartbeat(Heartbeat.from_dict(data))


def _file_suffix(passcode: str) -> str:
    """Return a filename suffix derived from the passcode so each paired Buddy uses its own files."""
    if not passcode:
        return ""
    return "_" + hashlib.sha256(passcode.encode()).hexdigest()[:8]


def _load_claude_config(base_dir: str) -> dict:
    """Merge general + ClaudeBuddy config files.

    config.json holds shared/device settings (e.g. lcd_refresh_rate) while
    config_claudebuddy.json holds the claude_buddy_* keys; the latter overlays
    the former. Legacy single-file deployments keep every key in config.json,
    which still works since it is read first.
    """
    merged: dict = {}
    for name in ("config.json", "config_claudebuddy.json"):
        path = os.path.join(base_dir, name)
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    merged.update(data)
            except (json.JSONDecodeError, OSError):
                pass
    return merged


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


def run(display=None, skip_boot_qr=False):
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(base_dir)
    ovbuddy.load_config(force=True)

    if ovbuddy.DISPLAY_TYPE != "lcd":
        print("ClaudeBuddy requires display_type 'lcd' in config.json")
        sys.exit(1)

    cfg = _load_claude_config(base_dir)
    state = AppState()
    state.device_name = str(cfg.get("claude_buddy_device_name", getattr(ovbuddy, "CLAUDE_BUDDY_DEVICE_NAME", "Claude")))
    state.species_index = int(cfg.get("claude_buddy_species", getattr(ovbuddy, "CLAUDE_BUDDY_SPECIES", 0)))

    # Source mode: "ble" (default) | "terminal" | "both"
    source_mode = str(cfg.get("claude_buddy_source", "ble")).lower().strip()
    if source_mode not in ("ble", "terminal", "both"):
        print(f"WARNING: Unknown claude_buddy_source {source_mode!r}, falling back to 'ble'")
        source_mode = "ble"
    state.source_mode = source_mode

    use_ble = source_mode in ("ble", "both")
    use_terminal = source_mode in ("terminal", "both")

    mock_ble = _parse_bool(
        cfg.get("claude_buddy_mock_ble", getattr(ovbuddy, "CLAUDE_BUDDY_MOCK_BLE", False)),
        False,
    )
    # In terminal-only mode force BLE to mock so the BLE stack doesn't block startup
    if source_mode == "terminal":
        mock_ble = True
    if mock_ble:
        os.environ["CLAUDE_BUDDY_MOCK_BLE"] = "1"

    if display is None or not isinstance(display, HardwareLCDBackend):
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

    # When launched via launcher.py the display is already initialized and boot QR was shown.
    if display is None or not skip_boot_qr:
        if not init_hardware_lcd(
            display,
            inverted=ovbuddy.INVERTED,
            splash_title="ClaudeBuddy",
            splash_subtitle=state.device_name[:18],
            orient_fn=ovbuddy._apply_display_orientation,
        ):
            print("ERROR: Failed to initialize LCD hardware for ClaudeBuddy")
            sys.exit(1)

        if ovbuddy.QR_CODE_DISPLAY_DURATION > 0:
            try:
                ovbuddy.wait_for_network_ip(timeout=8.0)
                ovbuddy.render_qr_code(display)
            except Exception as e:
                print(f"WARNING: render_qr_code failed: {e}")
            print(f"Showing IP/QR screen for {ovbuddy.QR_CODE_DISPLAY_DURATION} seconds...")
            end = time.time() + ovbuddy.QR_CODE_DISPLAY_DURATION
            while time.time() < end:
                try:
                    display.pump()
                except Exception:
                    pass
                time.sleep(0.2)

    stats = load_stats(base_dir)
    outbound: list[dict] = []
    passcode = str(cfg.get("claude_buddy_passcode", getattr(ovbuddy, "CLAUDE_BUDDY_PASSCODE", "")))
    suffix = _file_suffix(passcode)
    permission_path = os.path.join(base_dir, f".terminal_buddy_permission{suffix}.json")

    def on_send(obj: dict):
        outbound.append(obj)
        # Always persist permission decisions so the Mac hook can poll for them regardless
        # of source mode — in BLE mode the hook may have originated the permission request
        # via HTTP even though heartbeats flow over BLE.
        if obj.get("cmd") == "permission":
            try:
                with open(permission_path, "w", encoding="utf-8") as _f:
                    json.dump(obj, _f)
            except OSError:
                pass

    def on_hb(hb: Heartbeat):
        # Don't let a no-waiting heartbeat (async PostToolUse, mock-BLE idle, or a BLE
        # keepalive that arrived while an HTTP-sourced permission is pending) clear an
        # active approval request before the user presses a button.
        if state.approval_mode and hb.waiting == 0:
            state.heartbeat.last_rx = time.time()  # keep fresh to avoid stale timeout
            return
        state.heartbeat = hb
        state.ble_connected = True
        state.ble_secure = protocol._authenticated
        state.update_persona_from_heartbeat()
        if hb.tokens > stats.tokens:
            stats.add_tokens(hb.tokens - stats.tokens)

    protocol = ProtocolHandler(on_heartbeat=on_hb, on_send=on_send, passcode=passcode)

    def on_ble_rx(data: bytes):
        protocol.feed_bytes(data)

    def on_ble_connected(connected: bool):
        state.ble_connected = connected
        if connected:
            # New client — reset RX buffer so stale bytes from the previous
            # session don't corrupt the first packet of the new one.
            protocol.reset_session()

    ble = BLEServer(
        state.device_name,
        on_rx=on_ble_rx,
        on_connected=on_ble_connected,
        mock_ble=mock_ble,
    )
    # In terminal-only mode the BLE stack is not needed — skip start() entirely
    # so the mock loop doesn't pollute the display with "mock: idle" heartbeats.
    if use_ble:
        ble.start()

    # Always start the terminal heartbeat source: Claude Code hooks (PermissionRequest,
    # PreToolUse, etc.) POST to the Pi's Flask endpoint regardless of source_mode, so
    # we need the poller running even in BLE mode to catch hook-based permission requests.
    state_path = os.path.join(base_dir, f".terminal_buddy_state{suffix}.json")
    terminal_source = TerminalHeartbeatSource(state_path, on_hb)
    terminal_source.start()

    hat_pins = cfg.get("claude_buddy_input") if isinstance(cfg.get("claude_buddy_input"), dict) else None
    inputs = LCDHatInput(base_dir, pins=hat_pins)

    cfg_buddy_path = os.path.join(base_dir, "config_claudebuddy.json")

    def save_config():
        existing: dict = {}
        if os.path.isfile(cfg_buddy_path):
            try:
                with open(cfg_buddy_path, "r", encoding="utf-8") as f:
                    existing = json.load(f)
            except (json.JSONDecodeError, OSError):
                pass
        existing["claude_buddy_species"] = state.species_index
        existing["claude_buddy_source"] = state.source_mode
        try:
            with open(cfg_buddy_path, "w", encoding="utf-8") as f:
                json.dump(existing, f, indent=2)
        except OSError as e:
            print(f"claude_buddy: failed to save config: {e}")

    fps = max(1, min(60, int(cfg.get("lcd_refresh_rate", ovbuddy.LCD_REFRESH_RATE))))
    frame_interval = 1.0 / fps
    status_interval = 2.0
    last_status = 0.0
    wifi_refresh_interval = 5.0
    last_wifi_refresh = 0.0
    print(f"ClaudeBuddy started ({display.name}, {fps} FPS, source={source_mode}, mock_ble={mock_ble})")

    try:
        last_frame = 0.0
        while True:
            for obj in outbound:
                ble.send(protocol.format_line(obj))
            outbound.clear()

            for ev in inputs.poll():
                handle_input(state, ev, stats, protocol, species_count(), save_fn=save_config)

            now = time.time()
            state.tick += 1
            was_connected = state.ble_connected
            state.update_persona_from_heartbeat()
            # Heartbeat went stale → session ended; reset auth for next connection
            if was_connected and not state.ble_connected:
                protocol.reset_auth()
                state.ble_secure = False

            if now - last_frame >= frame_interval:
                if not state.screen_off:
                    img = ovbuddy._apply_display_orientation(render_frame(state))
                    display.show_pil(img)
                last_frame = now

            if now - last_wifi_refresh >= wifi_refresh_interval:
                try:
                    import socket
                    wifi_st = ovbuddy.get_wifi_status()
                    state.wifi_ssid = str(wifi_st.get("ssid") or "")
                    state.wifi_ip = str(wifi_st.get("ip") or ovbuddy.get_local_ip() or "")
                    hostname = socket.gethostname()
                    state.wifi_url = f"{hostname}.local:8080"
                except Exception:
                    pass
                last_wifi_refresh = now

            if now - last_status >= status_interval:
                if use_terminal and not use_ble:
                    status_ble_name = "terminal"
                    status_ble_mock = False
                    status_ble_adv = False
                else:
                    status_ble_name = ble.advertised_name
                    status_ble_mock = ble.is_mock
                    status_ble_adv = ble.le_advertising_active()
                write_status(
                    base_dir,
                    state,
                    ble_name=status_ble_name,
                    ble_mock=status_ble_mock,
                    ble_advertising=status_ble_adv,
                )
                last_status = now

            if stats._dirty:
                save_stats(base_dir, stats)

            time.sleep(0.01)
    except KeyboardInterrupt:
        print("\nClaudeBuddy stopping...")
    finally:
        inputs.close()
        if terminal_source is not None:
            terminal_source.stop()
        ble.stop()
        try:
            display.sleep()
        except Exception:
            pass


if __name__ == "__main__":
    run()
