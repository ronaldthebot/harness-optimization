"""Make repo-root shared helpers importable from this benchmark.

The benchmark projects in this repository are script-style uv projects rather
than one root installable package, so this mirrors ``_vendor.py`` and adds the
repo's ``shared/`` directory to ``sys.path``.
"""

from __future__ import annotations

import sys
from pathlib import Path

SHARED_ROOT: Path = Path(__file__).resolve().parent.parent / "shared"


def ensure_on_path() -> Path:
    """Insert the repo-root shared module directory on ``sys.path``."""
    if not SHARED_ROOT.exists():
        raise FileNotFoundError(f"shared helpers not found at {SHARED_ROOT}")
    path = str(SHARED_ROOT)
    if path not in sys.path:
        sys.path.insert(0, path)
    return SHARED_ROOT


ensure_on_path()
