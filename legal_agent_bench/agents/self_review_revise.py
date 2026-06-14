"""Self-review / verify-and-revise harness — baseline_vanilla + ONE mechanism.

Failure mode (measured on dev, the *deterministic*, crash-robust part of the gap):
the model finishes a first draft that is INCOMPLETE or MIS-GROUNDED even though a
file is present in ``output/`` — so the loss is content, not placement. Concretely
on dev: the litigation MSJ scores ~6% every trial because the model drafts the
wrong matter entirely (a Title VII motion for the *distractor* complaint instead of
the breach-of-contract/fraud matter the instructions name); the §382, transfer-
impact and motion-brief issue-spotting tasks lose ~30-55% of criteria to *missed
issues* (e.g. TLS-1.2, Art-9 special-category data, a required "acceptable items"
section), *missing specifics* (exact statute/§ numbers, dollar amounts, share
counts) and *wrong severity ratings*. A single forward pass leaves these on the
table.

Mechanism: a runtime **verify-and-revise self-review pass** — the strongest Harvey-
validated harness lever ("revise-after-check" / reflexion-style self-refinement;
cf. Shinn et al., *Reflexion*, NeurIPS 2023; Madaan et al., *Self-Refine*, 2023;
and how diligence/issue memos are actually QC'd: a second read against the record
with a completeness + cite-check + severity checklist). After the normal solve, we
run ONE more agent loop, sharing the same tool executor so the draft in ``output/``
and the source documents persist, with a generic legal-QC review prompt: re-anchor
on the assignment, re-read the sources, and FIX any grounding / completeness /
specificity / format / hygiene defect in place. The review is biased to a no-op
when the draft is already correct (so clean runs stay cheap and untouched) and is
skipped entirely when the first pass was an infra crash (turn_count==0) — nothing
to review. Phase 1 is byte-for-byte the vanilla behaviour, so any delta is
attributable to the review pass. The prompt is general (it injects only the task's
*own* instructions and declared deliverable names) — no task-specific hints.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path

from harness_api import BaseHarness
from harness_loop import run_loop

#: Turn budget for the review pass. Tight on purpose: the adjusted-score gate docks
#: 0.02 per 1M tokens, so the review must be surgical, not a second full draft. Enough
#: to read the draft, spot-check a few sources and make targeted fixes; a runaway is
#: capped here.
REVIEW_MAX_TURNS = 16
#: Workspace subpaths never treated as deliverable candidates.
_SKIP_PARTS = {"skills", "__pycache__", ".git"}


def _fuzzy_overlap(expected: str, candidate: str) -> int:
    ew = set(Path(expected).stem.lower().replace("-", " ").replace("_", " ").split())
    cw = set(Path(candidate).stem.lower().replace("-", " ").replace("_", " ").split())
    return len(ew & cw)


def _is_declared(name: str, declared: list[str]) -> bool:
    """True if ``name`` is (or plausibly is) one of the declared deliverables."""
    if name in declared:
        return True
    ext = Path(name).suffix.lower()
    return any(
        Path(d).suffix.lower() == ext and _fuzzy_overlap(d, name) >= 1 for d in declared
    )


class Harness(BaseHarness):
    """Stock LAB harness + a verify-and-revise self-review pass after the solve."""

    def __init__(self) -> None:
        self._instructions: str = ""
        self._deliverables: list[str] = []

    # Same system prompt as baseline; this hook only captures the task's own
    # assignment text + declared deliverable filenames for the review prompt
    # (run() does not receive the task dict).
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        self._instructions = task.get("instructions", "") or ""
        self._deliverables = self._declared_deliverables(task)
        return super().system_prompt(task, skill_names)

    @staticmethod
    def _declared_deliverables(task: dict) -> list[str]:
        cfg = task.get("config", {}) or {}
        names: set[str] = set()
        deliv = cfg.get("deliverables")
        if isinstance(deliv, dict):
            names.update(deliv.keys())
            names.update(v for v in deliv.values() if isinstance(v, str))
        elif isinstance(deliv, list):
            names.update(d for d in deliv if isinstance(d, str))
        for c in cfg.get("criteria", []) or []:
            for d in (c.get("deliverables") or []):
                if isinstance(d, str):
                    names.add(d)
        return sorted(n for n in names if "." in n)

    # ── review prompt ──────────────────────────────────────────────────

    def _review_prompt(self) -> str:
        if self._deliverables:
            deliv_block = "\n".join(f"  - {d}" for d in self._deliverables)
        else:
            deliv_block = "  - (the final deliverable file(s) named in the assignment)"
        return (
            "[SELF-REVIEW PASS — a quick, surgical QC of the draft you just produced]\n\n"
            "Your draft deliverable(s) are saved in the graded output directory ($OUTPUT_DIR):\n"
            f"{deliv_block}\n\n"
            "THE ASSIGNMENT (the single source of truth for WHAT to produce):\n"
            '"""\n'
            f"{self._instructions.strip()}\n"
            '"""\n\n'
            "Most drafts need few or no changes. Your DEFAULT is to make NO changes. Be strict "
            "about cost and do not redo work that is already correct:\n"
            "  - Do NOT re-read documents you already used, and do NOT re-verify facts/figures "
            "that are already in the draft, unless something specifically looks wrong.\n"
            "  - Do NOT rewrite, reformat, or 'polish' content that is already correct, and never "
            "delete correct content. Make MINIMAL, mostly ADDITIVE edits.\n"
            "  - Work within a few turns.\n\n"
            "Read your draft once (open each deliverable in $OUTPUT_DIR), then scan for ONLY these "
            "high-impact defects and fix any you actually find:\n"
            "1. GROUNDING (critical): Does the deliverable address the exact matter, parties, "
            "claims, agreement and governing law the ASSIGNMENT names? If you drafted or analyzed "
            "the WRONG matter/party/court/instrument — e.g. you were misled by a distractor "
            "document that does not belong to the matter the assignment describes — that is a "
            "critical error: redo it for the correct matter.\n"
            "2. MISSING MATERIAL ISSUES/SECTIONS: For analysis/issue-spotting/diligence work, is "
            "any material issue the record clearly supports MISSING (an overlooked clause, an "
            "internal inconsistency, a regulatory exposure), or is a required section absent (e.g. "
            "one noting items that are acceptable/standard)? Add only issues genuinely supported "
            "by the record — never invent or pad. If you suspect a gap, spot-check the relevant "
            "source (a targeted read/grep, not a full re-read), then add it.\n"
            "3. MISSING SPECIFICS: Where a point is vague, add the specific authority the record "
            "supports — exact statute/regulation/section number, dollar amount, date, share count, "
            "percentage, or severity rating.\n"
            "4. FORMAT/FILENAME/HYGIENE: Each deliverable must be in $OUTPUT_DIR under its EXACT "
            "required filename above; $OUTPUT_DIR must contain ONLY those deliverable file(s). If "
            "a required deliverable is missing from $OUTPUT_DIR, create it there now. Move any "
            "stray scratch files out of $OUTPUT_DIR; do not write review notes to a file.\n\n"
            "Apply fixes by editing the affected deliverable IN PLACE: markdown via the write "
            "tool; .docx/.xlsx/.pptx by regenerating via the skill scripts to the ABSOLUTE path "
            '"$OUTPUT_DIR/<filename>" (a relative output/ path can land in an ungraded sibling '
            "directory). If the draft is already correctly grounded and complete, make no changes "
            "and stop."
        )

    # ── output hygiene helpers ─────────────────────────────────────────

    @staticmethod
    def _output_files(output_dir: Path) -> set[str]:
        if not output_dir.exists():
            return set()
        return {
            str(f.relative_to(output_dir))
            for f in output_dir.rglob("*")
            if f.is_file() and not any(p in _SKIP_PARTS for p in f.relative_to(output_dir).parts)
        }

    def _relocate_review_scratch(self, output_dir: Path, workspace_dir: Path, pre: set[str]) -> None:
        """Move any NON-deliverable file the review *newly* created in output/ to workspace/.

        Backstop for the hygiene instruction: the judge grades files in output/, so a
        stray review note there could cost criteria. Conservative — acts only on files
        that appeared during the review AND match no declared deliverable, so a real
        (re)created deliverable is never moved. No-op if deliverables are unknown.
        """
        if not self._deliverables:
            return
        for rel in self._output_files(output_dir) - pre:
            name = Path(rel).name
            if _is_declared(name, self._deliverables):
                continue
            src = output_dir / rel
            dest = workspace_dir / "_review_scratch" / rel
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dest))
            except OSError:
                pass

    # ── agent loop + review pass ───────────────────────────────────────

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
        # Phase 1: the vanilla solve (byte-for-byte baseline behaviour).
        r1 = run_loop(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tool_executor=tool_executor,
            tools=tools,
            max_turns=max_turns,
            transcript_path=transcript_path,
        )

        # Skip the review only when the first pass was an infra crash (it produced
        # nothing to review) — those are unfixable by the harness and waste tokens.
        if r1.get("turn_count", 0) == 0:
            return r1

        output_dir = Path(tool_executor.output_dir)
        workspace_dir = Path(tool_executor.workspace_dir)
        pre = self._output_files(output_dir)

        # Phase 2: verify-and-revise. Same tool executor → the draft and source docs
        # persist; same system prompt → the skills/tools knowledge carries over.
        review_transcript = (transcript_path + ".review.jsonl") if transcript_path else None
        r2 = run_loop(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=self._review_prompt(),
            tool_executor=tool_executor,
            tools=tools,
            max_turns=REVIEW_MAX_TURNS,
            transcript_path=review_transcript,
        )

        self._relocate_review_scratch(output_dir, workspace_dir, pre)

        return {
            "messages": r2.get("messages"),
            "turn_count": r1["turn_count"] + r2["turn_count"],
            "input_tokens": r1["input_tokens"] + r2["input_tokens"],
            "output_tokens": r1["output_tokens"] + r2["output_tokens"],
            "wall_clock_seconds": round(r1["wall_clock_seconds"] + r2["wall_clock_seconds"], 2),
            "finished_cleanly": r2["finished_cleanly"],
            "context_overflow": r1.get("context_overflow", False) or r2.get("context_overflow", False),
            "tool_metrics": tool_executor.get_metrics(),
            "finish_summary": None,
        }
