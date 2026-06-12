"""Apply input events to AppState."""

from __future__ import annotations

from typing import Callable, Optional

from .lcd_hat_input import InputAction, InputEvent
from .state import AppState, DisplayMode, PersonaState

_SOURCE_MODES = ["ble", "terminal", "both"]
_CONFIG_ITEMS = 2  # Species, Source


def handle_input(
    state: AppState,
    ev: InputEvent,
    stats,
    protocol,
    species_count: int,
    save_fn: Optional[Callable[[], None]] = None,
):
    if state.screen_off and ev.action != InputAction.SCREEN_TOGGLE:
        return
    if state.approval_mode:
        prompt = state.heartbeat.prompt
        pid = str(prompt.get("id", "")) if prompt else ""
        if ev.action == InputAction.APPROVE:
            protocol.send_permission(pid, "once")
            stats.record_approval(5)
            state.trigger_one_shot(PersonaState.CELEBRATE, 1500)
            state.heartbeat.prompt = None  # unblock so next heartbeat updates normally
            state.heartbeat.waiting = 0   # prevent update_persona_from_heartbeat re-arming approval_mode
            state.approval_mode = False
            return
        if ev.action == InputAction.DENY:
            protocol.send_permission(pid, "deny")
            stats.record_deny()
            state.heartbeat.prompt = None
            state.heartbeat.waiting = 0   # prevent update_persona_from_heartbeat re-arming approval_mode
            state.approval_mode = False
            return

    if ev.action == InputAction.SCREEN_TOGGLE:
        state.screen_off = not state.screen_off
        return
    if ev.action == InputAction.MENU or (ev.action == InputAction.MENU_CONFIRM and state.menu_open):
        if state.menu_open:
            state.menu_open = False
        else:
            state.menu_open = True
            state.menu_sel = 0
        return
    if state.menu_open:
        if ev.action == InputAction.SCROLL_UP or ev.action == InputAction.JOY_LEFT:
            state.menu_sel = max(0, state.menu_sel - 1)
        elif ev.action == InputAction.SCROLL_DOWN or ev.action == InputAction.JOY_RIGHT:
            state.menu_sel = min(3, state.menu_sel + 1)
        elif ev.action == InputAction.NEXT or ev.action == InputAction.MENU_CONFIRM:
            if state.menu_sel == 0:
                state.species_index = (state.species_index + 1) % max(1, species_count)
            state.menu_open = False
        return

    if state.display_mode == DisplayMode.CONFIG:
        if ev.action == InputAction.SCROLL_UP:
            state.config_sel = max(0, state.config_sel - 1)
            return
        if ev.action == InputAction.SCROLL_DOWN:
            state.config_sel = min(_CONFIG_ITEMS - 1, state.config_sel + 1)
            return
        if ev.action in (InputAction.JOY_LEFT, InputAction.JOY_RIGHT):
            forward = ev.action == InputAction.JOY_RIGHT
            delta = 1 if forward else -1
            if state.config_sel == 0:
                state.species_index = (state.species_index + delta) % max(1, species_count)
            elif state.config_sel == 1:
                cur = _SOURCE_MODES.index(state.source_mode) if state.source_mode in _SOURCE_MODES else 0
                state.source_mode = _SOURCE_MODES[(cur + delta) % len(_SOURCE_MODES)]
            if save_fn:
                save_fn()
            return

    if ev.action == InputAction.NEXT:
        state.display_mode = DisplayMode((int(state.display_mode) + 1) % 5)
        return
    if ev.action == InputAction.SCROLL_UP:
        state.msg_scroll = max(0, state.msg_scroll - 1)
        return
    if ev.action == InputAction.SCROLL_DOWN:
        state.msg_scroll += 1
