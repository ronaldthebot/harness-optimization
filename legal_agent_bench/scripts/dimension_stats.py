"""Distribution overview of every task dimension, all-tasks vs. a split subset.

Reads splits/task_profile.json + splits/lab_split.json and prints, for each
dimension, the global distribution and the test-set distribution side by side, so
we can confirm test follows the benchmark distribution while still covering the
hard extremes.

    uv run python scripts/dimension_stats.py [--subset test]
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

HERE = Path(__file__).resolve().parent.parent / "splits"


def buckets(vals, edges):
    c = Counter()
    for v in vals:
        lab = None
        lo = 0
        for e in edges:
            if v <= e:
                lab = f"{lo}-{e}"
                break
            lo = e + 1
        c[lab or f">{edges[-1]}"] += 1
    return c


def numstats(vals):
    s = sorted(vals)
    n = len(s)
    return {
        "min": s[0], "p25": s[n // 4], "median": s[n // 2],
        "p75": s[3 * n // 4], "p90": s[min(n - 1, int(0.9 * n))], "max": s[-1],
        "mean": round(statistics.mean(s), 1),
    }


def show(name, allv, testv, edges=None):
    print(f"\n== {name} ==")
    if edges is not None:
        print(f"  stats(all):  {numstats(allv)}")
        print(f"  stats(test): {numstats(testv)}")
        ba, bt = buckets(allv, edges), buckets(testv, edges)
        order = sorted(set(ba) | set(bt), key=lambda k: (len(k), k))
        print(f"  {'bucket':<12}{'all %':>8}{'test %':>8}")
        for k in order:
            print(f"  {k:<12}{ba[k]/len(allv)*100:>7.1f}{bt[k]/len(testv)*100:>7.1f}")
    else:
        ca, ct = Counter(allv), Counter(testv)
        keys = sorted(set(ca) | set(ct), key=lambda k: -ca[k])
        print(f"  {'value':<14}{'all %':>8}{'test %':>8}")
        for k in keys:
            print(f"  {str(k):<14}{ca[k]/len(allv)*100:>7.1f}{ct[k]/len(testv)*100:>7.1f}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--subset", default="test")
    args = ap.parse_args()
    rows = json.loads((HERE / "task_profile.json").read_text())
    split = json.loads((HERE / "lab_split.json").read_text())
    sub = set(split[args.subset])
    test_rows = [r for r in rows if r["id"] in sub]
    print(f"all tasks: {len(rows)}   {args.subset}: {len(test_rows)}")

    show("practice area", [r["area"] for r in rows], [r["area"] for r in test_rows])
    show("work_type", [r["work_type"] for r in rows], [r["work_type"] for r in test_rows])
    show("n_criteria", [r["n_criteria"] for r in rows], [r["n_criteria"] for r in test_rows], edges=[20, 40, 60, 100, 150])
    show("context_tokens", [r["est_tokens"] for r in rows], [r["est_tokens"] for r in test_rows], edges=[25_000, 50_000, 100_000, 250_000, 1_000_000])
    show("n_docs", [r["n_docs"] for r in rows], [r["n_docs"] for r in test_rows], edges=[5, 15, 40, 100])
    show("n_deliverables", [r["n_deliverables"] for r in rows], [r["n_deliverables"] for r in test_rows])

    for flag, lab in [("has_xlsx_src", "has xlsx source"), ("has_pptx_src", "has pptx source"),
                      ("has_eml", "has eml"), ("has_xlsx_deliverable", "xlsx deliverable")]:
        a = sum(r[flag] for r in rows) / len(rows) * 100
        t = sum(r[flag] for r in test_rows) / len(test_rows) * 100
        print(f"\n== {lab} ==\n  all {a:.1f}%   test {t:.1f}%")


if __name__ == "__main__":
    main()
