"""Recompute the meta-harness frontier under the current blended promotion gate.

Every completed dev eval writes ``output/results/dev/<group>/<model_short>.summary.json`` with a full
aggregate (pooled rate, all-pass rate, mean tokens). When the promotion gate's weights
change (e.g. adding the all-pass bonus / lightening the cost penalty), the historical
frontier was chosen under the *old* weights. This rescatters every completed candidate
through the *current* ``meta_harness.adjusted_score`` and picks the global best — the
frontier the new gate would converge to — so a relaunch starts from the right incumbent.

Usage:
    uv run python scripts/retro_rescore_frontier.py                 # dry-run: print ranking
    uv run python scripts/retro_rescore_frontier.py --apply         # also write frontier.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # make the top-level meta_harness module importable

import meta_harness as mh  # noqa: E402  (path set above)

DEV_RESULTS = ROOT / "output" / "results" / "dev"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--allpass-weight", type=float, default=0.5)
    p.add_argument("--cost-lambda", type=float, default=0.005)
    p.add_argument("--apply", action="store_true", help="Write the winner to frontier.json")
    args = p.parse_args()
    cfg = {"allpass_weight": args.allpass_weight, "cost_lambda": args.cost_lambda}

    rows = []
    for summ_path in sorted(DEV_RESULTS.glob("*/*.summary.json")):
        s = json.loads(summ_path.read_text())
        agg = s["aggregate"]
        rows.append({
            "harness": s["harness"],
            "group": s["group"],
            "pooled": agg["pooled_criterion_pass_rate"],
            "all_pass": agg["all_pass_rate"],
            "mean_tokens": agg["mean_total_tokens"],
            "blended": mh.adjusted_score(agg, cfg),
        })
    rows.sort(key=lambda r: -r["blended"])

    print(f"Rescored {len(rows)} completed candidates "
          f"(allpass_weight={args.allpass_weight}, cost_lambda={args.cost_lambda}):\n")
    print(f"  {'blended':>8}  {'pooled':>7}  {'allpass':>7}  {'tokens':>10}  harness")
    for r in rows:
        print(f"  {r['blended']:>8.4f}  {r['pooled']:>6.1%}  {r['all_pass']:>6.1%}  "
              f"{r['mean_tokens']:>10,.0f}  {r['harness']}")

    best = rows[0]
    print(f"\nNew-gate frontier: {best['harness']} (blended {best['blended']:.4f})")

    if args.apply:
        frontier = {
            "best_harness": best["harness"],
            "best_group": best["group"],
            "best_score": best["pooled"],
            "best_adjusted_score": best["blended"],
            "best_all_pass_rate": best["all_pass"],
            "best_mean_tokens": round(best["mean_tokens"]),
            "updated_at": mh.datetime.now().isoformat(),
        }
        mh.FRONTIER.write_text(json.dumps(frontier, indent=2))
        print(f"Wrote {mh.FRONTIER}")


if __name__ == "__main__":
    main()
