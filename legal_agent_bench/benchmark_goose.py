"""Sweep the Goose harness over a split subset and report the same metrics as benchmark.py.

Mirrors benchmark.py (cached by deterministic run-id, parallel, pooled criterion +
all-pass rate) but drives the Goose CLI via agents/goose_harness/run_goose.py so we
can compare vanilla-LAB vs Goose on identical tasks/model/judge.

    uv run python benchmark_goose.py --subset dev --parallel 3
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone

from joblib import Parallel, delayed
from tqdm import tqdm

from agents.goose_harness.run_goose import run_goose_task
from benchmark import _aggregate, _load_subset
from run_task import DEFAULT_BILL_TO, DEFAULT_JUDGE, DEFAULT_MODEL, RESULTS_DIR


def _run_unit(task_id: str, *, subset_dir: str, group: str, model: str, judge_model: str,
              bill_to: str | None, judge_parallel: int, timeout_s: int, force: bool) -> dict:
    run_id = f"{subset_dir}/{group}/{task_id}/goose/t0"
    scores_path = RESULTS_DIR / run_id / "scores.json"
    if scores_path.exists() and not force:
        s = json.loads(scores_path.read_text())
        s["_cached"] = True
        return s
    try:
        s = run_goose_task(
            task_id=task_id, model=model, bill_to=bill_to, run_id=run_id,
            judge_model=judge_model, judge_parallel=judge_parallel, timeout_s=timeout_s, score=True,
        )
        s["_cached"] = False
        return s
    except Exception as e:  # noqa: BLE001
        return {"run_id": run_id, "task": task_id, "error": f"{type(e).__name__}: {e}",
                "all_pass": False, "n_criteria": 0, "n_passed": 0, "criterion_pass_rate": 0.0, "_cached": False}


def main() -> None:
    p = argparse.ArgumentParser(description="Sweep the Goose harness over a split subset")
    p.add_argument("--subset", default="dev")
    p.add_argument("--tasks", default=None)
    p.add_argument("--group", default="goose")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--judge-model", default=DEFAULT_JUDGE)
    p.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    p.add_argument("--parallel", type=int, default=3)
    p.add_argument("--judge-parallel", type=int, default=6)
    p.add_argument("--timeout", type=int, default=2400)
    p.add_argument("--force", action="store_true")
    args = p.parse_args()

    group = args.group
    subset_dir = (None if args.tasks else args.subset) or "custom"
    task_ids = _load_subset(None if args.tasks else args.subset, args.tasks)
    print(f"[goose-bench] split={subset_dir} group={group} model={args.model} tasks={len(task_ids)} parallel={args.parallel}")

    results = list(
        tqdm(
            Parallel(n_jobs=args.parallel, backend="threading", return_as="generator")(
                delayed(_run_unit)(
                    t, subset_dir=subset_dir, group=group, model=args.model, judge_model=args.judge_model,
                    bill_to=(args.bill_to or None), judge_parallel=args.judge_parallel,
                    timeout_s=args.timeout, force=args.force,
                )
                for t in task_ids
            ),
            total=len(task_ids),
            desc=f"goose:{group}",
        )
    )

    agg = _aggregate(results)
    summary = {
        "group": group, "model": args.model, "judge_model": args.judge_model,
        "harness": "goose", "subset": args.subset,
        "created_at": datetime.now(timezone.utc).isoformat(), "aggregate": agg,
        "per_run": [
            {"task": r["task"], "all_pass": r.get("all_pass"), "n_passed": r.get("n_passed"),
             "n_criteria": r.get("n_criteria"), "criterion_pass_rate": round(r.get("criterion_pass_rate", 0.0), 4),
             "error": r.get("error"), "cached": r.get("_cached")}
            for r in results
        ],
    }
    summary_dir = RESULTS_DIR / subset_dir
    summary_dir.mkdir(parents=True, exist_ok=True)
    out = summary_dir / f"{group}.summary.json"
    out.write_text(json.dumps(summary, indent=2))

    print("\n" + "=" * 64)
    print(f"[goose-bench] {group} ({agg['n_runs']} runs, {agg['n_errors']} errors)")
    print(f"  pooled criterion pass rate : {agg['pooled_criterion_pass_rate']:.1%}")
    print(f"  macro  criterion pass rate : {agg['macro_criterion_pass_rate']:.1%}")
    print(f"  all-pass rate              : {agg['all_pass_rate']:.1%}")
    print(f"[goose-bench] summary -> {out}")


if __name__ == "__main__":
    main()
