"""Persona / session state (ported from main.cpp)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Dict, List, Optional


class PersonaState(IntEnum):
    SLEEP = 0
    IDLE = 1
    BUSY = 2
    ATTENTION = 3
    CELEBRATE = 4
    DIZZY = 5
    HEART = 6


STATE_NAMES = ["sleep", "idle", "busy", "attention", "celebrate", "dizzy", "heart"]


class DisplayMode(IntEnum):
    NORMAL = 0
    PET = 1
    INFO = 2
    WIFI = 3
    CONFIG = 4


@dataclass
class Heartbeat:
    total: int = 0
    running: int = 0
    waiting: int = 0
    msg: str = ""
    entries: List[str] = field(default_factory=list)
    tokens: int = 0
    tokens_today: int = 0
    prompt: Optional[Dict[str, Any]] = None
    last_rx: float = 0.0

    @classmethod
    def from_dict(cls, d: dict) -> "Heartbeat":
        h = cls()
        h.total = int(d.get("total", 0))
        h.running = int(d.get("running",  0))
        h.waiting = int(d.get("waiting", 0))
        h.msg = str(d.get("msg", ""))
        ents = d.get("entries", [])
        h.entries = ents if isinstance(ents, list) else []
        h.tokens = int(d.get("tokens", 0))
        h.tokens_today = int(d.get("tokens_today", 0))
        pr = d.get("prompt")
        h.prompt = pr if isinstance(pr, dict) else None
        h.last_rx = time.time()
        return h

    def is_stale(self, timeout: float = 30.0) -> bool:
        return (time.time() - self.last_rx) > timeout


@dataclass
class AppState:
    heartbeat: Heartbeat = field(default_factory=Heartbeat)
    base_state: PersonaState = PersonaState.SLEEP
    active_state: PersonaState = PersonaState.SLEEP
    one_shot_until: float = 0.0
    display_mode: DisplayMode = DisplayMode.NORMAL
    info_page: int = 0
    pet_page: int = 0
    msg_scroll: int = 0
    menu_open: bool = False
    menu_sel: int = 0
    screen_off: bool = False
    dimmed: bool = False
    passkey: int = 0
    owner_name: str = ""
    device_name: str = "Claude"
    ble_connected: bool = False
    ble_secure: bool = False
    approval_mode: bool = False
    species_index: int = 0
    source_mode: str = "ble"
    config_sel: int = 0
    tick: int = 0
    wifi_ssid: str = ""
    wifi_ip: str = ""
    wifi_url: str = ""

    def current_persona(self) -> PersonaState:
        if self.one_shot_until and time.time() < self.one_shot_until:
            return self.active_state
        return self.base_state

    def update_persona_from_heartbeat(self):
        hb = self.heartbeat
        if hb.is_stale():
            self.base_state = PersonaState.SLEEP
            self.ble_connected = False
            return
        if hb.prompt and hb.waiting > 0:
            self.base_state = PersonaState.ATTENTION
            self.approval_mode = True
        elif hb.running > 0:
            self.base_state = PersonaState.BUSY
            self.approval_mode = False
        elif hb.total > 0:
            self.base_state = PersonaState.IDLE
            self.approval_mode = False
        else:
            self.base_state = PersonaState.SLEEP
            self.approval_mode = False

    def trigger_one_shot(self, state: PersonaState, duration_ms: int):
        self.active_state = state
        self.one_shot_until = time.time() + duration_ms / 1000.0
