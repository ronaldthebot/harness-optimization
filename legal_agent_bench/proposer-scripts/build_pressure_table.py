"""Build Addendum A3 pressure table for dev tasks.

Inputs:
  * splits/task_profile.json for corpus token estimates.
  * a scored baseline summary whose run IDs point to transcript.jsonl files.
  * measured_ctx.json from measure_v4_context.py.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "legal_agent_bench"
DEFAULT_SUMMARY = (
    BENCH
    / "output/results/dev/baseline_vanilla_repro/DeepSeek-V4-Pro-together.summary.json"
)
DEFAULT_MEASURED = Path(__file__).resolve().with_name("measured_ctx.json")


def _read_json(path: Path) -> object:
    return json.loads(path.read_text())


def _peak_prompt_tokens(transcript: Path) -> int:
    if not transcript.exists():
        return 0
    peak = 0
    for line in transcript.read_text(errors="ignore").splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("role") == "assistant":
            peak = max(peak, int(event.get("input_tokens") or 0))
    return peak


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--summary", type=Path, default=DEFAULT_SUMMARY)
    p.add_argument("--measured", type=Path, default=DEFAULT_MEASURED)
    p.add_argument("--out", type=Path, default=Path(__file__).resolve().with_name("pressure_table.json"))
    args = p.parse_args()

    measured_payload = _read_json(args.measured)
    measured_ctx = int(measured_payload["measured_ctx"])
    threshold = int(measured_ctx * 0.6)

    profile_rows = _read_json(BENCH / "splits/task_profile.json")
    profile = {row["id"]: row for row in profile_rows}
    summary = _read_json(args.summary)

    rows = []
    for run in summary["per_run"]:
        task_id = run["task"]
        run_dir = BENCH / "output/results" / run["run_id"]
        corpus_tokens = int(profile[task_id]["est_tokens"])
        peak = _peak_prompt_tokens(run_dir / "transcript.jsonl")
        rows.append(
            {
                "task": task_id,
                "corpus_tokens_manifest": corpus_tokens,
                "baseline_peak_prompt_tokens": peak,
                "peak_fill": round(peak / measured_ctx, 6) if measured_ctx else None,
                "corpus_gt_0_6_measured_ctx": corpus_tokens > threshold,
                "baseline_run_id": run["run_id"],
                "baseline_cached": bool(run.get("cached")),
            }
        )

    pressure = [r for r in rows if r["corpus_gt_0_6_measured_ctx"]]
    payload = {
        "measured_ctx": measured_ctx,
        "pressure_threshold_0_6": threshold,
        "summary": {
            "n_dev_tasks": len(rows),
            "n_tasks_over_0_6_measured_ctx": len(pressure),
            "dev_can_exercise_mechanism": bool(pressure),
            "max_corpus_tokens": max(r["corpus_tokens_manifest"] for r in rows),
            "max_baseline_peak_prompt_tokens": max(r["baseline_peak_prompt_tokens"] for r in rows),
        },
        "pressure_tasks": pressure,
        "rows": sorted(rows, key=lambda r: r["corpus_tokens_manifest"], reverse=True),
    }
    args.out.write_text(json.dumps(payload, indent=2))
    print(json.dumps(payload["summary"], indent=2))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
