#!/usr/bin/env python3
import time
import requests
import sys
import os

# Path anchors — defined early so module-level code can use them.
_OV_BUDDY_DIR = os.path.dirname(os.path.abspath(__file__))  # dist/ov_buddy/
_DIST_DIR = os.path.dirname(_OV_BUDDY_DIR)                   # dist/
# Ensure dist/ is in sys.path when this module is run directly.
if _DIST_DIR not in sys.path:
    sys.path.insert(0, _DIST_DIR)
import signal
import re
import argparse
import json
import threading
import io
import socket
import subprocess
import uuid
import hmac
import hashlib
import secrets
import shutil
import textwrap
import atexit
from datetime import datetime, timedelta
try:
    from zoneinfo import ZoneInfo
    ZONEINFO_AVAILABLE = True
except ImportError:
    try:
        from backports.zoneinfo import ZoneInfo
        ZONEINFO_AVAILABLE = True
    except ImportError:
        ZONEINFO_AVAILABLE = False

# Optional imports for web server
try:
    from flask import Flask, request, jsonify, render_template, Response
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False
    print("Warning: Flask not available. Web server will not start.")
    print("  To install: pip3 install flask")

try:
    from zeroconf import ServiceInfo, Zeroconf
    ZEROCONF_AVAILABLE = True
except ImportError:
    ZEROCONF_AVAILABLE = False
    print("Warning: zeroconf not available. Bonjour service will not be available.")
    print("  To install: pip3 install zeroconf")

# Optional imports for QR code
try:
    import pyqrcode
    QRCODE_AVAILABLE = True
except ImportError:
    QRCODE_AVAILABLE = False
    print("Warning: pyqrcode not available. QR code will not be displayed.")
    print("  To install: pip3 install pyqrcode  (pypng optional)")

# Check if requirements.txt exists and suggest installation
if not FLASK_AVAILABLE or not ZEROCONF_AVAILABLE:
    script_dir = _DIST_DIR
    requirements_file = os.path.join(script_dir, "requirements.txt")
    if os.path.exists(requirements_file):
        print(f"  To install all dependencies: pip3 install -r {requirements_file}")

# Test mode: set TEST_MODE=1 environment variable to run without display hardware
TEST_MODE = os.getenv("TEST_MODE", "0") == "1"

# Output backend selection:
# - hardware: Waveshare eInk via epd2in13_V4 (Pi)
# - terminal: ANSI "screen" in terminal (macOS / dev)
# - sim: render the same PIL screens but write to a PNG file (future: nicer viewer)
OUTPUT_MODE = (os.getenv("OVBUDDY_OUTPUT") or "").strip().lower()
if not OUTPUT_MODE:
    # Sensible default: if TEST_MODE, prefer terminal; otherwise hardware.
    OUTPUT_MODE = "terminal" if TEST_MODE else "hardware"
if OUTPUT_MODE not in ("hardware", "terminal", "sim"):
    print(f"Warning: invalid OVBUDDY_OUTPUT={OUTPUT_MODE!r}; falling back to 'hardware'")
    OUTPUT_MODE = "hardware"

# Optional PIL for QR + eInk rendering (hardware + sim)
PIL_AVAILABLE = False
try:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False

# Optional hardware drivers (Pi only)
EPD_AVAILABLE = False
LCD_AVAILABLE = False
if OUTPUT_MODE == "hardware" and not TEST_MODE:
    try:
        from core import epd2in13_V4  # type: ignore
        EPD_AVAILABLE = True
    except Exception as e:
        EPD_AVAILABLE = False
        # Don't change OUTPUT_MODE here - LCD might be available
    
    # Try to import LCD driver (luma.lcd supports ST7735 used by 1.44" LCD HAT)
    try:
        from luma.lcd.device import st7735  # type: ignore
        from luma.core.interface.serial import spi as spi_serial  # type: ignore
        LCD_AVAILABLE = True
    except ImportError:
        # luma.lcd not installed - that's okay, user might only have eInk
        LCD_AVAILABLE = False

from core.display import (
    DisplayBackend,
    TerminalDisplayBackend,
    SimDisplayBackend,
    HardwareEinkBackend,
    HardwareLCDBackend,
    create_display_backend as _create_display_backend_impl,
)

# Terminal UI mode: in TEST_MODE, render a "screen-like" layout in the terminal.
TERMINAL_UI = os.getenv("OVBUDDY_TERMINAL_UI", "0") == "1"
TERMINAL_ASCII = os.getenv("OVBUDDY_TERMINAL_ASCII", "0") == "1"
TERMINAL_COLOR = os.getenv("OVBUDDY_TERMINAL_COLOR", "1") != "0"

def _terminal_enabled() -> bool:
    # Enabled when using the terminal output backend, or when explicitly requested.
    if OUTPUT_MODE != "terminal" and not TERMINAL_UI:
        return False
    try:
        if not sys.stdout.isatty():
            return False
        term = (os.getenv("TERM") or "").strip().lower()
        if not term or term == "dumb":
            return False
        return True
    except Exception:
        return False

def _term_home_clear():
    """Clear screen + move cursor home (best-effort)."""
    try:
        sys.stdout.write("\033[2J\033[H")
        sys.stdout.flush()
    except Exception:
        pass

def _term_hide_cursor(hide: bool = True):
    try:
        sys.stdout.write("\033[?25l" if hide else "\033[?25h")
        sys.stdout.flush()
    except Exception:
        pass

def _term_box_lines(
    content_lines,
    title_left: str = "",
    title_right: str = "",
    width=None,
    height=None,
):
    """Return a list of strings representing a boxed 'screen'."""
    cols = shutil.get_terminal_size(fallback=(80, 24)).columns
    # Keep it comfortably within typical terminal widths.
    w = width if isinstance(width, int) and width >= 30 else min(max(48, cols - 2), 90)
    inner_w = w - 2

    # Reasonable default height: enough to look like a small display but not fill the whole terminal.
    if isinstance(height, int) and height >= 8:
        h = height
    else:
        h = min(22, max(14, shutil.get_terminal_size(fallback=(80, 24)).lines - 2))
    inner_h = h - 2

    if TERMINAL_ASCII:
        tl, tr, bl, br, hz, vt = "+", "+", "+", "+", "-", "|"
    else:
        tl, tr, bl, br, hz, vt = "┌", "┐", "└", "┘", "─", "│"

    def fit(s: str, max_len: int) -> str:
        s = safe_ascii(str(s))
        return s[:max_len] if len(s) > max_len else s

    # Header line (within the box)
    left = fit(title_left, inner_w)
    right = fit(title_right, inner_w)
    if right:
        space = inner_w - len(left) - len(right)
        if space < 1:
            # Truncate left first.
            left = fit(left, max(0, inner_w - len(right) - 1))
            space = inner_w - len(left) - len(right)
        header = left + (" " * max(1, space)) + right
    else:
        header = left.ljust(inner_w)

    # Prepare body content: wrap long lines, clamp to height.
    body = []
    for line in content_lines or []:
        line = safe_ascii("" if line is None else str(line))
        if not line:
            body.append("")
            continue
        wrapped = textwrap.wrap(line, width=inner_w) or [""]
        body.extend(wrapped)

    # Ensure body fits inside the box, leaving 1 line for header and 1 for divider.
    body_room = max(0, inner_h - 2)
    body = body[:body_room]
    while len(body) < body_room:
        body.append("")

    divider = (hz * inner_w)
    lines = [f"{tl}{hz * inner_w}{tr}", f"{vt}{header}{vt}", f"{vt}{divider}{vt}"]
    for b in body:
        lines.append(f"{vt}{b.ljust(inner_w)}{vt}")
    lines.append(f"{bl}{hz * inner_w}{br}")
    return lines

def _term_render_screen(title_left: str, title_right: str, content_lines, inverted: bool = False):
    if not _terminal_enabled():
        return False
    _term_home_clear()
    _term_hide_cursor(True)
    lines = _term_box_lines(content_lines, title_left=title_left, title_right=title_right)
    if inverted and TERMINAL_COLOR:
        sys.stdout.write("\033[7m")
    sys.stdout.write("\n".join(lines) + "\n")
    if inverted and TERMINAL_COLOR:
        sys.stdout.write("\033[0m")
    sys.stdout.flush()
    return True

def _term_restore():
    """Restore terminal state (cursor + attributes). Safe to call multiple times."""
    try:
        _term_hide_cursor(False)
        sys.stdout.write("\033[0m")
        sys.stdout.flush()
    except Exception:
        pass

# Always register restore; it is safe even when terminal UI isn't used.
atexit.register(_term_restore)


def create_display_backend():
    """Create the selected display backend. Returns a DisplayBackend instance."""
    global DISPLAY_WIDTH, DISPLAY_HEIGHT
    backend = _create_display_backend_impl(
        OUTPUT_MODE,
        test_mode=TEST_MODE,
        config_file="config.json",
        display_type=DISPLAY_TYPE if "DISPLAY_TYPE" in globals() else None,
        inverted_getter=lambda: INVERTED,
        epd_available=EPD_AVAILABLE,
        lcd_available=LCD_AVAILABLE,
    )
    if OUTPUT_MODE == "sim":
        DISPLAY_WIDTH = backend.width
        DISPLAY_HEIGHT = backend.height
    return backend



# --------------------------
# VERSION
# --------------------------
VERSION = "0.0.15"
# --------------------------
# CONFIGURATION
# --------------------------
# Configuration is split across three files (all live next to this script):
#   - config.json            : general/device settings (display, wifi/AP, updates, default_app)
#   - config_ovbuddy.json     : OVBuddy (transit) app settings
#   - config_claudebuddy.json : ClaudeBuddy app settings
# In memory we keep a single merged config; persistence routes each key to the
# correct file based on the categorization below. Reading merges all three and
# falls back to legacy keys still present in config.json (for migration).
CONFIG_FILE = "config.json"
CONFIG_FILE_OVBUDDY = "config_ovbuddy.json"
CONFIG_FILE_CLAUDEBUDDY = "config_claudebuddy.json"
CONFIG_LOCK = threading.RLock()  # reentrant: load_config may call save_config to seed defaults
CONFIG_LAST_MODIFIED = 0

# Keys that belong to the OVBuddy (transit) app config file.
OVBUDDY_CONFIG_KEYS = (
    "stations",
    "lines",
    "refresh_interval",
    "destination_prefixes_to_remove",
    "destination_exceptions",
    "max_departures",
    "departure_layout",
    "destination_scroll",
    "force_scroll",
    "scroll_speed_factor",
)

# Keys that belong to the ClaudeBuddy app config file.
CLAUDEBUDDY_CONFIG_KEYS = (
    "claude_buddy_device_name",
    "claude_buddy_species",
    "claude_buddy_mock_ble",
    "claude_buddy_source",
    "claude_buddy_pi_url",
    "claude_buddy_passcode",
    "claude_buddy_input",
)


def _config_dir() -> str:
    return _DIST_DIR


def _config_paths() -> dict:
    """Map of logical file name -> absolute path for all three config files."""
    base = _config_dir()
    return {
        CONFIG_FILE: os.path.join(base, CONFIG_FILE),
        CONFIG_FILE_OVBUDDY: os.path.join(base, CONFIG_FILE_OVBUDDY),
        CONFIG_FILE_CLAUDEBUDDY: os.path.join(base, CONFIG_FILE_CLAUDEBUDDY),
    }


def _config_file_for_key(key: str) -> str:
    """Return which config file a given key should be persisted to."""
    if key in OVBUDDY_CONFIG_KEYS:
        return CONFIG_FILE_OVBUDDY
    if key in CLAUDEBUDDY_CONFIG_KEYS:
        return CONFIG_FILE_CLAUDEBUDDY
    return CONFIG_FILE


def _combined_config_mtime():
    """Combined modification signature across all existing config files."""
    sig = []
    for name, path in _config_paths().items():
        try:
            sig.append((name, os.path.getmtime(path)))
        except OSError:
            sig.append((name, 0.0))
    return tuple(sig)


def _read_merged_config() -> dict:
    """Read and merge all config files into a single dict.

    Order matters for migration: config.json is read first (legacy single-file
    deployments keep every key there), then the app-specific files overlay it so
    their values win once they exist.
    """
    merged: dict = {}
    for name in (CONFIG_FILE, CONFIG_FILE_OVBUDDY, CONFIG_FILE_CLAUDEBUDDY):
        path = _config_paths()[name]
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                merged.update(data)
        except json.JSONDecodeError as e:
            print(f"Error parsing {name}: {e}. Ignoring file.")
        except Exception as e:
            print(f"Error reading {name}: {e}. Ignoring file.")
    return merged


def _partition_config(full: dict) -> dict:
    """Split a full config dict into {file_name: {keys for that file}}."""
    buckets = {CONFIG_FILE: {}, CONFIG_FILE_OVBUDDY: {}, CONFIG_FILE_CLAUDEBUDDY: {}}
    for key, value in full.items():
        buckets[_config_file_for_key(key)][key] = value
    return buckets

# --------------------------
# WEB UI MODULE SETTINGS
# --------------------------
# These settings control which modules/panels are enabled in the web UI and which
# backend endpoints/features are active. They are stored separately from
# config.json so the web UI can still function even if config.json usage is
# disabled.
WEB_SETTINGS_FILE = "web_settings.json"
WEB_SETTINGS_LOCK = threading.Lock()

DEFAULT_WEB_SETTINGS = {
    "modules": {
        # When disabled: the web auth panel is collapsed and Flask does NOT require Basic Auth.
        "web_auth_basic": False,
        # When disabled: config.json panel is collapsed and DEFAULT_CONFIG values are used (config.json is ignored).
        "config_json": True,
        # When disabled: systemctl status panel is collapsed and /api/services/* is disabled.
        "systemctl_status": True,
        # When disabled: iwconfig panel is collapsed and /api/wifi/* is disabled.
        "iwconfig": True,
        # When disabled: shutdown panel is collapsed and /api/shutdown + /api/reboot are disabled.
        "shutdown": True,
    }
}

# Current web module flags (loaded from WEB_SETTINGS_FILE, falls back to defaults).
WEB_MODULES = dict(DEFAULT_WEB_SETTINGS["modules"])

def _web_settings_path() -> str:
    return os.path.join(_DIST_DIR, WEB_SETTINGS_FILE)

def _is_module_enabled(name: str) -> bool:
    try:
        return bool(WEB_MODULES.get(str(name), True))
    except Exception:
        return True

def load_web_settings():
    """Load web module settings from web_settings.json (best-effort)."""
    global WEB_MODULES
    with WEB_SETTINGS_LOCK:
        path = _web_settings_path()
        if not os.path.exists(path):
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(DEFAULT_WEB_SETTINGS, f, indent=2, ensure_ascii=False)
            except Exception:
                # If we cannot write, just keep defaults.
                WEB_MODULES = dict(DEFAULT_WEB_SETTINGS["modules"])
                return dict(WEB_MODULES)
            WEB_MODULES = dict(DEFAULT_WEB_SETTINGS["modules"])
            return dict(WEB_MODULES)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
            mods = data.get("modules", {}) if isinstance(data, dict) else {}
            merged = dict(DEFAULT_WEB_SETTINGS["modules"])
            if isinstance(mods, dict):
                for k, v in mods.items():
                    if k in merged:
                        merged[k] = _parse_bool(v, merged[k])
            WEB_MODULES = merged
            return dict(WEB_MODULES)
        except Exception:
            WEB_MODULES = dict(DEFAULT_WEB_SETTINGS["modules"])
            return dict(WEB_MODULES)

def save_web_settings(new_modules: dict):
    """Persist web module settings to web_settings.json (validated)."""
    global WEB_MODULES
    if not isinstance(new_modules, dict):
        return False
    allowed = set(DEFAULT_WEB_SETTINGS["modules"].keys())
    merged = dict(WEB_MODULES) if isinstance(WEB_MODULES, dict) else dict(DEFAULT_WEB_SETTINGS["modules"])
    for k, default_val in DEFAULT_WEB_SETTINGS["modules"].items():
        if k in new_modules:
            merged[k] = _parse_bool(new_modules.get(k), default_val)
    # Drop unknown keys by only keeping allowed
    merged = {k: bool(merged.get(k, DEFAULT_WEB_SETTINGS["modules"][k])) for k in allowed}

    with WEB_SETTINGS_LOCK:
        try:
            path = _web_settings_path()
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"modules": merged}, f, indent=2, ensure_ascii=False)
            WEB_MODULES = dict(merged)
            return True
        except Exception:
            return False

# Default configuration values (used as fallback)
DEFAULT_CONFIG = {
    "stations": ["Zürich Saalsporthalle", "Zürich, Saalsporthalle"],
    "lines": ["S4", "T13", "T5"],
    "refresh_interval": 20,
    "qr_code_display_duration": 10,
    "destination_prefixes_to_remove": ["Zurich ", "Zurich, ", "Zuerich ", "Zuerich, ", "Zürich ", "Zürich, "],
    "destination_exceptions": ["HB", "Hbf"],
    "inverted": False,
    "max_departures": 6,
    # Display type: "eink" (default) or "lcd" (for Waveshare 1.44" LCD HAT)
    "display_type": "eink",
    # Display orientation:
    # - bottom: ports at bottom (default)
    # - top: ports at top (equivalent to legacy flip_display=true)
    # - left: ports on left (90° CW)
    # - right: ports on right (90° CCW)
    "display_orientation": "bottom",
    # Legacy boolean; still read/written for backward compatibility.
    "flip_display": False,
    # Refresh mode: "full" (default, full refresh), "partial" (partial refresh), or "burst" (5x partial refresh)
    "refresh_mode": "full",
    # Legacy boolean; still read/written for backward compatibility.
    "use_partial_refresh": False,
    # Departure layout: "1row" (default, single row per connection) or "2row" (two rows per connection)
    "departure_layout": "1row",
    # Destination scroll: enable scrolling destination text from right to left (LCD, or e-ink with partial refresh; works in both 1-row and 2-row modes)
    "destination_scroll": False,
    # Force scroll: always scroll destinations even if text fits on display (default False)
    # When False, scrolling only happens if text is wider than available space
    "force_scroll": False,
    # Scroll speed factor: multiplier for scrolling speed (0.1-5.0, default 1.0)
    # Higher values scroll faster. All destinations scroll at the same speed.
    "scroll_speed_factor": 1.0,
    # LCD refresh rate (FPS): display refresh rate for LCD screens in frames per second (1-60, default 30)
    # Higher values enable smoother scrolling but use more CPU. Only applies to LCD displays.
    "lcd_refresh_rate": 30,
    # E-ink partial update interval (seconds): how often to update e-ink display with partial/burst refresh (0.5-20, default 2)
    # Only applies to e-ink displays with partial or burst refresh mode enabled.
    "eink_partial_interval": 2.0,
    # Keep this in sync with the web UI footer link + the canonical upstream repo.
    "update_repository_url": "https://github.com/SecretGnome/OVBuddy",
    "auto_update": True,
    "ap_fallback_enabled": True,
    "ap_ssid": "OVBuddy",
    "ap_password": "password",
    "display_ap_password": True,
    # Last-known WiFi (used by wifi-monitor on boot to attempt reconnect before AP fallback)
    "last_wifi_ssid": "",
    "last_wifi_password": "",
    # Known WiFi networks (SSID -> {password, last_connected, last_seen})
    "known_wifis": {},
    # Boot app: OVBuddy (transit) or ClaudeBuddy (desk pet + BLE)
    "default_app": "OVBuddy",
    # ClaudeBuddy options (when default_app is ClaudeBuddy)
    "claude_buddy_device_name": "Claude",
    "claude_buddy_species": 0,
    "claude_buddy_mock_ble": False,
    "claude_buddy_source": "ble",
    "claude_buddy_pi_url": "http://claudebuddy.local:8080",
    "claude_buddy_passcode": "",
}

# Keys managed outside the main save dict but preserved in config.json
CONFIG_EXTRA_KEYS = (
    "default_app",
    "claude_buddy_device_name",
    "claude_buddy_species",
    "claude_buddy_mock_ble",
    "claude_buddy_source",
    "claude_buddy_pi_url",
    "claude_buddy_passcode",
    "claude_buddy_input",
    "config_display_duration",
)

def _normalize_default_app(value):
    if not isinstance(value, str):
        return DEFAULT_CONFIG["default_app"]
    key = value.strip().lower().replace(" ", "").replace("_", "")
    if key == "ovbuddy":
        return "OVBuddy"
    if key == "claudebuddy":
        return "ClaudeBuddy"
    if value.strip() in ("OVBuddy", "ClaudeBuddy"):
        return value.strip()
    return DEFAULT_CONFIG["default_app"]


def _parse_bool(value, default=False) -> bool:
    """Parse bools that may come from JSON as bool/int/str.

    Important: bool("false") is True in Python, so we must not use bool(...) on strings.
    """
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

def get_local_time_str(format_str="%H:%M"):
    """Get current local time as a formatted string, respecting system timezone changes.
    
    This function reads the system timezone dynamically to ensure it picks up timezone
    changes without requiring a process restart. Falls back to datetime.now() if
    timezone reading fails.
    """
    try:
        # Try to get timezone from system
        result = subprocess.run(
            ['timedatectl', 'show', '--property=Timezone', '--value'],
            capture_output=True,
            text=True,
            timeout=2
        )
        if result.returncode == 0:
            timezone_str = result.stdout.strip()
            if timezone_str and ZONEINFO_AVAILABLE:
                try:
                    tz = ZoneInfo(timezone_str)
                    now = datetime.now(tz)
                    return now.strftime(format_str)
                except Exception:
                    pass  # Fall through to datetime.now()
    except Exception:
        pass  # Fall through to datetime.now()
    
    # Fallback: use datetime.now() which should respect system timezone
    # Note: This may not pick up timezone changes until process restart,
    # but it's better than time.strftime() which definitely won't
    return datetime.now().strftime(format_str)

# Configuration variables (will be loaded from config.json)
STATIONS = DEFAULT_CONFIG["stations"]
LINES = DEFAULT_CONFIG["lines"]
REFRESH_INTERVAL = DEFAULT_CONFIG["refresh_interval"]
QR_CODE_DISPLAY_DURATION = DEFAULT_CONFIG["qr_code_display_duration"]
DESTINATION_PREFIXES_TO_REMOVE = DEFAULT_CONFIG["destination_prefixes_to_remove"]
DESTINATION_EXCEPTIONS = DEFAULT_CONFIG["destination_exceptions"]
INVERTED = DEFAULT_CONFIG["inverted"]
MAX_DEPARTURES = DEFAULT_CONFIG["max_departures"]
DISPLAY_TYPE = DEFAULT_CONFIG["display_type"]
DISPLAY_ORIENTATION = DEFAULT_CONFIG["display_orientation"]
FLIP_DISPLAY = DEFAULT_CONFIG["flip_display"]  # derived from DISPLAY_ORIENTATION on load/save
REFRESH_MODE = DEFAULT_CONFIG["refresh_mode"]
USE_PARTIAL_REFRESH = DEFAULT_CONFIG["use_partial_refresh"]  # legacy, kept for backward compatibility
DEPARTURE_LAYOUT = DEFAULT_CONFIG["departure_layout"]
DESTINATION_SCROLL = DEFAULT_CONFIG["destination_scroll"]
FORCE_SCROLL = DEFAULT_CONFIG["force_scroll"]
SCROLL_SPEED_FACTOR = DEFAULT_CONFIG["scroll_speed_factor"]
LCD_REFRESH_RATE = DEFAULT_CONFIG["lcd_refresh_rate"]
EINK_PARTIAL_INTERVAL = DEFAULT_CONFIG["eink_partial_interval"]
UPDATE_REPOSITORY_URL = DEFAULT_CONFIG["update_repository_url"]
AUTO_UPDATE = DEFAULT_CONFIG["auto_update"]
AP_FALLBACK_ENABLED = DEFAULT_CONFIG["ap_fallback_enabled"]
AP_SSID = DEFAULT_CONFIG["ap_ssid"]
AP_PASSWORD = DEFAULT_CONFIG["ap_password"]
DISPLAY_AP_PASSWORD = DEFAULT_CONFIG["display_ap_password"]
LAST_WIFI_SSID = DEFAULT_CONFIG["last_wifi_ssid"]
LAST_WIFI_PASSWORD = DEFAULT_CONFIG["last_wifi_password"]
KNOWN_WIFIS = DEFAULT_CONFIG["known_wifis"]
DEFAULT_APP = DEFAULT_CONFIG["default_app"]
CLAUDE_BUDDY_DEVICE_NAME = DEFAULT_CONFIG["claude_buddy_device_name"]
CLAUDE_BUDDY_SPECIES = DEFAULT_CONFIG["claude_buddy_species"]
CLAUDE_BUDDY_MOCK_BLE = DEFAULT_CONFIG["claude_buddy_mock_ble"]
CLAUDE_BUDDY_SOURCE = DEFAULT_CONFIG["claude_buddy_source"]
CLAUDE_BUDDY_PI_URL = DEFAULT_CONFIG["claude_buddy_pi_url"]
CLAUDE_BUDDY_PASSCODE = DEFAULT_CONFIG["claude_buddy_passcode"]
CONFIG_EXTRA = {}

# Display constants (not configurable via web)
DISPLAY_WIDTH = 250
DISPLAY_HEIGHT = 122

def _env_int(name: str, default: int) -> int:
    try:
        raw = os.getenv(name, "")
        if raw is None:
            return default
        raw = str(raw).strip()
        if not raw:
            return default
        return int(raw)
    except Exception:
        return default

# Simulator-only override: allow changing the logical display resolution for the PNG renderer.
# This is intentionally NOT exposed via the web UI and has no effect on hardware mode.
# Note: This will be updated again in create_display_backend() based on display_type,
# but we set it here from env vars as a fallback.
if OUTPUT_MODE == "sim":
    _sim_w = _env_int("OVBUDDY_SIM_WIDTH", 0)
    _sim_h = _env_int("OVBUDDY_SIM_HEIGHT", 0)
    if _sim_w > 0 and _sim_h > 0:
        DISPLAY_WIDTH = _sim_w
        DISPLAY_HEIGHT = _sim_h
    else:
        # If not set via env vars, check display_type from env or config
        sim_display_type = os.getenv("OVBUDDY_SIM_DISPLAY_TYPE", "").strip().lower()
        if not sim_display_type:
            # Try to read from config.json
            try:
                config_path = os.path.join(_DIST_DIR, "config.json")
                if os.path.exists(config_path):
                    with open(config_path, 'r') as f:
                        config = json.load(f)
                        sim_display_type = config.get("display_type", "eink").strip().lower()
            except Exception:
                pass
        if sim_display_type == "lcd":
            DISPLAY_WIDTH = 128
            DISPLAY_HEIGHT = 128
        # else keep defaults (250x122 for eink)

# Global scroll offset for destination text (LCD scrolling feature)
# All destinations scroll together using the same offset
_DESTINATION_SCROLL_OFFSET = 0.0
_DESTINATION_SCROLL_LOCK = threading.Lock()

# UI event file: used to show short feedback messages on the e-ink display
# triggered by web actions (safe IPC between ovbuddy-web and ovbuddy display service).
UI_EVENT_FILE = os.path.join(_DIST_DIR, ".ui_event.json")

