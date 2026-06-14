"""Issue-spotting / analytical-rigor playbook — baseline_vanilla + ONE mechanism.

Failure mode (measured on dev, the largest work_type group: analyze+review =
14/24 tasks): these tasks lose ~half their criteria not to placement or missing
knowledge but to ANALYTICAL INCOMPLETENESS. On ``tax/analyze-section-382`` the
baseline passes 52/107; the 55 misses are overwhelmingly (a) issues never
surfaced (segregation rules, look-through, earnout options, anti-stuffing,
NUBIG), (b) missing exact authorities and figures (precise statute/reg sections;
$87.3M-vs-$59.3M, 10.28% / 5,750,000 sh), and (c) absent severity ratings. The
``data-privacy .../transfer-impact-assessment`` review misses the same way
(an un-assessed surveillance-law exposure, a sub-processor-authorization cite, a
weak-encryption issue, a special-category-data point, severity ratings, and the
required "acceptable items" section). The instructions are terse ("prepare a
comprehensive issues memorandum"); the model knows the law but is not SYSTEMATIC,
so it stops at the obvious handful and writes vague, uncited prose.

Mechanism: a GENERAL, genre-aware methodology appended to the system prompt for
``analyze`` and ``review`` work_types only (draft/research untouched). A shared
backbone serves ALL such work — including the extraction-flavored "analyze" tasks
(e.g. ``extract-loan-agreement-terms``), whose misses are the same coverage /
precision failures: read every document fully, inventory every analyzable unit,
work unit-by-unit and exhaustively, anchor each point to its exact location +
authority + figures, run a coverage pass, and never fabricate. A clearly
CONDITIONAL issue-evaluation module (the diligence issue lens + severity rating +
recommendation + acceptable/non-issue section) applies only when the assignment
asks the model to assess / identify issues / critique / compare / recommend, so a
pure extraction task is not pushed to editorialize. A final delivery step closes
the one failure the richer analysis tends to induce: in A/B runs the model wrote
fuller content but more often botched the binary deliverable (a corrupt or
title-only .docx, a deliverable nested under output/output/, or a giant inline
xlsx program rejected by the provider), scoring 0 despite good content. The step
makes it write the exact-named file directly to $OUTPUT_DIR, build long generators
from a .py file rather than a giant inline command, and re-open the binary to
verify complete content before finishing. It lives in the system prompt, which is
resent every turn, so the
checklist stays in the model's working context throughout rather than being
stated once and forgotten. No loop change and no extra model calls: only the
system message changes, and only for issue-spotting work_types, so any delta is
attributable to the methodology and the marginal cost is ~600 tokens of system
text. The text is fully task-neutral (no task names/ids/areas, no specific
issues to look for) — it teaches HOW to be exhaustive, not WHAT to find.

Sources / techniques: Plan-and-Solve and Least-to-Most decomposition
(inventory-then-analyze before answering); Attentive Reasoning Queries — a
per-turn, in-context checklist the model must work through, kept in context every
turn rather than stated once; legal diligence practice (examine each contractual
relationship and its terms/obligations/risks, scope by materiality, work a
comprehensive category checklist — Bloomberg Law / Spellbook diligence guides);
and the verify-before-finish / deliverable stop-hook pattern from Harvey harness
engineering (re-open and validate the deliverable before ending the run).
"""

from __future__ import annotations

from harness_api import BaseHarness

#: Only issue-spotting genres get the methodology. Drafting scores high already
#: and is a different genre; research is a different (often open-web) genre.
ISSUE_SPOTTING_WORK_TYPES = {"analyze", "review"}

