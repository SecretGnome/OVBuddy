# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

OVBuddy is a Raspberry Pi display project with two modes:

- **OVBuddy**: Swiss public transport departure display on a Waveshare 2.13" e-ink screen
- **ClaudeBuddy**: A port of [claude-desktop-buddy](https://github.com/anthropics/claude-buddy) for the Waveshare 1.44" LCD HAT (128×128 RGB), connecting the Pi to Claude Desktop or Claude Code over BLE

`launcher.py` reads `config.json` and routes to the correct app on boot. All Pi files live in `dist/` and are deployed via `scp`.

## Common commands

### Deploy to Pi

```bash
cp env.example .env   # fill in PI_HOST, PI_USER, PI_PASSWORD (and optionally WIFI_SSID etc.)
./scripts/deploy.sh              # full deploy
./scripts/deploy.sh -main        # fast: deploy ovbuddy.py + web assets + claude_buddy/ only
./scripts/deploy.sh -reboot      # deploy, then reboot and verify services
./scripts/deploy.sh -f claude_buddy/render.py   # deploy a single file
```

After the first full deploy (which compiles `dbus-fast` on the Pi), run once:

```bash
./scripts/retrieve-dbus-fast.sh  # cache the compiled wheel for faster future deploys
```

### Run locally (macOS simulator)

```bash
./scripts/run-macos-sim.sh              # OVBuddy sim (writes PNG frames, opens HTTP viewer)
./scripts/run-macos-sim.sh --display-type lcd
./scripts/run-claude-buddy-sim.sh       # ClaudeBuddy sim (128×128 PNG + mock BLE)
```

### Logs and diagnostics

```bash
./scripts/check-pi-logs.sh              # tail ovbuddy service logs from the Pi
./scripts/check-logs.sh                 # same from within the Pi network
```

On the Pi directly:

```bash
journalctl -u ovbuddy -b --no-pager | tail -80
```

## Architecture

### Core package (`dist/core/`)

Shared infrastructure used by both apps.

| File | Role |
|---|---|
| `display.py` | Shared display backends (was `ovbuddy_display.py`) |
| `epd2in13_V4.py`, `epdconfig.py` | Waveshare e-ink driver |
| `eink_simulator.py` | PNG-based sim viewer for macOS dev |
| `wifi_monitor.py` | WiFi monitor and AP fallback daemon |
| `display_ap_info.py` | Displays AP info on e-ink when in AP mode |
| `gpio_cleanup.py` | GPIO pin release before service start |
| `eink_ready.py` | Boot ready screen (also standalone for SD card setup) |

Selected via `OVBUDDY_OUTPUT` env var or `OUTPUT_MODE` in `ov_buddy/main.py`:

| Backend | Usage |
|---|---|
| `hardware` | Waveshare e-ink (Pi) via `epd2in13_V4` |
| `hardware_lcd` | Waveshare LCD HAT (Pi) via `luma.lcd`/ST7735 |
| `terminal` | ANSI art in the terminal (macOS dev) |
| `sim` | Writes PIL frames to a PNG file (viewer via `core/eink_simulator.py`) |

`TEST_MODE=1` forces terminal/sim mode without hardware drivers.

### OVBuddy (`dist/ov_buddy/`)

| File | Role |
|---|---|
| `main.py` | Main app (was `ovbuddy.py`): fetches Swiss transport data, renders e-ink display, Flask web UI on port 8080 |
| `web.py` | Standalone web/Bonjour service (was `ovbuddy_web.py`) |
| `line_colors.json` | Transport line colour mappings |
| `templates/`, `static/` | Flask web UI assets |

Config lives in `dist/config.json` on the Pi.

### ClaudeBuddy (`dist/claude_buddy/`)

| File | Role |
|---|---|
| `main.py` | Main loop: BLE + terminal source, LCD rendering at configurable FPS |
| `state.py` | `AppState`, `Heartbeat`, `PersonaState` (SLEEP/IDLE/BUSY/ATTENTION/CELEBRATE/…) |
| `protocol.py` | NUS JSON line protocol (auth, heartbeat, character transfer) |
| `ble_server.py` | BLE peripheral using `bless`/BlueZ; mock mode when BLE unavailable |
| `render.py` | Renders PIL frames for the LCD HAT |
| `input.py` | Input event dispatch (button/joystick → state changes) |
| `lcd_hat_input.py` | GPIO polling for Waveshare LCD HAT buttons |
| `species/` | ASCII character species files; re-port from upstream with `scripts/port-claude-buddy-species.py` |

**Source modes** (`claude_buddy_source` in config):
- `"ble"` — receives heartbeats from Claude Desktop over Nordic UART Service BLE
- `"terminal"` — polls `.terminal_buddy_state.json` written by the Flask `/api/terminal-buddy/heartbeat` endpoint (Claude Code HTTP hooks path)
- `"both"` — whichever source delivers heartbeats first wins

### Mac bridge (`tools/mac-bridge/bridge.py`)

MCP stdio server for the **Terminal Buddy BLE** path. Claude Code spawns it automatically; it translates MCP tool-use events into BLE NUS JSON heartbeats and forwards Pi button presses back as permission decisions. Requires `pip3 install bleak`.

Configure in `.claude/settings.json`:

```json
{
  "mcpServers": {
    "buddy": {
      "command": "python3",
      "args": ["${CLAUDE_PROJECT_DIR}/tools/mac-bridge/bridge.py"]
    }
  }
}
```

Or use the standalone installer: `bash scripts/install-terminal-buddy-standalone.sh`.

## Configuration

Primary config: `dist/config.json` (deployed to `/home/<PI_USER>/ovbuddy/config.json`)

Key fields:

| Key | Values | Notes |
|---|---|---|
| `default_app` | `"OVBuddy"` / `"ClaudeBuddy"` | Which app `launcher.py` starts |
| `display_type` | `"eink"` / `"lcd"` | ClaudeBuddy requires `"lcd"` |
| `claude_buddy_source` | `"ble"` / `"terminal"` / `"both"` | Transport for ClaudeBuddy |
| `claude_buddy_mock_ble` | `true` / `false` | Mock BLE for UI testing without Claude Desktop |
| `claude_buddy_device_name` | string | BLE advertised name prefix (e.g. `"Claude"` → `Claude-507E`) |
| `claude_buddy_passcode` | string | Optional auth code for BLE pairing |
| `lcd_refresh_rate` | int (FPS) | ClaudeBuddy render rate |

ClaudeBuddy-specific overrides go in `dist/config_claudebuddy.json` (merged on top of `config.json` at runtime).

## Environment variables (local dev / sim)

| Variable | Effect |
|---|---|
| `TEST_MODE=1` | Skip hardware driver init |
| `OVBUDDY_OUTPUT=sim\|terminal\|hardware` | Override output backend |
| `CLAUDE_BUDDY_MOCK_BLE=1` | Start BLE in mock mode (idle heartbeats) |
| `CLAUDE_BUDDY_PASSCODE` | Passcode for BLE auth (also read from `.env`) |
| `CLAUDE_BUDDY_PI_URL` | Override Pi URL for HTTP hooks (Terminal Buddy Option B) |
| `OVBUDDY_SIM_OUT` | PNG output path for sim mode |

## BLE wire protocol

The NUS protocol uses newline-delimited JSON over Nordic UART Service UUIDs:
- Service: `6e400001-b5a3-f393-e0a9-e50e24dcca9e`
- RX (write): `6e400002-…`
- TX (notify): `6e400003-…`

Heartbeat packets contain `total`, `running`, `waiting`, `msg`, `tokens`. The Pi drives persona state from these fields (see `state.py:AppState.update_persona_from_heartbeat`). See upstream [REFERENCE.md](https://github.com/anthropics/claude-buddy/blob/main/REFERENCE.md) for the full protocol spec.
