"""Waveshare 1.44\" LCD HAT — KEY1–3 + 5-way joystick."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from enum import Enum
from typing import List, Optional

# Default BCM pins (Waveshare wiki)
DEFAULT_PINS = {
    "key1": 21,
    "key2": 20,
    "key3": 16,
    "joy_up": 6,
    "joy_down": 19,
    "joy_left": 5,
    "joy_right": 26,
    "joy_press": 13,
}


class InputAction(str, Enum):
    APPROVE = "approve"
    DENY = "deny"
    NEXT = "next"
    MENU = "menu"
    MENU_CONFIRM = "menu_confirm"
    SCROLL_UP = "scroll_up"
    SCROLL_DOWN = "scroll_down"
    SCREEN_TOGGLE = "screen_toggle"
    JOY_LEFT = "joy_left"
    JOY_RIGHT = "joy_right"


@dataclass
class InputEvent:
    action: InputAction
    long_press: bool = False


class LCDHatInput:
    LONG_MS = 800
    DEBOUNCE_S = 0.05

    def __init__(self, base_dir: str, pins: Optional[dict] = None, enabled: bool = True):
        self.base_dir = base_dir
        self.pins = {**DEFAULT_PINS, **(pins or {})}
        self.enabled = enabled and os.getenv("TEST_MODE", "0") != "1"
        self._buttons = {}
        self._press_start = {}
        self._queue: List[InputEvent] = []
        self._trigger_file = os.path.join(base_dir, ".claude_buddy_input")
        if self.enabled:
            self._init_gpio()

    def _init_gpio(self):
        try:
            from gpiozero import Button
        except ImportError:
            print("claude_buddy: gpiozero not available; input disabled")
            self.enabled = False
            return
        for name, pin in self.pins.items():
            try:
                b = Button(pin, pull_up=True, bounce_time=self.DEBOUNCE_S)
                b.when_pressed = lambda n=name: self._on_press(n)
                b.when_released = lambda n=name: self._on_release(n)
                self._buttons[name] = b
            except Exception as e:
                print(f"claude_buddy: GPIO {name} pin {pin}: {e}")

    def _on_press(self, name: str):
        self._press_start[name] = time.time()

    def _on_release(self, name: str):
        start = self._press_start.pop(name, None)
        long_press = False
        if start is not None:
            long_press = (time.time() - start) * 1000 >= self.LONG_MS
        action = self._map(name, long_press)
        if action:
            self._queue.append(InputEvent(action, long_press))

    def _map(self, name: str, long_press: bool) -> Optional[InputAction]:
        if name == "key1":
            return InputAction.MENU if long_press else InputAction.NEXT
        if name == "key2":
            return InputAction.DENY
        if name == "key3":
            return InputAction.SCREEN_TOGGLE
        if name == "joy_press":
            return InputAction.APPROVE if not long_press else InputAction.MENU_CONFIRM
        if name == "joy_up":
            return InputAction.SCROLL_UP
        if name == "joy_down":
            return InputAction.SCROLL_DOWN
        if name == "joy_left":
            return InputAction.JOY_LEFT
        if name == "joy_right":
            return InputAction.JOY_RIGHT
        return None

    def poll(self) -> List[InputEvent]:
        events = list(self._queue)
        self._queue.clear()
        events.extend(self._poll_web_trigger())
        return events

    def _poll_web_trigger(self) -> List[InputEvent]:
        if not os.path.isfile(self._trigger_file):
            return []
        try:
            with open(self._trigger_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            os.remove(self._trigger_file)
            action = str(data.get("action", "")).lower()
            mapping = {
                "approve": InputAction.APPROVE,
                "deny": InputAction.DENY,
                "next": InputAction.NEXT,
                "menu": InputAction.MENU,
                "scroll_up": InputAction.SCROLL_UP,
                "scroll_down": InputAction.SCROLL_DOWN,
                "key1": InputAction.NEXT,
                "key2": InputAction.DENY,
                "key3": InputAction.SCREEN_TOGGLE,
                "joy_press": InputAction.APPROVE,
                "joy_up": InputAction.SCROLL_UP,
                "joy_down": InputAction.SCROLL_DOWN,
                "joy_left": InputAction.JOY_LEFT,
                "joy_right": InputAction.JOY_RIGHT,
            }
            if action in mapping:
                return [InputEvent(mapping[action])]
        except (json.JSONDecodeError, OSError):
            try:
                os.remove(self._trigger_file)
            except OSError:
                pass
        return []

    def close(self):
        for b in self._buttons.values():
            try:
                b.close()
            except Exception:
                pass
        self._buttons.clear()
