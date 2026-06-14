"""Frontier (ACP analyze/review playbook + draft playbook + tool-call JSON
repair) + a loop-level REPETITION CIRCUIT-BREAKER.

This COPIES the frontier ``drafting_matter_repair`` and stacks ONE new mechanism
on top: a circuit-breaker that detects when the model is stuck repeating the
SAME tool call and injects a single corrective message to break the loop and
steer toward delivering. Everything the frontier already did is preserved
byte-for-byte: the ACP analyze/review methodology (``METHODOLOGY``), the lean
``draft`` playbook (``DRAFT_METHODOLOGY``), and the loop-level tool-call-argument
JSON repair (``repair_tool_args``). The system prompt is IDENTICAL to the
frontier for every work type; the ONLY behavioural change is that, before a turn,
the ``prepare_messages`` hook appends a breaker message when (and only when) the
model has issued the identical tool call too many times in a row. On every run
that does not loop, the message list is byte-identical to the frontier's, so any
delta is attributable to the breaker alone.

THE NEW FAILURE MODE (located by transcript+metrics analysis of the frontier's
own dev runs, results/dev/iter1-drafting_matter_repair, 72 runs). EXACTLY 3 of
72 runs hit the 200-turn cap with ``finished_cleanly=False`` and ~0 score —
funds/draft-compliance-manual t1 (0/101), environmental-esg/draft-markup t1
(0/53), bankruptcy/extract-loan-agreement-terms t1 (1/102) — together ~256
criteria (5.8% of all dev criteria) lost outright. Every one is the SAME
pathology: a REPETITION DOOM-LOOP. The model issues one tool call, it fails or
makes no progress, and the model re-issues the *byte-identical* call over and
over — 196, 174, and 144 times in a row respectively — until it exhausts all
200 turns and never writes a deliverable. Observed triggers: an .xlsx the parser
cannot open (the model retries the same unzip ~196x), and a leaked ABSOLUTE host
path like ``/Users/.../workspace/...`` that the tool boundary blocks (the model
retries the same ``cat``/``os.path.exists`` ~144-174x instead of switching to a
workspace-relative path). This is the classic long-horizon agent "doom loop":
no prompt or post-pass file gate can touch it because the run produces NOTHING on
disk and ends not-cleanly with no recoverable artifact.

The signal is cleanly separable. Across the 72 frontier runs the longest run of
IDENTICAL consecutive tool calls is at most 11 on every healthy run, versus
144-196 on the three loop crashes — a wide, unambiguous gap. A threshold of
``REPEAT_THRESHOLD`` identical-in-a-row (well above the healthy max of 11) is
therefore FALSE-POSITIVE-PROOF: it never fires on a healthy run, and it fires by
roughly the 16th call on a loop — leaving ~180 turns to recover and deliver.

THE MECHANISM. The ``prepare_messages`` hook (which already repairs corrupted
tool-call JSON, below) additionally counts the trailing run of identical tool
calls (same name + same arguments) in the history. When that run reaches
``REPEAT_THRESHOLD`` it appends ONE corrective user message (``BREAKER_TEXT``)
for the upcoming turn only — telling the model to stop repeating the failing
command, change strategy (don't retry verbatim; read inputs via the ``read``
tool / workspace-relative paths, not absolute host paths; skip a single file that
won't parse and proceed), and, if it already has enough, to WRITE the deliverable
now under its exact filename and finish. The breaker is appended to a COPY of the
message list for that turn (``messages + [breaker]``) and is NOT persisted, so if
the model keeps looping it is re-injected, and the moment the model breaks out the
nudge disappears. No new model calls of our own; on healthy runs zero added
tokens, and on a loop run it ENDS a 200-turn burn early, so mean tokens are
neutral-to-lower.

WHY THIS IS (essentially) STRICTLY ADDITIVE. The breaker fires only when the
trailing identical-tool-call count >= REPEAT_THRESHOLD, a condition no healthy
dev run reaches (max 11); such a run is already heading for a 200-turn,
zero-deliverable crash, so converting it to a delivered (even partial) result can
only raise its score. It does not force termination or alter a productive
trajectory — it just interrupts a provably-stuck one.

The frontier's INHERITED mechanisms are unchanged below: the lean ``draft``
playbook (matter-grounding to defeat wrong-matter distractor collapse +
coverage-with-record-fidelity + output-first delivery), the ACP analyze/review
coverage playbook, and the tool-call-argument JSON repair (described next).

INHERITED — TOOL-CALL JSON REPAIR. The HF router occasionally streams a tool
call whose ``function.arguments`` is a *truncated / tag-corrupted* JSON object: a
valid prefix like ``{"command":"cat > f << 'EOF'\\n...`` missing its closing
``"}`` and/or with a stray ``</parameter>`` tag leaked on the end (DeepSeek's XML
tool format bleeding through Together's OpenAI-compat translation). ``json.loads``
then fails so the deliverable-writing call never runs, and re-sending that
message trips the router's strict 400 ``process_messages_failed`` -> the whole
run records turn_count=0 and scores 0. The ``prepare_messages`` hook repairs any
assistant tool call whose ``arguments`` is not valid JSON (strip leaked trailing
XML-ish tags; complete a truncated object by closing an open string and balancing
braces). Gated on ``json.loads`` already FAILING, so valid arguments are returned
byte-for-byte untouched (zero regression). Verified deterministically against the
real router (malformed args rejected raw, accepted once repaired).

Sources / techniques: long-horizon agent loop robustness — repetition / "doom
loops" are a leading cause of agent flakiness, and the standard remedy is to
detect the repeated action and interrupt with a corrective instruction rather
than let the loop run to budget exhaustion (cf. ReAct/Reflexion-style
self-correction and production agent-loop guards); tolerate provider /
serialization faults rather than letting one bad turn sink the run. Root causes
located by transcript+metrics analysis of the frontier dev crash runs (three
200-turn identical-command loops; provider-400 truncated-arg crashes).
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

#: Tool calls are compared for "sameness" on the first ``_MATCH_PREFIX`` chars of
#: their arguments (plus the tool name). A pure full-string match misses a real
#: doom-loop that drifts a trailing parameter every iteration (observed: the funds
#: crash re-ran the identical 360-char unzip script with only a window offset
#: ``24038 - 338`` -> ``- 340`` -> ``- 342`` changing at the very end). A 200-char
#: prefix collapses that drift (loops register 144-197 in a row) while staying
#: discriminating: across the 72 frontier dev runs the healthy maximum at this
#: prefix is only 7, versus 144-197 on the three loop crashes.
_MATCH_PREFIX = 200

#: Trailing run of near-identical consecutive tool calls (same name + same
#: ``_MATCH_PREFIX``-char argument prefix) that triggers the circuit-breaker. Set
#: well above the healthy-run maximum observed across the 72 frontier dev runs (7
#: at this prefix) so it is false-positive-proof, while still firing by ~the 16th
#: call on a doom-loop (which repeats 144-197x), leaving the bulk of the turn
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


class Harness(BaseHarness):
    """Frontier (ACP analyze/review playbook + draft playbook + tool-call JSON
    repair) + a loop-level repetition circuit-breaker that interrupts a stuck
    model before it burns the turn budget without delivering. System prompt is
    identical to the frontier for every work type."""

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

    @staticmethod
    def _trailing_identical_toolcalls(messages: list) -> int:
        """How many of the most-recent consecutive tool calls are near-identical
        (same name + same first ``_MATCH_PREFIX`` chars of arguments). The doom-loop
        signal: a productive run never repeats the same call more than ~7x at this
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
        place (inherited, byte-identical to the frontier on valid args), then
        (2) if the model is stuck repeating the identical call, append ONE breaker
        message for THIS turn only (a fresh copy; not persisted), so a stuck run is
        interrupted while a healthy run is byte-for-byte unchanged."""
        messages = self._repair_message_history(messages, adapter)
        try:
            n = self._trailing_identical_toolcalls(messages)
            if n >= REPEAT_THRESHOLD:
                print(
                    f"  [loop_circuit_breaker] {n} identical consecutive tool "
                    f"calls detected; injecting breaker to interrupt the loop"
                )
                return messages + [adapter.make_user_message(BREAKER_TEXT)]
        except Exception:  # noqa: BLE001 -- the breaker must never crash the run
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
        # (a) repairs malformed tool-call JSON (inherited) and (b) injects a
        # one-shot breaker when the model is stuck repeating the identical call.
        return run_loop(
            adapter=adapter,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            tool_executor=tool_executor,
            tools=tools,
            max_turns=max_turns,
            transcript_path=transcript_path,
            prepare_messages=self._prepare_messages,
        )
