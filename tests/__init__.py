"""Test package: puts the plugin's library folder first on sys.path."""
from __future__ import annotations

import os
import sys

LIB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "solution", "lib")
if LIB in sys.path:
    sys.path.remove(LIB)
sys.path.insert(0, LIB)
