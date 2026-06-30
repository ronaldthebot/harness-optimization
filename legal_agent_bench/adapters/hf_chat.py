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

import _shared  # noqa: F401  -- puts repo-root shared helpers on sys.path
import _vendor  # noqa: F401  -- puts vendored harvey-labs on sys.path
from hf_router import HF_ROUTER_BASE_URL, HFRouterChatClient
from harness.adapters.base import ModelAdapter, ModelResponse, ToolCall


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
        self.router = HFRouterChatClient(
            model=model,
            temperature=temperature,
            reasoning_effort=reasoning_effort,
            bill_to=bill_to,
            api_key=api_key,
            base_url=base_url,
            max_tokens=max_tokens,
            thinking=thinking,
            providers=providers,
            attempts_per_provider=attempts_per_provider,
            request_timeout=request_timeout,
        )
        # Public-ish fields kept for compatibility with diagnostics/tests that
        # inspected the old adapter directly.
        self.client = self.router.client
        self.base_model = self.router.base_model
        self.providers = self.router.providers

    def _current_model(self) -> str:
        return self.router.current_model()

    def chat(self, messages: list[dict], tools: list[dict]) -> ModelResponse:
        """Stream a completion, retrying transient errors and failing over providers.

        Each provider gets ``attempts_per_provider`` tries (with backoff); if it keeps
        erroring we rotate to the next provider and stay there for later calls. We cycle
        through every provider once before giving up, so a single degraded provider can't
        sink the run while others are healthy.
        """
        result = self.router.chat(messages, [self._translate_tool(t) for t in tools])
        return ModelResponse(
            message=result.message,
            tool_calls=[
                ToolCall(id=tc.id, name=tc.name, arguments=tc.arguments)
                for tc in result.tool_calls
            ],
            text=result.text,
            input_tokens=result.input_tokens,
            output_tokens=result.output_tokens,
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
