# ClaudeBuddy – User Manual

V1.0 - Released Q2 2026

AI Companion Display for Claude Desktop & Claude Code

---

## Table of Contents

1. [Important Safety Instructions](#1-important-safety-instructions)
2. [Introduction](#2-introduction)
3. [Device Overview](#3-device-overview)
4. [Initial Setup](#4-initial-setup)
   - Step 1: Power On
   - Step 2: Wi-Fi Configuration (Access Point Mode)
   - Step 3: Pairing with Claude
5. [Daily Use](#5-daily-use)
6. [Display Modes](#6-display-modes)
7. [Troubleshooting](#7-troubleshooting)
8. [Technical Specifications](#8-technical-specifications)
9. [Regulatory & Disposal](#9-regulatory--disposal)
   - Disclaimer

---

## 1. Important Safety Instructions

> **⚠️ Please read these instructions carefully before using the device. ⚠️**

- **Mostly vibe-coded firmware:** This is a handcrafted IoT device running
  open-source firmware. It allows certain sudo-commands without a password.
  We *highly recommend* only connecting it to non-sensitive networks — Claude
  is already watching over your shoulder, no need to let strangers join.

- **Indoor Use Only:** ClaudeBuddy is not waterproof. Keep it away from rain,
  humidity, and spilled coffee (especially while Claude is writing your tests).

- **Power Supply:** Only use a high-quality microUSB or USB-C cable with a 5V
  power adapter (standard phone charger) or computer port. Using incorrect
  voltage may damage the electronics and upset the ASCII critter on screen.

- **Choking Hazard:** This device contains small components and is not a toy
  *(though watching it wiggle when Claude finishes a task is admittedly
  entertaining)*. Keep out of reach of children and pets.

- **Thermal Safety:** Do not expose the device to extreme heat (over
  45°C/113°F) or direct sunlight for extended periods.

- **Screen Care:** The 1.44" LCD display is fragile. Do not apply pressure to
  the screen or drop the device.

---

## 2. Introduction

Thank you for choosing **ClaudeBuddy**. This device is a physical companion
display for Claude Desktop and Claude Code. It shows you what Claude is doing
in real time through an animated ASCII character that reacts to Claude's
activity states — sleeping, thinking, working, or waiting for your approval.

It connects to Claude via Bluetooth Low Energy (BLE) from Claude Desktop, or
via Wi-Fi HTTP hooks from Claude Code, and lets you approve or deny permission
requests directly from the device using its physical buttons — without ever
touching your keyboard.

**What's in the box:**

- ClaudeBuddy Device (Raspberry Pi + Waveshare 1.44" LCD HAT)
- microUSB Power Cable
- Pre-flashed microSD card
- Quick Start Guide

---

## 3. Device Overview

- **LCD Display:** 128×128 RGB colour screen showing Claude's activity state,
  status messages, token counts, and an animated ASCII character.
- **KEY1:** Cycle display modes (short press) / Open menu (long press).
- **KEY2:** Deny a permission request.
- **KEY3:** Turn the screen on or off.
- **5-Way Joystick:** Approve requests (press) / Scroll messages (up/down) /
  Change settings (left/right).
- **microUSB / USB-C Port:** Power input (5V).
- **LED Light:** Indicates CPU activity and SD card access.

```
                        LCD Display (128×128)
                       ┌─────────────────────┐
               KEY1 ──►│  Claude-507E    [●] │
               KEY2 ──►│  "Writing tests..."  │
               KEY3 ──►│                     │
                        │       /\_/\         │
                        │      ( o.o )        │
                        │       > ^ <         │
                        │   T3 W0    [busy]   │
                        └─────────────────────┘
                               │││││
                           Joystick (5-way)

          microUSB / USB-C                  LED Light
          (Power, 5V)                       (CPU Status)
```

---

## 4. Initial Setup

Your device is pre-flashed and ready to go. The only thing you need to do is
connect it to power and pair it with Claude.

### Step 1: Power On

Connect the microUSB cable to ClaudeBuddy and a power source. The device will
boot up and show a splash screen, followed by a QR code with its local IP
address once connected to Wi-Fi.

### Step 2: Wi-Fi Configuration (Access Point Mode)

1. If the device cannot find a known Wi-Fi network, it will enter
   **Access Point Mode**.
2. On your smartphone or PC, search for a Wi-Fi network named **"OVBuddy"**.
3. Connect to this network. A configuration page should open automatically.
   If it doesn't, navigate to `192.168.4.1:8080` or `claudebuddy.local:8080` in
   your web browser.
4. Scan for networks, select your preferred Wi-Fi, and enter the password.

| | |
|---|---|
| **Web UI:** `http://claudebuddy.local:8080` | **Default Login:** User: `admin` / Password: `password` |

### Step 3: Pairing with Claude

Run the **one-line installer** on your Mac. It sets up everything — the BLE
bridge for Claude Desktop and the HTTP hooks for Claude Code — globally, so
ClaudeBuddy works across all your projects automatically.

```bash
bash scripts/install-terminal-buddy-standalone.sh
```

> **Note:** The script requires Python 3.8+ and pip3. It automatically installs
> the `bleak` Bluetooth library into a dedicated virtual environment at
> `~/.claude-buddy/venv`. No other dependencies are needed.

**What the installer does (4 steps):**

| | File | Purpose |
|---|---|---|
| `[1/4]` | `~/.claude-buddy/bridge.py` | BLE MCP server — connects Claude Desktop / Claude Code to ClaudeBuddy over Bluetooth |
| `[2/4]` | `~/.claude-buddy/terminal_buddy.py` | HTTP hook — sends Claude Code session events to the Pi over Wi-Fi |
| `[3/4]` | *(venv)* | Installs `bleak` into `~/.claude-buddy/venv` if not already available |
| `[4/4]` | `~/.claude.json` + `~/.claude/settings.json` | Registers the BLE bridge as a global MCP server and the HTTP hook for all Claude Code sessions |

After the installer finishes, **(re)start Claude Code or Claude Desktop**. The
BLE bridge launches automatically with every session and scans for the nearest
ClaudeBuddy device. On first run, macOS will ask for Bluetooth permission —
grant it.

**Connecting via Claude Desktop (BLE):**

ClaudeBuddy does **not** appear in macOS System Settings → Bluetooth. Pair
exclusively from within the Claude Desktop app:

1. **Help → Troubleshooting → Enable Developer Mode**
2. **Developer → Open Hardware Buddy…** → **Connect**
3. Select the device listed as **`Claude-XXXX`** (the last 4 digits of the
   Pi's Bluetooth MAC address, e.g. `Claude-507E`). Developer Mode must
   remain enabled for the connection to stay active.

**Connecting via Claude Code (Terminal/HTTP):**

No pairing required — the HTTP hook sends events over Wi-Fi automatically
once the installer has run.

**Optional — if mDNS (`claudebuddy.local`) doesn't resolve on your network:**

Create `~/.claude-buddy/.env` and add your Pi's IP address:

```bash
CLAUDE_BUDDY_PI_URL=http://192.168.1.42:8080
```

You can also set a passcode here to match the one configured on the Pi:

```bash
CLAUDE_BUDDY_PASSCODE=mysecret
```

**On the Pi** — set `claude_buddy_source` in `config_claudebuddy.json`
(or via the web UI at `claudebuddy.local:8080`):

| Value | Behaviour |
|---|---|
| `"ble"` *(default)* | BLE bridge only — full parity with Claude Desktop, approve/deny buttons work |
| `"terminal"` | HTTP hooks only — no Bluetooth needed, Wi-Fi only |
| `"both"` | Both active; whichever delivers the first heartbeat wins |

**Tip — project-specific install:** to also create a `.claude/settings.json`
stub in a specific project folder, pass it as an argument:

```bash
bash scripts/install-terminal-buddy-standalone.sh --project /path/to/my-project
```

---

## 5. Daily Use

Once connected, ClaudeBuddy runs autonomously. The ASCII character on screen
reflects Claude's current state:

| State | What it means | Character behaviour |
|---|---|---|
| **SLEEP** | No active Claude session | Eyes closed, idle |
| **IDLE** | Session open, Claude waiting | Relaxed, blinking |
| **BUSY** | Claude is actively working | Animated, energetic |
| **ATTENTION** | Waiting for your permission | Alert, highlighted |
| **CELEBRATE** | You just approved something | Joyful animation |
| **DIZZY** | Something went sideways | Wobbly |
| **HEART** | ❤️ | Very happy |

**Approving / Denying permission requests:**

When Claude needs your permission (e.g. to run a shell command or write a
file), the screen switches to an **APPROVE?** panel showing the tool name and
a hint about what Claude wants to do.

| Action | Control |
|---|---|
| **Approve** (once) | Press joystick |
| **Deny** | Press KEY2 |

The character will celebrate briefly after an approval, then return to its
normal state.

**Status indicators (top bar in Normal mode):**

| Indicator | Meaning |
|---|---|
| Green dot | BLE connected & authenticated |
| Orange dot | BLE connected, not yet authenticated |
| Red dot | Not connected |
| `T3 W1` | 3 total tasks, 1 waiting for permission |

---

## 6. Display Modes

Press **KEY1** to cycle through the five display modes:

### Normal (default)
Shows the BLE/connection status bar, Claude's last message, and the animated
ASCII character. A `!` indicator appears in the bottom-right when a permission
is pending.

### Pet
Full-screen view of the ASCII character — no status bar, just your companion.

### Info
Shows today's token count, Claude's last status message, and your owner name
(if set during pairing).

### WiFi
Shows the current Wi-Fi SSID, IP address, and the local web URL
(`hostname.local:8080`) for accessing the configuration portal.

### Config
Lets you change settings directly on the device using the joystick:

| Setting | Control |
|---|---|
| **Species** (character skin) | Joystick left / right |
| **Source mode** (ble / terminal / both) | Joystick left / right |

Settings are saved automatically when changed.

**Menu (KEY1 long press):**

Brings up a quick-access overlay with: Species, Bright, Reset, BT info.
Navigate with the joystick and confirm with joystick press or KEY1.

---

## 7. Troubleshooting

- **Character is always sleeping / "waiting...":** The installer may not have
  run yet, or the hooks/MCP server aren't registered. Re-run the installer:
  ```
  bash scripts/install-terminal-buddy-standalone.sh
  ```
  Then restart Claude Code or Claude Desktop. You can verify the hook is
  working by checking `~/.claude/settings.json` for `terminal_buddy.py`
  entries under `hooks`.

- **BLE won't connect:** ClaudeBuddy does not appear in macOS System
  Settings → Bluetooth. You must connect from Claude Desktop:
  **Help → Troubleshooting → Enable Developer Mode**, then
  **Developer → Open Hardware Buddy… → Connect** and select `Claude-XXXX`.
  Make sure macOS has granted Bluetooth permission to Claude
  (System Settings → Privacy & Security → Bluetooth). If you paired before,
  remove stale `Claude-*` entries from Bluetooth settings and use
  **Hardware Buddy → Forget**, then reconnect. Developer Mode must remain
  enabled.

- **`bleak` not found / BLE bridge fails to start:** The installer creates a
  venv at `~/.claude-buddy/venv`. If it failed silently, run manually:
  ```
  python3 -m venv ~/.claude-buddy/venv
  ~/.claude-buddy/venv/bin/pip install bleak
  ```
  The HTTP hooks path (`terminal_buddy.py`) works without `bleak` and does not
  require Bluetooth at all.

- **Auth keeps failing / bridge connects but display stays in SLEEP:** If you
  have a `claude_buddy_passcode` set in `config_claudebuddy.json` on the Pi,
  the same value must be in `~/.claude-buddy/.env` as
  `CLAUDE_BUDDY_PASSCODE=<value>`. A mismatch silently drops heartbeats. If
  no passcode is configured on the Pi, no passcode is needed on the Mac side
  either.

- **Screen is blank:** KEY3 may have been pressed. Press KEY3 again to
  re-enable the display. If still blank, check the USB power connection.

- **Wi-Fi not connecting:** Power-cycle the device and follow the Access Point
  Mode setup again (Step 2). Ensure you're on a 2.4GHz network.

- **Permission approval not reaching Claude Code:** Check that
  `claudebuddy.local:8080` is reachable from your Mac. The Flask API endpoint
  `/api/terminal-buddy/heartbeat` must not require authentication for the
  hooks to work (this is the default configuration).

---

## 8. Technical Specifications

| | |
|---|---|
| **Microcontroller** | Raspberry Pi (Zero 2W / 3B+ / 4) |
| **Display** | Waveshare 1.44" LCD HAT, 128×128 RGB (ST7735) |
| **Connectivity** | 2.4GHz Wi-Fi + Bluetooth Low Energy 4.0+ |
| **BLE Profile** | Nordic UART Service (NUS) |
| **Input** | 3 push buttons + 5-way joystick (GPIO) |
| **Input Voltage** | 5V DC (microUSB / USB-C) |
| **Firmware** | Based on SecretGnome/OVBuddy + Anthropic/claude-desktop-buddy open-source software |

---

## 9. Regulatory & Disposal

- **WEEE Compliance:** Do not dispose of this device in household waste.
  Please take it to a designated collection point for electronic recycling.

- **Open Source:** This project utilises open-source software. For source code
  and contributions, visit:
  `https://github.com/SecretGnome/OVBuddy`

- **BLE Notice:** This device uses Bluetooth Low Energy radio. Use in
  accordance with local regulations.

---

### Disclaimer

*This device is provided "as is." While it faithfully reflects Claude's
reported activity states, the manufacturer is not responsible for tasks
approved or denied, code written or deleted, PRs merged or closed, or any
other consequences of Claude's actions — however enthusiastically the ASCII
character may have celebrated them.*
