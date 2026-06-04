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
    return default_app, display_type


def main():
    app, display_type = read_default_app()
    dist = _script_dir()
    python = sys.executable

    if app == "ClaudeBuddy":
        if display_type != "lcd":
            print(
                "launcher: ClaudeBuddy requires display_type 'lcd' in config.json "
                f"(current: {display_type!r}). Exiting."
            )
            sys.exit(1)
        pkg_init = os.path.join(dist, "claude_buddy", "__init__.py")
        if not os.path.isfile(pkg_init):
            print(f"launcher: ClaudeBuddy package not found: {pkg_init}")
            sys.exit(1)
        print("launcher: starting ClaudeBuddy")
        os.chdir(dist)
        # Run as module so `import claude_buddy` resolves (not when executing __main__.py by path)
        os.execv(python, [python, "-m", "claude_buddy"])
    else:
        target = os.path.join(dist, "ovbuddy.py")
        print("launcher: starting OVBuddy")
        os.execv(python, [python, target, "--no-web"])


if __name__ == "__main__":
    main()
