"""Sweep an external harness over a split subset.

Supported external harnesses use the shared LAB contract helper and the shared
HF router transport policy, but do not receive optimized LAB mechanisms.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from datetime import datetime, timezone

from joblib import Parallel, delayed
from tqdm import tqdm

from agents.goose_harness.run_goose import run_goose_task
from agents.mini_swe_harness.run_mini_swe import run_mini_swe_task
from agents.pi_harness.run_pi import run_pi_task
from benchmark import _aggregate, _load_subset, _model_short
from run_task import DEFAULT_BILL_TO, DEFAULT_JUDGE, DEFAULT_MODEL, RESULTS_DIR

Runner = Callable[..., dict]

RUNNERS: dict[str, Runner] = {
    "goose": run_goose_task,
    "pi": run_pi_task,
    "mini_swe_agent": run_mini_swe_task,
}


def _run_unit(
    task_id: str,
    *,
    runner: Runner,
    subset_dir: str,
    group: str,
    model: str,
    judge_model: str,
    bill_to: str | None,
    judge_parallel: int,
    timeout_s: int,
    force: bool,
) -> dict:
    run_id = f"{subset_dir}/{group}/{_model_short(model)}/{task_id}/t0"
    scores_path = RESULTS_DIR / run_id / "scores.json"
    if scores_path.exists() and not force:
        scores = json.loads(scores_path.read_text())
        scores["_cached"] = True
        return scores
    try:
        scores = runner(
            task_id=task_id,
            model=model,
            bill_to=bill_to,
            run_id=run_id,
            judge_model=judge_model,
            judge_parallel=judge_parallel,
            timeout_s=timeout_s,
            score=True,
        )
        scores["_cached"] = False
        return scores
    except Exception as exc:  # noqa: BLE001 -- keep the sweep alive and report the failed unit
        return {
            "run_id": run_id,
            "task": task_id,
            "error": f"{type(exc).__name__}: {exc}",
            "all_pass": False,
            "n_criteria": 0,
            "n_passed": 0,
            "criterion_pass_rate": 0.0,
            "_cached": False,
        }


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Sweep an external harness over a split subset")
    parser.add_argument("--external-harness", choices=sorted(RUNNERS), required=True)
    parser.add_argument("--subset", default="dev")
    parser.add_argument("--tasks", default=None)
    parser.add_argument("--group", default=None)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--judge-model", default=DEFAULT_JUDGE)
    parser.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--judge-parallel", type=int, default=6)
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    harness = args.external_harness
    runner = RUNNERS[harness]
    group = args.group or harness
    subset_dir = (None if args.tasks else args.subset) or "custom"
    task_ids = _load_subset(None if args.tasks else args.subset, args.tasks)
    print(
        f"[external-bench] harness={harness} split={subset_dir} group={group} "
        f"model={args.model} tasks={len(task_ids)} parallel={args.parallel}"
    )

    results = list(
        tqdm(
            Parallel(n_jobs=args.parallel, backend="threading", return_as="generator")(
                delayed(_run_unit)(
                    task_id,
                    runner=runner,
                    subset_dir=subset_dir,
                    group=group,
                    model=args.model,
                    judge_model=args.judge_model,
                    bill_to=(args.bill_to or None),
                    judge_parallel=args.judge_parallel,
                    timeout_s=args.timeout,
                    force=args.force,
                )
                for task_id in task_ids
            ),
            total=len(task_ids),
            desc=f"external:{group}",
        )
    )

    agg = _aggregate(results)
    summary = {
        "group": group,
        "model": args.model,
        "judge_model": args.judge_model,
        "harness": harness,
        "subset": subset_dir,
        "trials": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "aggregate": agg,
        "per_run": [
            {
                "task": r["task"],
                "run_id": r["run_id"] if "run_id" in r else None,
                "all_pass": r["all_pass"] if "all_pass" in r else None,
                "n_passed": r["n_passed"] if "n_passed" in r else None,
                "n_criteria": r["n_criteria"] if "n_criteria" in r else None,
                "criterion_pass_rate": round(
                    r["criterion_pass_rate"] if "criterion_pass_rate" in r else 0.0,
                    4,
                ),
                "error": r["error"] if "error" in r else None,
                "cached": r["_cached"] if "_cached" in r else None,
            }
            for r in results
        ],
    }
    summary_dir = RESULTS_DIR / subset_dir / group
    summary_dir.mkdir(parents=True, exist_ok=True)
    out = summary_dir / f"{_model_short(args.model)}.summary.json"
    out.write_text(json.dumps(summary, indent=2))

    print("\n" + "=" * 64)
    print(f"[external-bench] {group} ({agg['n_runs']} runs, {agg['n_errors']} errors)")
    print(f"  pooled criterion pass rate : {agg['pooled_criterion_pass_rate']:.1%}")
    print(f"  macro  criterion pass rate : {agg['macro_criterion_pass_rate']:.1%}")
    print(f"  all-pass rate              : {agg['all_pass_rate']:.1%}")
    print(f"[external-bench] summary -> {out}")


if __name__ == "__main__":
    main()
