# Terminal Buddy

Brings the ClaudeBuddy desk-pet experience to **Claude Code (terminal)**, not just Claude Desktop.

When you run `claude` in your Mac terminal, the Pi LCD comes alive with the same animated buddy, tool-call states, and approve/deny buttons — no changes to Claude Desktop needed.

Two transport options are available. Pick the one that fits your setup:

---

## Option A — BLE Bridge (recommended, full parity)

```
┌─────────────────────────┐     BLE (NUS JSON)     ┌──────────────────┐
│        Your Mac         │ ──────────────────────► │  Raspberry Pi    │
│                         │                         │                  │
│  $ claude               │ ◄──────────────────────  │  LCD + Buttons   │
│       ↓ MCP events      │   approve / deny press  │                  │
│  tools/mac-bridge/      │                         │  ClaudeBuddy     │
│  bridge.py              │                         │  (BLE source)    │
└─────────────────────────┘                         └──────────────────┘
```

`bridge.py` runs as a persistent **MCP server** that Claude Code spawns automatically. It speaks the exact same Nordic UART Service JSON protocol as Claude Desktop — so the Pi receives heartbeats, drives the LCD, and can **send button decisions back** to Claude Code.

### Mac setup

1. Install the BLE dependency:

   ```bash
   pip3 install bleak
   ```

   > macOS uses CoreBluetooth — no extra drivers needed. You will be prompted for Bluetooth permission on first run.

2. Add the bridge as a Claude Code MCP server. You can do this project-locally (already configured in `.claude/settings.json`) or globally:

   **Project-local** (`.claude/settings.json` — already present):
   ```json
   {
     "mcpServers": {
       "buddy": {
         "command": "python3",
         "args": ["${CLAUDE_PROJECT_DIR}/tools/mac-bridge/bridge.py"],
         "env": {}
       }
     }
   }
   ```

   **Global** (persists across all projects):
   ```bash
   mkdir -p ~/.config/claude
   ```
   Then add to `~/.config/claude/mcp_servers.json`:
   ```json
   {
     "mcpServers": {
       "buddy": {
         "command": "python3",
         "args": ["/absolute/path/to/OVBuddy/tools/mac-bridge/bridge.py"],
         "env": {}
       }
     }
   }
   ```

3. Grant Bluetooth permission when macOS prompts (first run only).

### Pi setup

Set `config.json` to BLE source mode (this is the default):

```json
"claude_buddy_source": "ble"
```

Make sure ClaudeBuddy is the active app:

```json
"default_app": "ClaudeBuddy",
"display_type": "lcd"
```

Then run Claude Code normally:

```bash
claude
```

The bridge auto-discovers any BLE device advertising a name starting with `Claude` (e.g. `Claude-507E`), connects, and starts forwarding events. The Pi's buttons (joystick press = approve, KEY2 = deny) send decisions back to Claude Code.

### How it works

1. Claude Code spawns `bridge.py` as an MCP stdio server.
2. The bridge registers for MCP notifications: `tools/call_start`, `tools/call_end`, `permission/request`, `turn`.
3. It translates each event into heartbeat snapshots and sends them over BLE to the Pi.
4. When a permission prompt arrives, it waits (up to 60 s) for a button press from the Pi, then forwards the `"once"` or `"deny"` decision back to Claude Code.

---

## Option B — HTTP Hooks (lightweight fallback)

```
┌─────────────────────────┐     HTTP POST          ┌──────────────────┐
│        Your Mac         │ ──────────────────────► │  Raspberry Pi    │
│                         │                         │                  │
│  $ claude               │                         │  Flask :8080     │
│       ↓ hook events     │                         │  → state file    │
│  .claude/hooks/         │                         │  → LCD display   │
│  terminal_buddy.py      │                         │                  │
└─────────────────────────┘                         └──────────────────┘
```

Uses Claude Code's hooks system. No BLE or extra dependencies — the hook script uses only Python stdlib. Heartbeats flow one-way (Mac → Pi); Pi button presses do **not** feed back to Claude Code.

