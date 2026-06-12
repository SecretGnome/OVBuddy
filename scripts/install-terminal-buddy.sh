#!/bin/bash
# install-terminal-buddy.sh
#
# Sets up Terminal Buddy (Claude Code CLI → Pi LCD) for any project.
# Run from anywhere — it installs the hooks + MCP bridge into a target project.
#
# Usage:
#   ./scripts/install-terminal-buddy.sh [TARGET_PROJECT_DIR]
#
#   TARGET_PROJECT_DIR  Path to the project where Claude Code is used.
#                       Defaults to the current working directory.
#
# What it does:
#   1. Installs the 'bleak' Python package (needed by the BLE bridge)
#   2. Copies bridge.py to ~/.claude-buddy/ (a permanent home on this Mac)
#   3. Creates .claude/hooks/ in the target project
#   4. Copies terminal_buddy.py (HTTP fallback hook) into .claude/hooks/
#   5. Merges the MCP server + hooks config into .claude/settings.json
#
# After running this, open Claude Code in the target project and your Pi
# buddy will react to every tool call, permission prompt, and session event.

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OVBUDDY_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
BOLD='\033[1m'
NC='\033[0m'

# ── Target project ────────────────────────────────────────────────────────────
TARGET_DIR="${1:-$(pwd)}"
# Resolve to absolute path, creating the directory if it doesn't exist yet
mkdir -p "$TARGET_DIR"
TARGET_DIR="$(cd "$TARGET_DIR" && pwd)"

echo ""
echo -e "${BOLD}Terminal Buddy installer${NC}"
echo -e "────────────────────────────────────────────────────"
echo -e "  Source (OVBuddy):  ${BLUE}${OVBUDDY_ROOT}${NC}"
echo -e "  Target project:    ${BLUE}${TARGET_DIR}${NC}"
echo ""

# ── Source files ──────────────────────────────────────────────────────────────
BRIDGE_SRC="$OVBUDDY_ROOT/tools/mac-bridge/bridge.py"
HOOK_SRC="$OVBUDDY_ROOT/.claude/hooks/terminal_buddy.py"

if [ ! -f "$BRIDGE_SRC" ]; then
    echo -e "${RED}Error: bridge.py not found at $BRIDGE_SRC${NC}"
    echo "Make sure you are running this script from the OVBuddy project."
    exit 1
fi

if [ ! -f "$HOOK_SRC" ]; then
    echo -e "${RED}Error: terminal_buddy.py not found at $HOOK_SRC${NC}"
    exit 1
fi

