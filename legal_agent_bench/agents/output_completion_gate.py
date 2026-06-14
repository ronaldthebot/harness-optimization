"""Deliverable completion gate — copied from baseline_vanilla, plus ONE mechanism.

Failure mode (dominant on dev): the model finishes a task and *believes* it saved
the deliverable to ``output/``, but the file actually landed in ``workspace/`` (most
often ``workspace/output/``). The grader only reads the run's ``output/`` dir, so an
otherwise-good run scores 0 on every criterion. On dev this hit ~6 runs and is the
single largest fixable drag on the pooled criterion pass rate. Root cause: binary
deliverables (.docx/.xlsx/.pptx) are built via ``bash`` skill scripts, and a relative
``output/`` path resolves against bash's working directory rather than the graded
output directory (they are siblings, not nested, in host mode).

Mechanism: a "stop hook that validates deliverables before a run ends" (an emergent,
Harvey-validated harness pattern — Artificial Lawyer on Harvey harness engineering;
LAB "Initial Results"). When the model stops with no tool call, we check the *graded*
output dir against the task's *declared* deliverable filenames. If a declared
deliverable is absent there, we inject one corrective message telling the model to
write the final deliverable to the absolute ``$OUTPUT_DIR/<name>`` (which resolves to
the graded dir in every mode), then let it continue. As a last-resort safety net,
after the loop we copy any declared deliverable the model produced elsewhere in the
workspace into ``output/`` under its exact declared filename. Nothing else changes
(same system prompt, skills, tools), so any delta is attributable to this gate.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from harness.agent_loop import _log_tool, _log_turn

from harness_api import BaseHarness

#: Max corrective nudges before falling back to the safety-net copy. Bounds cost.
MAX_NUDGES = 2
#: Workspace subpaths never treated as deliverable candidates (skill scripts, caches).
_SKIP_PARTS = {"skills", "__pycache__", ".git"}


def _fuzzy_overlap(expected: str, candidate: str) -> int:
    """Keyword overlap between two filenames (mirrors the LAB judge's matcher)."""
    ew = set(Path(expected).stem.lower().replace("-", " ").replace("_", " ").split())
    cw = set(Path(candidate).stem.lower().replace("-", " ").replace("_", " ").split())
    return len(ew & cw)


def _match_one(expected: str, candidates: list[str], used: set[str]) -> str | None:
    """Resolve one expected deliverable to a candidate file (LAB judge logic, no LLM).

    Order: exact name, then sole file of the same extension, then best keyword
    overlap among same-extension files. ``output.*`` (thread export) is ignored.
    """
    if expected in candidates and expected not in used:
        return expected
    ext = Path(expected).suffix.lower()
    same_ext = [
        c for c in candidates
        if c not in used and Path(c).stem.lower() != "output" and Path(c).suffix.lower() == ext
    ]
    if len(same_ext) == 1:
        return same_ext[0]
    best, best_score = None, 0
    for c in same_ext:
        score = _fuzzy_overlap(expected, c)
        if score > best_score:
            best, best_score = c, score
    return best


class Harness(BaseHarness):
    """Stock LAB harness + a deliverable completion gate around the agent loop."""

    def __init__(self) -> None:
        self._expected: list[str] = []

    # Same prompt as baseline; we only use this hook to capture the task's
    # declared deliverable filenames (run() does not receive the task dict).
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        self._expected = self._declared_deliverables(task)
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
            for d in c.get("deliverables", []) or []:
                if isinstance(d, str):
                    names.add(d)
        return sorted(n for n in names if "." in n)

    # ── Gate helpers ──────────────────────────────────────────────────

    @staticmethod
    def _output_basenames(output_dir: Path) -> list[str]:
        if not output_dir.exists():
            return []
        skip_ext = {".lock", ".map"}
        return [
            f.name for f in output_dir.rglob("*")
            if f.is_file()
            and not any(p in _SKIP_PARTS for p in f.relative_to(output_dir).parts)
            and f.suffix.lower() not in skip_ext
        ]

    def _is_incomplete(self, output_dir: Path) -> bool:
        """True iff the graded output dir holds no gradeable file at all.

        High-precision trigger: every dev run that scored 0 from a misplaced
        deliverable had a literally empty output/, while every healthy run had at
        least one file there (including runs that delivered markdown the judge
        accepts cross-extension via its LLM matcher). Gating on emptiness recovers
        the dominant failure with no false positives on good runs.
        """
        return len(self._output_basenames(output_dir)) == 0

    def _missing_in_output(self, output_dir: Path) -> list[str]:
        """Declared deliverables not resolvable in output/ (LAB judge logic, no LLM)."""
        actual = self._output_basenames(output_dir)
        used: set[str] = set()
        missing: list[str] = []
        for exp in self._expected:
            m = _match_one(exp, actual, used)
            if m is None:
                missing.append(exp)
            else:
                used.add(m)
        return missing

    @staticmethod
    def _workspace_candidates(workspace_dir: Path) -> list[Path]:
        if not workspace_dir.exists():
            return []
        return [
            f for f in workspace_dir.rglob("*")
            if f.is_file() and not any(p in _SKIP_PARTS for p in f.relative_to(workspace_dir).parts)
        ]

    def _build_nudge(self, missing: list[str], workspace_dir: Path) -> str:
        miss_str = ", ".join(missing)
        cand = self._workspace_candidates(workspace_dir)
        cand_names = sorted({c.name for c in cand})
        hint = ""
        if cand_names:
            shown = ", ".join(cand_names[:8])
            hint = (
                "\nFiles you created OUTSIDE the graded directory (these are NOT graded): "
                f"{shown}\n"
            )
        return (
            "[HARNESS CHECK — required deliverable is not in the graded output directory]\n\n"
            "The only files that will be graded are those in the output directory, given by "
            "the environment variable $OUTPUT_DIR. It is currently missing: "
            f"{miss_str}.\n{hint}\n"
            "Likely cause: a relative path such as `output/<name>` passed to a bash or "
            "skill-script command is resolved against your bash working directory, which is "
            "NOT the graded output directory — so the file was written somewhere ungraded.\n\n"
            "Fix it now, then stop:\n"
            "1. Write each FINAL deliverable into the graded directory using its EXACT "
            "required filename:\n"
            "   - Markdown: use the `write` tool (it always targets the output directory).\n"
            "   - .docx/.xlsx/.pptx: re-run your skill conversion writing to the ABSOLUTE path "
            "\"$OUTPUT_DIR/<filename>\" (e.g. "
            "`python skills/docx/scripts/generate_from_md.py draft.md \"$OUTPUT_DIR/<filename>.docx\"`).\n"
            "2. Verify with `ls -la \"$OUTPUT_DIR\"` and confirm every required deliverable is listed.\n"
            "Do NOT copy scratch or intermediate files into the output directory — only the "
            "final deliverable(s)."
        )

    def _reconcile(self, output_dir: Path, workspace_dir: Path) -> None:
        """Safety net: copy any declared deliverable built elsewhere into output/.

        Only acts on declared deliverable filenames the model itself produced
        (matched by the judge's own resolution logic), and writes under the exact
        declared name — so it cannot pollute output/ with scratch.
        """
        if not self._expected:
            return
        missing = self._missing_in_output(output_dir)
        if not missing:
            return
        candidates = self._workspace_candidates(workspace_dir)
        cand_names = [c.name for c in candidates]
        used: set[str] = set()
        for exp in missing:
            if exp == "<your deliverable>":
                continue
            match = _match_one(exp, cand_names, used)
            if not match:
                continue
            src = next((c for c in candidates if c.name == match), None)
            if src is None:
                continue
            used.add(match)
            try:
                output_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, output_dir / exp)
            except OSError:
                pass

    # ── Agent loop with the gate ───────────────────────────────────────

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
        output_dir = Path(tool_executor.output_dir)
        workspace_dir = Path(tool_executor.workspace_dir)

        messages = [
            adapter.make_system_message(system_prompt),
            adapter.make_user_message(user_prompt),
        ]
        total_in = total_out = turn_count = 0
        nudges_left = MAX_NUDGES
        start = time.time()
        context_overflow = False
        response = None

        transcript_file = None
        if transcript_path:
            Path(transcript_path).parent.mkdir(parents=True, exist_ok=True)
            transcript_file = open(transcript_path, "w")
        try:
            for turn in range(max_turns):
                turn_count = turn + 1
                try:
                    response = adapter.chat(messages, tools)
                except Exception as e:  # noqa: BLE001 -- overflow is a normal terminal state
                    msg = str(e)
                    if "prompt is too long" in msg or "context_length_exceeded" in msg:
                        context_overflow = True
                        print(f"Context window exceeded on turn {turn_count}: {msg}")
                        break
                    raise

                messages.append(response.message)
                total_in += response.input_tokens
                total_out += response.output_tokens
                if transcript_file:
                    _log_turn(transcript_file, turn_count, "assistant", response)

                if not response.tool_calls:
                    if self._is_incomplete(output_dir) and nudges_left > 0:
                        nudges_left -= 1
                        nudge = self._build_nudge(self._expected or ["<your deliverable>"], workspace_dir)
                        messages.append(adapter.make_user_message(nudge))
                        if transcript_file:
                            _log_tool(transcript_file, turn_count, "deliverable_gate",
                                      {"output_empty": True}, nudge[:1000])
                        continue
                    break

                tool_results = []
                for tc in response.tool_calls:
                    result = tool_executor.execute(tc.name, tc.arguments)
                    if transcript_file:
                        _log_tool(transcript_file, turn_count, tc.name, tc.arguments, result)
                    tool_results.append((tc, result))
                messages.extend(
                    adapter.make_tool_result_messages([(tc.id, r) for tc, r in tool_results])
                )
        finally:
            if transcript_file:
                transcript_file.close()

        # Last-resort safety net: only when the graded dir is still empty, relocate
        # any declared deliverable the model built elsewhere (e.g. workspace/output/).
        # Guarded by emptiness so a healthy run's output/ is never touched.
        if self._is_incomplete(output_dir):
            self._reconcile(output_dir, workspace_dir)

        return {
            "messages": messages,
            "turn_count": turn_count,
            "input_tokens": total_in,
            "output_tokens": total_out,
            "wall_clock_seconds": round(time.time() - start, 2),
            "finished_cleanly": (
                not context_overflow and (not response.tool_calls if turn_count > 0 else False)
            ),
            "context_overflow": context_overflow,
            "tool_metrics": tool_executor.get_metrics(),
            "finish_summary": None,
        }
