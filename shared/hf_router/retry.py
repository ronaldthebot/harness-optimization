"""Retry classification for Hugging Face router transport failures."""

from __future__ import annotations

import re

import httpx
import openai

# Transient process-output signatures used by external CLIs that hide SDK
# exceptions behind stdout/stderr text.
TRANSIENT_LOG_PATTERN = re.compile(
    r"Ran into this error|Service Unavailable|\b5\d\d\b|Overloaded|"
    r"Request failed|Too Many Requests|stream(?:ed)? response|stream drop|RemoteProtocolError|"
    r"APIConnectionError|APITimeoutError|ReadTimeout|\b429\b",
    re.IGNORECASE,
)

_RETRYABLE_EXCEPTIONS = (
    openai.APITimeoutError,
    openai.APIConnectionError,
    httpx.RemoteProtocolError,
    httpx.ReadError,
    httpx.ReadTimeout,
    httpx.ConnectError,
    httpx.ConnectTimeout,
    httpx.ProtocolError,
)


def is_retryable_exception(exc: Exception) -> bool:
    """Return whether an SDK/HTTP exception should be retried."""
    if isinstance(exc, _RETRYABLE_EXCEPTIONS):
        return True
    if isinstance(exc, openai.APIStatusError):
        return exc.status_code >= 500 or exc.status_code == 429
    # Bare APIError can represent provider 5xx or mid-stream failures without a
    # status code. The previous LAB adapter treated it as retryable.
    return isinstance(exc, openai.APIError)


def backoff_seconds(attempt: int, *, base: float = 2.0, cap: float = 15.0) -> float:
    """Exponential backoff for a zero-indexed attempt."""
    return min(base * (2**attempt), cap)


def is_transient_log(text: str) -> bool:
    """Detect transient HF-router failures in external CLI output."""
    return bool(TRANSIENT_LOG_PATTERN.search(text))
