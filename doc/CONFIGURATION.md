# Configuration

Configuration lives in **three JSON files** next to `ovbuddy.py` (e.g. in `/home/<user>/ovbuddy/`):

| File | Scope |
| --- | --- |
| `config.json` | General/device settings: display, WiFi/AP, auto-update, `default_app` |
| `config_ovbuddy.json` | OVBuddy (transit) app settings |
| `config_claudebuddy.json` | ClaudeBuddy app settings |

The repository ships defaults in `dist/config.json`, `dist/config_ovbuddy.json` and `dist/config_claudebuddy.json`.

In memory the three files are merged into a single configuration; on save, each
setting is written back to the file that owns it. The web UI continues to expose
all settings together. For backwards compatibility, keys found in a legacy
single `config.json` are still read and are migrated into the correct file the
next time the configuration is saved.

> **SD card deploy** (`scripts/deploy-sd.sh`) always ships `config*.json` and
> prints the bundled `default_app` before eject. **WiFi**: if `last_wifi_ssid`
> is set in `dist/config.json`, those credentials are deployed to the Pi;
> otherwise existing Pi WiFi is preserved. Use `--override-wifi` to always push
> dist WiFi, or `--preserve-wifi` to always keep the Pi's. Use `--with-config`
> only to also deploy `web_settings.json`.
> After boot, check `/boot/firmware/ovbuddy-deploy.log` on the SD card (re-insert
> in Mac) if the deploy did not apply.
>
> **Boot IP/QR screen**: `launcher.py` shows the web-config QR/IP screen for
> every app before starting OVBuddy or ClaudeBuddy. Duration:
> `qr_code_display_duration` in `config.json`.

## General/device settings — `config.json` (and defaults)

- `default_app` (string): `"OVBuddy"` or `"ClaudeBuddy"` — which app the display service starts (via `launcher.py`). Changing this requires restarting the `ovbuddy` systemd service. ClaudeBuddy requires `display_type: "lcd"`. See [`doc/CLAUDE_BUDDY.md`](CLAUDE_BUDDY.md).
- `display_type` (string): `"eink"` (default) or `"lcd"`
- `qr_code_display_duration` (seconds): `10`
- `inverted` (bool): `false`
- `lcd_refresh_rate` (FPS): `30`

## OVBuddy settings — `config_ovbuddy.json` (and defaults)

- `stations` (array of strings): `["Zürich Saalsporthalle", "Zürich, Saalsporthalle"]`
- `lines` (array of strings): `["S4", "T13", "T5"]`
- `refresh_interval` (seconds): `20`
- `max_departures` (int): `6`
- `departure_layout` (string): `"1row"` or `"2row"`
- `destination_scroll` (bool), `force_scroll` (bool), `scroll_speed_factor` (float)
- `destination_prefixes_to_remove` (array), `destination_exceptions` (array)

## ClaudeBuddy settings — `config_claudebuddy.json` (and defaults)

- `claude_buddy_device_name` (string): BLE advertisement prefix (default `"Claude"`)
- `claude_buddy_species` (int): species index 0–17 (default `0`)
- `claude_buddy_source` (string): `"ble"`, `"terminal"` or `"both"`
- `claude_buddy_mock_ble` (bool), `claude_buddy_pi_url` (string), `claude_buddy_passcode` (string)

### Display orientation

- `display_orientation` (string): one of `bottom` (default), `top`, `left`, `right`
- `flip_display` (bool): legacy compatibility; if `display_orientation` is set, it takes precedence
- `use_partial_refresh` (bool): `false`

### Auto-update

- `auto_update` (bool): `true`
- `update_repository_url` (string): `https://github.com/SecretGnome/OVBuddy`

### WiFi AP fallback

- `ap_fallback_enabled` (bool): `true`
- `ap_ssid` (string): `OVBuddy`
- `ap_password` (string): `password`
- `display_ap_password` (bool): `true`

The AP web UI is reachable at `http://192.168.4.1:8080`.

### Stored WiFi networks

These are maintained by the device/web UI:
- `last_wifi_ssid` (string)
- `last_wifi_password` (string)
- `known_wifis` (object)

## Example

`config.json` (general/device):

```json
{
  "default_app": "OVBuddy",
  "display_type": "eink",
  "display_orientation": "bottom",
  "use_partial_refresh": false,
  "ap_fallback_enabled": true,
  "ap_ssid": "OVBuddy",
  "ap_password": "password"
}
```

`config_ovbuddy.json`:

```json
{
  "stations": ["Zürich HB"],
  "lines": ["S4", "T13"],
  "refresh_interval": 30,
  "max_departures": 6
}
```

`config_claudebuddy.json`:

```json
{
  "claude_buddy_device_name": "Claude",
  "claude_buddy_species": 0,
  "claude_buddy_source": "ble"
}
```

## Note about `config_display_duration`

`dist/config.json` may include `config_display_duration`, but the current `dist/ovbuddy.py` does not read that key (it is ignored). It is preserved on save so existing files are not stripped.






