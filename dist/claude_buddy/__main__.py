"""Entry point for `python3 -m claude_buddy`."""

import os
import sys

# Allow `python3 claude_buddy/__main__.py` when cwd is the ovbuddy dist folder
_dist = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _dist not in sys.path:
    sys.path.insert(0, _dist)

from claude_buddy.main import run

if __name__ == "__main__":
    run()
