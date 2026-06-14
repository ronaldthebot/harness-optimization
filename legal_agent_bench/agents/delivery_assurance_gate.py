"""ACP coverage playbook + a deterministic deliverable-ASSURANCE gate.

This COPIES the frontier ``analysis_coverage_playbook`` (its analyze/review
system-prompt methodology is kept byte-for-byte below, so every prior win is
preserved) and stacks ONE new mechanism on top: after the normal solve, a
deterministic post-pass that GUARANTEES each declared deliverable lands intact in
the graded ``output/`` dir, by sourcing the fullest version the model produced
anywhere in the run. No extra model calls, so it adds ~zero tokens.

ONE mechanism, three facets of the same goal ("the completed work must reach the
graded output dir"):
  1. RECONCILE a MISPLACED deliverable. In --no-sandbox host mode bash's cwd is
     the workspace and the graded ``output/`` is a SIBLING dir, so a relative
     ``output/...`` from a skill script lands in the ungraded ``workspace/output/``
     and the graded dir stays empty -> every criterion fails. (Dev frontier:
     healthcare MSA t0 built both .docx in ``workspace/output/`` -> output/ empty
     -> 1/94, while its sibling trials score 87-90%; environmental ASAOC redline
     t0 left the markup .docx in ``workspace/`` -> 0/53.)
  2. REGENERATE a TRUNCATED .docx. The declared .docx is in output/ but the build
     only captured a header/stub (funds compliance-manual: the .docx parses to 419
     chars while a fuller markdown the model wrote sits beside it) -> 4/101. We
     rebuild the .docx from the fullest same-stem markdown.
  3. FINAL-MESSAGE FALLBACK. If after (1)-(2) the graded dir is still completely
     empty and the model wrote no recoverable file anywhere, persist the model's
     last substantial assistant message as the named deliverable. This catches the
     "did the analysis, then put it only in the chat reply and saved nothing"
     crash that pure file-reconcile cannot. ACP's prompt nudges delivery only for
     analyze/review, so this insures DRAFT/RESEARCH runs too.

Why a gate and not a second model loop: a crashed run drops 30-90 criteria at
once -- far more than any per-criterion coverage gap -- and a prior unguarded
second-loop "fix it" review proved both expensive (~+1.1M tokens/run) and risky
(it can destroy a good deliverable). This gate is purely deterministic file
repair: no model calls, ~zero added tokens.

High precision so healthy runs are provably UNTOUCHED. For each DECLARED
deliverable D, resolve it in output/ (exact name, mirroring the judge's matcher).
If the resolved file is present AND parses to >= ``MIN_OK_CHARS`` (or is an
extension we can't parse, treated as healthy) -> leave it ALONE. Only when D is
MISSING or TRUNCATED do we act: find the fullest same-stem source the run
produced (across output/ and workspace/), require it to be substantially fuller
than what is already there, and place a complete copy at output/D under D's EXACT
name. The gate fires ONLY on runs already scoring ~0 on the affected deliverable,
so it can only raise a score, never lower one; on the 64 healthy dev runs the
trigger is provably inert (the smallest healthy deliverable parses to ~13k chars,
vs the 0/419-char crashes -- a clean separation well below MIN_OK_CHARS). The
final-message fallback likewise fires only when output/ is completely empty (the
run already scores 0), so it too is strictly additive.

Sources / techniques: Harvey harness-engineering "verify the deliverable before
the run ends" (stop/finish hooks that confirm the artifact is present and
complete); the LAB judge's own deliverable-resolution logic (exact ->
fuzzy-same-extension), reused minus its LLM step so the gate can only place a
genuine same-named deliverable; root causes located by transcript/output analysis
of the dev crash runs. Fully task-neutral -- it keys only on the task's own
DECLARED deliverable filenames, never on task identity.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path

from harness_api import BaseHarness

#: Only issue-spotting / analytical genres get the methodology (draft/research
#: keep the byte-for-byte baseline prompt = clean control). The delivery GATE,
#: by contrast, runs for ALL work types -- delivery crashes hit drafts too.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}

#: A resolved deliverable that parses to >= this many characters is considered
#: healthy and is never touched. Chosen from the dev distribution: crashed
#: deliverables parse to 0 or ~419 chars; the smallest healthy one is ~13k, so
#: any threshold in (500, 13000) is zero-false-positive. 1500 leaves wide margin.
MIN_OK_CHARS = 1500

#: A replacement source must parse to >= this AND be clearly fuller than what's
#: in output/ (a stub) before we use it -- keeps the trigger high-precision.
_FULLER_FACTOR = 3

#: Extensions we can parse to gauge completeness. Others (.xlsx/.pptx/.pdf) are
#: treated as "present = healthy" (conservative: never repair what we can't read).
_TEXT_EXTS = {".md", ".markdown", ".txt"}
#: Dirs we never scan for replacement sources (skill scaffolding / build cruft).
_SKIP_DIR_PARTS = {"skills", "__pycache__", ".git", "_pre_review_snapshot", "_review_scratch"}
#: Repo-vendored docx generator (markdown -> .docx) for repairing a truncated .docx.
_DOCX_GEN = (
    Path(__file__).resolve().parent.parent
    / "vendor" / "harvey-labs" / "harness" / "skills" / "docx" / "scripts" / "generate_from_md.py"
)

#: Appended to the END of the system prompt (best recency, resent every turn).
#: Lean on purpose -- encodes coverage + precision + a conditional issue lens +
#: correct delivery, WITHOUT mandating exhaustive full-document reads or a
#: written inventory (those tripled token cost in the prior heavy version).
METHODOLOGY = """\
## How to do this analysis/review work well

