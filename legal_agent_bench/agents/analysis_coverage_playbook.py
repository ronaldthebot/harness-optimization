"""Coverage + precision + correct-delivery playbook for analyze/review work.

ONE mechanism: a lean methodology appended to the system prompt for the
``analyze`` and ``review`` work_types only (draft/research get the byte-for-byte
baseline prompt, so they are a clean control). No loop change, no extra model
calls.

Why this, and why lean (evidence from the dev run history):
  * analyze+review is the largest work_type group, and a prior heavy
    "issue-spotting" methodology (``issue_spotting_playbook``) produced LARGE,
    real coverage gains on the analyze/review tasks it touched — e.g. on dev,
    arbitration-award analysis +32.6, investment-issue review +29.7,
    counterparty-markup review +35.8, extract-loan +14.7, transfer-impact +9.1.
    So telling the model WHAT to cover and to anchor each point to its exact
    authority/figures clearly helps the rubric.
  * But that heavy version NET-LOST on full dev (57.2% vs 63.1% baseline) for two
    measurable reasons this file removes:
      1. COST BLOWUP. Its "read EVERY source document IN FULL", "INVENTORY
         FIRST", and "work UNIT BY UNIT — be exhaustive" directives ballooned
         mean tokens 1.42M -> 3.52M (e.g. tax/section-382: 41 turns, 3.4M
         tokens). That both wrecks the adjusted score and crowds out delivery.
         This file keeps the *coverage/precision* guidance but drops the
         exhaustive-reading / written-inventory mandates.
      2. WRONG DELIVERY ADVICE caused 0-scores. Two of its analyze/review tasks
         finished cleanly with an EMPTY graded output dir (banking term-sheet,
         structured-finance compare both -> 0): the model wrote its analysis as
         a chat message and never saved a file. And its instruction to "use the
         ABSOLUTE path $OUTPUT_DIR/<file> in the write tool" backfired — the
         write tool does NOT shell-expand, so "$OUTPUT_DIR/x" is treated as a
         relative path and creates a literal ``$OUTPUT_DIR/`` directory *inside*
         output/ (observed in the arbitration run). This file gives delivery
         advice that matches how the harness actually resolves paths:
           - write tool: a RELATIVE/bare filename is routed to the graded output
             dir automatically (harness.tools._resolve_write_path). So markdown
             deliverables use the bare exact filename and NEVER a "$OUTPUT_DIR/"
             or "output/" prefix.
           - bash / skill scripts (this benchmark runs --no-sandbox, host mode,
             where bash cwd is the workspace and the graded output/ is a SIBLING
             dir, not nested): only the absolute ``$OUTPUT_DIR/<file>`` lands in
             the graded dir; a relative ``output/<file>`` lands in an ungraded
             sibling. So binary deliverables go to the absolute $OUTPUT_DIR.
           - never finish with the deliverable only in a chat message.

The text is fully task-neutral (no task names/ids/areas, no matter-specific
issues to look for) — it teaches HOW to be complete, precise, and to land the
file, not WHAT to find. The issue-evaluation lens (step 3) is explicitly
conditional on the assignment asking to assess/critique/compare/recommend, so a
pure extraction "analyze" task is not pushed to editorialize.

Sources / techniques: Plan-and-Solve / least-to-most style decomposition (scope
the questions before answering); Attentive-Reasoning-Queries (a compact,
in-context checklist resent every turn rather than stated once); legal diligence
practice (scope by the questions asked, anchor every finding to its document /
section / figure, flag omissions and math errors, and call out market-standard
items reviewed); and the verify-before-finish / deliverable discipline pattern
from Harvey harness engineering (the run is worth nothing if the file never
reaches the graded output dir).
"""

from __future__ import annotations

from harness_api import BaseHarness

#: Only issue-spotting / analytical genres get the methodology. Drafting already
#: scores high and is a different genre; research is often open-web. Keeping the
#: scope tight means draft/research runs are identical to baseline.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}

#: Appended to the END of the system prompt (best recency, resent every turn).
#: Lean on purpose — encodes coverage + precision + a conditional issue lens +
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


class Harness(BaseHarness):
    """Stock LAB harness + a lean coverage/precision/delivery playbook for
    analyze & review tasks (draft/research unchanged)."""

    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        return prompt
