"""Frontier (``deliverable_landing_gate``) + a loop-level DELIVERY-COMPLETION
finish-hook.

This COPIES the frontier ``deliverable_landing_gate`` and stacks ONE new
mechanism on top: a finish-hook in the agent loop that refuses to let the run
END with an EMPTY graded ``output/`` dir. When the model produces a turn with NO
tool call (which ``run_loop`` treats as "done" and breaks on) but it has not yet
saved any deliverable, the hook injects one corrective user message telling the
model to stop narrating and emit the ``write`` tool call now, then CONTINUES the
loop (bounded by ``MAX_DELIVERY_NUDGES``). Everything the frontier did is
preserved and verified by source equality so any delta is attributable to this
hook alone:
  * the ACP analyze/review methodology (``METHODOLOGY``),
  * the ``draft`` playbook (``DRAFT_METHODOLOGY``),
  * the loop-level tool-call-argument JSON repair (``repair_tool_args``),
  * the deterministic top-level deliverable-LANDING gate (``_land_deliverables``,
    still run as a post-pass).

THE FAILURE MODE (located firsthand, results/dev/iter4-deliverable_landing_gate +
two fresh frontier-derived dev draws). A subset of runs FINISH with the graded
``output/`` completely empty and score ~0 — but NOT because the model failed the
work and NOT a misplaced/nested file the landing gate could hoist (there is
nothing on disk). The pattern is a PREMATURE FINISH: the model does the analysis,
then in what would be its final turn it narrates its findings / "thinks out loud"
(or announces "let me now build the analysis…"), HITS the per-message 16,384
output-token cap mid-generation, and the response is truncated BEFORE it emits the
``write`` tool call -> ``response.tool_calls`` is empty -> ``run_loop`` breaks on
the no-tool-call turn -> ``output/`` stays empty -> every criterion fails. Three
firsthand examples, each with the final turn at exactly ``output_tokens=16384``
and ``tool_calls=None``: banking-finance/identify-term-sheet-issues t0 (frontier
draw, 0/34: "…Let me identify the critical issues: FINDING #1 …" then cut off),
tax/analyze-section-382-analysis t0 (0/107: "…Let me build the comprehensive
analysis. I'll start with the workbook…"), structured-finance/compare-offering-
memorandum-against-indenture t0 (0/37: "…Let me now systematically catalog all
discrepancies: Issue 1 …"). These same premature-empty finishes are what dragged
several otherwise-strong fresh draws (tax t0 + structured-finance t0 were the two
crashes that sank the matter_fidelity_review draw to 76.7%). The model HAS done
the work; it simply never reached the tool call. No prompt nudge or post-pass file
gate touches this — the system prompt already says "never finish with your
analysis only in a chat message", and the run produces nothing on disk to salvage.

THE MECHANISM. Own the loop (a faithful copy of ``harness_loop.run_loop`` — same
overflow / transcript / ``finished_cleanly`` / metrics contract — plus the
inherited per-turn JSON repair), and on the no-tool-call (finish) branch call
``_on_finish_attempt``: if the graded ``output/`` holds NO healthy file at all
(the high-precision empty-output signal — literal emptiness perfectly separates
the zero-scoring crashes from healthy runs on dev: every healthy run has >=1
substantial output file), inject ONE corrective user message — "STOP, your output
dir is empty, emit the write tool call NOW under the exact filename, do not narrate
further" — and CONTINUE; the model then has its remaining turn budget to actually
write the file. Bounded by ``MAX_DELIVERY_NUDGES`` (then finish, frontier
behaviour). Owning the loop is REQUIRED because ``run_loop`` unconditionally breaks
on a no-tool-call turn, which is exactly the premature finish we must intercept.

WHY THIS IS A STRICT FREE-ROLL (cannot regress a healthy run). The hook fires ONLY
when ``output/`` has no substantial file — i.e. the run is already scoring ~0
(empty graded dir). On every run that wrote any real deliverable, the hook returns
False immediately -> the loop breaks exactly as the frontier would -> behaviour is
byte-for-byte the frontier (zero added tokens). The corrective references only the
task's OWN declared filenames, never task identity. The continued turns are honestly
counted but occur only on otherwise-0 runs, so amortised over dev the cost dock is
negligible. It is complementary to the inherited landing gate: the gate salvages a
deliverable that IS on disk but misplaced/nested/truncated; this hook handles the
case where the model has written NOTHING to disk yet because it never reached the
write call.

The frontier's INHERITED draft playbook, tool-call JSON-repair, and the
deterministic deliverable-landing gate are unchanged below.

Sources / techniques: long-horizon agent-loop robustness — a verbose
reasoning/narration turn that exhausts the per-message output budget before the
action is a known "stall before the tool call" failure, and the standard remedy
is a finish/stop guard that confirms the required artifact exists before allowing
termination and otherwise re-prompts the agent to act ("verify-the-deliverable-
before-finish" stop hooks; production agent-loop completion guards). Harvey
harness-engineering deliverable discipline (the artifact must exist in the graded
location before the run ends). Root cause located by transcript+metrics analysis
of the frontier/derived dev crash runs (final turn output_tokens=16384,
tool_calls=None, output/ empty).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path

from harness.agent_loop import _log_tool, _log_turn  # canonical transcript loggers
from harness_api import BaseHarness

#: A resolved deliverable that parses to >= this many characters is considered
#: complete and is never touched. Chosen from the dev distribution: crashed
#: deliverables parse to 0 or a ~419-char stub; the smallest healthy one is ~13k,
#: so any threshold in (500, 13000) is zero-false-positive. 1500 leaves margin.
MIN_OK_CHARS = 1500

#: For the differently-named RECONCILE (step 3), a replacement source must parse
#: to >= this AND clearly beat a stub before it is used (high-precision trigger).
_FULLER_FACTOR = 3

#: Extensions we can parse to gauge completeness. Binaries (.xlsx/.pptx/.pdf) we
#: cannot cheaply gauge -> a present one is treated as complete (never repaired);
#: but a same-NAME binary is still hoisted to the top level (step 2), which needs
#: no gauge since it is the declared file by exact name.
_TEXT_EXTS = {".md", ".markdown", ".txt"}

#: Dirs we never scan for sources (skill scaffolding / build cruft).
_SKIP_DIR_PARTS = {"skills", "__pycache__", ".git", ".venv", "node_modules"}

#: Repo-vendored docx generator (markdown -> .docx) for repairing a truncated .docx.
_DOCX_GEN = (
    Path(__file__).resolve().parent.parent
    / "vendor" / "harvey-labs" / "harness" / "skills" / "docx" / "scripts" / "generate_from_md.py"
)

#: Issue-spotting / analytical genres get the ACP analyze/review methodology;
#: draft genres get the new drafting playbook below; research/none keep the
#: byte-for-byte baseline prompt = clean control. The arg-repair, by contrast,
#: runs for ALL work types -- the provider crash hits every genre.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}
DRAFT_WORK_TYPES = {"draft"}

#: Delivery-completion finish-hook tunables. When the model tries to FINISH (a
#: no-tool-call turn) while the graded output/ dir holds no substantial file, the
#: hook injects a corrective and lets the model continue; bounded so a model that
#: keeps refusing to write never loops forever (then we finish = frontier).
MAX_DELIVERY_NUDGES = 3


def _delivery_nudge_text(names: list[str], forceful: bool) -> str:
    """One corrective user message instructing the model to SAVE the deliverable
    now. References only the task's own declared filenames (no task identity)."""
    named = ", ".join(names) if names else "the requested deliverable(s)"
    first = names[0] if names else "the-file"
    if forceful:
        return (
            f"Your graded output directory is STILL EMPTY. Do NOT reply with any "
            f"prose, summary, or further thinking. Your immediate next action MUST "
            f"be a `write` tool call whose `content` is the FULL text of {named}, "
            f"saved under its exact bare filename. Call the write tool now."
        )
    return (
        f"STOP — you are about to finish, but the graded output directory is still "
        f"EMPTY: you have not saved your deliverable(s): {named}. Your work is graded "
        f"ONLY as a saved file in the output directory — text in this chat is NOT "
        f"graded and scores zero.\n\n"
        f"Do this now, before anything else: emit the `write` tool call(s) that save "
        f"each deliverable under its EXACT requested filename, using just the bare "
        f"filename (e.g. write to \"{first}\" with no directory prefix — a relative "
        f"path is routed to the graded output dir automatically; do NOT prefix "
        f"\"$OUTPUT_DIR\"). Put the COMPLETE content in the file. Do NOT narrate, "
        f"summarize, or think further before calling the tool — write the file first. "
        f"If a deliverable must be .docx/.xlsx/.pptx, first write its full content as "
        f"markdown with the `write` tool (the grader accepts markdown for a requested "
        f"binary), then convert it to \"$OUTPUT_DIR/<filename>\" with the skill script."
    )

