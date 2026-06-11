#!/usr/bin/env python3
"""Shared display backends for OVBuddy and ClaudeBuddy."""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Optional

# Optional PIL
try:
    from PIL import Image  # type: ignore
    PIL_AVAILABLE = True
except Exception:
    PIL_AVAILABLE = False

# Terminal helpers imported from ovbuddy when available
_terminal_helpers = None


def _get_terminal_helpers():
    global _terminal_helpers
    if _terminal_helpers is None:
        try:
            import ov_buddy.main as ov
            _terminal_helpers = {
                "enabled": ov._terminal_enabled,
                "home_clear": ov._term_home_clear,
                "hide_cursor": ov._term_hide_cursor,
                "render_screen": ov._term_render_screen,
                "get_time": ov.get_local_time_str,
                "safe_ascii": getattr(ov, "safe_ascii", lambda s: s),
            }
        except Exception:
            _terminal_helpers = {
                "enabled": lambda: False,
                "home_clear": lambda: None,
                "hide_cursor": lambda *a, **k: None,
                "render_screen": lambda *a, **k: False,
                "get_time": lambda fmt="%H:%M": time.strftime(fmt),
                "safe_ascii": lambda s: s,
            }
    return _terminal_helpers


class DisplayBackend:
    name = "base"
    supports_pil = False
    width = 250
    height = 122

    def clear(self, inverted=False):
        return None

    def show_text(self, title_left, title_right, content_lines, inverted=False):
        try:
            print(str(title_left))
            for ln in content_lines or []:
                print(str(ln))
        except Exception:
            pass
        return None

    def show_pil(self, image, **_kwargs):
        return None

    def sleep(self):
        return None

    def pump(self):
        return None


class TerminalDisplayBackend(DisplayBackend):
    name = "terminal"
    supports_pil = False

    def clear(self, inverted=False):
        h = _get_terminal_helpers()
        if h["enabled"]():
            h["home_clear"]()
        return None

    def show_text(self, title_left, title_right, content_lines, inverted=False):
        h = _get_terminal_helpers()
        if h["enabled"]():
            h["render_screen"](title_left, title_right, content_lines, inverted=bool(inverted))
            return None
        print(f"{title_left} {title_right}".strip())
        for ln in content_lines or []:
            print(ln)
        return None

    def show_pil(self, image, **_kwargs):
        h = _get_terminal_helpers()
        self.show_text("OVBuddy", h["get_time"]("%H:%M"), ["(image screen)"], inverted=False)
        return None


class SimDisplayBackend(DisplayBackend):
    name = "sim"
    supports_pil = True

    def __init__(self, out_path, display_type=None):
        self.out_path = out_path
        self._notified = False
        sim_width = os.getenv("OVBUDDY_SIM_WIDTH")
        sim_height = os.getenv("OVBUDDY_SIM_HEIGHT")
        if sim_width and sim_height:
            try:
                self.width = int(sim_width)
                self.height = int(sim_height)
            except (ValueError, TypeError):
                self.width, self.height = (128, 128) if display_type == "lcd" else (250, 122)
        elif display_type == "lcd":
            self.width = 128
            self.height = 128
        else:
            self.width = 250
            self.height = 122

    def clear(self, inverted=False):
        return None

    def show_pil(self, image, **_kwargs):
        if not PIL_AVAILABLE:
            raise RuntimeError("PIL not available; cannot render sim output")
        img = image
        if hasattr(img, "mode") and img.mode not in ("1", "L", "RGB"):
            img = img.convert("RGB")
        img.save(self.out_path)
        if not self._notified:
            print(f"[sim] writing frames to: {self.out_path}")
            self._notified = True
        return None

    def show_text(self, title_left, title_right, content_lines, inverted=False):
        TerminalDisplayBackend().show_text(title_left, title_right, content_lines, inverted=inverted)
        return None