# ── Step 1: install bleak ─────────────────────────────────────────────────────
echo -e "${YELLOW}[1/4] Checking Python dependency: bleak...${NC}"
if python3 -c "import bleak" 2>/dev/null; then
    BLEAK_VER=$(python3 -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
    echo -e "${GREEN}  ✓ bleak already installed (${BLEAK_VER})${NC}"
else
    echo -e "${YELLOW}  Installing bleak (BLE library for the bridge)...${NC}"
    if python3 -m pip install --user --quiet bleak 2>/dev/null || \
       python3 -m pip install --quiet bleak 2>/dev/null; then
        BLEAK_VER=$(python3 -c "import bleak; print(bleak.__version__)" 2>/dev/null || echo "ok")
        echo -e "${GREEN}  ✓ bleak installed (${BLEAK_VER})${NC}"
    else
        echo -e "${YELLOW}  ⚠ Could not install bleak automatically.${NC}"
        echo -e "${YELLOW}    Run manually: pip3 install bleak${NC}"
        echo -e "${YELLOW}    The HTTP hooks fallback (Option B) still works without bleak.${NC}"
    fi
fi

# ── Step 2: copy bridge.py to ~/.claude-buddy/ ────────────────────────────────
echo ""
echo -e "${YELLOW}[2/4] Installing bridge.py to ~/.claude-buddy/...${NC}"
BUDDY_HOME="$HOME/.claude-buddy"
mkdir -p "$BUDDY_HOME"
cp "$BRIDGE_SRC" "$BUDDY_HOME/bridge.py"
echo -e "${GREEN}  ✓ bridge.py → ${BUDDY_HOME}/bridge.py${NC}"

# ── Step 3: copy hook script into target project ──────────────────────────────
echo ""
echo -e "${YELLOW}[3/4] Installing hook script into target project...${NC}"
HOOKS_DIR="$TARGET_DIR/.claude/hooks"
mkdir -p "$HOOKS_DIR"

HOOK_DEST="$HOOKS_DIR/terminal_buddy.py"
cp "$HOOK_SRC" "$HOOK_DEST"
chmod +x "$HOOK_DEST"
echo -e "${GREEN}  ✓ terminal_buddy.py → .claude/hooks/terminal_buddy.py${NC}"

# ── Step 4: merge settings into global ~/.claude/settings.json ───────────────
# Installing globally so hooks work across ALL projects, not just this one.
# Never write to a project-level .claude/settings.json — that would duplicate
# hooks and cause double-firing when global hooks are already configured.
echo ""
echo -e "${YELLOW}[4/4] Merging Claude Code settings (~/.claude/settings.json)...${NC}"
GLOBAL_SETTINGS="$HOME/.claude/settings.json"
mkdir -p "$HOME/.claude"

# Use Python to safely merge — preserves any existing hooks/mcpServers entries
python3 - "$GLOBAL_SETTINGS" "$BUDDY_HOME/bridge.py" "$BUDDY_HOME/terminal_buddy.py" << 'PYEOF'
import json, sys, os

settings_path = sys.argv[1]
bridge_path   = sys.argv[2]
hook_path     = sys.argv[3]

# Load existing settings (or start fresh)
if os.path.isfile(settings_path):
    try:
        with open(settings_path, "r") as f:
            settings = json.load(f)
    except (json.JSONDecodeError, OSError):
        settings = {}
else:
    settings = {}

# ── MCP server ────────────────────────────────────────────────────────────────
settings.setdefault("mcpServers", {})
settings["mcpServers"]["buddy"] = {
    "command": "python3",
    "args": [bridge_path],
    "env": {}
}

# ── Hooks ─────────────────────────────────────────────────────────────────────
HOOK_CMD = hook_path
HOOK_EVENTS = {
    "SessionStart":      {"type": "command", "command": HOOK_CMD, "timeout": 5},
    "PreToolUse":        {"type": "command", "command": HOOK_CMD, "timeout": 5, "async": True},
    "PermissionRequest": {"type": "command", "command": HOOK_CMD, "timeout": 60},
    "PostToolUse":       {"type": "command", "command": HOOK_CMD, "timeout": 5, "async": True},
    "Stop":              {"type": "command", "command": HOOK_CMD, "timeout": 5, "async": True},
    "SessionEnd":        {"type": "command", "command": HOOK_CMD, "timeout": 5},
}

settings.setdefault("hooks", {})
for event, hook_def in HOOK_EVENTS.items():
    existing = settings["hooks"].get(event, [])

    # Remove any stale terminal_buddy entries (hook_cmd may have changed)
    cleaned = [
        entry for entry in existing
        if not any(
            h.get("command", "").endswith("terminal_buddy.py")
            for h in entry.get("hooks", [])
        )
    ]

    # Append our updated entry
    cleaned.append({"hooks": [hook_def]})
    settings["hooks"][event] = cleaned

with open(settings_path, "w") as f:
    json.dump(settings, f, indent=2)
    f.write("\n")

print("ok")
PYEOF

echo -e "${GREEN}  ✓ ~/.claude/settings.json updated (global)${NC}"

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "────────────────────────────────────────────────────"
echo -e "${GREEN}${BOLD}Terminal Buddy installed successfully!${NC}"
echo ""
echo -e "${BOLD}Next steps:${NC}"
echo ""
echo -e "  ${BOLD}On the Pi${NC} — set claude_buddy_source in config.json:"
echo -e "    ${BLUE}\"claude_buddy_source\": \"ble\"${NC}      ← BLE bridge (primary, full approve/deny)"
echo -e "    ${BLUE}\"claude_buddy_source\": \"terminal\"${NC}  ← HTTP hooks (fallback, no BLE needed)"
echo ""
echo -e "  ${BOLD}BLE bridge (Option A)${NC} — runs automatically when you open Claude Code."
echo -e "    The bridge is at: ${BLUE}${BUDDY_HOME}/bridge.py${NC}"
echo -e "    macOS will ask for Bluetooth permission on first run — grant it."
echo ""
echo -e "  ${BOLD}HTTP hooks (Option B)${NC} — active automatically, no extra setup."
echo -e "    Pi URL is read from CLAUDE_BUDDY_PI_URL env var,"
echo -e "    or PI_HOST from your project .env, or http://ovbuddy.local:8080."
echo ""
echo -e "  See ${BLUE}doc/TERMINAL_BUDDY.md${NC} for the full guide."
echo ""
