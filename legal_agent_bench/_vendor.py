"""Make the vendored harvey-labs checkout importable.

harvey-labs ships no build backend, so instead of installing it as a package
we put its repo root on ``sys.path``. Its modules (``harness``, ``evaluation``,
``sandbox``, ``utils``) then import as ordinary top-level packages, exactly as
they do when running from inside the harvey-labs checkout.

Import this module (``import _vendor``) before importing any ``harness.*`` /
``evaluation.*`` / ``sandbox.*`` symbol.
"""

from __future__ import annotations

import sys
from pathlib import Path

# legal_agent_bench/vendor/harvey-labs
VENDOR_ROOT: Path = Path(__file__).resolve().parent / "vendor" / "harvey-labs"


def ensure_on_path() -> Path:
    """Insert the vendored harvey-labs root on sys.path (idempotent).

    Returns the vendored repo root, which is also the LAB ``BENCH_ROOT`` (the
    directory that contains ``tasks/`` and ``results/``).
    """
    if not VENDOR_ROOT.exists():
        raise FileNotFoundError(
            f"vendored harvey-labs not found at {VENDOR_ROOT}. "
            "Run scripts/setup.sh to clone it."
        )
    p = str(VENDOR_ROOT)
    if p not in sys.path:
        sys.path.insert(0, p)
    return VENDOR_ROOT


BENCH_ROOT: Path = ensure_on_path()