#: Matches a single leaked XML-ish tag at the very END of a string, e.g.
#: ``</parameter>``, ``<parameter>``, a truncated ``</parameter`` (no closing
#: ``>``), or ``</tool▁call>`` (DeepSeek's SentencePiece ``▁``). Used only on
#: arguments that already failed to parse, and only to trim trailing junk.
_TRAILING_TAG = re.compile(r"</?[A-Za-z▁_][\w▁.\-]*\s*>?$")


def _strip_trailing_tag_junk(s: str) -> str:
    """Remove trailing leaked XML tags (possibly several / truncated) + spaces."""
    prev = None
    while prev != s:
        prev = s
        s = _TRAILING_TAG.sub("", s.rstrip())
    return s.rstrip()


def _complete_truncated_json(s: str) -> str:
    """Close a JSON object/array truncated mid-value.

    Scans the prefix tracking string state and the ``{``/``[`` nesting stack,
    then appends the minimal closer: a ``"`` if a string is still open, then the
    matching ``}``/``]`` for every unclosed container. A dangling escape (the
    string was cut right after a backslash) is dropped so it can't swallow the
    closing quote.
    """
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in s:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if in_str:
            if ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in "}]":
            if stack:
                stack.pop()
    if esc:
        s = s[:-1]
    return s + ('"' if in_str else "") + "".join(reversed(stack))