#: Appended to the END of the system prompt (closest to the user message, best
#: recency) for analyze/review tasks. Genre-aware: the backbone (A,B,D,E) serves
#: all analysis/review/extraction work; the issue-evaluation module (C) is
#: explicitly conditional, so an extraction task is not pushed to editorialize.
#: Deliberately general: it encodes HOW to be exhaustive and precise, never WHAT
#: to find on any particular matter.
METHODOLOGY = """\
## Methodology for analysis, review, and extraction work

This assignment requires working through source documents to produce a precise,
COMPLETE work product. Such tasks are graded on COVERAGE (did you capture
everything the record supports?) and PRECISION (is each point pinned to its exact
location, authority, and figures?). A competent-looking deliverable that captures
only the obvious handful of points fails most of the rubric. Work systematically,
not ad hoc:

A. INVENTORY FIRST (scratch in $WORKSPACE_DIR, never $OUTPUT_DIR). Before writing
   the deliverable, read EVERY source document in full and list every unit you
   must account for: each document, each section / clause / article / schedule /
   line item, each party and defined term, and each key figure. You will work
   through each unit, so skipping a document or section drops whatever it held. Do
   not skim or sample.

B. WORK UNIT BY UNIT — be exhaustive. Go through the inventory and capture every
   item the assignment calls for; do not stop after the first few. For each unit
   record its exact anchor: location (section / clause / page + document name); the
   exact figures from the record (dollar amounts, share counts, percentages, dates,
   thresholds — quote them, do not paraphrase); and, where one applies, the exact
   controlling authority cited precisely — e.g. "Section 5.3(b)" or a specific
   statute/regulation subsection, never "the agreement" or "applicable law".

C. IF THE ASSIGNMENT ASKS YOU TO ASSESS, IDENTIFY ISSUES, CRITIQUE, COMPARE, OR
   RECOMMEND, apply this issue lens to every unit (skip this step for pure
   extraction/summary work):
   - Deviation from market standard, the governing framework, or the playbook?
   - Internal inconsistency or conflict with another provision, document, or figure?
   - Missing or inadequate protection, representation, covenant, condition,
     carve-out, consent, notice, or disclosure?
   - Ambiguity, undefined or misused term, broken cross-reference, or math that
     does not tie out?
   - Legal / regulatory / compliance exposure (statute, regulation, or case law)?
   - OMISSION — something this matter requires that is simply absent? (Omissions
     and numerical errors are the most commonly missed; hunt for them on purpose.)
   For each issue also give a materiality / severity rating (e.g. Critical / High /
   Medium / Low) with a one-line reason and a concrete recommendation or fix. Unless
   the assignment says otherwise, include a clearly labeled section listing items
   you reviewed and found ACCEPTABLE / market-standard / non-issues — rubrics
   frequently require it.

D. COVERAGE PASS BEFORE FINISHING. Re-scan your inventory: is every unit accounted
   for? Re-check the categories you produced least of. Completeness beats brevity.

E. DISCIPLINE. Capture only what the record actually supports and cite the source
   document for each point. Never invent items, issues, authorities, or figures to
   pad the work product — a fabricated entry fails its criterion and undercuts your
   real findings.

F. DELIVER IT INTACT — thorough analysis is worth nothing if it does not reach the
   graded file. Write each deliverable to the ABSOLUTE path
   "$OUTPUT_DIR/<exact filename the assignment names>". ALWAYS use the absolute
   $OUTPUT_DIR — in the write/edit tools AND in any bash or skill script pass the
   absolute output path — NEVER a relative "output/..." path: in this environment a
   relative path lands the file in a wrong sibling or nested directory, leaving the
   graded output empty so every criterion fails. Build .docx/.xlsx/.pptx from your
   FULL analysis; for a long generation program, save it to a .py file in
   $WORKSPACE_DIR and run that file rather than pasting a very large program inline
   as one command (a huge inline command can be rejected and lose the file). After
   writing each deliverable, re-open it from "$OUTPUT_DIR/<filename>" with the read
   tool and confirm THAT path holds your COMPLETE content — not missing, not just a
   title or a truncated fragment — and regenerate it to the absolute path if not.
   The complete deliverable must be the file named exactly as required; do not leave
   your only full copy under a different (scratch) name. Keep only the requested
   deliverable file(s) in $OUTPUT_DIR; put drafts and notes in $WORKSPACE_DIR.
"""


class Harness(BaseHarness):
    """Stock LAB harness + an issue-spotting methodology for analyze/review tasks."""

    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ISSUE_SPOTTING_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        return prompt
