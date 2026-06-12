"""128×128 RGB rendering for ClaudeBuddy."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from . import colors as C
from .state import AppState, DisplayMode, PersonaState, STATE_NAMES
from .species import SPECIES, get_species_module


W, H = 128, 128
CHAR_W, CHAR_H = 6, 8
CX = W // 2
Y_BASE = 72


def _font(size: int = 10):
    try:
        return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", size)
    except OSError:
        return ImageFont.load_default()


def _draw_ascii_sprite(draw: ImageDraw.ImageDraw, lines: list, y_offset: int, color, scale: int = 1):
    y = Y_BASE + y_offset
    for line in lines:
        line = line.rstrip()
        if not line.strip():
            y += CHAR_H * scale
            continue
        tw = len(line.strip()) * CHAR_W * scale
        x = CX - tw // 2
        for ch in line.strip():
            draw.text((x, y), ch, fill=color, font=_font(8 if scale == 1 else 7))
            x += CHAR_W * scale
        y += CHAR_H * scale


def _wrap_text(text: str, max_chars: int, max_lines: int) -> list[str]:
    """Word-wrap text; hard-breaks words longer than max_chars."""
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        while len(word) > max_chars:
            if current:
                lines.append(current)
                current = ""
                if len(lines) >= max_lines:
                    return lines
            lines.append(word[:max_chars])
            word = word[max_chars:]
            if len(lines) >= max_lines:
                return lines
        if not word:
            continue
        test = (current + " " + word) if current else word
        if len(test) <= max_chars:
            current = test
        else:
            if current:
                lines.append(current)
                if len(lines) >= max_lines:
                    return lines
            current = word
    if current and len(lines) < max_lines:
        lines.append(current)
    return lines


def _pick_sprite_frame(species_mod, persona: PersonaState, tick: int) -> list:
    """Pick a sprite block by persona name heuristics."""
    sprites = getattr(species_mod, "SPRITES", {})
    if not sprites:
        return ["", "  o_o", " /   \\"]
    keys = list(sprites.keys())
    persona_key = PersonaState(persona).name
    candidates = [k for k in keys if persona_key.upper() in k or persona_key[:4].upper() in k]
    if not candidates:
        candidates = keys
    name = candidates[tick % len(candidates)]
    return sprites.get(name, list(sprites.values())[0])


def render_frame(state: AppState) -> Image.Image:
    img = Image.new("RGB", (W, H), C.BG)
    draw = ImageDraw.Draw(img)

    if state.screen_off:
        return img

    if state.passkey:
        draw.rectangle((0, 0, W, H), fill=C.PANEL)
        draw.text((8, 48), f"PIN {state.passkey:06d}", fill=C.WHITE, font=_font(14))
        return img

    if state.menu_open:
        draw.rectangle((0, 0, W, H), fill=C.PANEL)
        items = ["Species", "Bright", "Reset", "BT info"]
        for i, label in enumerate(items):
            col = C.CYAN if i == state.menu_sel else C.DIM
            draw.text((12, 20 + i * 18), label, fill=col, font=_font(11))
        return img

    persona = state.current_persona()
    hb = state.heartbeat

    if state.approval_mode:
        draw.rectangle((0, 0, W, H), fill=C.PANEL)
        if hb.prompt:
            tool = str(hb.prompt.get("tool", "?"))
            hint = str(hb.prompt.get("hint", hb.msg))
        else:
            tool = "tool"
            hint = hb.msg or "Approve?"
        draw.text((4, 4), "APPROVE?", fill=C.HOT, font=_font(11))
        tool_lines = _wrap_text(tool, 20, 2)
        y = 20
        for tl in tool_lines:
            draw.text((4, y), tl, fill=C.WHITE, font=_font(10))
            y += 13
        hint_lines = _wrap_text(hint, 21, 3)
        y += 2
        for hl in hint_lines:
            draw.text((4, y), hl, fill=C.DIM, font=_font(9))
            y += 12
        draw.text((4, H - 22), "Joy:OK  K2:Deny", fill=C.CYAN, font=_font(8))
        return img

    if state.display_mode == DisplayMode.INFO:
        draw.text((4, 4), "INFO", fill=C.CYAN, font=_font(10))
        draw.text((4, 20), f"tok {hb.tokens_today}", fill=C.WHITE, font=_font(9))
        y = 34
        for line in _wrap_text(hb.msg, 21, 2):
            draw.text((4, y), line, fill=C.DIM, font=_font(9))
            y += 12
        if state.owner_name:
            draw.text((4, max(y + 2, 60)), f"hi {state.owner_name}", fill=C.WHITE, font=_font(9))
        return img

    if state.display_mode == DisplayMode.WIFI:
        dot = C.GREEN if state.wifi_ip else C.DIM
        draw.text((4, 4), "WIFI", fill=C.CYAN, font=_font(10))
        draw.ellipse((W - 12, 5, W - 4, 13), fill=dot)
        draw.line((0, 17, W, 17), fill=C.PANEL)
        y = 22
        if state.wifi_ssid:
            ssid = state.wifi_ssid if len(state.wifi_ssid) <= 20 else state.wifi_ssid[:17] + "..."
            draw.text((4, y), ssid, fill=C.WHITE, font=_font(9))
        else:
            draw.text((4, y), "Not connected", fill=C.DIM, font=_font(9))
        y += 14
        draw.text((4, y), state.wifi_ip or "no IP", fill=C.GREEN if state.wifi_ip else C.DIM, font=_font(9))
        y += 14
        draw.line((0, y + 2, W, y + 2), fill=C.PANEL)
        y += 8
        url = state.wifi_url or "ovbuddy.local:8080"
        if len(url) > 20:
            draw.text((4, y), url[:20], fill=C.DIM, font=_font(8))
            y += 11
            draw.text((4, y), url[20:40], fill=C.DIM, font=_font(8))
        else:
            draw.text((4, y), url, fill=C.DIM, font=_font(8))
        return img

    if state.display_mode == DisplayMode.PET:
        try:
            mod = get_species_module(state.species_index)
            lines = _pick_sprite_frame(mod, persona, state.tick)
            _draw_ascii_sprite(draw, lines[:6], -20, C.SPECIES_DEFAULT)
        except Exception:
            draw.text((20, 50), "pet?", fill=C.WHITE, font=_font(12))
        draw.text((4, H - 12), STATE_NAMES[int(persona)], fill=C.DIM, font=_font(8))
        return img

    if state.display_mode == DisplayMode.CONFIG:
        draw.text((4, 4), "CONFIG", fill=C.CYAN, font=_font(10))
        draw.line((0, 17, W, 17), fill=C.PANEL)
        items = [
            ("Species", SPECIES[state.species_index % len(SPECIES)]),
            ("Source",  state.source_mode),
        ]
        y = 26
        for i, (label, value) in enumerate(items):
            selected = (i == state.config_sel)
            label_col = C.WHITE if selected else C.DIM
            val_col = C.CYAN if selected else C.WHITE
            cursor = ">" if selected else " "
            draw.text((4, y), label, fill=label_col, font=_font(9))
            draw.text((4, y + 13), f"{cursor} {value}", fill=val_col, font=_font(10))
            y += 36
        draw.text((4, H - 10), "< > change", fill=C.DIM, font=_font(8))
        return img

    # NORMAL HUD
    if state.ble_connected and state.ble_secure:
        ble_dot = C.GREEN
    elif state.ble_connected:
        ble_dot = C.ORANGE
    else:
        ble_dot = C.RED
    draw.rectangle((0, 0, W, 14), fill=C.PANEL)
    draw.text((4, 2), state.device_name[:10], fill=ble_dot, font=_font(9))
    draw.ellipse((W - 12, 5, W - 4, 13), fill=ble_dot)
    draw.text((W - 54, 2), f"T{hb.total} W{hb.waiting}", fill=C.WHITE, font=_font(8))

    msg_lines = _wrap_text(hb.msg, 21, 3) if (hb.msg and state.ble_connected) else ["waiting..."]
    for i, line in enumerate(msg_lines):
        draw.text((4, 18 + i * 13), line, fill=C.WHITE, font=_font(9))

    try:
        mod = get_species_module(state.species_index)
        lines = _pick_sprite_frame(mod, persona, state.tick // 5)
        _draw_ascii_sprite(draw, lines[:5], 8, C.SPECIES_DEFAULT)
    except Exception:
        draw.text((40, 60), "^_^", fill=C.YELLOW, font=_font(14))

    if hb.waiting > 0:
        draw.text((W - 20, H - 12), "!", fill=C.HOT, font=_font(12))

    return img
