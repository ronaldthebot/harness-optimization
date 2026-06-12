"""Reusable agent loop for candidate harnesses.

Candidates that need to change loop behaviour (context compaction, extra tools
like web search, etc.) should call :func:`run_loop` with hooks instead of
copy-pasting the vendored ``run_agent`` body. That keeps loop-correctness
(overflow handling, ``finished_cleanly`` semantics, transcript logging) in one
place so a candidate only owns its *mechanism*, not the plumbing.

Two hooks cover the common cases:

* ``prepare_messages`` -- called just before every model turn; return a
  (possibly shortened) message list. Use for compaction / summarisation.
* ``custom_tools`` -- ``{name: handler}`` mapping; matching tool calls are
  dispatched to the handler, everything else goes to the LAB ``tool_executor``.
  Expose the schema for these via the harness's ``tools()`` so the model can
  call them.

The return dict matches ``harness.agent_loop.run_agent`` exactly.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from harness.adapters.base import ModelAdapter
from harness.agent_loop import _log_tool, _log_turn  # reuse the canonical loggers
from harness.tools import ToolExecutor, get_all_tool_definitions

#: A message-list transform applied before each model turn (e.g. compaction).
PrepareMessages = Callable[[list, ModelAdapter], list]
#: A custom tool handler: receives parsed tool arguments, returns a string result.
ToolHandler = Callable[[dict], str]


def run_loop(
    *,
    adapter: ModelAdapter,
    system_prompt: str,
    user_prompt: str,
    tool_executor: ToolExecutor,
    tools: list[dict] | None = None,
    max_turns: int = 200,
    transcript_path: str | None = None,
    prepare_messages: PrepareMessages | None = None,
    custom_tools: dict[str, ToolHandler] | None = None,
) -> dict:
    """Run the agent loop with optional compaction and custom-tool hooks.

    Args:
        adapter: The model adapter (chat + message construction).
        system_prompt: System message (preamble + skill manuals).
        user_prompt: First user message (the task assignment).
        tool_executor: LAB tool executor for the 6 closed-workspace tools.
        tools: Tool schema exposed to the model. Defaults to LAB's 6 tools.
        max_turns: Maximum loop iterations.
        transcript_path: Optional JSONL transcript path.
        prepare_messages: Called as ``f(messages, adapter) -> messages`` before
            each model turn. Defaults to identity.
        custom_tools: ``{name: handler}`` dispatched in-loop; names not present
            here are passed to ``tool_executor.execute``.

    Returns:
        The standard run dict: ``messages``, ``turn_count``, ``input_tokens``,
        ``output_tokens``, ``wall_clock_seconds``, ``finished_cleanly``,
        ``context_overflow``, ``tool_metrics``, ``finish_summary``.
    """
    if tools is None:
        tools = get_all_tool_definitions()
    custom_tools = custom_tools or {}

    messages = [
        adapter.make_system_message(system_prompt),
        adapter.make_user_message(user_prompt),
    ]

    total_input_tokens = 0
    total_output_tokens = 0
    turn_count = 0
    start_time = time.time()

    transcript_file = None
    if transcript_path:
        Path(transcript_path).parent.mkdir(parents=True, exist_ok=True)
        transcript_file = open(transcript_path, "w")

    context_overflow = False
    response = None
    try:
        for turn in range(max_turns):
            turn_count = turn + 1

            turn_messages = prepare_messages(messages, adapter) if prepare_messages else messages
            try:
                response = adapter.chat(turn_messages, tools)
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
                break

            tool_results = []
            for tc in response.tool_calls:
                result = _dispatch_tool(tc, tool_executor, custom_tools)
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


def _dispatch_tool(tc, tool_executor: ToolExecutor, custom_tools: dict[str, ToolHandler]) -> str:
    """Route a tool call to a custom handler or the LAB executor; never raise."""
    if tc.name not in custom_tools:
        return tool_executor.execute(tc.name, tc.arguments)
    try:
        return custom_tools[tc.name](tc.arguments)
    except Exception as e:  # noqa: BLE001 -- a tool error must come back as a string, not crash the loop
        return f"ERROR in tool {tc.name}: {type(e).__name__}: {e}"
