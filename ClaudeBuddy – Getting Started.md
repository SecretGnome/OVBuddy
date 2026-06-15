# ClaudeBuddy – Getting Started

A physical companion display that shows what Claude is doing in real time and lets you approve or deny requests from the device.

---

## 1. Power On

Connect the microUSB cable to ClaudeBuddy and a power source. The device boots automatically and shows its IP address on screen once connected to Wi-Fi.

> **First boot only:** If the device can't find a known network, it starts in Access Point mode. Connect your phone or laptop to the **"OVBuddy"** Wi-Fi network, then open **`http://192.168.4.1:8080`** to enter your Wi-Fi credentials.

---

## 2. Open the Web UI

Once connected to your network, visit:

```
http://claudebuddy.local:8080
```

Here you can check the connection status, change settings, and verify everything is working.

> Default login — User: `admin` / Password: `password`

---

## 3. Connect to Claude (optional)

To have ClaudeBuddy react to Claude Desktop or Claude Code, download the installer from the web UI at `claudebuddy.local:8080` and run it on your Mac:

```bash
bash install-terminal-buddy-standalone.sh
```

This sets up the BLE bridge (for Claude Desktop) and HTTP hooks (for Claude Code) globally. After it finishes, restart Claude Code or Claude Desktop — ClaudeBuddy connects automatically.

**Claude Desktop only:** after restarting, go to **Help → Troubleshooting → Enable Developer Mode**, then **Developer → Open Hardware Buddy… → Connect** and select `Claude-XXXX`.

---

## 4. Approve & Deny Requests

When Claude asks for permission, the screen switches to an **APPROVE?** panel.

| Action | Button |
|--------|--------|
| **Approve** | Press the joystick |
| **Deny** | Press KEY2 |

The character celebrates briefly after an approval, then returns to its normal state.
