#!/usr/bin/env python3
"""
Claude Code hook bridge for Terminal Buddy.

Reads a Claude Code hook event from stdin, maps it to a heartbeat payload,
and POSTs it to the Pi's /api/terminal-buddy/heartbeat endpoint so the
ClaudeBuddy display reacts in real time.

Pi URL resolution order:
  1. CLAUDE_BUDDY_PI_URL environment variable
  2. PI_HOST variable from the project .env file  ->  http://<PI_HOST>:8080
  3. Fallback: http://ovbuddy.local:8080

Session-level counters (turn count, token accumulation) are persisted in
~/.claude_terminal_buddy_state.json between hook calls within a session.
SessionStart resets them; SessionEnd clears the file so the display goes to
SLEEP naturally when the heartbeat becomes stale after 30 s.

Passcode resolution order (sent as X-Claude-Buddy-Passcode header):
  1. CLAUDE_BUDDY_PASSCODE environment variable
  2. CLAUDE_BUDDY_PASSCODE from .env file (project root or home dir)
  3. Not sent when not set (Pi must have empty passcode)
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

_STATE_FILE = os.path.expanduser("~/.claude_terminal_buddy_state.json")


def _load_state() -> dict:
    try:
        with open(_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    try:
        with open(_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)
    except Exception:
        pass


def _resolve_passcode() -> str | None:
    """Return passcode from env / .env, or None if not configured."""
    val = os.environ.get("CLAUDE_BUDDY_PASSCODE")
    if val is not None:
        return val
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(hook_dir))
    for env_dir in (project_root, os.path.expanduser("~")):
        env_file = os.path.join(env_dir, ".env")
        if os.path.isfile(env_file):
            try:
                with open(env_file, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith("CLAUDE_BUDDY_PASSCODE="):
                            return line.split("=", 1)[1].strip().strip("'\"")
            except Exception:
                pass
    return None


def _resolve_pi_url() -> str:
    url = os.environ.get("CLAUDE_BUDDY_PI_URL", "").strip()
    if url:
        return url.rstrip("/")
    hook_dir = os.path.dirname(os.path.abspath(__file__))
    project_root = os.path.dirname(os.path.dirname(hook_dir))
    env_file = os.path.join(project_root, ".env")
    if os.path.isfile(env_file):
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line.startswith("PI_HOST="):
                        host = line.split("=", 1)[1].strip().strip("'\"")
                        if host:
                            return f"http://{host}:8080"
        except Exception:
            pass
    return "http://ovbuddy.local:8080"


def _tool_msg(tool_name: str, tool_input: dict) -> str:
    if tool_name == "Bash":
        cmd = str(tool_input.get("command", "")).strip()
        return f"$ {cmd[:72]}"
    if tool_name in ("Read", "Write", "Edit", "StrReplace"):
        path = tool_input.get("path", tool_input.get("file_path", ""))
        return f"{tool_name}: {path}"
    if tool_name == "Glob":
        return f"Glob: {tool_input.get('glob_pattern', '')}"
    if tool_name == "Grep":
        return f"Grep: {tool_input.get('pattern', '')}"
    if tool_name == "WebSearch":
        return f"Search: {tool_input.get('search_term', '')[:60]}"
    return tool_name


def map_event(event_name: str, event: dict) -> dict | None:
    state = _load_state()

    if event_name == "SessionStart":
        _save_state({"total": 0, "running": 0, "waiting": 0, "tokens": 0})
        return {
            "total": 0, "running": 0, "waiting": 0,
            "msg": "Claude Code session started",
            "entries": [], "tokens": 0, "tokens_today": 0, "prompt": None,
        }

    if event_name == "SessionEnd":
        _save_state({})
        return None

    if event_name == "PreToolUse":
        tool_name = event.get("tool_name", "tool")
        tool_input = event.get("tool_input") or {}
        msg = _tool_msg(tool_name, tool_input)
        state["running"] = 1
        state["waiting"] = 0
        state.setdefault("total", 0)
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 1, "waiting": 0,
            "msg": msg, "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    if event_name == "PermissionRequest":
        tool_name = event.get("tool_name", "tool")
        tool_input = event.get("tool_input") or {}
        # PermissionRequest events don't include tool_use_id; generate a unique fallback
        tool_use_id = event.get("tool_use_id") or f"perm_{int(time.time() * 1000)}"
        state["running"] = 0
        state["waiting"] = 1
        state.setdefault("total", 0)
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 1,
            "msg": f"Permission: {tool_name}",
            "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": {
                "id": tool_use_id,
                "tool": tool_name,
                "description": _tool_msg(tool_name, tool_input),
            },
        }

    if event_name in ("PostToolUse", "PostToolBatch"):
        state["running"] = 0
        state["waiting"] = 0
        state["total"] = max(1, state.get("total", 0))
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 0,
            "msg": "", "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    if event_name == "Stop":
        last_msg = str(event.get("last_assistant_message", "")).strip()
        last_msg = last_msg.split("\n")[0][:80]
        state["running"] = 0
        state["waiting"] = 0
        state["total"] = state.get("total", 0) + 1
        state.setdefault("tokens", 0)
        _save_state(state)
        return {
            "total": state["total"], "running": 0, "waiting": 0,
            "msg": last_msg, "entries": [],
            "tokens": state["tokens"], "tokens_today": state["tokens"],
            "prompt": None,
        }

    return None


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    event_name = event.get("hook_event_name", "")
    heartbeat = map_event(event_name, event)
    if heartbeat is None:
        sys.exit(0)

    pi_url = _resolve_pi_url()
    endpoint = f"{pi_url}/api/terminal-buddy/heartbeat"

    headers: dict = {"Content-Type": "application/json"}
    passcode = _resolve_passcode()
    if passcode is not None:
        headers["X-Claude-Buddy-Passcode"] = passcode

    try:
        payload = json.dumps(heartbeat).encode("utf-8")
        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=3):
            pass
    except Exception:
        pass  # fail open — never block Claude Code

    # For permission requests, poll the Pi for the button decision (up to 55 s)
    if event_name == "PermissionRequest" and pi_url:
        perm_id = (heartbeat or {}).get("prompt", {}).get("id", "")
        if perm_id:
            poll_url = f"{pi_url}/api/terminal-buddy/permission"
            deadline = time.time() + 55
            while time.time() < deadline:
                try:
                    poll_req = urllib.request.Request(
                        f"{poll_url}?id={perm_id}",
                        headers=headers,
                    )
                    with urllib.request.urlopen(poll_req, timeout=3) as r:
                        data = json.loads(r.read())
                    if not data.get("pending", True):
                        behavior = "allow" if data.get("decision") == "once" else "deny"
                        sys.stdout.write(json.dumps({
                            "hookSpecificOutput": {
                                "hookEventName": "PermissionRequest",
                                "decision": {"behavior": behavior},
                            }
                        }) + "\n")
                        sys.stdout.flush()
                        sys.exit(0)
                except Exception:
                    pass
                time.sleep(1.0)
        # Timed out — fall through to Claude Code's normal approval prompt

    sys.exit(0)


if __name__ == "__main__":
    main()
