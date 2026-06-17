"""Frontier (``deliverable_landing_gate``) + a loop-level REPETITION
CIRCUIT-BREAKER.

This COPIES the current frontier ``deliverable_landing_gate`` and stacks ONE new
mechanism on top: a circuit-breaker that detects when the model is stuck repeating
the SAME tool call and injects a single corrective message to break the loop and
steer toward delivering. Everything the frontier already did is preserved
byte-for-byte — the ACP analyze/review methodology (``METHODOLOGY``), the ``draft``
playbook (``DRAFT_METHODOLOGY``), the loop-level tool-call-argument JSON repair
(``repair_tool_args``), and the deterministic top-level deliverable-landing gate
(``_land_deliverables``, run as a post-pass). The ONLY behavioural change is that,
before a turn, the ``prepare_messages`` hook appends a breaker message when (and
only when) the model has issued the identical tool call too many times in a row.
On every run that does not loop, the message history is byte-identical to the
frontier's, so any delta is attributable to the breaker alone.

WHY THIS COMPOUNDS A VALIDATED-BUT-ORPHANED WIN. The breaker mechanism was built
and validated as ``loop_circuit_breaker`` against the ``drafting_matter_repair``
frontier, but the eventual frontier (``deliverable_landing_gate``) was branched
off ``drafting_matter_repair`` directly — so the breaker was never stacked onto
the frontier and the doom-loop failure mode is still wholly unhandled there. This
candidate finally compounds it: the landing gate runs as a post-pass over files on
disk, but a doom-loop produces NOTHING on disk and ends not-cleanly, so the gate
cannot touch it — only an in-loop interrupt can.

THE FAILURE MODE (located by transcript+metrics analysis of the frontier's own dev
runs, results/dev/iter4-deliverable_landing_gate, 72 runs). Doom-loops persist at
this frontier: data-privacy-cybersecurity/identify-issues-in-transfer-impact-
assessment t1 hit the 200-turn cap with ``finished_cleanly=False``, **11.0M tokens
burned**, and scored 1/33 (0.030) — the single highest-cost, lowest-score run in
the whole eval. The pathology is the classic long-horizon agent doom-loop: the
model issues one tool call, it fails or makes no progress, and the model re-issues
the *byte-identical* call over and over (here 156 in a row — a ``python3``
``os.path.exists`` check on a leaked ABSOLUTE host path ``/Users/.../`` that the
tool boundary blocks) until it exhausts all 200 turns and never writes a
deliverable. Prior draws looped on other tasks/triggers (an .xlsx the parser
cannot open, retried ~196x; a leaked absolute path, retried ~144-174x): the loop
is intermittent (~1-4% of runs) and draw-dependent, but recurs across draws and
work types, and EACH is a total loss of ~30-100 criteria plus a multi-million-token
cost blowup. No prompt or post-pass file gate can touch it because the run produces
NOTHING on disk and ends not-cleanly with no recoverable artifact — only an
in-loop interrupt helps.

THE SIGNAL IS CLEANLY SEPARABLE (verified at THIS frontier). Replaying the shipped
detector over all 72 frontier dev transcripts: the longest run of near-identical
consecutive tool calls (same name + first ``_MATCH_PREFIX`` chars) is at most **8**
on every healthy run, versus **156** on the loop crash — a wide, unambiguous gap.
A threshold of ``REPEAT_THRESHOLD`` = 16 (well above the healthy max of 8) is
therefore FALSE-POSITIVE-PROOF: it never fires on a healthy run, and it fires by
~the 16th call on a loop (here at call #70 of 210) — leaving the bulk of the budget
to recover and deliver, and crucially ENDING the multi-million-token burn early so
mean tokens DROP (the loop run burned 11.0M tokens; the dev mean is 1.88M).

THE MECHANISM. The ``prepare_messages`` hook (which already repairs corrupted
tool-call JSON) additionally counts the trailing run of near-identical tool calls
in the history. When that run reaches ``REPEAT_THRESHOLD`` it appends ONE
corrective user message (``BREAKER_TEXT``) for the upcoming turn only — telling the
model to stop repeating the failing command, change strategy (don't retry verbatim;
read inputs via the ``read`` tool / workspace-relative paths, not absolute host
paths; skip a single file that won't parse and proceed), and, if it already has
enough, to WRITE the deliverable now under its exact filename and finish. The
breaker is appended to a COPY of the message list for that turn (``messages +
[breaker]``) and is NOT persisted, so if the model keeps looping it is re-injected,
and the moment the model breaks out the nudge disappears. No new model calls of our
own; on healthy runs zero added tokens, and on a loop run it ENDS a 200-turn burn
early, so mean tokens are neutral-to-lower.

WHY THIS IS (essentially) STRICTLY ADDITIVE. The breaker fires only when the
trailing identical-tool-call count >= REPEAT_THRESHOLD, a condition no healthy dev
run reaches (max 8); such a run is already heading for a 200-turn, zero-deliverable
crash, so converting it to a delivered (even partial) result can only raise its
score. It does not force termination or alter a productive trajectory — it just
interrupts a provably-stuck one. The breaker text is fully task-neutral (keys only
on tool-call repetition, never task identity).

Sources / techniques: long-horizon agent-loop robustness — repetition / "doom
loops" are a leading cause of agent flakiness, and the standard remedy is to detect
the repeated action and interrupt with a corrective instruction rather than let the
loop run to budget exhaustion (cf. ReAct/Reflexion-style self-correction and
production agent-loop guards). Root cause located by transcript+metrics analysis of
the frontier dev crash run (the 200-turn identical-command loop above).

====================================================================
INHERITED FROM THE FRONTIER (``deliverable_landing_gate``) — unchanged below.
====================================================================

THE LANDING-GATE FAILURE MODE (located + PROVEN in the frontier's own dev runs,
results/dev/iter1-drafting_matter_repair, 72 runs). The LAB judge
(evaluation/scoring.py) collects candidate output files by
``output_dir.rglob("*")`` BASENAME (so it *sees* a nested file), resolves each
declared deliverable to a basename, then loads it from ``output_dir / <basename>``
— i.e. **TOP LEVEL ONLY** (``_score_one``). So a deliverable the model wrote
*under* ``output/`` but not at the top level is matched-but-not-loadable -> every
criterion that needs it fails. The dominant on-disk-recoverable crash at this
frontier is exactly this: when the model passes an UNEXPANDED ``$WORKSPACE_DIR/x``
or ``$OUTPUT_DIR/x`` to the ``write`` tool (which does not shell-expand), the
write lands in a literal ``output/$WORKSPACE_DIR/`` (or ``output/$OUTPUT_DIR/``)
sub-folder. Verified firsthand on antitrust-competition/draft-pre-notification-
briefing-paper t0: the COMPLETE ``pre-notification-briefing-paper.docx`` (26.9 kB)
and ``risk-assessment-matrix.xlsx`` (14.6 kB) sit in ``output/$WORKSPACE_DIR/``,
the graded top level is empty -> 4/60 = 6.7% (its sibling trials score ~90%).
Hoisting those two files to the top level and re-scoring with the REAL judge
(no DeepSeek rollout) recovers it to 54/60 = 90.0% (+50 criteria), deterministic.
The same top-level-load gap also covers the classic MISPLACED (a skill script's
relative ``output/...`` lands in the ungraded sibling ``workspace/output/``) and
TRUNCATED-binary (top-level ``.docx`` is a header stub while the full text sits
in a sibling markdown) crashes, each ~30-90 criteria.

WHY THE PRIOR ``delivery_assurance_gate`` MISSED THIS. That gate's trigger walked
``output_dir.rglob("*")`` and treated a deliverable as healthy if ANY file with
its name existed anywhere under output/ — so it matched the *nested* copy, judged
the run healthy, and did nothing. This gate's trigger MIRRORS THE JUDGE: a
deliverable is healthy only if a complete file sits at ``output_dir / <name>``
TOP LEVEL. That one change closes the rglob blind spot.

THE MECHANISM. After the frontier solve, for each DECLARED deliverable D (the
union of the task's top-level ``deliverables`` and per-criterion ``deliverables``,
captured in ``system_prompt`` since ``run()`` gets no task dict):
  1. If a TOP-LEVEL ``output/D`` exists and parses to >= MIN_OK_CHARS (or is a
     binary we can't gauge -> assume complete), leave it ALONE.
  2. Else HOIST an EXACT-NAME copy of D found nested under ``output/`` or anywhere
     under ``workspace/`` to the top-level ``output/D`` (the verified fix; works
     for .docx/.xlsx/.pptx alike since it is a same-name file copy).
  3. Else, only when the top level has NO healthy file at all, RECONCILE the
     fullest same-stem source the run produced (across output/ + workspace/, must
     parse >= MIN_OK and clearly beat any stub) into ``output/D`` — same-ext copy,
     or markdown regenerated to .docx via the docx skill, or (fallback) the
     markdown delivered under D's stem so the judge's cross-extension matcher
     resolves the full text.

WHY THIS IS STRICTLY ADDITIVE (cannot regress a healthy run). Every action either
ADDS a top-level file where the judge currently loads nothing for D, or replaces
a sub-MIN_OK stub the judge already scores ~0; a complete top-level deliverable is
never touched, and the differently-named reconcile (step 3) fires only when the
top level holds NO healthy file at all (the run already scores ~0). It keys only
on the task's own DECLARED filenames + parsed completeness, never on task
identity. No model calls -> ~zero added tokens, so the cost-adjusted score is not
docked.

The frontier's INHERITED draft playbook and tool-call JSON-repair mechanism are
unchanged below.

Sources / techniques: Harvey harness-engineering "verify the deliverable before
the run ends" (stop/finish hooks that confirm the artifact is present and
complete in the graded location); the LAB judge's own deliverable-resolution
logic (exact -> fuzzy-same-extension), mirrored — including its top-level-only
LOAD path — so the gate places a genuine same-named deliverable exactly where the
judge reads it. Root cause + recovery proven by transcript/output analysis and a
deterministic judge re-score of the frontier dev crash run.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path

from harness_api import BaseHarness
from harness_loop import run_loop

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

#: Tool calls are compared for "sameness" on the first ``_MATCH_PREFIX`` chars of
#: their arguments (plus the tool name). A pure full-string match misses a real
#: doom-loop that drifts a trailing parameter every iteration (observed: the funds
#: crash re-ran the identical 360-char unzip script with only a window offset
#: ``24038 - 338`` -> ``- 340`` -> ``- 342`` changing at the very end). A 200-char
#: prefix collapses that drift while staying discriminating: across the 72 frontier
#: dev runs the healthy maximum at this prefix is only 8, versus 144-197 on a loop.
_MATCH_PREFIX = 200

#: Trailing run of near-identical consecutive tool calls (same name + same
#: ``_MATCH_PREFIX``-char argument prefix) that triggers the circuit-breaker. Set
#: well above the healthy-run maximum observed across the 72 frontier dev runs (8
#: at this prefix; verified at THIS frontier, results/dev/iter4-deliverable_landing_gate)
#: so it is false-positive-proof with a ~2x margin, while still firing by ~the 16th
#: call on a doom-loop (which repeats 144-197x), leaving the bulk of the 200-turn
#: budget to recover and deliver.
REPEAT_THRESHOLD = 16

#: Injected (once per stuck turn, not persisted) when the breaker fires. Fully
#: task-neutral; addresses the observed loop triggers generically (a file that
#: will not parse; absolute host paths the tool boundary blocks) and pushes the
#: model to deliver if it already has enough.
BREAKER_TEXT = """\
SYSTEM INTERVENTION — you appear to be STUCK IN A LOOP. You have just issued the
same tool call many times in a row, with the same result. Repeating an identical
command will not change its outcome and is wasting your turn budget. STOP and
change strategy now:

