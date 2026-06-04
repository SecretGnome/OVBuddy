"""Persistent buddy stats (NVS replacement)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import List

TOKENS_PER_LEVEL = 50000


@dataclass
class Stats:
    nap_seconds: int = 0
    approvals: int = 0
    denials: int = 0
    velocity: List[int] = field(default_factory=lambda: [0] * 8)
    vel_idx: int = 0
    vel_count: int = 0
    level: int = 0
    tokens: int = 0
    _dirty: bool = False

    def add_tokens(self, n: int):
        self.tokens += max(0, n)
        self.level = self.tokens // TOKENS_PER_LEVEL
        self._dirty = True

    def record_approval(self, seconds: int):
        self.approvals += 1
        self.velocity[self.vel_idx] = min(255, max(0, seconds))
        self.vel_idx = (self.vel_idx + 1) % 8
        if self.vel_count < 8:
            self.vel_count += 1
        self._dirty = True

    def record_deny(self):
        self.denials += 1
        self._dirty = True

    def to_status_dict(self) -> dict:
        return {
            "appr": self.approvals,
            "deny": self.denials,
            "vel": self.velocity[self.vel_idx - 1] if self.vel_count else 0,
            "nap": self.nap_seconds // 60,
            "lvl": self.level,
        }


def _stats_path(base_dir: str) -> str:
    return os.path.join(base_dir, "buddy_stats.json")


def load_stats(base_dir: str) -> Stats:
    path = _stats_path(base_dir)
    if not os.path.isfile(path):
        return Stats()
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        s = Stats()
        s.nap_seconds = int(d.get("nap", 0))
        s.approvals = int(d.get("appr", 0))
        s.denials = int(d.get("deny", 0))
        s.vel_idx = int(d.get("vidx", 0)) % 8
        s.vel_count = min(8, int(d.get("vcnt", 0)))
        s.level = int(d.get("lvl", 0))
        s.tokens = int(d.get("tok", 0))
        vel = d.get("vel", [])
        if isinstance(vel, list) and len(vel) == 8:
            s.velocity = [int(x) for x in vel]
        return s
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        return Stats()


def save_stats(base_dir: str, stats: Stats):
    if not stats._dirty:
        return
    path = _stats_path(base_dir)
    os.makedirs(base_dir, exist_ok=True)
    data = {
        "nap": stats.nap_seconds,
        "appr": stats.approvals,
        "deny": stats.denials,
        "vidx": stats.vel_idx,
        "vcnt": stats.vel_count,
        "lvl": stats.level,
        "tok": stats.tokens,
        "vel": stats.velocity,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    stats._dirty = False
