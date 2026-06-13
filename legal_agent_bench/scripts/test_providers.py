"""Stress-test HF router providers for streaming stability on DeepSeek-V4-Pro.

Reproduces the failure regime (large input + long streamed output) across each
provider serving the model, and reports success rate / latency / output tokens /
error types so we can pin the most stable one.

    uv run python scripts/test_providers.py --trials 3 --input-ktokens 60
"""

from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import os

import httpx
import openai
from dotenv import load_dotenv

PROVIDERS = ["together", "fireworks-ai", "deepinfra", "novita", "featherless-ai"]
BASE_MODEL = "deepseek-ai/DeepSeek-V4-Pro"
BASE_URL = "https://router.huggingface.co/v1"

# A legal-ish paragraph repeated to build a large, realistic-looking input.
_PARA = (
    "Section {n}. The Purchaser shall deposit the sum of $2,000,000 into escrow with "
    "Commonwealth Title & Escrow LLC within three (3) business days of the Effective Date. "
    "Seller's representations and warranties under Article VII survive Closing for twelve (12) "
    "months, except environmental indemnification under Section 8.4 which survives thirty-six (36) "
    "months and is capped at $3,000,000. The Due Diligence Period expires forty-five (45) days "
    "after the Effective Date. Tenant estoppel certificates are required from tenants occupying at "
    "least eighty percent (80%) of leased square footage as a condition to Closing. "
)


def build_input(ktokens: int) -> str:
    target_chars = ktokens * 1000 * 4  # ~4 chars/token
    chunks, n = [], 0
    while sum(len(c) for c in chunks) < target_chars:
        n += 1
        chunks.append(_PARA.format(n=n))
    return "".join(chunks)


def one_trial(client: openai.OpenAI, model: str, doc: str, bill_to: str | None, max_tokens: int) -> dict:
    extra_headers = {"X-HF-Bill-To": bill_to} if bill_to else None
    messages = [
        {"role": "system", "content": "You are a meticulous real-estate lawyer."},
        {
            "role": "user",
            "content": (
                "Below is a long agreement. Produce an extremely detailed, well-structured "
                "term sheet (aim for ~3000 words) capturing every party, date, dollar amount, "
                "deadline, survival period, and risk, each with its section reference.\n\n" + doc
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
            extra_headers=extra_headers,
        )
        for chunk in stream:
            if chunk.usage:
                out_tokens = chunk.usage.completion_tokens or out_tokens
            if chunk.choices and chunk.choices[0].delta and chunk.choices[0].delta.content:
                chars += len(chunk.choices[0].delta.content)
        return {"ok": True, "s": round(time.time() - t0, 1), "out_tok": out_tokens, "chars": chars, "err": ""}
    except (openai.APIStatusError, openai.APIError, httpx.HTTPError) as e:
        return {"ok": False, "s": round(time.time() - t0, 1), "out_tok": out_tokens, "chars": chars,
                "err": f"{type(e).__name__}: {str(e)[:80]}"}


def test_provider(provider: str, trials: int, doc: str, bill_to: str | None, max_tokens: int) -> dict:
    client = openai.OpenAI(base_url=BASE_URL, api_key=os.environ["HF_TOKEN"], timeout=900.0, max_retries=0)
    model = f"{BASE_MODEL}:{provider}"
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


def main() -> None:
    load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env", override=False)
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    p = argparse.ArgumentParser()
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--input-ktokens", type=int, default=60)
    p.add_argument("--max-tokens", type=int, default=8000)
    p.add_argument("--bill-to", default="", help="HF org to bill; empty = own account (default)")
    p.add_argument("--providers", default=",".join(PROVIDERS))
    p.add_argument("--out", default=None, help="Write the reliability-ranked provider list to this JSON")
    args = p.parse_args()

    doc = build_input(args.input_ktokens)
    providers = [x.strip() for x in args.providers.split(",") if x.strip()]
    print(f"input~{args.input_ktokens}k tokens ({len(doc):,} chars), {args.trials} trials, max_out={args.max_tokens}")
    print(f"providers: {providers}\n")

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        rows = list(pool.map(lambda pr: test_provider(pr, args.trials, doc, args.bill_to or None, args.max_tokens), providers))

    rows.sort(key=lambda r: (-(r["ok"] / r["total"]), r["mean_s"] or 1e9))
    print(f"{'provider':<16}{'ok/total':<10}{'mean_s':<9}{'mean_out_tok':<14}errors")
    for r in rows:
        ratio = f"{r['ok']}/{r['total']}"
        print(f"{r['provider']:<16}{ratio:<10}{str(r['mean_s']):<9}{str(r['mean_out_tok']):<14}{r['errors']}")

    if args.out:
        # Ranked best-first; feed to the adapter via HF_PROVIDERS for failover order.
        ranked = [r["provider"] for r in rows]
        import json
        Path(args.out).write_text(json.dumps({"ranked": ranked, "detail": rows}, indent=2))
        print(f"\nranked providers -> {args.out}: {','.join(ranked)}")


if __name__ == "__main__":
    main()
