# ClaudeBuddy

ClaudeBuddy is a port of [claude-desktop-buddy](https://github.com/anthropics/claude-buddy) for the OVBuddy Raspberry Pi stack. It targets the **Waveshare 1.44" LCD HAT** (128×128 RGB) with **KEY1–3** and a **5-way joystick**, and pairs with Claude Desktop over BLE (Nordic UART).

## Enable ClaudeBuddy

1. Set in `config.json` (or the web UI **Application** section):
   - `default_app`: `"ClaudeBuddy"`
   - `display_type`: `"lcd"`
2. Restart the display service: `sudo systemctl restart ovbuddy`

The launcher ([`dist/launcher.py`](../dist/launcher.py)) shows the IP/QR web-config screen first (same as OVBuddy), then starts either OVBuddy or ClaudeBuddy based on `default_app`.

## Web UI

When **ClaudeBuddy** is selected as the default app, the config form hides OVBuddy transit fields and shows ClaudeBuddy-specific settings instead.

- **Default app** dropdown under config.json → Application
- **ClaudeBuddy settings**: BLE name prefix, species, optional **Mock BLE** (for UI testing without Claude Desktop)
- **Live status**: BLE connection, advertised name, persona, last message (from the display service)
- **Device web login** (Basic Auth) is unchanged — it secures the Pi config UI, not Claude Desktop (no Anthropic API key is stored on the Pi)
- After changing `default_app` or Mock BLE, confirm **restart display service** when prompted

Optional test input (no hardware):

```bash
curl -u admin:password -X POST http://claudebuddy.local:8080/api/claude-buddy/input \
  -H 'Content-Type: application/json' \
  -d '{"action":"approve"}'
```

## LCD HAT controls (default mapping)

| Control | Action |
|---------|--------|
| Joystick press | Approve (approval screen) / confirm |
| KEY2 | Deny (approval) |
| KEY3 | Toggle screen off |
| KEY1 short | Next screen / next pet page |
| KEY1 long | Open menu |
| Joystick up/down | Scroll transcript |
| Joystick left/right | Menu navigation |

GPIO pull-ups must be in `/boot/firmware/config.txt` (or `/boot/config.txt`):

```
gpio=6,19,5,26,13,21,20,16=pu
```

`scripts/deploy.sh` and SD card setup add this automatically.

## Pairing with Claude Desktop

ClaudeBuddy is a **BLE peripheral**. It will **not** show up in macOS **System Settings → Bluetooth** like a keyboard or speaker. Pair only from **Claude Desktop**:

1. Claude → **Help → Troubleshooting → Enable Developer Mode**
2. **Developer → Open Hardware Buddy…** → **Connect**
3. Select the device advertised as `Claude-XXXX` (last 4 digits of the Pi’s Bluetooth MAC, e.g. `Claude-507E`)

After deploy or config changes, restart the display service: `sudo systemctl restart ovbuddy`.

### Claude Desktop does not list the device

1. **Web UI Live status** must say **advertising** (not “not advertising”). If not:
   ```bash
   sudo bash ~/ovbuddy/setup-claude-ble.sh
   sudo systemctl restart ovbuddy
   ```
   (`deploy.sh` runs this automatically on full deploy.)
2. **macOS**: System Settings → Privacy & Security → Bluetooth → allow **Claude**. If you paired before, remove old `Claude-*` / `ovbuddy` entries under Bluetooth and in Hardware Buddy → Forget, then try again.
3. Keep the Pi **close** to the Mac; only one computer can use the buddy at a time.
4. Developer Mode must stay enabled in Claude.

See upstream [REFERENCE.md](https://github.com/anthropics/claude-buddy/blob/main/REFERENCE.md) for the wire protocol.

## Simulator (macOS / dev)

```bash
./scripts/run-claude-buddy-sim.sh
```

Uses mock BLE heartbeats and writes frames to `dist/sim-claude-buddy.png`.

## Species / characters

- 18 ASCII species are ported under `dist/claude_buddy/species/`
- Re-port from upstream: `python3 scripts/port-claude-buddy-species.py /path/to/claude-buddy/src/buddies`
- GIF characters: use Claude Desktop **folder push** into `~/ovbuddy/characters/` (not bundled in git)

## Troubleshooting

- **White or blank LCD after switching to ClaudeBuddy**: the panel often stays at OVBuddy’s white loading screen if the LCD backend never draws. On the Pi run:
  ```bash
  journalctl -u ovbuddy -b --no-pager | tail -80
  ```
  You want `ClaudeBuddy started (hardware_lcd, …)` and `LCD initialized (splash: ClaudeBuddy)`. If you see `terminal` or `failed to initialize LCD`, fix `luma.lcd` / SPI / GPIO (see [`doc/TROUBLESHOOTING.md`](TROUBLESHOOTING.md)). Redeploy and `sudo systemctl restart ovbuddy`.
- **ClaudeBuddy exits immediately**: `display_type` must be `lcd`; service exits if hardware LCD cannot be opened
- **Keys dead**: missing `gpio=6,19,5,26,13,21,20,16=pu` in config.txt — redeploy or add manually, reboot
- **BLE not advertising**: install `bluez`, `bleak`, `bless`; check `sudo systemctl status bluetooth`
- **Slow deploy / dbus-fast compile**: cache the pre-built wheel — see [`doc/DBUS_FAST_INSTALLATION.md`](DBUS_FAST_INSTALLATION.md) (`retrieve-dbus-fast.sh` after the first bless install)
- **Mock mode**: enable **Mock BLE** in the web UI or set `claude_buddy_mock_ble: true` in `config.json`, then restart the display service