You are graded on COVERAGE (did you capture every point the record supports that
the assignment asks for?) and PRECISION (is each point pinned to its exact
source, authority, and figures?). A fluent-looking deliverable that captures only
the obvious few points fails most of the rubric. Work systematically rather than
ad hoc:

1. SCOPE FIRST. List the specific questions, categories, or deliverable sections
   the assignment asks for, and which documents bear on each. (Keep this note in
   $WORKSPACE_DIR, never the output directory.)

2. COVER EVERY ITEM the assignment calls for — work through each question /
   category and each in-scope document that bears on it; do not stop after the
   obvious few. Anchor each point precisely: the source (section / clause / page
   + document name); the exact figures from the record (amounts, dates,
   percentages, share counts — quote them, don't paraphrase); and, where one
   applies, the precise controlling authority (e.g. "Section 5.3(b)" or a
   specific statute/regulation subsection), never "the agreement" or "applicable
   law". Read what you need to answer each item, but you don't have to re-read
   every document end to end.

3. IF THE ASSIGNMENT ASKS YOU TO ASSESS, IDENTIFY ISSUES, CRITIQUE, COMPARE, OR
   RECOMMEND (skip this for pure extraction/summary), apply an issue lens to each
   item and hunt for what is most often missed:
   - deviation from market standard, the governing framework, or the playbook;
   - internal inconsistency, broken cross-reference, or math that does not tie;
   - missing or inadequate protection, representation, covenant, condition,
     carve-out, consent, notice, or disclosure;
   - legal / regulatory / compliance exposure (cite the statute / regulation /
     case);
   - OMISSION — something this matter requires that is simply absent.
   Give each issue a severity rating (e.g. Critical / High / Medium / Low) with a
   one-line reason and a concrete recommendation. Unless the assignment says
   otherwise, include a clearly labeled section listing items you reviewed and
   found acceptable / market-standard — rubrics frequently require it.

4. DISCIPLINE. Capture only what the record actually supports and cite the source
   for each point. Never invent issues, authorities, or figures to pad — a
   fabricated entry fails its criterion and undercuts your real findings.

5. DELIVER IT so it counts — thorough analysis is worthless if it never reaches
   the graded output directory. Produce the file the assignment names, under that
   EXACT filename:
   - Markdown: use the `write` tool with just the bare filename (e.g.
     "analysis.md") — the harness routes a relative write path to the output
     directory automatically. Do NOT prefix it with "$OUTPUT_DIR" or any
     directory (the write tool does not expand variables, so that would create a
     stray folder instead of your file).
   - .docx / .xlsx / .pptx: build it with the skill scripts and write it to the
     ABSOLUTE path "$OUTPUT_DIR/<filename>" in bash — here a bare "output/..."
     path lands in an ungraded sibling directory. Then re-open the file to
     confirm your COMPLETE content is there, and regenerate it if not.
   Never finish with your analysis only in a chat message — it must be a saved
   file in the output directory. Keep ONLY the requested deliverable(s) there;
   put scratch notes and generator scripts in $WORKSPACE_DIR.
"""


def _stem_words(name: str) -> set[str]:
    return set(Path(name).stem.lower().replace("-", " ").replace("_", " ").split())


def _overlap(a: str, b: str) -> int:
    return len(_stem_words(a) & _stem_words(b))


class Harness(BaseHarness):
    """Frontier ACP playbook + a deterministic deliverable-assurance gate."""

    def __init__(self) -> None:
        self._work_type: str = ""
        self._deliverables: list[str] = []

    # Same system prompt as the frontier ACP (append the analyze/review
    # methodology for those work types only). ALSO capture the task's declared
    # deliverable filenames for the gate (run() has no task dict).
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        cfg = task.get("config", {}) or {}
        self._work_type = cfg.get("work_type", "") or ""
        self._deliverables = self._declared_deliverables(task)
        prompt = super().system_prompt(task, skill_names)
        if self._work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        return prompt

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

    # ── gate helpers (all deterministic, no model calls) ────────────────

    @staticmethod
    def _parse_len(p: Path) -> int | None:
        """Parsed character length of a file, or None if we can't/shouldn't parse it."""
        ext = p.suffix.lower()
        try:
            if ext in _TEXT_EXTS:
                return len(p.read_text(encoding="utf-8", errors="replace"))
            if ext == ".docx":
                r = subprocess.run(
                    ["pandoc", str(p), "-t", "markdown", "--wrap=none"],
                    capture_output=True, text=True, timeout=60,
                )
                return len(r.stdout) if r.returncode == 0 else None
        except Exception:  # noqa: BLE001 -- a parse failure must not crash the run
            return None
        return None  # extensions we don't gauge (.xlsx/.pptx/.pdf): treat as healthy

    @staticmethod
    def _output_file_list(output_dir: Path) -> list[Path]:
        if not output_dir.exists():
            return []
        return [
            f for f in output_dir.rglob("*")
            if f.is_file() and not any(p in _SKIP_DIR_PARTS for p in f.relative_to(output_dir).parts)
        ]

    def _source_qualifies(self, deliverable: str, src: Path) -> bool:
        """A replacement candidate must clearly be a version of ``deliverable`` -- its
        exact stem, or >=2 (or all, for short names) stem words shared -- so we never
        deliver a copied source document that merely shares one common word."""
        target_words = _stem_words(deliverable)
        if Path(src).stem.lower().replace("-", " ").replace("_", " ") == \
           Path(deliverable).stem.lower().replace("-", " ").replace("_", " "):
            return True
        return _overlap(deliverable, src.name) >= min(2, len(target_words))

    def _fullest_source(self, deliverable: str, roots: list[Path],
                        len_cache: dict[Path, int | None]) -> tuple[Path, int] | None:
        """Best same-stem source for ``deliverable`` across roots (output/ + workspace/).

        Candidates must clearly match the deliverable (``_source_qualifies``) and
        parse to >= MIN_OK_CHARS. Ranked by (same-extension-as-target, stem overlap,
        parsed length) so the genuine deliverable beats copied source docs / scratch.
        """
        target_ext = Path(deliverable).suffix.lower()
        ranked: list[tuple[int, int, int, str]] = []
        seen: set[Path] = set()
        for root in roots:
            if not root.exists():
                continue
            for f in root.rglob("*"):
                if not f.is_file() or f in seen:
                    continue
                if any(p in _SKIP_DIR_PARTS for p in f.relative_to(root).parts):
                    continue
                seen.add(f)
                if not self._source_qualifies(deliverable, f):
                    continue
                if f not in len_cache:
                    len_cache[f] = self._parse_len(f)
                n = len_cache[f]
                if n is None or n < MIN_OK_CHARS:
                    continue
                ranked.append((1 if f.suffix.lower() == target_ext else 0,
                               _overlap(deliverable, f.name), n, str(f)))
        if not ranked:
            return None
        ranked.sort(reverse=True)
        _same, _ov, n, fstr = ranked[0]
        return Path(fstr), n

    def _regen_docx(self, md_path: Path, out_path: Path) -> bool:
        """Regenerate a .docx from markdown via the docx skill; True on success."""
        if not _DOCX_GEN.exists():
            return False
        try:
            r = subprocess.run(
                [sys.executable, str(_DOCX_GEN), str(md_path), str(out_path)],
                capture_output=True, text=True, timeout=180,
            )
            return r.returncode == 0 and out_path.exists() and (self._parse_len(out_path) or 0) >= MIN_OK_CHARS
        except Exception:  # noqa: BLE001
            return False

    def _complete_deliverables(self, output_dir: Path, workspace_dir: Path) -> list[str]:
        """Ensure each declared deliverable is present and complete in output/.

        Fires ONLY in two provably-safe situations, both of which mean the run is
        already scoring ~0 on the affected deliverable:
          (1) TRUNCATED -- a file named EXACTLY like the deliverable is in output/
              but parses below MIN_OK_CHARS (the judge's exact match scores this
              stub, so replacing it can only help).
          (2) EMPTY OUTPUT -- output/ has NO file with substantial parseable content
              (and none we can't parse), so the judge has nothing real to match;
              we reconcile the deliverable the model built elsewhere into output/.
        If output/ holds any substantial file under a different name (the judge's
        LLM fallback may be scoring it), we do NOT touch it -- keeping the gate
        provably non-destructive. Returns the repaired deliverable names.
        """
        if not self._deliverables:
            return []
        output_dir.mkdir(parents=True, exist_ok=True)
        out_files = self._output_file_list(output_dir)
        len_cache: dict[Path, int | None] = {f: self._parse_len(f) for f in out_files}
        # "Substantial" = parseable >= MIN_OK, OR an extension we can't gauge (assume real).
        has_substantial = any((n is None or n >= MIN_OK_CHARS) for n in len_cache.values())

        repaired: list[str] = []
        for D in self._deliverables:
            exact = next((f for f in out_files if f.name == D), None)
            if exact is not None:
                n = len_cache.get(exact)
                if n is None or n >= MIN_OK_CHARS:
                    continue  # present & healthy (or unparseable -> assume healthy)
                cur_len = n  # TRUNCATED exact-named deliverable
            else:
                if has_substantial:
                    continue  # judge may be scoring another file by name/LLM -> hands off
                cur_len = 0  # EMPTY output -> safe to reconcile

            best = self._fullest_source(D, [output_dir, workspace_dir], len_cache)
            if not best:
                continue
            src, src_len = best
            if src_len < max(MIN_OK_CHARS, cur_len * _FULLER_FACTOR):
                continue
            target = output_dir / D
            target.parent.mkdir(parents=True, exist_ok=True)
            d_ext, src_ext = Path(D).suffix.lower(), src.suffix.lower()
            try:
                if src_ext == d_ext:
                    shutil.copy2(src, target)
                    repaired.append(D)
                elif d_ext == ".docx" and src_ext in _TEXT_EXTS:
                    if self._regen_docx(src, target):
                        repaired.append(D)
                    else:
                        # Fallback: deliver the markdown and drop the stub so the
                        # judge's cross-extension matcher resolves to the full text.
                        shutil.copy2(src, output_dir / (Path(D).stem + src_ext))
                        if exact is not None and exact.exists() and (len_cache.get(exact) or 0) < MIN_OK_CHARS:
                            exact.unlink(missing_ok=True)
                        repaired.append(D)
                else:
                    shutil.copy2(src, output_dir / (Path(D).stem + src_ext))
                    repaired.append(D)
            except OSError:
                continue
        return repaired

    @staticmethod
    def _last_substantial_assistant_text(messages: list | None) -> str:
        """The model's last assistant message whose text is substantial enough to be a
        deliverable (>= MIN_OK_CHARS), else ''. Messages are OpenAI chat dicts."""
        if not messages:
            return ""
        for m in reversed(messages):
            if isinstance(m, dict) and m.get("role") == "assistant":
                c = m.get("content")
                if isinstance(c, str) and len(c.strip()) >= MIN_OK_CHARS:
                    return c
        return ""

    def _chat_fallback(self, output_dir: Path, messages: list | None) -> str | None:
        """Last-resort rescue: if the graded dir is COMPLETELY empty (the model saved
        no recoverable file anywhere) but its final assistant message holds the work,
        persist that text as the primary deliverable's markdown. Fires only when
        output/ has no file at all, so it is strictly additive (the run already
        scores 0). The judge's cross-extension matcher accepts .md for a declared
        .docx/.txt, so writing markdown under the declared stem is sufficient."""
        if not self._deliverables:
            return None
        if self._output_file_list(output_dir):
            return None  # any file present -> the file-gate's domain; hands off
        text = self._last_substantial_assistant_text(messages)
        if not text:
            return None
        target = output_dir / f"{Path(self._deliverables[0]).stem}.md"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError:
            return None
        return target.name

    # ── agent loop + delivery-assurance gate ────────────────────────────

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
        # Phase 1: the frontier solve (ACP playbook in the system prompt) -- byte
        # for byte the frontier behaviour, so any delta is the gate's. Wrapped so a
        # mid-run crash still lets the deterministic gate salvage the deliverable.
        result: dict
        try:
            result = super().run(
                adapter=adapter,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tool_executor=tool_executor,
                tools=tools,
                max_turns=max_turns,
                transcript_path=transcript_path,
            )
        except Exception as e:  # noqa: BLE001 -- a crashed solve is a scoreable (0) outcome
            result = {
                "messages": [],
                "turn_count": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "wall_clock_seconds": 0.0,
                "finished_cleanly": False,
                "context_overflow": False,
                "tool_metrics": tool_executor.get_metrics(),
                "agent_error": f"{type(e).__name__}: {e}",
            }

        # Deterministic delivery-assurance gate (no model calls -> ~zero tokens).
        try:
            output_dir = Path(tool_executor.output_dir)
            workspace_dir = Path(tool_executor.workspace_dir)
            self._complete_deliverables(output_dir, workspace_dir)
            self._chat_fallback(output_dir, result.get("messages"))
        except Exception:  # noqa: BLE001 -- a repair failure must never crash the run
            pass

        return result