def repair_tool_args(args: str) -> str:
    """Best-effort repair of a tool call's ``arguments`` JSON string.

    Returns ``args`` UNCHANGED when it is already valid JSON (the common case ->
    provably no behaviour change) or when no repair parses (no worse than the
    status quo). Otherwise returns a minimally-repaired string that ``json.loads``
    accepts, recovering the model's intended ``command`` / ``content`` / etc.
    """
    if not isinstance(args, str) or not args:
        return args
    try:
        json.loads(args)
        return args  # already valid -> untouched (zero regression)
    except (json.JSONDecodeError, ValueError):
        pass
    stripped = _strip_trailing_tag_junk(args)
    for candidate in (stripped, _complete_truncated_json(stripped), _complete_truncated_json(args)):
        if candidate == args:
            continue
        try:
            json.loads(candidate)
            return candidate
        except (json.JSONDecodeError, ValueError):
            continue
    return args  # give up -> unchanged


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

#: Appended to the END of the system prompt for ``draft`` tasks (best recency,
#: resent every turn). Lean — scope/matter grounding + coverage with record
#: fidelity + a conditional issue lens + correct multi-file delivery, WITHOUT any
#: exhaustive-read mandate (that tripled token cost in the heavy issue-spotting
#: version and is what this benchmark's adjusted score punishes).
DRAFT_METHODOLOGY = """\
## How to do this drafting work well

You are producing one or more legal instruments. You are graded on whether you
draft the RIGHT matter, COVER every section and provision the instrument and the
assignment require, GROUND each in the specific facts of the record, and DELIVER
every file requested. Work deliberately rather than diving straight into prose:

1. FIX THE MATTER BEFORE YOU DRAFT — AND DO NOT BE FOOLED BY DISTRACTORS. First,
   from the assignment instructions alone, write down WHAT to produce and for
   WHOM: the instrument(s); the cause of action, claim type, or transaction the
   assignment names; the operative parties and the side you represent; the
   governing law / jurisdiction; and, for litigation, the court, case number, and
   full caption. THEN map that to the record. Document sets frequently bundle in
   material from a DIFFERENT matter — different parties, a different dispute, prior
   or unrelated transactions, or pure background — and the distractor is often the
   most prominent, complete-looking file (for instance, the most obvious pleading
   in the folder may belong to another lawsuit, with different parties and a
   different cause of action, than the one you were asked to draft). Before you
   rely on a document, verify its PARTIES and its CLAIMS / SUBJECT actually match
   the matter the assignment described. If they do not match, that document is a
   distractor: set it aside and build instead from the documents that DO match —
   even when the operative matter has no single tidy pleading and must be
   reconstructed from several files (contracts, proposals, memos, expert reports,
   correspondence). Do not draft a different dispute, party, or instrument just
   because some documents loomed larger or read more vividly. Before writing the
   body, re-read the assignment and confirm your caption / parties / claims match
   it. (Keep this scoping note in $WORKSPACE_DIR, never the output directory.)

2. COVER AND GROUND. Include every section, provision, recital, and defined term
   standard for this instrument and called for by the assignment — do not stop at
   a skeleton or leave headings empty. Populate them with the SPECIFIC particulars
   from the operative record (correct parties and defined terms, dates, dollar
   amounts, percentages, section / clause references, governing law) — quote the
   figures and cite the source rather than using generic placeholders or
   boilerplate. Where the assignment also asks you to protect a party, flag
   issues, resolve gaps, or address deficiencies, apply an issue lens — missing or
   inadequate protections, internal inconsistencies, deviations from the template
   or market standard, broken cross-references, and open points — and handle each
   (resolve it in the draft and/or note it in the accompanying memo) with its
   precise reference. Never invent parties, facts, figures, or terms the record
   does not support.

3. DELIVER EVERY REQUESTED FILE so it counts. Produce EACH deliverable the
   assignment names, under its EXACT filename (matching stem) — drafting
   assignments usually require more than one (e.g. the instrument PLUS a memo);
   producing only one forfeits the other's entire rubric. Land the COMPLETE
   content in the graded OUTPUT directory as your FIRST delivery move, never as a
   final afterthought you might not reach:
   - ALWAYS start by writing each deliverable's FULL text with the `write` tool
     using just the bare filename and a markdown stem (e.g. "agreement.md",
     "drafting-memo.md") — a relative write path is
     routed to the graded output directory automatically, and the grader accepts
     markdown delivered for a requested binary file. Do NOT prefix it with
     "$OUTPUT_DIR" or any directory (the write tool does not expand variables, so
     that would create a stray folder instead of your file). Write the WHOLE
     document; if it is long, keep appending with follow-up `write`/`edit` calls
     until the entire text is saved — do not stop partway or only sketch it.
   - THEN, if the assignment requires a binary format (.docx/.xlsx/.pptx),
     UPGRADE by converting the markdown you just saved into the ABSOLUTE path
     "$OUTPUT_DIR/<filename>" with the matching skill script (the docx skill's
     generate_from_md.py / pandoc for .docx; the xlsx / pptx skills otherwise).
     Do NOT hand-build it by pasting the whole document into an inline
     python-docx / openpyxl command — a large inline command exceeds the
     per-message output limit, truncates, and sends you into a costly retry loop
     that can wreck the run. Re-open the generated file to confirm the COMPLETE
     content is there (not just a header/stub), and regenerate if not.
   Because your complete markdown is ALREADY in the graded output directory from
   the first step, your work is scored even if the binary conversion stalls or
   runs out of turns — but never leave the only complete copy of a deliverable in
   $WORKSPACE_DIR or in a chat message. Put scratch notes and generator scripts in
   $WORKSPACE_DIR; keep the requested deliverables in the output directory.
"""


