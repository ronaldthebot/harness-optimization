"""Frontier (ACP analyze/review playbook + tool-call JSON repair) + a lean
``draft`` playbook (matter-scope + coverage + delivery).

This COPIES the frontier ``toolcall_json_repair`` and stacks ONE new mechanism
on top: a lean methodology appended to the system prompt for the ``draft``
work_type, which the frontier left on the bare baseline prompt. Everything the
frontier already did is preserved byte-for-byte: the ACP analyze/review
methodology (``METHODOLOGY``, appended for analyze/review only) and the
loop-level tool-call-argument JSON repair (``repair_tool_args`` via the
``prepare_messages`` hook). The system prompt is therefore IDENTICAL to the
frontier on every NON-draft work type (analyze / review / research / none) and
the loop is unchanged, so the only behaviour that can differ from the frontier
is on ``draft`` tasks — any delta is attributable to the new draft block alone.

THE NEW FAILURE MODE (located in the frontier's dev run history,
results/dev/iter5-toolcall_json_repair, 72 runs). ``draft`` is the WEAKEST and
LARGEST work_type: ~70.2% pooled over its 1932 dev criteria (44% of all dev
criteria), and the frontier addresses it with nothing (analyze/review-only
methodology). Its single largest CONSISTENT (non-crash, non-draw-dependent) loss
is a drafting WRONG-MATTER collapse: litigation/draft-motion-for-summary-judgment
scores 0.03/0.03/0.04 in EVERY frontier trial. The record bundles two matters —
the assigned breach-of-contract & fraud case (Ridgeline v. Apex, W.D. Pa.) and an
unrelated employment-discrimination case (Huang v. Whitaker, Title VII, N.D.
Ill.) — and the model latches onto the more prominent, complete-looking
distractor pleading and drafts the WRONG motion end to end (verified: the
frontier's deliverable is captioned ``Huang v. Whitaker``, N.D. Ill., Title VII),
so ~66/69 criteria fail. This is a textbook long-context distractor collapse. The
fix is relevance grounding to the ASSIGNMENT: fix the operative matter
(parties / claims / court / caption / instrument) from the instructions before
drafting, and verify each document's parties+claims match it before relying on
it. Drafting tasks also usually need MULTIPLE deliverables and the frontier's
correct-delivery discipline never reaches them, so the same block folds in
coverage-with-record-fidelity and md-first delivery rules. The draft block is the
iter-3 ``drafting_matter_playbook`` methodology, which measured +9.7pt on the dev
draft group vs its ACP baseline; here it stacks on the crash-immune frontier so
the gain is no longer masked by the provider-400 draft crashes the JSON repair
now prevents. The text is fully task-neutral (no task names/ids/areas) and the
issue-flagging lens is conditional on the assignment asking to protect a party /
flag gaps, so a pure "draft this instrument" task is not pushed to editorialize.

The frontier's INHERITED tool-call JSON-repair mechanism is unchanged below.

THE FAILURE MODE (located by transcript/metrics analysis of the dev crash runs).
The HF router occasionally streams a tool call whose ``function.arguments`` is a
*truncated / tag-corrupted* JSON object: a valid prefix like
``{"command":"cat > f << 'EOF'\\n...`` that is missing its closing ``"}`` and/or
has a stray ``</parameter>`` tag leaked onto the end (DeepSeek's XML tool format
bleeding through Together's OpenAI-compat translation). Two consequences, both
fatal:
  1. ``ToolExecutor.execute`` does ``json.loads(arguments)`` first; on the
     malformed string it returns "Error: invalid JSON arguments", so the bash /
     write that would have produced the deliverable never runs.
  2. On the NEXT turn the agent loop re-sends the full history. The router
     strictly re-parses every tool call's ``arguments`` and rejects the
     malformed one with HTTP 400 ``process_messages_failed: Invalid JSON in tool
     call arguments``. That 400 is not retryable / not overflow, so it
     propagates out of ``run_agent`` -> ``run_task`` records turn_count=0 -> the
     ENTIRE run scores 0 (a TOTAL LOSS of ~40-90 criteria), even though the model
     had read the documents and done the work.
On the ACP dev frontier this hit e.g. tax/section-382 (t2) and corporate-
governance/research-regulatory (t0): both crashed to 0 mid-run with a complete
deliverable sitting inside the corrupted, never-executed tool call. Recurs at
~2-3% of runs across iterations (more on heredoc-heavy draft/analysis tasks).

THE MECHANISM. Override ``run()`` to drive the shared ``harness_loop.run_loop``
with a ``prepare_messages`` hook that, before each turn, walks the history and
repairs any assistant tool call whose ``arguments`` is not valid JSON:
  * strip leaked trailing XML-ish tags (``</parameter>``, ``</tool_call>``, a
    truncated ``</parameter`` without its ``>``, etc.);
  * complete a truncated JSON object — close an unterminated string and balance
    the open ``{``/``[`` — using a tiny structural scan.
The router then accepts the re-sent history (no 400 -> no total-loss crash), so
the model continues: it sees the "invalid JSON arguments" tool error from the
corrupted turn and simply re-issues the call (normally cleanly the second time,
since the corruption is an intermittent provider artifact), then delivers.

WHY THIS IS STRICTLY ADDITIVE (cannot regress a healthy run). The repair is
gated on ``json.loads`` already FAILING: a tool call whose arguments are valid
JSON is returned byte-for-byte untouched, so on every run that does not hit the
provider corruption the message history is identical to the frontier's and the
behaviour is unchanged. It only ever rewrites arguments that would otherwise
both fail to execute AND crash the run on re-send, so it can only turn a 0 into
a real attempt. Verified deterministically against the real router: the actual
dev crash arguments are rejected with ``process_messages_failed`` raw and
ACCEPTED (200) once repaired; valid sample arguments are returned identically.

Why a loop repair and not a 2nd model loop or a post-pass file gate: this class
of loss is an INFRA crash (the work is trapped inside an un-parseable, un-
executed tool call and the messages are discarded on the exception), so a
deterministic post-pass file reconcile finds nothing on disk to rescue. Fixing
the arguments in-flight is the only thing that lets the work happen at all. No
model calls, ~zero added tokens. Fully task-neutral — keys only on JSON
validity, never on task identity/content.

Sources / techniques: long-horizon agent loop robustness (tolerate provider /
serialization faults rather than letting one bad turn sink the run); standard
"complete-the-truncated-JSON" repair (balance braces, close the open string);
Harvey/Baseten harness-engineering note that LAB's loop merely breaks on
adverse turns — hardening the loop is an explicit lever. Root cause located by
transcript+metrics analysis of the ACP dev provider-400 crashes.
"""

