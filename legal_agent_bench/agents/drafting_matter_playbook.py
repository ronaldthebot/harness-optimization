"""Drafting playbook (matter-scope + coverage + delivery) for ``draft`` work.

This COPIES the frontier ``analysis_coverage_playbook`` (ACP) — its analyze/
review methodology is preserved byte-for-byte below, so every prior win is kept —
and stacks ONE new mechanism on top: a lean methodology appended to the system
prompt for the ``draft`` work_type (which ACP deliberately left on the bare
baseline prompt). No loop change, no extra model calls, so it adds ~zero tokens.

Why drafting, and why this mechanism (evidence from the dev run history at the
ACP frontier, results/dev/iter1-analysis_coverage_playbook, 72 runs):
  * ``draft`` is the WEAKEST and LARGEST work_type: 65.5% pooled over 1932
    criteria (44% of all dev criteria), vs analyze 71.5% / review 72.3% / research
    70.5%. ACP only addresses analyze+review, so draft is the biggest open lever.
  * The single largest CONSISTENT (non-crash) loss on dev is a drafting
    WRONG-MATTER failure: litigation/draft-motion-for-summary-judgment scores
    ~5% in EVERY trial (0.07/0.03/0.04). The record bundles two matters — the
    assigned breach-of-contract & fraud case (Ridgeline v. Apex, W.D. Pa.) and an
    unrelated employment-discrimination case (Huang v. Whitaker, Title VII, N.D.
    Ill.) — and DeepSeek, after reading the operative complaint first, latched
    onto the more numerous, semantically vivid employment distractors and drafted
    the WRONG motion (wrong court, case number, parties, and every claim), so
    64/69 criteria fail. This is a textbook distractor collapse: "models which
    answer correctly on pristine inputs collapse to <=30% when semantically
    coherent but irrelevant distractor text is introduced" (context-degradation
    research). The fix is relevance grounding to the ASSIGNMENT: fix the operative
    matter (parties, claims, court, caption, instrument) from the instructions
    before drafting, and treat off-matter documents as background. Robustly fixing
    just this one task (~5% -> healthy) is worth ~+3 pts pooled on dev, and it is
    not draw-dependent the way the intermittent delivery crashes are.
  * Drafting tasks usually require MULTIPLE deliverables (instrument + memo,
    agreement + cover memo, application + issues memo) and several dev draft tasks
    also crashed on delivery (healthcare MSA, funds compliance-manual). ACP's
    correct-delivery discipline never reaches draft tasks; folding it into the
    drafting block catches both the "only produced 1 of 2 files" miss and the
    misplaced/stub-docx delivery crashes ACP currently misses for drafts.

The drafting text is fully task-neutral (no task names/ids/areas, no
matter-specific content) — it teaches HOW to scope the right matter, be complete
and grounded, and land every file, not WHAT to draft. The issue-flagging lens in
step 2 is conditional on the assignment asking to protect a party / flag issues /
address gaps, so a pure "draft this instrument" task is not pushed to editorialize.

Sources / techniques: civil-litigation drafting practice (verify the correct
court, case number, parties, claims and jurisdiction, and confirm the caption,
BEFORE drafting; standard motion structure — caption, statement of facts,
standard of review, argument organized by claim, prayer for relief); transactional
drafting practice (populate every standard provision with the record's specific
parties / defined terms / figures, ground each, flag and resolve open points);
relevance-grounding / distractor-filtering to counter long-context "context rot"
(scope to the instructions, separate the operative record from semantically
related but off-matter documents); and the verify-before-finish / deliverable
discipline pattern from Harvey harness engineering (every named file must reach
the graded output dir, complete). Root cause located by transcript + criteria
analysis of the dev MSJ runs (read operative docs, then drafted the distractor
matter end to end).

The ACP analyze/review playbook below is unchanged; the reasoning for keeping it
lean (evidence from the dev run history):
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

#: Issue-spotting / analytical genres get the ACP methodology (unchanged here).
#: research stays on the bare baseline prompt (often open-web) = clean control.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}

#: Drafting genres get the new drafting playbook below.
DRAFT_WORK_TYPES = {"draft"}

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
   assignment names, under its EXACT filename — drafting assignments usually
   require more than one (e.g. the instrument PLUS a memo); producing only one
   forfeits the other's entire rubric:
   - Markdown: use the `write` tool with just the bare filename (e.g.
     "drafting-memo.md") — the harness routes a relative write path to the output
     directory automatically. Do NOT prefix it with "$OUTPUT_DIR" or any directory
     (the write tool does not expand variables, so that would create a stray
     folder instead of your file).
   - .docx: do NOT hand-build it by pasting the whole document into a python-docx
     script — a large inline command exceeds the per-message output limit, gets
     truncated, and sends you into a costly retry loop that can wreck the run.
     Instead, write the COMPLETE document as a markdown file in $WORKSPACE_DIR
     first, then CONVERT that file to .docx with the docx skill (its
     generate_from_md.py, or pandoc) targeting the ABSOLUTE path
     "$OUTPUT_DIR/<filename>" (a bare "output/..." path lands in an ungraded
     sibling directory). For .xlsx / .pptx use the corresponding skill scripts,
     also to the absolute $OUTPUT_DIR path. Then re-open the file to confirm your
     COMPLETE content is there (not just a header/stub), and regenerate if not.
   Never finish with a draft only in a chat message — each must be a saved file in
   the output directory. Keep ONLY the requested deliverables there; put scratch
   notes and generator scripts in $WORKSPACE_DIR.
"""


class Harness(BaseHarness):
    """Frontier ACP playbook (analyze/review) + a lean drafting playbook
    (matter-scope + coverage + delivery) for draft tasks. research unchanged."""

    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        elif work_type in DRAFT_WORK_TYPES:
            prompt = f"{prompt}\n\n{DRAFT_METHODOLOGY}"
        return prompt
