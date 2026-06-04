#!/usr/bin/env bash
# Run ClaudeBuddy in simulator mode (LCD 128x128 PNG + mock BLE).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DIST_DIR="${ROOT_DIR}/dist"
export PYTHONUNBUFFERED=1
export TEST_MODE=1
export OVBUDDY_OUTPUT=sim
export OVBUDDY_SIM_DISPLAY_TYPE=lcd
export OVBUDDY_SIM_WIDTH=128
export OVBUDDY_SIM_HEIGHT=128
export CLAUDE_BUDDY_MOCK_BLE=1
export OVBUDDY_SIM_OUT="${OVBUDDY_SIM_OUT:-${DIST_DIR}/sim-claude-buddy.png}"

cd "${DIST_DIR}"
python3 -m claude_buddy "$@"
