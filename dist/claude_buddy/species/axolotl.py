"""Species: axolotl (ported from claude-buddy)."""

SPRITES = {
    "FLOAT": [
        "            ",
    ],
    "BREATHE": [
        "            ",
    ],
    "DEEP": [
        "            ",
    ],
    "CURL": [
        "            ",
        "            ",
    ],
    "SIDE": [
        "            ",
        "            ",
    ],
    "SNORE": [
        "            ",
    ],
    "REST": [
        "            ",
    ],
    "LOOK_L": [
        "            ",
    ],
    "LOOK_R": [
        "            ",
    ],
    "LOOK_U": [
        "            ",
    ],
    "BLINK": [
        "            ",
    ],
    "GILL_L": [
        "            ",
    ],
    "GILL_R": [
        "            ",
    ],
    "CHEW_A": [
        "            ",
    ],
    "CHEW_B": [
        "            ",
    ],
    "WIGGLE": [
        "            ",
    ],
    "TYPE_A": [
        "            ",
    ],
    "TYPE_B": [
        "            ",
    ],
    "THINK": [
        "      ?     ",
    ],
    "SCRIBBLE": [
        "      /     ",
    ],
    "EUREKA": [
        "      *     ",
    ],
    "RELIEF": [
        "    ~~~     ",
    ],
    "ALERT": [
        "    ^  ^    ",
    ],
    "SCAN_L": [
        "    ^  ^    ",
    ],
    "SCAN_R": [
        "    ^  ^    ",
    ],
    "SCAN_U": [
        "    ^  ^    ",
    ],
    "TENSE": [
        "    ^  ^    ",
    ],
    "HUSH": [
        "    ^  ^    ",
    ],
    "CROUCH": [
        "            ",
    ],
    "JUMP": [
        "  \\(    )/  ",
    ],
    "PEAK": [
        "  \\^    ^/  ",
    ],
    "SPIN_L": [
        "            ",
    ],
    "SPIN_R": [
        "            ",
    ],
    "POSE": [
        "    \\__/    ",
    ],
    "TILT_L": [
        "            ",
    ],
    "TILT_R": [
        "            ",
    ],
    "WOOZY": [
        "            ",
    ],
    "WOOZY2": [
        "            ",
    ],
    "STUMBLE": [
        "            ",
    ],
    "DREAMY": [
        "            ",
    ],
    "BLUSH": [
        "            ",
    ],
    "EYES_C": [
        "            ",
    ],
    "TWIRL": [
        "            ",
    ],
    "SIGH": [
        "            ",
    ],
    "WINK": [
        "            ",
    ],
}

def get_sprite(name: str):
    return SPRITES.get(name)
