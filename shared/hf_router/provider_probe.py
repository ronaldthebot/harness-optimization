"""Stress-test HF router providers for streaming stability.

Run from a benchmark uv environment that has ``openai`` and ``httpx`` installed,
for example:

    uv run python ../shared/hf_router/provider_probe.py --model deepseek-ai/DeepSeek-V4-Pro
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import openai

from hf_router.config import HF_ROUTER_BASE_URL, billing_headers, parse_model_provider, resolve_hf_token
from hf_router.providers import provider_order

logger = logging.getLogger(__name__)

_PARA = (
    "Section {n}. The agreement requires a detailed review of parties, dates, "
    "monetary amounts, deadlines, obligations, exceptions, and risk allocation. "
    "The reviewer should identify each material term, preserve section references, "
    "and produce a careful structured summary without omitting edge cases. "
)


def build_input(ktokens: int) -> str:
    """Build a synthetic long input of roughly ``ktokens`` tokens."""
    target_chars = ktokens * 1000 * 4
    chunks: list[str] = []
    total_chars = 0
    n = 0
    while total_chars < target_chars:
        n += 1
        chunk = _PARA.format(n=n)
        chunks.append(chunk)
        total_chars += len(chunk)
    return "".join(chunks)


def one_trial(
    client: openai.OpenAI,
    model: str,
    doc: str,
    bill_to: str | None,
    max_tokens: int,
) -> dict:
    """Run one streaming stress request against a provider-pinned model."""
    messages = [
        {"role": "system", "content": "You are a meticulous document analyst."},
        {
            "role": "user",
            "content": (
                "Below is a long document. Produce an extremely detailed, "
                "well-structured issue summary with references, amounts, dates, "
                "deadlines, and risks. Aim for a long answer.\n\n"
                + doc
            ),
        },
    ]
    t0 = time.time()
    out_tokens = 0
    chars = 0
    try:
        stream = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0.0,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},
            extra_headers=billing_headers(bill_to),
        )
        for chunk in stream:
            if chunk.usage:
                out_tokens = chunk.usage.completion_tokens or out_tokens
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                chars += len(chunk.choices[0].delta.content)
        return {
            "ok": True,
            "s": round(time.time() - t0, 1),
            "out_tok": out_tokens,
            "chars": chars,
            "err": "",
        }
    except (openai.OpenAIError, httpx.HTTPError) as exc:
        return {
            "ok": False,
            "s": round(time.time() - t0, 1),
            "out_tok": out_tokens,
            "chars": chars,
            "err": f"{type(exc).__name__}: {str(exc)[:160]}",
        }


def test_provider(
    provider: str,
    *,
    base_model: str,
    trials: int,
    doc: str,
    bill_to: str | None,
    max_tokens: int,
    token: str,
) -> dict:
    """Run all stress trials for one provider."""
    client = openai.OpenAI(
        base_url=HF_ROUTER_BASE_URL,
        api_key=token,
        timeout=900.0,
        max_retries=0,
    )
    model = f"{base_model}:{provider}"
    results = [one_trial(client, model, doc, bill_to, max_tokens) for _ in range(trials)]
    ok = [r for r in results if r["ok"]]
    return {
        "provider": provider,
        "ok": len(ok),
        "total": trials,
        "mean_s": round(sum(r["s"] for r in ok) / len(ok), 1) if ok else None,
        "mean_out_tok": int(sum(r["out_tok"] for r in ok) / len(ok)) if ok else None,
        "errors": [r["err"] for r in results if not r["ok"]],
    }


def _providers_arg(value: str | None) -> list[str] | None:
    if value is None:
        return None
    providers = [x.strip() for x in value.split(",") if x.strip()]
    return providers or None


def main() -> None:
    """CLI entry point."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Stress-test HF router providers")
    parser.add_argument("--model", default="deepseek-ai/DeepSeek-V4-Pro")
    parser.add_argument("--providers", default=None, help="Comma-separated provider list; default = router order")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--input-ktokens", type=int, default=60)
    parser.add_argument("--max-tokens", type=int, default=8000)
    parser.add_argument("--bill-to", default="", help="HF org to bill; empty = own account")
    parser.add_argument("--out", default=None, help="Write ranked provider JSON here")
    args = parser.parse_args()

    token = resolve_hf_token()
    base_model, _pinned = parse_model_provider(args.model)
    explicit = _providers_arg(args.providers)
    _, providers = provider_order(args.model, token, providers=explicit)
    doc = build_input(args.input_ktokens)

    logger.info(
        "input~%sk tokens (%s chars), %s trials, max_out=%s",
        args.input_ktokens,
        f"{len(doc):,}",
        args.trials,
        args.max_tokens,
    )
    logger.info("providers: %s\n", providers)

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        rows = list(
            pool.map(
                lambda pr: test_provider(
                    pr,
                    base_model=base_model,
                    trials=args.trials,
                    doc=doc,
                    bill_to=args.bill_to or None,
                    max_tokens=args.max_tokens,
                    token=token,
                ),
                providers,
            )
        )

    rows.sort(key=lambda r: (-(r["ok"] / r["total"]), r["mean_s"] or 1e9))
    logger.info("%-16s%-10s%-9s%-14s%s", "provider", "ok/total", "mean_s", "mean_out_tok", "errors")
    for row in rows:
        ratio = f"{row['ok']}/{row['total']}"
        logger.info(
            "%-16s%-10s%-9s%-14s%s",
            row["provider"],
            ratio,
            str(row["mean_s"]),
            str(row["mean_out_tok"]),
            row["errors"],
        )

    if args.out:
        ranked = [row["provider"] for row in rows]
        Path(args.out).write_text(json.dumps({"ranked": ranked, "detail": rows}, indent=2))
        logger.info("\nranked providers -> %s: %s", args.out, ",".join(ranked))


if __name__ == "__main__":
    main()
