"""Shared pytest setup for looker-to-omni-content-migrator.

All fixtures are synthetic e-commerce examples with zero external network calls.
"""

from __future__ import annotations

import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
if str(SKILL_ROOT) not in sys.path:
    sys.path.insert(0, str(SKILL_ROOT))