def _stem_words(name: str) -> set[str]:
    return set(Path(name).stem.lower().replace("-", " ").replace("_", " ").split())


def _overlap(a: str, b: str) -> int:
    return len(_stem_words(a) & _stem_words(b))


class Harness(BaseHarness):
    """Frontier (ACP analyze/review playbook + draft playbook + tool-call JSON
    repair) + a deterministic top-level deliverable-landing gate."""

    def __init__(self) -> None:
        # Captured in system_prompt() (which gets the task dict) for the gate,
        # since run() receives no task dict.
        self._deliverables: list[str] = []
        # Delivery-completion finish-hook state (reset per run in _run_solve).
        self._delivery_nudges: int = 0

    # Frontier system prompt + the new draft block: append the analyze/review
    # methodology for those work types, the drafting playbook for draft tasks;
    # research/none keep the bare baseline prompt (identical to the frontier).
    # ALSO capture the task's DECLARED deliverable filenames for the gate.
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        self._deliverables = self._declared_deliverables(task)
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        elif work_type in DRAFT_WORK_TYPES:
            prompt = f"{prompt}\n\n{DRAFT_METHODOLOGY}"
        return prompt

    @staticmethod
    def _declared_deliverables(task: dict) -> list[str]:
        """Union of the task's top-level ``deliverables`` and per-criterion
        ``deliverables`` (filenames only). Keys the gate; never task identity."""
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

    def _repair_message_history(self, messages: list, adapter) -> list:
        """prepare_messages hook: repair provider-corrupted tool-call arguments
        in place before the turn is sent. Never raises (a repair failure must not
        crash the loop); leaves valid arguments untouched."""
        try:
            for m in messages:
                if not (isinstance(m, dict) and m.get("role") == "assistant"):
                    continue
                for tc in (m.get("tool_calls") or []):
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if not isinstance(fn, dict):
                        continue
                    args = fn.get("arguments")
                    if isinstance(args, str):
                        fixed = repair_tool_args(args)
                        if fixed != args:
                            fn["arguments"] = fixed
                            # Rare event (intermittent provider corruption);
                            # logging it gives the meta-loop observability into
                            # how often the crash-prevention actually fires.
                            print(
                                f"  [toolcall_json_repair] repaired malformed "
                                f"{fn.get('name', '?')} args "
                                f"({len(args)}->{len(fixed)} chars); crash averted"
                            )
        except Exception:  # noqa: BLE001 -- repair must never crash the run
            pass
        return messages

    # ── delivery-completion finish-hook (the new mechanism) ──────────────

    def _output_has_healthy(self, output_dir: Path) -> bool:
        """True iff the graded output/ dir holds at least one substantial
        top-level file (a binary we can't gauge -> present=complete, or a text
        file parsing >= MIN_OK_CHARS). This MIRRORS the landing gate's
        ``top_has_healthy`` check. Literal emptiness perfectly separates the
        zero-scoring empty-output crashes from healthy runs on dev, so gating the
        finish nudge on ``not _output_has_healthy`` is a zero-false-positive
        trigger -> the hook never fires on a run that produced a real deliverable."""
        try:
            if not output_dir.exists():
                return False
            for f in output_dir.iterdir():
                if f.is_file():
                    n = self._parse_len(f)
                    if n is None or (n or 0) >= MIN_OK_CHARS:
                        return True
        except OSError:
            return False
        return False

    def _on_finish_attempt(self, messages: list, adapter, output_dir: Path) -> bool:
        """Finish-hook: called when the model produces NO tool calls (it wants to
        stop). Returns True to CONTINUE the loop (we injected a delivery nudge),
        False to let the run FINISH (byte-for-byte the frontier: break on no tool
        calls).

        Fires ONLY when the graded output/ holds no substantial file — the
        premature-empty-finish crash, where the model narrated/ran out of output
        budget before reaching the write call. On any run that wrote a real
        deliverable, ``_output_has_healthy`` is True -> return False immediately ->
        identical to the frontier. Bounded by ``MAX_DELIVERY_NUDGES``."""
        if self._output_has_healthy(output_dir):
            return False  # a real deliverable exists -> finish (frontier behaviour)
        if self._delivery_nudges >= MAX_DELIVERY_NUDGES:
            return False  # gave it its chances -> finish (landing gate may salvage)
        self._delivery_nudges += 1
        messages.append(adapter.make_user_message(
            _delivery_nudge_text(self._deliverables, forceful=self._delivery_nudges > 1)
        ))
        print(
            f"  [deliverable_finish_guard] empty graded output/ at finish -> delivery "
            f"nudge {self._delivery_nudges}/{MAX_DELIVERY_NUDGES} "
            f"(deliverables={self._deliverables})"
        )
        return True

    # ── deliverable-landing gate (deterministic, no model calls) ─────────

    @staticmethod
    def _parse_len(p: Path) -> int | None:
        """Parsed character length of a file, or None if we can't/shouldn't gauge it
        (binaries other than .docx are treated as 'present = complete')."""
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
        return None  # .xlsx/.pptx/.pdf etc.: cannot cheaply gauge -> assume complete

    @staticmethod
    def _under_skip_dir(root: Path, f: Path) -> bool:
        try:
            return any(part in _SKIP_DIR_PARTS for part in f.relative_to(root).parts)
        except ValueError:
            return False

    def _all_sources(self, roots: list[Path]) -> list[Path]:
        """Every candidate source file across roots (NESTED included), minus skip dirs."""
        out: list[Path] = []
        seen: set[Path] = set()
        for root in roots:
            if not root.exists():
                continue
            for f in root.rglob("*"):
                if not f.is_file() or f in seen or self._under_skip_dir(root, f):
                    continue
                seen.add(f)
                out.append(f)
        return out

    def _weight(self, f: Path, cache: dict[Path, int | None]) -> int:
        """Rank key for 'fullest copy': parsed char length if known, else byte size."""
        if f not in cache:
            cache[f] = self._parse_len(f)
        n = cache[f]
        try:
            return n if n is not None else f.stat().st_size
        except OSError:
            return 0

    def _source_qualifies(self, deliverable: str, src: Path) -> bool:
        """A RECONCILE candidate (step 3) must clearly be a version of ``deliverable``
        -- its exact stem, or >=2 (or all, for short names) stem words shared -- so we
        never deliver an unrelated source document that merely shares one common word."""
        if _stem_words(src.name) == _stem_words(deliverable):
            return True
        return _overlap(deliverable, src.name) >= min(2, len(_stem_words(deliverable)))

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

    def _land_deliverables(self, output_dir: Path, workspace_dir: Path) -> list[str]:
        """Ensure each declared deliverable is loadable at the TOP LEVEL of output/
        (the exact path the judge reads). Strictly additive.

        For each declared D the judge resolves a basename and loads
        ``output_dir / <basename>`` TOP LEVEL. We act on D only when doing so cannot
        displace a deliverable the judge already loads:

          * ``d_basename_under_output`` -- D's exact basename appears ANYWHERE under
            output/ (rglob). Then the judge resolves D -> its EXACT name and loads
            top-level ``output/D``; if that is missing (the file is nested) or a
            sub-MIN_OK stub, D already scores ~0, so placing the complete file at
            ``output/D`` strictly helps (and cannot affect any other deliverable).
            This is the verified $WORKSPACE_DIR-nested and truncated-stub fix.
          * else only when ``not top_has_healthy`` -- the top level holds NO healthy
            file at all (the genuine empty / misplaced-to-workspace crash), so a
            reconcile cannot displace a working differently-named match.

        A complete top-level deliverable is never touched. No model calls."""
        if not self._deliverables:
            return []
        output_dir.mkdir(parents=True, exist_ok=True)
        out_sources = self._all_sources([output_dir])      # under output/ (incl. nested)
        ws_sources = self._all_sources([workspace_dir])     # under workspace/
        sources = out_sources + ws_sources
        cache: dict[Path, int | None] = {}
        top_level = [f for f in output_dir.iterdir() if f.is_file()]
        top_has_healthy = any(
            (self._parse_len(f) is None or (self._parse_len(f) or 0) >= MIN_OK_CHARS)
            for f in top_level
        )
        repaired: list[str] = []

        for D in self._deliverables:
            target = output_dir / D
            # (1) complete at TOP LEVEL already? -> leave it alone.
            if target.is_file():
                n = self._parse_len(target)
                if n is None or n >= MIN_OK_CHARS:
                    continue
                cur_len = n  # truncated top-level stub
            else:
                cur_len = 0  # missing at top level (may be nested / in workspace / absent)

            # The judge resolves D -> its EXACT name iff D's basename is under output/
            # (its rglob basename collection). When true, it is loading top-level
            # output/D (missing or a stub) -> placing the complete file there is
            # strictly additive. Otherwise act only on a fully-empty top level.
            d_basename_under_output = any(f.name == D for f in out_sources)
            if not (d_basename_under_output or not top_has_healthy):
                continue

            d_ext = Path(D).suffix.lower()
            # Prefer an EXACT-NAME source (nested under output/ first, then workspace),
            # then the fullest same-stem reconcile candidate.
            exact = [f for f in sources if f.name == D and f != target]
            if exact:
                src = max(exact, key=lambda f: (f in out_sources, self._weight(f, cache)))
            else:
                cands = [f for f in sources if f != target and self._source_qualifies(D, f)
                         and (self._parse_len(f) or 0) >= MIN_OK_CHARS]
                if not cands:
                    continue
                src = max(cands, key=lambda f: (f.suffix.lower() == d_ext, self._weight(f, cache)))

            src_len = self._weight(src, cache)
            # Must be non-trivial, and clearly beat a stub if we are replacing one.
            need = max(MIN_OK_CHARS, cur_len * _FULLER_FACTOR) if cur_len else 1
            if src_len < need:
                continue

            src_ext = src.suffix.lower()
            try:
                if src_ext == d_ext:
                    shutil.copy2(src, target)
                    repaired.append(D)
                elif d_ext == ".docx" and src_ext in _TEXT_EXTS:
                    if self._regen_docx(src, target):
                        repaired.append(D)
                    else:
                        # Fallback: deliver the markdown under D's stem and drop a
                        # stub so the judge's cross-extension matcher resolves the
                        # full text.
                        shutil.copy2(src, output_dir / (Path(D).stem + src_ext))
                        if target.is_file() and (self._parse_len(target) or 0) < MIN_OK_CHARS:
                            target.unlink(missing_ok=True)
                        repaired.append(D)
                else:
                    shutil.copy2(src, output_dir / (Path(D).stem + src_ext))
                    repaired.append(D)
                print(f"  [deliverable_landing_gate] landed '{D}' at top-level output/ "
                      f"from {src} (weight={src_len})")
            except OSError:
                continue
        return repaired

    # ── agent loop (frontier semantics + delivery finish-hook) ───────────

    def _run_solve(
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
        """A faithful copy of harness_loop.run_loop (same overflow / transcript /
        finished_cleanly / metrics contract), with (a) the frontier's per-turn
        tool-call JSON repair applied before each model turn, and (b) the
        delivery-completion finish-hook on the no-tool-call branch. When the
        finish-hook does not fire (the run produced a real deliverable, or the
        nudge budget is exhausted) this is behaviourally identical to the
        frontier."""
        output_dir = Path(tool_executor.output_dir)
        self._delivery_nudges = 0

        messages = [
            adapter.make_system_message(system_prompt),
            adapter.make_user_message(user_prompt),
        ]
        total_input_tokens = total_output_tokens = turn_count = 0
        start_time = time.time()
        context_overflow = False
        response = None

        transcript_file = None
        if transcript_path:
            Path(transcript_path).parent.mkdir(parents=True, exist_ok=True)
            transcript_file = open(transcript_path, "w")
        try:
            for turn in range(max_turns):
                turn_count = turn + 1

                # Frontier mechanism: repair provider-corrupted tool-call arg JSON
                # before re-sending history (in place; valid args untouched).
                self._repair_message_history(messages, adapter)
                try:
                    response = adapter.chat(messages, tools)
                except Exception as e:  # noqa: BLE001 -- overflow is a normal terminal state
                    err_msg = str(e)
                    if "prompt is too long" in err_msg or "context_length_exceeded" in err_msg:
                        context_overflow = True
                        print(f"Context window exceeded on turn {turn_count}: {err_msg}")
                        break
                    raise

                messages.append(response.message)
                total_input_tokens += response.input_tokens
                total_output_tokens += response.output_tokens
                if transcript_file:
                    _log_turn(transcript_file, turn_count, "assistant", response)

                if not response.tool_calls:
                    # New behaviour: on a finish attempt with an EMPTY graded
                    # output dir, inject a delivery nudge and continue; else finish
                    # exactly as the frontier does (break on no tool calls).
                    if self._on_finish_attempt(messages, adapter, output_dir):
                        continue
                    break

                tool_results = []
                for tc in response.tool_calls:
                    result = tool_executor.execute(tc.name, tc.arguments)
                    if transcript_file:
                        _log_tool(transcript_file, turn_count, tc.name, tc.arguments, result)
                    tool_results.append((tc, result))

                messages.extend(
                    adapter.make_tool_result_messages([(tc.id, result) for tc, result in tool_results])
                )
        finally:
            if transcript_file:
                transcript_file.close()

        return {
            "messages": messages,
            "turn_count": turn_count,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "wall_clock_seconds": round(time.time() - start_time, 2),
            "finished_cleanly": (
                not context_overflow and (not response.tool_calls if turn_count > 0 else False)
            ),
            "context_overflow": context_overflow,
            "tool_metrics": tool_executor.get_metrics(),
            "finish_summary": None,
        }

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
        # Phase 1: the solve. Mirrors harness_loop.run_loop EXACTLY (overflow,
        # transcript, finished_cleanly, token/tool metrics) with the frontier's
        # per-turn tool-call JSON repair, and adds ONE behaviour: the
        # delivery-completion finish-hook. Owning the loop is the only reason --
        # run_loop unconditionally breaks on a no-tool-call turn, which is exactly
        # the premature-empty finish we must intercept. Wrapped so a mid-run crash
        # still lets the landing gate salvage a deliverable from disk.
        try:
            result = self._run_solve(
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

        # Phase 2: deterministic deliverable-landing gate (no model calls -> ~zero
        # tokens). Never allowed to crash the run.
        try:
            self._land_deliverables(
                Path(tool_executor.output_dir), Path(tool_executor.workspace_dir)
            )
        except Exception:  # noqa: BLE001 -- a gate failure must never sink the run
            pass

        return result
