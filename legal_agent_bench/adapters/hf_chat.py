"""Hugging Face Inference Providers adapter (OpenAI Chat Completions).

LAB's stock ``OpenAIAdapter`` uses the *Responses* API, which the Hugging Face
router does not speak. This adapter targets the router's OpenAI-compatible
*Chat Completions* endpoint (``https://router.huggingface.co/v1``) so we can run
open-weight models such as ``deepseek-ai/DeepSeek-V4-Pro`` with native tool
calling, billing usage to a Hugging Face organization via ``X-HF-Bill-To``.

The agent loop owns the running message list; this adapter produces and consumes
plain OpenAI chat-format dicts, so each turn re-sends the full history (the
endpoint is stateless).
"""

from __future__ import annotations

import functools
import os
import time

import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
import httpx
import openai
from harness.adapters.base import ModelAdapter, ModelResponse, ToolCall

HF_ROUTER_BASE_URL = "https://router.huggingface.co/v1"


@functools.lru_cache(maxsize=64)
def _router_providers(base_model: str, token: str) -> tuple[str, ...]:
    """Providers serving ``base_model`` on the HF router, best-effort and cached.

    Used to build a model-appropriate failover order for *any* open-weight model
    (not just DeepSeek). Returns ``()`` if the lookup fails (offline / unknown id),
    in which case the caller falls back to the pinned provider.
    """
    try:
        r = httpx.get(
            f"{HF_ROUTER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        r.raise_for_status()
        for m in r.json()["data"]:
            if m["id"] == base_model:
                provs = m.get("providers") or []
                return tuple(p["provider"] if isinstance(p, dict) else p for p in provs)
    except (httpx.HTTPError, KeyError, ValueError):
        pass
    return ()

# Transient failures worth retrying (gateway 504s on long generations, provider
# 5xx/429, dropped/incomplete streamed connections, client-side timeouts). The
# router occasionally closes a streamed response mid-body, which surfaces as a
# raw httpx error rather than an openai exception.
_RETRYABLE = (
    openai.APITimeoutError,
    openai.APIConnectionError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ReadTimeout,
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ProtocolError,
)


class HFChatAdapter(ModelAdapter):
    """Chat-Completions adapter for the Hugging Face Inference Providers router.

    Args:
        model: HF model id, optionally provider-pinned (e.g.
            ``"deepseek-ai/DeepSeek-V4-Pro"`` or ``"...:deepinfra"``).
        temperature: Sampling temperature.
        reasoning_effort: Optional thinking depth; only sent when ``thinking``
            is enabled (forwarded via ``extra_body``).
        bill_to: Hugging Face org to bill (sent as ``X-HF-Bill-To``). Defaults
            to ``$HF_BILL_TO``.
        api_key: HF token. Defaults to ``$HF_TOKEN``.
        max_tokens: Max output tokens per turn.
        thinking: Enable DeepSeek thinking mode.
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
        super().__init__(model, temperature, reasoning_effort)
        key = api_key or os.environ.get("HF_TOKEN")
        if not key:
            raise ValueError(
                "HF token required: set HF_TOKEN (fine-grained, 'Make calls to "
                "Inference Providers') or pass api_key=."
            )
        # Build-in retries are disabled; we retry explicitly so a 504 re-issues
        # a fresh streamed request rather than replaying a buffered one.
        self.client = openai.OpenAI(
            base_url=base_url, api_key=key, timeout=request_timeout, max_retries=0
        )
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.attempts_per_provider = attempts_per_provider
        self.bill_to = bill_to or os.environ.get("HF_BILL_TO")
        self._extra_headers = {"X-HF-Bill-To": self.bill_to} if self.bill_to else None

        # Provider failover: base model id + an ordered list of providers to rotate
        # through. Priority: explicit arg > $HF_PROVIDERS > a `model:provider` pin kept
        # first then the model's other router providers > the router providers > the pin.
        self.base_model, pinned = (model.split(":", 1) + [None])[:2]
        env_list = [p.strip() for p in os.environ.get("HF_PROVIDERS", "").split(",") if p.strip()]
        if providers:
            order = list(providers)
        elif env_list:
            order = env_list
        else:
            fetched = list(_router_providers(self.base_model, key))
            if pinned:
                order = [pinned] + [p for p in fetched if p != pinned]
            else:
                order = fetched or ([pinned] if pinned else [])
        if not order:
            raise ValueError(
                f"No inference providers resolved for {self.base_model!r}. Pin one as "
                f"'model:provider', set $HF_PROVIDERS, or check the model id."
            )
        self.providers = order
        self._provider_idx = 0  # sticky: stays on the last healthy provider across calls

    def _current_model(self) -> str:
        return f"{self.base_model}:{self.providers[self._provider_idx]}"

    def _rotate_provider(self, reason: str) -> None:
        """Advance to the next provider (wrapping) and log why."""
        prev = self.providers[self._provider_idx]
        self._provider_idx = (self._provider_idx + 1) % len(self.providers)
        print(
            f"  [hf_chat] provider '{prev}' failing ({reason}); "
            f"switching to '{self.providers[self._provider_idx]}'"
        )

    def chat(self, messages: list[dict], tools: list[dict]) -> ModelResponse:
        """Stream a completion, retrying transient errors and failing over providers.

        Each provider gets ``attempts_per_provider`` tries (with backoff); if it keeps
        erroring we rotate to the next provider and stay there for later calls. We cycle
        through every provider once before giving up, so a single degraded provider can't
        sink the run while others are healthy.
        """
        last_err: Exception | None = None
        for _ in range(len(self.providers)):
            model = self._current_model()
            for attempt in range(self.attempts_per_provider):
                try:
                    return self._chat_once(model, messages, tools)
                except _RETRYABLE as e:
                    last_err = e
                except openai.APIStatusError as e:
                    # Retry gateway/server errors (502/503/504), 500s, and rate limits.
                    if e.status_code and (e.status_code >= 500 or e.status_code == 429):
                        last_err = e
                    else:
                        raise
                except openai.APIError as e:
                    # Generic API error with no HTTP status — e.g. a bare "Internal server
                    # error" or a mid-stream error from a flaky provider. Treat as transient:
                    # retry, then fail over. (APITimeout/APIConnection/APIStatus are caught above.)
                    last_err = e
                backoff = min(2.0 * (2 ** attempt), 15.0)
                print(
                    f"  [hf_chat] transient error on '{self.providers[self._provider_idx]}' "
                    f"(attempt {attempt + 1}/{self.attempts_per_provider}): "
                    f"{type(last_err).__name__}; retrying in {backoff:.0f}s"
                )
                time.sleep(backoff)
            self._rotate_provider(type(last_err).__name__ if last_err else "unknown")
        raise RuntimeError(
            f"HF router request failed across all providers {self.providers}: {last_err}"
        ) from last_err

    def _chat_once(self, model: str, messages: list[dict], tools: list[dict]) -> ModelResponse:
        """One streamed chat completion. Streaming avoids gateway 504s on long gens."""
        kwargs: dict = dict(
            model=model,
            messages=messages,
            tools=[self._translate_tool(t) for t in tools],
            tool_choice="auto",
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            stream=True,
            stream_options={"include_usage": True},
        )
        if self.thinking:
            extra_body: dict = {"thinking": {"type": "enabled"}}
            if self.reasoning_effort:
                extra_body["reasoning_effort"] = self.reasoning_effort
            kwargs["extra_body"] = extra_body
        if self._extra_headers:
            kwargs["extra_headers"] = self._extra_headers

        content_parts: list[str] = []
        tool_acc: dict[int, dict] = {}
        input_tokens = output_tokens = 0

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
                slot = tool_acc.setdefault(tcd.index, {"id": None, "name": None, "args": ""})
                if tcd.id:
                    slot["id"] = tcd.id
                if tcd.function and tcd.function.name:
                    slot["name"] = tcd.function.name
                if tcd.function and tcd.function.arguments:
                    slot["args"] += tcd.function.arguments

        text = "".join(content_parts)
        ordered = [tool_acc[i] for i in sorted(tool_acc)]
        tool_calls = [
            ToolCall(id=s["id"] or "", name=s["name"] or "", arguments=s["args"] or "{}")
            for s in ordered
        ]

        assistant_msg: dict = {"role": "assistant", "content": text}
        if ordered:
            assistant_msg["tool_calls"] = [
                {
                    "id": s["id"] or "",
                    "type": "function",
                    "function": {"name": s["name"] or "", "arguments": s["args"] or "{}"},
                }
                for s in ordered
            ]

        return ModelResponse(
            message=assistant_msg,
            tool_calls=tool_calls,
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )

    def make_tool_result_messages(self, results: list[tuple[str, str]]) -> list[dict]:
        return [
            {"role": "tool", "tool_call_id": tool_call_id, "content": result}
            for tool_call_id, result in results
        ]

    def make_system_message(self, content: str) -> dict:
        return {"role": "system", "content": content}

    def make_user_message(self, content: str) -> dict:
        return {"role": "user", "content": content}

    @staticmethod
    def _translate_tool(tool: dict) -> dict:
        """Canonical LAB tool definition -> OpenAI Chat Completions tool."""
        return {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["parameters"],
            },
        }
