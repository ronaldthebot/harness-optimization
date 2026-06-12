"""Candidate-harness interface for the meta-harness search.

A *harness* is the code around the fixed model that decides what to store,
retrieve, and show while it works. Meta-harness searches over harnesses; here a
candidate is a Python module under ``agents/<name>.py`` (or ``agents/<name>/``)
exposing a ``Harness`` subclass. Every part is overridable:

    system_prompt()  -- the system message (preamble + skills, or anything)
    skills()         -- which LAB skill manuals to load (None = all)
    tools()          -- tool schema list (default: LAB's 6 closed-workspace tools)
    run()            -- the agent loop itself (default: LAB's run_agent)

The vanilla harness (``agents/baseline_vanilla.py``) is the trivial subclass and
reproduces stock LAB behavior. The first promising lever (per Harvey/Baseten) is
overriding ``run()`` to add context compaction — LAB's loop currently just
breaks on context overflow.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from harness.agent_loop import run_agent
from harness.run import DEFAULT_SKILLS, SYSTEM_PROMPT_PREAMBLE, load_skills
from harness.tools import get_all_tool_definitions

AGENTS_DIR = Path(__file__).resolve().parent / "agents"


class BaseHarness:
    """Default (vanilla) harness. Subclass and override hooks to make a candidate."""

    #: Human-readable name; set by ``load_harness``.
    name: str = "baseline_vanilla"

    def skills(self) -> list[str] | None:
        """LAB skill manuals to load. None means 'all available'."""
        return None

    def tools(self) -> list[dict]:
        """Tool schema exposed to the model."""
        return get_all_tool_definitions()

    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        """Build the system message. Default: LAB preamble + skill manuals."""
        prompt = SYSTEM_PROMPT_PREAMBLE
        if skill_names:
            prompt += load_skills(skill_names)
        return prompt

    def run(
        self,
        *,
        adapter,
        system_prompt: str,
        user_prompt: str,
        tool_executor,
        tools: list[dict],
        max_turns: int,
        transcript_path: str,
    ) -> dict:
        """Run the agent loop. Default: LAB's stock loop."""
        return run_agent(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tool_executor=tool_executor,
            tools=tools,
            max_turns=max_turns,
            transcript_path=transcript_path,
        )

    def resolve_skill_names(self, override: list[str] | None) -> list[str]:
        """Combine an explicit CLI override with the harness's own preference."""
        if override is not None:
            return override
        choice = self.skills()
        return DEFAULT_SKILLS if choice is None else choice


def load_harness(name: str | None) -> BaseHarness:
    """Load a candidate harness by name (module ``agents.<name>`` exposing ``Harness``).

    ``None`` or ``"baseline_vanilla"`` returns the default harness.
    """
    if not name or name == "baseline_vanilla":
        try:
            module = importlib.import_module("agents.baseline_vanilla")
            harness = module.Harness()
        except (ModuleNotFoundError, AttributeError):
            harness = BaseHarness()
        harness.name = "baseline_vanilla"
        return harness

    module = importlib.import_module(f"agents.{name}")
    harness: BaseHarness = module.Harness()
    harness.name = name
    return harness
