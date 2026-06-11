"""Apply input events to AppState."""

from __future__ import annotations

from .lcd_hat_input import InputAction, InputEvent
from .state import AppState, DisplayMode, PersonaState


def handle_input(state: AppState, ev: InputEvent, stats, protocol, species_count: int):
    if state.screen_off and ev.action != InputAction.SCREEN_TOGGLE:
        return
    if state.approval_mode and state.heartbeat.prompt:
        pid = str(state.heartbeat.prompt.get("id", ""))
        if ev.action == InputAction.APPROVE and pid:
            protocol.send_permission(pid, "once")
            stats.record_approval(5)
            state.trigger_one_shot(PersonaState.CELEBRATE, 1500)
            return
        if ev.action == InputAction.DENY and pid:
            protocol.send_permission(pid, "deny")
            stats.record_deny()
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

    if ev.action == InputAction.NEXT:
        state.display_mode = DisplayMode((int(state.display_mode) + 1) % 4)
        return
    if ev.action == InputAction.SCROLL_UP:
        state.msg_scroll = max(0, state.msg_scroll - 1)
        return
    if ev.action == InputAction.SCROLL_DOWN:
        state.msg_scroll += 1
