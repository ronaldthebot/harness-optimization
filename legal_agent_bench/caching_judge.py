"""LLM judge with Anthropic prompt caching to cut LAB scoring cost.

LAB's judge sends one call per criterion, each re-sending the (large) scoped
deliverable as ``agent_output`` with no caching. Within a task, many criteria
share the same deliverable, so the stable prefix (everything up to ``## Criterion``
in the ``rubric_criterion`` template: intro + task description + agent output) is
identical across those calls. Marking that prefix with ``cache_control`` makes the
first call a cache write (1.25x) and the rest cache reads (~0.1x), cutting the
dominant input cost several-fold.

Drop-in for LAB's ``Judge``: exposes ``.model`` and ``.evaluate_from_file`` so it
can be passed straight to ``evaluation.scoring.score_rubric``. Verdicts are
identical in expectation (temperature 0, same prompt, same JSON schema); only the
billing changes. Falls back to LAB's ``Judge`` for non-Anthropic judge models.
"""

from __future__ import annotations

import anthropic

import _vendor  # noqa: F401
from evaluation.judge import PROMPTS_DIR, _VERDICT_SCHEMA, Judge as LabJudge

_CRITERION_MARKER = "## Criterion"


class CachingJudge:
    """Anthropic judge that caches the per-task deliverable prefix across criteria."""

    def __init__(self, model: str = "claude-sonnet-4-6", max_tokens: int = 16384) -> None:
        self.model = model
        self.max_tokens = max_tokens
        self._fallback = None if model.lower().startswith("claude") else LabJudge(model=model)
        self.client = anthropic.Anthropic(max_retries=2) if self._fallback is None else None

        # Split the rubric template into a cacheable prefix (task + agent output)
        # and a per-criterion suffix (criterion + instructions).
        tmpl = (PROMPTS_DIR / "rubric_criterion.txt").read_text()
        idx = tmpl.index(_CRITERION_MARKER)
        self._prefix_tmpl = tmpl[:idx]   # has {task_description}, {agent_output}
        self._suffix_tmpl = tmpl[idx:]   # has {criterion_title}, {match_criteria}

    def evaluate_from_file(self, prompt_name: str, variables: dict) -> dict:
        if self._fallback is not None or prompt_name != "rubric_criterion":
            judge = self._fallback or LabJudge(model=self.model)
            return judge.evaluate_from_file(prompt_name, variables)
        prefix = self._prefix_tmpl.format(
            task_description=variables["task_description"], agent_output=variables["agent_output"]
        )
        suffix = self._suffix_tmpl.format(
            criterion_title=variables["criterion_title"], match_criteria=variables["match_criteria"]
        )
        return self._evaluate(prefix, suffix)

    def _evaluate(self, prefix: str, suffix: str, _retries: int = 2) -> dict:
        last_err: Exception | None = None
        for attempt in range(_retries):
            kwargs: dict = {
                "model": self.model,
                "max_tokens": self.max_tokens,
                "temperature": 0.0,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prefix, "cache_control": {"type": "ephemeral"}},
                            {"type": "text", "text": suffix},
                        ],
                    }
                ],
            }
            if attempt < _retries - 1:
                kwargs["output_config"] = {"format": {"type": "json_schema", "schema": _VERDICT_SCHEMA}}
            try:
                resp = self.client.messages.create(**kwargs)
            except anthropic.InternalServerError as e:
                last_err = e
                continue
            if resp.stop_reason == "max_tokens":
                raise ValueError("Judge response truncated (max_tokens); scope deliverables.")
            try:
                return LabJudge._parse_json(resp.content[0].text)
            except (ValueError, Exception) as e:  # noqa: BLE001
                last_err = e
        raise ValueError(f"Judge returned unparseable response after {_retries} attempts: {last_err}")
