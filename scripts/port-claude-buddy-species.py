#!/usr/bin/env python3
"""Port ASCII species sprites from upstream claude-buddy C++ to Python modules."""

import re
import sys
from pathlib import Path

UPSTREAM = Path(__file__).resolve().parents[2].parent / "Apps" / "claude-buddy" / "src" / "buddies"
OUT = Path(__file__).resolve().parents[1] / "dist" / "claude_buddy" / "species"


def parse_cpp_sprites(text: str) -> dict:
    sprites = {}
    pattern = re.compile(
        r'static\s+const\s+char\*\s+const\s+(\w+)\s*\[\s*\d+\s*\]\s*=\s*\{([^}]+)\}',
        re.DOTALL,
    )
    for m in pattern.finditer(text):
        name = m.group(1)
        body = m.group(1)
        body = m.group(2)
        strings = re.findall(r'"((?:[^"\\]|\\.)*)"', body)
        lines = [bytes(s, "utf-8").decode("unicode_escape") for s in strings]
        if lines:
            sprites[name] = lines
    return sprites


def port_file(cpp_path: Path, out_path: Path):
    text = cpp_path.read_text(encoding="utf-8")
    sprites = parse_cpp_sprites(text)
    species = cpp_path.stem
    lines = [
        f'"""Species: {species} (ported from claude-buddy)."""',
        "",
        "SPRITES = {",
    ]
    for name, rows in sprites.items():
        lines.append(f'    "{name}": [')
        for row in rows:
            esc = row.replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'        "{esc}",')
        lines.append("    ],")
    lines.append("}")
    lines.append("")
    lines.append("def get_sprite(name: str):")
    lines.append("    return SPRITES.get(name)")
    lines.append("")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out_path} ({len(sprites)} sprites)")


def main():
    upstream = UPSTREAM
    if len(sys.argv) > 1:
        upstream = Path(sys.argv[1])
    if not upstream.is_dir():
        print(f"Upstream buddies dir not found: {upstream}", file=sys.stderr)
        sys.exit(1)
    OUT.mkdir(parents=True, exist_ok=True)
    for cpp in sorted(upstream.glob("*.cpp")):
        port_file(cpp, OUT / f"{cpp.stem}.py")
    names = [p.stem for p in sorted(upstream.glob("*.cpp"))]
    init = OUT / "__init__.py"
    init.write_text(
        "from . import " + ", ".join(names) + "\n\n"
        "SPECIES = [\n"
        + "".join(f'    "{n}",\n' for n in names)
        + "]\n\n"
        "def species_count():\n    return len(SPECIES)\n\n"
        "def get_species_module(index: int):\n"
        "    name = SPECIES[index % len(SPECIES)]\n"
        "    return __import__(f'claude_buddy.species.{name}', fromlist=[name])\n",
        encoding="utf-8",
    )
    print(f"Wrote {init}")


if __name__ == "__main__":
    main()