from __future__ import annotations

import json
import re

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path

from harness_api import BaseHarness
from harness_loop import run_loop

#: Issue-spotting / analytical genres get the ACP analyze/review methodology;
#: draft genres get the new drafting playbook below; research/none keep the
#: byte-for-byte baseline prompt = clean control. The arg-repair, by contrast,
#: runs for ALL work types -- the provider crash hits every genre.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}
DRAFT_WORK_TYPES = {"draft"}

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


class Harness(BaseHarness):
    """Frontier (ACP analyze/review playbook + tool-call JSON repair) + a lean
    drafting playbook (matter-scope + coverage + delivery) for draft tasks.
    research/none unchanged."""

    # Frontier system prompt + the new draft block: append the analyze/review
    # methodology for those work types, the drafting playbook for draft tasks;
    # research/none keep the bare baseline prompt (identical to the frontier).
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
        elif work_type in DRAFT_WORK_TYPES:
            prompt = f"{prompt}\n\n{DRAFT_METHODOLOGY}"
        return prompt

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
        # Identical to the frontier solve except the prepare_messages hook, which
        # only ever rewrites tool-call arguments that fail to parse as JSON.
        return run_loop(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tool_executor=tool_executor,
            tools=tools,
            max_turns=max_turns,
            transcript_path=transcript_path,
            prepare_messages=self._repair_message_history,
        )
