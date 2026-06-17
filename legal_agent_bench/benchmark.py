"""Run a harness over a split subset and report pooled criterion + all-pass rates.

Parallelizes task runs (IO-bound: HF router + judge) with joblib, caches by a
deterministic run-id (so interrupted sweeps resume), and writes a JSON summary.

Writes runs to results/<split>/<group>/<model_short>/<task>/t<trial>/ and a per-model
summary to results/<split>/<group>/<model_short>.summary.json.

Usage:
    uv run python benchmark.py --subset dev --no-sandbox --parallel 4
    uv run python benchmark.py --subset test --no-sandbox --parallel 4 --group baseline
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from joblib import Parallel, delayed
from tqdm import tqdm

from run_task import DEFAULT_BILL_TO, DEFAULT_JUDGE, DEFAULT_MODEL, RESULTS_DIR, run_one, score_run

SPLIT_PATH = Path(__file__).resolve().parent / "splits" / "lab_split.json"


def _model_short(model: str) -> str:
    """Filesystem-safe short model id used in result paths and summary filenames."""
    return model.split("/")[-1].replace(".", "-").replace(":", "-")


def _load_subset(subset: str | None, tasks_arg: str | None) -> list[str]:
    if tasks_arg:
        return [t.strip() for t in tasks_arg.split(",") if t.strip()]
    split = json.loads(SPLIT_PATH.read_text())
    if subset not in split:
        raise ValueError(f"unknown subset {subset!r}; choose from test/dev")
    return split[subset]


def _run_unit(
    task_id: str,
    trial: int,
    *,
    subset_dir: str,
    group: str,
    model: str,
    judge_model: str,
    bill_to: str | None,
    no_sandbox: bool,
    max_turns: int,
    judge_parallel: int,
    harness: str | None,
    force: bool,
) -> dict:
    """Run+score one (task, trial), reusing a cached scores.json when present."""
    model_short = _model_short(model)
    # results/{split}/{group}/{model_short}/{task}/t{trial} — model precedes task so a
    # harness's runs for one model live under a single subtree (clean cross-model matrix).
    run_id = f"{subset_dir}/{group}/{model_short}/{task_id}/t{trial}"
    scores_path = RESULTS_DIR / run_id / "scores.json"

    if scores_path.exists() and not force:
        scores = json.loads(scores_path.read_text())
        scores["_cached"] = True
        return scores

    try:
        scores = run_one(
            task_id=task_id,
            model=model,
            judge_model=judge_model,
            bill_to=bill_to,
            no_sandbox=no_sandbox,
            max_turns=max_turns,
            harness=harness,
            judge_parallel=judge_parallel,
            run_id=run_id,
            score=True,
        )
        scores["_cached"] = False
        return scores
    except Exception as e:  # noqa: BLE001 — keep the sweep alive; record the failure
        return {
            "run_id": run_id,
            "task": task_id,
            "error": f"{type(e).__name__}: {e}",
            "all_pass": False,
            "n_criteria": 0,
            "n_passed": 0,
            "criterion_pass_rate": 0.0,
            "_cached": False,
        }


def _run_total_tokens(r: dict) -> int:
    """Total tokens for one run (0 for error runs that never recorded a cost)."""
    cost = r.get("cost")
    return (cost["input_tokens"] + cost["output_tokens"]) if cost else 0


def _aggregate(results: list[dict]) -> dict:
    total_criteria = sum(r.get("n_criteria", 0) for r in results)
    total_passed = sum(r.get("n_passed", 0) for r in results)
    n_runs = len(results)
    n_all_pass = sum(1 for r in results if r.get("all_pass"))
    per_task_rates = [r.get("criterion_pass_rate", 0.0) for r in results]
    errors = [r for r in results if r.get("error")]
    total_tokens = sum(_run_total_tokens(r) for r in results)

    return {
        "n_runs": n_runs,
        "n_errors": len(errors),
        "pooled_criterion_pass_rate": (total_passed / total_criteria) if total_criteria else 0.0,
        "macro_criterion_pass_rate": (sum(per_task_rates) / n_runs) if n_runs else 0.0,
        "all_pass_rate": (n_all_pass / n_runs) if n_runs else 0.0,
        "total_criteria": total_criteria,
        "total_passed": total_passed,
        "mean_total_tokens": (total_tokens / n_runs) if n_runs else 0.0,
    }


def run_benchmark(
    *,
    subset: str | None,
    tasks_arg: str | None,
    group: str,
    model: str,
    judge_model: str,
    bill_to: str | None,
    no_sandbox: bool,
    max_turns: int,
    trials: int,
    parallel: int,
    judge_parallel: int,
    harness: str | None,
    force: bool,
) -> dict:
    task_ids = _load_subset(subset, tasks_arg)
    subset_dir = subset or "custom"
    if not no_sandbox:
        # Bring the podman machine up ONCE so concurrent runs never trigger
        # competing `podman machine start` calls (which wedge the macOS VM).
        from podman_sandbox import ensure_machine_running

        ensure_machine_running()
    units = [(t, trial) for t in task_ids for trial in range(trials)]
    print(
        f"[bench] group={group} model={model} subset={subset or 'custom'} "
        f"tasks={len(task_ids)} trials={trials} units={len(units)} parallel={parallel} "
        f"no_sandbox={no_sandbox}"
    )

    results = list(
        tqdm(
            Parallel(n_jobs=parallel, backend="threading", return_as="generator")(
                delayed(_run_unit)(
                    t,
                    trial,
                    subset_dir=subset_dir,
                    group=group,
                    model=model,
                    judge_model=judge_model,
                    bill_to=bill_to,
                    no_sandbox=no_sandbox,
                    max_turns=max_turns,
                    judge_parallel=judge_parallel,
                    harness=harness,
                    force=force,
                )
                for (t, trial) in units
            ),
            total=len(units),
            desc=f"sweep:{group}",
        )
    )

    agg = _aggregate(results)
    summary = {
        "group": group,
        "model": model,
        "judge_model": judge_model,
        "harness": harness or "baseline_vanilla",
        "subset": subset,
        "trials": trials,
        "no_sandbox": no_sandbox,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "aggregate": agg,
        "per_run": [
            {
                "task": r["task"],
                "run_id": r.get("run_id"),
                "all_pass": r.get("all_pass"),
                "n_passed": r.get("n_passed"),
                "n_criteria": r.get("n_criteria"),
                "criterion_pass_rate": round(r.get("criterion_pass_rate", 0.0), 4),
                "error": r.get("error"),
                "cached": r.get("_cached"),
            }
            for r in results
        ],
    }
    # Per-model summary co-located with the model's run subtree, so multiple models under
    # the same group no longer clobber a single <group>.summary.json.
    summary_dir = RESULTS_DIR / subset_dir / group
    summary_dir.mkdir(parents=True, exist_ok=True)
    out = summary_dir / f"{_model_short(model)}.summary.json"
    out.write_text(json.dumps(summary, indent=2))

    print("\n" + "=" * 64)
    print(f"[bench] {group}  ({agg['n_runs']} runs, {agg['n_errors']} errors)")
    print(f"  pooled criterion pass rate : {agg['pooled_criterion_pass_rate']:.1%}")
    print(f"  macro  criterion pass rate : {agg['macro_criterion_pass_rate']:.1%}")
    print(f"  all-pass rate              : {agg['all_pass_rate']:.1%}")
    print(f"  ({agg['total_passed']}/{agg['total_criteria']} criteria pooled)")
    print(f"[bench] summary -> {out}")
    return summary


def main() -> None:
    p = argparse.ArgumentParser(description="Sweep a harness over a split subset")
    p.add_argument("--subset", default="dev", help="test/dev (default: dev)")
    p.add_argument("--tasks", default=None, help="Comma-separated task ids (overrides --subset)")
    p.add_argument("--group", default=None,
                   help="Run name under results/<split>/<name> (default: the harness name, so "
                        "different --harness values never share a cache dir)")
    p.add_argument("--model", default=DEFAULT_MODEL)
    p.add_argument("--judge-model", default=DEFAULT_JUDGE)
    p.add_argument("--bill-to", default=DEFAULT_BILL_TO)
    p.add_argument("--no-sandbox", action="store_true")
    p.add_argument("--max-turns", type=int, default=200)
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--parallel", type=int, default=4, help="Concurrent task runs")
    p.add_argument("--judge-parallel", type=int, default=6, help="Concurrent judge calls per run")
    p.add_argument("--harness", default=None, help="Candidate harness name (agents/<name>.py)")
    p.add_argument("--force", action="store_true", help="Re-run even if a cached scores.json exists")
    args = p.parse_args()

    # The run-id (cache key) is keyed by `group`, not the harness. Default the group
    # to the harness name so an A/B of two harnesses on the same --tasks writes to
    # distinct dirs instead of the candidate silently reading the baseline's cache.
    group = args.group or (args.harness or "baseline_vanilla")
    run_benchmark(
        subset=(None if args.tasks else args.subset),
        tasks_arg=args.tasks,
        group=group,
        model=args.model,
        judge_model=args.judge_model,
        bill_to=(args.bill_to or None),
        no_sandbox=args.no_sandbox,
        max_turns=args.max_turns,
        trials=args.trials,
        parallel=args.parallel,
        judge_parallel=args.judge_parallel,
        harness=args.harness,
        force=args.force,
    )


if __name__ == "__main__":
    main()
