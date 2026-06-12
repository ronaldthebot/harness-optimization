"""Vanilla LAB harness — the parent candidate for the meta-harness search.

Reproduces stock harvey-labs behavior: LAB system-prompt preamble + all skill
manuals, the 6 closed-workspace tools, and LAB's plain agent loop. Meta-harness
candidates subclass ``BaseHarness`` (see ``harness_api.py``) and override hooks;
this one overrides nothing.
"""

from __future__ import annotations

from harness_api import BaseHarness


class Harness(BaseHarness):
    """Stock LAB harness (no overrides)."""