### Hook event → display state mapping

| Hook event | `PersonaState` | What happens on LCD |
|---|---|---|
| `SessionStart` | IDLE | Buddy wakes up, starts idle animation |
| `PreToolUse` | BUSY | Eyes widen, tool name shown |
| `PermissionRequest` | ATTENTION | Approve/deny prompt on screen |
| `PostToolUse` | IDLE | Back to idle |
| `Stop` | IDLE | Last message preview shown |
| `SessionEnd` (or 30 s timeout) | SLEEP | Buddy goes to sleep |

### Mac setup

No extra dependencies — uses Python stdlib only.

The hooks are already wired in `.claude/settings.json`:

```json
"hooks": {
  "SessionStart": [...],
  "PreToolUse": [...],
  "PermissionRequest": [...],
  "PostToolUse": [...],
  "Stop": [...],
  "SessionEnd": [...]
}
```

Each hook calls `.claude/hooks/terminal_buddy.py` which:
- Reads hook event JSON from stdin
- Maps it to a heartbeat payload
- POSTs to `http://<PI_HOST>:8080/api/terminal-buddy/heartbeat`

### Pi URL resolution (hook script)

The hook script resolves the Pi URL in this order:

1. `CLAUDE_BUDDY_PI_URL` environment variable
2. `PI_HOST` from the project `.env` file → `http://<PI_HOST>:8080`
3. Fallback: `http://claudebuddy.local.:8080`

### Pi setup

Set `config.json` to terminal source mode:

```json
"claude_buddy_source": "terminal",
"claude_buddy_pi_url": "http://claudebuddy.local.:8080"
```

The Pi will automatically force BLE to mock mode when `claude_buddy_source` is `"terminal"`, so the BLE stack doesn't block startup.

---

## Source mode reference

| `claude_buddy_source` | BLE started | Terminal poller | Notes |
|---|---|---|---|
| `"ble"` | Yes | No | Original Claude Desktop path |
| `"terminal"` | Mock only | Yes | HTTP hooks path |
| `"both"` | Yes | Yes | Whichever source delivers heartbeats first wins |

Change in `dist/config.json` on the Pi:

```json
"claude_buddy_source": "terminal"
```

Or via the OVBuddy web UI at `http://claudebuddy.local.:8080`.

---

## Choosing between options

| | Option A (BLE bridge) | Option B (HTTP hooks) |
|---|---|---|
| **Transport** | BLE — same as Claude Desktop | HTTP over WiFi |
| **Approve/deny from Pi** | Yes — buttons feed back to Claude Code | No |
| **Mac dependency** | `pip3 install bleak` | None |
| **Pi code changes** | None (uses existing BLE server) | Terminal poller thread + new Flask endpoint |
| **Works without Pi BLE** | No | Yes |
| **Session state** | Persistent process with counters | Per-event, stateless |

**Use Option A** when you want the full Claude Desktop parity experience with working approve/deny buttons.

**Use Option B** when you want zero Mac dependencies or when BLE isn't available / reliable on your network.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Bridge can't find Pi | Make sure `claude_buddy_source: "ble"` and Pi ClaudeBuddy service is running. Check `sudo hciconfig` on Pi. |
| macOS Bluetooth permission denied | System Settings → Privacy & Security → Bluetooth → allow Terminal (or your Python). |
| HTTP hooks not reaching Pi | Check `CLAUDE_BUDDY_PI_URL` env var or `PI_HOST` in `.env`. Try `curl -X POST http://claudebuddy.local.:8080/api/terminal-buddy/heartbeat -d '{}'`. |
| LCD stays on SLEEP | Check that `claude_buddy_source` matches the transport you're using and the Pi service is running (`journalctl -u ovbuddy -f`). |
| Hook script not firing | Verify `.claude/settings.json` is present and `chmod +x .claude/hooks/terminal_buddy.py` has been run. |
