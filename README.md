# OVBuddy

OVBuddy is a Raspberry Pi display project with two modes:

- **OVBuddy** — Swiss public transport departure display on a Waveshare 2.13" e-ink screen
- **ClaudeBuddy** — An animated desk-pet on a Waveshare 1.44" LCD HAT (128×128 RGB) that mirrors your Claude Desktop or Claude Code session in real time

![Technical illustration of the device this software can be used on.](assets/device.jpg)


## Quick start

### 1) Prepare the SD card

Option A (recommended): use the helper script (macOS-focused):

```bash
cd scripts
./setup-sd-card.sh
```

Optional non-interactive config:

```bash
cp env.example .env
# edit .env
```

### 2) Boot the Pi

Insert the SD card and power on. Wait ~5–6 minutes for first boot + automatic reboot.

You should see something like this when public transport lines have been configured.

![Mocked testing data](assets/test-output.jpg)

### 3) Deploy OVBuddy

Create `.env` in the project root:

```bash
cat > .env <<'EOF'
PI_HOST=ovbuddy.local
PI_USER=pi
PI_PASSWORD=your_password
EOF
```

Then deploy:

```bash
cd scripts
./deploy.sh
```

After the first deploy that installs ClaudeBuddy BLE deps (`bless` compiles **dbus-fast** on the Pi), run `./scripts/retrieve-dbus-fast.sh` once to cache the wheel for faster future deploys — see [`doc/DBUS_FAST_INSTALLATION.md`](doc/DBUS_FAST_INSTALLATION.md).

Useful flags:
- `-main`: deploy `ovbuddy.py` (+ web UI assets) only
- `-reboot`: reboot after deploy and verify services

## Web interface (port 8080)

- **Normal network**: `http://ovbuddy.local:8080` (or `http://<pi-ip>:8080`)
- **AP fallback** (default): `http://192.168.4.1:8080`

### Web login (Basic Auth)

Credentials come from a plain text file on the Pi’s boot partition:
- **Path**: `/boot/firmware/ovbuddy-web-auth.txt` (newer images) or `/boot/ovbuddy-web-auth.txt` (older)
- **Default**: if missing/invalid, OVBuddy creates `admin` / `password`

## Configuration (`config.json`)

Primary settings live in `/home/<PI_USER>/ovbuddy/config.json` (stations, refresh interval, AP fallback, etc.). Defaults are shipped in `dist/config.json`.

Use `default_app` (`OVBuddy` or `ClaudeBuddy`) to choose which app starts on boot; change it in the web UI under **Application** or in `config.json`.

## ClaudeBuddy

ClaudeBuddy turns the Pi into an animated desk-pet that reflects what Claude is doing — idle, thinking, waiting for approval — live on the 128×128 LCD HAT.

### Enable

In `config.json` (or the web UI **Application** section):

```json
"default_app": "ClaudeBuddy",
"display_type": "lcd"
```

Then restart: `sudo systemctl restart ovbuddy`

### Connect to Claude Desktop (BLE)

ClaudeBuddy advertises over BLE as `Claude-XXXX`. Pair **only from Claude Desktop**:

1. Claude → **Help → Troubleshooting → Enable Developer Mode**
2. **Developer → Open Hardware Buddy… → Connect**
3. Select your device (e.g. `Claude-507E`)

### Connect to Claude Code (Terminal Buddy)

Two options — both documented in [`doc/TERMINAL_BUDDY.md`](doc/TERMINAL_BUDDY.md):

| | Option A — BLE bridge | Option B — HTTP hooks |
|---|---|---|
| **How** | `tools/mac-bridge/bridge.py` as an MCP server | `.claude/hooks/terminal_buddy.py` via Claude Code hooks |
| **Approve/deny from Pi** | Yes — buttons feed back to Claude Code | No |
| **Mac dependency** | `pip3 install bleak` | None (stdlib only) |

**Option A** (recommended): set `claude_buddy_source: "ble"` on the Pi, then add the bridge as an MCP server in `.claude/settings.json` (already present in this repo).

**Option B**: set `claude_buddy_source: "terminal"` on the Pi. Hooks in `.claude/settings.json` POST session state to the Pi's Flask endpoint.

### LCD controls

| Control | Action |
|---------|--------|
| Joystick press | Approve permission request |
| KEY2 | Deny permission request |
| KEY3 | Toggle screen off |
| KEY1 short | Cycle display screens |
| KEY1 long | Open menu |
| Joystick up/down | Scroll transcript |

See [`doc/CLAUDE_BUDDY.md`](doc/CLAUDE_BUDDY.md) for full setup, pairing troubleshooting, simulator, and species docs.

## Documentation

- [`doc/SD_CARD_SETUP.md`](doc/SD_CARD_SETUP.md)
- [`doc/DEPLOYMENT.md`](doc/DEPLOYMENT.md)
- [`doc/WEB_INTERFACE.md`](doc/WEB_INTERFACE.md)
- [`doc/CONFIGURATION.md`](doc/CONFIGURATION.md)
- [`doc/TERMINAL_PREVIEW.md`](doc/TERMINAL_PREVIEW.md)
- [`doc/SIMULATOR.md`](doc/SIMULATOR.md)
- [`doc/TROUBLESHOOTING.md`](doc/TROUBLESHOOTING.md)
- [`doc/CLAUDE_BUDDY.md`](doc/CLAUDE_BUDDY.md)
- [`doc/TERMINAL_BUDDY.md`](doc/TERMINAL_BUDDY.md)
- [`doc/ZEROCONF_INSTALLATION.md`](doc/ZEROCONF_INSTALLATION.md)
- [`doc/DBUS_FAST_INSTALLATION.md`](doc/DBUS_FAST_INSTALLATION.md)

