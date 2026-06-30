"""Provider discovery and failover-order resolution for the HF router."""

from __future__ import annotations

import functools
import logging

import httpx

from hf_router.config import HF_ROUTER_BASE_URL, env_providers, parse_model_provider

logger = logging.getLogger(__name__)


@functools.lru_cache(maxsize=64)
def router_providers(base_model: str, token: str) -> tuple[str, ...]:
    """Return providers serving ``base_model`` on the HF router.

    Discovery is best-effort and cached. A lookup failure returns an empty tuple
    so callers can still use an explicit pin or env-provided order.
    """
    try:
        response = httpx.get(
            f"{HF_ROUTER_BASE_URL}/models",
            headers={"Authorization": f"Bearer {token}"},
            timeout=20,
        )
        response.raise_for_status()
        for model_info in response.json()["data"]:
            if model_info["id"] == base_model:
                providers = model_info["providers"]
                return tuple(
                    p["provider"] if isinstance(p, dict) else p
                    for p in providers
                )
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        logger.warning("HF provider discovery failed for %s: %s", base_model, exc)
    return ()


def provider_order(
    model: str,
    token: str,
    *,
    providers: list[str] | None = None,
) -> tuple[str, list[str]]:
    """Resolve the base model id and provider failover order.

    Priority matches the previous LAB adapter behavior:
    explicit argument > ``HF_PROVIDERS`` > router discovery with an optional
    ``model:provider`` pin kept first.
    """
    base_model, pinned = parse_model_provider(model)
    env_list = env_providers()
    if providers:
        order = list(providers)
    elif env_list:
        order = env_list
    else:
        fetched = list(router_providers(base_model, token))
        if pinned:
            order = [pinned] + [p for p in fetched if p != pinned]
        else:
            order = fetched or ([pinned] if pinned else [])
    if not order:
        raise ValueError(
            f"No inference providers resolved for {base_model!r}. Pin one as "
            f"'model:provider', set $HF_PROVIDERS, or check the model id."
        )
    return base_model, order
