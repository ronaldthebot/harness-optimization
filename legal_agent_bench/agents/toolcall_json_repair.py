"""ACP coverage playbook + a deterministic tool-call-argument JSON repair.

This COPIES the frontier ``analysis_coverage_playbook`` (its analyze/review
system-prompt methodology is kept byte-for-byte below, so every prior win is
preserved and analyze/review/draft/research SOLVE behaviour is identical to the
frontier) and stacks ONE new mechanism on top: a loop-level repair, applied to
the message history before every model turn, that fixes provider-corrupted
tool-call ``arguments`` so the run does not crash to a total loss.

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

#: Only issue-spotting / analytical genres get the methodology (draft/research
#: keep the byte-for-byte baseline prompt = clean control). The arg-repair, by
#: contrast, runs for ALL work types -- the provider crash hits every genre.
ANALYTICAL_WORK_TYPES = {"analyze", "review"}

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


class Harness(BaseHarness):
    """Frontier ACP playbook + a loop-level tool-call-argument JSON repair."""

    # Same system prompt as the frontier ACP (append the analyze/review
    # methodology for those work types only); draft/research are unchanged.
    def system_prompt(self, task: dict, skill_names: list[str]) -> str:
        prompt = super().system_prompt(task, skill_names)
        work_type = (task.get("config", {}) or {}).get("work_type", "")
        if work_type in ANALYTICAL_WORK_TYPES:
            prompt = f"{prompt}\n\n{METHODOLOGY}"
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
