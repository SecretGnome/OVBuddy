"""Character / folder-push storage under ~/ovbuddy/characters/."""

from __future__ import annotations

import json
import os
from pathlib import Path


def characters_dir(base_dir: str) -> str:
    d = os.path.join(base_dir, "characters")
    os.makedirs(d, exist_ok=True)
    return d


def list_characters(base_dir: str) -> list:
    root = Path(characters_dir(base_dir))
    out = []
    for p in root.iterdir():
        if p.is_dir() and (p / "manifest.json").is_file():
            try:
                out.append(json.loads((p / "manifest.json").read_text(encoding="utf-8")))
            except (json.JSONDecodeError, OSError):
                pass
    return out
