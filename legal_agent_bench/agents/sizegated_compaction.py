"""Candidate ``sizegated_compaction`` = current frontier
``matter_audit_allwork`` plus ONE new mechanism: live-size-gated compaction.

Lineage: this candidate inherits the current frontier behavior and changes only
the owned solve loop. The additive mechanism is dormant until the live message
history approaches the usable context budget. When it fires, it replaces prior
read history with a structured BRIDGE state containing a cumulative task
restatement, source-grounded document findings, provisional conclusions, an
authoritative do-not-reread files-read list, and files remaining. The hypothesis
is that this prevents large-matter context overflow and post-compaction reread
loops while leaving ordinary small matters unchanged.

Generality: the code keys only on live context fill, tool names, file paths, and
declared deliverables. It contains no task-specific facts, party names, or
criteria text.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from harness.agent_loop import _log_tool, _log_turn

from agents.matter_audit_allwork import Harness as FrontierHarness


LAB_BENCH_ROOT = Path(__file__).resolve().parents[1]
MEASURED_CTX_PATH = Path(
    os.getenv("LAB_MEASURED_CTX_PATH")
    or LAB_BENCH_ROOT / "proposer-scripts" / "measured_ctx.json"
)


def _positive_int(value: object) -> int | None:
    try:
        parsed = int(str(value))
    except Exception:  # noqa: BLE001
        return None
    return parsed if parsed > 0 else None


def _load_measured_ctx() -> int | None:
    if not MEASURED_CTX_PATH.exists():
        return None
    try:
        data = json.loads(MEASURED_CTX_PATH.read_text())
    except Exception:  # noqa: BLE001
        return None
    if isinstance(data, dict):
        for key in ("measured_ctx", "effective_ctx", "max_accepted_prompt_tokens"):
            parsed = _positive_int(data.get(key))
            if parsed:
                return parsed
    return _positive_int(data)


def _resolve_model_ctx() -> tuple[int, str]:
    env_ctx = _positive_int(os.getenv("LAB_MODEL_CTX"))
    if env_ctx:
        return env_ctx, "LAB_MODEL_CTX"
    measured = _load_measured_ctx()
    if measured:
        return measured, str(MEASURED_CTX_PATH)
    return 0, "UNMEASURED"


MODEL_CTX, MODEL_CTX_SOURCE = _resolve_model_ctx()
EXPECTED_DELIVERABLE_TOKENS = int(os.getenv("SIZEGATED_EXPECTED_DELIVERABLE_TOKENS") or "4000")
RESERVE_TOKENS = max(15000, int(1.5 * EXPECTED_DELIVERABLE_TOKENS))
USABLE_CONTEXT = max(1, MODEL_CTX - RESERVE_TOKENS)
SOFT_FILL = 0.40
HARD_FILL = 0.75
MAX_COMPACTIONS = 4
MAX_DOC_FINDINGS = 24
MAX_FINDING_CHARS = 900
MAX_CONCLUSION_CHARS = 1200
TOKEN_ESTIMATE_CHARS_PER_TOKEN = float(os.getenv("SIZEGATED_CHARS_PER_TOKEN") or "5.5")
TOKEN_ESTIMATE_FIXED_OVERHEAD = int(os.getenv("SIZEGATED_TOKEN_FIXED_OVERHEAD") or "2000")


@dataclass
class CompactState:
    count: int = 0
    files_read: list[str] = field(default_factory=list)
    findings: dict[str, str] = field(default_factory=dict)
    last_input_tokens: int = 0
    last_output_tokens: int = 0
    last_hidden_completion_tokens: int = 0
    last_prompt_message_count: int = 0
    carry_completion_tokens: bool = False
    cap_directive_sent: bool = False
    fail_fast_reason: str | None = None
    blocked_rereads: list[str] = field(default_factory=list)


def _toks(text: str) -> int:
    return max(1, int(len(text) / TOKEN_ESTIMATE_CHARS_PER_TOKEN))


def _message_text(message: dict) -> str:
    parts: list[str] = []
    content = message.get("content")
    if isinstance(content, str):
        parts.append(content)
    for tc in message.get("tool_calls") or []:
        if isinstance(tc, dict):
            fn = tc.get("function")
            if isinstance(fn, dict):
                parts.append(str(fn.get("name") or ""))
                args = fn.get("arguments")
                if isinstance(args, str):
                    parts.append(args)
    return "\n".join(parts)


def _messages_tokens(messages: list[dict]) -> int:
    return TOKEN_ESTIMATE_FIXED_OVERHEAD + sum(
        _toks(json.dumps(m, ensure_ascii=False, default=str)) for m in messages
    )


def _messages_delta_tokens(messages: list[dict]) -> int:
    return sum(_toks(json.dumps(m, ensure_ascii=False, default=str)) for m in messages)


def _visible_assistant_completion_tokens(message: dict) -> int:
    """Estimate assistant tokens already represented in the next prompt.

    DeepSeek direct usage reports hidden reasoning inside completion tokens.
    Visible assistant text/tool-call JSON is also appended to the transcript and
    therefore already counted by the next prompt delta; only the hidden portion
    needs to be carried forward when reconciling provider prompt accounting.
    """
    if not isinstance(message, dict):
        return 0
    if message.get("role") != "assistant":
        return 0
    return _messages_delta_tokens([message])


def _hidden_completion_tokens(response) -> int:
    output_tokens = int(getattr(response, "output_tokens", 0) or 0)
    visible_tokens = _visible_assistant_completion_tokens(getattr(response, "message", {}) or {})
    return max(0, output_tokens - visible_tokens)


def _ctx_sidecar_path(transcript_path: str | None) -> Path | None:
    if not transcript_path:
        return None
    path = Path(transcript_path)
    return path.with_name(f"{path.stem}.ctx.jsonl")


def _log_ctx_event(ctx_file, event: dict) -> None:
    if not ctx_file:
        return
    ctx_file.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
    ctx_file.flush()


def _parse_tool_path(arguments) -> str | None:
    if isinstance(arguments, dict):
        parsed = arguments
    elif isinstance(arguments, str):
        try:
            parsed = json.loads(arguments)
        except Exception:  # noqa: BLE001
            return None
    else:
        return None
    for key in ("file_path", "path", "filename", "file"):
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _normalize_doc_path(path: str) -> str:
    path = (path or "").strip()
    for marker in ("/workspace/documents/", "/documents/"):
        if marker in path:
            return path.split(marker, 1)[1].lstrip("/")
    for prefix in ("$WORKSPACE_DIR/documents/", "/workspace/"):
        if path.startswith(prefix):
            return path[len(prefix) :].lstrip("/")
    return path.lstrip("./")


def _clean_excerpt(text: str, limit: int = MAX_FINDING_CHARS) -> str:
    text = " ".join((text or "").replace("\x00", " ").split())
    if len(text) <= limit:
        return text
    return text[: limit - 20].rstrip() + " ... [truncated]"


def _extract_recent_assistant_notes(messages: list[dict], limit: int = 3) -> list[str]:
    notes: list[str] = []
    for m in reversed(messages):
        if not (isinstance(m, dict) and m.get("role") == "assistant"):
            continue
        text = m.get("content")
        if not isinstance(text, str) or not text.strip():
            continue
        notes.append(_clean_excerpt(text, MAX_CONCLUSION_CHARS))
        if len(notes) >= limit:
            break
    return list(reversed(notes))


def _discover_documents(tool_executor) -> list[str]:
    try:
        docs_dir = Path(tool_executor.sandbox.documents_dir)
    except Exception:  # noqa: BLE001
        return []
    if not docs_dir.exists():
        return []
    out: list[str] = []
    for p in docs_dir.rglob("*"):
        if p.is_file():
            try:
                out.append(str(p.relative_to(docs_dir)))
            except ValueError:
                out.append(p.name)
    return sorted(out)


def _coverage_complete(tool_executor, files_read: list[str]) -> bool:
    try:
        metrics = tool_executor.get_metrics()
        total = int(metrics.get("total_documents") or 0)
        read = int(metrics.get("documents_read") or 0)
        if total > 0:
            return read >= total
    except Exception:  # noqa: BLE001
        pass
    docs = _discover_documents(tool_executor)
    if not docs:
        return False
    read_names = {Path(f).name for f in files_read}
    return all(Path(d).name in read_names for d in docs)


def _render_bridge(
    *,
    task: str,
    state: CompactState,
    messages: list[dict],
    tool_executor,
) -> str:
    docs = _discover_documents(tool_executor)
    read_set = set(state.files_read)
    read_basenames = {Path(f).name for f in state.files_read}
    remaining = [d for d in docs if d not in read_set and Path(d).name not in read_basenames]
    findings_items = list(state.findings.items())[-MAX_DOC_FINDINGS:]
    findings = "\n".join(
        f"- {path}: {excerpt or '[read completed; no extractable text retained]'}"
        for path, excerpt in findings_items
    ) or "- No document findings retained yet."
    recent = "\n".join(f"- {n}" for n in _extract_recent_assistant_notes(messages)) or "- None retained."
    files_read = "\n".join(f"- {f}" for f in state.files_read) or "- None."
    files_remaining = "\n".join(f"- {f}" for f in remaining) or "- None detected."
    return f"""BRIDGE