class HardwareEinkBackend(DisplayBackend):
    name = "hardware_eink"
    supports_pil = True
    width = 250
    height = 122

    def __init__(self, epd):
        self.epd = epd
        self.last_image = None

    def clear(self, inverted=False):
        try:
            clear_color = 0x00 if inverted else 0xFF
            self.epd.Clear(clear_color)
        except Exception:
            pass

    def show_pil(self, image, partial=False, burst=False, debug_line="", debug_status="", **_kwargs):
        try:
            display_image = image.convert("1") if image.mode != "1" else image
            if burst and hasattr(self.epd, "displayPartial"):
                image_buffer = self.epd.getbuffer(display_image)
                for _ in range(5):
                    self.epd.displayPartial(image_buffer)
            elif partial and hasattr(self.epd, "displayPartial"):
                image_buffer = self.epd.getbuffer(display_image)
                self.epd.displayPartial(image_buffer)
            else:
                image_buffer = self.epd.getbuffer(display_image)
                self.epd.display(image_buffer)
            self.last_image = display_image.copy() if display_image else None
        except OSError as e:
            try:
                print(f"SPI error, reinitializing display: {e}")
                self.epd.init()
                image_buffer = self.epd.getbuffer(image)
                self.epd.display(image_buffer)
                self.last_image = image.copy() if image else None
            except Exception as e2:
                print(f"Failed to reinitialize display: {e2}")
                raise
        except Exception as e:
            if debug_line or debug_status:
                print(f"Error displaying image ({debug_line}{debug_status}): {e}")
            else:
                print(f"Error displaying image: {e}")

    def sleep(self):
        try:
            self.epd.sleep()
        except Exception:
            pass


class HardwareLCDBackend(DisplayBackend):
    name = "hardware_lcd"
    supports_pil = True

    def __init__(self, device, inverted_getter=None):
        self.device = device
        self.width = 128
        self.height = 128
        self._inverted_getter = inverted_getter
        self._show_pil_error_logged = False
        self._show_pil_error_count = 0

    def clear(self, inverted=False):
        try:
            fill_color = 0 if inverted else 255
            clear_img = Image.new("RGB", (self.width, self.height), (fill_color,) * 3)
            self.device.display(clear_img)
        except Exception as e:
            print(f"Error clearing LCD: {e}")

    def show_pil(self, image, partial=False, debug_line="", debug_status="", inverted=None, **_kwargs):
        try:
            if inverted is None and self._inverted_getter:
                inverted = self._inverted_getter()
            elif inverted is None:
                inverted = False

            if image.mode == "1":
                image = image.convert("RGB")
            elif image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGB")
            if image.mode == "RGBA":
                bg = Image.new("RGB", image.size, (0, 0, 0))
                bg.paste(image, mask=image.split()[3])
                image = bg

            if image.size != (self.width, self.height):
                img_ratio = image.width / image.height
                target_ratio = self.width / self.height
                if img_ratio > target_ratio:
                    new_width = self.width
                    new_height = int(self.width / img_ratio)
                else:
                    new_height = self.height
                    new_width = int(self.height * img_ratio)
                resized = image.resize((new_width, new_height), Image.Resampling.LANCZOS)
                bg_color = (255, 255, 255) if inverted else (0, 0, 0)
                display_img = Image.new("RGB", (self.width, self.height), bg_color)
                x_offset = (self.width - new_width) // 2
                y_offset = (self.height - new_height) // 2
                display_img.paste(resized, (x_offset, y_offset))
                image = display_img
            elif image.mode != "RGB":
                image = image.convert("RGB")

            self.device.display(image)
            self._show_pil_error_logged = False
            self._show_pil_error_count = 0
        except Exception as e:
            self._show_pil_error_count += 1
            if not self._show_pil_error_logged:
                self._show_pil_error_logged = True
                ctx = f" ({debug_line}{debug_status})" if (debug_line or debug_status) else ""
                print(f"WARNING: LCD show_pil failed{ctx}: {e}")
            elif self._show_pil_error_count % 300 == 0:
                print(f"WARNING: LCD show_pil still failing ({self._show_pil_error_count} errors)")

    def sleep(self):
        pass


def make_lcd_splash_image(
    width: int = 128,
    height: int = 128,
    title: str = "ClaudeBuddy",
    subtitle: str = "",
) -> "Image.Image":
    """Black-background splash for LCD init (avoids leaving panel at white OVBuddy loading screen)."""
    if not PIL_AVAILABLE:
        raise RuntimeError("PIL not available")
    from PIL import ImageDraw, ImageFont

    img = Image.new("RGB", (width, height), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 12)
        font_sm = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 9)
    except OSError:
        font = ImageFont.load_default()
        font_sm = font
    draw.text((8, 48), title[:16], fill=(0, 255, 255), font=font)
    if subtitle:
        draw.text((8, 68), subtitle[:18], fill=(200, 200, 200), font=font_sm)
    return img


