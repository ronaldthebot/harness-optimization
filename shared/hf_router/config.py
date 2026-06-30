"""Configuration helpers for Hugging Face Inference Providers."""

from __future__ import annotations

import os

HF_ROUTER_BASE_URL = "https://router.huggingface.co/v1"


def parse_model_provider(model: str) -> tuple[str, str | None]:
    """Split an HF model id from an optional provider pin.

    Args:
        model: Model id, optionally suffixed as ``model:provider``.

    Returns:
        The base model id and provider pin.
    """
    if ":" not in model:
        return model, None
    base_model, provider = model.split(":", 1)
    return base_model, provider or None


def resolve_hf_token(api_key: str | None = None) -> str:
    """Resolve the HF token from an explicit value or ``HF_TOKEN``."""
    key = api_key or os.getenv("HF_TOKEN")
    if not key:
        raise ValueError(
            "HF token required: set HF_TOKEN (fine-grained, 'Make calls to "
            "Inference Providers') or pass api_key=."
        )
    return key


def resolve_bill_to(bill_to: str | None = None) -> str | None:
    """Resolve optional HF organization billing target."""
    return bill_to or os.getenv("HF_BILL_TO")


def env_providers() -> list[str]:
    """Provider failover order from ``HF_PROVIDERS``."""
    return [p.strip() for p in os.getenv("HF_PROVIDERS", "").split(",") if p.strip()]


def billing_headers(bill_to: str | None = None) -> dict[str, str] | None:
    """Build request headers for optional organization billing."""
    resolved = resolve_bill_to(bill_to)
    return {"X-HF-Bill-To": resolved} if resolved else None