- Do NOT issue that same command again. If a command keeps failing, diagnose
  differently or use a different method entirely.
- Reference input documents by their workspace-relative location (use the `read`
  tool, or paths under $DOCUMENTS_DIR / $WORKSPACE_DIR). Do NOT use absolute
  machine paths like /Users/... — those are outside the sandbox and will keep
  failing.
- If one file will not open or parse, note that briefly and PROCEED WITHOUT it
  using the information you already have. Do not let a single file block the
  whole task.
- If you already have enough to produce the required deliverable(s), STOP
  investigating and WRITE them now — each under its EXACT requested filename in
  the output directory (markdown via the `write` tool with a bare filename;
  .docx/.xlsx/.pptx via the skill scripts to $OUTPUT_DIR) — then finish.
"""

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
    repair + deterministic top-level deliverable-landing gate) + a loop-level
    repetition circuit-breaker that interrupts a stuck model before it burns the
    turn budget without delivering. System prompt is identical to the frontier for
    every work type; the only behavioural change is interrupting a provably-stuck
    run."""

    def __init__(self) -> None:
        # Captured in system_prompt() (which gets the task dict) for the gate,
        # since run() receives no task dict.
        self._deliverables: list[str] = []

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

    # ── repetition circuit-breaker (loop-level, no model calls of our own) ──

    @staticmethod
    def _trailing_identical_toolcalls(messages: list) -> int:
        """How many of the most-recent consecutive tool calls are near-identical
        (same name + same first ``_MATCH_PREFIX`` chars of arguments). The doom-loop
        signal: a productive run never repeats the same call more than ~8x at this
        prefix; a stuck one repeats 144-197x."""
        calls: list[tuple] = []
        for m in messages:
            if isinstance(m, dict) and m.get("role") == "assistant":
                for tc in (m.get("tool_calls") or []):
                    fn = tc.get("function") if isinstance(tc, dict) else None
                    if isinstance(fn, dict):
                        args = fn.get("arguments")
                        prefix = args[:_MATCH_PREFIX] if isinstance(args, str) else args
                        calls.append((fn.get("name"), prefix))
        if not calls:
            return 0
        last = calls[-1]
        n = 0
        for c in reversed(calls):
            if c == last:
                n += 1
            else:
                break
        return n

    def _prepare_messages(self, messages: list, adapter) -> list:
        """prepare_messages hook: (1) repair provider-corrupted tool-call JSON in
        place (inherited from the frontier, byte-identical on valid args), then
        (2) if the model is stuck repeating the identical call, append ONE breaker
        message for THIS turn only (a fresh copy; not persisted), so a stuck run is
        interrupted while a healthy run's history is byte-for-byte the frontier's."""
        messages = self._repair_message_history(messages, adapter)
        try:
            n = self._trailing_identical_toolcalls(messages)
            if n >= REPEAT_THRESHOLD:
                print(
                    f"  [landing_gate_loop_breaker] {n} identical consecutive tool "
                    f"calls detected; injecting breaker to interrupt the loop"
                )
                return messages + [adapter.make_user_message(BREAKER_TEXT)]
        except Exception:  # noqa: BLE001 -- the breaker must never crash the run
            pass
        return messages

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

    # ── agent loop (frontier) + deliverable-landing gate ─────────────────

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
        # Phase 1: the frontier solve. The prepare_messages hook (a) repairs
        # provider-corrupted tool-call JSON (inherited, byte-identical on valid
        # args) and (b) NEW: injects a one-shot breaker when the model is stuck
        # repeating the identical call. On any run that neither corrupts a tool call
        # nor loops, the history is byte-for-byte the frontier's, so the system
        # prompt + playbooks + landing gate are unchanged and any delta is the
        # breaker's. Wrapped so a mid-run crash still lets the gate salvage a
        # completed-but-misplaced deliverable from disk.
        try:
            result = run_loop(
                adapter=adapter,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                tool_executor=tool_executor,
                tools=tools,
                max_turns=max_turns,
                transcript_path=transcript_path,
                prepare_messages=self._prepare_messages,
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
