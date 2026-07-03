"""Empirically measure the effective serving window for V4-Pro.

This script intentionally measures the endpoint rather than trusting a model
card. It sends padded chat prompts and records the largest prompt-token count
that the serving stack accepts without obvious truncation.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "legal_agent_bench"))

import openai  # noqa: E402
from hf_router.config import HF_ROUTER_BASE_URL, billing_headers, resolve_hf_token  # noqa: E402
from run_task import DEFAULT_MODEL  # noqa: E402


OUT = Path(__file__).resolve().with_name("measured_ctx.json")


def _padding_for_target(target_tokens: int) -> str:
    # Four characters per token is deliberately conservative for repeated ASCII.
    return ("x " * max(1, target_tokens * 2)).strip()


def _probe(
    *,
    client: openai.OpenAI,
    model: str,
    bill_to: str | None,
    target_tokens: int,
    max_tokens: int,
) -> dict:
    messages = [
        {"role": "system", "content": "Return exactly OK."},
        {
            "role": "user",
            "content": (
                "Return exactly OK. The following padding is for context-window "
                f"measurement only. Target approximate prompt tokens: {target_tokens}.\n\n"
                + _padding_for_target(target_tokens)
            ),
        },
    ]
    kwargs = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
        "stream": False,
    }
    headers = billing_headers(bill_to)
    if headers:
        kwargs["extra_headers"] = headers
    started = time.time()
    try:
        resp = client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001
        return {
            "target_tokens": target_tokens,
            "accepted": False,
            "error": f"{type(exc).__name__}: {exc}",
            "elapsed_seconds": round(time.time() - started, 2),
        }
    usage = getattr(resp, "usage", None)
    prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
    # If the provider accepts but reports far fewer prompt tokens than the
    # padded prompt requested, treat it as a truncating serving path.
    not_truncated = prompt_tokens >= int(target_tokens * 0.85)
    return {
        "target_tokens": target_tokens,
        "accepted": bool(not_truncated),
        "raw_request_succeeded": True,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "truncation_suspected": not not_truncated,
        "elapsed_seconds": round(time.time() - started, 2),
    }


def _direct_api_key(model: str) -> str:
    key = os.getenv("OPENAI_COMPAT_API_KEY")
    if key:
        return key
    if model.startswith("deepseek-") and os.getenv("DEEPSEEK_API_KEY"):
        return os.environ["DEEPSEEK_API_KEY"]
    raise ValueError("Direct provider measurement requires OPENAI_COMPAT_API_KEY or DEEPSEEK_API_KEY")


def _direct_base_url(model: str) -> str:
    if os.getenv("OPENAI_COMPAT_BASE_URL"):
        return os.environ["OPENAI_COMPAT_BASE_URL"]
    if model.startswith("deepseek-"):
        return os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    raise ValueError("Direct provider measurement requires OPENAI_COMPAT_BASE_URL")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--provider", choices=["hf", "direct"], default="hf")
    p.add_argument("--base-url", default=None)
    p.add_argument("--bill-to", default=os.getenv("HF_BILL_TO"))
    p.add_argument("--low", type=int, default=64_000)
    p.add_argument("--high", type=int, default=1_200_000)
    p.add_argument("--calls", type=int, default=5)
    p.add_argument("--max-tokens", type=int, default=1)
    p.add_argument("--out", type=Path, default=OUT)
    args = p.parse_args()

    if args.provider == "direct":
        client = openai.OpenAI(
            base_url=args.base_url or _direct_base_url(args.model),
            api_key=_direct_api_key(args.model),
            timeout=900,
            max_retries=0,
        )
        bill_to = None
    else:
        client = openai.OpenAI(
            base_url=args.base_url or HF_ROUTER_BASE_URL,
            api_key=resolve_hf_token(),
            timeout=900,
            max_retries=0,
        )
        bill_to = args.bill_to

    low = args.low
    high = args.high
    best: dict | None = None
    probes: list[dict] = []
    for _ in range(args.calls):
        target = (low + high) // 2
        result = _probe(
            client=client,
            model=args.model,
            bill_to=bill_to,
            target_tokens=target,
            max_tokens=args.max_tokens,
        )
        probes.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
        if result.get("accepted"):
            best = result
            low = target + 1
        else:
            high = target - 1

    measured = int(best.get("prompt_tokens") or best.get("target_tokens")) if best else 0
    payload = {
        "model": args.model,
        "provider": args.provider,
        "base_url": args.base_url or (_direct_base_url(args.model) if args.provider == "direct" else HF_ROUTER_BASE_URL),
        "measured_ctx": measured,
        "max_accepted_prompt_tokens": measured,
        "lower_bound_only": bool(best and all(p.get("accepted") for p in probes)),
        "probes": probes,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "notes": "Measured against the serving endpoint, not a model-card context number.",
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
