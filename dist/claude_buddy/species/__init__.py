from . import axolotl, blob, cactus, capybara, cat, chonk, dragon, duck, ghost, goose, mushroom, octopus, owl, penguin, rabbit, robot, snail, turtle

SPECIES = [
    "axolotl",
    "blob",
    "cactus",
    "capybara",
    "cat",
    "chonk",
    "dragon",
    "duck",
    "ghost",
    "goose",
    "mushroom",
    "octopus",
    "owl",
    "penguin",
    "rabbit",
    "robot",
    "snail",
    "turtle",
]

def species_count():
    return len(SPECIES)

def get_species_module(index: int):
    name = SPECIES[index % len(SPECIES)]
    return __import__(f'claude_buddy.species.{name}', fromlist=[name])
