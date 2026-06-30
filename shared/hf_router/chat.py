"""Benchmark-neutral HF router Chat Completions client."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx
import openai

from hf_router.config import HF_ROUTER_BASE_URL, billing_headers, resolve_hf_token
from hf_router.providers import provider_order
from hf_router.retry import backoff_seconds, is_retryable_exception

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatToolCall:
    """A reconstructed OpenAI chat-completions tool call."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ChatResult:
    """One streamed HF router chat-completions result."""

    message: dict
    tool_calls: list[ChatToolCall]
    text: str
    input_tokens: int
    output_tokens: int


class HFRouterChatClient:
    """Streaming Chat Completions client with HF provider failover.

    This class owns transport robustness only. It does not repair tool-call JSON,
    rewrite messages, run benchmark tools, or import benchmark-specific types.
    """

    def __init__(
        self,
        model: str,
        temperature: float = 0.0,
        reasoning_effort: str | None = None,
        *,
        bill_to: str | None = None,
        api_key: str | None = None,
        base_url: str = HF_ROUTER_BASE_URL,
        max_tokens: int = 16384,
        thinking: bool = False,
        providers: list[str] | None = None,
        attempts_per_provider: int = 2,
        request_timeout: float = 900.0,
    ) -> None:
        """Initialize the HF router client.

        Args:
            model: HF model id, optionally provider-pinned as ``model:provider``.
            temperature: Sampling temperature.
            reasoning_effort: Optional thinking depth when ``thinking`` is enabled.
            bill_to: Optional HF org for ``X-HF-Bill-To``.
            api_key: Optional HF token. Defaults to ``HF_TOKEN``.
            base_url: OpenAI-compatible HF router base URL.
            max_tokens: Max output tokens per turn.
            thinking: Whether to send DeepSeek-style thinking controls.
            providers: Optional explicit provider failover order.
            attempts_per_provider: Attempts before rotating provider.
            request_timeout: OpenAI client request timeout.
        """
        key = resolve_hf_token(api_key)
        # Built-in SDK retries are disabled; we retry explicitly so each 504 or
        # stream drop re-issues a fresh streamed request under our failover policy.
        self.client = openai.OpenAI(
            base_url=base_url,
            api_key=key,
            timeout=request_timeout,
            max_retries=0,
        )
        self.base_model, self.providers = provider_order(model, key, providers=providers)
        self.temperature = temperature
        self.reasoning_effort = reasoning_effort
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.attempts_per_provider = attempts_per_provider
        self.extra_headers = billing_headers(bill_to)
        self.provider_idx = 0

    def current_model(self) -> str:
        """Current provider-pinned model string."""
        return f"{self.base_model}:{self.providers[self.provider_idx]}"

    def chat(self, messages: list[dict], tools: list[dict]) -> ChatResult:
        """Stream a completion, retrying transient errors and failing over providers."""
        last_err: Exception | None = None
        for _ in range(len(self.providers)):
            model = self.current_model()
            for attempt in range(self.attempts_per_provider):
                try:
                    return self._chat_once(model, messages, tools)
                except (openai.OpenAIError, httpx.HTTPError) as exc:
                    if not is_retryable_exception(exc):
                        raise
                    last_err = exc
                backoff = backoff_seconds(attempt)
                logger.warning(
                    "HF router transient error on provider %s (attempt %s/%s): %s; "
                    "retrying in %.0fs",
                    self.providers[self.provider_idx],
                    attempt + 1,
                    self.attempts_per_provider,
                    type(last_err).__name__,
                    backoff,
                )
                time.sleep(backoff)
            self._rotate_provider(type(last_err).__name__ if last_err else "unknown")
        raise RuntimeError(
            f"HF router request failed across all providers {self.providers}: {last_err}"
        ) from last_err

    def _rotate_provider(self, reason: str) -> None:
        """Advance to the next provider, preserving sticky healthy-provider behavior."""
        prev = self.providers[self.provider_idx]
        self.provider_idx = (self.provider_idx + 1) % len(self.providers)
        logger.warning(
            "HF router provider %s failing (%s); switching to %s",
            prev,
            reason,
            self.providers[self.provider_idx],
        )

    def _chat_once(self, model: str, messages: list[dict], tools: list[dict]) -> ChatResult:
        """Run one streamed Chat Completions request."""
        kwargs: dict = {
            "model": model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.thinking:
            extra_body: dict = {"thinking": {"type": "enabled"}}
            if self.reasoning_effort:
                extra_body["reasoning_effort"] = self.reasoning_effort
            kwargs["extra_body"] = extra_body
        if self.extra_headers:
            kwargs["extra_headers"] = self.extra_headers

        content_parts: list[str] = []
        tool_acc: dict[int, dict[str, str | None]] = {}
        input_tokens = 0
        output_tokens = 0

        for chunk in self.client.chat.completions.create(**kwargs):
            if chunk.usage:
                input_tokens = chunk.usage.prompt_tokens or input_tokens
                output_tokens = chunk.usage.completion_tokens or output_tokens
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if getattr(delta, "content", None):
                content_parts.append(delta.content)
            for tcd in getattr(delta, "tool_calls", None) or []:
                slot = tool_acc.setdefault(
                    tcd.index,
                    {"id": None, "name": None, "args": ""},
                )
                if tcd.id:
                    slot["id"] = tcd.id
                if tcd.function and tcd.function.name:
                    slot["name"] = tcd.function.name
                if tcd.function and tcd.function.arguments:
                    slot["args"] = f"{slot['args']}{tcd.function.arguments}"

        text = "".join(content_parts)
        ordered = [tool_acc[i] for i in sorted(tool_acc)]
        tool_calls = [
            ChatToolCall(
                id=str(slot["id"] or ""),
                name=str(slot["name"] or ""),
                arguments=str(slot["args"] or "{}"),
            )
            for slot in ordered
        ]

        assistant_msg: dict = {"role": "assistant", "content": text}
        if ordered:
            assistant_msg["tool_calls"] = [
                {
                    "id": str(slot["id"] or ""),
                    "type": "function",
                    "function": {
                        "name": str(slot["name"] or ""),
                        "arguments": str(slot["args"] or "{}"),
                    },
                }
                for slot in ordered
            ]

        return ChatResult(
            message=assistant_msg,
            tool_calls=tool_calls,
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
