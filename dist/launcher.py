#!/usr/bin/env python3
"""Route display service to OVBuddy or ClaudeBuddy based on config.json default_app."""

import json
import os
import sys

CONFIG_FILE = "config.json"
VALID_APPS = {"ovbuddy": "OVBuddy", "claudebuddy": "ClaudeBuddy"}


def _script_dir():
    return os.path.dirname(os.path.abspath(__file__))


def read_default_app():
    config_path = os.path.join(_script_dir(), CONFIG_FILE)
    default_app = "OVBuddy"
    display_type = "eink"
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            raw = cfg.get("default_app", default_app)
            if isinstance(raw, str):
                key = raw.strip().lower().replace(" ", "").replace("_", "")
                default_app = VALID_APPS.get(key, raw.strip())
            display_type = str(cfg.get("display_type", display_type)).strip().lower()
        except (json.JSONDecodeError, OSError) as e:
            print(f"launcher: config read error ({e}), using OVBuddy")
    if default_app not in ("OVBuddy", "ClaudeBuddy"):
        print(f"launcher: unknown default_app={default_app!r}, falling back to OVBuddy")
        default_app = "OVBuddy"
    if display_type not in ("eink", "lcd"):
        print(f"launcher: WARNING unknown display_type={display_type!r} in config.json, defaulting to eink")
        display_type = "eink"
    return default_app, display_type


def main():
    dist = _script_dir()
    os.chdir(dist)
    if dist not in sys.path:
        sys.path.insert(0, dist)

    import ov_buddy.main as ovbuddy

    os.environ["OVBUDDY_DEFER_UPDATE_CHECK"] = "1"

    app, display_type = read_default_app()
    print(f"launcher: default_app={app}, display_type={display_type}")

    if app == "ClaudeBuddy" and display_type != "lcd":
        print(
            "launcher: ClaudeBuddy requires display_type 'lcd' in config.json "
            f"(current: {display_type!r}). Exiting."
        )
        sys.exit(1)

    if app == "ClaudeBuddy":
        pkg_init = os.path.join(dist, "claude_buddy", "__init__.py")
        if not os.path.isfile(pkg_init):
            print(f"launcher: ClaudeBuddy package not found: {pkg_init}")
            sys.exit(1)

    # Boot IP/QR screen once for every app (before handing off to OVBuddy or ClaudeBuddy).
    display = ovbuddy.run_boot_ip_qr_screen()

    if app == "ClaudeBuddy":
        print("launcher: starting ClaudeBuddy")
        from claude_buddy.main import run
        run(display=display, skip_boot_qr=True)
    else:
        print("launcher: starting OVBuddy")
        ovbuddy.main(test_mode_arg=False, disable_web=True, display=display, skip_boot_qr=True)


if __name__ == "__main__":
    main()
