"""Regenerate per-model benchmark summaries from cached per-run scores.

Rebuilds ``output/results/<split>/<group>/<model_short>.summary.json`` for every
(split, group, model) that has cached ``scores.json`` runs, by re-aggregating with
``benchmark._aggregate`` (identical to a live run's summary). Use after the summary
path moved from the clobber-prone ``<group>.summary.json`` to a per-model file, or to
rebuild summaries that were overwritten. Deletes the obsolete top-level
``<split>/<group>.summary.json`` files it supersedes.

Usage:
    uv run python scripts/regen_summaries.py
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import benchmark as bench  # noqa: E402  (path set above)

RESULTS = ROOT / "output" / "results"
JUDGE = "claude-sonnet-4-6"  # the judge used across all runs
SPLITS = {"test", "dev", "custom"}  # current model_short layout; skip archived/old-layout dirs


def _harness_of(group: str) -> str:
    if group == "baseline":
        return "baseline_vanilla"
    if group.startswith("iter") and "-" in group:
        return group.split("-", 1)[1]
    return group


def main() -> None:
    # Canonical layout: results/<split>/<group>/<model_short>/<task...>/t<trial>/scores.json.
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for sp in RESULTS.glob("**/scores.json"):
        rel = sp.relative_to(RESULTS).parts  # (split, group, model_short, *task, t<n>, scores.json)
        if len(rel) < 6 or rel[0] not in SPLITS or "goose" in rel:
            continue
        split, group, model_short = rel[0], rel[1], rel[2]
        trial = rel[-2]
        task = "/".join(rel[3:-2])
        scores = json.loads(sp.read_text())
        md = sp.parent / "metrics.json"
        m = json.loads(md.read_text()) if md.exists() else {}
        groups[(split, group, model_short)].append({
            "task": task,
            "run_id": "/".join(rel[:-1]),  # path-derived, correct run_id
            "trial": trial,
            "all_pass": scores["all_pass"],
            "n_passed": scores["n_passed"],
            "n_criteria": scores["n_criteria"],
            "criterion_pass_rate": scores["criterion_pass_rate"],
            "error": m["agent_error"] if "agent_error" in m else None,
            "cost": {"input_tokens": m["input_tokens"], "output_tokens": m["output_tokens"]}
            if "input_tokens" in m else None,
        })

    written = 0
    for (split, group, model_short), runs in sorted(groups.items()):
        agg = bench._aggregate(runs)
        trials = max((int(r["trial"].lstrip("t")) for r in runs), default=0) + 1
        summary = {
            "group": group,
            "model": model_short,
            "judge_model": JUDGE,
            "harness": _harness_of(group),
            "subset": split,
            "trials": trials,
            "regenerated": True,
            "aggregate": agg,
            "per_run": [
                {k: r[k] for k in ("task", "run_id", "all_pass", "n_passed",
                                   "n_criteria", "criterion_pass_rate", "error")}
                for r in runs
            ],
        }
        out = RESULTS / split / group / f"{model_short}.summary.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, indent=2))
        written += 1
        print(f"  {split}/{group}/{model_short}: {agg['n_runs']} runs, "
              f"pooled {agg['pooled_criterion_pass_rate']:.1%}")

    # Remove the obsolete clobber-prone top-level summaries this supersedes (current splits
    # only — leave archived/goose summaries untouched).
    removed = 0
    for split in SPLITS:
        for old in (RESULTS / split).glob("*.summary.json"):  # results/<split>/<group>.summary.json
            old.unlink()
            removed += 1

    print(f"\nWrote {written} per-model summaries; removed {removed} obsolete top-level summaries.")


if __name__ == "__main__":
    main()
