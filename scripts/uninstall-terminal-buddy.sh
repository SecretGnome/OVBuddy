#!/bin/bash
# uninstall-terminal-buddy.sh
#
# Removes Terminal Buddy (Claude Code CLI → Pi LCD) from this Mac.
# Reverses everything installed by install-terminal-buddy.sh and
# install-terminal-buddy-standalone.sh.
#
# Usage:
#   ./scripts/uninstall-terminal-buddy.sh [TARGET_PROJECT_DIR ...]
#
#   TARGET_PROJECT_DIR  Optional path(s) to projects where the project-level
#                       hook was installed. Each will have its
#                       .claude/hooks/terminal_buddy.py removed.
#                       Omit to perform the global uninstall only.
#
# What it removes:
#   ~/.claude-buddy/               entire buddy home dir (bridge.py, hook, venv)
#   ~/.claude.json                 mcpServers.buddy entry
#   ~/.claude/settings.json        all terminal_buddy.py hook entries
#   <project>/.claude/hooks/terminal_buddy.py   (for each TARGET_PROJECT_DIR given)

set -e

# ── Colours ───────────────────────────────────────────────────────────────────
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
BOLD='\033[1m'
NC='\033[0m'

BUDDY_HOME="$HOME/.claude-buddy"
GLOBAL_MCP="$HOME/.claude.json"
GLOBAL_SETTINGS="$HOME/.claude/settings.json"

echo ""
echo -e "${BOLD}Terminal Buddy uninstaller${NC}"
echo -e "────────────────────────────────────────────────────"
echo ""

# ── Step 1: remove ~/.claude-buddy/ ──────────────────────────────────────────
echo -e "${YELLOW}[1/3] Removing ~/.claude-buddy/ ...${NC}"
if [ -d "$BUDDY_HOME" ]; then
    rm -rf "$BUDDY_HOME"
    echo -e "${GREEN}  ✓ Removed ${BUDDY_HOME}${NC}"
else
    echo -e "  (not found — skipping)"
fi

# ── Step 2: remove mcpServers.buddy from ~/.claude.json ──────────────────────
echo ""
echo -e "${YELLOW}[2/3] Removing mcpServers.buddy from ~/.claude.json ...${NC}"
if [ -f "$GLOBAL_MCP" ]; then
    python3 - "$GLOBAL_MCP" << 'PYEOF'
import json, sys, os

path = sys.argv[1]
try:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
except Exception:
    sys.exit(0)

servers = data.get("mcpServers", {})
if "buddy" in servers:
    del servers["buddy"]
    data["mcpServers"] = servers
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    print("  ✓ Removed mcpServers.buddy")
else:
    print("  (mcpServers.buddy not present — skipping)")
PYEOF
else
    echo -e "  (~/.claude.json not found — skipping)"
fi

# ── Step 3: remove terminal_buddy hooks from ~/.claude/settings.json ──────────
echo ""
echo -e "${YELLOW}[3/3] Removing terminal_buddy hooks from ~/.claude/settings.json ...${NC}"
if [ -f "$GLOBAL_SETTINGS" ]; then
    python3 - "$GLOBAL_SETTINGS" << 'PYEOF'
import json, sys

path = sys.argv[1]
try:
    with open(path, "r", encoding="utf-8") as f:
        settings = json.load(f)
except Exception:
    sys.exit(0)

hooks = settings.get("hooks", {})
changed = False

for event in list(hooks.keys()):
    original = hooks[event]
    # Drop any hook group that contains a terminal_buddy.py command
    cleaned = [
        entry for entry in original
        if not any(
            "terminal_buddy.py" in h.get("command", "")
            for h in entry.get("hooks", [])
        )
    ]
    if len(cleaned) < len(original):
        changed = True
    # Remove the event key entirely if the list is now empty
    if cleaned:
        hooks[event] = cleaned
    else:
        del hooks[event]

if changed:
    settings["hooks"] = hooks
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    print("  ✓ Removed terminal_buddy hook entries")
else:
    print("  (no terminal_buddy hooks found — skipping)")
PYEOF
else
    echo -e "  (~/.claude/settings.json not found — skipping)"
fi

# ── Optional: remove project-level hook file(s) ───────────────────────────────
if [ $# -gt 0 ]; then
    echo ""
    echo -e "${YELLOW}Removing project-level hook files ...${NC}"
    for dir in "$@"; do
        HOOK_FILE="$dir/.claude/hooks/terminal_buddy.py"
        if [ -f "$HOOK_FILE" ]; then
            rm "$HOOK_FILE"
            echo -e "${GREEN}  ✓ Removed ${HOOK_FILE}${NC}"
        else
            echo -e "  (${HOOK_FILE} not found — skipping)"
        fi
    done
fi

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo -e "────────────────────────────────────────────────────"
echo -e "${GREEN}${BOLD}Terminal Buddy uninstalled.${NC}"
echo ""
echo -e "Restart any open Claude Code sessions for the changes to take effect."
echo ""
