"""128×128 RGB rendering for ClaudeBuddy."""

from __future__ import annotations

from PIL import Image, ImageDraw, ImageFont

from . import colors as C
from .state import AppState, DisplayMode, PersonaState, STATE_NAMES
from .species import get_species_module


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

    if state.approval_mode and hb.prompt:
        draw.rectangle((0, 0, W, H), fill=C.PANEL)
        tool = str(hb.prompt.get("tool", "?"))[:12]
        hint = str(hb.prompt.get("hint", hb.msg))[:18]
        draw.text((4, 4), "APPROVE?", fill=C.HOT, font=_font(11))
        draw.text((4, 22), tool, fill=C.WHITE, font=_font(10))
        draw.text((4, 36), hint, fill=C.DIM, font=_font(9))
        draw.text((4, H - 28), "Joy:OK  K2:Deny", fill=C.CYAN, font=_font(8))
        return img

    if state.display_mode == DisplayMode.INFO:
        draw.text((4, 4), "INFO", fill=C.CYAN, font=_font(10))
        draw.text((4, 20), f"tok {hb.tokens_today}", fill=C.WHITE, font=_font(9))
        draw.text((4, 34), hb.msg[:20], fill=C.DIM, font=_font(9))
        if state.owner_name:
            draw.text((4, 48), f"hi {state.owner_name}", fill=C.WHITE, font=_font(9))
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

    # NORMAL HUD
    status_color = C.GREEN if state.ble_connected else C.DIM
    draw.rectangle((0, 0, W, 14), fill=C.PANEL)
    draw.text((4, 2), state.device_name[:10], fill=status_color, font=_font(9))
    draw.text((W - 44, 2), f"T{hb.total} W{hb.waiting}", fill=C.WHITE, font=_font(8))

    msg = hb.msg[:22] if hb.msg else "waiting..."
    draw.text((4, 18), msg, fill=C.WHITE, font=_font(9))

    try:
        mod = get_species_module(state.species_index)
        lines = _pick_sprite_frame(mod, persona, state.tick // 5)
        _draw_ascii_sprite(draw, lines[:5], 8, C.SPECIES_DEFAULT)
    except Exception:
        draw.text((40, 60), "^_^", fill=C.YELLOW, font=_font(14))

    if hb.waiting > 0:
        draw.text((W - 20, H - 12), "!", fill=C.HOT, font=_font(12))

    return img
