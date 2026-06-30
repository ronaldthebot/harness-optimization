"""Compatibility wrapper for the shared HF router provider probe.

    uv run python scripts/test_providers.py --trials 3 --input-ktokens 60
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

import _shared  # noqa: F401  -- puts repo-root shared helpers on sys.path
from hf_router.provider_probe import main as provider_probe_main


def main() -> None:
    """LAB compatibility wrapper for the shared provider probe."""
    load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=False)
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    provider_probe_main()


if __name__ == "__main__":
    main()