def write_ui_event(title: str, message: str, duration_seconds: int = 5):
    """Write a one-shot UI event for the display loop to show (best-effort)."""
    try:
        payload = {
            "title": str(title or "").strip()[:40],
            "message": str(message or "").strip()[:200],
            "created_at": time.time(),
            "duration": int(max(1, min(30, duration_seconds))),
        }
        with open(UI_EVENT_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as e:
        print(f"Warning: could not write UI event: {e}")

def _read_ui_event():
    try:
        if not os.path.exists(UI_EVENT_FILE):
            return None
        with open(UI_EVENT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return None
        title = str(data.get("title", "") or "")
        msg = str(data.get("message", "") or "")
        created = float(data.get("created_at", 0.0) or 0.0)
        duration = int(data.get("duration", 5) or 5)
        if created <= 0:
            created = time.time()
        duration = int(max(1, min(30, duration)))
        # Drop expired events
        if time.time() > (created + duration + 5):
            return None
        return {"title": title, "message": msg, "created_at": created, "duration": duration}
    except Exception:
        return None

def _clear_ui_event():
    try:
        if os.path.exists(UI_EVENT_FILE):
            os.remove(UI_EVENT_FILE)
    except Exception:
        pass

def _is_portrait_orientation() -> bool:
    return DISPLAY_ORIENTATION in ("left", "right")

def _new_oriented_image(bg_color: int, width=None, height=None):
    """Create an image in *viewer* orientation.

    - bottom/top: landscape canvas (width x height)
    - left/right: portrait canvas (height x width) which will be rotated to panel coords
    
    Args:
        bg_color: Background color (0 or 255 for monochrome, or RGB tuple for color)
        width: Display width (defaults to DISPLAY_WIDTH for backward compatibility)
        height: Display height (defaults to DISPLAY_HEIGHT for backward compatibility)
    """
    if width is None:
        width = DISPLAY_WIDTH
    if height is None:
        height = DISPLAY_HEIGHT
    
    # Use RGB mode for LCD displays to support colors, monochrome for eInk
    if DISPLAY_TYPE == "lcd":
        # Convert monochrome color to RGB if needed
        if isinstance(bg_color, int):
            bg_color = (bg_color, bg_color, bg_color) if bg_color in (0, 255) else (255, 255, 255)
        mode = 'RGB'
    else:
        mode = '1'
    
    if _is_portrait_orientation():
        return Image.new(mode, (height, width), bg_color)
    return Image.new(mode, (width, height), bg_color)

def _apply_display_orientation(image):
    """Map a viewer-oriented image to the panel buffer orientation (always DISPLAY_WIDTH x DISPLAY_HEIGHT)."""
    if DISPLAY_ORIENTATION == "top":
        return image.rotate(180, expand=False)
    if DISPLAY_ORIENTATION == "left":
        # left = ports on left = device rotated CW => rotate content CCW to compensate
        return image.rotate(-90, expand=True)
    if DISPLAY_ORIENTATION == "right":
        # right = ports on right = device rotated CCW => rotate content CW to compensate
        return image.rotate(90, expand=True)
    return image

# --------------------------
# CONFIGURATION FUNCTIONS
# --------------------------
def _apply_default_config():
    """Reset all config globals to DEFAULT_CONFIG (thread-safe; caller holds CONFIG_LOCK)."""
    global STATIONS, LINES, REFRESH_INTERVAL, QR_CODE_DISPLAY_DURATION
    global DESTINATION_PREFIXES_TO_REMOVE, DESTINATION_EXCEPTIONS
    global INVERTED, MAX_DEPARTURES, DISPLAY_TYPE, DISPLAY_ORIENTATION, FLIP_DISPLAY, REFRESH_MODE, USE_PARTIAL_REFRESH, DEPARTURE_LAYOUT, DESTINATION_SCROLL, FORCE_SCROLL, SCROLL_SPEED_FACTOR, LCD_REFRESH_RATE, EINK_PARTIAL_INTERVAL, UPDATE_REPOSITORY_URL, AUTO_UPDATE
    global AP_FALLBACK_ENABLED, AP_SSID, AP_PASSWORD, DISPLAY_AP_PASSWORD
    global LAST_WIFI_SSID, LAST_WIFI_PASSWORD, KNOWN_WIFIS
    global DEFAULT_APP, CLAUDE_BUDDY_DEVICE_NAME, CLAUDE_BUDDY_SPECIES, CLAUDE_BUDDY_MOCK_BLE, CLAUDE_BUDDY_SOURCE, CLAUDE_BUDDY_PI_URL, CLAUDE_BUDDY_PASSCODE, CONFIG_EXTRA

    STATIONS = DEFAULT_CONFIG["stations"]
    LINES = DEFAULT_CONFIG["lines"]
    REFRESH_INTERVAL = DEFAULT_CONFIG["refresh_interval"]
    QR_CODE_DISPLAY_DURATION = DEFAULT_CONFIG["qr_code_display_duration"]
    DESTINATION_PREFIXES_TO_REMOVE = DEFAULT_CONFIG["destination_prefixes_to_remove"]
    DESTINATION_EXCEPTIONS = DEFAULT_CONFIG["destination_exceptions"]
    INVERTED = DEFAULT_CONFIG["inverted"]
    MAX_DEPARTURES = DEFAULT_CONFIG["max_departures"]
    DISPLAY_TYPE = DEFAULT_CONFIG["display_type"]
    DISPLAY_ORIENTATION = DEFAULT_CONFIG["display_orientation"]
    FLIP_DISPLAY = (DISPLAY_ORIENTATION == "top")
    REFRESH_MODE = DEFAULT_CONFIG["refresh_mode"]
    USE_PARTIAL_REFRESH = DEFAULT_CONFIG["use_partial_refresh"]
    DEPARTURE_LAYOUT = DEFAULT_CONFIG["departure_layout"]
    DESTINATION_SCROLL = DEFAULT_CONFIG["destination_scroll"]
    FORCE_SCROLL = DEFAULT_CONFIG["force_scroll"]
    SCROLL_SPEED_FACTOR = DEFAULT_CONFIG["scroll_speed_factor"]
    LCD_REFRESH_RATE = DEFAULT_CONFIG["lcd_refresh_rate"]
    EINK_PARTIAL_INTERVAL = DEFAULT_CONFIG["eink_partial_interval"]
    UPDATE_REPOSITORY_URL = DEFAULT_CONFIG["update_repository_url"]
    AUTO_UPDATE = DEFAULT_CONFIG["auto_update"]
    AP_FALLBACK_ENABLED = DEFAULT_CONFIG["ap_fallback_enabled"]
    AP_SSID = DEFAULT_CONFIG["ap_ssid"]
    AP_PASSWORD = DEFAULT_CONFIG["ap_password"]
    DISPLAY_AP_PASSWORD = DEFAULT_CONFIG["display_ap_password"]
    LAST_WIFI_SSID = DEFAULT_CONFIG["last_wifi_ssid"]
    LAST_WIFI_PASSWORD = DEFAULT_CONFIG["last_wifi_password"]
    KNOWN_WIFIS = DEFAULT_CONFIG["known_wifis"]
    DEFAULT_APP = DEFAULT_CONFIG["default_app"]
    CLAUDE_BUDDY_DEVICE_NAME = DEFAULT_CONFIG["claude_buddy_device_name"]
    CLAUDE_BUDDY_SPECIES = DEFAULT_CONFIG["claude_buddy_species"]
    CLAUDE_BUDDY_MOCK_BLE = DEFAULT_CONFIG["claude_buddy_mock_ble"]
    CLAUDE_BUDDY_SOURCE = DEFAULT_CONFIG["claude_buddy_source"]
    CLAUDE_BUDDY_PI_URL = DEFAULT_CONFIG["claude_buddy_pi_url"]
    CLAUDE_BUDDY_PASSCODE = DEFAULT_CONFIG["claude_buddy_passcode"]
    CONFIG_EXTRA = {}

def _load_config_extras(config: dict):
    """Load keys preserved in config.json beyond the core OVBuddy fields."""
    global DEFAULT_APP, CLAUDE_BUDDY_DEVICE_NAME, CLAUDE_BUDDY_SPECIES, CLAUDE_BUDDY_MOCK_BLE, CLAUDE_BUDDY_SOURCE, CLAUDE_BUDDY_PI_URL, CLAUDE_BUDDY_PASSCODE, CONFIG_EXTRA
    DEFAULT_APP = _normalize_default_app(config.get("default_app", DEFAULT_CONFIG["default_app"]))
    CLAUDE_BUDDY_DEVICE_NAME = str(config.get("claude_buddy_device_name", DEFAULT_CONFIG["claude_buddy_device_name"]))
    try:
        CLAUDE_BUDDY_SPECIES = max(0, int(config.get("claude_buddy_species", DEFAULT_CONFIG["claude_buddy_species"])))
    except (TypeError, ValueError):
        CLAUDE_BUDDY_SPECIES = DEFAULT_CONFIG["claude_buddy_species"]
    CLAUDE_BUDDY_MOCK_BLE = _parse_bool(
        config.get("claude_buddy_mock_ble", DEFAULT_CONFIG["claude_buddy_mock_ble"]),
        DEFAULT_CONFIG["claude_buddy_mock_ble"],
    )
    CLAUDE_BUDDY_SOURCE = str(config.get("claude_buddy_source", DEFAULT_CONFIG["claude_buddy_source"]))
    CLAUDE_BUDDY_PI_URL = str(config.get("claude_buddy_pi_url", DEFAULT_CONFIG["claude_buddy_pi_url"]))
    CLAUDE_BUDDY_PASSCODE = str(config.get("claude_buddy_passcode", DEFAULT_CONFIG["claude_buddy_passcode"]))
    CONFIG_EXTRA = {}
    for k, v in config.items():
        if k not in CONFIG_EXTRA_KEYS and k not in (
            "stations", "lines", "refresh_interval", "qr_code_display_duration",
            "destination_prefixes_to_remove", "destination_exceptions", "inverted",
            "max_departures", "display_type", "display_orientation", "flip_display",
            "refresh_mode", "use_partial_refresh", "departure_layout", "destination_scroll",
            "force_scroll", "scroll_speed_factor", "lcd_refresh_rate", "eink_partial_interval",
            "update_repository_url", "auto_update", "ap_fallback_enabled", "ap_ssid",
            "ap_password", "display_ap_password", "last_wifi_ssid", "last_wifi_password",
            "known_wifis",
        ):
            CONFIG_EXTRA[k] = v
    for key in CONFIG_EXTRA_KEYS:
        if key in config:
            CONFIG_EXTRA[key] = config[key]

def load_config(force: bool = False):
    """Load configuration from config.json file (unless disabled via web module settings)."""
    global STATIONS, LINES, REFRESH_INTERVAL, QR_CODE_DISPLAY_DURATION
    global DESTINATION_PREFIXES_TO_REMOVE, DESTINATION_EXCEPTIONS
    global INVERTED, MAX_DEPARTURES, DISPLAY_TYPE, DISPLAY_ORIENTATION, FLIP_DISPLAY, REFRESH_MODE, USE_PARTIAL_REFRESH, DEPARTURE_LAYOUT, DESTINATION_SCROLL, FORCE_SCROLL, SCROLL_SPEED_FACTOR, LCD_REFRESH_RATE, EINK_PARTIAL_INTERVAL, UPDATE_REPOSITORY_URL, AUTO_UPDATE
    global AP_FALLBACK_ENABLED, AP_SSID, AP_PASSWORD, DISPLAY_AP_PASSWORD
    global LAST_WIFI_SSID, LAST_WIFI_PASSWORD, KNOWN_WIFIS
    global DEFAULT_APP, CLAUDE_BUDDY_DEVICE_NAME, CLAUDE_BUDDY_SPECIES, CLAUDE_BUDDY_MOCK_BLE, CLAUDE_BUDDY_SOURCE, CLAUDE_BUDDY_PI_URL, CLAUDE_BUDDY_PASSCODE, CONFIG_EXTRA
    global CONFIG_LAST_MODIFIED

    # Always load web settings first so module flags take effect.
    load_web_settings()

    with CONFIG_LOCK:
        # If config.json usage is disabled, force defaults and do not read/write the file.
        if not _is_module_enabled("config_json"):
            _apply_default_config()
            CONFIG_LAST_MODIFIED = 0
            return

        config_paths = _config_paths()

        # Check if any config file exists
        if not any(os.path.exists(p) for p in config_paths.values()):
            print("Config files not found, using defaults and creating them")
            save_config()  # Create config files with defaults
            return

        try:
            # Check modification time (combined across all config files)
            mtime = _combined_config_mtime()
            if (not force) and (mtime == CONFIG_LAST_MODIFIED):
                return  # No changes, skip reload
            CONFIG_LAST_MODIFIED = mtime

            config = _read_merged_config()

            # Validate and load configuration
            STATIONS = config.get("stations", DEFAULT_CONFIG["stations"])
            LINES = config.get("lines", DEFAULT_CONFIG["lines"])
            REFRESH_INTERVAL = max(1, int(config.get("refresh_interval", DEFAULT_CONFIG["refresh_interval"])))
            QR_CODE_DISPLAY_DURATION = max(0, int(config.get("qr_code_display_duration", DEFAULT_CONFIG["qr_code_display_duration"])))
            DESTINATION_PREFIXES_TO_REMOVE = config.get("destination_prefixes_to_remove", DEFAULT_CONFIG["destination_prefixes_to_remove"])
            DESTINATION_EXCEPTIONS = config.get("destination_exceptions", DEFAULT_CONFIG["destination_exceptions"])
            INVERTED = _parse_bool(config.get("inverted", DEFAULT_CONFIG["inverted"]), DEFAULT_CONFIG["inverted"])
            MAX_DEPARTURES = max(1, min(20, int(config.get("max_departures", DEFAULT_CONFIG["max_departures"]))))
            # Display type: "eink" or "lcd"
            raw_display_type = config.get("display_type", DEFAULT_CONFIG["display_type"])
            if isinstance(raw_display_type, str) and raw_display_type.strip().lower() in ("eink", "lcd"):
                DISPLAY_TYPE = raw_display_type.strip().lower()
            else:
                DISPLAY_TYPE = DEFAULT_CONFIG["display_type"]
            # Orientation: prefer new field, otherwise fall back to legacy flip_display
            raw_orientation = config.get("display_orientation", None)
            if isinstance(raw_orientation, str) and raw_orientation.strip().lower() in ("bottom", "top", "left", "right"):
                DISPLAY_ORIENTATION = raw_orientation.strip().lower()
            else:
                DISPLAY_ORIENTATION = "top" if _parse_bool(config.get("flip_display", DEFAULT_CONFIG["flip_display"]), False) else "bottom"
            # Keep legacy boolean in sync
            FLIP_DISPLAY = (DISPLAY_ORIENTATION == "top")
            # Refresh mode: "full", "partial", or "burst"
            raw_refresh_mode = config.get("refresh_mode", None)
            if isinstance(raw_refresh_mode, str) and raw_refresh_mode.strip().lower() in ("full", "partial", "burst"):
                REFRESH_MODE = raw_refresh_mode.strip().lower()
            else:
                # Backward compatibility: check use_partial_refresh
                use_partial = _parse_bool(config.get("use_partial_refresh", DEFAULT_CONFIG["use_partial_refresh"]), DEFAULT_CONFIG["use_partial_refresh"])
                REFRESH_MODE = "partial" if use_partial else "full"
            # Keep legacy boolean in sync
            USE_PARTIAL_REFRESH = (REFRESH_MODE in ("partial", "burst"))
            # Departure layout: "1row" or "2row"
            raw_departure_layout = config.get("departure_layout", DEFAULT_CONFIG["departure_layout"])
            if isinstance(raw_departure_layout, str) and raw_departure_layout.strip().lower() in ("1row", "2row"):
                DEPARTURE_LAYOUT = raw_departure_layout.strip().lower()
            else:
                DEPARTURE_LAYOUT = DEFAULT_CONFIG["departure_layout"]
            DESTINATION_SCROLL = _parse_bool(config.get("destination_scroll", DEFAULT_CONFIG["destination_scroll"]), DEFAULT_CONFIG["destination_scroll"])
            FORCE_SCROLL = _parse_bool(config.get("force_scroll", DEFAULT_CONFIG["force_scroll"]), DEFAULT_CONFIG["force_scroll"])
            # Scroll speed factor: 0.1-5.0, default 1.0
            raw_scroll_speed = config.get("scroll_speed_factor", DEFAULT_CONFIG["scroll_speed_factor"])
            SCROLL_SPEED_FACTOR = max(0.1, min(5.0, float(raw_scroll_speed))) if isinstance(raw_scroll_speed, (int, float)) else DEFAULT_CONFIG["scroll_speed_factor"]
            # LCD refresh rate: 1-60 FPS, default 30
            raw_lcd_refresh = config.get("lcd_refresh_rate", DEFAULT_CONFIG["lcd_refresh_rate"])
            LCD_REFRESH_RATE = max(1, min(60, int(raw_lcd_refresh))) if isinstance(raw_lcd_refresh, (int, float)) else DEFAULT_CONFIG["lcd_refresh_rate"]
            # E-ink partial interval: 0.5-20 seconds, default 2
            raw_eink_interval = config.get("eink_partial_interval", DEFAULT_CONFIG["eink_partial_interval"])
            EINK_PARTIAL_INTERVAL = max(0.5, min(20.0, float(raw_eink_interval))) if isinstance(raw_eink_interval, (int, float)) else DEFAULT_CONFIG["eink_partial_interval"]
            UPDATE_REPOSITORY_URL = config.get("update_repository_url", DEFAULT_CONFIG["update_repository_url"])
            AUTO_UPDATE = _parse_bool(config.get("auto_update", DEFAULT_CONFIG["auto_update"]), DEFAULT_CONFIG["auto_update"])
            AP_FALLBACK_ENABLED = _parse_bool(config.get("ap_fallback_enabled", DEFAULT_CONFIG["ap_fallback_enabled"]), DEFAULT_CONFIG["ap_fallback_enabled"])
            AP_SSID = str(config.get("ap_ssid", DEFAULT_CONFIG["ap_ssid"]))
            AP_PASSWORD = str(config.get("ap_password", DEFAULT_CONFIG["ap_password"]))
            DISPLAY_AP_PASSWORD = _parse_bool(config.get("display_ap_password", DEFAULT_CONFIG["display_ap_password"]), DEFAULT_CONFIG["display_ap_password"])
            LAST_WIFI_SSID = str(config.get("last_wifi_ssid", DEFAULT_CONFIG["last_wifi_ssid"]))
            LAST_WIFI_PASSWORD = str(config.get("last_wifi_password", DEFAULT_CONFIG["last_wifi_password"]))
            known = config.get("known_wifis", DEFAULT_CONFIG["known_wifis"])
            KNOWN_WIFIS = known if isinstance(known, dict) else {}
            _load_config_extras(config)

            print("Configuration loaded from config.json / config_ovbuddy.json / config_claudebuddy.json")
        except json.JSONDecodeError as e:
            print(f"Error parsing configuration: {e}. Using defaults.")
        except Exception as e:
            print(f"Error loading configuration: {e}. Using defaults.")

def save_config():
    """Save current configuration, split across the three config files."""
    with CONFIG_LOCK:
        load_web_settings()
        if not _is_module_enabled("config_json"):
            print("Config.json module is disabled; refusing to write config files")
            return False

        config = {
            "stations": STATIONS,
            "lines": LINES,
            "refresh_interval": REFRESH_INTERVAL,
            "qr_code_display_duration": QR_CODE_DISPLAY_DURATION,
            "destination_prefixes_to_remove": DESTINATION_PREFIXES_TO_REMOVE,
            "destination_exceptions": DESTINATION_EXCEPTIONS,
            "inverted": INVERTED,
            "max_departures": MAX_DEPARTURES,
            "display_type": DISPLAY_TYPE,
            "display_orientation": DISPLAY_ORIENTATION,
            "flip_display": (DISPLAY_ORIENTATION == "top"),
            "refresh_mode": REFRESH_MODE,
            "use_partial_refresh": USE_PARTIAL_REFRESH,  # legacy, kept for backward compatibility
            "departure_layout": DEPARTURE_LAYOUT,
            "destination_scroll": DESTINATION_SCROLL,
            "force_scroll": FORCE_SCROLL,
            "scroll_speed_factor": SCROLL_SPEED_FACTOR,
            "lcd_refresh_rate": LCD_REFRESH_RATE,
            "eink_partial_interval": EINK_PARTIAL_INTERVAL,
            "update_repository_url": UPDATE_REPOSITORY_URL,
            "ap_fallback_enabled": AP_FALLBACK_ENABLED,
            "ap_ssid": AP_SSID,
            "ap_password": AP_PASSWORD,
            "display_ap_password": DISPLAY_AP_PASSWORD,
            "auto_update": AUTO_UPDATE,
            "last_wifi_ssid": LAST_WIFI_SSID,
            "last_wifi_password": LAST_WIFI_PASSWORD,
            "known_wifis": KNOWN_WIFIS,

            # NOTE: web authentication is stored on the boot partition (SD card root), not in config.json.
            "default_app": DEFAULT_APP,
            "claude_buddy_device_name": CLAUDE_BUDDY_DEVICE_NAME,
            "claude_buddy_species": CLAUDE_BUDDY_SPECIES,
            "claude_buddy_mock_ble": CLAUDE_BUDDY_MOCK_BLE,
            "claude_buddy_source": CLAUDE_BUDDY_SOURCE,
            "claude_buddy_pi_url": CLAUDE_BUDDY_PI_URL,
            "claude_buddy_passcode": CLAUDE_BUDDY_PASSCODE,
        }
        if isinstance(CONFIG_EXTRA.get("claude_buddy_input"), dict):
            config["claude_buddy_input"] = CONFIG_EXTRA["claude_buddy_input"]
        for key in CONFIG_EXTRA_KEYS:
            if key in CONFIG_EXTRA and key not in config:
                config[key] = CONFIG_EXTRA[key]

        # Route each key to its target file (general / ovbuddy / claudebuddy).
        buckets = _partition_config(config)
        paths = _config_paths()

        try:
            for name, data in buckets.items():
                with open(paths[name], 'w', encoding='utf-8') as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)

            # Update combined modification time
            global CONFIG_LAST_MODIFIED
            CONFIG_LAST_MODIFIED = _combined_config_mtime()

            print("Configuration saved to config.json / config_ovbuddy.json / config_claudebuddy.json")
            return True
        except Exception as e:
            print(f"Error saving configuration: {e}")
            return False

def get_config_dict():
    """Get current configuration as a dictionary (thread-safe)"""
    with CONFIG_LOCK:
        d = {
            "stations": STATIONS,
            "lines": LINES,
            "refresh_interval": REFRESH_INTERVAL,
            "qr_code_display_duration": QR_CODE_DISPLAY_DURATION,
            "destination_prefixes_to_remove": DESTINATION_PREFIXES_TO_REMOVE,
            "destination_exceptions": DESTINATION_EXCEPTIONS,
            "inverted": INVERTED,
            "max_departures": MAX_DEPARTURES,
            "display_type": DISPLAY_TYPE,
            "display_orientation": DISPLAY_ORIENTATION,
            "flip_display": (DISPLAY_ORIENTATION == "top"),
            "refresh_mode": REFRESH_MODE,
            "use_partial_refresh": USE_PARTIAL_REFRESH,  # legacy, kept for backward compatibility
            "departure_layout": DEPARTURE_LAYOUT,
            "destination_scroll": DESTINATION_SCROLL,
            "force_scroll": FORCE_SCROLL,
            "scroll_speed_factor": SCROLL_SPEED_FACTOR,
            "lcd_refresh_rate": LCD_REFRESH_RATE,
            "eink_partial_interval": EINK_PARTIAL_INTERVAL,
            "update_repository_url": UPDATE_REPOSITORY_URL,
            "auto_update": AUTO_UPDATE,
            "ap_fallback_enabled": AP_FALLBACK_ENABLED,
            "ap_ssid": AP_SSID,
            "ap_password": AP_PASSWORD,
            "display_ap_password": DISPLAY_AP_PASSWORD,
            "last_wifi_ssid": LAST_WIFI_SSID,
            "last_wifi_password": LAST_WIFI_PASSWORD,
            "known_wifis": KNOWN_WIFIS,
            "default_app": DEFAULT_APP,
            "claude_buddy_device_name": CLAUDE_BUDDY_DEVICE_NAME,
            "claude_buddy_species": CLAUDE_BUDDY_SPECIES,
            "claude_buddy_mock_ble": CLAUDE_BUDDY_MOCK_BLE,
            "claude_buddy_source": CLAUDE_BUDDY_SOURCE,
            "claude_buddy_pi_url": CLAUDE_BUDDY_PI_URL,
            "claude_buddy_passcode": CLAUDE_BUDDY_PASSCODE,
        }
        if isinstance(CONFIG_EXTRA.get("claude_buddy_input"), dict):
            d["claude_buddy_input"] = CONFIG_EXTRA["claude_buddy_input"]
        return d

def update_config(new_config):
    """Update configuration from a dictionary (thread-safe)"""
    global STATIONS, LINES, REFRESH_INTERVAL, QR_CODE_DISPLAY_DURATION
    global DESTINATION_PREFIXES_TO_REMOVE, DESTINATION_EXCEPTIONS
    global INVERTED, MAX_DEPARTURES, DISPLAY_TYPE, DISPLAY_ORIENTATION, FLIP_DISPLAY, REFRESH_MODE, USE_PARTIAL_REFRESH, DEPARTURE_LAYOUT, DESTINATION_SCROLL, FORCE_SCROLL, SCROLL_SPEED_FACTOR, LCD_REFRESH_RATE, EINK_PARTIAL_INTERVAL, UPDATE_REPOSITORY_URL, AUTO_UPDATE
    global AP_FALLBACK_ENABLED, AP_SSID, AP_PASSWORD, DISPLAY_AP_PASSWORD
    global LAST_WIFI_SSID, LAST_WIFI_PASSWORD, KNOWN_WIFIS
    global DEFAULT_APP, CLAUDE_BUDDY_DEVICE_NAME, CLAUDE_BUDDY_SPECIES, CLAUDE_BUDDY_MOCK_BLE, CLAUDE_BUDDY_SOURCE, CLAUDE_BUDDY_PI_URL, CLAUDE_BUDDY_PASSCODE, CONFIG_EXTRA

    with CONFIG_LOCK:
        load_web_settings()
        if not _is_module_enabled("config_json"):
            print("Config.json module is disabled; refusing to update config")
            return False

        if "default_app" in new_config:
            DEFAULT_APP = _normalize_default_app(new_config["default_app"])
            if DEFAULT_APP == "ClaudeBuddy" and DISPLAY_TYPE != "lcd":
                if "display_type" in new_config and str(new_config["display_type"]).strip().lower() == "lcd":
                    DISPLAY_TYPE = "lcd"
                else:
                    print("Warning: ClaudeBuddy requires display_type 'lcd'")
        if "claude_buddy_device_name" in new_config:
            CLAUDE_BUDDY_DEVICE_NAME = str(new_config["claude_buddy_device_name"])
        if "claude_buddy_species" in new_config:
            try:
                CLAUDE_BUDDY_SPECIES = max(0, int(new_config["claude_buddy_species"]))
            except (TypeError, ValueError):
                pass
        if "claude_buddy_mock_ble" in new_config:
            CLAUDE_BUDDY_MOCK_BLE = _parse_bool(
                new_config["claude_buddy_mock_ble"],
                CLAUDE_BUDDY_MOCK_BLE,
            )
        if "claude_buddy_source" in new_config:
            CLAUDE_BUDDY_SOURCE = str(new_config["claude_buddy_source"])
        if "claude_buddy_pi_url" in new_config:
            CLAUDE_BUDDY_PI_URL = str(new_config["claude_buddy_pi_url"])
        if "claude_buddy_passcode" in new_config:
            CLAUDE_BUDDY_PASSCODE = str(new_config["claude_buddy_passcode"])
        if "claude_buddy_input" in new_config and isinstance(new_config["claude_buddy_input"], dict):
            CONFIG_EXTRA["claude_buddy_input"] = new_config["claude_buddy_input"]

        if "stations" in new_config:
            STATIONS = new_config["stations"] if isinstance(new_config["stations"], list) else [new_config["stations"]]
        if "lines" in new_config:
            LINES = new_config["lines"] if isinstance(new_config["lines"], list) else [new_config["lines"]]
        if "refresh_interval" in new_config:
            REFRESH_INTERVAL = max(1, int(new_config["refresh_interval"]))
        if "qr_code_display_duration" in new_config:
            QR_CODE_DISPLAY_DURATION = max(0, int(new_config["qr_code_display_duration"]))
        if "destination_prefixes_to_remove" in new_config:
            DESTINATION_PREFIXES_TO_REMOVE = new_config["destination_prefixes_to_remove"] if isinstance(new_config["destination_prefixes_to_remove"], list) else []
        if "destination_exceptions" in new_config:
            DESTINATION_EXCEPTIONS = new_config["destination_exceptions"] if isinstance(new_config["destination_exceptions"], list) else []
        if "inverted" in new_config:
            INVERTED = _parse_bool(new_config["inverted"], INVERTED)
        if "max_departures" in new_config:
            MAX_DEPARTURES = max(1, min(20, int(new_config["max_departures"])))
        if "display_type" in new_config and isinstance(new_config["display_type"], str):
            dt = new_config["display_type"].strip().lower()
            if dt in ("eink", "lcd"):
                DISPLAY_TYPE = dt
        if "display_orientation" in new_config and isinstance(new_config["display_orientation"], str):
            o = new_config["display_orientation"].strip().lower()
            if o in ("bottom", "top", "left", "right"):
                DISPLAY_ORIENTATION = o
                FLIP_DISPLAY = (DISPLAY_ORIENTATION == "top")
        # Backward compat: flip_display updates orientation if provided
        if "flip_display" in new_config and "display_orientation" not in new_config:
            FLIP_DISPLAY = _parse_bool(new_config["flip_display"], FLIP_DISPLAY)
            DISPLAY_ORIENTATION = "top" if FLIP_DISPLAY else "bottom"
        # Refresh mode: "full", "partial", or "burst"
        if "refresh_mode" in new_config and isinstance(new_config["refresh_mode"], str):
            rm = new_config["refresh_mode"].strip().lower()
            if rm in ("full", "partial", "burst"):
                REFRESH_MODE = rm
                USE_PARTIAL_REFRESH = (REFRESH_MODE in ("partial", "burst"))
        # Backward compat: use_partial_refresh updates refresh_mode if provided
        elif "use_partial_refresh" in new_config:
            USE_PARTIAL_REFRESH = _parse_bool(new_config["use_partial_refresh"], USE_PARTIAL_REFRESH)
            REFRESH_MODE = "partial" if USE_PARTIAL_REFRESH else "full"
        if "departure_layout" in new_config and isinstance(new_config["departure_layout"], str):
            dl = new_config["departure_layout"].strip().lower()
            if dl in ("1row", "2row"):
                DEPARTURE_LAYOUT = dl
        if "destination_scroll" in new_config:
            DESTINATION_SCROLL = _parse_bool(new_config["destination_scroll"], DESTINATION_SCROLL)
        if "force_scroll" in new_config:
            FORCE_SCROLL = _parse_bool(new_config["force_scroll"], FORCE_SCROLL)
        if "scroll_speed_factor" in new_config:
            raw_scroll_speed = new_config["scroll_speed_factor"]
            SCROLL_SPEED_FACTOR = max(0.1, min(5.0, float(raw_scroll_speed))) if isinstance(raw_scroll_speed, (int, float)) else SCROLL_SPEED_FACTOR
        if "lcd_refresh_rate" in new_config:
            raw_lcd_refresh = new_config["lcd_refresh_rate"]
            LCD_REFRESH_RATE = max(1, min(60, int(raw_lcd_refresh))) if isinstance(raw_lcd_refresh, (int, float)) else LCD_REFRESH_RATE
        if "eink_partial_interval" in new_config:
            raw_eink_interval = new_config["eink_partial_interval"]
            EINK_PARTIAL_INTERVAL = max(0.5, min(20.0, float(raw_eink_interval))) if isinstance(raw_eink_interval, (int, float)) else EINK_PARTIAL_INTERVAL
        if "update_repository_url" in new_config:
            UPDATE_REPOSITORY_URL = str(new_config["update_repository_url"])
        if "auto_update" in new_config:
            AUTO_UPDATE = _parse_bool(new_config["auto_update"], AUTO_UPDATE)
        if "ap_fallback_enabled" in new_config:
            AP_FALLBACK_ENABLED = _parse_bool(new_config["ap_fallback_enabled"], AP_FALLBACK_ENABLED)
        if "ap_ssid" in new_config:
            AP_SSID = str(new_config["ap_ssid"])
        if "ap_password" in new_config:
            AP_PASSWORD = str(new_config["ap_password"])
        if "display_ap_password" in new_config:
            DISPLAY_AP_PASSWORD = _parse_bool(new_config["display_ap_password"], DISPLAY_AP_PASSWORD)
        if "last_wifi_ssid" in new_config:
            LAST_WIFI_SSID = str(new_config["last_wifi_ssid"])
        if "last_wifi_password" in new_config:
            LAST_WIFI_PASSWORD = str(new_config["last_wifi_password"])
        if "known_wifis" in new_config and isinstance(new_config["known_wifis"], dict):
            KNOWN_WIFIS = new_config["known_wifis"]
    
    return save_config()

def _create_config_reload_trigger():
    """Create a trigger file to signal the main service to reload config"""
    try:
        # Use the script directory (same as config file)
        script_dir = _DIST_DIR
        trigger_file = os.path.join(script_dir, ".config_reload_trigger")
        # Create an empty file to signal reload
        with open(trigger_file, 'w') as f:
            f.write("")
        return True
    except Exception as e:
        print(f"Warning: Could not create config reload trigger file: {e}")
        return False

def _create_refresh_trigger():
    """Create a trigger file to signal the main service to immediately refresh the display"""
    try:
        # Use the script directory (same as config file)
        script_dir = _DIST_DIR
        trigger_file = os.path.join(script_dir, ".refresh_trigger")
        # Create an empty file to signal refresh
        with open(trigger_file, 'w') as f:
            f.write("")
        return True
    except Exception as e:
        print(f"Warning: Could not create refresh trigger file: {e}")
        return False

# --------------------------
# WEB AUTH (BASIC AUTH)
# --------------------------
WEB_AUTH_FILENAME = "ovbuddy-web-auth.txt"

# Cache structure: {"path": str, "mtime": float, "user": str, "password": str}
_WEB_AUTH_CACHE = {"path": "", "mtime": 0.0, "user": "", "password": ""}


def _boot_root_dir():
    """Return the boot partition mountpoint (SD card root) on Raspberry Pi OS.

    Common mounts:
    - /boot/firmware (newer OS images)
    - /boot (older OS images)
    """
    for candidate in ("/boot/firmware", "/boot"):
        try:
            if os.path.isdir(candidate):
                return candidate
        except Exception:
            continue
    return None


def _web_auth_file_path() -> str:
    boot = _boot_root_dir()
    if not boot:
        # Developer machines won’t have /boot mounted; keep the error explicit.
        raise FileNotFoundError("Boot partition not found (expected /boot/firmware or /boot)")
    return os.path.join(boot, WEB_AUTH_FILENAME)


def _parse_web_auth_text(text: str):
    """Parse the auth file.

    Supported formats:
    - KEY=VALUE lines: USER/USERNAME and PASS/PASSWORD
    - single line "username:password"
    """
    if not text:
        return "", ""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        return "", ""

    # username:password
    if len(lines) == 1 and ":" in lines[0] and "=" not in lines[0]:
        u, p = lines[0].split(":", 1)
        return u.strip(), p.strip()

    kv = {}
    for ln in lines:
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        kv[k.strip().lower()] = v.strip()

    user = kv.get("user") or kv.get("username") or ""
    pw = kv.get("pass") or kv.get("password") or ""
    return user, pw


def _read_web_auth_file_cached():
    path = _web_auth_file_path()
    try:
        mtime = os.path.getmtime(path)
    except Exception:
        return path, "", "", False

    if _WEB_AUTH_CACHE["path"] == path and _WEB_AUTH_CACHE["mtime"] == mtime:
        return path, _WEB_AUTH_CACHE["user"], _WEB_AUTH_CACHE["password"], True

    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
        user, pw = _parse_web_auth_text(text)
        _WEB_AUTH_CACHE.update({"path": path, "mtime": mtime, "user": user, "password": pw})
        return path, user, pw, True
    except Exception:
        return path, "", "", False


def _write_web_auth_file(username: str, password: str):
    """Write credentials to the boot-partition auth file.

    Attempts direct write; if permission denied, retries via `sudo -n` (requires passwordless sudo).
    """
    path = _web_auth_file_path()
    username = str(username or "").strip()
    password = str(password or "")
    if not username or not password:
        raise ValueError("username and password are required")

    content = f"USERNAME={username}\nPASSWORD={password}\n"
    tmp_path = os.path.join("/tmp", f"{WEB_AUTH_FILENAME}.{uuid.uuid4().hex}.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)

    try:
        # Try direct write first
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
    except PermissionError:
        # Retry with sudo
        cp = subprocess.run(["sudo", "-n", "cp", tmp_path, path], capture_output=True, text=True)
        if cp.returncode != 0:
            raise PermissionError(f"Failed to write {path} (sudo cp): {cp.stderr.strip() or cp.stdout.strip()}")
    finally:
        try:
            os.remove(tmp_path)
        except Exception:
            pass

    # Refresh cache
    try:
        mtime = os.path.getmtime(path)
        _WEB_AUTH_CACHE.update({"path": path, "mtime": mtime, "user": username, "password": password})
    except Exception:
        _WEB_AUTH_CACHE.update({"path": path, "mtime": 0.0, "user": username, "password": password})


def _web_auth_configured() -> bool:
    _, user, pw, ok = _read_web_auth_file_cached()
    return bool(ok and user and pw)


def _ensure_web_auth_initialized():
    """Ensure the SD-card-root auth file exists; create if missing/empty."""
    try:
        path, user, pw, ok = _read_web_auth_file_cached()
        if ok and user and pw:
            return

        if not FLASK_AVAILABLE:
            return

        username = "admin"
        default_pw = "password"
        _write_web_auth_file(username, default_pw)
        print(f"WARNING: Web auth file missing/invalid; created default credentials at {path}")
        print(f"Default web UI credentials: username={username} password={default_pw}")
        write_ui_event("Web UI", f"Login: {username} / {default_pw}", duration_seconds=12)
    except Exception as e:
        print(f"ERROR: failed to initialize web auth: {e}")


def _check_basic_auth(username: str, password: str) -> bool:
    """Validate credentials against the SD-card-root auth file (plaintext)."""
    if not username:
        return False
    try:
        _, user, pw, ok = _read_web_auth_file_cached()
        if not ok or not user or not pw:
            return False
        return hmac.compare_digest(str(username), str(user)) and hmac.compare_digest(str(password or ""), str(pw))
    except Exception:
        return False

# --------------------------
# VERSION CHECKING AND UPDATE FUNCTIONS
# --------------------------
def compare_versions(current, latest):
    """Compare two semantic version strings (e.g., '0.0.1', '0.1.0')
    Returns: 1 if latest > current, 0 if equal, -1 if current > latest
    """
    try:
        # Remove 'v' prefix if present
        current = current.lstrip('v')
        latest = latest.lstrip('v')
        
        # Split into parts and convert to integers
        current_parts = [int(x) for x in current.split('.')]
        latest_parts = [int(x) for x in latest.split('.')]
        
        # Pad shorter version with zeros
        while len(current_parts) < len(latest_parts):
            current_parts.append(0)
        while len(latest_parts) < len(current_parts):
            latest_parts.append(0)
        
        # Compare each part
        for c, l in zip(current_parts, latest_parts):
            if l > c:
                return 1
            elif l < c:
                return -1
        
        return 0
    except Exception as e:
        print(f"Error comparing versions '{current}' vs '{latest}': {e}")
        import traceback
        traceback.print_exc()
        # Return 0 (equal) on error, which means no update available
        # This is safer than returning 1 (update available) on error
        return 0

def get_latest_version_from_github(repo_url):
    """Fetch the latest version tag from GitHub repository
    Returns: version string (e.g., '0.0.1') or None if error
    """
    try:
        owner, repo = _parse_github_owner_repo(repo_url)
        if not owner or not repo:
            print(f"Invalid GitHub repository URL: {repo_url}")
            return None

        headers = {
            "Accept": "application/vnd.github+json",
            # A UA helps with some proxies and keeps GitHub happy.
            "User-Agent": f"OVBuddy/{VERSION}",
        }

        def _capture_meta(resp, source: str):
            try:
                _UPDATE_CHECK_CACHE["github_status"] = resp.status_code
                _UPDATE_CHECK_CACHE["github_rate_remaining"] = resp.headers.get("X-RateLimit-Remaining")
                _UPDATE_CHECK_CACHE["github_rate_reset"] = resp.headers.get("X-RateLimit-Reset")
                _UPDATE_CHECK_CACHE["github_source"] = source
            except Exception:
                pass

        # Prefer the latest *release* tag if present (matches /releases).
        rel_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        print(f"Checking for updates at: {rel_url}")
        rel = requests.get(rel_url, timeout=10, headers=headers)
        _capture_meta(rel, "releases_latest")
        if rel.status_code == 200:
            payload = rel.json() or {}
            tag = payload.get("tag_name") or payload.get("name")
            if tag:
                _UPDATE_CHECK_CACHE["github_message"] = None
                print(f"Latest version on GitHub (release): {tag}")
                return str(tag)
        else:
            try:
                _UPDATE_CHECK_CACHE["github_message"] = (rel.json() or {}).get("message")
            except Exception:
                _UPDATE_CHECK_CACHE["github_message"] = None

        # Fallback: fetch tags and sort numerically.
        api_url = f"https://api.github.com/repos/{owner}/{repo}/tags"
        print(f"Falling back to tags at: {api_url}")
        response = requests.get(api_url, timeout=10, headers=headers)
        _capture_meta(response, "tags")
        if response.status_code != 200:
            msg = None
            try:
                payload = response.json()
                msg = payload.get("message")
            except Exception:
                msg = None
            _UPDATE_CHECK_CACHE["github_message"] = msg
            print(f"GitHub API returned status {response.status_code}" + (f": {msg}" if msg else ""))
            return None
        
        tags = response.json()
        if not tags or len(tags) == 0:
            _UPDATE_CHECK_CACHE["github_message"] = "No tags found in repository"
            print("No tags found in repository")
            return None
        
        def get_version_key(tag_name):
            """Extract version for sorting"""
            try:
                # Remove 'v' prefix if present
                version_str = str(tag_name).lstrip('v')
                # Split and convert to tuple of integers for proper sorting
                parts = [int(x) for x in version_str.split('.')]
                # Pad with zeros to handle different lengths (e.g., 0.0.4 vs 0.0.5)
                while len(parts) < 3:
                    parts.append(0)
                return tuple(parts)
            except Exception:
                # If parsing fails, return a tuple that sorts last
                return (0, 0, 0)
        
        # Sort tags by version (newest first)
        sorted_tags = sorted(tags, key=lambda t: get_version_key(t.get('name', '')), reverse=True)
        latest_tag = sorted_tags[0].get('name')
        print(f"Latest version on GitHub: {latest_tag}")
        _UPDATE_CHECK_CACHE["github_message"] = None
        return latest_tag
    
    except requests.exceptions.Timeout:
        print("GitHub API request timed out")
        return None
    except requests.exceptions.RequestException as e:
        print(f"Error fetching version from GitHub: {e}")
        return None
    except Exception as e:
        print(f"Unexpected error checking for updates: {e}")
        return None

def check_for_updates():
    """Check if a newer version is available on GitHub
    Returns: (update_available, latest_version) tuple
    """
    return check_for_updates_cached(force=False)

# Cache GitHub version checks to avoid rate-limiting.
_UPDATE_CHECK_CACHE = {
    "checked_at": 0.0,
    "latest_version": None,
    "update_available": False,
    "error": None,
    "repo_url": None,
    "github_status": None,
    "github_message": None,
    "github_rate_remaining": None,
    "github_rate_reset": None,
    "github_source": None,  # "releases_latest" | "tags"
}
_UPDATE_CHECK_TTL_SECONDS = 10 * 60  # 10 minutes

def _parse_github_owner_repo(repo_url: str):
    """Parse GitHub repo URL into (owner, repo) or (None, None) if invalid."""
    if not repo_url:
        return (None, None)
    u = str(repo_url).rstrip('/')
    if u.endswith('.git'):
        u = u[:-4]
    parts = u.replace('https://', '').replace('http://', '').split('/')
    if len(parts) < 3 or parts[0] != 'github.com':
        return (None, None)
    return (parts[1], parts[2])

def check_for_updates_cached(force: bool = False):
    """Cached update check.

    The web UI polls /api/version frequently; without caching, we'd hit GitHub's
    unauthenticated rate limits quickly and stop detecting updates.
    """
    try:
        now = time.time()
        if not force and (now - float(_UPDATE_CHECK_CACHE.get("checked_at", 0.0))) < _UPDATE_CHECK_TTL_SECONDS:
            return (_UPDATE_CHECK_CACHE.get("update_available", False), _UPDATE_CHECK_CACHE.get("latest_version"))

        print(f"Current version: {VERSION}")
        print(f"Checking repository: {UPDATE_REPOSITORY_URL}")
        _UPDATE_CHECK_CACHE["repo_url"] = UPDATE_REPOSITORY_URL
        
        latest_version = get_latest_version_from_github(UPDATE_REPOSITORY_URL)
        if latest_version is None:
            print("Could not determine latest version")
            _UPDATE_CHECK_CACHE.update({
                "checked_at": now,
                "latest_version": None,
                "update_available": False,
                "error": "Could not determine latest version (GitHub API error / rate limit / offline)",
            })
            return (False, None)
        
        print(f"Comparing versions: '{VERSION}' vs '{latest_version}'")
        comparison = compare_versions(VERSION, latest_version)
        print(f"Comparison result: {comparison} (1=update available, 0=same, -1=current is newer)")
        
        if comparison > 0:
            print(f"Update available: {VERSION} -> {latest_version}")
            _UPDATE_CHECK_CACHE.update({
                "checked_at": now,
                "latest_version": latest_version,
                "update_available": True,
                "error": None,
            })
            return (True, latest_version)
        elif comparison == 0:
            print(f"Already running the latest version ({VERSION})")
            _UPDATE_CHECK_CACHE.update({
                "checked_at": now,
                "latest_version": latest_version,
                "update_available": False,
                "error": None,
            })
            return (False, latest_version)
        else:
            print(f"Running a newer version than GitHub ({VERSION} > {latest_version})")
            _UPDATE_CHECK_CACHE.update({
                "checked_at": now,
                "latest_version": latest_version,
                "update_available": False,
                "error": None,
            })
            return (False, latest_version)
    
    except Exception as e:
        print(f"Error checking for updates: {e}")
        import traceback
        traceback.print_exc()
        _UPDATE_CHECK_CACHE.update({
            "checked_at": time.time(),
            "latest_version": None,
            "update_available": False,
            "error": f"Error checking for updates: {e}",
        })
        return (False, None)

def get_file_version(file_path):
    """Extract version from a Python file by reading it
    Returns: version string or None if not found
    """
    try:
        with open(file_path, 'r', encoding='utf-8') as f:
            for line in f:
                # Look for VERSION = "x.x.x" pattern
                if 'VERSION' in line and '=' in line:
                    # Extract version string
                    match = re.search(r'["\']([0-9]+\.[0-9]+\.[0-9]+)["\']', line)
                    if match:
                        return match.group(1)
    except Exception:
        pass
    return None

def get_update_status():
    """Get current update status from status file
    Returns: dict with update status info
    """
    current_dir = _DIST_DIR
    status_file = os.path.join(current_dir, ".update_status.json")
    
    if not os.path.exists(status_file):
        return {
            "update_in_progress": False,
            "last_update_attempt": None,
            "last_update_version": None,
            "last_update_success": None
        }
    
    try:
        with open(status_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return {
            "update_in_progress": False,
            "last_update_attempt": None,
            "last_update_version": None,
            "last_update_success": None
        }

def set_update_status(in_progress=False, version=None, success=None):
    """Update the update status file"""
    current_dir = _DIST_DIR
    status_file = os.path.join(current_dir, ".update_status.json")
    
    status = {
        "update_in_progress": in_progress,
        "last_update_attempt": datetime.now().isoformat() if in_progress or version else None,
        "last_update_version": version,
        "last_update_success": success
    }
    
    try:
        with open(status_file, 'w', encoding='utf-8') as f:
            json.dump(status, f, indent=2)
    except Exception as e:
        print(f"Warning: Could not write update status: {e}")

def perform_update(repo_url, target_version=None, display=None, test_mode=False):
    """Perform system update by cloning repository and updating files
    
    Args:
        repo_url: GitHub repository URL
        target_version: Specific version to update to (tag name), or None for latest
        display: display backend to show update progress (optional)
        test_mode: kept for backward compatibility (output backend decides rendering)
    
    Returns: True if update successful, False otherwise
    """
    import tempfile
    import shutil
    
    # Mark update as in progress
    set_update_status(in_progress=True, version=target_version, success=None)
    
    # Show initial update screen
    render_update_screen(display, "Starting update...", target_version, test_mode)
    
    try:
        print("\n" + "="*50)
        print("PERFORMING SYSTEM UPDATE")
        print("="*50)
        
        # Get current directory
        current_dir = _DIST_DIR
        config_file_names = (CONFIG_FILE, CONFIG_FILE_OVBUDDY, CONFIG_FILE_CLAUDEBUDDY)
        
        # Check if git is available
        render_update_screen(display, "Checking git...", target_version, test_mode)
        try:
            subprocess.run(['git', '--version'], capture_output=True, check=True, timeout=5)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            print("ERROR: git is not installed or not available")
            print("Please install git: sudo apt-get install git")
            render_update_screen(display, "Error: git not found", target_version, test_mode)
            return False
        
        # Backup current config files (preserved across the update)
        config_backups = {}
        for name in config_file_names:
            path = os.path.join(current_dir, name)
            if os.path.exists(path):
                render_update_screen(display, "Backing up config...", target_version, test_mode)
                print(f"Backing up {name}...")
                with open(path, 'r', encoding='utf-8') as f:
                    config_backups[name] = f.read()
        if config_backups:
            print("✓ Configuration backed up")
        
        # Create temporary directory for cloning
        with tempfile.TemporaryDirectory() as temp_dir:
            render_update_screen(display, "Cloning repository...", target_version, test_mode)
            print(f"Cloning repository to temporary directory...")
            clone_path = os.path.join(temp_dir, "ovbuddy_update")
            
            # Clone repository
            clone_cmd = ['git', 'clone', '--depth', '1']
            if target_version:
                clone_cmd.extend(['--branch', target_version])
            clone_cmd.extend([repo_url, clone_path])
            
            print(f"Running: {' '.join(clone_cmd)}")
            result = subprocess.run(clone_cmd, capture_output=True, text=True, timeout=60)
            
            if result.returncode != 0:
                print(f"ERROR: Failed to clone repository")
                print(f"stdout: {result.stdout}")
                print(f"stderr: {result.stderr}")
                render_update_screen(display, "Error: Clone failed", target_version, test_mode)
                return False
            
            print("✓ Repository cloned successfully")
            
            # Check if dist directory exists in cloned repo
            dist_path = os.path.join(clone_path, "dist")
            if not os.path.exists(dist_path):
                print(f"ERROR: dist/ directory not found in repository")
                render_update_screen(display, "Error: No dist/ found", target_version, test_mode)
                return False
            
            render_update_screen(display, "Updating files...", target_version, test_mode)
            print("Updating files from repository...")
            
            # Copy files from dist/ to current directory
            files_updated = 0
            for item in os.listdir(dist_path):
                src = os.path.join(dist_path, item)
                dst = os.path.join(current_dir, item)
                
                # Skip config files - we'll restore them from backup
                if item in config_file_names:
                    continue
                
                try:
                    if os.path.isfile(src):
                        shutil.copy2(src, dst)
                        files_updated += 1
                        print(f"  ✓ Updated: {item}")
                    elif os.path.isdir(src):
                        # Remove existing directory if it exists
                        if os.path.exists(dst):
                            shutil.rmtree(dst)
                        shutil.copytree(src, dst)
                        files_updated += 1
                        print(f"  ✓ Updated: {item}/ (directory)")
                except Exception as e:
                    print(f"  ✗ Failed to update {item}: {e}")
            
            print(f"✓ Updated {files_updated} files/directories")
        
        # Restore config files from backup
        if config_backups:
            render_update_screen(display, "Restoring config...", target_version, test_mode)
            for name, content in config_backups.items():
                print(f"Restoring {name}...")
                with open(os.path.join(current_dir, name), 'w', encoding='utf-8') as f:
                    f.write(content)
            print("✓ Configuration restored")
        
        # Standardized reboot screen (same as manual reboot)
        render_rebooting_screen(display, test_mode=test_mode)
        print("\n" + "="*50)
        print("UPDATE COMPLETED SUCCESSFULLY")
        print("="*50)
        print("\nRebooting to apply changes...")
        
        # Mark update as successful
        set_update_status(in_progress=False, version=target_version, success=True)
        
        # Signal that restart is needed
        # We'll handle the actual restart in the main function
        return True
    
    except subprocess.TimeoutExpired:
        print("ERROR: Git operation timed out")
        set_update_status(in_progress=False, version=target_version, success=False)
        return False
    except Exception as e:
        print(f"ERROR: Update failed: {e}")
        set_update_status(in_progress=False, version=target_version, success=False)
        import traceback
        traceback.print_exc()
        return False

# --------------------------
# FUNCTIONS
# --------------------------
def normalize_line_number(line_str):
    """Normalize line number for comparison (e.g., 'S4' -> '4', '4' -> '4')"""
    if not line_str:
        return ""
    # Remove common prefixes and whitespace
    normalized = str(line_str).strip().upper()
    # Remove common transport prefixes.
    # Note: order matters (longer prefixes must come before shorter ones, e.g. BUS before B).
    prefixes = ['BUS', 'TRAM', 'RE', 'IC', 'IR', 'EC', 'RJ', 'S', 'T', 'B']
    for prefix in prefixes:
        if normalized.startswith(prefix):
            normalized = normalized[len(prefix):].strip()
    return normalized

def matches_line(line_number, target_lines):
    """Check if a line number matches any of the target lines"""
    normalized = normalize_line_number(line_number)
    for target in target_lines:
        if normalize_line_number(target) == normalized:
            return True
    return False

def generate_mock_departures():
    """Generate mock departure data for testing"""
    now = datetime.now()
    
    # Create mock departures matching the requirements:
    # - S4 (train)
    # - 13 or 5 (tram)
    # - One with 2min delay
    # - One with 11min delay
    # Generate enough entries to test MAX_DEPARTURES (generate 10 to allow testing different values)
    mock_departures = [
        {
            "number": "4",
            "category": "S",
            "to": "Zürich, Bahnhofstrasse",
            "stop": {
                "departure": (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        },
        {
            "number": "13",
            "category": "T",
            "to": "Zürich, Seebacherplatz",
            "stop": {
                "departure": (now + timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 2  # 2 minutes delay
            }
        },
        {
            "number": "5",
            "category": "T",
            "to": "Zürich, Laubegg",
            "stop": {
                "departure": (now + timedelta(minutes=12)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 11  # 11 minutes delay
            }
        },
        {
            "number": "4",
            "category": "S",
            "to": "Zürich, Hauptbahnhof",
            "stop": {
                "departure": (now + timedelta(minutes=15)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        },
        {
            "number": "13",
            "category": "T",
            "to": "Zürich, Seebacherplatz",
            "stop": {
                "departure": (now + timedelta(minutes=18)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        },
        {
            "number": "5",
            "category": "T",
            "to": "Zürich, Laubegg",
            "stop": {
                "departure": (now + timedelta(minutes=22)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        },
        {
            "number": "4",
            "category": "S",
            "to": "Zürich, Bahnhofstrasse",
            "stop": {
                "departure": (now + timedelta(minutes=25)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        },
        {
            "number": "13",
            "category": "T",
            "to": "Zürich, Seebacherplatz",
            "stop": {
                "departure": (now + timedelta(minutes=28)).strftime("%Y-%m-%dT%H:%M:%S+01:00"),
                "delay": 0  # No delay
            }
        }
    ]
    
    return mock_departures

def fetch_departures(stations, limit=20):
    """Fetch upcoming departures from Swiss transport API for one or more stations"""
    all_departures = []
    
    # Ensure stations is a list
    if isinstance(stations, str):
        stations = [stations]
    
    for station in stations:
        url = "https://transport.opendata.ch/v1/stationboard"
        params = {"station": station, "limit": limit}
        try:
            data = requests.get(url, params=params, timeout=10).json()
            station_departures = data.get("stationboard", [])
            
            # Add station name to each departure for reference
            for dep in station_departures:
                dep["_station"] = station
            
            all_departures.extend(station_departures)
            
            # Debug: print what we got
            print(f"Station '{station}': {len(station_departures)} departures")
            if station_departures:
                print(f"  Available lines: {[d['number'] for d in station_departures[:10]]}")
                # Debug: show category info and delay info for first few departures
                for d in station_departures[:3]:
                    delay = d.get('stop', {}).get('delay', 0)
                    print(f"    Line {d.get('number')}: category={d.get('category')}, delay={delay}min")
        except Exception as e:
            error_msg = str(e)[:50]  # Truncate long error messages
            print(f"Error fetching departures from {station}: {e}")
            # Continue with other stations even if one fails
    
    if not all_departures:
        return [], "No departures found"
    
    print(f"Total departures fetched: {len(all_departures)}")
    print(f"Looking for lines: {LINES}")
    
    # Filter by lines
    filtered = [entry for entry in all_departures if matches_line(entry["number"], LINES)]
    
    # Sort by departure time
    filtered.sort(key=lambda x: x["stop"]["departure"])
    
    # If no filtered results but we have departures, return all (so user can see what's available)
    if not filtered and all_departures:
        print("No matches for selected lines, showing all departures")
        all_departures.sort(key=lambda x: x["stop"]["departure"])
        return all_departures, None
    
    return filtered, None

def format_line_number(entry):
    """Format line number to always be 3 characters, detecting tram vs train vs bus"""
    line_num = str(entry.get("number", "")).strip()
    category = str(entry.get("category", "")).upper()
    
    # Normalize line number to uppercase for processing
    line_upper = line_num.upper()
    
    # Detect transport type
    is_tram = category == "T" or "TRAM" in category
    is_bus = category == "B" or "BUS" in category
    is_train = category == "S" or "S-BAHN" in category or "TRAIN" in category
    
    # Extract the numeric part
    numeric_part = ""
    
    # Check if it already has a prefix
    if line_upper.startswith("S"):
        numeric_part = line_upper[1:].strip()  # Use uppercase version
        is_train = True  # Explicitly set as train
        is_tram = False
        is_bus = False
    elif line_upper.startswith("T"):
        # Remove T prefix to get just the number
        numeric_part = line_upper[1:].strip()  # Use uppercase version
        is_tram = True  # If it has T prefix, it's definitely a tram
        is_bus = False
        is_train = False
    else:
        # No prefix, use the whole thing as numeric part
        numeric_part = line_upper.strip()
        # Category determines the type
    
    # Keep up to 3 characters of the numeric part so we support 3-digit bus lines (e.g., 768).
    # For short lines, pad with spaces so alignment stays consistent.
    numeric_part = (numeric_part or "").strip()
    if not numeric_part:
        numeric_part = ""
    if len(numeric_part) > 3:
        numeric_part = numeric_part[:3]
    numeric_part = numeric_part.ljust(3)

    # Format based on type:
    # - Trains (S-Bahn): "S" + up to 2 digits (S6, S18)
    # - Trams and buses: up to 3 digits (5, 13, 768)
    if is_train:
        # Keep room for the 'S' prefix: 1 + 2 digits = 3 chars total.
        result = ("S" + numeric_part[:2]).ljust(3)
    else:
        result = numeric_part[:3].ljust(3)
    
    return result

def _delay_seconds_from_entry(entry) -> int:
    """Best-effort: extract a delay in *seconds* from a stationboard entry.

    The upstream API's `stop.delay` field is not consistently documented in-code here,
    but for OVBuddy we treat it as **minutes**.

    We also fall back to computing delay from prognosis times when present.
    """
    stop = entry.get("stop") or {}

    # 1) Prefer explicit delay field if present.
    raw = stop.get("delay", 0)
    try:
        # Convert strings like "2" or "120" to int; treat None/invalid as 0.
        raw_int = int(raw) if raw is not None else 0
    except Exception:
        raw_int = 0

    delay_seconds = 0
    if raw_int > 0:
        # Treat as minutes (per product decision)
        delay_seconds = raw_int * 60

    # 2) If delay wasn't provided, derive from prognosis departure time if available.
    if delay_seconds <= 0:
        try:
            sched = stop.get("departure")
            prog = (stop.get("prognosis") or {}).get("departure")
            if sched and prog:
                sched_dt = datetime.fromisoformat(str(sched))
                prog_dt = datetime.fromisoformat(str(prog))
                derived = int((prog_dt - sched_dt).total_seconds())
                if derived > 0:
                    delay_seconds = derived
        except Exception:
            pass

    return int(max(0, delay_seconds))

def _format_delay_suffix(entry, for_terminal: bool = False) -> str:
    """Format the delay suffix shown next to the departure time (empty string if none)."""
    delay_seconds = _delay_seconds_from_entry(entry)
    if delay_seconds < 60:
        return ""
    delay_minutes = delay_seconds // 60
    if for_terminal:
        # IMPORTANT: keep this plain (no ANSI), otherwise textwrap-based rendering
        # may wrap the suffix onto a new line because escape codes inflate string length.
        return f" >{delay_minutes}min"
    return f">{delay_minutes}min"

# Cache for line colors mapping
_LINE_COLORS_CACHE = None
_LINE_COLORS_CACHE_MTIME = None

def _load_line_colors():
    """Load line colors from line_colors.json file (cached).
    
    Returns dict mapping line numbers (as strings) to hex color strings, or None if file not found.
    """
    global _LINE_COLORS_CACHE, _LINE_COLORS_CACHE_MTIME
    
    script_dir = _OV_BUDDY_DIR
    colors_file = os.path.join(script_dir, "line_colors.json")
    
    # Check if file exists
    if not os.path.exists(colors_file):
        return None
    
    try:
        # Check if cache is still valid (file hasn't been modified)
        current_mtime = os.path.getmtime(colors_file)
        if _LINE_COLORS_CACHE is not None and _LINE_COLORS_CACHE_MTIME == current_mtime:
            return _LINE_COLORS_CACHE
        
        # Load the file
        with open(colors_file, 'r') as f:
            _LINE_COLORS_CACHE = json.load(f)
            _LINE_COLORS_CACHE_MTIME = current_mtime
            return _LINE_COLORS_CACHE
    except Exception as e:
        print(f"Warning: Could not load line_colors.json: {e}")
        return None

def _extract_line_number_for_color(entry):
    """Extract the numeric line number from an entry for color lookup.
    
    Returns the line number as a string (e.g., "14" for "T14" or "14"),
    or None if not extractable.
    """
    line_num = str(entry.get("number", "")).strip()
    if not line_num:
        return None
    
    line_upper = line_num.upper()
    category = str(entry.get("category", "")).upper()
    
    # Extract numeric part (similar to format_line_number logic)
    if line_upper.startswith("T"):
        # Remove T prefix for trams
        numeric_part = line_upper[1:].strip()
    elif line_upper.startswith("S"):
        # S-Bahn lines - we might want colors for these too
        numeric_part = line_upper[1:].strip()
    elif line_upper.startswith("B"):
        # Bus lines
        numeric_part = line_upper[1:].strip()
    else:
        # No prefix, use the whole thing
        numeric_part = line_upper.strip()
    
    # Only return if it looks like a number (for tram/bus lines)
    if numeric_part and numeric_part.isdigit():
        return numeric_part
    
    # Also check if category indicates it's a tram and we can use the number directly
    if (category == "T" or "TRAM" in category) and line_upper.isdigit():
        return line_upper
    
    return None

def _extract_line_color(entry):
    """Extract line color from API entry.
    
    Checks multiple possible fields from API first, then falls back to line_colors.json.
    
    Returns RGB tuple (r, g, b) or None if not found.
    
    For eink displays, always returns None since they are monochrome.
    """
    # Skip color extraction entirely for eink displays (monochrome only)
    if DISPLAY_TYPE == "eink":
        return None
    
    # Try direct color fields from API
    color = entry.get('color') or entry.get('fgColor')
    if color:
        rgb = _hex_to_rgb(color)
        if rgb:
            return rgb
    
    # Try operator color fields from API
    operator = entry.get('operator', {})
    if isinstance(operator, dict):
        color = operator.get('color') or operator.get('fgColor')
        if color:
            rgb = _hex_to_rgb(color)
            if rgb:
                return rgb
    
    # Fallback to manual mapping from line_colors.json (for LCD displays)
    # Only use this fallback for LCD displays since eInk is monochrome
    if DISPLAY_TYPE == "lcd":
        line_colors = _load_line_colors()
        if line_colors:
            line_number = _extract_line_number_for_color(entry)
            if line_number and line_number in line_colors:
                color_hex = line_colors[line_number]
                rgb = _hex_to_rgb(color_hex)
                if rgb:
                    return rgb
    
    return None

def _hex_to_rgb(hex_color):
    """Convert hex color string to RGB tuple.
    
    Supports formats: '#RRGGBB', 'RRGGBB', '#RGB', 'RGB'
    Returns (r, g, b) tuple or None if invalid.
    """
    if not hex_color:
        return None
    
    # Remove '#' if present
    hex_color = str(hex_color).strip().lstrip('#')
    
    # Handle short format (#RGB -> #RRGGBB)
    if len(hex_color) == 3:
        hex_color = ''.join([c * 2 for c in hex_color])
    
    # Validate length
    if len(hex_color) != 6:
        return None
    
    try:
        # Convert to RGB tuple
        r = int(hex_color[0:2], 16)
        g = int(hex_color[2:4], 16)
        b = int(hex_color[4:6], 16)
        return (r, g, b)
    except (ValueError, IndexError):
        return None

def safe_ascii(text):
    """Convert text to ASCII-safe string, replacing Unicode characters"""
    if not text:
        return ""
    # Replace common Unicode characters with ASCII equivalents
    replacements = {
        '→': '->',
        'ü': 'ue',
        'ö': 'oe',
        'ä': 'ae',
        'Ü': 'U',
        'Ö': 'Oe',
        'Ä': 'Ae',
        'é': 'e',
        'è': 'e',
        'ê': 'e',
        'à': 'a',
        'â': 'a',
        'ç': 'c',
    }
    result = text
    for unicode_char, ascii_char in replacements.items():
        result = result.replace(unicode_char, ascii_char)
    # Remove any remaining non-ASCII characters
    return result.encode('ascii', 'ignore').decode('ascii')

def clean_destination_name(dest):
    """Remove configured prefixes from destination name, except for exceptions"""
    if not dest:
        return dest
    
    result = dest.strip()
    result_lower = result.lower()
    
    # Build a regex pattern from all prefixes
    # Normalize prefixes and create a pattern that matches any of them
    prefix_patterns = []
    for prefix in DESTINATION_PREFIXES_TO_REMOVE:
        prefix_clean = prefix.strip()
        # Escape special regex characters and create case-insensitive pattern
        prefix_escaped = re.escape(prefix_clean)
        # Replace escaped spaces with \s* to handle variable spacing
        prefix_escaped = prefix_escaped.replace(r'\ ', r'\s+')
        prefix_patterns.append(prefix_escaped)
    
    # Create combined pattern: match any prefix at start, followed by optional comma/space
    if prefix_patterns:
        combined_pattern = '^(' + '|'.join(prefix_patterns) + r')\s*,?\s*'
        pattern = re.compile(combined_pattern, re.IGNORECASE)
        
        # Try to match and remove prefix
        match = pattern.match(result)
        if match:
            # Get what comes after the matched prefix
            after_prefix = result[match.end():].strip()
            # Remove leading comma, space, dash, or any combination
            cleaned = after_prefix.lstrip(', -').strip()
            
            # Check if the cleaned result would be an exception
            # If so, don't remove the prefix (keep original)
            if cleaned:  # Only check if there's something left
                cleaned_lower = cleaned.lower()
                is_exception = False
                for exception in DESTINATION_EXCEPTIONS:
                    if cleaned_lower == exception.lower():
                        is_exception = True
                        break
                
                # Only apply the cleaning if it's not an exception
                if not is_exception:
                    result = cleaned
    
    return result.strip()

def normalize_station_name(name):
    """Normalize station name by removing commas and extra whitespace"""
    if not name:
        return ""
    # Remove commas and normalize whitespace
    normalized = name.replace(",", "").replace("  ", " ").strip()
    return normalized

def get_local_ip():
    """Get the local network IP address"""
    import socket
    try:
        # Connect to a remote address to determine the outbound local IP
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))
            local_ip = s.getsockname()[0]
        except Exception:
            local_ip = '127.0.0.1'
        finally:
            s.close()
        if not local_ip.startswith('127.'):
            return local_ip
    except Exception:
        pass
    # Fallback: read the IP directly from the wlan0 interface
    wlan_ip = _get_wlan0_ip()
    if wlan_ip:
        return wlan_ip
    return '127.0.0.1'

def _read_first_ipv4_for_interface(interface_name: str):
    """Best-effort: return first IPv4 address for interface (no sudo)."""
    try:
        result = subprocess.run(
            ['ip', '-4', 'addr', 'show', interface_name],
            capture_output=True,
            text=True,
            timeout=2
        )
        if result.returncode != 0:
            return ""
        # Example: "inet 192.168.4.1/24 brd ..."
        m = re.search(r'\binet\s+(\d{1,3}(?:\.\d{1,3}){3})/', result.stdout)
        return m.group(1) if m else ""
    except Exception:
        return ""

def is_access_point_mode_active():
    """Detect if the device is currently operating as an access point.

    We keep this intentionally lightweight/robust:
    - If we're clearly connected to normal WiFi (SSID present, non-AP subnet IP), we're NOT in AP mode.
    - If wlan0 has the typical AP subnet IP, we're in AP mode.
    - If a hostapd process is running, we're in AP mode.
    - If a force-AP flag exists (used by wifi-monitor), treat as AP unless WiFi is connected.
    """
    # If we have a normal WiFi connection, prefer that over any stray AP signals.
    try:
        wifi_status = get_wifi_status()
        if wifi_status.get("connected") and wifi_status.get("ssid"):
            ip = (wifi_status.get("ip") or "").strip()
            # If wlan0 has the AP subnet IP, that's still AP mode.
            if ip and not ip.startswith("192.168.4."):
                return False
    except Exception:
        # If WiFi status can't be read, continue with AP heuristics.
        pass

    try:
        # Used by wifi-monitor.py to force AP mode on boot
        if os.path.exists("/var/lib/ovbuddy-force-ap"):
            return True
    except Exception:
        pass

    # Fallback heuristic: typical AP IP on wlan0
    wlan0_ip = _read_first_ipv4_for_interface('wlan0')
    if wlan0_ip.startswith("192.168.4."):
        return True

    # wifi-monitor starts hostapd/dnsmasq as direct processes (not systemd services),
    # so check for the process name.
    try:
        result = subprocess.run(
            ['pgrep', '-x', 'hostapd'],
            capture_output=True,
            text=True,
            timeout=2
        )
        if result.returncode == 0 and result.stdout.strip():
            return True
    except Exception:
        pass

    return False

def get_access_point_ui_info():
    """AP SSID/password info as configured via config.json (for display only)."""
    ssid = AP_SSID or "OVBuddy"
    password = AP_PASSWORD if AP_PASSWORD else ""
    display_password = bool(DISPLAY_AP_PASSWORD)
    return {
        "ssid": ssid,
        "password": password,
        "display_password": display_password,
        # Typical AP address; if the user customized it, we still try to show wlan0 IP.
        "ip": _read_first_ipv4_for_interface('wlan0') or "192.168.4.1"
    }

def render_qr_code(display=None, test_mode=False):
    """Render QR code with web server URL and instructions"""
    if display is None:
        display = TerminalDisplayBackend()

    ap_active = is_access_point_mode_active()
    ap_info = get_access_point_ui_info() if ap_active else None

    import socket
    hostname = socket.gethostname()
    # Bonjour URL is always the right address once on normal WiFi.
    # AP IP is only useful in true AP setup mode (mDNS unreliable for first-time clients).
    bonjour_url = f"http://{hostname}.local:8080"
    url = f"http://{ap_info['ip']}:8080" if ap_active else bonjour_url

    if not QRCODE_AVAILABLE:
        print("QR code not available (pyqrcode not installed) — showing text IP screen")
        if getattr(display, "supports_pil", False):
            try:
                wifi_status = get_wifi_status()
                ssid = safe_ascii(wifi_status.get("ssid") or (ap_info.get("ssid") if ap_info else "") or "")
                ip = wifi_status.get("ip") or (ap_info.get("ip") if ap_info else "") or get_local_ip() or ""
                bg_color, fg_color = _qr_fg_bg_colors()
                display_width = getattr(display, 'width', DISPLAY_WIDTH)
                display_height = getattr(display, 'height', DISPLAY_HEIGHT)
                image = _new_oriented_image(bg_color, width=display_width, height=display_height)
                draw = ImageDraw.Draw(image)
                w, h = image.size
                font = ImageFont.load_default()
                lines = ["Web Config", "", safe_ascii(url), "", ssid or "Not connected", f"{ip}:8080" if ip else "", "", f"v{VERSION}"]
                y = max(2, (h - len(lines) * 12) // 2)
                for line in lines:
                    if not line:
                        y += 6
                        continue
                    draw.text((4, y), line, font=font, fill=fg_color)
                    y += 12
                    if y > h - 10:
                        break
                image = _apply_display_orientation(image)
                _show_qr_on_display(display, image)
            except Exception as e:
                print(f"ERROR: IP fallback screen failed: {e}")
        else:
            wifi_status = get_wifi_status()
            ip = wifi_status.get("ip") or get_local_ip() or ""
            display.show_text("OVBuddy", get_local_time_str("%H:%M"),
                              ["Web Config", "", safe_ascii(url), "", ip + ":8080"], inverted=INVERTED)
        return
    
    if not getattr(display, "supports_pil", False):
        lines = ["Web Config", "", f"URL: {safe_ascii(url)}"]
        if ap_active and ap_info:
            lines.append("")
            lines.append("AP Mode")
            lines.append(safe_ascii(ap_info.get('ssid', '')))
            pwd = ap_info.get("password") or ""
            if pwd:
                lines.append(safe_ascii(pwd) if ap_info.get("display_password") else "********")
        else:
            wifi_status = get_wifi_status()
            ssid = safe_ascii(wifi_status.get("ssid") or "")
            ip = safe_ascii(wifi_status.get("ip") or get_local_ip() or "")
            if ssid:
                lines.append("")
                lines.append(ssid)
            if ip:
                lines.append(ip)
        lines.extend(["", "Scan QR (device) or open URL", f"v{VERSION}"])
        display.show_text("OVBuddy", get_local_time_str("%H:%M"), lines, inverted=INVERTED)
        return

    # Portrait orientations: render a simple text-only "how to reach web UI" screen.
    # Exception: eInk displays in portrait mode should use LCD layout (centered vertical) instead
    if _is_portrait_orientation() and DISPLAY_TYPE != "eink":
        try:
            bg_color, fg_color = _qr_fg_bg_colors()
            display_width = getattr(display, 'width', DISPLAY_WIDTH)
            display_height = getattr(display, 'height', DISPLAY_HEIGHT)
            image = _new_oriented_image(bg_color, width=display_width, height=display_height)
            draw = ImageDraw.Draw(image)
            w, h = image.size
            font = ImageFont.load_default()

            if ap_active and ap_info:
                # True AP setup mode: show credentials needed to connect and configure WiFi.
                ap_ssid = safe_ascii(ap_info["ssid"])
                ap_ip = ap_info["ip"] or "192.168.4.1"
                ap_pwd = ap_info.get("password", "")
                lines = [
                    "Setup Wi-Fi",
                    "",
                    "1. Connect to:",
                    ap_ssid,
                    ap_pwd[:20] if ap_info.get("display_password") and ap_pwd else "",
                    "2. Open browser:",
                    safe_ascii(f"{ap_ip}:8080"),
                    "",
                    f"v{VERSION}",
                ]
            else:
                # Normal WiFi mode: always show the Bonjour hostname — reliable regardless of
                # whether DHCP has assigned an IP yet when this screen is drawn at boot.
                lines = [
                    "Web Config",
                    "",
                    "Open in browser:",
                    safe_ascii(f"{hostname}.local:8080"),
                    "",
                    "",
                    "",
                    "",
                    f"v{VERSION}",
                ]
            y = 2
            for line in lines:
                draw.text((4, y), line, font=font, fill=fg_color)
                y += 14
                if y > h - 12:
                    break

            image = _apply_display_orientation(image)
            _show_qr_on_display(display, image)
            return
        except Exception as e:
            print(f"ERROR: QR screen (portrait) failed: {e}")
            # fall through to normal QR renderer
    
    try:
        # Generate QR code - use optimal version for centered square layout
        qr = pyqrcode.create(url, error='L', version=2)

        # Render QR code directly into a PIL image (avoids optional `pypng` dependency).
        # `pyqrcode` exposes the module matrix as `qr.code` (list of rows).
        qr_scale = 3
        border = 2  # modules of quiet zone (small; we later add pixel margins anyway)
        qr_matrix = getattr(qr, "code", None)
        if not isinstance(qr_matrix, list) or not qr_matrix:
            raise RuntimeError("pyqrcode did not provide a QR matrix")

        qr_modules = len(qr_matrix)
        side = (qr_modules + border * 2) * qr_scale
        # When INVERTED, swap QR code colors so final appearance is correct
        qr_bg = 0 if INVERTED else 1  # background: black if inverted, white if normal
        qr_fg = 1 if INVERTED else 0  # foreground: white if inverted, black if normal
        qr_image = Image.new("1", (side, side), qr_bg)
        qr_draw = ImageDraw.Draw(qr_image)
        for y, row in enumerate(qr_matrix):
            if not isinstance(row, (list, tuple)):
                continue
            for x, cell in enumerate(row):
                if cell:
                    x0 = (x + border) * qr_scale
                    y0 = (y + border) * qr_scale
                    qr_draw.rectangle(
                        (x0, y0, x0 + qr_scale - 1, y0 + qr_scale - 1),
                        fill=qr_fg,
                    )
        
        # Get display dimensions
        bg_color, fg_color = _qr_fg_bg_colors()
        display_width = getattr(display, 'width', DISPLAY_WIDTH)
        display_height = getattr(display, 'height', DISPLAY_HEIGHT)
        
        # Create display image with display-specific dimensions
        image = _new_oriented_image(bg_color, width=display_width, height=display_height)
        draw = ImageDraw.Draw(image)
        w, h = image.size
        
        font = ImageFont.load_default()
        line_height = 12
        
        # Get WiFi status (or AP info)
        ssid = ""
        ip = get_local_ip()

        if ap_active and ap_info:
            ssid = safe_ascii(ap_info["ssid"])
            ip = ap_info["ip"] or "192.168.4.1"
        else:
            wifi_status = get_wifi_status()
            if wifi_status.get("connected") and wifi_status.get("ssid"):
                ssid = safe_ascii(wifi_status["ssid"])
                # Truncate SSID if too long
                if len(ssid) > 20:
                    ssid = ssid[:17] + "..."
                # Use IP from WiFi status if available, otherwise fallback to get_local_ip()
                if wifi_status.get("ip"):
                    ip = wifi_status["ip"]
        
        # Choose layout based on display type
        # Use LCD layout (centered vertical) for:
        # - LCD displays
        # - Small displays (width <= 128)
        # - eInk displays in portrait orientation (left/right)
        use_lcd_layout = (DISPLAY_TYPE == "lcd" or display_width <= 128 or 
                          (DISPLAY_TYPE == "eink" and _is_portrait_orientation()))
        
        if use_lcd_layout:
            # CENTERED VERTICAL LAYOUT for LCD/square displays: QR code at top, text below, all centered
            
            # Build text lines (will be displayed below QR code)
            text_lines = []
            
            if ssid:
                text_lines.append(ssid)
            else:
                text_lines.append("Not connected")
            
            # Add IP address
            ip_text = f"{ip}:8080"
            text_lines.append(ip_text)
            
            # Optional: show AP password (only in AP mode)
            if ap_active and ap_info and ap_info.get("password"):
                pwd_value = ap_info["password"] if ap_info.get("display_password") else "********"
                text_lines.append(safe_ascii(pwd_value))
            
            # Calculate total height needed for QR + text
            qr_width, qr_height = qr_image.size
            max_qr_size = min(w - 20, 90)  # Max QR size with margins
            
            # Scale QR code if needed
            if qr_width > max_qr_size or qr_height > max_qr_size:
                scale_factor = max_qr_size / max(qr_width, qr_height)
                new_width = int(qr_width * scale_factor)
                new_height = int(qr_height * scale_factor)
                qr_image = qr_image.resize((new_width, new_height), Image.Resampling.LANCZOS)
                qr_width, qr_height = new_width, new_height
            
            # Calculate text block height
            text_block_height = len(text_lines) * line_height
            gap_between_qr_and_text = 8
            
            # Total content height
            total_content_height = qr_height + gap_between_qr_and_text + text_block_height
            
            # Center everything vertically
            start_y = (h - total_content_height) // 2
            
            # Position and paste QR code (centered horizontally)
            qr_x = (w - qr_width) // 2
            qr_y = start_y
            
            if INVERTED:
                # Invert QR code for inverted display
                qr_image = Image.eval(qr_image, lambda x: 255 - x)
            
            # Convert QR code to match display image mode (important for LCD RGB mode)
            if image.mode == 'RGB' and qr_image.mode == '1':
                qr_image = qr_image.convert('RGB')
            
            image.paste(qr_image, (qr_x, qr_y))
            
            # Draw text lines below QR code (all centered)
            try:
                text_y = qr_y + qr_height + gap_between_qr_and_text
                
                for line in text_lines:
                    if not line:  # Empty line
                        text_y += line_height
                        continue
                    
                    # Center each line horizontally
                    try:
                        bbox = draw.textbbox((0, 0), line, font=font)
                        text_width = bbox[2] - bbox[0]
                    except:
                        text_width = len(line) * 6
                    
                    # Truncate if too wide
                    if text_width > w - 10:
                        max_chars = (w - 10) // 6
                        if len(line) > max_chars:
                            line = line[:max_chars-3] + "..."
                        try:
                            bbox = draw.textbbox((0, 0), line, font=font)
                            text_width = bbox[2] - bbox[0]
                        except:
                            text_width = len(line) * 6
                    
                    text_x = (w - text_width) // 2
                    draw.text((text_x, text_y), line, font=font, fill=fg_color)
                    text_y += line_height
                
            except Exception as e:
                print(f"Error drawing text: {e}")
                import traceback
                traceback.print_exc()
        
        else:
            # SIDE-BY-SIDE LAYOUT for eInk displays: text on left, QR code on right
            text_area_width = 155
            qr_area_width = w - text_area_width - 5  # 5px gap
            
            # Resize QR code to fit in right area
            qr_width, qr_height = qr_image.size
            max_qr_size = min(qr_area_width, h - 10)  # Leave some margin
            
            if qr_width > max_qr_size or qr_height > max_qr_size:
                # Scale down QR code to fit
                scale_factor = max_qr_size / max(qr_width, qr_height)
                new_width = int(qr_width * scale_factor)
                new_height = int(qr_height * scale_factor)
                qr_image = qr_image.resize((new_width, new_height), Image.Resampling.LANCZOS)
                qr_width, qr_height = new_width, new_height
            
            # Position QR code on the right side (centered vertically)
            qr_x = text_area_width + 5  # Start after text area + gap
            qr_y = (h - qr_height) // 2
            
            # Paste QR code onto display
            if INVERTED:
                # Invert QR code for inverted display
                qr_image = Image.eval(qr_image, lambda x: 255 - x)
            
            # Convert QR code to match display image mode (important for LCD RGB mode)
            if image.mode == 'RGB' and qr_image.mode == '1':
                qr_image = qr_image.convert('RGB')
            
            image.paste(qr_image, (qr_x, qr_y))
            
            # Draw instructions on the left side
            try:
                # Instruction text lines
                instructions = [
                    "Scan QR code to",
                    "access web config"
                ]
                
                # Calculate starting Y position to center text vertically
                total_text_height = len(instructions) * line_height
                # Add space for SSID and IP (empty line before SSID, SSID, empty line, IP = 4 lines)
                info_spacing = 6  # Space between sections
                info_height = line_height * 4  # Empty line, SSID, empty line, and IP (4 lines)
                total_height_with_info = total_text_height + info_spacing + info_height
                start_y = (h - total_height_with_info) // 2
                
                # Draw each line of instructions
                x = 5  # Left margin
                for i, line in enumerate(instructions):
                    y = start_y + (i * line_height)
                    draw.text((x, y), line, font=font, fill=fg_color)
                
                # Add SSID and IP address below instructions (with empty line before SSID)
                info_y = start_y + total_text_height + info_spacing + line_height  # Add line_height for empty line before SSID
                
                # Draw SSID
                if ssid:
                    ssid_text = ssid
                else:
                    ssid_text = "Not connected"
                
                # Truncate SSID text if too long
                try:
                    bbox = draw.textbbox((0, 0), ssid_text, font=font)
                    text_width = bbox[2] - bbox[0]
                except:
                    text_width = len(ssid_text) * 6
                
                if text_width > text_area_width - 10:
                    # Truncate SSID text
                    max_chars = (text_area_width - 10) // 6
                    if len(ssid_text) > max_chars:
                        ssid_text = ssid_text[:max_chars-3] + "..."
                
                draw.text((x, info_y), ssid_text, font=font, fill=fg_color)
                
                # Optional: show AP password on QR screen (only in AP mode)
                if ap_active and ap_info and ap_info.get("password"):
                    pwd_value = ap_info["password"] if ap_info.get("display_password") else "********"
                    pwd_text = safe_ascii(pwd_value)
                    # Truncate if too long for the text area
                    try:
                        bbox = draw.textbbox((0, 0), pwd_text, font=font)
                        pwd_width = bbox[2] - bbox[0]
                    except Exception:
                        pwd_width = len(pwd_text) * 6
                    if pwd_width > text_area_width - 10:
                        max_chars = (text_area_width - 10) // 6
                        if max_chars > 3 and len(pwd_text) > max_chars:
                            pwd_text = pwd_text[:max_chars-3] + "..."
                    draw.text((x, info_y + line_height), pwd_text, font=font, fill=fg_color)

                # Draw IP address (with empty line between SSID and IP)
                # If we printed password, push IP down one more line.
                ip_y = info_y + line_height * (3 if (ap_active and ap_info and ap_info.get("password")) else 2)
                
                # Draw IP value aligned with SSID value (no label)
                ip_value_x = x
                
                # Try to fit IP with port on one line
                ip_text = f"{ip}:8080"
                try:
                    bbox = draw.textbbox((0, 0), ip_text, font=font)
                    text_width = bbox[2] - bbox[0]
                except:
                    text_width = len(ip_text) * 6
                
                if text_width <= text_area_width - 10 - (ip_value_x - x):
                    draw.text((ip_value_x, ip_y), ip_text, font=font, fill=fg_color)
                else:
                    # Split IP if too long (try to keep port on same line as last part)
                    parts = ip.split('.')
                    if len(parts) == 4:
                        # Try to fit first two parts on first line
                        first_line = '.'.join(parts[:2])
                        second_line = '.'.join(parts[2:]) + ':8080'
                        draw.text((ip_value_x, ip_y), first_line, font=font, fill=fg_color)
                        draw.text((ip_value_x, ip_y + line_height), second_line, font=font, fill=fg_color)
                    else:
                        # Fallback: just show IP:port and let it wrap if needed
                        draw.text((ip_value_x, ip_y), ip_text, font=font, fill=fg_color)
                
            except Exception as e:
                print(f"Error drawing instructions: {e}")
                import traceback
                traceback.print_exc()
        
        # Draw version number (top-right for LCD, bottom-right for eInk)
        try:
            version_text = f"v{VERSION}"
            try:
                bbox = draw.textbbox((0, 0), version_text, font=font)
                version_width = bbox[2] - bbox[0]
                version_height = bbox[3] - bbox[1]
            except:
                version_width = len(version_text) * 6
                version_height = 8
            
            # Position based on display type
            version_x = w - version_width - 3
            if DISPLAY_TYPE == "lcd" or display_width <= 128:
                # Top-right corner for LCD displays
                version_y = 3
            else:
                # Bottom-right corner for eInk displays
                version_y = h - version_height - 3
            draw.text((version_x, version_y), version_text, font=font, fill=fg_color)
        except Exception as e:
            print(f"Error drawing version: {e}")
        
        image = _apply_display_orientation(image)
        _show_qr_on_display(display, image)
        print(f"QR code displayed: {url}")
        
    except Exception as e:
        print(f"ERROR: rendering QR code: {e}")
        import traceback
        traceback.print_exc()


def _qr_fg_bg_colors():
    """Foreground/background colors for QR/IP screens (RGB tuples on LCD)."""
    if DISPLAY_TYPE == "lcd":
        # Dark background on LCD — white QR screens look like a stuck blank panel.
        return (0, 0, 0), (220, 220, 220)
    bg_mono = 0 if INVERTED else 255
    fg_mono = 255 if INVERTED else 0
    return bg_mono, fg_mono


def _show_qr_on_display(display, image):
    """Push a QR/IP frame to the display backend."""
    display.show_pil(image, inverted=INVERTED)


def wait_for_network_ip(timeout=8.0, poll_interval=0.5):
    """Wait briefly for WiFi/AP to yield an IP before drawing the boot QR screen."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        ip = get_local_ip()
        if ip and not ip.startswith('127.'):
            return ip
        try:
            wifi_status = get_wifi_status()
            if wifi_status.get("connected") and wifi_status.get("ip"):
                candidate = wifi_status["ip"]
                if candidate and not candidate.startswith('127.'):
                    return candidate
        except Exception:
            pass
        if is_access_point_mode_active():
            ap_info = get_access_point_ui_info()
            if ap_info and ap_info.get("ip"):
                return ap_info["ip"]
        time.sleep(poll_interval)
    return get_local_ip() or ""


def init_display_hardware(display=None):
    """Create and initialize the display backend (idempotent if display is passed)."""
    if display is not None:
        return display

    display = create_display_backend()

    if isinstance(display, HardwareEinkBackend):
        print("Initializing eInk display hardware...")
        max_retries = 5
        retry_delay = 2
        for attempt in range(max_retries):
            try:
                display.epd.init()
                display.clear(inverted=INVERTED)
                print("eInk display initialized and cleared")
                render_loading_screen(display)
                return display
            except Exception as e:
                error_msg = str(e)
                if "GPIO busy" in error_msg or "busy" in error_msg.lower():
                    if attempt < max_retries - 1:
                        print(f"GPIO pins busy (attempt {attempt + 1}/{max_retries}), waiting {retry_delay}s...")
                        time.sleep(retry_delay)
                        try:
                            display.sleep()
                        except Exception:
                            pass
                        continue
                    print(f"ERROR: Failed to initialize eInk display after {max_retries} attempts: {e}")
                    return TerminalDisplayBackend()
                print(f"ERROR: Failed to initialize eInk display: {e}")
                return TerminalDisplayBackend()

    if isinstance(display, HardwareLCDBackend):
        print("Initializing LCD display hardware...")
        max_retries = 5
        retry_delay = 2
        for attempt in range(max_retries):
            try:
                # Black clear avoids a full-white flash before the QR screen
                display.clear(inverted=True)
                print("LCD display initialized and cleared")
                render_loading_screen(display)
                return display
            except Exception as e:
                error_msg = str(e)
                if "GPIO busy" in error_msg or "busy" in error_msg.lower() or "SPI" in error_msg or "OSError" in error_msg:
                    if attempt < max_retries - 1:
                        print(f"LCD initialization error (attempt {attempt + 1}/{max_retries}): {e}")
                        time.sleep(retry_delay)
                        try:
                            display = create_display_backend()
                            if not isinstance(display, HardwareLCDBackend):
                                return TerminalDisplayBackend()
                        except Exception as e2:
                            print(f"Failed to recreate LCD backend: {e2}")
                        continue
                    print(f"ERROR: Failed to initialize LCD display after {max_retries} attempts: {e}")
                    return TerminalDisplayBackend()
                print(f"ERROR: Failed to initialize LCD display: {e}")
                return TerminalDisplayBackend()

    if TEST_MODE:
        print("Running in TEST MODE (no display hardware required)")
    render_loading_screen(display)
    return display


def run_boot_ip_qr_screen(display=None):
    """Show the IP/QR web-config screen at boot (all apps). Returns display backend."""
    load_config(force=True)
    display = init_display_hardware(display)
    if QR_CODE_DISPLAY_DURATION <= 0:
        print("Boot IP/QR screen skipped (qr_code_display_duration is 0)")
        return display

    print("Waiting for network (up to 8s) before boot IP/QR screen...")
    ip = wait_for_network_ip(timeout=8.0)
    if ip:
        print(f"Network ready: {ip}")
    else:
        print("Network not ready yet; showing IP/QR screen anyway (AP mode or configure via web UI)")

    try:
        render_qr_code(display)
    except Exception as e:
        print(f"ERROR: boot IP/QR screen failed: {e}")
        import traceback
        traceback.print_exc()

    duration = QR_CODE_DISPLAY_DURATION
    print(f"Showing boot IP/QR screen for {duration} seconds...")
    end = time.time() + duration
    while time.time() < end:
        try:
            display.pump()
        except Exception:
            pass
        time.sleep(0.2)
    print("Boot IP/QR screen complete")
    return display


def render_loading_screen(display=None, test_mode=False):
    """Render loading screen on the e-ink display during startup"""
    if display is None:
        display = TerminalDisplayBackend()
    if not getattr(display, "supports_pil", False):
        display.show_text("OVBuddy", get_local_time_str("%H:%M"), ["Starting...", ""], inverted=INVERTED)
        return
    
    try:
        if DISPLAY_TYPE == "lcd":
            bg_color, fg_color = (0, 0, 0), (200, 200, 200)
        else:
            bg_color = 0 if INVERTED else 255
            fg_color = 255 if INVERTED else 0
        display_width = getattr(display, 'width', DISPLAY_WIDTH)
        display_height = getattr(display, 'height', DISPLAY_HEIGHT)
        
        # Create display image with display-specific dimensions
        image = _new_oriented_image(bg_color, width=display_width, height=display_height)
        draw = ImageDraw.Draw(image)
        w, h = image.size
        
        # Load font
        font = ImageFont.load_default()
        line_height = 12
        
        # Center the text vertically
        text_lines = [
            "Starting...",
            "",
        ]
        total_text_height = len(text_lines) * line_height
        start_y = (h - total_text_height) // 2
        
        # Draw each line centered horizontally
        for i, line in enumerate(text_lines):
            # Get text width for centering
            bbox = draw.textbbox((0, 0), line, font=font)
            text_width = bbox[2] - bbox[0]
            x = (w - text_width) // 2
            y = start_y + (i * line_height)
            draw.text((x, y), line, font=font, fill=fg_color)
        
        # Apply orientation mapping to panel coordinates
        image = _apply_display_orientation(image)
        display.show_pil(image)
        
    except Exception as e:
        print(f"Error rendering loading screen: {e}")

def render_ap_info(ssid, password=None, display_password=False, display=None, test_mode=False):
    """Render Access Point information on the e-ink display
    
    Args:
        ssid: The AP SSID to display
        password: The AP password (optional)
        display_password: Whether to show the password on screen
        display: Display backend (hardware/terminal/sim)
        test_mode: If True, print to console instead of displaying
    """
    if display is None:
        display = TerminalDisplayBackend()
    if not getattr(display, "supports_pil", False):
        pwd = ""
        if display_password and password:
            pwd = str(password)
        elif password:
            pwd = "********"
        else:
            pwd = "(open)"
        lines = [
            "Access Point Mode",
            "",
            f"SSID: {safe_ascii(str(ssid))}",
            f"PWD: {safe_ascii(pwd)}",
            "URL: http://192.168.4.1:8080",
        ]
        display.show_text("OVBuddy", get_local_time_str("%H:%M"), lines, inverted=INVERTED)
        return

    # Portrait orientations: keep it simple and readable (text-only).
    if _is_portrait_orientation():
        try:
            bg_color = 0 if INVERTED else 255
            fg_color = 255 if INVERTED else 0
            display_width = getattr(display, 'width', DISPLAY_WIDTH)
            display_height = getattr(display, 'height', DISPLAY_HEIGHT)
            image = _new_oriented_image(bg_color, width=display_width, height=display_height)
            draw = ImageDraw.Draw(image)
            w, h = image.size
            font = ImageFont.load_default()
            lines = [
                "AP Mode",
                f"SSID: {safe_ascii(str(ssid))}",
            ]
            if password:
                lines.append("PWD: " + (safe_ascii(str(password)) if display_password else "********"))
            else:
                lines.append("PWD: (open)")
            lines.extend(["", "Web:", "http://192.168.4.1:8080"])
            y = 2
            for line in lines:
                draw.text((4, y), line, font=font, fill=fg_color)
                y += 14
                if y > h - 12:
                    break
            image = _apply_display_orientation(image)
            display.show_pil(image)
            return
        except Exception as e:
            print(f"Error rendering AP info (portrait): {e}")
            # fall through to full renderer
    
    try:
        bg_color = 0 if INVERTED else 255
        fg_color = 255 if INVERTED else 0
        display_width = getattr(display, 'width', DISPLAY_WIDTH)
        display_height = getattr(display, 'height', DISPLAY_HEIGHT)
        
        # Create display image with display-specific dimensions
        # Use RGB mode for LCD displays to support colors, monochrome for eInk
        if DISPLAY_TYPE == "lcd":
            image_mode = 'RGB'
            bg_color_rgb = (255, 255, 255) if not INVERTED else (0, 0, 0)
            fg_color_rgb = (0, 0, 0) if not INVERTED else (255, 255, 255)
            image = Image.new(image_mode, (display_width, display_height), bg_color_rgb)
            # Override bg_color and fg_color for RGB mode
            bg_color = bg_color_rgb
            fg_color = fg_color_rgb
        else:
            image_mode = '1'
            image = Image.new(image_mode, (display_width, display_height), bg_color)
        draw = ImageDraw.Draw(image)
        w, h = image.size
        
        # Load fonts - adjust size for LCD
        font_size = 9 if display_width <= 128 else 11
        font = ImageFont.load_default()
        try:
            font_bold = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", font_size)
        except:
            font_bold = font
        
        line_height = 12 if display_width <= 128 else 14
        y = 5
        
        # Title
        title = "Access Point Mode"
        try:
            bbox = draw.textbbox((0, 0), title, font=font_bold)
            title_width = bbox[2] - bbox[0]
        except:
            title_width = len(title) * 7
        
        title_x = (w - title_width) // 2
        draw.text((title_x, y), title, font=font_bold, fill=fg_color)
        y += line_height + 8
        
        # Separator line
        draw.line([(5, y), (w - 5, y)], fill=fg_color, width=1)
        y += 8
        
        # WiFi Network (SSID)
        draw.text((5, y), "WiFi Network:", font=font_bold, fill=fg_color)
        y += line_height
        
        # SSID (may need to wrap if too long)
        ssid_text = ssid
        max_width = w - 15
        try:
            bbox = draw.textbbox((0, 0), ssid_text, font=font)
            text_width = bbox[2] - bbox[0]
        except:
            text_width = len(ssid_text) * 6
        
        if text_width > max_width:
            # Truncate with ellipsis
            max_chars = max_width // 6
            ssid_text = ssid_text[:max_chars-3] + "..."
        
        draw.text((10, y), ssid_text, font=font, fill=fg_color)
        y += line_height + 4
        
        # Password
        if password:
            draw.text((5, y), "Password:", font=font_bold, fill=fg_color)
            y += line_height
            
            if display_password:
                # Show actual password (may need to wrap)
                pwd_text = password
                try:
                    bbox = draw.textbbox((0, 0), pwd_text, font=font)
                    text_width = bbox[2] - bbox[0]
                except:
                    text_width = len(pwd_text) * 6
                
                if text_width > max_width:
                    # Split into multiple lines if needed
                    chars_per_line = max_width // 6
                    for i in range(0, len(pwd_text), chars_per_line):
                        line_text = pwd_text[i:i+chars_per_line]
                        draw.text((10, y), line_text, font=font, fill=fg_color)
                        y += line_height
                else:
                    draw.text((10, y), pwd_text, font=font, fill=fg_color)
                    y += line_height
            else:
                # Show asterisks
                draw.text((10, y), "********", font=font, fill=fg_color)
                y += line_height
        else:
            draw.text((5, y), "Password:", font=font_bold, fill=fg_color)
            y += line_height
            draw.text((10, y), "(open network)", font=font, fill=fg_color)
            y += line_height
        
        y += 4
        
        # Web Interface
        draw.text((5, y), "Web Interface:", font=font_bold, fill=fg_color)
        y += line_height
        draw.text((10, y), "http://192.168.4.1:8080", font=font, fill=fg_color)
        y += line_height + 4
        
        # Instructions
        draw.text((5, y), "Connect to this network", font=font, fill=fg_color)
        y += line_height
        draw.text((5, y), "to configure WiFi", font=font, fill=fg_color)
        
        image = _apply_display_orientation(image)
        display.show_pil(image)
        
        print(f"Displayed AP info: SSID={ssid}, Password={'shown' if display_password and password else 'hidden'}")
        
    except Exception as e:
        print(f"Error rendering AP info: {e}")
        import traceback
        traceback.print_exc()

def render_update_screen(display=None, status="Updating...", version=None, test_mode=False):
    """Render update progress screen on the e-ink display"""
    if display is None:
        display = TerminalDisplayBackend()
    if not getattr(display, "supports_pil", False):
        msg = f"Updating to v{version}..." if version else ""
        display.show_text("Update", get_local_time_str("%H:%M"), [status, "", msg], inverted=INVERTED)
        return
    
    try:
        bg_color = 0 if INVERTED else 255
        fg_color = 255 if INVERTED else 0
        display_width = getattr(display, 'width', DISPLAY_WIDTH)
        display_height = getattr(display, 'height', DISPLAY_HEIGHT)
        
        # Create display image with display-specific dimensions
        image = _new_oriented_image(bg_color, width=display_width, height=display_height)
        draw = ImageDraw.Draw(image)
        w, _h = image.size
        
        # Load font - adjust size for LCD
        font = ImageFont.load_default()
        line_height = 10 if display_width <= 128 else 12
        
        # Title
        title = "Updating..."
        title_y = 10
        draw.text((5, title_y), title, font=font, fill=fg_color)
        
        # Version info
        version_y = title_y + line_height + 5
        if version:
            version_text = f"v{VERSION} -> v{version}"
            draw.text((5, version_y), version_text, font=font, fill=fg_color)
            status_y = version_y + line_height + 10
        else:
            status_y = title_y + line_height + 10
        # Wrap status if too long
        max_chars = (w - 10) // 6
        if len(status) > max_chars:
            # Split into multiple lines
            words = status.split()
            lines = []
            current_line = ""
            for word in words:
                if len(current_line + " " + word) <= max_chars:
                    current_line += (" " if current_line else "") + word
                else:
                    if current_line:
                        lines.append(current_line)
                    current_line = word
            if current_line:
                lines.append(current_line)
            status_lines = lines[:3]  # Max 3 lines
        else:
            status_lines = [status]
        
        for i, line in enumerate(status_lines):
            draw.text((5, status_y + i * line_height), line, font=font, fill=fg_color)
        
        # Apply orientation mapping to panel coordinates
        image = _apply_display_orientation(image)
        display.show_pil(image)
        
    except Exception as e:
        print(f"Error rendering update screen: {e}")

def render_rebooting_screen(display=None, test_mode=False):
    """Render the standardized reboot screen (consistent across manual reboot + updates)."""
    render_action_screen(display, title="Rebooting...", message="Please wait", test_mode=test_mode)

def render_action_screen(display=None, title="Action", message="", test_mode=False):
    """Render a short feedback screen for user actions (restart/join wifi/etc)."""
    if display is None:
        display = TerminalDisplayBackend()
    if not getattr(display, "supports_pil", False):
        display.show_text(str(title), get_local_time_str("%H:%M"), [str(message)], inverted=INVERTED)
        return
    try:
        bg_color = 0 if INVERTED else 255
        fg_color = 255 if INVERTED else 0
        display_width = getattr(display, 'width', DISPLAY_WIDTH)
        display_height = getattr(display, 'height', DISPLAY_HEIGHT)

        # Create display image with display-specific dimensions
        image = _new_oriented_image(bg_color, width=display_width, height=display_height)
        draw = ImageDraw.Draw(image)
        w, _h = image.size

        # Load font - adjust size for LCD
        font = ImageFont.load_default()
        draw.text((5, 0), safe_ascii(str(title)), font=font, fill=fg_color)
        draw.line((0, 12, w, 12), fill=fg_color)

        text = safe_ascii(str(message))
        max_chars = (w - 10) // 6
        words = text.split()
        lines = []
        current = ""
        for w in words:
            nxt = (current + " " + w).strip() if current else w
            if len(nxt) > max_chars:
                if current:
                    lines.append(current)
                current = w
            else:
                current = nxt
        if current:
            lines.append(current)

        y = 18
        for line in lines[:6]:
            draw.text((5, y), line, font=font, fill=fg_color)
            y += 14

        image = _apply_display_orientation(image)
        display.show_pil(image)
    except Exception as e:
        print(f"Error rendering action screen: {e}")

def format_configuration():
    """Format current configuration as a displayable message"""
    lines = []
    
    # Get WiFi status and show SSID
    wifi_status = get_wifi_status()
    if wifi_status.get("connected") and wifi_status.get("ssid"):
        ssid = safe_ascii(wifi_status["ssid"])
        # Truncate SSID if too long
        if len(ssid) > 20:
            ssid = ssid[:17] + "..."
        lines.append(f"WiFi: {ssid}")
        # Show IP if available
        if wifi_status.get("ip"):
            lines.append(f"IP: {wifi_status['ip']}")
    else:
        lines.append("WiFi: Not connected")
    
    lines.append("")  # Empty line for spacing
    
    # Format stations
    if isinstance(STATIONS, list):
        stations_str = ", ".join([safe_ascii(s) for s in STATIONS[:2]])  # Show first 2
        if len(STATIONS) > 2:
            stations_str += f" (+{len(STATIONS)-2})"
    else:
        stations_str = safe_ascii(STATIONS)
    lines.append(f"Stations: {stations_str}")
    
    # Format lines
    lines_str = ", ".join(LINES[:4])  # Show first 4
    if len(LINES) > 4:
        lines_str += f" (+{len(LINES)-4})"
    lines.append(f"Lines: {lines_str}")
    
    # Refresh interval
    lines.append(f"Refresh: {REFRESH_INTERVAL}s")
    
    # Display settings
    display_settings = []
    if DISPLAY_ORIENTATION and DISPLAY_ORIENTATION != "bottom":
        display_settings.append(f"Ports:{DISPLAY_ORIENTATION}")
    if INVERTED:
        display_settings.append("Inverted")
    if REFRESH_MODE == "burst":
        display_settings.append("Burst")
    elif REFRESH_MODE == "partial":
        display_settings.append("Partial")
    if display_settings:
        lines.append(f"Display: {', '.join(display_settings)}")
    else:
        lines.append("Display: Normal")
    
    # Max departures
    lines.append(f"Max: {MAX_DEPARTURES} connections")
    
    return "\n".join(lines)

def render_board(departures, display=None, error_msg=None, is_first_successful=False, last_was_successful=False, test_mode=False):
    """Draw the departures on the eInk display (or print in test mode)"""
    
    # Header - show station name(s)
    if isinstance(STATIONS, list) and len(STATIONS) > 1:
        # Check if stations differ only by comma/whitespace
        normalized_stations = [normalize_station_name(s) for s in STATIONS]
        # Check if all normalized stations are the same
        if len(set(normalized_stations)) == 1:
            # All stations are essentially the same, show the normalized name
            header_text = safe_ascii(normalized_stations[0])
        else:
            # Different stations, show count
            header_text = f"{len(STATIONS)} stations"
    else:
        station_name = STATIONS[0] if isinstance(STATIONS, list) else STATIONS
        header_text = safe_ascii(station_name)
    
    # Truncate header if too long
    if len(header_text) > 30:
        header_text = header_text[:27] + "..."
    
    if display is None:
        display = TerminalDisplayBackend()

    # Text-only backends (terminal) render without PIL.
    if not getattr(display, "supports_pil", False):
        now_str = get_local_time_str("%H:%M")
        cols = shutil.get_terminal_size(fallback=(80, 24)).columns
        w = min(max(48, cols - 2), 90)
        inner_w = w - 2
        body = []

        if error_msg:
            e = safe_ascii(str(error_msg))
            if "\n" in e:
                body.append("Configuration:")
                body.extend([ln.strip() for ln in e.split("\n") if ln.strip()])
            else:
                body.append("Error:")
                body.append(e)
        elif departures:
            for entry in departures[:MAX_DEPARTURES]:
                line_num = format_line_number(entry).strip()
                dest_raw = entry.get("to", "")
                dest = safe_ascii(clean_destination_name(dest_raw))
                time_str = str(entry.get("stop", {}).get("departure", ""))[11:16]
                delay_str = _format_delay_suffix(entry, for_terminal=True)
                right_with_delay = (time_str + delay_str).strip()
                right_visible_len = len(right_with_delay)
                # Add a little extra gap after the line number; helps readability for 3-digit bus lines (e.g. 768).
                left_prefix = f"{line_num}  "
                # Calculate available space for destination
                max_dest = max(0, inner_w - len(left_prefix) - right_visible_len - 1)
                if len(dest) > max_dest and max_dest >= 3:
                    dest = dest[: max_dest - 3] + "..."
                elif len(dest) > max_dest:
                    dest = dest[:max_dest]
                # Calculate padding: ensure total visible length equals inner_w
                total_visible = len(left_prefix) + len(dest) + right_visible_len
                pad = max(1, inner_w - total_visible)
                # Build the complete line
                line = left_prefix + dest + (" " * pad) + right_with_delay
                # Verify the length matches inner_w (to prevent wrapping)
                if len(line) > inner_w:
                    # If still too long, truncate destination more aggressively
                    excess = len(line) - inner_w
                    if len(dest) > excess:
                        dest = dest[:len(dest) - excess - 3] + "..."
                        pad = max(1, inner_w - len(left_prefix) - len(dest) - right_visible_len)
                        line = left_prefix + dest + (" " * pad) + right_with_delay
                body.append(line)
        else:
            body.append("No departures available")

        display.show_text(header_text, now_str, body, inverted=INVERTED)
        return
    
    # PIL-backed mode: render to display (hardware/sim)
    # Set background and foreground colors based on inverted flag
    bg_color = 0 if INVERTED else 255  # Black if inverted, white if normal
    fg_color = 255 if INVERTED else 0  # White if inverted, black if normal
    
    # Get display dimensions (use display-specific if available, otherwise fallback to defaults)
    display_width = getattr(display, 'width', DISPLAY_WIDTH)
    display_height = getattr(display, 'height', DISPLAY_HEIGHT)
    
    # Create a fresh image each time (don't reuse) with display-specific dimensions
    image = _new_oriented_image(bg_color, width=display_width, height=display_height)
    draw = ImageDraw.Draw(image)
    w, h = image.size
    
    # For RGB mode (LCD), convert colors to RGB tuples
    if image.mode == 'RGB':
        bg_color = (bg_color, bg_color, bg_color) if isinstance(bg_color, int) else bg_color
        fg_color = (fg_color, fg_color, fg_color) if isinstance(fg_color, int) else fg_color
    
    # Ensure we're drawing on a fresh canvas by explicitly filling background
    draw.rectangle([(0, 0), (w, h)], fill=bg_color)
    
    # Calculate font size based on number of departures to show
    # More space per line = larger font
    available_height = h - 12  # Subtract header space
    line_spacing = 3  # Minimum spacing between lines
    # Use actual number of departures (up to MAX_DEPARTURES) for font calculation
    num_departures_to_show = min(len(departures) if departures else 0, MAX_DEPARTURES)
    if num_departures_to_show == 0:
        num_departures_to_show = MAX_DEPARTURES  # Fallback to MAX_DEPARTURES for font sizing
    line_height = (available_height - line_spacing * (num_departures_to_show - 1)) // num_departures_to_show
    
    # Fonts
    # On the Pi, we typically have DejaVu under /usr/share/fonts. On macOS, those paths
    # don't exist, so without overrides we fall back to Pillow's small bitmap font.
    #
    # You can force a specific font (useful for making the simulator match the Pi):
    # - OVBUDDY_FONT_REGULAR=/path/to/font.ttf
    # - OVBUDDY_FONT_BOLD=/path/to/font.ttf
    #
    # Default font is ~8px tall; we'll try to use a larger TrueType font if available.
    font_header = ImageFont.load_default()

    def _font_candidates(env_name: str, builtins: list) -> list:
        cand = []
        try:
            env_path = (os.getenv(env_name) or "").strip()
            if env_path:
                cand.append(env_path)
        except Exception:
            pass
        # Allow shipping fonts alongside the script in the future.
        try:
            local_fonts_dir = os.path.join(_OV_BUDDY_DIR, "fonts")
            if os.path.isdir(local_fonts_dir):
                for name in ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSansMono.ttf"):
                    cand.append(os.path.join(local_fonts_dir, name))
        except Exception:
            pass
        cand.extend(builtins)
        # De-dupe while preserving order
        out = []
        seen = set()
        for p in cand:
            if not p or p in seen:
                continue
            seen.add(p)
            out.append(p)
        return out

    # For line font, try to use a larger size if we have space
    try:
        # Common system fonts across Linux/Pi and macOS.
        font_paths = _font_candidates("OVBUDDY_FONT_REGULAR", [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
            "/System/Library/Fonts/SFNS.ttf",
            "/System/Library/Fonts/Monaco.ttf",
            "/Library/Fonts/Arial.ttf",
        ])
        font_bold_paths = _font_candidates("OVBUDDY_FONT_BOLD", [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
            "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf",
            "/System/Library/Fonts/SFNS.ttf",
            "/Library/Fonts/Arial Bold.ttf",
        ])
        cap = 20 if _is_portrait_orientation() else 16
        font_size = min(line_height - 2, cap)  # Cap font, leave 2px margin
        font_line = None
        font_line_bold = None
        for font_path in font_paths:
            if os.path.exists(font_path):
                font_line = ImageFont.truetype(font_path, font_size)
                if test_mode:
                    print(f"Loaded regular font: {font_path}")
                break
        for font_path in font_bold_paths:
            if os.path.exists(font_path):
                font_line_bold = ImageFont.truetype(font_path, font_size)
                if test_mode:
                    print(f"Loaded bold font: {font_path}")
                break
        if font_line is None:
            # Fallback to default font
            font_line = ImageFont.load_default()
            if test_mode:
                print("Using default font (no TrueType fonts found)")
        if font_line_bold is None:
            # Fallback to regular font if bold not available
            font_line_bold = font_line
            if test_mode:
                print("Bold font not available, using regular font for delays")
        
        # Create a smaller font for delay text (about 75% of regular font size)
        font_delay = None
        try:
            delay_font_size = max(6, int(font_size * 0.75))
            if font_line is not None and hasattr(font_line, "path") and getattr(font_line, "path", None):
                font_delay = ImageFont.truetype(getattr(font_line, "path"), delay_font_size)
            else:
                for fp in font_paths:
                    if os.path.exists(fp):
                        font_delay = ImageFont.truetype(fp, delay_font_size)
                        break
        except Exception:
            pass
        if font_delay is None:
            # Fallback to regular font if smaller font creation failed
            font_delay = font_line

        # Header font: use the same family if we found TrueType for the lines.
        try:
            header_size = max(9, min(11, font_size))
            header_font = None
            if font_line is not None and hasattr(font_line, "path") and getattr(font_line, "path", None):
                header_font = ImageFont.truetype(getattr(font_line, "path"), header_size)
            else:
                for fp in font_paths:
                    if os.path.exists(fp):
                        header_font = ImageFont.truetype(fp, header_size)
                        break
            if header_font is not None:
                font_header = header_font
        except Exception:
            pass
    except Exception:
        # If font loading fails, use default
        font_line = ImageFont.load_default()
        font_line_bold = font_line
        font_delay = font_line  # Also set delay font to default
    
    # Draw header (skip station header in left/right orientation or when using LCD)
    if not _is_portrait_orientation() and DISPLAY_TYPE != "lcd":
        draw.text((0, 0), header_text, font=font_header, fill=fg_color)
    
    # Always show update time in top right corner
    current_time = get_local_time_str("%H:%M")
    # Get actual text width using textbbox (more accurate)
    try:
        bbox = draw.textbbox((0, 0), current_time, font=font_header)
        time_width = bbox[2] - bbox[0]
    except:
        # Fallback: approximate width (default font ~6px per char)
        time_width = len(current_time) * 6
    time_x = w - time_width - 2  # 2px margin from right edge
    draw.text((time_x, -1), current_time, font=font_header, fill=fg_color)
    
    # Draw content
    y = 12
    if error_msg:
        # Show error message (or configuration on first refresh)
        # Check if this looks like a configuration (has newlines)
        error_text = safe_ascii(error_msg)
        if "\n" in error_text:
            # Multi-line message (configuration), render line by line
            lines = error_text.split("\n")
            for line in lines:
                if line.strip():
                    draw.text((0, y), line.strip(), font=font_line, fill=fg_color)
                    y += 15
                    if y >= h - 5:
                        break
        else:
            # Single-line error message, wrap if needed
            draw.text((0, y), "Error:", font=font_line, fill=fg_color)
            y += 15
            # Split long error messages into multiple lines
            words = error_text.split()
            line = ""
            for word in words:
                test_line = line + word + " " if line else word + " "
                if len(test_line) > 30:  # Approximate chars per line
                    if line:
                        draw.text((0, y), line.strip(), font=font_line, fill=fg_color)
                        y += 15
                        if y >= h - 5:
                            break
                    line = word + " "
                else:
                    line = test_line
            if line and y < h - 5:
                draw.text((0, y), line.strip(), font=font_line, fill=fg_color)
    elif departures:
        # Check if 2-row layout is enabled (works for both portrait and landscape)
        use_2row_layout = (DEPARTURE_LAYOUT == "2row")
        
        # Update global scroll offset for all destinations (LCD, or e-ink with partial refresh)
        # All destinations scroll together at the same speed
        scroll_needs_update = ((DISPLAY_TYPE == "lcd" and DESTINATION_SCROLL) or 
                              (DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and DESTINATION_SCROLL))
        if scroll_needs_update:
            with _DESTINATION_SCROLL_LOCK:
                # Update global scroll offset based on speed factor
                # Base speed is 2 pixels per frame, multiplied by speed factor
                base_speed = 2.0
                scroll_delta = base_speed * SCROLL_SPEED_FACTOR
                global _DESTINATION_SCROLL_OFFSET
                _DESTINATION_SCROLL_OFFSET -= scroll_delta
                # Reset offset when it gets too negative (prevents overflow)
                # This will cause all destinations to restart scrolling from the right
                if _DESTINATION_SCROLL_OFFSET < -2000:
                    _DESTINATION_SCROLL_OFFSET = 0
        
        if _is_portrait_orientation():
            # Portrait orientation (left/right)
            
            if use_2row_layout:
                # Two-row layout (works for both eInk and LCD displays):
                # Row 1: [LineNumber|left] [Departure Time|right, with Delay below time in smaller font]
                # Row 2: [Destination|full width, left aligned]
                y = 14
                row_height = max(16, line_height + 2)  # Space for two rows per connection
                displayed_departures = departures[:MAX_DEPARTURES]
                
                for idx, entry in enumerate(displayed_departures):
                    line_num = format_line_number(entry).strip()
                    time_str = entry["stop"]["departure"][11:16]
                    delay_str = _format_delay_suffix(entry, for_terminal=False)
                    dest_raw = entry.get("to", "")
                    dest = safe_ascii(clean_destination_name(dest_raw))
                    
                    # Extract line color and use as background (LCD only, skip for eink)
                    line_color_rgb = _extract_line_color(entry) if DISPLAY_TYPE == "lcd" else None
                    row_bottom = y + (row_height * 2) + 2  # Both rows plus spacing
                    
                    if line_color_rgb:
                        # Draw background rectangle with line color (LCD only)
                        bg_color = line_color_rgb
                        
                        # Draw background for both rows
                        draw.rectangle([(0, y), (w, row_bottom)], fill=bg_color)
                        
                        # Adjust text color for readability on colored background
                        # Use white text if background is dark, black if light
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        text_color = (0, 0, 0) if luminance > 128 else (255, 255, 255)
                    else:
                        # No color available (eink or no color data), use default
                        text_color = fg_color
                    
                    # Row 1: LineNumber (left) and Departure time + Delay (right)
                    # For LCD displays, draw line number with its color if available
                    if DISPLAY_TYPE == "lcd" and line_color_rgb:
                        print(f"Debug DRAW: Drawing rectangle for line {line_num} with color {line_color_rgb}, image mode: {image.mode}")
                        # Draw line number with colored background
                        try:
                            # Get the bounding box of the text at its actual position
                            bbox = draw.textbbox((4, y), line_num, font=font_line_bold)
                            # Add small padding around the text
                            rect_x1 = bbox[0] - 2
                            rect_y1 = bbox[1] - 1
                            rect_x2 = bbox[2] + 2
                            rect_y2 = bbox[3] + 1
                        except Exception:
                            # Fallback if textbbox fails
                            rect_x1 = 2
                            rect_y1 = y - 1
                            rect_x2 = 4 + len(line_num) * 8 + 2
                            rect_y2 = y + row_height + 1
                        
                        # Draw colored rectangle behind line number
                        draw.rectangle([(rect_x1, rect_y1), (rect_x2, rect_y2)], fill=line_color_rgb)
                        print(f"Debug DRAW: Rectangle drawn at ({rect_x1}, {rect_y1}) to ({rect_x2}, {rect_y2})")
                        
                        # Determine text color based on background luminance
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        line_num_text_color = (255, 255, 255) if luminance < 128 else (0, 0, 0)
                        draw.text((4, y), line_num, font=font_line_bold, fill=line_num_text_color)
                    else:
                        # eInk or no color: use default text color
                        draw.text((4, y), line_num, font=font_line_bold, fill=text_color)
                    
                    # Measure time width for right alignment
                    try:
                        bbox_time = draw.textbbox((0, 0), time_str, font=font_line)
                        time_w = bbox_time[2] - bbox_time[0]
                    except Exception:
                        time_w = len(time_str) * 6
                    
                    # Draw time (right-aligned)
                    draw.text((w - time_w - 4, y), time_str, font=font_line, fill=text_color)
                    
                    # Draw delay below the time with smaller font (right-aligned)
                    if delay_str:
                        try:
                            bbox_delay = draw.textbbox((0, 0), delay_str, font=font_delay)
                            delay_w = bbox_delay[2] - bbox_delay[0]
                        except Exception:
                            delay_w = len(delay_str) * 5  # Smaller font = smaller char width
                        # Position delay below the time, right-aligned
                        # Get time text height to position delay appropriately
                        try:
                            bbox_time_height = draw.textbbox((0, 0), time_str, font=font_line)
                            time_h = bbox_time_height[3] - bbox_time_height[1]
                        except Exception:
                            time_h = 12  # Fallback height
                        delay_y = y + time_h + 4  # Position lower below the time text (2-row layout)
                        draw.text((w - delay_w - 4, delay_y), delay_str, font=font_delay, fill=text_color)
                    
                    y += row_height
                    
                    # Row 2: Destination (full width, left aligned)
                    # Check if scrolling is enabled (LCD + destination_scroll, or e-ink with partial refresh + destination_scroll)
                    scroll_enabled = ((DISPLAY_TYPE == "lcd" and DESTINATION_SCROLL) or 
                                     (DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and DESTINATION_SCROLL))
                    
                    if scroll_enabled:
                        # Measure destination text width
                        try:
                            bbox = draw.textbbox((0, 0), dest, font=font_line)
                            dest_w = bbox[2] - bbox[0]
                        except Exception:
                            dest_w = len(dest) * 6
                        
                        available_width = w - 8  # Full width minus margins
                        
                        # Scroll if destination is wider than available space, or if force_scroll is enabled
                        if dest_w > available_width or FORCE_SCROLL:
                            # Use global scroll offset for synchronized scrolling
                            # All destinations use the same offset, so they scroll at the same speed
                            with _DESTINATION_SCROLL_LOCK:
                                scroll_x = _DESTINATION_SCROLL_OFFSET + available_width
                                # Wrap around when this destination's text is fully off-screen to the left
                                # Each destination wraps independently based on its text width
                                wrap_cycle = dest_w + available_width
                                if scroll_x < -dest_w:
                                    # Wrap to start position
                                    scroll_x = scroll_x % wrap_cycle
                                    if scroll_x < -dest_w:
                                        scroll_x += wrap_cycle
                            
                            # Draw destination at scroll position
                            draw.text((4 + scroll_x, y), dest, font=font_line, fill=text_color)
                        else:
                            # Text fits, no scrolling needed
                            draw.text((4, y), dest, font=font_line, fill=text_color)
                    else:
                        # No scrolling - show full destination
                        draw.text((4, y), dest, font=font_line, fill=text_color)
                    
                    y += row_height + 2  # Extra spacing between connections
                    if y >= h - 10:
                        break
            else:
                # Original single-row layout (1row mode)
                y = 14
                for entry in departures[:MAX_DEPARTURES]:
                    line_num = format_line_number(entry).strip()
                    time_str = entry["stop"]["departure"][11:16]
                    delay_str = _format_delay_suffix(entry, for_terminal=False)
                    dest_raw = entry.get("to", "")
                    dest = safe_ascii(clean_destination_name(dest_raw))

                    # Extract line color and use as background (LCD only, skip for eink)
                    line_color_rgb = _extract_line_color(entry) if DISPLAY_TYPE == "lcd" else None
                    # Increase row height to accommodate delay below time
                    row_height_1row = max(22, line_height + 8) if delay_str else max(18, line_height + 4)
                    row_bottom = y + row_height_1row
                    
                    if line_color_rgb:
                        # LCD only: draw background rectangle with line color
                        bg_color = line_color_rgb
                        draw.rectangle([(0, y), (w, row_bottom)], fill=bg_color)
                        
                        # Adjust text color for readability on colored background
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        text_color = (0, 0, 0) if luminance > 128 else (255, 255, 255)
                    else:
                        # No color available (eink or no color data), use default
                        text_color = fg_color

                    # Measure time width for right alignment
                    try:
                        bbox_time = draw.textbbox((0, 0), time_str, font=font_line)
                        time_w = bbox_time[2] - bbox_time[0]
                    except Exception:
                        time_w = len(time_str) * 6

                    # Measure delay width
                    delay_w = 0
                    if delay_str:
                        try:
                            bbox_delay = draw.textbbox((0, 0), delay_str, font=font_delay)
                            delay_w = bbox_delay[2] - bbox_delay[0]
                        except Exception:
                            delay_w = len(delay_str) * 5
                    
                    time_delay_width = time_w + delay_w
                    time_x = max(40, w - time_w - 4)  # Right edge of time

                    # For LCD displays, draw line number with its color if available
                    if DISPLAY_TYPE == "lcd" and line_color_rgb:
                        # Draw line number with colored background
                        try:
                            bbox = draw.textbbox((4, y), line_num, font=font_line_bold)
                            line_num_w = bbox[2] - bbox[0]
                            line_num_h = bbox[3] - bbox[1]
                        except Exception:
                            line_num_w = len(line_num) * 8
                            line_num_h = row_height_1row
                        
                        # Draw colored rectangle behind line number
                        draw.rectangle([(2, y - 1), (6 + line_num_w, y + line_num_h + 1)], fill=line_color_rgb)
                        
                        # Determine text color based on background luminance
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        line_num_text_color = (255, 255, 255) if luminance < 128 else (0, 0, 0)
                        draw.text((4, y), line_num, font=font_line_bold, fill=line_num_text_color)
                    else:
                        # eInk or no color: use default text color
                        draw.text((4, y), line_num, font=font_line_bold, fill=text_color)
                    
                    # Calculate line number end position
                    try:
                        bbox_line = draw.textbbox((4, y), line_num, font=font_line_bold)
                        line_num_w = bbox_line[2] - bbox_line[0]
                    except Exception:
                        line_num_w = len(line_num) * 8
                    line_num_end = 4 + line_num_w + 4  # Line number end + spacing
                    dest_x = line_num_end  # Destination starts after line number
                    
                    # Check if scrolling is enabled (LCD + destination_scroll, or e-ink with partial refresh + destination_scroll)
                    scroll_enabled = ((DISPLAY_TYPE == "lcd" and DESTINATION_SCROLL) or 
                                     (DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and DESTINATION_SCROLL))
                    
                    # Draw destination with scrolling support (for LCD in portrait 1row mode)
                    if scroll_enabled:
                        # Measure destination text width
                        try:
                            bbox = draw.textbbox((0, 0), dest, font=font_line)
                            dest_w = bbox[2] - bbox[0]
                        except Exception:
                            dest_w = len(dest) * 6
                        
                        # Calculate available width between line number and time/delay
                        available_width = time_x - dest_x - time_delay_width - 5
                        
                        # Scroll if destination is wider than available space, or if force_scroll is enabled
                        if dest_w > available_width or FORCE_SCROLL:
                            # Use global scroll offset for synchronized scrolling (same pattern as 2row mode)
                            with _DESTINATION_SCROLL_LOCK:
                                scroll_x = _DESTINATION_SCROLL_OFFSET + available_width
                                # Wrap around when this destination's text is fully off-screen to the left
                                wrap_cycle = dest_w + available_width
                                if scroll_x < -dest_w:
                                    # Wrap to start position
                                    scroll_x = scroll_x % wrap_cycle
                                    if scroll_x < -dest_w:
                                        scroll_x += wrap_cycle
                            
                            # Draw destination at scroll position
                            draw.text((dest_x + scroll_x, y), dest, font=font_line, fill=text_color)
                        else:
                            # Text fits, no scrolling needed
                            draw.text((dest_x, y), dest, font=font_line, fill=text_color)
                    else:
                        # No scrolling - truncate if needed
                        dest_max_width = time_x - dest_x - time_delay_width - 5
                        dest_max_chars = max(1, int(dest_max_width / 6) - 2)
                        if len(dest) > dest_max_chars:
                            dest = dest[:dest_max_chars - 3] + "..."
                        draw.text((dest_x, y), dest, font=font_line, fill=text_color)
                    
                    # Draw time (right-aligned)
                    draw.text((time_x, y), time_str, font=font_line, fill=text_color)
                    
                    # Draw delay below the time with smaller font (right-aligned)
                    if delay_str:
                        # Position delay below the time, right-aligned (closer to time for 1-row layout)
                        # Get time text height to position delay closer to the time
                        try:
                            bbox_time_height = draw.textbbox((0, 0), time_str, font=font_line)
                            time_h = bbox_time_height[3] - bbox_time_height[1]
                        except Exception:
                            time_h = 12  # Fallback height
                        delay_y = y + time_h + 1  # Position closer to the time text (1-row layout)
                        draw.text((max(40, w - delay_w - 4), delay_y), delay_str, font=font_delay, fill=text_color)
                    
                    y += row_height_1row
                    if y >= h - 10:
                        break
        else:
            # Landscape orientation (bottom/top)
            if use_2row_layout:
                # Two-row layout for landscape orientation:
                # Row 1: [LineNumber|left] [Departure Time + Delay|right]
                # Row 2: [Destination|full width, left aligned]
                row_height = max(16, line_height + 2)  # Space for two rows per connection
                displayed_departures = departures[:MAX_DEPARTURES]
                
                for idx, entry in enumerate(displayed_departures):
                    line_num = format_line_number(entry).strip()
                    time_str = entry["stop"]["departure"][11:16]
                    delay_str = _format_delay_suffix(entry, for_terminal=False)
                    dest_raw = entry.get("to", "")
                    dest = safe_ascii(clean_destination_name(dest_raw))
                    
                    # Extract line color and use as background (LCD only, skip for eink)
                    line_color_rgb = _extract_line_color(entry) if DISPLAY_TYPE == "lcd" else None
                    row_bottom = y + (row_height * 2) + 2  # Both rows plus spacing
                    
                    if line_color_rgb:
                        # LCD only: draw background rectangle with line color
                        bg_color = line_color_rgb
                        draw.rectangle([(0, y), (w, row_bottom)], fill=bg_color)
                        
                        # Adjust text color for readability on colored background
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        text_color = (0, 0, 0) if luminance > 128 else (255, 255, 255)
                    else:
                        # No color available (eink or no color data), use default
                        text_color = fg_color
                    
                    # Row 1: LineNumber (left) and Departure time + Delay (right)
                    # For LCD displays, draw line number with its color if available
                    if DISPLAY_TYPE == "lcd" and line_color_rgb:
                        # Draw line number with colored background
                        try:
                            # Get the bounding box of the text at its actual position
                            bbox = draw.textbbox((0, y), line_num, font=font_line_bold)
                            # Add small padding around the text
                            rect_x1 = bbox[0] - 2
                            rect_y1 = bbox[1] - 1
                            rect_x2 = bbox[2] + 2
                            rect_y2 = bbox[3] + 1
                        except Exception:
                            # Fallback if textbbox fails
                            rect_x1 = 0
                            rect_y1 = y - 1
                            rect_x2 = len(line_num) * 8 + 2
                            rect_y2 = y + row_height + 1
                        
                        # Draw colored rectangle behind line number
                        draw.rectangle([(rect_x1, rect_y1), (rect_x2, rect_y2)], fill=line_color_rgb)
                        
                        # Determine text color based on background luminance
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        line_num_text_color = (255, 255, 255) if luminance < 128 else (0, 0, 0)
                        draw.text((0, y), line_num, font=font_line_bold, fill=line_num_text_color)
                    else:
                        # eInk or no color: use default text color
                        draw.text((0, y), line_num, font=font_line_bold, fill=text_color)
                    
                    # Build right side: time + delay (if present)
                    right_text = time_str
                    if delay_str:
                        right_text = time_str + " " + delay_str
                    
                    # Measure right side text width for right alignment
                    try:
                        # Measure time with regular font
                        bbox_time = draw.textbbox((0, 0), time_str, font=font_line)
                        time_w = bbox_time[2] - bbox_time[0]
                        # Measure delay with smaller font if present
                        delay_w = 0
                        if delay_str:
                            bbox_delay = draw.textbbox((0, 0), " " + delay_str, font=font_delay)
                            delay_w = bbox_delay[2] - bbox_delay[0]
                        total_w = time_w + delay_w
                    except Exception:
                        time_w = len(time_str) * 6
                        delay_w = (len(" " + delay_str) * 5) if delay_str else 0  # Smaller font = smaller char width
                        total_w = time_w + delay_w
                    
                    # Draw time
                    draw.text((w - total_w - 2, y), time_str, font=font_line, fill=text_color)
                    # Draw delay with smaller font if present
                    if delay_str:
                        draw.text((w - delay_w - 2, y), " " + delay_str, font=font_delay, fill=text_color)
                    
                    y += row_height
                    
                    # Row 2: Destination (full width, left aligned)
                    # Check if scrolling is enabled (LCD + destination_scroll, or e-ink with partial refresh + destination_scroll)
                    scroll_enabled = ((DISPLAY_TYPE == "lcd" and DESTINATION_SCROLL) or 
                                     (DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and DESTINATION_SCROLL))
                    
                    if scroll_enabled:
                        # Measure destination text width
                        try:
                            bbox = draw.textbbox((0, 0), dest, font=font_line)
                            dest_w = bbox[2] - bbox[0]
                        except Exception:
                            dest_w = len(dest) * 6
                        
                        available_width = w - 4  # Full width minus margins
                        
                        # Scroll if destination is wider than available space, or if force_scroll is enabled
                        if dest_w > available_width or FORCE_SCROLL:
                            # Use global scroll offset for synchronized scrolling
                            # All destinations use the same offset, so they scroll at the same speed
                            with _DESTINATION_SCROLL_LOCK:
                                scroll_x = _DESTINATION_SCROLL_OFFSET + available_width
                                # Wrap around when this destination's text is fully off-screen to the left
                                wrap_cycle = dest_w + available_width
                                while scroll_x < -dest_w:
                                    # Wrap to start position (text fully off-screen to the right)
                                    scroll_x += wrap_cycle
                            
                            # Draw destination at scroll position
                            draw.text((0 + scroll_x, y), dest, font=font_line, fill=text_color)
                        else:
                            # Text fits, no scrolling needed
                            draw.text((0, y), dest, font=font_line, fill=text_color)
                    else:
                        # No scrolling - show full destination
                        draw.text((0, y), dest, font=font_line, fill=text_color)
                    
                    y += row_height + 2  # Extra spacing between connections
                    if y >= h - 5:
                        break
            else:
                # Original single-row layout for landscape (1row mode)
                # Clear the departure area first
                departure_area_top = y
                departure_area_bottom = h - 5
                draw.rectangle([(0, departure_area_top), (w, departure_area_bottom)], fill=bg_color)
                
                # Calculate dynamic line spacing based on available space
                num_to_show = min(len(departures), MAX_DEPARTURES)
                available_space = h - y - 5  # Leave 5px bottom margin
                if num_to_show > 0:
                    line_spacing = max(available_space // num_to_show, 15)  # Minimum 15px spacing
                else:
                    line_spacing = 20  # Default spacing
                
                # Fixed positions for alignment
                # Estimate character width (monospaced font ~6-7px per char)
                char_width = 7  # Conservative estimate
                line_num_x = 0
                dest_x = 5 * char_width  # After 3-character line number + 2 char spaces
                # Right edge for time/delay (will be calculated per line based on actual delay)
                time_x = w - 5  # 5px margin from right edge
                
                for entry in departures[:MAX_DEPARTURES]:
                    line_num = format_line_number(entry)  # Always 3 chars, aligned
                    dest_raw = entry["to"]
                    dest = safe_ascii(clean_destination_name(dest_raw))  # Clean and convert to ASCII
                    time_str = entry["stop"]["departure"][11:16]  # HH:MM
                    
                    # Extract line color and use as background (LCD only, skip for eink)
                    line_color_rgb = _extract_line_color(entry) if DISPLAY_TYPE == "lcd" else None
                    row_bottom = y + line_spacing
                    
                    if line_color_rgb:
                        # LCD only: draw background rectangle with line color
                        bg_color_row = line_color_rgb
                        draw.rectangle([(0, y), (w, row_bottom)], fill=bg_color_row)
                        
                        # Adjust text color for readability on colored background
                        luminance = 0.299 * line_color_rgb[0] + 0.587 * line_color_rgb[1] + 0.114 * line_color_rgb[2]
                        text_color = (0, 0, 0) if luminance > 128 else (255, 255, 255)
                    else:
                        # No color available (eink or no color data), use default
                        text_color = fg_color
                    
                    # Delay suffix (minutes)
                    delay_str = _format_delay_suffix(entry, for_terminal=False)
                    
                    # Measure line number width to prevent destination overlap
                    try:
                        bbox = draw.textbbox((0, 0), line_num, font=font_line)
                        line_num_width = bbox[2] - bbox[0]
                    except Exception:
                        line_num_width = 3 * char_width  # Line number is always 3 chars
                    
                    # Measure time + delay widths
                    try:
                        bbox = draw.textbbox((0, 0), time_str, font=font_line)
                        time_width = bbox[2] - bbox[0]
                    except Exception:
                        time_width = 5 * char_width
                    
                    delay_width = 0
                    if delay_str:
                        try:
                            bbox = draw.textbbox((0, 0), f" {delay_str}", font=font_line_bold)
                            delay_width = bbox[2] - bbox[0]
                        except Exception:
                            delay_width = (1 + len(delay_str)) * char_width
                    
                    time_delay_width = time_width + delay_width
                    
                    # Check if scrolling is enabled (LCD + destination_scroll, or e-ink with partial refresh + destination_scroll)
                    scroll_enabled = ((DISPLAY_TYPE == "lcd" and DESTINATION_SCROLL) or 
                                     (DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and DESTINATION_SCROLL))
                    
                    if scroll_enabled:
                        # Measure destination text width
                        try:
                            bbox = draw.textbbox((0, 0), dest, font=font_line)
                            dest_w = bbox[2] - bbox[0]
                        except Exception:
                            dest_w = len(dest) * char_width
                        
                        # Calculate available width between line number and time/delay
                        # Leave some spacing after line number (2 char widths)
                        line_num_end = line_num_width + (2 * char_width)
                        available_width = time_x - line_num_end - time_delay_width - 5
                        
                        # Scroll if destination is wider than available space, or if force_scroll is enabled
                        if dest_w > available_width or FORCE_SCROLL:
                            # Use global scroll offset for synchronized scrolling (same pattern as 2row mode)
                            with _DESTINATION_SCROLL_LOCK:
                                scroll_x = _DESTINATION_SCROLL_OFFSET + available_width
                                # Wrap around when this destination's text is fully off-screen to the left
                                wrap_cycle = dest_w + available_width
                                if scroll_x < -dest_w:
                                    # Wrap to start position
                                    scroll_x = scroll_x % wrap_cycle
                                    if scroll_x < -dest_w:
                                        scroll_x += wrap_cycle
                            
                            # Draw: line, destination (scrolled), time, delay
                            draw.text((line_num_x, y), line_num, font=font_line, fill=text_color)
                            draw.text((dest_x + scroll_x, y), dest, font=font_line, fill=text_color)
                            
                            time_draw_x = time_x - time_delay_width
                            draw.text((time_draw_x, y), time_str, font=font_line, fill=text_color)
                            if delay_str:
                                delay_draw_x = time_draw_x + time_width
                                draw.text((delay_draw_x, y), f" {delay_str}", font=font_line_bold, fill=text_color)
                        else:
                            # Text fits, no scrolling needed
                            # Draw: line, destination, time, delay
                            draw.text((line_num_x, y), line_num, font=font_line, fill=text_color)
                            draw.text((dest_x, y), dest, font=font_line, fill=text_color)
                            
                            time_draw_x = time_x - time_delay_width
                            draw.text((time_draw_x, y), time_str, font=font_line, fill=text_color)
                            if delay_str:
                                delay_draw_x = time_draw_x + time_width
                                draw.text((delay_draw_x, y), f" {delay_str}", font=font_line_bold, fill=text_color)
                    else:
                        # No scrolling - use truncation as before
                        dest_max_width = time_x - dest_x - time_delay_width - 5
                        dest_max_chars = max(1, int(dest_max_width / char_width) - 2)
                        if len(dest) > dest_max_chars:
                            truncate_to = max(1, dest_max_chars - 3)
                            dest = dest[:truncate_to] + "..."
                        
                        # Draw: line, destination, time, delay
                        draw.text((line_num_x, y), line_num, font=font_line, fill=text_color)
                        draw.text((dest_x, y), dest, font=font_line, fill=text_color)
                        
                        time_draw_x = time_x - time_delay_width
                        draw.text((time_draw_x, y), time_str, font=font_line, fill=text_color)
                        if delay_str:
                            delay_draw_x = time_draw_x + time_width
                            draw.text((delay_draw_x, y), f" {delay_str}", font=font_line_bold, fill=text_color)
                    
                    y += line_spacing
            # end not portrait
    else:
        # No departures found
        draw.text((0, y), "No departures", font=font_line, fill=fg_color)
        y += 15
        draw.text((0, y), "available", font=font_line, fill=fg_color)

    # Map viewer-oriented canvas to panel coordinates
    image = _apply_display_orientation(image)

    # Debug: log what we're displaying
    current_time = get_local_time_str("%H:%M:%S")
    debug_line = ""
    debug_status = ""
    if departures:
        first_dep = departures[0]
        debug_line = f"{format_line_number(first_dep)} -> {safe_ascii(first_dep['to'])}"
        debug_status = f"{len(departures)} departures"
        print(f"[{current_time}] Updating display: {debug_status}, first: {debug_line}")
    else:
        debug_status = (safe_ascii(str(error_msg)) if error_msg else "No departures")
        print(f"[{current_time}] Updating display: {debug_status}")

    # Determine refresh type based on state and refresh mode
    has_error = error_msg is not None
    use_partial = (USE_PARTIAL_REFRESH and
                   (not is_first_successful) and
                   (not has_error) and
                   last_was_successful)
    
    # Determine if we should use burst mode
    use_burst = (REFRESH_MODE == "burst" and use_partial)
    
    if use_burst:
        print("Using burst refresh (5x partial)")
    elif use_partial:
        print("Using partial refresh")
    else:
        reason = []
        if is_first_successful:
            reason.append("first successful fetch")
        if has_error:
            reason.append("error message")
        if not last_was_successful and not has_error:
            reason.append("switching from error to success")
        if not USE_PARTIAL_REFRESH:
            reason.append("partial/burst refresh disabled")
        if reason:
            print(f"Using full refresh: {', '.join(reason)}")

    display.show_pil(image, partial=use_partial, burst=use_burst, debug_line=debug_line, debug_status=debug_status, inverted=INVERTED)

# --------------------------
# WIFI MANAGEMENT
# --------------------------
import subprocess

def _get_wlan0_ip() -> str:
    """Return the first non-loopback IPv4 address on wlan0, or empty string."""
    ip = _read_first_ipv4_for_interface("wlan0")
    if ip and not ip.startswith("127."):
        return ip
    # Fallback: nmcli (NetworkManager)
    try:
        r = subprocess.run(
            ["nmcli", "-g", "IP4.ADDRESS", "device", "show", "wlan0"],
            capture_output=True, text=True, timeout=3,
        )
        if r.returncode == 0:
            for line in r.stdout.strip().splitlines():
                addr = line.split("/")[0].strip()
                if addr and not addr.startswith("127."):
                    return addr
    except Exception:
        pass
    return ""


def get_wifi_status():
    """Get current WiFi connection status"""
    try:
        # Try nmcli first (NetworkManager — standard on Raspberry Pi OS Bookworm).
        # wpa_cli reports state/SSID but not the IP when NM owns DHCP.
        result = subprocess.run(
            ["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            for line in result.stdout.strip().splitlines():
                parts = line.split(":")
                if len(parts) >= 2 and parts[0] == "yes":
                    ssid = parts[1]
                    signal = parts[2] if len(parts) > 2 else ""
                    ip = _get_wlan0_ip()
                    return {
                        "connected": bool(ssid),
                        "ssid": ssid,
                        "ip": ip,
                        "signal": signal,
                        "method": "nmcli",
                    }
    except (subprocess.TimeoutExpired, FileNotFoundError, subprocess.SubprocessError):
        pass

    try:
        # Fallback: wpa_cli (wpa_supplicant managed systems)
        result = subprocess.run(['wpa_cli', '-i', 'wlan0', 'status'],
                              capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            status = {}
            for line in result.stdout.strip().split('\n'):
                if '=' in line:
                    key, value = line.split('=', 1)
                    status[key] = value
            connected = status.get('wpa_state') == 'COMPLETED'
            ip = status.get('ip_address', '')
            # wpa_cli doesn't report IP when NM handles DHCP — fall back to interface query
            if connected and not ip:
                ip = _get_wlan0_ip()
            return {
                "connected": connected,
                "ssid": status.get('ssid', ''),
                "ip": ip,
                "signal": status.get('signal', ''),
                "method": "wpa_cli"
            }
    except (subprocess.TimeoutExpired, FileNotFoundError, subprocess.SubprocessError):
        pass

    # Fallback: iwconfig
    try:
        result = subprocess.run(['iwconfig', 'wlan0'],
                              capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            output = result.stdout
            ssid = ''
            signal = ''
            if 'ESSID:' in output:
                ssid = output.split('ESSID:')[1].split()[0].strip('"')
            if 'Signal level=' in output:
                signal = output.split('Signal level=')[1].split()[0]
            ip = _get_wlan0_ip() if ssid else ''
            return {
                "connected": bool(ssid),
                "ssid": ssid,
                "ip": ip,
                "signal": signal,
                "method": "iwconfig"
            }
    except (subprocess.TimeoutExpired, FileNotFoundError, subprocess.SubprocessError):
        pass

    return {
        "connected": False,
        "ssid": "",
        "ip": "",
        "signal": "",
        "method": "unknown",
        "error": "Could not determine WiFi status"
    }

def scan_wifi_networks():
    """Scan for available WiFi networks"""
    
    # Check if we're in Access Point mode
    # When in AP mode, the WiFi interface is bound to hostapd and cannot scan
    if is_access_point_mode_active():
        return {
            "error": "Cannot scan for WiFi networks while in Access Point mode. "
                    "The WiFi interface is currently hosting the access point. "
                    "To scan for networks, you need to either: "
                    "1) Connect to a known WiFi network (if available), or "
                    "2) Use a second WiFi adapter (USB WiFi dongle) for scanning."
        }
    
    networks = []
    
    # Try using iwlist (most reliable on Raspberry Pi)
    # First, try to find the WiFi interface name
    wifi_interface = None
    try:
        # Try common interface names
        for interface in ['wlan0', 'wlan1', 'wlp2s0', 'wlp3s0']:
            result = subprocess.run(['ip', 'link', 'show', interface], 
                                  capture_output=True, text=True, timeout=2)
            if result.returncode == 0:
                wifi_interface = interface
                break
    except Exception:
        pass
    
    # Default to wlan0 if we couldn't detect
    if not wifi_interface:
        wifi_interface = 'wlan0'
    
    try:
        result = subprocess.run(['sudo', 'iwlist', wifi_interface, 'scan'], 
                              capture_output=True, text=True, timeout=15)
        if result.returncode == 0:
            current_cell = {}
            for line in result.stdout.split('\n'):
                line = line.strip()
                if 'Cell' in line and 'Address:' in line:
                    if current_cell and 'ssid' in current_cell:
                        networks.append(current_cell)
                    current_cell = {}
                elif 'ESSID:' in line:
                    essid = line.split('ESSID:')[1].strip().strip('"')
                    if essid:  # Only add networks with names
                        current_cell['ssid'] = essid
                elif 'Encryption key:' in line:
                    current_cell['encrypted'] = 'on' in line.lower()
                elif 'Quality=' in line:
                    # Extract signal strength
                    if 'Signal level=' in line:
                        signal = line.split('Signal level=')[1].split()[0]
                        try:
                            # Convert to percentage (usually -100 to 0 dBm)
                            dbm = int(signal)
                            quality = max(0, min(100, 2 * (dbm + 100)))
                            current_cell['signal'] = quality
                        except:
                            current_cell['signal'] = signal
            
            if current_cell and 'ssid' in current_cell:
                networks.append(current_cell)
            
            # Remove duplicates and sort by signal strength
            seen = set()
            unique_networks = []
            for net in networks:
                if net.get('ssid') and net['ssid'] not in seen:
                    seen.add(net['ssid'])
                    unique_networks.append(net)
            
            # Sort by signal strength (highest first)
            unique_networks.sort(key=lambda x: x.get('signal', 0), reverse=True)
            return unique_networks
        else:
            # iwlist failed, try nmcli as fallback (doesn't require sudo)
            try:
                result_nm = subprocess.run(['nmcli', '-t', '-f', 'SSID,SIGNAL,SECURITY', 'device', 'wifi', 'list'], 
                                          capture_output=True, text=True, timeout=10)
                if result_nm.returncode == 0 and result_nm.stdout.strip():
                    networks = []
                    for line in result_nm.stdout.strip().split('\n'):
                        if line:
                            parts = line.split(':')
                            if len(parts) >= 2:
                                ssid = parts[0]
                                if ssid:  # Skip empty SSIDs
                                    network = {'ssid': ssid}
                                    if len(parts) >= 2:
                                        try:
                                            network['signal'] = int(parts[1])
                                        except:
                                            pass
                                    if len(parts) >= 3:
                                        network['encrypted'] = parts[2] != '' and 'WPA' in parts[2] or 'WEP' in parts[2]
                                    networks.append(network)
                    if networks:
                        networks.sort(key=lambda x: x.get('signal', 0), reverse=True)
                        return networks
            except (FileNotFoundError, subprocess.SubprocessError):
                pass
            
            # If nmcli also failed, provide better error message
            error_msg = result.stderr.strip() if result.stderr else result.stdout.strip() or "Unknown error"
            if "Operation not permitted" in error_msg or "Permission denied" in error_msg or "sudo" in error_msg.lower():
                return {"error": "Permission denied. Configure passwordless sudo: sudo visudo, then add: pi ALL=(ALL) NOPASSWD: /sbin/iwlist"}
            elif "No such device" in error_msg or "Device or resource busy" in error_msg:
                return {"error": f"WiFi interface {wifi_interface} not available or busy. Make sure WiFi is enabled."}
            return {"error": f"Scan failed: {error_msg}"}
    except subprocess.TimeoutExpired:
        return {"error": "Scan timed out. This may take up to 15 seconds."}
    except FileNotFoundError:
        return {"error": "iwlist command not found. Install wireless-tools: sudo apt-get install wireless-tools"}
    except subprocess.SubprocessError as e:
        return {"error": f"Scan failed: {str(e)}"}
    except Exception as e:
        return {"error": f"Unexpected error: {str(e)}"}
    
    return {"error": "Could not scan for networks. Please check WiFi interface and permissions."}

def get_service_status(service_name):
    """Get the status of a systemd service"""
    try:
        # Get service status
        result = subprocess.run(['sudo', '-n', 'systemctl', 'is-active', service_name],
                              capture_output=True, text=True, timeout=5)
        is_active = result.stdout.strip() == 'active'
        
        # Get more detailed status
        result = subprocess.run(['sudo', '-n', 'systemctl', 'status', service_name, '--no-pager'],
                              capture_output=True, text=True, timeout=5)
        status_output = result.stdout
        
        # Parse status information
        status = {
            "name": service_name,
            "active": is_active,
            "status": "running" if is_active else "stopped",
            "enabled": False,
            "uptime": "",
            "memory": "",
            "cpu": ""
        }
        
        # Check if enabled
        result = subprocess.run(['sudo', '-n', 'systemctl', 'is-enabled', service_name],
                              capture_output=True, text=True, timeout=5)
        status["enabled"] = result.stdout.strip() == 'enabled'
        
        # Parse additional info from status output
        for line in status_output.split('\n'):
            if 'Active:' in line:
                # Extract uptime/duration if available
                if 'since' in line:
                    parts = line.split('since')
                    if len(parts) > 1:
                        status["uptime"] = parts[1].strip().split(';')[0]
            elif 'Memory:' in line:
                status["memory"] = line.split('Memory:')[1].strip().split()[0] if 'Memory:' in line else ""
            elif 'CPU:' in line:
                status["cpu"] = line.split('CPU:')[1].strip().split()[0] if 'CPU:' in line else ""
        
        return status
    except subprocess.TimeoutExpired:
        return {"name": service_name, "active": False, "status": "timeout", "error": "Command timed out"}
    except Exception as e:
        return {"name": service_name, "active": False, "status": "error", "error": str(e)}

def control_service(service_name, action):
    """Control a systemd service (start, stop, restart)"""
    if action not in ['start', 'stop', 'restart']:
        return {"success": False, "error": f"Invalid action: {action}"}
    
    try:
        # Execute the systemctl command
        result = subprocess.run(['sudo', '-n', 'systemctl', action, service_name],
                              capture_output=True, text=True, timeout=10)
        
        if result.returncode == 0:
            # Wait a moment for the service to change state
            import time
            time.sleep(1)
            
            # Get updated status
            status = get_service_status(service_name)
            return {
                "success": True,
                "message": f"Service {service_name} {action}ed successfully",
                "status": status
            }
        else:
            error_msg = result.stderr.strip() if result.stderr else result.stdout.strip()
            return {"success": False, "error": error_msg or f"Failed to {action} service"}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Command timed out"}
    except Exception as e:
        return {"success": False, "error": str(e)}

def exit_ap_mode_if_active():
    """Exit Access Point mode if currently active.
    
    Returns True if AP mode was active and successfully exited, False otherwise.
    """
    if not is_access_point_mode_active():
        return False
    
    print("Device is in AP mode, exiting AP mode before connecting to WiFi...")
    
    try:
        import time
        
        # Stop AP services (hostapd and dnsmasq)
        print("Stopping hostapd and dnsmasq...")
        subprocess.run(['sudo', 'killall', 'hostapd'], capture_output=True, timeout=5)
        subprocess.run(['sudo', 'killall', 'dnsmasq'], capture_output=True, timeout=5)
        time.sleep(2)
        
        # Flush IP configuration on wlan0
        print("Flushing wlan0 IP configuration...")
        subprocess.run(['sudo', 'ip', 'addr', 'flush', 'dev', 'wlan0'], capture_output=True, timeout=5)
        subprocess.run(['sudo', 'ip', 'link', 'set', 'wlan0', 'down'], capture_output=True, timeout=5)
        time.sleep(1)
        
        # Check if NetworkManager is available
        nmcli_check = subprocess.run(['which', 'nmcli'], capture_output=True, timeout=2)
        
        if nmcli_check.returncode == 0:
            # Re-enable NetworkManager management of wlan0
            print("Re-enabling NetworkManager management...")
            subprocess.run(['sudo', 'nmcli', 'device', 'set', 'wlan0', 'managed', 'yes'], 
                         capture_output=True, timeout=10)
            subprocess.run(['sudo', 'nmcli', 'radio', 'wifi', 'off'], 
                         capture_output=True, timeout=5)
            time.sleep(2)
            subprocess.run(['sudo', 'nmcli', 'radio', 'wifi', 'on'], 
                         capture_output=True, timeout=5)
            time.sleep(3)
        else:
            # Restart wpa_supplicant and dhcpcd for wpa_supplicant-based systems
            print("Restarting wpa_supplicant and dhcpcd...")
            subprocess.run(['sudo', 'systemctl', 'start', 'dhcpcd'], 
                         capture_output=True, timeout=10)
            subprocess.run(['sudo', 'systemctl', 'start', 'wpa_supplicant'], 
                         capture_output=True, timeout=10)
            subprocess.run(['sudo', 'ip', 'link', 'set', 'wlan0', 'up'], 
                         capture_output=True, timeout=5)
            time.sleep(2)
        
        print("Successfully exited AP mode")
        return True
        
    except Exception as e:
        print(f"Warning: Error while exiting AP mode: {e}")
        return False

def _passphrase_to_psk(ssid: str, passphrase: str) -> str:
    """Derive the 64-hex WPA PSK from SSID + passphrase (PBKDF2-SHA1, 4096 rounds).

    Returns the value unchanged if it is already a 64-hex PSK or if it is empty.
    """
    if not passphrase:
        return passphrase
    if len(passphrase) == 64 and all(c in "0123456789abcdefABCDEF" for c in passphrase):
        return passphrase
    raw = hashlib.pbkdf2_hmac("sha1", passphrase.encode(), ssid.encode(), 4096, 32)
    return raw.hex()


def connect_to_wifi(ssid, password=None):
    """Connect to a WiFi network using wpa_supplicant or nmcli"""
    try:
        # First, exit AP mode if active (WiFi interface cannot connect while hosting AP)
        if exit_ap_mode_if_active():
            print("Exited AP mode, proceeding with WiFi connection...")

        # Hash the passphrase to PSK before storing so plaintext never lands on disk.
        psk = _passphrase_to_psk(ssid, password or "") if password else ""

        # Persist known WiFi immediately (so it survives reboot even if the
        # connection is still in progress / DHCP hasn't completed yet).
        try:
            global LAST_WIFI_SSID, LAST_WIFI_PASSWORD, KNOWN_WIFIS
            LAST_WIFI_SSID = str(ssid)
            LAST_WIFI_PASSWORD = psk
            # Update known_wifis
            now_iso = datetime.now().isoformat()
            entry = KNOWN_WIFIS.get(LAST_WIFI_SSID, {}) if isinstance(KNOWN_WIFIS, dict) else {}
            if not isinstance(entry, dict):
                entry = {}
            entry["password"] = psk
            entry["last_seen"] = now_iso
            entry["last_connected"] = now_iso
            if not isinstance(KNOWN_WIFIS, dict):
                KNOWN_WIFIS = {}
            KNOWN_WIFIS[LAST_WIFI_SSID] = entry
            save_config()
        except Exception as e:
            print(f"Warning: could not save last WiFi details: {e}")

        sudo_cmd = [] if os.geteuid() == 0 else ['sudo', '-n']

        # ── nmcli path (NetworkManager — standard on modern Raspberry Pi OS) ──
        nmcli_check = subprocess.run(['which', 'nmcli'], capture_output=True, timeout=2)
        if nmcli_check.returncode == 0:
            # Force a fresh scan so the SSID is visible after AP-mode exit or
            # when scan results are stale.  Ignore errors (best-effort).
            subprocess.run(
                ['nmcli', 'device', 'wifi', 'rescan', 'ifname', 'wlan0'],
                capture_output=True, timeout=10,
            )
            import time as _time
            _time.sleep(3)

            # Remove any stale connection profile for this SSID so nmcli doesn't
            # silently reuse it with the wrong password.
            subprocess.run(
                sudo_cmd + ['nmcli', 'connection', 'delete', ssid],
                capture_output=True, timeout=5,
            )

            cmd = ['nmcli', 'device', 'wifi', 'connect', ssid, 'ifname', 'wlan0']
            if password:
                cmd += ['password', password]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)

            if result.returncode == 0:
                return {"success": True, "message": f"Successfully connected to {ssid}"}

            # Return the nmcli error directly — falling through to wpa_cli would
            # silently fail on NM-based systems and hide the real problem.
            nmcli_error = result.stderr.strip() or result.stdout.strip()
            print(f"nmcli connect failed: {nmcli_error}")
            return {"success": False, "error": nmcli_error or f"nmcli failed to connect to {ssid}"}

        # ── wpa_cli fallback (older Raspberry Pi OS without NetworkManager) ──
        import time as _time
        try:
            result = subprocess.run(
                sudo_cmd + ['wpa_cli', '-i', 'wlan0', 'add_network'],
                capture_output=True, text=True, timeout=5,
            )
            if result.returncode != 0:
                return {"success": False, "error": f"wpa_cli add_network failed: {result.stderr.strip()}"}

            # wpa_cli may prefix output with "Selected interface 'wlan0'" — take
            # only the last non-empty line which is the numeric network ID.
            network_id = result.stdout.strip().splitlines()[-1].strip()
            if not network_id.isdigit():
                return {"success": False, "error": f"Unexpected wpa_cli output: {network_id!r}"}

            def _wpa(args, required=True):
                r = subprocess.run(
                    sudo_cmd + ['wpa_cli', '-i', 'wlan0'] + args,
                    capture_output=True, text=True, timeout=5,
                )
                if required and (r.returncode != 0 or 'FAIL' in r.stdout):
                    raise RuntimeError(f"wpa_cli {args[0]} failed: {r.stdout.strip()}")

            _wpa(['set_network', network_id, 'ssid', f'"{ssid}"'])
            if password:
                # wpa_cli: quoted string = passphrase; bare 64-hex = raw PSK
                psk_value = psk if (psk and psk != password) else f'"{password}"'
                _wpa(['set_network', network_id, 'psk', psk_value])
            else:
                _wpa(['set_network', network_id, 'key_mgmt', 'NONE'])
            _wpa(['set_network', network_id, 'priority', '10'], required=False)
            _wpa(['enable_network', network_id])
            _wpa(['save_config'], required=False)
            _wpa(['disconnect'], required=False)
            _time.sleep(0.5)
            _wpa(['select_network', network_id])
            _wpa(['reconnect'], required=False)
            _time.sleep(2)

            subprocess.run(sudo_cmd + ['dhclient', '-r', 'wlan0'], capture_output=True, timeout=5)
            subprocess.run(sudo_cmd + ['dhclient', 'wlan0'], capture_output=True, timeout=10)

        except Exception as e:
            return {"success": False, "error": f"wpa_cli connection failed: {e}"}

        return {"success": True, "message": f"Network {ssid} configured. Connecting..."}
    
    except Exception as e:
        return {"success": False, "error": f"Connection failed: {str(e)}"}

def _terminal_file_suffix(passcode: str) -> str:
    """Passcode-namespaced suffix for terminal-buddy IPC files.

    Each paired Buddy uses its own state/permission files so that multiple
    users on the same network (different passcodes) don't interfere.
    """
    if not passcode:
        return ""
    return "_" + hashlib.sha256(passcode.encode()).hexdigest()[:8]


# --------------------------
# WEB SERVER
# --------------------------
if FLASK_AVAILABLE:
    import os
    script_dir = _OV_BUDDY_DIR
    app = Flask(__name__,
                template_folder=os.path.join(script_dir, 'templates'),
                static_folder=os.path.join(script_dir, 'static'))
else:
    app = None
zeroconf = None
service_info = None

if FLASK_AVAILABLE:
    def _basic_auth_challenge():
        resp = Response("Unauthorized", 401)
        resp.headers["WWW-Authenticate"] = 'Basic realm="OVBuddy"'
        return resp

    @app.before_request
    def _require_basic_auth():
        # Machine-to-machine endpoints have their own auth (X-Claude-Buddy-Passcode); skip Basic Auth.
        # Public download paths are exempt so the installer can be fetched before auth is configured.
        _EXEMPT_PATHS = {"/api/terminal-buddy/heartbeat", "/api/terminal-buddy/permission", "/download/install-terminal-buddy.sh", "/download/install-scripts.zip"}
        if request.path in _EXEMPT_PATHS:
            return None

        # Allow fully unauthenticated operation if disabled.
        load_web_settings()
        if not _is_module_enabled("web_auth_basic"):
            return None

        # If auth is enabled but not configured yet, allow access so the user can set a password first.
        # Once configured, all requests require valid credentials.
        if not _web_auth_configured():
            return None
        auth = request.authorization
        if not auth or not _check_basic_auth(auth.username, auth.password):
            return _basic_auth_challenge()
        return None

if FLASK_AVAILABLE:
    @app.route('/test')
    def test():
        """Simple test endpoint to verify Flask is working"""
        return "<h1>Flask is working!</h1><p>If you see this, Flask is responding correctly.</p>"
    
    @app.route('/')
    def index():
        """Serve the web configuration interface"""
        try:
            mods = load_web_settings()
            print("Rendering index.html template...")
            template_path = os.path.join(_OV_BUDDY_DIR, 'templates', 'index.html')
            print(f"Template path: {template_path}")
            print(f"Template exists: {os.path.exists(template_path)}")
            if not os.path.exists(template_path):
                return f"Template not found at: {template_path}", 404
            try:
                file_size = os.path.getsize(template_path)
            except Exception:
                file_size = -1
            print(f"Template file size: {file_size}")

            result = render_template('index.html', modules=mods)
            print(f"Template rendered successfully, length: {len(result) if result else 0}")
            if not result or len(result) == 0:
                # Fallback: serve raw file contents (this template is static HTML anyway).
                try:
                    with open(template_path, "r", encoding="utf-8") as f:
                        raw = f.read()
                    raw_len = len(raw) if raw else 0
                    print(f"WARNING: render_template returned empty. Raw template length={raw_len}")
                    if raw_len > 0:
                        return Response(raw, mimetype="text/html")
                    return f"Template rendered but result is empty (raw file length={raw_len}, size={file_size})", 500
                except Exception as fe:
                    return f"Template rendered but result is empty (size={file_size}). Fallback read failed: {fe}", 500
            return result
        except Exception as e:
            print(f"Error rendering template: {e}")
            import traceback
            traceback.print_exc()
            return f"Error loading template: {str(e)}", 500

    @app.route('/api/modules', methods=['GET'])
    def get_modules():
        """Get web module enable/disable flags."""
        mods = load_web_settings()
        return jsonify({
            "success": True,
            "modules": mods,
            "path": _web_settings_path(),
        })

    @app.route('/api/modules', methods=['POST'])
    def set_modules():
        """Update web module enable/disable flags."""
        try:
            data = request.get_json() or {}
            mods = data.get("modules", data)
            if not isinstance(mods, dict):
                return jsonify({"success": False, "error": "modules must be an object"}), 400

            before = load_web_settings()
            ok = save_web_settings(mods)
            after = load_web_settings()
            if not ok:
                return jsonify({"success": False, "error": "Failed to save web settings"}), 500

            # Side-effects
            if bool(before.get("config_json", True)) != bool(after.get("config_json", True)):
                load_config(force=True)
                global config_reload_needed
                config_reload_needed = True

            return jsonify({"success": True, "modules": after})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 400

    @app.route('/api/config', methods=['GET'])
    def get_config():
        """Get current configuration"""
        load_web_settings()
        if not _is_module_enabled("config_json"):
            load_config(force=True)
        else:
            load_config()  # mtime-aware: picks up changes written by ClaudeBuddy process
        return jsonify(get_config_dict())

    @app.route('/api/config', methods=['POST'])
    def set_config():
        """Update configuration"""
        try:
            load_web_settings()
            if not _is_module_enabled("config_json"):
                return jsonify({"success": False, "error": "config.json module is disabled"}), 403
            new_config = request.get_json()
            if update_config(new_config):
                # Trigger config reload in main loop (if running in same process)
                global config_reload_needed
                config_reload_needed = True
                # Also create trigger files for inter-process communication
                _create_config_reload_trigger()
                _create_refresh_trigger()  # Force immediate refresh to show new config

                # ClaudeBuddy display settings require a service restart to take effect
                _CLAUDE_BUDDY_RESTART_KEYS = {
                    "claude_buddy_species", "claude_buddy_source", "claude_buddy_mock_ble",
                    "claude_buddy_device_name", "claude_buddy_passcode", "default_app",
                }
                if DEFAULT_APP == "ClaudeBuddy" and _CLAUDE_BUDDY_RESTART_KEYS & set(new_config.keys()):
                    def _restart_display():
                        import time as _time
                        _time.sleep(0.5)
                        try:
                            subprocess.run(
                                ["sudo", "-n", "systemctl", "restart", "ovbuddy"],
                                timeout=10, check=False,
                            )
                        except Exception as _e:
                            print(f"claude_buddy: service restart failed: {_e}")
                    threading.Thread(target=_restart_display, daemon=True).start()

                return jsonify({"success": True})
            else:
                return jsonify({"success": False, "error": "Failed to save configuration"}), 500
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 400

    @app.route('/api/reload-config', methods=['POST'])
    def reload_config():
        """Trigger a config reload in the main service"""
        try:
            # Create trigger files for main service to pick up
            _create_config_reload_trigger()
            _create_refresh_trigger()  # Force immediate refresh to show new config
            # Also reload in this process if config is available
            load_config(force=True)
            global config_reload_needed
            config_reload_needed = True
            return jsonify({"success": True, "message": "Config reload triggered"})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/claude-buddy/input', methods=['POST'])
    def claude_buddy_input():
        """Queue a virtual button action for ClaudeBuddy (testing / headless)."""
        try:
            data = request.get_json() or {}
            action = str(data.get("action", "")).strip().lower()
            allowed = {
                "approve", "deny", "next", "menu", "scroll_up", "scroll_down",
                "key1", "key2", "key3", "joy_up", "joy_down", "joy_left", "joy_right", "joy_press",
            }
            if action not in allowed:
                return jsonify({"success": False, "error": f"Invalid action. Allowed: {sorted(allowed)}"}), 400
            script_dir = _DIST_DIR
            trigger = os.path.join(script_dir, ".claude_buddy_input")
            with open(trigger, "w", encoding="utf-8") as f:
                json.dump({"action": action, "ts": time.time()}, f)
            return jsonify({"success": True, "action": action})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/claude-buddy/status', methods=['GET'])
    def claude_buddy_status():
        """Read ClaudeBuddy runtime status written by the display process."""
        try:
            script_dir = _DIST_DIR
            path = os.path.join(script_dir, ".claude_buddy_status.json")
            if not os.path.isfile(path):
                return jsonify({
                    "available": False,
                    "message": "ClaudeBuddy display service not running or status not yet written",
                })
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data["available"] = True
            return jsonify(data)
        except Exception as e:
            return jsonify({"available": False, "error": str(e)}), 500

    @app.route('/api/claude-buddy/species', methods=['GET'])
    def claude_buddy_species():
        """List ported species for the web UI dropdown."""
        try:
            from claude_buddy.species import SPECIES, species_count
            return jsonify({"count": species_count(), "names": list(SPECIES)})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/terminal-buddy/permission', methods=['GET'])
    def terminal_buddy_permission():
        """Poll for a permission decision written by the ClaudeBuddy display process."""
        try:
            expected = CLAUDE_BUDDY_PASSCODE
            if expected:
                provided = request.headers.get("X-Claude-Buddy-Passcode", "")
                if provided != expected:
                    return jsonify({"success": False, "error": "Unauthorized"}), 403
            req_id = request.args.get("id", "")
            suffix = _terminal_file_suffix(CLAUDE_BUDDY_PASSCODE)
            decision_path = os.path.join(_DIST_DIR, f".terminal_buddy_permission{suffix}.json")
            if not os.path.isfile(decision_path):
                return jsonify({"pending": True})
            with open(decision_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("id") != req_id:
                return jsonify({"pending": True})
            try:
                os.remove(decision_path)
            except OSError:
                pass
            return jsonify({"pending": False, "decision": data.get("decision", "deny")})
        except Exception as e:
            return jsonify({"pending": True, "error": str(e)})

    @app.route('/api/terminal-buddy/heartbeat', methods=['POST'])
    def terminal_buddy_heartbeat():
        """Receive a heartbeat from Claude Code terminal hooks and persist it for the display process."""
        try:
            expected = CLAUDE_BUDDY_PASSCODE
            if expected:
                provided = request.headers.get("X-Claude-Buddy-Passcode", "")
                if provided != expected:
                    return jsonify({"success": False, "error": "Unauthorized"}), 403
            data = request.get_json(force=True) or {}
            allowed_keys = {"total", "running", "waiting", "msg", "entries", "tokens", "tokens_today", "prompt"}
            heartbeat = {k: data[k] for k in allowed_keys if k in data}
            heartbeat["ts"] = time.time()
            suffix = _terminal_file_suffix(CLAUDE_BUDDY_PASSCODE)
            state_path = os.path.join(_DIST_DIR, f".terminal_buddy_state{suffix}.json")
            permission_path = os.path.join(_DIST_DIR, f".terminal_buddy_permission{suffix}.json")
            if heartbeat.get("waiting", 0) == 1:
                # New permission request: remove stale permission decision so the guard below
                # works correctly for the new approval cycle.
                try:
                    os.remove(permission_path)
                except FileNotFoundError:
                    pass
            elif heartbeat.get("waiting", 0) == 0:
                # Guard: prevent PreToolUse/PostToolUse async hooks that are still in-flight
                # from overwriting an active waiting=1 permission state before the Pi display
                # process has a chance to read it.  Lift the guard once the Pi has written
                # a permission decision (button pressed) or after 70 s (hook timeout + buffer).
                try:
                    with open(state_path, "r", encoding="utf-8") as _rf:
                        old = json.load(_rf)
                    if old.get("waiting", 0) == 1 and (time.time() - old.get("ts", 0)) < 70:
                        permission_resolved = False
                        # Lift guard if Pi wrote a decision (button pressed)
                        try:
                            perm_mtime = os.path.getmtime(permission_path)
                            state_mtime = os.path.getmtime(state_path)
                            permission_resolved = perm_mtime > state_mtime
                        except FileNotFoundError:
                            pass
                        # Also lift guard on Stop events: total increments, meaning the
                        # turn ended and the approval was resolved via Claude Code's own UI.
                        if not permission_resolved and heartbeat.get("total", 0) > old.get("total", 0):
                            permission_resolved = True
                        if not permission_resolved:
                            return jsonify({"success": True})
                except Exception:
                    pass
            with open(state_path, "w", encoding="utf-8") as f:
                json.dump(heartbeat, f)
            return jsonify({"success": True})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/web-auth', methods=['GET'])
    def web_auth_status():
        """Get Basic Auth status (no secrets)."""
        try:
            load_web_settings()
            if not _is_module_enabled("web_auth_basic"):
                return jsonify({
                    "enabled": False,
                    "source": "disabled",
                    "path": None,
                    "exists": False,
                    "configured": False,
                    "username": ""
                })
            path, user, _, ok = _read_web_auth_file_cached()
            return jsonify({
                "enabled": True,
                "source": "sd_root_file",
                "path": path,
                "exists": bool(ok),
                "configured": bool(ok),
                "username": user or ""
            })
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/web-auth', methods=['POST'])
    def web_auth_update():
        """Update Basic Auth credentials or rotate to a new random password."""
        try:
            load_web_settings()
            if not _is_module_enabled("web_auth_basic"):
                return jsonify({"success": False, "error": "web auth module is disabled"}), 403
            data = request.get_json() or {}
            if bool(data.get("reset", False)):
                username = str(data.get("username", "") or "").strip() or "admin"
                generated_pw = secrets.token_urlsafe(18)
                _write_web_auth_file(username, generated_pw)
                write_ui_event("Web UI", "Rotated web login", duration_seconds=5)
                return jsonify({
                    "success": True,
                    "message": "Web auth rotated. Use the new password shown below.",
                    "username": username,
                    "generated_password": generated_pw
                })

            username = str(data.get("username", "") or "").strip()
            password = str(data.get("password", "") or "")

            if not username:
                return jsonify({"success": False, "error": "Username is required"}), 400
            if not password:
                # Username-only updates aren't supported with plaintext file; require password too.
                return jsonify({"success": False, "error": "Password is required"}), 400
            if len(password) < 8:
                return jsonify({"success": False, "error": "Password must be at least 8 characters"}), 400
            _write_web_auth_file(username, password)
            write_ui_event("Web UI", "Updated web login", duration_seconds=5)
            return jsonify({"success": True, "message": "Web auth updated. Refresh may prompt for new credentials."})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 400

    @app.route('/api/wifi/status', methods=['GET'])
    def wifi_status():
        """Get current WiFi status"""
        try:
            load_web_settings()
            if not _is_module_enabled("iwconfig"):
                return jsonify({"error": "iwconfig module is disabled"}), 404
            status = get_wifi_status()
            return jsonify(status)
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route('/api/wifi/scan', methods=['GET'])
    def wifi_scan():
        """Scan for available WiFi networks"""
        try:
            load_web_settings()
            if not _is_module_enabled("iwconfig"):
                return jsonify({"error": "iwconfig module is disabled"}), 404
            networks = scan_wifi_networks()
            # If it's a dict with error, return as is, otherwise return as list
            if isinstance(networks, dict) and 'error' in networks:
                return jsonify(networks), 500
            return jsonify(networks if isinstance(networks, list) else [])
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route('/api/wifi/connect', methods=['POST'])
    def wifi_connect():
        """Connect to a WiFi network"""
        try:
            load_web_settings()
            if not _is_module_enabled("iwconfig"):
                return jsonify({"success": False, "error": "iwconfig module is disabled"}), 404
            data = request.get_json()
            ssid = data.get('ssid')
            password = data.get('password', '')
            
            if not ssid:
                return jsonify({"success": False, "error": "SSID is required"}), 400

            # Check if we're in AP mode before connecting
            was_in_ap_mode = is_access_point_mode_active()
            
            if was_in_ap_mode:
                write_ui_event("WiFi", f"Exiting AP mode...", duration_seconds=3)
            
            write_ui_event("WiFi", f"Joining: {ssid}", duration_seconds=8)
            
            result = connect_to_wifi(ssid, password if password else None)
            
            # If connection was successful, restart the ovbuddy service
            # This ensures the display service reconnects properly and exits AP mode if active
            if result.get("success"):
                try:
                    import threading
                    import time
                    
                    def restart_ovbuddy_delayed():
                        """Restart ovbuddy service after a short delay to allow response to be sent"""
                        time.sleep(5)  # Increased delay to allow AP exit and WiFi connection to stabilize
                        try:
                            subprocess.run(['systemctl', 'restart', 'ovbuddy'], 
                                         capture_output=True, timeout=10)
                            print("ovbuddy service restarted after WiFi connection")
                        except Exception as e:
                            print(f"Warning: Could not restart ovbuddy service: {e}")
                    
                    # Start restart in background thread so we can return response first
                    restart_thread = threading.Thread(target=restart_ovbuddy_delayed, daemon=True)
                    restart_thread.start()
                    
                    # Update the success message to inform user
                    if was_in_ap_mode:
                        result["message"] = (f"Exited AP mode and connected to {ssid}. "
                                           f"Display service will restart shortly. "
                                           f"You may need to reconnect to {ssid} to access the web interface.")
                    else:
                        result["message"] = result.get("message", f"Connected to {ssid}") + " - Display service will restart shortly."
                except Exception as e:
                    print(f"Warning: Could not schedule ovbuddy restart: {e}")
            
            return jsonify(result)
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
    
    @app.route('/api/wifi/force-ap', methods=['POST'])
    def wifi_force_ap():
        """Force the device into Access Point mode by clearing WiFi config and rebooting"""
        try:
            load_web_settings()
            if not _is_module_enabled("iwconfig"):
                return jsonify({"success": False, "error": "iwconfig module is disabled"}), 404
            write_ui_event("WiFi", "Starting AP mode...", duration_seconds=6)
            # Run the force-ap-mode script in background (it will reboot)
            script_dir = _DIST_DIR
            script_path = os.path.join(script_dir, 'force-ap-mode.sh')
            
            if not os.path.exists(script_path):
                return jsonify({
                    "success": False, 
                    "error": "Force AP mode script not found"
                }), 500
            
            # Execute the script with sudo in background (it will reboot the device)
            # Use Popen to avoid waiting for reboot
            subprocess.Popen(
                ['sudo', '-n', 'bash', script_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            
            # Return immediately - device will reboot
            return jsonify({
                "success": True,
                "message": "Clearing WiFi configuration and rebooting. Device will enter AP mode after reboot.",
                "ap_ssid": AP_SSID,
                "ap_ip": "192.168.4.1:8080",
                "reboot": True
            })
                
        except Exception as e:
            return jsonify({
                "success": False,
                "error": str(e)
            }), 500

    @app.route('/api/wifi/known/clear', methods=['POST'])
    def wifi_clear_known():
        """Clear all saved known WiFi networks and last-known WiFi credentials."""
        try:
            load_web_settings()
            if not _is_module_enabled("iwconfig"):
                return jsonify({"success": False, "error": "iwconfig module is disabled"}), 404
            global LAST_WIFI_SSID, LAST_WIFI_PASSWORD, KNOWN_WIFIS
            LAST_WIFI_SSID = ""
            LAST_WIFI_PASSWORD = ""
            KNOWN_WIFIS = {}
            save_config()
            write_ui_event("WiFi", "Cleared known networks", duration_seconds=5)
            return jsonify({"success": True, "message": "Cleared known networks"})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500
    
    @app.route('/api/services/status', methods=['GET'])
    def services_status():
        """Get status of all OVBuddy services"""
        try:
            load_web_settings()
            if not _is_module_enabled("systemctl_status"):
                return jsonify({"error": "systemctl status module is disabled"}), 404
            services = ['ovbuddy', 'ovbuddy-web', 'ovbuddy-wifi', 'avahi-daemon', 'ssh']
            status = {}
            for service in services:
                status[service] = get_service_status(service)
            return jsonify(status)
        except Exception as e:
            return jsonify({"error": str(e)}), 500
    
    @app.route('/api/services/<service_name>/<action>', methods=['POST'])
    def service_control(service_name, action):
        """Control a service (start/stop/restart/enable/disable)"""
        try:
            load_web_settings()
            if not _is_module_enabled("systemctl_status"):
                return jsonify({"success": False, "error": "systemctl status module is disabled"}), 404
            # Only allow control of a small allow-list of services
            allowed_services = ['ovbuddy', 'ovbuddy-web', 'ovbuddy-wifi', 'avahi-daemon', 'ssh']
            if service_name not in allowed_services:
                return jsonify({"success": False, "error": "Invalid service name"}), 400

            allowed_actions = ['start', 'stop', 'restart', 'enable', 'disable']
            if action not in allowed_actions:
                return jsonify({"success": False, "error": "Invalid action"}), 400
            
            write_ui_event("Service", f"{action}: {service_name}", duration_seconds=4)
            result = control_service(service_name, action)
            return jsonify(result)
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/version', methods=['GET'])
    def version_status():
        """Get version information and update status"""
        try:
            script_path = os.path.abspath(__file__)
            
            # Get running version (from memory)
            running_version = VERSION
            
            # Get file version (from disk)
            file_version = get_file_version(script_path)
            
            # Get update status
            update_status = get_update_status()
            
            # Check if file was updated but service hasn't restarted
            version_mismatch = file_version and file_version != running_version
            
            # Check for latest version on GitHub
            latest_version = None
            update_available = False
            try:
                update_available, latest_version = check_for_updates_cached(force=False)
            except Exception:
                pass  # Don't fail the endpoint if version check fails
            
            return jsonify({
                "running_version": running_version,
                "file_version": file_version,
                "latest_version": latest_version,
                "version_mismatch": version_mismatch,
                "update_available": update_available,
                "update_status": update_status,
                "needs_restart": version_mismatch or update_status.get("update_in_progress", False),
                "update_repository_url": UPDATE_REPOSITORY_URL,
                "update_check_cached_at": _UPDATE_CHECK_CACHE.get("checked_at", 0.0),
                "update_check_error": _UPDATE_CHECK_CACHE.get("error"),
                "github_status": _UPDATE_CHECK_CACHE.get("github_status"),
                "github_message": _UPDATE_CHECK_CACHE.get("github_message"),
                "github_rate_remaining": _UPDATE_CHECK_CACHE.get("github_rate_remaining"),
                "github_rate_reset": _UPDATE_CHECK_CACHE.get("github_rate_reset"),
                "github_source": _UPDATE_CHECK_CACHE.get("github_source"),
            })
        except Exception as e:
            return jsonify({"error": str(e)}), 500

    @app.route('/api/check-updates', methods=['POST'])
    def check_updates_now():
        """Force a fresh GitHub update check (bypasses cache).

        The UI can call this when the user clicks "Check for updates".
        """
        try:
            update_available, latest_version = check_for_updates_cached(force=True)
            return jsonify({
                "update_available": update_available,
                "latest_version": latest_version,
                "update_repository_url": UPDATE_REPOSITORY_URL,
                "update_check_cached_at": _UPDATE_CHECK_CACHE.get("checked_at", 0.0),
                "update_check_error": _UPDATE_CHECK_CACHE.get("error"),
                "github_status": _UPDATE_CHECK_CACHE.get("github_status"),
                "github_message": _UPDATE_CHECK_CACHE.get("github_message"),
                "github_rate_remaining": _UPDATE_CHECK_CACHE.get("github_rate_remaining"),
                "github_rate_reset": _UPDATE_CHECK_CACHE.get("github_rate_reset"),
                "github_source": _UPDATE_CHECK_CACHE.get("github_source"),
            })
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/shutdown', methods=['POST'])
    def shutdown_display():
        """Shutdown: Stop ovbuddy service, clear display, optionally display image"""
        try:
            load_web_settings()
            if not _is_module_enabled("shutdown"):
                return jsonify({"success": False, "error": "shutdown module is disabled"}), 404
            write_ui_event("Shutdown", "Stopping service + clearing display...", duration_seconds=6)
            # Check if file was uploaded
            image_file = None
            if 'image' in request.files:
                file = request.files['image']
                if file and file.filename:
                    # Validate file extension
                    if not file.filename.lower().endswith(('.jpg', '.jpeg', '.png')):
                        return jsonify({"success": False, "error": "Only JPG, JPEG, and PNG images are supported"}), 400
                    
                    # Save uploaded file temporarily
                    current_dir = _DIST_DIR
                    temp_dir = os.path.join(current_dir, "temp")
                    os.makedirs(temp_dir, exist_ok=True)
                    
                    # Generate unique filename
                    filename = f"shutdown_{uuid.uuid4().hex[:8]}.{file.filename.rsplit('.', 1)[1].lower()}"
                    image_path = os.path.join(temp_dir, filename)
                    file.save(image_path)
                    image_file = image_path
            
            # Stop ovbuddy service (not ovbuddy-web)
            stop_result = control_service('ovbuddy', 'stop')
            if not stop_result.get('success'):
                # Clean up uploaded file if service stop failed
                if image_file and os.path.exists(image_file):
                    try:
                        os.remove(image_file)
                    except:
                        pass
                return jsonify({
                    "success": False,
                    "error": f"Failed to stop ovbuddy service: {stop_result.get('error', 'Unknown error')}"
                }), 500
            
            # Clear display and optionally display image
            try:
                if TEST_MODE:
                    print("TEST MODE: Would clear display to white")
                    if image_file:
                        print(f"TEST MODE: Would display image: {image_file}")
                else:
                    # Check if display libraries are available
                    try:
                        from core import epd2in13_V4
                        from PIL import Image
                    except ImportError as e:
                        return jsonify({
                            "success": False,
                            "error": f"Display libraries not available: {e}"
                        }), 500
                    
                    # Initialize display
                    epd = epd2in13_V4.EPD()
                    epd.init()
                    
                    # Clear display to white
                    print("Clearing display to white...")
                    epd.Clear(0xFF)  # 0xFF = white
                    
                    # Display image if provided
                    if image_file:
                        print(f"Displaying image: {image_file}")
                        try:
                            # Load and process image
                            img = Image.open(image_file)
                            
                            # Convert to RGB if needed
                            if img.mode != 'RGB':
                                img = img.convert('RGB')
                            
                            # Resize to fit display (maintain aspect ratio)
                            img.thumbnail((DISPLAY_WIDTH, DISPLAY_HEIGHT), Image.Resampling.LANCZOS)
                            
                            # Create a new image with the exact display size (white background)
                            display_img = Image.new('RGB', (DISPLAY_WIDTH, DISPLAY_HEIGHT), color=(255, 255, 255))
                            
                            # Calculate position to center the image
                            x_offset = (DISPLAY_WIDTH - img.width) // 2
                            y_offset = (DISPLAY_HEIGHT - img.height) // 2
                            
                            # Paste the resized image onto the display-sized image
                            display_img.paste(img, (x_offset, y_offset))
                            
                            # Convert to grayscale
                            display_img = display_img.convert('L')
                            
                            # Convert to 1-bit (black/white) using threshold
                            threshold = 128
                            display_img = display_img.point(lambda x: 0 if x < threshold else 255, mode='1')
                            
                            # Apply inverted mode if enabled
                            if INVERTED:
                                display_img = display_img.point(lambda x: 0 if x == 255 else 255, mode='1')
                            
                            # Apply top-orientation flip for shutdown image (left/right not supported here)
                            if DISPLAY_ORIENTATION == "top":
                                display_img = display_img.rotate(180, expand=False)
                            
                            # Convert PIL image to display buffer
                            image_buffer = epd.getbuffer(display_img)
                            
                            # Display the image
                            epd.display(image_buffer)
                            
                            print("Image displayed successfully")
                        except Exception as e:
                            print(f"Error displaying image: {e}")
                            import traceback
                            traceback.print_exc()
                            # Continue even if image display fails
                    
                    # Put display to sleep
                    epd.sleep()
                    print("Display cleared and put to sleep")
                
                # Clean up uploaded file after displaying
                if image_file and os.path.exists(image_file):
                    try:
                        os.remove(image_file)
                    except:
                        pass
                
                return jsonify({
                    "success": True,
                    "message": "ovbuddy service stopped and display cleared" + (" (image displayed)" if image_file else "")
                })
            except Exception as e:
                # Clean up uploaded file on error
                if image_file and os.path.exists(image_file):
                    try:
                        os.remove(image_file)
                    except:
                        pass
                return jsonify({
                    "success": False,
                    "error": f"Failed to clear/update display: {str(e)}"
                }), 500
                
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/reboot', methods=['POST'])
    def reboot_device():
        """Reboot the Raspberry Pi (requires passwordless sudo)."""
        try:
            load_web_settings()
            if not _is_module_enabled("shutdown"):
                return jsonify({"success": False, "error": "shutdown module is disabled"}), 404

            # Stop services first (best-effort). We intentionally do NOT stop ovbuddy-web here,
            # otherwise this request may never return a response.
            for svc in ['ovbuddy', 'ovbuddy-wifi', 'fix-bonjour', 'avahi-daemon']:
                try:
                    control_service(svc, 'stop')
                except Exception:
                    pass

            # Show a clear message on the e-ink screen (directly), then reboot.
            # This is intentionally done after stopping services so nothing else overwrites the screen.
            try:
                if TEST_MODE:
                    render_rebooting_screen(TerminalDisplayBackend(), test_mode=True)
                else:
                    try:
                        from core import epd2in13_V4
                    except Exception as e:
                        epd2in13_V4 = None
                        print(f"Warning: display library not available for reboot screen: {e}")

                    if epd2in13_V4 is not None:
                        epd = epd2in13_V4.EPD()
                        epd.init()
                        render_rebooting_screen(HardwareEinkBackend(epd), test_mode=False)
                        # Put display to sleep to reduce power/ghosting while rebooting
                        try:
                            epd.sleep()
                        except Exception:
                            pass
            except Exception as e:
                # Don't block reboot if display update fails
                print(f"Warning: failed to render reboot screen: {e}")

            write_ui_event("Reboot", "Rebooting device...", duration_seconds=6)

            # Safety net: if the reboot command fails to actually reboot the host for any reason,
            # we don't want to leave the system with stopped services. This background job will
            # try to restart key services after a short delay. During a real reboot it will be killed.
            try:
                subprocess.Popen(
                    ['bash', '-lc', 'sleep 25; sudo -n systemctl start ovbuddy ovbuddy-web ovbuddy-wifi >/dev/null 2>&1 || true'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True
                )
            except Exception:
                pass

            subprocess.Popen(
                ['sudo', '-n', 'systemctl', 'reboot'],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True
            )
            return jsonify({"success": True, "message": "Reboot triggered", "reboot": True})
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/timezone', methods=['GET'])
    def get_timezone():
        """Get current system timezone"""
        try:
            load_web_settings()
            if not _is_module_enabled("shutdown"):
                return jsonify({"success": False, "error": "shutdown module is disabled"}), 404
            
            # Get current timezone using timedatectl
            result = subprocess.run(
                ['timedatectl', 'show', '--property=Timezone', '--value'],
                capture_output=True,
                text=True,
                timeout=5
            )
            
            if result.returncode == 0:
                timezone = result.stdout.strip()
                # Also get available timezones for the UI
                list_result = subprocess.run(
                    ['timedatectl', 'list-timezones'],
                    capture_output=True,
                    text=True,
                    timeout=10
                )
                available_timezones = []
                if list_result.returncode == 0:
                    available_timezones = [tz.strip() for tz in list_result.stdout.strip().split('\n') if tz.strip()]
                
                return jsonify({
                    "success": True,
                    "timezone": timezone,
                    "available_timezones": available_timezones[:500]  # Limit to first 500 for performance
                })
            else:
                return jsonify({"success": False, "error": "Failed to get timezone"}), 500
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/timezone', methods=['POST'])
    def set_timezone():
        """Set system timezone"""
        try:
            load_web_settings()
            if not _is_module_enabled("shutdown"):
                return jsonify({"success": False, "error": "shutdown module is disabled"}), 404
            
            data = request.get_json() or {}
            timezone = data.get('timezone', '').strip()
            
            if not timezone:
                return jsonify({"success": False, "error": "Timezone is required"}), 400
            
            # Validate timezone format (basic check - should be like Europe/Zurich, America/New_York, etc.)
            if '/' not in timezone or len(timezone) < 3:
                return jsonify({"success": False, "error": "Invalid timezone format"}), 400
            
            # Set timezone using timedatectl with sudo
            result = subprocess.run(
                ['sudo', '-n', 'timedatectl', 'set-timezone', timezone],
                capture_output=True,
                text=True,
                timeout=10
            )
            
            if result.returncode == 0:
                # Try to sync time with NTP after timezone change (best effort)
                try:
                    subprocess.run(
                        ['sudo', '-n', 'timedatectl', 'set-ntp', 'true'],
                        capture_output=True,
                        timeout=5
                    )
                    # Trigger an immediate time sync
                    subprocess.run(
                        ['sudo', '-n', 'systemctl', 'restart', 'systemd-timesyncd'],
                        capture_output=True,
                        timeout=5
                    )
                except Exception:
                    pass  # Non-critical, continue anyway
                
                write_ui_event("System", f"Timezone set to {timezone}", duration_seconds=5)
                return jsonify({
                    "success": True,
                    "message": f"Timezone set to {timezone}. Time display will update on next refresh.",
                    "timezone": timezone,
                    "note": "The time display should update automatically. If it doesn't, restart the ovbuddy service."
                })
            else:
                error_msg = result.stderr.strip() or result.stdout.strip() or "Failed to set timezone"
                return jsonify({"success": False, "error": error_msg}), 500
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/api/update', methods=['POST'])
    def trigger_update():
        """Trigger a system update"""
        global update_triggered, update_target_version
        
        try:
            data = request.get_json() or {}
            target_version = data.get('version', None)
            
            # Check if update is already in progress
            update_status = get_update_status()
            if update_status.get("update_in_progress"):
                return jsonify({
                    "success": False,
                    "error": "Update already in progress"
                }), 400
            
            # Check if an update is available
            update_available, latest_version = check_for_updates_cached(force=True)
            if not update_available:
                # Check if user is forcing update to a specific version
                if not target_version:
                    return jsonify({
                        "success": False,
                        "error": "No update available"
                    }), 400
            
            # Use provided version or latest available
            version_to_update = target_version or latest_version
            
            # Set the trigger flag
            update_triggered = True
            update_target_version = version_to_update
            
            return jsonify({
                "success": True,
                "message": f"Update to v{version_to_update} triggered. The system will update and restart shortly.",
                "target_version": version_to_update
            })
        except Exception as e:
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route('/download/install-terminal-buddy.sh', methods=['GET'])
    def download_installer():
        """Serve the Terminal Buddy standalone installer for download."""
        installer_path = os.path.join(_DIST_DIR, 'install-terminal-buddy.sh')
        if not os.path.exists(installer_path):
            return "Installer not found on this Pi", 404
        with open(installer_path, 'r') as f:
            content = f.read()
        return Response(
            content,
            mimetype='text/x-shellscript',
            headers={'Content-Disposition': 'attachment; filename="install-terminal-buddy.sh"'},
        )

    @app.route('/download/install-scripts.zip', methods=['GET'])
    def download_install_scripts_zip():
        """Serve a zip of both ClaudeBuddy Mac-side install scripts."""
        import io, zipfile
        scripts = [
            'install-terminal-buddy-standalone.sh',
            'install-terminal-buddy.sh',
        ]
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
            for name in scripts:
                path = os.path.join(_DIST_DIR, name)
                if os.path.exists(path):
                    zf.write(path, name)
        buf.seek(0)
        return Response(
            buf.read(),
            mimetype='application/zip',
            headers={'Content-Disposition': 'attachment; filename="claudebuddy-install-scripts.zip"'},
        )

def start_web_server():
    """Start Flask web server in a separate thread.

    This can be called either from the main ovbuddy process or from a
    dedicated web-only helper so that the web UI / Bonjour can run
    independently of the display loop.
    """
    global zeroconf, service_info
    
    if not FLASK_AVAILABLE:
        print("Web server not available (Flask not installed)")
        print("  Install with: pip3 install flask")
        return

    # Ensure Basic Auth credentials exist before serving requests (only if enabled).
    load_web_settings()
    if _is_module_enabled("web_auth_basic"):
        _ensure_web_auth_initialized()
    
    def run_server():
        try:
            print(f"Starting Flask server on 0.0.0.0:8080...")
            app.run(host='0.0.0.0', port=8080, debug=False, use_reloader=False)
        except Exception as e:
            print(f"ERROR: Flask server failed to start: {e}")
            import traceback
            traceback.print_exc()
            raise
    
    # Start Flask in a daemon thread
    server_thread = threading.Thread(target=run_server, daemon=True, name="FlaskServer")
    server_thread.start()
    
    # Give Flask a moment to start and verify it's running
    time.sleep(0.5)
    if not server_thread.is_alive():
        print("ERROR: Flask server thread died immediately after starting!")
        print("This usually means Flask failed to bind to port 8080 or there's an import error.")
        print("Check if port 8080 is already in use: sudo netstat -tlnp | grep 8080")
        raise RuntimeError("Flask server thread failed to start")
    
    print("Flask server thread started successfully")

    def _register_bonjour(local_ip: str) -> None:
        """Register (or re-register) the mDNS/Bonjour service with the given IP."""
        global zeroconf, service_info
        import socket as _socket
        hostname = _socket.gethostname()
        # Tear down any existing registration first
        if zeroconf is not None and service_info is not None:
            try:
                zeroconf.unregister_service(service_info)
            except Exception:
                pass
            try:
                zeroconf.close()
            except Exception:
                pass
            zeroconf = None
            service_info = None
        try:
            z = Zeroconf()
            service_type = "_http._tcp.local."
            service_name = "ovbuddy._http._tcp.local."
            info = ServiceInfo(
                service_type,
                service_name,
                addresses=[_socket.inet_aton(local_ip)],
                port=8080,
                properties={},
                server=f"{hostname}.local.",
            )
            z.register_service(info)
            zeroconf = z
            service_info = info
            print(f"Bonjour service registered: {hostname}.local:8080 (IP: {local_ip})")
        except Exception as e:
            print(f"Warning: Could not register Bonjour service: {e}")
            print("Web server is still accessible via IP address")

    def _bonjour_ip_watcher():
        """Background thread: register/re-register Bonjour whenever the IP changes."""
        registered_ip = None
        # Retry quickly at first (WiFi may still be connecting), then slow down.
        delays = [2, 3, 5, 10, 15, 30, 60]
        delay_idx = 0
        while True:
            current_ip = get_local_ip()
            if current_ip and not current_ip.startswith('127.') and current_ip != registered_ip:
                print(f"IP changed: {registered_ip!r} -> {current_ip!r}; re-registering Bonjour")
                _register_bonjour(current_ip)
                registered_ip = current_ip
                delay_idx = len(delays) - 1  # settled — use longest interval
            elif not current_ip or current_ip.startswith('127.'):
                # No real IP yet; keep retrying quickly
                delay_idx = min(delay_idx + 1, len(delays) - 2)
            time.sleep(delays[delay_idx])

    # Register Bonjour/mDNS service
    if ZEROCONF_AVAILABLE:
        local_ip = get_local_ip()
        if local_ip and not local_ip.startswith('127.'):
            _register_bonjour(local_ip)
        else:
            print(f"No network IP yet (got {local_ip!r}); Bonjour will register once WiFi connects")
        # Always start the watcher so re-registration happens after WiFi connects/changes
        watcher = threading.Thread(target=_bonjour_ip_watcher, daemon=True, name="BonjourWatcher")
        watcher.start()
    else:
        print("Bonjour service not available (zeroconf not installed)")
        print("  Install with: pip3 install zeroconf")

def stop_web_server():
    """Stop Bonjour service (if it was started)"""
    global zeroconf, service_info
    if zeroconf and service_info:
        try:
            zeroconf.unregister_service(service_info)
            zeroconf.close()
            print("Bonjour service unregistered")
        except Exception as e:
            print(f"Error unregistering Bonjour service: {e}")

# --------------------------
# MAIN LOOP
# --------------------------
# Global flag for immediate refresh trigger
refresh_triggered = False
config_reload_needed = False
update_triggered = False
update_target_version = None

def signal_handler(signum, frame):
    """Handle USR1 signal to trigger immediate refresh"""
    global refresh_triggered
    refresh_triggered = True
    print("Refresh signal received!")

def _run_startup_update_check(display, test_mode_arg=False):
    """Check for GitHub updates and optionally auto-update (may block; run in background)."""
    update_status = get_update_status()
    if update_status.get("update_in_progress"):
        print("⚠ Previous update may have been interrupted")
        set_update_status(in_progress=False, success=False)
    elif update_status.get("last_update_success") and update_status.get("last_update_version"):
        print(f"✓ Last update to v{update_status.get('last_update_version')} was successful")

    print("\n" + "="*50)
    print(f"OVBuddy v{VERSION}")
    print("="*50)
    try:
        update_available, latest_version = check_for_updates_cached(force=True)
        if update_available and latest_version:
            if AUTO_UPDATE:
                print(f"\n🎉 Update available: v{VERSION} -> v{latest_version}")
                print("Auto-update enabled. Attempting to update...")
                
                if perform_update(UPDATE_REPOSITORY_URL, latest_version, display=display, test_mode=test_mode_arg):
                    print("\n✓ Update successful!")
                    print("Reinstalling services and restarting...")

                    # Get current directory (where install-service.sh should be)
                    current_dir = _DIST_DIR
                    install_script = os.path.join(current_dir, "install-service.sh")

                    # Try to reinstall services using install-service.sh (updates service files and restarts both services)
                    services_restarted = False

                    if os.path.exists(install_script):
                        print("Found install-service.sh, attempting to reinstall services...")
                        try:
                            result = subprocess.run(['systemctl', 'is-active', 'ovbuddy'],
                                                  capture_output=True, text=True, timeout=5)
                            if result.stdout.strip() == 'active':
                                print("Detected systemd service, running install-service.sh...")
                                install_result = subprocess.run(
                                    ['sudo', '-n', 'bash', install_script],
                                    cwd=current_dir,
                                    capture_output=True,
                                    text=True,
                                    timeout=60
                                )
                                if install_result.returncode == 0:
                                    print("✓ Services reinstalled and restarted successfully")
                                    services_restarted = True
                                    render_rebooting_screen(display, test_mode=test_mode_arg)
                                    time.sleep(2)
                                    try:
                                        if not test_mode_arg:
                                            subprocess.Popen(
                                                ['sudo', '-n', 'systemctl', 'reboot'],
                                                stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL,
                                                start_new_session=True
                                            )
                                    finally:
                                        sys.exit(0)
                                else:
                                    print(f"⚠ install-service.sh failed (exit code {install_result.returncode})")
                                    print(f"stdout: {install_result.stdout}")
                                    print(f"stderr: {install_result.stderr}")
                                    print("Falling back to manual service restart...")
                        except subprocess.TimeoutExpired:
                            print("⚠ install-service.sh timed out")
                            print("Falling back to manual service restart...")
                        except FileNotFoundError:
                            print("⚠ sudo not available or passwordless sudo not configured")
                            print("Falling back to manual service restart...")
                        except Exception as e:
                            print(f"⚠ Error running install-service.sh: {e}")
                            print("Falling back to manual service restart...")

                    if not services_restarted:
                        try:
                            result = subprocess.run(['systemctl', 'is-active', 'ovbuddy'],
                                                  capture_output=True, text=True, timeout=5)
                            if result.stdout.strip() == 'active':
                                print("Restarting services manually...")
                                subprocess.run(['sudo', '-n', 'systemctl', 'restart', 'ovbuddy'],
                                             timeout=10, check=False)
                                web_check = subprocess.run(['systemctl', 'is-active', 'ovbuddy-web'],
                                                          capture_output=True, text=True, timeout=5)
                                if web_check.stdout.strip() == 'active':
                                    subprocess.run(['sudo', '-n', 'systemctl', 'restart', 'ovbuddy-web'],
                                                 timeout=10, check=False)
                                    print("✓ ovbuddy and ovbuddy-web services restarted")
                                else:
                                    print("✓ ovbuddy service restarted (ovbuddy-web not active)")
                                wifi_check = subprocess.run(['systemctl', 'is-active', 'ovbuddy-wifi'],
                                                           capture_output=True, text=True, timeout=5)
                                if wifi_check.stdout.strip() == 'active':
                                    subprocess.run(['sudo', '-n', 'systemctl', 'restart', 'ovbuddy-wifi'],
                                                 timeout=10, check=False)
                                    print("✓ ovbuddy-wifi service also restarted")
                                render_rebooting_screen(display, test_mode=test_mode_arg)
                                time.sleep(2)
                                try:
                                    if not test_mode_arg:
                                        subprocess.Popen(
                                            ['sudo', '-n', 'systemctl', 'reboot'],
                                            stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL,
                                            start_new_session=True
                                        )
                                finally:
                                    sys.exit(0)
                        except Exception as e:
                            print(f"⚠ Could not restart services automatically: {e}")
                            print("Please restart manually:")
                            print("  sudo systemctl restart ovbuddy")
                            print("  sudo systemctl restart ovbuddy-web")
                            print("  sudo bash install-service.sh  # To update service files")
                else:
                    print("\n✗ Update failed, continuing with current version")
            else:
                print(f"\n📦 Update available: v{VERSION} -> v{latest_version}")
                print("Auto-update is disabled. Use the web interface to update manually.")
        else:
            print("✓ Running the latest version")
    except Exception as e:
        print(f"Error during update check: {e}")
        print("Continuing with current version...")
    print("="*50 + "\n")


def main(test_mode_arg=False, disable_web=False, display=None, skip_boot_qr=False):
    global refresh_triggered, config_reload_needed, update_triggered, update_target_version

    load_config()

    if display is None:
        display = init_display_hardware()

    # Don't block the display on GitHub/update checks when launcher already showed boot QR.
    defer_updates = skip_boot_qr or os.environ.get("OVBUDDY_DEFER_UPDATE_CHECK", "").strip() in ("1", "true", "yes")
    if defer_updates:
        print("Deferring startup update check (display first)")
        threading.Thread(
            target=_run_startup_update_check,
            args=(display, test_mode_arg),
            daemon=True,
            name="startup-update-check",
        ).start()
    else:
        _run_startup_update_check(display, test_mode_arg)

    # Optionally start web server / Bonjour
    if not disable_web:
        start_web_server()

    # Set up signal handler for USR1 (refresh trigger)
    signal.signal(signal.SIGUSR1, signal_handler)

    if test_mode_arg:
        print("Running with MOCK DATA (--test argument)")
        try:
            station_hint = STATIONS[0] if isinstance(STATIONS, list) and STATIONS else STATIONS
        except Exception:
            station_hint = ""
        if station_hint:
            print(f"Using configured station (mock): {station_hint}\n")
        else:
            print("Using configured station(s) (mock)\n")
    
    # Display is already initialized earlier (before update check)
    first_successful_fetch = False  # Track if we've done first successful fetch

    update_count = 0
    last_was_successful = False  # Track if last fetch was successful (no error)
    is_first_refresh = True  # Track if this is the very first refresh attempt
    last_ap_active = None  # Track AP state transitions for cleaner logs
    last_ap_screen_key = None  # Avoid re-rendering AP QR screen unnecessarily
    
    # For eink displays: track previous data to avoid unnecessary updates
    last_departures_hash = None  # Store a hashable representation of departures
    last_error_msg = None  # Store previous error message
    try:
        while True:
            # If the web UI requested a one-shot on-screen message, show it first.
            ui_event = _read_ui_event()
            if ui_event:
                render_action_screen(
                    display,
                    title=ui_event.get("title", "Action"),
                    message=ui_event.get("message", ""),
                    test_mode=test_mode_arg
                )
                # Keep it visible briefly, then clear and resume normal loop
                time.sleep(int(ui_event.get("duration", 5) or 5))
                _clear_ui_event()
                continue

            # Check for update trigger (from web interface)
            if update_triggered:
                target_version = update_target_version
                update_triggered = False
                update_target_version = None
                
                print("\n" + "="*50)
                print(f"UPDATE TRIGGERED FROM WEB INTERFACE")
                print(f"Target version: {target_version}")
                print("="*50)
                
                if perform_update(UPDATE_REPOSITORY_URL, target_version, display=display, test_mode=test_mode_arg):
                    print("\n✓ Update successful!")
                    print("Reinstalling services and restarting...")
                    
                    # Get current directory (where install-service.sh should be)
                    current_dir = _DIST_DIR
                    install_script = os.path.join(current_dir, "install-service.sh")
                    
                    # Try to reinstall services using install-service.sh
                    services_restarted = False
                    
                    if os.path.exists(install_script):
                        print("Found install-service.sh, attempting to reinstall services...")
                        try:
                            # Check if we're running as a systemd service
                            result = subprocess.run(['systemctl', 'is-active', 'ovbuddy'], 
                                                  capture_output=True, text=True, timeout=5)
                            if result.stdout.strip() == 'active':
                                print("Detected systemd service, running install-service.sh...")
                                install_result = subprocess.run(
                                    ['sudo', '-n', 'bash', install_script],
                                    cwd=current_dir,
                                    capture_output=True,
                                    text=True,
                                    timeout=60
                                )
                                
                                if install_result.returncode == 0:
                                    print("✓ Services reinstalled and restarted successfully")
                                    services_restarted = True
                                    render_rebooting_screen(display, test_mode=test_mode_arg)
                                    time.sleep(2)
                                    try:
                                        if not test_mode_arg:
                                            subprocess.Popen(
                                                ['sudo', '-n', 'systemctl', 'reboot'],
                                                stdout=subprocess.DEVNULL,
                                                stderr=subprocess.DEVNULL,
                                                start_new_session=True
                                            )
                                    finally:
                                        sys.exit(0)
                                else:
                                    print(f"⚠ install-service.sh failed (exit code {install_result.returncode})")
                                    print("Falling back to manual service restart...")
                        except Exception as e:
                            print(f"⚠ Error running install-service.sh: {e}")
                            print("Falling back to manual service restart...")
                    
                    # Fallback: manually restart both services
                    if not services_restarted:
                        try:
                            result = subprocess.run(['systemctl', 'is-active', 'ovbuddy'], 
                                                  capture_output=True, text=True, timeout=5)
                            if result.stdout.strip() == 'active':
                                print("Restarting services manually...")
                                subprocess.run(['sudo', '-n', 'systemctl', 'restart', 'ovbuddy'], 
                                             timeout=10, check=False)
                                web_check = subprocess.run(['systemctl', 'is-active', 'ovbuddy-web'], 
                                                          capture_output=True, text=True, timeout=5)
                                if web_check.stdout.strip() == 'active':
                                    subprocess.run(['sudo', '-n', 'systemctl', 'restart', 'ovbuddy-web'], 
                                                 timeout=10, check=False)
                                    print("✓ Both services restarted")
                                else:
                                    print("✓ ovbuddy service restarted (ovbuddy-web not active)")
                                
                                render_rebooting_screen(display, test_mode=test_mode_arg)
                                time.sleep(2)
                                try:
                                    if not test_mode_arg:
                                        subprocess.Popen(
                                            ['sudo', '-n', 'systemctl', 'reboot'],
                                            stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL,
                                            start_new_session=True
                                        )
                                finally:
                                    sys.exit(0)
                        except Exception as e:
                            print(f"⚠ Could not restart services automatically: {e}")
                            print("Please restart manually:")
                            print("  sudo systemctl restart ovbuddy")
                            print("  sudo systemctl restart ovbuddy-web")
                else:
                    print("\n✗ Update failed, continuing with current version")
                    # Error will be visible in web interface via version status endpoint
            
            # Check for config reload
            if config_reload_needed:
                load_config()
                config_reload_needed = False
                print("Configuration reloaded from file")
                # Trigger immediate refresh to show new config
                refresh_triggered = True
            
            # Check for trigger file (alternative method)
            script_dir = _DIST_DIR
            trigger_file = os.path.join(script_dir, ".refresh_trigger")
            if os.path.exists(trigger_file):
                refresh_triggered = True
                os.remove(trigger_file)  # Remove trigger file
            
            # Check for config reload trigger file
            config_reload_trigger_file = os.path.join(script_dir, ".config_reload_trigger")
            if os.path.exists(config_reload_trigger_file):
                load_config(force=True)
                config_reload_needed = False  # Clear flag if it was set
                refresh_triggered = True  # Trigger immediate refresh to show new config
                os.remove(config_reload_trigger_file)  # Remove trigger file
                print("Configuration reloaded from trigger file")
            
            # Periodically check for config file changes
            load_config()  # This will only reload if file was modified

            # If we're in Access Point mode, keep the QR/AP screen pinned and
            # skip the departure board / API fetches until AP mode ends.
            ap_active_now = is_access_point_mode_active()
            if ap_active_now:
                if last_ap_active is not True:
                    print("\n[Access Point mode detected] Pinning QR screen (SSID/password) until WiFi is configured.")
                last_ap_active = True
                # Only re-render if AP UI info changes (SSID/password visibility/IP).
                ap_info = get_access_point_ui_info()
                pwd_display = ap_info["password"] if ap_info.get("display_password") else ("********" if ap_info.get("password") else "")
                ap_screen_key = (ap_info.get("ssid", ""), pwd_display, bool(ap_info.get("display_password")), ap_info.get("ip", ""))

                if last_ap_screen_key != ap_screen_key:
                    try:
                        render_qr_code(display, test_mode=test_mode_arg)
                    except Exception as e:
                        print(f"Error displaying AP QR screen: {e}")
                    last_ap_screen_key = ap_screen_key

                # Poll AP mode periodically; avoid e-ink flashing by not re-rendering.
                # Keep simulator window responsive while waiting.
                for _ in range(5):
                    display.pump()
                    time.sleep(1)
                continue
            else:
                if last_ap_active is True:
                    print("\n[Access Point mode exited] Resuming normal departure display.")
                last_ap_active = False
                last_ap_screen_key = None
            
            # If refresh triggered or normal interval, update
            if refresh_triggered:
                print("\n--- Immediate refresh triggered ---")
                refresh_triggered = False
            else:
                update_count += 1
                print(f"\n--- Update #{update_count} ---")
            
            # Use mock data if -test argument was provided
            if test_mode_arg:
                mock_data = generate_mock_departures()
                # Add station name to each departure (same as real API)
                mock_station = STATIONS[0] if isinstance(STATIONS, list) and STATIONS else STATIONS
                if not isinstance(mock_station, str):
                    mock_station = str(mock_station)
                for dep in mock_data:
                    dep["_station"] = mock_station
                # Process mock data the same way as real API data
                # Filter by lines
                filtered = [entry for entry in mock_data if matches_line(entry["number"], LINES)]
                # Sort by departure time
                filtered.sort(key=lambda x: x["stop"]["departure"])
                # If no filtered results but we have departures, return all (same as real API)
                if not filtered and mock_data:
                    print("No matches for selected lines, showing all departures")
                    mock_data.sort(key=lambda x: x["stop"]["departure"])
                    departures = mock_data
                else:
                    departures = filtered
                error_msg = None
            else:
                departures, error_msg = fetch_departures(STATIONS)
            
            # Track if this is a successful fetch (has departures, no error message)
            is_successful = departures and error_msg is None
            
            # Determine if this is first successful fetch
            is_first_successful = first_successful_fetch == False and is_successful
            
            # If this is the first refresh, show QR code first (unless launcher already did)
            if is_first_refresh:
                # Show QR code if duration is > 0 (launcher may have shown it already at boot)
                if skip_boot_qr:
                    print("Boot IP/QR screen skipped (already shown by launcher)")
                elif QR_CODE_DISPLAY_DURATION > 0:
                    try:
                        print("Showing QR code...")
                        render_qr_code(display, test_mode=test_mode_arg)
                        print(f"Showing QR code for {QR_CODE_DISPLAY_DURATION} seconds...")
                        time.sleep(QR_CODE_DISPLAY_DURATION)
                        print("QR code display complete")
                    except Exception as e:
                        print(f"Error displaying QR code: {e}")
                        print("Continuing without QR code display...")
                else:
                    print("QR code display skipped (duration set to 0)")
                
                print("Fetching departures now...")
                # Mark that we've done the QR code display
                is_first_refresh = False
                # Continue to next iteration to fetch immediately
                continue
            
            # For eink displays: only update if data actually changed
            should_render = True
            if DISPLAY_TYPE == "eink":
                # Create a hashable representation of current departures
                if departures:
                    # Create a tuple of key departure info (line, destination, time)
                    current_departures_hash = tuple(
                        (
                            format_line_number(dep).strip(),
                            safe_ascii(clean_destination_name(dep.get("to", ""))),
                            dep["stop"]["departure"][11:16] if dep.get("stop", {}).get("departure") else "",
                            _format_delay_suffix(dep, for_terminal=False) or ""
                        )
                        for dep in departures[:MAX_DEPARTURES]
                    )
                else:
                    current_departures_hash = None
                
                # Check if data has changed
                data_changed = (
                    current_departures_hash != last_departures_hash or
                    error_msg != last_error_msg or
                    refresh_triggered or
                    is_first_successful
                )
                
                if not data_changed:
                    should_render = False
                    print("eInk: Data unchanged, skipping display update")
                else:
                    # Update tracking variables
                    last_departures_hash = current_departures_hash
                    last_error_msg = error_msg
            
            if should_render:
                render_board(departures, display, error_msg, 
                            is_first_successful=is_first_successful,
                            last_was_successful=last_was_successful,
                            test_mode=test_mode_arg)
            
            # Mark that we've done at least one refresh
            if is_first_refresh:
                is_first_refresh = False
            
            # Update tracking
            if is_successful and not first_successful_fetch:
                first_successful_fetch = True
                print("First successful fetch completed - will use partial refresh for future successful updates")
            
            # Update last_was_successful for next iteration
            last_was_successful = is_successful
            
            # For LCD displays, use higher refresh rate for smooth scrolling
            # For eInk displays with partial refresh, use low FPS (1-2 FPS) for smooth updates
            if DISPLAY_TYPE == "lcd" and LCD_REFRESH_RATE > 0:
                # Calculate frame time for LCD refresh rate
                frame_time = 1.0 / LCD_REFRESH_RATE
                slept = 0
                while slept < REFRESH_INTERVAL and not refresh_triggered:
                    # Re-render display at LCD refresh rate for smooth scrolling
                    render_board(departures, display, error_msg,
                                is_first_successful=False,  # Not first after initial render
                                last_was_successful=last_was_successful,
                                test_mode=test_mode_arg)
                    
                    # Sleep for one frame
                    time.sleep(frame_time)
                    slept += frame_time
                    
                    # Check for trigger file during sleep
                    if os.path.exists(trigger_file):
                        refresh_triggered = True
                        os.remove(trigger_file)
                        break
                    
                    # Keep display responsive (for simulator)
                    display.pump()
            elif DISPLAY_TYPE == "eink" and USE_PARTIAL_REFRESH and EINK_PARTIAL_INTERVAL > 0:
                # eInk with partial refresh: use configured interval
                frame_time = EINK_PARTIAL_INTERVAL
                slept = 0
                while slept < REFRESH_INTERVAL and not refresh_triggered:
                    # Re-render display at low FPS for smooth partial updates
                    render_board(departures, display, error_msg,
                                is_first_successful=False,  # Not first after initial render
                                last_was_successful=last_was_successful,
                                test_mode=test_mode_arg)
                    
                    # Sleep for one frame
                    time.sleep(frame_time)
                    slept += frame_time
                    
                    # Check for trigger file during sleep
                    if os.path.exists(trigger_file):
                        refresh_triggered = True
                        os.remove(trigger_file)
                        break
                    
                    # Keep display responsive (for simulator)
                    display.pump()
            else:
                # eInk without partial refresh or low refresh rate: sleep normally, only render when new data arrives
                sleep_interval = 1  # Check every second
                slept = 0
                while slept < REFRESH_INTERVAL and not refresh_triggered:
                    display.pump()
                    time.sleep(sleep_interval)
                    slept += sleep_interval
                    # Check for trigger file during sleep
                    if os.path.exists(trigger_file):
                        refresh_triggered = True
                        os.remove(trigger_file)
                        break
    except KeyboardInterrupt:
        print("\nShutting down...")
    except Exception as e:
        print(f"Error in main loop: {e}")
        import traceback
        traceback.print_exc()
    finally:
        # Stop web server (if it was started)
        if not disable_web and FLASK_AVAILABLE:
            stop_web_server()
        
        # Only sleep/close display when we're done
        try:
            print("Putting display to sleep...")
            display.sleep()
        except Exception as e:
            print(f"Error putting display to sleep: {e}")

if __name__ == "__main__":
    # Parse command line arguments
    parser = argparse.ArgumentParser(description='OVBuddy e-ink display for public transport')
    parser.add_argument('-test', '--test', action='store_true', 
                        help='Run with mock data instead of fetching from API')
    parser.add_argument('--no-web', action='store_true',
                        help='Do not start the web server / Bonjour service (display only)')
    args = parser.parse_args()
    
    # Pass arguments to main function
    main(test_mode_arg=args.test, disable_web=args.no_web)