This is the authoritative compacted state for the matter. Prior raw read history
has been removed to preserve context. Do not reread files listed under FILES
READ unless a later targeted verification specifically requires it.

## TASK
{_clean_excerpt(task, 1800)}

## FACT LEDGER
No independent legal facts are asserted by the harness compactor. Use the
source-grounded document findings below and the original source documents for
any final cited statement.

## PER-DOCUMENT FINDINGS
{findings}

## PROVISIONAL CONCLUSIONS
{recent}

## OPEN QUESTIONS
No carried open question authorizes broad continued review. At the next
compaction, any carried question must be explicitly resolved,
unresolvable-from-sources, or dropped.

## FILES READ (authoritative; do not re-read)
{files_read}

## FILES REMAINING
{files_remaining}

## NEXT WORK
Continue from this compacted state. Prefer targeted verification and deliverable
production over broad rereading.
"""


def _draft_now_directive() -> str:
    return (
        "COMPACTION CAP REACHED. Source coverage appears complete. Do not start "
        "another broad review pass. Draft or finalize the requested deliverable "
        "now, using targeted verification only if strictly necessary."
    )


class Harness(FrontierHarness):
    """Frontier harness plus live-size-gated BRIDGE compaction."""

    def __init__(self) -> None:
        super().__init__()
        self._compact = CompactState()

    def _reset_compaction(self) -> None:
        self._compact = CompactState()

    def _update_read_state(self, tc, result: str) -> bool:
        if getattr(tc, "name", None) != "read":
            return False
        if isinstance(result, str) and result.strip().upper().startswith("ERROR"):
            return False
        path = _parse_tool_path(getattr(tc, "arguments", None))
        if not path:
            return False
        path = _normalize_doc_path(path)
        if path not in self._compact.files_read:
            self._compact.files_read.append(path)
        self._compact.findings[path] = _clean_excerpt(result or "")
        return True

    def _estimate_context_tokens(self, messages: list[dict]) -> tuple[int, int, str]:
        raw = _messages_tokens(messages)
        if (
            self._compact.last_input_tokens > 0
            and self._compact.last_prompt_message_count > 0
            and len(messages) >= self._compact.last_prompt_message_count
        ):
            new_messages = messages[self._compact.last_prompt_message_count :]
            delta = _messages_delta_tokens(new_messages)
            carry = self._compact.last_hidden_completion_tokens if self._compact.carry_completion_tokens else 0
            mode = "router_incremental_plus_hidden_completion" if carry else "router_incremental"
            return self._compact.last_input_tokens + carry + delta, raw, mode
        return raw, raw, "serialized_full"

    def _blocked_reread_result(self, tc) -> str | None:
        if getattr(tc, "name", None) != "read":
            return None
        path = _parse_tool_path(getattr(tc, "arguments", None))
        if not path:
            return None
        key = _normalize_doc_path(path)
        read_keys = {_normalize_doc_path(p) for p in self._compact.files_read}
        if key not in read_keys:
            return None
        if key not in self._compact.blocked_rereads:
            self._compact.blocked_rereads.append(key)
        finding = self._compact.findings.get(key) or "[ledger excerpt unavailable]"
        return (
            "READ_BLOCKED_ALREADY_LEDGERED\n"
            f"File: {key}\n"
            "Reason: this file is already listed in the authoritative FILES "
            "READ ledger. Do not re-read it. Use the retained ledger excerpt "
            "below and only use targeted grep/bash queries for a specific "
            "missing pinpoint fact.\n"
            f"Retained ledger excerpt: {finding}"
        )

    def _compaction_decision(self, messages: list[dict], semantic_boundary: bool) -> tuple[bool, str, int, float]:
        tokens, _, _ = self._estimate_context_tokens(messages)
        fill = tokens / USABLE_CONTEXT
        imminent = tokens + RESERVE_TOKENS >= MODEL_CTX
        if fill >= HARD_FILL:
            return True, f"hard_fill_{fill:.2f}", tokens, fill
        if imminent:
            return True, "imminent_overflow", tokens, fill
        if fill >= SOFT_FILL and semantic_boundary:
            return True, f"soft_boundary_{fill:.2f}", tokens, fill
        return False, f"no_fire_{fill:.2f}", tokens, fill

    def _maybe_compact(
        self,
        *,
        messages: list[dict],
        adapter,
        user_prompt: str,
        tool_executor,
        semantic_boundary: bool,
        transcript_file,
        turn_count: int,
    ) -> tuple[list[dict], bool]:
        fire, reason, tokens, fill = self._compaction_decision(messages, semantic_boundary)
        if not fire:
            return messages, False

        if self._compact.count >= MAX_COMPACTIONS:
            if _coverage_complete(tool_executor, self._compact.files_read):
                if not self._compact.cap_directive_sent:
                    self._compact.cap_directive_sent = True
                    return messages + [adapter.make_user_message(_draft_now_directive())], False
                return messages, False
            self._compact.fail_fast_reason = (
                f"compaction_cap_reached_without_complete_coverage "
                f"count={self._compact.count} live_tokens={tokens}"
            )
            return messages, False

        bridge = _render_bridge(
            task=user_prompt,
            state=self._compact,
            messages=messages,
            tool_executor=tool_executor,
        )
        self._compact.count += 1
        compacted = [messages[0], messages[1], adapter.make_user_message(bridge)]
        self._compact.last_input_tokens = 0
        self._compact.last_output_tokens = 0
        self._compact.last_hidden_completion_tokens = 0
        self._compact.last_prompt_message_count = 0
        event = {
            "turn": turn_count,
            "role": "harness",
            "event": "sizegated_compaction",
            "reason": reason,
            "compaction_count": self._compact.count,
            "live_tokens_estimate": tokens,
            "fill": round(fill, 4),
            "files_read_count": len(self._compact.files_read),
        }
        print(
            "  [sizegated_compaction] "
            f"compaction {self._compact.count}/{MAX_COMPACTIONS} reason={reason} "
            f"tokens~{tokens:,} files_read={len(self._compact.files_read)}"
        )
        if transcript_file:
            transcript_file.write(json.dumps(event) + "\n")
            transcript_file.flush()
        return compacted, True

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
        if MODEL_CTX <= 0:
            raise ValueError(
                "sizegated_compaction requires measured context provenance: "
                "set LAB_MODEL_CTX or run proposer-scripts/measure_v4_context.py "
                f"to write {MEASURED_CTX_PATH}"
            )

        output_dir = Path(tool_executor.output_dir)
        self._delivery_nudges = 0
        self._reset_compaction()
        adapter_model = str(getattr(adapter, "model", ""))
        self._compact.carry_completion_tokens = (
            "/" not in adapter_model and adapter_model.startswith("deepseek-")
        )

        messages = [
            adapter.make_system_message(system_prompt),
            adapter.make_user_message(user_prompt),
        ]
        total_input_tokens = total_output_tokens = turn_count = 0
        start_time = time.time()
        context_overflow = False
        response = None
        semantic_boundary = False

        transcript_file = None
        ctx_file = None
        if transcript_path:
            Path(transcript_path).parent.mkdir(parents=True, exist_ok=True)
            transcript_file = open(transcript_path, "w")
            sidecar = _ctx_sidecar_path(transcript_path)
            if sidecar:
                ctx_file = open(sidecar, "w")
                _log_ctx_event(
                    ctx_file,
                    {
                        "event": "ctx_config",
                        "model_ctx": MODEL_CTX,
                        "model_ctx_source": MODEL_CTX_SOURCE,
                        "reserve_tokens": RESERVE_TOKENS,
                        "usable_context": USABLE_CONTEXT,
                        "soft_fill": SOFT_FILL,
                        "hard_fill": HARD_FILL,
                        "token_estimate_chars_per_token": TOKEN_ESTIMATE_CHARS_PER_TOKEN,
                        "token_estimate_fixed_overhead": TOKEN_ESTIMATE_FIXED_OVERHEAD,
                        "carry_completion_tokens": self._compact.carry_completion_tokens,
                    },
                )
        try:
            for turn in range(max_turns):
                turn_count = turn + 1

                self._repair_message_history(messages, adapter)
                pre_compact_est_tokens, pre_compact_raw_tokens, pre_compact_estimator = (
                    self._estimate_context_tokens(messages)
                )
                messages, did_compact = self._maybe_compact(
                    messages=messages,
                    adapter=adapter,
                    user_prompt=user_prompt,
                    tool_executor=tool_executor,
                    semantic_boundary=semantic_boundary,
                    transcript_file=transcript_file,
                    turn_count=turn_count,
                )
                semantic_boundary = False
                if self._compact.fail_fast_reason:
                    print(f"  [sizegated_compaction] fail-fast: {self._compact.fail_fast_reason}")
                    break

                turn_messages = self._maybe_add_breaker(messages, adapter, output_dir)
                est_ctx_tokens, raw_ctx_tokens, estimator_mode = self._estimate_context_tokens(
                    turn_messages
                )
                fill = est_ctx_tokens / USABLE_CONTEXT
                try:
                    response = adapter.chat(turn_messages, tools)
                except Exception as e:  # noqa: BLE001
                    err_msg = str(e)
                    if "prompt is too long" in err_msg or "context_length_exceeded" in err_msg:
                        context_overflow = True
                        _log_ctx_event(
                            ctx_file,
                            {
                                "event": "turn_context",
                                "turn": turn_count,
                                "est_ctx_tokens": est_ctx_tokens,
                                "router_prompt_tokens": None,
                                "fill": round(fill, 6),
                                "pre_compact_est_tokens": pre_compact_est_tokens,
                                "pre_compact_raw_tokens": pre_compact_raw_tokens,
                                "pre_compact_estimator": pre_compact_estimator,
                                "raw_ctx_tokens": raw_ctx_tokens,
                                "estimator_mode": estimator_mode,
                                "did_compact": did_compact,
                                "context_overflow": True,
                                "error": err_msg,
                            },
                        )
                        print(f"Context window exceeded on turn {turn_count}: {err_msg}")
                        break
                    raise

                self._compact.last_input_tokens = int(getattr(response, "input_tokens", 0) or 0)
                self._compact.last_output_tokens = int(getattr(response, "output_tokens", 0) or 0)
                self._compact.last_hidden_completion_tokens = _hidden_completion_tokens(response)
                self._compact.last_prompt_message_count = len(messages)
                router_prompt_tokens = self._compact.last_input_tokens or None
                estimator_error = None
                estimator_error_gt_15pct = None
                if router_prompt_tokens:
                    estimator_error = abs(est_ctx_tokens - router_prompt_tokens) / max(1, router_prompt_tokens)
                    estimator_error_gt_15pct = estimator_error > 0.15
                _log_ctx_event(
                    ctx_file,
                    {
                        "event": "turn_context",
                        "turn": turn_count,
                        "est_ctx_tokens": est_ctx_tokens,
                        "router_prompt_tokens": router_prompt_tokens,
                        "fill": round(fill, 6),
                        "pre_compact_est_tokens": pre_compact_est_tokens,
                        "pre_compact_raw_tokens": pre_compact_raw_tokens,
                        "pre_compact_estimator": pre_compact_estimator,
                        "raw_ctx_tokens": raw_ctx_tokens,
                        "estimator_mode": estimator_mode,
                        "did_compact": did_compact,
                        "estimator_error": (
                            round(estimator_error, 6) if estimator_error is not None else None
                        ),
                        "estimator_error_gt_15pct": estimator_error_gt_15pct,
                    },
                )
                messages.append(response.message)
                total_input_tokens += response.input_tokens
                total_output_tokens += response.output_tokens
                if transcript_file:
                    _log_turn(transcript_file, turn_count, "assistant", response)

                if not response.tool_calls:
                    if self._on_finish_attempt(messages, adapter, output_dir):
                        continue
                    break

                tool_results = []
                turn_had_read_boundary = False
                for tc in response.tool_calls:
                    result = self._blocked_reread_result(tc)
                    executed_tool = result is None
                    if result is None:
                        result = tool_executor.execute(tc.name, tc.arguments)
                    if self._matter_corrected and tc.name in ("write", "edit"):
                        self._writes_since_correction += 1
                    if executed_tool and self._update_read_state(tc, result):
                        turn_had_read_boundary = True
                    if transcript_file:
                        _log_tool(transcript_file, turn_count, tc.name, tc.arguments, result)
                    tool_results.append((tc, result))

                messages.extend(
                    adapter.make_tool_result_messages([(tc.id, result) for tc, result in tool_results])
                )
                semantic_boundary = turn_had_read_boundary or did_compact
        finally:
            if transcript_file:
                transcript_file.close()
            if ctx_file:
                ctx_file.close()

        return {
            "messages": messages,
            "turn_count": turn_count,
            "input_tokens": total_input_tokens,
            "output_tokens": total_output_tokens,
            "wall_clock_seconds": round(time.time() - start_time, 2),
            "finished_cleanly": (
                not context_overflow
                and not self._compact.fail_fast_reason
                and (not response.tool_calls if turn_count > 0 and response is not None else False)
            ),
            "context_overflow": context_overflow,
            "tool_metrics": tool_executor.get_metrics(),
            "finish_summary": {
                "sizegated_compactions": self._compact.count,
                "sizegated_files_read": len(self._compact.files_read),
                "sizegated_blocked_rereads": len(self._compact.blocked_rereads),
                "sizegated_fail_fast": self._compact.fail_fast_reason,
            },
        }