def init_hardware_lcd(
    display: DisplayBackend,
    inverted: bool = False,
    splash_title: str = "ClaudeBuddy",
    splash_subtitle: str = "",
    max_retries: int = 5,
    retry_delay: float = 2.0,
    orient_fn=None,
) -> bool:
    """Clear LCD and show a black splash; retry on GPIO/SPI busy errors."""
    if not isinstance(display, HardwareLCDBackend):
        return False
    if not PIL_AVAILABLE:
        print("ERROR: PIL not available for LCD init")
        return False

    for attempt in range(max_retries):
        try:
            display.clear(inverted=inverted)
            splash = make_lcd_splash_image(
                display.width,
                display.height,
                title=splash_title,
                subtitle=splash_subtitle,
            )
            if orient_fn is not None:
                splash = orient_fn(splash)
            display.show_pil(splash, inverted=inverted)
            print(f"LCD initialized (splash: {splash_title})")
            return True
        except Exception as e:
            error_msg = str(e)
            busy = (
                "GPIO busy" in error_msg
                or "busy" in error_msg.lower()
                or "SPI" in error_msg
                or "OSError" in error_msg
            )
            if busy and attempt < max_retries - 1:
                print(f"LCD init error (attempt {attempt + 1}/{max_retries}): {e}")
                print(f"Waiting {retry_delay}s before retry...")
                time.sleep(retry_delay)
                continue
            print(f"ERROR: LCD init failed: {e}")
            return False
    return False


def create_display_backend(
    output_mode: str,
    test_mode: bool = False,
    config_file: str = "config.json",
    script_dir: Optional[str] = None,
    display_type: Optional[str] = None,
    inverted_getter=None,
    epd_available: bool = False,
    lcd_available: bool = False,
):
    """Create display backend for the given output mode."""
    script_dir = script_dir or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    mode = (output_mode or "hardware").strip().lower()

    if mode == "terminal":
        return TerminalDisplayBackend()
    if mode == "sim":
        out_path = os.getenv("OVBUDDY_SIM_OUT") or os.path.join(script_dir, "sim-output.png")
        sim_display_type = os.getenv("OVBUDDY_SIM_DISPLAY_TYPE", "").strip().lower()
        if not sim_display_type:
            sim_display_type = display_type or "eink"
            if not display_type:
                config_path = os.path.join(script_dir, config_file)
                if os.path.exists(config_path):
                    try:
                        with open(config_path, "r") as f:
                            sim_display_type = json.load(f).get("display_type", "eink").strip().lower()
                    except Exception:
                        sim_display_type = "eink"
        if sim_display_type not in ("eink", "lcd"):
            sim_display_type = "eink"
        return SimDisplayBackend(out_path, display_type=sim_display_type)

    if test_mode:
        print("Warning: TEST_MODE=1 with hardware output; using terminal backend.")
        return TerminalDisplayBackend()

    dt = (display_type or "eink").strip().lower()
    if not display_type:
        config_path = os.path.join(script_dir, config_file)
        if os.path.exists(config_path):
            try:
                with open(config_path, "r") as f:
                    dt = json.load(f).get("display_type", dt).strip().lower()
            except Exception:
                pass

    if dt == "lcd":
        if not lcd_available:
            print("Warning: LCD driver not available; falling back to terminal.")
            return TerminalDisplayBackend()
        try:
            from luma.core.interface.serial import spi as spi_serial
            from luma.lcd.device import st7735
            serial = spi_serial(port=0, device=0, gpio_DC=25, gpio_RST=27)
            device = st7735(serial, width=128, height=128, rotate=0, h_offset=2, v_offset=3, bgr=True)
            time.sleep(0.1)
            return HardwareLCDBackend(device, inverted_getter=inverted_getter)
        except Exception as e:
            print(f"Warning: failed to initialize LCD ({e}); using terminal.")
            import traceback
            traceback.print_exc()
            return TerminalDisplayBackend()

    if not epd_available:
        print("Warning: EPD driver not available; using terminal backend.")
        return TerminalDisplayBackend()
    try:
        from . import epd2in13_V4
        epd = epd2in13_V4.EPD()
        return HardwareEinkBackend(epd)
    except Exception as e:
        print(f"Warning: failed to construct EPD ({e}); using terminal.")
        return TerminalDisplayBackend()
