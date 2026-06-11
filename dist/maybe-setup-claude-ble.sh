#!/bin/bash
# Run setup-claude-ble.sh only when ClaudeBuddy is the default app.
set -e
cd "$(dirname "$0")"
if python3 -c "import json,sys; c=json.load(open('config.json')); sys.exit(0 if 'claude' in str(c.get('default_app','')).lower() else 1)" 2>/dev/null; then
    exec sudo -n bash setup-claude-ble.sh
fi
