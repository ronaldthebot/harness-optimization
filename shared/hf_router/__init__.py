"""Reusable Hugging Face router transport helpers.

This package intentionally contains only pre-optimization provider plumbing:
streaming Chat Completions, provider discovery/failover, billing headers, retry
classification, and provider probing. Benchmark-specific harness logic and any
meta-harness-discovered mechanisms stay outside this package.
"""

from hf_router.chat import ChatResult, ChatToolCall, HFRouterChatClient
from hf_router.config import HF_ROUTER_BASE_URL, billing_headers, parse_model_provider
from hf_router.providers import provider_order, router_providers
from hf_router.proxy import start_usage_proxy, summarize_usage
from hf_router.retry import backoff_seconds, is_retryable_exception, is_transient_log

__all__ = [
    "HF_ROUTER_BASE_URL",
    "ChatResult",
    "ChatToolCall",
    "HFRouterChatClient",
    "backoff_seconds",
    "billing_headers",
    "is_retryable_exception",
    "is_transient_log",
    "parse_model_provider",
    "provider_order",
    "router_providers",
    "start_usage_proxy",
    "summarize_usage",
]
